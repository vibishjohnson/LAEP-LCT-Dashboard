"""
MCS / LCT Register installation matching (read-only on the LCT Register; nothing is removed here).

Every candidate pair is classified from several pieces of evidence, never from the MPAN alone:

  CONFIRMED  same technology, same valid MPAN, same postcode, dates within RULES["window_days"], and capacities
             compatible where both are known (solar only: see RULES["capacity_evidence"])
  POSSIBLE   same technology and either
               - same valid MPAN but postcode differs, dates further apart (<= RULES["possible_days"]) or capacity conflicts
               - MCS MPAN unusable (e.g. December 2025 scientific notation; digits are never reconstructed) and same
                 postcode, dates within the window and compatible capacity
  DISTINCT   no qualifying partner

Assignment is one-to-one (each MCS and each LCT record is used once): pairs are taken strongest first
(CONFIRMED before POSSIBLE, then the smallest date gap). The preferred record of a pair is MCS; the LCT Key is
kept as provenance. Policies decide what is counted; this module only classifies.

Approved by user 2026-12-08 (mcs-lct-match/2):
  D2  Heat pump repeat notifications: LCT Register Heat Pump rows with the same MPAN, installation date and rating
      (Generation_Rating converted to kW; rating_key) are one notification: counted once, never zero. repeat_notifications()
      de-duplicates only among rows that would otherwise be counted (Connected, UKPN, valid date, not MCS_IMPORT) and flags every
      repeat after the first such row in register order; the candidate removes them before matching and counting. Non-counted
      rows never suppress a counted row. Solar PV is not de-duplicated.
  D3  MCS_IMPORT rows (Databricks source == MCS_IMPORT; PascalCase Initiate_Request == "MCS_Import") are flagged mcs_import
      and never counted as LCT additions in any policy (methodology.installations). They are removed BEFORE the matching used
      for the policies (so they cannot take an MCS partner from another register row); a separate diagnostic matching pass
      with them included gives the informational MCS_IMPORT match-rate metric (candidate.build).
"""
import collections
import datetime as dt
import os

import pandas as pd

from .. import lct_register as LR
from . import contract as K

METHOD_VERSION = "mcs-lct-match/2"
RULES = {
    # Evidence (Phase 19C, Apr 2024 - Mar 2026): for same-technology pairs sharing MPAN and postcode the date gap
    # density falls from ~870/day (first week) to ~25/day at 3-6 months and ~6/day beyond 6 months; 183 days keeps
    # ~91% of such pairs. Pairs 184-366 days apart remain POSSIBLE (a second installation at the premises is plausible).
    "window_days": 183,
    "possible_days": 366,
    # LCT heat pump ratings are electrical (median LCT/MCS ratio 0.60): never capacity evidence. Solar LCT ratings are
    # often inverter/export ratings against MCS array kWp (median ratio 0.965, 90% within 0.63-1.5): only a gross
    # mismatch (outside 0.5-2.0) counts against a match.
    "capacity_evidence": {"Solar PV": True, "Heat Pump": False},
    "capacity_ratio_bounds": (0.5, 2.0),
    "lct_counted_status": ("Connected",),
    "solar_utility_kw": 1000.0,   # >= 1 MW belongs with ECR utility-scale generation, never in small-scale flows
    "hp_max_plausible_kw": 100.0, # larger "kW" ratings in the register are not credible domestic heat pumps
    # D2 / D3, approved by user 2026-12-08 (D2 scope and D3 ordering clarified by user 2026-12-08, outputs 20b.4)
    "repeat_notification_technologies": ("Heat Pump",),   # same MPAN + installation date + rating: first in register order kept
    "repeat_notification_scope": "counted rows only (Connected, UKPN, valid date, not MCS_IMPORT): count once, never zero",
    "mcs_import_counted": False,                          # MCS_IMPORT register rows never count as LCT additions (any policy)
    "mcs_import_in_policy_matching": False,               # removed before the policy matching; diagnostic pass for the metric
}
LCT_COLUMNS = ["Key", "MPAN", "MPAN_Postcode", "Type", "Category", "Generation_Rating", "Unit", "Installation_Date",
               "Commissioning_Date", "DNO", "Status", "Property_Type", "DW_ModifiedDate"]
UNITS_KW = {"kw": 1.0, "kwp": 1.0, "mw": 1000.0, "w": 0.001}


class LCTError(ValueError):
    pass


def load_lct(path, geo, today=None, rules=RULES):
    """(info, frame) for Heat Pump / Solar PV rows of the LCT Register, located with the same postcode lookup as MCS."""
    if not os.path.exists(path):
        return {"path": path, "exists": False}, pd.DataFrame()
    try:   # PascalCase export or lower-case Databricks extract (data_manager.lct_register adapter)
        fmt, hdr = LR.columns(path)
    except LR.LCTFormatError as e:
        raise LCTError(str(e))
    missing = [c for c in ("Key", "MPAN", "MPAN_Postcode", "Type", "Generation_Rating", "Unit", "Installation_Date", "DNO") if c not in hdr]
    if missing:
        raise LCTError(LR.missing_message(fmt, missing) if fmt != LR.PASCAL else f"LCT Register is missing required columns {missing}")
    use = [c for c in LCT_COLUMNS + ["Register_Source"] if c in hdr]
    if fmt == LR.PASCAL and "Initiate_Request" in hdr:   # D3: MCS_IMPORT rows of the PascalCase export
        use.append("Initiate_Request")
    parts, rows, mods, units = [], 0, set(), collections.Counter()
    for ch in LR.read(path, use, fmt=fmt):
        rows += len(ch)
        if "DW_ModifiedDate" in ch:
            mods.update(ch.DW_ModifiedDate.drop_duplicates())
        tech = ch.Type.map(lambda x: K.classify_technology(x)[0])
        ch = ch[tech.isin(K.CANDIDATE_TECHNOLOGIES)].assign(technology=tech)
        units.update(ch.Unit.str.strip())
        parts.append(ch)
    lct = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=use + ["technology"])
    if len(lct) and lct.Key.duplicated().any():
        raise LCTError(f"LCT Register Key is not unique ({int(lct.Key.duplicated().sum())} repeats): duplicated input")
    vintage = max((K.parse_date(m)[0] or "" for m in mods), default="")
    today = (today or dt.date.today()).isoformat()
    cut = min(vintage or "9999-12-31", today)
    d = lct.Installation_Date.map(lambda x: K.parse_date(x)[0] or "")
    loc = [geo.locate(p) for p in lct.MPAN_Postcode]
    kw, cst, rkey = [], [], []
    for raw, unit, t in zip(lct.Generation_Rating, lct.Unit, lct.technology):
        v, s = K.parse_capacity(raw)
        f = UNITS_KW.get(str(unit).strip().lower())
        # D2 rating key: the rating in kW before any plausibility rule; the raw text and unit where it cannot be converted
        rkey.append(f"{round(v * f, 6)}" if v is not None and f is not None else f"RAW:{str(raw).strip()}|{str(unit).strip().lower()}")
        if v is None:
            kw.append(None); cst.append(s); continue
        if f is None:
            kw.append(None); cst.append("UNKNOWN_UNIT"); continue
        v = v * f
        if v == 0:
            kw.append(None); cst.append("ZERO")          # a zero rating is not a capacity observation
        elif t == "Heat Pump" and v > rules["hp_max_plausible_kw"]:
            kw.append(None); cst.append("IMPLAUSIBLE")
        elif t == "Solar PV" and v >= rules["solar_utility_kw"]:
            kw.append(v); cst.append("UTILITY_SCALE")
        else:
            kw.append(v); cst.append("VALID")
    out = pd.DataFrame({
        "source": "LCT", "record_id": lct.Key.values, "technology": lct.technology.values, "technology_raw": lct.Type.values,
        "status": lct.Status.str.strip().str.capitalize().values if "Status" in lct else "",
        "domestic": (lct.Property_Type.str.strip() == "Domestic").values if "Property_Type" in lct else False,
        "date": d.values, "period": d.str[:7].values,
        "date_status": ["VALID" if x and x <= cut else ("AFTER_VINTAGE" if x else "INVALID") for x in d],
        "postcode": [l[1] or "" for l in loc], "scope_status": [l[0] for l in loc], "lsoa21cd": [l[2] for l in loc],
        "dno": [l[3] for l in loc], "lad22cd": [l[4] for l in loc], "laep": [l[5] for l in loc], "native_dno": lct.DNO.values,
        "mpan": [K.mpan_status(m)[0] or "" for m in lct.MPAN], "mpan_status": [K.mpan_status(m)[1] for m in lct.MPAN],
        "kw": kw, "capacity_status": cst, "rating_key": rkey})
    if "Register_Source" in lct:   # Databricks extract only: SAP_CRM / LEGACY / MCS_IMPORT (for the MCS_IMPORT QA metric)
        out["register_source"] = lct.Register_Source.str.strip().str.upper().values
        out["mcs_import"] = (out.register_source == LR.MCS_IMPORT).values
    elif "Initiate_Request" in lct:   # PascalCase export
        out["mcs_import"] = (lct.Initiate_Request.str.strip() == "MCS_Import").values
    else:
        out["mcs_import"] = False
    # rows without a usable installation date are never dated (no date is invented): excluded from monthly counts, reported
    ukpn = out.scope_status == "UKPN"
    nodate, after = ukpn & (out.date_status == "INVALID"), ukpn & (out.date_status == "AFTER_VINTAGE")
    nd = out[nodate].assign(src=out.register_source if "register_source" in out else "(no source column)")
    info = {"path": path, "exists": True, "format": fmt, "rows": rows, "hp_solar_rows": len(out), "latest_modified": vintage, "vintage_cutoff": cut,
            "units": dict(units), "status": out.status.value_counts().to_dict(),
            "scope": out.scope_status.value_counts().to_dict(),
            "native_dno_ukpn_but_located_outside": int(((out.native_dno.isin(["EPN", "LPN", "SPN"])) & (out.scope_status != "UKPN")).sum()),
            "located_ukpn_but_native_dno_other": int(((~out.native_dno.isin(["EPN", "LPN", "SPN"])) & (out.scope_status == "UKPN")).sum()),
            "capacity_status": out.groupby(["technology", "capacity_status"]).size().rename("n").reset_index().to_dict("records"),
            "date_status": out.date_status.value_counts().to_dict(),
            "installation_date_missing_ukpn": [{"source": s, "technology": t, "status": st, "rows": int(n)}
                                               for (s, t, st), n in nd.groupby(["src", "technology", "status"]).size().items()],
            "installation_date_missing_ukpn_connected": {t: int(n) for t, n in nd[nd.status == "Connected"].technology.value_counts().items()},
            "installation_date_after_vintage_ukpn": int(after.sum()),
            "installation_date_after_vintage_max": out.date[after].max() if after.any() else "",
            "note": "read-only; scope from the same postcode lookup as MCS (native DNO compared, not used)"}
    return info, out


def repeat_notifications(lct, rules=RULES, months=None):
    """D2 (approved 2026-12-08; "count once, never zero" clarified 2026-12-08): True for LCT rows of
    rules["repeat_notification_technologies"] that repeat an earlier row in register order with the same technology, MPAN,
    installation date and rating (rating_key). Only rows that would otherwise be counted take part - status in
    rules["lct_counted_status"], UKPN scope, valid date, not MCS_IMPORT (D3), usable MPAN and, when months is given, a candidate
    month - so a non-counted row (e.g. Expired) never suppresses a Connected row, and non-counted rows are never flagged."""
    out = pd.Series(False, index=lct.index)
    if not len(lct):
        return out
    mi = lct["mcs_import"].astype(bool) if "mcs_import" in lct else pd.Series(False, index=lct.index)
    elig = (lct.technology.isin(rules["repeat_notification_technologies"]) & (lct.mpan != "") & ~mi
            & lct.status.isin(rules["lct_counted_status"]) & (lct.scope_status == "UKPN") & (lct.date_status == "VALID"))
    if months is not None:
        elig &= lct.period.isin(months)
    keyed = lct[elig]
    dup = keyed.duplicated(["technology", "mpan", "date", "rating_key"], keep="first")
    out.loc[dup[dup].index] = True
    return out


def mcs_frame(recs):
    """Installation frame for MCS records (all scopes kept; callers filter)."""
    kw = pd.to_numeric(recs.capacity_kw, errors="coerce")
    return pd.DataFrame({
        "source": "MCS", "record_id": (recs.source_sha256.str[:12] + ":" + recs.row.astype(str)).values,
        "technology": recs.technology.values, "technology_raw": recs.technology_detail.values, "status": "Certified",
        "domestic": (recs.installation_type.str.strip() == "Domestic").values if "installation_type" in recs else False,
        "date": recs.date.values, "period": recs.period.values, "date_status": recs.date_status.values,
        "postcode": recs.postcode.values, "scope_status": recs.scope_status.values, "lsoa21cd": recs.lsoa21cd.values,
        "dno": recs.dno.values, "lad22cd": recs.lad22cd.values, "laep": recs.laep.values, "native_dno": "",
        "mpan": recs.mpan.values, "mpan_status": recs.mpan_status.values, "kw": kw.values,
        "capacity_status": recs.capacity_status.values, "exact_duplicate": (recs.duplicate_of_row != "").values})


def _days(a, b):
    try:
        return abs((dt.date.fromisoformat(a) - dt.date.fromisoformat(b)).days)
    except (TypeError, ValueError):
        return None


def capacity_compatible(t, a, b, rules=RULES):
    """True / False when the evidence is used and both are known; None when capacity is not evidence."""
    if not rules["capacity_evidence"].get(t) or a is None or b is None or pd.isna(a) or pd.isna(b) or a <= 0 or b <= 0:
        return None
    lo, hi = rules["capacity_ratio_bounds"]
    return lo <= b / a <= hi


def candidate_pairs(mcs, lct, rules=RULES):
    """Every MCS-LCT pair worth considering, with its evidence and class (before one-to-one assignment)."""
    out = []
    lby = collections.defaultdict(list)
    lpc = collections.defaultdict(list)
    for r in lct.itertuples(index=False):
        if r.date_status != "VALID":
            continue
        if r.mpan:
            lby[(r.technology, r.mpan)].append(r)
        if r.postcode:
            lpc[(r.technology, r.postcode)].append(r)
    for m in mcs.itertuples(index=False):
        seen = set()
        usable = m.mpan_status == "VALID"
        cands = lby.get((m.technology, m.mpan), []) if usable else lpc.get((m.technology, m.postcode), [])
        for l in cands:
            if l.record_id in seen:
                continue
            seen.add(l.record_id)
            gap = _days(m.date, l.date)
            same_pc = bool(m.postcode) and m.postcode == l.postcode
            cap = capacity_compatible(m.technology, m.kw, l.kw, rules)
            if usable:
                if gap is None or gap > rules["possible_days"]:
                    continue
                if same_pc and gap <= rules["window_days"] and cap is not False:
                    cls, why = "CONFIRMED", "mpan+postcode+date" + ("+capacity" if cap else "")
                else:
                    cls = "POSSIBLE"
                    why = ";".join(x for x, bad in (("postcode differs", not same_pc), (f"date gap {gap}d", gap > rules["window_days"]),
                                                    ("capacity conflict", cap is False)) if bad)
            else:
                if gap is None or gap > rules["window_days"] or cap is False:
                    continue
                cls, why = "POSSIBLE", f"MCS MPAN {m.mpan_status}; postcode+date" + ("+capacity" if cap else "")
            out.append((m.record_id, l.record_id, m.technology, cls, why, gap, same_pc, cap))
    return pd.DataFrame(out, columns=["mcs_id", "lct_id", "technology", "class", "evidence", "date_gap_days", "same_postcode", "capacity_compatible"])


def assign(pairs):
    """One-to-one assignment, strongest evidence first. Returns the accepted pairs."""
    if not len(pairs):
        return pairs.assign(rank=[])
    p = pairs.assign(rank=pairs["class"].map({"CONFIRMED": 0, "POSSIBLE": 1})).sort_values(
        ["rank", "date_gap_days", "mcs_id", "lct_id"], kind="mergesort")
    used_m, used_l, keep = set(), set(), []
    for i, m, l in zip(p.index, p.mcs_id, p.lct_id):
        if m in used_m or l in used_l:
            continue
        used_m.add(m); used_l.add(l); keep.append(i)
    return p.loc[keep].drop(columns="rank").reset_index(drop=True)


def window_evidence(mcs, lct, windows=(31, 62, 92, 183, 366)):
    """Date-gap evidence for same-technology pairs sharing a valid MPAN and postcode (basis of RULES["window_days"])."""
    m = mcs[mcs.mpan_status == "VALID"][["technology", "mpan", "postcode", "date"]]
    l = lct[(lct.date_status == "VALID") & (lct.mpan != "")][["technology", "mpan", "postcode", "date"]]
    p = m.merge(l, on=["technology", "mpan", "postcode"], suffixes=("_m", "_l"))
    if not len(p):
        return pd.DataFrame(columns=["technology", "pairs"] + [f"share_within_{w}d" for w in windows])
    p["gap"] = (pd.to_datetime(p.date_m) - pd.to_datetime(p.date_l)).dt.days.abs()
    rows = []
    for t, g in p.groupby("technology"):
        rows.append({"technology": t, "pairs": len(g), "median_gap_days": float(g.gap.median()),
                     **{f"share_within_{w}d": round(float((g.gap <= w).mean()), 4) for w in windows}})
    return pd.DataFrame(rows)


def classify(mcs, lct, rules=RULES):
    """(mcs with match_class/partner, lct with match_class/partner, accepted pairs, all candidate pairs)."""
    allp = candidate_pairs(mcs, lct, rules)
    acc = assign(allp)
    mc = dict(zip(acc.mcs_id, acc["class"])); ml = dict(zip(acc.lct_id, acc["class"]))
    pm = dict(zip(acc.mcs_id, acc.lct_id)); pl = dict(zip(acc.lct_id, acc.mcs_id))
    mcs = mcs.assign(match_class=mcs.record_id.map(mc).fillna("DISTINCT"), partner=mcs.record_id.map(pm).fillna(""))
    lct = lct.assign(match_class=lct.record_id.map(ml).fillna("DISTINCT"), partner=lct.record_id.map(pl).fillna(""))
    return mcs, lct, acc, allp

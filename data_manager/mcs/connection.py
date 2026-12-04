"""
G98 / G99 classification of small-scale solar PV installations (Phase 19D; thresholds approved by the user).

  G98  single-phase supply and aggregate registered AC capacity at the premises <= 3.68 kW, or
       three-phase supply and aggregate registered AC capacity <= 11.04 kW
  G99  above the applicable threshold (ECR sites >= 1 MW are a separate utility-scale series and never classified here)
  UNKNOWN  phase or AC capacity missing and no authoritative designation

Source fields (inspected in the real files):
  LCT Register  No_Phases (1 / 3; 0, 2 and blank are not usable), Generation_Rating (= Export_Rating) on G98/G99
                notifications: inverter (AC) ratings - they sit on standard inverter sizes (3.0, 3.6, 3.68, 5, 6, 8 kW)
                and differ from the matched MCS array kWp in 80-98% of pairs. Rows with Initiate_Request "MCS_Import"
                (Type "Solar Photovoltaic") are copies of MCS certificates: no phase, array kWp, so no AC capacity.
                No field designates G98 or G99 (Transaction_Type, Quote_Number occur in every size band).
  MCS           Total Installed Capacity is DC array kWp and is NEVER compared with the AC thresholds. "Connection To
                Electricity" records the DNO procedure: "To be notified post connection and commissioning" is the G98
                connect-and-notify route; "Consent to connect obtained prior ..." is an
                application route used by G99 and by G98 multiple-premises / export-limited schemes, so it does not by
                itself establish either.
  DFES          rooftop bands <= 4 kW and 4-150 kW (kW, no phase, no G98/G99 split): not a G98 population.

Aggregate AC capacity = this installation + every other LCT generating unit at the same MPAN connected on or before
its date (solar notifications, batteries, V2G, wind, CHP, ...). A component without an AC rating makes the aggregate
incomplete: G99 is still established when the known part already exceeds the threshold, otherwise UNKNOWN.

Classification uses AC threshold evidence only (own LCT record, or the CONFIRMED LCT partner of an MCS record).
The MCS connect-and-notify declaration is NOT treated as authoritative: where AC evidence exists it is contradicted in
23% of cases (Phase 19D, 4,876 of 20,977), so without AC evidence such records stay UNKNOWN
(MCS_NOTIFY_ROUTE_UNVERIFIED) and g98_if_notify_accepted gives the sensitivity. A declaration contradicted by AC
evidence is classified by the AC evidence and flagged DECLARATION_CONFLICT. No source field designates G99 directly.
"""
import os

import pandas as pd

from data_manager import lct_register as LR
from data_manager.ingestion import readers
from data_manager.ingestion.config import Settings

from . import contract as K
from . import profile as P

METHOD_VERSION = "solar-g98-g99/1"
THRESHOLDS_KW = {"1": 3.68, "3": 11.04}
ROUTE_COLUMN = "connection to electricity"
MCS_ROUTES = {"to be notified post connection and commissioning": "NOTIFY_AFTER",
              "consent to connect obtained prior to connection and commissioning": "APPLY_BEFORE"}
LCT_COLUMNS = ["Key", "MPAN", "Type", "Category", "Generation_Rating", "Unit", "Installation_Date", "No_Phases", "Status",
               "Initiate_Request"]
NOT_GENERATION = ("heat pump", "ev charging point", "solar thermal", "solar keymark", "solar heating")
UNITS_KW = {"kw": 1.0, "kwp": 1.0, "mw": 1000.0, "w": 0.001}
CLASSES = ("G98", "G99", "UNKNOWN")


# ------------------------------------------------------------------ MCS connection route (read from the originals)
def mcs_routes(store, sources):
    """DataFrame (record_key = <sha12>:<row>, route_raw, route) for every data row of the given sources, read from the
    stored originals with the same reader and row numbering as profile.analyse. Cached per source SHA-256."""
    frames = []
    for s in sources:
        cache = store.path("connection_cache", f"{s['sha256']}.csv")
        if os.path.exists(cache):
            frames.append(pd.read_csv(cache, dtype=str, keep_default_na=False))
            continue
        prof = s["profile"]
        fmt = P.reader_format(store.original_path(s), s["original_filename"])
        hidx, col, out = prof["header_row"] - 1, None, []
        rows = readers.iter_rows(store.original_path(s), fmt, prof["sheet"], Settings())
        try:
            for i, r in enumerate(rows):
                if i == hidx:
                    names = [K.norm(c) for c in r]
                    col = names.index(ROUTE_COLUMN) if ROUTE_COLUMN in names else None
                if i <= hidx or not r or not any(str(c).strip() for c in r):
                    continue
                v = str(r[col]).strip() if col is not None and col < len(r) and r[col] is not None else ""
                out.append((f"{s['sha256'][:12]}:{i + 1}", v))
        finally:
            if hasattr(rows, "close"):
                rows.close()
        df = pd.DataFrame(out, columns=["record_key", "route_raw"])
        df["route"] = df.route_raw.str.lower().map(MCS_ROUTES).fillna("NOT_STATED" if col is not None else "COLUMN_ABSENT")
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        df.to_csv(cache + ".part", index=False, lineterminator="\n")
        os.replace(cache + ".part", cache)
        frames.append(df)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["record_key", "route_raw", "route"])


# ------------------------------------------------------------------ LCT AC capacity and phase
def load_lct_generation(path):
    """Every LCT generating unit with MPAN, date, status, phase and AC rating (None when not an AC observation)."""
    if not path or not os.path.exists(path):
        return pd.DataFrame(columns=["Key", "mpan", "date", "status", "phase", "ac_kw", "solar_notification", "mcs_import"])
    fmt, hdr = LR.columns(path)       # PascalCase export or Databricks extract (MCS_IMPORT -> Initiate_Request "MCS_Import")
    use = [c for c in LCT_COLUMNS if c in hdr]
    parts = []
    for ch in LR.read(path, use, fmt=fmt):
        t = ch.Type.str.strip().str.lower()
        cat = ch.Category.str.strip() if "Category" in ch else pd.Series("Generation", index=ch.index)
        gen = cat.isin(["Generation", "Generation + Demand"]) & ~t.map(lambda x: any(k in x for k in NOT_GENERATION))
        parts.append(ch[gen])
    g = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=use)
    tech = g.Type.map(lambda x: K.classify_technology(x)[0])
    mcs_import = (g.get("Initiate_Request", pd.Series("", index=g.index)).str.strip() == "MCS_Import")
    kw = []
    for raw, unit, imp in zip(g.Generation_Rating, g.Unit, mcs_import):
        v, _ = K.parse_capacity(raw)
        f = UNITS_KW.get(str(unit).strip().lower())
        kw.append(None if imp or v is None or f is None or v <= 0 else v * f)
    ph = g.get("No_Phases", pd.Series("", index=g.index)).str.strip()
    return pd.DataFrame({"Key": g.Key.values, "mpan": [K.mpan_status(m)[0] or "" for m in g.MPAN],
                         "date": g.Installation_Date.map(lambda x: K.parse_date(x)[0] or "").values,
                         "status": g.Status.str.strip().str.capitalize().values, "phase": ph.where(ph.isin(list(THRESHOLDS_KW)), "").values,
                         "ac_kw": kw, "solar_notification": ((tech == "Solar PV") & ~mcs_import).values, "mcs_import": mcs_import.values})


def lct_ac_evidence(keys, gen):
    """For LCT solar records `keys`: phase (own, else the single phase known at the premises), own AC kW, aggregate AC kW
    at the premises (connected units dated on or before it, plus itself), whether the aggregate is complete, class."""
    gen = gen.assign(ac_kw=pd.to_numeric(gen.ac_kw, errors="coerce"))
    me = gen[gen.Key.isin(set(keys))].drop_duplicates("Key")
    out = me[["Key", "mpan", "date", "phase", "ac_kw"]].rename(columns={"ac_kw": "own_ac_kw"})
    prem_phase = gen[(gen.mpan != "") & (gen.phase != "")].groupby("mpan").phase.agg(lambda s: s.iloc[0] if s.nunique() == 1 else "")
    out["phase_basis"] = ["OWN" if p else "" for p in out.phase]
    fill = (out.phase == "") & out.mpan.isin(prem_phase.index)
    out.loc[fill, "phase"] = out.loc[fill, "mpan"].map(prem_phase)
    out.loc[fill & (out.phase != ""), "phase_basis"] = "PREMISES"
    others = gen[(gen.mpan != "") & gen.mpan.isin(set(out.mpan)) & (gen.status == "Connected")][["Key", "mpan", "date", "ac_kw"]]
    j = out[["Key", "mpan", "date"]][out.mpan != ""].merge(others, on="mpan", suffixes=("", "_o"))
    j = j[(j.Key_o != j.Key) & (j.date_o != "") & (j.date_o <= j.date)]
    agg = j.groupby("Key").agg(other_known_kw=("ac_kw", lambda s: float(s.sum(min_count=1)) if s.notna().any() else 0.0),
                               other_units=("Key_o", "size"), other_unknown=("ac_kw", lambda s: int(s.isna().sum())))
    out = out.merge(agg, left_on="Key", right_index=True, how="left")
    out[["other_known_kw", "other_units", "other_unknown"]] = out[["other_known_kw", "other_units", "other_unknown"]].fillna(0)
    out["aggregate_ac_kw"] = out.own_ac_kw.fillna(0) + out.other_known_kw
    out["aggregate_complete"] = out.own_ac_kw.notna() & (out.other_unknown == 0)
    thr = out.phase.map(THRESHOLDS_KW)
    cls, why = [], []
    for p, t, a, own, comp in zip(out.phase, thr, out.aggregate_ac_kw, out.own_ac_kw, out.aggregate_complete):
        if not p:
            cls.append("UNKNOWN"); why.append("NO_PHASE")
        elif a > t:
            cls.append("G99"); why.append("AC_ABOVE_THRESHOLD")
        elif pd.isna(own):
            cls.append("UNKNOWN"); why.append("NO_AC_RATING")
        elif not comp:
            cls.append("UNKNOWN"); why.append("AGGREGATE_INCOMPLETE")
        else:
            cls.append("G98"); why.append("AC_WITHIN_THRESHOLD")
    out["ac_class"], out["ac_basis"] = cls, why
    return out


# ------------------------------------------------------------------ classification of counted installations
def classify_solar(inst, routes, gen):
    """Solar PV rows of `inst` (methodology.installations) with connection_class, g98_if_notify_accepted, basis, flags and AC data."""
    s = inst[inst.technology == "Solar PV"].copy()
    lct_ids = set(s.record_id[s.source == "LCT"]) | set(s.partner[(s.source == "MCS") & (s.match_class == "CONFIRMED")])
    ev = lct_ac_evidence(lct_ids, gen).set_index("Key")
    route = dict(zip(routes.record_key, routes.route))
    s["mcs_route"] = [route.get(r, "") if src == "MCS" else "" for r, src in zip(s.record_id, s.source)]
    s["ac_key"] = [r if src == "LCT" else (p if c == "CONFIRMED" else "") for r, src, p, c in zip(s.record_id, s.source, s.partner, s.match_class)]
    for c in ("phase", "own_ac_kw", "aggregate_ac_kw", "aggregate_complete", "ac_class", "ac_basis"):
        s[c] = s.ac_key.map(ev[c]) if len(ev) else None
    cls, basis, flags = [], [], []
    for ac, ab, rt in zip(s.ac_class, s.ac_basis, s.mcs_route):
        f = ""
        if ac in ("G98", "G99"):
            c, b = ac, "AC_THRESHOLD"
            if ac == "G99" and rt == "NOTIFY_AFTER":
                f = "DECLARATION_CONFLICT"
        elif rt == "NOTIFY_AFTER":
            c, b = "UNKNOWN", "MCS_NOTIFY_ROUTE_UNVERIFIED"
        else:
            c = "UNKNOWN"
            b = {"APPLY_BEFORE": "MCS_APPLY_ROUTE_NO_AC", "": "NO_AC_EVIDENCE"}.get(rt, f"MCS_ROUTE_{rt}_NO_AC")
            if isinstance(ab, str) and ab and rt == "":
                b = ab
        cls.append(c); basis.append(b); flags.append(f)
    s["connection_class"], s["connection_basis"], s["connection_flags"] = cls, basis, flags
    # sensitivity only: G98 if the MCS connect-and-notify declaration were accepted where no AC evidence exists
    s["g98_if_notify_accepted"] = (s.connection_class == "G98") | (s.connection_basis == "MCS_NOTIFY_ROUTE_UNVERIFIED")
    s["ac_kw_known"] = s.own_ac_kw
    return s.drop(columns=["ac_key"])


def class_totals(sol, policies, levels):
    """{level: frame} policy x class x period x geography: installs, known kW (as recorded: MCS kWp, LCT AC), known AC kW,
    installations without an AC rating."""
    out = {}
    for lvl, keys in levels.items():
        frames = []
        for p in policies:
            x = sol[sol[p].astype(bool)]
            if lvl == "laep":
                x = x[x.laep != ""]
            x = x.assign(kw0=x.kw.fillna(0.0), ac0=pd.to_numeric(x.ac_kw_known, errors="coerce").fillna(0.0),
                         no_kw=x.kw.isna(), no_ac=pd.to_numeric(x.ac_kw_known, errors="coerce").isna(),
                         notify=x.g98_if_notify_accepted.fillna(False).astype(bool))
            g = x.groupby(["period", "connection_class", *keys], sort=True).agg(
                installs=("record_id", "size"), kw_known=("kw0", "sum"), installs_capacity_unknown=("no_kw", "sum"),
                ac_kw_known=("ac0", "sum"), installs_without_ac=("no_ac", "sum"),
                g98_if_notify_accepted=("notify", "sum")).reset_index()
            g.insert(0, "policy", p)
            g[["kw_known", "ac_kw_known"]] = g[["kw_known", "ac_kw_known"]].round(6)
            frames.append(g)
        out[lvl] = pd.concat(frames, ignore_index=True)
    return out


def dfes_comparison(yearly, sol, policy, start="2025-04", end="2026-03", opening_year=2024):
    """DFES 2026 rooftop bands vs the observed G98 / G99 / UNKNOWN population, by DNO and UKPN, regulatory year 2025.
    DFES has no G98 split: the G98 opening is UNAVAILABLE; the <=4 kW band and the full <=150 kW rooftop total are shown
    as bounds, and an illustrative G98 benchmark apportions each band's DFES flow by the observed G98 share of that
    band's known capacity (labelled as such; not a DFES value)."""
    cols = {"<=4 kW": "small_rooftop_le_4kw", "4-150 kW": "large_rooftop_4_150kw"}
    if opening_year not in yearly or opening_year + 1 not in yearly:
        return pd.DataFrame()
    o, c = yearly[opening_year]["dno"].set_index("geography"), yearly[opening_year + 1]["dno"].set_index("geography")
    x = sol[sol[policy].astype(bool) & (sol.period >= start) & (sol.period <= end)]
    rows = []
    for d in sorted(o.index.tolist()) + ["UKPN"]:
        sel = (lambda f: f.sum()) if d == "UKPN" else (lambda f: f[d])
        xd = x if d == "UKPN" else x[x.dno == d]
        r = {"geography": d, "dfes_scenario": "HolisticTransition (DFES 2026)", "unit": "kW",
             "g98_opening": None, "g98_opening_status": "UNAVAILABLE (DFES has no G98/G99 split)"}
        illus = 0.0
        for band, col in cols.items():
            op_, cl_ = float(sel(o[col])), float(sel(c[col]))
            xb = xd[xd.dfes_band == band]
            kw_all = float(xb.kw.sum())
            kw_g98 = float(xb[xb.connection_class == "G98"].kw.sum())
            kw_cls = float(xb[xb.connection_class.isin(["G98", "G99"])].kw.sum())
            share = kw_g98 / kw_all if kw_all else None
            share_c = kw_g98 / kw_cls if kw_cls else None
            key = "le4" if band == "<=4 kW" else "4_150"
            r.update({f"dfes_opening_{key}": op_, f"dfes_fy_flow_{key}": cl_ - op_, f"observed_kw_{key}": kw_all,
                      f"observed_g98_kw_{key}": kw_g98, f"observed_g98_share_{key}": share,
                      f"observed_g98_share_of_classified_{key}": share_c})
            illus += (cl_ - op_) * (share or 0.0)
            illus_c = r.get("illustrative_g98_benchmark_classified", 0.0) + (cl_ - op_) * (share_c or 0.0)
            r["illustrative_g98_benchmark_classified"] = illus_c
        for k in CLASSES:
            r[f"observed_installs_{k}"] = int((xd.connection_class == k).sum())
            r[f"observed_kw_{k}"] = float(xd[xd.connection_class == k].kw.sum())
        r["observed_installs_g98_if_notify_accepted"] = int(xd.g98_if_notify_accepted.fillna(False).astype(bool).sum())
        r["dfes_opening_bound_low_le4"] = r["dfes_opening_le4"]
        r["dfes_opening_bound_high_all_rooftop"] = r["dfes_opening_le4"] + r["dfes_opening_4_150"]
        r["dfes_fy_flow_all_rooftop"] = r["dfes_fy_flow_le4"] + r["dfes_fy_flow_4_150"]
        r["illustrative_g98_benchmark"] = illus
        rows.append(r)
    return pd.DataFrame(rows)


def size_band(sol):
    """DFES rooftop band of each installation by its recorded capacity (MCS kWp, else LCT kW): <=4 kW / 4-150 kW / unknown."""
    kw = sol.kw
    return pd.Series(["UNKNOWN" if pd.isna(k) else ("<=4 kW" if k <= 4 else ("4-150 kW" if k <= 150 else ">150 kW")) for k in kw], index=sol.index)


# ------------------------------------------------------------------ dashboard solar series (user-approved, Phase 19D)
# Project-specific classification assumption: every in-scope MCS Solar PV installation is domestic rooftop PV for this
# dashboard, whatever its G98 / G99 / UNKNOWN connection class (the class is a supplementary breakdown, never a filter).
DOMESTIC_ASSUMPTION = ("All in-scope MCS Solar PV installations are treated as domestic rooftop PV for this dashboard (project-specific "
                       "classification assumption; MCS also certifies some commercial and larger systems). Connection class does not "
                       "affect inclusion.")
SERIES = {
    "DOMESTIC_ROOFTOP_MCS": "Domestic rooftop PV: all in-scope MCS Solar PV installations (exact duplicate rows within a file removed)",
    "LCT_ADDITIONAL_G98": "LCT Register Connected G98 installations not represented in MCS (Policy B: not CONFIRMED as MCS duplicates)",
    "LCT_ADDITIONAL_G99": "LCT Register Connected G99 installations not represented in MCS (domestic status not established; separate)",
    "LCT_ADDITIONAL_UNKNOWN": "LCT Register Connected installations not represented in MCS whose G98/G99 class is UNKNOWN (separate)",
    "BROADER_SMALL_SCALE": "Broader small-scale PV = domestic rooftop (MCS) + additional LCT G98",
}


def assign_series(sol, exact_duplicate_ids):
    """Base series of every solar row: DOMESTIC_ROOFTOP_MCS, LCT_ADDITIONAL_{G98,G99,UNKNOWN}, MCS_EXACT_DUPLICATE (excluded)
    or "" (LCT records CONFIRMED as MCS duplicates, not Connected, or utility scale). uncertain_match marks LCT additions
    whose only MCS candidate is a POSSIBLE match (they would be removed under policy C)."""
    s = sol.copy()
    dup = s.record_id.isin(set(exact_duplicate_ids))
    lct_extra = (s.source == "LCT") & s["B_MCS_PLUS_LCT_UNCONFIRMED"].astype(bool)
    s["solar_series"] = ""
    s.loc[(s.source == "MCS") & ~dup, "solar_series"] = "DOMESTIC_ROOFTOP_MCS"
    s.loc[(s.source == "MCS") & dup, "solar_series"] = "MCS_EXACT_DUPLICATE"
    for c in CLASSES:
        s.loc[lct_extra & (s.connection_class == c), "solar_series"] = f"LCT_ADDITIONAL_{c}"
    s["uncertain_match"] = lct_extra & (s.match_class == "POSSIBLE")
    return s


def series_totals(s, levels):
    """{level: frame} series x period x geography with installs, known kW (as recorded), known AC kW, unknown capacity,
    uncertain matches and the supplementary connection-class split. BROADER_SMALL_SCALE = DOMESTIC + LCT_ADDITIONAL_G98."""
    base = s[s.solar_series.isin([k for k in SERIES if k != "BROADER_SMALL_SCALE"])]
    broad = base[base.solar_series.isin(["DOMESTIC_ROOFTOP_MCS", "LCT_ADDITIONAL_G98"])].assign(solar_series="BROADER_SMALL_SCALE")
    x = pd.concat([base, broad], ignore_index=True)
    ac = pd.to_numeric(x.ac_kw_known, errors="coerce")
    x = x.assign(kw0=x.kw.fillna(0.0), ac0=ac.fillna(0.0), no_kw=x.kw.isna(), le4=x.kw <= 4, kw_le4=x.kw.where(x.kw <= 4, 0.0).fillna(0.0),
                 dc_mcs=x.kw.where(x.source == "MCS", 0.0).fillna(0.0), ac_lct=x.kw.where(x.source == "LCT", 0.0).fillna(0.0),
                 g98=x.connection_class == "G98", g99=x.connection_class == "G99", unk=x.connection_class == "UNKNOWN")
    out = {}
    for lvl, keys in levels.items():
        y = x[x.laep != ""] if lvl == "laep" else x
        g = y.groupby(["solar_series", "period", *keys], sort=True).agg(
            installs=("record_id", "size"), kw_known=("kw0", "sum"), kw_dc_mcs=("dc_mcs", "sum"), kw_ac_lct=("ac_lct", "sum"),
            ac_kw_known=("ac0", "sum"),
            installs_capacity_unknown=("no_kw", "sum"), uncertain_matches=("uncertain_match", "sum"),
            installs_recorded_le_4kw=("le4", "sum"), kw_recorded_le_4kw=("kw_le4", "sum"), class_g98=("g98", "sum"), class_g99=("g99", "sum"),
            class_unknown=("unk", "sum")).reset_index()
        g[["kw_known", "kw_dc_mcs", "kw_ac_lct", "ac_kw_known", "kw_recorded_le_4kw"]] =             g[["kw_known", "kw_dc_mcs", "kw_ac_lct", "ac_kw_known", "kw_recorded_le_4kw"]].round(6)
        g["capacity_basis"] = g.solar_series.map({"DOMESTIC_ROOFTOP_MCS": "MCS DC kWp", "BROADER_SMALL_SCALE": "MIXED: MCS DC kWp + LCT AC kW (never summed for presentation)"}).fillna("LCT AC kW")
        out[lvl] = g
    return out


def series_dfes(yearly, totals_dno, start="2025-04", end="2026-03", opening_year=2024):
    """DFES 2026 rooftop bands against the dashboard solar series, by DNO and UKPN, regulatory year 2025 (kW).
    The <=4 kW band is the initial domestic proxy; the 4-150 kW band is shown for the mismatch."""
    if opening_year not in yearly or opening_year + 1 not in yearly:
        return pd.DataFrame()
    o, c = yearly[opening_year]["dno"].set_index("geography"), yearly[opening_year + 1]["dno"].set_index("geography")
    t = totals_dno[(totals_dno.period >= start) & (totals_dno.period <= end)]
    rows = []
    for d in sorted(o.index.tolist()) + ["UKPN"]:
        pick = (lambda f: float(f.sum())) if d == "UKPN" else (lambda f: float(f[d]))
        td = t if d == "UKPN" else t[t.dno == d]
        r = {"geography": d, "dfes_scenario": "HolisticTransition (DFES 2026)", "unit": "kW",
             "dfes_opening_le4": pick(o.small_rooftop_le_4kw), "dfes_opening_4_150": pick(o.large_rooftop_4_150kw),
             "dfes_fy_flow_le4": pick(c.small_rooftop_le_4kw) - pick(o.small_rooftop_le_4kw),
             "dfes_fy_flow_4_150": pick(c.large_rooftop_4_150kw) - pick(o.large_rooftop_4_150kw)}
        for sname in SERIES:
            ts = td[td.solar_series == sname]
            k = sname.lower()
            r[f"{k}_installs"] = int(ts.installs.sum())
            r[f"{k}_kw_known"] = float(ts.kw_known.sum())
            if sname == "DOMESTIC_ROOFTOP_MCS":
                r[f"{k}_installs_recorded_le_4kw"] = int(ts.installs_recorded_le_4kw.sum())
                r[f"{k}_kw_recorded_le_4kw"] = float(ts.kw_recorded_le_4kw.sum())
        r["note"] = ("DFES size bands and the MCS domestic-assumed population are different populations (and MCS is DC kWp): "
                     "no actual-versus-DFES ratio is calculated")
        r["domestic_share_installs_above_4kw"] = (1 - r["domestic_rooftop_mcs_installs_recorded_le_4kw"] / r["domestic_rooftop_mcs_installs"]) \
            if r["domestic_rooftop_mcs_installs"] else None
        rows.append(r)
    return pd.DataFrame(rows)


def series_staging(stot, yearly, periods, months, start="2025-04", opening_year=2024):
    """Staging preview (not published) of the dashboard solar series by DNO / LA / LAEP and month from `start`, zero months
    kept: installs, MCS DC kWp and LCT AC kW kept apart (cumulative within the regulatory year), and the DFES 2026 <=4 kW
    and 4-150 kW bands at the start / end of each regulatory year as separately labelled references. No stock position
    and no actual-versus-DFES ratio is derived (different populations and capacity bases). {level: frame}."""
    flow = [m for m in months if m >= start]
    pst = periods.set_index("period")
    names = ["DOMESTIC_ROOFTOP_MCS", "BROADER_SMALL_SCALE", "LCT_ADDITIONAL_G98", "LCT_ADDITIONAL_G99", "LCT_ADDITIONAL_UNKNOWN"]
    ry = lambda p: int(p[:4]) if int(p[5:7]) >= 4 else int(p[:4]) - 1
    out = {}
    for lvl, key in (("dno", "dno"), ("la", "lad22cd"), ("laep", "laep")):
        if opening_year in yearly:
            geos = sorted(g for g in yearly[opening_year][lvl].geography if g)
        else:
            geos = sorted(g for g in stot[lvl][key].unique() if g)
        grid = pd.MultiIndex.from_product([names, geos, flow], names=["solar_series", "geography", "period"]).to_frame(index=False)
        t = stot[lvl].rename(columns={key: "geography"})
        cols = ["installs", "kw_known", "kw_dc_mcs", "kw_ac_lct", "ac_kw_known", "installs_capacity_unknown", "uncertain_matches",
                "class_g98", "class_g99", "class_unknown"]
        x = grid.merge(t[["solar_series", "geography", "period", *cols]], on=["solar_series", "geography", "period"], how="left")
        x[cols] = x[cols].fillna(0)
        x["regulatory_year"] = x.period.map(ry)
        x["fy_cumulative_installs"] = x.groupby(["solar_series", "geography", "regulatory_year"]).installs.cumsum()
        for c in ("kw_dc_mcs", "kw_ac_lct"):
            x[f"fy_cumulative_{c}"] = x.groupby(["solar_series", "geography", "regulatory_year"])[c].cumsum().round(6)
        x["kw_known"] = x.kw_known.where(x.solar_series != "BROADER_SMALL_SCALE")          # no homogeneous mixed total
        for band, col in (("le4", "small_rooftop_le_4kw"), ("4_150", "large_rooftop_4_150kw")):
            yr = {y: a[lvl].set_index("geography")[col] for y, a in yearly.items() if col in a[lvl]}
            if not yr:
                continue
            x[f"dfes_opening_{band}"] = x.geography.map(yr[opening_year]) if opening_year in yr else None
            x[f"dfes_fy_start_{band}"] = [yr[r - 1].get(g) if r - 1 in yr else None for g, r in zip(x.geography, x.regulatory_year)]
            x[f"dfes_fy_end_{band}"] = [yr[r].get(g) if r in yr else None for g, r in zip(x.geography, x.regulatory_year)]
            x[f"dfes_fy_flow_{band}"] = pd.to_numeric(x[f"dfes_fy_end_{band}"], errors="coerce") - pd.to_numeric(x[f"dfes_fy_start_{band}"], errors="coerce")
        x["dfes_reference"] = ("DFES 2026 HolisticTransition rooftop size bands (<=4 kW, 4-150 kW): separately labelled "
                               "references, not the same population as any actual series; no stock position or ratio is derived")
        x["period_status"] = x.period.map(pst["status"])
        x["period_flags"] = x.period.map(pst["flags"])
        x.insert(0, "technology", "Solar PV")
        out[lvl] = x
    return out

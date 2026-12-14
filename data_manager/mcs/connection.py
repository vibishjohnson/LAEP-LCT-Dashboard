"""
G98 / G99 classification of small-scale solar PV installations (Phase 19D; thresholds approved by the user) and the dashboard
Solar PV <= 4 kW series (approved by user 2026-12-10; see the section at the end). Since 2026-12-10 the G98 / G99 class is a
DIAGNOSTIC output only (solar_connection_*.csv): it is not used for the dashboard Solar PV series and not presented.

  G98  single-phase supply and aggregate registered AC capacity at the premises <= 3.68 kW, or
       three-phase supply and aggregate registered AC capacity <= 11.04 kW
  G99  above the applicable threshold (ECR sites >= 1 MW are a separate utility-scale series and never classified here)
  UNKNOWN  phase or AC capacity missing and no authoritative designation

Source fields (inspected in the real files):
  LCT Register  No_Phases (1 / 3; 0, 2 and blank are not usable), Generation_Rating (= Export_Rating) on G98/G99
                notifications: inverter (AC) ratings - they sit on standard inverter sizes (3.0, 3.6, 3.68, 5, 6, 8 kW)
                and differ from the matched MCS Total Installed Capacity in 80-98% of pairs. Rows with Initiate_Request
                "MCS_Import" (Type "Solar Photovoltaic") are copies of MCS certificates: no phase and the MCS capacity, so no
                notification rating. No field designates G98 or G99 (Transaction_Type, Quote_Number occur in every size band).
  MCS           Total Installed Capacity (kW; user 2026-12-10) is not a notification rating and is NEVER compared with the
                thresholds. "Connection To
                Electricity" records the DNO procedure: "To be notified post connection and commissioning" is the G98
                connect-and-notify route; "Consent to connect obtained prior ..." is an
                application route used by G99 and by G98 multiple-premises / export-limited schemes, so it does not by
                itself establish either.
  DFES          rooftop bands (kW, no phase, no G98/G99 split): not a G98 population. The dashboard uses the <= 4 kW band only
                (S5); the diagnostic solar_g98_dfes_comparison.csv still reads both bands.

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
from . import matching as M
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
    """{level: frame} policy x class x period x geography: installs, known kW (as recorded: MCS and LCT, kW), known LCT notification kW,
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
    """DFES rooftop band of each installation by its recorded capacity (MCS kW, else LCT kW): <=4 kW / 4-150 kW / unknown."""
    kw = sol.kw
    return pd.Series(["UNKNOWN" if pd.isna(k) else ("<=4 kW" if k <= 4 else ("4-150 kW" if k <= 150 else ">150 kW")) for k in kw], index=sol.index)


# ------------------------------------------------------------------ dashboard Solar PV series (approved by user 2026-12-10)
# Replaces the Phase 19D "domestic rooftop (all MCS) + LCT G98 additions" series. Solar PV only; heat pumps keep Policy B.
#   S1  Units: MCS Total Installed Capacity is kW (not kWp DC); LCT Generation_Rating is kW (unit-converted).
#   S2  Only installations of 4 kW or less count, per record: MCS capacity <= 4.0 kW, LCT Generation_Rating <= 4.0 kW. Records
#       above 4 kW or without a usable capacity (blank, unparseable or zero) are excluded and counted by reason. The G98 / G99
#       classification above is not used for the dashboard series (diagnostic output only).
#   S3  Solar PV = MCS <= 4 kW + LCT additions <= 4 kW: one series in kW and installations, with its MCS / LCT composition.
#   S4  An LCT solar record (Connected, UKPN, valid date, candidate month, not MCS_IMPORT) is an MCS duplicate - not counted - when
#       its valid 13-digit MPAN has an MCS Solar PV record (UKPN) in ANY registered month: any date, any size.
#       Fallback b (approved by user 2026-12-14, replaces the 2026-12-10 "Policy B CONFIRMED in fallback months" fallback, which could
#       never fire because CONFIRMED needs the MPAN): an LCT record of the same pool NOT removed by MPAN is also a duplicate when it has
#       a Policy B POSSIBLE match to an MCS Solar PV record whose MPAN is unusable - whatever the LCT record's own month. FALLBACK_RULE
#       states the exact criteria (those of matching.candidate_pairs for an unusable MCS MPAN). One-to-one: each MCS record removes at
#       most one LCT record (closest date, then closest capacity, then LCT Key, then MCS record id).
#       As for heat pumps (publish.month_modes), LCT additions count only in months the LCT Register vintage covers in full.
#   S5  DFES reference: the DFES 2026 HolisticTransition rooftop <= 4 kW band only.   S6  No accuracy percentage for Solar PV.
SOLAR_METHOD_VERSION = "solar-le4-mpan/2"   # /2 (2026-12-14): fallback b (POSSIBLE match to an unusable-MPAN MCS record)
FALLBACK_RULE = {   # approved by user 2026-12-14 (option "b"); the POSSIBLE evidence of matching.candidate_pairs for an unusable MCS MPAN
    "approved": "user 2026-12-14, option b (review builds only)",
    "mcs_records": "UKPN Solar PV MCS records (scope UKPN or UKPN_GEOGRAPHY_INCOMPLETE), valid date, not an exact duplicate row, whose "
                   "MPAN is unusable: MPAN status not VALID (CORRUPTED_SCIENTIFIC, INVALID, MISSING) in any month, or any MCS record "
                   "dated in a month periods.csv marks PROVISIONAL MCS_MPAN_UNUSABLE; a valid MPAN in such a month that already "
                   "removed an LCT record by MPAN is not used again; any size",
    "lct_records": "LCT Solar PV records that would otherwise be added (Connected, UKPN, valid date, candidate month, not MCS_IMPORT) and "
                   "are not removed by the MPAN rule; any month (the LCT record's own date does not matter), any size",
    "technology": "Solar PV on both sides",
    "postcode": "the same non-blank postcode (both located with the same postcode lookup)",
    "date": f"installation dates at most {M.RULES['window_days']} days apart (matching.RULES['window_days'])",
    "capacity": "no capacity conflict (matching.capacity_compatible): when both capacities are known and above zero the LCT "
                f"Generation_Rating / MCS Total Installed Capacity ratio is within {M.RULES['capacity_ratio_bounds'][0]}-"
                f"{M.RULES['capacity_ratio_bounds'][1]} (inclusive); an unknown MCS capacity is no evidence either way (as in Policy B POSSIBLE)",
    "one_to_one": "each MCS record removes at most one LCT record and each LCT record is removed once: pairs taken in order of the "
                  "smallest date gap, then the smallest absolute capacity difference (unknown last), then LCT Key, then MCS record id",
}
LE4_KW = 4.0
UKPN_SCOPES = ("UKPN", "UKPN_GEOGRAPHY_INCOMPLETE")      # MCS records whose MPANs de-duplicate LCT solar records
SERIES_ASSUMPTION = ("Solar PV counts installations of 4 kW or less only (MCS Total Installed Capacity and LCT Register "
                     "Generation_Rating, both kW): MCS-certified installations plus LCT Register Connected installations whose "
                     "MPAN has no MCS solar record (approved by user 2026-12-10) and that are not a postcode, date and capacity "
                     "match to an MCS solar record with an unusable MPAN (approved by user 2026-12-14). Connection class (G98 / G99) "
                     "is not used.")
SERIES = {
    "SOLAR_MCS_LE4": "MCS-certified Solar PV installations of 4 kW or less (Total Installed Capacity, kW; exact duplicate rows "
                     "within a file removed)",
    "SOLAR_LCT_ADDITIONS_LE4": "LCT Register Connected Solar PV installations of 4 kW or less (Generation_Rating, kW) whose valid MPAN "
                               "has no MCS solar record in any registered month (any size) and that are not a Policy B POSSIBLE "
                               "match (postcode, 183 days, capacity) to an MCS solar record with an unusable MPAN (fallback b, one-to-one; "
                               "approved by user 2026-12-14); MCS_IMPORT rows never counted",
    "SOLAR_TOTAL_LE4": "Solar PV <= 4 kW = SOLAR_MCS_LE4 + SOLAR_LCT_ADDITIONS_LE4 (installations and kW)",
}
EXCLUSION_REASONS = {
    "MCS_EXACT_DUPLICATE": "exact duplicate row of another MCS row in the same file",
    "MCS_ABOVE_4KW": "MCS Total Installed Capacity above 4 kW",
    "MCS_CAPACITY_UNKNOWN": "MCS Total Installed Capacity blank, unparseable or zero",
    "LCT_STATUS_NOT_COUNTED": "LCT Register status other than Connected",
    "LCT_MCS_IMPORT": "LCT Register row imported from MCS (D3)",
    "LCT_MCS_MPAN_DUPLICATE": "LCT MPAN has an MCS solar record (any registered month, any size)",
    "LCT_FALLBACK_POLICY_B_DUPLICATE": "Policy B POSSIBLE match (same postcode, dates <= 183 days apart, no capacity conflict) to an MCS "
                                       "solar record with an unusable MPAN, one-to-one (fallback b, approved by user 2026-12-14)",
    "LCT_ABOVE_4KW": "LCT Generation_Rating above 4 kW (not an MCS duplicate)",
    "LCT_CAPACITY_UNKNOWN": "LCT Generation_Rating blank, unparseable, zero or in an unknown unit (not an MCS duplicate)",
    "LCT_MONTH_NOT_COVERED": "month not fully covered by the LCT Register vintage (MCS only, provisional)",
}
TOTAL_COLS = ["installs", "kw", "installs_mcs", "kw_mcs", "installs_lct", "kw_lct", "lct_in_fallback_months", "lct_possible_matches",
              "lct_possible_match_unusable_mcs_mpan"]


def size_status(kw):
    """Per record: LE4 (0 < kW <= 4.0), ABOVE_4KW, or CAPACITY_UNKNOWN (blank, unparseable, zero or negative)."""
    k = pd.to_numeric(pd.Series(kw), errors="coerce").round(6)
    out = pd.Series("CAPACITY_UNKNOWN", index=k.index)
    out[k > LE4_KW] = "ABOVE_4KW"
    out[(k > 0) & (k <= LE4_KW)] = "LE4"
    return out


def mcs_solar_mpans(recs):
    """Valid MPANs of every UKPN MCS Solar PV record in the registered months (any date, any size, exact duplicate rows included)."""
    m = recs[(recs.technology == "Solar PV") & recs.scope_status.isin(UKPN_SCOPES) & (recs.mpan_status == "VALID") & (recs.mpan != "")]
    return set(m.mpan)


def mcs_unusable_solar(mcs, fallback_months):
    """MCS records whose MPAN is unusable for the fallback (FALLBACK_RULE["mcs_records"]): UKPN Solar PV, valid date, not an exact
    duplicate row, MPAN status not VALID (any month) or dated in a PROVISIONAL MCS_MPAN_UNUSABLE month. `mcs` = matching.mcs_frame rows."""
    if mcs is None or not len(mcs):
        return pd.DataFrame(columns=["record_id", "date", "period", "postcode", "kw", "mpan", "mpan_status"])
    ex = mcs.exact_duplicate.fillna(False).astype(bool) if "exact_duplicate" in mcs else pd.Series(False, index=mcs.index)
    m = mcs[(mcs.technology == "Solar PV") & mcs.scope_status.isin(UKPN_SCOPES) & (mcs.date_status == "VALID") & ~ex
            & ((mcs.mpan_status != "VALID") | mcs.period.isin(set(fallback_months)))]
    return m[["record_id", "date", "period", "postcode", "kw", "mpan", "mpan_status"]].reset_index(drop=True)


def fallback_assign(lct, mcs_u, rules=M.RULES):
    """Fallback b (approved by user 2026-12-14; FALLBACK_RULE): one-to-one pairs between LCT solar records (record_id, date, postcode,
    kw) and MCS solar records with unusable MPANs (mcs_unusable_solar). Pair = same non-blank postcode, dates <= rules["window_days"]
    apart, matching.capacity_compatible not False. Greedy in order of date gap, absolute capacity difference (unknown last), LCT Key,
    MCS record id. Returns lct_id, mcs_id, date_gap_days, kw_diff, capacity_evidence (True = compatible, "" = not evidence)."""
    cols = ["lct_id", "mcs_id", "date_gap_days", "kw_diff", "capacity_evidence"]
    if lct is None or mcs_u is None or not len(lct) or not len(mcs_u):
        return pd.DataFrame(columns=cols)
    a = lct[lct.postcode.fillna("") != ""][["record_id", "date", "postcode", "kw"]].rename(columns={"record_id": "lct_id", "date": "d_l", "kw": "kw_l"})
    b = mcs_u[mcs_u.postcode.fillna("") != ""][["record_id", "date", "postcode", "kw"]].rename(columns={"record_id": "mcs_id", "date": "d_m", "kw": "kw_m"})
    p = a.merge(b, on="postcode")
    if not len(p):
        return pd.DataFrame(columns=cols)
    p["date_gap_days"] = (pd.to_datetime(p.d_l, errors="coerce") - pd.to_datetime(p.d_m, errors="coerce")).dt.days.abs()
    p = p[p.date_gap_days.notna() & (p.date_gap_days <= rules["window_days"])].copy()
    p["cap"] = [M.capacity_compatible("Solar PV", m, l, rules) for m, l in zip(p.kw_m, p.kw_l)]
    p = p[p.cap.map(lambda c: c is not False)].copy()
    p["kw_diff"] = (pd.to_numeric(p.kw_l, errors="coerce") - pd.to_numeric(p.kw_m, errors="coerce")).abs().round(6)
    p = p.assign(_k=p.kw_diff.fillna(float("inf"))).sort_values(["date_gap_days", "_k", "lct_id", "mcs_id"], kind="mergesort")
    used_m, used_l, keep = set(), set(), []
    for i, m, l in zip(p.index, p.mcs_id, p.lct_id):
        if m in used_m or l in used_l:
            continue
        used_m.add(m); used_l.add(l); keep.append(i)
    out = p.loc[keep]
    return pd.DataFrame({"lct_id": out.lct_id.values, "mcs_id": out.mcs_id.values, "date_gap_days": out.date_gap_days.astype(int).values,
                         "kw_diff": out.kw_diff.values, "capacity_evidence": [True if c else "" for c in out.cap]})


def solar_le4_records(inst, lct_mpan, mcs_mpans, fallback_months, lct_covered_months, exact_duplicate_ids, mcs_unusable=None):
    """Every Solar PV row of `inst` (methodology.installations) with size_status, lct_dedupe (MCS_MPAN_DUPLICATE /
    FALLBACK_POLICY_B_DUPLICATE / ADDITION for the LCT rows that would otherwise count), solar_series (SOLAR_MCS_LE4 /
    SOLAR_LCT_ADDITIONS_LE4 / "") and exclusion_reason (EXCLUSION_REASONS; "" when counted). Exactly one of solar_series and
    exclusion_reason is set on every row. mcs_unusable = mcs_unusable_solar(...): MCS records with unusable MPANs for fallback b
    (FALLBACK_RULE; fallback_partner / fallback_gap_days / fallback_kw_diff / fallback_capacity_evidence record the pair).
    fallback_month marks LCT rows dated in a fallback month (reporting). possible_match_unusable_mcs_mpan marks counted LCT additions
    whose Policy B partner is a POSSIBLE match to an MCS record with an unusable MPAN (diagnostic only)."""
    s = inst[inst.technology == "Solar PV"].copy()
    s["kw"] = pd.to_numeric(s.kw, errors="coerce")
    s["size_status"] = size_status(s.kw).values
    mcs, lct = s.source == "MCS", s.source == "LCT"
    s["mpan"] = s.record_id.map(lct_mpan).fillna("").where(lct, "")
    mi = s.mcs_import.fillna(False).astype(bool)
    counted = s.counted_status.fillna(False).astype(bool)
    pool = lct & counted & ~mi
    mp = pool & (s.mpan != "") & s.mpan.isin(set(mcs_mpans))
    s["fallback_month"] = lct & s.period.isin(set(fallback_months))
    mu = mcs_unusable if mcs_unusable is not None else mcs_unusable_solar(None, ())
    if len(mu):   # a valid MPAN (fallback month) that already removed an LCT record by MPAN does not remove a second one
        mu = mu[~((mu.mpan_status == "VALID") & mu.mpan.isin(set(s.mpan[mp])))]
    pairs = fallback_assign(s[pool & ~mp], mu)
    fb = s.record_id.isin(set(pairs.lct_id)) & pool & ~mp
    pi = pairs.set_index("lct_id")
    s["fallback_partner"] = s.record_id.map(pi.mcs_id).where(fb, "").fillna("")
    s["fallback_gap_days"] = s.record_id.map(pi.date_gap_days).where(fb)
    s["fallback_kw_diff"] = s.record_id.map(pi.kw_diff).where(fb)
    s["fallback_capacity_evidence"] = s.record_id.map(pi.capacity_evidence).where(fb, "").fillna("")
    s["lct_dedupe"] = ""
    s.loc[pool, "lct_dedupe"] = "ADDITION"
    s.loc[mp, "lct_dedupe"] = "MCS_MPAN_DUPLICATE"
    s.loc[fb, "lct_dedupe"] = "FALLBACK_POLICY_B_DUPLICATE"
    add, le4 = s.lct_dedupe == "ADDITION", s.size_status == "LE4"
    covered = s.period.isin(set(lct_covered_months))
    dup = mcs & s.record_id.isin(set(exact_duplicate_ids))
    r = pd.Series("", index=s.index)
    r[dup] = "MCS_EXACT_DUPLICATE"
    r[mcs & ~dup & (s.size_status == "ABOVE_4KW")] = "MCS_ABOVE_4KW"
    r[mcs & ~dup & (s.size_status == "CAPACITY_UNKNOWN")] = "MCS_CAPACITY_UNKNOWN"
    r[lct & ~counted] = "LCT_STATUS_NOT_COUNTED"
    r[lct & counted & mi] = "LCT_MCS_IMPORT"
    r[mp] = "LCT_MCS_MPAN_DUPLICATE"
    r[fb] = "LCT_FALLBACK_POLICY_B_DUPLICATE"
    r[add & (s.size_status == "ABOVE_4KW")] = "LCT_ABOVE_4KW"
    r[add & (s.size_status == "CAPACITY_UNKNOWN")] = "LCT_CAPACITY_UNKNOWN"
    r[add & le4 & ~covered] = "LCT_MONTH_NOT_COVERED"
    s["exclusion_reason"] = r
    s["solar_series"] = ""
    s.loc[mcs & ~dup & le4, "solar_series"] = "SOLAR_MCS_LE4"
    s.loc[add & le4 & covered, "solar_series"] = "SOLAR_LCT_ADDITIONS_LE4"
    s["possible_match_unusable_mcs_mpan"] = ((s.solar_series == "SOLAR_LCT_ADDITIONS_LE4") & (s.match_class == "POSSIBLE")
                                             & s.partner.isin(set(mu.record_id) if len(mu) else set()))
    return s


def le4_fallback_pairs(s, mcs_unusable):
    """Fallback b pairs (one row per LCT record removed): LCT and MCS sides with months, DNO, kW, gap and whether each side is dated in
    a fallback month."""
    x = s[s.lct_dedupe == "FALLBACK_POLICY_B_DUPLICATE"]
    mu = mcs_unusable.set_index("record_id") if len(mcs_unusable) else pd.DataFrame(columns=["period", "kw", "mpan_status"])
    return pd.DataFrame({
        "lct_id": x.record_id.values, "lct_period": x.period.values, "lct_date": x.date.values, "dno": x.dno.values, "lct_kw": x.kw.values,
        "lct_size_status": x.size_status.values, "lct_in_fallback_month": x.fallback_month.astype(bool).values,
        "mcs_id": x.fallback_partner.values, "mcs_period": x.fallback_partner.map(mu.period).values,
        "mcs_kw": x.fallback_partner.map(mu.kw).values, "mcs_mpan_status": x.fallback_partner.map(mu.mpan_status).values,
        "date_gap_days": x.fallback_gap_days.values, "kw_diff": x.fallback_kw_diff.values,
        "capacity_evidence": x.fallback_capacity_evidence.values}).sort_values(["lct_period", "lct_id"]).reset_index(drop=True)


def le4_totals(s, levels):
    """{level: frame} series x period x geography with installs and kW, and the MCS / LCT composition of each row
    (SOLAR_TOTAL_LE4 = SOLAR_MCS_LE4 + SOLAR_LCT_ADDITIONS_LE4)."""
    base = s[s.solar_series.isin(["SOLAR_MCS_LE4", "SOLAR_LCT_ADDITIONS_LE4"])]
    x = pd.concat([base, base.assign(solar_series="SOLAR_TOTAL_LE4")], ignore_index=True)
    m = x.source == "MCS"
    x = x.assign(kw0=x.kw.fillna(0.0), n_mcs=m, n_lct=~m, kw_mcs0=x.kw.where(m, 0.0).fillna(0.0), kw_lct0=x.kw.where(~m, 0.0).fillna(0.0),
                 fb=~m & x.fallback_month.fillna(False).astype(bool), pos=~m & (x.match_class == "POSSIBLE"),
                 pos_u=x.possible_match_unusable_mcs_mpan.fillna(False).astype(bool))
    out = {}
    for lvl, keys in levels.items():
        y = x[x.laep != ""] if lvl == "laep" else x
        g = y.groupby(["solar_series", "period", *keys], sort=True).agg(
            installs=("record_id", "size"), kw=("kw0", "sum"), installs_mcs=("n_mcs", "sum"), kw_mcs=("kw_mcs0", "sum"),
            installs_lct=("n_lct", "sum"), kw_lct=("kw_lct0", "sum"), lct_in_fallback_months=("fb", "sum"),
            lct_possible_matches=("pos", "sum"), lct_possible_match_unusable_mcs_mpan=("pos_u", "sum")).reset_index()
        g[["kw", "kw_mcs", "kw_lct"]] = g[["kw", "kw_mcs", "kw_lct"]].round(6)
        g["unit"] = "kW"
        out[lvl] = g
    return out


def le4_exclusions(s):
    """Solar PV records not counted, by month, DNO, source and reason (records, known kW)."""
    x = s[s.exclusion_reason != ""]
    g = x.assign(kw0=x.kw.fillna(0.0)).groupby(["period", "dno", "source", "exclusion_reason"], dropna=False).agg(
        records=("record_id", "size"), kw_known=("kw0", "sum")).reset_index()
    g["kw_known"] = g.kw_known.round(6)
    return g


def le4_dfes(yearly, totals_dno, start="2025-04", end="2026-03", opening_year=2024):
    """DFES 2026 rooftop <= 4 kW band (reference only) next to the Solar PV <= 4 kW series, by DNO and UKPN, regulatory year
    `opening_year + 1` (kW). No actual-versus-DFES ratio is calculated (S6)."""
    if opening_year not in yearly or opening_year + 1 not in yearly:
        return pd.DataFrame()
    o, c = yearly[opening_year]["dno"].set_index("geography"), yearly[opening_year + 1]["dno"].set_index("geography")
    t = totals_dno[(totals_dno.period >= start) & (totals_dno.period <= end) & (totals_dno.solar_series == "SOLAR_TOTAL_LE4")]
    rows = []
    for d in sorted(o.index.tolist()) + ["UKPN"]:
        pick = (lambda f: float(f.sum())) if d == "UKPN" else (lambda f: float(f[d]))
        td = t if d == "UKPN" else t[t.dno == d]
        r = {"geography": d, "dfes_scenario": "HolisticTransition (DFES 2026)", "unit": "kW",
             "dfes_opening_le4": pick(o.small_rooftop_le_4kw), "dfes_fy_flow_le4": pick(c.small_rooftop_le_4kw) - pick(o.small_rooftop_le_4kw)}
        for col in ("installs", "kw", "installs_mcs", "kw_mcs", "installs_lct", "kw_lct"):
            r[f"solar_le4_{col}"] = float(td[col].sum()) if col.startswith("kw") else int(td[col].sum())
        r["note"] = "DFES <= 4 kW rooftop band: reference only; no actual-versus-DFES ratio is calculated"
        rows.append(r)
    return pd.DataFrame(rows)


def le4_staging(stot, yearly, periods, months, start="2025-04", opening_year=2024):
    """Staging preview (not published) of the Solar PV <= 4 kW series by DNO / LA / LAEP and month from `start`, zero months kept:
    installs and kW with the MCS / LCT composition (cumulative within the regulatory year), and the DFES 2026 <= 4 kW band at the
    start / end of each regulatory year as a reference. No stock position and no actual-versus-DFES ratio. {level: frame}."""
    flow = [m for m in months if m >= start]
    pst = periods.set_index("period")
    names = ["SOLAR_TOTAL_LE4", "SOLAR_MCS_LE4", "SOLAR_LCT_ADDITIONS_LE4"]
    ry = lambda p: int(p[:4]) if int(p[5:7]) >= 4 else int(p[:4]) - 1
    out = {}
    for lvl, key in (("dno", "dno"), ("la", "lad22cd"), ("laep", "laep")):
        if opening_year in yearly:
            geos = sorted(g for g in yearly[opening_year][lvl].geography if g)
        else:
            geos = sorted(g for g in stot[lvl][key].unique() if g)
        grid = pd.MultiIndex.from_product([names, geos, flow], names=["solar_series", "geography", "period"]).to_frame(index=False)
        t = stot[lvl].rename(columns={key: "geography"})
        x = grid.merge(t[["solar_series", "geography", "period", *TOTAL_COLS]], on=["solar_series", "geography", "period"], how="left")
        x[TOTAL_COLS] = x[TOTAL_COLS].fillna(0)
        x["unit"] = "kW"
        x["regulatory_year"] = x.period.map(ry)
        for c in ("installs", "installs_mcs", "installs_lct"):
            x[f"fy_cumulative_{c}"] = x.groupby(["solar_series", "geography", "regulatory_year"])[c].cumsum()
        for c in ("kw", "kw_mcs", "kw_lct"):
            x[f"fy_cumulative_{c}"] = x.groupby(["solar_series", "geography", "regulatory_year"])[c].cumsum().round(6)
        yr = {y: a[lvl].set_index("geography")["small_rooftop_le_4kw"] for y, a in yearly.items() if "small_rooftop_le_4kw" in a[lvl]}
        if yr:
            x["dfes_opening_le4"] = x.geography.map(yr[opening_year]) if opening_year in yr else None
            x["dfes_fy_start_le4"] = [yr[r - 1].get(g) if r - 1 in yr else None for g, r in zip(x.geography, x.regulatory_year)]
            x["dfes_fy_end_le4"] = [yr[r].get(g) if r in yr else None for g, r in zip(x.geography, x.regulatory_year)]
            x["dfes_fy_flow_le4"] = pd.to_numeric(x.dfes_fy_end_le4, errors="coerce") - pd.to_numeric(x.dfes_fy_start_le4, errors="coerce")
        x["dfes_reference"] = ("DFES 2026 HolisticTransition rooftop <= 4 kW band: a reference only; no stock position or "
                               "actual-versus-DFES ratio is derived")
        x["period_status"] = x.period.map(pst["status"])
        x["period_flags"] = x.period.map(pst["flags"])
        x.insert(0, "technology", "Solar PV")
        out[lvl] = x
    return out

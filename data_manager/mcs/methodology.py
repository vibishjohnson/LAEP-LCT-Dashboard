"""
Heat Pump / Solar PV candidate methodology (Phase 19C). Nothing here is published or silently adopted.

Installations: MCS (UKPN, valid date, Apr 2024 - latest registered month) and LCT Register (UKPN by the same postcode
lookup, valid date, small-scale). Each record carries its match class from matching.classify.

Policies (all produced side by side; the choice is a user decision):
  A_MCS_ONLY                 observed MCS installations only
  B_MCS_PLUS_LCT_UNCONFIRMED MCS + LCT records not CONFIRMED as MCS duplicates (POSSIBLE kept as separate installations)
  C_MCS_PLUS_LCT_DISTINCT    MCS + LCT records with no MCS partner at all (POSSIBLE treated as duplicates)
LCT records count only with status in matching.RULES["lct_counted_status"]; solar >= 1 MW never counts here (ECR).
For a matched pair MCS is the preferred record; the LCT Key is retained in match_pairs.csv.
Approved by user 2026-12-08: D2 heat pump repeat notifications (same MPAN, installation date and rating) count once, never zero -
de-duplicated only among rows that would otherwise be counted, removed before matching and counting (matching.repeat_notifications);
D3 MCS_IMPORT register rows never count as LCT additions in any policy (matching.RULES["mcs_import_counted"] = False) and are
removed before the policy matching (diagnostic pass for their match rate); D4 FY 2025/26 heat pump figures are labelled
PROVISIONAL in review builds.
Approved by user 2026-12-10: the dashboard Solar PV series no longer uses these policies - it is MCS <= 4 kW + LCT additions
<= 4 kW with MPAN de-duplication (connection.py, decision 7); the Solar PV policy totals here remain as diagnostics.

Modelled stock = local DFES opening (2025-03, LSOA-level, scenario HolisticTransition) + cumulative installations
from 2025-04, built per LSOA and aggregated, only where the LSOA opening is AVAILABLE. It is labelled modelled,
never mixed with observed counts, and never replaced by Network/DNO totals.
"""
import pandas as pd

from . import contract as K
from . import dfes as D
from . import matching as M

POLICIES = {
    "A_MCS_ONLY": "MCS only",
    "B_MCS_PLUS_LCT_UNCONFIRMED": "MCS + LCT not confirmed as duplicates (possible matches kept)",
    "C_MCS_PLUS_LCT_DISTINCT": "MCS + LCT with no MCS partner (possible matches removed)",
}
LEVELS = {"dno": ["dno"], "la": ["lad22cd"], "laep": ["laep"], "lsoa": ["lsoa21cd", "dno", "lad22cd", "laep"]}
STOCK_START = "2025-04"
LCT_LAG_DAYS = 60
SENSITIVITY_WINDOWS = (30, 90, 183)

# The configuration proposed for methodology sign-off (Phase 19D). It selects one policy for the staging preview
# (recommended_*_monthly.csv); every policy and window is still produced, and nothing is published from here.
RECOMMENDED = {
    "status": "PROPOSED - awaiting methodology sign-off (not a publication authorisation)",
    "policy": "B_MCS_PLUS_LCT_UNCONFIRMED",
    "preferred_record": "MCS for CONFIRMED pairs; LCT Key kept in match_pairs.csv",
    "uncertain_matches": "POSSIBLE pairs counted under B, identifiable in match_pairs.csv; B - C quantifies them",
    "window_days": M.RULES["window_days"],
    "lct_counted_status": list(M.RULES["lct_counted_status"]),
    "heat_pump_actuals": "all heat pumps (domestic + commercial); domestic / hybrid selectors forecast-only",
    "heat_pump_opening": "DFES 2026 LSOA openings aggregated locally; blank-parameter LSOAs UNAVAILABLE (never imputed)",
    "solar_series": "Solar PV (approved by user 2026-12-10) = MCS installations <= 4 kW + LCT Register Connected installations <= 4 kW "
                    "whose valid MPAN has no MCS solar record in any registered month and that are not a Policy B POSSIBLE match "
                    "(postcode, <= 183 days, capacity) to an MCS solar record with an unusable MPAN, one-to-one (fallback b, approved by "
                    "user 2026-12-14); kW; above 4 kW / unknown capacity excluded and counted",
    "solar_dfes": "DFES 2026 HolisticTransition <=4 kW rooftop band only, as a reference (no accuracy percentage); kW, MW = kW / 1000",
    "solar_connection": "Diagnostic only (not used for the Solar PV series since 2026-12-10): G98 = single-phase <= 3.68 kW / "
                        "three-phase <= 11.04 kW aggregate LCT notification rating, G99 above; UNKNOWN otherwise (MCS notify declaration "
                        "is a sensitivity only); never from the MCS capacity",
    "postcode_supplement": "ONS PCD_OA21 May 2025 exact postcodes, only where the current lookup has no entry",
    "utility_scale_solar": "ECR connected sites >= 1 MW, separate series; LCT >= 1 MW never small-scale",
    "periods": "PROVISIONAL months flagged with reasons (periods.csv), incl. December 2025 unusable MCS MPANs",
    "heat_pump_repeat_notifications": "D2 (approved 2026-12-08): LCT Heat Pump rows with the same MPAN, installation date and rating "
                                      "counted once, never zero: de-duplicated only among rows that would otherwise be counted "
                                      "(Connected, UKPN, valid date, not MCS_IMPORT), first such row in register order kept, removed before matching",
    "mcs_import_rows": "D3 (approved 2026-12-08): LCT MCS_IMPORT rows excluded from LCT additions in every policy (Heat Pump and "
                       "Solar PV) and removed before the policy matching; their MCS match rate (separate diagnostic pass) is informational",
    "heat_pump_fy_2025_26": "D4 (approved 2026-12-08): PROVISIONAL - FY 2025/26 heat pump additions may change as later MCS months "
                            "confirm LCT Register records as MCS duplicates",
}


def installations(mcs_c, lct_c, months, rules=M.RULES):
    """Unified table with provenance and per-policy inclusion flags."""
    m = mcs_c[(mcs_c.scope_status == "UKPN") & (mcs_c.date_status == "VALID") & mcs_c.period.isin(months)].copy()
    l = lct_c[(lct_c.scope_status == "UKPN") & (lct_c.date_status == "VALID") & lct_c.period.isin(months)].copy()
    l["utility_scale"] = l.capacity_status == "UTILITY_SCALE"
    l["counted_status"] = l.status.isin(rules["lct_counted_status"])
    # D3 (approved 2026-12-08): MCS_IMPORT register rows are copies of MCS certificates, never counted as LCT additions
    l["mcs_import"] = l["mcs_import"].astype(bool) if "mcs_import" in l else False
    m["utility_scale"] = False
    m["mcs_import"] = False
    m["counted_status"] = True
    m["A_MCS_ONLY"] = m["B_MCS_PLUS_LCT_UNCONFIRMED"] = m["C_MCS_PLUS_LCT_DISTINCT"] = True
    small = l.counted_status & ~l.utility_scale
    if not rules.get("mcs_import_counted", True):
        small = small & ~l.mcs_import
    l["A_MCS_ONLY"] = False
    l["B_MCS_PLUS_LCT_UNCONFIRMED"] = small & (l.match_class != "CONFIRMED")
    l["C_MCS_PLUS_LCT_DISTINCT"] = small & (l.match_class == "DISTINCT")
    cols = ["source", "record_id", "technology", "technology_raw", "status", "domestic", "date", "period", "postcode", "lsoa21cd",
            "dno", "lad22cd", "laep", "mpan_status", "kw", "capacity_status", "match_class", "partner", "utility_scale", "counted_status",
            "mcs_import", *POLICIES]
    m["kw"] = pd.to_numeric(m.kw, errors="coerce")
    l["kw"] = pd.to_numeric(l.kw, errors="coerce")
    return pd.concat([m.reindex(columns=cols), l.reindex(columns=cols)], ignore_index=True)


def policy_totals(inst, levels=None):
    """{level: frame} with one row per policy x period x technology x geography."""
    out = {}
    for lvl, keys in LEVELS.items():
        if levels and lvl not in levels:
            continue
        frames = []
        for p in POLICIES:
            x = inst[inst[p].astype(bool)]
            if lvl == "laep":
                x = x[x.laep != ""]
            x = x.assign(known=x.kw.notna(), kw0=x.kw.fillna(0.0), lct_possible=(x.source == "LCT") & (x.match_class == "POSSIBLE"),
                         lct_distinct=(x.source == "LCT") & (x.match_class == "DISTINCT"), mcs=x.source == "MCS")
            g = x.groupby(["period", "technology", *keys], sort=True).agg(
                installs=("record_id", "size"), kw_known=("kw0", "sum"), installs_capacity_unknown=("known", lambda s: int((~s).sum())),
                from_mcs=("mcs", "sum"), from_lct_possible=("lct_possible", "sum"), from_lct_distinct=("lct_distinct", "sum"),
                domestic_installs=("domestic", "sum")).reset_index()
            g.insert(0, "policy", p)
            g["kw_known"] = g.kw_known.round(6)
            frames.append(g)
        out[lvl] = pd.concat(frames, ignore_index=True)
    return out


def reconcile(totals):
    """QA rows: LSOA = LA = DNO and LAEP = sum of its LAs, per policy, month and technology (installs and kW)."""
    qa = []
    t = lambda lvl: totals[lvl].groupby(["policy", "period", "technology"])[["installs", "kw_known"]].sum()
    d, la, ls = t("dno"), t("la"), t("lsoa")
    for name, a in (("lsoa", ls), ("la", la)):
        ok = a.index.equals(d.index) and (a.installs == d.installs).all() and ((a.kw_known - d.kw_known).abs() < 1e-6).all()
        qa.append((f"policy_{name}_equals_dno", bool(ok), f"every policy, month and technology: {name.upper()} totals = DNO totals (installs, kW)"))
    lsoa = totals["lsoa"]
    via = lsoa[lsoa.laep != ""].groupby(["policy", "period", "technology", "laep"]).installs.sum()
    lp = totals["laep"].set_index(["policy", "period", "technology", "laep"]).installs
    qa.append(("policy_laep_equals_sum_of_lsoas", bool(via.sort_index().equals(lp.sort_index())), "each LAEP = sum of its LSOAs for every policy"))
    return qa


def stock(inst, opening_lsoa, technology, months, measure):
    """Monthly modelled stock per LSOA-available geography for each policy. measure: 'installs' (count) or 'kw'."""
    avail = opening_lsoa[opening_lsoa.status == "AVAILABLE"].set_index("LSOA21CD")
    flow_months = [m for m in months if m >= STOCK_START]
    rows = []
    for p in POLICIES:
        x = inst[inst[p].astype(bool) & (inst.technology == technology) & inst.period.isin(flow_months)]
        val = x.kw.fillna(0.0) if measure == "kw" else pd.Series(1.0, index=x.index)
        f = x.assign(v=val).groupby(["lsoa21cd", "period"]).v.sum()
        unavailable_flow = x[~x.lsoa21cd.isin(avail.index)].groupby("period").size()
        for lvl, key in (("la", "lad22cd"), ("laep", "laep"), ("dno", "dno")):
            geo_of = avail[key]
            cum = 0
            base = avail.groupby(key).opening.sum()
            if lvl == "laep":
                base = base.drop(index="", errors="ignore")
            flow = f.reset_index()
            flow = flow[flow.lsoa21cd.isin(avail.index)]
            flow["g"] = flow.lsoa21cd.map(geo_of)
            fg = flow.groupby(["g", "period"]).v.sum()
            for gcode, op in base.items():
                c = 0.0
                rows.append({"policy": p, "technology": technology, "level": lvl, "geography": gcode, "period": "2025-03",
                             "opening": op, "flow": 0.0, "cumulative_flow": 0.0, "modelled_stock": op})
                for mth in flow_months:
                    v = float(fg.get((gcode, mth), 0.0))
                    c += v
                    rows.append({"policy": p, "technology": technology, "level": lvl, "geography": gcode, "period": mth,
                                 "opening": op, "flow": v, "cumulative_flow": c, "modelled_stock": op + c})
        for mth in flow_months:
            rows.append({"policy": p, "technology": technology, "level": "not_modelled", "geography": "LSOAs without DFES opening",
                         "period": mth, "opening": None, "flow": float(unavailable_flow.get(mth, 0)), "cumulative_flow": None, "modelled_stock": None})
    out = pd.DataFrame(rows)
    out["measure"] = "installations" if measure == "installs" else "kW"
    return out


def period_flags(months, cov, mcs_c, lct_vintage, first_month, rules=M.RULES):
    import datetime as dt
    rows = []
    vint = dt.date.fromisoformat(lct_vintage) if lct_vintage else None
    for m in months:
        y, mo = int(m[:4]), int(m[5:])
        end = (dt.date(y + (mo == 12), mo % 12 + 1, 1) - dt.timedelta(days=1))
        f = []
        if m == months[-1]:
            f.append("LATEST_MCS_MONTH")
        c = cov[cov.month == m]
        if len(c) and c.status.iloc[0] != "COVERED":
            f.append(c.status.iloc[0])
        x = mcs_c[(mcs_c.period == m) & (mcs_c.scope_status == "UKPN")]
        if len(x) and (x.mpan_status != "VALID").mean() > 0.5:
            f.append("MCS_MPAN_UNUSABLE")
        if vint is None or end > vint - dt.timedelta(days=LCT_LAG_DAYS):
            f.append("LCT_REPORTING_LAG")
        start = dt.date(y, mo, 1)
        f0 = dt.date.fromisoformat(first_month + "-01")
        if (start - f0).days < rules["window_days"]:
            f.append("LCT_MATCH_EDGE")
        rows.append({"period": m, "status": "PROVISIONAL" if f else "COMPLETE", "flags": ";".join(f)})
    return pd.DataFrame(rows)


def published_comparison(totals_dno, pub):
    t = totals_dno.groupby(["policy", "period", "technology"])[["installs", "kw_known"]].sum().reset_index()
    w = t.pivot_table(index=["period", "technology"], columns="policy", values=["installs", "kw_known"]).round(3)
    w.columns = [f"{a}_{b}" for a, b in w.columns]
    w = w.reset_index()
    if len(pub):
        p = pub[pub.tech_type.isin(K.CANDIDATE_TECHNOLOGIES)].groupby(["period", "tech_type"])[["actual_install_count", "actual_total_kw"]].sum(min_count=1)
        p = p.reset_index().rename(columns={"tech_type": "technology", "actual_install_count": "published_installs", "actual_total_kw": "published_kw"})
        w = w.merge(p, on=["period", "technology"], how="left")
    return w


def window_sensitivity(mcs_f, lct, months, windows=SENSITIVITY_WINDOWS, rules=M.RULES, known=None):
    """Matching re-run with each window: ({level: policy totals with window_days}, match classes by month and DNO).
    known: {window: (installations, totals)} already computed, so the candidate's own window is not classified twice."""
    known = known or {}
    levels = ("dno", "la", "laep")
    tot, cls = {lvl: [] for lvl in levels}, []
    for w in windows:
        if w in known:
            inst, t = known[w]
        else:
            r = {**rules, "window_days": w}
            mc, lc, _, _ = M.classify(mcs_f, lct, r)
            inst = installations(mc, lc, months, r)
            t = policy_totals(inst, levels)
        for lvl in levels:
            tot[lvl].append(t[lvl].assign(window_days=w))
        x = inst[(inst.source == "MCS") | (inst.counted_status.astype(bool) & ~inst.utility_scale.astype(bool))]
        c = x.assign(kw0=x.kw.fillna(0.0)).groupby(["period", "technology", "dno", "source", "match_class"]).agg(
            records=("record_id", "size"), kw_known=("kw0", "sum")).reset_index()
        cls.append(c.assign(window_days=w, kw_known=c.kw_known.round(6)))
    out = {}
    for lvl, v in tot.items():
        df = pd.concat(v, ignore_index=True)
        out[lvl] = df[["window_days", *[c for c in df.columns if c != "window_days"]]]
    return out, pd.concat(cls, ignore_index=True)


GAP_BANDS = ((0, 7, "0-7"), (8, 30, "8-30"), (31, 90, "31-90"), (91, 183, "91-183"), (184, 366, "184-366"), (367, None, ">366"))


def gap_band_evidence(mcs, lct, rules=M.RULES):
    """Same technology + valid MPAN + postcode: MCS-LCT pairs per date-gap band (density per day and capacity agreement),
    next to repeat MCS installations at the same MPAN in the same band (the background of genuine second installations)."""
    cols = ["record_id", "technology", "mpan", "postcode", "date", "kw"]
    m = mcs[mcs.mpan_status == "VALID"][cols]
    l = lct[(lct.date_status == "VALID") & (lct.mpan != "")][cols]
    p = m.merge(l, on=["technology", "mpan", "postcode"], suffixes=("_m", "_l"))
    p["gap"] = (pd.to_datetime(p.date_m) - pd.to_datetime(p.date_l)).dt.days.abs()
    p["ratio"] = pd.to_numeric(p.kw_l, errors="coerce") / pd.to_numeric(p.kw_m, errors="coerce")
    rep = m.sort_values(["technology", "mpan", "date", "record_id"])
    rep = rep.assign(prev=rep.groupby(["technology", "mpan"]).date.shift())
    rep = rep[rep.prev.notna()]
    rep = rep.assign(gap=(pd.to_datetime(rep.date) - pd.to_datetime(rep.prev)).dt.days.abs())
    lo_b, hi_b = rules["capacity_ratio_bounds"]
    rows = []
    for t in sorted(set(m.technology)):
        for lo, hi, name in GAP_BANDS:
            band = lambda d: d[(d.technology == t) & (d.gap >= lo) & ((d.gap <= hi) if hi is not None else True)]
            s, r = band(p), band(rep)
            ratio = s.ratio[s.ratio.notna() & (s.ratio > 0) & (s.ratio != float("inf"))]
            rows.append({"technology": t, "gap_band_days": name, "mcs_lct_pairs": len(s),
                         "pairs_per_day": round(len(s) / (hi - lo + 1), 2) if hi is not None else None,
                         "median_capacity_ratio_lct_to_mcs": round(float(ratio.median()), 3) if len(ratio) else None,
                         "share_ratio_0_8_to_1_25": round(float(ratio.between(0.8, 1.25).mean()), 3) if len(ratio) else None,
                         "share_ratio_within_bounds": round(float(ratio.between(lo_b, hi_b).mean()), 3) if len(ratio) else None,
                         "capacity_used_as_evidence": bool(rules["capacity_evidence"].get(t)),
                         "mcs_repeat_installations_same_mpan": len(r),
                         "in_confirm_window": hi is not None and hi <= rules["window_days"]})
    return pd.DataFrame(rows)


def premises_siblings(inst, lct, policy):
    """LCT records counted under `policy` that share technology, MPAN and postcode with another LCT record CONFIRMED as
    an MCS duplicate: either a second unit at the premises or a repeated register entry. Reported, never removed."""
    keys = ["period", "technology", "dno", "lad22cd", "laep"]
    cols = [*keys, "lct_records", "sibling_same_day", "sibling_same_day_same_rating", "kw_known"]
    b = inst[(inst.source == "LCT") & inst[policy].astype(bool)][["record_id", *keys, "kw"]]
    l = lct[["record_id", "technology", "mpan", "postcode", "date", "kw"]]
    b = b.merge(l[["record_id", "mpan", "postcode", "date"]], on="record_id")
    b = b[b.mpan != ""]
    conf = l[l.record_id.isin(set(inst.record_id[(inst.source == "LCT") & (inst.match_class == "CONFIRMED")]))]
    j = b.merge(conf, on=["technology", "mpan", "postcode"], suffixes=("", "_s"))
    if not len(j):
        return pd.DataFrame(columns=cols)
    j["gap"] = (pd.to_datetime(j.date) - pd.to_datetime(j.date_s)).dt.days.abs()
    j = j.sort_values(["record_id", "gap", "record_id_s"]).drop_duplicates("record_id")
    j["same_day"] = j.gap == 0
    j["same_day_same_rating"] = j.same_day & (pd.to_numeric(j.kw, errors="coerce").round(3) == pd.to_numeric(j.kw_s, errors="coerce").round(3))
    g = j.assign(kw0=pd.to_numeric(j.kw, errors="coerce").fillna(0.0)).groupby(keys).agg(
        lct_records=("record_id", "size"), sibling_same_day=("same_day", "sum"),
        sibling_same_day_same_rating=("same_day_same_rating", "sum"), kw_known=("kw0", "sum")).reset_index()
    return g[cols]


def regulatory_year(period):
    """'2025-04' .. '2026-03' -> 2025 (DFES regulatory year 2025 = April 2025 - March 2026)."""
    y, m = int(period[:4]), int(period[5:7])
    return y if m >= 4 else y - 1


def recommended_series(totals, stock_frames, openings, yearly, periods, policy, months):
    """Staging preview of the dashboard-facing series for the proposed policy (never published from here): every UKPN
    geography and month from STOCK_START, zero months kept. Per month: installations / known kW, cumulative within the
    regulatory (financial) year, the local DFES stock at the start and end of that year and the benchmark flow
    (end - start; None when the workbook has no such year), the 2025-03 opening and modelled stock, and the period
    status. yearly: {technology: {DFES year: {level: aggregate}}}. {level: frame}."""
    flow_months = [m for m in months if m >= STOCK_START]
    pst = periods.set_index("period")
    out = {}
    for lvl, key in (("dno", "dno"), ("la", "lad22cd"), ("laep", "laep")):
        frames = []
        for tech, measure in (("Heat Pump", "installations"), ("Solar PV", "kW")):
            op = openings.get(tech, {}).get(lvl)
            geos = sorted(g for g in (op.geography if op is not None else totals[lvl][key].unique()) if g)
            grid = pd.MultiIndex.from_product([geos, flow_months], names=["geography", "period"]).to_frame(index=False)
            t = totals[lvl][(totals[lvl].policy == policy) & (totals[lvl].technology == tech)].rename(columns={key: "geography"})
            x = grid.merge(t[["period", "geography", "installs", "kw_known", "installs_capacity_unknown", "from_mcs",
                              "from_lct_possible", "from_lct_distinct"]], on=["period", "geography"], how="left").fillna(0)
            x["regulatory_year"] = x.period.map(regulatory_year)
            x["fy_cumulative_installs"] = x.groupby(["geography", "regulatory_year"]).installs.cumsum()
            x["fy_cumulative_kw_known"] = x.groupby(["geography", "regulatory_year"]).kw_known.cumsum().round(6)
            if op is not None:
                o = op.set_index("geography")
                x["dfes_opening"] = x.geography.map(o.opening_available)
                x["dfes_opening_status"] = x.geography.map(o.status)
                x["dfes_opening_lsoas_unavailable"] = x.geography.map(o.lsoas_unavailable)
            yr = {y: a[lvl].set_index("geography").opening_available for y, a in yearly.get(tech, {}).items()}
            if yr:
                x["dfes_fy_start"] = [yr[ry - 1].get(g) if ry - 1 in yr else None for g, ry in zip(x.geography, x.regulatory_year)]
                x["dfes_fy_end"] = [yr[ry].get(g) if ry in yr else None for g, ry in zip(x.geography, x.regulatory_year)]
                x["dfes_fy_benchmark_flow"] = pd.to_numeric(x.dfes_fy_end, errors="coerce") - pd.to_numeric(x.dfes_fy_start, errors="coerce")
            s = stock_frames.get(tech)
            if s is not None:
                s = s[(s.policy == policy) & (s.level == lvl)].set_index(["geography", "period"]).modelled_stock
                x["modelled_stock"] = [s.get((g, p)) for g, p in zip(x.geography, x.period)]
            x["period_status"] = x.period.map(pst["status"])
            x["period_flags"] = x.period.map(pst["flags"])
            x.insert(0, "technology", tech)
            x["measure"] = measure
            frames.append(x)
        out[lvl] = pd.concat(frames, ignore_index=True).assign(policy=policy)
    return out

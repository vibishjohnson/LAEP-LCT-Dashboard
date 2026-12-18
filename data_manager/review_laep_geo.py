"""
LAEP geography consistency for review builds (dashboard updates; approved by the user 2026-12-17, Review v1.10). Read only: nothing
outside the build folder is written except a cache file under review_build/cache.

Question: are the actuals and the forecasts of every LAEP aggregated over the SAME LSOA list?

Authoritative LSOA -> LAEP list (one list for every series):
  the UKPN LSOAs of lookups/LSOA to DNO.csv (Majority Licence area EPN / LPN / SPN; 11,023 LSOAs), with the LAEP of the LSOA's
  LAD22CD in lookups/LA-LAEP lookup.csv. Why: it is the LSOA list on which the forecasts are defined (every DFES 2026 workbook carries
  exactly these LSOAs) and the list of the C1 EV LSOA output and of the MCS / charger candidates. The DFES 2026 workbooks carry NO LAEP
  column (despite "w-LAEP" in some file names), so the LA-LAEP lookup is the only LAEP source.

Series and the LSOA -> LAEP mapping each one is aggregated with:
  EV actual           C1 LSOA output (its own LAEP column = integration geography_lookup.csv)
  HP / Solar / chargers  candidates staged with data_manager.mcs geography (= the authoritative list by construction)
  DFES 2026 (EV, HP)  integration geography_lookup.csv (forecast files) - the review's DFES LSOA extract (ED3) is summed on the
                      authoritative list and compared with the forecast files' LAEP anchors
  HT / HTB (NESO)     integration geography_lookup.csv: the NESO spatial universe, which also maps 66 "HT-only boundary" LSOAs (majority
                      licence area outside UKPN) to their LAD - 26 of them to an LAEP (Hounslow 10, West London 16) - and has no rows for
                      some authoritative LSOAs. The NESO LSOA forecast files (outside the repository, located through
                      integration_runner/local_paths.json) are read, when available, to show that the boundary LSOAs carry no forecast in
                      any year and that the LAEP anchors re-aggregated over the authoritative list equal the published ones.

A LAEP is "consistent" when every LSOA that carries a value for any series lies on the authoritative list with the same LAEP and every
series re-aggregated over that list equals the embedded LAEP figures. LSOAs that a forecast simply does not cover (no rows: the forecast
allocates nothing there) are reported as a coverage note, not as a different list. A LAEP that is not consistent (or cannot be checked)
is returned in `excluded` with a reason; the accuracy overview leaves it out of the counts.
"""
import hashlib
import io
import json
import os

import pandas as pd

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INT = "project/output_processed/integration"
GEOGRAPHY_LOOKUP = f"{INT}/geography_lookup.csv"
TOL = 1e-6                       # relative tolerance of the re-aggregation checks (float sums in a different order)
REASON_DIFFERS = "forecast and actual LSOA lists differ for this LAEP"
REASON_UNVERIFIED = "forecast and actual LSOA lists could not be confirmed for this LAEP"
NESO_KEYS = (("EV", "HolisticTransition", "Lct_BB001", "BEV"), ("EV", "HolisticTransition", "Lct_BB002", "PHEV"),
             ("EV", "HolisticTransitionBasic", "Lct_BB001", "BEV"), ("EV", "HolisticTransitionBasic", "Lct_BB002", "PHEV"),
             ("HP", "HolisticTransition", "Lct_BB005", "Lct_BB005"), ("HP", "HolisticTransition", "Lct_BB006", "Lct_BB006"),
             ("HP", "HolisticTransitionBasic", "Lct_BB005", "Lct_BB005"), ("HP", "HolisticTransitionBasic", "Lct_BB006", "Lct_BB006"))


def _sha_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def authoritative(geo):
    """{LSOA21CD: LAEP or ''} for every UKPN LSOA of the shared lookup (data_manager.mcs geography: LSOA to DNO.csv majority licence
    area EPN / LPN / SPN; LAD22CD -> LA-LAEP lookup)."""
    return {c: geo.lad_laep.get(geo.lsoa[c][1], "") for c in geo.ukpn_lsoas}


def neso_paths(repo=REPO):
    """{key: path} of the NESO HT / HTB LSOA forecast files used by the forecast integration (integration_runner/local_paths.json:
    operational_runner_dir/../ht_ukpn_final_outputs for EV, hp_project/hp_ht_ukpn_final_outputs for heat pumps); {} when not configured."""
    try:
        lp = json.load(open(os.path.join(repo, "integration_runner", "local_paths.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    ev_root = os.path.join(os.path.dirname(lp.get("operational_runner_dir") or ""), "ht_ukpn_final_outputs") if lp.get("operational_runner_dir") else None
    hp_root = os.path.join(lp["hp_project"], "hp_ht_ukpn_final_outputs") if lp.get("hp_project") else None
    out = {}
    for k in NESO_KEYS:
        root = ev_root if k[0] == "EV" else hp_root
        if root:
            out[k] = os.path.join(root, k[1], f"{k[2]}_lsoa_forecast.csv")
    return out


def neso_lsoa_values(paths, cache_dir=None):
    """{key: DataFrame[LSOA21CD, year, forecast_value]} summed per LSOA and year, or None when a file is missing. Cached (per file
    SHA-256) under cache_dir as parquet-free CSV."""
    out, info = {}, {}
    for k, p in paths.items():
        if not os.path.exists(p):
            return None, {"missing": p}
        sha = _sha_file(p)
        info["|".join(k)] = {"path": p, "sha256": sha}
        cache = os.path.join(cache_dir, f"neso_lsoa_{sha[:16]}.csv") if cache_dir else None
        if cache and os.path.exists(cache):
            df = pd.read_csv(cache, dtype={"LSOA21CD": str})
        else:
            df = pd.read_csv(p, usecols=["LSOA21CD", "year", "forecast_value"], dtype={"LSOA21CD": str})
            df = df.groupby(["LSOA21CD", "year"], as_index=False).forecast_value.sum()
            if cache:
                os.makedirs(cache_dir, exist_ok=True)
                df.to_csv(cache, index=False)
        out[k] = df
    return out, info


def _rel(a, b):
    return abs(a - b) / max(1.0, abs(b))


def _laep_frame(data, geo_col="LAEP"):
    return pd.read_csv(io.BytesIO(data), dtype={geo_col: str, "period": str}, low_memory=False)


def check(geo, files_pre, files, sens, lt, c1_lsoa_path, split_dir, geography_lookup_path=None, neso=None, cache_dir=None, latest=None):
    """Per-LAEP LSOA-list comparison and re-aggregation checks. files_pre = embedded files before the bus / HGV exclusion, files = after.
    sens = review_forecasts.ed3_sensitivities output (DFES LSOA values summed on the authoritative list), lt = annual anchors of the
    forecast files (review_forecasts.annual_anchors). neso = neso_paths() result ({} / None: not checked).
    Returns {"rows": [...], "excluded": {laep: reason}, "status", "neso", "checks": {...}}."""
    from data_manager import review_ev_exclusion as EX
    from data_manager import review_forecasts as RF
    auth = authoritative(geo)
    laeps = sorted({v for v in auth.values() if v})
    gl = pd.read_csv(geography_lookup_path or os.path.join(REPO, *GEOGRAPHY_LOOKUP.split("/")), dtype=str)
    glm = dict(zip(gl.LSOA21CD, gl.LAEP.fillna("")))
    rows = {lp: {"laep": lp} for lp in laeps}
    for lp in laeps:
        A = {c for c, v in auth.items() if v == lp}
        G = {c for c, v in glm.items() if v == lp}
        rows[lp].update(authoritative_lsoas=len(A), forecast_geography_lsoas=len(G), forecast_geography_only_lsoas=len(G - A),
                        authoritative_only_lsoas=len(A - G), _A=A, _G_only=sorted(G - A))
    # ---- EV actual: C1 LSOA output (pre-exclusion) and the bus / HGV split, re-aggregated on the authoritative list
    c1 = pd.read_csv(c1_lsoa_path, usecols=["period", "LSOA21CD", "LAEP", "EV_Type", "final_estimated_stock"], dtype={"LSOA21CD": str, "period": str})
    c1["auth"] = c1.LSOA21CD.map(auth)
    c1_mis = c1[(c1.auth.isna()) | (c1.auth != c1.LAEP.fillna(""))].LSOA21CD.unique()
    pre = _laep_frame(files_pre[f"{INT}/ev_actuals_laep.csv"])
    post = _laep_frame(files[f"{INT}/ev_actuals_laep.csv"])
    agg = c1[c1.auth.fillna("") != ""].groupby(["auth", "EV_Type", "period"]).final_estimated_stock.sum()
    bt = pd.read_csv(os.path.join(split_dir, "ev_bodytype_lsoa.csv"), dtype={"LSOA21CD": str, "period": str})
    bt = bt[bt.BodyType.isin(EX.EXCLUDED)].assign(auth=lambda d: d.LSOA21CD.map(auth))
    bus = bt[bt.auth.fillna("") != ""].groupby(["auth", "Fuel", "period"]).ev_count.sum()
    ev_pre_d, ev_post_d = {}, {}
    for r in pre.itertuples():
        a = float(agg.get((r.LAEP, r.EV_Type, r.period), 0.0))
        ev_pre_d[r.LAEP] = max(ev_pre_d.get(r.LAEP, 0.0), _rel(a, float(r.value)))
    for r in post.itertuples():
        a = float(agg.get((r.LAEP, r.EV_Type, r.period), 0.0)) - float(bus.get((r.LAEP, r.EV_Type, r.period), 0.0))
        ev_post_d[r.LAEP] = max(ev_post_d.get(r.LAEP, 0.0), _rel(a, float(r.value)))
    c1_n = c1.drop_duplicates("LSOA21CD").groupby("auth").size()
    ev_latest = latest or max(post.period)
    ev_by_lsoa = c1[c1.period == ev_latest].groupby("LSOA21CD").final_estimated_stock.sum()
    # ---- Heat Pump / Solar PV / EV chargers: candidate LSOA rows (comparison LSOA file) re-aggregated on the authoritative list
    cl = pd.read_csv(io.BytesIO(files["project/output_processed/dashboard_comparison_lsoa.csv"]), dtype={"LSOA21CD": str, "period": str},
                     usecols=["period", "tech_type", "LSOA21CD", "actual_install_count"], low_memory=False)
    cl = cl[cl.tech_type.isin(["Heat Pump", "Solar PV", "EV Charger"])].assign(auth=lambda d: d.LSOA21CD.map(auth))
    cl_out = cl[cl.auth.isna()].LSOA21CD.nunique()
    cla = cl[cl.auth.fillna("") != ""].groupby(["auth", "tech_type", "period"]).actual_install_count.sum()
    cp = pd.read_csv(io.BytesIO(files["project/output_processed/dashboard_comparison_laep.csv"]), dtype={"LAEP": str, "period": str},
                     usecols=["period", "tech_type", "LAEP", "actual_install_count"], low_memory=False)
    cp = cp[cp.tech_type.isin(["Heat Pump", "Solar PV", "EV Charger"])]
    act_d = {}
    for r in cp.itertuples():
        if pd.isna(r.actual_install_count):
            continue
        a = float(cla.get((r.LAEP, r.tech_type, r.period), 0.0))
        k = (r.LAEP, r.tech_type)
        act_d[k] = max(act_d.get(k, 0.0), _rel(a, float(r.actual_install_count)))
    hpa = _laep_frame(files[f"{INT}/hp_actuals_laep.csv"])
    for r in hpa.itertuples():
        if pd.isna(r.actual_install_count):
            continue
        a = float(cla.get((r.LAEP, "Heat Pump", r.period), 0.0))
        k = (r.LAEP, "hp_actuals")
        act_d[k] = max(act_d.get(k, 0.0), _rel(a, float(r.actual_install_count)))
    hp_by_lsoa = cl[(cl.tech_type == "Heat Pump") & (cl.period >= "2025-04")].groupby("LSOA21CD").actual_install_count.sum()
    # ---- DFES 2026 (EV BEV / PHEV, heat pumps by building block): LSOA extract summed on the authoritative list vs forecast-file anchors
    dfes_d = {}
    for kind, types in (("ev", ("BEV", "PHEV")), ("hp", ("Lct_BB005", "Lct_BB006"))):
        for lp in laeps:
            s = (((sens.get(kind) or {}).get("laep") or {}).get(lp) or {}).get("dfes") or {}
            line = ((((lt.get(kind) or {}).get("laep") or {}).get(lp)) or {}).get("dfes") or {}
            worst = 0.0
            for t in types:
                if t not in s and t not in line:
                    continue
                if t not in s or t not in line:
                    worst = float("inf")
                    continue
                for i, y in enumerate(RF.ED3_YEARS):
                    r = line[t][RF.YEARS.index(y)]
                    worst = max(worst, float("inf") if r is None else _rel(s[t][i], r))
            dfes_d[(lp, kind)] = worst
    # ---- NESO HT / HTB (optional, outside the repository)
    neso_state, neso_info, neso_d, neso_bnd, neso_cov = "not configured", {}, {}, {}, {}
    if neso:
        vals, neso_info = neso_lsoa_values(neso, cache_dir)
        if vals is None:
            neso_state = "files not available"
        else:
            neso_state = "checked"
            fc = {"EV": _laep_frame(files[f"{INT}/monthly_forecast_laep.csv"]), "HP": _laep_frame(files[f"{INT}/hp_monthly_forecast_laep.csv"])}
            for k, df in vals.items():
                tech, scen, bb, typ = k
                df = df.assign(auth=df.LSOA21CD.map(auth), gl=df.LSOA21CD.map(glm).fillna(""))
                for lp in laeps:
                    only = df[(df.gl == lp) & (df.auth != lp)]
                    neso_bnd[lp] = neso_bnd.get(lp, 0) + int(only.loc[only.forecast_value != 0, "LSOA21CD"].nunique())
                    have = set(df.LSOA21CD)
                    unc = sorted(c for c in rows[lp]["_A"] if c not in have)
                    neso_cov.setdefault(lp, {})[tech] = unc
                f = fc[tech]
                tcol = "EV_Type" if tech == "EV" else "building_block_id"
                f = f[(f.forecast_source == "NESO") & (f.forecast_scenario == scen) & (f[tcol] == typ) & (f.is_anchor.astype(str).str.lower() == "true")]
                ref = {(r.LAEP, int(float(r.source_year))): float(r.value) for r in f.itertuples()}
                s = df[df.auth.fillna("") != ""].groupby(["auth", "year"]).forecast_value.sum()
                for (lp, y), v in ref.items():
                    got = float(s.get((lp, y), 0.0))
                    neso_d[(lp, tech)] = max(neso_d.get((lp, tech), 0.0), _rel(got, v))
    # ---- verdict per LAEP
    excluded, out = {}, []
    for lp in laeps:
        r = rows[lp]
        A = r.pop("_A")
        g_only = r.pop("_G_only")
        mis = sum(1 for c in c1_mis if auth.get(c) == lp or c1.loc[c1.LSOA21CD == c, "LAEP"].fillna("").iloc[0] == lp)
        r.update(c1_lsoas=int(c1_n.get(lp, 0)), c1_laep_mismatch_lsoas=mis,
                 ev_actual_reaggregation_max_rel_diff=ev_pre_d.get(lp), ev_actual_excl_bus_hgv_reaggregation_max_rel_diff=ev_post_d.get(lp),
                 hp_reaggregation_max_rel_diff=max(act_d.get((lp, "Heat Pump"), 0.0), act_d.get((lp, "hp_actuals"), 0.0)),
                 solar_reaggregation_max_rel_diff=act_d.get((lp, "Solar PV")), chargers_reaggregation_max_rel_diff=act_d.get((lp, "EV Charger")),
                 dfes_ev_reaggregation_max_rel_diff=dfes_d.get((lp, "ev")), dfes_hp_reaggregation_max_rel_diff=dfes_d.get((lp, "hp")),
                 neso_state=neso_state)
        if neso_state == "checked":
            ue, uh = neso_cov.get(lp, {}).get("EV", []), neso_cov.get(lp, {}).get("HP", [])
            tot_ev = float(sum(ev_by_lsoa.get(c, 0.0) for c in A))
            tot_hp = float(sum(hp_by_lsoa.get(c, 0.0) for c in A))
            r.update(neso_boundary_lsoas_with_values=neso_bnd.get(lp, 0),
                     neso_ev_lsoas=len(A) - len(ue), neso_hp_lsoas=len(A) - len(uh), neso_uncovered_lsoas_ev=ue, neso_uncovered_lsoas_hp=uh,
                     neso_uncovered_ev_actual_share=(sum(ev_by_lsoa.get(c, 0.0) for c in ue) / tot_ev) if tot_ev else None,
                     neso_uncovered_hp_installs_share=(sum(hp_by_lsoa.get(c, 0.0) for c in uh) / tot_hp) if tot_hp else None,
                     neso_ev_reaggregation_max_rel_diff=neso_d.get((lp, "EV")), neso_hp_reaggregation_max_rel_diff=neso_d.get((lp, "HP")))
        diffs = [v for k, v in r.items() if k.endswith("max_rel_diff") and v is not None]
        values_same = all(v <= TOL for v in diffs)
        if mis or not values_same or (neso_state == "checked" and r.get("neso_boundary_lsoas_with_values")):
            verdict = "differs"
            excluded[lp] = REASON_DIFFERS
        elif g_only and neso_state != "checked":
            verdict = "unverified"
            excluded[lp] = REASON_UNVERIFIED
        else:
            verdict = "same list" + (" (forecast geography also names LSOAs outside UKPN that carry no forecast)" if g_only else "")
        r.update(forecast_geography_only_lsoa_codes=g_only, verdict=verdict)
        out.append(r)
    return {"rows": out, "excluded": excluded, "neso": {"state": neso_state, "files": neso_info},
            "authoritative": {"lsoas": len(auth), "lsoas_with_laep": sum(1 for v in auth.values() if v),
                              "definition": "lookups/LSOA to DNO.csv majority licence area EPN / LPN / SPN; LAEP from lookups/LA-LAEP lookup.csv by LAD22CD"},
            "c1_lsoas_outside_or_remapped": int(len(c1_mis)), "candidate_lsoas_outside_list": int(cl_out), "tolerance_rel": TOL,
            "status": "consistent" if not excluded else "flagged"}


def _period_of_year(y):
    """Source year Y (stock at 31 March Y+1) -> 'Y+1-03'."""
    return f"{int(y) + 1}-03"


def comparable_inputs(geo, files, c1_lsoa_path, split_dir, ev_lsoa, hp_lsoa, neso_vals, opening_lsoa_path, ev_periods, hp_periods):
    """User decision 2026-12-17 (A): LAEP accuracy compares actuals and forecasts over the LSOAs where DFES, HT and HTB ALL have forecast data
    (rows in the DFES LSOA extract and in both NESO scenario files of the technology), per technology. Returns
      {"ev": {laep: {type: {"actual", "dfes", "ht", "htb": {period: value}}}}, "hp": {laep: {type: {"opening", "installs", "dfes", "ht", "htb"}}},
       "info": {"ev"|"hp": {laep: {"lsoas": n comparable, "of": n authoritative, "codes_excluded": [...]}}}}
    in the shape of review_accuracy.ev_inputs / hp_inputs (level "laep"). EV actual = C1 LSOA stock minus the split's buses / HGVs; DFES = the
    review's DFES LSOA extract (EV classes summed to BEV / PHEV; heat pumps Lct_BB005 / Lct_BB006); HT / HTB = the NESO LSOA files; heat pump
    actual = DFES 31 March 2025 opening of the candidate (hp_opening_lsoa.csv) + installations of the embedded LSOA comparison rows."""
    from data_manager import review_ev_exclusion as EX
    from data_manager import review_forecasts as RF
    auth = {c: v for c, v in authoritative(geo).items() if v}
    by_tech = {"EV": [k for k in NESO_KEYS if k[0] == "EV"], "HP": [k for k in NESO_KEYS if k[0] == "HP"]}
    neso_sets = {t: set.intersection(*[set(neso_vals[k].LSOA21CD) for k in ks]) for t, ks in by_tech.items()}
    comp = {"ev": set(auth) & set(ev_lsoa.LSOA21CD) & neso_sets["EV"], "hp": set(auth) & set(hp_lsoa.LSOA21CD) & neso_sets["HP"]}
    laeps = sorted(set(auth.values()))
    info = {t: {lp: {"lsoas": sum(1 for c in comp[t] if auth[c] == lp), "of": sum(1 for v in auth.values() if v == lp),
                     "codes_excluded": sorted(c for c, v in auth.items() if v == lp and c not in comp[t])} for lp in laeps} for t in comp}
    yc = [c for c in ev_lsoa.columns if c.startswith("y")]

    def annual(frame, keyfun, allowed):     # {(laep, type, period): value} summed over the comparable LSOAs
        f = frame[frame.LSOA21CD.isin(allowed)].assign(lp=lambda d: d.LSOA21CD.map(auth), t=lambda d: d.key.map(keyfun))
        g = f.groupby(["lp", "t"])[yc].sum()
        return {(lp, t, _period_of_year(c[1:])): float(v) for (lp, t), row in g.iterrows() for c, v in row.items()}

    def neso(keys, allowed):                # {(scenario, type, laep, period): value}
        out = {}
        for k in keys:
            d = neso_vals[k]
            d = d[d.LSOA21CD.isin(allowed)].assign(lp=lambda x: x.LSOA21CD.map(auth))
            for (lp, y), v in d.groupby(["lp", "year"]).forecast_value.sum().items():
                out[(k[1], k[3], lp, _period_of_year(y))] = float(v)
        return out
    scen = {"ht": "HolisticTransition", "htb": "HolisticTransitionBasic"}
    # ---- EV
    ev_d = annual(ev_lsoa, RF.ev_type_of, comp["ev"])
    ev_n = neso(by_tech["EV"], comp["ev"])
    c1 = pd.read_csv(c1_lsoa_path, usecols=["period", "LSOA21CD", "EV_Type", "final_estimated_stock"], dtype={"LSOA21CD": str, "period": str})
    c1 = c1[c1.LSOA21CD.isin(comp["ev"])].assign(lp=lambda d: d.LSOA21CD.map(auth))
    a = c1.groupby(["lp", "EV_Type", "period"]).final_estimated_stock.sum()
    bt = pd.read_csv(os.path.join(split_dir, "ev_bodytype_lsoa.csv"), dtype={"LSOA21CD": str, "period": str})
    bt = bt[bt.BodyType.isin(EX.EXCLUDED) & bt.LSOA21CD.isin(comp["ev"])].assign(lp=lambda d: d.LSOA21CD.map(auth))
    bh = bt.groupby(["lp", "Fuel", "period"]).ev_count.sum()
    ev_types = {"Total": ("BEV", "PHEV"), "BEV": ("BEV",), "PHEV": ("PHEV",)}
    EV = {}
    for lp in laeps:
        if not info["ev"][lp]["lsoas"]:
            continue
        for ty, ts in ev_types.items():
            act = {}
            for p in ev_periods:
                vals = [a.get((lp, t, p)) for t in ts]
                act[p] = None if any(v is None for v in vals) else float(sum(vals)) - float(sum(bh.get((lp, t, p), 0) for t in ts))
            e = {"actual": act, "dfes": {p: (None if any((lp, t, p) not in ev_d for t in ts) else sum(ev_d[(lp, t, p)] for t in ts)) for p in ev_periods}}
            for s, sc in scen.items():
                e[s] = {p: (None if any((sc, t, lp, p) not in ev_n for t in ts) else sum(ev_n[(sc, t, lp, p)] for t in ts)) for p in ev_periods}
            EV.setdefault(lp, {})[ty] = e
    # ---- heat pumps
    hp_d = annual(hp_lsoa, lambda k: k, comp["hp"])
    hp_n = neso(by_tech["HP"], comp["hp"])
    op = pd.read_csv(opening_lsoa_path, dtype={"LSOA21CD": str})
    op = op[op.LSOA21CD.isin(comp["hp"])].assign(lp=lambda d: d.LSOA21CD.map(auth))
    opening = op.groupby("lp").opening.sum()
    cl = pd.read_csv(io.BytesIO(files["project/output_processed/dashboard_comparison_lsoa.csv"]), dtype={"LSOA21CD": str, "period": str},
                     usecols=["period", "tech_type", "LSOA21CD", "actual_install_count"], low_memory=False)
    months = sorted(cl[cl.tech_type == "Heat Pump"].period.unique())
    cl = cl[(cl.tech_type == "Heat Pump") & cl.LSOA21CD.isin(comp["hp"])].assign(lp=lambda d: d.LSOA21CD.map(auth))
    inst = cl.groupby(["lp", "period"]).actual_install_count.sum()
    hp_types = {"Total": ("Lct_BB005", "Lct_BB006"), "Domestic": ("Lct_BB005",), "Hybrid": ("Lct_BB006",)}
    HP = {}
    for lp in laeps:
        if not info["hp"][lp]["lsoas"]:
            continue
        for ty, ts in hp_types.items():
            e = {"opening": float(opening.get(lp, 0.0)) if ty == "Total" else None,
                 "installs": {p: float(inst.get((lp, p), 0.0)) for p in months} if ty == "Total" else None,
                 "dfes": {p: (None if any((lp, t, p) not in hp_d for t in ts) else sum(hp_d[(lp, t, p)] for t in ts)) for p in hp_periods}}
            for s, sc in scen.items():
                e[s] = {p: (None if any((sc, t, lp, p) not in hp_n for t in ts) else sum(hp_n[(sc, t, lp, p)] for t in ts)) for p in hp_periods}
            HP.setdefault(lp, {})[ty] = e
    return {"ev": EV, "hp": HP, "info": info}


def table(rep):
    """The per-LAEP report as a flat DataFrame (lists joined) for laep_lsoa_consistency.csv."""
    df = pd.DataFrame(rep["rows"])
    for c in df.columns:
        if df[c].map(lambda v: isinstance(v, list)).any():
            df[c] = df[c].map(lambda v: " ".join(v) if isinstance(v, list) else v)
    return df

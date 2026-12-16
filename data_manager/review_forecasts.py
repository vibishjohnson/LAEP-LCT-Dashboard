"""
Long-term DFES forecast trackers and the ED3 submitted sensitivities for the offline review build (Phase 22). Review only: reads
the annual 31 March anchors of the forecast files and the DFES 2026 LSOA workbooks; writes nothing to live files.

Regulatory-year convention: source year Y = stock / installed capacity at 31 March Y+1 = end of financial year Y/Y+1
(source year 2024 -> 31 March 2025 -> FY 2024/25).

ED3 submitted sensitivities (approved by user 2026-12-15; replace the earlier 45% / two-year-delay sensitivities). Yearly totals and
factors as supplied: lookups/ed3_sensitivity_factors.csv (+ .provenance.json), source years 2025..2050 (31 March 2026 .. 31 March 2051).
  Heat Pump   S(LSOA, y, type) = HP factor(y) x DFES 2026 Holistic Transition (LSOA, y, type), type = 'Domestic heat pump' (Lct_BB005)
              and 'Domestic hybrid heat pump' (Lct_BB006) of the heating workbook; summed over UKPN LSOAs to LA, LAEP, licence area and
              UKPN Total (UKPN Total = LSOA sum, approved). QA (build-blocking): UKPN within 0.1% of the supplied total every year.
  EV          Battery-electric cars scaled, everything else as DFES (approved by user 2026-12-15, extends option (a)):
              f_eff(y) = supplied UKPN BEV-cars total(y) / sum over UKPN LSOAs of DFES 2026 Holistic Transition 'BEV Cars';
              BEV S(LSOA, y)  = f_eff(y) x DFES BEV cars(LSOA, y) + DFES BEV vans, taxis, PHVs and motorcycles (LSOA, y)
              PHEV S(LSOA, y) = DFES PHEV cars + PHEV vans (LSOA, y)  (unchanged; EV Total = BEV + PHEV)
              The vehicle classes and sheets are exactly those of the dashboard's DFES BEV / PHEV lines
              (integration_runner/dashboard_integration/anchors.py:116-122, config.py:66-76; EV_ED3_SOURCES). QA (build-blocking):
              BEV cars UKPN = supplied total (<= 0.001%); |f_eff / supplied factor - 1| <= 1% (guard against a wrong source);
              DFES BEV - S BEV = (1 - f_eff) x DFES BEV cars and S PHEV = DFES PHEV at every geography (<= 0.01).
Monthly values: 12 equal steps between the 31 March values; nothing before 31 March 2026.
"""
import os

import pandas as pd

YEARS = list(range(2024, 2051))           # source years available in every DFES 2026 file used here (to 31 March 2051)
ED3_YEARS = list(range(2025, 2051))       # ED3 sensitivity: 31 March 2026 .. 31 March 2051
ED3_MONTHS = ("2026-03", "2051-03")
ED3_FACTORS_FILE = os.path.join("lookups", "ed3_sensitivity_factors.csv")
ED3_PROVENANCE_FILE = os.path.join("lookups", "ed3_sensitivity_factors.provenance.json")
ED3_TECHS = ("HP", "BEV_CARS")
HP_ED3_PARAMS = {"Domestic heat pump": "Lct_BB005", "Domestic hybrid heat pump": "Lct_BB006"}
HP_ED3_SHEET = "Domestic Heating"
EV_CARS_WORKBOOK = os.path.join("dfes", "DFES 2026", "UKPN-electric-car-van-scenarios-LSOA UPDATED.xlsx")
EV_TAXI_PHV_WORKBOOK = os.path.join("dfes", "DFES 2026", "UKPN-electric-taxi-phv-scenarios-LSOA UPDATED.xlsx")
EV_MOTO_WORKBOOK = os.path.join("dfes", "DFES 2026", "UKPN-electric-motorcycle-scenarios-LSOA-w-LAEP UPDATED.xlsx")
# the DFES BEV / PHEV classes of the dashboard's DFES lines (integration_runner/dashboard_integration/anchors.py:116-122): (workbook, sheet,
# {workbook Parameter: key}); key prefix BEV_ / PHEV_ = EV Type. Only BEV_CARS is scaled by the ED3 factor.
EV_ED3_SOURCES = [
    (EV_CARS_WORKBOOK, "cars", {"BEV Cars": "BEV_CARS", "PHEV Cars": "PHEV_CARS"}),
    (EV_CARS_WORKBOOK, "vans", {"BEV Vans": "BEV_VANS", "PHEV Vans": "PHEV_VANS"}),
    (EV_TAXI_PHV_WORKBOOK, "Taxi", {"EV Taxis": "BEV_TAXIS"}),
    (EV_TAXI_PHV_WORKBOOK, "PHV", {"EV PHVs": "BEV_PHVS"}),
    (EV_MOTO_WORKBOOK, "motorcycles", {"EV Motorcycles": "BEV_MOTORCYCLES"}),
]
EV_SCALED_KEY = "BEV_CARS"
EV_TYPES = ("BEV", "PHEV")
HP_ED3_TOL = 0.001                        # |UKPN / supplied - 1| (0.1%)
EV_ED3_TOL = 1e-5                         # 0.001%
EV_ED3_GUARD = 0.01                       # |f_eff / supplied factor - 1| (1%)
EV_COMPOSITION_TOL = 0.01                 # vehicles: DFES BEV - S BEV = (1 - f_eff) x DFES cars; S PHEV = DFES PHEV; DFES = dashboard line


def ev_type_of(key):
    """'BEV_CARS' -> 'BEV', 'PHEV_VANS' -> 'PHEV'."""
    t = key.split("_", 1)[0]
    if t not in EV_TYPES:
        raise SensitivityError(f"unknown EV class {key}")
    return t
SERIES = {("DFES", None): "dfes", ("NESO", "HolisticTransition"): "neso_ht", ("NESO", "HolisticTransitionBasic"): "neso_htb"}
SOLAR_PARAMS = {"Solar Generation (Small rooftop <=4kW)": "le4", "Solar Generation (Large rooftop >4 kW, <=150kW)": "b4150"}


def fy_label(y):
    """Source year Y -> financial-year label 'Y/YY' (stock at 31 March Y+1)."""
    return f"{y}/{str(y + 1)[2:]}"


def regulatory_position(period):
    """'YYYY-MM' -> (calendar year of the preceding 31 March, months elapsed since it: 1 for April ... 12 for March)."""
    y, m = int(period[:4]), int(period[5:7])
    return (y, m - 3) if m >= 4 else (y - 1, m + 9)


def month_periods(first, last):
    """'YYYY-MM' periods from first to last inclusive."""
    y, m = int(first[:4]), int(first[5:7])
    out = []
    while f"{y}-{m:02d}" <= last:
        out.append(f"{y}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def monthly_from_annual(annual, first, last):
    """Monthly values from annual 31 March values {source year: value} (source year Y = 31 March Y+1): exact at every March,
    12 equal steps in between (no calendar-day weighting). Periods first..last."""
    A = {y + 1: v for y, v in annual.items()}          # calendar year of the March -> value
    out = {}
    for p in month_periods(first, last):
        if p[5:7] == "03":
            out[p] = A[int(p[:4])]
        else:
            c, n = regulatory_position(p)
            out[p] = A[c] + (A[c + 1] - A[c]) * n / 12
    return out


def ed3_monthly(annual):
    """Monthly ED3 sensitivity [31 March 2026 .. 31 March 2051] from the 26 annual values (source years 2025..2050): exact at every
    31 March, 12 equal steps in between; nothing before 31 March 2026."""
    if len(annual) != len(ED3_YEARS):
        raise ValueError(f"expected {len(ED3_YEARS)} annual values, got {len(annual)}")
    return list(monthly_from_annual(dict(zip(ED3_YEARS, annual)), *ED3_MONTHS).values())


def annual_anchors(data, geo_col, type_col):
    """Annual anchors of a monthly forecast file (bytes): {geography: {series: {type: [value per YEARS or None]}}}."""
    import io
    df = pd.read_csv(io.BytesIO(data), dtype=str, keep_default_na=False)
    a = df[df.is_anchor.str.lower() == "true"].copy()
    if not (a.period.str[5:7] == "03").all() or not (a.period.str[:4].astype(int) == a.source_year.astype(int) + 1).all():
        raise ValueError("forecast anchors are not at 31 March of source year + 1")
    a["series"] = [SERIES.get((s, None if s == "DFES" else sc)) for s, sc in zip(a.forecast_source, a.forecast_scenario)]
    if a.series.isna().any():
        raise ValueError(f"unexpected forecast series {sorted(set(zip(a.forecast_source, a.forecast_scenario)))}")
    a["v"] = pd.to_numeric(a.value)
    a["y"] = a.source_year.astype(int)
    if a.duplicated([geo_col, "series", type_col, "y"]).any():
        raise ValueError("duplicated annual anchors (scenario or type mixing)")
    out = {}
    for (g, s, t), grp in a.groupby([geo_col, "series", type_col]):
        m = dict(zip(grp.y, grp.v))
        out.setdefault(str(g), {}).setdefault(s, {})[t] = [m.get(y) for y in YEARS]
    return out


def add_total(anchors, parts=("EPN", "LPN", "SPN"), name="UKPN Total"):
    """UKPN Total as the sum of the licence areas (element-wise; None if any part is missing)."""
    tot = {}
    for s in anchors[parts[0]]:
        for t in anchors[parts[0]][s]:
            cols = [anchors[p][s][t] for p in parts]
            tot.setdefault(s, {})[t] = [None if any(c[i] is None for c in cols) else sum(c[i] for c in cols) for i in range(len(YEARS))]
    anchors[name] = tot
    return anchors


def solar_annual(path, geo, scenario="HolisticTransition", cache_dir=None, sha=None):
    """DFES 2026 rooftop PV (kW) per UKPN LSOA for both size bands, every year, from the workbook's 'Rooftop solar PV' sheet
    (cached by workbook SHA-256), aggregated by the shared lookup (majority licence area, LA, LAEP) exactly like the sealed
    candidate's openings. Returns ({level: {geography: {band: [kW per YEARS]}}}, network_level_qc)."""
    cache = os.path.join(cache_dir, f"solar_annual_{(sha or 'nosha')[:16]}.csv") if cache_dir else None
    if cache and os.path.exists(cache):
        long = pd.read_csv(cache, dtype={"LSOA21CD": str})
    else:
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            it = wb["Rooftop solar PV"].iter_rows(values_only=True)
            hdr = [str(c) for c in next(it)]
            ix = {c: hdr.index(c) for c in ("LSOA21CD", "Scenario World", "Parameter", "Unit", *map(str, YEARS))}
            rows = [[r[ix["LSOA21CD"]], SOLAR_PARAMS[r[ix["Parameter"]]], r[ix["Unit"]], *[r[ix[str(y)]] for y in YEARS]]
                    for r in it if r and r[ix["Scenario World"]] == scenario and r[ix["Parameter"]] in SOLAR_PARAMS]
        finally:
            wb.close()
        long = pd.DataFrame(rows, columns=["LSOA21CD", "band", "unit", *[f"y{y}" for y in YEARS]])
        if cache:
            os.makedirs(cache_dir, exist_ok=True)
            long.to_csv(cache, index=False)
    if set(long.unit) != {"kW"}:
        raise ValueError(f"rooftop PV unit must be kW, found {sorted(set(long.unit))}")
    if long.duplicated(["LSOA21CD", "band"]).any():
        raise ValueError("rooftop PV: duplicated LSOA / band rows")
    yc = [f"y{y}" for y in YEARS]
    long[yc] = long[yc].apply(pd.to_numeric)
    if long[yc].isna().any().any():
        raise ValueError("rooftop PV: missing values")
    long = long[long.LSOA21CD.isin(set(geo.ukpn_lsoas))].copy()
    long["dno"] = long.LSOA21CD.map(lambda c: geo.lsoa[c][0])
    long["la"] = long.LSOA21CD.map(lambda c: geo.lsoa[c][1])
    long["laep"] = long.la.map(lambda l: geo.lad_laep.get(l, ""))
    out = {}
    for lvl in ("dno", "la", "laep"):
        src = long[long[lvl] != ""]
        g = src.groupby([lvl, "band"])[yc].sum()
        for (geo_, band), row in g.iterrows():
            out.setdefault(lvl, {}).setdefault(str(geo_), {})[band] = [float(v) for v in row.values]
    tot = long.groupby("band")[yc].sum()
    out["dno"]["UKPN Total"] = {b: [float(v) for v in tot.loc[b].values] for b in tot.index}
    return out, {"lsoas": int(long.LSOA21CD.nunique())}


# ------------------------------------------------------------------ ED3 submitted sensitivities (approved by user 2026-12-15)
class SensitivityError(ValueError):
    """The ED3 sensitivity inputs or results fail a build-blocking check."""


def load_ed3_factors(path):
    """lookups/ed3_sensitivity_factors.csv -> {"HP" | "BEV_CARS": {"total": [26 values], "factor": [26 values]}} for ED3_YEARS
    (every year exactly once, positive values, no other technology)."""
    df = pd.read_csv(path, dtype={"technology": str})
    need = ["year", "technology", "ukpn_ed3_total", "scaling_factor"]
    if list(df.columns) != need:
        raise SensitivityError(f"{path}: columns must be {need}, found {list(df.columns)}")
    unknown = sorted(set(df.technology) - set(ED3_TECHS))
    if unknown:
        raise SensitivityError(f"{path}: unknown technology {unknown} (expected {list(ED3_TECHS)})")
    out = {}
    for t in ED3_TECHS:
        d = df[df.technology == t]
        yrs = [int(y) for y in d.year]
        if sorted(yrs) != ED3_YEARS:
            raise SensitivityError(f"{path}: {t} must have every year {ED3_YEARS[0]}-{ED3_YEARS[-1]} exactly once")
        d = d.set_index(pd.Index(yrs)).loc[ED3_YEARS]
        tot, fac = [float(v) for v in d.ukpn_ed3_total], [float(v) for v in d.scaling_factor]
        if not all(v > 0 for v in tot + fac):
            raise SensitivityError(f"{path}: {t} totals and factors must be positive")
        out[t] = {"total": tot, "factor": fac}
    return out


def dfes_lsoa_annual(path, sheet, params, scenario="HolisticTransition", cache_dir=None, sha=None):
    """DFES 2026 LSOA values for the `params` ({workbook Parameter: key}) of one scenario, every source year in YEARS, read from a
    workbook sheet with LSOA21CD / Scenario World / Parameter / Unit / year columns (cached by workbook SHA-256 and selection).
    Returns (DataFrame [LSOA21CD, key, y2024..y2050], scope {workbook_rows, rows_selected, lsoas}). Missing or non-numeric values,
    units other than 'Number' and duplicated LSOA / parameter rows are refused (never zero-filled)."""
    import hashlib
    import json
    sel = hashlib.sha256(json.dumps([sheet, scenario, sorted(params.items())]).encode()).hexdigest()[:8]
    cache = os.path.join(cache_dir, f"ed3_lsoa_{sha[:16]}_{sel}.csv") if cache_dir and sha else None
    yc = [f"y{y}" for y in YEARS]
    if cache and os.path.exists(cache) and os.path.exists(cache + ".json"):
        long = pd.read_csv(cache, dtype={"LSOA21CD": str, "key": str})
        scope = json.load(open(cache + ".json", encoding="utf-8"))
    else:
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            it = wb[sheet].iter_rows(values_only=True)
            ix = {}
            for i, h in enumerate(next(it)):
                if h is not None:
                    ix.setdefault(str(int(h)) if isinstance(h, (int, float)) else str(h).strip(), i)
            miss = [c for c in ("LSOA21CD", "Scenario World", "Parameter", "Unit", *map(str, YEARS)) if c not in ix]
            if miss:
                raise SensitivityError(f"{os.path.basename(path)} / {sheet}: missing columns {miss}")
            n_read, rows = 0, []
            for r in it:
                if not r or all(v is None for v in r):
                    continue
                n_read += 1
                if str(r[ix["Scenario World"]] or "").replace(" ", "") == scenario and r[ix["Parameter"]] in params:
                    rows.append([r[ix["LSOA21CD"]], params[r[ix["Parameter"]]], r[ix["Unit"]], *[r[ix[str(y)]] for y in YEARS]])
        finally:
            wb.close()
        long = pd.DataFrame(rows, columns=["LSOA21CD", "key", "unit", *yc])
        if len(long) and set(long.unit) != {"Number"}:
            raise SensitivityError(f"{os.path.basename(path)} / {sheet}: unit must be Number, found {sorted(set(map(str, long.unit)))}")
        long = long.drop(columns="unit")
        scope = {"workbook_rows": n_read, "rows_selected": len(long), "lsoas": int(long.LSOA21CD.nunique()), "sheet": sheet,
                 "scenario": scenario, "parameters": sorted(params)}
        if cache:
            os.makedirs(cache_dir, exist_ok=True)
            long.to_csv(cache, index=False)
            json.dump(scope, open(cache + ".json", "w", encoding="utf-8"), indent=1)
    vals = long[yc].apply(pd.to_numeric, errors="coerce")
    if vals.isna().any().any() or long.LSOA21CD.isna().any():
        raise SensitivityError(f"{os.path.basename(path)} / {sheet}: missing or non-numeric values in the selected rows")
    if long.duplicated(["LSOA21CD", "key"]).any():
        raise SensitivityError(f"{os.path.basename(path)} / {sheet}: duplicated LSOA / parameter rows")
    long = long.copy()
    long[yc] = vals.astype(float)
    return long, scope


def _ukpn_frame(df, geo, name, qa, ukpn):
    """UKPN LSOAs only (lookups/LSOA to DNO.csv majority licence area EPN / LPN / SPN), with licence area, LA and LAEP columns."""
    ls = set(df.LSOA21CD)
    qa["scope"][name] = {"source_lsoas": len(ls), "ukpn_lsoas": len(ls & ukpn), "excluded_non_ukpn_lsoas": len(ls - ukpn),
                         "source_rows": int(len(df)), "ukpn_rows": int(df.LSOA21CD.isin(ukpn).sum()),
                         "ukpn_lookup_lsoas_without_source_rows": len(ukpn - ls),
                         "scope_field": "lookups/LSOA to DNO.csv 'Majority Licence area' in EPN / LPN / SPN"}
    out = df[df.LSOA21CD.isin(ukpn)].copy()
    out["dno"] = out.LSOA21CD.map(lambda c: geo.lsoa[c][0])
    out["la"] = out.LSOA21CD.map(lambda c: geo.lsoa[c][1])
    out["laep"] = out.la.map(lambda l: geo.lad_laep.get(l, ""))
    return out


def _aggregate(df, cols):
    """{lvl: {geography: {key: [sum per column]}}} for licence area, LA and LAEP, plus dno 'UKPN Total' = sum of every UKPN LSOA."""
    out = {"dno": {}, "la": {}, "laep": {}}
    for lvl in ("dno", "la", "laep"):
        g = df[df[lvl] != ""].groupby([lvl, "key"])[cols].sum()
        for (geo_, k), row in g.iterrows():
            out[lvl].setdefault(str(geo_), {})[k] = [float(v) for v in row.values]
    tot = df.groupby("key")[cols].sum()
    out["dno"]["UKPN Total"] = {k: [float(v) for v in tot.loc[k].values] for k in tot.index}
    return out


def ed3_sensitivities(hp_lsoa, ev_lsoa, factors, geo, hp_no_series_la=()):
    """ED3 submitted sensitivities from the DFES 2026 Holistic Transition LSOA values (dfes_lsoa_annual) and the supplied yearly
    factors (load_ed3_factors). Returns (embedded, qa); raises SensitivityError when a build-blocking check fails.
      embedded = {"years", "fy", "months", "factors": {"hp", "bev_cars", "bev_cars_eff"},
                  "hp": {lvl: {geo: {"dfes": {bb: [26]}, "sens": {bb: [26]}}}},
                  "ev": {lvl: {geo: {"dfes": {"BEV", "PHEV", "BEV_CARS": [26]}, "sens": {"BEV", "PHEV", "BEV_CARS": [26]}}}}}
    Values are 31 March stocks for ED3_YEARS. Heat pump LAs in hp_no_series_la (no DFES 2026 series) are left out (never zero).
    EV: ev_lsoa holds the DFES classes of EV_ED3_SOURCES (keys BEV_* / PHEV_*); only BEV_CARS is scaled."""
    ukpn = set(geo.ukpn_lsoas)
    qa = {"scope": {}, "hp": {"years": {}}, "ev": {"years": {}}}
    dc, sc = [f"y{y}" for y in ED3_YEARS], [f"s{y}" for y in ED3_YEARS]
    # ---- heat pumps: factor x DFES per LSOA, year and type, then summed
    hp = _ukpn_frame(hp_lsoa, geo, "hp", qa, ukpn)
    hf = factors["HP"]["factor"]
    for d, s, f in zip(dc, sc, hf):
        hp[s] = hp[d] * f
    agg_d, agg_s = _aggregate(hp, dc), _aggregate(hp, sc)
    H = {lvl: {g: {"dfes": agg_d[lvl][g], "sens": agg_s[lvl][g]} for g in agg_s[lvl]
               if not (lvl == "la" and g in set(hp_no_series_la))} for lvl in agg_s}
    worst = 0.0
    for i, y in enumerate(ED3_YEARS):
        got, want = sum(v[i] for v in agg_s["dno"]["UKPN Total"].values()), factors["HP"]["total"][i]
        rel = got / want - 1
        worst = max(worst, abs(rel))
        qa["hp"]["years"][y] = {"dfes_lsoa_sum": sum(v[i] for v in agg_d["dno"]["UKPN Total"].values()), "factor": hf[i],
                                "ukpn_computed": got, "ukpn_supplied": want, "rel_diff": rel}
    qa["hp"]["max_abs_rel_diff"] = worst
    if worst > HP_ED3_TOL:
        bad = [y for y, r in qa["hp"]["years"].items() if abs(r["rel_diff"]) > HP_ED3_TOL]
        raise SensitivityError(f"ED3 heat pump sensitivity: the UKPN total differs from the supplied total by more than 0.1% in {bad} "
                               f"(largest {worst:.4%})")
    # ---- EV: battery-electric cars scaled by the effective factor (option (a)); other BEV classes and PHEV as DFES
    ev = _ukpn_frame(ev_lsoa, geo, "ev", qa, ukpn)
    keys = set(ev.key)
    if EV_SCALED_KEY not in keys:
        raise SensitivityError("ED3 EV sensitivity: no DFES BEV cars rows")
    ev["cls"] = ev.key.map(ev_type_of)
    missing = [t for t in EV_TYPES if t not in set(ev.cls)]
    if missing:
        raise SensitivityError(f"ED3 EV sensitivity: no DFES {missing} rows")
    cars = ev.key == EV_SCALED_KEY
    ef, f_eff = factors["BEV_CARS"]["factor"], []
    for i, (d, s, y) in enumerate(zip(dc, sc, ED3_YEARS)):
        dsum, want = float(ev.loc[cars, d].sum()), factors["BEV_CARS"]["total"][i]
        if dsum <= 0:
            raise SensitivityError(f"ED3 EV sensitivity: no DFES BEV cars in the UKPN LSOAs in {y}")
        fe = want / dsum
        f_eff.append(fe)
        ev[s] = ev[d].where(~cars, ev[d] * fe)             # per LSOA: cars x f_eff; every other class as DFES
        qa["ev"]["years"][y] = {"dfes_lsoa_sum": dsum, "supplied_factor": ef[i], "f_eff": fe, "f_eff_over_factor": fe / ef[i],
                                "dfes_x_factor": dsum * ef[i], "dfes_x_factor_rel_diff": dsum * ef[i] / want - 1, "ukpn_supplied": want}
    guard = {y: r for y, r in qa["ev"]["years"].items() if abs(r["f_eff_over_factor"] - 1) > EV_ED3_GUARD}
    qa["ev"]["max_abs_f_eff_deviation"] = max(abs(r["f_eff_over_factor"] - 1) for r in qa["ev"]["years"].values())
    if guard:
        raise SensitivityError(f"ED3 EV sensitivity: the effective factor differs from the supplied factor by more than 1% in {sorted(guard)} "
                               f"(largest {qa['ev']['max_abs_f_eff_deviation']:.3%}) - wrong source?")
    # LSOA values per EV Type (BEV = cars + other BEV classes; PHEV), then summed to every level; the cars component kept alongside
    by_cls = ev.groupby(["LSOA21CD", "dno", "la", "laep", "cls"], as_index=False)[dc + sc].sum().rename(columns={"cls": "key"})
    car_rows = ev[cars][["LSOA21CD", "dno", "la", "laep", *dc, *sc]].assign(key=EV_SCALED_KEY)
    both = pd.concat([by_cls, car_rows], ignore_index=True)
    agg_d, agg_s = _aggregate(both, dc), _aggregate(both, sc)
    E = {lvl: {g: {"dfes": agg_d[lvl][g], "sens": agg_s[lvl][g]} for g in agg_s[lvl]} for lvl in agg_s}
    worst, comp = 0.0, 0.0
    for lvl in E:
        for g, e in E[lvl].items():
            if not {"BEV", "PHEV", EV_SCALED_KEY} <= set(e["dfes"]):
                raise SensitivityError(f"ED3 EV sensitivity: {lvl} {g} lacks a BEV, PHEV or BEV cars series (never zero-filled)")
            for i in range(len(ED3_YEARS)):
                want_red = (1 - f_eff[i]) * e["dfes"][EV_SCALED_KEY][i]
                comp = max(comp, abs((e["dfes"]["BEV"][i] - e["sens"]["BEV"][i]) - want_red), abs(e["sens"]["PHEV"][i] - e["dfes"]["PHEV"][i]),
                           abs(e["sens"][EV_SCALED_KEY][i] - f_eff[i] * e["dfes"][EV_SCALED_KEY][i]))
    qa["ev"]["max_abs_composition_diff"] = comp
    if comp > EV_COMPOSITION_TOL:
        raise SensitivityError(f"ED3 EV sensitivity: DFES BEV - sensitivity BEV differs from (1 - f_eff) x DFES BEV cars (or PHEV changed) by {comp:.4f}")
    u = E["dno"]["UKPN Total"]
    for i, y in enumerate(ED3_YEARS):
        got = u["sens"][EV_SCALED_KEY][i]
        qa["ev"]["years"][y].update(ukpn_computed=got, rel_diff=got / qa["ev"]["years"][y]["ukpn_supplied"] - 1,
                                    dfes_bev=u["dfes"]["BEV"][i], sens_bev=u["sens"]["BEV"][i], reduction_bev=u["dfes"]["BEV"][i] - u["sens"]["BEV"][i],
                                    dfes_phev=u["dfes"]["PHEV"][i], dfes_total=u["dfes"]["BEV"][i] + u["dfes"]["PHEV"][i],
                                    sens_total=u["sens"]["BEV"][i] + u["sens"]["PHEV"][i])
        worst = max(worst, abs(qa["ev"]["years"][y]["rel_diff"]))
    qa["ev"]["max_abs_rel_diff"] = worst
    if worst > EV_ED3_TOL:
        raise SensitivityError(f"ED3 EV sensitivity: the UKPN BEV cars total differs from the supplied total by {worst:.5%} (more than 0.001%)")
    qa["ev"]["classes"] = sorted(keys)
    emb = {"years": list(ED3_YEARS), "fy": [fy_label(y) for y in ED3_YEARS], "months": month_periods(*ED3_MONTHS),
           "factors": {"hp": list(hf), "bev_cars": list(ef), "bev_cars_eff": f_eff},
           "totals": {"hp": list(factors["HP"]["total"]), "bev_cars": list(factors["BEV_CARS"]["total"])}, "hp": H, "ev": E}
    return emb, qa


def ev_dfes_lsoa(root, cache_dir=None, sha_of=None):
    """Every DFES 2026 Holistic Transition EV class of EV_ED3_SOURCES (the classes of the dashboard's DFES BEV / PHEV lines), one frame
    [LSOA21CD, key, y2024..y2050]. Returns (frame, [{workbook, sha256, sheet scope}])."""
    parts, info = [], []
    for rel, sheet, params in EV_ED3_SOURCES:
        path = os.path.join(root, rel)
        if not os.path.exists(path):
            raise SensitivityError(f"ED3 EV sensitivity input missing: {rel}")
        sha = sha_of(path) if sha_of else None
        df, scope = dfes_lsoa_annual(path, sheet, params, cache_dir=cache_dir, sha=sha)
        parts.append(df)
        info.append(dict(scope, workbook=rel.replace(os.sep, "/"), sha256=sha, keys=sorted(params.values())))
    long = pd.concat(parts, ignore_index=True)
    if long.duplicated(["LSOA21CD", "key"]).any():
        raise SensitivityError("ED3 EV sensitivity: duplicated LSOA / class rows across sheets")
    return long, info


def check_ev_dfes_line(sens_ev, lt_ev):
    """The DFES BEV / PHEV built here from the LSOA classes must equal the dashboard's DFES lines (annual 31 March anchors of the embedded
    monthly forecast files, `lt["ev"]`) at every licence area, UKPN Total, LA and LAEP and every ED3 year (<= EV_COMPOSITION_TOL).
    Returns {"max_abs_diff", "series"}; raises SensitivityError."""
    worst, n, bad = 0.0, 0, []
    for lvl, geos in sens_ev.items():
        for g, e in geos.items():
            line = ((lt_ev.get(lvl) or {}).get(g) or {}).get("dfes") or {}
            for t in EV_TYPES:
                ref = line.get(t)
                if not ref:
                    bad.append(f"{lvl} {g} {t}: no dashboard DFES line")
                    continue
                for i, y in enumerate(ED3_YEARS):
                    r = ref[YEARS.index(y)]
                    d = float("inf") if r is None else abs(e["dfes"][t][i] - r)
                    worst = max(worst, d)
                n += 1
    if bad or worst > EV_COMPOSITION_TOL:
        raise SensitivityError(f"ED3 EV sensitivity: DFES BEV / PHEV from the LSOA classes differ from the dashboard's DFES lines "
                               f"(largest {worst:.4f}; {bad[:3]})")
    return {"max_abs_diff": worst, "series": n}



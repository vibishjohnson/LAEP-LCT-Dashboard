"""
Long-term DFES forecast trackers and uptake sensitivities for the offline review build (Phase 22). Review only: reads the
annual 31 March anchors of the forecast files and the DFES 2026 rooftop PV workbook; writes nothing to live files.

Regulatory-year convention: source year Y = stock / installed capacity at 31 March Y+1 = end of financial year Y/Y+1
(source year 2024 -> 31 March 2025 -> FY 2024/25).

Sensitivities (from annual anchors; monthly values are 12 equal steps between the annual values):
  Heat Pump   45% of DFES annual additions from FY 2026/27 to FY 2032/33, starting from the dashboard's estimated installed stock
              at 31 March 2026 (B = DFES 31 March 2025 stock + installations in FY 2025/26, the installed-position value):
              S(2025) = B;  S(y) = S(y-1) + 0.45 * (D(y) - D(y-1))
              The uptake part U(t) = 0.45 * (D(t) - D(31 March 2026)) is kept per DFES type (domestic, hybrid); the stock S = B + U
              exists only for the combined view (installations are not split by heat pump type).
  EV          two-year delay in uptake, starting from the DFES stock at 31 March 2025, to FY 2032/33:
              S(2024) = D(2024);  S(2025) = S(2026) = S(2024);  S(y) = S(y-1) + (D(y-2) - D(y-3)) for y >= 2027
Both are linear in the stock, so a combined sensitivity equals the sum of its component sensitivities.
"""
import os

import pandas as pd

YEARS = list(range(2024, 2051))           # source years available in every DFES 2026 file used here (to 31 March 2051)
HP_SENS = {"share": 0.45, "start": 2025, "end": 2032}
EV_SENS = {"delay": 2, "start": 2024, "end": 2032}
SERIES = {("DFES", None): "dfes", ("NESO", "HolisticTransition"): "neso_ht", ("NESO", "HolisticTransitionBasic"): "neso_htb"}
SOLAR_PARAMS = {"Solar Generation (Small rooftop <=4kW)": "le4", "Solar Generation (Large rooftop >4 kW, <=150kW)": "b4150"}


def fy_label(y):
    """Source year Y -> financial-year label 'Y/YY' (stock at 31 March Y+1)."""
    return f"{y}/{str(y + 1)[2:]}"


def additions(stock, years):
    """Annual additions D(y) - D(y-1) for each y in years (negative changes kept)."""
    return {y: stock[y] - stock[y - 1] for y in years}


def hp_sensitivity(stock, share=HP_SENS["share"], start=HP_SENS["start"], end=HP_SENS["end"], start_value=None):
    """{year: sensitivity stock} for start..end: `start_value` (the actual-based installed stock at 31 March of start+1;
    default the start-year DFES stock), then `share` of each later DFES annual addition."""
    out = {start: stock[start] if start_value is None else start_value}
    for y in range(start + 1, end + 1):
        out[y] = out[y - 1] + share * (stock[y] - stock[y - 1])
    return out


def ev_delay_sensitivity(stock, delay=EV_SENS["delay"], start=EV_SENS["start"], end=EV_SENS["end"]):
    """{year: sensitivity stock} for start..end: the start-year DFES stock, no additions for `delay` years, then the DFES
    annual additions shifted later by exactly `delay` years (FY start+delay+1 receives the DFES FY start+1 addition)."""
    out = {start: stock[start]}
    for y in range(start + 1, end + 1):
        src = y - delay
        out[y] = out[y - 1] + (stock[src] - stock[src - 1] if src >= start + 1 else 0.0)
    return out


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


HP_MONTHS = ("2026-03", "2033-03")       # heat pump sensitivity: anchor 31 March 2026, overlays April 2026 - March 2033
EV_MONTHS = ("2025-03", "2033-03")       # EV sensitivity: anchor 31 March 2025, overlays April 2025 - March 2033


def hp_uptake_monthly(dfes, share=HP_SENS["share"]):
    """Cumulative sensitivity uptake since 31 March 2026 for one DFES type: U(t) = share * (D(t) - D(2025)), with D(t) the
    12-equal-step monthly DFES path; [value per month 2026-03 .. 2033-03] (U(2026-03) = 0; March values are annual)."""
    d = {y: dfes[y] for y in range(HP_SENS["start"], HP_SENS["end"] + 1)}
    m = monthly_from_annual(d, *HP_MONTHS)
    return [share * (v - d[HP_SENS["start"]]) for v in m.values()]


def ev_monthly(annual_sens):
    """Monthly EV sensitivity stock [2025-03 .. 2033-03] from the annual sensitivity {source year: stock}: flat to March 2027,
    12 equal monthly steps per year afterwards, exact at every March."""
    return list(monthly_from_annual(annual_sens, *EV_MONTHS).values())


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


def sensitivities(lt_hp, lt_ev, hp_base=None):
    """Embedded sensitivity values computed once (the page only selects, sums and differences them):
      hp  {lvl: {geo: {"uptake": {bb: [U 2026-03..2033-03]}, "base": B or None, "opening": O, "fy_installs": F}}}
      ev  {lvl: {geo: {type: [annual stock FY 2024/25..2032/33]}}}
      evm {lvl: {geo: {type: [monthly stock 2025-03..2033-03]}}}
    hp_base {lvl: {geo: {"opening", "fy_installs"}}}: the installed-position inputs; geographies without a valid opening get
    no base (never zero-filled). Geographies without a complete DFES series are left out."""
    hp, ev, evm = {}, {}, {}
    for lvl, geos in lt_hp.items():
        for g, ser in geos.items():
            vals = ser.get("dfes") or {}
            up = {}
            for t, v in vals.items():
                st = dict(zip(YEARS, v))
                if all(st.get(y) is not None for y in range(HP_SENS["start"], HP_SENS["end"] + 1)):
                    up[t] = hp_uptake_monthly(st)
            if not up:
                continue
            b = (hp_base or {}).get(lvl, {}).get(g)
            ok = b is not None and b.get("opening") is not None and b.get("fy_installs") is not None
            hp.setdefault(lvl, {})[g] = {"uptake": up, "base": (b["opening"] + b["fy_installs"]) if ok else None,
                                         "opening": b["opening"] if ok else None, "fy_installs": b["fy_installs"] if ok else None}
    for lvl, geos in lt_ev.items():
        for g, ser in geos.items():
            for t, vals in (ser.get("dfes") or {}).items():
                st = dict(zip(YEARS, vals))
                if any(st.get(y) is None for y in range(EV_SENS["start"], EV_SENS["end"] + 1)):
                    continue
                s_ = ev_delay_sensitivity(st)
                ev.setdefault(lvl, {}).setdefault(g, {})[t] = [s_[y] for y in range(EV_SENS["start"], EV_SENS["end"] + 1)]
                evm.setdefault(lvl, {}).setdefault(g, {})[t] = ev_monthly(s_)
    return {"hp": hp, "ev": ev, "evm": evm, "hpMonths": month_periods(*HP_MONTHS), "evMonths": month_periods(*EV_MONTHS)}


def hp_annual_from_embedded(entry, types):
    """Annual heat pump sensitivity stock FY 2025/26..2032/33 from an embedded entry (combined view): B + sum of U at each March."""
    months = month_periods(*HP_MONTHS)
    idx = [months.index(f"{y + 1}-03") for y in range(HP_SENS["start"], HP_SENS["end"] + 1)]
    return [entry["base"] + sum(entry["uptake"][t][i] for t in types) for i in idx]

"""
Local DFES opening stock / capacity from the original UKPN DFES LSOA workbooks (read-only).

Conventions stated on each workbook's Cover sheet: values are per LSOA21, "Year" is the regulatory year
("2025" = April 2025 - March 2026), so the stock at 2025-03-31 (the dashboard's 2025-03 opening) is column 2024.

  Heat Pump  "Domestic heating" sheet, Unit "Number": "Domestic heat pump" and "Domestic hybrid heat pump"
  Solar PV   "Rooftop solar PV" sheet,  Unit "kW": "Small rooftop <=4kW" and "Large rooftop >4 kW, <=150kW"

Rows whose Parameter is blank carry zero in every year although the LSOA is served by UKPN and MCS records
installations there: their opening is UNAVAILABLE (never zero, never substituted). An LA or LAEP containing such
LSOAs is PARTIAL; one with no available LSOA is UNAVAILABLE. Network/DNO totals are never shown as LA values.
"""
import hashlib
import os

import openpyxl
import pandas as pd

OPENING_YEAR = 2024            # regulatory year 2024/25 -> stock at 2025-03-31
SPECS = {
    "Heat Pump": {"sheet": "Domestic Heating", "unit": "Number",
                  "parameters": {"Domestic heat pump": "domestic_heat_pump", "Domestic hybrid heat pump": "domestic_hybrid_heat_pump"}},
    "Solar PV": {"sheet": "Rooftop solar PV", "unit": "kW",
                 "parameters": {"Solar Generation (Small rooftop <=4kW)": "small_rooftop_le_4kw",
                                "Solar Generation (Large rooftop >4 kW, <=150kW)": "large_rooftop_4_150kw"}},
}
SCENARIOS = ("HolisticTransition", "ElectricEngagement", "HydrogenEvolution", "FallingBehind")
DASHBOARD_SCENARIO = "HolisticTransition"      # published Heat Pump "HolisticTransition", Solar "High (Holistic Transition)"
YEARS = (2024, 2025, 2026)


class DFESError(ValueError):
    pass


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def extract(path, technology, cache_dir=None):
    """Validated long frame: LSOA21CD, LAD22CD, scenario, parameter, unit, y2024..y2026 (cached by workbook SHA-256)."""
    spec = SPECS[technology]
    sha = _sha(path)
    cache = os.path.join(cache_dir, f"dfes-{technology.replace(' ', '_')}-{sha[:16]}.csv") if cache_dir else None
    if cache and os.path.exists(cache):
        return pd.read_csv(cache, dtype={"LSOA21CD": str, "LAD22CD": str, "parameter": str}, keep_default_na=False), sha
    wb = openpyxl.load_workbook(path, read_only=True)
    try:
        if spec["sheet"] not in wb.sheetnames:
            raise DFESError(f"{os.path.basename(path)}: sheet {spec['sheet']!r} not found ({wb.sheetnames})")
        rows, hdr = [], None
        for i, r in enumerate(wb[spec["sheet"]].iter_rows(values_only=True)):
            if i == 0:
                hdr = list(r)
                miss = [c for c in ("LSOA21CD", "LAD22CD", "Scenario World", "Parameter", "Unit", *YEARS) if c not in hdr]
                if miss:
                    raise DFESError(f"{os.path.basename(path)}: missing columns {miss} (wrong workbook or vintage)")
                ix = {c: hdr.index(c) for c in ("LSOA21CD", "LAD22CD", "Scenario World", "Parameter", "Unit", *YEARS)}
                continue
            rows.append([r[ix["LSOA21CD"]], r[ix["LAD22CD"]], r[ix["Scenario World"]], r[ix["Parameter"]] or "", r[ix["Unit"]],
                         *[r[ix[y]] for y in YEARS]])
    finally:
        wb.close()
    df = pd.DataFrame(rows, columns=["LSOA21CD", "LAD22CD", "scenario", "parameter", "unit", *[f"y{y}" for y in YEARS]])
    bad_unit = sorted(set(df.unit.dropna()) - {spec["unit"]})
    if bad_unit:
        raise DFESError(f"{technology} DFES unit must be {spec['unit']!r}; found {bad_unit}")
    unknown_params = sorted(set(df.parameter) - set(spec["parameters"]) - {"", "Domestic electric resistive heating"})
    if unknown_params:
        raise DFESError(f"{technology} DFES has unexpected parameters {unknown_params}")
    missing_s = [s for s in SCENARIOS if s not in set(df.scenario)]
    if missing_s:
        raise DFESError(f"{technology} DFES is missing scenarios {missing_s}")
    vals = df[[f"y{y}" for y in YEARS]].apply(pd.to_numeric, errors="coerce")
    if vals.isna().any().any():
        raise DFESError(f"{technology} DFES has {int(vals.isna().any(axis=1).sum())} rows with missing or non-numeric values")
    if (vals < 0).any().any():
        raise DFESError(f"{technology} DFES has {int((vals < 0).any(axis=1).sum())} rows with negative values (invalid opening)")
    df[[f"y{y}" for y in YEARS]] = vals
    dup = df[df.parameter != ""].duplicated(["LSOA21CD", "scenario", "parameter"])
    if dup.any():
        raise DFESError(f"{technology} DFES repeats {int(dup.sum())} LSOA/scenario/parameter rows (duplicated input)")
    if cache:
        os.makedirs(cache_dir, exist_ok=True)
        df.to_csv(cache + ".part", index=False, lineterminator="\n")
        os.replace(cache + ".part", cache)
    return df, sha


def lsoa_opening(df, technology, geo, scenario=DASHBOARD_SCENARIO, year=OPENING_YEAR):
    """One row per UKPN LSOA (our lookup): parameter values, total and status AVAILABLE / UNAVAILABLE_BLANK_PARAMETER / MISSING."""
    params = SPECS[technology]["parameters"]
    s = df[df.scenario == scenario]
    lab = s[s.parameter.isin(params)].pivot_table(index="LSOA21CD", columns="parameter", values=f"y{year}", aggfunc="sum")
    lab = lab.rename(columns=params)
    blank = set(s[s.parameter == ""].LSOA21CD)
    out = []
    for c in geo.ukpn_lsoas:
        dno, lad, _ = geo.lsoa[c]
        row = {"LSOA21CD": c, "dno": dno, "lad22cd": lad, "laep": geo.lad_laep.get(lad, "")}
        if c in lab.index:
            vals = {v: float(lab.at[c, v]) if v in lab.columns and pd.notna(lab.at[c, v]) else 0.0 for v in params.values()}
            row.update(vals, opening=sum(vals.values()), status="AVAILABLE")
        else:
            row.update({v: None for v in params.values()}, opening=None, status="UNAVAILABLE_BLANK_PARAMETER" if c in blank else "MISSING")
        out.append(row)
    return pd.DataFrame(out)


def aggregate(lsoa, level):
    """LA / LAEP / DNO opening with LSOA availability. Sum of available LSOAs; status COMPLETE / PARTIAL / UNAVAILABLE."""
    key = {"la": "lad22cd", "laep": "laep", "dno": "dno"}[level]
    src = lsoa[lsoa[key] != ""] if level == "laep" else lsoa
    vcols = [c for c in lsoa.columns if c not in ("LSOA21CD", "dno", "lad22cd", "laep", "status", "opening")]
    g = src.groupby(key)
    out = g.agg(lsoas=("LSOA21CD", "size"), lsoas_unavailable=("status", lambda x: int((x != "AVAILABLE").sum())),
                opening_available=("opening", lambda x: float(pd.to_numeric(x, errors="coerce").sum()))).reset_index()
    for c in vcols:
        out[c] = g[c].apply(lambda x: float(pd.to_numeric(x, errors="coerce").sum())).values
    out["status"] = ["UNAVAILABLE" if u == n else ("PARTIAL" if u else "COMPLETE") for u, n in zip(out.lsoas_unavailable, out.lsoas)]
    out.loc[out.status == "UNAVAILABLE", ["opening_available", *vcols]] = None
    return out.rename(columns={key: "geography"})


def broadcast_suspects(lsoa, aggs):
    """LAs whose opening equals the total of a DNO that has more LSOAs than the LA: the 'Network total shown as local
    value' defect. A one-LSOA LA equal to a one-LSOA DNO is not a defect."""
    dno = aggs["dno"].set_index("geography")
    la = aggs["la"].dropna(subset=["opening_available"])
    out = []
    for _, r in la.iterrows():
        for d, x in dno.iterrows():
            if pd.notna(x.opening_available) and r.opening_available > 0 and round(r.opening_available, 3) == round(x.opening_available, 3) \
                    and r.lsoas < x.lsoas:
                out.append({"geography": r.geography, "equals_dno": d})
    return pd.DataFrame(out, columns=["geography", "equals_dno"])


def scenario_table(df, technology, geo, years=YEARS):
    """UKPN totals by scenario, parameter and year (for side-by-side comparison), split by DNO."""
    s = df[df.LSOA21CD.isin(set(geo.ukpn_lsoas)) & df.parameter.isin(SPECS[technology]["parameters"])].copy()
    s["dno"] = s.LSOA21CD.map(lambda c: geo.lsoa[c][0])
    g = s.groupby(["scenario", "parameter", "dno"])[[f"y{y}" for y in years]].sum().reset_index()
    return g

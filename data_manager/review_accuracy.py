"""
Forecast-accuracy figures for the offline review build (Review v1.8.1; stakeholder feedback approved by the user 2026-12-08, EV option B
approved by the user 2026-12-10, v1.8.1 fixes F1-F4 approved by the user 2026-12-10).
Review only: computed from the files the review page embeds; writes nothing to live files.

Series (user definitions, 2026-12-08)
  DFES  DFES 2026 Holistic Transition with LAEP and tRESP (published March 2026)
  HT    Holistic Transition with LAEP, pre-tRESP (November 2025)       - files: NESO / HolisticTransition
  HTB   Holistic Transition before LAEP and tRESP (November 2025)      - files: NESO / HolisticTransitionBasic
  HT vs HTB = the effect of LAEP data; DFES vs HT = the effect of tRESP.

Common baseline (Part B, approved methodology change): for EV and Heat Pump, at every geography and type, HT and HTB are rebased to the
DFES 31 March 2025 value of the same geography and type:
      rebased(t) = DFES(t0) + (series(t) - series(t0)),   t0 = 2025-03
  DFES itself and the ED3 sensitivities are unchanged. The heat pump actual position is already DFES 31 March 2025 stock +
  installations since April 2025 (unchanged). Without a DFES(t0) value nothing is rebased: the geography is reported as
  "no DFES baseline" (never zero-filled). v1.8.1 (F1): a DFES(t0) value of ZERO is treated as missing (no baseline) for EV and Heat
  Pump at every geography and type (heat pump: also a zero DFES opening in the actuals); such geographies are not compared and are
  left out of the area-split scaling (their stock is not counted as additions).
EV actual (Review v1.8, option B, approved by the user 2026-12-10): at every level and fuel the 31 March 2025 point is the DFES 31 March
  2025 value of that geography / fuel and every later point is the PUBLISHED C1 value (excluding buses / HGVs) with no offset; the SMMT
  nowcast is published too. The first-quarter change (and any growth since 31 March 2025) therefore includes the C1 - DFES difference
  at 31 March 2025 (c1_minus_dfes0 = C1(t0) - DFES(t0), reported per geography, never added; positive = the first-quarter step is larger
  than C1 growth alone). Accuracy uses the published actual.

Accuracy at a date T (31 March 2026; EV also the latest C1 quarter and Heat Pump also its latest actual month, with interpolated
monthly forecasts):
  variance = actual - forecast;  pct = (actual - forecast) / forecast * 100  (negative = forecast above actual)
  RAG on |pct| (PROVISIONAL thresholds, RAG_THRESHOLDS); closest = lowest |pct|
  LAEP effect = HT vs HTB, tRESP effect = DFES vs HT: "closer" when the first series' |pct| is lower by more than EQUAL_TOL_PP,
  "further" when higher, "equal" within the tolerance, "unavailable" when either is missing.
  additions ratio = (actual - DFES(t0)) / (forecast - DFES(t0)) (actual additions / forecast additions since 31 March 2025).
Area-split test (LA and LAEP): each series' additions are scaled so the sum over the UKPN local authorities with complete data
equals the actual additions there (k = sum A_add / sum F_add; for EV A_add = published actual - DFES(t0), so the scaled forecasts sum
to the published actuals); scaled forecast = DFES(t0) + k * F_add. Removes the level bias, leaving the geographic split. Same metrics.

Review v1.10 (dashboard updates, approved by the user 2026-12-17):
  * EV headline date = the LATEST DfT (C1) quarter (constants "ev_t"; 30 June 2026 for the June 2026 release): the actual card, the
    accuracy cards and the EV LAEP overview use it. Forecasts at a non-March date are interpolated linearly between the bracketing
    31 March anchors in elapsed days to the month end (interp_linear), the same rule the forecast files use for their monthly rows
    (integration_runner aggregate._monthly_matrix); the value is checked against the file's own monthly row (constants
    "ev_interp_check"). HT / HTB are rebased with the interpolated values. Heat pumps (user decision 2026-12-17, D): the
        headline date is the LATEST actual month (constants "hp_t"; installed position = DFES 31 March 2025 stock + installations since
        April 2025, provisional), forecasts interpolated to that month end with the same day-based rule ("hp_interp_check"); 31 March
        2026 is kept as a second date.
  * EV estimate card: the latest month of the embedded SMMT-based estimate (buses and HGVs excluded), per geography and fuel
    (ev_estimates); none where there is no estimate.
  * EV monthly net change (ev_monthly_change): each DfT quarter's change (C1 published, buses / HGVs excluded; the first quarter from
    the DFES 31 March 2025 value, option B) split equally over its months (exact division); months after the latest DfT quarter =
    estimate(month) - estimate(previous month) (the first one from the latest DfT value).
  * LAEP exclusions are data-driven (data_manager.review_laep_geo): a LAEP is left out of the counts only when its forecast and actual
    LSOA lists differ or cannot be confirmed. Hounslow: same list (its forecast geography also names 10 LSOAs outside UKPN that carry
    no forecast) -> counted, control group (Informed DFES = No).
"""
import calendar
import datetime as dt
import io

import pandas as pd

T0 = "2025-03"
T_MAIN = "2026-03"
SERIES = ("dfes", "ht", "htb")
SHORT = {"dfes": "DFES 2026", "ht": "HT", "htb": "HTB"}
# PROVISIONAL thresholds (single place; Part C): Green |pct| <= 10, Amber <= 25, Red > 25
RAG_THRESHOLDS = {"green": 10.0, "amber": 25.0, "label": "provisional thresholds"}
EQUAL_TOL_PP = 0.05          # |pct| differences within half the displayed precision (0.1 pp) count as equal
# v1.10 (approved 2026-12-17): no fixed exclusion. Hounslow was excluded (Vector review 2026-12-08) because its forecast geography names 18
# LSOAs against 8 for the actuals; review_laep_geo shows the 10 extra LSOAs lie outside UKPN and carry no forecast, so both are summed over
# the same 8 LSOAs. Exclusions now come from review_laep_geo.check (build(..., excluded=...)).
EXCLUDED_LAEPS = {}
EV_TYPES = {"Total": ("BEV", "PHEV"), "BEV": ("BEV",), "PHEV": ("PHEV",)}
HP_TYPES = {"Total": ("Lct_BB005", "Lct_BB006"), "Domestic": ("Lct_BB005",), "Hybrid": ("Lct_BB006",)}
DNOS = ("EPN", "LPN", "SPN")
GEO = {"dno": "DNO", "la": "LAD22CD", "laep": "LAEP"}
SCEN = {("DFES", "HolisticTransition"): "dfes", ("NESO", "HolisticTransition"): "ht", ("NESO", "HolisticTransitionBasic"): "htb"}

KEY = {
    "dfes": "DFES 2026 – Holistic Transition with LAEP and tRESP (published Mar 2026)",
    "ht": "HT – Holistic Transition with LAEP, pre-tRESP (Nov 2025)",
    "htb": "HTB – Holistic Transition before LAEP and tRESP (Nov 2025)",
    "smmt": ("SMMT nowcast – provisional monthly EV stock estimate between DfT quarters, from Society of Motor Manufacturers and "
             "Traders UK registrations allocated by fixed licence-area share; not an actual"),
    "sens": ("ED3 sensitivity – sensitivity submitted for ED3: DFES 2026 Holistic Transition x supplied yearly factor (HP: domestic "
             "heat pumps + hybrids; EV: BEV cars scaled so the UKPN BEV-cars total equals the ED3 submitted total, plus DFES BEV vans, "
             "taxis, PHVs and motorcycles; PHEV as DFES)"),
    "actual": ("Actual – EV: DfT VEH0135 via C1 as published, excl. buses/HGVs (the 31 Mar 2025 point is the DFES value; none where DFES "
               "is missing or zero); HP: MCS + LCT Register (Policy B), provisional; Solar: MCS + LCT Register additions, ≤4 kW per "
               "installation, de-duplicated by MPAN (fallback for unusable MCS MPANs); Chargers: LCT Register"),
}
REBASE_NOTE = ("HT and HTB are rebased to the DFES 31 March 2025 value of the area (each shows its own growth since then); DFES and the "
               "ED3 sensitivity are as published.")
# v1.8.1 (F2, approved 2026-12-10): {c1_minus_dfes} = C1(t0) - DFES(t0) of the geography shown, signed (positive = larger first-quarter step)
EV_NOTE = ("EV actuals are the published DfT/C1 stock (excl. buses/HGVs). The line starts at the DFES 31 March 2025 value, so the "
           "first-quarter change (Mar–Jun 2025) includes the C1 − DFES difference at 31 March 2025 ({c1_minus_dfes} at this geography; "
           "positive = the first-quarter step is larger than C1 growth alone); forecasts HT and HTB are rebased to DFES at 31 March 2025.")
EV_NOTE_HT_PUBLISHED = "forecasts HT and HTB are shown as published in this view (not rebased)."
# user-supplied coverage wording (2026-12-17); the computed count (coverage_text, from the LA-LAEP lookup) is kept for analysts only
COVERAGE_TEXT_USER = ("66 local authorities (districts, unitaries and London boroughs) in 14 LAEPs; Essex, Norfolk and Suffolk County Councils "
                      "also participate as upper-tier councils.")
EV_NO_DFES_NOTE = ("No DFES 31 March 2025 value for this area (missing or zero): the 31 March 2025 point is omitted (never shown as zero) and "
                   "the EV actual line starts at the first published C1 value; HT and HTB are not rebased or plotted and there is no accuracy "
                   "comparison.")
EV_GROWTH_NOTE = ("Growth since 31 March 2025 and the first-quarter change (to June 2025) include the C1 − DFES difference at 31 March 2025 "
                  "({c1_minus_dfes}).")


def no_baseline(v):
    """True when a DFES 31 March 2025 value (or heat pump DFES opening) gives no baseline: missing, NaN or zero (v1.8.1, F1)."""
    return v is None or pd.isna(v) or float(v) == 0.0


def fmt_signed(v):
    """-54475.0 -> '−54,475' (typographic minus, thousands separator); None -> 'not available'."""
    if v is None or pd.isna(v):
        return "not available"
    r = int(round(v))
    return f"{'+' if r > 0 else '−' if r < 0 else ''}{abs(r):,}"


def ev_variance_caveat(c1_minus_dfes0, where="UKPN"):
    """Geography-specific caveat (v1.8.1, F3): the C1 - DFES difference at 31 March 2025 of `where`, and its effect for either sign."""
    val = f"{where} {fmt_signed(c1_minus_dfes0)}" if not (c1_minus_dfes0 is None or pd.isna(c1_minus_dfes0)) else f"{where}: not available"
    return (f"EV variance includes the C1 − DFES difference at 31 March 2025 ({val}); where positive, forecasts look closer to actuals than "
            "a pure growth comparison; where negative, further.")


# ------------------------------------------------------------------ viewer-facing wording
# Approved presentation change (user 2026-12-14): the page shows plain English, without internal method names, ids or
# jargon. The technical constants above are unchanged (they stay in the embedded accuracy data, the build manifest and
# the analyst documents); the page reads these from its metadata (__REVIEW_META.text). Wording only: no figure changes.
PLAIN_KEY = {
    "dfes": "DFES 2026 – UKPN Distribution Future Energy Scenarios, Holistic Transition, including LAEP and tRESP inputs.",
    "ht": "HT – Holistic Transition with LAEP inputs (November 2025).",
    "htb": "HTB – Holistic Transition without LAEP or tRESP inputs (November 2025).",
    "smmt": ("Estimate – monthly estimate between quarterly DfT releases, based on national new-vehicle registrations (SMMT); "
             "not a final figure."),
    "sens": ("ED3 sensitivity – the sensitivity submitted in UK Power Networks' ED3 business plan: DFES 2026 Holistic Transition scaled by "
             "a yearly factor (heat pumps and hybrids)."),
    # electric vehicles (user wording 2026-12-15)
    "sens_ev": ("ED3 sensitivity – the sensitivity submitted in UK Power Networks' ED3 business plan: DFES 2026 Holistic Transition with "
                "battery-electric cars scaled each year to the ED3 submitted totals (mostly below DFES; slightly above in 2049–2050); "
                "other battery-electric vehicles (vans, taxis, private hire, "
                "motorcycles) and plug-in hybrids as in DFES."),
}
PLAIN_ACTUAL = {
    "EV Vehicles": "Actual – electric vehicles registered in the area (DfT vehicle licensing statistics), excluding buses and lorries.",
    "Heat Pump": ("Actual – heat pump installations (MCS certificates plus additional DNO connection notifications), added to the DFES "
                  "31 March 2025 figure. Recent months are provisional."),
    "Solar PV": ("Actual – Solar PV installations of 4 kW or less (MCS certificates plus additional DNO connection notifications, "
                 "duplicates removed)."),
    "EV Chargers": "Home chargers (actual) – home EV chargers notified to UK Power Networks.",
}
PLAIN_ALIGN_NOTE = ("HT and HTB are drawn from the DFES 31 March 2025 figure for the area, each with its own growth since then; DFES and "
                    "the ED3 sensitivity are as published.")
PLAIN_EV_NOTE = ("The line starts at the DFES 31 March 2025 figure; the step to June 2025 includes the difference between DFES and the "
                 "DfT count at that date ({c1_minus_dfes} here).")
PLAIN_EV_HT_PUBLISHED = "HT and HTB are shown as published in this view."
PLAIN_EV_NO_DFES_NOTE = ("There is no DFES 31 March 2025 figure for this area, so the line starts at the first DfT count; HT and HTB "
                         "are not shown and there is no accuracy comparison.")
PLAIN_EV_GROWTH_NOTE = ("Growth since 31 March 2025 and the step to June 2025 include the difference between DFES and the DfT count at "
                        "that date ({c1_minus_dfes}).")
PLAIN_EXCLUDED_REASON = "forecast and actual areas differ for this LAEP; shown for information and left out of the counts"
PLAIN_EXCLUDED = {}


def plain_ev_variance_caveat(c1_minus_dfes0, where="UKPN Total"):
    """Viewer wording of ev_variance_caveat (same value, same sign convention: DfT count minus DFES at 31 March 2025)."""
    val = f"{where} {fmt_signed(c1_minus_dfes0)}" if not (c1_minus_dfes0 is None or pd.isna(c1_minus_dfes0)) else f"{where}: not available"
    return (f"Electric vehicle differences include the gap between the DfT count and DFES at 31 March 2025 ({val}); where positive, "
            "forecasts look closer to actuals than growth alone would suggest; where negative, further.")


def plain_text(acc):
    """Everything the page shows from this module, in viewer wording ({"key", "actual", notes, per-LAEP caveats, exclusions})."""
    rows = (acc.get("overview") or {}).get("ev", {}).get("rows") or []
    excl = {}
    for t in ("ev", "hp"):
        for n, why in ((acc.get("overview") or {}).get(t, {}).get("excluded") or {}).items():
            excl[n] = PLAIN_EXCLUDED.get(n, PLAIN_EXCLUDED_REASON)
    return {"key": dict(PLAIN_KEY), "actual": dict(PLAIN_ACTUAL), "align_note": PLAIN_ALIGN_NOTE, "ev_note": PLAIN_EV_NOTE,
            "ev_ht_published": PLAIN_EV_HT_PUBLISHED, "ev_no_dfes_note": PLAIN_EV_NO_DFES_NOTE,
            "ev_growth_note": PLAIN_EV_GROWTH_NOTE, "excluded": excl,
            "ev_variance_caveat": plain_ev_variance_caveat((acc.get("constants") or {}).get("ukpn_ev_c1_minus_dfes0"), "UKPN Total"),
            "laep_ev_caveat": {r["laep"]: plain_ev_variance_caveat(r.get("c1_minus_dfes0"), r["laep"]) for r in rows if r.get("ev_caveat")}}


class NoBaseline(ValueError):
    """No DFES 31 March 2025 value (missing or zero) or no own t0 value for a geography: the series is not rebased or plotted."""


def rebase(series, dfes0, t0=T0):
    """{period: value} -> {period: DFES(t0) + value - value(t0)}. Refuses (NoBaseline) without DFES(t0) (missing or zero) or the
    series' own t0."""
    if no_baseline(dfes0):
        raise NoBaseline("no DFES baseline")
    if series.get(t0) is None or pd.isna(series.get(t0)):
        raise NoBaseline(f"series has no {t0} value")
    s0 = series[t0]
    return {p: (None if v is None or pd.isna(v) else dfes0 + (v - s0)) for p, v in series.items()}


def rag(pct):
    if pct is None:
        return None
    a = abs(pct)
    return "green" if a <= RAG_THRESHOLDS["green"] else "amber" if a <= RAG_THRESHOLDS["amber"] else "red"


def side(actual, forecast):
    if actual is None or forecast is None:
        return None
    return "forecast above actual" if forecast > actual else "forecast below actual" if forecast < actual else "forecast equals actual"


def effect(pct_a, pct_b, tol=EQUAL_TOL_PP):
    """Series a vs series b: 'closer' if |pct_a| is lower by more than tol, 'further' if higher, else 'equal'; None -> 'unavailable'."""
    if pct_a is None or pct_b is None:
        return "unavailable"
    d = abs(pct_a) - abs(pct_b)
    return "closer" if d < -tol else "further" if d > tol else "equal"


def metrics(actual, base, forecasts):
    """actual (EV: published C1; HP: DFES(t0) stock + installations), base = DFES(t0), forecasts {series: value or None (HT / HTB
    rebased)} -> per-series metrics, closest and effects."""
    out = {}
    for k in SERIES:
        f = forecasts.get(k)
        if actual is None or f is None or f == 0:
            out[k] = None
            continue
        var = actual - f
        pct = 100.0 * var / f
        fa = f - base
        out[k] = {"forecast": f, "variance": var, "pct": pct, "rag": rag(pct), "side": side(actual, f),
                  "add_ratio": ((actual - base) / fa) if fa else None, "forecast_additions": fa}
    have = [k for k in SERIES if out[k]]
    # closest = lowest |pct|; series within EQUAL_TOL_PP of the lowest are tied (reported together; the first in DFES, HT, HTB order leads)
    low = min((abs(out[k]["pct"]) for k in have), default=None)
    tied = [k for k in have if abs(out[k]["pct"]) - low <= EQUAL_TOL_PP] if have else []
    closest = tied[0] if tied else None
    p = lambda k: out[k]["pct"] if out[k] else None
    return {"series": out, "closest": closest, "closest_tied": tied, "laep_effect": effect(p("ht"), p("htb")), "tresp_effect": effect(p("dfes"), p("ht")),
            "actual_additions": None if actual is None else actual - base}


# ------------------------------------------------------------------ assembly from the embedded files
def _csv(files, rel, geo):
    return pd.read_csv(io.BytesIO(files[rel]), dtype={geo: str, "period": str}, low_memory=False)


def _forecast_table(df, geo, tcol, periods):
    df = df.assign(series=[SCEN.get((s, c)) for s, c in zip(df.forecast_source, df.forecast_scenario)])
    df = df[df.series.notna() & df.period.isin(periods)].assign(value=pd.to_numeric(df.value))
    if df.duplicated([geo, "series", tcol, "period"]).any():
        raise ValueError("duplicated forecast rows (scenario or type mixing)")
    return {(str(g), s, t, p): float(v) for g, s, t, p, v in zip(df[geo], df.series, df[tcol], df.period, df.value)}


def _sum_types(tab, g, s, types, periods):
    """{period: sum over types} or None per period where a type is missing."""
    out = {}
    for p in periods:
        vals = [tab.get((g, s, t, p)) for t in types]
        out[p] = None if any(v is None or pd.isna(v) for v in vals) else float(sum(vals))
    return out


def ev_inputs(files, periods, INT="project/output_processed/integration"):
    """{lvl: {geo: {type: {"actual": {p: v}, "dfes"/"ht"/"htb": {p: v}}}}} as published (buses / HGVs excluded), at `periods`."""
    out = {}
    for lvl, geo in GEO.items():
        a = _csv(files, f"{INT}/ev_actuals_{lvl}.csv", geo)
        col = "install_count" if lvl == "dno" else "value"
        at = {(str(g), t, p): float(v) for (g, t, p), v in a.assign(v=pd.to_numeric(a[col])).groupby([geo, "EV_Type", "period"]).v.sum().items()}
        ft = _forecast_table(_csv(files, f"{INT}/monthly_forecast_{lvl}.csv", geo), geo, "EV_Type", periods)
        geos = sorted({k[0] for k in at} | {k[0] for k in ft})
        if lvl == "dno":
            geos = [g for g in geos if g in DNOS]
        for g in geos:
            for ty, types in EV_TYPES.items():
                e = {"actual": {p: (None if any((g, t, p) not in at for t in types) else sum(at[(g, t, p)] for t in types)) for p in periods}}
                for s in SERIES:
                    e[s] = _sum_types(ft, g, s, types, periods)
                out.setdefault(lvl, {}).setdefault(g, {})[ty] = e
    tot = {}
    for ty in EV_TYPES:
        parts = [out["dno"][d][ty] for d in DNOS]
        tot[ty] = {k: {p: (None if any(x[k].get(p) is None for x in parts) else sum(x[k][p] for x in parts)) for p in parts[0][k]} for k in parts[0]}
    out["dno"]["UKPN Total"] = tot
    return out


def hp_inputs(files, hp_ukpn, periods, INT="project/output_processed/integration"):
    """{lvl: {geo: {type: {"opening", "installs": {p: v}, "dfes"/"ht"/"htb": {p: v}}}}}; UKPN Total DFES = network-level totals
    (hp_ukpn, as the page shows), HT / HTB = EPN + LPN + SPN; opening (Total only) = the FY 2025/26 DFES opening of the actuals."""
    out = {}
    for lvl, geo in GEO.items():
        a = _csv(files, f"{INT}/hp_actuals_{lvl}.csv", geo)
        ft = _forecast_table(_csv(files, f"{INT}/hp_monthly_forecast_{lvl}.csv", geo), geo, "building_block_id", periods)
        f_per = list(periods)
        geos = sorted(set(a[geo].astype(str)) | {k[0] for k in ft})
        if lvl == "dno":
            geos = [g for g in geos if g in DNOS]
        for g in geos:
            grp = a[a[geo].astype(str) == g]
            fy = grp[(grp.period >= "2025-04") & (grp.period <= "2026-03")]
            op = fy.dfes_opening_stock.dropna().unique()
            inst = {p: float(v) for p, v in zip(grp.period, pd.to_numeric(grp.actual_install_count)) if not pd.isna(v)}
            for ty, types in HP_TYPES.items():
                e = {"opening": float(op[0]) if (ty == "Total" and len(op) == 1) else None, "installs": inst if ty == "Total" else None}
                for s in SERIES:
                    e[s] = _sum_types(ft, g, s, types, f_per)
                out.setdefault(lvl, {}).setdefault(g, {})[ty] = e
    tot = {}
    for ty, types in HP_TYPES.items():
        parts = [out["dno"][d][ty] for d in DNOS]
        e = {"opening": hp_ukpn["opening"] if ty == "Total" else None,
             "installs": ({p: sum(x["installs"].get(p, 0.0) for x in parts) for p in parts[0]["installs"]} if ty == "Total" else None)}
        e["dfes"] = {p: (sum(hp_ukpn[b][p] for b in types) if all(p in hp_ukpn[b] for b in types) else None) for p in periods}
        for s in ("ht", "htb"):
            e[s] = {p: (None if any(x[s].get(p) is None for x in parts) else sum(x[s][p] for x in parts)) for p in parts[0][s]}
        tot[ty] = e
    out["dno"]["UKPN Total"] = tot
    return out


def _entry(actual_rebased, dfes, ht, htb, base, dates, extra):
    """One geography / type: rebased series values at each date plus metrics."""
    at = {}
    for T in dates:
        fc = {"dfes": dfes.get(T), "ht": ht.get(T) if ht else None, "htb": htb.get(T) if htb else None}
        A = actual_rebased.get(T) if actual_rebased else None
        at[T] = dict(metrics(A, base, fc), actual=A, forecasts=fc, **(extra(T) if extra else {}))
    return at


def ev_accuracy(inp, dates):
    """EV accuracy entries {lvl: {geo: {type: entry}}} (v1.8, option B): actual = the published C1 value (excl. buses / HGVs), not
    rebased; HT / HTB rebased to DFES(t0); DFES as published. c1_minus_dfes0 = C1(t0) - DFES(t0) (None without a C1 31 March 2025
    value) is reported only. Without DFES(t0), or with DFES(t0) = 0 (v1.8.1, F1): status no_dfes_baseline (no comparison, never zero);
    baseline = "missing" / "zero" / "dfes"."""
    out = {}
    for lvl, geos in inp.items():
        for g, types in geos.items():
            for ty, e in types.items():
                dfes0 = e["dfes"].get(T0)
                a0 = e["actual"].get(T0)
                a0 = None if a0 is None or pd.isna(a0) else a0
                r = {"dfes0": dfes0, "actual0_raw": a0, "status": "ok", "baseline": "dfes"}
                lat = [d for d in dates if e["actual"].get(d) is not None and not pd.isna(e["actual"].get(d))]
                if lat:          # v1.10: the latest DfT value at every geography and fuel (the actual card, also without a DFES baseline)
                    r["latest"] = {"period": lat[-1], "actual": e["actual"][lat[-1]]}
                if no_baseline(dfes0):
                    r.update(status="no_dfes_baseline", reason="no DFES baseline", baseline=_why(dfes0))
                    out.setdefault(lvl, {}).setdefault(g, {})[ty] = r
                    continue
                ht = _try_rebase(e["ht"], dfes0)
                htb = _try_rebase(e["htb"], dfes0)
                r["c1_minus_dfes0"] = None if a0 is None else a0 - dfes0   # C1 - DFES at 31 March 2025: included in growth since then, never added
                r["ht0_raw"], r["htb0_raw"] = e["ht"].get(T0), e["htb"].get(T0)
                act = {p: (None if v is None or pd.isna(v) else v) for p, v in e["actual"].items()}
                r["at"] = _entry(act, e["dfes"], ht, htb, dfes0, [d for d in dates if act.get(d) is not None],
                                 lambda T: {"actual_raw": e["actual"].get(T), "ht_raw": e["ht"].get(T), "htb_raw": e["htb"].get(T),
                                            "interpolated_forecasts": T[5:7] != "03"})
                out.setdefault(lvl, {}).setdefault(g, {})[ty] = r
    return out


def _why(v):
    return "missing" if v is None or pd.isna(v) else "zero"


# ------------------------------------------------------------------ v1.10: latest DfT date, interpolation, estimate, monthly net change
def month_end(period):
    """'2026-06' -> date(2026, 6, 30)."""
    y, m = int(period[:4]), int(period[5:7])
    return dt.date(y, m, calendar.monthrange(y, m)[1])


def march_bracket(period):
    """The 31 March anchors around a month: ('2026-03', '2027-03') for '2026-06'; (p, p) for a March."""
    y, m = int(period[:4]), int(period[5:7])
    if m == 3:
        return period, period
    y0 = y if m > 3 else y - 1
    return f"{y0}-03", f"{y0 + 1}-03"


def interp_linear(v0, v1, p0, p1, period):
    """Linear interpolation between two 31 March anchors in elapsed days to the month end (the forecast files' own rule,
    integration_runner aggregate._monthly_matrix); None when an anchor is missing."""
    if v0 is None or v1 is None or pd.isna(v0) or pd.isna(v1):
        return None
    if p0 == p1:
        return float(v0)
    d0, d1, t = month_end(p0), month_end(p1), month_end(period)
    return float(v0) + (float(v1) - float(v0)) * (t - d0).days / (d1 - d0).days


def interpolate_forecasts(inp, dates):
    """In place: every non-March date of `dates` gets its DFES / HT / HTB value interpolated from the bracketing 31 March anchors (the
    inputs must carry them). The file's own monthly value is kept in e["file"][series][date]. Returns the largest relative difference
    between the interpolated and the file value (a consistency check; both follow the same rule)."""
    worst = 0.0
    for geos in inp.values():
        for types in geos.values():
            for e in types.values():
                for T in dates:
                    if T[5:7] == "03":
                        continue
                    p0, p1 = march_bracket(T)
                    for s in SERIES:
                        v = interp_linear(e[s].get(p0), e[s].get(p1), p0, p1, T)
                        f = e[s].get(T)
                        e.setdefault("file", {}).setdefault(s, {})[T] = f
                        if v is not None and f is not None and not pd.isna(f):
                            worst = max(worst, abs(v - f) / max(1.0, abs(f)))
                        e[s][T] = v
    return worst


def _months_after(p0, p1):
    """Months after p0 up to and including p1: ('2025-03', '2025-06') -> ['2025-04', '2025-05', '2025-06']."""
    y, m = int(p0[:4]), int(p0[5:7])
    out = []
    while True:
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        p = f"{y}-{m:02d}"
        if p > p1:
            return out
        out.append(p)


def ev_monthly_change(actual, dfes0, estimate):
    """Monthly net change of the EV actual (v1.10): actual {period: published value excl. buses / HGVs} (quarterly), dfes0 = DFES 31 March
    2025 value (the start; None / zero = no start, the first change is between the first two DfT values), estimate {period: value} (months
    after the latest DfT value). Each change between two DfT values is split equally over its months (exact division, decimals kept);
    estimate months = estimate(month) - previous month (the first from the latest DfT value). Returns [[period, value, 'dft'|'estimate']]."""
    obs = [] if no_baseline(dfes0) else [(T0, float(dfes0))]
    obs += sorted((p, float(v)) for p, v in actual.items() if p > T0 and v is not None and not pd.isna(v))
    out = []
    for (p0, v0), (p1, v1) in zip(obs, obs[1:]):
        ms = _months_after(p0, p1)
        out += [[m, (v1 - v0) / len(ms), "dft"] for m in ms]
    if obs and estimate and obs[-1][0] > T0:          # the estimate continues from the latest DfT value (none without one)
        last_p, prev = obs[-1]
        for p in sorted(x for x in estimate if x > last_p):
            if estimate[p] is None or pd.isna(estimate[p]):
                break
            out.append([p, float(estimate[p]) - prev, "estimate"])
            prev = float(estimate[p])
    return out


def _ev_series_all(files, rel_fmt, value_col, INT):
    """{lvl: {geo: {type: {period: value}}}} of an EV actual / estimate file family at every period (UKPN Total = EPN + LPN + SPN)."""
    out = {}
    for lvl, geo in GEO.items():
        rel = f"{INT}/{rel_fmt.format(lvl=lvl)}"
        if rel not in files or files[rel] is None:
            continue
        a = _csv(files, rel, geo)
        col = value_col(lvl)
        t = a.assign(v=pd.to_numeric(a[col])).groupby([geo, "EV_Type", "period"]).v.sum()
        for (g, ft, p), v in t.items():
            out.setdefault(lvl, {}).setdefault(str(g), {}).setdefault(ft, {})[p] = float(v)
    res = {}
    for lvl, geos in out.items():
        for g, fu in geos.items():
            if lvl == "dno" and g not in DNOS:
                continue
            for ty, types in EV_TYPES.items():
                ps = set.intersection(*[set(fu.get(t, {})) for t in types]) if all(t in fu for t in types) else set()
                res.setdefault(lvl, {}).setdefault(g, {})[ty] = {p: sum(fu[t][p] for t in types) for p in ps}
    if "dno" in res and all(d in res["dno"] for d in DNOS):
        res["dno"]["UKPN Total"] = {ty: {p: sum(res["dno"][d][ty][p] for d in DNOS) for p in set.intersection(*[set(res["dno"][d][ty]) for d in DNOS])}
                                    for ty in EV_TYPES}
    return res


def ev_estimates(files, latest, INT="project/output_processed/integration"):
    """{lvl: {geo: {type: {"period", "value", "dft_period", "monthly": {p: v}}}}}: the embedded SMMT-based estimate (buses / HGVs
    excluded) after the latest DfT period, its latest month and value; geographies without estimate months are absent."""
    est = _ev_series_all(files, "smmt_nowcast_{lvl}.csv", lambda lvl: "value", INT)
    out = {}
    for lvl, geos in est.items():
        for g, types in geos.items():
            for ty, ser in types.items():
                m = {p: v for p, v in ser.items() if latest is None or p > latest}
                if m:
                    p = max(m)
                    out.setdefault(lvl, {}).setdefault(g, {})[ty] = {"period": p, "value": m[p], "dft_period": latest, "monthly": dict(sorted(m.items()))}
    return out


def ev_monthly(files, ev_acc, estimates, INT="project/output_processed/integration"):
    """{lvl: {geo: {type: [[period, value, source]]}}} (ev_monthly_change at every geography and fuel; start = the accuracy entry's dfes0)."""
    act = _ev_series_all(files, "ev_actuals_{lvl}.csv", lambda lvl: "install_count" if lvl == "dno" else "value", INT)
    out = {}
    for lvl, geos in act.items():
        for g, types in geos.items():
            for ty, ser in types.items():
                e = ((ev_acc.get(lvl) or {}).get(g) or {}).get(ty) or {}
                e = e.get("headline") or e          # the chart shows every LSOA (the LAEP accuracy comparison may use fewer)
                est = ((((estimates.get(lvl) or {}).get(g) or {}).get(ty)) or {}).get("monthly") or {}
                out.setdefault(lvl, {}).setdefault(g, {})[ty] = ev_monthly_change(ser, e.get("dfes0"), est)
    return out


def _try_rebase(series, dfes0):
    try:
        return rebase(series, dfes0)
    except NoBaseline:
        if no_baseline(dfes0):
            raise
        return None                    # this forecast has no t0 value: the series is unavailable, the others still compare


def hp_accuracy(inp, dates=(T_MAIN,)):
    out = {}
    for lvl, geos in inp.items():
        for g, types in geos.items():
            for ty, e in types.items():
                dfes0 = e["dfes"].get(T0)
                r = {"dfes0": dfes0, "status": "ok", "baseline": "dfes"}
                if no_baseline(dfes0):         # v1.8.1 (F1): missing or zero
                    r.update(status="no_dfes_baseline", reason="no DFES baseline", baseline=_why(dfes0))
                    out.setdefault(lvl, {}).setdefault(g, {})[ty] = r
                    continue
                ht, htb = _try_rebase(e["ht"], dfes0), _try_rebase(e["htb"], dfes0)
                r["ht0_raw"], r["htb0_raw"] = e["ht"].get(T0), e["htb"].get(T0)
                if ty != "Total":
                    r["status"] = "not_split"     # installations are not split by heat pump type: forecasts only
                    r["at"] = _entry(None, e["dfes"], ht, htb, dfes0, list(dates), None)
                    out.setdefault(lvl, {}).setdefault(g, {})[ty] = r
                    continue
                if no_baseline(e["opening"]):    # v1.8.1 (F1): a zero DFES opening is no baseline either
                    r.update(status="no_dfes_baseline", reason="no DFES 31 March 2025 opening in the actuals", baseline=_why(e["opening"]))
                    out.setdefault(lvl, {}).setdefault(g, {})[ty] = r
                    continue
                inst = e["installs"]
                pos = {T: (e["opening"] + sum(v for p, v in inst.items() if "2025-04" <= p <= T)
                           if all(_months_present(inst, T)) else None) for T in dates}
                r["opening"] = e["opening"]
                r["opening_minus_dfes0"] = e["opening"] - dfes0
                r["fy_installs"] = sum(v for p, v in inst.items() if "2025-04" <= p <= T_MAIN) if all(_months_present(inst, T_MAIN)) else None
                r["at"] = _entry(pos, e["dfes"], ht, htb, dfes0, [T for T in dates if pos.get(T) is not None],
                                 lambda T: {"installs": sum(v for p, v in inst.items() if "2025-04" <= p <= T),
                                            "ht_raw": e["ht"].get(T), "htb_raw": e["htb"].get(T), "interpolated_forecasts": T[5:7] != "03"})
                out.setdefault(lvl, {}).setdefault(g, {})[ty] = r
    return out


def _months_present(inst, T):
    y, m = 2025, 4
    while f"{y}-{m:02d}" <= T:
        yield f"{y}-{m:02d}" in inst
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def area_split(acc_lvl, acc_la, ty, T):
    """Area-split metrics {geo: metrics} for one level ('la' or 'laep'), type and date; scaling over the UKPN LAs (acc_la) with
    complete data for each series. Returns (per-geography metrics, {series: {"k", "las"}})."""
    k = {}
    for s in SERIES:
        A = F = 0.0
        n = 0
        for g, types in acc_la.items():
            e = types.get(ty) or {}
            at = (e.get("at") or {}).get(T)
            if e.get("status") != "ok" or not at or at["actual"] is None or at["forecasts"][s] is None:
                continue
            A += at["actual"] - e["dfes0"]
            F += at["forecasts"][s] - e["dfes0"]
            n += 1
        k[s] = {"k": (A / F) if F else None, "las": n, "actual_additions": A, "forecast_additions": F}
    out = {}
    for g, types in acc_lvl.items():
        e = types.get(ty) or {}
        at = (e.get("at") or {}).get(T)
        if e.get("status") != "ok" or not at:
            continue
        b = e["dfes0"]
        fc = {s: (None if at["forecasts"][s] is None or k[s]["k"] is None else b + k[s]["k"] * (at["forecasts"][s] - b)) for s in SERIES}
        out[g] = dict(metrics(at["actual"], b, fc), forecasts=fc)
    return out, k


def laep_lookup(path):
    """LAEP list from the LA-LAEP lookup: {laep: {"informed": "Yes"/"No", "las": [codes]}} (districts, unitaries and boroughs; the
    county rows are upper-tier participants), plus the county councils that participate."""
    lk = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    lk = lk[lk.LAEP != ""]
    lower = lk[lk.Type != "Counties"]
    out = {}
    for laep, grp in lower.groupby("LAEP"):
        inf = sorted(set(grp["Informed DFES"]))
        if len(inf) != 1:
            raise ValueError(f"{laep}: mixed 'Informed DFES' flags {inf}")
        out[laep] = {"informed": inf[0], "las": sorted(grp.ID_CODE)}
    counties = sorted(lk[lk.Type == "Counties"].NAME)
    return out, counties


def coverage_text(laeps, counties):
    """A5 wording, from the lookup: '62 local authorities (...) in 14 LAEPs; Essex, Norfolk and Suffolk County Councils also ...'."""
    n_la = sum(len(v["las"]) for v in laeps.values())
    text = f"{n_la} local authorities (districts, unitaries and London boroughs) in {len(laeps)} LAEPs"
    if not counties:
        return text + "."
    names = counties[0] if len(counties) == 1 else ", ".join(counties[:-1]) + " and " + counties[-1]
    return text + f"; {names} County Council{'s' if len(counties) > 1 else ''} also participate{'' if len(counties) > 1 else 's'} as upper-tier councils."


def overview(acc, laeps, T=T_MAIN, ty="Total", excluded=None):
    """LAEP table and summary for one technology (acc = {lvl: {geo: {type: entry}}}); excluded = {laep: reason} left out of the counts
    (v1.10: from review_laep_geo; default EXCLUDED_LAEPS)."""
    excl = dict(EXCLUDED_LAEPS if excluded is None else excluded)
    split, k = area_split(acc.get("laep", {}), acc.get("la", {}), ty, T)
    rows = []
    for name in sorted(laeps):
        e = (acc.get("laep", {}).get(name) or {}).get(ty) or {}
        at = (e.get("at") or {}).get(T)
        rows.append({"laep": name, "informed": laeps[name]["informed"], "control": laeps[name]["informed"] != "Yes",
                     "excluded": name in excl, "reason": excl.get(name), "las": len(laeps[name]["las"]),
                     "status": e.get("status", "missing"), "dfes0": e.get("dfes0"), "c1_minus_dfes0": e.get("c1_minus_dfes0"), "comparable": e.get("comparable"),
                     "ev_caveat": ev_variance_caveat(e.get("c1_minus_dfes0"), name) if "c1_minus_dfes0" in e else None,
                     "actual": at["actual"] if at else None, "series": at["series"] if at else None, "closest": at["closest"] if at else None,
                     "closest_tied": at["closest_tied"] if at else [],
                     "laep_effect": at["laep_effect"] if at else "unavailable", "tresp_effect": at["tresp_effect"] if at else "unavailable",
                     "split": split.get(name)})
    inc = [r for r in rows if not r["excluded"] and r["series"]]
    groups = {"all": inc, "informed": [r for r in inc if not r["control"]], "control": [r for r in inc if r["control"]]}
    summary = {}
    for gname, rs in groups.items():
        d = {"n": len(rs)}
        for basis in ("raw", "split"):
            eff = [(r["laep_effect"] if basis == "raw" else (r["split"] or {}).get("laep_effect", "unavailable")) for r in rs]
            tr = [(r["tresp_effect"] if basis == "raw" else (r["split"] or {}).get("tresp_effect", "unavailable")) for r in rs]
            d[basis] = {"ht_closer": eff.count("closer"), "ht_further": eff.count("further"), "equal": eff.count("equal"),
                        "unavailable": eff.count("unavailable"), "share_ht_closer": (eff.count("closer") / len(rs)) if rs else None,
                        "dfes_closer": tr.count("closer"), "dfes_further": tr.count("further"), "dfes_equal": tr.count("equal"),
                        "dfes_unavailable": tr.count("unavailable")}
        summary[gname] = d
    tae = {}
    for basis in ("raw", "split"):
        tae[basis] = {}
        for s in SERIES:
            vals = [((r["series"] or {}).get(s) if basis == "raw" else ((r["split"] or {}).get("series") or {}).get(s)) for r in inc]
            tae[basis][s] = None if any(v is None for v in vals) else sum(abs(v["variance"]) for v in vals)
    return {"date": T, "type": ty, "rows": rows, "summary": summary, "total_abs_error": tae, "scaling": k,
            "all_forecasts_above": sum(1 for r in inc if all(v is not None and v["forecast"] > r["actual"] for v in r["series"].values())),
            "included": [r["laep"] for r in inc], "excluded": {n: excl[n] for n in excl if n in laeps}}


def build(files, hp_ukpn, lookup_path, ev_latest=None, excluded=None, laep_comparable=None, coverage_text_override=None, hp_latest=None):
    """Everything the page embeds: {"ev", "hp", "overview", "laeps", "coverage", "constants", "ev_estimate", "ev_monthly"}.
    v1.10: EV headline date ev_t = the latest DfT quarter (forecasts interpolated between 31 March anchors); excluded = {laep: reason}
    from review_laep_geo (None: EXCLUDED_LAEPS)."""
    ev_t = ev_latest if ev_latest and ev_latest > T_MAIN else T_MAIN
    ev_dates = [T_MAIN] + ([ev_t] if ev_t != T_MAIN else [])
    anchors = sorted({a for d in ev_dates for a in march_bracket(d)})
    inp = ev_inputs(files, sorted(set([T0] + ev_dates + anchors)))
    interp_check = interpolate_forecasts(inp, ev_dates)
    ev = ev_accuracy(inp, ev_dates)
    est = ev_estimates(files, ev_latest)
    # user decision 2026-12-17 (D): heat pumps at the latest actual month (installed position = DFES 31 March 2025 opening + installations since
    # April 2025, provisional), forecasts interpolated to that month end with the same day-based rule; 31 March 2026 kept as a second date
    hp_t = hp_latest if hp_latest and hp_latest > T_MAIN else T_MAIN
    hp_dates = [T_MAIN] + ([hp_t] if hp_t != T_MAIN else [])
    hp_inp = hp_inputs(files, hp_ukpn, sorted({T0, T_MAIN} | set(hp_dates) | {a for d in hp_dates for a in march_bracket(d)}))
    hp_interp_check = interpolate_forecasts(hp_inp, hp_dates)
    hp = hp_accuracy(hp_inp, tuple(hp_dates))
    comparable = apply_comparable(ev, hp, laep_comparable, ev_dates, hp_dates) if laep_comparable else None
    laeps, counties = laep_lookup(lookup_path)
    uk_c1d = (((ev.get("dno") or {}).get("UKPN Total") or {}).get("Total") or {}).get("c1_minus_dfes0")
    return {"constants": {"t0": T0, "t_main": T_MAIN, "ev_dates": ev_dates, "hp_dates": hp_dates, "rag": RAG_THRESHOLDS,
                          "ev_t": ev_t, "ev_t_interpolated": ev_t[5:7] != "03", "ev_interp_anchors": list(march_bracket(ev_t)),
                          "ev_interp_rule": "linear between the 31 March anchors in elapsed days to the month end (the forecast files' monthly rule)",
                          "ev_interp_check": interp_check, "hp_t": hp_t, "hp_t_interpolated": hp_t[5:7] != "03",
                          "hp_interp_anchors": list(march_bracket(hp_t)), "hp_interp_check": hp_interp_check,
                          "equal_tol_pp": EQUAL_TOL_PP, "key": KEY, "short": SHORT, "rebase_note": REBASE_NOTE,
                          "ev_actual_basis": "published", "ev_note": EV_NOTE, "ev_note_ht_published": EV_NOTE_HT_PUBLISHED,
                          "ev_no_dfes_note": EV_NO_DFES_NOTE, "ev_growth_note": EV_GROWTH_NOTE, "ukpn_ev_c1_minus_dfes0": uk_c1d,
                          "ev_variance_caveat": ev_variance_caveat(uk_c1d, "UKPN Total")},
            "ev": ev, "hp": hp, "ev_estimate": {lvl: {g: {t: {k: v for k, v in x.items() if k != "monthly"} for t, x in ts.items()} for g, ts in gs.items()}
                                                for lvl, gs in est.items()},
            "ev_monthly": ev_monthly(files, ev, est),
            "overview": {"ev": overview(ev, laeps, T=ev_t, excluded=excluded), "hp": overview(hp, laeps, T=hp_t, excluded=excluded)},
            "laeps": laeps, "coverage": dict({"las": sum(len(v["las"]) for v in laeps.values()), "laeps": len(laeps), "counties": counties,
                                              "computed_text": coverage_text(laeps, counties)},
                                             text=coverage_text_override or coverage_text(laeps, counties),
                                             text_source="user-supplied wording (2026-12-17)" if coverage_text_override else "computed from the LA-LAEP lookup"),
            "laep_comparable": comparable}


def apply_comparable(ev, hp, cmp, ev_dates, hp_dates=(T_MAIN,)):
    """User decision 2026-12-17 (A): LAEP-level accuracy entries are recomputed over the LSOAs where DFES, HT and HTB all have forecast data
    (cmp = review_laep_geo.comparable_inputs), for every LAEP whose comparable list is smaller than its full list; the full-list (headline)
    values the charts show are kept under entry["headline"] (dfes0, c1_minus_dfes0, actual0_raw, at), and entry["comparable"] = {"lsoas", "of"}.
    LAEPs where every LSOA has forecast data keep their entries unchanged (the recomputation over all LSOAs is checked to reproduce them).
    Returns {"ev"|"hp": {laep: {"lsoas", "of", "replaced", "reproduced_max_rel_diff"}}}."""
    out = {}
    for tech, acc, data in (("ev", ev, cmp.get("ev") or {}), ("hp", hp, cmp.get("hp") or {})):
        if tech == "ev":
            inp = {"laep": data}
            interpolate_forecasts(inp, ev_dates)
            new = ev_accuracy(inp, ev_dates).get("laep", {})
        else:
            inp = {"laep": data}
            interpolate_forecasts(inp, list(hp_dates))
            new = hp_accuracy(inp, tuple(hp_dates)).get("laep", {})
        for lp, inf in ((cmp.get("info") or {}).get(tech) or {}).items():
            rec = {"lsoas": inf["lsoas"], "of": inf["of"], "replaced": False, "reproduced_max_rel_diff": None}
            full_types = (acc.get("laep") or {}).get(lp) or {}
            if inf["lsoas"] == inf["of"]:          # same list: the recomputation must reproduce the embedded entry
                worst = 0.0
                for ty, e in (new.get(lp) or {}).items():
                    f = full_types.get(ty) or {}
                    for T, a in (e.get("at") or {}).items():
                        b = (f.get("at") or {}).get(T) or {}
                        vals = [(a.get("actual"), b.get("actual"))] + [((a.get("forecasts") or {}).get(s), (b.get("forecasts") or {}).get(s)) for s in SERIES]
                        for x, y in vals:
                            if x is not None and y is not None:
                                worst = max(worst, abs(x - y) / max(1.0, abs(y)))
                            elif (x is None) != (y is None):
                                worst = float("inf")
                rec["reproduced_max_rel_diff"] = worst
            elif inf["lsoas"]:
                for ty, e in (new.get(lp) or {}).items():
                    f = full_types.get(ty) or {}
                    e["comparable"] = {"lsoas": inf["lsoas"], "of": inf["of"]}
                    e["headline"] = {k: f.get(k) for k in ("status", "dfes0", "c1_minus_dfes0", "actual0_raw", "at", "latest", "opening", "fy_installs")}
                    full_types[ty] = e
                rec["replaced"] = True
            out.setdefault(tech, {})[lp] = rec
    return out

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

Accuracy at a date T (31 March 2026; EV also the latest C1 quarter, with interpolated monthly forecasts):
  variance = actual - forecast;  pct = (actual - forecast) / forecast * 100  (negative = forecast above actual)
  RAG on |pct| (PROVISIONAL thresholds, RAG_THRESHOLDS); closest = lowest |pct|
  LAEP effect = HT vs HTB, tRESP effect = DFES vs HT: "closer" when the first series' |pct| is lower by more than EQUAL_TOL_PP,
  "further" when higher, "equal" within the tolerance, "unavailable" when either is missing.
  additions ratio = (actual - DFES(t0)) / (forecast - DFES(t0)) (actual additions / forecast additions since 31 March 2025).
Area-split test (LA and LAEP): each series' additions are scaled so the sum over the UKPN local authorities with complete data
equals the actual additions there (k = sum A_add / sum F_add; for EV A_add = published actual - DFES(t0), so the scaled forecasts sum
to the published actuals); scaled forecast = DFES(t0) + k * F_add. Removes the level bias, leaving the geographic split. Same metrics.
"""
import io

import pandas as pd

T0 = "2025-03"
T_MAIN = "2026-03"
SERIES = ("dfes", "ht", "htb")
SHORT = {"dfes": "DFES 2026", "ht": "HT", "htb": "HTB"}
# PROVISIONAL thresholds (single place; Part C): Green |pct| <= 10, Amber <= 25, Red > 25
RAG_THRESHOLDS = {"green": 10.0, "amber": 25.0, "label": "provisional thresholds"}
EQUAL_TOL_PP = 0.05          # |pct| differences within half the displayed precision (0.1 pp) count as equal
EXCLUDED_LAEPS = {"Hounslow LAEP": "forecast and actual geographies differ for this LAEP (Vector review 2026-12-08); shown for information, "
                                   "excluded from portfolio counts"}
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
    "EV Chargers": "Actual – home EV chargers notified to UK Power Networks.",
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
PLAIN_EXCLUDED = {"Hounslow LAEP": "forecast and actual geographies differ for this LAEP; shown for information and left out of the counts"}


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
            excl[n] = PLAIN_EXCLUDED.get(n, why)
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
                r["at"] = _entry(pos, e["dfes"], ht, htb, dfes0, list(dates),
                                 lambda T: {"installs": sum(v for p, v in inst.items() if "2025-04" <= p <= T),
                                            "ht_raw": e["ht"].get(T), "htb_raw": e["htb"].get(T), "interpolated_forecasts": False})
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


def overview(acc, laeps, T=T_MAIN, ty="Total"):
    """LAEP table and summary for one technology (acc = {lvl: {geo: {type: entry}}})."""
    split, k = area_split(acc.get("laep", {}), acc.get("la", {}), ty, T)
    rows = []
    for name in sorted(laeps):
        e = (acc.get("laep", {}).get(name) or {}).get(ty) or {}
        at = (e.get("at") or {}).get(T)
        rows.append({"laep": name, "informed": laeps[name]["informed"], "control": laeps[name]["informed"] != "Yes",
                     "excluded": name in EXCLUDED_LAEPS, "reason": EXCLUDED_LAEPS.get(name), "las": len(laeps[name]["las"]),
                     "status": e.get("status", "missing"), "dfes0": e.get("dfes0"), "c1_minus_dfes0": e.get("c1_minus_dfes0"),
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
            "included": [r["laep"] for r in inc], "excluded": {n: EXCLUDED_LAEPS[n] for n in EXCLUDED_LAEPS if n in laeps}}


def build(files, hp_ukpn, lookup_path, ev_latest=None):
    """Everything the page embeds: {"ev", "hp", "overview", "laeps", "coverage", "constants"}."""
    ev_dates = [T_MAIN] + ([ev_latest] if ev_latest and ev_latest > T_MAIN else [])
    ev = ev_accuracy(ev_inputs(files, [T0] + ev_dates), ev_dates)
    hp = hp_accuracy(hp_inputs(files, hp_ukpn, [T0, T_MAIN]), (T_MAIN,))
    laeps, counties = laep_lookup(lookup_path)
    uk_c1d = (((ev.get("dno") or {}).get("UKPN Total") or {}).get("Total") or {}).get("c1_minus_dfes0")
    return {"constants": {"t0": T0, "t_main": T_MAIN, "ev_dates": ev_dates, "hp_dates": [T_MAIN], "rag": RAG_THRESHOLDS,
                          "equal_tol_pp": EQUAL_TOL_PP, "key": KEY, "short": SHORT, "rebase_note": REBASE_NOTE,
                          "ev_actual_basis": "published", "ev_note": EV_NOTE, "ev_note_ht_published": EV_NOTE_HT_PUBLISHED,
                          "ev_no_dfes_note": EV_NO_DFES_NOTE, "ev_growth_note": EV_GROWTH_NOTE, "ukpn_ev_c1_minus_dfes0": uk_c1d,
                          "ev_variance_caveat": ev_variance_caveat(uk_c1d, "UKPN Total")},
            "ev": ev, "hp": hp,
            "overview": {"ev": overview(ev, laeps), "hp": overview(hp, laeps)},
            "laeps": laeps, "coverage": {"las": sum(len(v["las"]) for v in laeps.values()), "laeps": len(laeps), "counties": counties,
                                         "text": coverage_text(laeps, counties)}}

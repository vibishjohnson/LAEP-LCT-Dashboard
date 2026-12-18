"""
Four-technology OFFLINE build (Phase 21): a standalone LCT_Dashboard_<YYYY-MM-DD>.html (viewer edition since the approved
presentation change of 2026-12-14; builds before it wrote dashboard_review.html).
It never writes to the live dashboard, published files, pins or release state.

  python -m data_manager.review_build --out review_build/<name> [--mcs-candidate MCSC-...] [--charger-candidate EVCC-...]
                                      [--ev-split EVBT-...] [--smmt-candidate SMMT-...|LIVE] [--c1-workspace <dir>]
  (omitted ids default to the newest candidates built from the current inputs and the newest valid EV body-type split of
  the C1 release in force; the selection is always checked by review_status.validate_selection and refused, exit code 2,
  if missing, tampered, failed-QA or stale)

Data (all embedded, gzip + base64, served to the page's own fetch() calls by an offline shim):
  EV            live C1 actuals and the SMMT nowcast WITHOUT BUSES AND HGVs (approved 2026-12-03, review builds only):
                review value = live value - (Buses + HGV) of the selected EV body-type split (data_manager.ev_bodytype) at the same
                period / geography / fuel; the nowcast months subtract the latest actual period's Buses + HGV (held flat);
                data_manager.review_ev_exclusion. Forecasts (DFES / NESO) and metadata are byte copies.
                SMMT nowcast source (approved by user 2026-12-17): a selected sealed, VALIDATED SMMT nowcast candidate
                (--smmt-candidate SMMT-...; default the newest valid one whose baseline is the latest C1 actual) replaces the live
                smmt_nowcast_{dno,la,laep}.csv + manifest as a whole; with no valid candidate the live nowcast files are embedded.
                Recorded in build_manifest.json "smmt_nowcast" (analyst documents only).
  Heat Pump     the sealed MCS candidate staged exactly as data_manager.mcs.publish would publish it
  Solar PV      the same staging (approved by user 2026-12-10, Review v1.9): installations of 4 kW or less, MCS + LCT Register
                additions (MPAN de-duplication; fallback b for MCS records with unusable MPANs, approved by user 2026-12-14, Review
                v1.9.1), kW, one series with its MCS / LCT composition from the solar_pv_series files;
                DFES 2026 <=4 kW band as a labelled reference only
  EV Chargers   the sealed charger candidate (data_manager.chargers): domestic notified chargers in the existing
                EV Charger rows; public (ZapMap) devices / connectors / locations and non-domestic / V2G as separate traces
Page: the live dashboard.html with the reviewed HP / Solar presentation patch (data_manager.mcs.dashboard_patch) and
review-only additions (banner, vintages, extra traces / KPIs, self-test). Plotly 1.58.5 and PapaParse 5.4.1 (the
versions the live page loads from CDNs) are inlined from review_build/vendor with SHA-256 checks.
"""
import base64
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
from html import escape as html_escape

import pandas as pd

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = "project/output_processed"
INT = f"{OUT}/integration"
FETCHED = [f"{OUT}/dashboard_comparison_{x}.csv" for x in ("dno_monthly", "la", "laep", "lsoa")] + [
    f"{INT}/{n}" for n in ("ev_actuals_dno.csv", "ev_actuals_la.csv", "ev_actuals_laep.csv", "hp_actuals_dno.csv", "hp_actuals_la.csv",
                           "hp_actuals_laep.csv", "hp_metadata.json", "hp_monthly_forecast_dno.csv", "hp_monthly_forecast_la.csv",
                           "hp_monthly_forecast_laep.csv", "metadata.json", "monthly_forecast_dno.csv", "monthly_forecast_la.csv",
                           "monthly_forecast_laep.csv", "smmt_nowcast_manifest.json", "smmt_nowcast_dno.csv", "smmt_nowcast_la.csv",
                           "smmt_nowcast_laep.csv")]
VENDOR = {"plotly": ("plotly-1.58.5.min.js", "60f2b60a8b0e6f1212061db4cf56e1e45660d8cd5f77aabee2679c7d0701f57b",
                     '<script src="https://cdn.plot.ly/plotly-latest.min.js"></script>'),
          "papaparse": ("papaparse-5.4.1.min.js", "b8e870c5d2b29772f10c9fa9a693c8b896aac8540ed6701e3cc6304c683febdb",
                        '<script src="https://cdn.jsdelivr.net/npm/papaparse@5.4.1/papaparse.min.js"></script>')}
# Approved presentation change (user 2026-12-14): the page is a clean viewer dashboard "as pushed on the update date" - no test
# banner, no review / build / method wording, no ids; plain-English labels. Figures, methods and embedded data are unchanged.
PAGE_TITLE = "LAEP Low Carbon Technology Dashboard"
OUTPUT_PREFIX = "LCT_Dashboard_"          # output file: LCT_Dashboard_<YYYY-MM-DD>.html (UK date of the build)
LEGACY_OUTPUT = "dashboard_review.html"  # builds made before 2026-12-14
# Visible-text denylist (word-boundary aware; checked on the rendered page by the self-test and the browser runner, and on the
# static markup by data QA): [label, regex, case-insensitive]
DENYLIST = [["C1", r"(?<![A-Za-z0-9])C1(?![A-Za-z0-9])", False], ["Policy B", r"\bPolicy B\b", True], ["MCS_IMPORT", r"MCS_IMPORT", True],
            ["VEH01", r"\bVEH01", True], ["EVBT", r"\bEVBT", True], ["candidate", r"\bcandidates?\b", True],
            ["review build", r"\breview builds?\b", True], ["Review v", r"\bReview v\d", True], ["NOT LIVE", r"\bnot live\b", True],
            ["seal", r"\bseal(s|ed)?\b", True], ["SHA-256", r"\bSHA-?256\b", True], ["MCSC-", r"\bMCSC-", False], ["EVCC-", r"\bEVCC-", False]]
# further internal jargon kept off the page (same checks)
JARGON = [["Policy A/B/C", r"\bPolicy [ABC]\b", False], ["LCT_*", r"\bLCT_[A-Z]", False], ["Lct_BB", r"\bLct_BB", False],
          ["fingerprint", r"\bfingerprint", True], ["rebased onto", r"\brebased onto\b", True], ["LCT Register", r"\bLCT Register\b", True],
          ["MPAN", r"\bMPAN\b", False], ["review", r"\breview\b", True], ["nowcast", r"\bnowcast", True], ["VEH0", r"\bVEH0\d", True],
          ["method version", r"\bmethod version", True]]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
REVIEW_VERSION = "Review v1.10"   # v1.10 (dashboard updates approved by user 2026-12-17): EV headline at the latest DfT quarter (forecasts
# interpolated between 31 March anchors), EV estimate card, notes moved below the charts, EV cumulative chart removed, EV monthly net change
# (DfT quarters split equally, SMMT-based estimate after the latest quarter), hover labels kept inside the page, "Home chargers (actual)",
# LAEP LSOA-list consistency check (review_laep_geo; Hounslow counted). Earlier: Review v1.9.1.
# v1.9 (approved by user 2026-12-10): Solar PV <= 4 kW, MCS + LCT additions, kW, DFES <= 4 kW band only;
# v1.9.1 (approved by user 2026-12-14, option b): Solar PV fallback b - LCT records that are a postcode / date / capacity (Policy B
# POSSIBLE) match to an MCS solar record with an unusable MPAN are MCS duplicates, one-to-one (data_manager.mcs.connection.FALLBACK_RULE)
SOLAR_DEDUP_TEXT = ("whose MPAN has no MCS solar record, and that are not a postcode, date and capacity match (one-to-one) to an MCS solar "
                    "record with an unusable MPAN (approved by user 2026-12-14)")
# D4 (approved by user 2026-12-08): FY 2025/26 heat pump figures are labelled PROVISIONAL (page note, KPI, sources table, docs)
HP_FY_PROVISIONAL = ("PROVISIONAL: FY 2025/26 heat pump additions may change as later MCS months confirm LCT Register records as MCS "
                     "duplicates.")
# the same D4 label in viewer wording (page note); HP_FY_PROVISIONAL stays in the analyst documents
HP_FY_PROVISIONAL_PLAIN = ("PROVISIONAL: FY 2025/26 heat pump figures may change as later MCS data confirm which DNO connection "
                           "notifications duplicate MCS certificates.")


class BuildError(RuntimeError):
    pass


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _sha_file(p):
    return _sha(open(p, "rb").read())


# ------------------------------------------------------------------ viewer header, dates and file name
def uk_date(now_utc):
    """Calendar date in the UK (Europe/London) of a UTC datetime; falls back to the GMT / BST rule when no tz database is installed."""
    try:
        from zoneinfo import ZoneInfo
        return now_utc.astimezone(ZoneInfo("Europe/London")).date()
    except Exception:          # noqa: BLE001 - Windows without tzdata
        def last_sunday(m):
            d = dt.datetime(now_utc.year, m, 31, 1, tzinfo=dt.timezone.utc)
            return d - dt.timedelta(days=(d.weekday() + 1) % 7)
        bst = last_sunday(3) <= now_utc < last_sunday(10)
        return (now_utc + dt.timedelta(hours=1 if bst else 0)).date()


def long_date(d):
    """date -> '14 December 2026'."""
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def month_name(period):
    """'2026-10' -> 'October 2026'."""
    return f"{MONTHS[int(period[5:7]) - 1]} {period[:4]}"


def month_ranges(periods):
    """['2024-04', ..., '2024-09', '2025-12', '2026-05'] -> 'April–September 2024, December 2025 and May 2026' (consecutive months joined)."""
    ps = sorted({p for p in periods if p})
    runs = []
    for p in ps:
        y, m = int(p[:4]), int(p[5:7])
        if runs and (runs[-1][1][0] * 12 + runs[-1][1][1]) + 1 == y * 12 + m:
            runs[-1][1] = (y, m)
        else:
            runs.append([(y, m), (y, m)])
    txt = []
    for (y0, m0), (y1, m1) in runs:
        if (y0, m0) == (y1, m1):
            txt.append(f"{MONTHS[m0 - 1]} {y0}")
        elif y0 == y1:
            txt.append(f"{MONTHS[m0 - 1]}–{MONTHS[m1 - 1]} {y0}")
        else:
            txt.append(f"{MONTHS[m0 - 1]} {y0}–{MONTHS[m1 - 1]} {y1}")
    return txt[0] if len(txt) == 1 else ", ".join(txt[:-1]) + " and " + txt[-1] if txt else ""


def latest_data_line(cutoffs, nowcast_shown=True):
    """The header's 'Latest data' line, from the months the embedded data reach (never hard-coded)."""
    c = cutoffs or {}
    parts = []
    hp, pv = c.get("hp_actual"), c.get("solar_actual")
    if hp and hp == pv:
        parts.append(f"Heat pumps and solar PV to {month_name(hp)}")
    else:
        parts += [f"{n} to {month_name(v)}" for n, v in (("Heat pumps", hp), ("Solar PV", pv)) if v]
    if c.get("chargers_actual"):
        parts.append(f"EV chargers to {month_name(c['chargers_actual'])}")
    if c.get("ev_actual"):
        nc = c.get("ev_nowcast")
        parts.append(f"Electric vehicles to {month_name(c['ev_actual'])}"
                     + (f" (estimates to {month_name(nc)})" if nowcast_shown and nc and nc > c["ev_actual"] else ""))
    return " · ".join(parts)


def output_name(d):
    """UK build date -> 'LCT_Dashboard_2026-12-14.html'."""
    return f"{OUTPUT_PREFIX}{d.isoformat()}.html"


def output_html(out_dir):
    """The page of a build folder: the file named in build_manifest.json, else the only LCT_Dashboard_*.html, else the legacy name."""
    p = os.path.join(out_dir, "build_manifest.json")
    if os.path.exists(p):
        try:
            f = (json.load(open(p, encoding="utf-8")).get("output") or {}).get("file")
        except (OSError, ValueError):
            f = None
        if f and os.path.exists(os.path.join(out_dir, f)):
            return os.path.join(out_dir, f)
    import glob
    new = sorted(glob.glob(os.path.join(out_dir, OUTPUT_PREFIX + "*.html")))
    return new[-1] if new else os.path.join(out_dir, LEGACY_OUTPUT)


def deny_hits(text, lists=None):
    """[(label, matched text)] of every denylist / jargon term in `text` (viewer-visible text)."""
    import re
    out = []
    for label, rx, ci in (lists if lists is not None else DENYLIST + JARGON):
        for m in re.finditer(rx, text or "", re.I if ci else 0):
            out.append((label, text[max(0, m.start() - 40):m.end() + 40]))
    return out


# ------------------------------------------------------------------ data assembly
def _replace_rows(data, tech, new_rows):
    """Replace the lines of one tech_type in a comparison CSV; every other line is kept byte-for-byte and in order."""
    from data_manager.mcs import publish as PUB
    eol, hline, head, rows = PUB._split_lines(data)
    block = new_rows.reindex(columns=head).to_csv(index=False, header=False, lineterminator=eol).split(eol)[:-1]
    first = next((i for i, (_, t) in enumerate(rows) if t == tech), len(rows))
    keep = [ln for ln, t in rows if t != tech]
    pos = sum(1 for _, t in rows[:first] if t != tech)
    return (eol.join([hline] + keep[:pos] + block + keep[pos:]) + eol).encode("utf-8")


HP_FORECASTS = [f"{INT}/hp_monthly_forecast_{x}.csv" for x in ("dno", "la", "laep")]


def regulatory_position(period):
    """'YYYY-MM' -> (anchor year of the preceding 31 March, months elapsed since it: 0 for March ... 12 for the next March)."""
    y, m = int(period[:4]), int(period[5:7])
    return (y, m - 3) if m >= 4 else (y - 1, m + 9)


def linear_monthly(data):
    """Rebuild the monthly values of an HP monthly forecast file from its own 31 March anchors with exactly 12 equal
    monthly steps per regulatory year (value = A(start) + (A(end) - A(start)) * months / 12). Anchor rows and every other
    column are kept byte-for-byte; declines between anchors are preserved. Returns (bytes, report)."""
    text = data.decode("utf-8")
    eol = "\r\n" if "\r\n" in text else "\n"
    df = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False)
    geo = next(c for c in ("DNO", "LAD22CD", "LAEP") if c in df.columns)
    key = [geo, "forecast_source", "forecast_scenario", "dfes_pathway", "building_block_id", "technology_detail", "metric"]
    anchor = df.is_anchor.str.lower() == "true"
    if not (df.loc[anchor, "period"].str[5:7] == "03").all():
        raise BuildError("HP forecast anchors are not all at 31 March")
    A = {(tuple(r[k] for k in key), int(r["period"][:4])): float(r["value"]) for _, r in df[anchor].iterrows()}
    new, missing = [], 0
    for idx, r in df[~anchor].iterrows():
        k = tuple(r[c] for c in key)
        y0, n = regulatory_position(r["period"])
        a0, a1 = A.get((k, y0)), A.get((k, y0 + 1))
        if a0 is None or a1 is None:
            missing += 1
            continue
        new.append((idx, repr(a0 + (a1 - a0) * n / 12)))
    for idx, v in new:
        df.at[idx, "value"] = v
    out = df.to_csv(index=False, lineterminator=eol).encode("utf-8")
    return out, {"rows": len(df), "anchors": int(anchor.sum()), "reinterpolated": len(new), "without_anchors": missing}


HP_PARAM_BB = {"Domestic heat pump": "Lct_BB005", "Domestic hybrid heat pump": "Lct_BB006"}
HP_CONTROL_SCENARIO = "HolisticTransition"


def hp_network_controls(path):
    """UKPN network-level DFES 2026 Heat Pump totals from the workbook's own "QC report" sheet: the 'Network-level (unrounded)'
    rows (Licence Area UKPN, Holistic Transition) for domestic heat pumps (Lct_BB005) and hybrids (Lct_BB006), every year,
    plus the 'Disaggregated (rounded)' rows (the LSOA sum) for QA. The workbook gives no EPN / LPN / SPN totals. Read-only.
    Returns {"network": {bb: {year: value}}, "disaggregated": {...}}; year = regulatory year (Y = stock at 31 March Y+1)."""
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        if "QC report" not in wb.sheetnames:
            raise BuildError(f"{os.path.basename(path)}: no 'QC report' sheet (network-level totals unavailable)")
        rows = list(wb["QC report"].iter_rows(values_only=True))
    finally:
        wb.close()
    col = "Network-level (unrounded) or Disaggregated"
    hi = next((i for i, r in enumerate(rows) if r and col in r), None)
    if hi is None:
        raise BuildError("QC report: network-level table header not found")
    ix = {v: j for j, v in enumerate(rows[hi]) if v is not None}
    years = {int(v): j for v, j in ix.items() if isinstance(v, (int, float))}
    out = {"network": {}, "disaggregated": {}}
    for r in rows[hi + 1:]:
        if not r or r[ix["Licence Area"]] != "UKPN" or r[ix["Scenario World"]] != HP_CONTROL_SCENARIO or r[ix["Parameter"]] not in HP_PARAM_BB:
            continue
        kind = str(r[ix[col]] or "")
        key = "network" if kind.startswith("Network-level") else "disaggregated" if kind.startswith("Disaggregated") else None
        if key:
            out[key][HP_PARAM_BB[r[ix["Parameter"]]]] = {y: float(r[j]) for y, j in years.items()}
    for key in out:
        for bb in HP_PARAM_BB.values():
            if bb not in out[key] or sorted(out[key][bb]) != list(range(2024, 2051)):
                raise BuildError(f"QC report: {key} {bb} {HP_CONTROL_SCENARIO} values missing for some of 2024-2050")
    return out


def hp_ukpn_monthly(annual, periods):
    """Monthly series from 31 March values (regulatory year Y -> 31 March Y+1) with the same 12-equal-step rule as
    linear_monthly; March periods carry the source value exactly."""
    A = {y + 1: v for y, v in annual.items()}
    out = {}
    for p in periods:
        if p[5:7] == "03":
            out[p] = A[int(p[:4])]
        else:
            y0, n = regulatory_position(p)
            out[p] = A[y0] + (A[y0 + 1] - A[y0]) * n / 12
    return out


BASE_FY = ("2025-04", "2026-03")   # FY 2025/26: opens at the DFES 31 March 2025 stock; the heat pump sensitivity baseline year


def _fy_start(period):
    return int(period[:4]) - (1 if int(period[5:7]) < 4 else 0)


def hp_baselines(actuals):
    """Heat pump sensitivity baselines and the later-year DFES opening diagnostic, from the staged hp_actuals_<lvl> frames
    ({lvl: (frame, geo_col)}). The publication carries a per-financial-year DFES opening (dfes_opening_stock of FY Y = DFES stock at
    31 March Y) and a financial-year-to-date actual_cumulative_count, so a candidate spanning several financial years has one opening
    per year. The review keeps ONE anchor, the DFES 31 March 2025 stock (FY 2025/26 rows): baseline = that opening + FY 2025/26
    installations (cumulative at 2026-03). Later openings are never used to re-anchor; they are returned only as a diagnostic next to
    the review's own position at the same date (31 March 2025 opening + every installation since April 2025).
    Returns (hp_base {lvl: {geo: {opening, fy_installs}}}, diag {lvl: {geo: [{fy, anchor_date, dfes_opening, review_position, ...}]}})."""
    hp_base, diag = {}, {}
    for lvl, (a_, geo_col) in actuals.items():
        a_ = a_.assign(_fy=a_.period.map(_fy_start))
        for g, grp in a_.groupby(geo_col):
            grp = grp.sort_values("period")
            ops = {}
            for fy, fg in grp.groupby("_fy"):
                op_ = fg.dfes_opening_stock.dropna().unique()
                if len(op_) > 1:
                    raise BuildError(f"hp_actuals_{lvl} {g}: more than one DFES opening value within FY {fy}/{str(fy + 1)[2:]}")
                ops[fy] = float(op_[0]) if len(op_) else None
            base_fy = _fy_start(BASE_FY[0])
            fy_ = grp[grp.period == BASE_FY[1]].actual_cumulative_count
            opening = ops.get(base_fy)
            hp_base.setdefault(lvl, {})[str(g)] = {"opening": opening, "fy_installs": float(fy_.iloc[0]) if len(fy_) else None}
            for fy in sorted(f for f in ops if f > base_fy):
                upto = grp[(grp.period >= BASE_FY[0]) & (grp.period <= f"{fy}-03")]
                complete = len(upto) == 12 * (fy - base_fy)
                pos = opening + float(upto.actual_install_count.sum()) if opening is not None and complete else None
                d = ops[fy]
                diag.setdefault(lvl, {}).setdefault(str(g), []).append(
                    {"fy": f"{fy}/{str(fy + 1)[2:]}", "anchor_date": f"{fy}-03-31", "dfes_opening": d, "review_position": pos,
                     "dfes_minus_review": (d - pos) if d is not None and pos is not None else None, "used": False})
    return hp_base, diag


def _charger_rows(cdir, lvl, geo):
    key = {"dno": "dno", "la": "lad22cd", "laep": "laep", "lsoa": "lsoa21cd"}[lvl]
    p = pd.read_csv(os.path.join(cdir, f"private_{lvl}_monthly.csv"), dtype={key: str})
    months = json.load(open(os.path.join(cdir, "manifest.json")))["months"]
    p = p[p.series == "PRIVATE_DOMESTIC"]
    if lvl == "dno":
        geos = ["EPN", "LPN", "SPN"]
    elif lvl == "la":
        geos = list(geo.ukpn_lads)
    elif lvl == "laep":
        geos = sorted({geo.lad_laep.get(l, "") for l in geo.ukpn_lads} - {""})
    else:
        geos = list(geo.ukpn_lsoas)
    g = pd.MultiIndex.from_product([geos, months], names=["g", "period"]).to_frame(index=False)
    t = p.rename(columns={key: "g"}).groupby(["g", "period"], as_index=False)[["chargers", "kw_rating_sum", "rating_unknown"]].sum()
    x = g.merge(t, on=["g", "period"], how="left").fillna(0)
    x["cum"] = x.groupby("g").chargers.cumsum()
    x["cumkw"] = x.groupby("g").kw_rating_sum.cumsum().round(3)
    known = x.chargers - x.rating_unknown
    lad_name = {}
    for _, (dno, lad, nm) in geo.lsoa.items():
        if lad and nm:
            lad_name.setdefault(lad, nm)
    r = pd.DataFrame({"period": x.period, "tech_type": "EV Charger", "actual_install_count": x.chargers.astype(float),
                      "actual_total_kw": x.kw_rating_sum, "actual_cumulative_count": x.cum.astype(float), "actual_cumulative_kw": x.cumkw,
                      "comparison_unit": "Notified domestic chargers (LCT Register, Connected; kW = charger rating)",
                      "capacity_known_count": known, "capacity_unknown_count": x.rating_unknown,
                      "capacity_coverage_pct": (100 * known / x.chargers.where(x.chargers > 0)).round(4),
                      "source": "LCT Register domestic notified chargers (review candidate)"})
    if lvl == "dno":
        r["DNO"] = x.g
    elif lvl == "la":
        r["LAD22CD"], r["LAD22NM"] = x.g, x.g.map(lad_name)
    elif lvl == "laep":
        r["LAEP"] = x.g
    else:
        r["LSOA21CD"] = x.g
        r["DNO"] = x.g.map(lambda c: geo.lsoa.get(c, ("", "", ""))[0])
        r["LAEP"] = x.g.map(lambda c: geo.lad_laep.get(geo.lsoa.get(c, ("", "", ""))[1], ""))
    return r


def _nest(df, key, cols):
    """{geography: {period: {col: value}}} plus a 'UKPN Total' for the network level."""
    out = {}
    for (g, p), row in df.groupby([key, "period"])[cols].sum(min_count=1).iterrows():
        out.setdefault(str(g), {})[p] = {c: (None if pd.isna(v) else round(float(v), 3)) for c, v in row.items()}
    return out


def _extras(staged, cdir, mcs_dir):
    ex = {"solar": {}, "evc": {}, "evcSnap": {}, "hpNoSeries": {}}
    last_listed = json.load(open(os.path.join(cdir, "manifest.json"), encoding="utf-8"))["zapmap"]["latest_added"][:7]
    for lvl in ("la", "laep", "dno"):   # areas where the DFES 2026 heating model has no Heat Pump series at all (neutral state, no zero line)
        op = pd.read_csv(os.path.join(mcs_dir, f"hp_opening_{lvl}.csv"), dtype={"geography": str})
        ex["hpNoSeries"][lvl] = sorted(str(g) for g in op[op.status == "UNAVAILABLE"].geography)
    for lvl in ("dno", "la", "laep"):   # Solar PV <= 4 kW composition (MCS / LCT Register additions) per period, for the hover and KPIs
        s = pd.read_csv(os.path.join(staged, f"{INT}/solar_pv_series_{lvl}.csv"), low_memory=False)
        s["geography"] = s.geography.astype(str)
        w = s[s.solar_series == "SOLAR_TOTAL_LE4"][["geography", "period", "installs_mcs", "kw_mcs", "installs_lct", "kw_lct"]].rename(
            columns={"installs_mcs": "mcs_n", "kw_mcs": "mcs_kw", "installs_lct": "lct_n", "kw_lct": "lct_kw"})
        cols = ["mcs_n", "mcs_kw", "lct_n", "lct_kw"]
        ex["solar"][lvl] = _nest(w, "geography", cols)
        if lvl == "dno":
            ex["solar"][lvl]["UKPN Total"] = _nest(w.assign(geography="UKPN Total"), "geography", cols)["UKPN Total"]
        key = {"dno": "dno", "la": "lad22cd", "laep": "laep"}[lvl]
        pv = pd.read_csv(os.path.join(cdir, f"private_{lvl}_monthly.csv"), dtype={key: str})
        pv = pv.pivot_table(index=[key, "period"], columns="series", values="chargers", aggfunc="sum").fillna(0).reset_index()
        for c in ("PRIVATE_NONDOMESTIC_OR_UNKNOWN", "V2G"):
            if c not in pv:
                pv[c] = 0
        pub = pd.read_csv(os.path.join(cdir, f"public_{lvl}_first_listed_monthly.csv"), dtype={key: str})
        m = pv.merge(pub, on=[key, "period"], how="outer").fillna(0)
        m.loc[m.period > last_listed, ["devices_first_listed", "connectors_first_listed"]] = None     # after the snapshot: unknown, not zero
        m = m.rename(columns={
            "PRIVATE_NONDOMESTIC_OR_UNKNOWN": "nondom_n", "V2G": "v2g_n", "devices_first_listed": "pub_dev", "connectors_first_listed": "pub_conn"})
        cols = ["nondom_n", "v2g_n", "pub_dev", "pub_conn"]
        ex["evc"][lvl] = _nest(m, key, cols)
        if lvl == "dno":
            ex["evc"][lvl]["UKPN Total"] = _nest(m.assign(**{key: "UKPN Total"}), key, cols)["UKPN Total"]
        sn = pd.read_csv(os.path.join(cdir, f"public_{lvl}_snapshot.csv"), dtype={key: str})
        snap = {}
        frames = [(str(g), grp) for g, grp in sn.groupby(key)] + ([("UKPN Total", sn)] if lvl == "dno" else [])
        for g, grp in frames:
            snap[g] = {"locations": int(grp.locations.sum()), "devices": int(grp.devices.sum()), "evses": int(grp.evses.sum()),
                       "connectors": int(grp.connectors.sum()),
                       "by_band": {b: int(v) for b, v in grp.groupby("power_band").devices.sum().items()}}
        ex["evcSnap"][lvl] = snap
    return ex


# ------------------------------------------------------------------ page
SHIM = r"""
<style>/* phone-width readability */
@media (max-width: 640px) { .geography-buttons { flex-wrap: wrap; gap: 6px; } #reviewNote { font-size: 12px !important; } }
/* header lines, footer */
.lct-updated { font-size: 1em; color: #444; font-weight: 600; margin-top: 2px; }
.lct-latest { font-size: 0.9em; color: #666; margin-top: 2px; }
#reviewLoadState { font-size: 0.8em; color: #888; margin-top: 4px; min-height: 1em; }
footer { text-align: center; font-size: 12px; color: #888; padding: 14px 20px 22px; }
/* tabs, accuracy cards, overview tables */
.review-tab { padding: 8px 16px; border: 1px solid #667eea; background: #fff; color: #667eea; border-radius: 4px; cursor: pointer; font-weight: 600; }
.review-tab.active { background: #667eea; color: #fff; }
.review-acc-sub { display: block; font-size: 12px; color: #666; margin-top: 3px; line-height: 1.35; }
.review-ov table { border-collapse: collapse; font-size: 12px; margin: 6px 0 14px; }
.review-ov th, .review-ov td { padding: 3px 7px; border-bottom: 1px solid #e6e6e6; text-align: right; white-space: nowrap; }
.review-ov th { background: #f1f3f9; position: sticky; top: 0; }
.review-ov td:first-child, .review-ov th:first-child { text-align: left; }
.review-ov tr.review-excluded td { color: #999; background: #f4f4f4; font-style: italic; }
.review-ov .review-box { background: #fff8e1; border: 1px solid #f0c36d; border-radius: 4px; padding: 8px 12px; font-size: 12.5px; line-height: 1.45; margin: 8px 0 14px; }
/* v1.10 (approved 2026-12-17): notes, caveats and explanations below the charts */
.review-notes { background: #fff; border-radius: 8px; padding: 14px 18px; margin: 0 0 24px; box-shadow: 0 2px 4px rgba(0,0,0,0.06); }
.review-notes-title { margin: 0 0 8px; font-size: 1.05em; color: #333; }
.review-note-block { margin: 0 0 12px; }
.review-note-block h4 { margin: 0 0 4px; font-size: 0.92em; color: #444; }
.review-note-block .chart-caveat { margin-top: 0; }
#reviewNote { padding: 8px 12px; background: #f1f3f9; border-left: 3px solid #667eea; border-radius: 4px; font-size: 13px; line-height: 1.45; }
#reviewAccNote { font-size: 12.5px; line-height: 1.45; color: #444; }
#reviewAccNote p { margin: 0 0 4px; }
.review-acc-est { display: inline-block; padding: 0 5px; margin-left: 6px; border-radius: 3px; font-size: 10.5px; background: #ede7f6; color: #4a148c; vertical-align: middle; }
</style>
<script>
/* Offline data shim. Every file the dashboard fetches is embedded (gzip + base64) and served from memory,
   so the page works from file:// without a network. Unknown URLs fail like a 404. */
window.__reviewErrors = [];
window.addEventListener('error', e => window.__reviewErrors.push(String(e.message || e)));
(function () { const ce = console.error; console.error = function () { window.__reviewErrors.push(Array.from(arguments).map(String).join(' ')); ce.apply(console, arguments); }; })();
const __REVIEW_DATA = __DATA__;
const __REVIEW_X = __EXTRAS__;
const __REVIEW_META = __META__;
function __reviewKey(url) { return String(url).split('?')[0].replace(/^\.\//, '').replace(/^\//, ''); }
window.fetch = async function (url, opts) {
  const b64 = __REVIEW_DATA[__reviewKey(url)];
  if (b64 === undefined) return new Response('', { status: 404, statusText: 'not embedded' });
  const bin = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
  const stream = new Blob([bin]).stream().pipeThrough(new DecompressionStream('gzip'));
  const text = await new Response(stream).text();
  return new Response(text, { status: 200, headers: { 'Content-Type': 'text/plain' } });
};
</script>
"""

# header (replaces the live page's title block; no test banner): page title, update date, latest data per technology
HEADER_OLD = """            <h1>Low Carbon Technology Uptake</h1>
            <p class="subtitle">UK Power Networks | Actual observations vs independent DFES and UKPN forecast trajectories</p>"""
HEADER_NEW = """            <h1>__PAGE_TITLE__</h1>
            <p class="subtitle lct-updated" id="lctUpdated">Updated __UPDATED__</p>
            <p class="subtitle lct-latest" id="lctLatest">Latest data: __LATEST__</p>
            <div id="reviewLoadState"></div>"""

REVIEW_JS = r"""
        // ---------------- page additions (separate series; nothing is summed across units or populations)
        const REVIEW_TXT = __REVIEW_META.text;   // viewer wording (data_manager.review_accuracy.plain_text; approved presentation change 2026-12-14)
        function reviewGeoKey() {
            if (currentGeographyLevel === 'LA') return ['la', currentLa];
            if (currentGeographyLevel === 'LAEP') return ['laep', currentLaep];
            if (currentGeographyLevel === 'Network') return ['dno', currentArea];
            return [null, null];
        }
        function reviewRows(kind) {
            const [lvl, g] = reviewGeoKey();
            if (!lvl || !g || !__REVIEW_X[kind] || !__REVIEW_X[kind][lvl]) return null;
            return __REVIEW_X[kind][lvl][g] || {};
        }
        function reviewFyCum(rows, periods, col) {   // cumulative since the first period shown (1 April 2025), one continuous total across financial years
            let c = 0;
            return periods.map(p => { const v = rows[p] && rows[p][col] != null ? rows[p][col] : null; if (v != null) c += v; return v == null ? null : c; });
        }
        // ---------------- REVIEW v1.6: candidates spanning several financial years
        const REVIEW_BASE_FY = 2025;   // FY 2025/26: the year the charts open (DFES 31 March 2025 stock) and the FY figures the KPIs report
        function reviewFyStart(p) { return +p.slice(0, 4) - (+p.slice(5, 7) < 4 ? 1 : 0); }
        // a financial-year-to-date cumulative column (resets each April in the publication files) -> one continuous running total
        // from the first row: each later year adds the previous years' closing totals; nothing is re-anchored to a later DFES value
        function reviewContinuous(rows, col) {
            let carry = 0, fy = null, last = null;
            return rows.map(d => {
                const f = reviewFyStart(d.period);
                if (fy !== null && f !== fy) { carry += last == null ? 0 : last; last = null; }
                fy = f;
                const v = d[col];
                if (v == null || v === '' || isNaN(+v)) return null;
                last = +v; return carry + last;
            });
        }
        function reviewFyName(fy) { return `FY ${fy}/${String(fy + 1).slice(2)}`; }
        function reviewFyRows(rows, fy, end) { return rows.filter(d => d.period >= `${fy}-04` && d.period <= `${fy + 1}-03` && (!end || d.period <= end)); }
        function reviewFySum(rows, col, fy, end) { return reviewFyRows(rows, fy, end).reduce((a, d) => a + (+d[col] || 0), 0); }
        function reviewFyLabel(fy, end) { return reviewFyName(fy) + (end && end < `${fy + 1}-03` ? ` to ${reviewMonthName(end)}` : ''); }
        function reviewLaterFys(end) { const out = []; if (end) for (let y = REVIEW_BASE_FY + 1; y <= reviewFyStart(end); y++) out.push(y); return out; }
        function reviewExtra(kind, periods, xs) {
            const out = [];
            // Solar PV (Review v1.9, approved 2026-12-10): one series (<= 4 kW, MCS + LCT Register additions, kW); its composition is in
            // the hover of that series (reviewAdjust) and in the KPI cards; no LCT G98 or 4-150 kW lines
            if (currentTech === 'Heat Pump') return reviewHpOverlay(kind, periods, xs);
            if (currentTech === 'EV Chargers') {
                const r = reviewRows('evc'); if (!r) return out;
                const col = (c) => periods.map(p => r[p] ? r[p][c] : 0);
                if (kind === 'monthly') {
                    out.push({ x: xs, y: col('pub_dev'), name: 'Public charging devices first listed on ZapMap (not installation dates)', type: 'bar', marker: { color: 'rgba(33,150,243,0.45)' } });
                    out.push({ x: xs, y: col('pub_conn'), name: 'Public charging connectors first listed on ZapMap', type: 'scatter', mode: 'lines', line: { color: '#1565c0', width: 1.5, dash: 'dot' } });
                    out.push({ x: xs, y: col('nondom_n'), name: 'Charger notifications, non-domestic or unknown property (separate)', type: 'scatter', mode: 'lines+markers', line: { color: '#9e9e9e', width: 1.5 } });
                    out.push({ x: xs, y: col('v2g_n'), name: 'Vehicle-to-grid (two-way) charger notifications (separate)', type: 'scatter', mode: 'markers', marker: { color: '#6a1b9a', size: 6 } });
                } else {
                    out.push({ x: xs, y: reviewFyCum(r, periods, 'pub_dev'), name: 'Public devices first listed since 1 April 2025 (ZapMap; snapshot-based)', type: 'scatter', mode: 'lines', line: { color: '#1565c0', width: 2, dash: 'dot' } });
                    out.push({ x: xs, y: reviewFyCum(r, periods, 'nondom_n'), name: 'Non-domestic / unknown charger notifications since 1 April 2025', type: 'scatter', mode: 'lines', line: { color: '#9e9e9e', width: 1.5 } });
                }
            }
            return out;
        }
        function reviewHpNoSeries() {   // selection with no DFES 2026 Heat Pump series in the source model: neutral state, never a zero line
            const [lvl, g] = reviewGeoKey();
            return !!(lvl && __REVIEW_X.hpNoSeries[lvl] && __REVIEW_X.hpNoSeries[lvl].includes(g));
        }
        function reviewHpCoverage() {
            return currentHpSubtype === 'Domestic' ? 'domestic heat pumps (excl. hybrids)' : currentHpSubtype === 'Hybrid' ? 'hybrid heat pumps'
                 : 'domestic heat pumps incl. hybrids';
        }
        // UKPN Total: DFES lines and the 31 March 2025 stock use the workbook's network-level totals (QC report sheet);
        // EPN / LPN / SPN, LA and LAEP keep the source-modelled (LSOA) values. Domestic and hybrid are interpolated separately.
        const reviewHpNetworkBase = filterIntegratedHpNetwork;
        filterIntegratedHpNetwork = function () {
            reviewHpNetworkBase();
            if (currentArea !== 'UKPN Total') return;
            const c = __REVIEW_X.hpUkpn;
            const bbs = currentHpSubtype === 'Domestic' ? ['Lct_BB005'] : currentHpSubtype === 'Hybrid' ? ['Lct_BB006'] : ['Lct_BB005', 'Lct_BB006'];
            filteredData.forEach(r => {
                if (r.dfes_monthly_benchmark != null) {
                    const v = bbs.map(b => c[b][r.period]);
                    r.dfes_monthly_benchmark = v.some(x => x == null) ? null : v.reduce((a, x) => a + x, 0);
                }
                if (r.dfes_opening_stock) r.dfes_opening_stock = c.opening;
            });
        };
        function reviewSolarComposition(t, kind, periods) {   // Review v1.9: MCS / LCT Register parts of the Solar PV <= 4 kW series in the hover
            const r = reviewRows('solar'); if (!r || !t || !periods) return;
            const f0 = v => Math.round(+v || 0).toLocaleString('en-GB'), f1 = v => (+v || 0).toLocaleString('en-GB', { maximumFractionDigits: 1 });
            let c = { mcs_n: 0, mcs_kw: 0, lct_n: 0, lct_kw: 0 };
            const parts = periods.map(p => {
                const v = r[p] || {};
                if (kind === 'monthly') c = { mcs_n: +v.mcs_n || 0, mcs_kw: +v.mcs_kw || 0, lct_n: +v.lct_n || 0, lct_kw: +v.lct_kw || 0 };
                else c = { mcs_n: c.mcs_n + (+v.mcs_n || 0), mcs_kw: c.mcs_kw + (+v.mcs_kw || 0), lct_n: c.lct_n + (+v.lct_n || 0), lct_kw: c.lct_kw + (+v.lct_kw || 0) };
                return Object.assign({}, c);
            });
            t._composition = parts;
            t.customdata = parts.map(q => [f0(q.mcs_n), f1(q.mcs_kw), f0(q.lct_n), f1(q.lct_kw)]);
            t.hovertemplate = `<b>Actual (≤4 kW)</b> %{y:,.1f} kW${kind === 'monthly' ? '' : ' (cumulative since 1 April 2025)'}<br>MCS certificates: %{customdata[0]} installations, %{customdata[1]} kW`
                + `<br>Additional DNO connection notifications: %{customdata[2]} installations, %{customdata[3]} kW<br><span style="font-size:10px">${reviewEsc(REVIEW_TXT.actual['Solar PV'])}</span><extra></extra>`;
        }
        function reviewAdjust(traces, kind, periods) {
            if (currentTech === 'Solar PV') { traces.filter(t => /^Solar PV ≤4 kW/.test(t.name || '')).forEach(t => reviewSolarComposition(t, kind, periods)); return traces; }
            if (currentTech !== 'Heat Pump') return traces;
            traces.forEach(t => { if (t._fc === undefined) t._fc = /DFES|Holistic|UKPN/.test(t.name || ''); });
            const none = reviewHpNoSeries();
            if (none) traces = traces.filter(t => !(t._fc && (t.y || []).every(v => v == null || +v === 0)));
            traces.forEach(t => {
                if (t._fc) { if (!/ — /.test(t.name)) t.name = `${t.name} — ${reviewHpCoverage()}`; }
                else if (currentHpSubtype !== 'Total') t.name = 'Domestic heat pump installations (shown with HP Type: Total)';
                else if (kind === 'monthly') t.name = 'Domestic heat pump installations';
                else if (none) t.name = 'Domestic heat pump installations since 1 April 2025 (cumulative)';
                else t.name = 'Installed position: DFES 31 March 2025 stock + domestic heat pump installations since April 2025';
            });
            return traces;
        }
        function reviewKpis(kpis, lastMonth, filteredRows) {
            reviewNote();
            if (reviewAccuracyKpis(kpis)) return;   // v1.7: EV and Heat Pump (Network / LA / LAEP) show forecast-accuracy cards
            // FY figures are FY 2025/26 (the year the charts open from); later financial years in the data get their own "to date" card
            if (currentTech === 'Heat Pump') {
                const none = reviewHpNoSeries(), split = currentHpSubtype !== 'Total';
                const end = reviewCutoff('Heat Pump'), rows = reviewHpChartRows(filteredData.slice().sort((a, b) => a.period.localeCompare(b.period)));
                const latest = rows[rows.length - 1] || lastMonth;
                let fy = null, dfes = null;
                kpis.forEach(k => {
                    if (k.label === 'FY Installations') {
                        k.label = 'Domestic Heat Pump Installations';
                        if (split) { k.value = '—'; k.unit = 'not split by heat pump type (select HP Type: Total)'; }
                        else { k.value = reviewFySum(rows, 'actual_install_count', REVIEW_BASE_FY, end).toLocaleString(); k.unit = `${reviewFyLabel(REVIEW_BASE_FY, end)} (MCS + DNO notifications) · PROVISIONAL`; fy = k.value; }
                    }
                    if (k.label === 'Latest Month') {
                        if (split) { k.value = '—'; k.unit = 'select HP Type: Total'; }
                        else { k.value = (+latest.actual_install_count || 0).toLocaleString(); k.unit = `domestic heat pump installations (${latest.period})`; }
                    }
                    if (k.label === 'DFES FY Implied Uptake') {
                        k.label = 'DFES 2026 FY Uptake';
                        if (none || k.value === '—') { k.value = '—'; k.unit = 'no DFES 2026 series for this area'; }
                        else { k.unit = `${reviewHpCoverage()}, FY 2025/26 (Holistic Transition)`; dfes = k.value; }
                    }
                    if (k.label === 'Actual vs DFES (FY)' || k.label === 'Actual vs DFES') {   // shown side by side: no percentage and no Ahead / Behind (see methodology)
                        k.label = 'Actual vs DFES (FY 2025/26)'; delete k.comparison;
                        if (split) { k.value = '—'; k.unit = 'installations are not split by heat pump type'; }
                        else if (fy == null || dfes == null) { k.value = '—'; k.unit = 'no DFES 2026 series for this area'; }
                        else { k.value = `${fy} vs ${dfes}`; k.unit = 'installations vs DFES implied uptake, side by side (not a target)'; }
                    }
                });
                reviewLaterFys(end).forEach(y => kpis.push({ label: `${reviewFyName(y)} to Date`, value: split ? '—' : reviewFySum(rows, 'actual_install_count', y, end).toLocaleString(),
                                                             unit: split ? 'select HP Type: Total' : `domestic heat pump installations, ${reviewFyLabel(y, end)}` }));
            }
            if (currentTech === 'Solar PV') {   // Review v1.9 (approved 2026-12-10): installations of 4 kW or less, MCS + LCT Register additions, kW
                const end = reviewCutoff('Solar PV'), rows = filteredRows.filter(d => !end || d.period <= end).sort((a, b) => a.period.localeCompare(b.period));
                const fyRows = reviewFyRows(rows, REVIEW_BASE_FY, end), fyLast = fyRows[fyRows.length - 1] || {};
                const lab = reviewFyLabel(REVIEW_BASE_FY, end);
                const r = reviewRows('solar');
                const ps = fyRows.map(d => d.period);
                const sum = (c) => r ? ps.reduce((a, p) => a + ((r[p] && r[p][c]) || 0), 0) : null;
                const mw = v => (v / 1000).toLocaleString(undefined, {maximumFractionDigits: 1});
                kpis.forEach(k => {
                    if (k.label === 'FY Installations') { k.label = 'Solar PV Installations (≤4 kW)'; k.value = reviewFySum(rows, 'actual_install_count', REVIEW_BASE_FY, end).toLocaleString(); k.unit = `installations, ${lab} (MCS + DNO notifications)`; }
                    if (k.label === 'Solar PV Capacity Added') { k.value = ((+fyLast.actual_cumulative_kw || 0) / 1000).toLocaleString(undefined, {maximumFractionDigits: 1}); k.unit = `MW, installations of 4 kW or less, ${lab}`; }
                    if (k.label === 'DFES ≤4 kW Band (reference)') { k.value = fyLast.dfes_cumulative_benchmark ? (fyLast.dfes_cumulative_benchmark / 1000).toLocaleString(undefined, {maximumFractionDigits: 1}) : '—'; k.unit = `MW, ${lab}; reference only, not compared`; }
                    if (k.label === 'Composition') {
                        k.label = 'By Source';
                        if (r) { k.value = `MCS ${Math.round(sum('mcs_n')).toLocaleString()} · DNO ${Math.round(sum('lct_n')).toLocaleString()}`; k.unit = `installations ≤4 kW, ${lab}: MCS certificates ${mw(sum('mcs_kw'))} MW, additional DNO connection notifications ${mw(sum('lct_kw'))} MW`; }
                        else { k.value = '—'; k.unit = 'split by source shown at Network, Local Authority and LAEP level'; }
                    }
                });
                reviewLaterFys(end).forEach(y => kpis.push({ label: `${reviewFyName(y)} to Date`, value: reviewFySum(rows, 'actual_install_count', y, end).toLocaleString(),
                    unit: `installations ≤4 kW (MCS + DNO notifications), ${(reviewFySum(rows, 'actual_total_kw', y, end) / 1000).toLocaleString(undefined, {maximumFractionDigits: 1})} MW, ${reviewFyLabel(y, end)}` }));
            }
            if (currentTech === 'EV Chargers') {
                const end = reviewCutoff('EV Chargers'), rows = filteredRows.filter(d => !end || d.period <= end).sort((a, b) => a.period.localeCompare(b.period)), lab = reviewFyLabel(REVIEW_BASE_FY, end);
                kpis.forEach(k => {
                    if (k.label === 'Domestic Charger Notifications (FY)') { k.label = 'Home chargers (actual)'; k.value = reviewFySum(rows, 'actual_install_count', REVIEW_BASE_FY, end).toLocaleString(); k.unit = `${lab} · home chargers notified to UK Power Networks, connected; repeats counted once`; }
                    if (k.label === 'Charger Ratings (sum)') { k.value = (reviewFySum(rows, 'actual_total_kw', REVIEW_BASE_FY, end) / 1000).toLocaleString(undefined, {maximumFractionDigits: 1}); k.unit = `MW, sum of home charger ratings, ${lab} (not demand)`; }
                });
                reviewLaterFys(end).forEach(y => kpis.push({ label: `Home chargers (actual) · ${reviewFyName(y)} to Date`, value: reviewFySum(rows, 'actual_install_count', y, end).toLocaleString(),
                    unit: `home chargers notified, ${(reviewFySum(rows, 'actual_total_kw', y, end) / 1000).toLocaleString(undefined, {maximumFractionDigits: 1})} MW ratings, ${reviewFyLabel(y, end)}` }));
                const [lvl, g] = reviewGeoKey();
                const s = lvl && __REVIEW_X.evcSnap[lvl] ? __REVIEW_X.evcSnap[lvl][g] : null;
                kpis.push({ label: 'Public Devices (ZapMap)', value: s ? s.devices.toLocaleString() : '—', unit: s ? `${s.locations.toLocaleString()} locations · ${s.evses.toLocaleString()} charge points · ${s.connectors.toLocaleString()} connectors · listed at ${reviewLongDate(__REVIEW_META.zapmap_snapshot)}` : 'not available at this level' });
            }
        }
        function reviewLongDate(d) { return d ? new Date(+d.slice(0, 4), +d.slice(5, 7) - 1, +d.slice(8, 10)).toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric' }) : ''; }
        const REVIEW_HP_PROVISIONAL = 'PROVISIONAL: FY 2025/26 heat pump figures may change as later MCS data confirm which DNO connection notifications duplicate MCS certificates.';   // D4, approved 2026-12-08 (viewer wording 2026-12-14)
        const REVIEW_NOTES = {
            'EV Vehicles': 'Electric vehicles: plug-in vehicles licensed in the area (DfT vehicle licensing statistics, quarterly), excluding buses and lorries. Between DfT releases, the monthly estimate is based on national new-vehicle registrations (SMMT) and is not a final figure. Forecast lines show the expected number of vehicles.',
            'Heat Pump': 'Heat pumps: domestic heat pump installations from MCS certificates plus additional DNO connection notifications, with duplicates removed (repeat notifications counted once). ' + REVIEW_HP_PROVISIONAL + ' Forecasts are from DFES 2026. Local figures may not add up exactly to licence-area totals because of how the forecasts are modelled.',
            'Solar PV': 'Solar PV: installations of 4 kW or less only — MCS certificates plus additional DNO connection notifications, with duplicates removed (matched by meter number, or by postcode, date and capacity where the MCS meter number is unusable). Installations above 4 kW or without a recorded capacity are excluded. Capacity is in kW (hover a point for the split by source). The DFES 2026 ≤4 kW rooftop band is shown for reference only; no percentage of DFES is shown.',
            'EV Chargers': 'EV chargers: home EV chargers notified to UK Power Networks (connected; repeat notifications counted once; not checked as separate devices). kW is the sum of charger ratings, not demand. Public charging is from ZapMap (locations, devices, charge points and connectors listed on ' + reviewLongDate(__REVIEW_META.zapmap_snapshot) + '); monthly public values show when a device was first listed, not installed, and months after that date are blank. There is no DFES forecast for chargers.' };
        function reviewKeyText(k) { return k === 'actual' ? (REVIEW_TXT.actual[currentTech] || '') : k === 'sens' && currentTech === 'EV Vehicles' && REVIEW_TXT.key.sens_ev ? REVIEW_TXT.key.sens_ev : (REVIEW_TXT.key[k] || ''); }
        function reviewEvAlignText() { return reviewBasis === 'rebased' ? REVIEW_TXT.align_note : 'HT and HTB are shown as published here; the accuracy cards and the LAEP overview always draw them from the DFES 31 March 2025 figure.'; }
        function reviewNote() {
            const el = document.getElementById('reviewNote'); if (!el) return;
            const m = __REVIEW_META, extra = [];
            if (currentTech === 'EV Vehicles' && m.ev_exclusion) extra.push(m.ev_exclusion.display_note);
            const prov = (m.provisional_text || {})[currentTech];
            if (prov) extra.push(prov);
            // v1.10: the LAEP coverage line has its own block in the notes below the charts (LAEP level only)
            const lb = document.getElementById('reviewLaepNoteBlock'); if (lb) lb.style.display = currentGeographyLevel === 'LAEP' ? '' : 'none';
            if (currentGeographyLevel === 'LAEP') extra.push('LAEP figures are not compared with UKPN totals.');
            if (['EV Vehicles', 'Heat Pump'].includes(currentTech) && currentGeographyLevel !== 'LSOA') extra.push(reviewEvAlignText());
            if (currentTech === 'EV Vehicles' && currentGeographyLevel !== 'LSOA' && window.__reviewRebase) extra.push(reviewEvNote(window.__reviewRebase));   // v1.8 option B
            if (currentTech === 'Heat Pump' && currentGeographyLevel !== 'LSOA')
                extra.push('Heat pump accuracy: the actual is the DFES 31 March 2025 figure plus provisional installations since April 2025 (to the latest month), so the comparison is in effect installations against forecast growth (the cards also show actual growth ÷ forecast growth).');
            if (currentGeographyLevel === 'LSOA') extra.push(currentTech === 'EV Vehicles' ? 'Electric vehicle figures are not available for individual LSOAs (they are published for local authorities, LAEPs and the network).'
                                                           : 'LSOA view: main series only; public charging and the Solar PV split by source are shown at Network, Local Authority and LAEP level.');
            el.innerHTML = `<strong>About these figures.</strong> ${REVIEW_NOTES[currentTech] || ''} ${extra.join(' ')}`;
        }
        // ---------------- ED3 submitted sensitivities (approved by user 2026-12-15; replaces the v1.4 overlays): DFES 2026 Holistic Transition x the
        // supplied yearly factor, 31 March 2026 .. 31 March 2051 (values from data_manager/review_forecasts.py, embedded as __REVIEW_X.sens);
        // heat pumps at every HP Type; electric vehicles with EV Type BEV and Total (battery-electric cars scaled by the ED3 factor; other battery-electric
        // vehicles and plug-in hybrids as in DFES; extended by the user 2026-12-15), hidden for PHEV
        const REVIEW_SENS_END = '2051-03';
        const REVIEW_SENS_PHEV_NOTE = 'ED3 sensitivity is not shown for plug-in hybrids: the ED3 sensitivity scales battery-electric cars to the ED3 submitted totals and keeps plug-in hybrids as in DFES (select EV Type BEV or Total).';
        const REVIEW_SENS_EV_FACTOR_NOTE = '* Factor applied so the UKPN total equals the ED3 submitted total; differs from the supplied factor by up to 0.4%.';
        let reviewShowSens = true;
        document.getElementById('showSens').addEventListener('change', e => { reviewShowSens = e.target.checked; updateDashboard(); });
        // latest actual month per technology, from the data the page loaded (extends automatically when new actuals arrive)
        function reviewCutoff(tech) {
            const last = rows => rows.filter(r => r.actual_install_count != null && r.actual_install_count !== '' && !isNaN(+r.actual_install_count)).reduce((m, r) => (r.period > m ? r.period : m), '');
            if (tech === 'Heat Pump') return last(hpActualDno || []) || HP_DISPLAY_END_PERIOD;
            if (tech === 'Solar PV') return last((stageData || []).filter(r => r.tech_type === 'Solar PV'));
            if (tech === 'EV Chargers') return last((stageData || []).filter(r => r.tech_type === 'EV Charger'));
            return null;
        }
        function reviewHpChartRows(rows) {   // Heat Pump charts: from the published stock start to the latest actual month
            const end = reviewCutoff('Heat Pump');
            return rows.filter(d => d.period >= HP_DISPLAY_START_PERIOD && d.period <= end);
        }
        function reviewClipRows(rows) {
            const end = reviewCutoff(currentTech);
            return end ? rows.filter(d => d.period <= end) : rows;
        }
        function reviewMonthName(p) { return new Date(+p.slice(0, 4), +p.slice(5, 7) - 1, 1).toLocaleString('en-GB', { month: 'long', year: 'numeric' }); }
        function reviewFyOf(p) { const y = +p.slice(0, 4) - (+p.slice(5, 7) < 4 ? 1 : 0); return `${y}/${String(y + 1).slice(2)}`; }
        function reviewIndex(months) { const at = {}; months.forEach((p, i) => { at[p] = i; }); return at; }
        function reviewSensShown() { return currentTech === 'Heat Pump' || (currentTech === 'EV Vehicles' && currentEvSubtype !== 'PHEV'); }
        function reviewSensLabel() { return 'ED3 sensitivity'; }
        function reviewSensMonthly(annual) {   // 31 March 2026 .. 31 March 2051: exact at every 31 March, 12 equal monthly steps in between
            const out = [annual[0]];
            for (let i = 1; i < annual.length; i++) {
                for (let k = 1; k < 12; k++) out.push(annual[i - 1] + (annual[i] - annual[i - 1]) * k / 12);
                out.push(annual[i]);
            }
            return out;
        }
        function reviewSensEntry() {   // the selected view's sensitivity {annual, dfes (same LSOA basis), months, monthly, at, cars} or null (never zero-filled)
            if (!reviewSensShown()) return null;
            const S = __REVIEW_X.sens, [lvl, g] = reviewGeoKey(), root = S[currentTech === 'Heat Pump' ? 'hp' : 'ev'];
            const e = lvl && g && root[lvl] ? root[lvl][g] : null; if (!e) return null;
            const types = reviewTypes(); if (types.some(t => !e.sens[t] || !e.dfes[t])) return null;
            const annual = reviewSum(e.sens, types), dfes = reviewSum(e.dfes, types);
            if (!annual || annual.some(v => v == null) || !dfes) return null;
            // EV: the battery-electric cars component (the only class scaled by the ED3 factor), for the table
            const cars = currentTech === 'EV Vehicles' && e.dfes.BEV_CARS && e.sens.BEV_CARS ? { dfes: e.dfes.BEV_CARS, sens: e.sens.BEV_CARS } : null;
            return { annual, dfes, cars, months: S.months, monthly: reviewSensMonthly(annual), at: reviewIndex(S.months) };
        }
        const REVIEW_SENS_STY = { color: '#6a1b9a', width: 2.5, dash: 'dashdot' };
        function reviewHpOverlay(kind, periods, xs) {
            const h = reviewShowSens && currentTech === 'Heat Pump' ? reviewSensEntry() : null; if (!h) return [];
            const name = `ED3 sensitivity — DFES 2026 Holistic Transition × yearly factor — ${reviewHpCoverage()}`;
            const tip = 'ED3 sensitivity: DFES 2026 Holistic Transition scaled by the yearly factor submitted in the ED3 business plan (from 31 March 2026, spread evenly over the months of each year)';
            if (kind === 'monthly') {
                if (!periods.some(p => h.at[p] > 0)) return [];   // the chart ends before the sensitivity's first month (April 2026)
                return [{ x: xs, y: periods.map(p => h.at[p] > 0 ? h.monthly[h.at[p]] - h.monthly[h.at[p] - 1] : null), name, type: 'scatter', mode: 'lines', line: REVIEW_SENS_STY, _sens: true, _fc: true,
                          customdata: periods.map(reviewFyOf), hovertemplate: `%{x} · FY %{customdata}<br>%{y:,.1f} heat pumps in the month<br>${tip}<extra>Sensitivity</extra>` }];
            }
            const ys = periods.map(p => h.at[p] != null ? h.monthly[h.at[p]] : null);
            if (ys.every(v => v == null)) return [];
            const one = ys.filter(v => v != null).length === 1;
            return [{ x: xs, y: ys, name, type: 'scatter', mode: one ? 'markers' : 'lines', line: REVIEW_SENS_STY, marker: { symbol: 'diamond', size: 9, color: '#6a1b9a' }, _sens: true, _fc: true,
                      customdata: periods.map(reviewFyOf), hovertemplate: `%{x} · FY %{customdata}<br>%{y:,.0f} heat pumps (stock)<br>${tip}<extra>Sensitivity</extra>` }];
        }
        function reviewEvSens(traces, kind, series, months) {
            // v1.10: stock chart (line) and monthly net change chart (bars, 'monthly'); the cumulative chart was removed (approved 2026-12-17)
            if (!reviewShowSens || currentTech !== 'EV Vehicles' || !series) return;
            const h = reviewSensEntry(); if (!h) return;
            const n = h.months.filter(p => p <= series.windowEnd).length; if (!n) return;   // clipped to the chart's period
            const M = h.months.slice(0, n), S = h.monthly.slice(0, n), at = reviewIndex(M), short = reviewSensLabel();
            const name = `ED3 sensitivity — DFES 2026 Holistic Transition with battery-electric cars scaled to the ED3 submitted totals — ${reviewCov()}`;
            const tip = 'ED3 sensitivity: DFES 2026 Holistic Transition with battery-electric cars scaled each year to the ED3 submitted totals (mostly below DFES; slightly above in 2049–2050); other battery-electric vehicles and plug-in hybrids as in DFES (from 31 March 2026)';
            if (kind === 'monthly') {   // the month's change of the sensitivity (from April 2026), on the chart's own months; a line (as on the heat pump
                                        // monthly chart) so it is not mistaken for the lighter estimate bars
                const pts = (months || []).filter(p => at[p] > 0).map(p => ({ period: p, value: S[at[p]] - S[at[p] - 1] }));
                if (!pts.length) return;
                traces.push(evTrace(pts, name, { type: 'scatter', mode: pts.length === 1 ? 'markers' : 'lines', line: REVIEW_SENS_STY, marker: { symbol: 'diamond', size: 9, color: '#6a1b9a' }, _sens: true, _sensShort: short,
                    customdata: pts.map(q => reviewFyOf(q.period)), hovertemplate: `%{x|%b %Y} · FY %{customdata}<br>%{y:,.0f} vehicles in the month<br>${tip}<extra>Sensitivity</extra>` }));
                return;
            }
            const pts = M.map((p, i) => ({ period: p, value: S[i] }));
            traces.push(evTrace(pts, name, { type: 'scatter', mode: pts.length === 1 ? 'markers' : 'lines', line: REVIEW_SENS_STY, marker: { symbol: 'diamond', size: 9, color: '#6a1b9a' }, _sens: true, _sensShort: short,
                customdata: M.map(reviewFyOf), hovertemplate: `%{x|%b %Y} · FY %{customdata}<br>%{y:,.0f} vehicles (stock)<br>${tip}<extra>Sensitivity</extra>` }));
        }
        // ---- v1.10 (approved 2026-12-17): EV monthly net change chart (replaces the page's quarterly chart). The bars are computed in Python
        // (data_manager/review_accuracy.ev_monthly_change, embedded as __REVIEW_X.acc.ev_monthly): each DfT quarter's change split equally over
        // its months (the first quarter from the DFES 31 March 2025 figure), months after the latest DfT quarter from the SMMT-based estimate.
        // One series "Net change"; estimate months lighter. Forecast bars: each forecast's own monthly change over the same months.
        const REVIEW_NET_COL = { dft: '#9C27B0', estimate: 'rgba(156,39,176,0.42)' };
        function reviewEvMonthlyRows() {
            const [lvl, g] = reviewGeoKey(), M = REVIEW_ACC.ev_monthly || {};
            return lvl && g && M[lvl] && M[lvl][g] ? (M[lvl][g][currentEvSubtype] || null) : null;
        }
        function reviewMonthsAfter(p0, p1) {   // months after p0 up to and including p1
            const out = []; let [y, m] = p0.split('-').map(Number);
            for (;;) { m += 1; if (m > 12) { m = 1; y += 1; } const p = `${y}-${String(m).padStart(2, '0')}`; if (p > p1) return out; out.push(p); }
        }
        function reviewPrevMonth(p) { let [y, m] = p.split('-').map(Number); m -= 1; if (m < 1) { m = 12; y -= 1; } return `${y}-${String(m).padStart(2, '0')}`; }
        function reviewMonShort(p) { return new Date(+p.slice(0, 4), +p.slice(5, 7) - 1, 1).toLocaleString('en-GB', { month: 'short', year: 'numeric' }); }
        function reviewNetHover(rows, observed, c1d) {   // per-bar description (plain English)
            const obs = (observed || []).map(o => o.period);
            return rows.map(r => {
                if (r[2] === 'estimate') return 'SMMT-based estimate (provisional): change from the previous month; replaced by DfT figures when published';
                const i = obs.findIndex(p => p >= r[0]), p0 = i > 0 ? obs[i - 1] : null, p1 = i >= 0 ? obs[i] : null;
                const n = p0 && p1 ? reviewMonthsAfter(p0, p1).length : 3;
                const span = p0 && p1 ? `${reviewMonShort(reviewMonthsAfter(p0, p1)[0])}–${reviewMonShort(p1)}` : '';
                let t = `DfT change ${span} (excl. buses and lorries) split equally over its ${n} months`;
                if (p0 === REVIEW_T0) t += `; starts from the DFES 31 March 2025 figure (difference from the DfT count then: ${c1d == null ? 'not available' : reviewSigned(c1d)})`;
                return t;
            });
        }
        function reviewEvMonthlyChart(series, emptyMessage) {
            const traces = [];
            let months = [];
            if (series) {
                const est = !!(series.smmt && series.smmt.show), end = series.windowEnd;
                const rows = (reviewEvMonthlyRows() || []).filter(r => r[0] <= end && (r[2] === 'dft' || est));
                months = series.observed.length ? reviewMonthsAfter(series.observed[0].period, end) : [];
                if (showActual && rows.length) {
                    // user decision 2026-12-17 (C): a line - DfT-based months solid; the SMMT-based months a dashed, lighter segment of the same series,
                    // joined at the latest DfT month (one legend entry)
                    const rb = window.__reviewRebase, hov = reviewNetHover(rows, series.observed, rb ? rb.c1d : null).map(s => reviewWrapHover(s));
                    const ht = '<b>Net change</b> %{y:,.0f}<br><span style="font-size:10px">%{customdata}</span><extra></extra>';
                    const di = rows.map((r, i) => i).filter(i => rows[i][2] === 'dft'), ei = rows.map((r, i) => i).filter(i => rows[i][2] === 'estimate');
                    traces.push(evTrace(di.map(i => ({ period: rows[i][0], value: rows[i][1] })), 'Net change', { type: 'scatter', mode: 'lines+markers', _src: di.map(() => 'dft'),
                        line: { color: REVIEW_NET_COL.dft, width: 3 }, marker: { size: 5, color: REVIEW_NET_COL.dft }, legendgroup: 'net', customdata: di.map(i => hov[i]), hovertemplate: ht }));
                    if (ei.length) {
                        const j = di.length ? [di[di.length - 1]] : [];   // the join point (latest DfT month) repeats the latest DfT value
                        traces.push(evTrace(j.concat(ei).map(i => ({ period: rows[i][0], value: rows[i][1] })), 'Net change', { type: 'scatter', mode: 'lines+markers', _netEst: true,
                            _src: j.map(() => 'join').concat(ei.map(() => 'estimate')), showlegend: false, legendgroup: 'net',
                            line: { color: REVIEW_NET_COL.estimate, width: 3, dash: 'dash' }, marker: { size: 5, color: REVIEW_NET_COL.estimate },
                            customdata: j.map(() => 'latest DfT month (the estimate continues from here)').concat(ei.map(i => hov[i])), hovertemplate: ht }));
                    }
                }
                series.forecasts.filter(f => f.show).forEach(f => {
                    const by = {}; f.points.forEach(p => { by[p.period] = p.value; });
                    const pts = months.map(p => { const prev = reviewPrevMonth(p); return { period: p, value: by[p] != null && by[prev] != null ? by[p] - by[prev] : null }; });
                    if (pts.some(q => q.value != null)) traces.push(evTrace(pts, f.name, { type: 'bar', marker: { color: f.line.color } }));
                });
                reviewEvSens(traces, 'monthly', series, months);
            }
            const layout = evDateLayout('Net change in vehicles per month', series, emptyMessage);
            layout.barmode = 'group';
            Plotly.newPlot('monthlyChart', traces, layout, { responsive: true });
            document.getElementById('monthlyChartTitle').textContent = getDisplayTitle('EV Monthly Net Change');
            let caveat = `${emptyMessage}.`;
            if (series) {
                const last = series.latestActualPeriod, hasEst = !!(series.smmt && series.smmt.show);
                caveat = `Change in the number of vehicles each month. DfT figures are quarterly, so each quarter's change is split equally over its three months`
                    + (series.baselineSource === 'dfes' ? ' (the first quarter, April–June 2025, from the DFES 31 March 2025 figure)' : '') + '.'
                    + (hasEst ? ` ${reviewEstimateKeyText(last)} (dashed, lighter part of the line).` : '')
                    + ' Forecast bars show each forecast\'s own change in the same months.';
            }
            const sc = evSmmtCaveat(series);   // the estimate months are described above; only "hidden" / "out of date" is added
            document.getElementById('monthlyCaveat').textContent = caveat + (series && series.smmt && series.smmt.show ? '' : sc);
        }
        function reviewEstimateKeyText(last) {   // the approved key wording (user 2026-12-17), with the latest DfT month
            return `Months after ${reviewMonthName(last)} use the SMMT-based estimate (provisional); replaced by DfT figures when published`;
        }
        updateEvQuarterlyChangeChart = reviewEvMonthlyChart;
        function reviewSensCaveats() {
            const has = id => ((document.getElementById(id) || {}).data || []).some(t => t._sens);
            const add = (id, t) => { const el = document.getElementById(id); if (el) el.textContent += t; };
            const end = reviewCutoff(currentTech);
            if (end && currentTech !== 'EV Vehicles' && currentGeographyLevel !== 'LSOA') {
                const t = ` Shown to ${reviewMonthName(end)}, the latest actual month in the data.`;
                add('monthlyCaveat', t); add('stockCaveat', t);
            }
            if (currentTech === 'EV Vehicles' && currentGeographyLevel !== 'LSOA' && currentEvSubtype === 'PHEV') { add('stockCaveat', ' ' + REVIEW_SENS_PHEV_NOTE); return; }
            if (!reviewShowSens) return;
            if (currentTech === 'Heat Pump' && (has('monthlyChart') || has('stockChart'))) {
                const t = ' ED3 sensitivity (purple): the sensitivity submitted in the ED3 business plan, not a DFES scenario: DFES 2026 Holistic Transition scaled by a yearly factor, from 31 March 2026, spread evenly over the months of each year. It is not adjusted to the installations shown. This chart stops at the latest actual month; the full sensitivity to March 2051 is in the ED3 sensitivity chart below.';
                add('monthlyCaveat', t); add('stockCaveat', t);
            } else if (currentTech === 'EV Vehicles' && (has('stockChart') || has('monthlyChart'))) {
                const t = ' ED3 sensitivity (purple): DFES 2026 Holistic Transition with battery-electric cars scaled each year to the ED3 submitted totals (mostly below DFES; slightly above in 2049–2050); other battery-electric vehicles (vans, taxis, private hire, motorcycles) and plug-in hybrids as in DFES; from 31 March 2026 (monthly chart: its change each month from April 2026); not a DFES scenario. Clipped to the period shown here; the full sensitivity to March 2051 is in the ED3 sensitivity chart below.';
                add('monthlyCaveat', t); add('stockCaveat', t);
            }
        }
        // ---------------- REVIEW v1.3: long-term DFES trackers (annual 31 March anchors) and illustrative uptake sensitivities
        function reviewSum(obj, types) {
            if (!obj) return null;
            const arrs = types.map(t => obj[t]);
            if (arrs.some(a => !a)) return null;
            return arrs[0].map((_, i) => arrs.some(a => a[i] == null) ? null : arrs.reduce((s, a) => s + a[i], 0));
        }
        function reviewPick(root, kind) { const [lvl, g] = reviewGeoKey(); return lvl && g && root[kind] && root[kind][lvl] ? (root[kind][lvl][g] || null) : null; }
        function reviewTypes() {
            if (currentTech === 'EV Vehicles') return currentEvSubtype === 'Total' ? ['BEV', 'PHEV'] : [currentEvSubtype];
            return currentHpSubtype === 'Domestic' ? ['Lct_BB005'] : currentHpSubtype === 'Hybrid' ? ['Lct_BB006'] : ['Lct_BB005', 'Lct_BB006'];
        }
        function reviewCov() { return currentTech === 'EV Vehicles' ? (currentEvSubtype === 'Total' ? 'BEV + PHEV' : currentEvSubtype) : reviewHpCoverage(); }
        const reviewN = (v, d) => v == null ? '—' : v.toLocaleString(undefined, { minimumFractionDigits: d || 0, maximumFractionDigits: d || 0 });
        function reviewLongTerm() {
            const L = __REVIEW_X.lt, S = __REVIEW_X.sens, [lvl, g] = reviewGeoKey();
            const ltNote = document.getElementById('reviewLtNote'), sec = document.getElementById('reviewSensSection');
            const out = { tech: currentTech, ltMsg: '', lt: [], sensTitle: '', sensMsg: '', sens: [], table: [] };
            Plotly.purge('reviewLtChart'); Plotly.purge('reviewSensChart');
            document.getElementById('reviewSensTable').innerHTML = '';
            const layout = (yTitle) => ({ xaxis: { title: 'Financial year (stock at 31 March of the second year)', type: 'category', tickangle: -45 }, yaxis: { title: yTitle, rangemode: 'tozero' },
                                         hovermode: 'closest', margin: { l: 70, r: 30, t: 20, b: 90 }, showlegend: true, legend: { x: 0, y: -0.35, orientation: 'h' } });
            let traces = [], yTitle = '', note = '';
            if (currentTech === 'EV Chargers') out.ltMsg = 'A comparable long-term forecast is not currently available for EV chargers: DFES 2026 forecasts vehicles, not charge points.';
            else if (!lvl) out.ltMsg = 'Long-term forecasts and sensitivities are shown at Network, Local Authority and LAEP level.';
            else if (!g) out.ltMsg = 'Select an area to see its long-term forecast.';
            else if (currentTech === 'Solar PV') {
                const r = reviewPick(L, 'solar');
                if (!r) out.ltMsg = 'No DFES 2026 rooftop PV series for this area.';
                else {
                    yTitle = 'Installed capacity (MW)';
                    note = 'DFES 2026 Holistic Transition installed rooftop PV capacity at 31 March of each financial year, ≤4 kW size band only (for reference). Annual values as published: not interpolated, extended or adjusted to actuals. Final year FY ' + L.fy[L.fy.length - 1] + '.';
                    [['le4', 'DFES 2026 Holistic Transition — rooftop ≤4 kW band', '#FF9800', 'dash']].forEach(([b, name, color, dash]) => {
                        if (r[b]) traces.push({ x: L.fy, y: r[b].map(v => v == null ? null : v / 1000), name, type: 'scatter', mode: 'lines+markers', line: { color, width: 2, dash }, marker: { size: 4 },
                                                customdata: L.years.map(y => `31 March ${y + 1}`), hovertemplate: `FY %{x} (%{customdata})<br>%{y:,.1f} MW<extra>${name}</extra>` });
                    });
                }
            } else {
                const kind = currentTech === 'EV Vehicles' ? 'ev' : 'hp', r = reviewPick(L, kind), types = reviewTypes(), unit = kind === 'ev' ? 'vehicles' : 'heat pumps';
                if (kind === 'hp' && reviewHpNoSeries()) out.ltMsg = 'No DFES 2026 Heat Pump series for this area.';
                else if (!r) out.ltMsg = 'No long-term forecast for this area.';
                else {
                    yTitle = kind === 'ev' ? 'Vehicle stock' : 'Installed heat pumps (stock)';
                    note = `Total ${unit} at 31 March of each financial year, annual values as published: not interpolated, extended or adjusted to actuals or estimates. Final year FY ${L.fy[L.fy.length - 1]}.`;
                    const lab = { dfes: 'DFES 2026 Holistic Transition', neso_ht: 'HT — Holistic Transition with LAEP inputs', neso_htb: 'HTB — Holistic Transition without LAEP or tRESP inputs' };
                    const on = { dfes: showDfes, neso_ht: showNesoHt, neso_htb: showNesoHtb };
                    const sty = { dfes: ['#FF9800', 'dash'], neso_ht: ['#1565C0', 'solid'], neso_htb: ['#00838F', 'dot'] };
                    ['dfes', 'neso_ht', 'neso_htb'].forEach(k => {
                        if (!on[k]) return;
                        const y = reviewSum(r[k], types); if (!y || y.every(v => v == null)) return;
                        const name = `${lab[k]} — ${reviewCov()}`;
                        traces.push({ x: L.fy, y, name, _series: k, type: 'scatter', mode: 'lines+markers', line: { color: sty[k][0], width: 2, dash: sty[k][1] }, marker: { size: 4 },
                                      customdata: L.years.map(yy => `31 March ${yy + 1}`), hovertemplate: `FY %{x} (%{customdata})<br>%{y:,.0f} ${unit}<extra>${name}</extra>` });
                    });
                    if (!traces.length) out.ltMsg = 'All forecast series are switched off (Series tick-boxes).';
                    // ED3 sensitivity (approved 2026-12-15): FY 2025/26 to 2050/51, with the Sensitivity tick-box; heat pumps and EV Type BEV / Total
                    const h = reviewShowSens ? reviewSensEntry() : null, SY = __REVIEW_X.sens.years;
                    if (h) {
                        const sl = reviewSensLabel(), name = `ED3 sensitivity — ${reviewCov()}`;
                        traces.push({ x: L.fy, y: L.years.map(yy => SY.includes(yy) ? h.annual[SY.indexOf(yy)] : null), name, _series: 'sens', _sens: true, _sensShort: sl,
                                      type: 'scatter', mode: 'lines+markers', line: { color: '#6a1b9a', width: 2.5, dash: 'dashdot' }, marker: { size: 4 },
                                      customdata: L.years.map(yy => `31 March ${yy + 1}`), hovertemplate: `FY %{x} (%{customdata})<br>%{y:,.0f} ${unit}<extra>${sl}</extra>` });
                        note += ` ${sl} (purple): from FY ${__REVIEW_X.sens.fy[0]}; see the ED3 sensitivity chart below.`;
                    }
                }
            }
            if (traces.length) Plotly.newPlot('reviewLtChart', traces, layout(yTitle), { responsive: true });
            document.getElementById('reviewLtChart').style.display = traces.length ? 'block' : 'none';
            ltNote.textContent = out.ltMsg || note;
            out.lt = traces.filter(t => !t._sens).map(t => ({ name: t.name, series: t._series, x: t.x, y: t.y }));
            out.ltSens = traces.filter(t => t._sens).map(t => ({ name: t.name, x: t.x, y: t.y }));
            // ---- ED3 sensitivity chart and table (separate chart so it is not mistaken for a DFES scenario); shown whatever the tick-box
            const isEv = currentTech === 'EV Vehicles', isHp = currentTech === 'Heat Pump';
            sec.style.display = (isEv || isHp) ? 'block' : 'none';
            { const nb = document.getElementById('reviewSensNoteBlock'); if (nb) nb.style.display = sec.style.display; }
            if (isEv || isHp) {
                const S = __REVIEW_X.sens, unit = isEv ? 'vehicles' : 'heat pumps', fyRange = `FY ${S.fy[0]} to ${S.fy[S.fy.length - 1]}`;
                const evCov = isEv ? ({ Total: 'all electric vehicles', BEV: 'battery-electric vehicles', PHEV: 'plug-in hybrids (not shown)' }[currentEvSubtype] || 'electric vehicles') : '';
                document.getElementById('reviewSensTitle').textContent = out.sensTitle = isEv ? `ED3 sensitivity — ${evCov}, ${fyRange}` : `ED3 sensitivity — heat pumps, ${fyRange}`;
                { const nt = document.getElementById('reviewSensNoteTitle'); if (nt) nt.textContent = out.sensTitle; }
                const desc = isEv
                    ? 'ED3 sensitivity for electric vehicles — the sensitivity submitted in UK Power Networks\' ED3 business plan, not a DFES scenario: DFES 2026 Holistic Transition with battery-electric cars scaled each year to the ED3 submitted totals (mostly below DFES; slightly above in 2049–2050), using the yearly factor in the table; other battery-electric vehicles (vans, taxis, private hire, motorcycles) and plug-in hybrids as in DFES. Values at 31 March of each financial year.'
                    : 'ED3 sensitivity for heat pumps — the sensitivity submitted in UK Power Networks\' ED3 business plan, not a DFES scenario: the DFES 2026 Holistic Transition heat pumps and hybrid heat pumps in each area multiplied by a yearly factor (in the table). Values at 31 March of each financial year.'
                      + (currentArea === 'UKPN Total' && currentGeographyLevel === 'Network' ? ' Here both lines are sums of the local DFES values; the long-term chart above shows the published network total.' : '');
                const h = reviewSensEntry();
                if (out.ltMsg && !/switched off/.test(out.ltMsg)) out.sensMsg = out.ltMsg;
                else if (isEv && currentEvSubtype === 'PHEV') out.sensMsg = REVIEW_SENS_PHEV_NOTE;
                else if (!h) out.sensMsg = 'No ED3 sensitivity for this area.';
                document.getElementById('reviewSensNote').textContent = desc + (out.sensMsg ? ' ' + out.sensMsg : '');
                document.getElementById('reviewSensChart').style.display = out.sensMsg ? 'none' : 'block';
                if (!out.sensMsg) {
                    const fy = S.fy, orig = h.dfes, sens = h.annual, fac = isEv ? S.factors.bev_cars_eff : S.factors.hp, sl = reviewSensLabel();
                    const cov = isEv ? evCov : reviewHpCoverage();
                    const oAdd = orig.map((v, i) => i === 0 ? null : v - orig[i - 1]), sAdd = sens.map((v, i) => i === 0 ? null : v - sens[i - 1]);
                    const cd = fy.map((_, i) => [reviewN(orig[i]), reviewN(sens[i]), fac[i].toFixed(4)]);
                    const ht = `FY %{x} (31 March)<br>Original DFES stock: %{customdata[0]}<br>ED3 sensitivity: %{customdata[1]} (${isEv ? 'battery-electric cars × ' : ''}yearly factor %{customdata[2]})<extra>%{fullData.name}</extra>`;
                    const tr = [{ x: fy, y: orig, name: `Original DFES 2026 Holistic Transition — ${cov}`, type: 'scatter', mode: 'lines+markers', line: { color: '#FF9800', width: 2, dash: 'dash' }, customdata: cd, hovertemplate: ht },
                                { x: fy, y: sens, name: `${sl} — ${cov}`, _sens: true, _sensShort: sl, type: 'scatter', mode: 'lines+markers', line: { color: '#6a1b9a', width: 3 }, customdata: cd, hovertemplate: ht }];
                    Plotly.newPlot('reviewSensChart', tr, layout(isEv ? 'Electric vehicles (stock)' : 'Installed heat pumps (stock)'), { responsive: true });
                    out.sens = tr.map(t => ({ name: t.name, x: t.x, y: t.y }));
                    const cars = isEv ? h.cars : null;
                    out.table = fy.map((f, i) => Object.assign({ fy: f, orig: orig[i], origAdd: oAdd[i], sensAdd: sAdd[i], sens: sens[i], factor: fac[i] },
                                                               cars ? { carsDfes: cars.dfes[i], carsSens: cars.sens[i] } : {}));
                    const cell = 'padding:3px 8px;text-align:right;border-bottom:1px solid #eee;white-space:nowrap';
                    const rows = cars
                        ? [['Original DFES stock', orig.map(v => reviewN(v))], ['of which battery-electric cars', cars.dfes.map(v => reviewN(v))],
                           ['Yearly factor applied (battery-electric cars)<sup>*</sup>', fac.map(v => v.toFixed(4))], ['Battery-electric cars in the ED3 sensitivity', cars.sens.map(v => reviewN(v))],
                           ['ED3 sensitivity stock', sens.map(v => reviewN(v))],
                           ['Original annual addition', oAdd.map(v => reviewN(v))], ['Sensitivity annual addition', sAdd.map(v => reviewN(v))],
                           ['Sensitivity minus original', sens.map((v, i) => reviewN(v - orig[i]))]]
                        : [['Original DFES stock', orig.map(v => reviewN(v))], ['Yearly factor', fac.map(v => v.toFixed(4))], ['ED3 sensitivity stock', sens.map(v => reviewN(v))],
                           ['Original annual addition', oAdd.map(v => reviewN(v))], ['Sensitivity annual addition', sAdd.map(v => reviewN(v))],
                           ['Sensitivity minus original', sens.map((v, i) => reviewN(v - orig[i]))]];
                    document.getElementById('reviewSensTable').innerHTML = `<table style="border-collapse:collapse;font-size:12px"><thead><tr><th style="${cell};text-align:left">FY (${unit}, 31 March)</th>${fy.map(f => `<th style="${cell}">${f}</th>`).join('')}</tr></thead><tbody>`
                        + rows.map(([lab, arr]) => `<tr><td style="${cell};text-align:left;font-weight:600">${lab}</td>${arr.map(v => `<td style="${cell}">${v}</td>`).join('')}</tr>`).join('') + '</tbody></table>'
                        + (cars ? `<div style="font-size:11px;color:#555;margin-top:4px">${REVIEW_SENS_EV_FACTOR_NOTE}</div>` : '');
                }
            }
            window.__reviewLt = out;
        }
        const reviewUpdateChartsBase = updateCharts;
        function reviewEvCaveat() {   // EV actuals exclude buses and HGVs (note on every EV chart, viewer wording)
            const x = __REVIEW_META.ev_exclusion; if (!x || currentTech !== 'EV Vehicles') return;
            ['monthlyCaveat', 'stockCaveat'].forEach(id => { const el = document.getElementById(id);
                if (el && !el.textContent.includes(x.display_note)) el.textContent = x.display_note + ' ' + el.textContent; });
        }
        updateCharts = function () {
            reviewOrderCharts();
            reviewUpdateChartsBase();
            try { reviewEvCaveat(); reviewSensCaveats(); reviewLongTerm(); } catch (e) { window.__reviewErrors.push('reviewLongTerm: ' + e.message); }
        };
        // v1.10 (approved 2026-12-17): electric vehicles show the installed stock chart first, then the monthly net change chart; the notes
        // below the charts follow the same order (other technologies: monthly chart first, as before)
        function reviewOrderCharts() {
            const mc = document.getElementById('monthlyChartContainer'), sc = document.getElementById('stockChartContainer');
            const mn = document.getElementById('monthlyCaveatBlock'), sn = document.getElementById('stockCaveatBlock');
            const stockFirst = currentTech === 'EV Vehicles';
            const put = (a, b) => { if (a && b && a.parentNode === b.parentNode && a.nextElementSibling !== b) a.parentNode.insertBefore(a, b); };
            if (stockFirst) { put(sc, mc); put(sn, mn); } else { put(mc, sc); put(mn, sn); }
        }
        // loaders run once even when a background preload and a click overlap (no duplicate selector entries)
        const reviewOnce = f => { let p = null; return function () { return p || (p = f.apply(this, arguments)); }; };
        loadLaData = reviewOnce(reviewWithLaOptions(loadLaData)); loadLaepData = reviewOnce(loadLaepData); loadLsoaData = reviewOnce(loadLsoaData);
        // ---- v1.10 (user-reported 2026-12-17, item 11): the page built its council list with new Set(rows.map(r => ({code, name}))) - a Set of
        // new objects keeps every data row, so each LA appeared once per row. The list is rebuilt here: unique by LA code, sorted by name, the
        // selector cleared and refilled (placeholder kept); the LAEP selector is de-duplicated the same way
        function reviewUniqueCouncils(rows) {
            const by = new Map();
            (rows || []).forEach(r => { if (r && r.LAD22CD && r.LAD22NM && !by.has(String(r.LAD22CD))) by.set(String(r.LAD22CD), String(r.LAD22NM)); });
            return Array.from(by, ([code, name]) => ({ code, name })).sort((a, b) => a.name.localeCompare(b.name) || a.code.localeCompare(b.code));
        }
        function reviewFillSelect(sel, items, placeholder) {   // items [{value, label}]: cleared and refilled, unique by value, keeps the selection if still present
            if (!sel) return;
            const keep = sel.value, seen = new Set();
            while (sel.options.length) sel.remove(0);
            const ph = document.createElement('option'); ph.value = ''; ph.textContent = placeholder; sel.appendChild(ph);
            items.forEach(it => { if (seen.has(it.value)) return; seen.add(it.value); const o = document.createElement('option'); o.value = it.value; o.textContent = it.label; sel.appendChild(o); });
            sel.value = seen.has(keep) ? keep : '';
        }
        function reviewRebuildGeoOptions() {
            if (laData && laData.length) {
                laCouncils = reviewUniqueCouncils(laData);
                reviewFillSelect(document.getElementById('laSelector'), laCouncils.map(c => ({ value: c.code, label: c.name })), 'Select a council...');
            }
            const ls = document.getElementById('laepSelector');
            if (ls) { const v = Array.from(ls.options).map(o => o.value).filter(Boolean); reviewFillSelect(ls, [...new Set(v)].sort().map(x => ({ value: x, label: x })), 'Select an LAEP...'); }
        }
        function reviewWithLaOptions(load) { return async function () { const r = await load.apply(this, arguments); reviewRebuildGeoOptions(); return r; }; }
        reviewRebuildGeoOptions();
        // ---- v1.10 (user-reported 2026-12-17, item 10): switching to Local Authority, LAEP or LSOA selects a default area at once (the area
        // containing the previous selection where known, else the first in the sorted list) instead of showing "No data available"; the
        // placeholder stays only when the list is genuinely empty
        let reviewPrevSel = null;
        document.querySelectorAll('.geo-btn').forEach(b => b.addEventListener('click', () => {   // capture: runs before the page resets the selection
            reviewPrevSel = { level: currentGeographyLevel, la: currentLa, laep: currentLaep, lsoa: currentLsoa, area: currentArea };
        }, true));
        function reviewDefaultArea(prev, ctx) {
            // pure: ctx = {level, councils [{code, name}], laeps [names], laepLas {laep: [codes]}, lsoas [codes], lsoaLaep {code: laep}}; returns the code / name
            const p = prev || {}, lasOf = n => (ctx.laepLas || {})[n] || [];
            if (ctx.level === 'LA') {
                const codes = (ctx.councils || []).map(c => c.code);
                if (p.la && codes.includes(p.la)) return p.la;
                if (p.laep) { const inL = (ctx.councils || []).filter(c => lasOf(p.laep).includes(c.code)); if (inL.length) return inL[0].code; }
                return codes[0] || null;
            }
            if (ctx.level === 'LAEP') {
                const ls = ctx.laeps || [];
                if (p.laep && ls.includes(p.laep)) return p.laep;
                if (p.la) { const hit = ls.find(n => lasOf(n).includes(p.la)); if (hit) return hit; }
                if (p.lsoa && ctx.lsoaLaep && ls.includes(ctx.lsoaLaep[p.lsoa])) return ctx.lsoaLaep[p.lsoa];
                return ls[0] || null;
            }
            if (ctx.level === 'LSOA') {
                const ls = ctx.lsoas || [];
                if (p.lsoa && ls.includes(p.lsoa)) return p.lsoa;
                const want = p.laep || (p.la ? Object.keys(ctx.laepLas || {}).find(n => lasOf(n).includes(p.la)) : null);
                if (want && ctx.lsoaLaep) { const hit = ls.find(c => ctx.lsoaLaep[c] === want); if (hit) return hit; }
                return ls[0] || null;
            }
            return null;
        }
        function reviewApplyDefaultArea() {
            const lvl = currentGeographyLevel;
            if (!['LA', 'LAEP', 'LSOA'].includes(lvl) || (lvl === 'LA' && currentLa) || (lvl === 'LAEP' && currentLaep) || (lvl === 'LSOA' && currentLsoa)) return;
            const laepLas = Object.fromEntries(Object.entries((__REVIEW_X.acc || {}).laeps || {}).map(([n, v]) => [n, v.las || []]));
            let lsoaLaep = null;
            if (lvl === 'LSOA' && typeof lsoaData !== 'undefined' && lsoaData) { lsoaLaep = {}; lsoaData.forEach(r => { if (r.LAEP && !(r.LSOA21CD in lsoaLaep)) lsoaLaep[r.LSOA21CD] = r.LAEP; }); }
            const ls = document.getElementById('laepSelector');
            const pick = reviewDefaultArea(reviewPrevSel && reviewPrevSel.level !== lvl ? reviewPrevSel : null,
                { level: lvl, councils: laCouncils, laeps: ls ? Array.from(ls.options).map(o => o.value).filter(Boolean) : [], laepLas,
                  lsoas: (typeof allLsoas !== 'undefined' && allLsoas) || [], lsoaLaep });
            if (!pick) return;   // the list is genuinely empty: the placeholder stays
            if (lvl === 'LA') { currentLa = pick; const s = document.getElementById('laSelector'); if (s) s.value = pick; }
            else if (lvl === 'LAEP') { currentLaep = pick; if (ls) ls.value = pick; }
            else { currentLsoa = pick; const i = document.getElementById('lsoaSearch'); if (i) i.value = pick; }
        }
        const reviewUpdateDashboardBase = updateDashboard;
        updateDashboard = function () { try { reviewApplyDefaultArea(); } catch (e) { window.__reviewErrors.push('default area: ' + e.message); } return reviewUpdateDashboardBase.apply(this, arguments); };
        // EV at LSOA level: no DfT figures are published for single LSOAs - say so instead of "No data available for this selection"
        const reviewUpdateKpisBase = updateKPIs;
        updateKPIs = function () {
            reviewUpdateKpisBase.apply(this, arguments);
            const c = document.getElementById('kpis');
            if (c && currentTech === 'EV Vehicles' && currentGeographyLevel === 'LSOA' && /No data available/.test(c.textContent))
                c.innerHTML = '<div class="error">Electric vehicle figures are not available for individual LSOAs; choose Network, Local Authority or LAEP.</div>';
        };
        loadHpIntegrationLa = reviewOnce(loadHpIntegrationLa); loadHpIntegrationLaep = reviewOnce(loadHpIntegrationLaep);
        loadEvIntegrationLa = reviewOnce(loadEvIntegrationLa); loadEvIntegrationLaep = reviewOnce(loadEvIntegrationLaep);
        async function reviewPreload() {   // after first render: unpack LA / LAEP data in the background so drilldowns open quickly
            const st = document.getElementById('reviewLoadState');
            const say = t => { if (st) st.textContent = t; };
            const t0 = Date.now();
            try {
                say('Preparing local authority and LAEP views in the background…');
                await loadLaData(); await loadHpIntegrationLa(); await loadEvIntegrationLa();
                await loadLaepData(); await loadHpIntegrationLaep(); await loadEvIntegrationLaep();
                say(`Local authority and LAEP views ready (${((Date.now() - t0) / 1000).toFixed(0)} s).`);
                window.__reviewPreloadMs = Date.now() - t0;
            } catch (e) { say('Background preparation stopped: ' + e.message); }
        }
"""

# ------------------------------------------------------------------ REVIEW v1.7 (stakeholder feedback, approved by the user 2026-12-08)
ACCURACY_JS = r"""
        // ---------------- REVIEW v1.7 (stakeholder feedback, approved 2026-12-08): A1 short legend names + series key; A2 legend on top,
        // axis automargin, fixed chart height, no in-plot titles; A3 selector tooltips; A4 ED3 wording; A5 coverage wording; B common
        // DFES 31 March 2025 baseline for HT / HTB ("Rebased", default; "As published" toggle for HT / HTB); C accuracy cards (EV, Heat
        // Pump); D LAEP accuracy overview. REVIEW v1.8 (option B, approved 2026-12-10): the EV actual is always the PUBLISHED C1 stock
        // (excl. buses / HGVs) after 31 March 2025 and starts at the DFES 31 March 2025 value at every level; the SMMT nowcast is published.
        // Card and overview figures are computed in data_manager/review_accuracy.py and embedded as __REVIEW_X.acc.
        const REVIEW_ACC = __REVIEW_X.acc, REVIEW_KEY = REVIEW_ACC.constants.key, REVIEW_T0 = REVIEW_ACC.constants.t0, REVIEW_SER = ['dfes', 'ht', 'htb'];
        let reviewBasis = 'rebased';
        const REVIEW_SHORT = [   // [long-name pattern, short legend name, series-key entry]; first match wins
            [/^SMMT/, 'Estimate', 'smmt'],
            [/^(ED3|Sensitivity)/i, 'ED3 sensitivity', 'sens'],
            [/≤4 kW band/, 'DFES 2026 ≤4 kW (ref.)', null],
            [/^(Original )?DFES/, 'DFES 2026', 'dfes'],
            [/Holistic Transition Basic|^HTB\b/, 'HTB', 'htb'],
            [/Holistic Transition|^HT\b/, 'HT', 'ht'],
            [/^Estimated (EV stock|cumulative net stock additions|quarterly net stock change)$/, 'Actual', 'actual'],
            [/^Net change$/, 'Net change', 'actual'],
            [/^(Installed position|Domestic heat pump installations)/, 'Actual', 'actual'],
            [/^Solar PV ≤4 kW/, 'Actual (≤4 kW)', 'actual'],
            [/^Domestic charger notifications/, 'Home chargers (actual)', 'actual'],
            [/DEVICES first listed|devices first listed/i, 'Public devices', null],
            [/connectors first listed/i, 'Public connectors', null],
            [/non-domestic/i, 'Non-domestic / unknown', null],
            [/^(V2G|Vehicle-to-grid)/, 'Vehicle-to-grid', null]];
        function reviewShort(name) {
            const n = String(name || '');
            for (const [re, s, k] of REVIEW_SHORT) if (re.test(n)) return [s, k];
            return [n.length > 32 ? n.split(/ \(| — /)[0].slice(0, 32) : n, null];
        }
        const REVIEW_CHARTS = ['monthlyChart', 'stockChart', 'reviewLtChart', 'reviewSensChart'];   // v1.10: no EV cumulative chart
        const reviewEsc = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
        // v1.10 (approved 2026-12-17): hover labels stay inside the page - long descriptions are wrapped (at most REVIEW_HOVER_WRAP visible
        // characters per line, outside tags and %{...} placeholders) so Plotly can place the label beside the cursor (it flips to the left
        // near the right edge); labels are left-aligned
        const REVIEW_HOVER_WRAP = 56;
        function reviewWrapHover(ht, n) {
            n = n || REVIEW_HOVER_WRAP;
            if (!ht) return ht;
            const s = String(ht), ix = s.indexOf('<extra>'), extra = ix >= 0 ? s.slice(ix) : '';   // the <extra> name is never wrapped
            return (ix >= 0 ? s.slice(0, ix) : s).split('<br>').map(seg => {
                let out = '', vis = 0, tag = false, ph = 0;
                for (let i = 0; i < seg.length; i++) {
                    const ch = seg[i];
                    if (!tag && ch === '%' && seg[i + 1] === '{') ph++;
                    if (ph && ch === '}') { ph--; out += ch; vis++; continue; }
                    if (!ph && ch === '<') tag = true;
                    if (tag) { out += ch; if (ch === '>') tag = false; continue; }
                    if (!ph && ch === ' ' && vis >= n) { out += '<br>'; vis = 0; continue; }
                    out += ch; if (!ph) vis++;
                }
                return out;
            }).join('<br>') + extra;
        }
        // B: as-published value of a rebased line for the hover, by period (x = 'YYYY-MM' or a date); null when no row carries it or a
        // period has more than one row (ambiguous); blanks are a dash, never zero
        function reviewRawCustom(xs, rows, field) {
            const m = {};
            for (const r of rows || []) { if (!r || !r._published || r.period == null) continue; if (r.period in m) return null; m[r.period] = r._published[field]; }
            if (!Object.keys(m).length) return null;
            return Array.from(xs || []).map(x => { const v = m[String(x).slice(0, 7)]; return v == null || v === '' || isNaN(+v) ? '—' : Math.round(+v).toLocaleString('en-GB'); });
        }
        function reviewLegendify(traces, layout, chartId) {   // short legend names, full description in the hover, legend above the plot
            const rebased = reviewBasis === 'rebased' && ['EV Vehicles', 'Heat Pump'].includes(currentTech);
            const rb = window.__reviewRebase, rawOk = rebased && chartId === 'stockChart' && currentGeographyLevel !== 'LSOA' && rb && rb.applied && !rb.noBaseline;
            const out = (traces || []).map(t => {
                const long = t._long || t.name || '';
                const [short, key] = t._sens ? [t._sensShort || 'ED3 sensitivity', 'sens'] : reviewShort(long);
                const c = Object.assign({}, t, { name: short, _long: long, _key: key });
                if (!c.hovertemplate) {
                    const ints = (c.y || []).every(v => v == null || Math.abs(v - Math.round(v)) < 1e-9);
                    const reb = rebased && ['ht', 'htb'].includes(key) ? ' · drawn from the DFES 31 March 2025 figure' : '';
                    const desc = reviewEsc(key ? reviewKeyText(key) : long) + reb;   // viewer wording only (internal series names are not shown)
                    const raw = reb && rawOk ? reviewRawCustom(c.x, filteredData, key) : null;   // stock chart: the HT / HTB value as published next to the rebased one
                    // v1.8: EV actual = published C1; the hover names the DFES start and (v1.8.1) the C1 - DFES difference in the first quarter
                    const evn = !raw && key === 'actual' && currentTech === 'EV Vehicles' && currentGeographyLevel !== 'LSOA' && rb && ['stockChart', 'monthlyChart'].includes(chartId)
                        ? reviewEvActualHover(c.x, rb, chartId) : null;
                    if (raw) c.customdata = raw; else if (evn) c.customdata = evn;
                    c.hovertemplate = `<b>${reviewEsc(short)}</b> %{y:,.${ints ? 0 : 1}f}${raw ? ' · as published %{customdata}' : evn ? ' · %{customdata}' : ''}<br><span style="font-size:10px">${desc}</span><extra></extra>`;
                } else c.hovertemplate = c.hovertemplate.replace('<extra>Sensitivity</extra>', `<extra>${reviewEsc(short)}</extra>`);
                c.hovertemplate = reviewWrapHover(c.hovertemplate);
                return c;
            });
            const L = Object.assign({}, layout || {});
            L.hoverlabel = Object.assign({ align: 'left', namelength: -1, font: { size: 11 } }, L.hoverlabel || {});   // v1.10
            const title = a => (a && a.title && typeof a.title === 'object') ? Object.assign({}, a.title) : { text: a && a.title != null ? String(a.title) : '' };
            L.title = '';                                   // the chart's own heading above the plot is the title (no duplicate)
            L.height = 480;
            L.legend = { orientation: 'h', x: 0, xanchor: 'left', y: 1.02, yanchor: 'bottom', font: { size: 12 }, bgcolor: 'rgba(255,255,255,0)' };
            L.margin = Object.assign({}, L.margin || {}, { t: 30, r: 20, b: 50 });
            L.margin.l = Math.max(60, L.margin.l || 0);
            L.xaxis = Object.assign({}, L.xaxis || {}, { automargin: true, title: Object.assign(title(L.xaxis), { standoff: 14 }) });
            L.yaxis = Object.assign({}, L.yaxis || {}, { automargin: true, title: Object.assign(title(L.yaxis), { standoff: 10 }) });
            return [out, L];
        }
        const reviewNewPlotBase = Plotly.newPlot;
        Plotly.newPlot = function (id, traces, layout, config) {
            const key = typeof id === 'string' ? id : (id && id.id);
            if (REVIEW_CHARTS.includes(key)) {
                const r = reviewLegendify(traces, layout, key); traces = r[0]; layout = r[1];
                // v1.8: mark the June 2025 step of the EV actual (v1.8.1: it includes the C1 - DFES difference at 31 March 2025)
                if (currentTech === 'EV Vehicles' && currentGeographyLevel !== 'LSOA' && ['stockChart', 'monthlyChart'].includes(key)) {
                    const rb = window.__reviewRebase, a = rb && !rb.noBaseline ? reviewEvStepAnnotation(traces.find(t => t._key === 'actual'), rb.c1d) : null;
                    if (a) layout.annotations = (layout.annotations || []).concat([a]);
                }
            }
            return reviewNewPlotBase.call(Plotly, id, traces, layout, config);
        };
        // ---- B: common baseline (v1.8, option B approved 2026-12-10). HT and HTB: rebased(t) = DFES(t0) + (series(t) - series(t0)),
        // t0 = 31 March 2025, same geography and type. The EV actual and the SMMT nowcast stay PUBLISHED (C1 excl. buses / HGVs); the EV
        // line starts at the DFES 31 March 2025 value (reviewEvOpening) and c1d = C1(t0) - DFES(t0) is reported, never added (v1.8.1, F2). DFES, the
        // ED3 sensitivities and the heat pump installed position are unchanged. No DFES(t0), or DFES(t0) = 0 (v1.8.1, F1): no baseline, HT / HTB
        // are not plotted (never zero-filled).
        function reviewRebaseRows(rows, tech, apply) {
            const num = v => (v == null || v === '' || isNaN(+v)) ? null : +v;
            const r0 = rows.find(r => r.period === REVIEW_T0) || {};
            const info = { tech, applied: !!apply, dfes0: num(r0.dfes_monthly_benchmark), ht0: num(r0.neso_ht), htb0: num(r0.neso_htb),
                           a0: tech === 'EV Vehicles' && r0.comparison_point_type === 'Observation' ? num(r0.actual_install_count) : null };
            info.noBaseline = info.dfes0 == null || info.dfes0 === 0;
            info.c1d = !info.noBaseline && info.a0 != null ? info.a0 - info.dfes0 : null;
            if (!apply) return info;
            const reb = (v, s0) => (v == null || s0 == null || info.noBaseline) ? null : info.dfes0 + (v - s0);
            rows.forEach(r => {
                r._published = { ht: r.neso_ht, htb: r.neso_htb };
                r.neso_ht = reb(num(r.neso_ht), info.ht0);
                r.neso_htb = reb(num(r.neso_htb), info.htb0);
            });
            return info;
        }
        const reviewFilterBase = filterData;
        filterData = function () {
            reviewFilterBase();
            window.__reviewRebase = null;
            if (!['EV Vehicles', 'Heat Pump'].includes(currentTech) || currentGeographyLevel === 'LSOA' || !filteredData.length) return;
            filteredData = filteredData.map(r => Object.assign({}, r));    // never mutate shared rows
            window.__reviewRebase = reviewRebaseRows(filteredData, currentTech, reviewBasis === 'rebased');
        };
        // ---- v1.8 EV actual (option B): the 31 March 2025 point is the DFES value of the selected geography and fuel at every level
        // (Network, LA, LAEP; the page's own Network rule applied to LA / LAEP); later points are the published C1 values. Without a DFES
        // 31 March 2025 value, or with a DFES value of 0 there (v1.8.1, F1), that point is omitted (never zero) and the line starts at the
        // first published C1 value after it.
        let reviewEvPlaceholder = false;
        function reviewEvOpening(rows) {
            const row = rows.find(r => r.period === EV_BASELINE_PERIOD);
            const v = row ? row.dfes_monthly_benchmark : null;
            return { source: 'dfes', value: v == null || v === '' || +v === 0 ? null : v };
        }
        function reviewEvOpeningAt(rows, level, base) {
            if (level === 'LSOA') return base(rows);
            const o = reviewEvOpening(rows);
            return o.value == null && reviewEvPlaceholder ? { source: 'nodfes', value: 0 } : o;
        }
        function reviewEvNoDfesSeries(s) {   // built with a placeholder 31 March 2025 point, which is dropped here (never plotted)
            if (!s) return null;
            s.observed = s.observed.slice(1);
            if (!s.observed.length) return null;
            s.baselineSource = 'nodfes';
            return s;
        }
        function reviewEvBuild(rows, base) {
            const s = base(rows);
            if (s || !rows.length) return s;
            reviewEvPlaceholder = true;
            try { return reviewEvNoDfesSeries(base(rows)); } finally { reviewEvPlaceholder = false; }
        }
        const reviewEvOpeningBase = evOpeningBaseline;
        evOpeningBaseline = function (rows) { return reviewEvOpeningAt(rows, currentGeographyLevel, reviewEvOpeningBase); };
        const reviewEvSeriesBase = buildEvSelectedSeries;
        buildEvSelectedSeries = function (rows) { return currentGeographyLevel === 'LSOA' ? reviewEvSeriesBase(rows) : reviewEvBuild(rows, reviewEvSeriesBase); };
        const reviewEvEmptyBase = evEmptyMessage;
        evEmptyMessage = function (rows) {
            if (rows.length && currentGeographyLevel !== 'LSOA') return 'No DfT vehicle figures for this selection';
            return reviewEvEmptyBase(rows);
        };
        // hover text per point of the EV actual (stock, cumulative, quarterly charts): the DFES start and (v1.8.1, F2) the C1 - DFES difference
        // (viewer wording 2026-12-14: "DfT count"; c1d = DfT count - DFES at 31 March 2025, sign unchanged)
        function reviewEvFirstQ(c1d) {   // F2 wording: the sign says whether the first-quarter step is larger (+) or smaller (−) than DfT growth alone
            return c1d == null ? 'difference between DFES and the DfT count at 31 March 2025 not available'
                               : `the step to June 2025 includes the difference between DFES and the DfT count at 31 March 2025 (${reviewSigned(c1d)})`;
        }
        function reviewEvActualHover(xs, rb, chart) {
            const P = 'DfT count (excl. buses and lorries)';
            if (rb && rb.noBaseline) return Array.from(xs || []).map(() => P);
            const c1d = rb && rb.c1d != null ? reviewSigned(rb.c1d) : null;
            const inc = reviewEvFirstQ(rb ? rb.c1d : null);
            const N = v => v == null ? '—' : Math.round(v).toLocaleString('en-GB');
            return Array.from(xs || []).map(x => {
                const p = String(x).slice(0, 7);
                if (chart === 'monthlyChart') return p === '2025-06' ? inc : 'change between DfT quarters';
                if (p === '2025-03') return chart === 'stockChart' ? `starts at the DFES 31 Mar 2025 figure (DfT count then: ${N(rb && rb.a0)}; difference ${c1d || 'not available'})` : 'start: DFES 31 Mar 2025 figure';
                if (chart === 'evCumulativeChart') return `DfT count minus the DFES 31 Mar 2025 figure; ${inc}`;
                return p === '2025-06' ? `${P}; ${inc}` : P;
            });
        }
        function reviewEvStepAnnotation(trace, c1d) {   // marks the June 2025 step of the EV actual
            if (!trace || c1d == null) return null;
            const xs = Array.from(trace.x || []), i = xs.findIndex(x => String(x).slice(0, 7) === '2025-06');
            if (i < 0 || trace.y[i] == null) return null;
            return { x: xs[i], y: trace.y[i], xref: 'x', yref: 'y', text: `step to June 2025 includes the difference<br>between DFES and the DfT count (${reviewSigned(c1d)})`, showarrow: true, arrowhead: 2,
                     ax: 60, ay: -40, align: 'left', font: { size: 11, color: '#6a1b9a' }, bgcolor: 'rgba(255,255,255,0.9)', bordercolor: '#9C27B0', borderwidth: 1 };
        }
        function reviewEvC1Text(rb) { return rb && rb.c1d != null ? reviewSigned(rb.c1d) : 'not available'; }
        function reviewEvNote(rb) {   // the approved note with this geography's value (v1.8.1), viewer wording (2026-12-14)
            const T = REVIEW_TXT;
            if (!rb || rb.noBaseline) return T.ev_no_dfes_note;
            const t = T.ev_note.replace('{c1_minus_dfes}', reviewEvC1Text(rb));
            return rb.applied ? t : t + ' ' + T.ev_ht_published;
        }
        // the page's monthly-estimate sentence on the EV charts, in viewer wording (same conditions as the live page's evSmmtCaveat)
        evSmmtCaveat = function (series, quarterly) {
            if (!series || !series.smmt) {
                const st = smmtLevelState[{ Network: 'dno', LA: 'la', LAEP: 'laep' }[currentGeographyLevel] || 'dno'];
                if (st && (st.state === 'stale' || st.state === 'invalid')) return ' The monthly estimate is not shown because it is out of date.';
                return '';
            }
            if (!series.smmt.show) return ' The monthly estimate is hidden.';
            let text = ` Estimate (green, dotted): monthly estimate from ${reviewMonthName(series.latestActualPeriod)} to ${reviewMonthName(series.smmt.end)}, based on national new-vehicle registrations (SMMT) allocated to this area; not a final figure. Forecast lines are shown to the same month.`;
            if (quarterly) text += evSmmtQuarterEnds(series).length ? ' Its bars cover complete quarters only.' : ' It does not yet cover a complete quarter, so it has no bar.';
            return text;
        };
        function reviewRebaseCaveats() {
            const rb = window.__reviewRebase;
            if (!rb || !['EV Vehicles', 'Heat Pump'].includes(currentTech) || currentGeographyLevel === 'LSOA') return;
            const N = v => v == null ? '—' : Math.round(v).toLocaleString();
            const T = REVIEW_TXT, ev = currentTech === 'EV Vehicles';
            const ids = ev ? ['monthlyCaveat', 'stockCaveat'] : ['monthlyCaveat', 'stockCaveat'];
            const edit = (id, f) => { const el = document.getElementById(id); if (el) el.textContent = f(el.textContent); };
            const onCards = 'The accuracy cards and the LAEP overview always draw HT and HTB from the DFES 31 March 2025 figure.';
            const start = `(At 31 March 2025: DFES ${N(rb.dfes0)}${ev ? `, DfT count ${N(rb.a0)}` : ''}; HT / HTB as published ${N(rb.ht0)} / ${N(rb.htb0)}.)`;
            let lead;
            if (ev) lead = rb.noBaseline ? reviewEvNote(rb) : `${reviewEvNote(rb)} ${rb.applied ? `${T.align_note} ${start}` : onCards}`;
            else if (!rb.applied) lead = `As published: every series at its own published level. ${onCards}`;
            else if (rb.noBaseline) lead = `No DFES baseline (31 March 2025${rb.dfes0 === 0 ? ': the DFES figure is zero' : ''}) for this area, so HT and HTB are not shown.`;
            else lead = `${T.align_note} ${start}`;
            const month = (y, m) => new Date(+y, +m - 1, 1).toLocaleString('en-GB', { month: 'long', year: 'numeric' });
            ids.forEach(id => edit(id, t => {
                if (ev) {
                    // v1.8.1: the no-31-March-2025-point sentence first (the generic replacement below would otherwise break its match)
                    t = t.replace('All points, including March 2025, are calculated quarter-end EV stock estimates. DFES and UKPN lines are independent monthly interpolated stock trajectories and are not rebased to actuals.',
                                  'There is no 31 March 2025 point: the line starts at the first DfT quarter.')
                         .replace("March 2025 is the selected network area's DFES stock (an opening anchor, not a DVLA-observed value); later points are calculated quarter-end EV stock estimates.",
                                  'Later points are DfT quarterly counts.')
                         .replace('DFES and UKPN lines are independent monthly interpolated stock trajectories and are not rebased to actuals.',
                                  'Forecast lines are interpolated monthly between 31 March values; no line is adjusted to actuals.')
                         .replace("The estimated series starts from the selected network area's DFES stock at 31 March 2025 (an opening anchor, not a DVLA-observed value), followed by calculated quarter-end EV stock estimates, so it is not actual-to-actual growth. DFES, Holistic Transition and Holistic Transition Basic are each measured from their own 31 March 2025 stock. No monthly EV actuals are inferred.",
                                  'Each line shows growth since 31 March 2025; DfT figures are quarterly (no monthly actuals are estimated).')
                         .replace('The estimated series uses calculated EV stock estimates for every quarter, including 31 March 2025, so it shows actual-to-actual estimated growth.',
                                  'Without a DFES 31 March 2025 figure there is no cumulative line for the actual.')
                         .replace('DFES, Holistic Transition and Holistic Transition Basic are each measured from their own 31 March 2025 stock and show forecast growth for comparison. No monthly EV actuals are inferred.',
                                  'Forecast lines show growth since 31 March 2025.')
                         .replace("Change in stock between consecutive quarter-end points. The first interval (to June 2025) is measured against the DFES 31 March 2025 opening anchor; later intervals are between calculated EV stock estimates. Forecast changes use each forecast's own stock over the same quarter boundaries. No monthly EV actuals are inferred.",
                                  'Change in the number of vehicles each quarter: the first quarter (to June 2025) from the DFES 31 March 2025 figure, later quarters between DfT counts. Forecast changes use the same quarters.')
                         .replace("Change between consecutive quarter-end calculated EV stock estimates, starting from the calculated 31 March 2025 stock. Forecast changes use each forecast's own stock over the same quarter boundaries. No monthly EV actuals are inferred.",
                                  'Change in the number of vehicles between DfT quarters, starting from the first DfT quarter. Forecast changes use the same quarters.')
                         .replace(/Shown to the latest actual observation \((\d{4})-(\d{2})\)\./, (_, y, m) => `Shown to the latest DfT quarter (${month(y, m)}).`);
                    if (id !== 'stockCaveat' && !rb.noBaseline) t = T.ev_growth_note.replace('{c1_minus_dfes}', reviewEvC1Text(rb)) + ' ' + t;
                }
                return lead + ' ' + t;
            }));
        }
        // ---- the "Estimate" tick-box (SMMT monthly estimate) applies to electric vehicles only: hidden on every other technology
        //      (approved 2026-12-14; display only, the tick-box state and every figure are unchanged)
        function reviewApplyEstimateBox() {
            const lab = document.getElementById('showSmmtLabel'); if (!lab) return;
            lab.style.display = currentTech === 'EV Vehicles' ? '' : 'none';
        }
        // ---- A3: selector labels and tooltips (series definitions); EV / HP use the same short names as the legends
        const reviewApplyTechBase = applyTechControls;
        applyTechControls = function () {
            reviewApplyTechBase();
            const set = (id, text, title) => { const inp = document.getElementById(id); if (!inp) return; const lab = inp.closest('label'); if (!lab) return; lab.title = title;
                const sp = lab.querySelector('span'); if (sp) sp.textContent = text; else if (lab.lastChild && lab.lastChild.nodeType === 3) lab.lastChild.textContent = ' ' + text; };
            set('showActual', currentTech === 'EV Chargers' ? 'Home chargers (actual)' : 'Actual', reviewKeyText('actual')); set('showDfes', 'DFES 2026', reviewKeyText('dfes')); set('showNesoHt', 'HT', reviewKeyText('ht'));
            set('showNesoHtb', 'HTB', reviewKeyText('htb')); set('showSmmt', 'Estimate', reviewKeyText('smmt')); set('showSens', 'ED3 sensitivity', reviewKeyText('sens'));
            const b = document.getElementById('reviewBasisLabel'); if (b) b.style.display = ['EV Vehicles', 'Heat Pump'].includes(currentTech) ? '' : 'none';
            reviewApplyEstimateBox();
        };
        // ---- A1: visible series key
        function reviewKeyPanel() {
            const el = document.getElementById('reviewKey'); if (!el) return;
            const ev = currentTech === 'EV Vehicles', hp = currentTech === 'Heat Pump';
            const items = ev ? ['actual', 'dfes', 'ht', 'htb', 'smmt', 'sens'] : hp ? ['actual', 'dfes', 'ht', 'htb', 'sens'] : ['actual'];
            const extra = currentTech === 'Solar PV' ? 'DFES 2026 ≤4 kW (ref.) – DFES rooftop band for installations of 4 kW or less (kW), for reference only. There is no HT or HTB forecast and no accuracy comparison for Solar PV; hover the actual line for the split by source.'
                        : currentTech === 'EV Chargers' ? 'The axis is a count. Public devices and Public connectors – first listed on ZapMap (not installation dates); Non-domestic / unknown and Vehicle-to-grid – other charger notifications, shown separately. There is no DFES forecast for chargers, so no accuracy comparison.'
                        : ev ? (currentEvSubtype === 'PHEV' ? REVIEW_SENS_PHEV_NOTE : '') : '';
            // v1.10: the monthly net change series (one series; the estimate months are lighter)
            const evEst = ev && currentGeographyLevel !== 'LSOA' && showSmmt && (__REVIEW_META.ev_exclusion || {}).nowcast === 'adjusted' ? reviewEstimateKeyText(__REVIEW_META.cutoffs.ev_actual) : '';
            const netKey = ev && currentGeographyLevel !== 'LSOA' ? `Net change (monthly chart) – change in the number of vehicles each month; each DfT quarter split equally over its three months.${evEst ? ' ' + evEst + ' (dashed, lighter part of the line).' : ''}` : '';
            const basis = (ev || hp) && currentGeographyLevel !== 'LSOA'
                ? `<div style="margin-top:4px"><em>${reviewEvAlignText()}${ev && window.__reviewRebase ? ' ' + reviewEsc(reviewEvNote(window.__reviewRebase)) : ''}</em></div>` : '';
            el.innerHTML = '<strong>Series key</strong> <span style="color:#666">(hover a line for its description)</span><ul style="margin:4px 0 0 18px">'
                + items.map(k => `<li data-key="${k}">${reviewEsc(reviewKeyText(k))}</li>`).join('') + (netKey ? `<li data-key="net">${reviewEsc(netKey)}</li>` : '') + (extra ? `<li>${reviewEsc(extra)}</li>` : '') + '</ul>' + basis;
        }
        // ---- C: accuracy cards (EV and Heat Pump at Network / LA / LAEP; Solar PV and EV chargers keep their cards)
        const REVIEW_RAG_COL = { green: '#2e7d32', amber: '#ef6c00', red: '#c62828' };
        const REVIEW_EFF_COL = { closer: '#2e7d32', further: '#c62828', equal: '#9e9e9e', unavailable: '#9e9e9e' };
        function reviewPct(v) { return v == null ? '—' : `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(1)}%`; }
        function reviewSigned(v) { return v == null ? '—' : `${Math.round(v) > 0 ? '+' : Math.round(v) < 0 ? '−' : ''}${Math.abs(Math.round(v)).toLocaleString()}`; }
        function reviewDateLabel(p) { const y = +p.slice(0, 4), m = +p.slice(5, 7); return `${new Date(y, m, 0).getDate()} ${new Date(y, m - 1, 1).toLocaleString('en-GB', { month: 'short' })} ${y}`; }
        function reviewRagBadge(r) { return r ? `<span class="review-rag" data-rag="${r}" style="display:inline-block;padding:0 6px;margin-left:6px;border-radius:3px;color:#fff;font-size:11px;vertical-align:middle;background:${REVIEW_RAG_COL[r]}">${r.toUpperCase()}</span>` : ''; }
        function reviewDot(v) { return `<span style="display:inline-block;width:10px;height:10px;border-radius:50%;background:${REVIEW_EFF_COL[v] || '#9e9e9e'};margin-right:4px;vertical-align:middle"></span>`; }
        function reviewClosest(a) { const S = REVIEW_ACC.constants.short; return !a || !a.closest ? '—' : (a.closest_tied && a.closest_tied.length > 1 ? a.closest_tied.map(s => S[s]).join(' = ') : S[a.closest]); }
        function reviewEffect(kind, v) {
            const txt = kind === 'laep' ? { closer: 'HT closer than HTB', further: 'HT further than HTB', equal: 'HT and HTB equally close', unavailable: 'n/a (a series is missing)' }[v]
                                        : { closer: 'DFES closer than HT', further: 'DFES further than HT', equal: 'DFES and HT equally close', unavailable: 'n/a (a series is missing)' }[v];
            const q = kind === 'laep' ? 'LAEP effect: is the forecast with LAEP inputs (HT) closer to actual than without (HTB)?'
                                      : 'tRESP effect: is DFES 2026 (with tRESP inputs) closer to actual than HT (without)?';
            return `<span class="review-effect" data-effect="${kind}" data-value="${v}" title="${q}">${reviewDot(v)}${kind === 'laep' ? 'LAEP effect' : 'tRESP effect'}: ${txt}</span>`;
        }
        function reviewEffectCounts(c, n) {   // v1.8 (P3): "closer 5 · equal 2 · further 6 (of 13)"; "n/a" only when some are unavailable
            return `closer ${c.closer} · equal ${c.equal} · further ${c.further}${c.unavailable ? ` · n/a ${c.unavailable}` : ''} (of ${n})`;
        }
        function reviewAccEntry() {
            const [lvl, g] = reviewGeoKey(), tech = currentTech === 'EV Vehicles' ? 'ev' : 'hp', ty = tech === 'ev' ? currentEvSubtype : currentHpSubtype;
            const e = lvl && g && REVIEW_ACC[tech][lvl] && REVIEW_ACC[tech][lvl][g] ? (REVIEW_ACC[tech][lvl][g][ty] || null) : null;
            return { tech, lvl, g, ty, e };
        }
        // v1.10 (approved 2026-12-17): explanations of the accuracy cards are in the notes below the charts (#reviewAccNote)
        function reviewAccNoteSet(parts) {
            const el = document.getElementById('reviewAccNote'), b = document.getElementById('reviewAccNoteBlock'); if (!el) return;
            const ps = (parts || []).filter(Boolean);
            el.innerHTML = ps.map(p => `<p>${reviewEsc(p)}</p>`).join('');
            if (b) b.style.display = ps.length ? '' : 'none';
        }
        const REVIEW_MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
        function reviewMonLabel(p) { return `${REVIEW_MON[+p.slice(5, 7) - 1]} ${p.slice(0, 4)}`; }
        function reviewLongDateOf(p) { const y = +p.slice(0, 4), m = +p.slice(5, 7); return `${new Date(y, m, 0).getDate()} ${reviewMonthName(p)}`; }
        function reviewEstimateEntry() {   // the embedded SMMT-based estimate of the selected geography and fuel (review_accuracy.ev_estimates)
            const [lvl, g] = reviewGeoKey(), E = REVIEW_ACC.ev_estimate || {};
            return lvl && g && E[lvl] && E[lvl][g] ? (E[lvl][g][currentEvSubtype] || null) : null;
        }
        function reviewEstimateCard(kpis) {   // v1.10: "Estimate · <month>" next to the actual card; hidden without an estimate or with the Estimate tick-box off
            const x = reviewEstimateEntry();
            if (!x || !showSmmt || (__REVIEW_META.ev_exclusion || {}).nowcast !== 'adjusted') return;
            kpis.push({ label: `Estimate · ${reviewMonLabel(x.period)}`,
                        value: `<span class="review-acc" data-series="estimate" data-value="${x.value}" data-period="${x.period}">${Math.round(x.value).toLocaleString()}</span> <span class="review-acc-est">provisional</span>`,
                        unit: `Estimate from DfT ${reviewMonthName(x.dft_period)} figures plus new-vehicle registrations (SMMT); provisional` });
        }
        function reviewAccuracyKpis(kpis) {
            reviewAccNoteSet([]);
            if (!['EV Vehicles', 'Heat Pump'].includes(currentTech) || currentGeographyLevel === 'LSOA') return false;
            const { tech, e } = reviewAccEntry(), C = REVIEW_ACC.constants, T = tech === 'ev' ? (C.ev_t || C.t_main) : (C.hp_t || C.t_main), S = C.short, N = v => v == null ? '—' : Math.round(v).toLocaleString();
            kpis.length = 0;
            const rag = `% = (actual − forecast) ÷ forecast; colours: green ≤${C.rag.green}%, amber ≤${C.rag.amber}%, red >${C.rag.amber}% (${C.rag.label}). "Closest" is the forecast with the smallest % difference; forecasts within ${C.equal_tol_pp} percentage points are tied.`;
            const when = tech === 'ev'
                ? `Electric vehicles are compared at ${reviewLongDateOf(T)}, the latest DfT quarter` + (T.slice(5, 7) !== '03' && C.ev_interp_anchors
                    ? `; forecasts for that date are interpolated in a straight line between their 31 March ${C.ev_interp_anchors[0].slice(0, 4)} and 31 March ${C.ev_interp_anchors[1].slice(0, 4)} figures (by days elapsed), the same rule as the forecast lines on the charts.` : '.')
                : `Heat pumps are compared at ${reviewLongDateOf(T)}, the latest month of the installations data: the actual is the DFES 31 March 2025 figure plus provisional installations since April 2025`
                  + (T.slice(5, 7) !== '03' && C.hp_interp_anchors ? `; forecasts for that date are interpolated in a straight line between their 31 March ${C.hp_interp_anchors[0].slice(0, 4)} and 31 March ${C.hp_interp_anchors[1].slice(0, 4)} figures (by days elapsed), the same rule as for electric vehicles.` : '.');
            const later = () => { if (tech !== 'hp') return;   // financial years after FY 2025/26 keep their "to date" card (v1.6)
                const end = reviewCutoff('Heat Pump'), rows = reviewHpChartRows(filteredData.slice().sort((a, b) => a.period.localeCompare(b.period))), split = currentHpSubtype !== 'Total';
                reviewLaterFys(end).forEach(y => kpis.push({ label: `${reviewFyName(y)} to Date`, value: split ? '—' : reviewFySum(rows, 'actual_install_count', y, end).toLocaleString(),
                                                             unit: split ? 'select HP Type: Total' : `domestic heat pump installations, ${reviewFyLabel(y, end)}` })); };
            if (!e || e.status === 'no_dfes_baseline') {   // v1.8.1 (F1): missing or zero DFES 31 March 2025 value
                const why = e && e.baseline === 'zero' ? 'the DFES 31 March 2025 value for this area is zero' : 'no DFES 2026 series for this area';
                if (tech === 'ev' && e && e.latest) {   // v1.10: the latest DfT value and the estimate are shown without a comparison
                    kpis.push({ label: `Actual · ${reviewDateLabel(e.latest.period)} (DfT)`, value: `<span class="review-acc" data-series="actual" data-value="${e.latest.actual}">${N(e.latest.actual)}</span>`,
                                unit: 'vehicles licensed (DfT), excluding buses and lorries' });
                    reviewEstimateCard(kpis);
                }
                kpis.push({ label: 'Forecast accuracy', value: '—', unit: `<span class="review-acc-status" data-status="${e ? e.status : 'missing'}" data-baseline="${e ? e.baseline || '' : ''}">no DFES baseline — ${why}, so no comparison is made</span>` });
                reviewAccNoteSet(tech === 'ev' ? [REVIEW_TXT.ev_no_dfes_note] : []);
                if (tech === 'hp' && currentHpSubtype === 'Total') {   // no comparison, but the FY 2025/26 installations KPI (v1.6, D4 PROVISIONAL label) is kept
                    const end = reviewCutoff('Heat Pump'), rows = reviewHpChartRows(filteredData.slice().sort((a, b) => a.period.localeCompare(b.period)));
                    kpis.push({ label: 'Domestic Heat Pump Installations', value: reviewFySum(rows, 'actual_install_count', REVIEW_BASE_FY, end).toLocaleString(),
                                unit: `${reviewFyLabel(REVIEW_BASE_FY, end)} (MCS + DNO notifications) · PROVISIONAL` });
                }
                later(); return true;
            }
            if (e.status === 'not_split') {
                kpis.push({ label: 'Forecast accuracy', value: '—', unit: '<span class="review-acc-status" data-status="not_split">installations are not split by heat pump type: select HP Type: Total for the accuracy comparison</span>' });
                later(); return true;
            }
            const a = e.at[T] || e.at[C.t_main];
            const dl = reviewDateLabel(T), interp = !!(a && a.interpolated_forecasts);
            // user decision 2026-12-17 (A): at LAEP level the comparison may use only the areas with forecast data; the headline actual stays all areas
            const H = e.headline || e, ha = ((H.at || {})[T] || (H.at || {})[C.t_main] || a), cmpN = e.comparable;
            const cmpTxt = cmpN ? `Accuracy compares only the areas that have forecast data (here: ${cmpN.lsoas.toLocaleString()} of ${cmpN.of.toLocaleString()} areas).` : '';
            const cmpSub = cmpN ? `<span class="review-acc-sub review-acc-cmp" data-lsoas="${cmpN.lsoas}" data-of="${cmpN.of}" data-actual="${a.actual}">accuracy compares the ${cmpN.lsoas.toLocaleString()} of ${cmpN.of.toLocaleString()} areas with forecast data: actual there ${N(a.actual)}</span>` : '';
            if (tech === 'ev') {
                kpis.push({ label: `Actual · ${dl} (DfT)`, value: `<span class="review-acc" data-series="actual" data-value="${ha.actual}">${N(ha.actual)}</span>`,
                    unit: `vehicles licensed (DfT), excluding buses and lorries<span class="review-acc-sub">change since the DFES 31 Mar 2025 figure of ${N(H.dfes0)}: ${reviewSigned(ha.actual - H.dfes0)}</span>${cmpSub}` });
                reviewEstimateCard(kpis);
            } else kpis.push({ label: `Actual · ${dl}`, value: `<span class="review-acc" data-series="actual" data-value="${ha.actual}">${N(ha.actual)}</span>`,
                unit: `DFES 31 Mar 2025 figure ${N(H.dfes0)} + domestic heat pump installations April 2025 to ${reviewMonthName(T)} ${N(ha.installs)} (MCS + DNO notifications) · provisional`
                      + `<span class="review-acc-sub">FY 2025/26 domestic heat pump installations ${N(H.fy_installs)} · PROVISIONAL</span>${cmpSub}` });
            REVIEW_SER.forEach(s => {
                const m = a.series[s];
                if (!m) { kpis.push({ label: `${S[s]} vs actual · ${dl}`, value: '—', unit: `no % difference: forecast missing or zero (forecast ${N(a.forecasts[s])})` }); return; }
                let unit = `forecast ${N(m.forecast)}${s === 'dfes' ? ' (as published)' : ' (from the DFES start)'}${interp ? ` · forecast interpolated to ${dl}` : ''} · actual − forecast ${reviewSigned(m.variance)} · ${m.side}`;
                if (s !== 'dfes') unit += `<span class="review-acc-sub">as published: ${N(a[s + '_raw'])}</span>`;
                if (tech === 'hp') unit += `<span class="review-acc-sub">actual growth ÷ forecast growth: ${m.add_ratio == null ? '—' : m.add_ratio.toFixed(2)} (${N(a.actual_additions)} vs ${N(m.forecast_additions)})</span>`;
                kpis.push({ label: `${S[s]} vs actual · ${dl}`, value: `<span class="review-acc" data-series="${s}" data-pct="${m.pct}" data-variance="${m.variance}" data-forecast="${m.forecast}">${reviewPct(m.pct)}</span>${reviewRagBadge(m.rag)}`, unit });
            });
            kpis.push({ label: `Closest forecast · ${dl}`, value: `<span class="review-acc" data-series="closest" data-value="${a.closest || ''}">${reviewClosest(a)}</span>`,
                unit: `smallest % difference${a.closest_tied && a.closest_tied.length > 1 ? ` (tied within ${C.equal_tol_pp} percentage points)` : ''}<span class="review-acc-sub">${reviewEffect('laep', a.laep_effect)}</span><span class="review-acc-sub">${reviewEffect('tresp', a.tresp_effect)}</span>` });
            reviewAccNoteSet([when, cmpTxt,
                tech === 'ev' ? `The change since the DFES 31 March 2025 figure includes the difference between DFES and the DfT count at 31 March 2025 (${reviewEvC1Text({ c1d: H.c1_minus_dfes0 })}; DfT count then: ${N(H.actual0_raw)}).` : '',
                tech === 'ev' ? reviewEvNote(Object.assign({ applied: true, noBaseline: false }, { c1d: H.c1_minus_dfes0 })) : '',
                rag]);
            later();
            return true;
        }
        // ---- D: LAEP accuracy overview (tab)
        let reviewTab = 'dashboard', reviewOvTech = 'ev';
        function reviewShowTab(tab) {
            reviewTab = tab;
            document.querySelectorAll('.review-tab').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
            ['.controls-section', '#kpis', '#reviewKey', '.charts-section', '#reviewNotes'].forEach(s => { const el = document.querySelector(s); if (el) el.style.display = tab === 'dashboard' ? '' : 'none'; });
            document.getElementById('reviewOverview').style.display = tab === 'overview' ? 'block' : 'none';
            if (tab === 'overview') reviewRenderOverview();
            else window.dispatchEvent(new Event('resize'));
        }
        function reviewRenderOverview() {
            const box = document.getElementById('reviewOverview'); if (!box) return;
            const tech = reviewOvTech, O = REVIEW_ACC.overview[tech], C = REVIEW_ACC.constants, A = REVIEW_ACC[tech], S = C.short;
            const N = v => v == null ? '—' : Math.round(v).toLocaleString();
            const pctTd = m => m ? `<td data-pct="${m.pct}" style="color:${REVIEW_RAG_COL[m.rag]};font-weight:600">${reviewPct(m.pct)}</td>` : '<td>—</td>';
            const serTds = ser => REVIEW_SER.map(s => { const m = ser ? ser[s] : null; return m ? `<td>${N(m.forecast)}</td><td>${reviewSigned(m.variance)}</td>${pctTd(m)}` : '<td>—</td><td>—</td><td>—</td>'; }).join('');
            const effTd = v => `<td data-effect="${v}" style="text-align:left">${reviewDot(v)}${v}</td>`;
            const serHead = REVIEW_SER.map(s => `<th>${S[s]}</th><th>actual − ${S[s]}</th><th>% (${S[s]})</th>`).join('');
            const what = tech === 'ev' ? 'electric vehicles (BEV + PHEV)' : 'domestic heat pumps incl. hybrids';
            const dates = tech === 'ev' ? C.ev_dates : C.hp_dates;
            // v1.8.1 (F3): EV rows carry their own C1 − DFES difference at 31 March 2025 (and the caveat for that value in the row's tooltip)
            const c1dTd = (v, cav) => tech === 'ev' ? `<td data-c1d="${v == null ? '' : v}"${cav ? ` title="${reviewEsc(cav)}"` : ''}>${v == null ? '—' : reviewSigned(v)}</td>` : '';
            const c1dTh = tech === 'ev' ? '<th title="DfT count minus DFES at 31 March 2025 for the area: it is included in the electric vehicle differences (positive: forecasts look closer to actuals than growth alone would suggest; negative: further)">DfT − DFES at 31 Mar 2025</th>' : '';
            const effTh = (k, t) => `<th title="${k === 'laep' ? 'Is the forecast with LAEP inputs (HT) closer to actual than without (HTB)?' : 'Is DFES 2026 (with tRESP inputs) closer to actual than HT (without)?'}">${t}</th>`;
            let net = `<table data-table="network"><thead><tr><th>Area</th><th>Date</th><th>${tech === 'ev' ? 'Actual (DfT)' : 'Actual'}</th>${c1dTh}${serHead}<th>Closest</th>${effTh('laep', 'LAEP effect (HT vs HTB)')}${effTh('tresp', 'tRESP effect (DFES vs HT)')}</tr></thead><tbody>`;
            ['UKPN Total', 'EPN', 'LPN', 'SPN'].forEach(g => dates.forEach(T => { const e = A.dno[g].Total, a = e && e.at ? e.at[T] : null; if (!a) return;
                net += `<tr data-area="${g}" data-date="${T}"><td>${g}</td><td>${reviewDateLabel(T)}${a.interpolated_forecasts ? ' *' : ''}</td><td>${N(a.actual)}</td>${c1dTd(e.c1_minus_dfes0, null)}${serTds(a.series)}<td>${reviewClosest(a)}</td>${effTd(a.laep_effect)}${effTd(a.tresp_effect)}</tr>`; }));
            net += '</tbody></table>';
            const grp = { all: 'All LAEPs counted', informed: 'Informed DFES = Yes', control: 'Control group (Informed DFES = No)' };
            // v1.8 (P3): closer / equal / further counts for both effects (rebased HT / HTB and area-split)
            const cnt = (d, k) => k === 'laep' ? { closer: d.ht_closer, equal: d.equal, further: d.ht_further, unavailable: d.unavailable }
                                               : { closer: d.dfes_closer, equal: d.dfes_equal, further: d.dfes_further, unavailable: d.dfes_unavailable || 0 };
            const cntAttr = (d, k, b) => { const c = cnt(d, k); return ['closer', 'equal', 'further', 'unavailable'].map(x => `data-${k}-${b}-${x}="${c[x]}"`).join(' '); };
            let sum = `<table data-table="summary"><thead><tr><th>Group</th><th>LAEPs</th>${effTh('laep', 'LAEP effect: HT vs HTB (from the DFES start)')}${effTh('laep', 'LAEP effect: HT vs HTB (area-split)')}${effTh('tresp', 'tRESP effect: DFES vs HT (from the DFES start)')}${effTh('tresp', 'tRESP effect: DFES vs HT (area-split)')}</tr></thead><tbody>`;
            Object.keys(grp).forEach(k => { const d = O.summary[k];
                sum += `<tr data-group="${k}" data-ht-closer-raw="${d.raw.ht_closer}" data-ht-closer-split="${d.split.ht_closer}" ${cntAttr(d.raw, 'laep', 'raw')} ${cntAttr(d.split, 'laep', 'split')} ${cntAttr(d.raw, 'tresp', 'raw')} ${cntAttr(d.split, 'tresp', 'split')}>`
                     + `<td>${grp[k]}</td><td>${d.n}</td><td>${reviewEffectCounts(cnt(d.raw, 'laep'), d.n)}</td><td>${reviewEffectCounts(cnt(d.split, 'laep'), d.n)}</td><td>${reviewEffectCounts(cnt(d.raw, 'tresp'), d.n)}</td><td>${reviewEffectCounts(cnt(d.split, 'tresp'), d.n)}</td></tr>`; });
            sum += '</tbody></table><p style="font-size:12px;color:#666;margin:2px 0 8px">closer = the first series (HT; DFES) has the smaller % difference by more than ' + C.equal_tol_pp + ' percentage points; equal = within ' + C.equal_tol_pp + ' percentage points; further = larger.</p>';
            let tae = `<table data-table="tae"><thead><tr><th>Total absolute error over the counted LAEPs</th>${REVIEW_SER.map(s => `<th>${S[s]}</th>`).join('')}</tr></thead><tbody>`;
            [['raw', 'HT / HTB from the DFES start'], ['split', 'Area-split test']].forEach(([b, lab]) => { tae += `<tr data-basis="${b}"><td>${lab}</td>${REVIEW_SER.map(s => `<td>${N(O.total_abs_error[b][s])}</td>`).join('')}</tr>`; });
            tae += '</tbody></table>';
            let rows = `<table data-table="laep"><thead><tr><th>LAEP</th><th>Informed DFES</th><th>LAs</th><th>${tech === 'ev' ? 'Actual (DfT)' : 'Actual'}</th>${c1dTh}${serHead}<th>Closest</th>${effTh('laep', 'LAEP effect')}${effTh('tresp', 'tRESP effect')}`
                     + `${REVIEW_SER.map(s => `<th>Area-split % (${S[s]})</th>`).join('')}<th>Closest (area-split)</th>${effTh('laep', 'LAEP effect (area-split)')}${effTh('tresp', 'tRESP effect (area-split)')}</tr></thead><tbody>`;
            const T_ = REVIEW_TXT;
            O.rows.forEach(r => { const sp = r.split || {};
                rows += `<tr data-laep="${reviewEsc(r.laep)}" data-excluded="${r.excluded}" data-control="${r.control}"${r.ev_caveat ? ` data-ev-caveat="${reviewEsc(r.ev_caveat)}"` : ''}${r.excluded ? ` class="review-excluded" title="${reviewEsc(T_.excluded[r.laep] || r.reason)}"` : ''}>`
                      + `<td>${reviewEsc(r.laep)}${r.excluded ? ' (excluded †)' : ''}${r.comparable ? ` <span class="review-cmp" data-lsoas="${r.comparable.lsoas}" data-of="${r.comparable.of}" style="color:#666">(${r.comparable.lsoas.toLocaleString()} of ${r.comparable.of.toLocaleString()} areas)</span>` : ''}</td><td>${r.informed}${r.control ? ' (control)' : ''}</td><td>${r.las}</td><td>${N(r.actual)}</td>${c1dTd(r.c1_minus_dfes0, r.ev_caveat ? T_.laep_ev_caveat[r.laep] : null)}${serTds(r.series)}`
                      + `<td>${reviewClosest(r)}</td>${effTd(r.laep_effect)}${effTd(r.tresp_effect)}`
                      + REVIEW_SER.map(s => pctTd(sp.series ? sp.series[s] : null)).join('') + `<td>${reviewClosest(sp)}</td>${effTd(sp.laep_effect || 'unavailable')}${effTd(sp.tresp_effect || 'unavailable')}</tr>`; });
            rows += '</tbody></table>';
            const k = O.scaling, ukA = A.dno['UKPN Total'].Total.at[O.date || C.t_main];
            // v1.10 (approved 2026-12-17): one LSOA list per LAEP (review_laep_geo); where HT / HTB allocate nothing to some of its LSOAs, say so
            const LGx = REVIEW_ACC.laep_geo || {}, pctTxt = v => v == null ? '—' : v === 0 ? '0%' : v < 0.01 ? 'under 1%' : `${Math.round(v * 100)}%`;
            const cmpRows = O.rows.filter(r => r.comparable).sort((a, b) => (a.laep === 'Hounslow LAEP' ? -1 : b.laep === 'Hounslow LAEP' ? 1 : a.laep.localeCompare(b.laep)));
            const unc = Object.entries(LGx.uncovered || {}).map(([n, u]) => tech === 'ev' ? (u.lsoas ? `${n} ${u.lsoas} of ${u.of.toLocaleString()} (${pctTxt(u.ev_share)} of its electric vehicles)` : '')
                                                                                    : (u.hp_lsoas ? `${n} ${u.hp_lsoas} of ${u.of.toLocaleString()} (${pctTxt(u.hp_share)} of its heat pump installations since April 2025)` : '')).filter(Boolean);
            const allAboveUk = ukA && REVIEW_SER.every(s => ukA.series[s] && ukA.series[s].forecast > ukA.actual);
            const cav = [
                tech === 'ev' ? `Date: electric vehicles are compared at ${reviewDateLabel(O.date)}, the latest DfT quarter${O.date.slice(5, 7) !== '03' ? '; forecasts for that date are interpolated in a straight line between their 31 March figures (by days elapsed), as on the charts (* in the network table)' : ''}. The network table also shows 31 March 2026.`
                              : `Date: heat pumps are compared at ${reviewDateLabel(O.date)}, the latest month of the installations data${O.date.slice(5, 7) !== '03' ? '; forecasts for that date are interpolated in a straight line between their 31 March figures (by days elapsed) (* in the network table)' : ''}. The network table also shows 31 March 2026.`,
                `Short overlap: actuals and forecasts overlap from 31 March 2025 (the common DFES start) to ${reviewDateLabel(O.date)}.`,
                'Same areas: for every LAEP, actuals and forecasts are added up over the same small areas (LSOAs): those in UK Power Networks\' area whose local authority is in the LAEP.'
                    + (cmpRows.length ? ` Accuracy compares only the areas that have forecast data (e.g. ${cmpRows[0].laep.replace(/ LAEP$/, '')}: ${cmpRows[0].comparable.lsoas.toLocaleString()} of ${cmpRows[0].comparable.of.toLocaleString()} areas); `
                        + `the LAEPs concerned show the count next to their name (${cmpRows.map(r => `${r.laep} ${r.comparable.lsoas.toLocaleString()} of ${r.comparable.of.toLocaleString()}`).join('; ')}). Charts and headline actuals still use every area.`
                        : unc.length ? ` HT and HTB allocate nothing to some of these small areas, so they forecast no growth there: ${unc.join('; ')}.` : ''),
                `Forecasts above actuals: at UKPN level ${allAboveUk ? 'every forecast is above' : 'not every forecast is above'} the actual; in ${O.all_forecasts_above} of ${O.summary.all.n} counted LAEPs every forecast is above the actual. When forecasts overshoot, "closest" favours the lowest forecast.`,
                'DFES 2026 was published in March 2026, so at 31 March 2026 it is close to an estimate of the actual; HT and HTB date from November 2025.',
                'Heat pump actuals are provisional (MCS certificates plus additional DNO connection notifications); the heat pump actual is the DFES 31 March 2025 figure plus installations since April 2025 (to the latest month), so the comparison is in effect installations against forecast growth.',
                'Electric vehicle actuals (DfT vehicle licensing statistics) exclude buses and lorries; the DFES figures include motorcycles, taxis and private hire vehicles.',
                ...(tech === 'ev' ? [T_.ev_variance_caveat + ' Each LAEP\'s own value is in its row (column "DfT − DFES at 31 Mar 2025"; hover it for details).',
                                     T_.ev_note.replace('({c1_minus_dfes} here)', `(${reviewEvC1Text({ c1d: C.ukpn_ev_c1_minus_dfes0 })} at UKPN Total; each area's own value is shown in its row and its electric vehicle dashboard view)`)] : []),
                'Solar PV and EV chargers are not assessed: Solar PV has the DFES ≤4 kW capacity band for reference only (no HT / HTB; no accuracy percentage) and there is no charger forecast.',
                `Area-split test: each forecast's growth since 31 March 2025 is scaled so that, summed over the UKPN local authorities with data (${k.dfes.las}), it equals the actual growth (scaling factor: ${REVIEW_SER.map(s => `${S[s]} ${k[s].k == null ? '—' : k[s].k.toFixed(3)}`).join(', ')}); the scaled forecast is compared with the actual. This removes the overall level difference and tests only the split between areas.`,
                `Colours on the % difference: green ≤${C.rag.green}%, amber ≤${C.rag.amber}%, red >${C.rag.amber}% (${C.rag.label}). "Equal" = within ${C.equal_tol_pp} percentage points.`,
                `Coverage: ${REVIEW_ACC.coverage.text}`,
                ...Object.entries(O.excluded).map(([n, why]) => `† ${n}: ${T_.excluded[n] || why}.`),
                'Control group: LAEPs whose plans did not inform DFES ("Informed DFES" = No).'];
            box.innerHTML = `<div class="review-ov" data-tech="${tech}"><div style="display:flex;gap:8px;margin-bottom:8px">`
                + ['ev', 'hp'].map(t => `<button type="button" class="review-tab review-ov-tech${t === tech ? ' active' : ''}" data-tech="${t}">${t === 'ev' ? 'Electric vehicles' : 'Heat pumps'}</button>`).join('') + '</div>'
                + `<h3 style="margin:6px 0">LAEP accuracy overview — ${what}, ${reviewDateLabel(O.date || C.t_main)} (HT and HTB drawn from each area's DFES 31 March 2025 figure)</h3>`
                + `<div class="review-box"><strong>Caveats</strong><ul style="margin:4px 0 0 18px">${cav.map(c => `<li>${reviewEsc(c)}</li>`).join('')}</ul></div>`
                + `<h4>Network</h4><div style="overflow-x:auto">${net}</div><h4>Summary: LAEP effect (HT vs HTB) and tRESP effect (DFES vs HT)</h4><div style="overflow-x:auto">${sum}${tae}</div>`
                + `<h4>Every LAEP</h4><div style="overflow-x:auto">${rows}</div>`
                + `<p style="font-size:12px;color:#666">% = (actual − forecast) ÷ forecast; negative = forecast above actual. LAEP effect: is the forecast with LAEP inputs (HT) closer to actual than without (HTB)? tRESP effect: is DFES 2026 (with tRESP inputs) closer to actual than HT (without)? Colours on the % use ${C.rag.label}.</p></div>`;
            box.querySelectorAll('.review-ov-tech').forEach(b => b.addEventListener('click', () => { reviewOvTech = b.dataset.tech; reviewRenderOverview(); }));
            window.__reviewOverviewShown = tech;
        }
        // ---- A2: rendered layout check (legend vs plot area, axis tick labels and titles), used by the self-test and the browser runner
        function reviewLayoutCheck() {
            const box = el => { if (!el) return null; const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 ? { l: r.left, t: r.top, r: r.right, b: r.bottom } : null; };
            const union = els => els.map(box).filter(Boolean).reduce((u, r) => u ? { l: Math.min(u.l, r.l), t: Math.min(u.t, r.t), r: Math.max(u.r, r.r), b: Math.max(u.b, r.b) } : r, null);
            const hit = (a, b) => !!(a && b && a.l < b.r - 0.5 && b.l < a.r - 0.5 && a.t < b.b - 0.5 && b.t < a.b - 0.5);
            const inside = (a, b) => !a || !b || (a.l >= b.l - 1 && a.r <= b.r + 1 && a.t >= b.t - 1 && a.b <= b.b + 1);
            return REVIEW_CHARTS.map(id => {
                const gd = document.getElementById(id);
                if (!gd || !gd.data || !gd.data.length || !gd.offsetParent) return null;
                const leg = box(gd.querySelector('.legend .bg')) || union(Array.from(gd.querySelectorAll('.legend .traces')));
                const plot = box(gd.querySelector('.draglayer .nsewdrag')), xt = union(Array.from(gd.querySelectorAll('.xtick text'))), yt = union(Array.from(gd.querySelectorAll('.ytick text')));
                const xti = box(gd.querySelector('.g-xtitle text') || gd.querySelector('.xtitle')), yti = box(gd.querySelector('.g-ytitle text') || gd.querySelector('.ytitle'));
                const svg = box(gd.querySelector('.main-svg'));
                const bad = [];
                if (hit(leg, plot)) bad.push('legend/plot area'); if (hit(leg, xt)) bad.push('legend/x tick labels'); if (hit(leg, xti)) bad.push('legend/x title');
                if (hit(leg, yti)) bad.push('legend/y title'); if (hit(leg, yt)) bad.push('legend/y tick labels'); if (hit(xti, xt)) bad.push('x title/x tick labels');
                if (hit(yti, yt)) bad.push('y title/y tick labels'); if (!inside(leg, svg)) bad.push('legend outside the chart'); if (!inside(xt, svg)) bad.push('x tick labels outside the chart');
                return { id, ok: !!leg && !!plot && bad.length === 0, overlaps: bad, legend: leg, plot, legendNames: gd.data.map(t => t.name), height: svg ? Math.round(svg.b - svg.t) : null,
                         inPlotTitle: Array.from(gd.querySelectorAll('.gtitle')).some(e => e.textContent.trim() !== '') };
            }).filter(Boolean);
        }
        document.getElementById('reviewBasis').addEventListener('change', e => { reviewBasis = e.target.value; updateDashboard(); });
        document.querySelectorAll('#reviewTabs .review-tab').forEach(b => b.addEventListener('click', () => reviewShowTab(b.dataset.tab)));
        const reviewUpdateChartsV16 = updateCharts;
        updateCharts = function () {
            reviewUpdateChartsV16();
            try { reviewRebaseCaveats(); reviewKeyPanel(); reviewNotesSync(); } catch (e) { window.__reviewErrors.push('review v1.8: ' + e.message); }
        };
        // v1.10 (approved 2026-12-17): the chart notes below the charts carry their chart's title; empty blocks are hidden
        function reviewNotesSync() {
            [['monthlyCaveat', 'monthlyChartTitle'], ['stockCaveat', 'stockChartTitle']].forEach(([id, tid]) => {
                const el = document.getElementById(id), t = document.getElementById(id + 'Title'), src = document.getElementById(tid), b = document.getElementById(id + 'Block');
                if (t && src) t.textContent = src.textContent;
                if (b && el) b.style.display = el.textContent.trim() ? '' : 'none';
            });
            const lt = document.getElementById('reviewLtNote'), lb = document.getElementById('reviewLtNoteBlock');
            if (lt && lb) lb.style.display = lt.textContent.trim() ? '' : 'none';
            const pb = document.getElementById('reviewLaepNoteBlock'); if (pb) pb.style.display = currentGeographyLevel === 'LAEP' ? '' : 'none';
        }
"""
REVIEW_JS += ACCURACY_JS

SELFTEST_JS = r"""
        // ---------------- visible-text denylist (approved presentation change, user 2026-12-14): everything a viewer can read in the current
        // view - page text, tooltips (title attributes), selector options, chart legends, hovers (with their per-point text), annotations and
        // axis titles - must contain none of these terms. Script source and embedded data are not viewer text.
        const REVIEW_DENY = __DENY__;
        function reviewVisibleText() {
            const parts = [], strip = s => String(s == null ? '' : s).replace(/<[^>]+>/g, ' ');
            const pre = document.getElementById('reviewSelfTestResult'), was = pre ? pre.style.display : null;
            if (pre) pre.style.display = 'none';
            parts.push(document.body.innerText);
            if (pre) pre.style.display = was;
            document.querySelectorAll('[title]').forEach(e => parts.push(e.getAttribute('title')));
            document.querySelectorAll('select option').forEach(o => parts.push(o.textContent));
            document.querySelectorAll('input[placeholder]').forEach(e => parts.push(e.getAttribute('placeholder')));
            document.querySelectorAll('.js-plotly-plot').forEach(gd => {
                (gd.data || []).forEach(t => {
                    parts.push(strip(t.name), strip(t.hovertemplate));
                    (Array.isArray(t.customdata) ? t.customdata : []).forEach(v => [].concat(v).forEach(x => { if (typeof x === 'string') parts.push(x); }));
                    if (t.text != null) [].concat(t.text).forEach(x => parts.push(strip(x)));
                });
                const L = gd.layout || {};
                (L.annotations || []).forEach(a => parts.push(strip(a.text)));
                [L.title, (L.xaxis || {}).title, (L.yaxis || {}).title].forEach(x => parts.push(strip(x && typeof x === 'object' ? x.text : x)));
            });
            return parts.join('\n');
        }
        function reviewDenyScan(text) {
            const s = text == null ? reviewVisibleText() : text, out = [];
            REVIEW_DENY.forEach(([label, rx, ci]) => { const re = new RegExp(rx, ci ? 'gi' : 'g'); let m;
                while ((m = re.exec(s)) !== null) { out.push({ term: label, context: s.slice(Math.max(0, m.index - 40), m.index + m[0].length + 40).replace(/\s+/g, ' ') }); if (out.length > 40) return; } });
            return out;
        }
        // ---------------- public charging (ZapMap first listed) at Network level: the expected blank months follow the embedded snapshot
        // (approved 2026-12-16): months after the snapshot's latest listing month (__REVIEW_META.zapmap_snapshot = manifest latest_added,
        // the same month the build blanks after) are blank, not zero; months up to it equal the embedded candidate values (__REVIEW_X.evc);
        // when no month shown is after it, no blanking is expected
        function reviewZapBlankCheck(cases, X, META) {
            const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
            const per = s => { s = String(s == null ? '' : s).trim(); let m = /^(\d{4})-(\d{2})/.exec(s); if (m) return `${m[1]}-${m[2]}`;
                m = /^([A-Za-z]{3})[a-z]* (\d{4})$/.exec(s); const i = m ? MON.indexOf(m[1].charAt(0).toUpperCase() + m[1].slice(1, 3).toLowerCase()) : -1;
                return i < 0 ? null : `${m[2]}-${String(i + 1).padStart(2, '0')}`; };
            const last = String((META || {}).zapmap_snapshot || '').slice(0, 7), cut = ((META || {}).cutoffs || {}).zapmap_listed;
            const bad = [], after = new Set();
            if (!/^\d{4}-\d{2}$/.test(last) || (cut != null && cut !== last)) bad.push(`snapshot month unknown or inconsistent (${last} / ${cut})`);
            const net = (cases || []).filter(c => c.level === 'Network');
            if (!net.length) bad.push('no Network EV Chargers case');
            net.forEach(c => {
                const t = (((c.raw || {}).monthlyChart) || []).find(q => /devices first listed/i.test(q.name || ''));
                const rows = (((X || {}).evc || {}).dno || {})[c.area];
                if (!t || !rows) { bad.push(`${c.label}: no public devices series or embedded values`); return; }
                (t.x || []).forEach((x, i) => { const p = per(x), v = t.y[i];
                    if (!p) { bad.push(`${c.label}: month label ${x}`); return; }
                    if (p > last) { after.add(p); if (v != null) bad.push(`${c.label} ${p}: ${v} after the snapshot (want blank)`); return; }
                    const want = rows[p] ? rows[p].pub_dev : 0;
                    if (v == null || want == null || Math.abs(v - want) > 1e-9 * Math.max(1, Math.abs(want))) bad.push(`${c.label} ${p}: ${v} (want ${want})`); });
            });
            const blank = Array.from(after).sort();
            return { passed: !bad.length, snapshot_month: last, blank_months: blank, cases: net.length, mismatches: bad.slice(0, 10),
                     expected: blank.length ? `blank from ${blank[0]} to ${blank[blank.length - 1]}; to ${last} = candidate values`
                                            : `no month shown is after the snapshot month ${last}: no blanking needed; every month = candidate values` };
        }
        // ---------------- v1.10 (approved 2026-12-17): page order = headline cards -> series key -> charts -> notes; every note, caveat and explanation
        // element sits inside the notes section below the charts; electric vehicles: installed stock chart before the monthly net change chart
        function reviewOrderCheck() {
            const before = (a, b) => !!(a && b && (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING));
            const q = s => document.querySelector(s), notes = q('#reviewNotes'), charts = q('.charts-section');
            const bad = [];
            if (!before(q('#kpis'), q('#reviewKey'))) bad.push('cards before key');
            if (!before(q('#reviewKey'), charts)) bad.push('key before charts');
            if (!before(charts, notes)) bad.push('charts before notes');
            ['reviewNote', 'reviewAccNote', 'monthlyCaveat', 'stockCaveat', 'reviewLtNote', 'reviewSensNote', 'reviewSensTable', 'reviewLaepNote'].forEach(id => {
                const el = document.getElementById(id); if (!el || !notes || !notes.contains(el)) bad.push(`${id} not in the notes`); });
            if (charts && charts.querySelector('.chart-caveat, #reviewNote, #reviewAccNote, .review-acc-sub.review-ev-note')) bad.push('note inside the charts section');
            if (document.querySelector('#kpis .review-ev-note')) bad.push('explanation inside the cards');
            const mc = q('#monthlyChartContainer'), sc = q('#stockChartContainer');
            const stockFirst = before(sc, mc);
            if (currentTech === 'EV Vehicles' ? !stockFirst : stockFirst) bad.push(currentTech === 'EV Vehicles' ? 'EV: stock chart not first' : 'monthly chart not first');
            if (document.getElementById('evCumulativeChart') || document.getElementById('evCumulativeChartContainer')) bad.push('cumulative chart present');
            return { ok: !bad.length, bad, stockFirst };
        }
        // ---------------- self-test (runs only with #selftest; drives the real page and records results)
        async function reviewSelfTest() {
            const res = { started: new Date().toISOString(), cases: [], checks: [] };
            const sleep = ms => new Promise(r => setTimeout(r, ms));
            const until = async (f, ms) => { const t = Date.now(); while (Date.now() - t < ms) { try { if (f()) return true; } catch (e) {} await sleep(100); } return false; };
            const chart = id => { const el = document.getElementById(id); return (el && el.data) ? el.data.map(t => ({ name: t._long || t.name, short: t.name, n: (t.y || []).filter(v => v != null).length, sum: (t.y || []).reduce((a, v) => a + (+v || 0), 0) })) : []; };
            const cards = () => ({ acc: Object.fromEntries(Array.from(document.querySelectorAll('#kpis .review-acc')).map(s => [s.dataset.series, Object.assign({}, s.dataset, { text: s.textContent })])),
                                   effects: Object.fromEntries(Array.from(document.querySelectorAll('#kpis .review-effect')).map(s => [s.dataset.effect, s.dataset.value])),
                                   status: (document.querySelector('#kpis .review-acc-status') || { dataset: {} }).dataset.status || null });
            const snap = (label) => ({ label, tech: currentTech, level: currentGeographyLevel, area: currentArea, la: currentLa, laep: currentLaep,
                kpis: Array.from(document.querySelectorAll('#kpis .kpi-card')).map(c => c.innerText.replace(/\s+/g, ' ').trim()),
                monthlyTitle: (document.getElementById('monthlyChartTitle') || {}).textContent, stockTitle: (document.getElementById('stockChartTitle') || {}).textContent,
                monthly: chart('monthlyChart'), stock: chart('stockChart'), cumulativeChart: !!document.getElementById('evCumulativeChart'),
                caveat: ((document.getElementById('monthlyCaveat') || {}).textContent || ''), stockCaveat: ((document.getElementById('stockCaveat') || {}).textContent || ''),
                errors: window.__reviewErrors.length, subtype: currentTech === 'Heat Pump' ? currentHpSubtype : currentTech === 'EV Vehicles' ? currentEvSubtype : undefined,
                longTerm: window.__reviewLt ? JSON.parse(JSON.stringify(window.__reviewLt)) : null,
                dfesMarch: currentTech === 'Heat Pump' && currentGeographyLevel !== 'LSOA' ? Object.fromEntries(filteredData.filter(d => /-03$/.test(d.period) && d.period <= '2031-03').map(d => [d.period, d.dfes_monthly_benchmark])) : undefined,
                opening: currentTech === 'Heat Pump' && currentGeographyLevel !== 'LSOA' ? ((hpDisplayRows(filteredData).find(d => d.dfes_opening_stock) || {}).dfes_opening_stock || null) : undefined,
                note: ((document.getElementById('reviewNote') || {}).textContent || ''), lsoa: currentLsoa,
                monthlyRaw: (currentTech === 'EV Chargers' || currentTech === 'Heat Pump') ? ((document.getElementById('monthlyChart') || {}).data || []).map(t => ({ name: t._long || t.name, y: t.y })) : undefined,
                monthlyX: currentTech === 'Heat Pump' ? reviewHpChartRows(filteredData).map(d => d.period).sort() : undefined,
                sensOn: reviewShowSens, basis: reviewBasis, cards: cards(), layout: reviewLayoutCheck(),
                estimateBox: (() => { const l = document.getElementById('showSmmtLabel'); return !!l && l.offsetParent !== null && getComputedStyle(l).display !== 'none'; })(),
                accNote: ((document.getElementById('reviewAccNote') || {}).textContent || ''), order: reviewOrderCheck(),
                laepNote: (() => { const b = document.getElementById('reviewLaepNoteBlock'); return b && b.style.display !== 'none' ? document.getElementById('reviewLaepNote').textContent : ''; })(),
                ann: currentTech === 'EV Vehicles' && currentGeographyLevel !== 'LSOA' ? Object.fromEntries(['stockChart', 'monthlyChart'].map(id => [id,
                    ((((document.getElementById(id) || {}).layout) || {}).annotations || []).map(a => a.text)])) : undefined,
                rebase: window.__reviewRebase ? Object.assign({}, window.__reviewRebase) : null,
                key: ((document.getElementById('reviewKey') || {}).textContent || ''), deny: reviewDenyScan(),
                raw: currentGeographyLevel !== 'LSOA' ? Object.fromEntries(['monthlyChart', 'stockChart'].map(id => [id,
                    ((document.getElementById(id) || {}).data || []).map(t => ({ name: t._long || t.name, short: t.name, sens: !!t._sens, type: t.type, x: Array.from(t.x || []).map(String), y: Array.from(t.y || []),
                                                                                 comp: Array.isArray(t._composition) ? t._composition.map(q => ({ mcs_kw: q.mcs_kw, lct_kw: q.lct_kw, mcs_n: q.mcs_n, lct_n: q.lct_n })) : undefined,
                                                                                 cd: Array.isArray(t.customdata) && typeof t.customdata[0] === 'string' ? Array.from(t.customdata) : undefined,
                                                                                 src: Array.isArray(t._src) ? Array.from(t._src) : undefined, color: t.marker && Array.isArray(t.marker.color) ? Array.from(t.marker.color) : undefined,
                                                                                 dash: t.line ? (t.line.dash || 'solid') : undefined, netEst: !!t._netEst, legend: t.showlegend !== false }))])) : undefined });
            const setSens = async v => { const el = document.getElementById('showSens'); if (el.checked !== v) { el.checked = v; el.dispatchEvent(new Event('change')); } await sleep(700); };
            const setTech = async t => { const s = document.getElementById('technology'); s.value = t; s.dispatchEvent(new Event('change')); await sleep(700); };
            const pickLsoa = async code => { const i = document.getElementById('lsoaSearch'); i.value = code; i.dispatchEvent(new Event('input')); await sleep(300);
                const it = document.querySelector(`.lsoa-result-item[data-lsoa="${code}"]`); if (!it) return false; it.click(); await sleep(900); return true; };
            const loaded = l => {   // the page's own flags: comparison data plus the technology's integration files at that level
                if (l === 'LA') return laData && laData.length && (currentTech !== 'Heat Pump' || hpLaIntegrationLoaded) && (currentTech !== 'EV Vehicles' || evLaIntegrationLoaded);
                if (l === 'LAEP') return laepData && laepData.length && (currentTech !== 'Heat Pump' || hpLaepIntegrationLoaded) && (currentTech !== 'EV Vehicles' || evLaepIntegrationLoaded);
                if (l === 'LSOA') return lsoaDataLoaded;
                return true; };
            const setLevel = async l => { document.querySelector(`.geo-btn[data-level="${l}"]`).click(); await sleep(400);
                res.waits = res.waits || {}; const t0 = Date.now(); await until(() => loaded(l), 120000); res.waits[`${currentTech}|${l}`] = Date.now() - t0; await sleep(400); };
            const pick = async (id, v) => { const s = document.getElementById(id); if (!Array.from(s.options).some(o => o.value === v)) return false; s.value = v; s.dispatchEvent(new Event('change')); await sleep(700); return true; };
            await until(() => stageData && stageData.length, 120000);
            res.loaded = { stageRows: stageData.length };
            const LAS = ['E09000033', 'E07000202', 'E06000043', 'E06000061', 'E09000006', 'E07000225'], LAEPS = ['Essex LAEP', 'Norfolk - Suffolk LAEP', 'West London LAEP'];
            const LSOAS = ['E01029988', 'E01000001', 'E01016000'];
            for (const t of ['Heat Pump', 'Solar PV', 'EV Vehicles', 'EV Chargers']) {
                await setTech(t);
                await setLevel('Network');
                for (const a of ['UKPN Total', 'EPN', 'LPN', 'SPN']) { await pick('licenceArea', a); res.cases.push(snap(`${t} | Network | ${a}`)); }
                if (t === 'Heat Pump') {   // HP Type selector: domestic-only and hybrid-only DFES series at every network area
                    for (const st of ['Domestic', 'Hybrid']) { await pick('hpSubtype', st);
                        for (const a of ['UKPN Total', 'EPN', 'LPN', 'SPN']) { await pick('licenceArea', a); res.cases.push(snap(`${t} | Network | ${a} | ${st}`)); } }
                    await pick('hpSubtype', 'Total'); await pick('licenceArea', 'UKPN Total');
                }
                if (t === 'EV Vehicles') {   // SMMT nowcast hidden: the charts end at the latest confirmed actual
                    const sm = document.getElementById('showSmmt'); if (sm.checked) sm.click(); await sleep(700);   // a real click on the visible tick-box
                    res.cases.push(snap(`${t} | Network | UKPN Total | nowcast off`));
                    if (!sm.checked) sm.click(); await sleep(700);
                }
                if (t === 'Heat Pump' || t === 'EV Vehicles') {   // Sensitivity tick-box off (EV: EV Type BEV)
                    if (t === 'EV Vehicles') await pick('evSubtype', 'BEV');
                    await setSens(false);
                    for (const a of ['UKPN Total', 'EPN']) { await pick('licenceArea', a); res.cases.push(snap(`${t} | Network | ${a} | sensitivity off`)); }
                    await setSens(true); await pick('licenceArea', 'UKPN Total');
                    if (t === 'EV Vehicles') await pick('evSubtype', 'Total');
                }
                if (t === 'EV Vehicles') {   // BEV / PHEV selector at every network area
                    for (const st of ['BEV', 'PHEV']) { await pick('evSubtype', st);
                        for (const a of ['UKPN Total', 'EPN', 'LPN', 'SPN']) { await pick('licenceArea', a); res.cases.push(snap(`${t} | Network | ${a} | ${st}`)); } }
                    await pick('evSubtype', 'Total'); await pick('licenceArea', 'UKPN Total');
                }
                await setLevel('LA');
                for (const la of LAS) { if (await pick('laSelector', la)) res.cases.push(snap(`${t} | LA | ${la}`)); else res.cases.push({ label: `${t} | LA | ${la}`, missing: true }); }
                if (t === 'EV Vehicles') {   // ED3 sensitivity, EV Type BEV, at LA level (EV Type Total is the default above)
                    await pick('evSubtype', 'BEV');
                    for (const la of ['E07000202', 'E09000033']) { if (await pick('laSelector', la)) res.cases.push(snap(`${t} | LA | ${la} | BEV`)); else res.cases.push({ label: `${t} | LA | ${la} | BEV`, missing: true }); }
                    await pick('evSubtype', 'Total');
                }
                await setLevel('LAEP');
                for (const lp of LAEPS) { if (await pick('laepSelector', lp)) res.cases.push(snap(`${t} | LAEP | ${lp}`)); else res.cases.push({ label: `${t} | LAEP | ${lp}`, missing: true }); }
                if (t === 'EV Vehicles') {   // ... and at LAEP level
                    await pick('evSubtype', 'BEV');
                    if (await pick('laepSelector', 'Essex LAEP')) res.cases.push(snap(`${t} | LAEP | Essex LAEP | BEV`)); else res.cases.push({ label: `${t} | LAEP | Essex LAEP | BEV`, missing: true });
                    await pick('evSubtype', 'Total');
                }
                await setLevel('LSOA');
                for (const ls of LSOAS) { if (await pickLsoa(ls)) res.cases.push(snap(`${t} | LSOA | ${ls}`)); else res.cases.push({ label: `${t} | LSOA | ${ls}`, missing: true }); }
                await setLevel('Network');
            }
            // v1.7 / v1.8: "HT / HTB as published" toggle (EV and Heat Pump, UKPN Total) — HT / HTB at published levels; the EV actual is published either way; cards unchanged
            for (const t of ['EV Vehicles', 'Heat Pump']) {
                await setTech(t); await setLevel('Network'); await pick('licenceArea', 'UKPN Total');
                const bs = document.getElementById('reviewBasis'); bs.value = 'published'; bs.dispatchEvent(new Event('change')); await sleep(800);
                res.cases.push(snap(`${t} | Network | UKPN Total | as published`));
                bs.value = 'rebased'; bs.dispatchEvent(new Event('change')); await sleep(800);
            }
            // v1.7: LAEP accuracy overview tab, EV and Heat Pump
            res.overview = {};
            document.querySelector('.review-tab[data-tab="overview"]').click(); await sleep(500);
            for (const t of ['ev', 'hp']) {
                const b = document.querySelector(`.review-ov-tech[data-tech="${t}"]`); if (b) { b.click(); await sleep(400); }
                const ov = document.querySelector('#reviewOverview .review-ov');
                const tab = name => Array.from(document.querySelectorAll(`#reviewOverview table[data-table="${name}"] tbody tr`));
                res.overview[t] = { shown: !!ov && ov.dataset.tech === t, visible: !!ov && ov.offsetParent !== null, chartsHidden: document.querySelector('.charts-section').style.display === 'none',
                    laep: tab('laep').map(r => ({ laep: r.dataset.laep, excluded: r.dataset.excluded === 'true', control: r.dataset.control === 'true', greyed: r.classList.contains('review-excluded'),
                                                  c1d: (r.querySelector('td[data-c1d]') || { dataset: {} }).dataset.c1d, evCaveat: r.dataset.evCaveat || null,
                                                  pct: Array.from(r.querySelectorAll('td[data-pct]')).map(td => +td.dataset.pct), effects: Array.from(r.querySelectorAll('td[data-effect]')).map(td => td.dataset.effect), text: r.innerText.replace(/\s+/g, ' ').trim() })),
                    network: tab('network').map(r => ({ area: r.dataset.area, date: r.dataset.date, pct: Array.from(r.querySelectorAll('td[data-pct]')).map(td => +td.dataset.pct), effects: Array.from(r.querySelectorAll('td[data-effect]')).map(td => td.dataset.effect), text: r.innerText.replace(/\s+/g, ' ').trim() })),
                    summary: tab('summary').map(r => ({ group: r.dataset.group, htCloserRaw: +r.dataset.htCloserRaw, htCloserSplit: +r.dataset.htCloserSplit, counts: Object.assign({}, r.dataset), text: r.innerText.replace(/\s+/g, ' ').trim() })),
                    tae: tab('tae').map(r => r.innerText.replace(/\s+/g, ' ').trim()), deny: reviewDenyScan(),
                    caveats: ((document.querySelector('#reviewOverview .review-box') || {}).innerText || '') };
            }
            document.querySelector('.review-tab[data-tab="dashboard"]').click(); await sleep(800);
            res.afterOverview = { chartsVisible: document.querySelector('.charts-section').style.display === '' };
            {   // v1.10 (user-reported 2026-12-17): item 10 - switching level selects a default area and renders at once; item 11 - no duplicate options
                const lv = [], dup = [];
                const optsDup = id => { const s = document.getElementById(id); if (!s) return null; const o = Array.from(s.options).filter(x => x.value);
                    return { n: o.length, dupValues: o.length - new Set(o.map(x => x.value)).size, dupLabels: o.length - new Set(o.map(x => x.textContent)).size }; };
                const pts = () => ['monthlyChart', 'stockChart'].map(id => ((document.getElementById(id) || {}).data || []).reduce((a, tr) => a + (tr.y || []).filter(v => v != null).length, 0)).reduce((a, b) => a + b, 0);
                for (const t of ['Heat Pump', 'EV Vehicles', 'Solar PV', 'EV Chargers']) {
                    await setTech(t);
                    for (const l of ['Network', 'LA', 'LAEP', 'LSOA', 'LA', 'LAEP', 'Network']) {
                        await setLevel(l);
                        const kt = (document.getElementById('kpis') || {}).textContent || '';
                        dup.push({ tech: t, level: l, la: optsDup('laSelector'), laep: optsDup('laepSelector'), lsoa: allLsoas.length - new Set(allLsoas).size });
                        if (l === 'Network') continue;
                        const sel = l === 'LA' ? currentLa : l === 'LAEP' ? currentLaep : currentLsoa;
                        const shown = l === 'LA' ? document.getElementById('laSelector').value : l === 'LAEP' ? document.getElementById('laepSelector').value : document.getElementById('lsoaSearch').value;
                        const evLsoa = t === 'EV Vehicles' && l === 'LSOA', n = pts();
                        lv.push({ tech: t, level: l, selected: sel, shown, noData: /No data available/.test(kt), points: n,
                                  ok: !!sel && shown === sel && !/No data available/.test(kt) && (evLsoa ? /not available for individual LSOAs/.test(kt) : n > 0 && kt.trim().length > 0) });
                    }
                }
                // the area containing the previous selection: Ipswich (LA) -> its LAEP; that LAEP -> its first council (by name)
                await setTech('Heat Pump'); await setLevel('LA'); await pick('laSelector', 'E07000202'); await setLevel('LAEP');
                const lpOf = (__REVIEW_X.acc.laeps ? Object.entries(__REVIEW_X.acc.laeps).find(([, v]) => v.las.includes('E07000202')) : null) || [null];
                const toLaep = currentLaep;
                await setLevel('LA');
                const firstLa = (laCouncils.find(c => ((__REVIEW_X.acc.laeps[toLaep] || {}).las || []).includes(c.code)) || {}).code;
                const toLa = currentLa;
                const inp = document.getElementById('lsoaSearch'); await setLevel('LSOA'); inp.value = 'E010'; inp.dispatchEvent(new Event('input')); await sleep(300);
                const items = Array.from(document.querySelectorAll('.lsoa-result-item')).map(x => x.dataset.lsoa);
                document.getElementById('lsoaSearchResults').classList.remove('active'); inp.value = currentLsoa || '';
                await setLevel('Network');
                const lvBad = lv.filter(x => !x.ok), dupBad = dup.filter(x => !x.la || x.la.dupValues || x.la.dupLabels || !x.laep || x.laep.dupValues || x.laep.dupLabels || x.lsoa);
                res.levelDefaults = { views: lv.length, previous: { laep: toLaep, want_laep: lpOf[0], la: toLa, want_la: firstLa } };
                res.checks.push({ check: 'v1.10 (item 10): switching to Local Authority, LAEP or LSOA selects a default area (shown in the selector) and renders cards and charts at once, every technology, no "No data available" text (electric vehicles at LSOA: the not-available note); the area containing the previous selection is chosen (Ipswich -> its LAEP -> that LAEP\'s first council)',
                                  passed: lv.length === 20 && !lvBad.length && !!toLaep && toLaep === lpOf[0] && !!toLa && toLa === firstLa, mismatches: lvBad.slice(0, 8), previous: res.levelDefaults.previous });
                res.checks.push({ check: 'v1.10 (item 11): the Local Authority and LAEP selectors and the LSOA list/search results have no duplicate values or labels after switching technologies and levels several times; LA options sorted by name',
                                  passed: dup.length >= 28 && !dupBad.length && items.length > 0 && items.length === new Set(items).size
                                          && (() => { const o = Array.from(document.getElementById('laSelector').options).filter(x => x.value).map(x => x.textContent); return o.length > 50 && o.every((x, i) => i === 0 || o[i - 1].localeCompare(x) <= 0); })(),
                                  la_options: (optsDup('laSelector') || {}).n, laep_options: (optsDup('laepSelector') || {}).n, lsoa_results: items.length, mismatches: dupBad.slice(0, 6) });
            }
            // disposable test: add one synthetic actual month for EPN, confirm the Heat Pump charts extend to it, then remove it
            {
                await setTech('Heat Pump'); await setLevel('Network'); await pick('hpSubtype', 'Total'); await pick('licenceArea', 'UKPN Total');
                const c0 = reviewCutoff('Heat Pump'), nxt = (() => { let [y, m] = c0.split('-').map(Number); m += 1; if (m > 12) { m = 1; y += 1; } return `${y}-${String(m).padStart(2, '0')}`; })();
                const tmpl = hpActualDno.find(r => r.DNO === 'EPN' && r.period === c0);
                const fake = Object.assign({}, tmpl, { period: nxt, actual_install_count: 1, actual_cumulative_count: nxt.slice(5) === '04' ? 1 : (+tmpl.actual_cumulative_count || 0) + 1, __reviewSynthetic: true });
                hpActualDno.push(fake); updateDashboard(); await sleep(800);
                const during = snap('Heat Pump | Network | UKPN Total | synthetic month');
                hpActualDno.splice(hpActualDno.indexOf(fake), 1); updateDashboard(); await sleep(800);
                const after = snap('Heat Pump | Network | UKPN Total | synthetic removed');
                const st = during.raw.stockChart.find(t => /^Installed position/.test(t.name)), ms = during.raw.monthlyChart.find(t => t.sens);
                res.extension = { from: c0, to: nxt, during_last: during.monthlyX[during.monthlyX.length - 1], after_last: after.monthlyX[after.monthlyX.length - 1],
                                  sensitivity_month_shown: !!ms && ms.y[ms.y.length - 1] != null,
                                  passed: during.monthlyX[during.monthlyX.length - 1] === nxt && st.x[st.x.length - 1] === nxt && after.monthlyX[after.monthlyX.length - 1] === c0
                                          && reviewCutoff('Heat Pump') === c0 && !hpActualDno.some(r => r.__reviewSynthetic) && (nxt < '2026-04' || (!!ms && ms.y[ms.y.length - 1] != null)) };
            }
            // reconciliation inside the page: sum of LA rows = DNO rows for every month (comparison files)
            for (const tt of ['Heat Pump', 'Solar PV', 'EV Charger']) {
                const by = (rows) => { const o = {}; rows.filter(r => r.tech_type === tt).forEach(r => { o[r.period] = (o[r.period] || 0) + (+r.actual_install_count || 0); }); return o; };
                const d = by(stageData), l = by(laData || []), e = by(laepData || []);
                const months = Object.keys(d).sort();
                res.checks.push({ check: `${tt}: sum of LAs = UKPN total, every month`, passed: months.every(m => Math.abs((l[m] || 0) - d[m]) < 1e-6), months: months.length,
                                  ukpn_total: months.reduce((a, m) => a + d[m], 0), la_total: months.reduce((a, m) => a + (l[m] || 0), 0), laep_total: months.reduce((a, m) => a + (e[m] || 0), 0) });
            }
            {   // header (approved presentation change 2026-12-14): title, update date and the latest-data line derived from the page's own data
                const H = __REVIEW_META.header || {}, CU = __REVIEW_META.cutoffs, mn = p => reviewMonthName(p);
                const hp = reviewCutoff('Heat Pump'), pv = reviewCutoff('Solar PV'), ch = reviewCutoff('EV Chargers');
                const evA = evActualDno.filter(r => r.comparison_point_type === 'Observation' || r.install_count != null).reduce((m, r) => (r.period > m ? r.period : m), '');
                const parts = hp === pv ? [`Heat pumps and solar PV to ${mn(hp)}`] : [`Heat pumps to ${mn(hp)}`, `Solar PV to ${mn(pv)}`];
                parts.push(`EV chargers to ${mn(ch)}`);
                const nc = (__REVIEW_META.ev_exclusion || {}).nowcast === 'adjusted' && CU.ev_nowcast > CU.ev_actual;
                parts.push(`Electric vehicles to ${mn(CU.ev_actual)}` + (nc ? ` (estimates to ${mn(CU.ev_nowcast)})` : ''));
                const own = parts.join(' · '), h1 = document.querySelector('header h1');
                res.header = { title: h1 ? h1.textContent.trim() : null, updated: (document.getElementById('lctUpdated') || {}).textContent, latest: (document.getElementById('lctLatest') || {}).textContent, from_page_data: own, ev_latest_in_data: evA };
                res.checks.push({ check: `Header: "${H.title}", "Updated ${H.updated}" (build date, UK) and "Latest data: …" = the months the page's own data reach; no test banner`,
                                  passed: !!h1 && h1.textContent.trim() === H.title && res.header.updated.trim() === `Updated ${H.updated}` && res.header.latest.trim() === `Latest data: ${H.latest}`
                                          && H.latest === own && evA === CU.ev_actual && !document.getElementById('reviewBanner') && /^\d{1,2} [A-Z][a-z]+ \d{4}$/.test(H.updated || ''), detail: own });
            }
            // rendered-label acceptance: what a reviewer actually sees
            const ok = c => !c.missing;
            const kp = c => (c.kpis || []).join(' | '), names = c => (c.monthly || []).concat(c.stock || []).map(t => t.name || '').join(' | ');
            const by = t => res.cases.filter(c => ok(c) && c.tech === t);
            res.checks.push({ check: 'Heat Pump: no Ahead/Behind or % of DFES shown anywhere', passed: by('Heat Pump').every(c => !/Ahead|Behind|% of DFES/.test(kp(c))) });
            const hpTot = by('Heat Pump').filter(c => c.level !== 'LSOA' && c.subtype === 'Total');
            res.checks.push({ check: 'Heat Pump: actual series labelled domestic heat pump installations; forecast lines state their coverage', passed: hpTot.length > 0 && hpTot.every(c => /Domestic heat pump installations/.test(names(c)) && names(c).split(' | ').filter(n => /^(DFES|Holistic)/.test(n)).every(n => / — (domestic heat pumps|hybrid heat pumps)/.test(n))) });
            const oldWords = /commercial|I&C|mixed coverage|partial|LSOAs? (lack|missing|without)|lack DFES|Not available|Not like-for-like|all heat pumps/i;
            res.checks.push({ check: 'Heat Pump: no commercial / I&C / mixed-coverage / partial / missing-LSOA / Not available wording in KPIs, legends, titles, caveats or note',
                              passed: by('Heat Pump').every(c => !oldWords.test([kp(c), names(c), c.monthlyTitle, c.stockTitle, c.caveat, c.stockCaveat, c.note].join(' | '))) });
            const near = (a, b) => a != null && b != null && Math.abs(a - b) <= 1e-6 * Math.max(1, Math.abs(b));
            const bbOf = st => st === 'Domestic' ? ['Lct_BB005'] : st === 'Hybrid' ? ['Lct_BB006'] : ['Lct_BB005', 'Lct_BB006'];
            const ukpnCases = by('Heat Pump').filter(c => c.level === 'Network' && c.area === 'UKPN Total' && c.sensOn !== false && c.basis !== 'published');
            res.checks.push({ check: 'Heat Pump UKPN Total: DFES 31 March values = DFES 2026 network-level totals (every HP Type); opening = network-level 31 March 2025 stock',
                              passed: ukpnCases.length === 3 && ukpnCases.every(c => Object.keys(c.dfesMarch || {}).length >= 6 && Object.entries(c.dfesMarch).every(([p, v]) => near(v, bbOf(c.subtype).reduce((a, b) => a + __REVIEW_X.hpUkpn[b][p], 0))))
                                      && ukpnCases.filter(c => c.subtype === 'Total').every(c => near(c.opening, __REVIEW_X.hpUkpn.opening)) });
            const dnoAnchor = (dno, st, p) => hpForecastDno.filter(r => r.DNO === dno && r.forecast_source === 'DFES' && r.period === p && bbOf(st).includes(r.building_block_id)).reduce((a, r) => a + (+r.value), 0);
            const dnoCases = by('Heat Pump').filter(c => c.level === 'Network' && c.area !== 'UKPN Total' && c.sensOn !== false);
            res.checks.push({ check: 'Heat Pump EPN / LPN / SPN: DFES 31 March values = source-modelled licence-area anchors (every HP Type)',
                              passed: dnoCases.length === 9 && dnoCases.every(c => Object.keys(c.dfesMarch || {}).length >= 6 && Object.entries(c.dfesMarch).every(([p, v]) => near(v, dnoAnchor(c.area, c.subtype, p)))) });
            const noSeries = by('Heat Pump').filter(c => c.level === 'LA' && ['E06000061', 'E07000225'].includes(c.la));
            res.checks.push({ check: 'Heat Pump areas with no DFES 2026 series (North Northamptonshire, Chichester): no zero DFES line, neutral KPI, actuals shown',
                              passed: noSeries.length === 2 && noSeries.every(c => !(c.monthly || []).concat(c.stock || []).some(t => /^DFES/.test(t.name || '')) && /no DFES 2026 series for this area/.test(kp(c)) && (c.monthly || []).some(t => /Domestic heat pump installations/.test(t.name) && t.n > 0)) });
            const hpFy = hpActualDno.filter(r => r.period >= '2025-04' && r.period <= '2026-03').reduce((a, r) => a + (+r.actual_install_count || 0), 0);
            res.checks.push({ check: `Heat Pump UKPN Total: actual card = DFES 31 March 2025 stock + FY 2025/26 domestic heat pump installations (sum of embedded actuals, ${hpFy.toLocaleString()})`,
                              passed: ukpnCases.filter(c => c.subtype === 'Total').every(c => kp(c).toLowerCase().includes(`fy 2025/26 domestic heat pump installations ${hpFy.toLocaleString()}`)) });
            res.checks.push({ check: 'Heat Pump: FY 2025/26 installations labelled PROVISIONAL (KPI and About these figures note; D4, approved 2026-12-08)',
                              passed: hpTot.length > 0 && hpTot.every(c => /FY 2025\/26.*PROVISIONAL/.test(kp(c)) && /PROVISIONAL: FY 2025\/26 heat pump figures may change as later MCS data confirm which DNO connection notifications duplicate MCS certificates/.test(c.note || '')) });
            {   // v1.6: financial years after FY 2025/26 get a "to date" KPI (sum of the embedded months), only when the data reach them
                const CUTK = __REVIEW_META.cutoffs, later = [];
                const sumRows = (rows, y, end) => rows.filter(r => r.period >= `${y}-04` && r.period <= `${y + 1}-03` && r.period <= end).reduce((a, r) => a + (+r.actual_install_count || 0), 0);
                const fyN = y => `FY ${y}/${String(y + 1).slice(2)} to Date`;
                for (const [tech, end, rows] of [['Heat Pump', CUTK.hp_actual, hpActualDno], ['Solar PV', CUTK.solar_actual, stageData.filter(r => r.tech_type === 'Solar PV')],
                                                 ['EV Chargers', CUTK.chargers_actual, stageData.filter(r => r.tech_type === 'EV Charger')]]) {
                    const c = res.cases.find(x => ok(x) && x.tech === tech && x.level === 'Network' && x.area === 'UKPN Total' && (tech !== 'Heat Pump' || (x.subtype === 'Total' && x.sensOn !== false)));
                    for (let y = 2026; end && y <= reviewFyStart(end); y++) later.push({ tech, y, want: `${fyN(y)} ${sumRows(rows, y, end).toLocaleString()}`, got: c ? kp(c) : '' });
                    if (end && end <= '2026-03') later.push({ tech, y: null, want: null, got: c ? kp(c) : '', none: true });
                }
                res.laterFyKpis = later.map(l => ({ tech: l.tech, want: l.want }));
                res.checks.push({ check: `Financial years after FY 2025/26: "to date" KPI = sum of the embedded months at UKPN Total (Heat Pump to ${CUTK.hp_actual}, Solar PV to ${CUTK.solar_actual}, chargers to ${CUTK.chargers_actual}); none when the data end by March 2026`,
                                  passed: later.length > 0 && later.every(l => l.none ? !/FY 20\d\d\/\d\d to Date/i.test(l.got) : l.got.toLowerCase().includes(l.want.toLowerCase())), expected: later.map(l => l.want).filter(Boolean).join('; ') });
            }
            res.checks.push({ check: 'Solar PV (Review v1.9): no Ahead/Behind or % of DFES; capacity in kW only (no kWp, DC or AC labels); no LCT G98 or 4–150 kW lines anywhere', passed: by('Solar PV').every(c => !/Ahead|Behind|% of DFES/.test(kp(c)) && !/kWp|MWp|\bDC\b|kW AC|G98|4–150|4-150/.test([kp(c), names(c), c.monthlyTitle, c.stockTitle, c.caveat, c.stockCaveat, c.note, c.key].join(' | '))) && by('Solar PV').filter(c => c.level !== 'LSOA').every(c => /^Solar PV ≤4 kW/.test(((c.raw || {}).monthlyChart || [])[0] ? c.raw.monthlyChart[0].name : '')) });
            {   // Review v1.9: the Solar PV actual = MCS + LCT Register additions every month (hover composition = embedded composition = the plotted value)
                const sol = by('Solar PV').filter(c => c.level !== 'LSOA');
                const bad = [];
                sol.forEach(c => ['monthlyChart', 'stockChart'].forEach(id => { const t = ((c.raw || {})[id] || []).find(q => /^Solar PV ≤4 kW/.test(q.name || ''));
                    if (!t || !t.comp || t.comp.length !== t.y.length) { bad.push(`${c.label} ${id}: no composition`); return; }
                    t.y.forEach((v, i) => { const q = t.comp[i]; if (v != null && Math.abs(v - (q.mcs_kw + q.lct_kw)) > 1e-6 * Math.max(1, Math.abs(v))) bad.push(`${c.label} ${id} ${t.x[i]}`); }); }));
                res.checks.push({ check: 'Solar PV (Review v1.9): every plotted point (monthly and cumulative, Network / LA / LAEP) = MCS kW + LCT Register additions kW of its hover composition', passed: sol.length > 0 && !bad.length, cases: sol.length, mismatches: bad.slice(0, 10) });
            }
            res.checks.push({ check: 'EV Chargers: domestic series is notifications; ZapMap flows labelled first listed; no ZapMap "installed"', passed: by('EV Chargers').filter(c => c.level !== 'LSOA').every(c => /notifications/.test(names(c)) && /first listed/.test(names(c)) && !/ZapMap[^|]*installed/i.test(names(c))) });
            res.checks.push({ check: 'EV Vehicles: stock and nowcast labels present at network level', passed: by('EV Vehicles').filter(c => c.level === 'Network').every(c => /Stock|stock/.test(kp(c) + names(c))) });
            {   // review builds exclude buses and HGVs: what the page plots = the embedded (adjusted) values, at every network area and EV Type
                const EVX = __REVIEW_META.ev_exclusion, CUTX = __REVIEW_META.cutoffs, rt = (c, f) => (((c.raw || {}).stockChart) || []).find(f);
                const evAll = by('EV Vehicles').filter(c => c.level === 'Network' && !/nowcast off|sensitivity off|as published/.test(c.label));
                const dfesAt = c => evForecastDno.filter(r => r.forecast_source === 'DFES' && r.period === '2025-03' && (c.area === 'UKPN Total' ? ['EPN', 'LPN', 'SPN'] : [c.area]).includes(r.DNO)
                                                           && (c.subtype === 'Total' ? ['BEV', 'PHEV'] : [c.subtype]).includes(r.EV_Type)).reduce((a, r) => a + (parseFloat(r.value) || 0), 0);
                // v1.8 (option B, approved 2026-12-10): 31 March 2025 = DFES of the area; later points = the embedded (published) values, no offset
                // (v1.8.1, F4: the metadata keeps the C1 value at 31 March 2025 as c1_2025_03, not under "actual")
                res.checks.push({ check: 'EV Vehicles (Network, every area and EV Type): 31 March 2025 point = the DFES opening stock as published (exactly); estimated stock and SMMT nowcast points after it = the embedded published values (buses and HGVs excluded), no offset; the card shows the latest C1 actual as published',
                                  passed: !!EVX && evAll.length >= 12 && evAll.every(c => { const e = EVX.expected[c.area][c.subtype], st = rt(c, t => t.name === 'Estimated EV stock'); if (!st) return false;
                                      const d0 = EVX.anchor_dfes[c.area][c.subtype];
                                      const pts = Object.keys(e.actual).filter(p => p > '2025-03');
                                      if (!('c1_2025_03' in e) || '2025-03' in e.actual) return false;
                                      const okA = pts.length > 0 && pts.every(p => { const i = st.x.findIndex(x => x.slice(0, 7) === p); return i >= 0 && st.y[i] === e.actual[p]; });
                                      const i0 = st.x.findIndex(x => x.slice(0, 7) === '2025-03');
                                      const okO = i0 >= 0 && st.y[i0] === dfesAt(c) && st.y[i0] === d0;
                                      const nc = rt(c, t => t.name === 'SMMT provisional nowcast'), np = Object.keys(e.nowcast);
                                      const okN = np.length === 0 ? !nc : !!nc && np.every(p => { const i = nc.x.findIndex(x => x.slice(0, 7) === p); return i >= 0 && nc.y[i] === e.nowcast[p]; });
                                      return okA && okO && okN && kp(c).includes(e.actual[CUTX.ev_actual].toLocaleString()); }) });
                const pub = by('EV Vehicles').find(c => /as published/.test(c.label));
                res.checks.push({ check: '"HT / HTB as published" toggle (EV, UKPN Total): EV estimated stock and SMMT nowcast identical to the default view (always published); HT / HTB at their published levels (= embedded raw values at 31 March 2026); cards unchanged',
                                  passed: !!pub && (() => { const reb = res.cases.find(c => c.tech === 'EV Vehicles' && c.level === 'Network' && c.area === 'UKPN Total' && c.subtype === 'Total' && !/\|.*\|.*\|/.test(c.label));
                                      const same = n => JSON.stringify(rt(pub, t => t.name === n)) === JSON.stringify(rt(reb, t => t.name === n));
                                      const a = __REVIEW_X.acc.ev.dno['UKPN Total'].Total.at[__REVIEW_X.acc.constants.t_main];
                                      const htAt = (c, s) => { const t = ((c.raw || {}).stockChart || []).find(x => x.short === s && !x.sens); if (!t) return null; const i = t.x.findIndex(x => x.slice(0, 7) === __REVIEW_X.acc.constants.t_main); return i < 0 ? null : t.y[i]; };
                                      return !!reb && same('Estimated EV stock') && same('SMMT provisional nowcast') && near(htAt(pub, 'HT'), a.ht_raw) && near(htAt(pub, 'HTB'), a.htb_raw)
                                          && JSON.stringify(reb.cards) === JSON.stringify(pub.cards) && pub.rebase && pub.rebase.applied === false; })() });
                res.checks.push({ check: 'EV Vehicles: every Network / LA / LAEP view carries the buses and HGVs note (About these figures and every chart caveat)',
                                  passed: !!EVX && by('EV Vehicles').filter(c => c.level !== 'LSOA').every(c => (c.note || '').includes(EVX.display_note) && (c.caveat || '').includes(EVX.display_note) && (c.stockCaveat || '').includes(EVX.display_note)) });
            }
            res.checks.push({ check: 'LAEP views carry the LAEP-coverage note in the notes below the charts (A5 wording; not compared with UKPN totals); other levels do not show it', passed: res.cases.filter(c => ok(c) && c.level === 'LAEP').every(c => c.laepNote === 'Coverage: ' + __REVIEW_X.acc.coverage.text && /not compared with UKPN totals/.test(c.note || ''))
                                                                                                    && res.cases.filter(c => ok(c) && c.level !== 'LAEP').every(c => c.laepNote === '')
                                                                                                    && 'Coverage: ' + __REVIEW_X.acc.coverage.text === 'Coverage: 66 local authorities (districts, unitaries and London boroughs) in 14 LAEPs; Essex, Norfolk and Suffolk County Councils also participate as upper-tier councils.'
                                                                                                    && document.getElementById('reviewLaepNote').textContent === 'Coverage: ' + __REVIEW_X.acc.coverage.text });
            res.checks.push({ check: 'LSOA views (Heat Pump, Solar PV, EV Chargers) render KPIs and charts', passed: res.cases.filter(c => ok(c) && c.level === 'LSOA' && c.tech !== 'EV Vehicles').every(c => (c.kpis || []).length > 0 && (c.monthly || []).some(t => t.n > 0)) });
            res.checks.push({ check: 'EV Vehicles at LSOA shows no data (no C1 LSOA release)', passed: by('EV Vehicles').filter(c => c.level === 'LSOA').every(c => (c.monthly || []).every(t => t.n === 0) || !(c.kpis || []).length) });
            res.checks.push(Object.assign({ check: 'public charging blank after the ZapMap snapshot (not zero): months after the snapshot\'s latest listing month blank; months up to it = the candidate values (none after: no blanking needed)' },
                                          reviewZapBlankCheck(by('EV Chargers'), __REVIEW_X, __REVIEW_META)));
            const steady = c => (c.monthlyRaw || []).filter(t => /^(DFES|Holistic)/.test(t.name || '')).every(t => {
                const y = (t.y || []).map(Number); const x = c.monthlyX || []; const byFy = {};
                y.forEach((v, i) => { if (!isNaN(v) && x[i]) { const p = x[i]; const fy = +p.slice(0, 4) - (+p.slice(5, 7) < 4 ? 1 : 0); (byFy[fy] = byFy[fy] || []).push(v); } });
                return Object.values(byFy).every(a => Math.max(...a) - Math.min(...a) < 1e-6 * Math.max(1, Math.abs(a[0])));
            });
            res.checks.push({ check: 'Heat Pump: monthly DFES / NESO forecast changes constant within each regulatory year (no calendar-day zig-zag)',
                              passed: res.cases.filter(c => ok(c) && c.tech === 'Heat Pump' && c.level !== 'LSOA').every(steady) });
            // ---- v1.3 long-term trackers and sensitivities: values checked against the page's own loaded forecast rows
            const nearR = (a, b) => a != null && b != null && Math.abs(a - b) <= 1e-6 * Math.max(1, Math.abs(b));
            const L = __REVIEW_X.lt;
            const ltCases = res.cases.filter(c => ok(c) && c.level !== 'LSOA' && ['EV Vehicles', 'Heat Pump', 'Solar PV'].includes(c.tech) && !(c.tech === 'Heat Pump' && ['E06000061', 'E07000225'].includes(c.la) && c.level === 'LA'));
            res.checks.push({ check: 'Long-Term Forecast to 2050: EV, Heat Pump and Solar PV charts at every Network / LA / LAEP case, 27 annual points FY 2024/25 to FY 2050/51, no missing values',
                              passed: ltCases.length > 0 && ltCases.every(c => c.longTerm && c.longTerm.lt.length > 0 && c.longTerm.lt.every(t => t.x.length === 27 && t.x[0] === '2024/25' && t.x[26] === '2050/51' && t.y.every(v => v != null && isFinite(v)))) });
            const typesOf = c => c.tech === 'EV Vehicles' ? (c.subtype === 'Total' ? ['BEV', 'PHEV'] : [c.subtype]) : bbOf(c.subtype);
            const anchorsFor = (c, lsoaBasis) => {   // the page's own forecast rows for the case's geography and type (independent of the embedded tracker data)
                const ev = c.tech === 'EV Vehicles', tcol = ev ? 'EV_Type' : 'building_block_id', types = typesOf(c);
                const rows = c.level === 'Network' ? (ev ? evForecastDno : hpForecastDno).filter(r => (c.area === 'UKPN Total' ? ['EPN', 'LPN', 'SPN'] : [c.area]).includes(r.DNO))
                           : c.level === 'LA' ? (ev ? evForecastLa : hpForecastLa).filter(r => r.LAD22CD === c.la) : (ev ? evForecastLaep : hpForecastLaep).filter(r => r.LAEP === c.laep);
                const by = {}; rows.filter(r => r.forecast_source === 'DFES' && String(r.is_anchor).toLowerCase() === 'true' && types.includes(r[tcol])).forEach(r => { by[+r.source_year] = (by[+r.source_year] || 0) + (+r.value); });
                if (!ev && !lsoaBasis && c.level === 'Network' && c.area === 'UKPN Total') L.years.forEach(y => { by[y] = types.reduce((a, b) => a + __REVIEW_X.hpUkpn[b][`${y + 1}-03`], 0); });
                return by; };
            const dfesLt = c => (c.longTerm.lt.find(t => t.series === 'dfes') || {}).y;
            const evHp = ltCases.filter(c => c.tech !== 'Solar PV');
            res.checks.push({ check: 'Long-term EV and Heat Pump DFES values = the selected geography\'s own 31 March anchors for the selected type (UKPN Total heat pumps = network-level totals)',
                              passed: evHp.length > 0 && evHp.every(c => { const a = anchorsFor(c), y = dfesLt(c); return y && L.years.every((yy, i) => nearR(y[i], a[yy])); }) });
            res.checks.push({ check: 'Long-term Solar PV (Review v1.9): the DFES rooftop ≤4 kW band only, in MW (= embedded kW / 1000) for the selected geography; no 4–150 kW band embedded',
                              passed: ltCases.filter(c => c.tech === 'Solar PV').every(c => { const lv = c.level === 'Network' ? 'dno' : c.level === 'LA' ? 'la' : 'laep', g = c.level === 'Network' ? c.area : c.level === 'LA' ? c.la : c.laep;
                                  const src = L.solar[lv][g]; return c.longTerm.lt.length === 1 && !('b4150' in src) && c.longTerm.lt[0].y.every((v, i) => nearR(v * 1000, src.le4[i])); }) });
            const sensCases = ltCases.filter(c => c.tech !== 'Solar PV' && c.longTerm && !c.longTerm.sensMsg);
            const hpS = sensCases.filter(c => c.tech === 'Heat Pump'), evS = sensCases.filter(c => c.tech === 'EV Vehicles');
            const so = c => c.longTerm.sens[0].y, ss = c => c.longTerm.sens[1].y;
            const SN = __REVIEW_X.sens, rawT = (c, id, f) => ((c.raw || {})[id] || []).find(f), CUT = __REVIEW_META.cutoffs;
            const fyOk = x => x.length === 26 && x[0] === '2025/26' && x[25] === '2050/51';
            // ED3 submitted sensitivities (approved by user 2026-12-15)
            res.checks.push({ check: 'ED3 sensitivity chart, heat pumps (every Network / LA / LAEP case and HP Type): FY 2025/26 to FY 2050/51; original = the area\'s own DFES 2026 31 March anchors for the type (UKPN Total: EPN + LPN + SPN, the LSOA sum); ED3 sensitivity = yearly factor × original',
                              passed: hpS.length >= 15 && hpS.every(c => { const o = so(c), s = ss(c), a = anchorsFor(c, true);
                                  return fyOk(c.longTerm.sens[0].x) && fyOk(c.longTerm.sens[1].x) && o.every((v, i) => nearR(v, a[2025 + i])) && s.every((v, i) => nearR(v, SN.factors.hp[i] * o[i])); }) });
            {
                const u = hpS.find(c => c.level === 'Network' && c.area === 'UKPN Total' && c.subtype === 'Total'), e = evS.find(c => c.level === 'Network' && c.area === 'UKPN Total' && c.subtype === 'BEV');
                const rel = (a, b) => Math.abs(a / b - 1), carsS = c => c.longTerm.table.map(r => r.carsSens);
                res.checks.push({ check: 'ED3 sensitivity UKPN Total = the supplied ED3 totals: heat pumps (heat pumps + hybrids) within 0.1% every year; the battery-electric cars component within 0.001% every year',
                                  passed: !!u && !!e && ss(u).every((v, i) => rel(v, SN.totals.hp[i]) <= 0.001) && carsS(e).every((v, i) => rel(v, SN.totals.bev_cars[i]) <= 1e-5),
                                  max_rel_hp: u ? Math.max(...ss(u).map((v, i) => rel(v, SN.totals.hp[i]))) : null, max_rel_bev_cars: e ? Math.max(...carsS(e).map((v, i) => rel(v, SN.totals.bev_cars[i]))) : null });
            }
            {   // EV (extended by the user 2026-12-15): BEV = f_eff x DFES BEV cars + DFES other BEV classes; Total = BEV + DFES PHEV
                const near01 = (a, b) => a != null && b != null && Math.abs(a - b) <= 0.01;
                const evBad = [];
                evS.forEach(c => { const o = so(c), s = ss(c), a = anchorsFor(c, true), T = c.longTerm.table;
                    if (!['BEV', 'Total'].includes(c.subtype) || !fyOk(c.longTerm.sens[1].x)) { evBad.push(c.label + ': subtype / years'); return; }
                    if (!o.every((v, i) => nearR(v, a[2025 + i]))) evBad.push(c.label + ': original != the page\'s DFES anchors');
                    if (!T.every((r, i) => r.carsDfes != null && near01(o[i] - s[i], (1 - SN.factors.bev_cars_eff[i]) * r.carsDfes) && nearR(r.carsSens, SN.factors.bev_cars_eff[i] * r.carsDfes)))
                        evBad.push(c.label + ': DFES - sensitivity != (1 - f_eff) x DFES BEV cars'); });
                res.checks.push({ check: 'ED3 sensitivity chart, electric vehicles (EV Type BEV and Total at Network / LA / LAEP), FY 2025/26 to FY 2050/51: original = the area\'s own DFES 2026 anchors (the DFES line); original − ED3 sensitivity = (1 − effective factor) × DFES battery-electric cars (≤ 0.01); effective factor within 1% of the supplied factor',
                                  passed: evS.length >= 14 && !evBad.length && SN.factors.bev_cars_eff.every((f, i) => Math.abs(f / SN.factors.bev_cars[i] - 1) <= 0.01), cases: evS.length, bad: evBad.slice(0, 6) });
                const netCase = (a, st) => evS.find(c => c.level === 'Network' && c.area === a && c.subtype === st);
                const tot = ['UKPN Total', 'EPN', 'LPN', 'SPN'].map(a => [netCase(a, 'Total'), netCase(a, 'BEV')]).filter(p => p[0] && p[1]);
                const phevOf = c => { const a = anchorsFor(Object.assign({}, c, { subtype: 'PHEV' }), true); return SN.years.map(y => a[y]); };
                res.checks.push({ check: 'EV Total ED3 sensitivity − BEV ED3 sensitivity = DFES plug-in hybrids (the page\'s own PHEV anchors) at UKPN Total, EPN, LPN and SPN',
                                  passed: tot.length === 4 && tot.every(([t, b]) => { const p = phevOf(t); return ss(t).every((v, i) => near01(v - ss(b)[i], p[i])); }) });
            }
            const evNo = res.cases.filter(c => ok(c) && c.tech === 'EV Vehicles' && c.level !== 'LSOA' && c.subtype === 'PHEV');
            res.checks.push({ check: 'EV Type PHEV: no ED3 sensitivity on any chart (overlays, long-term chart, ED3 sensitivity chart); the series key and the ED3 sensitivity section explain why',
                              passed: evNo.length >= 4 && evNo.every(c => Object.values(c.raw || {}).flat().every(t => !t.sens) && c.longTerm && c.longTerm.sens.length === 0 && (c.longTerm.ltSens || []).length === 0
                                      && (c.key || '').includes(REVIEW_SENS_PHEV_NOTE) && (c.longTerm.sensMsg || '') === REVIEW_SENS_PHEV_NOTE) });
            res.checks.push({ check: 'Legend name of the ED3 sensitivity: "ED3 sensitivity" for heat pumps and electric vehicles (no "BEV cars only" wording)',
                              passed: res.cases.filter(ok).every(c => Object.values(c.raw || {}).flat().filter(t => t.sens).every(t => t.short === 'ED3 sensitivity'))
                                      && res.cases.some(c => ok(c) && c.tech === 'EV Vehicles' && c.subtype === 'Total' && Object.values(c.raw || {}).flat().some(t => t.sens))
                                      && res.cases.some(c => ok(c) && c.tech === 'EV Vehicles' && c.subtype === 'BEV' && Object.values(c.raw || {}).flat().some(t => t.sens)) });
            const atX = (t, p) => { const i = t.x.findIndex(x => x.slice(0, 7) === p); return i < 0 ? undefined : t.y[i]; };
            const hpOv = res.cases.filter(c => ok(c) && c.tech === 'Heat Pump' && c.level !== 'LSOA' && c.sensOn && c.longTerm && !c.longTerm.sensMsg);
            res.checks.push({ check: `Heat Pump installed-stock chart (every HP Type): ED3 sensitivity stock from 31 March 2026 (= the FY 2025/26 value) to the latest actual month (${CUT.hp_actual}); every 31 March = the annual value; nothing before March 2026`,
                              passed: hpOv.length >= 15 && hpOv.every(c => { const sl = rawT(c, 'stockChart', t => t.sens); if (!sl) return false;
                                  return nearR(atX(sl, '2026-03'), ss(c)[0]) && sl.x[sl.x.length - 1] === CUT.hp_actual && sl.y.every((v, i) => (v == null) === (sl.x[i] < '2026-03'))
                                      && sl.x.filter(x => x >= '2026-03' && x.slice(5, 7) === '03').every(x => nearR(atX(sl, x), ss(c)[+x.slice(0, 4) - 2026])); }) });
            const hpMon = res.cases.filter(c => ok(c) && c.tech === 'Heat Pump' && c.level !== 'LSOA' && c.sensOn);
            res.checks.push({ check: `Heat Pump monthly chart: ends at the latest actual month (${CUT.hp_actual}); no ED3 sensitivity additions before April 2026; monthly additions = 1/12 of the annual change (12 equal steps)`,
                              passed: hpMon.length >= 19 && hpMon.every(c => { const X = c.monthlyX, t = rawT(c, 'monthlyChart', q => q.sens);
                                  if (X[X.length - 1] !== CUT.hp_actual) return false;
                                  if (!t) return !!(c.longTerm && c.longTerm.sensMsg);
                                  return X.every((p, i) => (t.y[i] == null) === (p < '2026-04')) && X.every((p, i) => { if (p < '2026-04') return true;
                                      const fy = +p.slice(0, 4) - (+p.slice(5, 7) < 4 ? 1 : 0), k = fy - 2026; return nearR(t.y[i], (ss(c)[k + 1] - ss(c)[k]) / 12); }); }) });   // FY 2026/27 = 31 March 2026 (index 0) to 31 March 2027
            const comb = (tech, a, parts) => { const get = st => sensCases.find(c => c.tech === tech && c.level === 'Network' && c.area === a && c.subtype === st); const t = get('Total'), p = parts.map(get);
                return t && p.every(Boolean) && ss(t).every((v, i) => nearR(v, p.reduce((acc, c) => acc + ss(c)[i], 0))) && so(t).every((v, i) => nearR(v, p.reduce((acc, c) => acc + so(c)[i], 0))); };
            res.checks.push({ check: 'Heat pumps: Total = heat pumps (excl. hybrids) + hybrids for the ED3 sensitivity and its original DFES at UKPN Total, EPN, LPN and SPN',
                              passed: ['UKPN Total', 'EPN', 'LPN', 'SPN'].every(a => comb('Heat Pump', a, ['Domestic', 'Hybrid'])) });
            const evOv = res.cases.filter(c => ok(c) && c.tech === 'EV Vehicles' && c.level !== 'LSOA' && c.sensOn && ['BEV', 'Total'].includes(c.subtype) && c.longTerm && c.longTerm.sens.length === 2);
            res.checks.push({ check: 'EV Type BEV and Total charts: ED3 sensitivity stock from 31 March 2026 (= the FY 2025/26 value) to the chart end (latest actual or estimate month); monthly net change chart: the sensitivity\'s change each month from April 2026 (1/12 of its annual change) on the chart\'s own months',
                              passed: evOv.length >= 14 && evOv.every(c => { const st = rawT(c, 'stockChart', t => t.sens), qb = rawT(c, 'monthlyChart', t => t.sens);
                                  const df = rawT(c, 'stockChart', t => t.name === 'DFES'), bars = rawT(c, 'monthlyChart', t => t.name === 'DFES');
                                  if (!st || !df) return false;
                                  const end = df.x[df.x.length - 1];
                                  return st.x[st.x.length - 1] === end && st.x[0].slice(0, 7) === '2026-03' && nearR(st.y[0], ss(c)[0])
                                      && st.x.filter(x => x.slice(5, 7) === '03').every(x => nearR(atX(st, x.slice(0, 7)), ss(c)[+x.slice(0, 4) - 2026]))
                                      && !!qb && qb.x.every((x, i) => { const p = x.slice(0, 7), fy = +p.slice(0, 4) - (+p.slice(5, 7) < 4 ? 1 : 0), k = fy - 2026;
                                          return bars.x.includes(x) && p >= '2026-04' && nearR(qb.y[i], (ss(c)[k + 1] - ss(c)[k]) / 12); }); }) });
            res.checks.push({ check: 'Long-term chart: ED3 sensitivity line FY 2025/26 to FY 2050/51 (Sensitivity tick-box on) = the ED3 sensitivity chart values; no line for EV PHEV or with the tick-box off',
                              passed: sensCases.filter(c => c.sensOn).length > 0 && sensCases.filter(c => c.sensOn).every(c => (c.longTerm.ltSens || []).length === 1 && c.longTerm.ltSens[0].x.length === 27
                                          && c.longTerm.ltSens[0].y[0] == null && c.longTerm.ltSens[0].y.slice(1).every((v, i) => nearR(v, ss(c)[i])))
                                      && res.cases.filter(c => ok(c) && c.sensOn === false).every(c => c.longTerm && (c.longTerm.ltSens || []).length === 0) });
            const evEnd = (c, name) => { const t = rawT(c, 'stockChart', q => q.name === name); return t ? t.x[t.x.length - 1].slice(0, 7) : null; };
            const evNet = res.cases.filter(c => ok(c) && c.tech === 'EV Vehicles' && c.level === 'Network' && c.sensOn !== false && !/nowcast off/.test(c.label));
            const evOff = res.cases.filter(c => ok(c) && /nowcast off/.test(c.label));
            res.checks.push({ check: `EV charts end at the latest SMMT nowcast month (${CUT.ev_nowcast}) with the nowcast shown, at the latest C1 actual (${CUT.ev_actual}) without it; DFES / NESO / sensitivity clipped to the same month`,
                              passed: evNet.length >= 4 && evNet.every(c => evEnd(c, 'Estimated EV stock') === CUT.ev_actual && evEnd(c, 'SMMT provisional nowcast') === CUT.ev_nowcast && evEnd(c, 'DFES') === CUT.ev_nowcast)
                                      && evOff.length === 1 && evOff.every(c => evEnd(c, 'DFES') === CUT.ev_actual && !rawT(c, 'stockChart', t => t.name === 'SMMT provisional nowcast')) });
            {   // approved 2026-12-14: the "Estimate" tick-box is shown for electric vehicles only (and works there: the nowcast-off case above unticks it by a click)
                const live = res.cases.filter(c => ok(c) && c.level !== 'LSOA');
                const shownOn = t => live.filter(c => c.tech === t), evCases = shownOn('EV Vehicles');
                const hidden = ['Heat Pump', 'Solar PV', 'EV Chargers'].map(t => [t, shownOn(t)]);
                res.checks.push({ check: '"Estimate" tick-box hidden on Heat Pump, Solar PV and EV Chargers; visible on electric vehicles, where unticking it removes the estimate and ends the charts at the latest DfT quarter',
                                  passed: hidden.every(([, cs]) => cs.length >= 4 && cs.every(c => c.estimateBox === false)) && evCases.length >= 4 && evCases.every(c => c.estimateBox === true)
                                          && evOff.length === 1 && evOff[0].estimateBox === true && !rawT(evOff[0], 'stockChart', t => t.name === 'SMMT provisional nowcast'),
                                  counts: Object.fromEntries(hidden.map(([t, cs]) => [t, `${cs.filter(c => c.estimateBox === false).length}/${cs.length} hidden`]).concat([['EV Vehicles', `${evCases.filter(c => c.estimateBox === true).length}/${evCases.length} visible`]])) });
            }
            const sx = c => ((c.raw || {}).stockChart || []).map(t => t.x[t.x.length - 1]);
            res.checks.push({ check: `Solar PV and EV Charger charts end at the latest actual month (Solar ${CUT.solar_actual}, chargers ${CUT.chargers_actual}); the page detects the same months from its data`,
                              passed: reviewCutoff('Solar PV') === CUT.solar_actual && reviewCutoff('EV Chargers') === CUT.chargers_actual && reviewCutoff('Heat Pump') === CUT.hp_actual
                                      && res.cases.filter(c => ok(c) && c.level !== 'LSOA' && c.tech === 'Solar PV').every(c => sx(c).length > 0 && sx(c).every(x => x === CUT.solar_actual))
                                      && res.cases.filter(c => ok(c) && c.level !== 'LSOA' && c.tech === 'EV Chargers').every(c => sx(c).length > 0 && sx(c).every(x => x <= CUT.chargers_actual))
                                      && res.cases.filter(c => ok(c) && c.level !== 'LSOA' && c.tech === 'EV Chargers').every(c => { const pub = rawT(c, 'monthlyChart', t => /devices first listed/i.test(t.name)); return !pub || pub.y.every((v, i) => v == null || c.monthlyX == null); }) });
            res.checks.push({ check: 'New actual data extends the cutoff automatically (disposable in-page test: a synthetic month is added, then removed)', passed: !!(res.extension && res.extension.passed) });
            {   // v1.6: cumulative lines are one continuous total from April 2025 (no April reset, no re-anchoring to a later DFES 31 March value)
                const contCases = res.cases.filter(c => ok(c) && c.level !== 'LSOA' && ((c.tech === 'Heat Pump' && c.subtype === 'Total') || c.tech === 'Solar PV' || c.tech === 'EV Chargers'));
                const pairs = { 'Heat Pump': [t => /^Installed position|^Domestic heat pump installations since/.test(t.name), t => t.name === 'Domestic heat pump installations'],
                                'Solar PV': [t => /^Solar PV ≤4 kW installations: cumulative capacity added/.test(t.name), t => /^Solar PV ≤4 kW installations: capacity added/.test(t.name)],
                                'EV Chargers': [t => /^Domestic charger notifications since 1 April 2025/.test(t.name), t => /^Domestic charger notifications \(LCT Register/.test(t.name)] };
                const bad = [], spans = [];
                contCases.forEach(c => { const s = rawT(c, 'stockChart', pairs[c.tech][0]), m = rawT(c, 'monthlyChart', pairs[c.tech][1]);
                    if (!s || !m || s.y.length !== m.y.length) { bad.push(c.label + ': traces missing'); return; }
                    if (s.x.some(x => x >= '2026-04') && s.x.includes('2026-03')) spans.push(c.label);
                    s.y.forEach((v, i) => { if (i > 0 && v != null && s.y[i - 1] != null && !nearR(v - s.y[i - 1], +m.y[i])) bad.push(`${c.label} ${s.x[i]}`); }); });
                res.checks.push({ check: `Cumulative lines (Heat Pump installed position, Solar PV capacity added, domestic chargers) rise by exactly each month's actuals through the latest month, across financial-year boundaries (no reset or step in April)`,
                                  passed: contCases.length > 0 && !bad.length, cases: contCases.length, cases_crossing_april_2026: spans.length, mismatches: bad.slice(0, 10) });
            }            const offC = res.cases.filter(c => ok(c) && c.sensOn === false);
            const onOf = c => res.cases.find(o => ok(o) && o.sensOn && o.label === `${c.tech} | Network | ${c.area}` + (c.subtype && c.subtype !== 'Total' ? ` | ${c.subtype}` : ''));
            const hpWin = (() => { const out = []; let [y, m] = [2025, 4]; while (`${y}-${String(m).padStart(2, '0')}` <= CUT.hp_actual) { out.push(`${y}-${String(m).padStart(2, '0')}`); m += 1; if (m > 12) { m = 1; y += 1; } } return out; })();
            res.checks.push({ check: `Sensitivity tick-box off: no sensitivity traces; Heat Pump charts keep the April 2025 to ${CUT.hp_actual} window; actual, DFES and NESO values identical to the sensitivity-on view`,
                              passed: offC.length === 4 && offC.every(c => { const on = onOf(c); if (!on) return false;
                                  const all = id => (c.raw[id] || []);
                                  const noSens = ['monthlyChart', 'stockChart', 'evCumulativeChart'].every(id => all(id).every(t => !t.sens && !/^(ED3 sensitivity|Sensitivity)/.test(t.name || '')));
                                  const win = c.tech !== 'Heat Pump' || (c.monthlyX[c.monthlyX.length - 1] === CUT.hp_actual && all('monthlyChart')[0].x.length === hpWin.length);
                                  const same = ['monthlyChart', 'stockChart'].every(id => all(id).every(t => { const o = (on.raw[id] || []).find(q => q.name === t.name && !!q.netEst === !!t.netEst); return o && t.x.every((x, i) => { const j = o.x.indexOf(x); return j >= 0 && (t.y[i] == null ? o.y[j] == null : nearR(o.y[j], t.y[i])); }); }));
                                  return noSens && win && same; }) });
            res.checks.push({ check: 'ED3 sensitivity tables: one column per year FY 2025/26 to FY 2050/51 with original and sensitivity stock, the yearly factor and annual additions matching the chart',
                              passed: sensCases.length > 0 && sensCases.every(c => { const f = c.tech === 'EV Vehicles' ? SN.factors.bev_cars_eff : SN.factors.hp;
                                  return c.longTerm.table.length === 26 && c.longTerm.table.every((r, i) => r.fy === c.longTerm.sens[0].x[i] && nearR(r.orig, so(c)[i]) && nearR(r.sens, ss(c)[i]) && r.factor === f[i]
                                      && (i === 0 ? r.sensAdd == null : nearR(r.sensAdd, ss(c)[i] - ss(c)[i - 1]))); }) });
            res.checks.push({ check: 'EV Chargers: no long-term forecast or sensitivity lines; note that no comparable forecast is available',
                              passed: by('EV Chargers').every(c => c.longTerm && c.longTerm.lt.length === 0 && c.longTerm.sens.length === 0 && (c.level === 'LSOA' || /not currently available/.test(c.longTerm.ltMsg))) });
            res.checks.push({ check: 'Heat Pump areas with no DFES 2026 series: no long-term or sensitivity lines (not shown as zero)',
                              passed: noSeries.every(c => c.longTerm && c.longTerm.lt.length === 0 && c.longTerm.sens.length === 0) });
            {   // ---------------- v1.7 checks (stakeholder feedback, approved 2026-12-08)
                const A = __REVIEW_X.acc, C = A.constants, P = REVIEW_TXT;
                const keyOf = (k, tech) => k === 'actual' ? P.actual[tech] : k === 'sens' && tech === 'EV Vehicles' ? P.key.sens_ev : P.key[k];
                const allowed = new Set(['Actual', 'DFES 2026', 'HT', 'HTB', 'Estimate', 'ED3 sensitivity', 'Net change']);
                const shorts = c => Object.values(c.raw || {}).flat().map(t => t.short);
                const evhp = res.cases.filter(c => ok(c) && ['EV Vehicles', 'Heat Pump'].includes(c.tech) && c.level !== 'LSOA');
                res.checks.push({ check: 'A1: EV and Heat Pump legends use only the short names (Actual, DFES 2026, HT, HTB, Estimate, ED3 sensitivity); every legend name in every view is at most 32 characters; the visible series key carries the plain-English definitions',
                                  passed: evhp.length > 0 && evhp.every(c => shorts(c).every(s => allowed.has(s)) && ['dfes', 'ht', 'htb', 'actual', 'sens'].every(k => (c.key || '').includes(keyOf(k, c.tech))) && (c.tech !== 'EV Vehicles' || c.key.includes(P.key.smmt)))
                                          && res.cases.filter(ok).every(c => shorts(c).every(s => (s || '').length <= 32) && (c.layout || []).every(l => l.legendNames.every(n => (n || '').length <= 32))) });
                const lay = res.cases.filter(ok).flatMap(c => (c.layout || []).map(l => Object.assign({ label: c.label }, l)));
                res.checks.push({ check: `A2: legend above the plot with no overlap of the plot area, axis tick labels or axis titles; charts 480 px high; no in-plot title (self-test viewport ${window.innerWidth} x ${window.innerHeight})`,
                                  passed: lay.length > 0 && lay.every(l => l.ok && Math.abs(l.height - 480) <= 1 && !l.inPlotTitle), charts: lay.length, bad: lay.filter(l => !(l.ok && Math.abs(l.height - 480) <= 1 && !l.inPlotTitle)).slice(0, 6) });
                const tip = id => { const el = document.getElementById(id); return el && el.closest('label') ? el.closest('label').title : ''; };
                res.checks.push({ check: 'A3: series selector items carry the series definitions as tooltips (Actual, DFES 2026, HT, HTB, Estimate, ED3 sensitivity)',
                                  passed: tip('showActual') === keyOf('actual', currentTech) && tip('showDfes') === P.key.dfes && tip('showNesoHt') === P.key.ht && tip('showNesoHtb') === P.key.htb && tip('showSmmt') === P.key.smmt && tip('showSens') === keyOf('sens', currentTech) });
                res.checks.push({ check: 'A4: ED3 sensitivity chart titled "ED3 sensitivity" with what it represents and how it is calculated; no "(BEV cars only)" wording',
                                  passed: evhp.filter(c => c.longTerm && !c.longTerm.sensMsg && c.longTerm.sens.length).length > 0 && evhp.every(c => !c.longTerm || c.longTerm.sensMsg || !c.longTerm.sens.length
                                      || (/^ED3 sensitivity/.test(c.longTerm.sensTitle) && !/cars only/.test(c.longTerm.sensTitle))) });
                const accOf = c => { const lvl = c.level === 'Network' ? 'dno' : c.level === 'LA' ? 'la' : 'laep', g = c.level === 'Network' ? c.area : c.level === 'LA' ? c.la : c.laep;
                                     return ((A[c.tech === 'EV Vehicles' ? 'ev' : 'hp'][lvl] || {})[g] || {})[c.subtype] || null; };
                const accH = c => { const e = accOf(c); return e && e.headline ? Object.assign({}, e, e.headline) : e; };   // chart / note view: every area (user decision 2026-12-17 A)
                const atP = (t, p) => { if (!t) return null; const i = t.x.findIndex(x => x.slice(0, 7) === p); return i < 0 ? null : t.y[i]; };
                const sh = (c, s) => ((c.raw || {}).stockChart || []).find(t => t.short === s && !t.sens);
                const plotted = t => !!t && t.y.some(v => v != null);
                const rebCases = evhp.filter(c => c.basis === 'rebased' && c.sensOn !== false && !/nowcast off/.test(c.label));
                const rebBad = [];
                rebCases.forEach(c => { const e = accH(c); if (!e) { rebBad.push(c.label + ': no accuracy entry'); return; }
                    if (e.status !== 'ok' && e.status !== 'not_split') { if (plotted(sh(c, 'HT')) || plotted(sh(c, 'HTB'))) rebBad.push(c.label + ': HT / HTB plotted without a DFES baseline'); return; }
                    const a = e.at[C.t_main], want = { 'DFES 2026': a.forecasts.dfes, HT: a.forecasts.ht, HTB: a.forecasts.htb };
                    if (e.status === 'ok') want.Actual = a.actual;
                    Object.entries(want).forEach(([s, v]) => { const got = atP(sh(c, s), C.t_main); if (v != null && !near(got, v)) rebBad.push(`${c.label} ${s}: chart ${got} vs card ${v}`); });
                    if (c.tech === 'EV Vehicles') ['Actual', 'DFES 2026', 'HT', 'HTB'].forEach(s => { const got = atP(sh(c, s), C.t0); if (!near(got, e.dfes0)) rebBad.push(`${c.label} ${s} at ${C.t0}: ${got} vs ${e.dfes0}`); }); });
                res.checks.push({ check: 'B: default charts (EV and Heat Pump, every Network / LA / LAEP case and type): Actual (EV: published C1), DFES 2026, HT and HTB (rebased) at 31 March 2026 = the embedded accuracy values; every EV line (Actual, DFES 2026, HT, HTB) starts at the DFES 31 March 2025 value of the area',
                                  passed: rebCases.length >= 30 && !rebBad.length, cases: rebCases.length, mismatches: rebBad.slice(0, 10) });
                res.checks.push({ check: 'B: rebasing note visible in every rebased EV / Heat Pump view (About these figures, series key, stock chart note)',
                                  passed: rebCases.every(c => (c.note || '').includes(P.align_note) && (c.key || '').includes(P.align_note) && ((accOf(c) || {}).status === 'no_dfes_baseline' || (c.stockCaveat || '').includes(P.align_note))) });
                {   // v1.8 (option B) / v1.8.1 (F2): the approved EV note with this geography's C1 − DFES value in the stock chart note, About these figures,
                    // series key and the accuracy card; the growth note in the cumulative and quarterly notes; the June 2025 step annotated on all three EV charts
                    const evc = rebCases.filter(c => c.tech === 'EV Vehicles' && (accOf(c) || {}).status !== 'no_dfes_baseline'), nb = [];
                    evc.forEach(c => { const e = accH(c); if (!e || e.status !== 'ok') { nb.push(c.label + ': no accuracy entry'); return; }
                        const c1t = reviewEvC1Text({ c1d: e.c1_minus_dfes0 }), want = P.ev_note.replace('{c1_minus_dfes}', c1t);
                        const g = P.ev_growth_note.replace('{c1_minus_dfes}', c1t), ann = e.c1_minus_dfes0 == null ? null : reviewEvStepAnnotation({ x: ['2025-06'], y: [0] }, e.c1_minus_dfes0).text;
                        if (!(c.stockCaveat || '').includes(want)) nb.push(c.label + ': stock note');
                        if (!(c.note || '').includes(want) || !(c.key || '').includes(want)) nb.push(c.label + ': About / key');
                        if (!(c.accNote || '').includes(want)) nb.push(c.label + ': accuracy note');
                        if (!(c.accNote || '').includes(`includes the difference between DFES and the DfT count at 31 March 2025 (${c1t};`)) nb.push(c.label + ': accuracy note DfT − DFES');
                        if (!(c.caveat || '').includes(g)) nb.push(c.label + ': growth note');
                        if (/DFES–C1|DFES − C1/.test([c.stockCaveat, c.note, c.key, kp(c), c.accNote, c.caveat].join(' '))) nb.push(c.label + ': old DFES − C1 wording');
                        if (ann && !['stockChart', 'monthlyChart'].every(id => ((c.ann || {})[id] || []).includes(ann))) nb.push(c.label + ': June 2025 annotation'); });
                    res.checks.push({ check: 'v1.8.1 / v1.10: EV note (published DfT count; line starts at DFES 31 March 2025; first-quarter change includes the DfT − DFES difference at 31 March 2025, signed, value per geography) in the stock chart note, About these figures, series key and the forecast-accuracy note below the charts; growth note on the monthly net change chart; June 2025 step annotated on the stock and monthly charts',
                                      passed: evc.length >= 15 && !nb.length, cases: evc.length, mismatches: nb.slice(0, 10) });
                }
                {   // hovers: HT / HTB (rebased) carry the as-published value at 31 March 2026; the EV actual (published) names the DFES start and the first-quarter difference
                    const fmt = v => v == null ? '—' : Math.round(v).toLocaleString('en-GB'), cdAt = (t, p) => { if (!t || !t.cd) return undefined; const i = t.x.findIndex(x => x.slice(0, 7) === p); return i < 0 ? undefined : t.cd[i]; };
                    const hb = [], cnt = { ev: 0, hp: 0, evActual: 0 };
                    rebCases.forEach(c => { const e = accH(c); if (!e || e.status !== 'ok') return; const a = e.at[C.t_main], ev = c.tech === 'EV Vehicles';
                        Object.entries({ HT: a.ht_raw, HTB: a.htb_raw }).forEach(([s, v]) => { const got = cdAt(sh(c, s), C.t_main);
                            if (got === undefined) { if (ev && v != null) hb.push(`${c.label} ${s}: no as-published hover value`); return; }
                            cnt[ev ? 'ev' : 'hp'] += 1; if (got !== fmt(v)) hb.push(`${c.label} ${s}: hover ${got} vs ${fmt(v)}`); });
                        if (ev) { const t = sh(c, 'Actual'), h0 = cdAt(t, C.t0), h1 = cdAt(t, '2025-06'), hm = cdAt(t, C.t_main);
                            const inc = reviewEvFirstQ(e.c1_minus_dfes0);
                            cnt.evActual += 1;
                            if (!h0 || !/starts at the DFES 31 Mar 2025 figure/.test(h0) || !h1 || !h1.includes(inc) || hm !== 'DfT count (excl. buses and lorries)') hb.push(`${c.label} Actual hover: ${h0} | ${h1} | ${hm}`); } });
                    res.checks.push({ check: 'B: stock-chart hovers: HT / HTB show the as-published value (= embedded raw values at 31 March 2026); the EV actual (published C1) shows the DFES start at 31 March 2025 and the C1 − DFES difference (signed) on the June 2025 point',
                                      passed: cnt.ev > 0 && cnt.evActual > 0 && !hb.length, hover_values: cnt, mismatches: hb.slice(0, 10) });
                }
                res.checks.push({ check: 'B: no DFES 31 March 2025 value (Heat Pump: North Northamptonshire, Chichester): nothing rebased is plotted; "no DFES baseline" in the cards and the chart note (never zero)',
                                  passed: noSeries.length === 2 && noSeries.every(c => (c.cards || {}).status === 'no_dfes_baseline' && /no DFES baseline/i.test(kp(c)) && /No DFES baseline/.test(c.stockCaveat || '') && !((c.raw || {}).stockChart || []).some(t => ['HT', 'HTB'].includes(t.short) && plotted(t))) });
                {   // v1.8.1 (F1): EV areas whose DFES 31 March 2025 value is ZERO (North Northamptonshire, Chichester; all fuels) have no DFES baseline
                    const zc = by('EV Vehicles').filter(c => c.level === 'LA' && ['E06000061', 'E07000225'].includes(c.la) && c.subtype === 'Total'), zb = [];
                    zc.forEach(c => { const e = accOf(c), st = sh(c, 'Actual'), sc = (c.raw || {}).stockChart || [];
                        if (!e || e.status !== 'no_dfes_baseline' || e.baseline !== 'zero') zb.push(`${c.label}: accuracy status ${e && e.status}/${e && e.baseline}`);
                        if ((c.cards || {}).status !== 'no_dfes_baseline' || !/no DFES baseline — the DFES 31 March 2025 value for this area is zero/.test(kp(c))) zb.push(c.label + ': card');
                        if (!st || atP(st, C.t0) != null || !plotted(st)) zb.push(`${c.label}: actual line at 31 March 2025 ${st ? atP(st, C.t0) : 'no line'} (must be omitted; line starts at the first C1 value)`);
                        if (sc.some(t => ['HT', 'HTB'].includes(t.short) && plotted(t))) zb.push(c.label + ': HT / HTB plotted');
                        if (['stockChart', 'monthlyChart'].some(id => ((c.ann || {})[id] || []).length)) zb.push(c.label + ': first-quarter annotation shown');
                        if (!(c.stockCaveat || '').includes(P.ev_no_dfes_note) || !(c.accNote || '').includes(P.ev_no_dfes_note)) zb.push(c.label + ': no-DFES note');
                        if (/including March 2025|including 31 March 2025/.test([c.stockCaveat, c.caveat].join(' '))) zb.push(c.label + ': chart note still describes a 31 March 2025 point'); });
                    res.checks.push({ check: 'v1.8.1 (F1): EV areas with a ZERO DFES 31 March 2025 value (North Northamptonshire, Chichester): no DFES baseline — no 31 March 2025 point (the actual line starts at the first published C1 value), HT / HTB not plotted, no first-quarter annotation, no accuracy comparison, "no DFES baseline … is zero" card and the no-DFES note (never zero)',
                                      passed: zc.length === 2 && !zb.length, cases: zc.length, mismatches: zb.slice(0, 10) });
                }
                const cardBad = [];
                evhp.filter(c => c.sensOn !== false).forEach(c => { const e = accOf(c), k = c.cards || {};
                    if (!e || e.status !== 'ok') { if ((k.status || null) !== (e ? e.status : 'missing')) cardBad.push(`${c.label}: status ${k.status} vs ${e && e.status}`); return; }
                    const a = e.at[c.tech === 'EV Vehicles' ? (C.ev_t || C.t_main) : (C.hp_t || C.t_main)], x = k.acc || {};
                    REVIEW_SER.forEach(s => { const m = a.series[s], y = x[s]; if (m ? (!y || !near(+y.pct, m.pct) || y.text !== reviewPct(m.pct)) : !!y) cardBad.push(`${c.label} ${s}`); });
                    const ha = e.headline ? e.headline.at[c.tech === 'EV Vehicles' ? (C.ev_t || C.t_main) : (C.hp_t || C.t_main)] : a;
                    if (!x.actual || !near(+x.actual.value, ha.actual)) cardBad.push(`${c.label} actual`);
                    if (!x.closest || x.closest.value !== (a.closest || '')) cardBad.push(`${c.label} closest`);
                    if ((k.effects || {}).laep !== a.laep_effect || (k.effects || {}).tresp !== a.tresp_effect) cardBad.push(`${c.label} effects`); });
                res.checks.push({ check: 'C: accuracy cards (EV and Heat Pump, every case) show the embedded rebased values: actual, % variance of DFES 2026 / HT / HTB with RAG, closest forecast, LAEP-effect and tRESP-effect indicators; neutral status with no DFES baseline or no type split',
                                  passed: evhp.length > 0 && !cardBad.length, mismatches: cardBad.slice(0, 10) });
                const ovOk = t => { const o = (res.overview || {})[t], O = A.overview[t]; if (!o || !o.shown || !o.visible || !o.chartsHidden) return false;
                    const rows = o.laep, exc = Object.keys(O.excluded || {});
                    const okRows = rows.length === O.rows.length && rows.every((r, i) => { const R = O.rows[i];
                        const want = REVIEW_SER.map(s => R.series && R.series[s] ? R.series[s].pct : null).filter(v => v != null)
                                     .concat(REVIEW_SER.map(s => R.split && R.split.series[s] ? R.split.series[s].pct : null).filter(v => v != null));
                        return r.laep === R.laep && r.excluded === R.excluded && r.control === R.control && r.greyed === R.excluded && r.pct.length === want.length
                            && r.pct.every((v, j) => near(v, want[j])) && r.effects[0] === R.laep_effect && r.effects[1] === R.tresp_effect
                            && (t !== 'ev' ? r.c1d === undefined : (R.c1_minus_dfes0 == null ? r.c1d === '' : near(+r.c1d, R.c1_minus_dfes0)) && r.evCaveat === (R.ev_caveat || null)); });
                    const s = Object.fromEntries(o.summary.map(x => [x.group, x]));
                    const cmap = { laep: { closer: 'ht_closer', equal: 'equal', further: 'ht_further', unavailable: 'unavailable' },
                                   tresp: { closer: 'dfes_closer', equal: 'dfes_equal', further: 'dfes_further', unavailable: 'dfes_unavailable' } };
                    const okCounts = ['all', 'informed', 'control'].every(g => s[g] && ['laep', 'tresp'].every(k => ['raw', 'split'].every(b => Object.entries(cmap[k]).every(([x, f]) =>
                        +s[g].counts[`${k}${b[0].toUpperCase() + b.slice(1)}${x[0].toUpperCase() + x.slice(1)}`] === (O.summary[g][b][f] || 0)))) && /closer \d+ · equal \d+ · further \d+/.test(s[g].text));
                    return okRows && okCounts && rows.length === 14 && rows.every(r => r.excluded === exc.includes(r.laep) && r.greyed === r.excluded) && O.summary.all.n === O.rows.filter(r => !r.excluded && r.series).length
                        && ['all', 'informed', 'control'].every(g => s[g] && s[g].htCloserRaw === O.summary[g].raw.ht_closer && s[g].htCloserSplit === O.summary[g].split.ht_closer)
                        && o.network.length >= 4 && /Short overlap/.test(o.caveats) && /Same areas: for every LAEP, actuals and forecasts are added up over the same small areas/.test(o.caveats)
                        && exc.every(n => o.caveats.includes(n)) && /Control group/.test(o.caveats) && (t !== 'ev' || o.caveats.includes(`compared at ${reviewDateLabel(C.ev_t)}`))
                        && O.date === (t === 'ev' ? C.ev_t : (C.hp_t || C.t_main))
                        && (t !== 'ev' || o.caveats.includes(P.ev_variance_caveat)); };
                res.checks.push({ check: 'D: LAEP accuracy overview renders for EV (at the latest DfT quarter) and Heat Pump (at the latest month, ' + reviewDateLabel(C.hp_t || C.t_main) + '): 14 LAEPs (only LAEPs whose forecast and actual LSOA lists differ are greyed and left out of the counts - none expected since v1.10; control group flagged), per-LAEP % variance and effects (HT / HTB rebased, EV actual published; and area-split) = embedded values, EV rows: own DfT − DFES value and geography-specific caveat, summary closer / equal / further counts, network table and caveats (same-areas note; EV: date and variance caveat); dashboard restored afterwards',
                                  passed: ovOk('ev') && ovOk('hp') && !!(res.afterOverview && res.afterOverview.chartsVisible) });
            }
            {   // ---------------- v1.10 checks (dashboard updates approved by the user 2026-12-17)
                const A = __REVIEW_X.acc, C = A.constants, CUT = __REVIEW_META.cutoffs, okc = res.cases.filter(ok);
                const near6 = (a, b) => a != null && b != null && Math.abs(a - b) <= 1e-6 * Math.max(1, Math.abs(b));
                const rt = (c, id, f) => ((c.raw || {})[id] || []).find(f), kpl = c => kp(c).toLowerCase();   // card labels are shown in capitals (CSS)
                const ordBad = okc.filter(c => !(c.order && c.order.ok)).map(c => `${c.label}: ${(c.order || {}).bad}`);
                res.checks.push({ check: 'v1.10 layout: headline cards, then the series key, then the charts, then every note (About these figures, accuracy explanation, chart notes, long-term note, ED3 sensitivity explanation and table, LAEP coverage) at the bottom (DOM order) in every view; electric vehicles: installed stock chart first, then the monthly net change chart',
                                  passed: okc.length > 0 && !ordBad.length, views: okc.length, mismatches: ordBad.slice(0, 8) });
                const cumBad = okc.filter(c => c.cumulativeChart || Object.values(c.raw || {}).flat().some(t => /cumulative net stock/i.test(t.name || ''))).map(c => c.label);
                res.checks.push({ check: 'v1.10: the EV "cumulative net stock additions since March 2025" chart is removed (no element, no trace, in any view)', passed: !cumBad.length, mismatches: cumBad.slice(0, 8) });
                const evN = okc.filter(c => c.tech === 'EV Vehicles' && c.level !== 'LSOA'), netBad = [];
                let netN = 0, estN = 0;
                evN.forEach(c => {
                    const net = rt(c, 'monthlyChart', t => t.name === 'Net change' && !t.netEst), ne = rt(c, 'monthlyChart', t => t.name === 'Net change' && t.netEst);
                    const st = rt(c, 'stockChart', t => t.name === 'Estimated EV stock'), nc = rt(c, 'stockChart', t => t.name === 'SMMT provisional nowcast');
                    if (!st) return;
                    if (!net) { netBad.push(c.label + ': no Net change series'); return; }
                    netN += 1;
                    if (net.type !== 'scatter' || net.dash !== 'solid' || !net.legend || (ne && (ne.type !== 'scatter' || ne.dash !== 'dash' || ne.legend))) netBad.push(c.label + ': line styles');
                    if (ne && (ne.src[0] !== 'join' || ne.x[0] !== net.x[net.x.length - 1] || ne.y[0] !== net.y[net.y.length - 1])) netBad.push(c.label + ': estimate segment not joined at the latest DfT month');
                    const bar = {}; [net].concat(ne ? [ne] : []).forEach(t => t.x.forEach((x, i) => { if ((t.src || [])[i] !== 'join') bar[x.slice(0, 7)] = { v: t.y[i], src: (t.src || [])[i] }; }));
                    const obs = st.x.map((x, i) => [x.slice(0, 7), st.y[i]]).filter(o => o[1] != null), want = [];
                    for (let i = 1; i < obs.length; i++) {
                        const ms = reviewMonthsAfter(obs[i - 1][0], obs[i][0]), d = obs[i][1] - obs[i - 1][1];
                        const sum = ms.reduce((a, m) => a + (bar[m] ? bar[m].v : NaN), 0);
                        if (!near6(sum, d)) netBad.push(`${c.label} ${obs[i][0]}: months sum ${sum} vs DfT change ${d}`);
                        ms.forEach(m => { want.push(m); if (!bar[m] || bar[m].src !== 'dft' || !near6(bar[m].v, d / ms.length)) netBad.push(`${c.label} ${m}: DfT month`); });
                    }
                    if (nc) {
                        const np = nc.x.map((x, i) => [x.slice(0, 7), nc.y[i]]);
                        for (let i = 1; i < np.length; i++) { estN += 1; want.push(np[i][0]); const b = bar[np[i][0]];
                            if (!b || b.src !== 'estimate' || !near6(b.v, np[i][1] - np[i - 1][1])) netBad.push(`${c.label} ${np[i][0]}: estimate month`); }
                    } else if (ne) netBad.push(c.label + ': estimate months shown with the estimate off');
                    if (JSON.stringify(Object.keys(bar).sort()) !== JSON.stringify(want.slice().sort())) netBad.push(c.label + ': months differ');
                });
                res.checks.push({ check: 'v1.10 EV monthly net change (every EV Network / LA / LAEP view): one "Net change" line (one legend entry): DfT-based months solid, the months after the latest DfT quarter a dashed lighter segment joined at the latest DfT month; the months of each DfT quarter add up exactly to the quarter\'s change on the stock chart (equal split; the first quarter from the DFES 31 March 2025 figure); estimate months = the change of the estimate line; no estimate segment with the estimate off',
                                  passed: netN >= 15 && estN > 0 && !netBad.length, views: netN, estimate_months: estN, mismatches: netBad.slice(0, 10) });
                const estBad = [], latBad = [];
                evN.forEach(c => {
                    const lvl = c.level === 'Network' ? 'dno' : c.level === 'LA' ? 'la' : 'laep', g = c.level === 'Network' ? c.area : c.level === 'LA' ? c.la : c.laep;
                    const x = (((A.ev_estimate || {})[lvl] || {})[g] || {})[c.subtype], card = ((c.cards || {}).acc || {}).estimate, nc = rt(c, 'stockChart', t => t.name === 'SMMT provisional nowcast');
                    if (nc && x) {
                        const lastX = nc.x[nc.x.length - 1].slice(0, 7), lastY = nc.y[nc.y.length - 1];
                        if (!card || !near6(+card.value, x.value) || !near6(x.value, lastY) || card.period !== x.period || x.period !== lastX
                            || !kpl(c).includes(`Estimate · ${reviewMonLabel(x.period)}`.toLowerCase()) || !kp(c).includes(`Estimate from DfT ${reviewMonthName(x.dft_period)} figures plus new-vehicle registrations (SMMT); provisional`))
                            estBad.push(`${c.label}: estimate card ${card && card.value} vs ${x.value} / line ${lastY}`);
                    } else if (card) estBad.push(`${c.label}: estimate card without an estimate line`);
                    const e = ((((A.ev || {})[lvl] || {})[g] || {})[c.subtype]) || null, st = rt(c, 'stockChart', t => t.name === 'Estimated EV stock');
                    if (!e || e.status !== 'ok' || !st) return;
                    const a = (e.headline || e).at[C.ev_t], i = st.x.findIndex(z => z.slice(0, 7) === C.ev_t), dl = reviewDateLabel(C.ev_t);
                    if (!a || i < 0 || !near6(+((c.cards.acc || {}).actual || {}).value, st.y[i]) || !near6(a.actual, st.y[i]) || !kpl(c).includes(`Actual · ${dl} (DfT)`.toLowerCase())) latBad.push(`${c.label}: actual card`);
                    if (c.basis === 'rebased') ['DFES 2026', 'HT', 'HTB'].forEach((s, j) => { const t = rt(c, 'stockChart', q => q.short === s && !q.sens), k = ['dfes', 'ht', 'htb'][j];
                        const v = t ? t.y[t.x.findIndex(z => z.slice(0, 7) === C.ev_t)] : null, f = a.forecasts[k];
                        if (f != null && !near6(v, f)) latBad.push(`${c.label} ${s}: chart ${v} vs card ${f}`); });
                    if (C.ev_t_interpolated && !kp(c).includes(`forecast interpolated to ${dl}`)) latBad.push(`${c.label}: interpolation label`);
                });
                res.checks.push({ check: `v1.10 EV cards: "Actual · ${reviewDateLabel(C.ev_t)} (DfT)" = the latest DfT value on the stock chart; DFES / HT / HTB compared at the same date with forecasts interpolated between 31 March figures (= the chart lines there; labelled); "Estimate · <month>" card = the last point of the estimate line (SMMT-based, provisional), hidden without an estimate`,
                                  passed: evN.length >= 15 && !estBad.length && !latBad.length, mismatches: estBad.concat(latBad).slice(0, 10) });
                {   // user decision 2026-12-17 (D): heat pumps compared at the latest actual month
                    const hpN = okc.filter(c => c.tech === 'Heat Pump' && c.level !== 'LSOA' && c.subtype === 'Total' && c.sensOn !== false && c.basis !== 'published'), hpBad = [];
                    let hpOk = 0;
                    hpN.forEach(c => {
                        const lvl = c.level === 'Network' ? 'dno' : c.level === 'LA' ? 'la' : 'laep', g = c.level === 'Network' ? c.area : c.level === 'LA' ? c.la : c.laep;
                        const e = (((A.hp || {})[lvl] || {})[g] || {}).Total; if (!e || e.status !== 'ok') return;
                        const H = e.headline || e, a = (H.at || {})[C.hp_t], m = (e.at || {})[C.hp_t], dl = reviewDateLabel(C.hp_t);
                        const st = rt(c, 'stockChart', t => /^Installed position/.test(t.name || '')), i = st ? st.x.findIndex(z => z.slice(0, 7) === C.hp_t) : -1;
                        hpOk += 1;
                        if (!a || !m || i < 0 || !near6(a.actual, st.y[i]) || !near6(+((c.cards.acc || {}).actual || {}).value, st.y[i]) || !kpl(c).includes(`actual · ${dl}`.toLowerCase()))
                            hpBad.push(`${c.label}: actual at ${C.hp_t} (chart ${i < 0 ? '-' : st.y[i]}, card ${((c.cards.acc || {}).actual || {}).value})`);
                        if (C.hp_t_interpolated && !kp(c).includes(`forecast interpolated to ${dl}`)) hpBad.push(c.label + ': interpolation label');
                        if (!/provisional/i.test(kp(c)) || !/FY 2025\/26 domestic heat pump installations/i.test(kp(c))) hpBad.push(c.label + ': provisional / FY 2025/26 line');
                        if (m) ['dfes', 'ht', 'htb'].forEach(s => { const x = m.series[s]; if (x && x.add_ratio != null && !near6(x.add_ratio, (m.actual - e.dfes0) / (x.forecast - e.dfes0))) hpBad.push(`${c.label} ${s}: additions ratio`); });
                    });
                    res.checks.push({ check: `Heat pumps (user decision 2026-12-17, D): Actual card = the installed position at the latest month ${reviewDateLabel(C.hp_t)} on the stock chart (DFES 31 March 2025 figure + installations since April 2025, provisional); forecasts interpolated to that date (labelled); actual ÷ forecast additions over the same period; FY 2025/26 installations kept as a second line`,
                                      passed: hpOk >= 10 && !hpBad.length, cases: hpOk, mismatches: hpBad.slice(0, 8) });
                }
                const keyBad = evN.filter(c => (c.subtype !== 'PHEV' || true) && rt(c, 'stockChart', t => t.name === 'SMMT provisional nowcast') && !(c.key || '').includes(reviewEstimateKeyText(CUT.ev_actual))).map(c => c.label);
                res.checks.push({ check: `v1.10 series key (EV with the estimate shown): "${reviewEstimateKeyText(CUT.ev_actual)}"`, passed: !keyBad.length, mismatches: keyBad.slice(0, 6) });
                const ch = okc.filter(c => c.tech === 'EV Chargers' && c.level !== 'LSOA'), chBad = [];
                ch.forEach(c => { const sh = Object.values(c.raw || {}).flat().map(t => t.short);
                    if (!sh.includes('Home chargers (actual)') || sh.some(s => s === 'Actual' || s === 'Actual (home)')) chBad.push(c.label + ': legend');
                    if (!/Home chargers \(actual\)/i.test(kp(c))) chBad.push(c.label + ': card');   // card labels are shown in capitals (CSS)
                    if (!(c.key || '').includes('Home chargers (actual) –')) chBad.push(c.label + ': key'); });
                res.checks.push({ check: 'v1.10 EV chargers: the home-charger series is "Home chargers (actual)" in the legend, hover, key and cards; public series names unchanged', passed: ch.length >= 4 && !chBad.length, mismatches: chBad.slice(0, 6) });
            }
            res.preloadMs = window.__reviewPreloadMs || null;
            {   // approved presentation change (2026-12-14): no denylist / jargon term in anything a viewer can read, in any view visited
                const hits = res.cases.filter(ok).flatMap(c => (c.deny || []).map(h => Object.assign({ view: c.label }, h)))
                    .concat(['ev', 'hp'].flatMap(t => (((res.overview || {})[t] || {}).deny || []).map(h => Object.assign({ view: `LAEP accuracy overview ${t}` }, h))));
                res.checks.push({ check: `Visible text has no internal wording: page text, tooltips, selector options, legends, hovers, annotations and axis titles in every view visited (${res.cases.filter(ok).length} views + LAEP overview) contain none of ${REVIEW_DENY.map(d => d[0]).join(', ')}`,
                                  passed: res.cases.filter(ok).length > 0 && res.cases.filter(ok).every(c => Array.isArray(c.deny)) && !hits.length, hits: hits.length, mismatches: hits.slice(0, 15) });
            }
            res.checks.push({ check: 'no external script or stylesheet', passed: !Array.from(document.querySelectorAll('script[src],link[href]')).some(e => /^https?:/i.test(e.src || e.href)) });
            res.errors = window.__reviewErrors.slice(0, 50);
            res.finished = new Date().toISOString();
            const pre = document.createElement('pre'); pre.id = 'reviewSelfTestResult'; pre.style.whiteSpace = 'pre-wrap'; pre.style.wordBreak = 'break-all';
            pre.textContent = JSON.stringify(res); document.body.appendChild(pre);
            document.title = 'SELFTEST DONE';
        }
        async function reviewShot(spec) {
            const [t, l, g, st] = decodeURIComponent(spec).split('|');
            const sleep = ms => new Promise(r => setTimeout(r, ms));
            const until = async (f, ms) => { const s = Date.now(); while (Date.now() - s < ms) { try { if (f()) return; } catch (e) {} await sleep(100); } };
            await until(() => stageData && stageData.length, 120000);
            const s = document.getElementById('technology'); s.value = t; s.dispatchEvent(new Event('change')); await sleep(600);
            if (st) { const ss = document.getElementById(t === 'EV Vehicles' ? 'evSubtype' : 'hpSubtype'); if (ss) { ss.value = st; ss.dispatchEvent(new Event('change')); await sleep(600); } }   // optional 4th part: EV / HP Type
            document.querySelector(`.geo-btn[data-level="${l}"]`).click(); await sleep(400);
            if (l === 'LA') await until(() => laData && laData.length && (t !== 'Heat Pump' || hpLaIntegrationLoaded) && (t !== 'EV Vehicles' || evLaIntegrationLoaded), 120000);
            if (l === 'LAEP') await until(() => laepData && laepData.length && (t !== 'Heat Pump' || hpLaepIntegrationLoaded) && (t !== 'EV Vehicles' || evLaepIntegrationLoaded), 120000);
            const id = l === 'LA' ? 'laSelector' : l === 'LAEP' ? 'laepSelector' : 'licenceArea';
            const sel = document.getElementById(id); sel.value = g; sel.dispatchEvent(new Event('change')); await sleep(1500);
            document.title = 'SHOT READY';
        }
        (async () => { const t = Date.now(); while (!(stageData && stageData.length) && Date.now() - t < 120000) await new Promise(r => setTimeout(r, 200));
                       setTimeout(reviewPreload, 800); })();
        if (location.hash === '#selftest') setTimeout(reviewSelfTest, 50);
        else if (location.hash.startsWith('#shot=')) setTimeout(() => reviewShot(location.hash.slice(6)), 50);
"""

PAGE_REPLACEMENTS = [
    ("<title>LCT Uptake Dashboard</title>", "<title>__PAGE_TITLE__</title>"),
    (HEADER_OLD, HEADER_NEW),
    ("""        Dashboard data updated: <span id="lastUpdated">—</span>""",
     """        Sources and methodology: see accompanying notes · Prepared by UK Power Networks<span id="lastUpdated" hidden></span>"""),
    # EV Chargers: domestic notified chargers in the existing series; public and non-domestic as separate traces
    ("name: 'Actual chargers installed',", "name: 'Domestic charger notifications (LCT Register, Connected; deduplicated)',"),
    ("yAxisTitle = 'Chargers';", "yAxisTitle = 'Count';   // review v1.7: units in the series key and hover"),
    ("document.getElementById('monthlyCaveat').textContent = 'DFES forecasts vehicle uptake rather than charger deployment, so no direct benchmark is shown.';",
     "document.getElementById('monthlyCaveat').textContent = 'Home EV chargers notified to UK Power Networks (connected, at domestic premises; repeat notifications counted once; all ratings). Public charging: ZapMap devices and connectors by the month they were first listed (not installation dates). The series are different measures and are never added together. There is no DFES forecast for chargers.';"),
    ("name: 'Cumulative chargers',", "name: 'Domestic charger notifications since 1 April 2025 (LCT Register)',"),
    ("chartTitle = 'Monthly EV Charger Installations';", "chartTitle = 'EV Chargers: Monthly Notifications and Public Listings';"),
    ("chartTitle = 'Cumulative Charger Installations Since 1 April 2025';", "chartTitle = 'EV Chargers: Cumulative Since 1 April 2025';"),
    ("""                    <div class="chart" id="stockChart"></div>
                    <div class="chart-caveat" id="stockCaveat"></div>
                </div>
            </div>""", """                    <div class="chart" id="stockChart"></div>
                </div>
                <div class="chart-container" id="reviewLtSection">
                    <div class="chart-title" id="reviewLtTitle">Long-Term Forecast to 2050</div>
                    <div class="chart" id="reviewLtChart"></div>
                </div>
                <div class="chart-container" id="reviewSensSection" style="display: none;">
                    <div class="chart-title" id="reviewSensTitle"></div>
                    <div class="chart" id="reviewSensChart"></div>
                </div>
            </div>
            <!-- v1.10 (approved 2026-12-17): every note, caveat and explanation below the charts -->
            <div id="reviewNotes" class="review-notes">
                <h3 class="review-notes-title">Notes</h3>
                <div class="review-note-block" id="reviewNoteBlock"><div id="reviewNote"></div></div>
                <div class="review-note-block" id="reviewAccNoteBlock" style="display: none;"><h4>Forecast accuracy</h4><div id="reviewAccNote"></div></div>
                <div class="review-note-block review-chart-note" id="monthlyCaveatBlock"><h4 id="monthlyCaveatTitle"></h4><div class="chart-caveat" id="monthlyCaveat"></div></div>
                <div class="review-note-block review-chart-note" id="stockCaveatBlock"><h4 id="stockCaveatTitle"></h4><div class="chart-caveat" id="stockCaveat"></div></div>
                <div class="review-note-block" id="reviewLtNoteBlock"><h4>Long-Term Forecast to 2050</h4><div class="chart-caveat" id="reviewLtNote"></div></div>
                <div class="review-note-block" id="reviewSensNoteBlock" style="display: none;"><h4 id="reviewSensNoteTitle">ED3 sensitivity</h4><div class="chart-caveat" id="reviewSensNote" style="margin:0 0 8px"></div><div id="reviewSensTable" style="overflow-x:auto;margin-top:8px"></div></div>
                <div class="review-note-block" id="reviewLaepNoteBlock" style="display: none;"><h4>LAEP coverage</h4><p class="laep-note" id="reviewLaepNote">__LAEP_COVERAGE__</p></div>
            </div>"""),
    # v1.10 (approved 2026-12-17): EV cumulative chart removed (container and its note); chart containers get ids (EV: stock chart first)
    ("""                <div class="chart-container" id="evCumulativeChartContainer" style="display: none;">
                    <div class="chart-title" id="evCumulativeChartTitle">EV Cumulative Net Stock Additions Since March 2025</div>
                    <div class="chart" id="evCumulativeChart"></div>
                    <div class="chart-caveat" id="evCumulativeCaveat"></div>
                </div>
                <div class="chart-container">
                    <div class="chart-title" id="monthlyChartTitle">Monthly Uptake</div>
                    <div class="chart" id="monthlyChart"></div>
                    <div class="chart-caveat" id="monthlyCaveat"></div>
                </div>
                <div class="chart-container">
                    <div class="chart-title" id="stockChartTitle">Stock Trajectory</div>""",
     """                <div class="chart-container" id="monthlyChartContainer">
                    <div class="chart-title" id="monthlyChartTitle">Monthly Uptake</div>
                    <div class="chart" id="monthlyChart"></div>
                </div>
                <div class="chart-container" id="stockChartContainer">
                    <div class="chart-title" id="stockChartTitle">Stock Trajectory</div>"""),
    ("""            if (currentTech === 'EV Vehicles') {
                document.getElementById('evCumulativeChartContainer').style.display = 'block';
                updateEvCharts();
                return;
            }
            document.getElementById('evCumulativeChartContainer').style.display = 'none';
            updateMonthlyChart();""", """            if (currentTech === 'EV Vehicles') {
                updateEvCharts();
                return;
            }
            updateMonthlyChart();"""),
    ("""            updateEvCumulativeChart(series, emptyMessage);
            updateEvQuarterlyChangeChart(series, emptyMessage);""", """            updateEvQuarterlyChangeChart(series, emptyMessage);   // review v1.10: the monthly net change chart (reviewEvMonthlyChart)"""),
    ('<label id="showSmmtLabel"><input type="checkbox" id="showSmmt" checked> SMMT nowcast</label>',
     '<label id="showSmmtLabel"><input type="checkbox" id="showSmmt" checked> Estimate</label>\n                    '
     '<label id="showSensLabel" title="ED3 sensitivity: the sensitivity submitted in the ED3 business plan (not a DFES scenario); shown to the latest actual month here, in full in the ED3 sensitivity chart below"><input type="checkbox" id="showSens" checked> Sensitivity</label>\n                    '
     '<label id="reviewBasisLabel" title="How HT and HTB are drawn. Default: HT and HTB start from the DFES 31 March 2025 figure for the area and show their own growth since then. As published: HT and HTB at their published levels. The electric vehicle actual line always starts at the DFES 31 March 2025 figure; DFES is always as published.">'
     '<select id="reviewBasis" style="padding:2px 4px;font-size:0.9em"><option value="rebased" selected>HT / HTB from the DFES start (default)</option><option value="published">HT / HTB as published</option></select></label>'),
    ("const periods = monthlyData.map(d => d.period);", "monthlyData = reviewClipRows(monthlyData);   // review: actuals charts end at the latest actual month\n            const periods = monthlyData.map(d => d.period);"),
    ("const periods = stockData.map(d => d.period);", "stockData = reviewClipRows(stockData);\n            const periods = stockData.map(d => d.period);"),
    ("monthlyData = hpDisplayRows(monthlyData);", "monthlyData = reviewHpChartRows(monthlyData);"),
    ("stockData = hpDisplayRows(stockData);", "stockData = reviewHpChartRows(stockData);"),
    ("const boundaries = series.observed.map(p => p.period).concat(evSmmtQuarterEnds(series));",
     "const boundaries = series.observed.map(p => p.period).concat(evSmmtQuarterEnds(series));   // review v1.10: not drawn (reviewEvMonthlyChart)"),
    # v1.10: the cumulative chart is no longer drawn (approved 2026-12-17); the page's quarterly chart is replaced by reviewEvMonthlyChart
    ("        function updateEvCumulativeChart(series, emptyMessage) {",
     "        function updateEvCumulativeChart(series, emptyMessage) {   // review v1.10: chart removed (approved 2026-12-17); never called\n            return;"),
    ("Plotly.newPlot('stockChart', traces, evDateLayout(", "reviewEvSens(traces, 'stock', series);\n            Plotly.newPlot('stockChart', traces, evDateLayout("),
    # v1.10: the series key stays under the cards; "About these figures" moved to the notes below the charts
    ('<div class="kpis-section" id="kpis"></div>', '<div class="kpis-section" id="kpis"></div>'
                                                   '\n            <div id="reviewKey" style="margin:0 0 16px;padding:8px 12px;background:#fff;border:1px solid #e0e0e0;border-radius:4px;font-size:12.5px;line-height:1.45"></div>'),
    # v1.7 (approved 2026-12-08): dashboard / LAEP accuracy overview tabs
    ("""            <!-- Controls -->
            <div class="controls-section">""", """            <div id="reviewTabs" style="display:flex;gap:8px;margin:0 0 16px;flex-wrap:wrap">
                <button type="button" class="review-tab active" data-tab="dashboard">Dashboard</button>
                <button type="button" class="review-tab" data-tab="overview" title="Electric vehicles and heat pumps: actual compared with DFES 2026, HT and HTB for every LAEP (electric vehicles at the latest DfT quarter, heat pumps at the latest month)">LAEP accuracy overview</button>
            </div>
            <div id="reviewOverview" style="display:none"></div>
            <!-- Controls -->
            <div class="controls-section">"""),
    # A5 coverage wording (the count comes from the LA-LAEP lookup; the build checks it equals the embedded coverage text); v1.10: shown in the
    # notes below the charts (LAEP level), not under the selector
    ('<p class="laep-note">LAEP coverage currently available for 62 councils (63.8% of UKPN LSOAs)</p>', ''),
    ('<button class="geo-btn" data-level="LAEP">LAEP</button>', '<button class="geo-btn" data-level="LAEP">LAEP</button>\n                        <button class="geo-btn" data-level="LSOA" title="Small-area view (main series only)">LSOA</button>'),
    ("""                } else if (currentGeographyLevel === 'Network') {
                    document.getElementById('licenceAreaGroup').style.display = 'flex';
                    document.getElementById('laSearchGroup').style.display = 'none';
                    document.getElementById('laepSelectorGroup').style.display = 'none';
                    document.getElementById('lsoaDnoFilterGroup').style.display = 'none';
                    document.getElementById('lsoaSearchGroup').style.display = 'none';
                }
""", """                } else if (currentGeographyLevel === 'Network') {
                    document.getElementById('licenceAreaGroup').style.display = 'flex';
                    document.getElementById('laSearchGroup').style.display = 'none';
                    document.getElementById('laepSelectorGroup').style.display = 'none';
                    document.getElementById('lsoaDnoFilterGroup').style.display = 'none';
                    document.getElementById('lsoaSearchGroup').style.display = 'none';
                } else if (currentGeographyLevel === 'LSOA') {   // review build only: the LSOA view of the existing page
                    document.getElementById('licenceAreaGroup').style.display = 'none';
                    document.getElementById('laSearchGroup').style.display = 'none';
                    document.getElementById('laepSelectorGroup').style.display = 'none';
                    document.getElementById('lsoaDnoFilterGroup').style.display = 'flex';
                    document.getElementById('lsoaSearchGroup').style.display = 'flex';
                    await loadLsoaData();
                }
"""),
    ("""                    actual_install_count: parseFloat(row.actual_install_count) || 0,
                    actual_total_kw: parseFloat(row.actual_total_kw) || 0,
                    dfes_monthly_benchmark: row.dfes_monthly_benchmark ? parseFloat(row.dfes_monthly_benchmark) : null,
                    variance:""", """                    actual_install_count: parseFloat(row.actual_install_count) || 0,
                    actual_total_kw: parseFloat(row.actual_total_kw) || 0,
                    actual_cumulative_count: parseFloat(row.actual_cumulative_count) || 0,
                    actual_cumulative_kw: parseFloat(row.actual_cumulative_kw) || 0,
                    dfes_cumulative_benchmark: row.dfes_cumulative_benchmark ? parseFloat(row.dfes_cumulative_benchmark) : null,
                    dfes_opening_stock: row.dfes_opening_stock ? parseFloat(row.dfes_opening_stock) : null,
                    dfes_closing_stock: row.dfes_closing_stock ? parseFloat(row.dfes_closing_stock) : null,
                    dfes_monthly_benchmark: row.dfes_monthly_benchmark ? parseFloat(row.dfes_monthly_benchmark) : null,
                    variance:"""),
    ("""        function filterLsoaData() {
            if (!lsoaData || !currentLsoa) {""", """        function filterLsoaData() {
            if (currentTech === 'EV Vehicles') { filteredData = []; return; }   // review build: no C1 LSOA data published
            if (!lsoaData || !currentLsoa) {"""),
    # EV vehicles: only from the embedded integration files (buses and HGVs excluded); never the EV rows of the comparison files
    ("if (currentTech === 'EV Vehicles' && currentGeographyLevel !== 'LSOA' && evIntegrationLoaded) {",
     "if (currentTech === 'EV Vehicles' && currentGeographyLevel !== 'LSOA') {   // review build: EV only from the embedded integration files (buses / HGVs excluded), never the comparison-file EV rows"),
    ("caveat = 'No DFES benchmark available (chargers vs vehicles are different measures). Chart shows cumulative installations since 1 April 2025.';",
     "caveat = 'Home EV chargers notified to UK Power Networks since 1 April 2025, as one running total across financial years, with public devices first listed on ZapMap shown separately (based on one ZapMap listing; removed devices are not included). There is no DFES forecast for chargers.';"),
    ("""                kpis.push({
                    label: 'FY Total Capacity',
                    value: (lastMonth.actual_cumulative_kw / 1000).toLocaleString(undefined, {maximumFractionDigits: 1}),
                    unit: 'MW (cable rating)'
                });""",
     """                kpis.push({
                    label: 'Charger Ratings (sum)',
                    value: (lastMonth.actual_cumulative_kw / 1000).toLocaleString(undefined, {maximumFractionDigits: 1}),
                    unit: 'MW, sum of home charger ratings FY to date (not demand)'
                });"""),
    ("""                kpis.push({
                    label: 'DFES Comparison',
                    value: 'Not Applicable',
                    unit: 'Vehicles vs chargers differ'
                });""", """                kpis.push({
                    label: 'DFES Comparison',
                    value: 'None',
                    unit: 'no DFES charger forecast'
                });"""),
    ("""                    label: 'FY Installations',
                    value: lastMonth.actual_cumulative_count.toLocaleString(),
                    unit: 'chargers'""", """                    label: 'Domestic Charger Notifications (FY)',
                    value: lastMonth.actual_cumulative_count.toLocaleString(),
                    unit: 'notified to UK Power Networks, connected; repeats counted once'"""),
    # extra traces and KPI hooks
    # REVIEW v1.6 (multi-year candidates): the publication's cumulative columns are financial-year-to-date (reset each April) and its
    # DFES opening is per financial year; the review keeps ONE continuous line from 1 April 2025, anchored (Heat Pump) at the DFES
    # 31 March 2025 stock only: never re-anchored to a later DFES 31 March value (no step), never reset (no saw-tooth)
    ("y: stockData.map(d => d.actual_cumulative_count != null && d.comparison_point_type === 'Observation' ? openingStock + d.actual_cumulative_count : null),",
     "y: reviewContinuous(stockData, 'actual_cumulative_count').map((c, i) => c != null && stockData[i].comparison_point_type === 'Observation' ? openingStock + c : null),"),
    ("y: stockData.map(d => openingCapacity + d.actual_cumulative_kw),",
     "y: reviewContinuous(stockData, 'actual_cumulative_kw').map(c => c == null ? null : openingCapacity + c),"),
    ("y: stockData.map(d => d.dfes_cumulative_benchmark),", "y: reviewContinuous(stockData, 'dfes_cumulative_benchmark'),"),
    ("chartTitle = 'Domestic Rooftop Solar PV (MCS): Cumulative Capacity Added Since 1 April';",
     "chartTitle = 'Solar PV (≤4 kW installations): Cumulative Capacity Added Since 1 April 2025';"),
    ("""                traces = [actualTrace, ...window._extraHpTraces];
            }
""", """                traces = [actualTrace, ...window._extraHpTraces];
            }
            traces = reviewAdjust(traces.concat(reviewExtra('monthly', periods, periodLabels)), 'monthly', periods);
"""),
    ("""                traces = [actualTrace, ...window._extraHpStockTraces];
            }
""", """                traces = [actualTrace, ...window._extraHpStockTraces];
            }
            traces = reviewAdjust(traces.concat(reviewExtra('stock', periods, periods)), 'stock', periods);
"""),
    ("            kpis.forEach(kpi => {", "            reviewKpis(kpis, lastMonth, kpiRows);\n            kpis.forEach(kpi => {"),
    ("        // Initialize\n        applyTechControls();\n        loadData();\n", "__REVIEW_JS__        // Initialize\n        applyTechControls();\n        loadData();\n__SELFTEST_JS__"),
]


def _hp_page_replacements():
    """Heat Pump wording on the reviewed presentation page: actuals reported as domestic heat pump installations (project
    reporting convention); no commercial / partial-opening caveats. Matches the presentation patch's own caveat strings."""
    from data_manager.mcs import dashboard_patch as DP
    old = [n for o, n in DP.REPLACEMENTS if DP.HP_NOTE in n]
    if len(old) != 2:
        raise BuildError("Heat Pump caveats of the presentation patch not found")
    monthly = ("document.getElementById('monthlyCaveat').textContent = 'Actuals are monthly domestic heat pump installations (MCS certificates "
               "plus additional DNO connection notifications). DFES, HT and HTB monthly values are the month-on-month change in their forecast "
               "totals (12 equal steps per year).';")
    stock = ("caveat = 'Where a DFES 31 March 2025 figure exists, the actual line adds domestic heat pump installations since 1 April 2025 "
             "to it, as one running total across financial years. DFES, HT and HTB are forecast totals, interpolated between 31 March "
             "values.';")
    return [(old[0], monthly), (old[1], stock),
            ("chartTitle = 'Monthly Heat Pump Installations';", "chartTitle = 'Monthly Domestic Heat Pump Installations';"),
            ("chartTitle = 'Installed Stock Trajectory';", "chartTitle = 'Domestic Heat Pumps: Installed Stock Trajectory';")]


def _solar_page_replacements():
    """Solar PV wording on the reviewed presentation page (Review v1.9, approved by user 2026-12-10): installations of 4 kW or less,
    MCS + LCT Register additions, capacity in kW (no kWp / DC / AC), DFES <= 4 kW band as a reference only. Each anchor is the
    presentation patch's own text (data_manager.mcs.dashboard_patch, unchanged: it is the reviewed live proposal pinned by SHA-256)."""
    from data_manager.mcs import dashboard_patch as DP
    new = [n for _, n in DP.REPLACEMENTS]
    pick = lambda marker: next(n for n in new if marker in n)
    kpi = pick("label: 'MCS Capacity Added',")
    monthly_caveat = pick("All MCS-certified solar PV installations, treated as domestic rooftop")
    kpi_new = ("""                kpis.push({
                    label: 'Solar PV Capacity Added',
                    value: (lastMonth.actual_cumulative_kw / 1000).toLocaleString(undefined, {maximumFractionDigits: 1}),
                    unit: 'MW, installations of 4 kW or less, financial year to date'
                });
                kpis.push({
                    label: 'DFES ≤4 kW Band (reference)',
                    value: lastMonth.dfes_cumulative_benchmark ? (lastMonth.dfes_cumulative_benchmark / 1000).toLocaleString(undefined, {maximumFractionDigits: 1}) : '—',
                    unit: 'MW, year to date; reference only, not compared'
                });
                kpis.push({
                    label: 'Composition',
                    value: '—',
                    unit: 'MCS + DNO notifications (≤4 kW)'
                });
""")
    return [(kpi, kpi_new),
            ("chartTitle = 'Domestic Rooftop Solar PV (MCS): Monthly Capacity Added';",
             "chartTitle = 'Solar PV (≤4 kW installations): Monthly Capacity Added';"),
            ("name: 'MCS-certified installations (domestic rooftop, kWp DC)',",
             "name: 'Solar PV ≤4 kW installations: capacity added (kW; MCS + LCT Register additions)',"),
            ("name: 'DFES 2026 HT, rooftop ≤4 kW band (reference; different population)',",
             "name: 'DFES 2026 HT, rooftop ≤4 kW band (reference only)',"),
            ("yAxisTitle = 'Capacity added (MCS kWp DC; DFES kW)';", "yAxisTitle = 'Capacity added (kW)';"),
            (monthly_caveat,
             "document.getElementById('monthlyCaveat').textContent = 'Solar PV installations of 4 kW or less: MCS certificates plus "
             "additional DNO connection notifications, with duplicates removed (matched by meter number, or, where the MCS meter number is "
             "unusable, by postcode, date and capacity, one for one). Installations above 4 kW or without a recorded capacity are excluded. "
             "Hover a point for the split by source. The DFES 2026 ≤4 kW rooftop band (annual additions / 12) is shown for reference only and "
             "is not used to judge performance. Large-scale (1 MW and above) solar is reported separately.';"),
            ("const openingCapacity = 0;   // no DFES opening exists for the MCS domestic-assumed population",
             "const openingCapacity = 0;   // no DFES opening exists for this series (review v1.9: Solar PV <= 4 kW)"),
            ("name: 'MCS cumulative capacity added (kWp DC)',",
             "name: 'Solar PV ≤4 kW installations: cumulative capacity added since 1 April 2025 (kW; MCS + LCT Register additions)',"),
            ("name: 'DFES 2026 HT ≤4 kW band, cumulative uptake (reference; different population)',",
             "name: 'DFES 2026 HT ≤4 kW band, cumulative uptake since 1 April 2025 (reference only)',"),
            ("yAxisTitle = 'Cumulative capacity added (MCS kWp DC; DFES kW)';", "yAxisTitle = 'Cumulative capacity added (kW)';"),
            ("caveat = 'Cumulative MCS array capacity (kWp, DC) added since 1 April. No installed-capacity position is shown because DFES "
             "has no opening for this population; the ≤4 kW band line is a reference only.';",
             "caveat = 'Cumulative capacity (kW) of Solar PV installations of 4 kW or less added since 1 April 2025, as one running total "
             "across financial years (hover for the split by source). DFES has no starting figure for this series, so no installed total "
             "is shown; the ≤4 kW band line is for reference only and adds its own annual uptake / 12 each month over the same months.';")]


SMMT_FILES = ("smmt_nowcast_dno.csv", "smmt_nowcast_la.csv", "smmt_nowcast_laep.csv")
SMMT_MANIFEST_REL = f"{INT}/smmt_nowcast_manifest.json"
SMMT_REVIEW_NOTE = ("review build only: a sealed SMMT nowcast candidate embedded instead of the live nowcast files (approved by user "
                    "2026-12-17); not published")


def embed_smmt(files, cid=None, builder=None):
    """(files, info): the SMMT nowcast source of a review build (approved by user 2026-12-17). cid None: the live nowcast files stay
    (source "live"). cid given: the candidate is re-validated (review_status.validate_smmt_candidate: sealed, intact, VALIDATED, QA
    passed, current, baseline = latest actual) and its smmt_nowcast_{dno,la,laep}.csv bytes + publication manifest replace ALL the
    live nowcast files (never mixed). The bus / HGV exclusion is applied afterwards exactly as for the live files."""
    from data_manager import review_status as RS
    live_man = json.loads(files[SMMT_MANIFEST_REL])
    live = {"candidate_id": live_man.get("candidate_id"), "baseline_period": live_man.get("baseline_period"),
            "nowcast_months": live_man.get("nowcast_months"), "latest_nowcast_month": live_man.get("latest_nowcast_month"),
            "files_sha256": {n: _sha(files[f"{INT}/{n}"]) for n in SMMT_FILES}, "manifest_sha256": _sha(files[SMMT_MANIFEST_REL])}
    if not cid:
        return files, {"source": "live", "note": RS.SMMT_LIVE_FALLBACK, **live}
    if RS._is_live(cid):                                   # chosen explicitly (Sentinel P3 F1): never replaced by a candidate
        return files, {"source": "live", "note": RS.SMMT_LIVE_EXPLICIT, "explicit": True, **live}
    if builder is None:
        from data_manager.smmt_candidate_builder import SMmtCandidateBuilder
        builder = SMmtCandidateBuilder(REPO)
    try:
        man = RS.validate_smmt_candidate(cid, REPO, builder)
    except RS.SelectionError as e:
        raise BuildError(str(e))
    meta = json.loads(files[f"{INT}/metadata.json"])
    if man["baseline_period"] != meta.get("latest_actual_period"):
        raise BuildError(f"SMMT nowcast candidate {cid}: baseline {man['baseline_period']} is not the embedded latest actual {meta.get('latest_actual_period')}")
    out, raw = dict(files), {}
    for n in SMMT_FILES:
        data = open(os.path.join(builder.folder(cid), n), "rb").read()
        if _sha(data) != (man.get("files_sha256") or {}).get(n):
            raise BuildError(f"SMMT nowcast candidate {cid}: {n} changed since sealing")
        out[f"{INT}/{n}"], raw[n] = data, _sha(data)
    pub = builder.publication_manifest(cid)
    if pub.get("files") != raw or pub.get("candidate_id") != cid or pub.get("candidate_seal_sha256") != man["seal_sha256"]:
        raise BuildError(f"SMMT nowcast candidate {cid}: publication manifest does not match the sealed files")
    pub["review_build_source"] = {"note": SMMT_REVIEW_NOTE, "candidate_id": cid, "candidate_seal_sha256": man["seal_sha256"]}
    out[SMMT_MANIFEST_REL] = json.dumps(pub, indent=1).encode("utf-8")
    info = {"source": "candidate", "candidate_id": cid, "seal_sha256": man["seal_sha256"], "data_sha256": man.get("data_sha256"),
            "method_id": man.get("method_id"), "qa": f"{man['qa_passed']}/{man['qa_total']}", "created_utc": man.get("created_utc"),
            "baseline_period": man["baseline_period"], "nowcast_months": man["nowcast_months"], "latest_nowcast_month": man["latest_nowcast_month"],
            "input_fingerprint": man["inputs"]["fingerprint"], "c1_release_sources": man.get("c1_release_sources"),
            "smmt_uk_registrations": man.get("smmt_uk_registrations"), "ukpn_stock_by_month_before_exclusion": man.get("ukpn_stock_by_month"),
            "candidate_dir": os.path.relpath(builder.folder(cid), REPO) if os.path.splitdrive(builder.folder(cid))[0].lower() == os.path.splitdrive(REPO)[0].lower() else builder.folder(cid),
            "candidate_files_sha256": raw, "note": SMMT_REVIEW_NOTE,
            "embedded_manifest": "the candidate's publication manifest (smmt_candidate_builder.publication_manifest, the contract of "
                                 "smmt_publish) + review_build_source; its file hashes are then replaced by the bus / HGV-adjusted ones",
            "live_nowcast_not_used": live}
    return out, info


# ------------------------------------------------------------------ publication safety (Sentinel PUB-1 / PUB-2, 2026-12-18)
# The page is published on a public website (approved by user 2026-12-18). The embedded JSON copies carry no absolute paths (reduced
# to bare file names) and none of the internal ids, seals or method hashes the page does not use (the page reads only
# latest_actual_period from the metadata files and baseline_period / nowcast_months / files - the file SHA-256s it checks - from the
# SMMT nowcast manifest). The full records stay in build_manifest.json ("publication_sanitised" lists what was removed) and the analyst
# documents. JSON files with nothing to remove are embedded byte-identical; CSV files are never changed.
PUBLIC_DROP_KEYS = ("candidate_id", "seal_sha256", "candidate_seal_sha256", "method_sha256", "method_id", "split_id", "split_seal_sha256",
                    "review_build_source", "c1_release_sources", "input_fingerprint", "data_sha256")


def public_json(data):
    """(bytes, report): a publication-safe copy of an embedded JSON file. Keys in PUBLIC_DROP_KEYS are removed at any depth and any
    string value that is an absolute path (drive letter, UNC, /Users/ or /home/) becomes its bare file name. Unchanged -> the original
    bytes and report None."""
    import re
    try:
        obj = json.loads(data)
    except ValueError:
        return data, None
    absolute = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|/(?:Users|home)/)")
    removed, paths = [], []

    def walk(o, where):
        if isinstance(o, dict):
            out = {}
            for k, v in o.items():
                if k in PUBLIC_DROP_KEYS:
                    removed.append(where + k)
                    continue
                out[k] = walk(v, f"{where}{k}.")
            return out
        if isinstance(o, list):
            return [walk(v, where) for v in o]
        if isinstance(o, str) and absolute.match(o):
            paths.append(where.rstrip("."))
            return re.split(r"[\\/]", o)[-1]
        return o
    new = walk(obj, "")
    if not removed and not paths:
        return data, None
    return json.dumps(new, indent=1).encode("utf-8"), {"removed_keys": removed, "paths_reduced_to_file_names": paths}


def public_files(files):
    """(files, report): every embedded JSON file through public_json; report = {rel: removed keys, paths reduced, SHA-256 before / after}."""
    out, rep = {}, {}
    for rel, b in files.items():
        nb, r = public_json(b) if rel.endswith(".json") else (b, None)
        if r:
            rep[rel] = dict(r, source_sha256=_sha(b), embedded_sha256=_sha(nb))
        out[rel] = nb
    return out, rep


def _transform(page, data_js, extras_js, meta, vendor_dir):
    eol = "\r\n" if "\r\n" in page else "\n"
    out = page
    for old, new in PAGE_REPLACEMENTS + _hp_page_replacements() + _solar_page_replacements():
        old_e, new_e = old.replace("\n", eol), new.replace("\n", eol)
        if out.count(old_e) != 1:
            raise BuildError(f"review anchor not found exactly once ({out.count(old_e)}): {old.strip()[:80]!r}")
        out = out.replace(old_e, new_e)
    out = out.replace("__REVIEW_JS__", REVIEW_JS.replace("\n", eol)).replace(
        "__SELFTEST_JS__", SELFTEST_JS.replace("__DENY__", json.dumps(DENYLIST + JARGON)).replace("\n", eol))
    if out.count("__LAEP_COVERAGE__") != 1 or not meta.get("laep_coverage"):
        raise BuildError("LAEP coverage wording placeholder not found exactly once, or no coverage text")
    out = out.replace("__LAEP_COVERAGE__", html_escape(meta["laep_coverage"]))
    # header (approved presentation change 2026-12-14): title, update date, latest data per technology
    hdr = meta.get("header") or {}
    for ph, key, n in (("__PAGE_TITLE__", "title", 2), ("__UPDATED__", "updated", 1), ("__LATEST__", "latest", 1)):
        if out.count(ph) != n or not hdr.get(key):
            raise BuildError(f"header placeholder {ph} not found {n} time(s), or no {key} text")
        out = out.replace(ph, html_escape(hdr[key]))
    for name, (fn, sha, tag) in VENDOR.items():
        p = os.path.join(vendor_dir, fn)
        js = open(p, "rb").read()
        if _sha(js) != sha:
            raise BuildError(f"vendor file {fn} does not match its recorded SHA-256")
        if out.count(tag) != 1:
            raise BuildError(f"CDN tag for {name} not found exactly once")
        out = out.replace(tag, f"<script>/* {fn} (MIT licence; inlined for offline review) */\n" + js.decode("utf-8").replace("</script", "<\\/script") + "\n</script>")
    shim = SHIM.replace("__DATA__", data_js).replace("__EXTRAS__", extras_js).replace("__META__", json.dumps(meta))
    if out.count("</head>") != 1:
        raise BuildError("</head> not found exactly once")
    out = out.replace("</head>", shim + "</head>")
    return out


# ------------------------------------------------------------------ build
def build(out_dir, mcs_candidate, charger_candidate, workspace=None, vendor_dir=None, progress=print, ev_split=None, c1_workspace=None,
          smmt_candidate=None, smmt_builder=None):
    from data_manager import ev_bodytype as EB
    from data_manager import review_ev_exclusion as EX
    from data_manager.mcs import candidate as CAND
    from data_manager.mcs import dashboard_patch as DP
    from data_manager.mcs import publish as PUB
    from data_manager.mcs.store import Store
    if not ev_split:
        raise BuildError("an EV body-type split (EVBT-...) is required: review builds exclude buses and HGVs from EV actuals")
    c1_workspace = os.path.abspath(c1_workspace or EX.default_c1_workspace())
    try:
        split_man = EX.validate_split(ev_split, c1_workspace)          # sealed, intact, QA passed (currency: validate_selection)
    except EX.ExclusionError as e:
        raise BuildError(str(e))
    split_dir = EX.split_dir(c1_workspace, ev_split)
    workspace = workspace or os.path.join(REPO, "lct_sources")
    vendor_dir = vendor_dir or os.path.join(REPO, "review_build", "vendor")
    st = Store(root=workspace)
    man, d, bad = CAND.load(st, mcs_candidate)
    if bad:
        raise BuildError(f"MCS candidate files changed since sealing: {bad}")
    if CAND._sha_json({k: v for k, v in man.items() if k not in ("created_at", "seal_sha256")}) != man["seal_sha256"]:
        raise BuildError("MCS candidate manifest does not match its seal")
    cdir = os.path.join(workspace, "chargers", "candidates", charger_candidate)
    cman = json.load(open(os.path.join(cdir, "manifest.json"), encoding="utf-8"))
    cbad = [n for n, h in cman["files_sha256"].items() if _sha_file(os.path.join(cdir, n)) != h]
    if cbad:
        raise BuildError(f"charger candidate files changed since sealing: {cbad}")
    live_before = {r: _sha_file(os.path.join(REPO, r)) for r in FETCHED + ["dashboard.html"]}
    if DP.state(REPO) != "PINNED":
        raise BuildError("live dashboard.html is not the pinned page the reviewed presentation patch applies to")
    tmp = tempfile.mkdtemp(prefix="review-root-")
    try:
        progress("copying live files into a temporary root")
        for rel in FETCHED + ["dashboard.html"]:
            dst = os.path.join(tmp, *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(os.path.join(REPO, rel), dst)
        progress("staging Heat Pump / Solar PV exactly as the publication would")
        staged = os.path.join(tmp, "_staged")
        rep = PUB.stage(tmp, st, mcs_candidate, staged)
        files = {}
        for rel in FETCHED:
            s = os.path.join(staged, *rel.split("/"))
            files[rel] = open(s if os.path.exists(s) else os.path.join(tmp, *rel.split("/")), "rb").read()
        progress("EV Charger: domestic notified chargers replace the mixed series")
        for lvl, rel in (("dno", f"{OUT}/dashboard_comparison_dno_monthly.csv"), ("la", f"{OUT}/dashboard_comparison_la.csv"),
                         ("laep", f"{OUT}/dashboard_comparison_laep.csv"), ("lsoa", f"{OUT}/dashboard_comparison_lsoa.csv")):
            other = lambda data: [ln for ln, t in PUB._split_lines(data)[3] if t != "EV Charger"]
            before_other = other(files[rel])
            files[rel] = _replace_rows(files[rel], "EV Charger", _charger_rows(cdir, lvl, st.geo))
            if other(files[rel]) != before_other:
                raise BuildError(f"{rel}: rows other than EV Charger changed")
        progress("Heat Pump forecasts: linear monthly steps between 31 March DFES / NESO anchors")
        interp = {}
        for rel in HP_FORECASTS:
            files[rel], interp[rel] = linear_monthly(files[rel])
            if interp[rel]["without_anchors"]:
                raise BuildError(f"{rel}: {interp[rel]['without_anchors']} monthly rows have no bracketing March anchors")
        smmt_live_explicit = (smmt_candidate or "").strip().upper() == "LIVE"     # review_status.SMMT_LIVE (Sentinel P3 F1)
        if smmt_live_explicit:
            smmt_candidate = None
        progress("SMMT nowcast: " + (f"sealed candidate {smmt_candidate} replaces the live nowcast files" if smmt_candidate
                                     else "live nowcast files (selected explicitly)" if smmt_live_explicit
                                     else "live nowcast files (no SMMT nowcast candidate selected)"))
        if smmt_candidate and smmt_builder is None:
            from data_manager.smmt_candidate_builder import SMmtCandidateBuilder
            smmt_builder = SMmtCandidateBuilder(REPO)
        files, smmt_info = embed_smmt(files, "LIVE" if smmt_live_explicit else smmt_candidate, smmt_builder)
        progress(f"EV: buses and HGVs excluded from the C1 actuals and the SMMT nowcast (split {ev_split})")
        pre_ev = {r: _sha(b) for r, b in files.items()}
        files_pre_ev = dict(files)          # v1.10: the LAEP LSOA-list check re-aggregates the C1 LSOA output before and after the exclusion
        ev_live = EX.network_values(files)
        try:
            files, ev_rep = EX.apply(files, split_dir, split_man)
        except EX.ExclusionError as e:
            raise BuildError(f"EV body-type split {ev_split}: {e}")
        if not EB.verify(c1_workspace, ev_split)[0]:
            raise BuildError(f"EV body-type split {ev_split} changed during the build")
        if [r for r in files if files[r] is not None and _sha(files[r]) != pre_ev[r] and r not in EX.adjusted_files()]:
            raise BuildError("the EV exclusion changed a file other than the EV actuals / nowcast files")
        ev_review = EX.network_values(files)
        if smmt_candidate:
            if ev_rep["nowcast"].get("state") != "adjusted":
                raise BuildError(f"SMMT nowcast candidate {smmt_candidate} would not be shown by the page: {ev_rep['nowcast'].get('state')}")
            if not smmt_builder.verify(smmt_candidate)[0]:
                raise BuildError(f"SMMT nowcast candidate {smmt_candidate} changed during the build")
        if ev_rep["nowcast"].get("state") != "adjusted":           # not shown by the page: no nowcast values expected
            for d_ in (ev_live, ev_review):
                for a_ in d_.values():
                    for f_ in a_.values():
                        f_["nowcast"] = {}
        # Network opening point (the page's DFES 31 March 2025 stock): as published, not reduced (user decision 2026-12-03)
        ev_dfes = EX.dfes_anchor(files)
        # the comparison-file copies carry no EV rows (the page reads EV only from the integration files) (Sentinel P3)
        cmp_drop = {}
        for rel in EX.COMPARISON:
            before = EX.non_ev_digest(files[rel])
            files[rel], n_ev = EX.drop_ev_rows(files[rel])
            if EX.non_ev_digest(files[rel]) != before:
                raise BuildError(f"{rel}: non-EV rows changed while dropping the EV rows")
            cmp_drop[rel] = {"ev_rows_dropped": n_ev, "non_ev_sha256": before}
        progress("Heat Pump: UKPN network-level DFES 2026 totals (workbook QC report sheet)")
        hp_info = man["dfes"]["Heat Pump"]
        if not os.path.exists(hp_info["path"]) or _sha_file(hp_info["path"]) != hp_info["sha256"]:
            raise BuildError("the DFES 2026 heating workbook is missing or differs from the one the sealed candidate used")
        ctrl = hp_network_controls(hp_info["path"])
        fc = {lvl: pd.read_csv(io.BytesIO(files[f"{INT}/hp_monthly_forecast_{lvl}.csv"]), dtype=str, keep_default_na=False) for lvl in ("dno", "la", "laep")}
        dfes_periods = sorted(fc["dno"][fc["dno"].forecast_source == "DFES"].period.unique())
        hp_ukpn = {bb: hp_ukpn_monthly(ctrl["network"][bb], dfes_periods) for bb in HP_PARAM_BB.values()}
        hp_ukpn["opening"] = sum(ctrl["network"][bb][2024] for bb in HP_PARAM_BB.values())
        control_qa = []
        for bb, name in ((v, k) for k, v in HP_PARAM_BB.items()):
            for y in range(2024, 2051):
                rec = {"technology_detail": name, "building_block_id": bb, "source_year": y, "anchor_date": f"{y + 1}-03-31",
                       "ukpn_network_level": ctrl["network"][bb][y], "ukpn_disaggregated_rounded": ctrl["disaggregated"][bb][y]}
                for lvl, geo_col in (("dno", "DNO"), ("la", "LAD22CD"), ("laep", "LAEP")):
                    f_ = fc[lvl]
                    a = f_[(f_.forecast_source == "DFES") & (f_.building_block_id == bb) & (f_.is_anchor.str.lower() == "true") & (f_.source_year == str(y))]
                    if lvl == "dno":
                        for dno in ("EPN", "LPN", "SPN"):
                            rec[f"{dno}_source_modelled"] = float(pd.to_numeric(a[a.DNO == dno].value).sum())
                    rec[f"sum_{lvl}"] = float(pd.to_numeric(a.value).sum())
                rec["network_minus_sum_dno"] = rec["ukpn_network_level"] - rec["sum_dno"]
                control_qa.append(rec)
        page = open(os.path.join(staged, "dashboard.html"), encoding="utf-8", newline="").read()
        if DP.sha256_text(page) != DP.PATCHED_DASHBOARD_SHA256:
            raise BuildError("staged dashboard is not the reviewed presentation page")
        extras = _extras(staged, cdir, d)
        extras["hpUkpn"] = hp_ukpn
        progress("long-term trackers: annual 31 March anchors (EV, Heat Pump) and DFES 2026 rooftop PV bands to 2050")
        from data_manager import review_forecasts as RF
        lt = {"years": RF.YEARS, "fy": [RF.fy_label(y) for y in RF.YEARS], "ev": {}, "hp": {}}
        for lvl, geo_col in (("dno", "DNO"), ("la", "LAD22CD"), ("laep", "LAEP")):
            lt["ev"][lvl] = RF.annual_anchors(files[f"{INT}/monthly_forecast_{lvl}.csv"], geo_col, "EV_Type")
            lt["hp"][lvl] = RF.annual_anchors(files[f"{INT}/hp_monthly_forecast_{lvl}.csv"], geo_col, "building_block_id")
        RF.add_total(lt["ev"]["dno"])
        RF.add_total(lt["hp"]["dno"])
        # UKPN Total DFES heat pumps: the workbook's network-level totals (Review v1.2 convention); NESO lines stay DNO sums
        lt["hp"]["dno"]["UKPN Total"]["dfes"] = {bb: [ctrl["network"][bb][y] for y in RF.YEARS] for bb in HP_PARAM_BB.values()}
        for la in extras["hpNoSeries"]["la"]:            # no DFES 2026 heat pump series: left out, never shown as zero
            lt["hp"]["la"].get(la, {}).pop("dfes", None)
        sp = man["dfes"]["Solar PV"]
        if not os.path.exists(sp["path"]) or _sha_file(sp["path"]) != sp["sha256"]:
            raise BuildError("the DFES 2026 rooftop PV workbook is missing or differs from the one the sealed candidate used")
        lt["solar"], solar_info = RF.solar_annual(sp["path"], st.geo, cache_dir=os.path.join(REPO, "review_build", "cache"), sha=sp["sha256"])
        for lvl_ in lt["solar"].values():          # Review v1.9 (S5, approved 2026-12-10): the DFES <= 4 kW band only; 4-150 kW not embedded
            for g_ in lvl_.values():
                g_.pop("b4150", None)
        extras["lt"] = lt
        # installed position at 31 March 2026 (DFES 31 March 2025 stock, UKPN Total network-level, + FY 2025/26 installations) and the later-FY
        # DFES opening diagnostic (hp_later_fy_dfes_openings.csv). Candidates spanning several financial years carry one DFES opening per
        # year: only the 31 March 2025 one is used. (Since 2026-12-15 no sensitivity is anchored to it.)
        hp_base, hp_later = hp_baselines({lvl: (pd.read_csv(io.BytesIO(files[f"{INT}/hp_actuals_{lvl}.csv"]), dtype={geo_col: str}), geo_col)
                                          for lvl, geo_col in (("dno", "DNO"), ("la", "LAD22CD"), ("laep", "LAEP"))})
        hp_base["dno"]["UKPN Total"] = {"opening": hp_ukpn["opening"], "fy_installs": sum(hp_base["dno"][d]["fy_installs"] for d in ("EPN", "LPN", "SPN"))}
        for fy_rec in (hp_later.get("dno", {}).get("EPN") or []):     # UKPN Total: network-level DFES stock at the same 31 March
            y = int(fy_rec["anchor_date"][:4]) - 1
            parts = [next((r for r in hp_later["dno"].get(d, []) if r["fy"] == fy_rec["fy"]), None) for d in ("EPN", "LPN", "SPN")]
            inst = None if any(p is None or p["review_position"] is None for p in parts) else \
                sum(p["review_position"] - hp_base["dno"][d]["opening"] for p, d in zip(parts, ("EPN", "LPN", "SPN")))
            dfes_n = sum(ctrl["network"][bb][y] for bb in HP_PARAM_BB.values())
            pos = None if inst is None else hp_ukpn["opening"] + inst
            hp_later["dno"].setdefault("UKPN Total", []).append({"fy": fy_rec["fy"], "anchor_date": fy_rec["anchor_date"], "dfes_opening": dfes_n,
                                                                 "review_position": pos, "dfes_minus_review": None if pos is None else dfes_n - pos, "used": False})
        # ED3 submitted sensitivities (approved by user 2026-12-15; EV option (a), extended 2026-12-15 to every BEV class with only the cars
        # scaled; heat pump UKPN Total = LSOA sum): DFES 2026 Holistic Transition LSOA values x the supplied yearly factors, summed to every
        # level; build-blocking QA in RF.ed3_sensitivities and RF.check_ev_dfes_line
        progress("ED3 sensitivities: DFES 2026 Holistic Transition LSOA values x supplied yearly factors (heat pumps + hybrids; BEV cars scaled, other BEV and PHEV as DFES)")
        fac_path, prov_path = os.path.join(REPO, RF.ED3_FACTORS_FILE), os.path.join(REPO, RF.ED3_PROVENANCE_FILE)
        for p_ in (fac_path, prov_path):
            if not os.path.exists(p_):
                raise BuildError(f"ED3 sensitivity input missing: {os.path.relpath(p_, REPO)}")
        cache_ = os.path.join(REPO, "review_build", "cache")
        try:
            factors = RF.load_ed3_factors(fac_path)
            hp_l, hp_scope = RF.dfes_lsoa_annual(hp_info["path"], RF.HP_ED3_SHEET, RF.HP_ED3_PARAMS, cache_dir=cache_, sha=hp_info["sha256"])
            ev_l, ev_sources = RF.ev_dfes_lsoa(REPO, cache_dir=cache_, sha_of=_sha_file)
            extras["sens"], sens_qa = RF.ed3_sensitivities(hp_l, ev_l, factors, st.geo, hp_no_series_la=extras["hpNoSeries"]["la"])
            sens_qa["ev"]["dashboard_dfes_line"] = RF.check_ev_dfes_line(extras["sens"]["ev"], lt["ev"])
        except RF.SensitivityError as e:
            raise BuildError(f"ED3 sensitivity: {e}")
        if any(_sha_file(os.path.join(REPO, s_["workbook"])) != s_["sha256"] for s_ in ev_sources) or _sha_file(hp_info["path"]) != hp_info["sha256"]:
            raise BuildError("a DFES workbook changed while the ED3 sensitivity was computed")
        # v1.7 (approved 2026-12-08): common DFES 31 March 2025 baseline and forecast-accuracy figures, from the embedded files
        progress("forecast accuracy (HT / HTB rebased to the DFES 31 March 2025 value; EV actual published; cards and LAEP overview)")
        from data_manager import review_accuracy as RA
        from data_manager import review_status as RS_
        ev_latest = RS_.detect_cutoffs(lambda rel: files.get(rel)).get("ev_actual")
        hp_latest = RS_.detect_cutoffs(lambda rel: files.get(rel)).get("hp_actual")      # user decision 2026-12-17 (D)
        # v1.10 (approved by user 2026-12-17): LAEP LSOA-list consistency (one authoritative LSOA -> LAEP list for actuals and forecasts);
        # LAEPs whose lists differ, or cannot be confirmed, are left out of the overview counts
        progress("LAEP geography: actuals and forecasts re-aggregated on the authoritative LSOA -> LAEP list")
        from data_manager import review_laep_geo as LG
        c1p = (split_man.get("inputs") or {}).get("c1_lsoa") or {}
        if not c1p.get("path") or not os.path.exists(c1p["path"]) or _sha_file(c1p["path"]) != c1p.get("sha256"):
            raise BuildError("LAEP geography check: the C1 LSOA output of the EV body-type split is missing or changed")
        geo_lookup = os.path.join(REPO, *LG.GEOGRAPHY_LOOKUP.split("/"))
        laep_geo = LG.check(st.geo, files_pre_ev, files, extras["sens"], lt, c1p["path"], split_dir, geography_lookup_path=geo_lookup,
                            neso=LG.neso_paths(REPO), cache_dir=os.path.join(REPO, "review_build", "cache"), latest=ev_latest)
        laep_geo["inputs"] = {"geography_lookup": {"path": LG.GEOGRAPHY_LOOKUP, "sha256": _sha_file(geo_lookup)},
                              "c1_lsoa": {"path": c1p["path"], "sha256": c1p["sha256"]}}
        # user decision 2026-12-17 (A): LAEP accuracy over the LSOAs where DFES, HT and HTB all have forecast data
        laep_cmp = None
        nvals, _ = LG.neso_lsoa_values(LG.neso_paths(REPO), os.path.join(REPO, "review_build", "cache")) if LG.neso_paths(REPO) else (None, None)
        if nvals is not None:
            ev_t_ = ev_latest if ev_latest and ev_latest > RA.T_MAIN else RA.T_MAIN
            ev_per = sorted({RA.T0, RA.T_MAIN, ev_t_} | {x for x in RA.march_bracket(ev_t_)})
            hp_t_ = hp_latest if hp_latest and hp_latest > RA.T_MAIN else RA.T_MAIN
            hp_per = sorted({RA.T0, RA.T_MAIN, hp_t_} | {x for x in RA.march_bracket(hp_t_)})
            laep_cmp = LG.comparable_inputs(st.geo, files, c1p["path"], split_dir, ev_l, hp_l, nvals, os.path.join(d, "hp_opening_lsoa.csv"),
                                            ev_per, hp_per)
        extras["acc"] = RA.build(files, hp_ukpn, os.path.join(REPO, "lookups", "LA-LAEP lookup.csv"), ev_latest=ev_latest, excluded=laep_geo["excluded"],
                                 laep_comparable=laep_cmp, coverage_text_override=RA.COVERAGE_TEXT_USER, hp_latest=hp_latest)
        bad_rep = {f"{t}:{lp}": r["reproduced_max_rel_diff"] for t, rs in (extras["acc"].get("laep_comparable") or {}).items() for lp, r in rs.items()
                   if r["reproduced_max_rel_diff"] is not None and r["reproduced_max_rel_diff"] > 1e-9}
        if bad_rep:
            raise BuildError(f"LAEP comparable-LSOA recomputation does not reproduce the embedded LAEP accuracy where every LSOA has forecast data: {bad_rep}")
        if laep_cmp:
            laep_geo["comparable"] = {t: {lp: {k: v for k, v in r.items()} for lp, r in rs.items()} for t, rs in laep_cmp["info"].items()}
        extras["acc"]["laep_geo"] = {"status": laep_geo["status"], "excluded": laep_geo["excluded"], "neso": laep_geo["neso"]["state"],
                                     "uncovered": {r["laep"]: {"lsoas": len(r.get("neso_uncovered_lsoas_ev") or []), "of": r["authoritative_lsoas"],
                                                               "ev_share": r.get("neso_uncovered_ev_actual_share"), "hp_lsoas": len(r.get("neso_uncovered_lsoas_hp") or []),
                                                               "hp_share": r.get("neso_uncovered_hp_installs_share")}
                                                   for r in laep_geo["rows"] if r.get("neso_uncovered_lsoas_ev") or r.get("neso_uncovered_lsoas_hp")}}
        if extras["acc"]["coverage"]["las"] != sum(1 for l in st.geo.ukpn_lads if st.geo.lad_laep.get(l)):
            raise BuildError("LAEP coverage: the LA-LAEP lookup count differs from the UKPN LAs with an LAEP")
        lt_info = {"years": [RF.YEARS[0], RF.YEARS[-1]], "final_fy": RF.fy_label(RF.YEARS[-1]), "solar_lsoas": solar_info["lsoas"],
                   "ed3_sensitivity": {
                       "approved": "user 2026-12-15 (EV option (a), extended 2026-12-15: BEV = f_eff x DFES BEV cars + DFES other BEV classes; "
                                   "PHEV as DFES; heat pump UKPN Total = LSOA sum)", "years": [RF.ED3_YEARS[0], RF.ED3_YEARS[-1]],
                       "months": list(RF.ED3_MONTHS), "factors_file": {"path": RF.ED3_FACTORS_FILE.replace(os.sep, "/"), "sha256": _sha_file(fac_path)},
                       "provenance_file": {"path": RF.ED3_PROVENANCE_FILE.replace(os.sep, "/"), "sha256": _sha_file(prov_path)},
                       "sources": {"hp": dict(hp_scope, workbook=hp_info["path"], sha256=hp_info["sha256"], building_blocks=RF.HP_ED3_PARAMS),
                                   "ev": {"sheets": ev_sources, "scaled_class": RF.EV_SCALED_KEY,
                                          "composition_ref": "integration_runner/dashboard_integration/anchors.py:116-122; config.py:66-76"}},
                       "tolerances": {"hp_ukpn_rel": RF.HP_ED3_TOL, "ev_ukpn_rel": RF.EV_ED3_TOL, "ev_f_eff_guard": RF.EV_ED3_GUARD,
                                      "ev_composition_abs": RF.EV_COMPOSITION_TOL},
                       "qa": sens_qa, "geographies": {k: {lvl: len(v) for lvl, v in extras["sens"][k].items()} for k in ("hp", "ev")}},
                   "geographies": {k: {lvl: len(v) for lvl, v in lt[k].items()} for k in ("ev", "hp", "solar")}}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if {r: _sha_file(os.path.join(REPO, r)) for r in live_before} != live_before:
        raise BuildError("a live file changed during the build")
    progress("embedding data")
    pub_files, sanitised = public_files(files)          # publication safety (Sentinel PUB-1 / PUB-2): embedded JSON copies only
    emb = {rel: base64.b64encode(gzip.compress(b, 9, mtime=0)).decode("ascii") for rel, b in pub_files.items()}
    now_utc = dt.datetime.now(dt.timezone.utc)
    built = now_utc.strftime("%Y-%m-%d %H:%M UTC")
    built_uk = uk_date(now_utc)
    ev_meta = json.load(open(os.path.join(REPO, INT, "metadata.json"), encoding="utf-8"))
    smmt = json.loads(files[f"{INT}/smmt_nowcast_manifest.json"])
    periods = pd.read_csv(os.path.join(d, "periods.csv"))
    prov = periods[periods.status == "PROVISIONAL"]
    cper = pd.read_csv(os.path.join(cdir, "periods.csv"))
    smmt_last = smmt.get("latest_nowcast_month")
    from data_manager import review_status as RS
    cutoffs = RS.detect_cutoffs(lambda rel: files.get(rel))
    las = list(st.geo.ukpn_lads)
    cutoffs["zapmap_listed"] = cman["zapmap"]["latest_added"][:7]
    nowcast_shown = ev_rep["nowcast"].get("state") == "adjusted"
    # provenance for analysts (build manifest / documents); the page itself carries no ids, seals or method versions
    sources_rows = [["Build", f"{built}; produced by the LCT Data Manager; the live repository dashboard.html is unchanged"],
                    ["EV (vehicles)", f"C1 actuals to {ev_meta.get('latest_actual_period')} (live release files) EXCLUDING BUSES AND HGVs: EV body-type "
                                      f"split {ev_split} (seal {split_man['seal_sha256'][:16]}; DfT VEH0142 shares); SMMT provisional nowcast "
                                      f"{smmt.get('candidate_id')} (baseline {smmt.get('baseline_period')}, to {smmt.get('latest_nowcast_month')}; "
                                      + (f"sealed nowcast candidate, seal {smmt_info['seal_sha256'][:16]}, QA {smmt_info['qa']}, embedded instead of the "
                                         f"live nowcast files {smmt_info['live_nowcast_not_used']['candidate_id']} (to "
                                         f"{smmt_info['live_nowcast_not_used']['latest_nowcast_month']}); " if smmt_info["source"] == "candidate"
                                         else ("live nowcast files: selected explicitly; " if smmt_live_explicit
                                               else "live nowcast files: no valid SMMT nowcast candidate selected; "))
                                      + ("buses and HGVs of the baseline period subtracted, held flat" if nowcast_shown
                                         else "not shown: unchanged") + "); DFES / UKPN forecasts as published"],
                    ["Heat Pump / Solar PV", f"sealed candidate {mcs_candidate} (seal {man['seal_sha256'][:16]}, QA {man['qa']['passed']}/{man['qa']['total']}); "
                                             f"MCS sources to {man['months'][-1]}; LCT Register vintage {man['lct_register']['latest_modified']}; DFES 2026 HolisticTransition"],
                    ["Heat Pump / Solar provisional months", "; ".join(f"{r.period} ({r.flags})" for r in prov.itertuples())],
                    ["Heat Pump FY 2025/26", HP_FY_PROVISIONAL],
                    ["Solar PV", "installations of 4 kW or less: MCS (Total Installed Capacity, kW) + LCT Register Connected additions "
                                 f"(Generation_Rating, kW) {SOLAR_DEDUP_TEXT}; one series in kW; DFES <=4 kW band is a reference only "
                                 "(approved by user 2026-12-10)"],
                    ["EV Chargers", f"charger candidate {charger_candidate} (seal {cman['seal_sha256'][:16]}); LCT Register vintage {cman['lct_register']['vintage']}; "
                                    f"ZapMap snapshot {cman['zapmap']['latest_added'][:10]} (first-listing dates, not installation dates)"],
                    ["EV Charger provisional months", "; ".join(f"{r.period} ({r.flags})" for r in cper[cper.status == "PROVISIONAL"].itertuples())],
                    ["Not shown", "LSOA-level extra series (public chargers, Solar PV MCS / LCT Register split) - LSOA view shows the main series only"]]
    # viewer wording of the provisional months (approved presentation change 2026-12-14): only months the page shows (from April 2025)
    shown_from = BASE_FY[0]
    prov_txt = lambda ps: (f"Provisional: figures for {month_ranges([p for p in ps if p >= shown_from])} may change (data quality)."
                           if any(p >= shown_from for p in ps) else "")
    nc_months = [p for p in (smmt.get("nowcast_months") or []) if p > (smmt.get("baseline_period") or "")] if nowcast_shown else []
    meta = {"built_at": built, "zapmap_snapshot": cman["zapmap"]["latest_added"][:10], "cutoffs": cutoffs,
            "laep_coverage": "Coverage: " + extras["acc"]["coverage"]["text"],   # user-supplied wording (2026-12-17)
            "ukpn_las": len(las), "laep_las": sum(1 for l in las if st.geo.lad_laep.get(l)),
            "header": {"title": PAGE_TITLE, "updated": long_date(built_uk), "latest": latest_data_line(cutoffs, nowcast_shown)},
            "text": RA.plain_text(extras["acc"]),
            "provisional_text": {"Heat Pump": prov_txt(list(prov.period)), "Solar PV": prov_txt(list(prov.period)),
                                 "EV Chargers": prov_txt(list(cper[cper.status == "PROVISIONAL"].period)),
                                 "EV Vehicles": (f"Provisional: the monthly estimates for {month_ranges(nc_months)} are not final figures."
                                                 if nc_months else "")},
            "ev_exclusion": {"note": EX.NOTE, "display_note": "Buses and lorries are excluded.", "excluded": list(EX.EXCLUDED),
                             "nowcast": ev_rep["nowcast"].get("state"), "expected": EX.page_expected(ev_review),
                             # analyst-only label (Sentinel P3 F4, 2026-12-17): the pre-exclusion nowcast comes from the SMMT nowcast
                             # source of this build (a sealed candidate or the live nowcast files), so it is not called "live"
                             "nowcast_source": smmt_info["source"],
                             "live": {a_: {f_: {"actual": v_["actual"], "nowcast_source": v_["nowcast"]} for f_, v_ in fs_.items()}
                                      for a_, fs_ in ev_live.items()},
                             "anchor_period": EX.ANCHOR_PERIOD, "anchor_dfes": ev_dfes}}
    page = _transform(page, json.dumps(emb), json.dumps(extras, separators=(",", ":")), meta, vendor_dir)
    os.makedirs(out_dir, exist_ok=True)
    out_name = output_name(built_uk)
    html = os.path.join(out_dir, out_name)
    with open(html, "w", encoding="utf-8", newline="") as f:
        f.write(page)
    manifest = {"version": REVIEW_VERSION, "ukpn_las": meta["ukpn_las"], "laep_las": meta["laep_las"], "built_at": built,
                "produced_by": "LCT Data Manager (data_manager.review_build) into this new folder; the live repository dashboard.html, "
                               "project/output_processed/**, release pins and candidates are unchanged (hashes in live_inputs_sha256, re-checked after the build)",
                "page": {"title": PAGE_TITLE, "updated": meta["header"]["updated"], "latest_data": meta["header"]["latest"],
                         "presentation": "viewer edition (approved presentation change, user 2026-12-14): no test banner, no internal ids or method "
                                         "names on the page; figures identical to the review presentation"},
                "sources_and_vintages": sources_rows,
                "command": f"python -m data_manager.review_build --out {os.path.relpath(out_dir, REPO)} "
                                              f"--mcs-candidate {mcs_candidate} --charger-candidate {charger_candidate} --ev-split {ev_split}"
                           + (f" --smmt-candidate {smmt_candidate}" if smmt_candidate else " --smmt-candidate LIVE" if smmt_live_explicit else ""),
                "smmt_nowcast": {**smmt_info, "exclusion": ev_rep["nowcast"].get("state")},
                "mcs_candidate": {"id": mcs_candidate, "seal_sha256": man["seal_sha256"], "data_sha256": man["data_sha256"],
                                  "method_sha256": man["method_sha256"], "qa": man["qa"]},
                "charger_candidate": {"id": charger_candidate, "seal_sha256": cman["seal_sha256"], "data_sha256": cman["data_sha256"], "qa": cman["qa"]},
                "ev_bodytype": {"split_id": ev_split, "seal_sha256": split_man["seal_sha256"], "dir": split_dir, "qa": split_man["qa"],
                                "c1_lsoa_sha256": split_man["inputs"]["c1_lsoa"]["sha256"], "c1_release": split_man.get("c1_release"),
                                "veh0142": {k: (split_man.get("veh0142") or {}).get(k) for k in ("source", "label", "quarter", "sha256", "latest_quarter")},
                                "carried_forward_periods": split_man.get("carried_forward_periods"), "note": EX.NOTE,
                                "excluded_body_types": list(EX.EXCLUDED), "report": ev_rep,
                                "qa_summary": EX.qa_summary(split_dir, split_man), "source": EX.source_text(split_man),
                                "network_anchor": {"period": EX.ANCHOR_PERIOD, "method": "page opening point at Network level = the DFES "
                                                   "31 March 2025 stock as published (not reduced; user decision 2026-12-03). " + EX.ANCHOR_NOTE,
                                                   "dfes": ev_dfes}},
                "comparison_ev_rows_dropped": cmp_drop,
                "pre_ev_exclusion_sha256": pre_ev,
                "live_inputs_sha256": live_before, "embedded_files_sha256": {r: _sha(b) for r, b in pub_files.items()},
                "embedded_uncompressed_bytes": sum(len(b) for b in pub_files.values()),
                "publication_sanitised": {"note": "embedded JSON copies made publication-safe (Sentinel PUB-1 / PUB-2, 2026-12-18): absolute "
                                                  "paths reduced to file names; internal ids, seals and method hashes the page does not use "
                                                  "removed (the ids and seals are recorded elsewhere in this manifest)", "files": sanitised},
                "dashboard_source_sha256": DP.SOURCE_DASHBOARD_SHA256, "presentation_patch_sha256": DP.PATCHED_DASHBOARD_SHA256,
                "vendor": {n: {"file": f, "sha256": s} for n, (f, s, _) in VENDOR.items()},
                "output": {"file": out_name, "bytes": os.path.getsize(html), "sha256": _sha_file(html)},
                "solar_reference_filled": rep["solar_reference"], "month_modes": rep["modes"],
                "hp_forecast_interpolation": {"method": "linear, 12 equal monthly steps between 31 March anchors (review build); live files use "
                                                        "elapsed-day interpolation", "files": interp}}
    pd.DataFrame(control_qa).to_csv(os.path.join(out_dir, "hp_dfes_control_qa.csv"), index=False, lineterminator="\n")
    manifest["hp_dfes_controls"] = {
        "source": {"workbook": hp_info["path"], "sha256": hp_info["sha256"], "sheet": "QC report",
                   "rows": f"Licence Area UKPN, {HP_CONTROL_SCENARIO}, 'Network-level (unrounded)'"},
        "applied_to": "UKPN Total DFES lines (domestic Lct_BB005 and hybrid Lct_BB006, interpolated separately, 12 equal monthly steps) and the "
                      "UKPN Total 31 March 2025 stock; EPN / LPN / SPN, LA and LAEP keep the source-modelled (LSOA) values (no licence-area "
                      "totals exist in the source); nothing redistributed or imputed",
        "network_level": {bb: {str(y): v for y, v in ctrl["network"][bb].items()} for bb in HP_PARAM_BB.values()},
        "opening_2025_03_31": hp_ukpn["opening"], "qa_table": "hp_dfes_control_qa.csv"}
    manifest["hp_no_series_areas"] = extras["hpNoSeries"]
    manifest["hp_later_fy_dfes_openings"] = {
        "note": "Diagnostic only, not used: the candidate's later financial years carry the DFES stock at 31 March of their first year as "
                "dfes_opening_stock. The review keeps one continuous installed position anchored at the DFES 31 March 2025 stock "
                "(+ every installation since April 2025) and never re-anchors to a later DFES value. review_position = that position at "
                "the same date (None when a month is missing).",
        "dno": hp_later.get("dno", {}),
        "la_laep_geographies": {lvl: len(hp_later.get(lvl, {})) for lvl in ("la", "laep")},
        "la_laep_file": "hp_later_fy_dfes_openings.csv"}
    pd.DataFrame([dict(level=lvl, geography=g, **r) for lvl, gs in hp_later.items() for g, rs in gs.items() for r in rs],
                 columns=["level", "geography", "fy", "anchor_date", "dfes_opening", "review_position", "dfes_minus_review", "used"]
                 ).to_csv(os.path.join(out_dir, "hp_later_fy_dfes_openings.csv"), index=False, lineterminator="\n")
    manifest["cutoffs"] = cutoffs
    manifest["long_term_and_sensitivities"] = lt_info
    acc = extras["acc"]
    manifest["accuracy"] = {
        "approved": "stakeholder feedback, user 2026-12-08 (Review v1.7): common DFES 31 March 2025 baseline; accuracy cards; LAEP overview. "
                    "EV option B, user 2026-12-10 (Review v1.8): EV actual = published C1 after 31 March 2025 (start = DFES 31 March 2025). "
                    "Review v1.8.1 fixes F1-F4, user 2026-12-10: zero / missing DFES 31 March 2025 value = no DFES baseline; C1 - DFES wording",
        "method": "HT / HTB: rebased(t) = DFES(t0) + (series(t) - series(t0)), t0 = 2025-03, same geography and type; EV actual and SMMT nowcast "
                  "as published (excl. buses / HGVs; the line starts at DFES(t0); c1_minus_dfes0 = C1(t0) - DFES(t0) reported, not added); DFES as "
                  "published; DFES(t0) missing or zero = no DFES baseline (not compared, not in the area-split scaling); "
                  "pct = (actual - forecast) / forecast * 100; see data_manager/review_accuracy.py",
        "ev_c1_minus_dfes0_network": {g: acc["ev"]["dno"][g]["Total"].get("c1_minus_dfes0") for g in ("UKPN Total", "EPN", "LPN", "SPN")},
        "no_dfes_baseline": {tech: {lvl: sorted(f"{g}|{ty}|{e.get('baseline')}" for g, ts in acc[tech].get(lvl, {}).items() for ty, e in ts.items()
                                                if e.get("status") == "no_dfes_baseline") for lvl in ("dno", "la", "laep")} for tech in ("ev", "hp")},
        "constants": {k: v for k, v in acc["constants"].items() if k != "key"}, "key": acc["constants"]["key"], "coverage": acc["coverage"],
        "network": {tech: {g: {"dfes0": acc[tech]["dno"][g]["Total"].get("dfes0"), "at": acc[tech]["dno"][g]["Total"].get("at")}
                           for g in ("UKPN Total", "EPN", "LPN", "SPN")} for tech in ("ev", "hp")},
        "overview": {tech: {k: v for k, v in acc["overview"][tech].items() if k != "rows"} for tech in ("ev", "hp")}}
    # v1.10 (approved by user 2026-12-17): EV headline date, estimate card, monthly net change, LAEP LSOA-list consistency
    manifest["accuracy"]["v1_10"] = {
        "approved": "dashboard updates, user 2026-12-17 (Review v1.10)",
        "ev_headline_date": acc["constants"]["ev_t"], "ev_interpolation": {k: acc["constants"][k] for k in ("ev_interp_anchors", "ev_interp_rule", "ev_interp_check")},
        "hp_date": acc["constants"]["hp_t"],
        "ev_estimate_network": {g: (acc["ev_estimate"].get("dno", {}).get(g) or {}).get("Total") for g in ("UKPN Total", "EPN", "LPN", "SPN")},
        "ev_monthly_rule": "each DfT quarter's change split equally over its months (first quarter from the DFES 31 March 2025 value); "
                           "months after the latest DfT quarter = estimate(month) - previous month (review_accuracy.ev_monthly_change)"}
    LG.table(laep_geo).to_csv(os.path.join(out_dir, "laep_lsoa_consistency.csv"), index=False, lineterminator="\n")
    manifest["laep_geography"] = {k: v for k, v in laep_geo.items() if k != "rows"}
    manifest["laep_geography"]["file"] = "laep_lsoa_consistency.csv"
    manifest["laep_geography"]["rows"] = [{k: v for k, v in r.items() if not isinstance(v, list)} for r in laep_geo["rows"]]
    json.dump(manifest, open(os.path.join(out_dir, "build_manifest.json"), "w", encoding="utf-8"), indent=1, default=str)
    with open(os.path.join(out_dir, ".gitignore"), "w", encoding="utf-8") as f:
        f.write("# offline review build output: not committed\n*\n")
    return manifest


def main(argv=None):
    """Explicit candidate / split ids, or (if omitted) the newest QA-passed candidates built from the current inputs and the newest
    valid EV body-type split; either way the selection must pass review_status.validate_selection (sealed, intact, QA-passed,
    current) before anything is built."""
    import argparse
    from data_manager import review_status as RS
    from data_manager.mcs.store import Store
    ap = argparse.ArgumentParser(description="Build the offline four-technology review dashboard (never touches live files)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--mcs-candidate", default=None, help="default: the newest MCS candidate built from the current inputs")
    ap.add_argument("--charger-candidate", default=None, help="default: the newest charger candidate built from the current files")
    ap.add_argument("--ev-split", default=None, help="EV body-type split (EVBT-...) whose buses and HGVs are excluded from EV actuals; "
                                                     "default: the newest valid split of the C1 release in force")
    ap.add_argument("--c1-workspace", default=None, help="C1 workspace holding the EV body-type splits (default LCT_C1_WORKSPACE / c1_candidates)")
    ap.add_argument("--smmt-candidate", default=None, help="SMMT nowcast candidate (SMMT-...) embedded instead of the live nowcast files; default: "
                                                           "the newest valid candidate whose baseline is the latest C1 actual, else the live nowcast files; "
                                                           "LIVE = the live nowcast files, explicitly")
    ap.add_argument("--workspace")
    ap.add_argument("--vendor")
    a = ap.parse_args(argv)
    store = Store(root=a.workspace or os.path.join(REPO, "lct_sources"))
    mcs_id, chg_id, split_id = a.mcs_candidate, a.charger_candidate, a.ev_split
    try:
        if not (mcs_id and chg_id):
            new_mcs, new_chg = RS.newest_current(store, REPO)
            mcs_id, chg_id = mcs_id or new_mcs, chg_id or new_chg
            if not (mcs_id and chg_id):
                raise RS.SelectionError("no current " + " or ".join(n for n, x in (("MCS", mcs_id), ("charger", chg_id)) if not x)
                                        + " candidate: build one, or pass --mcs-candidate / --charger-candidate")
            print(f"using the newest current candidates: {mcs_id}, {chg_id}", file=sys.stderr)
        if not split_id:
            split_id = RS.newest_valid_split(a.c1_workspace)
            if not split_id:
                raise RS.SelectionError("no valid EV body-type split of the C1 release in force: build one on /c1-refresh "
                                        "(python -m data_manager.ev_bodytype build), or pass --ev-split")
            print(f"using the newest valid EV body-type split: {split_id}", file=sys.stderr)
        sel = RS.validate_selection(mcs_id, chg_id, store, REPO, ev_split=split_id, c1_workspace=a.c1_workspace, smmt_candidate=a.smmt_candidate)
    except RS.SelectionError as e:
        print(f"refused: {e}", file=sys.stderr)
        sys.exit(2)
    smmt_sel = sel.get("smmt") or {}
    if not a.smmt_candidate:
        print("SMMT nowcast: " + (f"using the newest valid candidate {smmt_sel['id']}" if smmt_sel.get("id") else f"using the {RS.SMMT_LIVE_FALLBACK}"),
              file=sys.stderr)
    m = build(os.path.abspath(a.out), mcs_id, chg_id, store.root, a.vendor, ev_split=split_id, c1_workspace=a.c1_workspace,
              smmt_candidate=RS.smmt_build_arg(smmt_sel))
    print(json.dumps({k: m.get(k) for k in ("built_at", "output", "mcs_candidate", "charger_candidate", "ev_bodytype", "smmt_nowcast")}, indent=1, default=str))


if __name__ == "__main__":
    main()

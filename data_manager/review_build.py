"""
Four-technology OFFLINE REVIEW build (Phase 21): a standalone dashboard_review.html for internal stakeholder review.
NOT a publication: it never writes to the live dashboard, published files, pins or release state.

  python -m data_manager.review_build --out review_build/<name> [--mcs-candidate MCSC-...] [--charger-candidate EVCC-...]
                                      [--ev-split EVBT-...] [--c1-workspace <dir>]
  (omitted ids default to the newest candidates built from the current inputs and the newest valid EV body-type split of
  the C1 release in force; the selection is always checked by review_status.validate_selection and refused, exit code 2,
  if missing, tampered, failed-QA or stale)

Data (all embedded, gzip + base64, served to the page's own fetch() calls by an offline shim):
  EV            live C1 actuals and the current SMMT nowcast WITHOUT BUSES AND HGVs (approved 2026-12-03, review builds only):
                review value = live value - (Buses + HGV) of the selected EV body-type split (data_manager.ev_bodytype) at the same
                period / geography / fuel; the nowcast months subtract the latest actual period's Buses + HGV (held flat);
                data_manager.review_ev_exclusion. Forecasts (DFES / NESO) and metadata are byte copies.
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
BANNER_TEXT = "INTERNAL UKPN TEST BUILD — NOT LIVE"
REVIEW_VERSION = "Review v1.9.1"   # v1.9 (approved by user 2026-12-10): Solar PV <= 4 kW, MCS + LCT additions, kW, DFES <= 4 kW band only;
# v1.9.1 (approved by user 2026-12-14, option b): Solar PV fallback b - LCT records that are a postcode / date / capacity (Policy B
# POSSIBLE) match to an MCS solar record with an unusable MPAN are MCS duplicates, one-to-one (data_manager.mcs.connection.FALLBACK_RULE)
SOLAR_DEDUP_TEXT = ("whose MPAN has no MCS solar record, and that are not a postcode, date and capacity match (one-to-one) to an MCS solar "
                    "record with an unusable MPAN (approved by user 2026-12-14)")
# D4 (approved by user 2026-12-08): FY 2025/26 heat pump figures are labelled PROVISIONAL (page note, KPI, sources table, docs)
HP_FY_PROVISIONAL = ("PROVISIONAL: FY 2025/26 heat pump additions may change as later MCS months confirm LCT Register records as MCS "
                     "duplicates.")


class BuildError(RuntimeError):
    pass


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _sha_file(p):
    return _sha(open(p, "rb").read())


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
<style>/* review build: phone-width readability */
@media (max-width: 640px) { .geography-buttons { flex-wrap: wrap; gap: 6px; } #reviewBanner { font-size: 13px !important; padding: 8px 10px !important; }
  #reviewNote { font-size: 12px !important; } }
/* v1.7: tabs, accuracy cards, overview tables */
.review-tab { padding: 8px 16px; border: 1px solid #667eea; background: #fff; color: #667eea; border-radius: 4px; cursor: pointer; font-weight: 600; }
.review-tab.active { background: #667eea; color: #fff; }
.review-acc-sub { display: block; font-size: 12px; color: #666; margin-top: 3px; line-height: 1.35; }
.review-ov table { border-collapse: collapse; font-size: 12px; margin: 6px 0 14px; }
.review-ov th, .review-ov td { padding: 3px 7px; border-bottom: 1px solid #e6e6e6; text-align: right; white-space: nowrap; }
.review-ov th { background: #f1f3f9; position: sticky; top: 0; }
.review-ov td:first-child, .review-ov th:first-child { text-align: left; }
.review-ov tr.review-excluded td { color: #999; background: #f4f4f4; font-style: italic; }
.review-ov .review-box { background: #fff8e1; border: 1px solid #f0c36d; border-radius: 4px; padding: 8px 12px; font-size: 12.5px; line-height: 1.45; margin: 8px 0 14px; }
</style>
<script>
/* REVIEW BUILD: offline data shim. Every file the dashboard fetches is embedded (gzip + base64) and served from memory,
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
  if (b64 === undefined) return new Response('', { status: 404, statusText: 'not embedded in review build' });
  const bin = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
  const stream = new Blob([bin]).stream().pipeThrough(new DecompressionStream('gzip'));
  const text = await new Response(stream).text();
  return new Response(text, { status: 200, headers: { 'Content-Type': 'text/plain' } });
};
</script>
"""

BANNER = r"""
<div id="reviewBanner" style="position:sticky;top:0;z-index:9999;background:#b00020;color:#fff;padding:10px 16px;font-weight:700;letter-spacing:.5px;text-align:center;font-size:16px">
  __BANNER__ · __VERSION__
  <div style="font-weight:400;font-size:12px;margin-top:4px">Built __BUILT__ · approved internal distribution only (licensed source data and small-area counts) ·
    <a href="#" onclick="document.getElementById('reviewVintages').open=!document.getElementById('reviewVintages').open;return false" style="color:#fff;text-decoration:underline">sources, vintages and how to review</a></div>
  <div style="font-weight:400;font-size:11px;margin-top:3px;opacity:.95">__VINT__</div>
  <div id="reviewLoadState" style="font-weight:400;font-size:11px;margin-top:2px;opacity:.9"></div>
</div>
<details id="reviewVintages" style="margin:8px 16px;padding:8px 12px;background:#fff8e1;border:1px solid #f0c36d;border-radius:4px;font-size:13px">
  <summary style="cursor:pointer;font-weight:600">Sources, vintages, provisional periods and how to review</summary>
  <div style="margin:6px 0 8px"><strong>How to review:</strong> pick a technology, then Network, Local Authority, LAEP or LSOA (review only). Read the grey
    "About these figures" note under the KPI cards: it says what each number counts. Hover a chart for values; legend entries state units and coverage.
    Record comments in REVIEW_CHECKLIST.md. Nothing here is published or approved.</div>
  <div id="reviewVintagesBody"></div>
</details>
"""

REVIEW_JS = r"""
        // ---------------- REVIEW BUILD additions (separate series; nothing is summed across units or populations)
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
                    out.push({ x: xs, y: col('pub_dev'), name: 'Public charge-point DEVICES first listed on ZapMap (not installation dates)', type: 'bar', marker: { color: 'rgba(33,150,243,0.45)' } });
                    out.push({ x: xs, y: col('pub_conn'), name: 'Public CONNECTORS first listed on ZapMap', type: 'scatter', mode: 'lines', line: { color: '#1565c0', width: 1.5, dash: 'dot' } });
                    out.push({ x: xs, y: col('nondom_n'), name: 'Charger notifications, non-domestic or unknown property (separate)', type: 'scatter', mode: 'lines+markers', line: { color: '#9e9e9e', width: 1.5 } });
                    out.push({ x: xs, y: col('v2g_n'), name: 'V2G (bidirectional) charger notifications (separate)', type: 'scatter', mode: 'markers', marker: { color: '#6a1b9a', size: 6 } });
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
            t.hovertemplate = `<b>Actual (≤4 kW)</b> %{y:,.1f} kW${kind === 'monthly' ? '' : ' (cumulative since 1 April 2025)'}<br>MCS: %{customdata[0]} installations, %{customdata[1]} kW`
                + `<br>LCT Register additions: %{customdata[2]} installations, %{customdata[3]} kW<br><span style="font-size:10px">${reviewEsc(t.name || '')}</span><extra></extra>`;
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
                        else { k.value = reviewFySum(rows, 'actual_install_count', REVIEW_BASE_FY, end).toLocaleString(); k.unit = `${reviewFyLabel(REVIEW_BASE_FY, end)} (MCS + LCT Register) · PROVISIONAL`; fy = k.value; }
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
                    if (k.label === 'FY Installations') { k.label = 'Solar PV Installations (≤4 kW)'; k.value = reviewFySum(rows, 'actual_install_count', REVIEW_BASE_FY, end).toLocaleString(); k.unit = `installations, ${lab} (MCS + LCT Register additions)`; }
                    if (k.label === 'Solar PV Capacity Added') { k.value = ((+fyLast.actual_cumulative_kw || 0) / 1000).toLocaleString(undefined, {maximumFractionDigits: 1}); k.unit = `MW, installations of 4 kW or less, ${lab}`; }
                    if (k.label === 'DFES ≤4 kW Band (reference)') { k.value = fyLast.dfes_cumulative_benchmark ? (fyLast.dfes_cumulative_benchmark / 1000).toLocaleString(undefined, {maximumFractionDigits: 1}) : '—'; k.unit = `MW, ${lab}; reference only, not compared`; }
                    if (k.label === 'Composition') {
                        if (r) { k.value = `MCS ${Math.round(sum('mcs_n')).toLocaleString()} · LCT ${Math.round(sum('lct_n')).toLocaleString()}`; k.unit = `installations ≤4 kW, ${lab}: MCS ${mw(sum('mcs_kw'))} MW, LCT Register additions ${mw(sum('lct_kw'))} MW`; }
                        else { k.value = '—'; k.unit = 'MCS / LCT Register split shown at Network, LA and LAEP levels'; }
                    }
                });
                reviewLaterFys(end).forEach(y => kpis.push({ label: `${reviewFyName(y)} to Date`, value: reviewFySum(rows, 'actual_install_count', y, end).toLocaleString(),
                    unit: `installations ≤4 kW (MCS + LCT Register additions), ${(reviewFySum(rows, 'actual_total_kw', y, end) / 1000).toLocaleString(undefined, {maximumFractionDigits: 1})} MW, ${reviewFyLabel(y, end)}` }));
            }
            if (currentTech === 'EV Chargers') {
                const end = reviewCutoff('EV Chargers'), rows = filteredRows.filter(d => !end || d.period <= end).sort((a, b) => a.period.localeCompare(b.period)), lab = reviewFyLabel(REVIEW_BASE_FY, end);
                kpis.forEach(k => {
                    if (k.label === 'Domestic Charger Notifications (FY)') { k.value = reviewFySum(rows, 'actual_install_count', REVIEW_BASE_FY, end).toLocaleString(); k.unit = `${lab} · Connected, deduplicated (LCT Register); not verified unique devices`; }
                    if (k.label === 'Charger Ratings (sum)') { k.value = (reviewFySum(rows, 'actual_total_kw', REVIEW_BASE_FY, end) / 1000).toLocaleString(undefined, {maximumFractionDigits: 1}); k.unit = `MW, sum of domestic charger ratings, ${lab} (not demand)`; }
                });
                reviewLaterFys(end).forEach(y => kpis.push({ label: `${reviewFyName(y)} to Date`, value: reviewFySum(rows, 'actual_install_count', y, end).toLocaleString(),
                    unit: `domestic charger notifications, ${(reviewFySum(rows, 'actual_total_kw', y, end) / 1000).toLocaleString(undefined, {maximumFractionDigits: 1})} MW ratings, ${reviewFyLabel(y, end)}` }));
                const [lvl, g] = reviewGeoKey();
                const s = lvl && __REVIEW_X.evcSnap[lvl] ? __REVIEW_X.evcSnap[lvl][g] : null;
                kpis.push({ label: 'Public Devices (ZapMap)', value: s ? s.devices.toLocaleString() : '—', unit: s ? `${s.locations.toLocaleString()} locations · ${s.evses.toLocaleString()} EVSEs · ${s.connectors.toLocaleString()} connectors · listed at ${__REVIEW_META.zapmap_snapshot}` : 'not available at this level' });
            }
        }
        const REVIEW_HP_PROVISIONAL = 'PROVISIONAL: FY 2025/26 heat pump additions may change as later MCS months confirm LCT Register records as MCS duplicates.';   // D4, approved 2026-12-08
        const REVIEW_NOTES = {
            'EV Vehicles': 'Vehicles: licensed plug-in vehicle STOCK (C1 actuals, quarterly). The SMMT nowcast is a provisional monthly estimate of stock built from new registrations, not observed stock. Forecast lines are stock trajectories.',
            'Heat Pump': 'Heat pumps: domestic heat pump installations from MCS plus LCT Register records not confirmed as duplicates (repeat notifications with the same meter, date and rating counted once; LCT records imported from MCS not counted). ' + REVIEW_HP_PROVISIONAL + ' Heat Pump forecasts use DFES 2026 model outputs. Local disaggregations may differ from licence-area totals due to source modelling and geographic coverage.',
            'Solar PV': 'Solar PV: installations of 4 kW or less only — MCS-certified installations (Total Installed Capacity, kW) plus LCT Register Connected installations (Generation_Rating, kW) whose meter (MPAN) has no MCS solar record in any month, excluding postcode, date and capacity matches (one-to-one) to MCS solar records with unusable MPANs; installations above 4 kW or without a recorded capacity are excluded. MCS and LCT Register capacities are both kW and are added into one series (hover a point for the split). The DFES 2026 ≤4 kW rooftop band is a reference only; no percentage of DFES is shown.',
            'EV Chargers': 'EV chargers: domestic charger NOTIFICATIONS (LCT Register, Connected; property type Domestic, or blank with a charger rating of 7.6 kW or less or no rating; repeat notifications with the same meter, date and rating counted once; not verified unique devices). kW is the sum of charger ratings, not demand. Public charging is ZapMap locations, devices, EVSEs and connectors listed at the 31 January 2026 snapshot; monthly public values are FIRST LISTED, not installed, and months after the snapshot are blank. No DFES charger forecast exists.' };
        function reviewNote() {
            const el = document.getElementById('reviewNote'); if (!el) return;
            const m = __REVIEW_META, extra = [];
            if (currentTech === 'EV Vehicles' && m.ev_exclusion) extra.push(m.ev_exclusion.note, m.ev_exclusion.source);
            const prov = (m.provisional || {})[currentTech];
            if (prov) extra.push(`Provisional months: ${prov}.`);
            if (currentGeographyLevel === 'LAEP') extra.push(`LAEP coverage: ${__REVIEW_X.acc.coverage.text} LAEP figures are not compared with UKPN totals.`);
            if (['EV Vehicles', 'Heat Pump'].includes(currentTech) && currentGeographyLevel !== 'LSOA')
                extra.push(reviewBasis === 'rebased' ? __REVIEW_X.acc.constants.rebase_note : 'Charts show HT and HTB AS PUBLISHED (not rebased); the accuracy cards and the LAEP overview always use HT and HTB rebased to the DFES 31 March 2025 value.');
            if (currentTech === 'EV Vehicles' && currentGeographyLevel !== 'LSOA' && window.__reviewRebase) extra.push(reviewEvNote(window.__reviewRebase));   // v1.8 option B
            if (currentTech === 'Heat Pump' && currentGeographyLevel !== 'LSOA')
                extra.push('Heat pump accuracy: the actual = DFES 31 March 2025 stock + provisional FY 2025/26 installations (Policy B), so the comparison is effectively FY installations against forecast additions (cards also show actual additions ÷ forecast additions).');
            if (currentGeographyLevel === 'LSOA') extra.push(currentTech === 'EV Vehicles' ? 'EV vehicle data are not available at LSOA in this build (the published C1 release is LA / LAEP / network level).'
                                                           : 'LSOA view (review only): main series only; public charging lines and the Solar PV MCS / LCT Register split are shown at Network, LA and LAEP levels.');
            el.innerHTML = `<strong>About these figures.</strong> ${REVIEW_NOTES[currentTech] || ''} ${extra.join(' ')}`;
        }
        // ---------------- REVIEW v1.4: sensitivity overlays on the existing charts (values from data_manager/review_forecasts.py)
        const REVIEW_SENS_END = '2033-03';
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
        function reviewHpSens() {   // {months, at, U (summed uptake for the selected type), base (combined view only)} or null
            const e = reviewPick(__REVIEW_X.sens, 'hp'); if (!e) return null;
            const types = reviewTypes(); if (types.some(t => !e.uptake[t])) return null;
            const M = __REVIEW_X.sens.hpMonths;
            return { M, at: reviewIndex(M), U: M.map((_, i) => types.reduce((a, t) => a + e.uptake[t][i], 0)), base: currentHpSubtype === 'Total' ? e.base : null, entry: e };
        }
        function reviewHpOverlay(kind, periods, xs) {
            const h = reviewShowSens && currentTech === 'Heat Pump' ? reviewHpSens() : null; if (!h) return [];
            const cov = reviewHpCoverage(), sty = { color: '#6a1b9a', width: 2.5, dash: 'dashdot' };
            if (kind === 'monthly') {
                const name = `ED3 submitted sensitivity — 45% of DFES annual additions — ${cov}` + (currentHpSubtype === 'Total' ? '' : ' (uptake only)');
                if (!periods.some(p => h.at[p] > 0)) return [];   // the chart ends before the sensitivity's first month (April 2026)
                return [{ x: xs, y: periods.map(p => h.at[p] > 0 ? h.U[h.at[p]] - h.U[h.at[p] - 1] : null), name, type: 'scatter', mode: 'lines', line: sty, _sens: true, _fc: true,
                          customdata: periods.map(reviewFyOf), hovertemplate: `%{x} · FY %{customdata}<br>%{y:,.1f} heat pumps in the month<br>ED3 submitted sensitivity: 45% of DFES annual additions, actual-based 31 March 2026 baseline<extra>Sensitivity</extra>` }];
            }
            if (h.base == null) return [];   // no cumulative line without a valid baseline (domestic / hybrid views, areas without an opening)
            const ys = periods.map(p => h.at[p] != null ? h.base + h.U[h.at[p]] : null);
            if (ys.every(v => v == null)) return [];
            const anchorOnly = ys.filter(v => v != null).length === 1;
            return [{ x: xs, y: ys, name: anchorOnly ? 'ED3 submitted sensitivity anchor — estimated installed stock at 31 March 2026 (full sensitivity path in the ED3 submitted sensitivity chart)'
                                                      : 'ED3 submitted sensitivity — 45% of DFES annual additions — installed stock from the estimated 31 March 2026 position',
                      type: 'scatter', mode: anchorOnly ? 'markers' : 'lines+markers', line: sty, marker: { symbol: 'diamond', size: 10, color: '#6a1b9a' }, _sens: true, _fc: true, customdata: periods.map(reviewFyOf),
                      hovertemplate: `%{x} · FY %{customdata}<br>%{y:,.0f} heat pumps (estimated installed stock path)<br>ED3 submitted sensitivity anchored to the estimated installed stock at 31 March 2026, future additions 45% of DFES<extra>Sensitivity</extra>` }];
        }
        function reviewEvBoundaries(b) {   // the chart's own quarter boundaries (not extended): the overlay uses the same ones
            window.__reviewEvBoundaries = b.slice();
            return b;
        }
        function reviewEvSens(traces, kind, series) {
            if (!reviewShowSens || currentTech !== 'EV Vehicles' || !series) return;
            const e = reviewPick(__REVIEW_X.sens, 'evm'), types = reviewTypes(); if (!e || types.some(t => !e[t])) return;
            const M = __REVIEW_X.sens.evMonths.filter(p => p <= series.windowEnd), at = reviewIndex(M), S = M.map((_, i) => types.reduce((a, t) => a + e[t][i], 0));   // clipped to the chart's period
            const name = `ED3 submitted sensitivity — two-year DFES uptake delay — ${reviewCov()} (DFES-based)`;
            const tip = 'ED3 submitted sensitivity: zero uptake in FY 2025/26 and FY 2026/27, then the original DFES annual additions delayed by two years; DFES 31 March 2025 baseline (not C1 / SMMT)';
            if (kind === 'quarterly') {
                const b = (window.__reviewEvBoundaries || []).filter(p => at[p] != null);
                const pts = b.slice(1).map((p, i) => ({ period: p, value: S[at[p]] - S[at[b[i]]] }));
                traces.push(evTrace(pts, name, { type: 'bar', marker: { color: 'rgba(106,27,154,0.55)', line: { color: '#6a1b9a', width: 1 } }, _sens: true,
                    customdata: pts.map(q => reviewFyOf(q.period)), hovertemplate: `%{x|%b %Y} · FY %{customdata}<br>%{y:,.0f} vehicles in the quarter<br>${tip}<extra>Sensitivity</extra>` }));
                return;
            }
            const pts = M.map((p, i) => ({ period: p, value: kind === 'cumulative' ? S[i] - S[0] : S[i] }));
            traces.push(evTrace(pts, name, { type: 'scatter', mode: 'lines', line: { color: '#6a1b9a', width: 2.5, dash: 'dashdot' }, _sens: true,
                customdata: M.map(reviewFyOf), hovertemplate: `%{x|%b %Y} · FY %{customdata}<br>%{y:,.0f} vehicles (${kind === 'cumulative' ? 'net additions since March 2025' : 'stock'})<br>${tip}<extra>Sensitivity</extra>` }));
        }
        function reviewSensCaveats() {
            const has = id => ((document.getElementById(id) || {}).data || []).some(t => t._sens);
            const add = (id, t) => { const el = document.getElementById(id); if (el) el.textContent += t; };
            const end = reviewCutoff(currentTech);
            if (end && currentTech !== 'EV Vehicles' && currentGeographyLevel !== 'LSOA') {
                const t = ` Shown to ${reviewMonthName(end)}, the latest actual month in the data.`;
                add('monthlyCaveat', t); add('stockCaveat', t);
            }
            if (!reviewShowSens) return;
            if (currentTech === 'Heat Pump' && (has('monthlyChart') || has('stockChart'))) {
                const t = currentHpSubtype === 'Total'
                    ? ' ED3 submitted sensitivity (purple): not a DFES scenario — anchored to the estimated installed Heat Pump stock at 31 March 2026 (DFES 31 March 2025 stock plus installations in FY 2025/26; not a stock census), with future annual additions at 45% of DFES spread evenly over 12 months. This chart stops at the latest actual month; the full sensitivity to March 2033 is in the ED3 submitted sensitivity chart below.'
                    : ' ED3 submitted sensitivity (purple): 45% of this type\'s DFES annual additions, uptake only (installations are not split by heat pump type); clipped to the latest actual month; see the ED3 submitted sensitivity chart below.';
                add('monthlyCaveat', t); add('stockCaveat', t);
            } else if (currentTech === 'EV Vehicles' && (has('stockChart') || has('evCumulativeChart'))) {
                const t = ' ED3 submitted sensitivity (purple): not a DFES scenario — zero uptake in FY 2025/26 and FY 2026/27 from the DFES 31 March 2025 stock, then the original DFES annual additions delayed by two years; DFES-based (it starts at the common DFES 31 March 2025 baseline). Clipped to the period shown here; the full sensitivity to March 2033 is in the ED3 submitted sensitivity chart below.';
                add('evCumulativeCaveat', t); add('monthlyCaveat', t); add('stockCaveat', t);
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
                    note = 'DFES 2026 Holistic Transition installed rooftop PV capacity at 31 March of each financial year, ≤4 kW size band only (reference; Review v1.9). Annual source values as published: not interpolated, extended or recalibrated to actuals. Final year FY ' + L.fy[L.fy.length - 1] + '.';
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
                    note = `Cumulative ${unit} at 31 March of each financial year (source year Y = 31 March Y+1), annual source values as published: not interpolated, extended or recalibrated to actuals or nowcasts. Final year FY ${L.fy[L.fy.length - 1]}.`;
                    const lab = { dfes: 'DFES 2026 Holistic Transition', neso_ht: 'HT — Holistic Transition with LAEP, pre-tRESP', neso_htb: 'HTB — Holistic Transition before LAEP and tRESP' };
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
                }
            }
            if (traces.length) Plotly.newPlot('reviewLtChart', traces, layout(yTitle), { responsive: true });
            document.getElementById('reviewLtChart').style.display = traces.length ? 'block' : 'none';
            ltNote.textContent = out.ltMsg || note;
            out.lt = traces.map(t => ({ name: t.name, series: t._series, x: t.x, y: t.y }));
            // ---- sensitivity (DFES 2026 Holistic Transition only; separate chart so it is not mistaken for a DFES scenario)
            const isEv = currentTech === 'EV Vehicles', isHp = currentTech === 'Heat Pump';
            sec.style.display = (isEv || isHp) ? 'block' : 'none';
            if (isEv || isHp) {
                const kind = isEv ? 'ev' : 'hp', first = isEv ? 2024 : 2025, last = 2032, unit = isEv ? 'vehicles' : 'heat pumps';
                document.getElementById('reviewSensTitle').textContent = out.sensTitle = isEv ? 'ED3 submitted sensitivity — EV (two-year delay) to 2032/33' : 'ED3 submitted sensitivity — Heat Pump (45% of DFES additions) to 2032/33';
                const desc = isEv
                    ? 'ED3 submitted sensitivity — EV two-year delay in uptake (the EV sensitivity submitted for ED3; not a DFES scenario). How it is calculated: no additional EVs in FY 2025/26 and FY 2026/27 (stock held at the DFES 2026 Holistic Transition value at 31 March 2025); from FY 2027/28 the original DFES annual additions resume, delayed by exactly two years (BEV and PHEV separately). Ends FY 2032/33. No C1 actuals or SMMT nowcast are used.'
                    : 'ED3 submitted sensitivity — Heat Pump at 45% of DFES annual additions (the heat pump sensitivity submitted for ED3; not a DFES scenario). How it is calculated: starts from the estimated installed Heat Pump stock at 31 March 2026 (DFES 31 March 2025 stock plus installations in FY 2025/26, the installed-position value; not a stock census); each later year adds 45% of the DFES 2026 Holistic Transition annual additions. Ends FY 2032/33.';
                const r = reviewPick(L, kind), types = reviewTypes(), h = isHp ? reviewHpSens() : null;
                const i0 = L.years.indexOf(first), n = last - first + 1;
                const orig = r && r.dfes ? (reviewSum(r.dfes, types) || []).slice(i0, i0 + n) : null;
                const prevOrig = r && r.dfes ? (reviewSum(r.dfes, types) || [])[i0 - 1] : null;
                const marchIdx = h ? L.years.slice(i0, i0 + n).map(y => h.at[`${y + 1}-03`]) : null;
                const upAnnual = h ? marchIdx.map(i => h.U[i]) : null;              // cumulative uptake since 31 March 2026, same values as the overlays
                const sens = isEv ? (reviewPick(S, 'ev') ? reviewSum(reviewPick(S, 'ev'), types) : null) : (h && h.base != null ? upAnnual.map(u => h.base + u) : null);
                const uptakeOnly = isHp && currentHpSubtype !== 'Total' && !!h;
                if (out.ltMsg && !/switched off/.test(out.ltMsg)) out.sensMsg = out.ltMsg;
                else if (!orig || orig.some(v => v == null)) out.sensMsg = 'No complete DFES 2026 series for this area.';
                else if (isHp && !h) out.sensMsg = 'No complete DFES 2026 series for this area.';
                else if (isHp && !uptakeOnly && h.base == null) out.sensMsg = 'No estimated installed stock at 31 March 2026 for this area (no DFES 31 March 2025 stock), so no sensitivity stock is shown.';
                else if (!uptakeOnly && (!sens || sens.length !== n)) out.sensMsg = 'No complete DFES 2026 series for this area.';
                out.uptakeOnly = uptakeOnly;
                const typeNote = uptakeOnly ? ' Cumulative sensitivity stock is shown for Total Heat Pumps only: installations are not split by heat pump type, so no starting stock is allocated to this type. The table shows 45% of this type\'s DFES annual uptake.' : '';
                document.getElementById('reviewSensNote').textContent = desc + typeNote + (out.sensMsg ? ' ' + out.sensMsg : '');
                document.getElementById('reviewSensChart').style.display = out.sensMsg ? 'none' : 'block';
                if (!out.sensMsg) {
                    const fy = L.fy.slice(i0, i0 + n), cov = reviewCov();
                    const oAdd = orig.map((v, i) => i === 0 ? (prevOrig == null ? null : v - prevOrig) : v - orig[i - 1]);
                    const sAdd = isHp ? upAnnual.map((u, i) => i === 0 ? null : u - upAnnual[i - 1]) : sens.map((v, i) => i === 0 ? null : v - sens[i - 1]);
                    const base = isHp ? 'actual-based estimated installed stock at 31 March 2026' : 'DFES stock at 31 March 2025';
                    const cd = fy.map((_, i) => [reviewN(oAdd[i]), i === 0 ? `start: ${base}` : reviewN(sAdd[i]), reviewN(orig[i]), sens ? reviewN(sens[i]) : 'uptake only']);
                    const ht = `FY %{x}<br>Original DFES stock: %{customdata[2]} · annual addition %{customdata[0]}<br>Sensitivity stock: %{customdata[3]} · annual addition %{customdata[1]}<extra>%{fullData.name}</extra>`;
                    const sname = isEv ? `ED3 submitted sensitivity — two-year delay — ${cov}` : `ED3 submitted sensitivity — 45% of DFES annual additions from the estimated 31 March 2026 installed stock — ${cov}`;
                    const tr = [{ x: fy, y: orig, name: `Original DFES 2026 Holistic Transition — ${cov}`, type: 'scatter', mode: 'lines+markers', line: { color: '#FF9800', width: 2, dash: 'dash' }, customdata: cd, hovertemplate: ht }];
                    if (sens) tr.push({ x: fy, y: sens, name: sname, type: 'scatter', mode: 'lines+markers', line: { color: '#6a1b9a', width: 3 }, customdata: cd, hovertemplate: ht });
                    const lay = layout(isEv ? 'Vehicle stock' : 'Installed heat pumps (stock)');
                    if (isEv) {
                        lay.shapes = [{ type: 'rect', xref: 'x', yref: 'paper', x0: 0, x1: 2, y0: 0, y1: 1, fillcolor: 'rgba(158,158,158,0.18)', line: { width: 0 } }];
                        lay.annotations = [{ x: 1, y: 0.98, xref: 'x', yref: 'paper', yanchor: 'top', showarrow: false, text: 'No additional EVs (FY 2025/26 – 2026/27)', font: { size: 11, color: '#555' } }];
                        lay.margin.t = 30;
                    }
                    Plotly.newPlot('reviewSensChart', tr, lay, { responsive: true });
                    out.sens = tr.map(t => ({ name: t.name, x: t.x, y: t.y }));
                    out.table = fy.map((f, i) => ({ fy: f, orig: orig[i], origAdd: oAdd[i], sensAdd: sAdd[i], sens: sens ? sens[i] : null }));
                    const cell = 'padding:3px 8px;text-align:right;border-bottom:1px solid #eee;white-space:nowrap';
                    const rows = [['Original DFES stock', orig], ['Original annual addition', oAdd], [uptakeOnly ? 'Sensitivity annual addition (uptake only)' : 'Sensitivity annual addition', sAdd]]
                        .concat(sens ? [['Sensitivity stock', sens], ['Sensitivity minus original', sens.map((v, i) => v - orig[i])]] : []);
                    document.getElementById('reviewSensTable').innerHTML = `<table style="border-collapse:collapse;font-size:12px"><thead><tr><th style="${cell};text-align:left">FY (${unit}, 31 March)</th>${fy.map(f => `<th style="${cell}">${f}</th>`).join('')}</tr></thead><tbody>`
                        + rows.map(([lab, arr]) => `<tr><td style="${cell};text-align:left;font-weight:600">${lab}</td>${arr.map((v, i) => `<td style="${cell}">${/Sensitivity annual addition/.test(lab) && i === 0 ? 'start' : reviewN(v)}</td>`).join('')}</tr>`).join('') + '</tbody></table>';
                }
            }
            window.__reviewLt = out;
        }
        const reviewUpdateChartsBase = updateCharts;
        function reviewEvCaveat() {   // review builds: EV actuals exclude buses and HGVs (note on every EV chart)
            const x = __REVIEW_META.ev_exclusion; if (!x || currentTech !== 'EV Vehicles') return;
            ['evCumulativeCaveat', 'monthlyCaveat', 'stockCaveat'].forEach(id => { const el = document.getElementById(id);
                if (el && !el.textContent.includes(x.note)) el.textContent = x.note + ' ' + el.textContent; });
        }
        updateCharts = function () {
            reviewUpdateChartsBase();
            try { reviewEvCaveat(); reviewSensCaveats(); reviewLongTerm(); } catch (e) { window.__reviewErrors.push('reviewLongTerm: ' + e.message); }
        };
        // loaders run once even when a background preload and a click overlap (no duplicate selector entries)
        const reviewOnce = f => { let p = null; return function () { return p || (p = f.apply(this, arguments)); }; };
        loadLaData = reviewOnce(loadLaData); loadLaepData = reviewOnce(loadLaepData); loadLsoaData = reviewOnce(loadLsoaData);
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
        function reviewVintages() {
            const m = __REVIEW_META, el = document.getElementById('reviewVintagesBody'); if (!el) return;
            const row = (k, v) => `<tr><td style="padding:2px 8px;vertical-align:top;font-weight:600">${k}</td><td style="padding:2px 8px">${v}</td></tr>`;
            el.innerHTML = '<table>' + m.rows.map(r => row(r[0], r[1])).join('') + '</table>';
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
            [/^SMMT/, 'SMMT nowcast', 'smmt'],
            [/^(ED3|Sensitivity|Two-year delayed)/i, 'ED3 sensitivity', 'sens'],
            [/≤4 kW band/, 'DFES 2026 ≤4 kW (ref.)', null],
            [/^(Original )?DFES/, 'DFES 2026', 'dfes'],
            [/Holistic Transition Basic|^HTB\b/, 'HTB', 'htb'],
            [/Holistic Transition|^HT\b/, 'HT', 'ht'],
            [/^Estimated (EV stock|cumulative net stock additions|quarterly net stock change)$/, 'Actual', 'actual'],
            [/^(Installed position|Domestic heat pump installations)/, 'Actual', 'actual'],
            [/^Solar PV ≤4 kW/, 'Actual (≤4 kW)', 'actual'],
            [/^Domestic charger notifications/, 'Actual (domestic)', 'actual'],
            [/DEVICES first listed|devices first listed/i, 'Public devices', null],
            [/CONNECTORS first listed/, 'Public connectors', null],
            [/non-domestic/i, 'Non-domestic / unknown', null],
            [/^V2G/, 'V2G', null]];
        function reviewShort(name) {
            const n = String(name || '');
            for (const [re, s, k] of REVIEW_SHORT) if (re.test(n)) return [s, k];
            return [n.length > 32 ? n.split(/ \(| — /)[0].slice(0, 32) : n, null];
        }
        const REVIEW_CHARTS = ['monthlyChart', 'stockChart', 'evCumulativeChart', 'reviewLtChart', 'reviewSensChart'];
        const reviewEsc = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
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
                const [short, key] = t._sens ? ['ED3 sensitivity', 'sens'] : reviewShort(long);
                const c = Object.assign({}, t, { name: short, _long: long, _key: key });
                if (!c.hovertemplate) {
                    const ints = (c.y || []).every(v => v == null || Math.abs(v - Math.round(v)) < 1e-9);
                    const reb = rebased && ['ht', 'htb'].includes(key) ? ' · rebased to the DFES 31 March 2025 value' : '';
                    const desc = (key ? REVIEW_KEY[key] : long) + reb + (key && long !== short ? `<br><i>${reviewEsc(long)}</i>` : '');
                    const raw = reb && rawOk ? reviewRawCustom(c.x, filteredData, key) : null;   // stock chart: the HT / HTB value as published next to the rebased one
                    // v1.8: EV actual = published C1; the hover names the DFES start and (v1.8.1) the C1 - DFES difference in the first quarter
                    const evn = !raw && key === 'actual' && currentTech === 'EV Vehicles' && currentGeographyLevel !== 'LSOA' && rb && ['stockChart', 'evCumulativeChart', 'monthlyChart'].includes(chartId)
                        ? reviewEvActualHover(c.x, rb, chartId) : null;
                    if (raw) c.customdata = raw; else if (evn) c.customdata = evn;
                    c.hovertemplate = `<b>${reviewEsc(short)}</b> %{y:,.${ints ? 0 : 1}f}${raw ? ' (rebased) · as published %{customdata}' : evn ? ' · %{customdata}' : ''}<br><span style="font-size:10px">${desc}</span><extra></extra>`;
                } else c.hovertemplate = c.hovertemplate.replace('<extra>Sensitivity</extra>', '<extra>ED3 sensitivity</extra>');
                return c;
            });
            const L = Object.assign({}, layout || {});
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
                if (currentTech === 'EV Vehicles' && currentGeographyLevel !== 'LSOA' && ['stockChart', 'monthlyChart', 'evCumulativeChart'].includes(key)) {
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
            if (rows.length && currentGeographyLevel !== 'LSOA') return 'No published C1 EV stock for this selection (nothing is shown as zero)';
            return reviewEvEmptyBase(rows);
        };
        // hover text per point of the EV actual (stock, cumulative, quarterly charts): the DFES start and (v1.8.1, F2) the C1 - DFES difference
        function reviewEvFirstQ(c1d) {   // F2 wording: the sign says whether the first-quarter step is larger (+) or smaller (−) than C1 growth alone
            return c1d == null ? 'C1 − DFES difference at 31 March 2025 not available (no C1 value at 31 March 2025)'
                               : `first-quarter change includes the C1 − DFES difference at 31 March 2025 (${reviewSigned(c1d)})`;
        }
        function reviewEvActualHover(xs, rb, chart) {
            const P = 'published C1 (excl. buses/HGVs)';
            if (rb && rb.noBaseline) return Array.from(xs || []).map(() => P);
            const c1d = rb && rb.c1d != null ? reviewSigned(rb.c1d) : null;
            const inc = reviewEvFirstQ(rb ? rb.c1d : null);
            const N = v => v == null ? '—' : Math.round(v).toLocaleString('en-GB');
            return Array.from(xs || []).map(x => {
                const p = String(x).slice(0, 7);
                if (chart === 'monthlyChart') return p === '2025-06' ? inc : 'change between published C1 quarters';
                if (p === '2025-03') return chart === 'stockChart' ? `DFES 31 Mar 2025 start (C1 published then: ${N(rb && rb.a0)}; C1 − DFES ${c1d || 'not available'})` : 'start: DFES 31 Mar 2025';
                if (chart === 'evCumulativeChart') return `published C1 − DFES 31 Mar 2025; ${inc}`;
                return p === '2025-06' ? `${P}; ${inc}` : P;
            });
        }
        function reviewEvStepAnnotation(trace, c1d) {   // marks the June 2025 step of the EV actual
            if (!trace || c1d == null) return null;
            const xs = Array.from(trace.x || []), i = xs.findIndex(x => String(x).slice(0, 7) === '2025-06');
            if (i < 0 || trace.y[i] == null) return null;
            return { x: xs[i], y: trace.y[i], xref: 'x', yref: 'y', text: `first-quarter change includes the C1 − DFES<br>difference at 31 March 2025 (${reviewSigned(c1d)})`, showarrow: true, arrowhead: 2,
                     ax: 60, ay: -40, align: 'left', font: { size: 11, color: '#6a1b9a' }, bgcolor: 'rgba(255,255,255,0.9)', bordercolor: '#9C27B0', borderwidth: 1 };
        }
        function reviewEvC1Text(rb) { return rb && rb.c1d != null ? reviewSigned(rb.c1d) : 'not available: no C1 value at 31 March 2025'; }
        function reviewEvNote(rb) {   // the approved wording with this geography's C1 - DFES value (v1.8.1)
            const C = REVIEW_ACC.constants;
            if (!rb || rb.noBaseline) return C.ev_no_dfes_note;
            const t = C.ev_note.replace('{c1_minus_dfes}', reviewEvC1Text(rb));
            return rb.applied ? t : t.replace('forecasts HT and HTB are rebased to DFES at 31 March 2025.', C.ev_note_ht_published);
        }
        function reviewRebaseCaveats() {
            const rb = window.__reviewRebase;
            if (!rb || !['EV Vehicles', 'Heat Pump'].includes(currentTech) || currentGeographyLevel === 'LSOA') return;
            const N = v => v == null ? '—' : Math.round(v).toLocaleString();
            const C = REVIEW_ACC.constants, ev = currentTech === 'EV Vehicles';
            const ids = ev ? ['evCumulativeCaveat', 'monthlyCaveat', 'stockCaveat'] : ['monthlyCaveat', 'stockCaveat'];
            const edit = (id, f) => { const el = document.getElementById(id); if (el) el.textContent = f(el.textContent); };
            let lead;
            if (ev) {
                const ht = !rb.applied ? 'HT and HTB are shown as published (not rebased); the accuracy cards and the LAEP overview use HT and HTB rebased to the DFES 31 March 2025 value.'
                         : rb.noBaseline ? '' : `${C.rebase_note} Common start: DFES ${N(rb.dfes0)} at 31 March 2025 (HT / HTB as published then: ${N(rb.ht0)} / ${N(rb.htb0)}).`;
                lead = `${reviewEvNote(rb)}${rb.noBaseline ? '' : ` C1 as published at 31 March 2025: ${N(rb.a0)}; DFES ${N(rb.dfes0)}; C1 − DFES ${reviewEvC1Text(rb)}. The SMMT nowcast is as published.`}${ht ? ' ' + ht : ''}`;
            }
            else if (!rb.applied) lead = 'As published: every series at its own published level (not rebased); the accuracy cards and the LAEP overview use the rebased values.';
            else if (rb.noBaseline) lead = `No DFES baseline (31 March 2025${rb.dfes0 === 0 ? ': the DFES value is zero' : ''}) for this area: HT and HTB are not rebased and not plotted (never shown as zero).`;
            else lead = `${C.rebase_note} Common start: DFES ${N(rb.dfes0)} at 31 March 2025. HT and HTB add their own growth since 31 March 2025 (as published then: ${N(rb.ht0)} / ${N(rb.htb0)}); DFES, the ED3 sensitivity and the installed position (DFES 31 March 2025 stock + installations) are unchanged.`;
            ids.forEach(id => edit(id, t => {
                if (ev) {
                    // v1.8.1: the no-31-March-2025-point sentence first (the generic replacement below would otherwise break its match)
                    t = t.replace('All points, including March 2025, are calculated quarter-end EV stock estimates. DFES and UKPN lines are independent monthly interpolated stock trajectories and are not rebased to actuals.',
                                  'There is no 31 March 2025 point: the line starts at the first published C1 quarter-end estimate. No line is rebased to actuals.')
                         .replace("the selected network area's DFES stock", "the selected area's DFES stock")
                         .replace('DFES and UKPN lines are independent monthly interpolated stock trajectories and are not rebased to actuals.',
                                  rb.applied ? 'DFES is as published; HT and HTB are rebased to the DFES 31 March 2025 value (no line is rebased to actuals).' : 'DFES, HT and HTB are as published (no line is rebased to actuals).')
                         .replace('The estimated series uses calculated EV stock estimates for every quarter, including 31 March 2025, so it shows actual-to-actual estimated growth.',
                                  'Without a DFES 31 March 2025 start the estimated series has no cumulative line.')
                         .replace('starting from the calculated 31 March 2025 stock.', 'starting from the first published C1 quarter.');
                    if (id !== 'stockCaveat' && !rb.noBaseline) t = C.ev_growth_note.replace('{c1_minus_dfes}', reviewEvC1Text(rb)) + ' ' + t;
                } else if (rb.applied && !rb.noBaseline) {
                    t = t.replace('are independent interpolated stock trajectories and are not rebased to actuals', 'are interpolated stock trajectories; HT and HTB are rebased to the DFES 31 March 2025 stock (no line is rebased to actuals)')
                         .replace('and are not rebased to actuals.', '(the same changes as published: rebasing shifts a line, not its monthly changes).');
                }
                return lead + ' ' + t;
            }));
        }
        // ---- A3: selector labels and tooltips (series definitions); EV / HP use the same short names as the legends
        const reviewApplyTechBase = applyTechControls;
        applyTechControls = function () {
            reviewApplyTechBase();
            const set = (id, text, title) => { const inp = document.getElementById(id); if (!inp) return; const lab = inp.closest('label'); if (!lab) return; lab.title = title;
                const sp = lab.querySelector('span'); if (sp) sp.textContent = text; else if (lab.lastChild && lab.lastChild.nodeType === 3) lab.lastChild.textContent = ' ' + text; };
            set('showActual', 'Actual', REVIEW_KEY.actual); set('showDfes', 'DFES 2026', REVIEW_KEY.dfes); set('showNesoHt', 'HT', REVIEW_KEY.ht);
            set('showNesoHtb', 'HTB', REVIEW_KEY.htb); set('showSmmt', 'SMMT nowcast', REVIEW_KEY.smmt); set('showSens', 'ED3 sensitivity', REVIEW_KEY.sens);
            const b = document.getElementById('reviewBasisLabel'); if (b) b.style.display = ['EV Vehicles', 'Heat Pump'].includes(currentTech) ? '' : 'none';
        };
        // ---- A1: visible series key
        function reviewKeyPanel() {
            const el = document.getElementById('reviewKey'); if (!el) return;
            const K = REVIEW_KEY, ev = currentTech === 'EV Vehicles', hp = currentTech === 'Heat Pump';
            const items = ev ? ['actual', 'dfes', 'ht', 'htb', 'smmt', 'sens'] : hp ? ['actual', 'dfes', 'ht', 'htb', 'sens'] : ['actual'];
            const extra = currentTech === 'Solar PV' ? 'Actual (≤4 kW): Solar PV installations of 4 kW or less, MCS plus LCT Register additions, capacity in kW (hover for the MCS / LCT Register split). DFES 2026 ≤4 kW (ref.): the DFES rooftop ≤4 kW capacity band (kW) — reference only. No HT / HTB for Solar PV and no accuracy metrics.'
                        : currentTech === 'EV Chargers' ? 'Axis "Count": Actual (domestic) = domestic charger notifications; Public devices / Public connectors = ZapMap first listings (not installation dates); Non-domestic / unknown and V2G = charger notifications. No DFES charger forecast exists, so no accuracy metrics.' : '';
            const basis = (ev || hp) && currentGeographyLevel !== 'LSOA'
                ? `<div style="margin-top:4px"><em>${reviewBasis === 'rebased' ? REVIEW_ACC.constants.rebase_note : 'HT and HTB shown as published (not rebased).'}${ev && window.__reviewRebase ? ' ' + reviewEsc(reviewEvNote(window.__reviewRebase)) : ''}</em></div>` : '';
            el.innerHTML = '<strong>Series key</strong> <span style="color:#666">(legend names are short; hover a line for its full description)</span><ul style="margin:4px 0 0 18px">'
                + items.map(k => `<li data-key="${k}">${reviewEsc(K[k])}</li>`).join('') + (extra ? `<li>${reviewEsc(extra)}</li>` : '') + '</ul>' + basis;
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
            return `<span class="review-effect" data-effect="${kind}" data-value="${v}">${reviewDot(v)}${kind === 'laep' ? 'LAEP effect' : 'tRESP effect'}: ${txt}</span>`;
        }
        function reviewEffectCounts(c, n) {   // v1.8 (P3): "closer 5 · equal 2 · further 6 (of 13)"; "n/a" only when some are unavailable
            return `closer ${c.closer} · equal ${c.equal} · further ${c.further}${c.unavailable ? ` · n/a ${c.unavailable}` : ''} (of ${n})`;
        }
        function reviewAccEntry() {
            const [lvl, g] = reviewGeoKey(), tech = currentTech === 'EV Vehicles' ? 'ev' : 'hp', ty = tech === 'ev' ? currentEvSubtype : currentHpSubtype;
            const e = lvl && g && REVIEW_ACC[tech][lvl] && REVIEW_ACC[tech][lvl][g] ? (REVIEW_ACC[tech][lvl][g][ty] || null) : null;
            return { tech, lvl, g, ty, e };
        }
        function reviewAccuracyKpis(kpis) {
            if (!['EV Vehicles', 'Heat Pump'].includes(currentTech) || currentGeographyLevel === 'LSOA') return false;
            const { tech, e } = reviewAccEntry(), C = REVIEW_ACC.constants, T = C.t_main, S = C.short, N = v => v == null ? '—' : Math.round(v).toLocaleString();
            kpis.length = 0;
            const later = () => { if (tech !== 'hp') return;   // financial years after FY 2025/26 keep their "to date" card (v1.6)
                const end = reviewCutoff('Heat Pump'), rows = reviewHpChartRows(filteredData.slice().sort((a, b) => a.period.localeCompare(b.period))), split = currentHpSubtype !== 'Total';
                reviewLaterFys(end).forEach(y => kpis.push({ label: `${reviewFyName(y)} to Date`, value: split ? '—' : reviewFySum(rows, 'actual_install_count', y, end).toLocaleString(),
                                                             unit: split ? 'select HP Type: Total' : `domestic heat pump installations, ${reviewFyLabel(y, end)}` })); };
            if (!e || e.status === 'no_dfes_baseline') {   // v1.8.1 (F1): missing or zero DFES 31 March 2025 value
                const why = e && e.baseline === 'zero' ? 'the DFES 31 March 2025 value for this area is zero' : 'no DFES 2026 series for this area';
                kpis.push({ label: 'Forecast accuracy', value: '—', unit: `<span class="review-acc-status" data-status="${e ? e.status : 'missing'}" data-baseline="${e ? e.baseline || '' : ''}">no DFES baseline — ${why}: nothing is rebased or compared (never shown as zero)</span>`
                                                                         + (tech === 'ev' ? `<span class="review-acc-sub">${reviewEsc(C.ev_no_dfes_note)}</span>` : '') });
                if (tech === 'hp' && currentHpSubtype === 'Total') {   // no comparison, but the FY 2025/26 installations KPI (v1.6, D4 PROVISIONAL label) is kept
                    const end = reviewCutoff('Heat Pump'), rows = reviewHpChartRows(filteredData.slice().sort((a, b) => a.period.localeCompare(b.period)));
                    kpis.push({ label: 'Domestic Heat Pump Installations', value: reviewFySum(rows, 'actual_install_count', REVIEW_BASE_FY, end).toLocaleString(),
                                unit: `${reviewFyLabel(REVIEW_BASE_FY, end)} (MCS + LCT Register) · PROVISIONAL` });
                }
                later(); return true;
            }
            if (e.status === 'not_split') {
                kpis.push({ label: 'Forecast accuracy', value: '—', unit: '<span class="review-acc-status" data-status="not_split">installations are not split by heat pump type: select HP Type: Total for the accuracy comparison</span>' });
                later(); return true;
            }
            const a = e.at[T], T2 = tech === 'ev' ? C.ev_dates.find(d => d > T && e.at[d]) : null, a2 = T2 ? e.at[T2] : null;
            const dl = reviewDateLabel(T);
            if (tech === 'ev') kpis.push({ label: `Actual · ${dl} (published C1)`, value: `<span class="review-acc" data-series="actual" data-value="${a.actual}">${N(a.actual)}</span>`,
                unit: `vehicles: published C1 stock (excl. buses / HGVs), not rebased<span class="review-acc-sub">since the DFES 31 Mar 2025 start ${N(e.dfes0)}: ${reviewSigned(a.actual - e.dfes0)} — includes the C1 − DFES difference at 31 March 2025 (${reviewEvC1Text({ c1d: e.c1_minus_dfes0 })}; C1 published at 31 Mar 2025: ${N(e.actual0_raw)})</span>`
                      + (a2 ? `<span class="review-acc-sub">${reviewDateLabel(T2)} (latest C1 quarter): ${N(a2.actual)} published</span>` : '') });
            else kpis.push({ label: `Actual · ${dl}`, value: `<span class="review-acc" data-series="actual" data-value="${a.actual}">${N(a.actual)}</span>`,
                unit: `installed position: DFES 31 Mar 2025 stock ${N(e.dfes0)} + FY 2025/26 domestic heat pump installations ${N(a.installs)} (MCS + LCT Register) · PROVISIONAL` });
            REVIEW_SER.forEach(s => {
                const m = a.series[s], m2 = a2 ? a2.series[s] : null;
                if (!m) { kpis.push({ label: `${S[s]} vs actual · ${dl}`, value: '—', unit: `no % variance: forecast missing or zero (forecast ${N(a.forecasts[s])})` }); return; }
                let unit = `forecast ${N(m.forecast)}${s === 'dfes' ? ' (as published)' : ' (rebased)'} · actual − forecast ${reviewSigned(m.variance)} · ${m.side}`;
                if (s !== 'dfes') unit += `<span class="review-acc-sub">as published: ${N(a[s + '_raw'])}</span>`;
                if (tech === 'hp') unit += `<span class="review-acc-sub">actual additions ÷ forecast additions: ${m.add_ratio == null ? '—' : m.add_ratio.toFixed(2)} (${N(a.actual_additions)} vs ${N(m.forecast_additions)})</span>`;
                if (m2) unit += `<span class="review-acc-sub">${reviewDateLabel(T2)} (latest C1 quarter; forecast interpolated): ${reviewPct(m2.pct)}</span>`;
                kpis.push({ label: `${S[s]} vs actual · ${dl}`, value: `<span class="review-acc" data-series="${s}" data-pct="${m.pct}" data-variance="${m.variance}" data-forecast="${m.forecast}">${reviewPct(m.pct)}</span>${reviewRagBadge(m.rag)}`, unit });
            });
            kpis.push({ label: `Closest forecast · ${dl}`, value: `<span class="review-acc" data-series="closest" data-value="${a.closest || ''}">${reviewClosest(a)}</span>`,
                unit: `lowest |% variance|${a.closest_tied && a.closest_tied.length > 1 ? ` (tied within ${C.equal_tol_pp} pp)` : ''}<span class="review-acc-sub">${reviewEffect('laep', a.laep_effect)}</span><span class="review-acc-sub">${reviewEffect('tresp', a.tresp_effect)}</span>`
                      + `<span class="review-acc-sub">% = (actual − forecast) ÷ forecast; RAG: green ≤${C.rag.green}%, amber ≤${C.rag.amber}%, red >${C.rag.amber}% (${C.rag.label})</span>`
                      + (tech === 'ev' ? `<span class="review-acc-sub review-ev-note">${reviewEsc(reviewEvNote(Object.assign({ applied: true, noBaseline: false }, { c1d: e.c1_minus_dfes0 })))}</span>` : '') });
            later();
            return true;
        }
        // ---- D: LAEP accuracy overview (tab)
        let reviewTab = 'dashboard', reviewOvTech = 'ev';
        function reviewShowTab(tab) {
            reviewTab = tab;
            document.querySelectorAll('.review-tab').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
            ['.controls-section', '#kpis', '#reviewNote', '#reviewKey', '.charts-section'].forEach(s => { const el = document.querySelector(s); if (el) el.style.display = tab === 'dashboard' ? '' : 'none'; });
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
            const what = tech === 'ev' ? 'EV vehicles (BEV + PHEV)' : 'domestic heat pumps incl. hybrids';
            const dates = tech === 'ev' ? C.ev_dates : C.hp_dates;
            // v1.8.1 (F3): EV rows carry their own C1 − DFES difference at 31 March 2025 (and the caveat for that value in the row's tooltip)
            const c1dTd = (v, cav) => tech === 'ev' ? `<td data-c1d="${v == null ? '' : v}"${cav ? ` title="${reviewEsc(cav)}"` : ''}>${v == null ? '—' : reviewSigned(v)}</td>` : '';
            const c1dTh = tech === 'ev' ? '<th title="C1 − DFES at 31 March 2025 of the area: included in the EV variance (positive: forecasts look closer to actuals than a pure growth comparison; negative: further)">C1 − DFES at 31 Mar 2025</th>' : '';
            let net = `<table data-table="network"><thead><tr><th>Area</th><th>Date</th><th>${tech === 'ev' ? 'Actual (published C1)' : 'Actual'}</th>${c1dTh}${serHead}<th>Closest</th><th>LAEP effect (HT vs HTB)</th><th>tRESP effect (DFES vs HT)</th></tr></thead><tbody>`;
            ['UKPN Total', 'EPN', 'LPN', 'SPN'].forEach(g => dates.forEach(T => { const e = A.dno[g].Total, a = e && e.at ? e.at[T] : null; if (!a) return;
                net += `<tr data-area="${g}" data-date="${T}"><td>${g}</td><td>${reviewDateLabel(T)}${a.interpolated_forecasts ? ' *' : ''}</td><td>${N(a.actual)}</td>${c1dTd(e.c1_minus_dfes0, null)}${serTds(a.series)}<td>${reviewClosest(a)}</td>${effTd(a.laep_effect)}${effTd(a.tresp_effect)}</tr>`; }));
            net += '</tbody></table>';
            const grp = { all: 'All LAEPs counted', informed: 'Informed DFES = Yes', control: 'Control group (Informed DFES = No)' };
            // v1.8 (P3): closer / equal / further counts for both effects (rebased HT / HTB and area-split)
            const cnt = (d, k) => k === 'laep' ? { closer: d.ht_closer, equal: d.equal, further: d.ht_further, unavailable: d.unavailable }
                                               : { closer: d.dfes_closer, equal: d.dfes_equal, further: d.dfes_further, unavailable: d.dfes_unavailable || 0 };
            const cntAttr = (d, k, b) => { const c = cnt(d, k); return ['closer', 'equal', 'further', 'unavailable'].map(x => `data-${k}-${b}-${x}="${c[x]}"`).join(' '); };
            let sum = '<table data-table="summary"><thead><tr><th>Group</th><th>LAEPs</th><th>LAEP effect: HT vs HTB (HT / HTB rebased)</th><th>LAEP effect: HT vs HTB (area-split)</th><th>tRESP effect: DFES vs HT (HT rebased)</th><th>tRESP effect: DFES vs HT (area-split)</th></tr></thead><tbody>';
            Object.keys(grp).forEach(k => { const d = O.summary[k];
                sum += `<tr data-group="${k}" data-ht-closer-raw="${d.raw.ht_closer}" data-ht-closer-split="${d.split.ht_closer}" ${cntAttr(d.raw, 'laep', 'raw')} ${cntAttr(d.split, 'laep', 'split')} ${cntAttr(d.raw, 'tresp', 'raw')} ${cntAttr(d.split, 'tresp', 'split')}>`
                     + `<td>${grp[k]}</td><td>${d.n}</td><td>${reviewEffectCounts(cnt(d.raw, 'laep'), d.n)}</td><td>${reviewEffectCounts(cnt(d.split, 'laep'), d.n)}</td><td>${reviewEffectCounts(cnt(d.raw, 'tresp'), d.n)}</td><td>${reviewEffectCounts(cnt(d.split, 'tresp'), d.n)}</td></tr>`; });
            sum += '</tbody></table><p style="font-size:12px;color:#666;margin:2px 0 8px">closer = the first series (HT; DFES) has the lower |% variance| by more than ' + C.equal_tol_pp + ' pp; equal = within ' + C.equal_tol_pp + ' pp; further = higher.</p>';
            let tae = `<table data-table="tae"><thead><tr><th>Total absolute error over the counted LAEPs</th>${REVIEW_SER.map(s => `<th>${S[s]}</th>`).join('')}</tr></thead><tbody>`;
            [['raw', 'HT / HTB rebased'], ['split', 'Area-split test']].forEach(([b, lab]) => { tae += `<tr data-basis="${b}"><td>${lab}</td>${REVIEW_SER.map(s => `<td>${N(O.total_abs_error[b][s])}</td>`).join('')}</tr>`; });
            tae += '</tbody></table>';
            let rows = `<table data-table="laep"><thead><tr><th>LAEP</th><th>Informed DFES</th><th>LAs</th><th>${tech === 'ev' ? 'Actual (published C1)' : 'Actual'}</th>${c1dTh}${serHead}<th>Closest</th><th>LAEP effect</th><th>tRESP effect</th>`
                     + `${REVIEW_SER.map(s => `<th>Area-split % (${S[s]})</th>`).join('')}<th>Closest (area-split)</th><th>LAEP effect (area-split)</th><th>tRESP effect (area-split)</th></tr></thead><tbody>`;
            O.rows.forEach(r => { const sp = r.split || {};
                rows += `<tr data-laep="${reviewEsc(r.laep)}" data-excluded="${r.excluded}" data-control="${r.control}"${r.ev_caveat ? ` data-ev-caveat="${reviewEsc(r.ev_caveat)}"` : ''}${r.excluded ? ` class="review-excluded" title="${reviewEsc(r.reason)}"` : ''}>`
                      + `<td>${reviewEsc(r.laep)}${r.excluded ? ' (excluded †)' : ''}</td><td>${r.informed}${r.control ? ' (control)' : ''}</td><td>${r.las}</td><td>${N(r.actual)}</td>${c1dTd(r.c1_minus_dfes0, r.ev_caveat)}${serTds(r.series)}`
                      + `<td>${reviewClosest(r)}</td>${effTd(r.laep_effect)}${effTd(r.tresp_effect)}`
                      + REVIEW_SER.map(s => pctTd(sp.series ? sp.series[s] : null)).join('') + `<td>${reviewClosest(sp)}</td>${effTd(sp.laep_effect || 'unavailable')}${effTd(sp.tresp_effect || 'unavailable')}</tr>`; });
            rows += '</tbody></table>';
            const k = O.scaling, ukA = A.dno['UKPN Total'].Total.at[C.t_main];
            const allAboveUk = ukA && REVIEW_SER.every(s => ukA.series[s] && ukA.series[s].forecast > ukA.actual);
            const cav = [
                `One year of overlap: actuals and forecasts overlap only at 31 March 2025 (the common DFES start) and 31 March 2026${tech === 'ev' ? `; EV also has quarterly C1 to ${reviewDateLabel(C.ev_dates[C.ev_dates.length - 1])}, compared with interpolated monthly forecasts (* in the table)` : ''}.`,
                `Forecasts above actuals: at UKPN level ${allAboveUk ? 'every forecast is above' : 'not every forecast is above'} the actual; in ${O.all_forecasts_above} of ${O.summary.all.n} counted LAEPs every forecast is above the actual. When forecasts overshoot, "closest" favours the lowest forecast.`,
                'DFES 2026 was published in March 2026, so at 31 March 2026 it is close to a nowcast; HT and HTB date from November 2025.',
                'Heat pump actuals are provisional (Policy B: MCS plus LCT Register records not confirmed as MCS duplicates); the heat pump actual = DFES 31 March 2025 stock + FY 2025/26 installations, so the comparison is effectively FY installations against forecast additions.',
                'EV actuals (DfT VEH0135 via C1) exclude buses and HGVs; the DFES EV stock includes motorcycles, taxis and PHVs.',
                ...(tech === 'ev' ? [C.ev_variance_caveat + ' Each LAEP\'s own C1 − DFES value is in its row (column "C1 − DFES at 31 Mar 2025"; hover it for that LAEP\'s caveat).',
                                     C.ev_note.replace('({c1_minus_dfes} at this geography;', `(${reviewEvC1Text({ c1d: C.ukpn_ev_c1_minus_dfes0 })} at UKPN Total; each area's own value is shown in its row and its EV dashboard view;`)] : []),
                'Solar PV and EV chargers are not assessable: Solar PV has the DFES ≤4 kW capacity band as a reference only (no HT / HTB; no accuracy percentage) and there is no charger forecast.',
                `Area-split test: each forecast's additions since 31 March 2025 are scaled so that, summed over the UKPN local authorities with data (${k.dfes.las}), they equal the actual additions (k: ${REVIEW_SER.map(s => `${S[s]} ${k[s].k == null ? '—' : k[s].k.toFixed(3)}`).join(', ')}); the scaled forecast is compared with the actual. This removes the overall level bias and tests only the geographic split.`,
                `RAG on |% variance|: green ≤${C.rag.green}%, amber ≤${C.rag.amber}%, red >${C.rag.amber}% (${C.rag.label}). "Equal" = |%| within ${C.equal_tol_pp} percentage points.`,
                `Coverage: ${REVIEW_ACC.coverage.text}`,
                ...Object.entries(O.excluded).map(([n, why]) => `† ${n}: ${why}.`),
                'Control group: LAEPs whose LAEP data did not inform DFES (lookup flag "Informed DFES" = No).'];
            box.innerHTML = `<div class="review-ov" data-tech="${tech}"><div style="display:flex;gap:8px;margin-bottom:8px">`
                + ['ev', 'hp'].map(t => `<button type="button" class="review-tab review-ov-tech${t === tech ? ' active' : ''}" data-tech="${t}">${t === 'ev' ? 'EV vehicles' : 'Heat pumps'}</button>`).join('') + '</div>'
                + `<h3 style="margin:6px 0">LAEP accuracy overview — ${what}, ${reviewDateLabel(C.t_main)} (HT and HTB rebased to the DFES 31 March 2025 value of each area${tech === 'ev' ? '; EV actual = published C1' : ''})</h3>`
                + `<div class="review-box"><strong>Caveats</strong><ul style="margin:4px 0 0 18px">${cav.map(c => `<li>${reviewEsc(c)}</li>`).join('')}</ul></div>`
                + `<h4>Network</h4><div style="overflow-x:auto">${net}</div><h4>Summary: LAEP effect (HT vs HTB) and tRESP effect (DFES vs HT)</h4><div style="overflow-x:auto">${sum}${tae}</div>`
                + `<h4>Every LAEP</h4><div style="overflow-x:auto">${rows}</div>`
                + `<p style="font-size:12px;color:#666">% = (actual − forecast) ÷ forecast; negative = forecast above actual. Effects: closer / further / equal by |% variance| (${C.rag.label} RAG colours on the %).</p></div>`;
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
            try { reviewRebaseCaveats(); reviewKeyPanel(); } catch (e) { window.__reviewErrors.push('review v1.8: ' + e.message); }
        };
"""
REVIEW_JS += ACCURACY_JS

SELFTEST_JS = r"""
        // ---------------- REVIEW BUILD self-test (runs only with #selftest; drives the real page and records results)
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
                monthly: chart('monthlyChart'), stock: chart('stockChart'), evCumulative: chart('evCumulativeChart'),
                caveat: ((document.getElementById('monthlyCaveat') || {}).textContent || ''), stockCaveat: ((document.getElementById('stockCaveat') || {}).textContent || ''),
                errors: window.__reviewErrors.length, subtype: currentTech === 'Heat Pump' ? currentHpSubtype : currentTech === 'EV Vehicles' ? currentEvSubtype : undefined,
                longTerm: window.__reviewLt ? JSON.parse(JSON.stringify(window.__reviewLt)) : null,
                dfesMarch: currentTech === 'Heat Pump' && currentGeographyLevel !== 'LSOA' ? Object.fromEntries(filteredData.filter(d => /-03$/.test(d.period) && d.period <= '2031-03').map(d => [d.period, d.dfes_monthly_benchmark])) : undefined,
                opening: currentTech === 'Heat Pump' && currentGeographyLevel !== 'LSOA' ? ((hpDisplayRows(filteredData).find(d => d.dfes_opening_stock) || {}).dfes_opening_stock || null) : undefined,
                note: ((document.getElementById('reviewNote') || {}).textContent || ''), lsoa: currentLsoa,
                monthlyRaw: (currentTech === 'EV Chargers' || currentTech === 'Heat Pump') ? ((document.getElementById('monthlyChart') || {}).data || []).map(t => ({ name: t._long || t.name, y: t.y })) : undefined,
                monthlyX: currentTech === 'Heat Pump' ? reviewHpChartRows(filteredData).map(d => d.period).sort() : undefined,
                sensOn: reviewShowSens, basis: reviewBasis, cards: cards(), layout: reviewLayoutCheck(),
                evCumCaveat: ((document.getElementById('evCumulativeCaveat') || {}).textContent || ''),
                ann: currentTech === 'EV Vehicles' && currentGeographyLevel !== 'LSOA' ? Object.fromEntries(['stockChart', 'monthlyChart', 'evCumulativeChart'].map(id => [id,
                    ((((document.getElementById(id) || {}).layout) || {}).annotations || []).map(a => a.text)])) : undefined,
                rebase: window.__reviewRebase ? Object.assign({}, window.__reviewRebase) : null,
                key: ((document.getElementById('reviewKey') || {}).textContent || ''),
                raw: currentGeographyLevel !== 'LSOA' ? Object.fromEntries(['monthlyChart', 'stockChart', 'evCumulativeChart'].map(id => [id,
                    ((document.getElementById(id) || {}).data || []).map(t => ({ name: t._long || t.name, short: t.name, sens: !!t._sens, type: t.type, x: Array.from(t.x || []).map(String), y: Array.from(t.y || []),
                                                                                 comp: Array.isArray(t._composition) ? t._composition.map(q => ({ mcs_kw: q.mcs_kw, lct_kw: q.lct_kw, mcs_n: q.mcs_n, lct_n: q.lct_n })) : undefined,
                                                                                 cd: Array.isArray(t.customdata) && typeof t.customdata[0] === 'string' ? Array.from(t.customdata) : undefined }))])) : undefined });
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
                    const sm = document.getElementById('showSmmt'); sm.checked = false; sm.dispatchEvent(new Event('change')); await sleep(700);
                    res.cases.push(snap(`${t} | Network | UKPN Total | nowcast off`));
                    sm.checked = true; sm.dispatchEvent(new Event('change')); await sleep(700);
                }
                if (t === 'Heat Pump' || t === 'EV Vehicles') {   // Sensitivity tick-box off
                    await setSens(false);
                    for (const a of ['UKPN Total', 'EPN']) { await pick('licenceArea', a); res.cases.push(snap(`${t} | Network | ${a} | sensitivity off`)); }
                    await setSens(true); await pick('licenceArea', 'UKPN Total');
                }
                if (t === 'EV Vehicles') {   // BEV / PHEV selector at every network area
                    for (const st of ['BEV', 'PHEV']) { await pick('evSubtype', st);
                        for (const a of ['UKPN Total', 'EPN', 'LPN', 'SPN']) { await pick('licenceArea', a); res.cases.push(snap(`${t} | Network | ${a} | ${st}`)); } }
                    await pick('evSubtype', 'Total'); await pick('licenceArea', 'UKPN Total');
                }
                await setLevel('LA');
                for (const la of LAS) { if (await pick('laSelector', la)) res.cases.push(snap(`${t} | LA | ${la}`)); else res.cases.push({ label: `${t} | LA | ${la}`, missing: true }); }
                await setLevel('LAEP');
                for (const lp of LAEPS) { if (await pick('laepSelector', lp)) res.cases.push(snap(`${t} | LAEP | ${lp}`)); else res.cases.push({ label: `${t} | LAEP | ${lp}`, missing: true }); }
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
                    tae: tab('tae').map(r => r.innerText.replace(/\s+/g, ' ').trim()),
                    caveats: ((document.querySelector('#reviewOverview .review-box') || {}).innerText || '') };
            }
            document.querySelector('.review-tab[data-tab="dashboard"]').click(); await sleep(800);
            res.afterOverview = { chartsVisible: document.querySelector('.charts-section').style.display === '' };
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
            res.checks.push({ check: 'banner present', passed: !!document.getElementById('reviewBanner') && document.getElementById('reviewBanner').innerText.includes('INTERNAL UKPN TEST BUILD') });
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
                              passed: hpTot.length > 0 && hpTot.every(c => /FY 2025\/26.*PROVISIONAL/.test(kp(c)) && /PROVISIONAL: FY 2025\/26 heat pump additions may change as later MCS months confirm LCT Register records as MCS duplicates/.test(c.note || '')) });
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
                                  passed: !!EVX && by('EV Vehicles').filter(c => c.level !== 'LSOA').every(c => (c.note || '').includes(EVX.note) && (c.caveat || '').includes(EVX.note) && (c.stockCaveat || '').includes(EVX.note)) });
            }
            res.checks.push({ check: 'LAEP views carry the LAEP-coverage note (A5 wording; not compared with UKPN totals)', passed: res.cases.filter(c => ok(c) && c.level === 'LAEP').every(c => (c.note || '').includes(__REVIEW_X.acc.coverage.text) && /not compared with UKPN totals/.test(c.note || ''))
                                                                                                    && /^\d+ local authorities \(districts, unitaries and London boroughs\) in \d+ LAEPs; .*County Councils? also participates? as upper-tier councils\.$/.test(__REVIEW_X.acc.coverage.text)
                                                                                                    && document.getElementById('reviewLaepNote').textContent === __REVIEW_X.acc.coverage.text });
            res.checks.push({ check: 'LSOA views (Heat Pump, Solar PV, EV Chargers) render KPIs and charts', passed: res.cases.filter(c => ok(c) && c.level === 'LSOA' && c.tech !== 'EV Vehicles').every(c => (c.kpis || []).length > 0 && (c.monthly || []).some(t => t.n > 0)) });
            res.checks.push({ check: 'EV Vehicles at LSOA shows no data (no C1 LSOA release)', passed: by('EV Vehicles').filter(c => c.level === 'LSOA').every(c => (c.monthly || []).every(t => t.n === 0) || !(c.kpis || []).length) });
            res.checks.push({ check: 'public charging blank after the ZapMap snapshot (not zero)', passed: by('EV Chargers').filter(c => c.level === 'Network').every(c => { const t = (c.monthlyRaw || []).find(x => /DEVICES first listed/.test(x.name)); return !t || t.y.slice(-2).every(v => v == null); }) });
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
            const anchorsFor = c => {   // the page's own forecast rows for the case's geography and type (independent of the embedded tracker data)
                const ev = c.tech === 'EV Vehicles', tcol = ev ? 'EV_Type' : 'building_block_id', types = typesOf(c);
                const rows = c.level === 'Network' ? (ev ? evForecastDno : hpForecastDno).filter(r => (c.area === 'UKPN Total' ? ['EPN', 'LPN', 'SPN'] : [c.area]).includes(r.DNO))
                           : c.level === 'LA' ? (ev ? evForecastLa : hpForecastLa).filter(r => r.LAD22CD === c.la) : (ev ? evForecastLaep : hpForecastLaep).filter(r => r.LAEP === c.laep);
                const by = {}; rows.filter(r => r.forecast_source === 'DFES' && String(r.is_anchor).toLowerCase() === 'true' && types.includes(r[tcol])).forEach(r => { by[+r.source_year] = (by[+r.source_year] || 0) + (+r.value); });
                if (!ev && c.level === 'Network' && c.area === 'UKPN Total') L.years.forEach(y => { by[y] = types.reduce((a, b) => a + __REVIEW_X.hpUkpn[b][`${y + 1}-03`], 0); });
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
            const hpBase = c => {   // the installed-position inputs from the page's own rows: DFES 31 March 2025 stock + FY 2025/26 installations
                const rows = c.level === 'Network' ? hpActualDno.filter(r => (c.area === 'UKPN Total' ? ['EPN', 'LPN', 'SPN'] : [c.area]).includes(r.DNO))
                           : c.level === 'LA' ? hpActualLa.filter(r => r.LAD22CD === c.la) : hpActualLaep.filter(r => r.LAEP === c.laep);
                const fy = rows.filter(r => r.period === '2026-03').reduce((a, r) => a + (+r.actual_cumulative_count || 0), 0);
                return c.opening == null ? null : c.opening + fy; };
            const hpTotS = sensCases.filter(c => c.tech === 'Heat Pump' && c.subtype === 'Total' && c.sensOn);
            res.checks.push({ check: 'Heat Pump annual sensitivity (HP Type Total): FY 2025/26 to 2032/33, starts at the actual-based 31 March 2026 installed stock (DFES 31 March 2025 stock + FY 2025/26 installations), later increments = 45% of the DFES increment',
                              passed: hpTotS.length > 0 && hpTotS.every(c => { const x = c.longTerm.sens[0].x, o = so(c), s = ss(c), a = anchorsFor(c), b = hpBase(c);
                                  return x.length === 8 && x[0] === '2025/26' && x[7] === '2032/33' && b != null && nearR(s[0], b) && !nearR(s[0], o[0]) && o.every((v, i) => nearR(v, a[2025 + i])) && s.every((v, i) => i === 0 || nearR(v - s[i - 1], 0.45 * (o[i] - o[i - 1]))); }) });
            const rawT = (c, id, f) => ((c.raw || {})[id] || []).find(f);
            const CUT = __REVIEW_META.cutoffs;
            res.checks.push({ check: `Heat Pump installed-stock chart: sensitivity anchor at 31 March 2026 = the installed-position value = the annual sensitivity start; overlay ends at the latest actual month (${CUT.hp_actual})`,
                              passed: hpTotS.length > 0 && hpTotS.every(c => { const pos = rawT(c, 'stockChart', t => /^Installed position/.test(t.name)), sl = rawT(c, 'stockChart', t => t.sens); if (!pos || !sl) return false;
                                  const at = (t, p) => t.y[t.x.indexOf(p)];
                                  return /^(ED3 submitted sensitivity|Sensitivity)/.test(sl.name) && ((c.raw || {}).stockChart || []).filter(t => /^Installed position/.test(t.name)).length === 1 && nearR(at(pos, '2026-03'), ss(c)[0]) && nearR(at(sl, '2026-03'), ss(c)[0]) && sl.x[sl.x.length - 1] === CUT.hp_actual && pos.x[pos.x.length - 1] === CUT.hp_actual
                                      && sl.y.every((v, i) => (v == null) === (sl.x[i] < '2026-03')); }) });
            const hpMon = res.cases.filter(c => ok(c) && c.tech === 'Heat Pump' && c.level !== 'LSOA' && c.sensOn);
            res.checks.push({ check: `Heat Pump monthly chart: ends at the latest actual month (${CUT.hp_actual}); no sensitivity additions before April 2026 or after that month`,
                              passed: hpMon.length >= 19 && hpMon.every(c => { const X = c.monthlyX, t = rawT(c, 'monthlyChart', q => q.sens);
                                  return X[X.length - 1] === CUT.hp_actual && (!t || X.every((p, i) => (t.y[i] == null) === (p < '2026-04'))); }) });
            res.checks.push({ check: 'Heat Pump Domestic / Hybrid views: sensitivity shown as uptake only (no cumulative sensitivity line, no allocated starting stock)',
                              passed: by('Heat Pump').filter(c => c.level === 'Network' && c.subtype !== 'Total' && c.sensOn).every(c => !rawT(c, 'stockChart', t => t.sens) && (rawT(c, 'monthlyChart', t => t.sens) || { name: 'uptake only' }).name.includes('uptake only') && c.longTerm.uptakeOnly && c.longTerm.sens.length === 1) });
                        res.checks.push({ check: 'EV sensitivity: FY 2024/25 to FY 2032/33, starts at the DFES 31 March 2025 stock, zero additions in FY 2025/26 and 2026/27, then DFES additions shifted by exactly two years',
                              passed: evS.length > 0 && evS.every(c => { const x = c.longTerm.sens[0].x, o = so(c), s = ss(c), a = anchorsFor(c);
                                  return x.length === 9 && x[0] === '2024/25' && x[8] === '2032/33' && nearR(s[0], o[0]) && s[1] === s[0] && s[2] === s[1] && o.every((v, i) => nearR(v, a[2024 + i]))
                                      && s.every((v, i) => i < 3 || nearR(v - s[i - 1], o[i - 2] - o[i - 3])); }) });
            const comb = (tech, a, parts) => { const get = st => sensCases.find(c => c.tech === tech && c.level === 'Network' && c.area === a && c.subtype === st); const t = get('Total'), p = parts.map(get);
                return t && p.every(Boolean) && ss(t).every((v, i) => nearR(v, p.reduce((acc, c) => acc + ss(c)[i], 0))) && so(t).every((v, i) => nearR(v, p.reduce((acc, c) => acc + so(c)[i], 0))); };
            const tabComb = a => { const get = st => sensCases.find(c => c.tech === 'Heat Pump' && c.level === 'Network' && c.area === a && c.subtype === st); const [t, d, h] = ['Total', 'Domestic', 'Hybrid'].map(get);
                return t && d && h && t.longTerm.table.every((r, i) => i === 0 || nearR(r.sensAdd, d.longTerm.table[i].sensAdd + h.longTerm.table[i].sensAdd)); };
            res.checks.push({ check: 'Sensitivities: combined = sum of components at UKPN Total, EPN, LPN and SPN (EV BEV + PHEV stock; Heat Pump domestic + hybrid annual uptake)',
                              passed: ['UKPN Total', 'EPN', 'LPN', 'SPN'].every(a => comb('EV Vehicles', a, ['BEV', 'PHEV']) && tabComb(a)) });
            const evOv = res.cases.filter(c => ok(c) && c.tech === 'EV Vehicles' && c.level !== 'LSOA' && c.sensOn && c.longTerm && c.longTerm.sens.length === 2);
            res.checks.push({ check: 'EV overlays clipped to the chart period (latest actual or nowcast month): stock = DFES 31 March 2025 stock (no additions before April 2027), cumulative = 0, quarterly bars = 0, same boundaries as the chart',
                              passed: evOv.length >= 15 && evOv.every(c => { const st = rawT(c, 'stockChart', t => t.sens), cu = rawT(c, 'evCumulativeChart', t => t.sens), qb = rawT(c, 'monthlyChart', t => t.sens);
                                  const df = rawT(c, 'stockChart', t => t.name === 'DFES'), s0 = ss(c)[0];
                                  if (!st || !cu || !df) return false;
                                  const end = df.x[df.x.length - 1];
                                  const bars = rawT(c, 'monthlyChart', t => t.name === 'DFES');
                                  return st.x[st.x.length - 1] === end && cu.x[cu.x.length - 1] === end && st.y.every(v => nearR(v, s0)) && cu.y.every(v => Math.abs(v) < 1e-6)
                                      && (!qb || (qb.y.every(v => Math.abs(v) < 1e-6) && qb.x.every(x => bars.x.includes(x)))); }) });
            const evEnd = (c, name) => { const t = rawT(c, 'stockChart', q => q.name === name); return t ? t.x[t.x.length - 1].slice(0, 7) : null; };
            const evNet = res.cases.filter(c => ok(c) && c.tech === 'EV Vehicles' && c.level === 'Network' && c.sensOn !== false && !/nowcast off/.test(c.label));
            const evOff = res.cases.filter(c => ok(c) && /nowcast off/.test(c.label));
            res.checks.push({ check: `EV charts end at the latest SMMT nowcast month (${CUT.ev_nowcast}) with the nowcast shown, at the latest C1 actual (${CUT.ev_actual}) without it; DFES / NESO / sensitivity clipped to the same month`,
                              passed: evNet.length >= 4 && evNet.every(c => evEnd(c, 'Estimated EV stock') === CUT.ev_actual && evEnd(c, 'SMMT provisional nowcast') === CUT.ev_nowcast && evEnd(c, 'DFES') === CUT.ev_nowcast)
                                      && evOff.length === 1 && evOff.every(c => evEnd(c, 'DFES') === CUT.ev_actual && !rawT(c, 'stockChart', t => t.name === 'SMMT provisional nowcast')) });
            const sx = c => ((c.raw || {}).stockChart || []).map(t => t.x[t.x.length - 1]);
            res.checks.push({ check: `Solar PV and EV Charger charts end at the latest actual month (Solar ${CUT.solar_actual}, chargers ${CUT.chargers_actual}); the page detects the same months from its data`,
                              passed: reviewCutoff('Solar PV') === CUT.solar_actual && reviewCutoff('EV Chargers') === CUT.chargers_actual && reviewCutoff('Heat Pump') === CUT.hp_actual
                                      && res.cases.filter(c => ok(c) && c.level !== 'LSOA' && c.tech === 'Solar PV').every(c => sx(c).length > 0 && sx(c).every(x => x === CUT.solar_actual))
                                      && res.cases.filter(c => ok(c) && c.level !== 'LSOA' && c.tech === 'EV Chargers').every(c => sx(c).length > 0 && sx(c).every(x => x <= CUT.chargers_actual))
                                      && res.cases.filter(c => ok(c) && c.level !== 'LSOA' && c.tech === 'EV Chargers').every(c => { const pub = rawT(c, 'monthlyChart', t => /DEVICES first listed/.test(t.name)); return !pub || pub.y.every((v, i) => v == null || c.monthlyX == null); }) });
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
            const onOf = c => res.cases.find(o => ok(o) && o.sensOn && o.tech === c.tech && o.level === 'Network' && o.area === c.area && o.subtype === 'Total' && !/\|.*\|.*\|/.test(o.label));
            const hpWin = (() => { const out = []; let [y, m] = [2025, 4]; while (`${y}-${String(m).padStart(2, '0')}` <= CUT.hp_actual) { out.push(`${y}-${String(m).padStart(2, '0')}`); m += 1; if (m > 12) { m = 1; y += 1; } } return out; })();
            res.checks.push({ check: `Sensitivity tick-box off: no sensitivity traces; Heat Pump charts keep the April 2025 to ${CUT.hp_actual} window; actual, DFES and NESO values identical to the sensitivity-on view`,
                              passed: offC.length === 4 && offC.every(c => { const on = onOf(c); if (!on) return false;
                                  const all = id => (c.raw[id] || []);
                                  const noSens = ['monthlyChart', 'stockChart', 'evCumulativeChart'].every(id => all(id).every(t => !t.sens && !/^(ED3 submitted sensitivity|Sensitivity)/.test(t.name || '')));
                                  const win = c.tech !== 'Heat Pump' || (c.monthlyX[c.monthlyX.length - 1] === CUT.hp_actual && all('monthlyChart')[0].x.length === hpWin.length);
                                  const same = ['monthlyChart', 'stockChart'].every(id => all(id).every(t => { const o = (on.raw[id] || []).find(q => q.name === t.name); return o && t.x.every((x, i) => { const j = o.x.indexOf(x); return j >= 0 && (t.y[i] == null ? o.y[j] == null : nearR(o.y[j], t.y[i])); }); }));
                                  return noSens && win && same; }) });
            res.checks.push({ check: 'Sensitivity tables: one row per year with original and sensitivity stock and annual additions matching the chart',
                              passed: sensCases.every(c => c.longTerm.table.length === c.longTerm.sens[0].x.length && c.longTerm.table.every((r, i) => r.fy === c.longTerm.sens[0].x[i] && nearR(r.orig, so(c)[i]) && (c.longTerm.uptakeOnly ? r.sens == null : nearR(r.sens, ss(c)[i])))) });
            res.checks.push({ check: 'EV Chargers: no long-term forecast or sensitivity lines; note that no comparable forecast is available',
                              passed: by('EV Chargers').every(c => c.longTerm && c.longTerm.lt.length === 0 && c.longTerm.sens.length === 0 && (c.level === 'LSOA' || /not currently available/.test(c.longTerm.ltMsg))) });
            res.checks.push({ check: 'Heat Pump areas with no DFES 2026 series: no long-term or sensitivity lines (not shown as zero)',
                              passed: noSeries.every(c => c.longTerm && c.longTerm.lt.length === 0 && c.longTerm.sens.length === 0) });
            {   // ---------------- v1.7 checks (stakeholder feedback, approved 2026-12-08)
                const A = __REVIEW_X.acc, C = A.constants;
                const allowed = new Set(['Actual', 'DFES 2026', 'HT', 'HTB', 'SMMT nowcast', 'ED3 sensitivity']);
                const shorts = c => Object.values(c.raw || {}).flat().map(t => t.short);
                const evhp = res.cases.filter(c => ok(c) && ['EV Vehicles', 'Heat Pump'].includes(c.tech) && c.level !== 'LSOA');
                res.checks.push({ check: 'A1: EV and Heat Pump legends use only the short names (Actual, DFES 2026, HT, HTB, SMMT nowcast, ED3 sensitivity); every legend name in every view is at most 32 characters; the visible series key carries the full definitions',
                                  passed: evhp.length > 0 && evhp.every(c => shorts(c).every(s => allowed.has(s)) && ['dfes', 'ht', 'htb', 'actual', 'sens'].every(k => (c.key || '').includes(C.key[k])) && (c.tech !== 'EV Vehicles' || c.key.includes(C.key.smmt)))
                                          && res.cases.filter(ok).every(c => shorts(c).every(s => (s || '').length <= 32) && (c.layout || []).every(l => l.legendNames.every(n => (n || '').length <= 32))) });
                const lay = res.cases.filter(ok).flatMap(c => (c.layout || []).map(l => Object.assign({ label: c.label }, l)));
                res.checks.push({ check: `A2: legend above the plot with no overlap of the plot area, axis tick labels or axis titles; charts 480 px high; no in-plot title (self-test viewport ${window.innerWidth} x ${window.innerHeight})`,
                                  passed: lay.length > 0 && lay.every(l => l.ok && Math.abs(l.height - 480) <= 1 && !l.inPlotTitle), charts: lay.length, bad: lay.filter(l => !(l.ok && Math.abs(l.height - 480) <= 1 && !l.inPlotTitle)).slice(0, 6) });
                const tip = id => { const el = document.getElementById(id); return el && el.closest('label') ? el.closest('label').title : ''; };
                res.checks.push({ check: 'A3: series selector items carry the series definitions as tooltips (Actual, DFES 2026, HT, HTB, SMMT nowcast, ED3 sensitivity)',
                                  passed: tip('showActual') === C.key.actual && tip('showDfes') === C.key.dfes && tip('showNesoHt') === C.key.ht && tip('showNesoHtb') === C.key.htb && tip('showSmmt') === C.key.smmt && tip('showSens') === C.key.sens });
                res.checks.push({ check: 'A4: sensitivity chart relabelled "ED3 submitted sensitivity" with what it represents and how it is calculated (values checked above, unchanged)',
                                  passed: evhp.filter(c => c.longTerm && !c.longTerm.sensMsg && c.longTerm.sens.length).length > 0 && evhp.every(c => !c.longTerm || c.longTerm.sensMsg || !c.longTerm.sens.length || /^ED3 submitted sensitivity/.test(c.longTerm.sensTitle)) });
                const accOf = c => { const lvl = c.level === 'Network' ? 'dno' : c.level === 'LA' ? 'la' : 'laep', g = c.level === 'Network' ? c.area : c.level === 'LA' ? c.la : c.laep;
                                     return ((A[c.tech === 'EV Vehicles' ? 'ev' : 'hp'][lvl] || {})[g] || {})[c.subtype] || null; };
                const atP = (t, p) => { if (!t) return null; const i = t.x.findIndex(x => x.slice(0, 7) === p); return i < 0 ? null : t.y[i]; };
                const sh = (c, s) => ((c.raw || {}).stockChart || []).find(t => t.short === s && !t.sens);
                const plotted = t => !!t && t.y.some(v => v != null);
                const rebCases = evhp.filter(c => c.basis === 'rebased' && c.sensOn !== false && !/nowcast off/.test(c.label));
                const rebBad = [];
                rebCases.forEach(c => { const e = accOf(c); if (!e) { rebBad.push(c.label + ': no accuracy entry'); return; }
                    if (e.status !== 'ok' && e.status !== 'not_split') { if (plotted(sh(c, 'HT')) || plotted(sh(c, 'HTB'))) rebBad.push(c.label + ': HT / HTB plotted without a DFES baseline'); return; }
                    const a = e.at[C.t_main], want = { 'DFES 2026': a.forecasts.dfes, HT: a.forecasts.ht, HTB: a.forecasts.htb };
                    if (e.status === 'ok') want.Actual = a.actual;
                    Object.entries(want).forEach(([s, v]) => { const got = atP(sh(c, s), C.t_main); if (v != null && !near(got, v)) rebBad.push(`${c.label} ${s}: chart ${got} vs card ${v}`); });
                    if (c.tech === 'EV Vehicles') ['Actual', 'DFES 2026', 'HT', 'HTB'].forEach(s => { const got = atP(sh(c, s), C.t0); if (!near(got, e.dfes0)) rebBad.push(`${c.label} ${s} at ${C.t0}: ${got} vs ${e.dfes0}`); }); });
                res.checks.push({ check: 'B: default charts (EV and Heat Pump, every Network / LA / LAEP case and type): Actual (EV: published C1), DFES 2026, HT and HTB (rebased) at 31 March 2026 = the embedded accuracy values; every EV line (Actual, DFES 2026, HT, HTB) starts at the DFES 31 March 2025 value of the area',
                                  passed: rebCases.length >= 30 && !rebBad.length, cases: rebCases.length, mismatches: rebBad.slice(0, 10) });
                res.checks.push({ check: 'B: rebasing note visible in every rebased EV / Heat Pump view (About these figures, series key, stock chart note)',
                                  passed: rebCases.every(c => (c.note || '').includes(C.rebase_note) && (c.key || '').includes(C.rebase_note) && ((accOf(c) || {}).status === 'no_dfes_baseline' || (c.stockCaveat || '').includes(C.rebase_note))) });
                {   // v1.8 (option B) / v1.8.1 (F2): the approved EV note with this geography's C1 − DFES value in the stock chart note, About these figures,
                    // series key and the accuracy card; the growth note in the cumulative and quarterly notes; the June 2025 step annotated on all three EV charts
                    const evc = rebCases.filter(c => c.tech === 'EV Vehicles' && (accOf(c) || {}).status !== 'no_dfes_baseline'), nb = [];
                    evc.forEach(c => { const e = accOf(c); if (!e || e.status !== 'ok') { nb.push(c.label + ': no accuracy entry'); return; }
                        const c1t = reviewEvC1Text({ c1d: e.c1_minus_dfes0 }), want = C.ev_note.replace('{c1_minus_dfes}', c1t);
                        const g = C.ev_growth_note.replace('{c1_minus_dfes}', c1t), ann = e.c1_minus_dfes0 == null ? null : reviewEvStepAnnotation({ x: ['2025-06'], y: [0] }, e.c1_minus_dfes0).text;
                        if (!(c.stockCaveat || '').includes(want)) nb.push(c.label + ': stock note');
                        if (!(c.note || '').includes(want) || !(c.key || '').includes(want)) nb.push(c.label + ': About / key');
                        if (!kp(c).includes(want)) nb.push(c.label + ': card note');
                        if (!kp(c).includes(`includes the C1 − DFES difference at 31 March 2025 (${c1t};`)) nb.push(c.label + ': card C1 − DFES');
                        if (!(c.evCumCaveat || '').includes(g) || !(c.caveat || '').includes(g)) nb.push(c.label + ': growth note');
                        if (/DFES–C1|DFES − C1/.test([c.stockCaveat, c.note, c.key, kp(c), c.evCumCaveat, c.caveat].join(' '))) nb.push(c.label + ': old DFES − C1 wording');
                        if (ann && !['stockChart', 'monthlyChart', 'evCumulativeChart'].every(id => ((c.ann || {})[id] || []).includes(ann))) nb.push(c.label + ': June 2025 annotation'); });
                    res.checks.push({ check: 'v1.8.1: EV note (published C1; line starts at DFES 31 March 2025; first-quarter change includes the C1 − DFES difference at 31 March 2025, signed, value per geography) in the stock chart note, About these figures, series key and accuracy card; growth note on the cumulative and quarterly charts; June 2025 step annotated',
                                      passed: evc.length >= 15 && !nb.length, cases: evc.length, mismatches: nb.slice(0, 10) });
                }
                {   // hovers: HT / HTB (rebased) carry the as-published value at 31 March 2026; the EV actual (published) names the DFES start and the first-quarter difference
                    const fmt = v => v == null ? '—' : Math.round(v).toLocaleString('en-GB'), cdAt = (t, p) => { if (!t || !t.cd) return undefined; const i = t.x.findIndex(x => x.slice(0, 7) === p); return i < 0 ? undefined : t.cd[i]; };
                    const hb = [], cnt = { ev: 0, hp: 0, evActual: 0 };
                    rebCases.forEach(c => { const e = accOf(c); if (!e || e.status !== 'ok') return; const a = e.at[C.t_main], ev = c.tech === 'EV Vehicles';
                        Object.entries({ HT: a.ht_raw, HTB: a.htb_raw }).forEach(([s, v]) => { const got = cdAt(sh(c, s), C.t_main);
                            if (got === undefined) { if (ev && v != null) hb.push(`${c.label} ${s}: no as-published hover value`); return; }
                            cnt[ev ? 'ev' : 'hp'] += 1; if (got !== fmt(v)) hb.push(`${c.label} ${s}: hover ${got} vs ${fmt(v)}`); });
                        if (ev) { const t = sh(c, 'Actual'), h0 = cdAt(t, C.t0), h1 = cdAt(t, '2025-06'), hm = cdAt(t, C.t_main);
                            const inc = reviewEvFirstQ(e.c1_minus_dfes0);
                            cnt.evActual += 1;
                            if (!h0 || !/DFES 31 Mar 2025 start/.test(h0) || !h1 || !h1.includes(inc) || hm !== 'published C1 (excl. buses/HGVs)') hb.push(`${c.label} Actual hover: ${h0} | ${h1} | ${hm}`); } });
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
                        if (['stockChart', 'monthlyChart', 'evCumulativeChart'].some(id => ((c.ann || {})[id] || []).length)) zb.push(c.label + ': first-quarter annotation shown');
                        if (!(c.stockCaveat || '').includes(C.ev_no_dfes_note) || !kp(c).includes(C.ev_no_dfes_note)) zb.push(c.label + ': no-DFES note');
                        if (/including March 2025|including 31 March 2025/.test([c.stockCaveat, c.caveat, c.evCumCaveat].join(' '))) zb.push(c.label + ': chart note still describes a 31 March 2025 point'); });
                    res.checks.push({ check: 'v1.8.1 (F1): EV areas with a ZERO DFES 31 March 2025 value (North Northamptonshire, Chichester): no DFES baseline — no 31 March 2025 point (the actual line starts at the first published C1 value), HT / HTB not plotted, no first-quarter annotation, no accuracy comparison, "no DFES baseline … is zero" card and the no-DFES note (never zero)',
                                      passed: zc.length === 2 && !zb.length, cases: zc.length, mismatches: zb.slice(0, 10) });
                }
                const cardBad = [];
                evhp.filter(c => c.sensOn !== false).forEach(c => { const e = accOf(c), k = c.cards || {};
                    if (!e || e.status !== 'ok') { if ((k.status || null) !== (e ? e.status : 'missing')) cardBad.push(`${c.label}: status ${k.status} vs ${e && e.status}`); return; }
                    const a = e.at[C.t_main], x = k.acc || {};
                    REVIEW_SER.forEach(s => { const m = a.series[s], y = x[s]; if (m ? (!y || !near(+y.pct, m.pct) || y.text !== reviewPct(m.pct)) : !!y) cardBad.push(`${c.label} ${s}`); });
                    if (!x.actual || !near(+x.actual.value, a.actual)) cardBad.push(`${c.label} actual`);
                    if (!x.closest || x.closest.value !== (a.closest || '')) cardBad.push(`${c.label} closest`);
                    if ((k.effects || {}).laep !== a.laep_effect || (k.effects || {}).tresp !== a.tresp_effect) cardBad.push(`${c.label} effects`); });
                res.checks.push({ check: 'C: accuracy cards (EV and Heat Pump, every case) show the embedded rebased values: actual, % variance of DFES 2026 / HT / HTB with RAG, closest forecast, LAEP-effect and tRESP-effect indicators; neutral status with no DFES baseline or no type split',
                                  passed: evhp.length > 0 && !cardBad.length, mismatches: cardBad.slice(0, 10) });
                const ovOk = t => { const o = (res.overview || {})[t], O = A.overview[t]; if (!o || !o.shown || !o.visible || !o.chartsHidden) return false;
                    const rows = o.laep, hz = rows.find(r => r.laep === 'Hounslow LAEP');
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
                    return okRows && okCounts && rows.length === 14 && !!hz && hz.excluded && hz.greyed && O.summary.all.n === O.rows.filter(r => !r.excluded && r.series).length
                        && ['all', 'informed', 'control'].every(g => s[g] && s[g].htCloserRaw === O.summary[g].raw.ht_closer && s[g].htCloserSplit === O.summary[g].split.ht_closer)
                        && o.network.length >= 4 && /One year of overlap/.test(o.caveats) && /Hounslow/.test(o.caveats) && /forecast and actual geographies differ for this LAEP/.test(o.caveats) && /Control group/.test(o.caveats)
                        && (t !== 'ev' || o.caveats.includes(C.ev_variance_caveat)); };
                res.checks.push({ check: 'D: LAEP accuracy overview renders for EV and Heat Pump: 14 LAEPs (Hounslow greyed and excluded from counts, general reason; control group flagged), per-LAEP % variance and effects (HT / HTB rebased, EV actual published; and area-split) = embedded values, EV rows: own C1 − DFES value and geography-specific caveat (v1.8.1), summary closer / equal / further counts, network table and caveats (EV: C1 − DFES variance caveat); dashboard restored afterwards',
                                  passed: ovOk('ev') && ovOk('hp') && !!(res.afterOverview && res.afterOverview.chartsVisible) });
            }
            res.preloadMs = window.__reviewPreloadMs || null;
            res.checks.push({ check: 'no external script or stylesheet', passed: !Array.from(document.querySelectorAll('script[src],link[href]')).some(e => /^https?:/i.test(e.src || e.href)) });
            res.errors = window.__reviewErrors.slice(0, 50);
            res.finished = new Date().toISOString();
            const pre = document.createElement('pre'); pre.id = 'reviewSelfTestResult'; pre.style.whiteSpace = 'pre-wrap'; pre.style.wordBreak = 'break-all';
            pre.textContent = JSON.stringify(res); document.body.appendChild(pre);
            document.title = 'SELFTEST DONE';
        }
        async function reviewShot(spec) {
            const [t, l, g] = decodeURIComponent(spec).split('|');
            const sleep = ms => new Promise(r => setTimeout(r, ms));
            const until = async (f, ms) => { const s = Date.now(); while (Date.now() - s < ms) { try { if (f()) return; } catch (e) {} await sleep(100); } };
            await until(() => stageData && stageData.length, 120000);
            const s = document.getElementById('technology'); s.value = t; s.dispatchEvent(new Event('change')); await sleep(600);
            document.querySelector(`.geo-btn[data-level="${l}"]`).click(); await sleep(400);
            if (l === 'LA') await until(() => laData && laData.length && (t !== 'Heat Pump' || hpLaIntegrationLoaded) && (t !== 'EV Vehicles' || evLaIntegrationLoaded), 120000);
            if (l === 'LAEP') await until(() => laepData && laepData.length && (t !== 'Heat Pump' || hpLaepIntegrationLoaded) && (t !== 'EV Vehicles' || evLaepIntegrationLoaded), 120000);
            const id = l === 'LA' ? 'laSelector' : l === 'LAEP' ? 'laepSelector' : 'licenceArea';
            const sel = document.getElementById(id); sel.value = g; sel.dispatchEvent(new Event('change')); await sleep(1500);
            document.getElementById('reviewVintages').open = false;
            document.title = 'SHOT READY';
        }
        reviewVintages();
        (async () => { const t = Date.now(); while (!(stageData && stageData.length) && Date.now() - t < 120000) await new Promise(r => setTimeout(r, 200));
                       setTimeout(reviewPreload, 800); })();
        if (location.hash === '#selftest') setTimeout(reviewSelfTest, 50);
        else if (location.hash.startsWith('#shot=')) setTimeout(() => reviewShot(location.hash.slice(6)), 50);
"""

PAGE_REPLACEMENTS = [
    ("<title>", "<title>[REVIEW BUILD — NOT LIVE] "),
    # EV Chargers: domestic notified chargers in the existing series; public and non-domestic as separate traces
    ("name: 'Actual chargers installed',", "name: 'Domestic charger notifications (LCT Register, Connected; deduplicated)',"),
    ("yAxisTitle = 'Chargers';", "yAxisTitle = 'Count';   // review v1.7: units in the series key and hover"),
    ("document.getElementById('monthlyCaveat').textContent = 'DFES forecasts vehicle uptake rather than charger deployment, so no direct benchmark is shown.';",
     "document.getElementById('monthlyCaveat').textContent = 'Domestic notified chargers: LCT Register EV charge points at domestic premises with status Connected (repeat notifications counted once; all ratings, no 7.6 kW cut-off). Public: ZapMap snapshot devices and connectors by first-listing month (not installation dates). Series are different units and are never added together. No DFES charger forecast exists.';"),
    ("name: 'Cumulative chargers',", "name: 'Domestic charger notifications since 1 April 2025 (LCT Register)',"),
    ("chartTitle = 'Monthly EV Charger Installations';", "chartTitle = 'EV Chargers: Monthly Notifications and Public Listings';"),
    ("chartTitle = 'Cumulative Charger Installations Since 1 April 2025';", "chartTitle = 'EV Chargers: Cumulative Since 1 April 2025';"),
    ("""                    <div class="chart" id="stockChart"></div>
                    <div class="chart-caveat" id="stockCaveat"></div>
                </div>
            </div>""", """                    <div class="chart" id="stockChart"></div>
                    <div class="chart-caveat" id="stockCaveat"></div>
                </div>
                <div class="chart-container" id="reviewLtSection">
                    <div class="chart-title" id="reviewLtTitle">Long-Term Forecast to 2050</div>
                    <div class="chart" id="reviewLtChart"></div>
                    <div class="chart-caveat" id="reviewLtNote"></div>
                </div>
                <div class="chart-container" id="reviewSensSection" style="display: none;">
                    <div class="chart-title" id="reviewSensTitle"></div>
                    <div class="chart-caveat" id="reviewSensNote" style="margin:0 0 8px"></div>
                    <div class="chart" id="reviewSensChart"></div>
                    <div id="reviewSensTable" style="overflow-x:auto;margin-top:8px"></div>
                </div>
            </div>"""),
    ('<label id="showSmmtLabel"><input type="checkbox" id="showSmmt" checked> SMMT nowcast</label>',
     '<label id="showSmmtLabel"><input type="checkbox" id="showSmmt" checked> SMMT nowcast</label>\n                    '
     '<label id="showSensLabel" title="ED3 submitted sensitivities (not DFES scenarios); shown to the latest actual month here, in full in the sensitivity charts"><input type="checkbox" id="showSens" checked> Sensitivity</label>\n                    '
     '<label id="reviewBasisLabel" title="HT / HTB basis. Rebased (default): HT and HTB start at the DFES 31 March 2025 value of the area and show their own growth since then. As published: HT and HTB at their published levels. The EV actual is always the published C1 stock (its line starts at the DFES 31 March 2025 value); DFES is always as published.">'
     '<select id="reviewBasis" style="padding:2px 4px;font-size:0.9em"><option value="rebased" selected>HT / HTB rebased (default)</option><option value="published">HT / HTB as published</option></select></label>'),
    ("const periods = monthlyData.map(d => d.period);", "monthlyData = reviewClipRows(monthlyData);   // review: actuals charts end at the latest actual month\n            const periods = monthlyData.map(d => d.period);"),
    ("const periods = stockData.map(d => d.period);", "stockData = reviewClipRows(stockData);\n            const periods = stockData.map(d => d.period);"),
    ("monthlyData = hpDisplayRows(monthlyData);", "monthlyData = reviewHpChartRows(monthlyData);"),
    ("stockData = hpDisplayRows(stockData);", "stockData = reviewHpChartRows(stockData);"),
    ("const boundaries = series.observed.map(p => p.period).concat(evSmmtQuarterEnds(series));",
     "const boundaries = reviewEvBoundaries(series.observed.map(p => p.period).concat(evSmmtQuarterEnds(series)));"),
    ("Plotly.newPlot('evCumulativeChart', traces,", "reviewEvSens(traces, 'cumulative', series);\n            Plotly.newPlot('evCumulativeChart', traces,"),
    ("""            layout.barmode = 'group';
            Plotly.newPlot('monthlyChart', traces, layout, { responsive: true });""", """            layout.barmode = 'group';
            reviewEvSens(traces, 'quarterly', series);
            Plotly.newPlot('monthlyChart', traces, layout, { responsive: true });"""),
    ("Plotly.newPlot('stockChart', traces, evDateLayout(", "reviewEvSens(traces, 'stock', series);\n            Plotly.newPlot('stockChart', traces, evDateLayout("),
    ('<div class="kpis-section" id="kpis"></div>', '<div class="kpis-section" id="kpis"></div>\n            <div id="reviewNote" style="margin:-6px 0 16px;padding:8px 12px;background:#f1f3f9;border-left:3px solid #667eea;border-radius:4px;font-size:13px;line-height:1.45"></div>'
                                                   '\n            <div id="reviewKey" style="margin:0 0 16px;padding:8px 12px;background:#fff;border:1px solid #e0e0e0;border-radius:4px;font-size:12.5px;line-height:1.45"></div>'),
    # v1.7 (approved 2026-12-08): dashboard / LAEP accuracy overview tabs
    ("""            <!-- Controls -->
            <div class="controls-section">""", """            <div id="reviewTabs" style="display:flex;gap:8px;margin:0 0 16px;flex-wrap:wrap">
                <button type="button" class="review-tab active" data-tab="dashboard">Dashboard</button>
                <button type="button" class="review-tab" data-tab="overview" title="EV and Heat Pump: actual vs DFES 2026, HT and HTB for every LAEP at 31 March 2026 (HT / HTB rebased; EV actual published)">LAEP accuracy overview</button>
            </div>
            <div id="reviewOverview" style="display:none"></div>
            <!-- Controls -->
            <div class="controls-section">"""),
    # A5 coverage wording (the count comes from the LA-LAEP lookup; the build checks it equals the embedded coverage text)
    ('<p class="laep-note">LAEP coverage currently available for 62 councils (63.8% of UKPN LSOAs)</p>',
     '<p class="laep-note" id="reviewLaepNote">__LAEP_COVERAGE__</p>'),
    ('<button class="geo-btn" data-level="LAEP">LAEP</button>', '<button class="geo-btn" data-level="LAEP">LAEP</button>\n                        <button class="geo-btn" data-level="LSOA" title="Review build only">LSOA (review)</button>'),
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
     "caveat = 'Cumulative domestic notified chargers since 1 April 2025 (LCT Register, Connected; one continuous total across financial years), with public devices first listed on ZapMap shown separately (snapshot-based; removed devices absent). No DFES charger forecast exists.';"),
    ("""                kpis.push({
                    label: 'FY Total Capacity',
                    value: (lastMonth.actual_cumulative_kw / 1000).toLocaleString(undefined, {maximumFractionDigits: 1}),
                    unit: 'MW (cable rating)'
                });""",
     """                kpis.push({
                    label: 'Charger Ratings (sum)',
                    value: (lastMonth.actual_cumulative_kw / 1000).toLocaleString(undefined, {maximumFractionDigits: 1}),
                    unit: 'MW, sum of domestic charger ratings FY to date (not demand)'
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
                    unit: 'Connected, deduplicated (LCT Register); not verified unique devices'"""),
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
    monthly = ("document.getElementById('monthlyCaveat').textContent = 'Actuals are monthly domestic heat pump installations (MCS and LCT Register). "
               "DFES, Holistic Transition and Holistic Transition Basic monthly values are month-on-month changes in interpolated stock (12 equal "
               "steps per regulatory year) and are not rebased to actuals.';")
    stock = ("caveat = 'Where a DFES 2026 31 March 2025 stock exists, the installed position adds cumulative domestic heat pump installations "
             "since 1 April 2025 to it, as one continuous total across financial years (not re-anchored to later DFES 31 March values). "
             "DFES, Holistic Transition and Holistic Transition Basic are independent interpolated stock trajectories and "
             "are not rebased to actuals.';")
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
                    unit: 'MCS + LCT Register additions (≤4 kW)'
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
             "document.getElementById('monthlyCaveat').textContent = 'Solar PV installations of 4 kW or less: MCS-certified installations "
             "(Total Installed Capacity, kW) plus LCT Register Connected installations (Generation_Rating, kW) whose meter (MPAN) has no MCS "
             "solar record in any month, and that are not a postcode, date and capacity match to an MCS solar record with an unusable "
             "MPAN (one MCS record removes at most one). Installations above "
             "4 kW or without a recorded capacity are excluded. Hover a point for the MCS / LCT Register split. The DFES 2026 Holistic "
             "Transition ≤4 kW rooftop band (annual additions / 12) is a reference only and is not used to judge performance. "
             "Utility-scale (≥1 MW) solar is reported separately.';"),
            ("const openingCapacity = 0;   // no DFES opening exists for the MCS domestic-assumed population",
             "const openingCapacity = 0;   // no DFES opening exists for this series (review v1.9: Solar PV <= 4 kW)"),
            ("name: 'MCS cumulative capacity added (kWp DC)',",
             "name: 'Solar PV ≤4 kW installations: cumulative capacity added since 1 April 2025 (kW; MCS + LCT Register additions)',"),
            ("name: 'DFES 2026 HT ≤4 kW band, cumulative uptake (reference; different population)',",
             "name: 'DFES 2026 HT ≤4 kW band, cumulative uptake since 1 April 2025 (reference only)',"),
            ("yAxisTitle = 'Cumulative capacity added (MCS kWp DC; DFES kW)';", "yAxisTitle = 'Cumulative capacity added (kW)';"),
            ("caveat = 'Cumulative MCS array capacity (kWp, DC) added since 1 April. No installed-capacity position is shown because DFES "
             "has no opening for this population; the ≤4 kW band line is a reference only.';",
             "caveat = 'Cumulative capacity (kW) of Solar PV installations of 4 kW or less added since 1 April 2025: MCS plus LCT Register "
             "additions, one continuous total across financial years (hover for the split). No installed-capacity position is shown because "
             "DFES has no opening for this series; the ≤4 kW band line is a reference only and accumulates its own annual uptake / 12 per "
             "month over the same months.';")]


def _transform(page, data_js, extras_js, meta, vendor_dir):
    eol = "\r\n" if "\r\n" in page else "\n"
    out = page
    for old, new in PAGE_REPLACEMENTS + _hp_page_replacements() + _solar_page_replacements():
        old_e, new_e = old.replace("\n", eol), new.replace("\n", eol)
        if out.count(old_e) != 1:
            raise BuildError(f"review anchor not found exactly once ({out.count(old_e)}): {old.strip()[:80]!r}")
        out = out.replace(old_e, new_e)
    out = out.replace("__REVIEW_JS__", REVIEW_JS.replace("\n", eol)).replace("__SELFTEST_JS__", SELFTEST_JS.replace("\n", eol))
    if out.count("__LAEP_COVERAGE__") != 1 or not meta.get("laep_coverage"):
        raise BuildError("LAEP coverage wording placeholder not found exactly once, or no coverage text")
    out = out.replace("__LAEP_COVERAGE__", html_escape(meta["laep_coverage"]))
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
    body = out.index("<body")
    bend = out.index(">", body) + 1
    out = out[:bend] + BANNER.replace("__BANNER__", BANNER_TEXT).replace("__VERSION__", REVIEW_VERSION).replace(
        "__BUILT__", meta["built_at"]).replace("__VINT__", meta["vintage_line"]) + out[bend:]
    return out


# ------------------------------------------------------------------ build
def build(out_dir, mcs_candidate, charger_candidate, workspace=None, vendor_dir=None, progress=print, ev_split=None, c1_workspace=None):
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
        progress(f"EV: buses and HGVs excluded from the C1 actuals and the SMMT nowcast (split {ev_split})")
        pre_ev = {r: _sha(b) for r, b in files.items()}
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
        # heat pump sensitivity baseline = the installed-position value the page shows at 31 March 2026:
        # DFES 31 March 2025 stock (UKPN Total: network-level) + installations in FY 2025/26 (Total HP Type only).
        # Candidates spanning several financial years carry one DFES opening per year: only the 31 March 2025 one is used.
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
        extras["sens"] = RF.sensitivities(lt["hp"], lt["ev"], hp_base)
        # v1.7 (approved 2026-12-08): common DFES 31 March 2025 baseline and forecast-accuracy figures, from the embedded files
        progress("forecast accuracy (HT / HTB rebased to the DFES 31 March 2025 value; EV actual published; cards and LAEP overview)")
        from data_manager import review_accuracy as RA
        from data_manager import review_status as RS_
        ev_latest = RS_.detect_cutoffs(lambda rel: files.get(rel)).get("ev_actual")
        extras["acc"] = RA.build(files, hp_ukpn, os.path.join(REPO, "lookups", "LA-LAEP lookup.csv"), ev_latest=ev_latest)
        if extras["acc"]["coverage"]["las"] != sum(1 for l in st.geo.ukpn_lads if st.geo.lad_laep.get(l)):
            raise BuildError("LAEP coverage: the LA-LAEP lookup count differs from the UKPN LAs with an LAEP")
        lt_info = {"years": [RF.YEARS[0], RF.YEARS[-1]], "final_fy": RF.fy_label(RF.YEARS[-1]), "solar_lsoas": solar_info["lsoas"],
                   "sensitivities": {"hp": dict(RF.HP_SENS, baseline="actual-based installed position at 31 March 2026",
                                                months=list(RF.HP_MONTHS)), "ev": dict(RF.EV_SENS, months=list(RF.EV_MONTHS))},
                   "hp_baselines_network": {g: extras["sens"]["hp"]["dno"][g]["base"] for g in ("UKPN Total", "EPN", "LPN", "SPN")},
                   "hp_no_baseline": {lvl: sorted(g for g, e in extras["sens"]["hp"].get(lvl, {}).items() if e["base"] is None) for lvl in ("dno", "la", "laep")},
                   "geographies": {k: {lvl: len(v) for lvl, v in lt[k].items()} for k in ("ev", "hp", "solar")}}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if {r: _sha_file(os.path.join(REPO, r)) for r in live_before} != live_before:
        raise BuildError("a live file changed during the build")
    progress("embedding data")
    emb = {rel: base64.b64encode(gzip.compress(b, 9, mtime=0)).decode("ascii") for rel, b in files.items()}
    built = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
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
    meta = {"built_at": built, "zapmap_snapshot": cman["zapmap"]["latest_added"][:10], "version": REVIEW_VERSION, "cutoffs": cutoffs,
            "laep_coverage": extras["acc"]["coverage"]["text"],
            "ukpn_las": len(las), "laep_las": sum(1 for l in las if st.geo.lad_laep.get(l)),
            "provisional": {"Heat Pump": ", ".join(prov.period), "Solar PV": ", ".join(prov.period),
                            "EV Chargers": ", ".join(cper[cper.status == "PROVISIONAL"].period),
                            "EV Vehicles": f"SMMT nowcast months after {smmt.get('baseline_period')} (to {smmt_last})"},
            "vintage_line": (f"EV C1 actuals to {ev_meta.get('latest_actual_period')} excl. buses & HGVs · SMMT nowcast to {smmt_last} (provisional) · "
                             f"MCS to {man['months'][-1]} · LCT Register {man['lct_register']['latest_modified']} · "
                             f"ZapMap listed at {cman['zapmap']['latest_added'][:10]} · DFES 2026 Holistic Transition"),
            "rows": [["Build", f"{built}; review only; not live"],
                     ["EV (vehicles)", f"C1 actuals to {ev_meta.get('latest_actual_period')} (live release files) EXCLUDING BUSES AND HGVs: EV body-type "
                                       f"split {ev_split} (seal {split_man['seal_sha256'][:16]}; DfT VEH0142 shares); SMMT provisional nowcast "
                                       f"{smmt.get('candidate_id')} (baseline {smmt.get('baseline_period')}; "
                                       + ("buses and HGVs of the baseline period subtracted, held flat" if ev_rep["nowcast"].get("state") == "adjusted"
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
                     ["Not shown", "LSOA-level extra series (public chargers, Solar PV MCS / LCT Register split) - LSOA view shows the main series only"]],
            "ev_exclusion": {"note": EX.NOTE, "split_id": ev_split, "seal": split_man["seal_sha256"], "excluded": list(EX.EXCLUDED),
                             "nowcast": ev_rep["nowcast"].get("state"), "expected": EX.page_expected(ev_review), "live": ev_live,
                             "anchor_period": EX.ANCHOR_PERIOD, "anchor_dfes": ev_dfes, "source": EX.source_text(split_man)}}
    page = _transform(page, json.dumps(emb), json.dumps(extras, separators=(",", ":")), meta, vendor_dir)
    os.makedirs(out_dir, exist_ok=True)
    html = os.path.join(out_dir, "dashboard_review.html")
    with open(html, "w", encoding="utf-8", newline="") as f:
        f.write(page)
    manifest = {"version": REVIEW_VERSION, "ukpn_las": meta["ukpn_las"], "laep_las": meta["laep_las"], "built_at": built, "command": f"python -m data_manager.review_build --out {os.path.relpath(out_dir, REPO)} "
                                              f"--mcs-candidate {mcs_candidate} --charger-candidate {charger_candidate} --ev-split {ev_split}",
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
                "live_inputs_sha256": live_before, "embedded_files_sha256": {r: _sha(b) for r, b in files.items()},
                "embedded_uncompressed_bytes": sum(len(b) for b in files.values()),
                "dashboard_source_sha256": DP.SOURCE_DASHBOARD_SHA256, "presentation_patch_sha256": DP.PATCHED_DASHBOARD_SHA256,
                "vendor": {n: {"file": f, "sha256": s} for n, (f, s, _) in VENDOR.items()},
                "output": {"file": "dashboard_review.html", "bytes": os.path.getsize(html), "sha256": _sha_file(html)},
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
        RS.validate_selection(mcs_id, chg_id, store, REPO, ev_split=split_id, c1_workspace=a.c1_workspace)
    except RS.SelectionError as e:
        print(f"refused: {e}", file=sys.stderr)
        sys.exit(2)
    m = build(os.path.abspath(a.out), mcs_id, chg_id, store.root, a.vendor, ev_split=split_id, c1_workspace=a.c1_workspace)
    print(json.dumps({k: m[k] for k in ("built_at", "output", "mcs_candidate", "charger_candidate", "ev_bodytype")}, indent=1, default=str))


if __name__ == "__main__":
    main()

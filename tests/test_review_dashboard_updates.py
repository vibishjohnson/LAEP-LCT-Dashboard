"""
Review v1.10 - dashboard updates approved by the user 2026-12-17 (review builds only; the live dashboard.html and project/output_processed/**
are not touched): EV accuracy at the latest DfT quarter with forecasts interpolated between 31 March anchors, the EV estimate card, page
order (cards -> key -> charts -> notes), the EV cumulative chart removed, the EV monthly net change (DfT quarters split equally; SMMT-based
estimate months), hover labels wrapped / kept inside the page, "Home chargers (actual)", and the LAEP LSOA-list consistency check.
Synthetic fixtures; the dashboard.html and lookups are read only.
"""
import io
import json
import os
import re
import shutil
import subprocess
import types

import pandas as pd
import pytest

from data_manager import review_accuracy as RA
from data_manager import review_build as RB
from data_manager import review_laep_geo as LG

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INT = "project/output_processed/integration"
NODE = shutil.which("node")


def _js_function(src, name):
    i = src.index(f"function {name}(")
    j = src.index("{", i)
    depth = 0
    for k in range(j, len(src)):
        depth += {"{": 1, "}": -1}.get(src[k], 0)
        if depth == 0:
            return src[i:k + 1]
    raise AssertionError(name)


def _node(js):
    return json.loads(subprocess.run([NODE], input=js, capture_output=True, text=True, encoding="utf-8", check=True).stdout)


# ------------------------------------------------------------------ 1. accuracy at the latest DfT date, forecasts interpolated
def test_interpolation_is_linear_in_elapsed_days_between_31_march_anchors():
    assert RA.march_bracket("2026-06") == ("2026-03", "2027-03") and RA.march_bracket("2026-01") == ("2025-03", "2026-03")
    assert RA.march_bracket("2026-03") == ("2026-03", "2026-03")
    assert RA.month_end("2026-06").isoformat() == "2026-06-30" and RA.month_end("2028-02").isoformat() == "2028-02-29"
    v = RA.interp_linear(1000.0, 2460.0, "2026-03", "2027-03", "2026-06")
    assert v == pytest.approx(1000 + 1460 * 91 / 365)                          # 31 Mar -> 30 Jun 2026: 91 of 365 days
    assert RA.interp_linear(5.0, 9.0, "2026-03", "2026-03", "2026-03") == 5.0
    assert RA.interp_linear(None, 9.0, "2026-03", "2027-03", "2026-06") is None


def _inp(file_jun=None):
    """UKPN Total EV with anchors at 31 March 2025 / 2026 / 2027 and a file monthly row at 2026-06 (linear in days unless overridden)."""
    lin = lambda a, b: a + (b - a) * 91 / 365
    f = lambda a0, a1, a2: {"2025-03": a0, "2026-03": a1, "2026-06": lin(a1, a2) if file_jun is None else file_jun, "2027-03": a2}
    e = {"actual": {"2025-03": 700.0, "2026-03": 900.0, "2026-06": 950.0, "2027-03": None},
         "dfes": f(660.0, 970.0, 1300.0), "ht": f(710.0, 1010.0, 1350.0), "htb": f(710.0, 990.0, 1250.0)}
    return {"dno": {"UKPN Total": {"Total": e}}}


def test_ev_accuracy_at_the_latest_dft_quarter_uses_interpolated_forecasts():
    inp = _inp()
    worst = RA.interpolate_forecasts(inp, ["2026-03", "2026-06"])
    assert worst < 1e-12                                                       # the file row follows the same rule
    acc = RA.ev_accuracy(inp, ["2026-03", "2026-06"])
    e = acc["dno"]["UKPN Total"]["Total"]
    a = e["at"]["2026-06"]
    d = lambda a0, a1: a0 + (a1 - a0) * 91 / 365
    assert a["actual"] == 950.0 and a["interpolated_forecasts"] and not e["at"]["2026-03"]["interpolated_forecasts"]
    assert a["forecasts"]["dfes"] == pytest.approx(d(970, 1300))
    assert a["forecasts"]["ht"] == pytest.approx(660 + d(1010, 1350) - 710)      # rebased with the interpolated value
    assert a["series"]["dfes"]["pct"] == pytest.approx((950 - d(970, 1300)) / d(970, 1300) * 100)
    assert e["latest"] == {"period": "2026-06", "actual": 950.0}
    # a file row that is not on the straight line is replaced (and reported) - the interpolation is computed, not read
    inp2 = _inp(file_jun=1.0)
    assert RA.interpolate_forecasts(inp2, ["2026-06"]) > 0.5
    assert inp2["dno"]["UKPN Total"]["Total"]["dfes"]["2026-06"] == pytest.approx(d(970, 1300))
    assert inp2["dno"]["UKPN Total"]["Total"]["file"]["dfes"]["2026-06"] == 1.0


def test_no_baseline_entry_still_carries_the_latest_dft_value():
    inp = {"la": {"E1": {"Total": {"actual": {"2025-03": 5.0, "2026-06": 9.0}, "dfes": {"2025-03": 0.0, "2026-06": 3.0},
                                   "ht": {"2025-03": 0.0, "2026-06": 1.0}, "htb": {"2025-03": 0.0, "2026-06": 1.0}}}}}
    e = RA.ev_accuracy(inp, ["2026-06"])["la"]["E1"]["Total"]
    assert e["status"] == "no_dfes_baseline" and e["latest"] == {"period": "2026-06", "actual": 9.0} and "at" not in e


# ------------------------------------------------------------------ 2. estimate card data
def _csv_bytes(rows, cols):
    return pd.DataFrame(rows, columns=cols).to_csv(index=False).encode("utf-8")


def _smmt_files():
    cols = ["DNO", "EV_Type", "period", "value"]
    rows = []
    for d, k in (("EPN", 1), ("LPN", 2), ("SPN", 3)):
        for t, m in (("BEV", 100), ("PHEV", 10)):
            for i, p in enumerate(("2026-07", "2026-08", "2026-09")):
                rows.append([d, t, p, k * m + i])
    f = {f"{INT}/smmt_nowcast_dno.csv": _csv_bytes(rows, cols),
         f"{INT}/smmt_nowcast_la.csv": _csv_bytes([["E1", "BEV", "2026-07", 7]], ["LAD22CD", "EV_Type", "period", "value"]),
         f"{INT}/smmt_nowcast_laep.csv": _csv_bytes([], ["LAEP", "EV_Type", "period", "value"])}
    return f


def test_estimate_is_the_latest_estimate_month_per_geography_and_fuel():
    est = RA.ev_estimates(_smmt_files(), "2026-06")
    uk = est["dno"]["UKPN Total"]
    assert uk["Total"]["period"] == "2026-09" and uk["Total"]["value"] == (100 + 200 + 300 + 10 + 20 + 30) + 2 * 6
    assert uk["BEV"]["value"] == 600 + 6 and uk["PHEV"]["value"] == 60 + 6 and uk["Total"]["dft_period"] == "2026-06"
    assert est["dno"]["EPN"]["Total"]["monthly"] == {"2026-07": 110, "2026-08": 112, "2026-09": 114}
    assert set(est["la"]["E1"]) == {"BEV"}                                  # BEV only: no Total / PHEV estimate (never zero-filled)
    assert "laep" not in est
    assert RA.ev_estimates(_smmt_files(), "2026-09") == {}                  # nothing after the latest DfT quarter: no card


# ------------------------------------------------------------------ 5. monthly net change
def test_monthly_net_change_splits_each_dft_quarter_equally_then_uses_the_estimate():
    actual = {"2025-03": 716342.0, "2025-06": 760000.0, "2025-09": 800000.0, "2026-06": 900001.0}
    est = {"2026-07": 900100.0, "2026-08": 900150.5}
    out = RA.ev_monthly_change(actual, 661867.0, est)
    by = {p: (v, s) for p, v, s in out}
    assert [p for p, _, _ in out] == ["2025-04", "2025-05", "2025-06", "2025-07", "2025-08", "2025-09"] + \
        [f"{y}-{m:02d}" for y, m in ((2025, 10), (2025, 11), (2025, 12), (2026, 1), (2026, 2), (2026, 3), (2026, 4), (2026, 5), (2026, 6))] + ["2026-07", "2026-08"]
    # option B: the first quarter is measured from the DFES 31 March 2025 value (not the C1 value); exact division, decimals kept
    assert by["2025-04"] == (pytest.approx((760000 - 661867) / 3), "dft") and by["2025-04"][0] == by["2025-06"][0]
    assert sum(by[p][0] for p in ("2025-04", "2025-05", "2025-06")) == pytest.approx(760000 - 661867)
    # a 9-month gap between DfT values is spread over its 9 months
    gap = [by[p][0] for p in ("2025-10", "2025-11", "2025-12", "2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06")]
    assert all(v == pytest.approx(100001 / 9) for v in gap) and sum(gap) == pytest.approx(100001)
    assert by["2026-07"] == (pytest.approx(99.0), "estimate") and by["2026-08"] == (pytest.approx(50.5), "estimate")


def test_monthly_net_change_without_a_dfes_start_and_without_an_estimate():
    actual = {"2025-03": 658.0, "2025-06": 706.0, "2025-09": 730.0}
    for d0 in (None, 0, 0.0, float("nan")):
        out = RA.ev_monthly_change(actual, d0, {})
        assert [p for p, _, _ in out] == ["2025-07", "2025-08", "2025-09"] and all(v == pytest.approx(8.0) and s == "dft" for _, v, s in out)
    assert RA.ev_monthly_change({}, 5.0, {"2026-07": 9.0}) == []           # only the start: no change, the estimate needs a DfT value
    out = RA.ev_monthly_change({"2025-06": 10.0}, 4.0, {"2025-07": 13.0, "2025-08": None, "2025-09": 20.0})
    assert out[-1] == ["2025-07", 3.0, "estimate"] and len(out) == 4        # stops at a missing estimate month (never zero-filled)


# ------------------------------------------------------------------ 3, 4. page order, cumulative chart removed (static markup)
def _page():
    from data_manager.mcs import dashboard_patch as DP
    page = DP.patched_dashboard(open(os.path.join(REPO, "dashboard.html"), encoding="utf-8", newline="").read())
    meta = {"built_at": "t", "laep_coverage": "62 local authorities (districts, unitaries and London boroughs) in 14 LAEPs.",
            "header": {"title": RB.PAGE_TITLE, "updated": "17 December 2026", "latest": "Heat pumps and solar PV to October 2026"}}
    return RB._transform(page, "{}", "{}", meta, os.path.join(REPO, "review_build", "vendor"))


def test_page_order_cards_key_charts_then_every_note_and_no_cumulative_chart():
    out = _page()
    body = re.sub(r"<script\b.*?</script>|<style\b.*?</style>", " ", out, flags=re.S | re.I)
    pos = lambda s: body.index(s)
    assert pos('id="kpis"') < pos('id="reviewKey"') < pos('class="charts-section"') < pos('id="reviewNotes"') < pos('id="loadingMessage"')
    notes = body[pos('id="reviewNotes"'):pos('id="loadingMessage"')]
    charts = body[pos('class="charts-section"'):pos('id="reviewNotes"')]
    for nid in ("reviewNote", "reviewAccNote", "monthlyCaveat", "stockCaveat", "reviewLtNote", "reviewSensNote", "reviewSensTable", "reviewLaepNote"):
        assert body.count(f'id="{nid}"') == 1 and f'id="{nid}"' in notes, nid
    assert "chart-caveat" not in charts and 'id="reviewNote"' not in body[:pos('class="charts-section"')]
    assert 'id="monthlyChartContainer"' in charts and 'id="stockChartContainer"' in charts and 'id="reviewSensChart"' in charts
    assert "evCumulativeChart" not in body and "Cumulative Net Stock Additions" not in body               # removed (markup)
    ctrl = body[pos('class="controls-section"'):pos('id="kpis"')]
    assert "laep-note" not in ctrl                                                                    # LAEP coverage moved to the notes
    # script (outside the self-test, whose checks name the removed elements): the page's cumulative chart is never drawn
    scr = out.replace(RB.SELFTEST_JS.replace("__DENY__", json.dumps(RB.DENYLIST + RB.JARGON)).replace("\n", "\r\n" if "\r\n" in out else "\n"), "")
    assert "updateEvCumulativeChart(series, emptyMessage);" not in scr and "evCumulativeChartContainer" not in scr
    assert "function updateEvCumulativeChart(series, emptyMessage) {   // review v1.10: chart removed" in scr
    assert "'evCumulativeChart'" not in RB.REVIEW_JS.split("function reviewEvActualHover")[0]
    assert "updateEvQuarterlyChangeChart = reviewEvMonthlyChart;" in RB.REVIEW_JS


@pytest.mark.skipif(not NODE, reason="node not available")
def test_ev_charts_reordered_stock_first_and_back():
    src = RB.REVIEW_JS
    js = """
function mk(id) { return { id, parentNode: null, get nextElementSibling() { const s = this.parentNode.kids; return s[s.indexOf(this) + 1] || null; } }; }
const parent = { kids: [], insertBefore(a, b) { this.kids.splice(this.kids.indexOf(a), 1); this.kids.splice(this.kids.indexOf(b), 0, a); } };
const notesP = { kids: [], insertBefore: parent.insertBefore };
const els = {}; ['monthlyChartContainer', 'stockChartContainer', 'other'].forEach(i => { els[i] = mk(i); els[i].parentNode = parent; parent.kids.push(els[i]); });
['monthlyCaveatBlock', 'stockCaveatBlock'].forEach(i => { els[i] = mk(i); els[i].parentNode = notesP; notesP.kids.push(els[i]); });
const document = { getElementById: id => els[id] || null };
let currentTech = 'EV Vehicles';
""" + _js_function(src, "reviewOrderCharts") + """
const out = {};
reviewOrderCharts(); out.ev = parent.kids.map(k => k.id).concat(notesP.kids.map(k => k.id));
currentTech = 'Heat Pump'; reviewOrderCharts(); out.hp = parent.kids.map(k => k.id).concat(notesP.kids.map(k => k.id));
console.log(JSON.stringify(out));
"""
    o = _node(js)
    assert o["ev"] == ["stockChartContainer", "monthlyChartContainer", "other", "stockCaveatBlock", "monthlyCaveatBlock"]
    assert o["hp"] == ["monthlyChartContainer", "stockChartContainer", "other", "monthlyCaveatBlock", "stockCaveatBlock"]


# ------------------------------------------------------------------ 2. estimate card (page)
@pytest.mark.skipif(not NODE, reason="node not available")
def test_estimate_card_label_value_and_plain_wording_hidden_without_estimate():
    src = RB.REVIEW_JS
    js = ("let showSmmt = true, currentEvSubtype = 'Total', geo = ['dno', 'UKPN Total'];\nconst reviewGeoKey = () => geo;\n"
          "const __REVIEW_META = { ev_exclusion: { nowcast: 'adjusted' } };\n"
          "const REVIEW_ACC = { ev_estimate: { dno: { 'UKPN Total': { Total: { period: '2026-11', value: 1078026, dft_period: '2026-06' } } } } };\n"
          "const REVIEW_MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];\n"
          + "\n".join(_js_function(src, f) for f in ("reviewMonthName", "reviewMonLabel", "reviewEstimateEntry", "reviewEstimateCard")) + """
const out = {};
let k = []; reviewEstimateCard(k); out.card = k;
showSmmt = false; k = []; reviewEstimateCard(k); out.off = k.length;
showSmmt = true; geo = ['la', 'E1']; k = []; reviewEstimateCard(k); out.none = k.length;
console.log(JSON.stringify(out));
""")
    o = _node(js)
    c = o["card"][0]
    assert c["label"] == "Estimate · Nov 2026" and 'data-value="1078026"' in c["value"] and "1,078,026" in c["value"] and "provisional" in c["value"]
    assert c["unit"] == "Estimate from DfT June 2026 figures plus new-vehicle registrations (SMMT); provisional"
    assert not RB.deny_hits(c["label"] + " " + c["unit"])
    assert o["off"] == 0 and o["none"] == 0


# ------------------------------------------------------------------ 5. monthly chart key / hover wording (page)
@pytest.mark.skipif(not NODE, reason="node not available")
def test_monthly_net_change_key_and_hover_wording():
    src = RB.REVIEW_JS
    js = ("const REVIEW_T0 = '2025-03';\n" + "\n".join(_js_function(src, f) for f in (
        "reviewMonthName", "reviewMonthsAfter", "reviewMonShort", "reviewSigned", "reviewNetHover", "reviewEstimateKeyText", "reviewPrevMonth")) + """
const obs = [{period: '2025-03'}, {period: '2025-06'}, {period: '2025-09'}];
console.log(JSON.stringify({ key: reviewEstimateKeyText('2026-06'), m: reviewMonthsAfter('2025-11', '2026-02'), prev: [reviewPrevMonth('2026-01'), reviewPrevMonth('2026-07')],
  hov: reviewNetHover([['2025-04', 1, 'dft'], ['2025-08', 2, 'dft'], ['2026-07', 3, 'estimate']], obs, 54475) }));
""")
    o = _node(js)
    assert o["key"] == "Months after June 2026 use the SMMT-based estimate (provisional); replaced by DfT figures when published"
    assert o["m"] == ["2025-12", "2026-01", "2026-02"] and o["prev"] == ["2025-12", "2026-06"]
    assert "split equally over its 3 months" in o["hov"][0] and "DFES 31 March 2025" in o["hov"][0] and "+54,475" in o["hov"][0]
    assert "DFES" not in o["hov"][1] and o["hov"][2].startswith("SMMT-based estimate (provisional)")
    assert not RB.deny_hits(json.dumps(o, ensure_ascii=False))


# ------------------------------------------------------------------ 6. hover labels: wrapped, left-aligned
@pytest.mark.skipif(not NODE, reason="node not available")
def test_hover_descriptions_are_wrapped_outside_tags_and_placeholders():
    src = RB.REVIEW_JS
    long = "word " * 40
    js = "const REVIEW_HOVER_WRAP = 56;\n" + _js_function(src, "reviewWrapHover") + """
const ht = '<b>Actual</b> %{y:,.0f} · %{customdata}<br><span style="font-size:10px">""" + long + """</span><extra></extra>';
console.log(JSON.stringify({ w: reviewWrapHover(ht), short: reviewWrapHover('<b>A</b> %{y}<extra></extra>'), none: reviewWrapHover(null),
  ex: reviewWrapHover('""" + long + """<extra>ED3 sensitivity</extra>') }));
"""
    o = _node(js)
    assert o["ex"].endswith("<extra>ED3 sensitivity</extra>")                  # the trace name in <extra> is never wrapped
    lines = o["w"].split("<br>")
    vis = [re.sub(r"<[^>]+>", "", ln) for ln in lines]
    assert len(lines) >= 4 and max(len(v) for v in vis) <= 56 + 6
    assert "%{y:,.0f}" in o["w"] and "%{customdata}" in o["w"] and '<span style="font-size:10px">' in o["w"] and o["w"].endswith("<extra></extra>")
    assert o["short"] == "<b>A</b> %{y}<extra></extra>" and o["none"] is None
    legend = src[src.index("function reviewLegendify("):src.index("const reviewNewPlotBase")]
    assert "reviewWrapHover(c.hovertemplate)" in legend and "align: 'left'" in legend


# ------------------------------------------------------------------ 10, 11. default area on level switch; no duplicate selector options
@pytest.mark.skipif(not NODE, reason="node not available")
def test_council_list_unique_by_code_sorted_by_name_and_page_cause_reproduced():
    page = open(os.path.join(REPO, "dashboard.html"), encoding="utf-8").read()
    i = page.index("laCouncils = [...new Set(laData.map(")
    expr = page[i + len("laCouncils = "):page.index(";", i)]                 # the page's own expression (read only)
    src = RB.REVIEW_JS
    js = ("const laData = [{LAD22CD: 'E2', LAD22NM: 'Bravo'}, {LAD22CD: 'E1', LAD22NM: 'Alpha'}, {LAD22CD: 'E2', LAD22NM: 'Bravo'}, {LAD22CD: 'E1', LAD22NM: 'Alpha'},"
          " {LAD22CD: 'E3', LAD22NM: null}, {LAD22CD: 'E1', LAD22NM: 'Alpha'}];\n"
          f"const pageList = {expr};\n" + _js_function(src, "reviewUniqueCouncils") + """
const opts = [];
const sel = { value: 'E2', get options() { return opts; }, remove(i) { opts.splice(i, 1); }, appendChild(o) { opts.push(o); } };
const document = { createElement: () => ({ value: '', textContent: '' }) };
""" + _js_function(src, "reviewFillSelect") + """
const u = reviewUniqueCouncils(laData);
reviewFillSelect(sel, u.concat(u).map(c => ({ value: c.code, label: c.name })), 'Select a council...');
reviewFillSelect(sel, u.map(c => ({ value: c.code, label: c.name })), 'Select a council...');
console.log(JSON.stringify({ page: pageList.map(c => c.code), u, opts: opts.map(o => [o.value, o.textContent]), kept: sel.value }));
""")
    o = _node(js)
    assert o["page"] == ["E1", "E1", "E1", "E2", "E2"]                       # the cause: one option per data row (Set of new objects)
    assert o["u"] == [{"code": "E1", "name": "Alpha"}, {"code": "E2", "name": "Bravo"}]
    assert o["opts"] == [["", "Select a council..."], ["E1", "Alpha"], ["E2", "Bravo"]] and o["kept"] == "E2"   # cleared and rebuilt, no repeats


@pytest.mark.skipif(not NODE, reason="node not available")
def test_default_area_on_level_switch():
    src = RB.REVIEW_JS
    js = _js_function(src, "reviewDefaultArea") + """
const ctx = { councils: [{code: 'E2', name: 'Alpha'}, {code: 'E1', name: 'Bravo'}, {code: 'E3', name: 'Charlie'}], laeps: ['A LAEP', 'B LAEP'],
              laepLas: { 'A LAEP': ['E1'], 'B LAEP': ['E3', 'E2'] }, lsoas: ['L1', 'L2', 'L3'], lsoaLaep: { L2: 'B LAEP', L3: 'A LAEP' } };
const at = (level, prev) => reviewDefaultArea(prev, Object.assign({ level }, ctx));
console.log(JSON.stringify([at('LA', null), at('LAEP', null), at('LSOA', null), at('LAEP', { la: 'E1' }), at('LA', { laep: 'B LAEP' }),
  at('LSOA', { laep: 'A LAEP' }), at('LAEP', { lsoa: 'L2' }), at('LSOA', { la: 'E3' }), reviewDefaultArea(null, { level: 'LA', councils: [] }), at('Network', null)]));
"""
    assert _node(js) == ["E2", "A LAEP", "L1", "A LAEP", "E2", "L3", "B LAEP", "L2", None, None]
    assert "updateDashboard = function () { try { reviewApplyDefaultArea(); }" in src
    assert "}, true));" in src[src.index("let reviewPrevSel = null;"):src.index("function reviewDefaultArea(")]          # capture: before the page's reset
    assert "loadLaData = reviewOnce(reviewWithLaOptions(loadLaData));" in src
    assert "not available for individual LSOAs" in src


# ------------------------------------------------------------------ 7. charger label
def test_home_charger_label_in_key_cards_and_selector():
    assert RA.PLAIN_ACTUAL["EV Chargers"].startswith("Home chargers (actual) – ")
    src = RB.REVIEW_JS
    assert "k.label = 'Home chargers (actual)';" in src and "'Home Chargers Notified (FY)'" not in src
    assert "currentTech === 'EV Chargers' ? 'Home chargers (actual)' : 'Actual'" in src
    assert "[/^Domestic charger notifications/, 'Home chargers (actual)', 'actual']" in src


# ------------------------------------------------------------------ 8. LAEP LSOA-list consistency
class _Geo:
    def __init__(self, lsoa, lad_laep):
        self.lsoa, self.lad_laep = lsoa, lad_laep
        self.ukpn_lsoas = sorted(c for c, r in lsoa.items() if r[0] in ("EPN", "LPN", "SPN"))


def _laep_fixture(tmp_path, boundary_value=0.0, c1_laep_override=None):
    """Two LAEPs: A (LAD L1: LSOAs a1, a2) and B (LAD L2: b1). The forecast geography also maps x1 (an LSOA outside UKPN) to A."""
    geo = _Geo({"a1": ("EPN", "L1", "n"), "a2": ("EPN", "L1", "n"), "b1": ("SPN", "L2", "n"), "x1": ("SSEN", "L1", "n")},
               {"L1": "A LAEP", "L2": "B LAEP"})
    gl = tmp_path / "geography_lookup.csv"
    pd.DataFrame({"LSOA21CD": ["a1", "a2", "b1", "x1"], "LAEP": ["A LAEP", "A LAEP", "B LAEP", "A LAEP"]}).to_csv(gl, index=False)
    c1 = tmp_path / "c1.csv"
    rows = []
    for p in ("2026-03", "2026-06"):
        for c, lp, v in (("a1", "A LAEP", 10), ("a2", "A LAEP", 20), ("b1", "B LAEP", 5)):
            for t in ("BEV", "PHEV"):
                rows.append([p, c, (c1_laep_override or {}).get(c, lp), t, v])
    pd.DataFrame(rows, columns=["period", "LSOA21CD", "LAEP", "EV_Type", "final_estimated_stock"]).to_csv(c1, index=False)
    sd = tmp_path / "split"
    sd.mkdir()
    pd.DataFrame([["2026-06", "a1", "BEV", "Buses", 1], ["2026-06", "a1", "BEV", "Cars", 9]],
                 columns=["period", "LSOA21CD", "Fuel", "BodyType", "ev_count"]).to_csv(sd / "ev_bodytype_lsoa.csv", index=False)
    ev_laep = lambda bus: _csv_bytes([[p, lp, t, v - (bus if (p, lp, t) == ("2026-06", "A LAEP", "BEV") else 0)]
                                      for p in ("2026-03", "2026-06") for lp, v in (("A LAEP", 30), ("B LAEP", 5)) for t in ("BEV", "PHEV")],
                                     ["period", "LAEP", "EV_Type", "value"])
    cmp_l = _csv_bytes([["2026-04", "Heat Pump", "a1", 2], ["2026-04", "Heat Pump", "a2", 1], ["2026-04", "Heat Pump", "b1", 4]],
                       ["period", "tech_type", "LSOA21CD", "actual_install_count"])
    cmp_p = _csv_bytes([["2026-04", "Heat Pump", "A LAEP", 3], ["2026-04", "Heat Pump", "B LAEP", 4]], ["period", "tech_type", "LAEP", "actual_install_count"])
    hpa = _csv_bytes([["2026-04", "A LAEP", 3], ["2026-04", "B LAEP", 4]], ["period", "LAEP", "actual_install_count"])
    nf = lambda: _csv_bytes([[lp, typ, src, sc, "2025-03", True, 2024, v] for lp, v in (("A LAEP", 30.0), ("B LAEP", 5.0))
                             for typ in ("BEV", "PHEV") for src, sc in (("NESO", "HolisticTransition"), ("NESO", "HolisticTransitionBasic"))],
                            ["LAEP", "EV_Type", "forecast_source", "forecast_scenario", "period", "is_anchor", "source_year", "value"])
    hf = _csv_bytes([[lp, bb, "NESO", sc, "2025-03", True, 2024, v] for lp, v in (("A LAEP", 30.0), ("B LAEP", 5.0))
                     for bb in ("Lct_BB005", "Lct_BB006") for sc in ("HolisticTransition", "HolisticTransitionBasic")],
                    ["LAEP", "building_block_id", "forecast_source", "forecast_scenario", "period", "is_anchor", "source_year", "value"])
    files = {f"{INT}/ev_actuals_laep.csv": ev_laep(1), "project/output_processed/dashboard_comparison_lsoa.csv": cmp_l,
             "project/output_processed/dashboard_comparison_laep.csv": cmp_p, f"{INT}/hp_actuals_laep.csv": hpa,
             f"{INT}/monthly_forecast_laep.csv": nf(), f"{INT}/hp_monthly_forecast_laep.csv": hf}
    pre = dict(files, **{f"{INT}/ev_actuals_laep.csv": ev_laep(0)})
    neso = {}
    for k in LG.NESO_KEYS:
        p = tmp_path / f"neso_{'_'.join(k)}.csv"
        pd.DataFrame([["a1", 2024, 10.0], ["a2", 2024, 20.0], ["b1", 2024, 5.0], ["x1", 2024, boundary_value]],
                     columns=["LSOA21CD", "year", "forecast_value"]).to_csv(p, index=False)
        neso[k] = str(p)
    return geo, files, pre, str(c1), str(sd), str(gl), neso


def test_laep_lists_same_when_forecast_only_lsoas_carry_no_forecast(tmp_path):
    geo, files, pre, c1, sd, gl, neso = _laep_fixture(tmp_path)
    rep = LG.check(geo, pre, files, {}, {}, c1, sd, geography_lookup_path=gl, neso=neso, cache_dir=str(tmp_path / "cache"), latest="2026-06")
    rows = {r["laep"]: r for r in rep["rows"]}
    assert LG.authoritative(geo) == {"a1": "A LAEP", "a2": "A LAEP", "b1": "B LAEP"}
    assert rows["A LAEP"]["authoritative_lsoas"] == 2 and rows["A LAEP"]["forecast_geography_lsoas"] == 3 and rows["A LAEP"]["forecast_geography_only_lsoas"] == 1
    assert rows["A LAEP"]["forecast_geography_only_lsoa_codes"] == ["x1"] and rows["A LAEP"]["neso_boundary_lsoas_with_values"] == 0
    assert rows["A LAEP"]["verdict"].startswith("same list") and rows["B LAEP"]["verdict"] == "same list"
    assert rows["A LAEP"]["ev_actual_reaggregation_max_rel_diff"] == 0 and rows["A LAEP"]["ev_actual_excl_bus_hgv_reaggregation_max_rel_diff"] == 0
    assert rows["A LAEP"]["neso_ev_reaggregation_max_rel_diff"] == pytest.approx(0) and rows["A LAEP"]["hp_reaggregation_max_rel_diff"] == 0
    assert rep["excluded"] == {} and rep["status"] == "consistent"
    assert list(LG.table(rep).columns)[:2] == ["laep", "authoritative_lsoas"]


def test_laep_flagged_and_excluded_when_lists_differ_or_cannot_be_confirmed(tmp_path):
    geo, files, pre, c1, sd, gl, neso = _laep_fixture(tmp_path, boundary_value=7.0)       # the outside-UKPN LSOA carries a forecast
    rep = LG.check(geo, pre, files, {}, {}, c1, sd, geography_lookup_path=gl, neso=neso, cache_dir=str(tmp_path / "c1"), latest="2026-06")
    assert rep["excluded"] == {"A LAEP": LG.REASON_DIFFERS} and rep["status"] == "flagged"
    rep2 = LG.check(geo, pre, files, {}, {}, c1, sd, geography_lookup_path=gl, neso=None, latest="2026-06")   # NESO files not available
    assert rep2["excluded"] == {"A LAEP": LG.REASON_UNVERIFIED}
    m = tmp_path / "m"
    m.mkdir()
    geo, files, pre, c1, sd, gl, neso = _laep_fixture(m, c1_laep_override={"b1": "A LAEP"})
    rep3 = LG.check(geo, pre, files, {}, {}, c1, sd, geography_lookup_path=gl, neso=neso, cache_dir=str(tmp_path / "c3"), latest="2026-06")
    assert "A LAEP" in rep3["excluded"] and "B LAEP" in rep3["excluded"]                  # actual aggregated on a different list


def test_real_lookups_hounslow_has_18_forecast_geography_lsoas_and_8_authoritative():
    """Read only: the integration geography (forecast files) names 18 Hounslow LSOAs, the authoritative list 8 (10 outside UKPN)."""
    from data_manager.mcs import geography
    g = geography.load(REPO)
    auth = LG.authoritative(g)
    gl = pd.read_csv(os.path.join(REPO, *LG.GEOGRAPHY_LOOKUP.split("/")), dtype=str)
    G = set(gl[gl.LAEP == "Hounslow LAEP"].LSOA21CD)
    A = {c for c, v in auth.items() if v == "Hounslow LAEP"}
    assert len(G) == 18 and len(A) == 8 and A <= G and all(g.lsoa.get(c, ("",))[0] not in ("EPN", "LPN", "SPN") for c in G - A)


# ------------------------------------------------------------------ user decisions 2026-12-17: (A) LAEP accuracy over LSOAs with forecast data; (B) coverage wording
def _cmp_fixture(tmp_path):
    geo, files, pre, c1, sd, gl, _ = _laep_fixture(tmp_path)
    yc = [f"y{y}" for y in range(2024, 2051)]
    row = lambda c, k, base: [c, k] + [base + i for i in range(len(yc))]
    ev_l = pd.DataFrame([row(c, k, b) for c, b in (("a1", 10.0), ("a2", 20.0), ("b1", 5.0)) for k in ("BEV_CARS", "PHEV_CARS")], columns=["LSOA21CD", "key"] + yc)
    hp_l = pd.DataFrame([row(c, k, b) for c, b in (("a1", 3.0), ("a2", 4.0), ("b1", 1.0)) for k in ("Lct_BB005", "Lct_BB006")], columns=["LSOA21CD", "key"] + yc)
    neso = {}
    for k in LG.NESO_KEYS:              # a2 has no NESO rows (as Hounslow's 2 unassigned LSOAs): A LAEP compares 1 of 2 LSOAs
        neso[k] = pd.DataFrame([[c, y, v + (y - 2024)] for c, v in (("a1", 11.0), ("b1", 6.0)) for y in range(2024, 2051)], columns=["LSOA21CD", "year", "forecast_value"])
    op = tmp_path / "hp_opening_lsoa.csv"
    pd.DataFrame({"LSOA21CD": ["a1", "a2", "b1"], "opening": [6.0, 8.0, 2.0]}).to_csv(op, index=False)
    months = [f"2025-{m:02d}" for m in range(4, 13)] + [f"2026-{m:02d}" for m in range(1, 4)]
    files = dict(files, **{"project/output_processed/dashboard_comparison_lsoa.csv": _csv_bytes(
        [[p, "Heat Pump", c, n] for p in months for c, n in (("a1", 1), ("a2", 2), ("b1", 1))], ["period", "tech_type", "LSOA21CD", "actual_install_count"])})
    return geo, files, c1, sd, ev_l, hp_l, neso, str(op)


def test_comparable_inputs_keep_only_lsoas_with_dfes_ht_and_htb_data(tmp_path):
    geo, files, c1, sd, ev_l, hp_l, neso, op = _cmp_fixture(tmp_path)
    cmp = LG.comparable_inputs(geo, files, c1, sd, ev_l, hp_l, neso, op, ["2025-03", "2026-03", "2026-06", "2027-03"], ["2025-03", "2026-03"])
    assert cmp["info"]["ev"]["A LAEP"] == {"lsoas": 1, "of": 2, "codes_excluded": ["a2"]} and cmp["info"]["ev"]["B LAEP"]["lsoas"] == 1
    e = cmp["ev"]["A LAEP"]["Total"]
    assert e["actual"]["2026-06"] == 10 + 10 - 1                  # a1 only (BEV + PHEV), minus a1's bus
    assert e["dfes"]["2025-03"] == 20.0 and e["dfes"]["2026-03"] == 22.0     # a1 BEV + PHEV cars, y2024 / y2025
    assert e["ht"]["2025-03"] == 22.0 and e["htb"]["2026-03"] == 24.0      # NESO a1 BEV + PHEV
    h = cmp["hp"]["A LAEP"]["Total"]
    assert h["opening"] == 6.0 and sum(v for p, v in h["installs"].items() if "2025-04" <= p <= "2026-03") == 12.0 and h["dfes"]["2025-03"] == 6.0


def test_laep_accuracy_entries_replaced_by_the_comparable_lsoas_headline_kept(tmp_path):
    geo, files, c1, sd, ev_l, hp_l, neso, op = _cmp_fixture(tmp_path)
    cmp = LG.comparable_inputs(geo, files, c1, sd, ev_l, hp_l, neso, op, ["2025-03", "2026-03", "2026-06", "2027-03"], ["2025-03", "2026-03"])
    # full-list entries (as the page's charts): A over a1 + a2
    full_ev = {"laep": {"A LAEP": {"Total": {"actual": {"2025-03": 60.0, "2026-03": 60.0, "2026-06": 59.0}, "dfes": {"2025-03": 60.0, "2026-03": 64.0, "2026-06": None, "2027-03": 68.0},
                                            "ht": {"2025-03": 22.0, "2026-03": 24.0, "2027-03": 26.0}, "htb": {"2025-03": 22.0, "2026-03": 24.0, "2027-03": 26.0}}}}}
    RA.interpolate_forecasts(full_ev, ["2026-03", "2026-06"])
    ev = RA.ev_accuracy(full_ev, ["2026-03", "2026-06"])
    hp = {"laep": {}}
    rep = RA.apply_comparable(ev, hp, {"ev": {"A LAEP": {"Total": cmp["ev"]["A LAEP"]["Total"]}}, "hp": {}, "info": {"ev": cmp["info"]["ev"]}}, ["2026-03", "2026-06"])
    e = ev["laep"]["A LAEP"]["Total"]
    assert rep["ev"]["A LAEP"]["replaced"] and e["comparable"] == {"lsoas": 1, "of": 2}
    assert e["dfes0"] == 20.0 and e["at"]["2026-06"]["actual"] == 19.0              # accuracy: a1 only
    assert e["headline"]["dfes0"] == 60.0 and e["headline"]["at"]["2026-06"]["actual"] == 59.0     # charts / headline card: every LSOA
    o = RA.overview(ev, {"A LAEP": {"informed": "No", "las": ["L1"]}}, T="2026-06")
    assert o["rows"][0]["comparable"] == {"lsoas": 1, "of": 2} and o["rows"][0]["actual"] == 19.0 and o["summary"]["all"]["n"] == 1


def test_comparable_recomputation_must_reproduce_unchanged_laeps(tmp_path):
    ev = {"laep": {"B LAEP": {"Total": {"status": "ok", "dfes0": 1.0, "at": {"2026-03": {"actual": 9.0, "forecasts": {"dfes": 5.0, "ht": 5.0, "htb": 5.0}}}}}}}
    data = {"B LAEP": {"Total": {"actual": {"2025-03": 1.0, "2026-03": 9.0}, "dfes": {"2025-03": 1.0, "2026-03": 5.0}, "ht": {"2025-03": 1.0, "2026-03": 5.0},
                                 "htb": {"2025-03": 1.0, "2026-03": 5.0}}}}
    rep = RA.apply_comparable(ev, {"laep": {}}, {"ev": data, "hp": {}, "info": {"ev": {"B LAEP": {"lsoas": 1, "of": 1}}}}, ["2026-03"])
    assert rep["ev"]["B LAEP"]["reproduced_max_rel_diff"] == 0 and not rep["ev"]["B LAEP"]["replaced"] and "comparable" not in ev["laep"]["B LAEP"]["Total"]
    data["B LAEP"]["Total"]["actual"]["2026-03"] = 10.0
    rep = RA.apply_comparable(ev, {"laep": {}}, {"ev": data, "hp": {}, "info": {"ev": {"B LAEP": {"lsoas": 1, "of": 1}}}}, ["2026-03"])
    assert rep["ev"]["B LAEP"]["reproduced_max_rel_diff"] > 0.05                    # the build refuses this (BuildError)
    assert "bad_rep" in open(os.path.join(REPO, "data_manager", "review_build.py"), encoding="utf-8").read()


def test_coverage_wording_is_the_user_supplied_text():
    assert ("Coverage: " + RA.COVERAGE_TEXT_USER) == ("Coverage: 66 local authorities (districts, unitaries and London boroughs) in 14 LAEPs; Essex, Norfolk and "
                                                      "Suffolk County Councils also participate as upper-tier councils.")
    src = open(os.path.join(REPO, "data_manager", "review_build.py"), encoding="utf-8").read()
    assert 'coverage_text_override=RA.COVERAGE_TEXT_USER' in src and '"laep_coverage": "Coverage: " + extras["acc"]["coverage"]["text"]' in src
    laeps, counties = RA.laep_lookup(os.path.join(REPO, "lookups", "LA-LAEP lookup.csv"))
    assert RA.coverage_text(laeps, counties).startswith("62 local authorities")       # the computed count stays for analysts
    assert "Accuracy compares only the areas that have forecast data" in RB.REVIEW_JS



# ------------------------------------------------------------------ user decisions 2026-12-17: (C) net change as a line; (D) heat pumps at the latest month
def test_heat_pump_accuracy_at_the_latest_month_with_day_based_interpolation():
    months = [f"2025-{m:02d}" for m in range(4, 13)] + [f"2026-{m:02d}" for m in range(1, 11)]
    e = {"opening": 100.0, "installs": {p: 2.0 for p in months},
         "dfes": {"2025-03": 100.0, "2026-03": 160.0, "2027-03": 233.0}, "ht": {"2025-03": 90.0, "2026-03": 150.0, "2027-03": 223.0},
         "htb": {"2025-03": 90.0, "2026-03": 140.0, "2027-03": 190.0}}
    inp = {"dno": {"EPN": {"Total": e}}}
    RA.interpolate_forecasts(inp, ["2026-03", "2026-10"])
    acc = RA.hp_accuracy(inp, ("2026-03", "2026-10"))["dno"]["EPN"]["Total"]
    a = acc["at"]["2026-10"]
    f = 160 + 73 * 214 / 365                                                     # 31 Mar -> 31 Oct 2026: 214 of 365 days
    assert a["actual"] == 100 + 2 * 19 and a["installs"] == 38 and acc["fy_installs"] == 24 and acc["at"]["2026-03"]["actual"] == 124
    assert a["forecasts"]["dfes"] == pytest.approx(f) and a["interpolated_forecasts"] and not acc["at"]["2026-03"]["interpolated_forecasts"]
    assert a["forecasts"]["ht"] == pytest.approx(100 + (150 + 73 * 214 / 365) - 90)                 # rebased to DFES 31 March 2025
    assert a["series"]["dfes"]["add_ratio"] == pytest.approx(38 / (f - 100))                         # additions over the same period
    del e["installs"]["2026-07"]                                                                      # a missing month: no position (never zero-filled)
    assert "2026-10" not in RA.hp_accuracy({"dno": {"EPN": {"Total": e}}}, ("2026-03", "2026-10"))["dno"]["EPN"]["Total"]["at"]


def test_heat_pump_cards_and_overview_use_the_latest_month():
    src = RB.REVIEW_JS
    body = _js_function(src, "reviewAccuracyKpis")
    assert "(C.hp_t || C.t_main)" in body and "FY 2025/26 domestic heat pump installations" in body and "installations April 2025 to" in body
    assert "forecast interpolated to ${dl}" in body
    o = src[src.index("function reviewRenderOverview("):]
    assert "heat pumps are compared at ${reviewDateLabel(O.date)}, the latest month" in o


def test_ev_net_change_is_a_line_with_a_dashed_estimate_segment_joined_at_the_latest_dft_month():
    src = RB.REVIEW_JS
    body = _js_function(src, "reviewEvMonthlyChart")
    assert "type: 'bar', _src" not in body
    assert "'Net change', { type: 'scatter', mode: 'lines+markers', _src: di.map(() => 'dft')" in body
    assert "_netEst: true" in body and "dash: 'dash'" in body and "showlegend: false, legendgroup: 'net'" in body
    assert "const j = di.length ? [di[di.length - 1]] : [];" in body                  # joined at the latest DfT month
    sens = _js_function(src, "reviewEvSens")
    assert "kind === 'monthly'" in sens and "type: 'scatter', mode: pts.length === 1 ? 'markers' : 'lines', line: REVIEW_SENS_STY" in sens

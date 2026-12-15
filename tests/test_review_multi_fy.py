"""
Review builds for candidates spanning several financial years (approved fix 2026-12-08: MCS candidate 2024-04..2026-10 failed with
"hp_actuals_dno EPN: more than one DFES opening value"). Synthetic fixtures only; nothing under lct_sources / project is written.

  * review_build.hp_baselines: one anchor (the DFES 31 March 2025 stock of the FY 2025/26 rows); later per-FY DFES openings are a
    diagnostic, never used; more than one opening WITHIN a financial year still refuses the build.
  * page helpers (REVIEW_JS, run with node when available): FY-to-date cumulative columns become one continuous total (no April reset,
    no re-anchoring); FY sums / labels / later-year cards.
  * the new page anchors exist exactly once in the reviewed presentation page.
"""
import json
import os
import re
import shutil
import subprocess

import pandas as pd
import pytest

from data_manager import review_build as RB

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _months(a, b):
    y, m, out = int(a[:4]), int(a[5:]), []
    while f"{y}-{m:02d}" <= b:
        out.append(f"{y}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _hp_frame(geo_col, geos, end="2026-10", openings=None, installs=10.0):
    """Publication-shaped hp_actuals rows: FY-to-date cumulative, DFES opening per financial year (31 March of the FY start)."""
    rows = []
    for g in geos:
        cum, fy = 0.0, None
        for p in _months("2025-04", end):
            f = RB._fy_start(p)
            if f != fy:
                cum, fy = 0.0, f
            cum += installs
            op = (openings or {}).get((g, f), {2025: 100.0, 2026: 250.0}.get(f))
            rows.append({geo_col: g, "period": p, "actual_install_count": installs, "actual_cumulative_count": cum, "dfes_opening_stock": op})
    return pd.DataFrame(rows)


def test_multi_fy_baseline_uses_the_31_march_2025_opening_and_reports_later_openings():
    a = _hp_frame("DNO", ["EPN", "LPN"])
    base, diag = RB.hp_baselines({"dno": (a, "DNO")})
    # FY 2025/26: opening 100 (31 March 2025), 12 months x 10 installations
    assert base["dno"]["EPN"] == {"opening": 100.0, "fy_installs": 120.0}
    r = diag["dno"]["EPN"]
    assert len(r) == 1 and r[0]["fy"] == "2026/27" and r[0]["anchor_date"] == "2026-03-31"
    assert r[0]["dfes_opening"] == 250.0 and r[0]["review_position"] == 220.0 and r[0]["dfes_minus_review"] == 30.0 and r[0]["used"] is False


def test_single_fy_candidate_unchanged_and_no_diagnostic():
    a = _hp_frame("LAD22CD", ["E1", "E2"], end="2026-03")
    base, diag = RB.hp_baselines({"la": (a, "LAD22CD")})
    assert base["la"]["E1"] == {"opening": 100.0, "fy_installs": 120.0} and diag == {}


def test_area_without_opening_gets_no_baseline_and_no_position():
    a = _hp_frame("LAEP", ["X"], openings={("X", 2025): None, ("X", 2026): None})
    base, diag = RB.hp_baselines({"laep": (a, "LAEP")})
    assert base["laep"]["X"]["opening"] is None and diag["laep"]["X"][0]["review_position"] is None


def test_two_openings_within_one_financial_year_still_refused():
    a = _hp_frame("DNO", ["EPN"])
    a.loc[a.period == "2025-07", "dfes_opening_stock"] = 999.0
    with pytest.raises(RB.BuildError, match="more than one DFES opening value within FY 2025/26"):
        RB.hp_baselines({"dno": (a, "DNO")})


def test_missing_month_gives_no_review_position():
    a = _hp_frame("DNO", ["EPN"])
    a = a[a.period != "2025-12"]
    _, diag = RB.hp_baselines({"dno": (a, "DNO")})
    assert diag["dno"]["EPN"][0]["review_position"] is None


# ------------------------------------------------------------------ page helpers (node)
def _js_function(src, name):
    i = src.index(f"function {name}(")
    j = src.index("{", i)
    depth = 0
    for k in range(j, len(src)):
        depth += {"{": 1, "}": -1}.get(src[k], 0)
        if depth == 0:
            return src[i:k + 1]
    raise AssertionError(name)


NODE = shutil.which("node")


@pytest.mark.skipif(not NODE, reason="node not available")
def test_page_helpers_continuous_across_april_and_fy_cards():
    src = RB.REVIEW_JS
    const = re.search(r"const REVIEW_BASE_FY = \d+;", src).group(0)
    fns = "\n".join(_js_function(src, n) for n in ("reviewFyCum", "reviewFyStart", "reviewContinuous", "reviewFyName", "reviewFyRows",
                                                    "reviewFySum", "reviewFyLabel", "reviewLaterFys", "reviewMonthName"))
    rows = [{"period": p, "cum": c, "n": 10} for p, c in zip(_months("2025-04", "2026-10"), [10 * (i + 1) for i in range(12)] + [10 * (i + 1) for i in range(7)])]
    rows[3]["cum"] = None                      # a missing value stays missing and does not break the carry
    script = const + "\n" + fns + f"""
const rows = {json.dumps(rows)};
const periods = rows.map(r => r.period), byP = Object.fromEntries(rows.map(r => [r.period, {{ n: r.n }}]));
console.log(JSON.stringify({{
  cont: reviewContinuous(rows, 'cum'),
  run: reviewFyCum(byP, periods, 'n'),
  fy25: reviewFySum(rows, 'n', 2025, '2026-10'), fy26: reviewFySum(rows, 'n', 2026, '2026-10'),
  lab25: reviewFyLabel(2025, '2026-10'), lab26: reviewFyLabel(2026, '2026-10'), labPart: reviewFyLabel(2025, '2026-01'),
  later: reviewLaterFys('2026-10'), laterNone: reviewLaterFys('2026-03') }}));
"""
    out = json.loads(subprocess.run([NODE, "-e", script], capture_output=True, text=True, check=True).stdout)
    exp = [10 * (i + 1) for i in range(19)]
    exp[3] = None
    assert out["cont"] == exp                                  # 2026-04 = 120 + 10: no reset, no step
    assert out["run"] == [10 * (i + 1) for i in range(19)]     # extra series: continuous since April 2025 (was reset each April)
    assert out["fy25"] == 120 and out["fy26"] == 70
    assert out["lab25"] == "FY 2025/26" and out["lab26"] == "FY 2026/27 to October 2026" and out["labPart"] == "FY 2025/26 to January 2026"
    assert out["later"] == [2026] and out["laterNone"] == []


def test_page_anchors_found_once_in_the_reviewed_presentation_page():
    from data_manager.mcs import dashboard_patch as DP
    page = DP.patched_dashboard(open(os.path.join(REPO, "dashboard.html"), encoding="utf-8", newline="").read())
    eol = "\r\n" if "\r\n" in page else "\n"
    new = [o for o, n in RB.PAGE_REPLACEMENTS if "reviewContinuous" in n or "1 April 2025" in n]
    assert len(new) >= 5
    for o in new:
        assert page.count(o.replace("\n", eol)) == 1, o[:80]
    # the HP stock line and the Solar capacity line are continuous; the charger line (already continuous in the candidate) is not touched
    assert any("reviewContinuous(stockData, 'actual_cumulative_count')" in n for _, n in RB.PAGE_REPLACEMENTS)
    assert any("reviewContinuous(stockData, 'actual_cumulative_kw')" in n for _, n in RB.PAGE_REPLACEMENTS)
    assert not any("y: stockData.map(d => d.actual_cumulative_count)," in o for o, _ in RB.PAGE_REPLACEMENTS)


def test_fy_2025_26_heat_pump_figures_are_labelled_provisional():
    """D4 (approved 2026-12-08): the page note, the FY KPI unit, the sources table and the in-page self-test use one wording.
    Approved presentation change (2026-12-14): the page carries the same label in viewer wording; the analyst documents and the
    build manifest keep the technical wording."""
    want = "PROVISIONAL: FY 2025/26 heat pump additions may change as later MCS months confirm LCT Register records as MCS duplicates."
    assert RB.HP_FY_PROVISIONAL == want
    plain = RB.HP_FY_PROVISIONAL_PLAIN
    assert plain.startswith("PROVISIONAL: FY 2025/26 heat pump figures may change") and "LCT Register" not in plain
    assert f"const REVIEW_HP_PROVISIONAL = '{plain}'" in RB.REVIEW_JS and "' + REVIEW_HP_PROVISIONAL + '" in RB.REVIEW_JS
    assert "(MCS + DNO notifications) · PROVISIONAL`" in RB.REVIEW_JS and "(MCS + LCT Register) · PROVISIONAL`" not in RB.REVIEW_JS
    assert plain[:-1].replace("/", "\\/") in RB.SELFTEST_JS                    # the self-test regex (escaped slash)

"""Page self-test: public charging (ZapMap first listed) blank months follow the embedded snapshot month (approved 2026-12-16).

The previous check assumed the last two chart months were always after the ZapMap snapshot; with a snapshot that covers
every month shown it failed although the page was right. The check now derives the expected blank months from the
embedded snapshot month (__REVIEW_META.zapmap_snapshot / cutoffs.zapmap_listed, from the candidate manifest).
"""
import json
import shutil
import subprocess

import pytest

NODE = shutil.which("node")
LABELS = ["Apr 2025", "May 2025", "Jun 2025", "Jul 2025"]
PERIODS = ["2025-04", "2025-05", "2025-06", "2025-07"]


def _js_function(src, name):
    i = src.index(f"function {name}(")
    j = src.index("{", i)
    depth = 0
    for k in range(j, len(src)):
        depth += {"{": 1, "}": -1}.get(src[k], 0)
        if depth == 0:
            return src[i:k + 1]
    raise AssertionError(name)


def _run(y, snapshot, embedded=None, name="Public charging devices first listed on ZapMap (not installation dates)", level="Network"):
    from data_manager import review_build as RB
    embedded = embedded if embedded is not None else {p: {"pub_dev": v} for p, v in zip(PERIODS, [10, 20, 30, 40])}
    cases = [{"label": "EV Chargers | Network | EPN", "tech": "EV Chargers", "level": level, "area": "EPN",
              "raw": {"monthlyChart": [{"name": name, "x": LABELS, "y": y}]}}]
    X = {"evc": {"dno": {"EPN": embedded}}}
    META = {"zapmap_snapshot": snapshot, "cutoffs": {"zapmap_listed": snapshot[:7]}}
    js = (_js_function(RB.SELFTEST_JS, "reviewZapBlankCheck")
          + f"\nconsole.log(JSON.stringify(reviewZapBlankCheck({json.dumps(cases)}, {json.dumps(X)}, {json.dumps(META)})));")
    return json.loads(subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", check=True).stdout)


def test_selftest_uses_snapshot_month_not_last_two_months():
    from data_manager import review_build as RB
    line = next(l for l in RB.SELFTEST_JS.splitlines() if "reviewZapBlankCheck(by('EV Chargers')" in l)
    assert "__REVIEW_META" in line and "__REVIEW_X" in line
    assert "t.y.slice(-2).every(v => v == null)" not in RB.SELFTEST_JS


@pytest.mark.skipif(not NODE, reason="node not available")
def test_snapshot_covers_every_month_no_blanking_needed():
    r = _run([10, 20, 30, 40], "2025-07-28")
    assert r["passed"] and r["blank_months"] == [] and "no blanking needed" in r["expected"]


@pytest.mark.skipif(not NODE, reason="node not available")
def test_months_after_snapshot_must_be_blank_and_earlier_equal_candidate():
    embedded = {"2025-04": {"pub_dev": 10}, "2025-05": {"pub_dev": 20}, "2025-06": {"pub_dev": None}, "2025-07": {"pub_dev": None}}
    r = _run([10, 20, None, None], "2025-05-31", embedded)
    assert r["passed"] and r["blank_months"] == ["2025-06", "2025-07"]
    assert not _run([10, 20, 0, None], "2025-05-31", embedded)["passed"]        # zero instead of blank
    assert not _run([10, 21, None, None], "2025-05-31", embedded)["passed"]     # value up to the snapshot differs from the candidate
    assert not _run([10, None, None, None], "2025-05-31", embedded)["passed"]   # blank before the snapshot month


@pytest.mark.skipif(not NODE, reason="node not available")
def test_blank_or_wrong_value_fails_when_snapshot_covers_all_months():
    assert not _run([10, 20, 30, None], "2025-07-28")["passed"]
    assert not _run([10, 20, 30, 41], "2025-07-28")["passed"]


@pytest.mark.skipif(not NODE, reason="node not available")
def test_missing_series_or_case_fails():
    assert not _run([10, 20, 30, 40], "2025-07-28", name="something else")["passed"]
    assert not _run([10, 20, 30, 40], "2025-07-28", level="LA")["passed"]

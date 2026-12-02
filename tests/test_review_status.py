"""Phase 24: data-driven actuals cutoffs, review-build selection safety and the Data Manager status page (no builds run here)."""
import json
import os

import pandas as pd
import pytest

from data_manager import review_status as RS

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _files(hp_months, cmp_months, ev_actual="2026-06", smmt_baseline="2026-06", smmt_last="2026-08", hp_meta=None):
    hp = pd.DataFrame({"period": hp_months, "DNO": "EPN", "actual_install_count": [1.0] * len(hp_months)})
    rows = []
    for t in ("Solar PV", "EV Charger", "Heat Pump"):
        rows += [{"period": p, "tech_type": t, "DNO": "EPN", "actual_install_count": 1.0} for p in cmp_months]
    rows.append({"period": "2026-08", "tech_type": "EV", "DNO": "EPN", "actual_install_count": None})
    f = {f"{RS.INT}/metadata.json": json.dumps({"latest_actual_period": ev_actual}).encode(),
         f"{RS.INT}/smmt_nowcast_manifest.json": json.dumps({"baseline_period": smmt_baseline, "latest_nowcast_month": smmt_last}).encode(),
         f"{RS.INT}/hp_actuals_dno.csv": hp.to_csv(index=False).encode(),
         f"{RS.INT}/hp_metadata.json": json.dumps({"latest_actual_period": hp_meta or hp_months[-1]}).encode(),
         f"{RS.OUT}/dashboard_comparison_dno_monthly.csv": pd.DataFrame(rows).to_csv(index=False).encode()}
    return lambda rel: f.get(rel)


def test_cutoffs_come_from_the_data():
    c = RS.detect_cutoffs(_files(["2025-04", "2026-03"], ["2025-04", "2026-03"]))
    assert c == {"ev_actual": "2026-06", "ev_nowcast": "2026-08", "hp_actual": "2026-03", "solar_actual": "2026-03", "chargers_actual": "2026-03"}


def test_new_actual_month_extends_the_cutoff_automatically():
    before = RS.detect_cutoffs(_files(["2025-04", "2026-03"], ["2025-04", "2026-03"]))
    after = RS.detect_cutoffs(_files(["2025-04", "2026-03", "2026-04"], ["2025-04", "2026-03", "2026-04"], ev_actual="2026-09",
                                     smmt_baseline="2026-09", smmt_last="2026-11"))
    assert before["hp_actual"] == "2026-03" and after["hp_actual"] == "2026-04"
    assert after["solar_actual"] == after["chargers_actual"] == "2026-04"
    assert after["ev_actual"] == "2026-09" and after["ev_nowcast"] == "2026-11"


def test_stale_nowcast_is_not_used_as_a_cutoff():
    c = RS.detect_cutoffs(_files(["2026-03"], ["2026-03"], ev_actual="2026-09", smmt_baseline="2026-06"))
    assert c["ev_nowcast"] is None


def test_heat_pump_metadata_disagreement_fails_clearly():
    with pytest.raises(ValueError):
        RS.detect_cutoffs(_files(["2026-03"], ["2026-03"], hp_meta="2026-02"))


def test_live_files_cutoffs():
    read = lambda rel: open(os.path.join(REPO, rel), "rb").read() if os.path.exists(os.path.join(REPO, rel)) else None
    c = RS.detect_cutoffs(read)
    assert c["ev_actual"] and c["hp_actual"]
    assert c["ev_nowcast"] is None or c["ev_nowcast"] >= c["ev_actual"]


def test_build_folder_is_new_and_never_overwritten(tmp_path):
    import datetime as dt
    now = dt.datetime(2026, 10, 23, 12, 0, 0, tzinfo=dt.timezone.utc)
    d = RS.new_build_dir(str(tmp_path), now)
    assert os.path.basename(d) == "dm_20261023T120000Z"
    os.makedirs(d)
    with pytest.raises(RS.SelectionError):
        RS.new_build_dir(str(tmp_path), now)


class _FakeStore:
    def __init__(self, root):
        self.root = root

    def path(self, *p):
        return os.path.join(self.root, *p)


def test_missing_candidates_are_refused(tmp_path):
    st = _FakeStore(str(tmp_path))
    with pytest.raises(RS.SelectionError):
        RS.validate_selection("", "EVCC-x", st, require_current=False)
    with pytest.raises(RS.SelectionError):
        RS.validate_selection("MCSC-does-not-exist", "EVCC-does-not-exist", st, require_current=False)


def test_tampered_or_failed_charger_candidate_is_refused(tmp_path):
    from data_manager.mcs import candidate as CAND
    st = _FakeStore(str(tmp_path))
    # a minimal sealed MCS candidate
    md = tmp_path / "candidates" / "MCSC-T"
    md.mkdir(parents=True)
    (md / "a.csv").write_text("x\n1\n")
    from data_manager.mcs.store import sha256_file
    man = {"candidate_id": "MCSC-T", "created_at": "t", "months": ["2026-03"], "qa": {"passed": 1, "total": 1},
           "files_sha256": {"a.csv": sha256_file(str(md / "a.csv"))}}
    man["seal_sha256"] = CAND._sha_json({k: v for k, v in man.items() if k not in ("created_at", "seal_sha256")})
    (md / "manifest.json").write_text(json.dumps(man))
    cd = tmp_path / "chargers" / "candidates" / "EVCC-T"
    cd.mkdir(parents=True)
    (cd / "b.csv").write_text("y\n2\n")
    cm = {"candidate_id": "EVCC-T", "months": ["2026-03"], "qa": {"passed": 4, "total": 5}, "seal_sha256": "s",
          "files_sha256": {"b.csv": sha256_file(str(cd / "b.csv"))}}
    (cd / "manifest.json").write_text(json.dumps(cm))
    with pytest.raises(RS.SelectionError, match="failed QA"):
        RS.validate_selection("MCSC-T", "EVCC-T", st, require_current=False)
    cm["qa"]["passed"] = 5
    (cd / "manifest.json").write_text(json.dumps(cm))
    assert RS.validate_selection("MCSC-T", "EVCC-T", st, require_current=False)["mcs"]["id"] == "MCSC-T"
    (cd / "b.csv").write_text("y\n3\n")                       # tampered after sealing
    with pytest.raises(RS.SelectionError, match="changed since sealing"):
        RS.validate_selection("MCSC-T", "EVCC-T", st, require_current=False)


def test_build_route_requires_explicit_confirmation():
    from flask import Flask
    from data_manager import review_web
    app = Flask(__name__, template_folder=os.path.join(REPO, "templates"))
    review_web.init_app(app, store=_FakeStore(REPO))
    c = app.test_client()
    r = c.post("/api/review/build", json={"mcs_candidate": "MCSC-a", "charger_candidate": "EVCC-b"})
    assert r.status_code == 400 and not r.get_json()["ok"]
    r = c.post("/api/review/build", json={"mcs_candidate": "MCSC-a", "charger_candidate": "EVCC-b", "confirm_mcs": "MCSC-a",
                                          "confirm_chargers": "EVCC-b", "confirm_review_only": True})
    assert r.status_code == 409 and "not found" in r.get_json()["error"]
    assert c.get("/api/review/build/status").get_json()["state"] == "IDLE"

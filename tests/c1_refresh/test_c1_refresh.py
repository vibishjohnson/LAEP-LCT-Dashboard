"""
C1 refresh candidates, end to end in disposable workspaces and disposable release states.

The refresh resolves the C1 release in force from the sealed release records (sources.current_release); nothing names a
release. The original 2026 Q2 workflow (register the real 2026 Q2 VEH0135, reproduce the October release, generate a
candidate) runs against an isolated October C1 state built by tests/release_state_fixtures.py (LCT_C1_DATA_ROOT), so it
is independent of the release live in this repository and of any local release records. Further tests use the June
2026 state, a future release id and deliberately invalid states. Production files are only read; module guards prove
they, and the fixture release states, are unchanged by refresh commands.
"""

import hashlib
import io
import json
import os
import shutil
import stat
import sys
import time
import uuid

import pandas as pd
import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)
from tests import release_state_fixtures as states  # noqa: E402
from data_manager.c1_refresh import config as C  # noqa: E402

Q2_ARCHIVED = os.path.join(REPO, "experiments", "ev_redistribution_c1", "quarterly_archive", "C1C-2026Q2-ce41d178-20261015T130154",
                           "source", "VEH0135_2026Q2_original.csv")
# The validated 2026 Q2 VEH0135: the committed archive copy, or LCT_VEH0135_2026Q2 pointing at the original download.
Q2 = os.environ.get("LCT_VEH0135_2026Q2") or Q2_ARCHIVED
Q2_SHA = "ce41d17806cf3210a589fcc7bfd9297244e247e48d4a8767f5840879f41f2a6a"
LIVE = os.path.join(REPO, "project", "output_processed", "integration")
WATCH = [os.path.join(LIVE, n) for n in ("ev_actuals_dno.csv", "ev_actuals_la.csv", "ev_actuals_laep.csv", "metadata.json",
                                         "monthly_forecast_dno.csv", "monthly_forecast_la.csv", "monthly_forecast_laep.csv")] + \
        [os.path.join(REPO, "ev", n) for n in os.listdir(os.path.join(REPO, "ev"))] + \
        [os.path.join(REPO, "experiments", "ev_redistribution_c1", "outputs", "c1_lsoa_quarterly.csv"),
         os.path.join(REPO, "project", "output_processed", "lsoa_ev_bodytype.csv")]

sha = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()


def tree(root, *subs):
    out = {}
    for s in subs:
        for d, _, fs in os.walk(os.path.join(root, s)):
            for f in fs:
                out[os.path.relpath(os.path.join(d, f), root)] = sha(os.path.join(d, f))
    return out


@pytest.fixture(scope="module", autouse=True)
def production_untouched():
    state = os.path.join(REPO, "experiments", "ev_redistribution_c1", "release", "state")
    before = {p: (sha(p), os.path.getmtime(p)) for p in WATCH if os.path.isfile(p)}
    state_before = tree(state, ".") if os.path.isdir(state) else {}
    yield
    assert {p: (sha(p), os.path.getmtime(p)) for p in WATCH if os.path.isfile(p)} == before
    assert (tree(state, ".") if os.path.isdir(state) else {}) == state_before


@pytest.fixture(scope="module")
def states_dir():
    d = os.path.join(C.short_tmp(), f"c1rf-{uuid.uuid4().hex[:6]}")
    os.makedirs(d)
    yield d
    states.remove_env(d)


@pytest.fixture(scope="module")
def october_root(states_dir):
    """Published October C1 state (five quarters to 2026-03) with the VEH0135 that release was built from."""
    root = str(states.build_october_env(os.path.join(states_dir, "oct")))
    states.add_ev_source(root)
    return root


@pytest.fixture(scope="module")
def june_root(states_dir, october_root):
    """Published June 2026 C1 state (six quarters to 2026-06) after the sealed option B package."""
    return str(states.build_june_env(os.path.join(states_dir, "jun"), os.path.join(states_dir, "jun-w"), template=october_root))


GUARDED = (C.LIVE_INTEGRATION_REL, "experiments/ev_redistribution_c1/release/state", C.QUARTERLY_ARCHIVE_REL, "ev",
           "experiments/ev_redistribution_c1/outputs")


@pytest.fixture(scope="module")
def ws(tmp_path_factory, october_root):
    if not os.path.exists(Q2) or sha(Q2) != Q2_SHA:
        pytest.skip("the validated 2026 Q2 VEH0135 download is not present on this machine")
    root = str(tmp_path_factory.mktemp("c1ws"))
    saved = {k: os.environ.get(k) for k in ("LCT_C1_WORKSPACE", "LCT_C1_DATA_ROOT")}
    os.environ["LCT_C1_WORKSPACE"] = root
    os.environ["LCT_C1_DATA_ROOT"] = october_root       # the refresh starts from the October release in this module
    before = tree(october_root, *GUARDED)
    from data_manager.c1_refresh import cli
    w = C.Workspace(root=root).ensure()
    reg = cli.register(w, Q2)
    base = cli.baseline(w)
    man = cli.generate(w, reg["label"])
    yield {"ws": w, "reg": reg, "baseline": base, "man": man, "cid": man["candidate_id"], "root": october_root}
    assert tree(october_root, *GUARDED) == before         # refresh commands never write the release state they read
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def cand(ws, *p):
    return ws["ws"].path("candidates", ws["cid"], *p)


# ------------------------------------------------------------------ source sets
def test_registered_source_is_the_validated_bytes(ws):
    from data_manager.c1_refresh import sources
    assert ws["reg"]["sha256"] == Q2_SHA and ws["reg"]["period_label"] == "2026 Q2" and ws["reg"]["rows"] == 286113
    sm = sources.load(ws["ws"], ws["man"]["source_set_id"])
    assert sm["source"]["sha256"] == Q2_SHA and sm["kind"] == "REGISTERED_VERSION"
    assert sm["quarters"] == ["2025 Q1", "2025 Q2", "2025 Q3", "2025 Q4", "2026 Q1", "2026 Q2"]
    assert sm["periods"][0] == "2025-03" and sm["live_release"]["release_id"] == "c1-20261014-ukpn-ev"
    assert set(sm["lookups"]) == {"lsoa_dno", "geography_lookup"} and sm["methodology"]["lpn_min_share"] == 0.20
    assert sm["historical_vintages"][0]["source_veh0135_sha256_prefix"] == "ba54465c0ebfb7bb"
    assert sources.verified_source_path(ws["ws"], sm).endswith("original.csv")
    d = ws["ws"].path("source_sets", sm["source_set_id"])
    assert all(not os.stat(os.path.join(d, n)).st_mode & stat.S_IWRITE for n in os.listdir(d))


def test_registering_the_same_bytes_reuses_the_version(ws):
    from data_manager.c1_refresh import cli
    again = cli.register(ws["ws"], Q2)
    assert again["reused"] and again["label"] == ws["reg"]["label"]


def test_no_fallback_to_ev_or_unknown_sources(ws, tmp_path):
    from data_manager.c1_refresh import sources
    with pytest.raises(ValueError, match="no registered VEH0135 version"):
        sources.from_registered_version(ws["ws"], "VEH0135-2026Q3-v1")
    with pytest.raises(ValueError, match="not the source the live release"):
        sources.from_release_source(ws["ws"], Q2)
    # tampered source bytes are detected before use
    sm = sources.load(ws["ws"], ws["man"]["source_set_id"])
    copy = tmp_path / "ws2"
    shutil.copytree(ws["ws"].root, copy)
    from data_manager.c1_refresh.config import Workspace
    w2 = Workspace(root=str(copy))
    p = w2.path(*sm["source"]["path"].split("/"))
    os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
    with open(p, "ab") as f:
        f.write(b"\n")
    with pytest.raises(ValueError, match="changed"):
        sources.verified_source_path(w2, sm)


# ------------------------------------------------------------------ baseline
def test_baseline_reproduces_live_release_exactly(ws):
    b = ws["baseline"]
    assert b["passed"] and b["numeric_identical"] and b["rows_published"] == b["rows_reproduced"] == 110230
    assert all(v == 0 for v in b["numeric_cell_differences"].values())
    assert all(b["integration_bytes_identical"].values()) and b["method_a_rows"] == 0
    assert b["totals"]["2026-03"] == {"UKPN": 896098, "EPN": 435157, "LPN": 191386, "SPN": 269555, "uplift": 0}
    assert set(b["provenance_fields_differ"]) == {"source_veh0135_sha256", "source_lsoa_dno_sha256", "code_git_head", "run_utc"}


def test_candidate_refused_without_passing_baseline(ws, tmp_path):
    from data_manager.c1_refresh import cli, engine
    from data_manager.c1_refresh.config import Workspace
    copy = tmp_path / "ws3"
    shutil.copytree(ws["ws"].root, copy)
    w3 = Workspace(root=str(copy))
    rid = cli.release_set_id(w3)
    p = w3.path("baseline", rid, "reproduction.json")
    r = json.load(open(p))
    r["passed"] = False
    json.dump(r, open(p, "w"))
    with pytest.raises(ValueError, match="baseline reproduction has not passed"):
        engine.build_candidate(w3, ws["man"]["source_set_id"], rid)
    with pytest.raises(ValueError, match="only from registered"):
        engine.build_candidate(w3, rid, rid)


# ------------------------------------------------------------------ candidate content
def test_candidate_qa_all_passed_with_evidence(ws):
    qa = pd.read_csv(cand(ws, "reports", "qa_checks.csv"))
    assert qa.passed.all() and len(qa) == ws["man"]["qa"]["total"] >= 250
    for needle in ("national BEV conserved", "national PHEV conserved", "Miscellaneous receives nothing", "keeper components sum to raw",
                   "same-quarter private stock share", "largest-remainder rounding deterministic", "LPN floor 0.20",
                   "DNO = LA = sum of LSOAs", "each LAEP = sum of its mapped LAs", "only C1 observations", "unchanged during generation"):
        assert qa.check.str.contains(needle, regex=False).any(), needle
    assert set(qa[qa.check.str.contains("national BEV conserved", regex=False)].period) == {"2025-03", "2025-06", "2025-09", "2025-12", "2026-03", "2026-06"}


def test_integration_structure_six_quarters(ws):
    for opt in ("append_only", "restated"):
        rows = {n: len(pd.read_csv(cand(ws, "integration", opt, n))) for n in ("ev_actuals_dno.csv", "ev_actuals_la.csv", "ev_actuals_laep.csv")}
        assert rows == {"ev_actuals_dno.csv": 36, "ev_actuals_la.csv": 1452, "ev_actuals_laep.csv": 168}, opt
        la = pd.read_csv(cand(ws, "integration", opt, "ev_actuals_la.csv"))
        laep = pd.read_csv(cand(ws, "integration", opt, "ev_actuals_laep.csv"))
        assert la.LAD22CD.nunique() == 121 and laep.LAEP.nunique() == 14
        assert sorted(la.period.unique()) == ["2025-03", "2025-06", "2025-09", "2025-12", "2026-03", "2026-06"]
    lsoa = pd.read_csv(cand(ws, "c1_lsoa_latest_vintage.csv"), usecols=["period", "LSOA21CD", "methodology_id", "lpn_min_share"])
    assert lsoa.groupby("period").LSOA21CD.nunique().eq(11023).all() and set(lsoa.methodology_id) == {"C1_DYNAMIC_PRIVATE_EV"}
    assert set(lsoa.lpn_min_share) == {0.2}


def test_append_only_preserves_published_history_exactly(ws):
    for n in ("ev_actuals_dno.csv", "ev_actuals_la.csv", "ev_actuals_laep.csv"):
        live = open(os.path.join(ws["root"], C.LIVE_INTEGRATION_REL, n), "rb").read()
        app = open(cand(ws, "integration", "append_only", n), "rb").read()
        res = open(cand(ws, "integration", "restated", n), "rb").read()
        assert app.startswith(live) and len(app) > len(live)
        new_app = pd.read_csv(io.BytesIO(app)).query("period == '2026-06'").reset_index(drop=True)
        new_res = pd.read_csv(io.BytesIO(res)).query("period == '2026-06'").reset_index(drop=True)
        assert new_app.equals(new_res)                          # the new quarter is the same in both options
        assert app != res                                       # historical revisions exist and are isolated in option B
    pub_path = os.path.join(ws["root"], "experiments", "ev_redistribution_c1", "outputs", "c1_lsoa_quarterly.csv")
    app_bytes = open(cand(ws, "c1_lsoa_append_only.csv"), "rb").read()
    assert app_bytes.startswith(open(pub_path, "rb").read())             # published LSOA history kept byte for byte
    app_lsoa = pd.read_csv(io.BytesIO(app_bytes))
    assert app_lsoa[app_lsoa.period != "2026-06"].reset_index(drop=True).equals(pd.read_csv(pub_path))
    assert (app_lsoa.period == "2026-06").sum() == 2 * 11023


def test_restatement_report_is_consistent(ws):
    geo = pd.read_csv(cand(ws, "reports", "restatement_geography.csv"))
    assert set(geo.period) == {"2025-03", "2025-06", "2025-09", "2025-12", "2026-03"}            # never the new quarter
    uk = geo[(geo.level == "UKPN") & (geo.EV_Type == "Total")].set_index("period")
    dno = geo[(geo.level == "DNO") & (geo.EV_Type == "Total")].groupby("period")[["published", "recalculated"]].sum()
    la = geo[(geo.level == "LA") & (geo.EV_Type == "Total")].groupby("period")[["published", "recalculated"]].sum()
    assert (uk[["published", "recalculated"]] == dno).all().all() and (dno == la).all().all()
    live = pd.read_csv(os.path.join(ws["root"], C.LIVE_INTEGRATION_REL, "ev_actuals_dno.csv")).groupby("period").install_count.sum()
    assert (uk.published == live.reindex(uk.index)).all()                                           # "published" really is live
    assert ((uk.recalculated - uk.published) == uk["diff"]).all()
    lsoa = pd.read_csv(cand(ws, "reports", "restatement_lsoa_changes.csv"))
    assert (lsoa["diff"] != 0).all() or lsoa.empty
    s = json.load(open(cand(ws, "reports", "summary.json")))
    assert s["new_quarter_values"]["UKPN"] == s["new_quarter_values"]["EPN"] + s["new_quarter_values"]["LPN"] + s["new_quarter_values"]["SPN"]
    assert s["new_quarter_values"]["UKPN"] == s["new_quarter_values"]["BEV"] + s["new_quarter_values"]["PHEV"]
    floor = pd.DataFrame(s["lpn_floor"])
    assert set(floor.vintage.str[:6]) == {"publis", "latest"} and (floor.lpn_uplift >= 0).all()


def test_package_sealed_and_tamper_evident(ws, tmp_path):
    from data_manager.c1_refresh import engine
    from data_manager.c1_refresh.config import Workspace
    ok, detail = engine.verify_package(ws["ws"], ws["cid"])
    assert ok, detail
    copy = tmp_path / "ws4"
    shutil.copytree(ws["ws"].root, copy)
    w4 = Workspace(root=str(copy))
    p = w4.path("candidates", ws["cid"], "integration", "append_only", "ev_actuals_dno.csv")
    os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
    open(p, "ab").write(b"x")
    ok, detail = engine.verify_package(w4, ws["cid"])
    assert not ok and detail["changed_files"] == ["integration/append_only/ev_actuals_dno.csv"]


def test_partial_candidates_are_never_listed(ws):
    from data_manager.c1_refresh import store
    os.makedirs(ws["ws"].path("candidates", "C1C-bogus.partial"), exist_ok=True)
    ids = [c["manifest"]["candidate_id"] for c in store.list_candidates(ws["ws"])]
    assert "C1C-bogus.partial" not in ids and ws["cid"] in ids


# ------------------------------------------------------------------ decisions
def _copy_candidate(ws, tmp_path, name):
    from data_manager.c1_refresh.config import Workspace
    copy = tmp_path / name
    shutil.copytree(ws["ws"].root, copy)
    return Workspace(root=str(copy))


def test_state_model_and_decision_rules(ws, tmp_path):
    from data_manager.c1_refresh import store
    w = _copy_candidate(ws, tmp_path, "wsA")
    cid = ws["cid"]
    st = store.state(w, cid)
    assert [h["state"] for h in st["history"]] == ["SOURCE_VALIDATED", "CANDIDATE_GENERATED", "QA_PASSED", "RESTATEMENTS_DETECTED",
                                                   "AWAITING_RESTATEMENT_DECISION"]
    with pytest.raises(store.DecisionRefused, match="named decider"):
        store.decide(w, cid, "A", "", "", f"APPEND_ONLY {cid}")
    with pytest.raises(store.DecisionRefused, match="confirmation must be exactly"):
        store.decide(w, cid, "A", "Analyst", "TICKET-1", "yes")
    with pytest.raises(store.DecisionRefused, match="restatement approval"):
        store.decide(w, cid, "B", "Analyst", "TICKET-1", f"RESTATED {cid}")
    man = json.load(open(w.path("candidates", cid, "manifest.json")))
    with pytest.raises(store.DecisionRefused, match="restatement approval"):
        store.decide(w, cid, "B", "Analyst", "TICKET-1", f"RESTATED {cid}", {"approved": True, "reason": "x", "report_sha256": "0" * 64})
    rec = store.decide(w, cid, "A", "Analyst", "TICKET-1", f"APPEND_ONLY {cid}")
    assert rec["not_a_release_authorisation"] and rec["expected_production_sha256"] == man["publication_options"]["A_APPEND_ONLY"]["expected_production_sha256"]
    assert store.state(w, cid)["state"] == "APPROVED_FOR_FUTURE_RELEASE" and store.verify_chain(w, cid)
    with pytest.raises(store.DecisionRefused, match="already"):
        store.decide(w, cid, "C", "Analyst", "TICKET-2", f"REJECT_OR_DEFER {cid}")
    # the real candidate is untouched by decisions made on the copy
    assert store.state(ws["ws"], cid)["state"] == "AWAITING_RESTATEMENT_DECISION" and store.decisions(ws["ws"], cid) == []


def test_option_b_needs_bound_restatement_approval_and_c_rejects(ws, tmp_path):
    from data_manager.c1_refresh import store
    cid = ws["cid"]
    w = _copy_candidate(ws, tmp_path, "wsB")
    rep = json.load(open(w.path("candidates", cid, "manifest.json")))["files_sha256"]["reports/restatement_geography.csv"]
    rec = store.decide(w, cid, "B", "Analyst", "TICKET-3", f"RESTATED {cid}", {"approved": True, "reason": "DfT revision accepted", "report_sha256": rep})
    assert rec["restatement_approval"]["report_sha256"] == rep and store.state(w, cid)["state"] == "APPROVED_FOR_FUTURE_RELEASE"
    w = _copy_candidate(ws, tmp_path, "wsC")
    store.decide(w, cid, "C", "Analyst", "TICKET-4", f"REJECT_OR_DEFER {cid}")
    assert store.state(w, cid)["state"] == "REJECTED"


def test_decision_log_tampering_detected_and_tampered_package_refused(ws, tmp_path):
    from data_manager.c1_refresh import store
    cid = ws["cid"]
    w = _copy_candidate(ws, tmp_path, "wsD")
    store.decide(w, cid, "A", "Analyst", "TICKET-5", f"APPEND_ONLY {cid}")
    _, dp = store._paths(w, cid)
    recs = open(dp).read().replace("TICKET-5", "TICKET-9")
    open(dp, "w").write(recs)
    assert not store.verify_chain(w, cid)
    w = _copy_candidate(ws, tmp_path, "wsE")
    p = w.path("candidates", cid, "reports", "qa_checks.csv")
    os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
    open(p, "a").write("tampered\n")
    with pytest.raises(store.DecisionRefused, match="failed verification"):
        store.decide(w, cid, "A", "Analyst", "TICKET-6", f"APPEND_ONLY {cid}")


def test_qa_failed_candidate_can_only_be_rejected(ws, tmp_path):
    from data_manager.c1_refresh import store
    cid = ws["cid"]
    w = _copy_candidate(ws, tmp_path, "wsF")
    sp, _ = store._paths(w, cid)
    st = json.load(open(sp))
    st.update(qa_failed=True, state="CANDIDATE_GENERATED")
    json.dump(st, open(sp, "w"))
    with pytest.raises(store.DecisionRefused, match="QA-passed"):
        store.decide(w, cid, "A", "Analyst", "T", f"APPEND_ONLY {cid}")
    store.decide(w, cid, "C", "Analyst", "T", f"REJECT_OR_DEFER {cid}")


# ------------------------------------------------------------------ web
def test_web_generate_review_and_decide(ws, tmp_path):
    from flask import Flask
    from data_manager.c1_refresh import web
    w = _copy_candidate(ws, tmp_path, "wsW")
    app = Flask("t", template_folder=os.path.join(REPO, "templates"))
    web.init_app(app, w, memory_mb=1500, timeout_s=1200)
    c = app.test_client()
    assert c.post("/api/c1-refresh/generate", data="x").status_code == 415
    assert c.post("/api/c1-refresh/generate", json={"version_label": "nope"}).status_code == 400
    r = c.post("/api/c1-refresh/generate", json={"version_label": ws["reg"]["label"]})
    assert r.status_code == 202
    jid = r.get_json()["job"]
    assert c.post("/api/c1-refresh/generate", json={"version_label": ws["reg"]["label"]}).status_code == 429   # one at a time
    for _ in range(900):
        j = c.get(f"/api/c1-refresh/jobs/{jid}").get_json()["job"]
        if j["state"] in ("COMPLETE", "FAILED") and "worker_peak_commit_mb" in j:
            break
        time.sleep(1)
    assert j["state"] == "COMPLETE", j
    assert j["worker_peak_commit_mb"] < 1500
    new = j["candidate_id"]
    page = c.get(f"/c1-refresh/{new}").get_data(as_text=True)
    assert "Sealed package verified" in page and "AWAITING_RESTATEMENT_DECISION" in page and "953,624" in page
    assert c.get("/c1-refresh").status_code == 200 and c.get(f"/c1-refresh/{new}/download/qa").status_code == 200
    assert c.get(f"/c1-refresh/{new}/download/../../x").status_code == 404
    bad = c.post(f"/api/c1-refresh/{new}/decision", json={"option": "A", "decided_by": "A", "evidence": "E", "confirmation": "no"})
    assert bad.status_code == 409
    ok = c.post(f"/api/c1-refresh/{new}/decision", json={"option": "C", "decided_by": "A", "evidence": "E", "confirmation": f"REJECT_OR_DEFER {new}"})
    assert ok.status_code == 200 and "REJECTED" in c.get(f"/c1-refresh/{new}").get_data(as_text=True)


# ------------------------------------------------------------------ the release in force is resolved, never assumed
def test_no_hard_coded_release_assumptions():
    src = "".join(open(os.path.join(REPO, "data_manager", "c1_refresh", n), encoding="utf-8").read()
                  for n in os.listdir(os.path.join(REPO, "data_manager", "c1_refresh")) if n.endswith(".py") and n != "archive.py")
    for needle in ("LIVE_RELEASE_ID", "c1-20261014-ukpn-ev", '"2026 Q1"', "five published quarters", "the five quarters"):
        assert needle not in src, needle


def test_october_release_starts_a_refresh(ws):
    from data_manager.c1_refresh import sources
    cur = sources.current_release(ws["root"])
    assert cur["release_id"] == states.OCTOBER_RELEASE_ID and cur["kind"] == "METHOD_A_TO_C1" and len(cur["periods"]) == 5
    rs = sources.load(ws["ws"], ws["man"]["baseline_source_set_id"])
    assert rs["live_release"]["release_id"] == cur["release_id"] and rs["quarters"][-1] == "2026 Q1"
    assert rs["quarters"] == cur["quarters"] and rs["methodology"]["window"] == "the 5 quarters of the live release"
    assert ws["man"]["periods"] == cur["periods"] + ["2026-06"]                     # appended, history kept, in order


def test_june_release_starts_a_refresh_and_inherits_its_source(june_root, tmp_path, monkeypatch):
    from data_manager.c1_refresh import cli, sources
    monkeypatch.setenv("LCT_C1_DATA_ROOT", june_root)
    cur = sources.current_release()
    assert cur["release_id"] == states.JUNE_RELEASE_ID and cur["kind"] == "C1_TO_C1" and cur["periods"][-1] == "2026-06"
    assert [r["release_id"] for r in cur["chain"]] == [states.OCTOBER_RELEASE_ID, states.JUNE_RELEASE_ID]
    w = C.Workspace(root=str(tmp_path / "wsJ")).ensure()
    rs = sources.from_release_source(w)                                       # the June release's own sealed source
    assert rs["source"]["sha256"] == Q2_SHA and rs["live_release"]["release_id"] == states.JUNE_RELEASE_ID
    assert rs["quarters"] == C.quarters_through("2026 Q2") and rs["reporting_quarter"] == "2026 Q2" and len(rs["periods"]) == 6
    assert [v["release_id"] for v in rs["historical_vintages"]] == [states.OCTOBER_RELEASE_ID, states.JUNE_RELEASE_ID]
    assert rs["historical_vintages"][0]["source_veh0135_sha256_prefix"] == "ba54465c0ebfb7bb"  # option B stays traceable
    assert rs["historical_vintages"][1]["source_veh0135_sha256_prefix"] == Q2_SHA[:16]
    with pytest.raises(ValueError, match="not the source the live release"):
        sources.from_release_source(w, os.path.join(june_root, "ev", "df_VEH0135.csv"))       # never the older vintage
    base = cli.baseline(w)                                                    # byte-for-byte reproduction of June
    assert base["passed"] and base["release_id"] == states.JUNE_RELEASE_ID and all(base["integration_bytes_identical"].values())
    assert base["totals"]["2026-06"]["UKPN"] == 953624 and base["totals"]["2026-03"]["UKPN"] == 898042
    assert cli.release_set_id(w) == rs["source_set_id"]
    # the 2026 Q2 source adds no quarter to the June release: refused before anything is generated
    reg = cli.register(w, Q2)
    with pytest.raises(ValueError, match="does not extend the current release"):
        sources.from_registered_version(w, reg["label"])


def test_a_future_release_id_is_discovered(states_dir, october_root, monkeypatch):
    from data_manager.c1_refresh import sources
    rid = "c1-20270115-ukpn-ev-2026q2-reissue"
    root = os.path.join(states_dir, "future")
    states.build_june_env(root, root + "-w", template=october_root, release_id=rid)
    monkeypatch.setenv("LCT_C1_DATA_ROOT", root)
    cur = sources.current_release()
    assert cur["release_id"] == rid and [r["release_id"] for r in cur["chain"]][-1] == rid


def _june_copy(states_dir, october_root, name):
    root = os.path.join(states_dir, name)
    states.build_june_env(root, root + "-w", template=october_root)
    return root


def _mutate(root, case):
    import c1_quarterly_release as cq
    import release_config as rcfg
    integ = os.path.join(root, C.LIVE_INTEGRATION_REL)
    rdir = os.path.join(root, *rcfg.STATE_REL.split("/"), "releases", states.JUNE_RELEASE_ID)
    if case == "tampered release manifest":
        p = os.path.join(rdir, "release_manifest.json")
        m = json.load(open(p))
        m["periods"] = m["periods"][:-1]
        os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
        json.dump(m, open(p, "w"))
    elif case == "live EV actuals differ from the release":
        p = os.path.join(integ, "ev_actuals_dno.csv")
        open(p, "ab").write(b"\r\n")
    elif case == "wrong metadata latest_actual_period":
        p = os.path.join(integ, "metadata.json")
        open(p, "wb").write(open(p, "rb").read().replace(b'"2026-06"', b'"2026-03"'))
    elif case == "archived LSOA output altered":
        p = os.path.join(root, *C.QUARTERLY_ARCHIVE_REL.split("/"), states.JUNE_CANDIDATE_ID, "candidate", "c1_lsoa_latest_vintage.csv")
        os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
        open(p, "ab").write(b"x")
    elif case == "archived source missing":
        d = os.path.join(root, *C.QUARTERLY_ARCHIVE_REL.split("/"), states.JUNE_CANDIDATE_ID, "source")
        for n in os.listdir(d):
            os.chmod(os.path.join(d, n), stat.S_IREAD | stat.S_IWRITE)
            os.remove(os.path.join(d, n))
    elif case == "incomplete release in the chain":
        d = os.path.join(root, *rcfg.STATE_REL.split("/"), "releases", "c1-20270101-interrupted")
        os.makedirs(d)
        open(os.path.join(d, "release_manifest.json"), "w").write("{not json")
    elif case == "packaged candidate manifest altered":
        p = os.path.join(rdir, "package", "candidate_manifest.json")
        os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
        open(p, "ab").write(b" ")


@pytest.mark.parametrize("case", ["tampered release manifest", "live EV actuals differ from the release", "wrong metadata latest_actual_period",
                                  "archived LSOA output altered", "archived source missing", "incomplete release in the chain",
                                  "packaged candidate manifest altered"])
def test_invalid_release_state_fails_closed(states_dir, october_root, case, tmp_path, monkeypatch):
    from data_manager.c1_refresh import cli, sources
    root = _june_copy(states_dir, october_root, f"bad-{uuid.uuid4().hex[:5]}")
    try:
        _mutate(root, case)
        monkeypatch.setenv("LCT_C1_DATA_ROOT", root)
        with pytest.raises(ValueError):
            sources.current_release()
        w = C.Workspace(root=str(tmp_path / "wsX")).ensure()
        with pytest.raises((ValueError, SystemExit)):
            cli.baseline(w)                                 # no source set, no reproduction, no older release instead
        assert not os.listdir(w.path("source_sets")) and not os.listdir(w.path("baseline"))
    finally:
        states.remove_env(root)
        states.remove_env(root + "-w")


def test_disposable_chain_holds_the_complete_release_chain(states_dir, october_root, june_root):
    """copy_release_chain reproduces the release in force with every record; a mismatching destination is refused."""
    from data_manager.c1_refresh import release_readiness as rr, sources
    import release_config as rcfg
    dest = os.path.join(states_dir, "chain")
    states.build_method_a_env(dest, october_root)
    for n in C.INTEGRATION_NAMES + ("metadata.json",):           # the June live files
        shutil.copyfile(os.path.join(june_root, C.LIVE_INTEGRATION_REL, n), os.path.join(dest, C.LIVE_INTEGRATION_REL, n))
    cur = rr.copy_release_chain(june_root, dest)
    got = sources.current_release(dest)
    assert got["release_id"] == cur["release_id"] == states.JUNE_RELEASE_ID and got["manifest_sha256"] == cur["manifest_sha256"]
    assert sorted(os.listdir(os.path.join(dest, *rcfg.STATE_REL.split("/"), "releases"))) == [states.OCTOBER_RELEASE_ID, states.JUNE_RELEASE_ID]
    assert os.path.exists(os.path.join(dest, *rcfg.STATE_REL.split("/"), "pins", "pin_log.json"))
    bad = os.path.join(states_dir, "chain-bad")
    states.build_method_a_env(bad, october_root)                  # Method A live files: the June chain cannot be current
    with pytest.raises((RuntimeError, ValueError)):
        rr.copy_release_chain(june_root, bad)


def test_live_chain_env_resolves_the_live_release(tmp_path):
    """Operational integration test: needs this machine's release records (git-ignored release/state)."""
    import release_config as rcfg
    from data_manager.c1_refresh import release_readiness as rr, sources
    if not os.path.isdir(os.path.join(REPO, *rcfg.STATE_REL.split("/"), "releases")):
        pytest.skip("operational prerequisite: local release records (experiments/ev_redistribution_c1/release/state) not present")
    live = sources.current_release(REPO, verify_inputs=False)
    dest = os.path.join(C.short_tmp(), f"c1rc-{uuid.uuid4().hex[:6]}")
    try:
        rr.build_chain_env(dest)
        got = sources.current_release(dest, verify_inputs=False)
        assert (got["release_id"], got["manifest_sha256"]) == (live["release_id"], live["manifest_sha256"])
        assert [r["release_id"] for r in got["chain"]] == [r["release_id"] for r in live["chain"]]
    finally:
        states.remove_env(dest)


# ------------------------------------------------------------------ Data Manager UI: register a staged DfT version, run the baseline
REPO_STORES = (os.path.join(REPO, "source_registry"), os.path.join(REPO, "c1_candidates"))


def _store_snapshot():
    """Names, sizes and mtimes of every file in the repository's own source registry and C1 workspace (or absence)."""
    out = {}
    for root in REPO_STORES:
        if not os.path.isdir(root):
            out[root] = None
            continue
        for d, _, fs in os.walk(root):
            for f in fs:
                p = os.path.join(d, f)
                try:
                    st_ = os.stat(p)
                    out[p] = (st_.st_size, st_.st_mtime)
                except OSError:
                    pass
    return out


@pytest.fixture
def repo_stores_untouched():
    before = _store_snapshot()
    yield
    assert _store_snapshot() == before, "the repository source registry / C1 workspace changed"


def _ui_app(tmp_path, src_settings=None):
    """Data Manager app with the DfT ingestion and C1 refresh blueprints on disposable stores (as app_data_manager wires them)."""
    from dataclasses import replace
    from flask import Flask
    from data_manager.c1_refresh import web
    from data_manager.ingestion import web as ingest_web
    from data_manager.ingestion.config import Settings
    app = Flask("t", template_folder=os.path.join(REPO, "templates"))
    s = src_settings or replace(Settings(), registry_root=str(tmp_path / "src_registry"), compare_with_production=False)
    ingest = ingest_web.init_app(app, s, {"compare_with_production": False})
    st = web.init_app(app, C.Workspace(root=str(tmp_path / "c1ws")), memory_mb=1500, timeout_s=1200)
    return app, ingest.registry, st


def _fake_version(reg, dataset="VEH0135", fmt="csv", status="STAGED", content=b"LSOA21CD\n"):
    """A stored source version with a consistent manifest (as Registry.stage writes it), without running a parse."""
    import json as _json
    from data_manager.ingestion.registry import now, sha256_file
    reg.ensure()
    sha_ = hashlib.sha256(content + uuid.uuid4().bytes).hexdigest()
    label = f"{dataset}-2026Q2-{sha_[:6]}"
    rel = f"versions/{dataset}/2026_Q2/{label}"
    with reg.db() as c:
        vid = c.execute("INSERT INTO versions (label, dataset, period_label, period_end, sha256, original_filename, format, size_bytes, "
                        "rows, status, path, staged_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (label, dataset, "2026 Q2", "2026-06-30", sha_, f"x.{fmt}", fmt, len(content), 1, status, rel, now())).lastrowid
    d = reg.path(rel)
    os.makedirs(d)
    with open(os.path.join(d, f"original.{fmt}"), "wb") as f:
        f.write(content)
    m = {"version_id": vid, "files": {f"original.{fmt}": {"sha256": sha256_file(os.path.join(d, f"original.{fmt}"))}}}
    with open(os.path.join(d, "manifest.json"), "w", encoding="utf-8") as f:
        _json.dump(m, f)
    with reg.db() as c:
        c.execute("UPDATE versions SET manifest_sha256=? WHERE id=?", (sha256_file(os.path.join(d, "manifest.json")), vid))
    return reg.version(vid)


@pytest.fixture
def blocking_worker(monkeypatch):
    """Replaces the background worker: records each launch and holds the single C1 job slot until released."""
    import threading
    from data_manager.c1_refresh import web
    calls, gate = [], threading.Event()

    def fake_run(st, jid, label, command="generate", after=None):
        calls.append({"job": jid, "label": label, "command": command, "after": after})
        try:
            gate.wait(60)
        finally:
            st.running = None
    monkeypatch.setattr(web, "_run", fake_run)
    yield calls, gate
    gate.set()


def _wait_slot(st, timeout=10):
    t0 = time.time()
    while st.running and time.time() - t0 < timeout:
        time.sleep(0.05)
    assert not st.running


def test_ui_register_refusals_and_launch(tmp_path, blocking_worker, repo_stores_untouched):
    calls, gate = blocking_worker
    app, src, st = _ui_app(tmp_path)
    c = app.test_client()
    ok = _fake_version(src)
    v142 = _fake_version(src, dataset="VEH0142")
    xlsx = _fake_version(src, fmt="xlsx")
    failed = _fake_version(src, status="FAILED_STAGING")
    assert c.post("/api/c1-refresh/register", data="x").status_code == 415
    assert c.post("/api/c1-refresh/register", json={}).status_code == 400
    assert c.post("/api/c1-refresh/register", json={"source_version_id": 99999}).status_code == 404
    r = c.post("/api/c1-refresh/register", json={"source_version_id": v142["id"]})
    assert r.status_code == 400 and "only VEH0135" in r.get_json()["error"]
    r = c.post("/api/c1-refresh/register", json={"source_version_id": xlsx["id"]})
    assert r.status_code == 400 and "df_VEH0135.csv" in r.get_json()["error"]
    assert c.post("/api/c1-refresh/register", json={"source_version_id": failed["id"]}).status_code == 409
    os.chmod(os.path.join(src.path(ok["path"]), "original.csv"), stat.S_IWRITE | stat.S_IREAD)
    with open(os.path.join(src.path(ok["path"]), "original.csv"), "ab") as f:      # tampered stored bytes
        f.write(b"x")
    r = c.post("/api/c1-refresh/register", json={"source_version_id": ok["id"]})
    assert r.status_code == 409 and "integrity" in r.get_json()["error"]
    assert calls == [] and not os.path.isdir(st.ws.path("jobs"))          # refusals create nothing in the C1 workspace
    good = _fake_version(src)
    page = c.get(f"/dft-sources/{good['id']}").get_data(as_text=True)
    assert "Register for C1 refresh" in page
    assert "Register for C1 refresh" not in c.get(f"/dft-sources/{v142['id']}").get_data(as_text=True)
    r = c.post("/api/c1-refresh/register", json={"source_version_id": good["id"]})
    assert r.status_code == 202, r.get_json()
    jid = r.get_json()["job"]
    # the cli register code path, on the version's stored original bytes
    assert calls[0]["command"] == "register" and calls[0]["label"] == os.path.join(src.path(good["path"]), "original.csv")
    j = c.get(f"/api/c1-refresh/jobs/{jid}").get_json()["job"]
    assert (j["kind"], j["state"], j["source_version_id"], j["sha256"]) == ("register", "QUEUED", good["id"], good["sha256"])
    # one C1 job at a time, whatever its kind
    assert c.post("/api/c1-refresh/register", json={"source_version_id": good["id"]}).status_code == 429
    ev = [e["event"] for e in src.events(version_id=good["id"])]
    assert ev == ["c1_registration_requested"]
    calls[0]["after"]({"job": jid, "state": "FAILED", "error": "SystemExit: did not validate"})   # outcome is audited
    assert [e["event"] for e in src.events(version_id=good["id"])][-1] == "c1_registration_failed"
    gate.set()
    _wait_slot(st)


def test_ui_baseline_launches_and_refuses_concurrency(tmp_path, blocking_worker, monkeypatch, repo_stores_untouched):
    from data_manager.c1_refresh import sources
    calls, gate = blocking_worker
    monkeypatch.setattr(sources, "current_release", lambda *a, **k: {"release_id": "R-TEST"})
    app, src, st = _ui_app(tmp_path)
    c = app.test_client()
    page = c.get("/c1-refresh").get_data(as_text=True)
    assert "Run baseline reproduction" in page and "Not run yet" in page
    assert c.post("/api/c1-refresh/baseline", data="x").status_code == 415
    r = c.post("/api/c1-refresh/baseline", json={})
    assert r.status_code == 202
    jid = r.get_json()["job"]
    assert calls == [{"job": jid, "label": None, "command": "baseline", "after": None}]
    j = c.get(f"/api/c1-refresh/jobs/{jid}").get_json()["job"]
    assert (j["kind"], j["state"], j["release_id"]) == ("baseline", "QUEUED", "R-TEST")
    r2 = c.post("/api/c1-refresh/baseline", json={})
    assert r2.status_code == 429 and jid in r2.get_json()["error"]
    assert c.post("/api/c1-refresh/register", json={"source_version_id": _fake_version(src)["id"]}).status_code == 429
    assert len(calls) == 1
    gate.set()
    _wait_slot(st)
    assert c.post("/api/c1-refresh/baseline", json={}).status_code == 202          # slot released: a new run may start


def test_ui_baseline_refused_without_a_verified_release(tmp_path, monkeypatch, blocking_worker, repo_stores_untouched):
    from data_manager.c1_refresh import sources
    calls, _ = blocking_worker

    def none(*a, **k):
        raise ValueError("no COMPLETE C1 release")
    monkeypatch.setattr(sources, "current_release", none)
    app, _, st = _ui_app(tmp_path)
    r = app.test_client().post("/api/c1-refresh/baseline", json={})
    assert r.status_code == 409 and "no verified C1 release" in r.get_json()["error"] and calls == [] and not st.running


def _wait_job(c, jid, timeout=1800):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = c.get(f"/api/c1-refresh/jobs/{jid}").get_json()["job"]
        if j["state"] in ("COMPLETE", "FAILED") and "worker_peak_commit_mb" in j:
            return j
        time.sleep(1)
    raise TimeoutError(jid)


def test_ui_register_end_to_end_is_idempotent(tmp_path, repo_stores_untouched):
    """Stage the real 2026 Q2 VEH0135 through the ingestion pipeline (temp registry), register it from the UI (real cli
    register worker), then again: the second request registers nothing."""
    from dataclasses import replace
    from data_manager.c1_refresh import cli
    from data_manager.ingestion import worker
    from data_manager.ingestion.config import Settings
    from data_manager.ingestion.registry import Registry
    if not os.path.exists(Q2) or sha(Q2) != Q2_SHA:
        pytest.skip("the validated 2026 Q2 VEH0135 is not present on this machine")
    s = replace(Settings(), registry_root=str(tmp_path / "src_registry"), compare_with_production=False)
    reg = Registry(s)
    reg.ensure()
    job = reg.create_job("df_VEH0135.csv", os.path.getsize(Q2))
    shutil.copyfile(Q2, reg.upload_path(job))
    reg.update_job(job, received_bytes=os.path.getsize(Q2), sha256=Q2_SHA)
    worker.run(job, s)
    v = reg.stage(job, "VEH0135", "2026 Q2")
    app, src, st = _ui_app(tmp_path, s)
    c = app.test_client()
    r = c.post("/api/c1-refresh/register", json={"source_version_id": v["id"]})
    assert r.status_code == 202, r.get_json()
    j = _wait_job(c, r.get_json()["job"])
    _wait_slot(st, 60)                                     # the audit hook runs before the job slot is released
    assert j["state"] == "COMPLETE" and j["reused"] is False and j["worker_peak_commit_mb"] < 1500, j
    c1 = cli.find_registered(st.ws, Q2_SHA)
    assert c1 and c1["label"] == j["c1_version_label"] and c1["status"] == "STAGED"
    again = c.post("/api/c1-refresh/register", json={"source_version_id": v["id"]})
    assert again.status_code == 200 and again.get_json() == {"ok": True, "already_registered": True, "c1_version": c1["label"]}
    c1reg = Registry(replace(Settings(), registry_root=st.ws.registry_root))
    assert [x["sha256"] for x in c1reg.versions("VEH0135")] == [Q2_SHA]                       # registered once
    assert len(os.listdir(st.ws.path("jobs"))) == 1                                             # no second job
    assert cli.register(st.ws, Q2)["reused"] is True                                           # the CLI agrees
    assert [e["event"] for e in src.events(version_id=v["id"])][-2:] == ["c1_registration_requested", "c1_registered"]
    assert c1["label"] in c.get("/c1-refresh").get_data(as_text=True)


def test_ui_baseline_end_to_end(tmp_path, october_root, monkeypatch, repo_stores_untouched):
    """The UI baseline runs the real cli baseline worker against a disposable October release state."""
    monkeypatch.setenv("LCT_C1_DATA_ROOT", october_root)
    before = tree(october_root, *GUARDED)
    app, _, st = _ui_app(tmp_path)
    c = app.test_client()
    r = c.post("/api/c1-refresh/baseline", json={})
    assert r.status_code == 202, r.get_json()
    j = _wait_job(c, r.get_json()["job"])
    assert j["state"] == "COMPLETE" and j["baseline_passed"] is True and j["stage"] == "done", j
    assert os.path.exists(st.ws.path("baseline", j["source_set_id"], "reproduction.json"))
    page = c.get("/c1-refresh").get_data(as_text=True)
    assert "PASSED" in page and "Re-run baseline reproduction" in page
    assert tree(october_root, *GUARDED) == before

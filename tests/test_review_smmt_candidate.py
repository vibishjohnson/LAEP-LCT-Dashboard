"""
Review builds embed a selected SMMT nowcast candidate instead of the live nowcast files (approved by user 2026-12-17:
"I've updated the SMMT numbers, can we refresh that in the dashboard?"; review builds only).

review_status.smmt_candidates / newest_valid_smmt / validate_smmt_candidate / smmt_selection / validate_selection(smmt_candidate=...),
review_build.embed_smmt (+ the unchanged bus / HGV exclusion), the review_build CLI (--smmt-candidate), the /api/review/build route,
the /data-status template and the browser-runner nowcast check. Synthetic candidates in temporary folders; the guard fixture proves
dashboard.html and project/output_processed/** are byte-identical afterwards. Run from the repository root with temporary stores:
  $env:PYTHONDONTWRITEBYTECODE=1; $env:LCT_SOURCE_REGISTRY=...; $env:LCT_MCS_WORKSPACE=...; $env:LCT_C1_WORKSPACE=...
  python -m pytest tests/test_review_smmt_candidate.py -q -p no:cacheprovider
"""
import hashlib
import io
import json
import os

import pandas as pd
import pytest

from data_manager import review_build as RB
from data_manager import review_ev_exclusion as EX
from data_manager import review_status as RS
from data_manager import smmt_candidate_builder as SCB
from tests.test_review_ev_exclusion import C1_SHA, CURRENT_VEH, live_files, make_split

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INT = EX.INT
FP = "f" * 64
NAMES = ("smmt_nowcast_dno.csv", "smmt_nowcast_la.csv", "smmt_nowcast_laep.csv")
NEW_MONTHS = ("2026-07", "2026-08", "2026-09", "2026-10", "2026-11")


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _tree(root):
    return {os.path.relpath(os.path.join(d, f), root): _sha(open(os.path.join(d, f), "rb").read()) for d, _, fs in os.walk(root) for f in fs}


@pytest.fixture(scope="module", autouse=True)
def live_untouched():
    """dashboard.html and every file under project/output_processed (incl. integration/) are byte-identical afterwards."""
    before = (_sha(open(os.path.join(REPO, "dashboard.html"), "rb").read()), _tree(os.path.join(REPO, "project", "output_processed")))
    yield
    assert (_sha(open(os.path.join(REPO, "dashboard.html"), "rb").read()), _tree(os.path.join(REPO, "project", "output_processed"))) == before


@pytest.fixture
def builder(tmp_path):
    """An SMMT candidate builder on a temporary root (latest actual 2026-06) whose current input fingerprint is FP."""
    root = tmp_path / "root"
    integ = root.joinpath(*INT.split("/"))
    integ.mkdir(parents=True)
    (integ / "metadata.json").write_text(json.dumps({"latest_actual_period": "2026-06"}))
    b = SCB.SMmtCandidateBuilder(str(root), db_path=str(tmp_path / "none.db"))
    b.inputs = lambda hasher=None: {"fingerprint": FP}
    return b


def make_cand(b, cid, created, months=NEW_MONTHS, baseline="2026-06", fp=FP, status="VALIDATED", qa=(21, 21)):
    """A sealed candidate folder as SMmtCandidateBuilder.generate writes it (the published files only, plus manifest)."""
    d = os.path.join(b.candidates_dir, cid)
    os.makedirs(d)
    src = live_files(baseline=baseline, nowcast_months=months)
    files = {}
    for n in NAMES:
        with open(os.path.join(d, n), "wb") as f:
            f.write(src[f"{INT}/{n}"])
        files[n] = _sha(src[f"{INT}/{n}"])
    man = {"candidate_id": cid, "method_id": SCB.METHOD_ID, "status": status, "created_utc": created, "baseline_period": baseline,
           "nowcast_months": list(months), "latest_nowcast_month": months[-1], "qa_passed": qa[0], "qa_total": qa[1],
           "inputs": {"fingerprint": fp, "smmt_entries": []}, "files_sha256": files, "data_sha256": _sha(json.dumps(files).encode()),
           "c1_release_sources": {"release": "R-TEST"}, "ukpn_stock_by_month": {}, "smmt_uk_registrations": {}}
    man["seal_sha256"] = SCB._sha_json({k: v for k, v in man.items() if k != "seal_sha256"})
    with open(os.path.join(d, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(man, f)
    return cid, d


# ------------------------------------------------------------------ selection
def test_valid_candidate_is_accepted_and_is_the_default(builder):
    cid, _ = make_cand(builder, "SMMT-2026-06-to-2026-11-ffffffff-A", "2026-12-17T09:00:00Z")
    assert RS.validate_smmt_candidate(cid, builder=builder)["candidate_id"] == cid
    assert RS.newest_valid_smmt(builder=builder) == cid
    sel = RS.smmt_selection(None, builder=builder)
    assert sel["source"] == "candidate" and sel["id"] == cid and sel["default"] and sel["months"] == list(NEW_MONTHS) and sel["qa"] == "21/21"
    assert RS.smmt_selection(cid, builder=builder)["default"] is False


@pytest.mark.parametrize("kind,match", [
    ("stale", "is stale: inputs changed since generation"),
    ("tampered", r"is tampered \(changed since sealing\)"),
    ("failed", "is failed"),
    ("rejected", "is rejected: not wanted"),
    ("baseline", "baseline 2026-03, not the latest actual 2026-06 .*baseline mismatch"),
    ("method", "is stale: generated with superseded method"),
    ("missing", "not found"),
])
def test_unusable_candidates_are_refused_with_a_clear_message(builder, kind, match):
    cid = f"SMMT-T-{kind}"
    if kind != "missing":
        _, d = make_cand(builder, cid, "2026-12-17T09:00:00Z", fp="0" * 64 if kind == "stale" else FP,
                         baseline="2026-03" if kind == "baseline" else "2026-06",
                         months=("2026-04", "2026-05") if kind == "baseline" else NEW_MONTHS,
                         status="FAILED" if kind == "failed" else "VALIDATED")
        if kind == "tampered":
            open(os.path.join(d, "smmt_nowcast_la.csv"), "ab").write(b"x\n")
        if kind == "rejected":
            json.dump({"candidate_id": cid, "reason": "not wanted", "rejected_utc": "t"}, open(os.path.join(d, "rejection.json"), "w"))
        if kind == "method":
            m = json.load(open(os.path.join(d, "manifest.json")))
            m["method_id"] = "OLD"
            m["seal_sha256"] = SCB._sha_json({k: v for k, v in m.items() if k != "seal_sha256"})
            json.dump(m, open(os.path.join(d, "manifest.json"), "w"))
    with pytest.raises(RS.SelectionError, match=match):
        RS.validate_smmt_candidate(cid, builder=builder)
    rows, err = RS.smmt_candidates(builder=builder)
    assert err is None and all(not r["valid"] for r in rows)
    assert RS.newest_valid_smmt(builder=builder) is None


def test_default_skips_newer_unusable_candidates_and_falls_back_to_live(builder):
    assert RS.smmt_selection(None, builder=builder) == {"source": "live", "id": None, "default": True, "note": RS.SMMT_LIVE_FALLBACK}
    good, _ = make_cand(builder, "SMMT-T-GOOD", "2026-12-17T09:00:00Z")
    make_cand(builder, "SMMT-T-NEWER-STALE", "2026-12-17T10:00:00Z", fp="0" * 64)
    make_cand(builder, "SMMT-T-NEWEST-BASELINE", "2026-12-17T11:00:00Z", baseline="2026-03", months=("2026-04",))
    rows, _ = RS.smmt_candidates(builder=builder)
    assert [r["id"] for r in rows] == ["SMMT-T-NEWEST-BASELINE", "SMMT-T-NEWER-STALE", "SMMT-T-GOOD"]
    assert [r["valid"] for r in rows] == [False, False, True] and "baseline mismatch" in rows[0]["problem"] and "is stale" in rows[1]["problem"]
    assert RS.smmt_selection("", builder=builder)["id"] == good
    with pytest.raises(RS.SelectionError, match="is stale"):              # an explicit unusable id is refused, never replaced
        RS.smmt_selection("SMMT-T-NEWER-STALE", builder=builder)


def test_unreadable_candidate_store_falls_back_to_live(tmp_path):
    b = SCB.SMmtCandidateBuilder(str(tmp_path / "nothing"), db_path=str(tmp_path / "none.db"))
    rows, err = RS.smmt_candidates(builder=b)
    assert rows == [] and err.startswith("SMMT nowcast candidates not checked")
    assert RS.smmt_selection(None, builder=b)["source"] == "live"


def test_validate_selection_checks_the_smmt_candidate(tmp_path, builder, monkeypatch):
    from tests.test_review_status import _FakeStore, _sealed_charger, _sealed_mcs
    st = _FakeStore(str(tmp_path / "ws"))
    _sealed_mcs(tmp_path / "ws", "MCSC-T", "2026-12-02T00:00:00Z", "fp")
    _sealed_charger(tmp_path / "ws", "EVCC-T", "a", "b")
    monkeypatch.setattr(EX, "current_c1_lsoa", lambda: {"release_id": "R-TEST", "path": "x", "sha256": C1_SHA})
    monkeypatch.setattr(EX, "current_veh0142", lambda registry_root=None: CURRENT_VEH, raising=False)
    sid, _ = make_split(tmp_path / "c1ws")
    kw = dict(require_current=False, ev_split=sid, c1_workspace=str(tmp_path / "c1ws"), smmt_builder=builder)
    assert RS.validate_selection("MCSC-T", "EVCC-T", st, **kw)["smmt"]["source"] == "live"       # nothing valid: live files
    good, _ = make_cand(builder, "SMMT-T-GOOD", "2026-12-17T09:00:00Z")
    stale, _ = make_cand(builder, "SMMT-T-STALE", "2026-12-17T10:00:00Z", fp="0" * 64)
    sel = RS.validate_selection("MCSC-T", "EVCC-T", st, **kw)
    assert sel["smmt"]["id"] == good and sel["smmt"]["seal"] and sel["ev_bodytype"]["id"] == sid
    with pytest.raises(RS.SelectionError, match="SMMT nowcast candidate SMMT-T-STALE is stale"):
        RS.validate_selection("MCSC-T", "EVCC-T", st, smmt_candidate=stale, **kw)


# ------------------------------------------------------------------ build: embedding + the unchanged bus / HGV exclusion
def test_embed_replaces_every_live_nowcast_file_and_the_exclusion_applies_unchanged(tmp_path, builder):
    cid, d = make_cand(builder, "SMMT-T-GOOD", "2026-12-17T09:00:00Z")
    live = live_files()                                                    # live nowcast: 2026-07..2026-08
    files, info = RB.embed_smmt(live, cid, builder)
    for n in NAMES:                                                        # all three levels from the candidate (never mixed)
        assert files[f"{INT}/{n}"] == open(os.path.join(d, n), "rb").read() != live[f"{INT}/{n}"]
    man = json.loads(files[RB.SMMT_MANIFEST_REL])
    assert man["candidate_id"] == cid and man["nowcast_months"] == list(NEW_MONTHS) and man["latest_nowcast_month"] == "2026-11"
    assert man["files"] == {n: _sha(files[f"{INT}/{n}"]) for n in NAMES} and man["review_build_source"]["candidate_id"] == cid
    assert info["source"] == "candidate" and info["candidate_id"] == cid and info["live_nowcast_not_used"]["latest_nowcast_month"] == "2026-08"
    assert {k for k in live if files[k] != live[k]} == {f"{INT}/{n}" for n in NAMES} | {RB.SMMT_MANIFEST_REL}
    sid, sdir = make_split(tmp_path / "c1ws")
    from data_manager import ev_bodytype as EB
    new, rep = EX.apply(files, sdir, EB.load(str(tmp_path / "c1ws"), sid))
    assert rep["nowcast"]["state"] == "adjusted" and rep["nowcast"]["levels"]["dno"]["months"] == list(NEW_MONTHS)
    from tests.test_review_ev_exclusion import _bh
    for lvl, (geo, _, _, fn) in EX.LEVELS.items():                       # candidate - buses/HGV of the latest actual, held flat
        cand = pd.read_csv(os.path.join(d, fn), dtype={geo: str})
        emb = pd.read_csv(io.BytesIO(new[f"{INT}/{fn}"]), dtype={geo: str})
        assert len(cand) == len(emb) == len(NEW_MONTHS) * len(cand[[geo, "EV_Type"]].drop_duplicates())
        for (_, a), (_, b_) in zip(cand.iterrows(), emb.iterrows()):
            assert b_.value == a.value - _bh(lvl, "2026-06", a[geo], a.EV_Type)
    m2 = json.loads(new[RB.SMMT_MANIFEST_REL])
    assert m2["review_build_adjustment"]["live_files_sha256"] == info["candidate_files_sha256"]
    # the header "Latest data" line follows the embedded nowcast automatically
    from tests.test_review_status import _files
    base = _files(["2025-04", "2026-03"], ["2025-04", "2026-03"])
    cut = RS.detect_cutoffs(lambda rel: new[RB.SMMT_MANIFEST_REL] if rel == RB.SMMT_MANIFEST_REL else base(rel))
    assert cut["ev_nowcast"] == "2026-11"
    assert RB.latest_data_line(cut).endswith("Electric vehicles to June 2026 (estimates to November 2026)")


def test_embed_without_a_candidate_keeps_the_live_files(builder):
    live = live_files()
    files, info = RB.embed_smmt(live, None, builder)
    assert files is live and info["source"] == "live" and info["candidate_id"] == "SMMT-T" and info["note"] == RS.SMMT_LIVE_FALLBACK


def test_embed_refuses_tampered_stale_or_mismatched_candidates(builder):
    cid, d = make_cand(builder, "SMMT-T-GOOD", "2026-12-17T09:00:00Z")
    with pytest.raises(RB.BuildError, match="is not the embedded latest actual"):
        RB.embed_smmt(live_files(baseline="2026-06", latest="2026-09"), cid, builder)
    open(os.path.join(d, "smmt_nowcast_dno.csv"), "ab").write(b"\n")
    with pytest.raises(RB.BuildError, match="tampered"):
        RB.embed_smmt(live_files(), cid, builder)
    stale, _ = make_cand(builder, "SMMT-T-STALE", "2026-12-17T10:00:00Z", fp="0" * 64)
    with pytest.raises(RB.BuildError, match="is stale"):
        RB.embed_smmt(live_files(), stale, builder)


# ------------------------------------------------------------------ CLI, web route, page, browser runner
def test_cli_takes_an_smmt_candidate_and_defaults_to_the_newest_valid(tmp_path, builder, monkeypatch, capsys):
    from data_manager.mcs import candidate as CAND
    from tests.test_review_status import _cli_workspace, _sealed_mcs
    ws = _cli_workspace(tmp_path)
    _sealed_mcs(ws, "MCSC-NOW", "2026-12-02T14:00:00Z", "now")
    c1ws = tmp_path / "c1ws"
    sid, _ = make_split(c1ws)
    monkeypatch.setattr(CAND, "current_inputs", lambda store, **kw: ({}, "now", None))
    monkeypatch.setattr(EX, "current_c1_lsoa", lambda: {"release_id": "R-TEST", "path": "x", "sha256": C1_SHA})
    monkeypatch.setattr(EX, "current_veh0142", lambda registry_root=None: CURRENT_VEH, raising=False)
    monkeypatch.setattr(RS, "_smmt_builder", lambda repo: builder)
    built = []
    monkeypatch.setattr(RB, "build", lambda out, m, c, w, v=None, **kw: built.append(kw.get("smmt_candidate")) or
                        {"built_at": "t", "output": {}, "mcs_candidate": {"id": m}, "charger_candidate": {"id": c}, "ev_bodytype": {}})
    run = lambda *a: RB.main(["--out", str(tmp_path / "out"), "--workspace", str(ws), "--c1-workspace", str(c1ws), *a])
    run()
    assert built == [None] and "live nowcast files" in capsys.readouterr().err          # no candidate: live files
    good, _ = make_cand(builder, "SMMT-T-GOOD", "2026-12-17T09:00:00Z")
    stale, _ = make_cand(builder, "SMMT-T-STALE", "2026-12-17T10:00:00Z", fp="0" * 64)
    run()
    assert built[-1] == good and f"newest valid candidate {good}" in capsys.readouterr().err
    with pytest.raises(SystemExit) as e:
        run("--smmt-candidate", stale)
    assert e.value.code == 2 and "SMMT-T-STALE is stale" in capsys.readouterr().err and len(built) == 2
    run("--smmt-candidate", good)
    assert built[-1] == good


def test_web_build_route_passes_the_smmt_candidate_and_refuses_a_stale_one(tmp_path, builder, monkeypatch):
    import types
    from flask import Flask
    from data_manager import review_web
    from data_manager.mcs import candidate as CAND
    from tests.test_review_status import _FakeStore, _cli_workspace, _sealed_mcs
    ws = _cli_workspace(tmp_path)
    _sealed_mcs(ws, "MCSC-NOW", "2026-12-02T14:00:00Z", "now")
    c1ws = tmp_path / "c1ws"
    sid, _ = make_split(c1ws)
    monkeypatch.setattr(CAND, "current_inputs", lambda store, **kw: ({}, "now", None))
    monkeypatch.setattr(EX, "current_c1_lsoa", lambda: {"release_id": "R-TEST", "path": "x", "sha256": C1_SHA})
    monkeypatch.setattr(EX, "current_veh0142", lambda registry_root=None: CURRENT_VEH, raising=False)
    good, _ = make_cand(builder, "SMMT-T-GOOD", "2026-12-17T09:00:00Z")
    stale, _ = make_cand(builder, "SMMT-T-STALE", "2026-12-17T10:00:00Z", fp="0" * 64)
    calls = []
    monkeypatch.setattr(RS, "build_review", lambda m, c, store, **kw: calls.append((kw.get("smmt_candidate"), kw.get("smmt_builder"))) or
                        {"out_dir": "x", "data_qa_failed": [], "data_qa": "1/1"})
    app = Flask(__name__, template_folder=os.path.join(REPO, "templates"))
    review_web.init_app(app, store=_FakeStore(str(ws)))
    app.extensions["lct_c1"] = types.SimpleNamespace(ws=types.SimpleNamespace(root=str(c1ws)))
    app.extensions["lct_smmt"] = types.SimpleNamespace(builder=builder)
    c = app.test_client()
    body = {"mcs_candidate": "MCSC-NOW", "charger_candidate": "EVCC-T", "ev_split": sid, "confirm_mcs": "MCSC-NOW",
            "confirm_chargers": "EVCC-T", "confirm_review_only": True}
    r = c.post("/api/review/build", json={**body, "smmt_candidate": stale})
    assert r.status_code == 409 and "SMMT-T-STALE is stale" in r.get_json()["error"] and calls == []
    r = c.post("/api/review/build?wait=1", json={**body, "smmt_candidate": good})
    assert r.status_code == 202 and calls == [(good, builder)]
    r = c.post("/api/review/build?wait=1", json=body)                   # empty: the newest valid candidate
    assert r.status_code == 202 and calls[-1] == (good, builder)


def test_data_status_template_has_the_smmt_dropdown_and_posts_it():
    t = open(os.path.join(REPO, "templates", "review_builds.html"), encoding="utf-8").read()
    assert 'id="smmt-cands"' in t and '<select name="smmt" id="smmt">' in t and "for x in s.smmt_candidates if x.valid" in t
    assert '<option value="LIVE">Live nowcast files' in t and "(no valid SMMT nowcast candidate)" in t
    assert "smmt_candidate: (document.getElementById('smmt') || {}).value || ''" in t and "b.smmt" in t


def _render_smmt_select(cands):
    import re
    from jinja2 import Template
    t = open(os.path.join(REPO, "templates", "review_builds.html"), encoding="utf-8").read()
    snippet = re.search(r'<select name="smmt" id="smmt">.*?</select>', t, re.S).group(0)
    return re.findall(r'<option value="([^"]*)">([^<]*)</option>', Template(snippet).render(s={"smmt_candidates": cands}))


def test_data_status_dropdown_always_sends_an_explicit_value():
    """Sentinel P3 F1: every option carries an explicit value; "Live nowcast files" = LIVE, also when valid candidates exist."""
    none = _render_smmt_select([{"id": "SMMT-X", "months": "a to b", "valid": False}])
    assert none == [("LIVE", "Live nowcast files (no valid SMMT nowcast candidate)")]
    two = _render_smmt_select([{"id": "SMMT-NEW", "months": "2026-07 to 2026-11", "valid": True},
                               {"id": "SMMT-BAD", "months": "-", "valid": False},
                               {"id": "SMMT-OLD", "months": "2026-07 to 2026-08", "valid": True}])
    assert [v for v, _ in two] == ["SMMT-NEW", "SMMT-OLD", "LIVE"] and "newest valid (default)" in two[0][1]
    assert two[-1] == ("LIVE", "Live nowcast files") and all(v for v, _ in two)


# ------------------------------------------------------------------ Sentinel P3 F1: explicit live choice
def test_explicit_live_is_honoured_and_never_re_resolved(builder):
    good, _ = make_cand(builder, "SMMT-T-GOOD", "2026-12-17T09:00:00Z")
    for v in ("LIVE", "live", " LIVE "):
        sel = RS.smmt_selection(v, builder=builder)
        assert sel == {"source": "live", "id": None, "default": False, "note": RS.SMMT_LIVE_EXPLICIT}
        assert RS.smmt_build_arg(sel) == RS.SMMT_LIVE
    assert RS.smmt_build_arg(RS.smmt_selection(None, builder=builder)) == good       # empty: the newest valid candidate
    assert RS.smmt_build_arg({"source": "live", "id": None, "default": True}) is None  # fallback stays a default
    files, info = RB.embed_smmt(live_files(), RS.SMMT_LIVE, builder)
    assert info["source"] == "live" and info["note"] == RS.SMMT_LIVE_EXPLICIT and info["explicit"] is True
    assert files[RB.SMMT_MANIFEST_REL] == live_files()[RB.SMMT_MANIFEST_REL]


def test_validate_selection_and_web_route_honour_explicit_live(tmp_path, builder, monkeypatch):
    import types
    from flask import Flask
    from data_manager import review_web
    from data_manager.mcs import candidate as CAND
    from tests.test_review_status import _FakeStore, _cli_workspace, _sealed_mcs
    ws = _cli_workspace(tmp_path)
    _sealed_mcs(ws, "MCSC-NOW", "2026-12-02T14:00:00Z", "now")
    c1ws = tmp_path / "c1ws"
    sid, _ = make_split(c1ws)
    monkeypatch.setattr(CAND, "current_inputs", lambda store, **kw: ({}, "now", None))
    monkeypatch.setattr(EX, "current_c1_lsoa", lambda: {"release_id": "R-TEST", "path": "x", "sha256": C1_SHA})
    monkeypatch.setattr(EX, "current_veh0142", lambda registry_root=None: CURRENT_VEH, raising=False)
    make_cand(builder, "SMMT-T-GOOD", "2026-12-17T09:00:00Z")                 # a valid candidate exists
    assert RS.validate_selection("MCSC-NOW", "EVCC-T", _FakeStore(str(ws)), ev_split=sid, c1_workspace=str(c1ws),
                                 smmt_candidate="LIVE", smmt_builder=builder)["smmt"]["source"] == "live"
    calls = []
    monkeypatch.setattr(RS, "build_review", lambda m, c, store, **kw: calls.append(kw.get("smmt_candidate")) or
                        {"out_dir": "x", "data_qa_failed": [], "data_qa": "1/1"})
    app = Flask(__name__, template_folder=os.path.join(REPO, "templates"))
    review_web.init_app(app, store=_FakeStore(str(ws)))
    app.extensions["lct_c1"] = types.SimpleNamespace(ws=types.SimpleNamespace(root=str(c1ws)))
    app.extensions["lct_smmt"] = types.SimpleNamespace(builder=builder)
    body = {"mcs_candidate": "MCSC-NOW", "charger_candidate": "EVCC-T", "ev_split": sid, "confirm_mcs": "MCSC-NOW",
            "confirm_chargers": "EVCC-T", "confirm_review_only": True, "smmt_candidate": "LIVE"}
    r = app.test_client().post("/api/review/build?wait=1", json=body)
    assert r.status_code == 202 and calls == ["LIVE"]
    assert r.get_json()["job"]["state"] == "BUILT_AND_DATA_QA_PASSED"


def test_cli_explicit_live(tmp_path, builder, monkeypatch, capsys):
    from data_manager.mcs import candidate as CAND
    from tests.test_review_status import _cli_workspace, _sealed_mcs
    ws = _cli_workspace(tmp_path)
    _sealed_mcs(ws, "MCSC-NOW", "2026-12-02T14:00:00Z", "now")
    c1ws = tmp_path / "c1ws"
    make_split(c1ws)
    monkeypatch.setattr(CAND, "current_inputs", lambda store, **kw: ({}, "now", None))
    monkeypatch.setattr(EX, "current_c1_lsoa", lambda: {"release_id": "R-TEST", "path": "x", "sha256": C1_SHA})
    monkeypatch.setattr(EX, "current_veh0142", lambda registry_root=None: CURRENT_VEH, raising=False)
    monkeypatch.setattr(RS, "_smmt_builder", lambda repo: builder)
    make_cand(builder, "SMMT-T-GOOD", "2026-12-17T09:00:00Z")
    built = []
    monkeypatch.setattr(RB, "build", lambda out, m, c, w, v=None, **kw: built.append(kw.get("smmt_candidate")) or
                        {"built_at": "t", "output": {}, "mcs_candidate": {"id": m}, "charger_candidate": {"id": c}, "ev_bodytype": {}})
    RB.main(["--out", str(tmp_path / "out"), "--workspace", str(ws), "--c1-workspace", str(c1ws), "--smmt-candidate", "LIVE"])
    assert built == ["LIVE"]


# ------------------------------------------------------------------ Sentinel P3 F3: cached listing, uncached gate
def test_listing_uses_the_hash_cache_and_the_gate_re_hashes(tmp_path, builder):
    cid, d = make_cand(builder, "SMMT-T-GOOD", "2026-12-17T09:00:00Z")
    cache = RS.HashCache(str(tmp_path / "cache" / "sha256_cache.json"))
    rows, _ = RS.smmt_candidates(builder=builder, cache=cache)
    assert rows[0]["valid"] and cache.misses == len(NAMES) and cache.hits == 0
    rows, _ = RS.smmt_candidates(builder=builder, cache=cache)
    assert rows[0]["valid"] and cache.hits == len(NAMES) and cache.misses == len(NAMES)    # second call: no re-hash
    assert RS.newest_valid_smmt(builder=builder, cache=cache) == cid and cache.misses == len(NAMES)
    # a cache entry that no longer matches the file (same size and mtime): the listing trusts it, the gate re-hashes and refuses
    p = os.path.join(d, "smmt_nowcast_la.csv")
    st = os.stat(p)
    data = bytearray(open(p, "rb").read())
    data[-2] = ord("9") if data[-2] != ord("9") else ord("8")
    open(p, "wb").write(bytes(data))
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert RS.smmt_candidates(builder=builder, cache=cache)[0][0]["valid"]
    with pytest.raises(RS.SelectionError, match="tampered"):
        RS.validate_smmt_candidate(cid, builder=builder)
    with pytest.raises(RS.SelectionError, match="tampered"):
        RS.smmt_selection(None, builder=builder, cache=cache)                 # default chosen from the cache, then re-validated
    with pytest.raises(RB.BuildError, match="tampered"):
        RB.embed_smmt(live_files(), cid, builder)


def test_builder_inputs_and_status_take_a_hasher(tmp_path):
    """inputs / verify / status hash through the given function (the /data-status cache); default = re-hash (_sha_file)."""
    b = SCB.SMmtCandidateBuilder(str(tmp_path / "root"), db_path=str(tmp_path / "none.db"))
    os.makedirs(b.candidates_dir)
    cid, d = make_cand(b, "SMMT-T-H", "2026-12-17T09:00:00Z")
    seen = []
    h = lambda p: seen.append(os.path.basename(p)) or SCB._sha_file(p)
    assert b.verify(cid, hasher=h)[0] and sorted(seen) == sorted(NAMES)
    seen.clear()
    assert b.status(cid, FP, hasher=h)["state"] == "VALIDATED" and sorted(seen) == sorted(NAMES)


def test_status_page_passes_its_cache_to_the_smmt_listing():
    import inspect
    assert "smmt_candidates(repo, smmt_builder, cache=cache)" in inspect.getsource(RS.status)


# ------------------------------------------------------------------ Sentinel P3 F4: analyst page-data label
def test_page_metadata_labels_the_pre_exclusion_nowcast_by_its_source():
    import inspect
    src = inspect.getsource(RB.build)
    assert '"nowcast_source": smmt_info["source"]' in src and '"nowcast_source": v_["nowcast"]' in src and '"live": ev_live' not in src
    from data_manager import review_data_qa as QA
    assert "ev_exclusion.nowcast_source names the SMMT nowcast source" in inspect.getsource(QA.run).replace('"\n              "', "")


def test_browser_runner_checks_the_plotted_nowcast_months():
    from data_manager import review_browser_test as BT
    trace = lambda c, name: next((t for t in c["raw"]["stockChart"] if t["name"] == name), None)
    uk = {"raw": {"stockChart": [{"name": "SMMT provisional nowcast", "x": ["2026-06-30", "2026-07-31", "2026-08-31", "2026-09-30"]}]}}
    smm = {"baseline_period": "2026-06", "nowcast_months": ["2026-07", "2026-08", "2026-09"]}
    sn = {"source": "candidate", "candidate_id": "SMMT-T"}
    assert BT.nowcast_source_check(uk, trace, smm, sn, True)["passed"]
    assert not BT.nowcast_source_check(uk, trace, {**smm, "nowcast_months": ["2026-07", "2026-08", "2026-09", "2026-10"]}, sn, True)["passed"]

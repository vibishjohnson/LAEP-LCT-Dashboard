"""Legacy POST /api/promote is disabled (approved 2026-12-02).

Every request is refused with HTTP 403 and the agreed notice, AtomicPromotion is never called, and nothing is written.
The promotion review page shows the same notice and offers no working promote button.
Legacy POST /api/rollback is disabled in the same way (approved 2026-12-02, "4) okay"); ManualRollback is never called
and the rollback options page offers no working rollback button.
"""
import hashlib
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

MESSAGE = ("Legacy promotion is disabled; the Data Manager currently produces review builds only. "
           "Live publication requires the guarded release steps.")
WATCHED = [os.path.join(ROOT, "project", "promotion_history.jsonl"),
           os.path.join(ROOT, "project", "dft_staging", "candidate_registry.json"),
           os.path.join(ROOT, "project", "data_manager", "database.db")]
WATCHED_DIRS = [os.path.join(ROOT, "project", "output_processed"), os.path.join(ROOT, "project", "production_backups")]


@pytest.fixture(scope="module")
def admin_app(tmp_path_factory):
    """The real Flask app; its import-time registry and database are redirected to a temporary folder."""
    if "app_data_manager" in sys.modules:
        return sys.modules["app_data_manager"]
    import data_manager.candidate_registry as cr
    import data_manager.db as dbm
    tmp = tmp_path_factory.mktemp("legacy_promote")
    real_registry, real_defaults = cr.CandidateRegistry, dbm.Database.__init__.__defaults__
    cr.CandidateRegistry = lambda project_root: real_registry(str(tmp))
    dbm.Database.__init__.__defaults__ = (str(tmp / "db.sqlite"),)
    try:
        import app_data_manager as A
    finally:
        cr.CandidateRegistry = real_registry
        dbm.Database.__init__.__defaults__ = real_defaults
    A.CandidateRegistry = real_registry
    return A


def _snapshot():
    files = {p: hashlib.sha256(open(p, "rb").read()).hexdigest() if os.path.exists(p) else None for p in WATCHED}
    trees = {}
    for d in WATCHED_DIRS:
        for base, _dirs, names in os.walk(d):
            for n in names:
                p = os.path.join(base, n)
                st = os.stat(p)
                trees[p] = (st.st_size, st.st_mtime_ns)
    return files, trees


class _MustNotBeCalled:
    def __init__(self, *a, **k):
        raise AssertionError("AtomicPromotion must not be constructed by the disabled /api/promote route")


def test_api_promote_refuses_every_request_and_writes_nothing(admin_app, monkeypatch):
    A = admin_app
    import data_manager.promotion as promotion
    monkeypatch.setattr(A, "AtomicPromotion", _MustNotBeCalled)
    monkeypatch.setattr(promotion, "AtomicPromotion", _MustNotBeCalled)
    before = _snapshot()
    c = A.app.test_client()
    requests = [
        dict(json={"run_id": "run_20260930_143022"}),            # legacy DfT run id
        dict(json={"run_id": "smmt_nowcast_20261001_121056"}),   # legacy nowcast run id
        dict(json={"run_id": "SMMT-20261001-x"}),                # SMMT candidate id
        dict(json={}),                                           # missing run id
        dict(data="not json", content_type="text/plain"),       # no JSON body
    ]
    for kw in requests:
        r = c.post("/api/promote", **kw)
        assert r.status_code == 403, kw
        body = r.get_json()
        assert body["success"] is False and body["disabled"] is True, kw
        assert body["message"] == MESSAGE, kw
    assert _snapshot() == before


def test_module_message_matches_agreed_text(admin_app):
    assert admin_app.LEGACY_PROMOTION_DISABLED_MESSAGE == MESSAGE


ROLLBACK_MESSAGE = ("Legacy rollback is disabled; the Data Manager currently produces review builds only. "
                    "Live restores require the guarded release steps.")


class _RollbackMustNotBeCalled:
    def __init__(self, *a, **k):
        raise AssertionError("ManualRollback must not be constructed by the disabled /api/rollback route")


def test_api_rollback_refuses_every_request_and_writes_nothing(admin_app, monkeypatch):
    """Legacy POST /api/rollback is disabled (approved 2026-12-02): 403, agreed notice, ManualRollback never called."""
    A = admin_app
    import data_manager.promotion as promotion
    monkeypatch.setattr(A, "ManualRollback", _RollbackMustNotBeCalled)
    monkeypatch.setattr(promotion, "ManualRollback", _RollbackMustNotBeCalled)
    before = _snapshot()
    c = A.app.test_client()
    requests = [
        dict(json={"backup_id": "promotion_20261001_124008_smmt_nowcast_20261001_121056"}),  # real-looking backup id
        dict(json={"backup_id": "../../etc"}),
        dict(json={}),                                       # missing backup id
        dict(data="not json", content_type="text/plain"),    # no JSON body
    ]
    for kw in requests:
        r = c.post("/api/rollback", **kw)
        assert r.status_code == 403, kw
        body = r.get_json()
        assert body["success"] is False and body["disabled"] is True, kw
        assert body["message"] == ROLLBACK_MESSAGE, kw
    assert _snapshot() == before


def test_module_rollback_message_matches_agreed_text(admin_app):
    assert admin_app.LEGACY_ROLLBACK_DISABLED_MESSAGE == ROLLBACK_MESSAGE


def test_rollback_options_page_shows_notice_and_no_working_rollback_button(admin_app):
    A = admin_app
    with A.app.test_request_context("/rollback-options"):
        html = A.render_template("rollback_options.html",
                                 backups=[{"backup_id": "promotion_x", "timestamp": "2026-10-01T12:40:08"}])
    assert ROLLBACK_MESSAGE in html
    assert "showRollbackConfirm(" not in html and "executeRollback(" not in html
    assert "fetch('/api/rollback'" not in html
    assert "ROLLBACK (DISABLED)" in html
    assert "disabled" in html.split("ROLLBACK (DISABLED)")[0].rsplit("<button", 1)[1]


# ---------------------------------------------------------------- app-wide request size limit (Sentinel follow-up)
def test_app_wide_request_limit_is_512_mib(admin_app):
    """Largest legitimate multipart upload is the Databricks LCT Register extract (~336 MiB); 512 MiB leaves headroom."""
    assert admin_app.app.config["MAX_CONTENT_LENGTH"] == 512 * 1024 * 1024


def test_oversized_request_gets_a_readable_413_and_writes_nothing(admin_app, monkeypatch):
    A = admin_app
    import data_manager.chargers as CH
    monkeypatch.setattr(CH, "register_source", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not register")))
    monkeypatch.setitem(A.app.config, "MAX_CONTENT_LENGTH", 1000)
    before = _snapshot()
    c = A.app.test_client()
    import io
    r = c.post("/api/lct-register/upload", data={"file": (io.BytesIO(b"x" * 5000), "register.csv"), "by": "t"},
               content_type="multipart/form-data")
    assert r.status_code == 413
    body = r.get_json()
    assert body["ok"] is False and body["success"] is False
    assert "too large" in body["error"] and "limit" in body["error"]
    from werkzeug.exceptions import RequestEntityTooLarge
    with A.app.test_request_context("/some-page", method="POST", headers={"Accept": "text/html"}):   # non-API path: HTML
        resp, code = A.request_entity_too_large(RequestEntityTooLarge())
    assert code == 413 and "text/html" in resp.mimetype and "too large" in resp.get_data(as_text=True)
    assert _snapshot() == before


@pytest.mark.parametrize("can_promote", [True, False])
def test_review_page_shows_notice_and_no_working_promote_button(admin_app, can_promote):
    A = admin_app
    with A.app.test_request_context("/promotion-review/run_x"):
        html = A.render_template("promotion_review.html", run_id="run_x", can_promote=can_promote,
                                 errors=[] if can_promote else ["blocked"], metadata={}, candidate_type="dft",
                                 current_vintage="2026Q1")
    assert 'onclick="confirmPromotion()"' not in html
    assert MESSAGE in html
    if can_promote:
        assert "PROMOTE TO PRODUCTION (DISABLED)" in html
        assert "disabled" in html.split("PROMOTE TO PRODUCTION (DISABLED)")[0].rsplit("<button", 1)[1]

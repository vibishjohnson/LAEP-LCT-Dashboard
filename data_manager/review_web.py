"""
Data status and offline review builds in the LCT Data Manager (Flask blueprint). A build never publishes, never changes pins,
releases or candidates: it writes a new review_build/dm_<timestamp>/ folder only. Publishing a checked build to the live site is a
separate, confirmed step (data_manager.dashboard_publish: a pull-request branch the user merges in GitHub); it never touches the
repository-root dashboard.html.

  GET  /data-status                   sources, vintages, latest periods, candidates, review builds, refresh flags
  POST /api/review/build              {mcs_candidate, charger_candidate, ev_split, smmt_candidate, confirm_mcs, confirm_chargers, confirm_review_only: true}
                                      (smmt_candidate empty = the newest valid SMMT nowcast candidate, else the live nowcast files;
                                       "LIVE" = the live nowcast files, explicitly, never re-resolved)
  GET  /api/review/build/status       background job state
  POST /api/review/publish            {folder, confirm_publish: true}  (approved by user 2026-12-18) runs
                                      python -m data_manager.dashboard_publish --build <folder> as a background job: validates the
                                      build again and pushes branch publish/<date> to the live site repository; the user merges the
                                      pull request in GitHub. Only builds whose data QA and browser test all passed are offered.
  GET  /api/review/publish/status     publish job state (pull-request link when done)
"""
import json
import os
import subprocess
import sys
import threading
import traceback

from flask import Blueprint, current_app, jsonify, render_template, request

from . import review_status as RS

bp = Blueprint("review_builds", __name__)


def init_app(app, store=None):
    app.extensions["lct_review"] = {"store": store, "job": {"state": "IDLE"}, "lock": threading.Lock(), "publish_job": {"state": "IDLE"}}
    app.register_blueprint(bp)


def _store():
    ext = current_app.extensions["lct_review"]
    if ext["store"] is None:
        mcs = current_app.extensions.get("lct_mcs")
        if mcs is not None:
            ext["store"] = mcs.store
        else:
            from .mcs.store import Store
            ext["store"] = Store()
    return ext["store"]


@bp.route("/data-status")
def page():
    ext = current_app.extensions["lct_review"]
    store = _store()
    smmt, c1, ing = (current_app.extensions.get(k) for k in ("lct_smmt", "lct_c1", "lct_ingest"))
    # the app's own source locations when those blueprints are registered; the standard locations otherwise.
    # LCT_HASH_CACHE (app config) overrides the hash cache file (default <workspace>/cache/sha256_cache.json; False = memory only)
    s = RS.status(repo=getattr(store, "repo_root", RS.REPO), store=store, cache_path=current_app.config.get("LCT_HASH_CACHE"),
                  smmt_builder=getattr(smmt, "builder", None), c1_registry_root=getattr(getattr(c1, "ws", None), "registry_root", None),
                  dft_registry_root=getattr(getattr(ing, "settings", None), "registry_root", None), c1_workspace=_c1_workspace())
    for b in s.get("builds", []):
        b["publishable"] = publishable(b)
    return render_template("review_builds.html", s=s, job=ext["job"], publish_job=ext.get("publish_job", {"state": "IDLE"}))


def _c1_workspace():
    """The C1 workspace of the app's C1 blueprint (EV body-type splits live there), else the standard one."""
    return getattr(getattr(current_app.extensions.get("lct_c1"), "ws", None), "root", None)


@bp.route("/api/review/build/status")
def job_status():
    return jsonify(current_app.extensions["lct_review"]["job"])


@bp.route("/api/review/build", methods=["POST"])
def build():
    ext = current_app.extensions["lct_review"]
    b = request.get_json(silent=True) or {}
    mcs, chg = (b.get("mcs_candidate") or "").strip(), (b.get("charger_candidate") or "").strip()
    split = (b.get("ev_split") or "").strip() or None
    smmt_cid = (b.get("smmt_candidate") or "").strip() or None
    if not b.get("confirm_review_only") or b.get("confirm_mcs") != mcs or b.get("confirm_chargers") != chg:
        return jsonify({"ok": False, "error": "confirm the exact candidate versions and tick \"I have checked the selected data and want to produce a dashboard update\""}), 400
    store = _store()
    c1ws = _c1_workspace()
    smmt_b = getattr(current_app.extensions.get("lct_smmt"), "builder", None)
    try:
        sel = RS.validate_selection(mcs, chg, store, ev_split=split, c1_workspace=c1ws, smmt_candidate=smmt_cid, smmt_builder=smmt_b)
    except RS.SelectionError as e:
        return jsonify({"ok": False, "error": str(e)}), 409
    smmt_cid = RS.smmt_build_arg(sel.get("smmt"))  # resolved once: the validated candidate, "LIVE" when chosen explicitly, None = live fallback
    with ext["lock"]:
        if ext["job"].get("state") == "RUNNING":
            return jsonify({"ok": False, "error": "a review build is already running"}), 429
        ext["job"] = {"state": "RUNNING", "stage": "starting", "selection": sel}

    def run(app):
        with app.app_context():
            try:
                r = RS.build_review(mcs, chg, store, progress=lambda m: ext["job"].update(stage=m), ev_split=split, c1_workspace=c1ws,
                                    smmt_candidate=smmt_cid, smmt_builder=smmt_b)
                ext["job"] = {"state": "BUILT_AND_DATA_QA_PASSED" if not r["data_qa_failed"] else "BUILT_WITH_DATA_QA_FAILURES", **r}
            except Exception as e:   # noqa: BLE001 - shown on the page
                ext["job"] = {"state": "FAILED", "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-1500:]}

    t = threading.Thread(target=run, args=(current_app._get_current_object(),), daemon=True)
    t.start()
    if request.args.get("wait") == "1":
        t.join()
    return jsonify({"ok": True, "job": ext["job"]}), 202


# ------------------------------------------------------------------ publish to the live site (approved by user 2026-12-18)
PUBLISH_CONFIRM_TEXT = "I have reviewed this build and want to open a publication pull request"
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _all_passed(x):
    """'n/n' with n > 0 (the /data-status QA and browser-test columns)."""
    try:
        a, b = str(x).split("/")
        return int(b) > 0 and int(a) == int(b)
    except ValueError:
        return False


def publishable(b):
    """Offered for publication: data QA and browser test both all passed, viewer page file name (the CLI validates everything again)."""
    return _all_passed(b.get("data_qa")) and _all_passed(b.get("browser")) and str(b.get("file") or "").startswith("LCT_Dashboard_")


@bp.route("/api/review/publish/status")
def publish_status():
    return jsonify(current_app.extensions["lct_review"].get("publish_job") or {"state": "IDLE"})


@bp.route("/api/review/publish", methods=["POST"])
def publish():
    ext = current_app.extensions["lct_review"]
    b = request.get_json(silent=True) or {}
    folder = (b.get("folder") or "").strip()
    if b.get("confirm_publish") is not True:
        return jsonify({"ok": False, "error": f"tick \"{PUBLISH_CONFIRM_TEXT}\""}), 400
    repo = getattr(_store(), "repo_root", RS.REPO)
    build = next((x for x in RS.review_builds(repo) if x["folder"] == folder), None)
    if build is None:
        return jsonify({"ok": False, "error": f"no build {folder!r} on this page"}), 404
    if not publishable(build):
        return jsonify({"ok": False, "error": "only builds whose data QA and browser test all passed can be published "
                                              f"(data QA {build.get('data_qa')}, browser test {build.get('browser')})"}), 409
    build_dir = os.path.abspath(os.path.join(repo, folder))
    if os.path.dirname(build_dir) != os.path.abspath(os.path.join(repo, "review_build")):
        return jsonify({"ok": False, "error": "the build folder must be directly under review_build"}), 400
    with ext["lock"]:
        if (ext.get("publish_job") or {}).get("state") == "RUNNING":
            return jsonify({"ok": False, "error": "a publication is already running"}), 429
        ext["publish_job"] = {"state": "RUNNING", "folder": folder, "stage": "validating the build and preparing the pull-request branch"}
    cmd = [sys.executable, "-m", "data_manager.dashboard_publish", "--build", build_dir, *current_app.config.get("LCT_PUBLISH_EXTRA_ARGS", [])]

    def run():
        try:
            p = subprocess.run(cmd, cwd=PROJECT_ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800,
                               env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
            from .dashboard_publish import JOB_RESULT_PREFIX
            res = next((json.loads(ln[len(JOB_RESULT_PREFIX):]) for ln in reversed(p.stdout.splitlines()) if ln.startswith(JOB_RESULT_PREFIX)), {})
            if p.returncode == 0 and res.get("ok"):
                ext["publish_job"] = {"state": "PULL_REQUEST_BRANCH_PUSHED", "folder": folder, "branch": res.get("branch"),
                                      "pr_link": res.get("pr_link"), "commit": res.get("commit"), "changelog_line": res.get("changelog_line"),
                                      "next": "open the pull-request link, review and merge it in GitHub, then check the live site"}
            else:
                ext["publish_job"] = {"state": "REFUSED" if p.returncode == 2 else "FAILED", "folder": folder,
                                      "error": res.get("error") or (p.stderr or "").strip()[-1500:]}
        except Exception as e:   # noqa: BLE001 - shown on the page
            ext["publish_job"] = {"state": "FAILED", "folder": folder, "error": f"{type(e).__name__}: {e}"}

    t = threading.Thread(target=run, daemon=True)
    t.start()
    if request.args.get("wait") == "1":
        t.join()
    return jsonify({"ok": True, "job": ext["publish_job"]}), 202

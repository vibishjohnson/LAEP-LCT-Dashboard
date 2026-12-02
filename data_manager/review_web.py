"""
Data status and offline review builds in the LCT Data Manager (Flask blueprint). Never publishes, never changes pins,
releases or candidates: a build writes a new review_build/dm_<timestamp>/ folder only.

  GET  /data-status                   sources, vintages, latest periods, candidates, review builds, refresh flags
  POST /api/review/build              {mcs_candidate, charger_candidate, confirm_mcs, confirm_chargers, confirm_review_only: true}
  GET  /api/review/build/status       background job state
"""
import os
import threading
import traceback

from flask import Blueprint, current_app, jsonify, render_template, request

from . import review_status as RS

bp = Blueprint("review_builds", __name__)


def init_app(app, store=None):
    app.extensions["lct_review"] = {"store": store, "job": {"state": "IDLE"}, "lock": threading.Lock()}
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
    return render_template("review_builds.html", s=RS.status(store=_store()), job=ext["job"])


@bp.route("/api/review/build/status")
def job_status():
    return jsonify(current_app.extensions["lct_review"]["job"])


@bp.route("/api/review/build", methods=["POST"])
def build():
    ext = current_app.extensions["lct_review"]
    b = request.get_json(silent=True) or {}
    mcs, chg = (b.get("mcs_candidate") or "").strip(), (b.get("charger_candidate") or "").strip()
    if not b.get("confirm_review_only") or b.get("confirm_mcs") != mcs or b.get("confirm_chargers") != chg:
        return jsonify({"ok": False, "error": "confirm the exact candidate versions and that this is an internal review build (not a publication)"}), 400
    store = _store()
    try:
        sel = RS.validate_selection(mcs, chg, store)
    except RS.SelectionError as e:
        return jsonify({"ok": False, "error": str(e)}), 409
    with ext["lock"]:
        if ext["job"].get("state") == "RUNNING":
            return jsonify({"ok": False, "error": "a review build is already running"}), 429
        ext["job"] = {"state": "RUNNING", "stage": "starting", "selection": sel}

    def run(app):
        with app.app_context():
            try:
                r = RS.build_review(mcs, chg, store, progress=lambda m: ext["job"].update(stage=m))
                ext["job"] = {"state": "BUILT_AND_DATA_QA_PASSED" if not r["data_qa_failed"] else "BUILT_WITH_DATA_QA_FAILURES", **r}
            except Exception as e:   # noqa: BLE001 - shown on the page
                ext["job"] = {"state": "FAILED", "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-1500:]}

    t = threading.Thread(target=run, args=(current_app._get_current_object(),), daemon=True)
    t.start()
    if request.args.get("wait") == "1":
        t.join()
    return jsonify({"ok": True, "job": ext["job"]}), 202

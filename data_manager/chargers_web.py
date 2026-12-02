"""
EV charger sources in the LCT Data Manager (Flask blueprint; never publishes).

  GET  /ev-chargers                 registered sources (LCT Register export, ZapMap snapshot), history, candidates
  POST /api/ev-chargers/upload      multipart: file, kind (lct_register | zapmap), by, reason (needed to replace)
  POST /api/ev-chargers/build       build a sealed review candidate from the registered sources (?wait=1 for scripts)
"""
import os
import tempfile
import threading
import traceback

from flask import Blueprint, current_app, jsonify, render_template, request

from . import chargers as CH

bp = Blueprint("ev_chargers", __name__)


def init_app(app, workspace=None):
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    app.extensions["lct_chargers"] = {"workspace": workspace or os.environ.get("LCT_MCS_WORKSPACE") or os.path.join(repo, "lct_sources"),
                                      "job": {"state": "IDLE"}, "lock": threading.Lock()}
    app.register_blueprint(bp)


def _ext():
    return current_app.extensions["lct_chargers"]


@bp.route("/ev-chargers")
def page():
    ws = _ext()["workspace"]
    return render_template("ev_chargers.html", reg=CH.registry(ws), kinds=CH.KINDS, candidates=CH.candidates(ws), job=_ext()["job"])


@bp.route("/api/ev-chargers/upload", methods=["POST"])
def upload():
    f = request.files.get("file")
    kind, by, reason = request.form.get("kind", ""), request.form.get("by", ""), request.form.get("reason", "")
    if not f or not f.filename.lower().endswith(".csv"):
        return jsonify({"ok": False, "error": "a .csv file is required"}), 400
    tmp = tempfile.mkdtemp(prefix="evc-upload-")
    p = os.path.join(tmp, "upload.csv")
    f.save(p)
    try:
        reg = CH.register_source(_ext()["workspace"], p, kind, f.filename, by, reason)
    except (CH.ChargerError, ValueError, KeyError) as e:
        return jsonify({"ok": False, "error": f"{type(e).__name__}: {e}"}), 409
    finally:
        try:
            os.remove(p)
            os.rmdir(tmp)
        except OSError:
            pass
    return jsonify({"ok": True, "current": reg["current"]})


@bp.route("/api/ev-chargers/build", methods=["POST"])
def build():
    ext = _ext()
    reg = CH.registry(ext["workspace"])
    if set(reg["current"]) != set(CH.KINDS):
        return jsonify({"ok": False, "error": f"register both sources first ({', '.join(CH.KINDS)})"}), 409
    with ext["lock"]:
        if ext["job"].get("state") == "RUNNING":
            return jsonify({"ok": False, "error": "a candidate is already being built"}), 429
        ext["job"] = {"state": "RUNNING"}

    def run(app):
        with app.app_context():
            try:
                from .mcs import geography
                repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                m = CH.build(reg["current"]["lct_register"]["path"], reg["current"]["zapmap"]["path"], geography.load(repo), ext["workspace"],
                             progress=lambda s: ext["job"].update(stage=s))
                ext["job"] = {"state": "COMPLETE", "candidate_id": m["candidate_id"], "qa": m["qa"]}
            except Exception as e:   # noqa: BLE001 - shown on the page
                ext["job"] = {"state": "FAILED", "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-1200:]}

    t = threading.Thread(target=run, args=(current_app._get_current_object(),), daemon=True)
    t.start()
    if request.args.get("wait") == "1":
        t.join()
    return jsonify({"ok": True, "job": ext["job"]}), 202

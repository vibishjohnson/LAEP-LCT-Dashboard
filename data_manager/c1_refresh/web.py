"""
Flask blueprint: Validated VEH0135 -> Generate C1 Candidate -> QA -> Historical Revision Review -> Release Decision.

Generation runs in one bounded background process (memory cap, timeout, one at a time). Every number
shown comes from a sealed candidate package; nothing is published from these pages.
"""

import json
import os
import subprocess
import sys
import threading
import time
import uuid

from flask import Blueprint, abort, current_app, jsonify, render_template, request, send_file

from . import config as C
from . import sources, store
from .engine import verify_package
from data_manager import ev_bodytype as EB
from data_manager.ingestion.config import Settings
from data_manager.ingestion.procmem import MemoryCap
from data_manager.ingestion.registry import Registry

bp = Blueprint("c1_refresh", __name__)
DOWNLOADS = {"qa": "reports/qa_checks.csv", "restatement": "reports/restatement_geography.csv",
             "restatement_lsoa": "reports/restatement_lsoa_changes.csv", "source_revisions": "reports/source_revisions.csv",
             "pools": "reports/national_pools_and_lpn_floor.csv", "lsoa_latest": "c1_lsoa_latest_vintage.csv",
             "summary": "reports/summary.json", "manifest": "manifest.json"}
# background worker module per job command (everything else is the C1 refresh command line)
WORKER_MODULES = {"ev-bodytype": "data_manager.ev_bodytype"}


class C1State:
    def __init__(self, ws, memory_mb=1500, timeout_s=3600):
        self.ws, self.memory_mb, self.timeout_s = ws, memory_mb, timeout_s
        self.lock = threading.Lock()
        self.running = None


def init_app(app, workspace=None, memory_mb=1500, timeout_s=3600):
    app.extensions["lct_c1"] = C1State(workspace or C.Workspace(), memory_mb, timeout_s)
    app.register_blueprint(bp)
    return app.extensions["lct_c1"]


def _st():
    return current_app.extensions["lct_c1"]


def registered_versions(ws):
    if not os.path.exists(os.path.join(ws.registry_root, "registry.db")):
        return []
    reg = Registry(Settings(registry_root=ws.registry_root))
    return [v for v in reg.versions("VEH0135") if v["status"] == "STAGED"]


def _job(ws, jid):
    p = ws.path("jobs", f"{jid}.json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None


@bp.route("/c1-refresh")
def page_list():
    st = _st()
    ws = st.ws.ensure()
    base = None
    try:                                                 # the release in force, resolved from the sealed records
        live_release = sources.current_release(verify_inputs=False)["release_id"]
    except (OSError, ValueError, KeyError) as e:
        live_release = f"none verified ({e})"
    for s in sources.list_sets(ws):
        p = ws.path("baseline", s["source_set_id"], "reproduction.json")
        if s["kind"] == "RELEASE_SOURCE" and os.path.exists(p) and s["live_release"]["release_id"] == live_release:
            base = json.load(open(p, encoding="utf-8"))
    jobs = sorted((json.load(open(ws.path("jobs", n), encoding="utf-8")) for n in os.listdir(ws.path("jobs")) if n.endswith(".json")),
                  key=lambda j: j.get("started", ""), reverse=True)[:10]
    return render_template("c1_refresh.html", versions=registered_versions(ws), candidates=store.list_candidates(ws),
                           baseline=base, live_release=live_release, jobs=jobs, running=st.running,
                           splits=EB.list_splits(ws.root), split_files=EB.OUTPUT_FILES)


@bp.route("/c1-refresh/ev-bodytype/<sid>/download/<name>")
def download_bodytype(sid, name):
    """An output file of a sealed EV body-type split (data only; never read by the dashboard)."""
    p = EB.file_path(_st().ws.root, sid, name)
    if not p:
        abort(404)
    return send_file(p, as_attachment=True, download_name=f"{sid}_{os.path.basename(p)}")


@bp.route("/api/c1-refresh/ev-bodytype", methods=["POST"])
def api_ev_bodytype():
    """Build the EV body-type split (C1 release in force x VEH0142 shares; data only, not shown on the dashboard) in the
    bounded background worker. Writes only to <C1 workspace>/ev_bodytype/<split id>/."""
    st = _st()
    if (request.get_json(silent=True) if request.is_json else None) is None:
        return jsonify({"ok": False, "error": "JSON body required"}), 415
    try:
        cur = sources.current_release(verify_inputs=False)
    except (OSError, ValueError, KeyError) as e:
        return jsonify({"ok": False, "error": f"no verified C1 release in force: {e}"}), 409
    jid, refused = _launch(st, {"kind": "ev-bodytype", "release_id": cur["release_id"]}, None, "ev-bodytype")
    if refused:
        return refused
    return jsonify({"ok": True, "job": jid}), 202


@bp.route("/c1-refresh/<cid>")
def page_candidate(cid):
    st = _st()
    ws = st.ws
    root = ws.path("candidates", cid)
    if not cid.startswith("C1C-") or not os.path.isdir(root):
        abort(404)
    man = json.load(open(os.path.join(root, "manifest.json"), encoding="utf-8"))
    summary = json.load(open(os.path.join(root, "reports", "summary.json"), encoding="utf-8"))
    ok, detail = verify_package(ws, cid)
    sset = sources.load(ws, man["source_set_id"])
    last = man["historical_periods"][-1]
    uk = {r["EV_Type"]: r["published"] for r in summary["restatement_ukpn"] if r["period"] == last}
    live_last = {"UKPN": uk["Total"], "BEV": uk["BEV"], "PHEV": uk["PHEV"],
                 **{r["geography"]: r["published"] for r in summary["restatement_dno"] if r["period"] == last}}
    from . import release_readiness
    ready = release_readiness.readiness(ws, cid)
    return render_template("c1_candidate.html", m=man, s=summary, live_last=live_last, ready=ready, running=st.running,
                           state=store.state(ws, cid), decisions=store.decisions(ws, cid),
                           chain_ok=store.verify_chain(ws, cid), sealed_ok=ok, seal_detail=detail, sset=sset,
                           options=store.OPTIONS, downloads=DOWNLOADS)


@bp.route("/c1-refresh/<cid>/download/<name>")
def download(cid, name):
    st = _st()
    if name not in DOWNLOADS or not cid.startswith("C1C-"):
        abort(404)
    p = st.ws.path("candidates", cid, *DOWNLOADS[name].split("/"))
    if not os.path.exists(p):
        abort(404)
    return send_file(p, as_attachment=True, download_name=f"{cid}_{os.path.basename(p)}")


@bp.route("/api/c1-refresh/generate", methods=["POST"])
def api_generate():
    st = _st()
    body = request.get_json(silent=True) if request.is_json else None
    if body is None:
        return jsonify({"ok": False, "error": "JSON body required"}), 415
    label = body.get("version_label")
    if label not in {v["label"] for v in registered_versions(st.ws)}:
        return jsonify({"ok": False, "error": "unknown or unvalidated source version"}), 400
    with st.lock:
        if st.running:
            return jsonify({"ok": False, "error": f"generation {st.running} is already running"}), 429
        jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        st.running = jid
    with open(st.ws.path("jobs", f"{jid}.json"), "w", encoding="utf-8") as f:
        json.dump({"job": jid, "state": "QUEUED", "version_label": label, "started": sources.now()}, f)
    threading.Thread(target=_run, args=(st, jid, label), daemon=True).start()
    return jsonify({"ok": True, "job": jid}), 202


@bp.route("/api/c1-refresh/<cid>/dry-run", methods=["POST"])
def api_dry_run(cid):
    """Disposable dry run of the approved release (never production; the release tool refuses DRY_RUN on the live root)."""
    st = _st()
    if (request.get_json(silent=True) if request.is_json else None) is None:
        return jsonify({"ok": False, "error": "JSON body required"}), 415
    if not cid.startswith("C1C-") or not os.path.isdir(st.ws.path("candidates", cid)):
        return jsonify({"ok": False, "error": "unknown candidate"}), 404
    if store.state(st.ws, cid)["state"] != "APPROVED_FOR_FUTURE_RELEASE":
        return jsonify({"ok": False, "error": "record an option B decision first"}), 409
    with st.lock:
        if st.running:
            return jsonify({"ok": False, "error": f"job {st.running} is already running"}), 429
        jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        st.running = jid
    with open(st.ws.path("jobs", f"{jid}.json"), "w", encoding="utf-8") as f:
        json.dump({"job": jid, "state": "QUEUED", "kind": "dry-run", "candidate_id": cid, "started": sources.now()}, f)
    threading.Thread(target=_run, args=(st, jid, cid, "dry-run"), daemon=True).start()
    return jsonify({"ok": True, "job": jid}), 202


def _source_registry():
    """The DfT ingestion registry of this application (where /dft-ingest stages versions), or None if not enabled."""
    ing = current_app.extensions.get("lct_ingest")
    return ing.registry if ing else None


def _launch(st, record, label, command, after=None, before_start=None):
    """Claim the single C1 job slot, record the job and start the bounded worker. Returns (job id, None) or (None, response)."""
    with st.lock:
        if st.running:
            return None, (jsonify({"ok": False, "error": f"job {st.running} is already running"}), 429)
        jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        st.running = jid
    try:
        st.ws.ensure()
        with open(st.ws.path("jobs", f"{jid}.json"), "w", encoding="utf-8") as f:
            json.dump({"job": jid, "state": "QUEUED", **record, "started": sources.now()}, f)
        if before_start:
            before_start(jid)
        threading.Thread(target=_run, args=(st, jid, label, command, after), daemon=True).start()
    except Exception:
        st.running = None
        raise
    return jid, None


@bp.route("/api/c1-refresh/register", methods=["POST"])
def api_register():
    """Register a staged VEH0135 version from /dft-sources for C1 refresh.

    Same code path as `python -m data_manager.c1_refresh.cli register <file>` (run in the bounded background worker), on
    the version's stored original bytes. Idempotent on SHA-256: bytes already in the candidate registry are not registered
    again. Audited in both registries (this one: c1_registration_*; the candidate registry: its own staging events)."""
    from . import cli
    st = _st()
    body = request.get_json(silent=True) if request.is_json else None
    if body is None:
        return jsonify({"ok": False, "error": "JSON body required"}), 415
    src = _source_registry()
    if src is None:
        return jsonify({"ok": False, "error": "DfT source ingestion is not enabled in this application"}), 503
    try:
        vid = int(body.get("source_version_id"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "source_version_id (integer) required"}), 400
    v = src.version(vid)
    if not v:
        return jsonify({"ok": False, "error": f"unknown source version {vid}"}), 404
    if v["dataset"] != "VEH0135":
        return jsonify({"ok": False, "error": f"{v['label']} is {v['dataset']}; only VEH0135 is a C1 refresh input"}), 400
    if v["status"] != "STAGED":
        return jsonify({"ok": False, "error": f"{v['label']} is {v['status']}; only a staged (validated) version can be registered"}), 409
    if v["format"] != "csv":
        return jsonify({"ok": False, "error": f"{v['label']} is {v['format'].upper()}; C1 reads the df_VEH0135.csv data file "
                                              f"(upload the CSV)"}), 400
    if not src.verify_version(vid):
        return jsonify({"ok": False, "error": f"{v['label']} failed its integrity check (stored files do not match the manifest)"}), 409
    existing = cli.find_registered(st.ws, v["sha256"])
    if existing:
        if existing["status"] != "STAGED":
            return jsonify({"ok": False, "error": f"these bytes are already in the candidate registry as {existing['label']} "
                                                  f"({existing['status']})", "c1_version": existing["label"]}), 409
        return jsonify({"ok": True, "already_registered": True, "c1_version": existing["label"]}), 200
    original = os.path.join(src.path(v["path"]), "original.csv")

    def requested(jid):
        with src.db() as c:
            src.event(c, "c1_registration_requested", version_id=vid, detail={"c1_job": jid, "c1_workspace": st.ws.root})

    def finished(j):
        with src.db() as c:
            src.event(c, "c1_registered" if j.get("state") == "COMPLETE" else "c1_registration_failed", version_id=vid,
                      detail={"c1_job": j.get("job"), "c1_version_label": j.get("c1_version_label"), "reused": j.get("reused"),
                              "error": j.get("error")})

    jid, refused = _launch(st, {"kind": "register", "source_version_id": vid, "version_label": v["label"], "sha256": v["sha256"]},
                           original, "register", after=finished, before_start=requested)
    if refused:
        return refused
    return jsonify({"ok": True, "job": jid}), 202


@bp.route("/api/c1-refresh/baseline", methods=["POST"])
def api_baseline():
    """Baseline reproduction of the C1 release in force (same code path as `cli baseline`), in the bounded background
    worker. Writes only inside the C1 workspace."""
    st = _st()
    if (request.get_json(silent=True) if request.is_json else None) is None:
        return jsonify({"ok": False, "error": "JSON body required"}), 415
    try:
        cur = sources.current_release(verify_inputs=False)
    except (OSError, ValueError, KeyError) as e:
        return jsonify({"ok": False, "error": f"no verified C1 release in force: {e}"}), 409
    jid, refused = _launch(st, {"kind": "baseline", "release_id": cur["release_id"]}, None, "baseline")
    if refused:
        return refused
    return jsonify({"ok": True, "job": jid}), 202


def _run(st, jid, label, command="generate", after=None):
    env = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1", "LCT_C1_JOB": jid, "LCT_C1_WORKSPACE": st.ws.root}
    cap = MemoryCap(st.memory_mb)
    try:
        module = WORKER_MODULES.get(command, "data_manager.c1_refresh.cli")
        p = subprocess.Popen([sys.executable, "-m", module, command] + ([label] if label is not None else []),
                             cwd=C.PROJECT_ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        cap.assign(p)
        try:
            out, _ = p.communicate(timeout=st.timeout_s)
            err = None if p.returncode == 0 else out.decode("utf-8", "replace")[-800:]
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            err = f"exceeded the {st.timeout_s} s time limit"
        peak = cap.peak_mb()
        j = _job(st.ws, jid) or {}
        if j.get("state") not in ("COMPLETE",) and not (command == "dry-run" and j.get("state") == "FAILED" and j.get("dry_run_pass") is False):
            if peak and peak >= st.memory_mb - 32:
                err = f"exceeded the {st.memory_mb} MB memory limit"
            j.update(state="FAILED", error=j.get("error") or err or "worker stopped", finished=sources.now())
        j["worker_peak_commit_mb"] = peak
        with open(st.ws.path("jobs", f"{jid}.json"), "w", encoding="utf-8") as f:
            json.dump(j, f, indent=1, default=str)
        if after:
            try:
                after(j)
            except Exception as e:  # noqa: BLE001 - the audit hook must not hide the job outcome
                j["audit_error"] = f"{type(e).__name__}: {e}"
                with open(st.ws.path("jobs", f"{jid}.json"), "w", encoding="utf-8") as f:
                    json.dump(j, f, indent=1, default=str)
    finally:
        cap.close()
        st.running = None


@bp.route("/api/c1-refresh/jobs/<jid>")
def api_job(jid):
    j = _job(_st().ws, jid)
    return (jsonify({"ok": True, "job": j}) if j else (jsonify({"ok": False}), 404))


@bp.route("/api/c1-refresh/<cid>/decision", methods=["POST"])
def api_decision(cid):
    st = _st()
    body = request.get_json(silent=True) if request.is_json else None
    if body is None:
        return jsonify({"ok": False, "error": "JSON body required"}), 415
    try:
        rec = store.decide(st.ws, cid, body.get("option"), body.get("decided_by"), body.get("evidence"), body.get("confirmation"),
                           body.get("restatement_approval"))
    except store.DecisionRefused as e:
        return jsonify({"ok": False, "error": str(e)}), 409
    return jsonify({"ok": True, "decision": rec})

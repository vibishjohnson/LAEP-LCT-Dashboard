"""
MCS upload and refresh pages in the existing LCT Data Manager (Flask blueprint; never publishes).

  GET  /mcs-sources                       upload (multiple files), sources, coverage, candidates
  GET  /mcs-sources/<source_id>           profile, checks, flags, audit trail
  POST /api/mcs/upload                    multipart, one or more files (field "files")
  POST /api/mcs/<source_id>/classify      {kind, months, by, reason}
  POST /api/mcs/<source_id>/register      {by, replaces: [...], reason}
  POST /api/mcs/<source_id>/reject        {by, reason}
  POST /api/mcs/candidates                build a DRAFT candidate (background; poll /api/mcs/candidates/status)
  GET  /mcs-candidates/<candidate_id>     candidate review (publication disabled)
"""
import os
import threading
import traceback

from flask import Blueprint, current_app, jsonify, render_template, request
from werkzeug.utils import secure_filename

from . import candidate as CAND
from .store import ALLOWED_EXT, SourceError, Store, scratch_dir

bp = Blueprint("mcs_sources", __name__)
MAX_FILE_BYTES = int(os.environ.get("LCT_MCS_MAX_FILE_MB", "200")) * 1024 * 1024
MAX_FILES = 40


class _State:
    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        self.job = {"state": "IDLE"}


def init_app(app, store=None):
    app.extensions["lct_mcs"] = _State(store or Store())
    app.register_blueprint(bp)


def _st():
    return current_app.extensions["lct_mcs"]


def _body():
    return request.get_json(silent=True) or {}


def _err(code, msg):
    return jsonify({"ok": False, "error": msg}), code


@bp.route("/mcs-sources")
def page_sources():
    st = _st()
    s = st.store.ensure()
    sources = s.sources()
    try:
        _, cov = CAND.history(s, records=False)
        coverage = cov.to_dict("records")
    except Exception as e:  # noqa: BLE001
        coverage = [{"month": "", "status": f"history unavailable: {e}"}]
    return render_template("mcs_sources.html", sources=sources, coverage=coverage, candidates=CAND.candidates(s),
                           owners=s.month_owners(), job=st.job, allowed=", ".join(ALLOWED_EXT), max_mb=MAX_FILE_BYTES // (1024 * 1024))


@bp.route("/mcs-sources/<source_id>")
def page_source(source_id):
    s = _st().store
    try:
        src = s.source(source_id)
    except SourceError as e:
        return render_template("mcs_source.html", src=None, error=str(e), events=[], others=[]), 404
    others = [o for o in s.active() if o["source_id"] != source_id]
    return render_template("mcs_source.html", src=src, error=None, events=s.events(source_id), others=others)


@bp.route("/api/mcs/upload", methods=["POST"])
def api_upload():
    st = _st()
    files = request.files.getlist("files")
    if not files:
        return _err(400, "no files (multipart field 'files')")
    if len(files) > MAX_FILES:
        return _err(413, f"at most {MAX_FILES} files per upload")
    results = []
    tmp = scratch_dir(st.store)
    try:
        for f in files:
            name = f.filename or ""
            safe = secure_filename(name) or "upload"
            ext = os.path.splitext(name)[1].lower()
            if ext not in ALLOWED_EXT:
                results.append({"file": name, "ok": False, "error": f"unsupported type {ext or '?'}; accepted {', '.join(ALLOWED_EXT)}"})
                continue
            p = os.path.join(tmp, safe)
            size = 0
            with open(p, "wb") as out:
                while True:
                    chunk = f.stream.read(1 << 20)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_FILE_BYTES:
                        break
                    out.write(chunk)
            if size > MAX_FILE_BYTES:
                results.append({"file": name, "ok": False, "error": f"larger than {MAX_FILE_BYTES // (1024 * 1024)} MB"})
                continue
            try:
                src, dup = st.store.add_upload(p, name)
                results.append({"file": name, "ok": True, "source_id": src["source_id"], "status": src["status"], "duplicate_of": dup,
                                "classification": src.get("classification") or src.get("proposed_classification"),
                                "rows": (src.get("profile") or {}).get("rows"), "ukpn_rows": ((src.get("profile") or {}).get("ukpn") or {}).get("rows"),
                                "error": src.get("error")})
            except SourceError as e:
                results.append({"file": name, "ok": False, "error": str(e)})
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    return jsonify({"ok": all(r["ok"] for r in results), "results": results})


@bp.route("/api/mcs/<source_id>/classify", methods=["POST"])
def api_classify(source_id):
    b = _body()
    try:
        months = b.get("months") or []
        if isinstance(months, str):
            months = [m.strip() for m in months.split(",") if m.strip()]
        return jsonify({"ok": True, "source": _st().store.classify(source_id, b.get("kind"), months, b.get("reason"), b.get("by"))})
    except SourceError as e:
        return _err(409, str(e))


@bp.route("/api/mcs/<source_id>/register", methods=["POST"])
def api_register(source_id):
    b = _body()
    if not (b.get("by") or "").strip():
        return _err(400, "a reviewer name is required")
    try:
        return jsonify({"ok": True, "source": _st().store.register(source_id, b["by"].strip(), b.get("replaces") or [], b.get("reason"))})
    except SourceError as e:
        return _err(409, str(e))


@bp.route("/api/mcs/<source_id>/reject", methods=["POST"])
def api_reject(source_id):
    b = _body()
    try:
        return jsonify({"ok": True, "source": _st().store.reject(source_id, b.get("reason"), b.get("by") or "data manager")})
    except SourceError as e:
        return _err(409, str(e))


@bp.route("/api/mcs/candidates", methods=["POST"])
def api_build():
    st = _st()
    with st.lock:
        if st.job.get("state") == "RUNNING":
            return _err(429, "a candidate is already being built")
        st.job = {"state": "RUNNING", "stage": "starting"}

    def run(app):
        with app.app_context():
            try:
                man = CAND.build(st.store, progress=lambda m: st.job.update(stage=m))
                st.job = {"state": "COMPLETE", "candidate_id": man["candidate_id"]}
            except Exception as e:  # noqa: BLE001 - shown on the page
                st.job = {"state": "FAILED", "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-1500:]}

    t = threading.Thread(target=run, args=(current_app._get_current_object(),), daemon=True)
    t.start()
    if request.args.get("wait") == "1":                 # tests and scripted use
        t.join()
    return jsonify({"ok": True, "job": st.job}), 202


@bp.route("/api/mcs/candidates/status")
def api_build_status():
    return jsonify(_st().job)


@bp.route("/mcs-candidates/<cid>")
def page_candidate(cid):
    import pandas as pd
    s = _st().store
    try:
        man, d, bad = CAND.load(s, cid)
    except (ValueError, OSError) as e:
        return render_template("mcs_candidate.html", man=None, error=str(e)), 404
    read = lambda n: pd.read_csv(os.path.join(d, n), keep_default_na=False, low_memory=False) if os.path.exists(os.path.join(d, n)) else pd.DataFrame()
    pt = read("policy_totals_dno.csv")
    capacity = []
    if len(pt):
        pt[["installs", "installs_capacity_unknown", "kw_known"]] = pt[["installs", "installs_capacity_unknown", "kw_known"]].apply(pd.to_numeric)
        c = pt.groupby(["technology", "policy"])[["installs", "installs_capacity_unknown", "kw_known"]].sum().reset_index()
        c["capacity_coverage_pct"] = (100 * (1 - c.installs_capacity_unknown / c.installs)).round(2)
        capacity = c.to_dict("records")
    stock = []
    for name, tech in (("hp_modelled_stock.csv", "Heat Pump"), ("solar_modelled_capacity.csv", "Solar PV")):
        s = read(name)
        if len(s):
            s = s[(s.level == "dno") & s.period.isin(["2025-03", man["months"][-1]])]
            stock += s.pivot_table(index=["geography", "period"], columns="policy", values="modelled_stock", aggfunc="first").reset_index().assign(
                technology=tech, measure=s.measure.iloc[0]).to_dict("records")
    openings = {}
    for short in ("hp", "solar"):
        la, dn, vs = read(f"{short}_opening_la.csv"), read(f"{short}_opening_dno.csv"), read(f"{short}_opening_vs_published_la.csv")
        if len(la):
            openings[short] = {"status": la.status.value_counts().to_dict(), "dno": dn.to_dict("records"),
                               "not_complete": la[la.status != "COMPLETE"].head(60).to_dict("records"),
                               "vs_published": vs.head(25).to_dict("records"),
                               "published_is_dno_total": int((vs.published_is_dno_total.astype(str) == "True").sum()) if len(vs) else None,
                               "laep": read(f"{short}_opening_laep.csv").to_dict("records")}
    sens = read("lct_status_sensitivity.csv")
    if len(sens):
        sens["lct_records"] = pd.to_numeric(sens.lct_records)
        sens = sens.groupby(["technology", "status", "match_class"]).lct_records.sum().reset_index().to_dict("records")
    windows = []
    ws = read("window_sensitivity_dno.csv")
    if len(ws):
        ws[["installs", "kw_known"]] = ws[["installs", "kw_known"]].apply(pd.to_numeric)
        fy = ws[ws.period >= "2025-04"].groupby(["technology", "policy", "window_days"])[["installs", "kw_known"]].sum()
        allm = ws.groupby(["technology", "policy", "window_days"]).installs.sum().rename("installs_all_months")
        windows = fy.join(allm).reset_index().sort_values(["technology", "policy", "window_days"]).to_dict("records")
    sib = read("premises_siblings.csv")
    siblings = []
    if len(sib):
        for c in ("lct_records", "sibling_same_day", "sibling_same_day_same_rating"):
            sib[c] = pd.to_numeric(sib[c])
        sib["fy"] = sib.period >= "2025-04"
        siblings = sib.groupby(["technology", "fy"])[["lct_records", "sibling_same_day", "sibling_same_day_same_rating"]].sum().reset_index().to_dict("records")
    req = read("dfes_opening_requests.csv")
    requests = []
    if len(req):
        req["mcs_installs_in_history"] = pd.to_numeric(req.mcs_installs_in_history)
        requests = req.groupby(["technology", "dno", "lad22cd", "lad22nm"]).agg(lsoas=("LSOA21CD", "size"),
                                                                                mcs_installs=("mcs_installs_in_history", "sum")).reset_index().to_dict("records")
    recommended = read("recommended_dno_monthly.csv").to_dict("records")
    g98 = []
    ct = read("solar_connection_totals_dno.csv")
    if len(ct):
        for c in ("installs", "kw_known", "ac_kw_known", "installs_without_ac", "g98_if_notify_accepted"):
            ct[c] = pd.to_numeric(ct[c])
        ct["window"] = ct.period.map(lambda p: "Apr 2025 – latest" if p >= "2025-04" else "before Apr 2025")
        g98 = ct.groupby(["policy", "window", "connection_class"])[["installs", "kw_known", "ac_kw_known", "installs_without_ac", "g98_if_notify_accepted"]].sum().reset_index().to_dict("records")
    solar_series = []
    sst = read("solar_series_totals_dno.csv")
    if len(sst):
        cols = ["installs", "kw", "installs_mcs", "kw_mcs", "installs_lct", "kw_lct", "lct_in_fallback_months", "lct_possible_matches"]
        cols = [c for c in cols if c in sst]
        sst[cols] = sst[cols].apply(pd.to_numeric)
        solar_series = sst[sst.period >= "2025-04"].groupby("solar_series")[cols].sum().reset_index().to_dict("records")
    return render_template("mcs_candidate.html", man=man, error=None, tampered=bad,
                           solar_series=solar_series, solar_dfes=read("solar_series_dfes_comparison.csv").to_dict("records"),
                           windows=windows, gaps=read("match_gap_bands.csv").to_dict("records"), siblings=siblings,
                           requests=requests, requests_total=len(req), recommended=recommended, g98=g98,
                           g98_dfes=read("solar_g98_dfes_comparison.csv").to_dict("records"),
                           comparison=read("published_comparison.csv").to_dict("records"), coverage=read("coverage.csv").to_dict("records"),
                           overlap=read("overlap.csv").to_dict("records"), qa=read("qa.csv").to_dict("records"),
                           dno=read("monthly_dno.csv").to_dict("records"), lct=read("lct_register_monthly.csv").to_dict("records"),
                           opening=read("local_opening.csv").head(20).to_dict("records"),
                           exclusions=read("scope_and_exclusions.csv").to_dict("records"),
                           periods=read("periods.csv").to_dict("records"), window=read("match_window_evidence.csv").to_dict("records"),
                           sensitivity=sens if isinstance(sens, list) else [], capacity=capacity, stock=stock, openings=openings,
                           ecr=read("ecr_solar_utility_monthly.csv").to_dict("records"), policies=man.get("policies") or {})


# ------------------------------------------------------------------ publication preview (read-only; publishing is CLI-only)
def _publish_root(store):
    return os.environ.get("LCT_MCS_PUBLISH_ROOT") or store.repo_root


@bp.route("/api/mcs/candidates/<cid>/publication-plan", methods=["POST"])
def api_publication_plan(cid):
    """Run the read-only publication plan for a candidate (staging in a temporary folder) and keep it for the page."""
    import json
    from . import publish as PUB
    st = _st()
    try:
        p = PUB.plan(_publish_root(st.store), st.store, cid)
    except (ValueError, OSError, PUB.PublishRefused) as e:
        return _err(409, f"{type(e).__name__}: {e}")
    os.makedirs(st.store.path("publication_plans"), exist_ok=True)
    with open(st.store.path("publication_plans", f"{cid}.json"), "w", encoding="utf-8") as f:
        json.dump(p, f, indent=1, default=str)
    return jsonify({"ok": True, "valid": p["valid"], "problems": p["problems"]})


@bp.route("/mcs-candidates/<cid>/publication")
def page_publication(cid):
    import json
    from . import publish as PUB
    s = _st().store
    path = s.path("publication_plans", f"{cid}.json") if cid.startswith("MCSC-") and "/" not in cid and "\\" not in cid else None
    plan = json.load(open(path, encoding="utf-8")) if path and os.path.exists(path) else None
    return render_template("mcs_publication.html", cid=cid, plan=plan, targets=PUB.TARGETS, root=_publish_root(s),
                           approval=PUB.methodology_approval(s))

"""
Data status and review-build helpers for the LCT Data Manager (Phase 24). Read-only except `build_review`, which writes a NEW
offline review folder under review_build/ and never touches live files, releases, pins or candidates.

  detect_cutoffs(read)        latest actual / nowcast period per technology, from the data files themselves
  status(repo, store)         sources, vintages, candidates, currency, refresh flags and review builds for the landing page
  validate_selection(...)     refuses missing, tampered, failed-QA, stale or incompatible candidates before a review build
  build_review(...)           review_build -> data QA -> docs into a new, never-overwritten folder
"""
import datetime as dt
import glob
import io
import json
import os

import pandas as pd

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = "project/output_processed"
INT = f"{OUT}/integration"


class SelectionError(ValueError):
    pass


def _month_add(p, n):
    y, m = int(p[:4]), int(p[5:7]) - 1 + n
    return f"{y + m // 12}-{m % 12 + 1:02d}"


def _months_between(a, b):
    return (int(b[:4]) - int(a[:4])) * 12 + int(b[5:7]) - int(a[5:7])


# ------------------------------------------------------------------ cutoffs
def detect_cutoffs(read):
    """Latest reporting period per technology, from the data (read(rel_path) -> bytes or None). Values are 'YYYY-MM'.
    EV: confirmed C1 actuals (metadata) and the SMMT nowcast end (only when its baseline is the latest actual).
    Heat Pump: last month with installations in hp_actuals_dno (must agree with hp_metadata). Solar PV / EV Charger: last
    month with actual rows in the network comparison file. ZapMap: the snapshot's last listing month, if given."""
    out = {}
    meta = json.loads(read(f"{INT}/metadata.json"))
    out["ev_actual"] = meta.get("latest_actual_period")
    sm = read(f"{INT}/smmt_nowcast_manifest.json")
    sm = json.loads(sm) if sm else {}
    out["ev_nowcast"] = sm.get("latest_nowcast_month") if sm.get("baseline_period") == out["ev_actual"] else None
    hp = pd.read_csv(io.BytesIO(read(f"{INT}/hp_actuals_dno.csv")))
    out["hp_actual"] = hp[hp.actual_install_count.notna()].period.max()
    hpm = json.loads(read(f"{INT}/hp_metadata.json"))
    if hpm.get("latest_actual_period") and hpm["latest_actual_period"] != out["hp_actual"]:
        raise ValueError(f"heat pump actuals end {out['hp_actual']} but hp_metadata says {hpm['latest_actual_period']}")
    cmp_ = pd.read_csv(io.BytesIO(read(f"{OUT}/dashboard_comparison_dno_monthly.csv")), low_memory=False)
    for t, k in (("Solar PV", "solar_actual"), ("EV Charger", "chargers_actual")):
        r = cmp_[(cmp_.tech_type == t) & cmp_.actual_install_count.notna()]
        out[k] = r.period.max() if len(r) else None
    return out


# ------------------------------------------------------------------ status for the landing page
def _flag(age_months, limit):
    return "REFRESH DUE" if age_months is not None and age_months > limit else "OK"


def status(repo=REPO, store=None, today=None):
    from .mcs import candidate as CAND
    from .mcs.store import Store
    from . import chargers as CH
    store = store or Store(root=os.path.join(repo, "lct_sources"))
    today = today or dt.date.today()
    this_month = f"{today.year}-{today.month:02d}"
    read = lambda rel: open(os.path.join(repo, rel), "rb").read() if os.path.exists(os.path.join(repo, rel)) else None
    s = {"generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "rows": [], "candidates": {}, "builds": [], "warnings": []}
    try:
        cut = detect_cutoffs(read)
    except Exception as e:      # noqa: BLE001 - shown on the page
        cut = {}
        s["warnings"].append(f"cutoff detection failed: {e}")
    s["cutoffs"] = cut
    # MCS sources and candidates
    act = store.active()
    months = sorted(m for x in act for m in x["classification"]["months"])
    mcs_last = months[-1] if months else None
    cands = CAND.candidates(store)
    try:
        _, fp_now, _ = CAND.current_inputs(store)
    except Exception as e:      # noqa: BLE001
        fp_now = None
        s["warnings"].append(f"could not fingerprint the current MCS inputs: {e}")
    mc = []
    for m in cands[:8]:
        man, d, bad = CAND.load(store, m["candidate_id"])
        seal_ok = CAND._sha_json({k: v for k, v in man.items() if k not in ("created_at", "seal_sha256")}) == man["seal_sha256"]
        per = pd.read_csv(os.path.join(d, "periods.csv")) if os.path.exists(os.path.join(d, "periods.csv")) else pd.DataFrame(columns=["period", "status"])
        mc.append({"id": man["candidate_id"], "created": man["created_at"], "months": f"{man['months'][0]} to {man['months'][-1]}",
                   "qa": f"{man['qa']['passed']}/{man['qa']['total']}", "qa_ok": man["qa"]["passed"] == man["qa"]["total"],
                   "intact": not bad and seal_ok, "current": fp_now is not None and man.get("input_fingerprint") == fp_now,
                   "provisional": ", ".join(per[per.status == "PROVISIONAL"].period), "lct_vintage": man["lct_register"].get("latest_modified"),
                   "status": man.get("status")})
    s["candidates"]["mcs"] = mc
    # charger candidates
    ws = store.root
    reg = CH.registry(ws)
    cur = {k: (reg["current"][k]["path"] if k in reg["current"] else os.path.join(repo, "lct", "LCT Register.csv" if k == "lct_register" else "zapmap.csv"))
           for k in CH.KINDS}
    from .mcs.store import sha256_file
    cur_sha = {k: sha256_file(p) if os.path.exists(p) else None for k, p in cur.items()}
    cc = []
    for m in CH.candidates(ws)[:8]:
        d = os.path.join(ws, "chargers", "candidates", m["candidate_id"])
        bad = [n for n, h in m["files_sha256"].items() if not os.path.exists(os.path.join(d, n)) or sha256_file(os.path.join(d, n)) != h]
        cc.append({"id": m["candidate_id"], "created": m["created_at"], "months": f"{m['months'][0]} to {m['months'][-1]}",
                   "qa": f"{m['qa']['passed']}/{m['qa']['total']}", "qa_ok": m["qa"]["passed"] == m["qa"]["total"], "intact": not bad,
                   "current": m["lct_register"]["sha256"] == cur_sha["lct_register"] and m["zapmap"]["sha256"] == cur_sha["zapmap"]
                              and m["geography_lookups"] == store.geo.sha,
                   "lct_vintage": m["lct_register"].get("vintage"), "zapmap": m["zapmap"].get("latest_added")})
    s["candidates"]["chargers"] = cc
    s["charger_sources"] = {k: {"path": p, "registered": k in reg["current"]} for k, p in cur.items()}
    # EV release state (read-only)
    meta = json.loads(read(f"{INT}/metadata.json") or b"{}")
    sm = json.loads(read(f"{INT}/smmt_nowcast_manifest.json") or b"{}")
    lct_v = mc[0]["lct_vintage"] if mc else None
    zap = cc[0]["zapmap"][:7] if cc and cc[0]["zapmap"] else None
    age = lambda p: _months_between(p[:7], this_month) if p else None
    s["rows"] = [
        {"technology": "EV vehicles", "source": "C1 actuals (live release)", "vintage": meta.get("generated_at", "")[:10], "latest": cut.get("ev_actual"),
         "state": "COMPLETE (published release)", "refresh": _flag(age(cut.get("ev_actual")), 4), "where": "/c1-refresh, /dft-update"},
        {"technology": "EV vehicles", "source": "SMMT nowcast (live)", "vintage": sm.get("candidate_id", ""), "latest": sm.get("latest_nowcast_month"),
         "state": "PROVISIONAL" if cut.get("ev_nowcast") else "STALE (baseline is not the latest actual)", "refresh": _flag(age(sm.get("latest_nowcast_month")), 2),
         "where": "/smmt, /smmt-nowcast"},
        {"technology": "Heat Pump + Solar PV", "source": "MCS monthly files", "vintage": f"{len(act)} registered sources", "latest": mcs_last,
         "state": f"provisional: {mc[0]['provisional']}" if mc else "no candidate", "refresh": _flag(age(mcs_last), 2), "where": "/mcs-sources"},
        {"technology": "Heat Pump + Solar PV + EV Chargers", "source": "LCT Register export", "vintage": lct_v, "latest": lct_v[:7] if lct_v else None,
         "state": "latest months provisional (reporting lag)", "refresh": _flag(age(lct_v), 2), "where": "lct\\LCT Register.csv; /ev-chargers"},
        {"technology": "EV Chargers", "source": "ZapMap snapshot", "vintage": cc[0]["zapmap"] if cc else None, "latest": zap,
         "state": "snapshot (first-listed months only)", "refresh": _flag(age(zap), 3), "where": "/ev-chargers"},
    ]
    for t, k in (("Heat Pump", "hp_actual"), ("Solar PV", "solar_actual"), ("EV Chargers", "chargers_actual")):
        s["rows"].append({"technology": t, "source": "actuals shown in review charts", "vintage": "", "latest": cut.get(k), "state": "from candidate data", "refresh": "", "where": ""})
    if mc and not mc[0]["current"]:
        s["warnings"].append(f"newest MCS candidate {mc[0]['id']} does not match the current sources / LCT Register: build a new MCS candidate")
    if cc and not cc[0]["current"]:
        s["warnings"].append(f"newest charger candidate {cc[0]['id']} does not match the current LCT Register / ZapMap files: build a new charger candidate")
    if not cut.get("ev_nowcast"):
        s["warnings"].append("the SMMT nowcast is stale or missing (its baseline is not the latest C1 actual)")
    s["builds"] = review_builds(repo)
    return s


def review_builds(repo=REPO):
    out = []
    for p in sorted(glob.glob(os.path.join(repo, "review_build", "*", "build_manifest.json"))):
        d = os.path.dirname(p)
        try:
            m = json.load(open(p, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        q = json.load(open(os.path.join(d, "data_qa_results.json"), encoding="utf-8")) if os.path.exists(os.path.join(d, "data_qa_results.json")) else None
        b = os.path.join(d, "browser_test", "browser_test_results.json")
        bt = json.load(open(b, encoding="utf-8")) if os.path.exists(b) else None
        st = (bt or {}).get("selftest") or {}
        out.append({"folder": os.path.relpath(d, repo), "version": m.get("version"), "built_at": m.get("built_at"),
                    "mcs": (m.get("mcs_candidate") or {}).get("id"), "chargers": (m.get("charger_candidate") or {}).get("id"),
                    "sha256": (m.get("output") or {}).get("sha256", "")[:16], "cutoffs": m.get("cutoffs"),
                    "data_qa": f"{sum(c['passed'] for c in q['checks'])}/{len(q['checks'])}" if q else "not run",
                    "browser": f"{sum(c['passed'] for c in st.get('checks', []))}/{len(st.get('checks', []))}" if st.get("checks") else "not run"})
    return sorted(out, key=lambda r: r["built_at"] or "", reverse=True)


# ------------------------------------------------------------------ review build action
def validate_selection(mcs_id, charger_id, store, repo=REPO, require_current=True):
    """Refuse anything that is not a sealed, intact, QA-passed candidate made from the current sources."""
    from .mcs import candidate as CAND
    from . import chargers as CH
    from .mcs.store import sha256_file
    problems = []
    if not mcs_id or not charger_id:
        raise SelectionError("choose one MCS candidate and one charger candidate")
    try:
        man, d, bad = CAND.load(store, mcs_id)
    except (OSError, ValueError) as e:
        raise SelectionError(f"MCS candidate {mcs_id} not found: {e}")
    if bad or CAND._sha_json({k: v for k, v in man.items() if k not in ("created_at", "seal_sha256")}) != man["seal_sha256"]:
        problems.append(f"MCS candidate {mcs_id} changed since sealing ({bad or 'manifest'})")
    if man["qa"]["passed"] != man["qa"]["total"]:
        problems.append(f"MCS candidate {mcs_id} failed QA ({man['qa']['passed']}/{man['qa']['total']})")
    if require_current:
        _, fp, _ = CAND.current_inputs(store)
        if man.get("input_fingerprint") != fp:
            problems.append(f"MCS candidate {mcs_id} is stale: the registered MCS sources, LCT Register, lookups or DFES files have changed since it was "
                            f"built; build a new MCS candidate")
    cdir = os.path.join(store.root, "chargers", "candidates", charger_id)
    if not charger_id.startswith("EVCC-") or not os.path.exists(os.path.join(cdir, "manifest.json")):
        raise SelectionError(f"charger candidate {charger_id} not found")
    cm = json.load(open(os.path.join(cdir, "manifest.json"), encoding="utf-8"))
    if [n for n, h in cm["files_sha256"].items() if sha256_file(os.path.join(cdir, n)) != h]:
        problems.append(f"charger candidate {charger_id} changed since sealing")
    if cm["qa"]["passed"] != cm["qa"]["total"]:
        problems.append(f"charger candidate {charger_id} failed QA")
    if require_current:
        reg = CH.registry(store.root)
        for k, default in (("lct_register", os.path.join(repo, "lct", "LCT Register.csv")), ("zapmap", os.path.join(repo, "lct", "zapmap.csv"))):
            p = reg["current"][k]["path"] if k in reg["current"] else default
            if not os.path.exists(p) or sha256_file(p) != cm[k]["sha256"]:
                problems.append(f"charger candidate {charger_id} is stale: the current {k} file differs from the one it was built from")
    if problems:
        raise SelectionError("; ".join(problems))
    return {"mcs": {"id": mcs_id, "months": man["months"], "seal": man["seal_sha256"]}, "chargers": {"id": charger_id, "months": cm["months"], "seal": cm["seal_sha256"]}}


def new_build_dir(repo=REPO, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    d = os.path.join(repo, "review_build", "dm_" + now.strftime("%Y%m%dT%H%M%SZ"))
    if os.path.exists(d):
        raise SelectionError(f"{d} already exists (never overwritten)")
    return d


def build_review(mcs_id, charger_id, store, repo=REPO, out_dir=None, progress=print):
    """Validated review build into a new folder, then embedded-data QA and the stakeholder documents. Browser testing is a
    separate local command (it drives a headless browser)."""
    from . import review_build as RB, review_data_qa as QA, review_docs as DOCS
    sel = validate_selection(mcs_id, charger_id, store, repo)
    out_dir = out_dir or new_build_dir(repo)
    if os.path.exists(out_dir):
        raise SelectionError(f"{out_dir} already exists (never overwritten)")
    progress("building the offline review HTML")
    man = RB.build(out_dir, mcs_id, charger_id, workspace=store.root, progress=progress)
    progress("embedded-data QA")
    qa = QA.run(out_dir)
    progress("review documents")
    DOCS.write(out_dir)
    failed = [c["check"] for c in qa["checks"] if not c["passed"]]
    return {"out_dir": out_dir, "html": os.path.join(out_dir, "dashboard_review.html"), "sha256": man["output"]["sha256"], "bytes": man["output"]["bytes"],
            "selection": sel, "data_qa": f"{len(qa['checks']) - len(failed)}/{len(qa['checks'])}", "data_qa_failed": failed,
            "browser_test_command": f'python -m data_manager.review_browser_test "{os.path.relpath(out_dir, repo)}"',
            "browser_tested": False}

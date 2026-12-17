"""
Data status and review-build helpers for the LCT Data Manager (Phase 24). Read-only except `build_review`, which writes a NEW
offline review folder under review_build/ and never touches live files, releases, pins or candidates.

  detect_cutoffs(read)        latest actual / nowcast period per technology, from the data files themselves
  status(repo, store)         sources, vintages, candidates, currency, refresh flags and review builds for the landing page
  validate_selection(...)     refuses missing, tampered, failed-QA, stale or incompatible candidates and EV body-type splits
                              before a review build (review builds exclude buses and HGVs from EV actuals), and resolves the SMMT
                              nowcast source (a valid SMMT nowcast candidate, else the live nowcast files; approved 2026-12-17)
  build_review(...)           review_build -> data QA -> docs into a new, never-overwritten folder

Status page hashing (approved 2026-12-02, package item 5): file SHA-256 values shown on /data-status come from HashCache,
a small JSON cache in the Data Manager workspace (<workspace>/cache/sha256_cache.json, never under lct/, project/ or
templates/). An entry is used only when the file's absolute path, size and mtime_ns all equal the cached ones; any
difference re-hashes. The cache is an indicator-page optimisation only: validate_selection (the review-build gate) always
re-hashes every file. The same cache keys the SMMT nowcast candidate listing (inputs and candidate files; /data-status and the
choice of the default candidate, Sentinel P3 F3 2026-12-17); the chosen candidate is then re-validated without it.

Due indicators (DUE_RULES; indicators only, no policy): MONTHLY sources are DUE when their latest month is before the
previous calendar month; QUARTERLY sources when their latest quarter is before the last completed calendar quarter;
AGE_DAYS sources when their vintage date is more than N days before today.
"""
import datetime as dt
import glob
import io
import json
import os
import sqlite3
import threading
from urllib.request import pathname2url

import pandas as pd

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = "project/output_processed"
INT = f"{OUT}/integration"

HASH_CACHE_SCHEMA = "lct-dm-sha256-cache/1"
HASH_CACHE_REL = ("cache", "sha256_cache.json")      # under the Data Manager workspace (store.root)
_CACHE_LOCK = threading.Lock()

# Due indicators per source: (kind, max age in days for AGE_DAYS). Shown on the page next to each source.
DUE_RULES = {
    "lct_register": ("AGE_DAYS", 92),
    "mcs": ("MONTHLY", None),
    "zapmap": ("AGE_DAYS", 92),
    "dft_veh0135": ("QUARTERLY", None),
    "smmt": ("MONTHLY", None),
    "ecr_large": ("AGE_DAYS", 183),
    "ecr_small": ("AGE_DAYS", 183),
}


class SelectionError(ValueError):
    pass


# ------------------------------------------------------------------ hash cache (status page only)
class HashCache:
    """SHA-256 of files keyed by absolute path; an entry is trusted only when size and mtime_ns both match the file's current
    stat. path=None keeps the cache in memory only (nothing written)."""

    def __init__(self, path=None):
        self.path = path
        self.hits = self.misses = 0
        self._dirty = False
        self._d = {}
        if path and os.path.exists(path):
            try:
                d = json.load(open(path, encoding="utf-8"))
                self._d = d.get("entries", {}) if isinstance(d, dict) and d.get("schema") == HASH_CACHE_SCHEMA else {}
            except (OSError, ValueError):
                self._d = {}

    @staticmethod
    def key(path):
        return os.path.normcase(os.path.abspath(path))

    def sha256(self, path):
        from .mcs.store import sha256_file
        st = os.stat(path)
        k = self.key(path)
        e = self._d.get(k)
        if e and e.get("size") == st.st_size and e.get("mtime_ns") == st.st_mtime_ns and e.get("sha256"):
            self.hits += 1
            return e["sha256"]
        self.misses += 1
        h = sha256_file(path)
        after = os.stat(path)
        if (after.st_size, after.st_mtime_ns) == (st.st_size, st.st_mtime_ns):    # not cached if it changed while hashing
            self._d[k] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": h}
            self._dirty = True
        else:
            self._d.pop(k, None)
        return h

    def sha_or_none(self, path):
        return self.sha256(path) if path and os.path.exists(path) else None

    def save(self):
        """Atomic write (entries for deleted files dropped). Failures leave the page working without a cache."""
        if not (self.path and self._dirty):
            return False
        with _CACHE_LOCK:
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                tmp = f"{self.path}.{os.getpid()}.{threading.get_ident()}.tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump({"schema": HASH_CACHE_SCHEMA, "entries": {k: v for k, v in self._d.items() if os.path.exists(k)}}, f, indent=0)
                os.replace(tmp, self.path)
            except OSError:
                return False
        self._dirty = False
        return True


def default_cache_path(store, repo=REPO):
    """<workspace>/cache/sha256_cache.json, or None (memory only) if the workspace lies in a protected tree."""
    from . import lct_register as LR
    p = os.path.join(store.root, *HASH_CACHE_REL)
    return None if LR.protected_tree(p, repo) else p


def geography_sha(store, cache):
    """store.geo.sha without loading the lookups: Geography.sha is the SHA-256 of each default lookup file."""
    if getattr(store, "_geo", None) is not None:
        return store._geo.sha
    from .mcs import geography
    return {k: cache.sha256(p) for k, p in geography.default_paths(store.repo_root).items()}


def mcs_current_inputs(store, cache):
    """(inputs, fingerprint) from mcs.candidate.current_inputs itself (one definition of the fingerprint), with file hashes
    and the geography fingerprint taken from the cache (characterised by
    tests/test_review_status.py::test_cached_mcs_fingerprint_equals_candidate_fingerprint)."""
    from .mcs import candidate as CAND
    inputs, fp, _ = CAND.current_inputs(store, hasher=cache.sha256, geography_sha=geography_sha(store, cache))
    return inputs, fp


def _candidate_warnings(man):
    """Warnings recorded in a candidate manifest (its "warnings" list plus the LCT Register registration warning, once each)."""
    out = [w for w in (man.get("warnings") or []) if w]
    reg_w = ((man.get("lct_register") or {}).get("registration") or {}).get("warning")
    if reg_w and reg_w not in out:
        out.append(reg_w)
    return out


def _load_mcs(store, cid, cache):
    """mcs.candidate.load with cached file hashes (status page only)."""
    if not cid.startswith("MCSC-") or "/" in cid or "\\" in cid or ".." in cid:
        raise ValueError("invalid candidate id")
    d = store.path("candidates", cid)
    man = json.load(open(os.path.join(d, "manifest.json"), encoding="utf-8"))
    bad = [n for n, h in man["files_sha256"].items() if not os.path.exists(os.path.join(d, n)) or cache.sha256(os.path.join(d, n)) != h]
    return man, d, bad


# ------------------------------------------------------------------ due indicators
def _prev_month(today):
    return f"{today.year - (today.month == 1)}-{(today.month - 2) % 12 + 1:02d}"


def _last_complete_quarter(today):
    q_end = (today.month - 1) // 3 * 3
    return f"{today.year}-{q_end:02d}" if q_end else f"{today.year - 1}-12"


def due(key, latest, today):
    """{state DUE / OK / UNKNOWN, rule, expected} for a source's latest period ('YYYY-MM') or vintage date ('YYYY-MM-DD')."""
    kind, n = DUE_RULES[key]
    if kind == "MONTHLY":
        exp, rule = _prev_month(today), "monthly: due when the latest month is before the previous calendar month"
    elif kind == "QUARTERLY":
        exp, rule = _last_complete_quarter(today), "quarterly: due when the latest quarter is before the last completed calendar quarter"
    else:
        exp, rule = (today - dt.timedelta(days=n)).isoformat(), f"due when the vintage is more than {n} days old"
    if not latest:
        return {"state": "UNKNOWN", "rule": rule, "expected": exp}
    cmp_ = latest[:7] if kind != "AGE_DAYS" else (latest[:10] if len(latest) >= 10 else latest[:7] + "-01")
    return {"state": "DUE" if cmp_ < exp else "OK", "rule": rule, "expected": exp}


# ------------------------------------------------------------------ read-only store readers
def _sqlite_ro(path, query, params=()):
    """Rows of `query` read from a private temporary copy of the database (the .db plus its -wal when non-empty), so the
    store's own folder never gets -shm / -wal side files; the copy is opened immutable and deleted afterwards."""
    import shutil
    import tempfile
    tmp = tempfile.mkdtemp(prefix="lct-dm-ro-")
    try:
        cp = os.path.join(tmp, os.path.basename(path))
        shutil.copyfile(path, cp)
        wal = path + "-wal"
        if os.path.exists(wal) and os.path.getsize(wal) > 0:
            shutil.copyfile(wal, cp + "-wal")
            flag = "mode=ro"          # the copied WAL must be read (it may create a -shm, but only in the temp folder)
        else:
            flag = "immutable=1"
        con = sqlite3.connect(f"file:{pathname2url(os.path.abspath(cp))}?{flag}", uri=True)
        try:
            con.row_factory = sqlite3.Row
            return con.execute(query, params).fetchall()
        finally:
            con.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def staged_veh0135(registry_root):
    """Latest STAGED VEH0135 version in an ingestion-format registry ({label, quarter, period, sha256, staged_at}), None if
    the store has none; {"error": ...} if it cannot be read."""
    p = os.path.join(registry_root, "registry.db") if registry_root else None
    if not p or not os.path.exists(p):
        return None
    try:
        rows = _sqlite_ro(p, "SELECT label, period_label, period_end, sha256, staged_at FROM versions WHERE dataset = 'VEH0135' "
                             "AND status = 'STAGED' ORDER BY period_end DESC, id DESC LIMIT 1")
        r = rows[0] if rows else None
    except (sqlite3.Error, OSError) as e:
        return {"error": f"{type(e).__name__}: {e}"}
    if not r:
        return None
    return {"label": r["label"], "quarter": r["period_label"], "period": r["period_end"][:7], "sha256": r["sha256"], "staged_at": r["staged_at"]}


def ecr_vintage(path):
    """Latest 'Date Connected' in an ECR file (YYYY-MM-DD), parsed as mcs.ecr does."""
    from .mcs import contract as K
    if not os.path.exists(path):
        return None
    s = pd.read_csv(path, usecols=["Date Connected"], dtype=str, keep_default_na=False)["Date Connected"]
    return max((K.parse_date(x)[0] or "" for x in s.drop_duplicates()), default="") or None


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


def status(repo=REPO, store=None, today=None, cache_path=None, smmt_builder=None, c1_registry_root=None, dft_registry_root=None, c1_workspace=None):
    """Landing-page status. cache_path: hash cache file (None = default_cache_path, False = memory only).
    smmt_builder / c1_registry_root / dft_registry_root: the app's own instances (defaults: the standard locations).
    c1_workspace: C1 workspace holding the EV body-type splits (default LCT_C1_WORKSPACE / c1_candidates)."""
    from .mcs import candidate as CAND
    from .mcs.store import Store
    from . import chargers as CH
    store = store or Store(root=os.path.join(repo, "lct_sources"))
    today = today or dt.date.today()
    this_month = f"{today.year}-{today.month:02d}"
    cache = HashCache(None if cache_path is False else (cache_path or default_cache_path(store, repo)))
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
        inputs_now, fp_now = mcs_current_inputs(store, cache)
    except Exception as e:      # noqa: BLE001
        inputs_now, fp_now = {}, None
        s["warnings"].append(f"could not fingerprint the current MCS inputs: {e}")
    mc, mc_inputs = [], {}
    for m in cands[:8]:
        man, d, bad = _load_mcs(store, m["candidate_id"], cache)
        mc_inputs[man["candidate_id"]] = man.get("inputs") or {}
        seal_ok = CAND._sha_json({k: v for k, v in man.items() if k not in ("created_at", "seal_sha256")}) == man["seal_sha256"]
        per = pd.read_csv(os.path.join(d, "periods.csv")) if os.path.exists(os.path.join(d, "periods.csv")) else pd.DataFrame(columns=["period", "status"])
        mc.append({"id": man["candidate_id"], "created": man["created_at"], "months": f"{man['months'][0]} to {man['months'][-1]}",
                   "qa": f"{man['qa']['passed']}/{man['qa']['total']}", "qa_ok": man["qa"]["passed"] == man["qa"]["total"],
                   "intact": not bad and seal_ok, "current": fp_now is not None and man.get("input_fingerprint") == fp_now,
                   "provisional": ", ".join(per[per.status == "PROVISIONAL"].period), "lct_vintage": man["lct_register"].get("latest_modified"),
                   "lct_sha256": mc_inputs[man["candidate_id"]].get("lct_register_sha256") or man["lct_register"].get("sha256"),
                   "status": man.get("status"), "warnings": _candidate_warnings(man)})
    s["candidates"]["mcs"] = mc
    # charger candidates
    ws = store.root
    reg = CH.registry(ws)
    cur = {k: (reg["current"][k]["path"] if k in reg["current"] else os.path.join(repo, "lct", "LCT Register.csv" if k == "lct_register" else "zapmap.csv"))
           for k in CH.KINDS}
    cur_sha = {k: cache.sha_or_none(p) for k, p in cur.items()}
    try:
        geo_sha = geography_sha(store, cache)
    except OSError as e:
        geo_sha = None
        s["warnings"].append(f"could not hash the geography lookups: {e}")
    cc = []
    for m in CH.candidates(ws)[:8]:
        d = os.path.join(ws, "chargers", "candidates", m["candidate_id"])
        bad = [n for n, h in m["files_sha256"].items() if not os.path.exists(os.path.join(d, n)) or cache.sha256(os.path.join(d, n)) != h]
        old_method = charger_method_stale(m)
        cc.append({"id": m["candidate_id"], "created": m["created_at"], "months": f"{m['months'][0]} to {m['months'][-1]}",
                   "qa": f"{m['qa']['passed']}/{m['qa']['total']}", "qa_ok": m["qa"]["passed"] == m["qa"]["total"], "intact": not bad,
                   "current": m["lct_register"]["sha256"] == cur_sha["lct_register"] and m["zapmap"]["sha256"] == cur_sha["zapmap"]
                              and m["geography_lookups"] == geo_sha and not old_method,
                   "stale_reason": old_method,
                   "lct_vintage": m["lct_register"].get("vintage"), "zapmap": m["zapmap"].get("latest_added"),
                   "lct_sha256": m["lct_register"]["sha256"], "zapmap_sha256": m["zapmap"]["sha256"],
                   "zapmap_snapshot": m["zapmap"].get("snapshot_period"), "warnings": _candidate_warnings(m)})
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
         "state": "latest months provisional (reporting lag)", "refresh": _flag(age(lct_v), 2), "where": "/lct-register"},
        {"technology": "EV Chargers", "source": "ZapMap snapshot", "vintage": cc[0]["zapmap"] if cc else None, "latest": zap,
         "state": "snapshot (first-listed months only)", "refresh": _flag(age(zap), 3), "where": "/ev-chargers"},
    ]
    for t, k in (("Heat Pump", "hp_actual"), ("Solar PV", "solar_actual"), ("EV Chargers", "chargers_actual")):
        s["rows"].append({"technology": t, "source": "actuals shown in review charts", "vintage": "", "latest": cut.get(k), "state": "from candidate data", "refresh": "", "where": ""})
    if mc and not mc[0]["current"]:
        s["warnings"].append(f"newest MCS candidate {mc[0]['id']} does not match the current sources or method version: build a new MCS candidate")
    if cc and not cc[0]["current"]:
        s["warnings"].append(f"newest charger candidate {cc[0]['id']} " + (cc[0]["stale_reason"] if cc[0]["stale_reason"] else
                             "does not match the current LCT Register / ZapMap files or lookups") + ": build a new charger candidate")
    if not cut.get("ev_nowcast"):
        s["warnings"].append("the SMMT nowcast is stale or missing (its baseline is not the latest C1 actual)")
    s["sources"] = _source_table(repo, store, today, cache, cut, meta, sm, act, mcs_last, mc, mc_inputs, inputs_now, cc, reg, cur, cur_sha,
                                 smmt_builder, c1_registry_root, dft_registry_root)
    s["warnings"] += [r["warning"] for r in s["sources"] if r.get("warning")]
    s["builds"] = review_builds(repo)
    try:        # EV body-type splits (review builds exclude buses and HGVs from EV actuals)
        s["ev_splits"], split_err = ev_splits(c1_workspace)
        if split_err:
            s["warnings"].append(split_err)
        if not any(x["valid"] for x in s["ev_splits"]):
            s["warnings"].append("no valid EV body-type split of the C1 release in force: build one on /c1-refresh before a review build "
                                 "(review builds exclude buses and HGVs from EV actuals)")
    except Exception as e:      # noqa: BLE001 - shown on the page
        s["ev_splits"] = []
        s["warnings"].append(f"EV body-type splits not listed: {type(e).__name__}: {e}")
    # SMMT nowcast candidates usable by a review build (approved 2026-12-17; else the live nowcast files are embedded)
    s["smmt_candidates"], smmt_err = smmt_candidates(repo, smmt_builder, cache=cache)
    if smmt_err:
        s["warnings"].append(smmt_err)
    if not any(x["valid"] for x in s["smmt_candidates"]):
        s["warnings"].append(f"no valid SMMT nowcast candidate (baseline = the latest C1 actual {cut.get('ev_actual')}): review builds use the "
                             f"live nowcast files (to {sm.get('latest_nowcast_month')}); generate one on /smmt-nowcast")
    saved = cache.save()
    s["hash_cache"] = {"path": cache.path, "hits": cache.hits, "misses": cache.misses, "saved": saved}
    return s


def _period_quarter(p):
    return f"{p[:4]} Q{int(p[5:7]) // 3}" if p and int(p[5:7]) in (3, 6, 9, 12) else p


def _source_table(repo, store, today, cache, cut, meta, sm, act, mcs_last, mc, mc_inputs, inputs_now, cc, reg, cur, cur_sha,
                  smmt_builder=None, c1_registry_root=None, dft_registry_root=None):
    """One row per input: where to update it, the file / registration in use, vintage, latest period, SHA-256, due indicator
    and the listed candidates that no longer match it."""
    from .mcs import candidate as CAND
    rows = []

    def row(key, name, used_by, where, file, registration, vintage, latest, sha256, stale, warning=None, notes=(), due_on=None):
        rows.append({"key": key, "name": name, "used_by": used_by, "where": [{"label": l, "href": h} for l, h in where],
                     "file": file, "registration": registration, "warning": warning, "vintage": vintage, "latest": latest,
                     "sha256": sha256, "due": due(key, due_on if due_on is not None else (vintage if DUE_RULES[key][0] == "AGE_DAYS" else latest), today),
                     "stale_candidates": stale, "notes": [n for n in notes if n]})

    # LCT Register (one registration for both candidates; fallback file otherwise)
    from . import lct_register as LR
    rec = reg["current"].get("lct_register")
    lct_sha = cur_sha["lct_register"]
    # profile of the current adapter version (a profile stored by an older adapter is recomputed in the background)
    try:
        prof = LR.current_profile(rec, store.root, repo) if rec else None
    except Exception as e:      # noqa: BLE001 - shown on the page
        prof = {"state": "FAILED", "profile": None, "note": f"LCT Register profile not refreshed: {type(e).__name__}: {e}"}
    p = (prof or {}).get("profile") or {}
    lct_v = (p.get("vintage") or ((rec.get("summary") or {}).get("vintage") if (prof or {}).get("state") == "CURRENT" else None)
             or None) if rec else None
    note = ("vintage from the registration profile" if (prof or {}).get("state") == "CURRENT" else
            f"vintage from the registration profile {LR.ADAPTER_VERSION}") if lct_v else None
    if not lct_v:
        for c in mc + cc:
            if c.get("lct_sha256") == lct_sha and c.get("lct_vintage"):
                lct_v, note = c["lct_vintage"], f"vintage from candidate {c['id']} (built from this file)"
                break
    row("lct_register", "LCT Register export", "MCS candidate (Heat Pump / Solar PV) and charger candidate",
        [("LCT REGISTER", "/lct-register")], cur["lct_register"],
        f"REGISTERED ({rec.get('original_filename')}, {rec.get('registered_at')})" if rec else "FALLBACK (not registered)",
        lct_v, lct_v[:7] if lct_v else None, lct_sha,
        [c["id"] for c in mc + cc if c.get("lct_sha256") != lct_sha],
        warning=None if rec else LR.fallback_warning(cur["lct_register"]),
        notes=[note or "vintage unknown: no candidate was built from this file (register it to profile it)",
               (prof or {}).get("note"), *(p.get("warnings") or []),
               None if os.path.exists(cur["lct_register"]) else "FILE MISSING"])

    # MCS monthly files
    owners = store.month_owners() if hasattr(store, "month_owners") else {}
    src = store.source(owners[mcs_last]) if mcs_last and owners.get(mcs_last) else None
    row("mcs", "MCS monthly files", "MCS candidate (Heat Pump / Solar PV)", [("MCS SOURCES", "/mcs-sources")],
        f"latest month from {src['original_filename']} ({src['source_id']})" if src else None,
        f"REGISTERED ({len(act)} active sources)" if act else "none registered", f"{len(act)} active sources", mcs_last,
        src["sha256"] if src else None,
        [c["id"] for c in mc if inputs_now and "sources" in mc_inputs.get(c["id"], {}) and mc_inputs[c["id"]]["sources"] != inputs_now["sources"]],
        notes=["SHA is the source owning the latest month"])

    # ZapMap snapshot
    zrec = reg["current"].get("zapmap")
    zs = (zrec or {}).get("summary") or {}
    z_v, z_snap = zs.get("latest_added"), zs.get("snapshot_period")
    znote = "vintage from the registration" if z_v else None
    if not z_v:
        for c in cc:
            if c.get("zapmap_sha256") == cur_sha["zapmap"] and c.get("zapmap"):
                z_v, z_snap, znote = c["zapmap"], c.get("zapmap_snapshot"), f"vintage from candidate {c['id']} (built from this file)"
                break
    try:        # automated monthly SFTP download (data_manager.zapmap_sftp): last run and next expected release
        from . import zapmap_sftp as ZS
        auto = ZS.status_summary(store.root, today)
    except Exception as e:      # noqa: BLE001 - shown on the page
        auto = {"notes": [f"Automated SFTP download status unavailable: {type(e).__name__}"], "warning": None}
    zwarn = None if zrec else (f"No ZapMap snapshot is registered in the Data Manager: using the fallback file {cur['zapmap']}. "
                               f"Register the snapshot on /ev-chargers.")
    if auto.get("warning"):
        zwarn = f"{zwarn} {auto['warning']}" if zwarn else auto["warning"]
    row("zapmap", "ZapMap public charge-point snapshot", "charger candidate (public charging)", [("EV CHARGERS", "/ev-chargers")],
        cur["zapmap"], f"REGISTERED ({zrec.get('original_filename')}, {zrec.get('registered_at')})" if zrec else "FALLBACK (not registered)",
        f"snapshot {z_snap}, latest listing {z_v}" if z_v else None, z_v[:7] if z_v else None, cur_sha["zapmap"],
        [c["id"] for c in cc if c.get("zapmap_sha256") != cur_sha["zapmap"]],
        warning=zwarn,
        notes=[znote or "vintage unknown: no charger candidate was built from this file",
               None if os.path.exists(cur["zapmap"]) else "FILE MISSING", *auto.get("notes", [])], due_on=z_v)

    # DfT VEH0135 (C1 actuals): DfT staging store, C1 candidate registry, live C1 release
    if dft_registry_root is None:
        from .ingestion.config import Settings
        dft_registry_root = Settings().registry_root
    if c1_registry_root is None:
        from .c1_refresh import config as C1C
        c1_registry_root = C1C.Workspace().registry_root
    dft, c1r = staged_veh0135(dft_registry_root), staged_veh0135(c1_registry_root)
    live = cut.get("ev_actual") or meta.get("latest_actual_period")
    seen = {"DfT store (staged)": (dft or {}).get("period"), "C1 registry": (c1r or {}).get("period"), "live C1 release": live}
    known = sorted({v for v in seen.values() if v})
    mismatch = len(known) > 1
    notes = [f"{k}: {_period_quarter(v) if v else 'none'}" for k, v in seen.items()]
    for name, x, root in (("DfT store", dft, dft_registry_root), ("C1 registry", c1r, c1_registry_root)):
        if x and x.get("error"):
            notes.append(f"{name} unreadable: {x['error']}")
        elif x is None:
            notes.append(f"{name}: no staged VEH0135 in {root}")
    smmt_cands = _smmt_candidates(smmt_builder, repo)
    row("dft_veh0135", "DfT VEH0135 (C1 EV actuals)", "C1 release (EV actuals) and the SMMT nowcast baseline; VEH0142 feeds the EV body-type split used by review builds (buses/HGVs excluded); VEH0105 / VEH0125 have no dashboard consumer",
        [("DFT INGEST", "/dft-ingest"), ("SOURCE VERSIONS", "/dft-sources"), ("C1 REFRESH", "/c1-refresh")],
        (c1r or {}).get("label") or (dft or {}).get("label"), "C1 registry / DfT store (staged versions)",
        (c1r or dft or {}).get("staged_at"), _period_quarter(live), (c1r or dft or {}).get("sha256"),
        [m["candidate_id"] for m in smmt_cands[:8] if m.get("baseline_period") != live],
        warning=("DfT VEH0135 quarters differ: " + ", ".join(f"{k} {_period_quarter(v) or 'none'}" for k, v in seen.items())) if mismatch else None,
        notes=notes, due_on=known[-1] if known else None)

    # SMMT monthly registrations -> nowcast
    entries, err = [], None
    try:
        b = smmt_builder or _smmt_builder(repo)
        entries = b.smmt_entries()
    except Exception as e:      # noqa: BLE001 - shown on the page
        err = f"SMMT entries unreadable: {type(e).__name__}: {e}"
    entered = f"{entries[-1]['year']}-{int(entries[-1]['month']):02d}" if entries else None
    cur_entries = [{k: e[k] for k in ("id", "year", "month", "bev_cars", "bev_vans", "phev_cars", "phev_vans")} for e in entries]
    newest = smmt_cands[0] if smmt_cands else {}
    smmt_notes = [err, f"latest entered month: {entered or 'none'}",
                  f"newest nowcast candidate: {newest.get('candidate_id', 'none')} (to {newest.get('latest_nowcast_month')})",
                  f"live nowcast: {sm.get('candidate_id', 'none')} (to {sm.get('latest_nowcast_month')})"]
    warn = []
    if entered and (newest.get("latest_nowcast_month") or "") < entered:
        warn.append(f"SMMT months up to {entered} are entered but the newest nowcast candidate ends {newest.get('latest_nowcast_month')}")
    if newest and newest.get("candidate_id") != sm.get("candidate_id"):
        warn.append(f"the newest nowcast candidate {newest.get('candidate_id')} is not the live nowcast")
    row("smmt", "SMMT monthly EV registrations", "SMMT provisional EV nowcast", [("SMMT INPUT", "/smmt"), ("SMMT NOWCAST", "/smmt-nowcast")],
        "Data Manager database (SMMT entries)", f"{len(entries)} current monthly entries", sm.get("candidate_id"), entered,
        sm.get("candidate_seal_sha256"),
        [m["candidate_id"] for m in smmt_cands[:8] if (m.get("inputs") or {}).get("smmt_entries") is not None
         and m["inputs"]["smmt_entries"] != cur_entries],
        warning="; ".join(warn) or None, notes=smmt_notes + ["SHA is the live nowcast's candidate seal"])

    # ECR large / small (shown for status only: ECR and Battery methodology is deferred)
    ecr_l = CAND.resolve_paths(store)["ecr_path"]
    ecr_s = os.path.join(repo, "lct", "ecr_small.csv")
    for key, name, p, used in (("ecr_large", "ECR large (>= 1 MW)", ecr_l, "used by MCS candidate (large only): utility-scale solar series"),
                               ("ecr_small", "ECR small (< 1 MW)", ecr_s, "not used (small)")):
        try:
            v, verr = ecr_vintage(p), None
        except Exception as e:      # noqa: BLE001
            v, verr = None, f"vintage unreadable: {type(e).__name__}: {e}"
        sha = cache.sha_or_none(p)
        stale = [c["id"] for c in mc if key == "ecr_large" and "ecr_large_sha256" in mc_inputs.get(c["id"], {})
                 and mc_inputs[c["id"]]["ecr_large_sha256"] != sha]
        row(key, name, used + " - methodology deferred", [], p, "FILE (no upload page)", v, v[:7] if v else None, sha, stale,
            notes=[verr, "vintage = latest 'Date Connected'", None if os.path.exists(p) else "FILE MISSING",
                   f"replace lct\\{os.path.basename(p)} to update (ECR / Battery methodology deferred)"])
    return rows


def _smmt_builder(repo):
    from .smmt_candidate_builder import SMmtCandidateBuilder
    return SMmtCandidateBuilder(repo)


def _smmt_candidates(builder, repo):
    try:
        b = builder or _smmt_builder(repo)
        return [m for m in b.list_candidates() if m.get("status") != "FAILED"]
    except Exception:      # noqa: BLE001 - a missing or unreadable candidate folder shows as "none"
        return []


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
                    "ev_split": (m.get("ev_bodytype") or {}).get("split_id"),
                    "smmt": ((m.get("smmt_nowcast") or {}).get("candidate_id") if (m.get("smmt_nowcast") or {}).get("source") == "candidate"
                             else ("live files" if m.get("smmt_nowcast") else None)),
                    "sha256": (m.get("output") or {}).get("sha256", "")[:16], "cutoffs": m.get("cutoffs"),
                    "file": (m.get("output") or {}).get("file") or "dashboard_review.html",
                    "updated": (m.get("page") or {}).get("updated"),
                    "data_qa": f"{sum(c['passed'] for c in q['checks'])}/{len(q['checks'])}" if q else "not run",
                    "browser": f"{sum(c['passed'] for c in st.get('checks', []))}/{len(st.get('checks', []))}" if st.get("checks") else "not run"})
    return sorted(out, key=lambda r: r["built_at"] or "", reverse=True)


# ------------------------------------------------------------------ review build action
def _charger_source_paths(store, repo=REPO):
    """Current LCT Register / ZapMap files of the charger candidate: the registered ones, else the lct/ fallbacks."""
    from . import chargers as CH
    reg = CH.registry(store.root)
    return {k: reg["current"][k]["path"] if k in reg["current"] else default
            for k, default in (("lct_register", os.path.join(repo, "lct", "LCT Register.csv")), ("zapmap", os.path.join(repo, "lct", "zapmap.csv")))}


def charger_method_stale(manifest):
    """None when the charger candidate was built with the current charger method (chargers.METHOD_VERSION), else the reason
    ("built with an older method version ..."). Candidates sealed before the manifest recorded a method were built with
    evcc-method/1. Approved by user 2026-12-08: such candidates are stale and refused by the review-build gate."""
    from . import chargers as CH
    got = manifest.get("method") or "evcc-method/1"
    if got == CH.METHOD_VERSION:
        return None
    return f"is stale: built with an older method version ({got}; current {CH.METHOD_VERSION})"


def newest_current(store, repo=REPO):
    """(mcs_id, charger_id): the newest QA-passed candidate of each kind built from the current inputs (the currency rules of
    validate_selection, which still has to accept the pair); None where no such candidate exists. Re-hashes the files."""
    from .mcs import candidate as CAND
    from . import chargers as CH
    from .mcs.store import sha256_file
    _, fp, _ = CAND.current_inputs(store)
    mcs = next((m["candidate_id"] for m in CAND.candidates(store)
                if m.get("input_fingerprint") == fp and m["qa"]["passed"] == m["qa"]["total"]), None)
    cur = {k: sha256_file(p) if os.path.exists(p) else None for k, p in _charger_source_paths(store, repo).items()}
    chg = next((m["candidate_id"] for m in CH.candidates(store.root) if m["qa"]["passed"] == m["qa"]["total"]
                and not charger_method_stale(m) and all(cur[k] is not None and m[k]["sha256"] == cur[k] for k in cur)), None)
    return mcs, chg


def _current_c1_sha():
    """SHA-256 of the C1 LSOA output of the C1 release in force (re-hashed), or SelectionError."""
    from . import review_ev_exclusion as EX
    try:
        return EX.current_c1_lsoa()["sha256"]
    except Exception as e:      # noqa: BLE001 - any failure to resolve the release refuses the split
        raise SelectionError(f"cannot check the EV body-type split against the C1 release in force: {type(e).__name__}: {e}")


def _current_veh0142():
    """The VEH0142 the split builder would use now (ev_bodytype.resolve_veh0142, re-hashed), or SelectionError."""
    from . import review_ev_exclusion as EX
    try:
        return EX.current_veh0142()
    except Exception as e:      # noqa: BLE001 - any failure to resolve VEH0142 refuses the split
        raise SelectionError(f"cannot check the EV body-type split against the current VEH0142: {type(e).__name__}: {e}")


def newest_valid_split(c1_workspace=None):
    """Newest sealed, intact, QA-passed EV body-type split built from the C1 release in force and the current VEH0142 (None
    if there is none)."""
    from . import review_ev_exclusion as EX
    return EX.newest_valid(c1_workspace, _current_c1_sha(), _current_veh0142())


def ev_splits(c1_workspace=None):
    """EV body-type splits for /data-status (newest first) with intact / QA / current flags. The C1 release and the current
    VEH0142 are resolved only when splits exist."""
    from . import ev_bodytype as EB
    from . import review_ev_exclusion as EX
    c1_workspace = c1_workspace or EX.default_c1_workspace()
    listed = EB.list_splits(c1_workspace)
    if not listed:
        return [], None
    errs = []
    try:
        cur = EX.current_c1_lsoa()
    except Exception as e:      # noqa: BLE001 - shown on the page
        cur = None
        errs.append(f"C1 release in force not resolved: {type(e).__name__}: {e}")
    try:
        veh = EX.current_veh0142()
    except Exception as e:      # noqa: BLE001 - shown on the page
        veh = None
        errs.append(f"current VEH0142 not resolved (splits cannot be shown as current): {type(e).__name__}: {e}")
    out = []
    for s in listed[:8]:
        m = s["manifest"]
        sid = m.get("split_id")
        try:
            EX.validate_split(sid, c1_workspace, cur["sha256"] if cur else None, veh)
            valid, why = True, None
        except EX.ExclusionError as e:
            valid, why = False, str(e)
        ukpn = (m.get("counts") or {}).get("ukpn_total_by_period") or {}
        ok = valid and cur is not None and veh is not None
        out.append({"id": sid, "created": m.get("created_at"), "periods": f"{(m.get('periods') or ['?'])[0]} to {(m.get('periods') or ['?'])[-1]}",
                    "qa": EX.qa_summary(EX.split_dir(c1_workspace, sid), m) if sid else "?", "qa_ok": bool((m.get("qa") or {}).get("all_passed")),
                    "intact": valid or (why is not None and "stale" in why), "current": ok, "valid": ok,
                    "release": (m.get("c1_release") or {}).get("release_id") if isinstance(m.get("c1_release"), dict) else None,
                    "seal": (m.get("seal_sha256") or "")[:16], "problem": why, "latest_total": ukpn.get(max(ukpn)) if ukpn else None})
    return out, ("; ".join(errs) or None)


# ------------------------------------------------------------------ SMMT nowcast candidate for review builds (approved by user 2026-12-17)
# A review build embeds a sealed, VALIDATED SMMT nowcast candidate (data_manager.smmt_candidate_builder) instead of the live
# integration smmt_nowcast_* files, the same way it takes a sealed EV body-type split. Default: the newest candidate that is VALIDATED
# (sealed, files intact, QA passed, not rejected, built from the current inputs) and whose baseline is the latest actual period of the
# C1 release in force (live integration/metadata.json). If there is none, the build embeds the live nowcast files unchanged (recorded
# in build_manifest.json as source "live"). One source only: the three levels and the manifest always come from the same place.
SMMT_LIVE_FALLBACK = "live nowcast files (no valid SMMT nowcast candidate)"
# Explicit choice of the live nowcast files (Sentinel P3 F1, 2026-12-17): the /data-status dropdown and --smmt-candidate send this value;
# it is honoured as given (never re-resolved to a candidate). Empty / None = the default (newest valid candidate, else the live files).
SMMT_LIVE = "LIVE"
SMMT_LIVE_EXPLICIT = "live nowcast files (selected explicitly: LIVE)"


def _is_live(value):
    return (value or "").strip().upper() == SMMT_LIVE


def _latest_actual(root):
    p = os.path.join(root, *INT.split("/"), "metadata.json")
    return json.load(open(p, encoding="utf-8")).get("latest_actual_period")


def smmt_candidate_problem(man, state, latest_actual):
    """None when the SMMT nowcast candidate can be used by a review build, else the reason (failed / tampered / rejected / baseline
    mismatch / stale / failed QA). state: SMmtCandidateBuilder.status()."""
    cid = man.get("candidate_id")
    st = state.get("state")
    if st in ("FAILED", "TAMPERED", "REJECTED"):
        what = {"FAILED": "failed", "TAMPERED": "tampered (changed since sealing)", "REJECTED": "rejected"}[st]
        return f"SMMT nowcast candidate {cid} is {what}: {state.get('detail')}; generate a new candidate on /smmt-nowcast"
    if man.get("baseline_period") != latest_actual:
        return (f"SMMT nowcast candidate {cid} has baseline {man.get('baseline_period')}, not the latest actual {latest_actual} of the C1 "
                f"release in force (baseline mismatch); generate a new candidate on /smmt-nowcast")
    if st != "VALIDATED":
        return f"SMMT nowcast candidate {cid} is stale: {state.get('detail')}"
    if not man.get("qa_total") or man.get("qa_passed") != man.get("qa_total"):
        return f"SMMT nowcast candidate {cid} failed QA ({man.get('qa_passed')}/{man.get('qa_total')})"
    return None


def smmt_candidates(repo=REPO, builder=None, limit=8, cache=None):
    """(rows, error): SMMT nowcast candidates (newest first) with state and usability for a review build. The current input
    fingerprint and the latest actual are computed once. error is a message when the candidates could not be checked.
    cache: HashCache for the input and candidate file hashes (path + size + mtime keyed; Sentinel P3 F3) - listing / default choice
    only; validate_smmt_candidate (the build gate) and the build itself always re-hash."""
    h = {"hasher": cache.sha256} if cache is not None else {}
    try:
        b = builder or _smmt_builder(repo)
        fp = b.inputs(**h)["fingerprint"]
        latest = _latest_actual(b.root)
        listed = b.list_candidates()
    except Exception as e:      # noqa: BLE001 - shown on the page; the build falls back to the live nowcast files
        return [], f"SMMT nowcast candidates not checked: {type(e).__name__}: {e}"
    out = []
    for m in listed[:limit] if limit else listed:
        cid = m.get("candidate_id")
        try:
            st = b.status(cid, fp, **h)
            prob = smmt_candidate_problem(m, st, latest)
        except Exception as e:      # noqa: BLE001
            st, prob = {"state": "UNREADABLE"}, f"SMMT nowcast candidate {cid} unreadable: {type(e).__name__}: {e}"
        months = m.get("nowcast_months") or []
        out.append({"id": cid, "created": m.get("created_utc"), "baseline": m.get("baseline_period"),
                    "months": f"{months[0]} to {months[-1]}" if months else "—", "latest": m.get("latest_nowcast_month"),
                    "qa": f"{m.get('qa_passed')}/{m.get('qa_total')}" if m.get("qa_total") else "—",
                    "qa_ok": bool(m.get("qa_total")) and m.get("qa_passed") == m.get("qa_total"),
                    "seal": (m.get("seal_sha256") or "")[:16], "state": st.get("state"), "valid": prob is None, "problem": prob})
    return out, None


def newest_valid_smmt(repo=REPO, builder=None, cache=None):
    """Newest SMMT nowcast candidate a review build can use (None if there is none: the live nowcast files are used).
    cache: see smmt_candidates (the chosen candidate is then re-validated without it)."""
    rows, _ = smmt_candidates(repo, builder, limit=None, cache=cache)
    return next((r["id"] for r in rows if r["valid"]), None)


def validate_smmt_candidate(cid, repo=REPO, builder=None):
    """Refuse an SMMT nowcast candidate that is missing, failed, tampered, rejected, stale, QA-failed or whose baseline is not the
    latest actual of the C1 release in force. Returns its manifest."""
    import re
    b = builder or _smmt_builder(repo)
    if not cid or not re.match(r"^SMMT-[A-Za-z0-9-]+$", cid) or not os.path.isfile(os.path.join(b.candidates_dir, cid, "manifest.json")):
        raise SelectionError(f"SMMT nowcast candidate {cid} not found in {b.candidates_dir}")
    try:
        man = b.load(cid)
        prob = smmt_candidate_problem(man, b.status(cid), _latest_actual(b.root))
    except SelectionError:
        raise
    except Exception as e:      # noqa: BLE001 - anything unreadable is refused
        raise SelectionError(f"SMMT nowcast candidate {cid} cannot be checked: {type(e).__name__}: {e}")
    if prob:
        raise SelectionError(prob)
    return man


def smmt_selection(smmt_candidate=None, repo=REPO, builder=None, cache=None):
    """The SMMT nowcast source of a review build: the given candidate (validated; SelectionError if unusable), the live nowcast
    files when SMMT_LIVE ("LIVE") is given (explicit, never re-resolved), or, when nothing is given, the newest valid candidate,
    else the live nowcast files. cache: HashCache used only to choose the default; the chosen candidate is re-validated uncached."""
    if _is_live(smmt_candidate):
        return {"source": "live", "id": None, "default": False, "note": SMMT_LIVE_EXPLICIT}
    cid = (smmt_candidate or "").strip() or None
    default = cid is None
    if default:
        cid = newest_valid_smmt(repo, builder, cache)
        if cid is None:
            return {"source": "live", "id": None, "default": True, "note": SMMT_LIVE_FALLBACK}
    m = validate_smmt_candidate(cid, repo, builder)
    return {"source": "candidate", "id": cid, "default": default, "seal": m["seal_sha256"], "baseline": m["baseline_period"],
            "months": m["nowcast_months"], "latest": m["latest_nowcast_month"], "qa": f"{m['qa_passed']}/{m['qa_total']}"}


def smmt_build_arg(sel_smmt):
    """What review_build.build receives for a resolved smmt_selection: the candidate id, SMMT_LIVE for an explicit live choice
    (kept explicit, Sentinel P3 F1), or None for the live fallback (no valid candidate)."""
    sel_smmt = sel_smmt or {}
    if sel_smmt.get("source") == "candidate":
        return sel_smmt["id"]
    return None if sel_smmt.get("default", True) else SMMT_LIVE


def _selection_cache(store, repo):
    """HashCache for choosing the default SMMT candidate (memory only if the workspace path cannot be determined)."""
    try:
        return HashCache(default_cache_path(store, repo))
    except Exception:      # noqa: BLE001 - a cache is an optimisation only
        return HashCache(None)


def validate_selection(mcs_id, charger_id, store, repo=REPO, require_current=True, ev_split=None, c1_workspace=None,
                       smmt_candidate=None, smmt_builder=None):
    """Refuse anything that is not a sealed, intact, QA-passed candidate made from the current sources, and any EV body-type
    split (review builds exclude buses and HGVs, approved 2026-12-03) that is missing, not sealed / intact, QA-failed or not
    built from the C1 LSOA output of the C1 release in force (always checked, also when require_current is False).
    smmt_candidate: SMMT nowcast candidate (SMMT-...) to embed instead of the live nowcast files (always checked, see
    smmt_selection); omitted = the newest valid candidate, else the live nowcast files; SMMT_LIVE ("LIVE") = the live nowcast
    files, explicitly. Result key "smmt"."""
    from .mcs import candidate as CAND
    from . import chargers as CH
    from . import review_ev_exclusion as EX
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
            problems.append(f"MCS candidate {mcs_id} is stale: it does not match the current sources or method version (registered MCS "
                            f"sources, LCT Register, lookups, DFES / ECR / published files or the methodology definition); build a new MCS candidate")
    cdir = os.path.join(store.root, "chargers", "candidates", charger_id)
    if not charger_id.startswith("EVCC-") or not os.path.exists(os.path.join(cdir, "manifest.json")):
        raise SelectionError(f"charger candidate {charger_id} not found")
    cm = json.load(open(os.path.join(cdir, "manifest.json"), encoding="utf-8"))
    if [n for n, h in cm["files_sha256"].items() if sha256_file(os.path.join(cdir, n)) != h]:
        problems.append(f"charger candidate {charger_id} changed since sealing")
    if cm["qa"]["passed"] != cm["qa"]["total"]:
        problems.append(f"charger candidate {charger_id} failed QA")
    if require_current:
        old_method = charger_method_stale(cm)
        if old_method:
            problems.append(f"charger candidate {charger_id} {old_method}; build a new charger candidate")
        for k, p in _charger_source_paths(store, repo).items():
            if not os.path.exists(p) or sha256_file(p) != cm[k]["sha256"]:
                problems.append(f"charger candidate {charger_id} is stale: the current {k} file differs from the one it was built from")
    split = None
    try:
        split = EX.validate_split(ev_split, c1_workspace)               # missing / unsealed / tampered / failed QA
        EX.check_current(split, _current_c1_sha(), _current_veh0142())  # stale: not the C1 release in force / not the current VEH0142
    except (EX.ExclusionError, SelectionError) as e:
        split = None
        problems.append(str(e))
    smmt = None
    try:
        default_smmt = not (smmt_candidate or "").strip()
        cache = _selection_cache(store, repo) if default_smmt else None      # choosing the default only (F3); the chosen one is re-hashed
        smmt = smmt_selection(smmt_candidate, repo, smmt_builder, cache)
        if cache is not None:
            cache.save()
    except SelectionError as e:
        problems.append(str(e))
    if problems:
        raise SelectionError("; ".join(problems))
    return {"mcs": {"id": mcs_id, "months": man["months"], "seal": man["seal_sha256"]}, "chargers": {"id": charger_id, "months": cm["months"], "seal": cm["seal_sha256"]},
            "ev_bodytype": {"id": split["split_id"], "seal": split["seal_sha256"], "periods": split.get("periods"),
                            "c1_lsoa_sha256": split["inputs"]["c1_lsoa"]["sha256"]},
            "smmt": smmt}


def new_build_dir(repo=REPO, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    d = os.path.join(repo, "review_build", "dm_" + now.strftime("%Y%m%dT%H%M%SZ"))
    if os.path.exists(d):
        raise SelectionError(f"{d} already exists (never overwritten)")
    return d


def build_review(mcs_id, charger_id, store, repo=REPO, out_dir=None, progress=print, ev_split=None, c1_workspace=None,
                 smmt_candidate=None, smmt_builder=None):
    """Validated review build into a new folder, then embedded-data QA and the stakeholder documents. Browser testing is a
    separate local command (it drives a headless browser). ev_split: the EV body-type split (EVBT-...) whose buses and HGVs
    are excluded from the EV actuals of the review build. smmt_candidate: the SMMT nowcast candidate to embed (omitted = the
    newest valid one, else the live nowcast files; SMMT_LIVE = the live nowcast files, explicitly; see smmt_selection)."""
    from . import review_build as RB, review_data_qa as QA, review_docs as DOCS
    sel = validate_selection(mcs_id, charger_id, store, repo, ev_split=ev_split, c1_workspace=c1_workspace,
                             smmt_candidate=smmt_candidate, smmt_builder=smmt_builder)
    out_dir = out_dir or new_build_dir(repo)
    if os.path.exists(out_dir):
        raise SelectionError(f"{out_dir} already exists (never overwritten)")
    progress("building the offline review HTML")
    man = RB.build(out_dir, mcs_id, charger_id, workspace=store.root, progress=progress, ev_split=ev_split, c1_workspace=c1_workspace,
                   smmt_candidate=smmt_build_arg(sel["smmt"]), smmt_builder=smmt_builder)
    progress("embedded-data QA")
    qa = QA.run(out_dir)
    progress("review documents")
    DOCS.write(out_dir)
    failed = [c["check"] for c in qa["checks"] if not c["passed"]]
    return {"out_dir": out_dir, "html": RB.output_html(out_dir), "file": (man.get("output") or {}).get("file"), "sha256": man["output"]["sha256"], "bytes": man["output"]["bytes"],
            "selection": sel, "data_qa": f"{len(qa['checks']) - len(failed)}/{len(qa['checks'])}", "data_qa_failed": failed,
            "browser_test_command": f'python -m data_manager.review_browser_test "{os.path.relpath(out_dir, repo)}"',
            "browser_tested": False}

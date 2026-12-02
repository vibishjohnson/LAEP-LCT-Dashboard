"""
Immutable MCS source store (workspace: LCT_MCS_WORKSPACE, default <repo>/lct_sources; git-ignored by its own .gitignore).

  originals/<sha256>.<ext>          the uploaded bytes, read-only, never changed or deleted
  sources/<source_id>/source.json   status, classification, registration, profile (records.csv beside it)
  events.jsonl                      append-only audit trail

Statuses: ANALYSED (classification proposed) -> REGISTERED, or NEEDS_CLASSIFICATION (reviewer decides) / INVALID /
REJECTED. A registered source can later become SUPERSEDED by an explicit replacement (it is kept, with the restatement
quantified). A month is owned by at most one active registered source: overlapping registrations are refused unless
the new source is explicitly registered as a replacement of the overlapping ones. Identical bytes are never stored twice.
"""
import datetime as dt
import hashlib
import json
import os
import shutil
import stat
import tempfile
import threading
import time

from . import contract as K
from . import profile as P

KINDS = ("MONTHLY_EXTRACT", "MULTI_MONTH_EXTRACT", "CUMULATIVE_SNAPSHOT")
ALLOWED_EXT = (".csv", ".xlsx", ".xlsm", ".ods")
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_LOCK = threading.RLock()


class SourceError(ValueError):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def replace_with_retry(src, dst, attempts=12):
    """os.replace (atomic for files and directories). On Windows a scanner or indexer can briefly hold a
    just-written file and the rename fails with access denied; retry with a short back-off before giving up."""
    for i in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(0.1 * (i + 1))


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Store:
    def __init__(self, root=None, geo=None, repo_root=PROJECT_ROOT):
        self.root = os.path.abspath(root or os.environ.get("LCT_MCS_WORKSPACE") or os.path.join(repo_root, "lct_sources"))
        self.repo_root = repo_root
        self._geo = geo

    @property
    def geo(self):
        if self._geo is None:
            from . import geography
            self._geo = geography.load(self.repo_root)
        return self._geo

    def path(self, *parts):
        p = os.path.abspath(os.path.join(self.root, *parts))
        if os.path.commonpath([p, self.root]) != self.root:
            raise SourceError(f"path escapes the MCS workspace: {parts}")
        return p

    def ensure(self):
        for d in ("originals", "sources", "candidates", "tmp"):
            os.makedirs(self.path(d), exist_ok=True)
        gi = self.path(".gitignore")
        if not os.path.exists(gi):
            with open(gi, "w", encoding="utf-8") as f:
                f.write("# MCS source store: uploaded originals and candidates; never committed.\n*\n")
        return self

    # ------------------------------------------------------------------ audit trail
    def event(self, action, source_id=None, **detail):
        rec = {"at": now(), "action": action, "source_id": source_id, **detail}
        with open(self.path("events.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")
        return rec

    def events(self, source_id=None):
        p = self.path("events.jsonl")
        if not os.path.exists(p):
            return []
        out = [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]
        return [e for e in out if source_id is None or e.get("source_id") == source_id]

    # ------------------------------------------------------------------ index
    def source(self, source_id):
        p = self.path("sources", source_id, "source.json")
        if not os.path.exists(p):
            raise SourceError(f"unknown source {source_id}")
        return json.load(open(p, encoding="utf-8"))

    def _save(self, s):
        d = self.path("sources", s["source_id"])
        os.makedirs(d, exist_ok=True)
        tmp = os.path.join(d, "source.json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=1, default=str)
        replace_with_retry(tmp, os.path.join(d, "source.json"))

    def sources(self):
        d = self.path("sources")
        out = []
        for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            p = os.path.join(d, n, "source.json")
            if os.path.exists(p):
                out.append(json.load(open(p, encoding="utf-8")))
        return sorted(out, key=lambda s: s["uploaded_at"])

    def records_path(self, source_id):
        return self.path("sources", source_id, "records.csv")

    def original_path(self, s):
        return self.path("originals", s["sha256"] + s["extension"])

    # ------------------------------------------------------------------ upload + analysis
    def add_upload(self, src_path, original_name, by="data manager"):
        """Store the bytes immutably and analyse them. Returns (source, duplicate_of or None)."""
        self.ensure()
        ext = os.path.splitext(original_name or "")[1].lower()
        if ext not in ALLOWED_EXT:
            raise SourceError(f"unsupported file type {ext or '?'}; accepted: {', '.join(ALLOWED_EXT)}")
        sha = sha256_file(src_path)
        with _LOCK:
            same = [s for s in self.sources() if s["sha256"] == sha]
            if same:
                self.event("duplicate_upload_recognised", same[0]["source_id"], original_filename=original_name, sha256=sha)
                return same[0], same[0]["source_id"]
            dst = self.path("originals", sha + ext)
            if not os.path.exists(dst):
                tmp = dst + ".part"
                shutil.copyfile(src_path, tmp)
                if sha256_file(tmp) != sha:
                    os.remove(tmp)
                    raise SourceError("stored copy does not match the uploaded bytes")
                replace_with_retry(tmp, dst)
                os.chmod(dst, stat.S_IREAD)
            source_id = f"MCS-{now().replace('-', '').replace(':', '')[:15]}-{sha[:10]}"
            s = {"source_id": source_id, "sha256": sha, "original_filename": original_name, "extension": ext,
                 "size_bytes": os.path.getsize(dst), "uploaded_at": now(), "uploaded_by": by, "status": "UPLOADED",
                 "classification": None, "registration": None, "superseded_by": None}
            self._save(s)
            self.event("uploaded", source_id, original_filename=original_name, sha256=sha, size_bytes=s["size_bytes"], by=by)
        return self.analyse(source_id), None

    def analyse(self, source_id):
        s = self.source(source_id)
        out = self.path("sources", source_id)
        try:
            prof = P.analyse(self.original_path(s), s["original_filename"], self.geo, out)
        except Exception as e:  # noqa: BLE001 - recorded, shown in the UI
            s.update(status="INVALID", error=f"{type(e).__name__}: {e}")
            self._save(s)
            self.event("analysis_failed", source_id, error=s["error"])
            return s
        prof["geography_lookups"] = self.geo.sha
        cls = prof["classification"]
        s["profile"] = prof
        s["proposed_classification"] = cls
        if any(c["status"] == "FAIL" for c in prof["checks"]) or cls["kind"] == "INVALID":
            s["status"] = "INVALID"
        elif cls["kind"] == "NEEDS_CLASSIFICATION":
            s["status"] = "NEEDS_CLASSIFICATION"
        else:
            s["status"] = "ANALYSED"
            s["classification"] = {"kind": cls["kind"], "months": cls["months"], "by": "content", "reasons": cls["reasons"]}
        self._save(s)
        self.event("analysed", source_id, status=s["status"], proposed=cls, rows=prof.get("rows"), ukpn_rows=prof.get("ukpn", {}).get("rows"))
        return s

    def classify(self, source_id, kind, months, reason, by):
        """Reviewer classification (required when the content is not an unambiguous single-month extract)."""
        if kind not in KINDS:
            raise SourceError(f"kind must be one of {KINDS}")
        if not (reason or "").strip() or not (by or "").strip():
            raise SourceError("a reviewer name and a reason are required")
        s = self.source(source_id)
        if s["status"] not in ("NEEDS_CLASSIFICATION", "ANALYSED"):
            raise SourceError(f"source is {s['status']}; only analysed sources can be classified")
        observed = sorted(s["profile"]["months"])
        months = sorted(set(months or []))
        if not months or not set(months) <= set(observed):
            raise SourceError(f"months must be a non-empty subset of the months in the file {observed}")
        if kind == "MONTHLY_EXTRACT" and len(months) != 1:
            raise SourceError("a monthly extract covers exactly one month")
        s["classification"] = {"kind": kind, "months": months, "by": by.strip(), "reasons": [reason.strip()]}
        s["status"] = "ANALYSED"
        self._save(s)
        self.event("classified", source_id, kind=kind, months=months, by=by, reason=reason)
        return s

    def reject(self, source_id, reason, by):
        if not (reason or "").strip():
            raise SourceError("a reason is required")
        s = self.source(source_id)
        if s["status"] in ("REGISTERED", "SUPERSEDED"):
            raise SourceError("a registered source cannot be rejected; register a replacement instead")
        s.update(status="REJECTED", rejection={"by": by, "reason": reason.strip(), "at": now()})
        self._save(s)
        self.event("rejected", source_id, by=by, reason=reason)
        return s

    def reanalyse(self, source_id, by, reason):
        """Re-profile a REGISTERED source with the current geography lookups, keeping its registration and owned months.
        The immutable original is only read; the previous records.csv and profile are kept under history/<stamp>/ and
        the change is recorded in the audit trail. Refused if the months found in the file would change."""
        if not (by or "").strip() or not (reason or "").strip():
            raise SourceError("a reviewer name and a reason are required")
        with _LOCK:
            s = self.source(source_id)
            if s["status"] != "REGISTERED":
                raise SourceError(f"source is {s['status']}; only registered sources are re-analysed in place")
            d = self.path("sources", source_id)
            stamp = now().replace("-", "").replace(":", "")
            hist = os.path.join(d, "history", stamp)
            os.makedirs(hist)
            shutil.copy2(os.path.join(d, "records.csv"), os.path.join(hist, "records.csv"))
            with open(os.path.join(hist, "source.json"), "w", encoding="utf-8") as f:
                json.dump(s, f, indent=1, default=str)
            work = os.path.join(d, "reanalysis.partial")
            if os.path.exists(work):
                shutil.rmtree(work)
            prof = P.analyse(self.original_path(s), s["original_filename"], self.geo, work)
            prof["geography_lookups"] = self.geo.sha
            if prof["classification"].get("months") != s["profile"]["classification"].get("months") or \
                    sorted(prof["months"]) != sorted(s["profile"]["months"]):
                shutil.rmtree(work)
                raise SourceError("re-analysis would change the months found in the file; register a replacement instead")
            replace_with_retry(os.path.join(work, "records.csv"), os.path.join(d, "records.csv"))
            shutil.rmtree(work)
            old = {"records_sha256": s["profile"]["records_sha256"], "geography_lookups": s["profile"].get("geography_lookups"),
                   "ukpn_rows": s["profile"].get("ukpn", {}).get("rows")}
            s["profile"] = prof
            s.setdefault("reanalyses", []).append({"at": now(), "by": by.strip(), "reason": reason.strip(),
                                                   "history": os.path.relpath(hist, self.root).replace("\\", "/"), "previous": old,
                                                   "records_sha256": prof["records_sha256"]})
            self._save(s)
            self.event("reanalysed", source_id, by=by, reason=reason, previous=old, records_sha256=prof["records_sha256"],
                       ukpn_rows=prof.get("ukpn", {}).get("rows"))
        return s

    # ------------------------------------------------------------------ registration
    def active(self):
        return [s for s in self.sources() if s["status"] == "REGISTERED"]

    def month_owners(self):
        own = {}
        for s in self.active():
            for m in s["classification"]["months"]:
                own[m] = s["source_id"]
        return own

    def register(self, source_id, by, replaces=None, reason=None):
        """Register an analysed source. Overlapping months must be replaced explicitly (never double counted)."""
        replaces = sorted(set(replaces or []))
        with _LOCK:
            s = self.source(source_id)
            if s["status"] == "REGISTERED":
                raise SourceError("source is already registered (it owns its months); nothing to do")
            if s["status"] != "ANALYSED" or not s.get("classification"):
                raise SourceError(f"source is {s['status']}; classify it before registering")
            months = s["classification"]["months"]
            owners = self.month_owners()
            clash = sorted({owners[m] for m in months if m in owners})
            if sorted(clash) != replaces:
                missing = [c for c in clash if c not in replaces]
                extra = [r for r in replaces if r not in clash]
                raise SourceError(f"months {[m for m in months if m in owners]} are already owned by {clash}; "
                                  f"register as a replacement of exactly those sources" +
                                  (f" (missing {missing})" if missing else "") + (f" (not overlapping: {extra})" if extra else ""))
            if replaces and not (reason or "").strip():
                raise SourceError("a replacement needs a reason (revised vintage, corrected extract, ...)")
            for rid in replaces:                          # a replaced source must be fully covered
                old = self.source(rid)
                left = [m for m in old["classification"]["months"] if m not in months]
                if left:
                    raise SourceError(f"{rid} also covers {left}, which this source does not; replacement would leave a gap")
            restatement = {rid: restatement_summary(self.source(rid), s) for rid in replaces}
            for rid in replaces:
                old = self.source(rid)
                old.update(status="SUPERSEDED", superseded_by=source_id, superseded_at=now())
                self._save(old)
                self.event("superseded", rid, by=by, superseded_by=source_id)
            s.update(status="REGISTERED", registration={"by": by, "at": now(), "replaces": replaces, "reason": reason,
                                                         "restatement": restatement})
            self._save(s)
            self.event("registered", source_id, by=by, months=months, replaces=replaces, reason=reason)
        return s


def restatement_summary(old, new):
    """UKPN installs and kW by month and technology, old vs new, for the months the new source owns."""
    a, b = old["profile"], new["profile"]
    out = []
    for key in sorted(set(a["ukpn_month_technology"]) | set(b["ukpn_month_technology"])):
        month, tech = key.split("|")
        if month not in new["classification"]["months"] or tech not in K.CANDIDATE_TECHNOLOGIES:
            continue
        o, n = a["ukpn_month_technology"].get(key, 0), b["ukpn_month_technology"].get(key, 0)
        okw, nkw = a["ukpn_kw_month_technology"].get(key, 0.0), b["ukpn_kw_month_technology"].get(key, 0.0)
        out.append({"month": month, "technology": tech, "installs_old": o, "installs_new": n, "installs_change": n - o,
                    "kw_old": round(okw, 3), "kw_new": round(nkw, 3), "kw_change": round(nkw - okw, 3)})
    return out


def scratch_dir(store):
    store.ensure()
    return tempfile.mkdtemp(prefix="upload-", dir=store.path("tmp"))

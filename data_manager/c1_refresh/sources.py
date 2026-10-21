"""
Immutable C1 source sets.

A source set names exactly one VEH0135 byte stream (by SHA-256), the lookups C1 genuinely reads,
the approved methodology code (by hash), the live release it is compared with, and the historical
source vintage that release used. It is written once, sealed, made read-only and never changed.

Two kinds:
  REGISTERED_VERSION  a VEH0135 version staged in the candidate source registry (ingestion pipeline:
                      identified, validated, immutable original bytes)
  RELEASE_SOURCE      the exact bytes an existing release was built from (for baseline reproduction);
                      copied once into the source set and checked against the release provenance
There is no fallback: a missing, changed or unvalidated source is an error, and ev/ is never used as
a substitute for a registered version.
"""

import datetime as dt
import hashlib
import json
import os
import shutil
import stat
import subprocess

from . import config as C
from data_manager.ingestion.config import Settings
from data_manager.ingestion.registry import Registry


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def seal(obj):
    body = {k: v for k, v in obj.items() if k != "seal_sha256"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def git_head():
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=C.PROJECT_ROOT, capture_output=True, text=True, timeout=30).stdout.strip()
    except OSError:
        return None


def code_revision():
    """Approved method code and this package, by content hash (uncommitted files are therefore still pinned)."""
    files = list(C.METHOD_CODE_REL)
    pkg = os.path.join(C.PROJECT_ROOT, "data_manager", "c1_refresh")
    files += [f"data_manager/c1_refresh/{n}" for n in sorted(os.listdir(pkg)) if n.endswith(".py")]
    dirty = subprocess.run(["git", "status", "--porcelain", "--", *files], cwd=C.PROJECT_ROOT, capture_output=True, text=True).stdout
    return {"git_head": git_head(), "files_sha256": {f: sha256_file(os.path.join(C.PROJECT_ROOT, f)) for f in files},
            "uncommitted_files": sorted(l[3:].strip() for l in dirty.splitlines())}


def lookup_hashes():
    root = C.data_root()
    return {k: {"path": rel, "sha256": sha256_file(os.path.join(root, rel))} for k, rel in C.LOOKUPS_REL.items()}


# ------------------------------------------------------------------ the C1 release in force (resolved, never configured)
def _release_inputs(root, m):
    """Sealed inputs of one COMPLETE release: its C1 LSOA output and its VEH0135 source, verified against the seals."""
    if m["_kind"] == "METHOD_A_TO_C1":
        lsoa_rel = C.PUBLISHED_C1_LSOA_REL
        sealed = m.get("sources_sha256") or {}
        if sealed.get(lsoa_rel) != sha256_file(os.path.join(root, lsoa_rel)):
            raise ValueError(f"{m['release_id']}: C1 LSOA output does not match the release seal")
        shadow_rel = "experiments/ev_redistribution_c1/shadow_integration/manifest.json"
        if sealed.get(shadow_rel) != sha256_file(os.path.join(root, shadow_rel)):
            raise ValueError(f"{m['release_id']}: shadow manifest does not match the release seal")
        shadow = json.load(open(os.path.join(root, shadow_rel), encoding="utf-8"))
        prefix = shadow["candidate_provenance"]["source_veh0135_sha256"]
        src_rel = C.METHOD_A_TO_C1_SOURCE_REL
        src = os.path.join(root, *src_rel.split("/"))
        if not os.path.isfile(src) or not sha256_file(src).startswith(prefix):
            raise ValueError(f"{m['release_id']}: {src_rel} is not the source the release was built from")
        return {"lsoa_rel": lsoa_rel, "source_rel": src_rel, "source_sha256": sha256_file(src), "source_sha256_prefix": prefix,
                "source_binding": "shadow manifest provenance prefix (sealed by the release manifest)"}
    # C1 -> C1 quarterly release: the sealed package in the release record names the candidate; its archive holds the
    # LSOA output and the exact VEH0135 bytes.
    rdir = os.path.join(root, *rel_state("releases", m["release_id"]))
    pkg_files = m["package"]["files_sha256"]
    cman_path = os.path.join(rdir, "package", "candidate_manifest.json")
    if sha256_file(cman_path) != pkg_files["candidate_manifest.json"]:
        raise ValueError(f"{m['release_id']}: packaged candidate manifest does not match the release record")
    cman = json.load(open(cman_path, encoding="utf-8"))
    if cman["candidate_id"] != m["candidate_id"] or cman["seal_sha256"] != m["candidate_seal_sha256"]:
        raise ValueError(f"{m['release_id']}: packaged candidate is not the released candidate")
    lsoa_name = "c1_lsoa_latest_vintage.csv" if m.get("option") == "B" else "c1_lsoa_append_only.csv"
    arch = f"{C.QUARTERLY_ARCHIVE_REL}/{m['candidate_id']}"
    lsoa_rel = f"{arch}/candidate/{lsoa_name}"
    if not os.path.isfile(os.path.join(root, *lsoa_rel.split("/"))) or \
            sha256_file(os.path.join(root, *lsoa_rel.split("/"))) != cman["files_sha256"][lsoa_name]:
        raise ValueError(f"{m['release_id']}: archived C1 LSOA output missing or not the sealed candidate output")
    sdir = os.path.join(root, *arch.split("/"), "source")
    srcs = [n for n in sorted(os.listdir(sdir)) if n.endswith(".csv") and sha256_file(os.path.join(sdir, n)) == m["source_sha256"]] \
        if os.path.isdir(sdir) else []
    if not srcs:
        raise ValueError(f"{m['release_id']}: archived VEH0135 with the released source SHA-256 not found")
    return {"lsoa_rel": lsoa_rel, "source_rel": f"{arch}/source/{srcs[0]}", "source_sha256": m["source_sha256"],
            "source_sha256_prefix": m["source_sha256"][:16], "source_binding": "release manifest source_sha256 (exact)"}


def rel_state(*parts):
    import release_config as rcfg
    return rcfg.STATE_REL.split("/") + list(parts)


def current_release(root=None, verify_inputs=True):
    """The single verified COMPLETE C1 release in force, with its sealed inputs. Fails closed on anything else:
    an incomplete, corrupt or ambiguous release chain, live EV actuals or metadata that differ from the release, or
    inputs that do not match their seals. Never falls back to an older release."""
    import c1_quarterly_release as cq
    root = os.path.abspath(root or C.data_root())
    vc = cq.verify_current(root)
    if not vc["ok"]:
        raise ValueError(f"no verified current C1 release: {vc['problems']}")
    rid = vc["current_release"]["release_id"]
    m = cq.load_release(root, rid)                                  # verifies the manifest seal
    if m["status"] != "COMPLETE":
        raise ValueError(f"current release {rid} is {m['status']}")
    targets = {n: m["targets"][n]["new_sha256"] for n in C.INTEGRATION_NAMES}
    live = {n: sha256_file(os.path.join(root, C.LIVE_INTEGRATION_REL, n)) for n in C.INTEGRATION_NAMES}
    if live != targets:
        raise ValueError("live EV actuals do not match the sealed release; refusing to build a source set")
    periods = list(m["periods"])
    meta = json.load(open(os.path.join(root, C.LIVE_INTEGRATION_REL, "metadata.json"), encoding="utf-8"))
    if meta.get("latest_actual_period") != periods[-1]:
        raise ValueError(f"metadata.json latest_actual_period {meta.get('latest_actual_period')} is not the release's {periods[-1]}")
    if periods[0] != C.quarter_period(C.FIRST_QUARTER) or periods != [C.quarter_period(q) for q in C.quarters_through(C.period_quarter(periods[-1]))]:
        raise ValueError(f"current release periods {periods} are not the expanding March-2025 series")
    chain = [r for r in cq.release_chain(root) if r["status"] == "COMPLETE"]
    out = {"release_id": rid, "kind": m["_kind"], "status": m["status"], "manifest_sha256": m["manifest_sha256"],
           "periods": periods, "quarters": [C.period_quarter(p) for p in periods], "latest_period": periods[-1],
           "reporting_quarter": C.period_quarter(periods[-1]), "target_sha256": targets, "root": root,
           "chain": [{"release_id": r["release_id"], "kind": r["kind"], "periods": r["periods"], "manifest_sha256": r["manifest_sha256"]}
                     for r in chain]}
    if verify_inputs:
        out.update(_release_inputs(root, m))
        out["vintages"] = []                                         # the source vintage of every COMPLETE release in the chain
        for r in chain:
            rm = cq.load_release(root, r["release_id"])
            try:
                inp = _release_inputs(root, rm)
                out["vintages"].append({"release_id": r["release_id"], "periods": list(rm["periods"]),
                                        "source_veh0135_sha256_prefix": inp["source_sha256_prefix"], "source_file": inp["source_rel"]})
            except (OSError, ValueError, KeyError) as e:
                if r["release_id"] == rid:
                    raise
                out["vintages"].append({"release_id": r["release_id"], "periods": list(rm["periods"]), "unverifiable": str(e)})
    return out


def live_release_reference(cur=None):
    cur = cur or current_release()
    return {k: cur[k] for k in ("release_id", "kind", "status", "manifest_sha256", "periods")} | {"target_sha256": cur["target_sha256"]}


def from_registered_version(ws, version_label):
    """Source set for a staged VEH0135 version in the candidate source registry. It must extend the C1 release in force
    by exactly the next quarter (history is kept; nothing is skipped or rolled)."""
    ws.ensure()
    reg = Registry(Settings(registry_root=ws.registry_root))
    v = next((x for x in reg.versions("VEH0135") if x["label"] == version_label), None)
    if not v:
        raise ValueError(f"no registered VEH0135 version {version_label!r} in {ws.registry_root}")
    if v["status"] != "STAGED" or not reg.verify_version(v["id"]):
        raise ValueError(f"{version_label} is not an intact staged version")
    vdir = reg.path(v["path"])
    reg_manifest = json.load(open(os.path.join(vdir, "manifest.json"), encoding="utf-8"))
    profile = json.load(open(os.path.join(vdir, "profile.json"), encoding="utf-8"))
    original = os.path.join(vdir, "original.csv")
    if sha256_file(original) != v["sha256"]:
        raise ValueError("registered bytes do not match their recorded SHA-256")
    failed = [c for c in profile["checks"] if c["status"] == "FAIL"]
    if failed:
        raise ValueError(f"source failed validation: {failed}")
    quarters = C.quarters_through(v["period_label"])
    if not set(quarters) <= set(profile["profile"]["quarters"]):
        raise ValueError(f"source lacks quarters {sorted(set(quarters) - set(profile['profile']['quarters']))}")
    cur = current_release()
    if quarters[:-1] != cur["quarters"]:
        raise ValueError(f"{v['period_label']} does not extend the current release {cur['release_id']} "
                         f"({cur['quarters'][0]}..{cur['quarters'][-1]}) by exactly the next quarter")
    set_id = f"SS-VEH0135-{v['period_label'].replace(' ', '')}-{v['sha256'][:12]}"
    manifest = {
        "schema": C.SOURCE_SET_SCHEMA, "source_set_id": set_id, "kind": "REGISTERED_VERSION", "created_at": now(),
        "dataset": "VEH0135", "reporting_quarter": v["period_label"], "latest_period": C.quarter_period(v["period_label"]),
        "quarters": quarters, "periods": [C.quarter_period(q) for q in quarters],
        "source": {"path": os.path.relpath(original, ws.root).replace("\\", "/"), "path_base": "workspace",
                   "sha256": v["sha256"], "size_bytes": v["size_bytes"], "original_filename": v["original_filename"],
                   "registry_version_label": v["label"], "registry_version_id": v["id"],
                   "registry_manifest_sha256": v["manifest_sha256"], "uploaded_at": v["uploaded_at"], "staged_at": v["staged_at"],
                   "dft_publication": "DfT vehicle licensing statistics, table VEH0135 data file (df_VEH0135.csv), gov.uk",
                   "validation": {"schema_contract": "data_manager.ingestion.contracts VEH0135", "status": "VALID",
                                  "checks": {c["check"]: c["status"] for c in profile["checks"]},
                                  "rows": profile["profile"]["rows"], "scope": profile["profile"]["scope"]}},
        "lookups": lookup_hashes(),
        "methodology": {"methodology_id": "C1_DYNAMIC_PRIVATE_EV", "lpn_min_share": 0.20, "history_start": C.FIRST_QUARTER,
                        "window": "EXPANDING (all quarters from March 2025; never rolling)", "code": code_revision()},
        "live_release": live_release_reference(cur),
        "historical_vintages": cur["vintages"],
        "status": "SOURCE_VALIDATED (candidate input; not an approved production source)",
    }
    return _write_sealed(ws, set_id, manifest)


def from_release_source(ws, release_source_path=None):
    """Source set for the exact bytes the C1 release in force was built from (baseline reproduction).

    The path defaults to that release's own sealed source; any other path must hold the same bytes."""
    ws.ensure()
    cur = current_release()
    path = release_source_path or os.path.join(cur["root"], *cur["source_rel"].split("/"))
    sha = sha256_file(path)
    if sha != cur["source_sha256"] or not sha.startswith(cur["source_sha256_prefix"]):
        raise ValueError(f"{path} is not the source the live release was built from "
                         f"({sha[:16]} != {cur['source_sha256_prefix'][:16]})")
    set_id = f"SS-VEH0135-RELEASE-{cur['release_id']}-{sha[:12]}"
    d = ws.path("source_sets", set_id)
    os.makedirs(d, exist_ok=True)
    copy = os.path.join(d, "VEH0135.csv")
    if not os.path.exists(copy):
        shutil.copyfile(path, copy + ".tmp")
        os.replace(copy + ".tmp", copy)
    if sha256_file(copy) != sha:
        raise ValueError("copied release source does not match")
    manifest = {
        "schema": C.SOURCE_SET_SCHEMA, "source_set_id": set_id, "kind": "RELEASE_SOURCE", "created_at": now(),
        "dataset": "VEH0135", "reporting_quarter": cur["reporting_quarter"], "latest_period": cur["latest_period"],
        "quarters": cur["quarters"], "periods": cur["periods"],
        "source": {"path": os.path.relpath(copy, ws.root).replace("\\", "/"), "path_base": "workspace", "sha256": sha,
                   "size_bytes": os.path.getsize(copy), "original_filename": os.path.basename(cur["source_rel"]),
                   "copied_from": cur["source_rel"], "release_provenance_prefix": cur["source_sha256_prefix"],
                   "release_binding": cur["source_binding"]},
        "lookups": lookup_hashes(),
        "methodology": {"methodology_id": "C1_DYNAMIC_PRIVATE_EV", "lpn_min_share": 0.20, "history_start": C.FIRST_QUARTER,
                        "window": f"the {len(cur['periods'])} quarters of the live release", "code": code_revision()},
        "live_release": live_release_reference(cur),
        "historical_vintages": cur["vintages"],
        "published_c1_lsoa": {"path": cur["lsoa_rel"], "sha256": sha256_file(os.path.join(cur["root"], *cur["lsoa_rel"].split("/")))},
        "status": "RELEASE_SOURCE (bytes of the live release input, for reproduction only)",
    }
    return _write_sealed(ws, set_id, manifest)


def _write_sealed(ws, set_id, manifest):
    d = ws.path("source_sets", set_id)
    path = os.path.join(d, "manifest.json")
    manifest["seal_sha256"] = seal(manifest)
    data = json.dumps(manifest, indent=2, sort_keys=True, default=str).encode("utf-8")
    if os.path.exists(path):
        if open(path, "rb").read() != data:
            existing = json.load(open(path, encoding="utf-8"))
            if existing.get("source", {}).get("sha256") != manifest["source"]["sha256"]:
                raise ValueError(f"source set {set_id} already exists with different source bytes")
        return load(ws, set_id)                      # immutable: an existing set is reused, never rewritten
    os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    open(tmp, "wb").write(data)
    os.replace(tmp, path)
    for n in os.listdir(d):
        os.chmod(os.path.join(d, n), stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
    return load(ws, set_id)


def load(ws, set_id):
    path = ws.path("source_sets", set_id, "manifest.json")
    m = json.load(open(path, encoding="utf-8"))
    if m.get("seal_sha256") != seal(m):
        raise ValueError(f"source set {set_id} manifest seal is invalid")
    return m


def verified_source_path(ws, m):
    """Absolute path of the source bytes, after re-checking their SHA-256 and the lookups'."""
    p = ws.path(*m["source"]["path"].split("/"))
    if sha256_file(p) != m["source"]["sha256"]:
        raise ValueError(f"source bytes for {m['source_set_id']} changed")
    for k, v in m["lookups"].items():
        if sha256_file(os.path.join(C.data_root(), v["path"])) != v["sha256"]:
            raise ValueError(f"lookup {v['path']} changed since source set {m['source_set_id']}")
    return p


def list_sets(ws):
    d = ws.path("source_sets")
    out = []
    for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        try:
            out.append(load(ws, n))
        except (OSError, ValueError):
            continue
    return out

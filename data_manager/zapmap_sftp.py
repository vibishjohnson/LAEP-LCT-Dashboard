"""
Automated monthly ZapMap download from ZapMap's SFTP server (approved by user 2026-12-16).

  python -m data_manager.zapmap_sftp set-password [--key-passphrase]   store the SFTP password in Windows Credential Manager
  python -m data_manager.zapmap_sftp delete-password [--key-passphrase]
  python -m data_manager.zapmap_sftp test-connection [--no-auth]       handshake + pinned host-key check (+ login, list folder)
  python -m data_manager.zapmap_sftp fetch [--month YYYY-MM]           download, validate, register (kind=zapmap)
  python -m data_manager.zapmap_sftp status                            recent runs, current registration, next expected

Credentials (never in code, config, logs or the repo):
  password      Windows Credential Manager through keyring, service "lct-zapmap-sftp", user name = the SFTP user name
  private key   path in the environment variable LCT_ZAPMAP_SFTP_KEY (must be outside the repository); an encrypted key's
                passphrase is read from keyring user "<user>:key-passphrase"
  With a key the key is tried first; the password is used when the server asks for it as well (or when there is no key).

Server: sftp.zapmap.com:22, user ukpn (overrides: LCT_ZAPMAP_SFTP_HOST / _PORT / _USER, not secret). The server's RSA host
key is pinned (SHA256 fingerprint HOST_KEY_SHA256); any other key is refused before authentication (no AutoAddPolicy, no
known_hosts). A new host key needs a reviewed code change, after the new fingerprint is confirmed by ZapMap.

Product: monitor_locations_v1/<YYYY>/<MM>/monitor_locations_v1_<YYYY>_<MM>_*.csv (more than one part is joined in name
order into one file; every part must have the same header).

Fetch (default month: the newest on the server):
  downloads go to <LCT_MCS_WORKSPACE or lct_sources>/zapmap_sftp/<YYYY-MM>/ (a .gitignore "*" is written there), via a temporary
  file and an atomic rename; files are made read-only and never overwritten. The file is checked against the charger
  candidate's ZapMap columns (chargers.ZAPMAP_REQUIRED): missing columns -> SCHEMA_MISMATCH, NOT registered (no mapping is
  invented). Otherwise it is profiled (UKPN scope EPN / SPN / LPN / excluded, row change against the current registration,
  warning above +-20%) and registered with chargers.register_source (the /ev-chargers upload function, kind zapmap): the
  previous registration stays in the history. No candidate is built.
  Every run appends one JSON line to <workspace>/zapmap_sftp/runs.jsonl with status OK / ALREADY_REGISTERED /
  NOT_YET_AVAILABLE / SCHEMA_MISMATCH / AUTH_FAILED / HOSTKEY_MISMATCH / ERROR.

Release timing: ZapMap publishes month M on the 2nd working day of month M+1 (setup guide; to be confirmed against the first
download). Month M is expected from the 3rd weekday (Mon-Fri) of month M+1; UK bank holidays are not considered, so after a
bank holiday the release may arrive one weekday later. When the newest month on the server is already registered the status
is ALREADY_REGISTERED before that date and NOT_YET_AVAILABLE on or after it.
"""
import argparse
import base64
import datetime as dt
import fnmatch
import hashlib
import json
import os
import posixpath
import re
import stat
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SERVICE = "lct-zapmap-sftp"
DEFAULT_HOST = "sftp.zapmap.com"
DEFAULT_PORT = 22
DEFAULT_USER = "ukpn"
PRODUCT = "monitor_locations_v1"
HOST_KEY_TYPE = "ssh-rsa"
HOST_KEY_SHA256 = "+ltlJ9OBsbDG5+9AYUD/yAC5zI4WfI5OtDSphDyUVf4="      # ZapMap setup guide (RSA)
KEY_ENV = "LCT_ZAPMAP_SFTP_KEY"
TIMEOUT = 30
ROW_CHANGE_WARN = 0.20
REGISTERED_BY = "zapmap_sftp (automated)"
REASON = "Automated monthly SFTP download"
LOCK_STALE_S = 3 * 3600

STATUSES = ("OK", "ALREADY_REGISTERED", "NOT_YET_AVAILABLE", "SCHEMA_MISMATCH", "AUTH_FAILED", "HOSTKEY_MISMATCH", "ERROR")
PROBLEM = ("SCHEMA_MISMATCH", "AUTH_FAILED", "HOSTKEY_MISMATCH", "ERROR")

_SECRETS = set()        # values read from keyring in this process: masked out of every message


class RunError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def mask(text):
    s = str(text)
    for v in sorted(_SECRETS, key=len, reverse=True):
        if v:
            s = s.replace(v, "***")
    return s


# ------------------------------------------------------------------ configuration and credentials
def config(env=None):
    env = os.environ if env is None else env
    return {"host": env.get("LCT_ZAPMAP_SFTP_HOST") or DEFAULT_HOST, "port": int(env.get("LCT_ZAPMAP_SFTP_PORT") or DEFAULT_PORT),
            "user": env.get("LCT_ZAPMAP_SFTP_USER") or DEFAULT_USER, "key_path": env.get(KEY_ENV) or None}


def workspace(arg=None):
    return os.path.abspath(arg or os.environ.get("LCT_MCS_WORKSPACE") or os.path.join(REPO, "lct_sources"))


def _inside(path, root):
    p, r = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(root))
    try:
        return os.path.commonpath([p, r]) == r
    except ValueError:      # different drives
        return False


def check_key_path(path, repo=REPO):
    """The private key must exist and be outside the repository."""
    if _inside(path, repo):
        raise RunError("AUTH_FAILED", f"the private key in {KEY_ENV} is inside the repository ({repo}); move it outside the repository")
    if not os.path.isfile(path):
        raise RunError("AUTH_FAILED", f"the private key file in {KEY_ENV} does not exist")
    return path


def _keyring():
    import keyring
    return keyring


def get_secret(user, which="password"):
    name = user if which == "password" else f"{user}:key-passphrase"
    try:
        v = _keyring().get_password(SERVICE, name)
    except Exception as e:      # noqa: BLE001 - backend problems are reported without detail that could hold a secret
        raise RunError("AUTH_FAILED", f"could not read Windows Credential Manager ({type(e).__name__})")
    if v:
        _SECRETS.add(v)
    return v


def fingerprint(key_bytes):
    return base64.b64encode(hashlib.sha256(key_bytes).digest()).decode().rstrip("=")


def _norm_fp(fp):
    return fp.strip().removeprefix("SHA256:").rstrip("=")


# ------------------------------------------------------------------ SSH backend (replaced by a fake in tests)
class ParamikoBackend:
    def open_transport(self, host, port, timeout):
        import socket
        import paramiko
        sock = socket.create_connection((host, port), timeout=timeout)
        # only RSA host-key algorithms, so the server presents the pinned RSA key
        others = [k for k in paramiko.Transport._preferred_keys if "rsa" not in k]
        t = paramiko.Transport(sock, disabled_algorithms={"keys": others})
        t.banner_timeout = timeout
        t.auth_timeout = timeout
        return t

    def open_sftp(self, transport):
        import paramiko
        return paramiko.SFTPClient.from_transport(transport)

    def load_key(self, path, passphrase):
        import paramiko
        return paramiko.PKey.from_path(path, passphrase=passphrase)


def _paramiko_errors():
    try:
        import paramiko
        return paramiko.AuthenticationException, paramiko.PasswordRequiredException, paramiko.SSHException
    except ImportError:     # pragma: no cover
        return (type("NoAuth", (Exception,), {}),) * 3


def connect(cfg, backend=None, auth=True, timeout=TIMEOUT):
    """(transport, sftp or None). Verifies the pinned host key before any authentication. Raises RunError."""
    backend = backend or ParamikoBackend()
    AuthErr, PassReq, SSHErr = _paramiko_errors()
    try:
        t = backend.open_transport(cfg["host"], cfg["port"], timeout)
        t.start_client(timeout=timeout)
        key = t.get_remote_server_key()
    except RunError:
        raise
    except Exception as e:      # noqa: BLE001
        raise RunError("ERROR", f"could not connect to {cfg['host']}:{cfg['port']}: {type(e).__name__}: {mask(e)}")
    got_fp = fingerprint(key.asbytes())
    if key.get_name() != HOST_KEY_TYPE or got_fp != _norm_fp(HOST_KEY_SHA256):
        t.close()
        raise RunError("HOSTKEY_MISMATCH", f"host key of {cfg['host']} is {key.get_name()} SHA256:{got_fp}, expected {HOST_KEY_TYPE} "
                                           f"SHA256:{_norm_fp(HOST_KEY_SHA256)}; connection refused (nothing sent)")
    if not auth:
        return t, None
    try:
        _authenticate(t, cfg, backend)
        return t, backend.open_sftp(t)
    except RunError:
        t.close()
        raise
    except (AuthErr, PassReq) as e:
        t.close()
        raise RunError("AUTH_FAILED", f"authentication as {cfg['user']} failed: {type(e).__name__}: {mask(e)}")
    except Exception as e:      # noqa: BLE001
        t.close()
        raise RunError("ERROR", f"SFTP session failed: {type(e).__name__}: {mask(e)}")


def _authenticate(t, cfg, backend):
    user, remaining = cfg["user"], None
    if cfg.get("key_path"):
        path = check_key_path(cfg["key_path"])
        AuthErr, PassReq, SSHErr = _paramiko_errors()
        try:
            pkey = backend.load_key(path, None)
        except PassReq:
            pp = get_secret(user, "key-passphrase")
            if not pp:
                raise RunError("AUTH_FAILED", "the private key is encrypted: store its passphrase with "
                                              "`python -m data_manager.zapmap_sftp set-password --key-passphrase`")
            pkey = backend.load_key(path, pp)
        remaining = t.auth_publickey(user, pkey)
        if t.is_authenticated():
            return
    pw = get_secret(user)
    if not pw:
        raise RunError("AUTH_FAILED", f"no credentials: store the password with `python -m data_manager.zapmap_sftp set-password` "
                                      f"or set {KEY_ENV} to a private key file outside the repository")
    if remaining is None or "password" in remaining:
        t.auth_password(user, pw)
    else:
        t.auth_interactive(user, lambda title, instr, prompts: [pw for _ in prompts])
    if not t.is_authenticated():
        raise RunError("AUTH_FAILED", f"authentication as {user} was not completed")


# ------------------------------------------------------------------ remote listing
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _ls(sftp, path):
    return [a for a in sftp.listdir_attr(path)]


def _is_dir(a):
    return a.st_mode is None or stat.S_ISDIR(a.st_mode)


def remote_months(sftp):
    """Months on the server that have at least one product file, oldest first: [(YYYY-MM, [attrs])]."""
    out = []
    for y in sorted(a.filename for a in _ls(sftp, PRODUCT) if _is_dir(a) and re.fullmatch(r"\d{4}", a.filename)):
        for m in sorted(a.filename for a in _ls(sftp, posixpath.join(PRODUCT, y)) if _is_dir(a) and re.fullmatch(r"0[1-9]|1[0-2]", a.filename)):
            files = remote_files(sftp, f"{y}-{m}")
            if files:
                out.append((f"{y}-{m}", files))
    return out


def remote_files(sftp, month):
    y, m = month.split("-")
    pat = f"{PRODUCT}_{y}_{m}_*.csv"
    try:
        attrs = _ls(sftp, posixpath.join(PRODUCT, y, m))
    except (IOError, OSError):
        return []
    return sorted((a for a in attrs if fnmatch.fnmatchcase(a.filename, pat) and not _is_dir_strict(a)), key=lambda a: a.filename)


def _is_dir_strict(a):
    return a.st_mode is not None and stat.S_ISDIR(a.st_mode)


# ------------------------------------------------------------------ local files
def _sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def _publish(tmp, final):
    """Atomic, never-overwriting rename of a finished temporary file; the result is read-only."""
    if os.path.exists(final):
        os.remove(tmp)
        raise RunError("ERROR", f"{final} already exists; it is never overwritten")
    if os.name == "nt":
        os.rename(tmp, final)           # fails if final exists
    else:
        os.link(tmp, final)             # fails if final exists
        os.remove(tmp)
    os.chmod(final, stat.S_IREAD)


def month_dir(ws, month):
    from . import lct_register as LR
    base = os.path.join(ws, "zapmap_sftp")
    prot = LR.protected_tree(base, REPO)
    if prot:
        raise RunError("ERROR", f"the workspace {ws} is inside the protected tree {prot}/; downloads must be stored elsewhere")
    os.makedirs(base, exist_ok=True)
    gi = os.path.join(base, ".gitignore")
    if not os.path.exists(gi):          # licensed data: never tracked, wherever the workspace is
        with open(gi, "w", encoding="utf-8") as f:
            f.write("# ZapMap licensed data: never commit\n*\n")
    d = os.path.join(base, month)
    os.makedirs(os.path.join(d, "parts"), exist_ok=True)
    return d


def download(sftp, remote, attr, dest_dir):
    """Download one remote file to dest_dir/<name> (temporary file, size check, atomic rename, read-only)."""
    final = os.path.join(dest_dir, attr.filename)
    if os.path.exists(final):
        if attr.st_size is not None and os.path.getsize(final) != attr.st_size:
            raise RunError("ERROR", f"{attr.filename} on the server ({attr.st_size} bytes) differs from the copy already downloaded "
                                    f"({os.path.getsize(final)} bytes); the local copy is kept. Move {dest_dir} aside to download again")
        return final
    tmp = f"{final}.part-{os.getpid()}"
    try:
        with sftp.open(remote, "rb") as src, open(tmp, "wb") as dst:
            if hasattr(src, "prefetch"):
                src.prefetch(attr.st_size)
            for c in iter(lambda: src.read(1 << 20), b""):
                dst.write(c)
        if attr.st_size is not None and os.path.getsize(tmp) != attr.st_size:
            raise RunError("ERROR", f"{attr.filename}: incomplete download ({os.path.getsize(tmp)} of {attr.st_size} bytes)")
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    _publish(tmp, final)
    return final


def _header(path):
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        return f.readline().rstrip("\r\n")


def combine(parts, final):
    """One file from several parts (name order); every part must have the same header, written once."""
    if os.path.exists(final):
        return final
    heads = {os.path.basename(p): _header(p) for p in parts}
    if len(set(heads.values())) != 1:
        raise RunError("SCHEMA_MISMATCH", "the parts do not share one header: " + "; ".join(f"{k}: {v[:120]}" for k, v in heads.items()))
    tmp = f"{final}.part-{os.getpid()}"
    try:
        with open(tmp, "wb") as out:
            for i, p in enumerate(parts):
                with open(p, "rb") as f:
                    first = f.readline()
                    if i == 0:
                        out.write(first[3:] if first.startswith(b"\xef\xbb\xbf") else first)
                        if not first.endswith(b"\n"):
                            out.write(b"\n")
                    last = b"\n"
                    for c in iter(lambda: f.read(1 << 20), b""):
                        out.write(c)
                        last = c[-1:]
                    if last != b"\n":
                        out.write(b"\n")
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    _publish(tmp, final)
    return final


# ------------------------------------------------------------------ run log
def _runs_path(ws):
    return os.path.join(ws, "zapmap_sftp", "runs.jsonl")


def log_run(ws, rec):
    rec = {"time": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **rec}
    rec["message"] = mask(rec.get("message", ""))
    p = _runs_path(ws)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, default=str) + "\n")
    return rec


def runs(ws):
    p = _runs_path(ws)
    if not os.path.exists(p):
        return []
    out = []
    with open(p, encoding="utf-8") as f:
        for line in f:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


# ------------------------------------------------------------------ release timing
def nth_weekday(year, month, n=3):
    d, k = dt.date(year, month, 1), 0
    while True:
        if d.weekday() < 5:
            k += 1
            if k == n:
                return d
        d += dt.timedelta(days=1)


def _add_month(month, n=1):
    y, m = map(int, month.split("-"))
    m += n
    return f"{y + (m - 1) // 12}-{(m - 1) % 12 + 1:02d}"


def expected_on(month):
    """Date from which data month `month` is expected on the server (3rd weekday of the following month)."""
    y, m = map(int, _add_month(month).split("-"))
    return nth_weekday(y, m, 3)


def registered_month(ws):
    ok = [r["month"] for r in runs(ws) if r.get("status") in ("OK", "ALREADY_REGISTERED", "NOT_YET_AVAILABLE") and r.get("sha256")]
    return max(ok) if ok else None


def next_expected(ws, today=None):
    today = today or dt.date.today()
    last = registered_month(ws)
    month = _add_month(last) if last else _add_month(f"{today.year}-{today.month:02d}", -1)
    return month, expected_on(month)


def status_summary(ws, today=None):
    """For /data-status: last automated run, next expected release, a warning when the last run needs action."""
    rr = runs(ws)
    month, on = next_expected(ws, today)
    out = {"last": rr[-1] if rr else None, "next_month": month, "next_on": on.isoformat(), "notes": [], "warning": None}
    if not rr:
        out["notes"].append(f"Automated SFTP download: no run yet (set up: OPERATOR_RUNBOOK.md). Next expected: {month} data from {on}")
        return out
    r = rr[-1]
    out["notes"].append(f"Automated SFTP download: last run {r.get('time')} {r.get('status')}" + (f" ({r['month']})" if r.get("month") else "")
                        + f". Next expected: {month} data from {on} (3rd weekday; bank holidays not considered)")
    if r.get("status") in PROBLEM:
        out["warning"] = f"Automated ZapMap SFTP download {r['status']}: {r.get('message')}"
    for w in r.get("warnings") or []:
        out["notes"].append(f"Automated SFTP download warning: {w}")
    return out


# ------------------------------------------------------------------ validation and registration
def reference_header(ws):
    from . import chargers as CH
    cur = CH.registry(ws)["current"].get("zapmap")
    p = cur["path"] if cur and os.path.exists(cur["path"]) else os.path.join(REPO, "lct", "zapmap.csv")
    return (_header(p).split(","), p) if os.path.exists(p) else (None, None)


def schema_check(path, ws):
    from . import chargers as CH
    import csv
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        cols = next(csv.reader(f), [])
    ref, ref_path = reference_header(ws)
    diff = {"columns": cols, "missing_required": [c for c in CH.ZAPMAP_REQUIRED if c not in cols],
            "missing_optional": [c for c in CH.ZAPMAP_OPTIONAL if c not in cols], "reference": ref_path,
            "not_in_reference": [c for c in cols if ref and c not in ref], "only_in_reference": [c for c in (ref or []) if c not in cols]}
    return diff


def profile(path, ws, geo):
    from . import chargers as CH
    info, z = CH.zapmap(path, geo)
    u = z[z.scope_status == "UKPN"]
    by = u.dno.value_counts().to_dict()
    scope = {"raw": len(z), "in_scope_ukpn": len(u), **{k: int(by.get(k, 0)) for k in ("EPN", "SPN", "LPN")},
             "excluded": int(len(z) - len(u)), "excluded_reasons": {k: int(v) for k, v in z[z.scope_status != "UKPN"].scope_status.value_counts().items()},
             "field": info["scope_field"], "unit": "connectors (rows)"}
    prev = (CH.registry(ws)["current"].get("zapmap") or {}).get("summary") or {}
    prev_rows = prev.get("rows_connectors")
    change = (len(z) - prev_rows) / prev_rows if prev_rows else None
    warnings = []
    if change is not None and abs(change) > ROW_CHANGE_WARN:
        warnings.append(f"row count {len(z):,} vs {prev_rows:,} in the current registration ({change:+.1%}; warning above +-{ROW_CHANGE_WARN:.0%})")
    return {"rows": len(z), "snapshot_period": info["snapshot_period"], "latest_added": info["latest_added"], "scope": scope,
            "previous_rows": prev_rows, "row_change": round(change, 4) if change is not None else None}, warnings


def _registered_shas(ws):
    from . import chargers as CH
    reg = CH.registry(ws)
    return ((reg["current"].get("zapmap") or {}).get("sha256"), {h["sha256"] for h in reg["history"] if h["kind"] == "zapmap"})


class _Lock:
    def __init__(self, ws):
        self.p = os.path.join(ws, "zapmap_sftp", ".fetch.lock")

    def __enter__(self):
        os.makedirs(os.path.dirname(self.p), exist_ok=True)
        if os.path.exists(self.p) and time.time() - os.path.getmtime(self.p) > LOCK_STALE_S:
            os.remove(self.p)
        try:
            fd = os.open(self.p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise RunError("ERROR", "another fetch is running (lock file present); try again later")
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return self

    def __exit__(self, *a):
        try:
            os.remove(self.p)
        except OSError:
            pass


def fetch(ws=None, month=None, cfg=None, backend=None, today=None, geo=None):
    """One automated run; always returns (and logs) a run record."""
    ws = workspace(ws)
    today = today or dt.date.today()
    rec = {"month": month, "files": [], "sha256": None, "rows": None, "status": "ERROR", "message": ""}
    try:
        if month and not MONTH_RE.match(month):
            raise RunError("ERROR", f"--month must be YYYY-MM, got {month!r}")
        with _Lock(ws):
            rec.update(_fetch(ws, month, cfg or config(), backend, today, geo))
    except RunError as e:
        rec.update(status=e.status, message=e.message)
    except Exception as e:      # noqa: BLE001 - every failure is logged, without secrets
        rec.update(status="ERROR", message=f"{type(e).__name__}: {e}")
    return log_run(ws, rec)


def _fetch(ws, month, cfg, backend, today, geo):
    t, sftp = connect(cfg, backend)
    try:
        if month:
            files = remote_files(sftp, month)
            if not files:
                return {"month": month, "status": "NOT_YET_AVAILABLE",
                        "message": f"no {PRODUCT}_{month.replace('-', '_')}_*.csv on the server (expected from {expected_on(month)})"}
        else:
            ms = remote_months(sftp)
            if not ms:
                return {"status": "NOT_YET_AVAILABLE", "message": f"no {PRODUCT} files on the server"}
            month, files = ms[-1]
        d = month_dir(ws, month)
        y, m = month.split("-")
        local = [download(sftp, posixpath.join(PRODUCT, y, m, a.filename), a, os.path.join(d, "parts")) for a in files]
    finally:
        try:
            sftp.close()
        finally:
            t.close()
    names = [os.path.basename(p) for p in local]
    snap = local[0] if len(local) == 1 else combine(local, os.path.join(d, f"{PRODUCT}_{y}_{m}_combined.csv"))
    sha = _sha(snap)
    base = {"month": month, "files": names, "snapshot_file": snap, "sha256": sha}
    cur, hist = _registered_shas(ws)
    if sha in hist:
        nxt = _add_month(month)
        due = today >= expected_on(nxt)
        return {**base, "status": "NOT_YET_AVAILABLE" if due else "ALREADY_REGISTERED",
                "message": (f"{month} is the newest on the server and is already registered"
                            + ("" if sha == cur else " (in the history; a different ZapMap file is current)")
                            + (f"; {nxt} was expected from {expected_on(nxt)} and is not on the server yet" if due else
                               f"; {nxt} is expected from {expected_on(nxt)}"))}
    diff = schema_check(snap, ws)
    with open(os.path.join(d, "schema_check.json"), "w", encoding="utf-8") as f:
        json.dump(diff, f, indent=1)
    if diff["missing_required"]:
        return {**base, "status": "SCHEMA_MISMATCH", "schema": {k: v for k, v in diff.items() if k != "columns"},
                "message": f"{PRODUCT} {month} lacks columns the charger candidate needs: {diff['missing_required']}; NOT registered "
                           f"(no column mapping is invented). Columns not in the reference file: {diff['not_in_reference']}; "
                           f"reference columns absent: {diff['only_in_reference']}. Details: {os.path.join(d, 'schema_check.json')}"}
    if geo is None:
        from .mcs import geography
        geo = geography.load(REPO)
    prof, warnings = profile(snap, ws, geo)
    if diff["missing_optional"]:
        warnings.append(f"optional columns absent: {diff['missing_optional']}")
    if diff["not_in_reference"] or diff["only_in_reference"]:
        warnings.append(f"columns differ from {os.path.basename(diff['reference'] or '')}: new {diff['not_in_reference']}, "
                        f"absent {diff['only_in_reference']} (required columns present)")
    from . import chargers as CH
    CH.register_source(ws, snap, "zapmap", f"ZapMap monitor locations {month} (SFTP)", REGISTERED_BY, REASON)
    s = prof["scope"]
    return {**base, "status": "OK", "rows": prof["rows"], "profile": prof, "warnings": warnings,
            "message": f"registered {month}: {prof['rows']:,} rows (UKPN {s['in_scope_ukpn']:,}: EPN {s['EPN']:,}, SPN {s['SPN']:,}, "
                       f"LPN {s['LPN']:,}; excluded {s['excluded']:,}); snapshot {prof['snapshot_period']}, latest listing "
                       f"{prof['latest_added']}. Build a new charger candidate on /ev-chargers when ready"}


# ------------------------------------------------------------------ CLI
def _cmd_set_password(a):
    import getpass
    cfg = config()
    which = "key-passphrase" if a.key_passphrase else "password"
    name = cfg["user"] if which == "password" else f"{cfg['user']}:key-passphrase"
    v1 = getpass.getpass(f"ZapMap SFTP {which} for {cfg['user']}@{cfg['host']} (not shown): ")
    v2 = getpass.getpass("Repeat: ")
    if not v1 or v1 != v2:
        print("Not stored: empty or the two entries differ.")
        return 2
    _keyring().set_password(SERVICE, name, v1)
    del v1, v2
    print(f"Stored in Windows Credential Manager (service {SERVICE}, user {name}).")
    return 0


def _cmd_delete_password(a):
    cfg = config()
    name = cfg["user"] if not a.key_passphrase else f"{cfg['user']}:key-passphrase"
    try:
        _keyring().delete_password(SERVICE, name)
        print(f"Deleted (service {SERVICE}, user {name}).")
    except Exception as e:      # noqa: BLE001
        print(f"Nothing deleted: {type(e).__name__}")
    return 0


def _cmd_test(a, backend=None):
    cfg = config()
    try:
        t, sftp = connect(cfg, backend, auth=not a.no_auth)
    except RunError as e:
        print(f"{e.status}: {mask(e.message)}")
        return 1
    try:
        print(f"Connected to {cfg['host']}:{cfg['port']}; host key {HOST_KEY_TYPE} SHA256:{_norm_fp(HOST_KEY_SHA256)} matches the pinned fingerprint.")
        if a.no_auth:
            print("--no-auth: handshake and host-key check only; no login attempted.")
            return 0
        print(f"Authenticated as {cfg['user']}. {PRODUCT}/: {sorted(x.filename for x in _ls(sftp, PRODUCT))}")
        ms = remote_months(sftp)
        if ms:
            mth, files = ms[-1]
            print(f"Newest month {mth}: " + ", ".join(f"{f.filename} ({f.st_size:,} bytes)" for f in files))
        else:
            print("No product files found.")
        return 0
    except Exception as e:      # noqa: BLE001
        print(f"ERROR: listing failed: {type(e).__name__}: {mask(e)}")
        return 1
    finally:
        if sftp is not None:
            sftp.close()
        t.close()


def _cmd_fetch(a):
    r = fetch(a.workspace, a.month)
    print(json.dumps({k: r.get(k) for k in ("time", "month", "files", "sha256", "rows", "status", "message", "warnings") if k in r}, indent=1))
    return 0 if r["status"] in ("OK", "ALREADY_REGISTERED", "NOT_YET_AVAILABLE") else 1


def _cmd_status(a):
    from . import chargers as CH
    ws = workspace(a.workspace)
    cur = CH.registry(ws)["current"].get("zapmap")
    print(f"Workspace: {ws}")
    print("Current ZapMap registration: " + (f"{cur['original_filename']} ({cur['registered_at']}, sha256 {cur['sha256'][:12]}...)" if cur else "none"))
    s = status_summary(ws)
    for n in s["notes"]:
        print(n)
    if s["warning"]:
        print("WARNING:", s["warning"])
    for r in runs(ws)[-a.last:]:
        print(f"  {r.get('time')}  {r.get('status'):<18} {r.get('month') or '':<8} {r.get('message', '')[:160]}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m data_manager.zapmap_sftp", description="Automated monthly ZapMap SFTP download")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("set-password", "delete-password"):
        p = sub.add_parser(n)
        p.add_argument("--key-passphrase", action="store_true", help="the private key's passphrase instead of the SFTP password")
    p = sub.add_parser("test-connection")
    p.add_argument("--no-auth", action="store_true", help="SSH handshake and host-key check only (no login)")
    p = sub.add_parser("fetch")
    p.add_argument("--month", help="YYYY-MM (default: the newest month on the server)")
    p.add_argument("--workspace", help="default: LCT_MCS_WORKSPACE or lct_sources/")
    p = sub.add_parser("status")
    p.add_argument("--workspace")
    p.add_argument("--last", type=int, default=10)
    a = ap.parse_args(argv)
    return {"set-password": _cmd_set_password, "delete-password": _cmd_delete_password, "test-connection": _cmd_test,
            "fetch": _cmd_fetch, "status": _cmd_status}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())

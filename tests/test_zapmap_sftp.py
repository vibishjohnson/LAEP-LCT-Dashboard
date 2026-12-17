"""Automated ZapMap SFTP download (data_manager.zapmap_sftp): fake SSH/SFTP backend, temporary workspaces, no network."""
import base64
import datetime as dt
import hashlib
import io
import json
import os
import stat
import sys

import pandas as pd
import paramiko
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from data_manager import chargers as CH  # noqa: E402
from data_manager import zapmap_sftp as ZS  # noqa: E402
from data_manager.mcs.geography import Geography  # noqa: E402

SECRET = "Fake-Pw-For-Tests-7f3a"       # a test-only value, never a real credential
PINNED_KEY = b"pinned-host-key-bytes"
OTHER_KEY = b"some-other-host-key"
TODAY = dt.date(2026, 12, 16)
COLS = ["date_start_period", "zapmap_connector_uid", "zapmap_evse_uid", "zapmap_device_uid", "zapmap_location_uid", "connector_power_kw",
        "power_band_name", "postal_code", "zapmap_connector_added_date", "zapmap_location_type"]


def rows(n=4, period="2026-11-01"):
    pcs = ["AB1 1AA", "AB1 1AB", "ZZ1 1ZZ", "XX9 9XX"]
    return [(period, f"c{i}", f"e{i}", f"d{i}", f"l{i}", "7", "1. Slow", pcs[i % 4], "2026-11-05 10:00:00", "On-street") for i in range(n)]


def csv_bytes(rs, cols=COLS):
    b = io.StringIO()
    pd.DataFrame([dict(zip(COLS, r)) for r in rs])[cols].to_csv(b, index=False)
    return b.getvalue().encode()


def path(month, part=0):
    y, m = month.split("-")
    return f"monitor_locations_v1/{y}/{m}/monitor_locations_v1_{y}_{m}_{part:012d}.csv"


# ------------------------------------------------------------------ fake paramiko
class Attr:
    def __init__(self, name, size=None, is_dir=False):
        self.filename, self.st_size = name, size
        self.st_mode = (stat.S_IFDIR | 0o755) if is_dir else (stat.S_IFREG | 0o644)


class FakeKey:
    def __init__(self, data, name="ssh-rsa"):
        self.data, self.name = data, name

    def asbytes(self):
        return self.data

    def get_name(self):
        return self.name


class FakeSFTP:
    def __init__(self, files, fail_after=None):
        self.files, self.opened, self.fail_after = files, [], fail_after

    def listdir_attr(self, p):
        p = p.rstrip("/")
        kids = {}
        for f, data in self.files.items():
            if f.startswith(p + "/"):
                rest = f[len(p) + 1:].split("/")
                kids[rest[0]] = Attr(rest[0], is_dir=True) if len(rest) > 1 else Attr(rest[0], len(data))
        if not kids:
            raise IOError(2, "No such file")
        return list(kids.values())

    def open(self, p, mode="rb"):
        self.opened.append(p)
        data = self.files[p]
        if self.fail_after is not None:
            class Broken(io.BytesIO):
                def read(s, n=-1):
                    if s.tell() >= self.fail_after:
                        raise IOError("connection lost")
                    return super().read(min(n, self.fail_after - s.tell()) if n > 0 else self.fail_after)
            return Broken(data)
        return io.BytesIO(data)

    def close(self):
        pass


class FakeTransport:
    def __init__(self, server):
        self.server, self.auth_calls, self.ok = server, [], False

    def start_client(self, timeout=None):
        pass

    def get_remote_server_key(self):
        return FakeKey(self.server.host_key)

    def auth_password(self, user, pw):
        self.auth_calls.append(("password", user))
        if pw != self.server.password:   # a careless server message that echoes the password: it must be masked
            raise paramiko.AuthenticationException(f"Authentication failed for {user} with {pw}")
        self.ok = True
        return []

    def auth_publickey(self, user, key):
        self.auth_calls.append(("publickey", user))
        self.ok = True
        return []

    def is_authenticated(self):
        return self.ok

    def close(self):
        pass


class FakeServer:
    """Backend for ZS.connect: one transport per run, recorded."""
    def __init__(self, files, host_key=PINNED_KEY, password=SECRET, fail_after=None):
        self.files, self.host_key, self.password, self.fail_after = files, host_key, password, fail_after
        self.transports, self.sftps = [], []

    def open_transport(self, host, port, timeout):
        t = FakeTransport(self)
        self.transports.append(t)
        return t

    def open_sftp(self, t):
        s = FakeSFTP(self.files, self.fail_after)
        self.sftps.append(s)
        return s

    def load_key(self, path, passphrase):
        return object()


class FakeKeyring:
    def __init__(self, store=None):
        self.store = dict(store or {})

    def get_password(self, service, user):
        return self.store.get((service, user))

    def set_password(self, service, user, v):
        self.store[(service, user)] = v


@pytest.fixture
def env(tmp_path, monkeypatch):
    d = tmp_path / "lookups"
    d.mkdir()
    (d / "pc.csv").write_text("postcode,LSOA21CD\nAB1 1AA,L1\nAB1 1AB,L2\nZZ1 1ZZ,L9\n", encoding="utf-8")
    (d / "dno.csv").write_text("LSOA21CD,LAD22CD,LAD22NM,Majority Licence area\nL1,E1,Alpha,EPN\nL2,E2,Beta,SPN\nL9,N1,North,NPG\n", encoding="utf-8")
    (d / "laep.csv").write_text("ID_CODE,NAME,LAEP\nE1,Alpha,LAEP-X\nE2,Beta,\n", encoding="utf-8")
    geo = Geography({"postcode_lsoa": str(d / "pc.csv"), "lsoa_dno": str(d / "dno.csv"), "la_laep": str(d / "laep.csv")})
    from data_manager.mcs import geography
    monkeypatch.setattr(geography, "load", lambda *a, **k: geo)
    kr = FakeKeyring({(ZS.SERVICE, "ukpn"): SECRET})
    monkeypatch.setattr(ZS, "_keyring", lambda: kr)
    monkeypatch.setattr(ZS, "HOST_KEY_SHA256", base64.b64encode(hashlib.sha256(PINNED_KEY).digest()).decode())
    ws = tmp_path / "ws"
    return {"ws": str(ws), "geo": geo, "kr": kr, "cfg": {"host": "sftp.example.invalid", "port": 22, "user": "ukpn", "key_path": None}}


def run(env, server, month=None, today=TODAY, cfg=None):
    return ZS.fetch(env["ws"], month, cfg or env["cfg"], server, today, env["geo"])


def all_text(root):
    out = []
    for d, _, fs in os.walk(root):
        for f in fs:
            out.append(open(os.path.join(d, f), "rb").read().decode("utf-8", "replace"))
    return "\n".join(out)


# ------------------------------------------------------------------ tests
def test_fingerprint_matches_openssh_format():
    k = b"abc"
    assert ZS.fingerprint(k) == base64.b64encode(hashlib.sha256(k).digest()).decode().rstrip("=")
    assert ZS._norm_fp("SHA256:" + ZS.HOST_KEY_SHA256) == ZS.HOST_KEY_SHA256.rstrip("=")


def test_host_key_mismatch_is_refused_before_authentication(env):
    srv = FakeServer({path("2026-11"): csv_bytes(rows())}, host_key=OTHER_KEY)
    r = run(env, srv)
    assert r["status"] == "HOSTKEY_MISMATCH" and "refused" in r["message"]
    assert srv.transports[0].auth_calls == [] and srv.sftps == []
    assert not os.path.exists(os.path.join(env["ws"], "zapmap_sftp", "2026-11"))
    # a non-RSA key with any fingerprint is refused too
    srv2 = FakeServer({}, host_key=PINNED_KEY)
    srv2.open_transport = lambda *a: type("T", (FakeTransport,), {"get_remote_server_key": lambda s: FakeKey(PINNED_KEY, "ssh-ed25519")})(srv2)
    assert run(env, srv2)["status"] == "HOSTKEY_MISMATCH"


def test_no_auth_mode_only_checks_the_host_key(env):
    srv = FakeServer({})
    t, sftp = ZS.connect(env["cfg"], srv, auth=False)
    assert sftp is None and t.auth_calls == []


def test_secrets_never_reach_logs_errors_or_output(env, capsys, monkeypatch):
    srv = FakeServer({path("2026-11"): csv_bytes(rows())}, password="the-server-expects-another")
    r = run(env, srv)
    assert r["status"] == "AUTH_FAILED" and SECRET not in r["message"] and "***" in r["message"]
    monkeypatch.setattr(ZS, "config", lambda env=None: env_cfg)
    env_cfg = env["cfg"]
    monkeypatch.setattr(ZS, "ParamikoBackend", lambda: srv)
    assert ZS.main(["fetch", "--workspace", env["ws"]]) == 1
    assert ZS.main(["test-connection"]) == 1
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err and "AUTH_FAILED" in out.out
    assert SECRET not in all_text(env["ws"])
    assert SECRET not in open(ZS.__file__, encoding="utf-8").read()


def test_missing_credentials_report_auth_failed(env):
    env["kr"].store.clear()
    r = run(env, FakeServer({}))
    assert r["status"] == "AUTH_FAILED" and "set-password" in r["message"]


def test_newest_month_is_selected_and_registered(env):
    files = {path("2026-09"): csv_bytes(rows(period="2026-09-01")), path("2026-10"): csv_bytes(rows(period="2026-10-01")),
             path("2026-11"): csv_bytes(rows(period="2026-11-01")),
             "monitor_locations_v1/2026/12/readme.txt": b"not a product file",          # a folder without product files is skipped
             "monitor_locations_v1/2026/11/other_2026_11_000000000000.csv": b"x"}       # non-matching name ignored
    srv = FakeServer(files)
    r = run(env, srv)
    assert r["status"] == "OK" and r["month"] == "2026-11", r
    assert srv.sftps[0].opened == [path("2026-11")]
    cur = CH.registry(env["ws"])["current"]["zapmap"]
    assert cur["original_filename"] == "ZapMap monitor locations 2026-11 (SFTP)" and cur["reason"] == ZS.REASON
    assert cur["registered_by"] == ZS.REGISTERED_BY and cur["sha256"] == r["sha256"]
    sc = r["profile"]["scope"]
    assert (sc["raw"], sc["in_scope_ukpn"], sc["EPN"], sc["SPN"], sc["LPN"], sc["excluded"]) == (4, 2, 1, 1, 0, 2)
    assert not os.path.exists(os.path.join(env["ws"], "chargers", "candidates"))          # no candidate is built
    log = ZS.runs(env["ws"])
    assert log[-1]["status"] == "OK" and log[-1]["files"] == [os.path.basename(path("2026-11"))] and log[-1]["rows"] == 4


def test_replacement_keeps_previous_and_warns_on_row_change(env):
    run(env, FakeServer({path("2026-10"): csv_bytes(rows(4, "2026-10-01"))}))
    first = CH.registry(env["ws"])["current"]["zapmap"]
    r = run(env, FakeServer({path("2026-10"): csv_bytes(rows(4, "2026-10-01")), path("2026-11"): csv_bytes(rows(8, "2026-11-01"))}))
    assert r["status"] == "OK" and r["month"] == "2026-11"
    reg = CH.registry(env["ws"])
    assert reg["current"]["zapmap"]["replaces"] == first["sha256"] and len(reg["history"]) == 2 and os.path.exists(first["path"])
    assert r["profile"]["row_change"] == 1.0 and any("+100.0%" in w for w in r["warnings"])


def test_already_registered_is_a_quick_no_op_then_not_yet_available(env):
    files = {path("2026-11"): csv_bytes(rows())}
    assert run(env, FakeServer(files))["status"] == "OK"
    srv = FakeServer(files)
    r = run(env, srv, today=dt.date(2026, 12, 20))
    assert r["status"] == "ALREADY_REGISTERED" and srv.sftps[0].opened == []                # nothing downloaded again
    assert len(CH.registry(env["ws"])["history"]) == 1
    r = run(env, FakeServer(files), today=dt.date(2027, 1, 6))                             # 3rd weekday of Jan 2027 is Tue 5th
    assert r["status"] == "NOT_YET_AVAILABLE" and "2026-12" in r["message"]
    assert ZS.next_expected(env["ws"]) == ("2026-12", dt.date(2027, 1, 5))
    r = run(env, FakeServer(files), month="2026-12")
    assert r["status"] == "NOT_YET_AVAILABLE"


def test_schema_mismatch_is_not_registered_and_surfaces_on_status(env):
    bad = csv_bytes(rows(), cols=[c for c in COLS if c != "postal_code"])
    r = run(env, FakeServer({path("2026-11"): bad}))
    assert r["status"] == "SCHEMA_MISMATCH" and "postal_code" in r["message"]
    assert r["schema"]["missing_required"] == ["postal_code"]
    assert "zapmap" not in CH.registry(env["ws"])["current"]
    s = ZS.status_summary(env["ws"], TODAY)
    assert s["warning"].startswith("Automated ZapMap SFTP download SCHEMA_MISMATCH") and "postal_code" in s["warning"]
    assert os.path.exists(os.path.join(env["ws"], "zapmap_sftp", "2026-11", "schema_check.json"))


def test_key_path_inside_repository_is_refused(env):
    cfg = dict(env["cfg"], key_path=os.path.join(ROOT, "tests", "id_rsa_not_here"))
    srv = FakeServer({path("2026-11"): csv_bytes(rows())})
    r = run(env, srv, cfg=cfg)
    assert r["status"] == "AUTH_FAILED" and "inside the repository" in r["message"]
    assert srv.transports[0].auth_calls == []


def test_key_outside_repository_is_used_first(env, tmp_path):
    k = tmp_path / "keys" / "zapmap_key"
    k.parent.mkdir()
    k.write_text("placeholder")
    env["kr"].store.clear()                                                                # no password needed with a key
    srv = FakeServer({path("2026-11"): csv_bytes(rows())})
    r = run(env, srv, cfg=dict(env["cfg"], key_path=str(k)))
    assert r["status"] == "OK" and srv.transports[0].auth_calls == [("publickey", "ukpn")]


def test_download_is_atomic_read_only_and_never_overwrites(env):
    data = csv_bytes(rows())
    r = run(env, FakeServer({path("2026-11"): data}, fail_after=10))                       # connection lost mid-file
    parts = os.path.join(env["ws"], "zapmap_sftp", "2026-11", "parts")
    assert r["status"] == "ERROR" and os.listdir(parts) == []                              # no partial or final file left
    r = run(env, FakeServer({path("2026-11"): data}))
    f = os.path.join(parts, os.path.basename(path("2026-11")))
    assert r["status"] == "OK" and open(f, "rb").read() == data and not os.access(f, os.W_OK)
    tmp = f + ".part-test"
    open(tmp, "wb").write(b"other")
    with pytest.raises(ZS.RunError, match="never overwritten"):
        ZS._publish(tmp, f)
    assert open(f, "rb").read() == data and not os.path.exists(tmp)
    # the server file changing after download is reported; the local copy is kept
    r = run(env, FakeServer({path("2026-11"): data + b"2026-11-01,cx,ex,dx,lx,7,1. Slow,AB1 1AA,2026-11-05,On-street\n"}))
    assert r["status"] == "ERROR" and "differs" in r["message"] and open(f, "rb").read() == data


def test_multiple_parts_are_joined_with_one_header(env):
    a, b = csv_bytes(rows(4)), csv_bytes([(*r[:1], f"x{r[1]}", *r[2:]) for r in rows(4)])
    r = run(env, FakeServer({path("2026-11", 0): a, path("2026-11", 1): b}))
    assert r["status"] == "OK" and len(r["files"]) == 2 and r["rows"] == 8
    combined = pd.read_csv(r["snapshot_file"], dtype=str)
    assert list(combined.columns) == COLS and len(combined) == 8
    assert open(r["snapshot_file"], "rb").read().count(b"date_start_period") == 1


def test_parts_with_different_headers_are_a_schema_mismatch(env):
    a, b = csv_bytes(rows(4)), csv_bytes(rows(4), cols=COLS[:-1])
    r = run(env, FakeServer({path("2026-11", 0): a, path("2026-11", 1): b}))
    assert r["status"] == "SCHEMA_MISMATCH" and "zapmap" not in CH.registry(env["ws"])["current"]


def test_workspace_folder_is_gitignored(env):
    run(env, FakeServer({path("2026-11"): csv_bytes(rows())}))
    assert open(os.path.join(env["ws"], "zapmap_sftp", ".gitignore"), encoding="utf-8").read().splitlines()[-1] == "*"


def test_set_password_uses_getpass_and_never_prints(env, capsys, monkeypatch):
    import getpass
    monkeypatch.setattr(ZS, "config", lambda env=None: {"host": "h", "port": 22, "user": "ukpn", "key_path": None})
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": "Another-Fake-Value-91")
    assert ZS.main(["set-password"]) == 0
    assert env["kr"].store[(ZS.SERVICE, "ukpn")] == "Another-Fake-Value-91"
    assert "Another-Fake-Value-91" not in capsys.readouterr().out


def test_status_summary_reports_last_run_and_next_expected(env):
    s = ZS.status_summary(env["ws"], TODAY)
    assert s["last"] is None and s["next_month"] == "2026-11" and s["next_on"] == "2026-12-03"
    assert ZS.nth_weekday(2027, 2, 3) == dt.date(2027, 2, 3) and ZS.nth_weekday(2026, 8, 3) == dt.date(2026, 8, 5)

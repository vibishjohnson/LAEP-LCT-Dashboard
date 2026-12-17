"""Phase 24: data-driven actuals cutoffs, review-build selection safety and the Data Manager status page (no builds run here)."""
import json
import os

import pandas as pd
import pytest

from data_manager import review_status as RS

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(autouse=True)
def no_real_smmt_store(monkeypatch, tmp_path_factory):
    """Sentinel P3 F2: selection / CLI tests never read the real SMMT candidate stores (status tests pass their own builder)."""
    from tests.test_review_ev_exclusion import NoSmmtCandidates
    stub = NoSmmtCandidates(tmp_path_factory.mktemp("smmt_stub"))
    monkeypatch.setattr(RS, "_smmt_builder", lambda repo: stub)
    return stub


def _files(hp_months, cmp_months, ev_actual="2026-06", smmt_baseline="2026-06", smmt_last="2026-08", hp_meta=None):
    hp = pd.DataFrame({"period": hp_months, "DNO": "EPN", "actual_install_count": [1.0] * len(hp_months)})
    rows = []
    for t in ("Solar PV", "EV Charger", "Heat Pump"):
        rows += [{"period": p, "tech_type": t, "DNO": "EPN", "actual_install_count": 1.0} for p in cmp_months]
    rows.append({"period": "2026-08", "tech_type": "EV", "DNO": "EPN", "actual_install_count": None})
    f = {f"{RS.INT}/metadata.json": json.dumps({"latest_actual_period": ev_actual}).encode(),
         f"{RS.INT}/smmt_nowcast_manifest.json": json.dumps({"baseline_period": smmt_baseline, "latest_nowcast_month": smmt_last}).encode(),
         f"{RS.INT}/hp_actuals_dno.csv": hp.to_csv(index=False).encode(),
         f"{RS.INT}/hp_metadata.json": json.dumps({"latest_actual_period": hp_meta or hp_months[-1]}).encode(),
         f"{RS.OUT}/dashboard_comparison_dno_monthly.csv": pd.DataFrame(rows).to_csv(index=False).encode()}
    return lambda rel: f.get(rel)


def test_cutoffs_come_from_the_data():
    c = RS.detect_cutoffs(_files(["2025-04", "2026-03"], ["2025-04", "2026-03"]))
    assert c == {"ev_actual": "2026-06", "ev_nowcast": "2026-08", "hp_actual": "2026-03", "solar_actual": "2026-03", "chargers_actual": "2026-03"}


def test_new_actual_month_extends_the_cutoff_automatically():
    before = RS.detect_cutoffs(_files(["2025-04", "2026-03"], ["2025-04", "2026-03"]))
    after = RS.detect_cutoffs(_files(["2025-04", "2026-03", "2026-04"], ["2025-04", "2026-03", "2026-04"], ev_actual="2026-09",
                                     smmt_baseline="2026-09", smmt_last="2026-11"))
    assert before["hp_actual"] == "2026-03" and after["hp_actual"] == "2026-04"
    assert after["solar_actual"] == after["chargers_actual"] == "2026-04"
    assert after["ev_actual"] == "2026-09" and after["ev_nowcast"] == "2026-11"


def test_stale_nowcast_is_not_used_as_a_cutoff():
    c = RS.detect_cutoffs(_files(["2026-03"], ["2026-03"], ev_actual="2026-09", smmt_baseline="2026-06"))
    assert c["ev_nowcast"] is None


def test_heat_pump_metadata_disagreement_fails_clearly():
    with pytest.raises(ValueError):
        RS.detect_cutoffs(_files(["2026-03"], ["2026-03"], hp_meta="2026-02"))


def test_live_files_cutoffs():
    read = lambda rel: open(os.path.join(REPO, rel), "rb").read() if os.path.exists(os.path.join(REPO, rel)) else None
    c = RS.detect_cutoffs(read)
    assert c["ev_actual"] and c["hp_actual"]
    assert c["ev_nowcast"] is None or c["ev_nowcast"] >= c["ev_actual"]


def test_build_folder_is_new_and_never_overwritten(tmp_path):
    import datetime as dt
    now = dt.datetime(2026, 10, 23, 12, 0, 0, tzinfo=dt.timezone.utc)
    d = RS.new_build_dir(str(tmp_path), now)
    assert os.path.basename(d) == "dm_20261023T120000Z"
    os.makedirs(d)
    with pytest.raises(RS.SelectionError):
        RS.new_build_dir(str(tmp_path), now)


class _FakeStore:
    def __init__(self, root):
        self.root = root

    def path(self, *p):
        return os.path.join(self.root, *p)


def test_missing_candidates_are_refused(tmp_path):
    st = _FakeStore(str(tmp_path))
    with pytest.raises(RS.SelectionError):
        RS.validate_selection("", "EVCC-x", st, require_current=False)
    with pytest.raises(RS.SelectionError):
        RS.validate_selection("MCSC-does-not-exist", "EVCC-does-not-exist", st, require_current=False)


def test_tampered_or_failed_charger_candidate_is_refused(tmp_path):
    from data_manager.mcs import candidate as CAND
    st = _FakeStore(str(tmp_path))
    # a minimal sealed MCS candidate
    md = tmp_path / "candidates" / "MCSC-T"
    md.mkdir(parents=True)
    (md / "a.csv").write_text("x\n1\n")
    from data_manager.mcs.store import sha256_file
    man = {"candidate_id": "MCSC-T", "created_at": "t", "months": ["2026-03"], "qa": {"passed": 1, "total": 1},
           "files_sha256": {"a.csv": sha256_file(str(md / "a.csv"))}}
    man["seal_sha256"] = CAND._sha_json({k: v for k, v in man.items() if k not in ("created_at", "seal_sha256")})
    (md / "manifest.json").write_text(json.dumps(man))
    cd = tmp_path / "chargers" / "candidates" / "EVCC-T"
    cd.mkdir(parents=True)
    (cd / "b.csv").write_text("y\n2\n")
    cm = {"candidate_id": "EVCC-T", "months": ["2026-03"], "qa": {"passed": 4, "total": 5}, "seal_sha256": "s",
          "files_sha256": {"b.csv": sha256_file(str(cd / "b.csv"))}}
    (cd / "manifest.json").write_text(json.dumps(cm))
    with pytest.raises(RS.SelectionError, match="failed QA"):
        RS.validate_selection("MCSC-T", "EVCC-T", st, require_current=False)
    cm["qa"]["passed"] = 5
    (cd / "manifest.json").write_text(json.dumps(cm))
    # review builds exclude buses and HGVs (2026-12-03): a valid EV body-type split of the C1 release in force is also required
    from data_manager import review_ev_exclusion as EX
    from tests.test_review_ev_exclusion import C1_SHA, CURRENT_VEH, make_split
    sid, _ = make_split(tmp_path / "c1ws")
    import unittest.mock as um
    with um.patch.object(EX, "current_c1_lsoa", lambda: {"release_id": "R-TEST", "path": "x", "sha256": C1_SHA}), \
            um.patch.object(EX, "current_veh0142", lambda registry_root=None: CURRENT_VEH, create=True):
        with pytest.raises(RS.SelectionError, match="choose an EV body-type split"):
            RS.validate_selection("MCSC-T", "EVCC-T", st, require_current=False, c1_workspace=str(tmp_path / "c1ws"))
        assert RS.validate_selection("MCSC-T", "EVCC-T", st, require_current=False, ev_split=sid, c1_workspace=str(tmp_path / "c1ws"))["mcs"]["id"] == "MCSC-T"
        (cd / "b.csv").write_text("y\n3\n")                       # tampered after sealing
        with pytest.raises(RS.SelectionError, match="changed since sealing"):
            RS.validate_selection("MCSC-T", "EVCC-T", st, require_current=False, ev_split=sid, c1_workspace=str(tmp_path / "c1ws"))


def test_build_route_requires_explicit_confirmation():
    from flask import Flask
    from data_manager import review_web
    app = Flask(__name__, template_folder=os.path.join(REPO, "templates"))
    review_web.init_app(app, store=_FakeStore(REPO))
    c = app.test_client()
    r = c.post("/api/review/build", json={"mcs_candidate": "MCSC-a", "charger_candidate": "EVCC-b"})
    assert r.status_code == 400 and not r.get_json()["ok"]
    r = c.post("/api/review/build", json={"mcs_candidate": "MCSC-a", "charger_candidate": "EVCC-b", "confirm_mcs": "MCSC-a",
                                          "confirm_chargers": "EVCC-b", "confirm_review_only": True})
    assert r.status_code == 409 and "not found" in r.get_json()["error"]
    assert c.get("/api/review/build/status").get_json()["state"] == "IDLE"


# ------------------------------------------------------------------ package item 5 (2026-12-02): source table and hash cache
import datetime as dt
import sqlite3
import types


class _FakeGeo:
    sha = {"postcode_lsoa": "p" * 64, "lsoa_dno": "d" * 64, "la_laep": "l" * 64}


def test_hash_cache_hit_miss_and_invalidation(tmp_path):
    from data_manager.mcs.store import sha256_file
    f, cp = tmp_path / "a.csv", str(tmp_path / "ws" / "cache" / "sha256_cache.json")
    f.write_bytes(b"aaaa")
    c1 = RS.HashCache(cp)
    assert c1.sha256(str(f)) == sha256_file(str(f)) and (c1.hits, c1.misses) == (0, 1)
    assert c1.save() and os.path.exists(cp)
    c2 = RS.HashCache(cp)                                        # new request: served from the file
    assert c2.sha256(str(f)) == sha256_file(str(f)) and (c2.hits, c2.misses) == (1, 0)
    assert not c2.save()                                         # nothing changed, nothing written
    h_a = sha256_file(str(f))
    st = os.stat(f)
    f.write_bytes(b"bbbb")                                       # same size, different content and mtime
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000))
    c3 = RS.HashCache(cp)
    h_b = c3.sha256(str(f))
    assert h_b == sha256_file(str(f)) != h_a and (c3.hits, c3.misses) == (0, 1)
    f.write_bytes(b"ccccc")                                      # size change
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000))
    assert c3.sha256(str(f)) == sha256_file(str(f)) != h_b and c3.misses == 2


def test_hash_cache_never_trusts_entries_with_other_size_or_mtime(tmp_path):
    from data_manager.mcs.store import sha256_file
    f, cp = tmp_path / "a.csv", tmp_path / "c.json"
    f.write_bytes(b"real")
    st = os.stat(f)
    k = RS.HashCache.key(str(f))
    for size, mtime in ((st.st_size, st.st_mtime_ns + 1), (st.st_size + 1, st.st_mtime_ns)):
        cp.write_text(json.dumps({"schema": RS.HASH_CACHE_SCHEMA, "entries": {k: {"size": size, "mtime_ns": mtime, "sha256": "0" * 64}}}))
        c = RS.HashCache(str(cp))
        assert c.sha256(str(f)) == sha256_file(str(f)) and c.misses == 1
    cp.write_text(json.dumps({"schema": "other", "entries": {k: {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": "0" * 64}}}))
    assert RS.HashCache(str(cp)).sha256(str(f)) == sha256_file(str(f))
    cp.write_text("not json")
    assert RS.HashCache(str(cp)).sha256(str(f)) == sha256_file(str(f))
    mem = RS.HashCache(None)                                     # memory only: never writes
    mem.sha256(str(f))
    assert not mem.save()


def test_cache_location_is_the_workspace_never_a_protected_tree(tmp_path):
    assert RS.default_cache_path(_FakeStore(str(tmp_path)), REPO) == os.path.join(str(tmp_path), "cache", "sha256_cache.json")
    for tree in ("lct", "project", "templates"):
        assert RS.default_cache_path(_FakeStore(os.path.join(REPO, tree, "ws")), REPO) is None


def test_due_examples():
    d = dt.date(2026, 12, 2)
    assert RS.due("mcs", "2026-11", d)["state"] == "OK" and RS.due("mcs", "2026-10", d)["state"] == "DUE"
    assert RS.due("smmt", "2026-12", dt.date(2027, 1, 15))["state"] == "OK" and RS.due("smmt", "2026-11", dt.date(2027, 1, 15))["state"] == "DUE"
    assert RS.due("dft_veh0135", "2026-09", d)["state"] == "OK" and RS.due("dft_veh0135", "2026-06", d)["state"] == "DUE"
    assert RS.due("dft_veh0135", "2025-12", dt.date(2026, 2, 10))["expected"] == "2025-12"
    assert RS.due("dft_veh0135", "2025-09", dt.date(2026, 2, 10))["state"] == "DUE"
    assert RS.DUE_RULES["lct_register"] == ("AGE_DAYS", 92)
    assert RS.due("lct_register", "2026-09-01", d)["state"] == "OK" and RS.due("lct_register", "2026-08-31", d)["state"] == "DUE"
    assert RS.due("ecr_large", "2025-11-04", d)["state"] == "DUE" and RS.due("ecr_small", "2026-07-01", d)["state"] == "OK"
    assert RS.due("zapmap", None, d)["state"] == "UNKNOWN"


def _repo(tmp_path, lct_fmt="PASCAL"):
    from tests.mcs_fixtures import ecr_file, lct_file_full, lct_row
    repo, ws = tmp_path / "repo", tmp_path / "ws"
    (repo / "lct").mkdir(parents=True)
    lct_file_full(repo / "lct" / "LCT Register.csv", [lct_row("K1", "Heat Pump", "2026-01-05", "5", "kW", "1", "AB1 1AA")], fmt=lct_fmt)
    ecr_file(repo / "lct" / "ecr_large.csv")
    ecr_file(repo / "lct" / "ecr_small.csv")
    (repo / "lct" / "zapmap.csv").write_text("x\n1\n")
    integ = repo / "project" / "output_processed" / "integration"
    integ.mkdir(parents=True)
    (integ / "metadata.json").write_text(json.dumps({"latest_actual_period": "2026-06"}))
    (integ / "hp_actuals_dno.csv").write_text("period,DNO,actual_install_count\n2026-03,EPN,1\n")
    src = ws / "sources" / "S1"
    src.mkdir(parents=True)
    (src / "source.json").write_text(json.dumps({"source_id": "S1", "status": "REGISTERED", "sha256": "s" * 64, "original_filename": "mcs_2026_03.csv",
                                                 "uploaded_at": "2026-04-01T00:00:00Z", "classification": {"months": ["2026-03"], "kind": "MONTHLY_EXTRACT"},
                                                 "profile": {"records_sha256": "r" * 64}}))
    return repo, ws


def _registry(root, quarter, period_end):
    from data_manager.ingestion.config import Settings
    from data_manager.ingestion.registry import Registry
    reg = Registry(Settings(registry_root=str(root)))
    reg.ensure()
    with reg.db() as c:
        c.execute("INSERT INTO versions (label, dataset, period_label, period_end, sha256, original_filename, format, size_bytes, status, path, staged_at) "
                  "VALUES (?, 'VEH0135', ?, ?, ?, 'f.csv', 'csv', 1, 'STAGED', 'p', '2026-10-15T00:00:00Z')",
                  (f"VEH0135-{quarter.replace(' ', '')}-v1", quarter, period_end, ("a" + quarter.replace(" ", "")) * 8))
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")


@pytest.mark.parametrize("fmt", ["PASCAL", "DATABRICKS"])
def test_cached_mcs_fingerprint_equals_candidate_fingerprint(tmp_path, fmt):
    from data_manager.mcs import candidate as CAND
    from data_manager.mcs.store import Store
    repo, ws = _repo(tmp_path, fmt)
    store = Store(root=str(ws), geo=_FakeGeo(), repo_root=str(repo))
    cache = RS.HashCache(str(tmp_path / "c.json"))
    inputs, fp = RS.mcs_current_inputs(store, cache)
    assert fp == CAND.current_inputs(store)[1] and inputs["sources"] and inputs["ecr_large_sha256"]
    assert ("lct_register_adapter" in inputs) == (fmt == "DATABRICKS")
    cache.save()
    warm = RS.HashCache(str(tmp_path / "c.json"))
    assert RS.mcs_current_inputs(store, warm)[1] == fp and warm.misses == 0 and warm.hits > 0


def test_geography_sha_equals_loaded_geography(tmp_path):
    from data_manager.mcs import geography
    from data_manager.mcs.store import Store
    lk = tmp_path / "lookups"
    lk.mkdir()
    (lk / "postcode_lsoa21_lookup_spatial.csv").write_text("postcode,LSOA21CD\nAB1 1AA,L1\n")
    (lk / "LSOA to DNO.csv").write_text("LSOA21CD,Majority Licence area,LAD22CD,LAD22NM\nL1,EPN,E1,A\n")
    (lk / "LA-LAEP lookup.csv").write_text("ID_CODE,LAEP,NAME\nE1,X,A\n")
    store = Store(root=str(tmp_path / "ws"), repo_root=str(tmp_path))
    assert RS.geography_sha(store, RS.HashCache()) == geography.Geography(geography.default_paths(str(tmp_path))).sha


def _status(tmp_path, **kw):
    from data_manager.mcs.store import Store
    from data_manager.smmt_candidate_builder import SMmtCandidateBuilder
    repo, ws = _repo(tmp_path)
    _registry(tmp_path / "c1reg", "2026 Q2", "2026-06-30")
    _registry(tmp_path / "dftreg", "2026 Q3", "2026-09-30")
    store = Store(root=str(ws), geo=_FakeGeo(), repo_root=str(repo))
    b = SMmtCandidateBuilder(str(repo), db_path=str(tmp_path / "no_smmt.db"))
    args = dict(repo=str(repo), store=store, today=dt.date(2026, 12, 2), smmt_builder=b, c1_registry_root=str(tmp_path / "c1reg"),
                dft_registry_root=str(tmp_path / "dftreg"), **kw)
    return RS.status(**args), args, ws


def test_source_table_lists_every_source_with_fallback_warning_and_mismatch(tmp_path):
    s, args, ws = _status(tmp_path)
    src = {r["key"]: r for r in s["sources"]}
    assert list(src) == ["lct_register", "mcs", "zapmap", "dft_veh0135", "smmt", "ecr_large", "ecr_small"]
    for r in src.values():
        assert {"name", "where", "file", "registration", "vintage", "latest", "sha256", "due", "stale_candidates"} <= set(r)
        assert r["due"]["state"] in ("OK", "DUE", "UNKNOWN") and r["due"]["rule"]
    lct = src["lct_register"]
    assert lct["registration"].startswith("FALLBACK") and "fallback" in lct["warning"] and "/lct-register" in lct["warning"]
    assert lct["where"] == [{"label": "LCT REGISTER", "href": "/lct-register"}] and len(lct["sha256"]) == 64
    assert any(w == lct["warning"] for w in s["warnings"])
    assert src["zapmap"]["registration"].startswith("FALLBACK") and src["zapmap"]["warning"]
    assert src["mcs"]["latest"] == "2026-03" and src["mcs"]["due"]["state"] == "DUE" and "mcs_2026_03.csv" in src["mcs"]["file"]
    dft = src["dft_veh0135"]
    assert dft["latest"] == "2026 Q2" and "differ" in dft["warning"] and "2026 Q3" in dft["warning"]
    assert dft["due"]["state"] == "OK"                           # 2026 Q3 is staged (the last completed quarter at 2026-12-02)
    assert src["smmt"]["latest"] is None and src["smmt"]["due"]["state"] == "UNKNOWN"
    assert src["ecr_large"]["vintage"] == "2025-04-12" and "used by MCS candidate (large only)" in src["ecr_large"]["used_by"]
    assert "not used (small)" in src["ecr_small"]["used_by"] and "methodology deferred" in src["ecr_small"]["used_by"]
    assert src["ecr_large"]["due"]["state"] == "DUE"
    assert [r["where"] for r in s["rows"] if r["source"] == "LCT Register export"] == ["/lct-register"]
    # the hash cache is written in the workspace only, and the next load hashes nothing
    assert s["hash_cache"]["saved"] and s["hash_cache"]["path"] == str(ws / "cache" / "sha256_cache.json") and s["hash_cache"]["misses"] > 0
    s2 = RS.status(**args)
    assert s2["hash_cache"]["misses"] == 0 and s2["hash_cache"]["hits"] > 0 and not s2["hash_cache"]["saved"]
    assert [r["sha256"] for r in s2["sources"]] == [r["sha256"] for r in s["sources"]]
    # a changed LCT Register is re-hashed and makes the candidates built from the old copy stale
    p = args["repo"] + "/lct/LCT Register.csv"
    with open(p, "a", encoding="utf-8") as f:
        f.write("\n")
    s3 = RS.status(**args)
    assert s3["hash_cache"]["misses"] >= 1 and {r["key"]: r for r in s3["sources"]}["lct_register"]["sha256"] != lct["sha256"]


def test_data_status_uses_the_lct_register_profile_of_the_current_adapter(tmp_path, monkeypatch):
    """2026-12-07: a registration profiled by an older adapter (vintage blank: 'Z' stamps were not parsed) is recomputed in the
    background into the workspace cache; /data-status then shows the vintage without a re-upload. sources.json is not rewritten."""
    from data_manager import chargers as CH
    from data_manager import lct_register as LR
    from data_manager.mcs import geography
    from data_manager.mcs.geography import Geography
    from tests.mcs_fixtures import lct_file_full
    from tests.test_chargers import _null_rows
    lk = tmp_path / "lk"
    lk.mkdir()
    (lk / "pc.csv").write_text("postcode,LSOA21CD\nAB1 1AA,L1\nZZ1 1ZZ,L9\n", encoding="utf-8")
    (lk / "dno.csv").write_text("LSOA21CD,LAD22CD,LAD22NM,Majority Licence area\nL1,E1,Alpha,EPN\nL9,N1,North,NPG\n", encoding="utf-8")
    (lk / "laep.csv").write_text("ID_CODE,NAME,LAEP\nE1,Alpha,LAEP-X\n", encoding="utf-8")
    geo = Geography({"postcode_lsoa": str(lk / "pc.csv"), "lsoa_dno": str(lk / "dno.csv"), "la_laep": str(lk / "laep.csv")})
    monkeypatch.setattr(geography, "load", lambda *a, **k: geo)
    _, args, ws = _status(tmp_path, cache_path=False)
    CH.register_source(str(ws), lct_file_full(tmp_path / "db.csv", _null_rows(), "DATABRICKS"), "lct_register", "DFES 2027 lct register.csv", "reviewer")
    regp = ws / "chargers" / "sources.json"
    reg = json.loads(regp.read_text(encoding="utf-8"))
    rec = reg["current"]["lct_register"]
    rec["profile"] = {**rec["profile"], "adapter": "lct-register-adapter/1", "vintage": ""}
    rec["summary"]["vintage"] = ""
    regp.write_text(json.dumps(reg), encoding="utf-8")
    before = regp.read_bytes()
    lct = {r["key"]: r for r in RS.status(**args)["sources"]}["lct_register"]
    assert lct["vintage"] is None and any("being recomputed" in n for n in lct["notes"])
    assert LR.wait_for_refresh(60)
    lct = {r["key"]: r for r in RS.status(**args)["sources"]}["lct_register"]
    assert lct["vintage"] == "2026-11-23" and lct["latest"] == "2026-11" and any("recomputed with " + LR.ADAPTER_VERSION in n for n in lct["notes"])
    assert any("no usable installation date" in n for n in lct["notes"])
    assert regp.read_bytes() == before and os.path.exists(LR.profile_cache_path(str(ws), rec["sha256"]))


def test_stale_candidates_are_attributed_to_their_source(tmp_path):
    _, args, ws = _status(tmp_path, cache_path=False)
    d = ws / "chargers" / "candidates" / "EVCC-T"
    d.mkdir(parents=True)
    (d / "b.csv").write_text("y\n")
    from data_manager.mcs.store import sha256_file
    zap_sha = sha256_file(args["repo"] + "/lct/zapmap.csv")
    (d / "manifest.json").write_text(json.dumps({"candidate_id": "EVCC-T", "created_at": "t", "months": ["2026-03"], "qa": {"passed": 1, "total": 1},
                                                 "files_sha256": {"b.csv": sha256_file(str(d / "b.csv"))}, "geography_lookups": _FakeGeo.sha,
                                                 "lct_register": {"sha256": "old", "vintage": "2026-01-02"},
                                                 "zapmap": {"sha256": zap_sha, "latest_added": "2026-01-31", "snapshot_period": "2026-01-01"}}))
    s = RS.status(**args)
    src = {r["key"]: r for r in s["sources"]}
    assert src["lct_register"]["stale_candidates"] == ["EVCC-T"] and src["zapmap"]["stale_candidates"] == []
    assert src["zapmap"]["vintage"] == "snapshot 2026-01-01, latest listing 2026-01-31" and src["zapmap"]["latest"] == "2026-01"
    assert s["hash_cache"]["path"] is None and not s["hash_cache"]["saved"]
    assert not (ws / "cache").exists()


def test_data_status_page_renders_sources_and_fallback_warning(tmp_path, monkeypatch):
    from flask import Flask
    from data_manager import review_web
    from data_manager.mcs.store import Store
    from data_manager.smmt_candidate_builder import SMmtCandidateBuilder
    repo, ws = _repo(tmp_path)
    monkeypatch.setenv("LCT_C1_WORKSPACE", str(tmp_path / "c1ws"))           # isolated C1 and DfT stores (none present)
    monkeypatch.setenv("LCT_SOURCE_REGISTRY", str(tmp_path / "dftreg"))
    app = Flask(__name__, template_folder=os.path.join(REPO, "templates"))
    review_web.init_app(app, store=Store(root=str(ws), geo=_FakeGeo(), repo_root=str(repo)))
    app.extensions["lct_smmt"] = types.SimpleNamespace(builder=SMmtCandidateBuilder(str(repo), db_path=str(tmp_path / "none.db")))
    app.config["LCT_HASH_CACHE"] = str(tmp_path / "page_cache.json")
    r = app.test_client().get("/data-status")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    for text in ("LCT Register export", "MCS monthly files", "ZapMap public charge-point snapshot", "DfT VEH0135", "SMMT monthly EV registrations",
                 "ECR large", "ECR small", "FALLBACK (not registered)", "WARNING", 'href="/lct-register"', ">LCT REGISTER</a>"):
        assert text in html, text
    assert os.path.exists(tmp_path / "page_cache.json") and not (ws / "cache").exists()
    assert not (tmp_path / "c1ws").exists() and not (tmp_path / "dftreg").exists()


def test_base_nav_links_resolve_to_routes():
    import re
    html = open(os.path.join(REPO, "templates", "base.html"), encoding="utf-8").read()
    links = re.findall(r'<li><a href="([^"]+)">', html)
    assert "/lct-register" in links and links.index("/lct-register") == links.index("/mcs-sources") - 1
    import app_data_manager
    adapter = app_data_manager.app.url_map.bind("localhost")
    for href in links:
        endpoint, _ = adapter.match(href, method="GET")
        assert endpoint, href


# ------------------------------------------------------------------ Sentinel follow-up fixes (2026-12-02)
def _sealed_mcs(ws, cid, created, fingerprint, qa=(28, 28), warnings=()):
    from data_manager.mcs import candidate as CAND
    from data_manager.mcs.store import sha256_file
    d = ws / "candidates" / cid
    d.mkdir(parents=True)
    (d / "a.csv").write_text("x\n1\n")
    man = {"candidate_id": cid, "created_at": created, "months": ["2026-03"], "qa": {"passed": qa[0], "total": qa[1]},
           "input_fingerprint": fingerprint, "inputs": {}, "lct_register": {"latest_modified": "2026-01-05"},
           "warnings": list(warnings), "files_sha256": {"a.csv": sha256_file(str(d / "a.csv"))}}
    man["seal_sha256"] = CAND._sha_json({k: v for k, v in man.items() if k not in ("created_at", "seal_sha256")})
    (d / "manifest.json").write_text(json.dumps(man))


def _sealed_charger(ws, cid, lct_sha, zap_sha, registration_warning=None, method="current", created="2026-12-02T10:00:00Z"):
    from data_manager import chargers as CH
    from data_manager.mcs.store import sha256_file
    d = ws / "chargers" / "candidates" / cid
    d.mkdir(parents=True)
    (d / "b.csv").write_text("y\n2\n")
    lct = {"sha256": lct_sha, "vintage": "2026-01-05"}
    if registration_warning:
        lct["registration"] = {"state": "FALLBACK", "warning": registration_warning}
    man = {"candidate_id": cid, "created_at": created, "months": ["2026-03"], "qa": {"passed": 5, "total": 5},
           "seal_sha256": "s", "files_sha256": {"b.csv": sha256_file(str(d / "b.csv"))}, "geography_lookups": _FakeGeo.sha,
           "lct_register": lct, "zapmap": {"sha256": zap_sha, "latest_added": "2026-01-31", "snapshot_period": "2026-01-01"}}
    if method:                                  # method=None: a candidate sealed before manifests recorded it (evcc-method/1)
        man["method"] = CH.METHOD_VERSION if method == "current" else method
    (d / "manifest.json").write_text(json.dumps(man))


def _cli_workspace(tmp_path):
    """Workspace whose charger sources are registered temp files (so no repo file is hashed) and an EVCC built from them."""
    from data_manager.mcs.store import sha256_file
    ws, src = tmp_path / "ws", tmp_path / "src"
    src.mkdir()
    (src / "lct.csv").write_text("l\n1\n")
    (src / "zap.csv").write_text("z\n1\n")
    (ws / "chargers").mkdir(parents=True)
    (ws / "chargers" / "sources.json").write_text(json.dumps({"current": {"lct_register": {"path": str(src / "lct.csv")},
                                                                         "zapmap": {"path": str(src / "zap.csv")}}, "history": []}))
    _sealed_charger(ws, "EVCC-T", sha256_file(str(src / "lct.csv")), sha256_file(str(src / "zap.csv")))
    return ws


@pytest.fixture
def cli(tmp_path, monkeypatch):
    """review_build.main with the current MCS fingerprint fixed to 'now', a valid EV body-type split of a fixed 'current' C1
    release, and build() recorded instead of run."""
    from data_manager import review_build as RB
    from data_manager import review_ev_exclusion as EX
    from data_manager.mcs import candidate as CAND
    from tests.test_review_ev_exclusion import C1_SHA, CURRENT_VEH, make_split
    ws = _cli_workspace(tmp_path)
    monkeypatch.setattr(CAND, "current_inputs", lambda store, **kw: ({}, "now", None))
    monkeypatch.setattr(EX, "current_c1_lsoa", lambda: {"release_id": "R-TEST", "path": "x", "sha256": C1_SHA})
    monkeypatch.setattr(EX, "current_veh0142", lambda registry_root=None: CURRENT_VEH, raising=False)
    make_split(tmp_path / "c1ws")
    built = []
    monkeypatch.setattr(RB, "build", lambda out, m, c, w, v=None, **kw: built.append((m, c, w)) or
                        {"built_at": "t", "output": {}, "mcs_candidate": {"id": m}, "charger_candidate": {"id": c}, "ev_bodytype": {}})
    run = lambda *ids: RB.main(["--out", str(tmp_path / "out"), "--workspace", str(ws), "--c1-workspace", str(tmp_path / "c1ws"), *ids])
    return types.SimpleNamespace(ws=ws, run=run, built=built)


def test_review_build_cli_has_no_hard_coded_candidate_default():
    from data_manager import review_build as RB
    src = open(RB.__file__, encoding="utf-8").read()
    assert "MCSC-2024-04-2026-03-1cdf909bb4" not in src


def test_review_build_cli_refuses_stale_or_unknown_explicit_ids(cli, capsys):
    _sealed_mcs(cli.ws, "MCSC-2024-04-2026-03-1cdf909bb4", "2026-10-22T12:12:54Z", "old")
    with pytest.raises(SystemExit) as e:
        cli.run("--mcs-candidate", "MCSC-2024-04-2026-03-1cdf909bb4", "--charger-candidate", "EVCC-T")
    err = capsys.readouterr().err
    assert e.value.code == 2 and "refused" in err and "is stale" in err and "current sources or method version" in err
    with pytest.raises(SystemExit) as e:
        cli.run("--mcs-candidate", "MCSC-nope", "--charger-candidate", "EVCC-T")
    assert e.value.code == 2 and "not found" in capsys.readouterr().err
    _sealed_mcs(cli.ws, "MCSC-NOW", "2026-12-02T14:00:00Z", "now")
    with pytest.raises(SystemExit) as e:
        cli.run("--mcs-candidate", "MCSC-NOW", "--charger-candidate", "EVCC-nope")
    assert e.value.code == 2 and "not found" in capsys.readouterr().err
    assert cli.built == []


def test_review_build_cli_defaults_to_newest_current_candidates(cli, capsys):
    with pytest.raises(SystemExit) as e:                        # nothing current: refused, nothing built
        cli.run()
    assert e.value.code == 2 and "no current MCS candidate" in capsys.readouterr().err
    _sealed_mcs(cli.ws, "MCSC-OLDER-CURRENT", "2026-12-01T00:00:00Z", "now")
    _sealed_mcs(cli.ws, "MCSC-NEWER-STALE", "2026-12-02T00:00:00Z", "old")
    _sealed_mcs(cli.ws, "MCSC-NEWEST-FAILED-QA", "2026-12-02T01:00:00Z", "now", qa=(27, 28))
    cli.run()
    assert cli.built == [("MCSC-OLDER-CURRENT", "EVCC-T", str(cli.ws))]
    cli.run("--mcs-candidate", "MCSC-OLDER-CURRENT")              # an explicit id with the other defaulted
    assert cli.built[-1][:2] == ("MCSC-OLDER-CURRENT", "EVCC-T")


def test_charger_candidate_built_with_an_older_method_version_is_refused_and_shown_stale(cli, capsys, tmp_path):
    """Approved 2026-12-08: a charger candidate built with an older charger method (no 'method' in the manifest = evcc-method/1,
    e.g. EVCC-2025-04-2026-11-d988beaad4) is stale even when its LCT Register / ZapMap files are current: newest_current skips
    it, validate_selection refuses it and /data-status shows it stale with the reason."""
    from data_manager import chargers as CH
    from data_manager.mcs.store import Store, sha256_file
    src = tmp_path / "src"
    shas = (sha256_file(str(src / "lct.csv")), sha256_file(str(src / "zap.csv")))
    _sealed_charger(cli.ws, "EVCC-OLD-METHOD", *shas, method=None, created="2026-12-03T00:00:00Z")     # newer than EVCC-T
    _sealed_charger(cli.ws, "EVCC-OTHER-METHOD", *shas, method="evcc-method/1", created="2026-12-04T00:00:00Z")
    _sealed_mcs(cli.ws, "MCSC-NOW", "2026-12-02T14:00:00Z", "now")
    store = Store(root=str(cli.ws), geo=_FakeGeo(), repo_root=str(tmp_path))
    assert RS.newest_current(store, str(tmp_path))[1] == "EVCC-T"
    assert RS.charger_method_stale({"method": CH.METHOD_VERSION}) is None
    assert "built with an older method version (evcc-method/1; current " + CH.METHOD_VERSION + ")" in RS.charger_method_stale({})
    for cid in ("EVCC-OLD-METHOD", "EVCC-OTHER-METHOD"):
        with pytest.raises(SystemExit) as e:
            cli.run("--mcs-candidate", "MCSC-NOW", "--charger-candidate", cid)
        err = capsys.readouterr().err
        assert e.value.code == 2 and "built with an older method version" in err, err
    cli.run()                                                    # defaults skip the old-method candidates
    assert cli.built == [("MCSC-NOW", "EVCC-T", str(cli.ws))]
    # the status page: the old-method candidate is stale with its reason, the current one is current
    repo, ws = _repo(tmp_path / "page")
    zap = sha256_file(str(repo / "lct" / "zapmap.csv")); lct = sha256_file(str(repo / "lct" / "LCT Register.csv"))
    _sealed_charger(ws, "EVCC-OLD", lct, zap, method=None, created="2026-12-03T00:00:00Z")
    _sealed_charger(ws, "EVCC-NEW", lct, zap, created="2026-12-01T00:00:00Z")
    from data_manager.smmt_candidate_builder import SMmtCandidateBuilder
    s = RS.status(repo=str(repo), store=Store(root=str(ws), geo=_FakeGeo(), repo_root=str(repo)), today=dt.date(2026, 12, 8),
                  cache_path=False, smmt_builder=SMmtCandidateBuilder(str(repo), db_path=str(tmp_path / "none.db")),
                  c1_registry_root=str(tmp_path / "c1reg"), dft_registry_root=str(tmp_path / "dftreg"))
    cc = {c["id"]: c for c in s["candidates"]["chargers"]}
    assert not cc["EVCC-OLD"]["current"] and "built with an older method version" in cc["EVCC-OLD"]["stale_reason"]
    assert cc["EVCC-NEW"]["current"] and cc["EVCC-NEW"]["stale_reason"] is None
    assert any(w.startswith("newest charger candidate EVCC-OLD is stale: built with an older method version") for w in s["warnings"])
    from flask import Flask
    from data_manager import review_web
    import re
    app = Flask(__name__, template_folder=os.path.join(REPO, "templates"))
    review_web.init_app(app, store=Store(root=str(ws), geo=_FakeGeo(), repo_root=str(repo)))
    app.extensions["lct_smmt"] = types.SimpleNamespace(builder=SMmtCandidateBuilder(str(repo), db_path=str(tmp_path / "none.db")))
    app.config["LCT_HASH_CACHE"] = str(tmp_path / "page_cache.json")
    html = app.test_client().get("/data-status").get_data(as_text=True)
    row = re.search(r"<tr><td>EVCC-OLD</td>.*?</tr>", html, re.S).group(0)
    assert ">stale<" in row and "built with an older method version" in row


def test_mcs_candidates_are_covered_by_outputs_version_in_the_fingerprint(tmp_path, monkeypatch):
    """MCS candidates need no separate method check: OUTPUTS_VERSION (and the matching method) are in method_spec, so the input
    fingerprint the gate compares changes with them."""
    from data_manager.mcs import candidate as CAND
    spec = CAND.method_spec()
    assert spec["outputs"] == CAND.OUTPUTS_VERSION and spec["matching"] and "mcs_import_in_policy_matching" in spec["rules"]
    before = CAND.method_sha256()
    monkeypatch.setattr(CAND, "OUTPUTS_VERSION", "20b.3")
    assert CAND.method_sha256() != before


def test_candidate_warnings_are_shown_next_to_qa(tmp_path, monkeypatch):
    from flask import Flask
    from data_manager import review_web
    from data_manager.mcs.store import Store, sha256_file
    from data_manager.smmt_candidate_builder import SMmtCandidateBuilder
    repo, ws = _repo(tmp_path)
    w_fb = "No LCT Register is registered in the Data Manager: using the fallback file X."
    w_mi = "LCT Register MCS_IMPORT rows (PascalCase Initiate_Request): 5.1% not confirmed as MCS (reported)"
    _sealed_mcs(ws, "MCSC-W", "2026-12-02T14:15:15Z", "fp", warnings=[w_fb, w_mi])
    _sealed_charger(ws, "EVCC-W", sha256_file(str(repo / "lct" / "LCT Register.csv")), sha256_file(str(repo / "lct" / "zapmap.csv")),
                    registration_warning="charger fallback register warning")
    store = Store(root=str(ws), geo=_FakeGeo(), repo_root=str(repo))
    s = RS.status(repo=str(repo), store=store, today=dt.date(2026, 12, 2), cache_path=False,
                  smmt_builder=SMmtCandidateBuilder(str(repo), db_path=str(tmp_path / "none.db")),
                  c1_registry_root=str(tmp_path / "c1reg"), dft_registry_root=str(tmp_path / "dftreg"))
    assert s["candidates"]["mcs"][0]["warnings"] == [w_fb, w_mi] and s["candidates"]["mcs"][0]["qa"] == "28/28"
    assert s["candidates"]["chargers"][0]["warnings"] == ["charger fallback register warning"]
    assert any("does not match the current sources or method version" in w for w in s["warnings"])
    monkeypatch.setenv("LCT_C1_WORKSPACE", str(tmp_path / "c1ws"))
    monkeypatch.setenv("LCT_SOURCE_REGISTRY", str(tmp_path / "dftreg2"))
    app = Flask(__name__, template_folder=os.path.join(REPO, "templates"))
    review_web.init_app(app, store=store)
    app.extensions["lct_smmt"] = types.SimpleNamespace(builder=SMmtCandidateBuilder(str(repo), db_path=str(tmp_path / "none.db")))
    app.config["LCT_HASH_CACHE"] = str(tmp_path / "page_cache.json")
    html = app.test_client().get("/data-status").get_data(as_text=True)
    import re
    rows = {cid: re.search(rf"<tr><td>{cid}</td>.*?</tr>", html, re.S).group(0) for cid in ("MCSC-W", "EVCC-W")}
    assert "28/28" in rows["MCSC-W"] and "2 WARNINGS" in rows["MCSC-W"] and w_fb in rows["MCSC-W"] and "5.1% not confirmed" in rows["MCSC-W"]
    assert "5/5" in rows["EVCC-W"] and "1 WARNING<" in rows["EVCC-W"] and "charger fallback register warning" in rows["EVCC-W"]
    assert "Candidates not built from this copy" in html and "built from an older copy" not in html


def _wal_db(d):
    """A WAL database whose newest row lives only in the -wal file, held open by a writer (as the running app would)."""
    d.mkdir(parents=True, exist_ok=True)
    w = sqlite3.connect(str(d / "registry.db"))
    w.execute("PRAGMA journal_mode=WAL")
    w.execute("PRAGMA wal_autocheckpoint=0")
    w.execute("CREATE TABLE versions (id INTEGER PRIMARY KEY, label, dataset, period_label, period_end, sha256, status, staged_at)")
    w.commit()
    w.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    w.execute("INSERT INTO versions (label, dataset, period_label, period_end, sha256, status, staged_at) "
              "VALUES ('VEH0135-2026Q3-v1', 'VEH0135', '2026 Q3', '2026-09-30', 'h', 'STAGED', 't')")
    w.commit()
    assert os.path.getsize(d / "registry.db-wal") > 0
    return w


def _listing(d):
    return {p.name: (p.stat().st_size, p.stat().st_mtime_ns, p.read_bytes()) for p in d.iterdir()}


def test_sqlite_status_read_leaves_no_side_files(tmp_path):
    import shutil
    live = tmp_path / "live"
    w = _wal_db(live)
    try:
        before = _listing(live)
        assert RS.staged_veh0135(str(live))["quarter"] == "2026 Q3"          # the row only in the -wal is read
        assert _listing(live) == before                                      # nothing created or touched (bytes, size, mtime)
        # a copied store with a non-empty -wal but no -shm (writer gone): reading must not create a -shm next to it
        copy = tmp_path / "copy"
        copy.mkdir()
        for n in ("registry.db", "registry.db-wal"):
            shutil.copyfile(live / n, copy / n)
    finally:
        w.close()
    before = _listing(copy)
    assert RS.staged_veh0135(str(copy))["quarter"] == "2026 Q3"
    assert _listing(copy) == before and sorted(before) == ["registry.db", "registry.db-wal"]
    # empty -wal (checkpointed): still no side files
    (copy / "registry.db-wal").write_bytes(b"")
    shutil.copyfile(live / "registry.db", copy / "registry.db")
    before = _listing(copy)
    RS.staged_veh0135(str(copy))
    assert _listing(copy) == before

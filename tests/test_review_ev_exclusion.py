"""
Review builds only: EV actuals exclude buses and HGVs (approved 2026-12-03; decision D1 - review builds only).
data_manager/review_ev_exclusion.py, its use in review_status.validate_selection and the review_build CLI.

Synthetic EV body-type splits and EV files in temporary folders; the guard fixture proves dashboard.html and
project/output_processed/** are byte-identical afterwards. Run from the repository root with temporary stores:
  $env:PYTHONDONTWRITEBYTECODE=1; $env:LCT_SOURCE_REGISTRY=...; $env:LCT_MCS_WORKSPACE=...; $env:LCT_C1_WORKSPACE=...
  python -m pytest tests/test_review_ev_exclusion.py -q -p no:cacheprovider
"""
import hashlib
import io
import json
import os

import pandas as pd
import pytest

from data_manager import ev_bodytype as EB
from data_manager import review_ev_exclusion as EX

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INT = EX.INT
PERIODS = ["2026-03", "2026-06"]
BODY = ["Buses", "Cars", "HGV", "Motorcycles", "Other", "UNALLOCATED", "Vans"]
LAS = {"E07000001": ("EPN", "LAEP1"), "E09000001": ("LPN", "LAEP2"), "E06000001": ("SPN", None)}
C1_SHA = "c" * 64
V_SHA = "7" * 64          # VEH0142 input of the synthetic splits (the "current" VEH0142 unless a test says otherwise)
CURRENT_VEH = {"source": "FALLBACK", "path": "ev/VEH0142.csv", "sha256": V_SHA, "label": None, "quarter": None}
STAGED_VEH = {"source": "STAGED", "path": "canonical.csv", "sha256": "8" * 64, "label": "VEH0142-2026Q2-v1", "version_id": 1, "quarter": "2026 Q2"}


@pytest.fixture(autouse=True)
def current_veh0142(monkeypatch):
    """The VEH0142 the split builder would resolve now: the synthetic splits' own input unless a test changes it."""
    monkeypatch.setattr(EX, "current_veh0142", lambda registry_root=None: CURRENT_VEH, raising=False)


class NoSmmtCandidates:
    """Stub SMMT nowcast candidate store (Sentinel P3 F2): a temporary root whose latest actual is 2026-06 and no candidates, so
    the default SMMT selection of validate_selection / the review_build CLI is the live nowcast files and the real SMMT stores
    (project/dft_staging/smmt_candidates, the Data Manager database) are never read."""

    def __init__(self, root):
        self.root = str(root)
        self.candidates_dir = os.path.join(self.root, "smmt_candidates")
        integ = os.path.join(self.root, *INT.split("/"))
        os.makedirs(integ, exist_ok=True)
        with open(os.path.join(integ, "metadata.json"), "w", encoding="utf-8") as f:
            json.dump({"latest_actual_period": "2026-06"}, f)

    def smmt_entries(self):
        return []

    def list_candidates(self):
        return []

    def inputs(self, hasher=None):
        return {"fingerprint": "stub"}


@pytest.fixture(autouse=True)
def no_real_smmt_store(monkeypatch, tmp_path_factory):
    """Sentinel P3 F2: review_status never builds the real SMMT candidate builder in these tests."""
    from data_manager import review_status as RS
    stub = NoSmmtCandidates(tmp_path_factory.mktemp("smmt_stub"))
    monkeypatch.setattr(RS, "_smmt_builder", lambda repo: stub)
    return stub


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _tree(root):
    return {os.path.relpath(os.path.join(d, f), root): _sha(open(os.path.join(d, f), "rb").read()) for d, _, fs in os.walk(root) for f in fs}


@pytest.fixture(scope="module", autouse=True)
def live_untouched():
    """dashboard.html and every file under project/output_processed (incl. integration/) are byte-identical afterwards."""
    before = (_sha(open(os.path.join(REPO, "dashboard.html"), "rb").read()), _tree(os.path.join(REPO, "project", "output_processed")))
    yield
    assert (_sha(open(os.path.join(REPO, "dashboard.html"), "rb").read()), _tree(os.path.join(REPO, "project", "output_processed"))) == before


# ------------------------------------------------------------------ synthetic data
def _count(la, period, fuel, body):
    """Deterministic body-type counts; buses and HGVs non-zero so the subtraction is visible."""
    base = {"E07000001": 1000, "E09000001": 2000, "E06000001": 500}[la] + (100 if period == "2026-06" else 0) + (7 if fuel == "PHEV" else 0)
    return {"Cars": base, "Vans": base // 10, "Buses": 11 + len(la) % 3 + (fuel == "PHEV"), "HGV": 3 + (period == "2026-06"),
            "Motorcycles": 2, "Other": 1, "UNALLOCATED": 5 if la == "E06000001" else 0}[body]


def _split_frames():
    la = pd.DataFrame([{"period": p, "LAD22CD": l, "LAD22NM": f"name {l}", "Fuel": f, "BodyType": b, "ev_count": _count(l, p, f, b),
                        "shares_period": p, "carried_forward": False}
                       for p in PERIODS for l in LAS for f in EX.FUELS for b in BODY])
    dno = la.assign(DNO=la.LAD22CD.map(lambda l: LAS[l][0])).groupby(["period", "DNO", "Fuel", "BodyType"], as_index=False).ev_count.sum()
    dno = pd.concat([dno, dno.groupby(["period", "Fuel", "BodyType"], as_index=False).ev_count.sum().assign(DNO="UKPN")], ignore_index=True)
    dno = dno.assign(shares_period=dno.period, carried_forward=False)[["period", "DNO", "Fuel", "BodyType", "ev_count", "shares_period", "carried_forward"]]
    lp = la.assign(LAEP=la.LAD22CD.map(lambda l: LAS[l][1])).dropna(subset=["LAEP"])
    lp = lp.groupby(["period", "LAEP", "Fuel", "BodyType"], as_index=False).ev_count.sum().assign(shares_period=lambda d: d.period, carried_forward=False)
    return {"dno": dno, "la": la, "laep": lp}


def make_split(c1_ws, c1_sha=C1_SHA, qa_ok=True, tweak=None, sid="EVBT-202606-0123456789ab", created="2026-12-03T09:00:00Z", veh_sha=V_SHA):
    """A sealed split folder as data_manager.ev_bodytype writes it (manifest seal, file hashes, QA)."""
    d = os.path.join(str(c1_ws), EB.SUBDIR, sid)
    os.makedirs(d)
    fr = _split_frames()
    if tweak:
        tweak(fr)
    files = {}
    for k, f in fr.items():
        p = os.path.join(d, EB.OUTPUT_FILES[k])
        f.to_csv(p, index=False, lineterminator="\n")
        files[EB.OUTPUT_FILES[k]] = EB.sha256_file(p)
    m = {"schema": EB.SCHEMA, "split_id": sid, "created_at": created,
         "inputs": {"c1_lsoa": {"path": "x", "sha256": c1_sha}, "veh0142": {"path": "ev/VEH0142.csv", "sha256": veh_sha}},
         "veh0142": {"source": "FALLBACK", "sha256": veh_sha, "latest_quarter": "2026 Q1"},
         "c1_release": {"release_id": "R-TEST"}, "qa": {"passed": 9 if qa_ok else 8, "failed": 0 if qa_ok else 1, "total": 9, "all_passed": qa_ok},
         "files_sha256": files, "periods": PERIODS}
    m["seal_sha256"] = EB.seal(m)
    with open(os.path.join(d, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(m, f)
    return sid, d


def live_files(baseline="2026-06", latest="2026-06", nowcast_months=("2026-07", "2026-08")):
    """Live-format EV files (CRLF-free, as written by the release tools) whose totals equal the synthetic split."""
    fr = _split_frames()
    tot = {k: f.groupby([c for c in f.columns if c not in ("BodyType", "ev_count", "shares_period", "carried_forward", "LAD22NM")],
                        as_index=False).ev_count.sum() for k, f in fr.items()}
    d = tot["dno"][tot["dno"].DNO != "UKPN"]
    dno = pd.DataFrame({"period": d.period, "tech_type": "EV", "DNO": d.DNO, "EV_Type": d.Fuel, "install_count": d.ev_count, "total_kw": "0.0"})
    la = pd.DataFrame({"period": tot["la"].period, "LAD22CD": tot["la"].LAD22CD, "LAD22NM": tot["la"].LAD22CD.map(lambda l: f"name, {l}"),
                       "EV_Type": tot["la"].Fuel, "value": tot["la"].ev_count, "tech_type": "EV", "observation_source": "ACTUAL", "forecast_source": ""})
    lp = pd.DataFrame({"period": tot["laep"].period, "LAEP": tot["laep"].LAEP, "EV_Type": tot["laep"].Fuel, "value": tot["laep"].ev_count,
                       "tech_type": "EV", "observation_source": "ACTUAL"})
    files = {f"{INT}/ev_actuals_dno.csv": dno, f"{INT}/ev_actuals_la.csv": la, f"{INT}/ev_actuals_laep.csv": lp}
    out = {k: v.to_csv(index=False, lineterminator="\n").encode() for k, v in files.items()}
    last = {k: v[v.period == baseline] for k, v in files.items()}
    nc = {}
    for lvl, geo in (("dno", "DNO"), ("la", "LAD22CD"), ("laep", "LAEP")):
        b = last[f"{INT}/ev_actuals_{lvl}.csv"]
        val = "install_count" if lvl == "dno" else "value"
        rows = []
        for i, m in enumerate(nowcast_months):
            for _, r in b.iterrows():
                rows.append({geo: r[geo], "value": int(r[val]) + 50 * (i + 1), "EV_Type": r["EV_Type"], "forecast_source": "SMMT_NOWCAST", "period": m,
                             "anchor_date": f"{baseline}-30"})
        nc[f"smmt_nowcast_{lvl}.csv"] = pd.DataFrame(rows).to_csv(index=False, lineterminator="\n").encode()
    out.update({f"{INT}/{n}": b for n, b in nc.items()})
    out[EX.SMMT_MANIFEST] = (json.dumps({"candidate_id": "SMMT-T", "baseline_period": baseline, "nowcast_months": list(nowcast_months),
                                         "latest_nowcast_month": nowcast_months[-1], "files": {n: _sha(b) for n, b in nc.items()}}, indent=1) + "\n").encode()
    out[EX.METADATA] = json.dumps({"latest_actual_period": latest}).encode()
    out[f"{INT}/monthly_forecast_dno.csv"] = b"DNO,value,EV_Type,forecast_source,period\nEPN,1.0,BEV,DFES,2026-06\n"
    out[f"{INT}/hp_actuals_dno.csv"] = b"period,DNO,actual_install_count\n2026-03,EPN,5\n"
    return out


def _bh(lvl, period, geo, fuel):
    fr = _split_frames()[lvl]
    g = EX.LEVELS[lvl][0]
    x = fr[(fr.period == period) & (fr[g] == geo) & (fr.Fuel == fuel) & fr.BodyType.isin(["Buses", "HGV"])]
    return int(x.ev_count.sum())


# ------------------------------------------------------------------ arithmetic
def test_actuals_are_live_minus_buses_and_hgv_at_every_level(tmp_path):
    sid, d = make_split(tmp_path)
    files = live_files()
    new, rep = EX.apply(files, d, EB.load(str(tmp_path), sid))
    for lvl, (geo, fn, col, _) in EX.LEVELS.items():
        live = pd.read_csv(io.BytesIO(files[f"{INT}/{fn}"]), dtype=str, keep_default_na=False)
        emb = pd.read_csv(io.BytesIO(new[f"{INT}/{fn}"]), dtype=str, keep_default_na=False)
        assert list(live.columns) == list(emb.columns) and len(live) == len(emb)
        other = [c for c in live.columns if c != col]
        assert live[other].equals(emb[other])                                 # every other field (incl. quoted names) unchanged
        for (_, a), (_, b) in zip(live.iterrows(), emb.iterrows()):
            x = _bh(lvl, a["period"], a[geo], a["EV_Type"])
            assert x > 0 and int(b[col]) == int(a[col]) - x                 # review = live - (buses + HGV)
    # UKPN 2026-06 BEV: live total minus the split's UKPN buses + HGV
    dno = pd.read_csv(io.BytesIO(new[f"{INT}/ev_actuals_dno.csv"]))
    sp = _split_frames()["dno"]
    uk = sp[(sp.DNO == "UKPN") & (sp.period == "2026-06") & (sp.Fuel == "BEV")]
    assert dno[(dno.period == "2026-06") & (dno.EV_Type == "BEV")].install_count.sum() == uk.ev_count.sum() - uk[uk.BodyType.isin(["Buses", "HGV"])].ev_count.sum()
    assert rep["levels"]["la"]["keys_reconciled"] == len(PERIODS) * len(LAS) * 2


def test_non_ev_and_forecast_files_untouched(tmp_path):
    sid, d = make_split(tmp_path)
    files = live_files()
    new, _ = EX.apply(files, d)
    changed = {k for k in files if new[k] != files[k]}
    assert changed <= set(EX.adjusted_files())
    for k in (f"{INT}/monthly_forecast_dno.csv", f"{INT}/hp_actuals_dno.csv", EX.METADATA):
        assert new[k] is files[k]


def test_nowcast_held_flat_at_the_latest_actual(tmp_path):
    sid, d = make_split(tmp_path)
    files = live_files()
    new, rep = EX.apply(files, d, EB.load(str(tmp_path), sid))
    assert rep["nowcast"]["state"] == "adjusted" and rep["nowcast"]["baseline_period"] == "2026-06"
    for lvl, (geo, _, _, fn) in EX.LEVELS.items():
        live = pd.read_csv(io.BytesIO(files[f"{INT}/{fn}"]), dtype={geo: str})
        emb = pd.read_csv(io.BytesIO(new[f"{INT}/{fn}"]), dtype={geo: str})
        for (_, a), (_, b) in zip(live.iterrows(), emb.iterrows()):
            assert b.value == a.value - _bh(lvl, "2026-06", a[geo], a.EV_Type)     # the same amount for 2026-07 and 2026-08
    man = json.loads(new[EX.SMMT_MANIFEST])
    assert all(man["files"][n] == _sha(new[f"{INT}/{n}"]) for n in ("smmt_nowcast_dno.csv", "smmt_nowcast_la.csv", "smmt_nowcast_laep.csv"))
    assert man["review_build_adjustment"]["split_id"] == sid and man["review_build_adjustment"]["note"] == EX.NOTE
    assert man["baseline_period"] == "2026-06" and man["nowcast_months"] == ["2026-07", "2026-08"]


def test_nowcast_not_shown_is_left_unchanged(tmp_path):
    sid, d = make_split(tmp_path)
    files = live_files(baseline="2026-03", latest="2026-06")                 # stale: the page does not show it
    new, rep = EX.apply(files, d)
    assert rep["nowcast"]["state"].startswith("not shown")
    for n in ("smmt_nowcast_dno.csv", "smmt_nowcast_la.csv", "smmt_nowcast_laep.csv", "smmt_nowcast_manifest.json"):
        assert new[f"{INT}/{n}"] == files[f"{INT}/{n}"]
    assert new[f"{INT}/ev_actuals_dno.csv"] != files[f"{INT}/ev_actuals_dno.csv"]


def test_split_totals_must_equal_live_c1_values(tmp_path):
    def bump(fr):
        fr["la"].loc[fr["la"].index[0], "ev_count"] += 1
    sid, d = make_split(tmp_path, tweak=bump)
    with pytest.raises(EX.ExclusionError, match="differ from the live C1 values"):
        EX.apply(live_files(), d)


def test_split_keys_must_match_live_keys(tmp_path):
    def drop(fr):
        fr["laep"] = fr["laep"][fr["laep"].LAEP != "LAEP2"]
    sid, d = make_split(tmp_path, tweak=drop)
    with pytest.raises(EX.ExclusionError, match="different period"):
        EX.apply(live_files(), d)


# ------------------------------------------------------------------ split validation
def test_validate_split_refuses_missing_failed_tampered_and_stale(tmp_path):
    ws = tmp_path / "c1ws"
    with pytest.raises(EX.ExclusionError, match="choose an EV body-type split"):
        EX.validate_split(None, str(ws))
    with pytest.raises(EX.ExclusionError, match="not found"):
        EX.validate_split("EVBT-202606-ffffffffffff", str(ws))
    sid, d = make_split(ws)
    assert EX.validate_split(sid, str(ws), C1_SHA)["split_id"] == sid
    with pytest.raises(EX.ExclusionError, match="is stale"):
        EX.validate_split(sid, str(ws), "d" * 64)
    bad, _ = make_split(ws, qa_ok=False, sid="EVBT-202606-00000000000f")
    with pytest.raises(EX.ExclusionError, match="failed QA"):
        EX.validate_split(bad, str(ws), C1_SHA)
    p = os.path.join(d, EB.OUTPUT_FILES["dno"])
    os.chmod(p, 0o666)
    with open(p, "a") as f:
        f.write("2026-06,EPN,BEV,Cars,1,2026-06,False\n")
    with pytest.raises(EX.ExclusionError, match="changed since sealing"):
        EX.validate_split(sid, str(ws), C1_SHA)
    m = json.load(open(os.path.join(d, "manifest.json")))
    m["qa"]["all_passed"] = True
    m["c1_release"] = "edited"
    json.dump(m, open(os.path.join(d, "manifest.json"), "w"))
    with pytest.raises(EX.ExclusionError, match="not sealed"):
        EX.validate_split(sid, str(ws), C1_SHA)


def test_newest_valid_skips_stale_and_failed(tmp_path):
    ws = tmp_path / "c1ws"
    make_split(ws, sid="EVBT-202606-000000000001", created="2026-12-01T00:00:00Z")
    make_split(ws, sid="EVBT-202606-000000000002", created="2026-12-02T00:00:00Z", c1_sha="e" * 64)      # newer but stale
    make_split(ws, sid="EVBT-202606-000000000003", created="2026-12-03T00:00:00Z", qa_ok=False)         # newest, failed QA
    assert EX.newest_valid(str(ws), C1_SHA) == "EVBT-202606-000000000001"
    assert EX.newest_valid(str(ws), "f" * 64) is None


# ------------------------------------------------------------------ 2026-12-07: a split is current only for the VEH0142 the builder resolves now
def test_split_is_stale_when_a_newer_veh0142_is_staged(tmp_path, monkeypatch):
    from data_manager import review_status as RS
    from tests.test_review_status import _FakeStore, _sealed_charger, _sealed_mcs
    ws = tmp_path / "c1ws"
    sid, _ = make_split(ws)
    assert EX.validate_split(sid, str(ws), C1_SHA, CURRENT_VEH)["split_id"] == sid
    with pytest.raises(EX.ExclusionError, match="stale – newer VEH0142 staged, rebuild split") as e:
        EX.validate_split(sid, str(ws), C1_SHA, STAGED_VEH)
    assert "VEH0142-2026Q2-v1" in str(e.value) and "/c1-refresh" in str(e.value)
    with pytest.raises(EX.ExclusionError, match="VEH0142 input changed"):          # any other difference is stale too
        EX.check_current(EX.validate_split(sid, str(ws)), C1_SHA, {**CURRENT_VEH, "sha256": "9" * 64})
    assert EX.newest_valid(str(ws), C1_SHA, STAGED_VEH) is None and EX.newest_valid(str(ws), C1_SHA, CURRENT_VEH) == sid
    # /data-status and validate_selection use the VEH0142 the builder would resolve now
    monkeypatch.setattr(EX, "current_c1_lsoa", lambda: {"release_id": "R-TEST", "path": "x", "sha256": C1_SHA})
    rows, err = RS.ev_splits(str(ws))
    assert err is None and rows[0]["valid"] and rows[0]["current"]
    monkeypatch.setattr(EX, "current_veh0142", lambda registry_root=None: STAGED_VEH)
    rows, err = RS.ev_splits(str(ws))
    assert (rows[0]["valid"], rows[0]["current"], rows[0]["intact"]) == (False, False, True)
    assert "stale – newer VEH0142 staged, rebuild split" in rows[0]["problem"]
    st = _FakeStore(str(tmp_path / "ws"))
    _sealed_mcs(tmp_path / "ws", "MCSC-T", "2026-12-02T00:00:00Z", "fp")
    _sealed_charger(tmp_path / "ws", "EVCC-T", "a", "b")
    with pytest.raises(RS.SelectionError, match="newer VEH0142 staged"):
        RS.validate_selection("MCSC-T", "EVCC-T", st, require_current=False, ev_split=sid, c1_workspace=str(ws))
    assert RS.newest_valid_split(str(ws)) is None
    monkeypatch.setattr(EX, "current_veh0142", lambda registry_root=None: (_ for _ in ()).throw(OSError("store unreadable")))
    with pytest.raises(RS.SelectionError, match="current VEH0142"):              # unresolvable: refused, never assumed current
        RS.validate_selection("MCSC-T", "EVCC-T", st, require_current=False, ev_split=sid, c1_workspace=str(ws))
    rows, err = RS.ev_splits(str(ws))
    assert not rows[0]["valid"] and "VEH0142" in err


def test_split_built_from_fallback_is_stale_once_veh0142_is_staged_in_the_dft_store(tmp_path, monkeypatch):
    """End to end with the real resolver (ev_bodytype.resolve_veh0142) and a temporary DfT store."""
    from data_manager.ingestion.config import Settings
    from data_manager.ingestion.registry import Registry, now, sha256_file
    monkeypatch.undo()                                                            # the real EX.current_veh0142
    root = str(tmp_path / "reg")
    monkeypatch.setenv("LCT_SOURCE_REGISTRY", root)
    cur = EX.current_veh0142()
    assert cur["source"] in ("FALLBACK", "PRODUCTION") and cur["sha256"] == sha256_file(os.path.join(REPO, "ev", "VEH0142.csv"))
    ws = tmp_path / "c1ws"
    sid, _ = make_split(ws, veh_sha=cur["sha256"])
    assert EX.validate_split(sid, str(ws), C1_SHA, EX.current_veh0142())["split_id"] == sid
    reg = Registry(Settings(registry_root=root))
    reg.ensure()
    rel = "versions/VEH0142/2026_Q2/VEH0142-2026Q2-v1"
    d = reg.path(rel)
    os.makedirs(d)
    for n, txt in (("original.ods", "ods-bytes"), ("canonical.csv", "Units,BodyType\n")):
        open(os.path.join(d, n), "w").write(txt)
    with reg.db() as c:
        vid = c.execute("INSERT INTO versions (label, dataset, period_label, period_end, sha256, original_filename, format, size_bytes, "
                        "rows, status, path, staged_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        ("VEH0142-2026Q2-v1", "VEH0142", "2026 Q2", "2026-06-30", sha256_file(os.path.join(d, "original.ods")),
                         "veh0142.ods", "ods", 9, 1, "STAGED", rel, now())).lastrowid
    json.dump({"version_id": vid, "files": {n: {"sha256": sha256_file(os.path.join(d, n))} for n in ("original.ods", "canonical.csv")}},
              open(os.path.join(d, "manifest.json"), "w"))
    with reg.db() as c:
        c.execute("UPDATE versions SET manifest_sha256=? WHERE id=?", (sha256_file(os.path.join(d, "manifest.json")), vid))
    with pytest.raises(EX.ExclusionError, match="stale – newer VEH0142 staged, rebuild split.*VEH0142-2026Q2-v1"):
        EX.validate_split(sid, str(ws), C1_SHA, EX.current_veh0142())


# ------------------------------------------------------------------ review_status / review_build integration
def test_validate_selection_requires_a_current_valid_split(tmp_path, monkeypatch):
    from data_manager import review_status as RS
    from tests.test_review_status import _FakeStore, _sealed_charger, _sealed_mcs
    st = _FakeStore(str(tmp_path / "ws"))
    _sealed_mcs(tmp_path / "ws", "MCSC-T", "2026-12-02T00:00:00Z", "fp")
    _sealed_charger(tmp_path / "ws", "EVCC-T", "a", "b")
    ws = tmp_path / "c1ws"
    monkeypatch.setattr(EX, "current_c1_lsoa", lambda: {"release_id": "R-TEST", "path": "x", "sha256": C1_SHA})
    with pytest.raises(RS.SelectionError, match="choose an EV body-type split"):
        RS.validate_selection("MCSC-T", "EVCC-T", st, require_current=False, c1_workspace=str(ws))
    sid, _ = make_split(ws)
    sel = RS.validate_selection("MCSC-T", "EVCC-T", st, require_current=False, ev_split=sid, c1_workspace=str(ws))
    assert sel["ev_bodytype"]["id"] == sid and len(sel["ev_bodytype"]["seal"]) == 64
    stale, _ = make_split(ws, sid="EVBT-202606-00000000000a", c1_sha="d" * 64)
    with pytest.raises(RS.SelectionError, match="is stale"):         # the split's currency is always checked
        RS.validate_selection("MCSC-T", "EVCC-T", st, require_current=False, ev_split=stale, c1_workspace=str(ws))
    monkeypatch.setattr(EX, "current_c1_lsoa", lambda: (_ for _ in ()).throw(ValueError("no verified current C1 release")))
    with pytest.raises(RS.SelectionError, match="C1 release in force"):
        RS.validate_selection("MCSC-T", "EVCC-T", st, require_current=False, ev_split=sid, c1_workspace=str(ws))


def test_build_refuses_without_a_split(tmp_path):
    from data_manager import review_build as RB
    with pytest.raises(RB.BuildError, match="EV body-type split"):
        RB.build(str(tmp_path / "out"), "MCSC-x", "EVCC-x", workspace=str(tmp_path), ev_split=None)


def test_review_page_reads_ev_only_from_the_adjusted_integration_files():
    from data_manager import review_build as RB
    guard = [n for o, n in RB.PAGE_REPLACEMENTS if "evIntegrationLoaded" in o and "EV Vehicles" in o]
    assert len(guard) == 1 and "evIntegrationLoaded" not in guard[0]                     # no fall-back to the comparison-file EV rows
    assert any("filteredData = []" in n and "EV Vehicles" in n for _, n in RB.PAGE_REPLACEMENTS)   # LSOA: no EV values
    assert "__REVIEW_META.ev_exclusion" in RB.REVIEW_JS and "EV equals" not in RB.SELFTEST_JS
    assert EX.NOTE == ("EV actuals exclude buses and HGVs (DfT VEH0142 body-type split of the C1 release); "
                       "forecasts are DFES/NESO as published.")


def test_cli_takes_an_ev_split_and_refuses_a_stale_one(tmp_path, monkeypatch, capsys):
    from data_manager import review_build as RB
    from data_manager.mcs import candidate as CAND
    from tests.test_review_status import _cli_workspace, _sealed_mcs
    ws = _cli_workspace(tmp_path)
    _sealed_mcs(ws, "MCSC-NOW", "2026-12-02T14:00:00Z", "now")
    c1ws = tmp_path / "c1ws"
    good, _ = make_split(c1ws, created="2026-12-01T00:00:00Z")
    stale, _ = make_split(c1ws, sid="EVBT-202606-00000000000b", c1_sha="d" * 64, created="2026-12-02T00:00:00Z")
    monkeypatch.setattr(CAND, "current_inputs", lambda store, **kw: ({}, "now", None))
    monkeypatch.setattr(EX, "current_c1_lsoa", lambda: {"release_id": "R-TEST", "path": "x", "sha256": C1_SHA})
    built = []
    monkeypatch.setattr(RB, "build", lambda out, m, c, w, v=None, **kw: built.append((m, c, kw.get("ev_split"))) or
                        {"built_at": "t", "output": {}, "mcs_candidate": {"id": m}, "charger_candidate": {"id": c}, "ev_bodytype": {"split_id": kw.get("ev_split")}})
    run = lambda *a: RB.main(["--out", str(tmp_path / "out"), "--workspace", str(ws), "--c1-workspace", str(c1ws), *a])
    with pytest.raises(SystemExit) as e:
        run("--ev-split", stale)
    assert e.value.code == 2 and "is stale" in capsys.readouterr().err and built == []
    run()                                                                       # default: the newest VALID split (the stale one is newer)
    assert built == [("MCSC-NOW", "EVCC-T", good)]
    run("--ev-split", good)
    assert built[-1][2] == good


# ------------------------------------------------------------------ Sentinel follow-up (2026-12-03): anchor, source, comparison rows, web, QA text
def test_dfes_anchor_sums_dfes_rows_only():
    files = live_files()
    files[f"{INT}/monthly_forecast_dno.csv"] = (b"DNO,value,EV_Type,forecast_source,period\nEPN,100.0,BEV,DFES,2025-03\nLPN,50.0,PHEV,DFES,2025-03\n"
                                                b"EPN,999.0,BEV,NESO,2025-03\nEPN,7.0,BEV,DFES,2025-06\n")
    a = EX.dfes_anchor(files)
    assert a["UKPN Total"] == {"Total": 150.0, "BEV": 100.0, "PHEV": 50.0} and a["EPN"]["Total"] == 100.0 and a["SPN"]["Total"] == 0.0


def test_comparison_ev_rows_dropped_and_non_ev_rows_byte_identical():
    data = ('period,tech_type,DNO,LAD22NM,actual_install_count\r\n2025-03,EV,EPN,"a, b",1\r\n2025-04,Heat Pump,EPN,"c, d",2\r\n'
            '2025-04,EV,LPN,x,3\r\n2025-04,Solar PV,SPN,y,4\r\n').encode()
    out, n = EX.drop_ev_rows(data)
    assert n == 2 and out == b'period,tech_type,DNO,LAD22NM,actual_install_count\r\n2025-04,Heat Pump,EPN,"c, d",2\r\n2025-04,Solar PV,SPN,y,4\r\n'
    assert EX.non_ev_digest(out) == EX.non_ev_digest(data)


def test_split_qa_summary_and_source_text(tmp_path):
    sid, d = make_split(tmp_path)
    os.chmod(d, 0o777)
    pd.DataFrame({"check": list("abcdefghijklmn"), "status": ["PASS"] * 12 + ["INFO"] * 2, "detail": ""}).to_csv(os.path.join(d, "qa.csv"), index=False)
    assert EX.qa_summary(d) == "12 passed, 0 failed, 2 info"
    fb = EX.source_text({"split_id": sid, "veh0142": {"source": "FALLBACK", "sha256": "ab" * 32, "latest_quarter": "2026 Q1"}, "carried_forward_periods": ["2026-06"]})
    assert "fallback file ev/VEH0142.csv" in fb and "latest VEH0142 quarter 2026 Q1" in fb and "carried-forward shares: 2026-06" in fb
    stg = EX.source_text({"split_id": sid, "veh0142": {"source": "STAGED", "version_id": 7, "label": "VEH0142 2026 Q2", "latest_quarter": "2026 Q2"}})
    assert "staged VEH0142 version 7 (VEH0142 2026 Q2)" in stg and "carried-forward shares: none" in stg
    prod = EX.source_text({"split_id": sid, "veh0142": {"source": "PRODUCTION", "sha256": "cd" * 32, "latest_quarter": "2026 Q1"}})
    assert "production file ev/VEH0142.csv" in prod and "no newer version staged" in prod and "fallback" not in prod


def test_network_starting_point_is_the_dfes_value_as_published():
    """User decision 2026-12-03: the Network 31 March 2025 starting point is not reduced (page code untouched)."""
    from data_manager import review_build as RB
    line = "return { source: 'dfes', value: row ? row.dfes_monthly_benchmark : null };"
    assert not any(line in o for o, _ in RB.PAGE_REPLACEMENTS) and not any("source: 'actual'" in o for o, _ in RB.PAGE_REPLACEMENTS)
    assert "reviewEvAnchorCut" not in RB.REVIEW_JS and "anchor_cut" not in RB.REVIEW_JS + RB.SELFTEST_JS
    assert "EVX.anchor_dfes" in RB.SELFTEST_JS and not hasattr(EX, "anchor_cut")
    assert EX.ANCHOR_NOTE.startswith("The 31 March 2025 starting point is the DFES opening stock as published.")
    assert open(os.path.join(REPO, "dashboard.html"), encoding="utf-8").read().count(line) == 1


def test_web_build_route_accepts_a_valid_split_and_refuses_missing_or_stale(tmp_path, monkeypatch):
    import types
    from flask import Flask
    from data_manager import review_status as RS, review_web
    from data_manager.mcs import candidate as CAND
    from tests.test_review_status import _FakeStore, _cli_workspace, _sealed_mcs
    ws = _cli_workspace(tmp_path)
    _sealed_mcs(ws, "MCSC-NOW", "2026-12-02T14:00:00Z", "now")
    c1ws = tmp_path / "c1ws"
    good, _ = make_split(c1ws)
    stale, _ = make_split(c1ws, sid="EVBT-202606-00000000000c", c1_sha="d" * 64)
    monkeypatch.setattr(CAND, "current_inputs", lambda store, **kw: ({}, "now", None))
    monkeypatch.setattr(EX, "current_c1_lsoa", lambda: {"release_id": "R-TEST", "path": "x", "sha256": C1_SHA})
    calls = []
    monkeypatch.setattr(RS, "build_review", lambda m, c, store, **kw: calls.append((m, c, kw.get("ev_split"), kw.get("c1_workspace"))) or
                        {"out_dir": "x", "data_qa_failed": [], "data_qa": "1/1"})
    app = Flask(__name__, template_folder=os.path.join(REPO, "templates"))
    review_web.init_app(app, store=_FakeStore(str(ws)))
    app.extensions["lct_c1"] = types.SimpleNamespace(ws=types.SimpleNamespace(root=str(c1ws)))
    c = app.test_client()
    body = {"mcs_candidate": "MCSC-NOW", "charger_candidate": "EVCC-T", "confirm_mcs": "MCSC-NOW", "confirm_chargers": "EVCC-T", "confirm_review_only": True}
    r = c.post("/api/review/build", json=body)
    assert r.status_code == 409 and "choose an EV body-type split" in r.get_json()["error"]
    r = c.post("/api/review/build", json={**body, "ev_split": stale})
    assert r.status_code == 409 and "is stale" in r.get_json()["error"]
    r = c.post("/api/review/build", json={**body, "ev_split": "EVBT-202606-ffffffffffff"})
    assert r.status_code == 409 and "not found" in r.get_json()["error"]
    assert calls == []
    r = c.post("/api/review/build?wait=1", json={**body, "ev_split": good})
    assert r.status_code == 202 and r.get_json()["ok"]
    assert calls == [("MCSC-NOW", "EVCC-T", good, str(c1ws))]
    assert c.get("/api/review/build/status").get_json()["state"] == "BUILT_AND_DATA_QA_PASSED"

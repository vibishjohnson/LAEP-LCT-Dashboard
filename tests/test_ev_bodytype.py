"""
EV body-type split (data only): C1 LSOA totals x VEH0142 LA body-type shares (data_manager/ev_bodytype.py).

Synthetic fixtures in a temporary workspace; the guard fixture proves dashboard.html and project/output_processed are not
changed. Run from the repository root with temporary stores:
  $env:PYTHONDONTWRITEBYTECODE=1; $env:LCT_SOURCE_REGISTRY=...; $env:LCT_MCS_WORKSPACE=...; $env:LCT_C1_WORKSPACE=...
  python -m pytest tests/test_ev_bodytype.py -q -p no:cacheprovider
"""
import hashlib
import importlib.util
import json
import os
import sqlite3
import time

import numpy as np
import pandas as pd
import pytest

from data_manager import ev_bodytype as EB

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
A, B, C = "E07000001", "E09000001", "E06000001"     # C has no VEH0142 rows -> UNALLOCATED
LSOAS = {"L1": ("EPN", A, "LAEP1"), "L2": ("EPN", A, "LAEP1"), "L3": ("LPN", B, "LAEP2"), "L4": ("SPN", C, None)}
PERIODS = ["2025-12", "2026-03", "2026-06"]


def _sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def _tree(root):
    return {os.path.relpath(os.path.join(d, f), root): _sha(os.path.join(d, f)) for d, _, fs in os.walk(root) for f in fs}


@pytest.fixture(scope="module", autouse=True)
def dashboard_untouched():
    """dashboard.html and every file under project/output_processed (incl. integration/) are byte-identical afterwards."""
    before = (_sha(os.path.join(REPO, "dashboard.html")), _tree(os.path.join(REPO, "project", "output_processed")))
    yield
    assert (_sha(os.path.join(REPO, "dashboard.html")), _tree(os.path.join(REPO, "project", "output_processed"))) == before


def _script01():
    spec = importlib.util.spec_from_file_location("ev01", os.path.join(REPO, "scripts", "01_ev_processing.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


# ------------------------------------------------------------------ fixtures
def _veh0142_rows():
    """(BodyType, Fuel, Keepership, code, 2026 Q1, 2025 Q4)."""
    r = []
    for code in (A, "E10000001", "E12000006", "[z]"):        # county / region / unknown rows carry very different mixes
        far = code != A
        r += [("Cars", "Battery electric", "Total", code, 1 if far else 90, 50),
              ("Light goods vehicles", "Battery electric", "Total", code, 999 if far else 7, 50),
              ("Motorcycles", "Battery electric", "Total", code, 0 if far else 3, 0),
              ("Total", "Battery electric", "Total", code, 1000 if far else 100, 100),
              ("Cars", "Plug-in hybrid electric (petrol)", "Total", code, 40, 10),
              ("Light goods vehicles", "Plug-in hybrid electric (petrol)", "Total", code, 5, 10),
              ("Cars", "Plug-in hybrid electric (diesel)", "Total", code, 4, 0),
              ("Light goods vehicles", "Plug-in hybrid electric (diesel)", "Total", code, 1, 0),
              ("Cars", "Range extended electric", "Total", code, 500, 500),     # not BEV / PHEV
              ("Light goods vehicles", "Battery electric", "Company", code, 5000, 5000),   # keepership other than Total
              ("Cars", "Total", "Total", code, 1234, 1234)]
    r += [("Cars", "Battery electric", "Total", B, 1, 1), ("Light goods vehicles", "Battery electric", "Total", B, 1, 1),
          ("Motorcycles", "Battery electric", "Total", B, 1, 1),
          ("Cars", "Plug-in hybrid electric (petrol)", "Total", B, 10, "[x]")]     # B PHEV 2025 Q4: zero total -> UNALLOCATED
    return r


def write_inputs(root, veh_extra=()):
    os.makedirs(root, exist_ok=True)
    rows = _veh0142_rows() + list(veh_extra)
    veh = pd.DataFrame([{"Units": "Number", "BodyType": b, "Fuel": f, "Keepership": k, "ONS Sort": str(i), "ONS Code": c,
                         "ONS Geography": c, "2026 Q1": str(q1), "2025 Q4": str(q4)} for i, (b, f, k, c, q1, q4) in enumerate(rows)])
    veh.to_csv(os.path.join(root, "VEH0142.csv"), index=False)
    look = [{"LSOA21CD": l, "LSOA21NM": l, "LAD22CD": lad, "LAD22NM": f"name {lad}", "Majority Licence area": d}
            for l, (d, lad, _) in LSOAS.items()] + [{"LSOA21CD": "L9", "LSOA21NM": "L9", "LAD22CD": "W06000001", "LAD22NM": "x",
                                                     "Majority Licence area": None}]
    pd.DataFrame(look).to_csv(os.path.join(root, "LSOA to DNO.csv"), index=False)
    pd.DataFrame([{"LSOA21CD": l, "LAEP": laep} for l, (_, _, laep) in LSOAS.items()]).to_csv(os.path.join(root, "geo.csv"), index=False)
    rng = np.random.default_rng(7)
    c1 = pd.DataFrame([{"methodology_id": "C1_DYNAMIC_PRIVATE_EV", "period": p, "LSOA21CD": l, "DNO": d, "LAD22CD": lad,
                        "LAD22NM": f"name {lad}", "EV_Type": f, "final_estimated_stock": int(rng.integers(0, 250))}
                       for p in PERIODS for l, (d, lad, _) in LSOAS.items() for f in ("BEV", "PHEV")])
    c1.loc[(c1.LSOA21CD == "L1") & (c1.EV_Type == "BEV") & (c1.period == "2026-03"), "final_estimated_stock"] = 10
    c1.to_csv(os.path.join(root, "c1.csv"), index=False)
    act = os.path.join(root, "actuals")
    os.makedirs(act, exist_ok=True)
    x = c1.assign(LAEP=c1.LSOA21CD.map({l: v[2] for l, v in LSOAS.items()}))
    d = x.groupby(["period", "DNO", "EV_Type"], as_index=False).final_estimated_stock.sum().rename(columns={"final_estimated_stock": "install_count"})
    d.insert(1, "tech_type", "EV")
    d["total_kw"] = 0.0
    d.to_csv(os.path.join(act, "ev_actuals_dno.csv"), index=False)
    x.groupby(["period", "LAD22CD", "LAD22NM", "EV_Type"], as_index=False).final_estimated_stock.sum() \
        .rename(columns={"final_estimated_stock": "value"}).to_csv(os.path.join(act, "ev_actuals_la.csv"), index=False)
    x.dropna(subset=["LAEP"]).groupby(["period", "LAEP", "EV_Type"], as_index=False).final_estimated_stock.sum() \
        .rename(columns={"final_estimated_stock": "value"}).to_csv(os.path.join(act, "ev_actuals_laep.csv"), index=False)
    return {"c1_lsoa": os.path.join(root, "c1.csv"), "lsoa_dno": os.path.join(root, "LSOA to DNO.csv"),
            "geography": os.path.join(root, "geo.csv"), "actuals_dir": act,
            "veh0142": {"source": "FALLBACK", "path": os.path.join(root, "VEH0142.csv"), "sha256": None, "warning": "fallback (test)"}}


def build(ws, inp):
    return EB.build(str(ws), inp["c1_lsoa"], inp["lsoa_dno"], inp["geography"], inp["actuals_dir"], inp["veh0142"],
                    {"release_id": "R-TEST"})


@pytest.fixture
def built(tmp_path):
    inp = write_inputs(str(tmp_path / "in"))
    ws = tmp_path / "ws"
    m = build(ws, inp)
    d = ws / EB.SUBDIR / m["split_id"]
    read = lambda k: pd.read_csv(d / EB.OUTPUT_FILES[k], dtype={"period": str, "shares_period": str})
    return {"m": m, "ws": ws, "dir": d, "inp": inp, "read": read, "c1": pd.read_csv(inp["c1_lsoa"], dtype={"period": str})}


# ------------------------------------------------------------------ method
def test_pure_helpers_match_script_01():
    s01 = _script01()
    fuels = pd.Series(["Battery electric", "Plug-in hybrid electric (petrol)", "Plug-in hybrid electric (diesel)",
                       "Hybrid electric (petrol)", "Range extended electric", "Fuel cell electric", "Petrol", "Total"])
    pd.testing.assert_series_equal(EB.map_fuel_to_ev(fuels), s01.map_fuel_to_ev(fuels))
    assert EB.map_fuel_to_ev(fuels).tolist()[:3] == ["BEV", "PHEV", "PHEV"] and EB.map_fuel_to_ev(fuels).iloc[3:].isna().all()
    bt = pd.Series(["Cars", "Light goods vehicles", "Heavy goods vehicles", "Buses and coaches", "Motorcycles", "Other vehicles", "Total", "odd thing"])
    pd.testing.assert_series_equal(EB.standardise_bodytype(bt), s01.standardise_bodytype(bt))
    assert EB.standardise_bodytype(bt).tolist()[:6] == ["Cars", "Vans", "HGV", "Buses", "Motorcycles", "Other"]
    rng = np.random.default_rng(1)
    for _ in range(300):
        n = int(rng.integers(1, 7))
        p = rng.dirichlet(np.ones(n))
        t = float(rng.integers(0, 500))
        assert (EB.largest_remainder_round(t * p, t) == s01.largest_remainder_round(t * p, t)).all()
        # without exact ties (random shares) the stable rule used by the split gives script 01's result
        assert (EB.largest_remainder_round_stable(t * p, t) == s01.largest_remainder_round(t * p, t)).all()
    k = pd.DataFrame({"Keepership": ["Total", "Private", "Company"]})
    assert EB.select_keepership_total_if_present(k, "Keepership")[0].equals(s01.select_keepership_total_if_present(k, "Keepership")[0])
    assert EB.detect_quarter_columns(["x", "2026 Q1", "2025Q4"]) == s01.detect_quarter_columns(["x", "2026 Q1", "2025Q4"])
    num = pd.Series(["1,234", "[x]", "[c]", "[z]", "", "7"])
    pd.testing.assert_series_equal(EB.clean_numeric_series(num), s01.clean_numeric_series(num))


def test_vectorised_allocation_equals_the_stable_rounding_rule():
    rng = np.random.default_rng(3)
    bodies = ["Buses", "Cars", "HGV", "Motorcycles", "Other", "Vans"]
    sh, tot = [], []
    for lad in range(40):
        k = int(rng.integers(1, 7))
        w = rng.dirichlet(np.ones(k)) if lad % 5 else np.full(k, 1 / k)      # some exact ties
        sh += [{"LAD22CD": f"E0700{lad:04d}", "shares_period": "2026-03", "Fuel": "BEV", "BodyType": b, "share": s}
               for b, s in zip(sorted(rng.choice(bodies, k, replace=False)), w)]
        tot += [{"period": "2026-03", "LSOA21CD": f"L{lad}-{i}", "LAD22CD": f"E0700{lad:04d}", "Fuel": "BEV",
                 "total": int(rng.integers(0, 400)), "shares_period": "2026-03", "carried_forward": False} for i in range(5)]
    shares, totals = pd.DataFrame(sh), pd.DataFrame(tot)
    got = EB.allocate(totals, shares)
    for _, t in totals.iterrows():
        s = shares[shares.LAD22CD == t.LAD22CD].sort_values("BodyType")
        exp = EB.largest_remainder_round_stable(t.total * s.share.to_numpy(), t.total)
        g = got[got.LSOA21CD == t.LSOA21CD].sort_values("BodyType")
        assert g.BodyType.tolist() == s.BodyType.tolist() and g.ev_count.tolist() == list(exp) and g.ev_count.sum() == t.total


def test_exact_ties_break_alphabetically_deterministic_rule():
    """Deliberate rule (differs from script 01 only on exact ties): remainder units go to the largest fractions, exact ties
    to the earlier body type in alphabetical order (stable sort). numpy's default argsort does not guarantee this."""
    v = np.array([1.69, 2.77, 0.69, 3.0, 1.84])        # fractions 0.69, 0.77, 0.69, 0, 0.84; floors sum 7
    assert EB.largest_remainder_round_stable(v, 10).tolist() == [2, 3, 0, 3, 2]    # 0.84, 0.77, then the first 0.69
    assert EB.largest_remainder_round_stable(v, 9).tolist() == [1, 3, 0, 3, 2]
    # vectorised allocation follows the same rule: an exact 0.5 / 0.5 tie goes to the alphabetically first body type
    sh = pd.DataFrame([{"LAD22CD": A, "shares_period": "2026-03", "Fuel": "BEV", "BodyType": b, "share": s}
                       for b, s in (("Vans", 0.25), ("Buses", 0.25), ("Cars", 0.5))])
    tot = pd.DataFrame([{"period": "2026-03", "LSOA21CD": "L1", "LAD22CD": A, "Fuel": "BEV", "total": 2,
                         "shares_period": "2026-03", "carried_forward": False}])
    got = EB.allocate(tot, sh).set_index("BodyType").ev_count.to_dict()
    assert got == {"Buses": 1, "Cars": 1, "Vans": 0}


def test_qa_failure_is_not_sealed_listed_or_reused(tmp_path, monkeypatch):
    inp = write_inputs(str(tmp_path / "in"))
    ws = tmp_path / "ws"
    real = EB.allocate

    def broken(totals, shares):                          # loses one vehicle -> lsoa_conservation (and reconciliations) FAIL
        out = real(totals, shares)
        i = out.index[out.ev_count > 0][0]
        out.loc[i, "ev_count"] -= 1
        return out
    monkeypatch.setattr(EB, "allocate", broken)
    with pytest.raises(EB.QAFailed, match="lsoa_conservation"):
        build(ws, inp)
    root = ws / EB.SUBDIR
    assert not [n for n in os.listdir(root) if n.startswith("EVBT-")]          # nothing sealed as a valid split
    assert EB.list_splits(str(ws)) == []
    failed = os.listdir(root / "failed")
    assert len(failed) == 1
    fm = json.load(open(root / "failed" / failed[0] / "manifest.json"))
    assert fm["qa"]["all_passed"] is False and "FAILED" in fm["status"]
    sid = fm["split_id"]
    assert EB.file_path(str(ws), sid, "qa") is None                            # no download for a failed split
    monkeypatch.setattr(EB, "allocate", real)            # same inputs, fixed method: a real build, not short-circuited
    m = build(ws, inp)
    assert m["split_id"] == sid and m["reused"] is False and m["qa"]["all_passed"]
    assert [s["manifest"]["split_id"] for s in EB.list_splits(str(ws))] == [sid]


def _flaky_replace(monkeypatch, match, fails=2):
    """os.replace raising PermissionError ("Access is denied", as a Windows scanner/indexer lock does) for the first
    `fails` calls whose source matches, then succeeding. Returns the list of matching calls."""
    real, calls = os.replace, []

    def flaky(src, dst):
        if match(str(src)):
            calls.append(src)
            if len(calls) <= fails:
                raise PermissionError(13, "Access is denied", str(src))
        return real(src, dst)
    monkeypatch.setattr(EB.os, "replace", flaky)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    return calls


def test_sealed_folder_rename_retries_a_transient_windows_lock(tmp_path, monkeypatch):
    calls = _flaky_replace(monkeypatch, lambda s: ".tmp-" in os.path.basename(s))
    ws = tmp_path / "ws"
    m = build(ws, write_inputs(str(tmp_path / "in")))
    d = ws / EB.SUBDIR / m["split_id"]
    assert len(calls) == 3 and m["reused"] is False and (d / "manifest.json").exists()
    assert EB.verify(str(ws), m["split_id"])[0]
    assert not [n for n in os.listdir(ws / EB.SUBDIR) if ".tmp-" in n]


def test_failed_diagnostic_rename_retries_a_transient_windows_lock(tmp_path, monkeypatch):
    real = EB.allocate

    def broken(totals, shares):
        out = real(totals, shares)
        out.loc[out.index[out.ev_count > 0][0], "ev_count"] -= 1
        return out
    monkeypatch.setattr(EB, "allocate", broken)
    calls = _flaky_replace(monkeypatch, lambda s: ".tmp-" in os.path.basename(s))
    ws = tmp_path / "ws"
    with pytest.raises(EB.QAFailed):
        build(ws, write_inputs(str(tmp_path / "in")))
    assert len(calls) == 3 and len(os.listdir(ws / EB.SUBDIR / "failed")) == 1


def test_job_status_rename_retries_a_transient_windows_lock(tmp_path, monkeypatch):
    os.makedirs(tmp_path / "jobs")
    calls = _flaky_replace(monkeypatch, lambda s: s.endswith(".json.tmp"))
    EB._job_status(str(tmp_path), "J1", state="running")
    assert len(calls) == 3 and json.load(open(tmp_path / "jobs" / "J1.json")) == {"state": "running"}


def test_sealed_folder_rename_reraises_a_persistent_lock(tmp_path, monkeypatch):
    _flaky_replace(monkeypatch, lambda s: ".tmp-" in os.path.basename(s), fails=10 ** 6)
    ws = tmp_path / "ws"
    with pytest.raises(PermissionError):
        build(ws, write_inputs(str(tmp_path / "in")))
    assert not [n for n in os.listdir(ws / EB.SUBDIR) if n.startswith("EVBT-") or ".tmp-" in n]


def test_district_only_shares_and_fuel_mapping(tmp_path):
    inp = write_inputs(str(tmp_path))
    shares, st = EB.veh0142_shares(inp["veh0142"]["path"])
    assert set(shares.LAD22CD) == {A, B}                           # county E10, region E12 and [z] rows are not used
    assert st["rows_excluded_non_district_by_code_prefix"] == {"E10": 7, "E12": 7, "[z]": 7}
    a = shares[(shares.LAD22CD == A) & (shares.shares_period == "2026-03")].set_index(["Fuel", "BodyType"]).share
    # BEV: the district row only (the county row's 1 / 999 mix would change it); Company keepership and REEV are ignored
    assert a[("BEV", "Cars")] == pytest.approx(0.90) and a[("BEV", "Vans")] == pytest.approx(0.07) and a[("BEV", "Motorcycles")] == pytest.approx(0.03)
    # PHEV = petrol + diesel: Cars 44, Vans 6
    assert a[("PHEV", "Cars")] == pytest.approx(0.88) and a[("PHEV", "Vans")] == pytest.approx(0.12)
    assert "Total" not in set(shares.BodyType) and set(shares.Fuel) == {"BEV", "PHEV"}
    assert st["lad_period_fuel_zero_total"] == 1 and st["latest_quarter"] == "2026 Q1" and st["duplicate_district_rows"] == 0


def test_build_conserves_c1_and_reports(built):
    m, read, c1 = built["m"], built["read"], built["c1"]
    qa = read("qa").set_index("check")
    assert m["qa"]["all_passed"] and (qa.status != "FAIL").all(), qa
    for chk in ("lsoa_conservation", "dno_totals_equal_c1_actuals", "ukpn_totals_equal_c1_actuals", "la_totals_equal_c1_actuals",
                "laep_totals_equal_c1_actuals", "no_negative_counts", "shares_valid", "veh0142_district_rows_unique", "geography_matches_c1"):
        assert qa.loc[chk, "status"] == "PASS", chk
    lsoa = read("lsoa")
    assert list(lsoa.columns) == ["period", "LSOA21CD", "LAD22CD", "DNO", "Fuel", "BodyType", "ev_count", "shares_period", "carried_forward"]
    s = lsoa.groupby(["period", "LSOA21CD", "Fuel"]).ev_count.sum()
    e = c1.set_index(["period", "LSOA21CD", "EV_Type"]).final_estimated_stock
    e.index.names = s.index.names
    assert s.sort_index().equals(e.sort_index())                    # exact per LSOA x quarter x fuel
    assert (lsoa.ev_count >= 0).all()
    one = lsoa[(lsoa.LSOA21CD == "L1") & (lsoa.Fuel == "BEV") & (lsoa.period == "2026-03")].set_index("BodyType").ev_count
    assert one.to_dict() == {"Cars": 9, "Motorcycles": 0, "Vans": 1}  # 9.0 / 0.3 / 0.7 -> largest remainder to Vans
    dno = read("dno")
    for p in PERIODS:
        uk = dno[(dno.DNO == "UKPN") & (dno.period == p)].ev_count.sum()
        assert uk == c1[c1.period == p].final_estimated_stock.sum() == dno[(dno.DNO != "UKPN") & (dno.period == p)].ev_count.sum()
    assert set(dno.DNO) == {"EPN", "LPN", "SPN", "UKPN"}
    assert m["scope"]["lsoa_dno_lookup"] == {**m["scope"]["lsoa_dno_lookup"], "raw": 5, "in_scope_ukpn": 4, "excluded": 1}
    assert m["scope"]["c1_lsoa"]["excluded"] == 0 and set(m["inputs"]) >= {"c1_lsoa", "veh0142", "lsoa_dno", "geography_lookup", "ev_actuals_dno"}
    assert all(len(v["sha256"]) == 64 for v in m["inputs"].values())
    laep = read("laep")
    assert set(laep.LAEP) == {"LAEP1", "LAEP2"}                     # L4 has no LAEP (as in ev_actuals_laep.csv)


def test_carry_forward_flag(built):
    lsoa, m = built["read"]("lsoa"), built["m"]
    sp = lsoa.drop_duplicates("period").set_index("period")
    assert sp.shares_period.to_dict() == {"2025-12": "2025-12", "2026-03": "2026-03", "2026-06": "2026-03"}
    assert sp.carried_forward.to_dict() == {"2025-12": False, "2026-03": False, "2026-06": True}
    assert m["carried_forward_periods"] == ["2026-06"] and any("carried forward" in w for w in m["warnings"])
    # carried-forward quarter uses the 2026 Q1 shares
    x = lsoa[(lsoa.period == "2026-06") & (lsoa.LSOA21CD == "L1") & (lsoa.Fuel == "PHEV")].set_index("BodyType").ev_count
    t = built["c1"].query("period == '2026-06' and LSOA21CD == 'L1' and EV_Type == 'PHEV'").final_estimated_stock.iloc[0]
    assert x.to_dict() == dict(zip(["Cars", "Vans"], EB.largest_remainder_round(t * np.array([0.88, 0.12]), t)))


def test_unallocated_path(built):
    lsoa, m = built["read"]("lsoa"), built["m"]
    un = lsoa[lsoa.BodyType == EB.UNALLOCATED]
    # LAD C has no VEH0142 rows (every quarter, both fuels); LAD B PHEV has a zero total in 2025 Q4
    exp = {("L4", p, f) for p in PERIODS for f in ("BEV", "PHEV")} | {("L3", "2025-12", "PHEV")}
    assert set(zip(un.LSOA21CD, un.period, un.Fuel)) == exp
    c1 = built["c1"]
    n = sum(c1[(c1.LSOA21CD == l) & (c1.period == p) & (c1.EV_Type == f)].final_estimated_stock.iloc[0] for l, p, f in exp)
    assert m["counts"]["unallocated_vehicles"] == n > 0 and m["counts"]["unallocated_groups"] == len(exp)
    assert built["read"]("qa").set_index("check").loc["unallocated", "status"] == "WARN"
    assert (built["read"]("dno").query("BodyType == 'UNALLOCATED'").ev_count.sum()) == 2 * n   # DNO rows + UKPN rows


def test_sealed_id_idempotent_and_never_overwritten(built, tmp_path):
    m, ws, d = built["m"], built["ws"], built["dir"]
    assert m["reused"] is False and m["split_id"].startswith("EVBT-202606-")
    mt = {n: os.stat(d / n).st_mtime_ns for n in os.listdir(d)}
    again = build(ws, built["inp"])
    assert again["reused"] is True and again["split_id"] == m["split_id"] and again["seal_sha256"] == m["seal_sha256"]
    assert {n: os.stat(d / n).st_mtime_ns for n in os.listdir(d)} == mt
    other = build(tmp_path / "ws2", built["inp"])          # same inputs elsewhere -> same id
    assert other["split_id"] == m["split_id"]
    inp2 = write_inputs(str(tmp_path / "in2"), veh_extra=[("Buses and coaches", "Battery electric", "Total", A, 5, 5)])
    changed = build(ws, inp2)
    assert changed["split_id"] != m["split_id"] and not changed["reused"]
    assert EB.verify(str(ws), m["split_id"]) == (True, "seal and file hashes verified")
    p = d / "qa.csv"
    os.chmod(p, 0o666)
    open(p, "a").write("tampered\n")
    assert EB.verify(str(ws), m["split_id"])[0] is False
    assert {s["manifest"]["split_id"]: s["sealed_ok"] for s in EB.list_splits(str(ws))} == {m["split_id"]: True, changed["split_id"]: True}


def test_outputs_only_in_the_workspace(built, tmp_path):
    ws = built["ws"]
    files = {os.path.relpath(os.path.join(dp, f), ws) for dp, _, fs in os.walk(ws) for f in fs}
    sid = built["m"]["split_id"]
    assert files == {os.path.join(EB.SUBDIR, ".gitignore")} | {os.path.join(EB.SUBDIR, sid, n) for n in EB.OUTPUT_FILES.values()}
    for rel in ("project", "lct", "templates"):
        with pytest.raises(ValueError, match="protected tree"):
            EB.build(os.path.join(REPO, rel, "x_never_created"), **{k: v for k, v in built["inp"].items()})
        assert not os.path.exists(os.path.join(REPO, rel, "x_never_created"))


def test_resolve_veh0142_staged_or_fallback(tmp_path):
    from data_manager.ingestion.config import Settings
    from data_manager.ingestion.registry import Registry, now, sha256_file
    repo = tmp_path / "repo"
    (repo / "ev").mkdir(parents=True)
    (repo / "ev" / "VEH0142.csv").write_text("Units\n")
    root = str(tmp_path / "reg")
    r = EB.resolve_veh0142(root, str(repo))                 # no store at all
    assert r["source"] == "FALLBACK" and "No VEH0142 is staged" in r["warning"] and r["sha256"] == sha256_file(str(repo / "ev" / "VEH0142.csv"))
    assert "/dft-ingest" in r["warning"] and "cannot be staged" in r["warning"]
    reg = Registry(Settings(registry_root=root))
    reg.ensure()
    # ev/VEH0142.csv validated by the store as its production source (cached production profile): identical bytes cannot
    # be staged, so the note must not ask the operator to stage it.
    prod_sha = sha256_file(str(repo / "ev" / "VEH0142.csv"))
    prof_p = reg.path("production_profiles", f"VEH0142_{prod_sha}.json")
    json.dump({"dataset": "VEH0142", "latest_quarter": "2026 Q1", "validation": {"errors": [], "warnings": []}}, open(prof_p, "w"))
    r = EB.resolve_veh0142(root, str(repo))
    assert (r["source"], r["quarter"], r["sha256"]) == ("PRODUCTION", "2026 Q1", prod_sha)
    assert r["warning"] == ("VEH0142: using production file ev/VEH0142.csv (latest quarter 2026 Q1); no newer version staged on "
                            "/dft-ingest")
    assert "stage" not in r["warning"].replace("staged", "").lower()
    json.dump({"dataset": "VEH0142", "latest_quarter": "2026 Q1", "validation": {"errors": ["bad"], "warnings": []}}, open(prof_p, "w"))
    r = EB.resolve_veh0142(root, str(repo))                 # production profile failed validation -> fallback warning
    assert r["source"] == "FALLBACK" and "No VEH0142 is staged" in r["warning"]
    open(prof_p, "w").write("{not json")
    assert EB.resolve_veh0142(root, str(repo))["source"] == "FALLBACK"      # validation unavailable
    os.remove(prof_p)
    assert EB.resolve_veh0142(root, str(repo))["source"] == "FALLBACK"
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
    r = EB.resolve_veh0142(root, str(repo))
    assert (r["source"], r["label"], r["quarter"], r["warning"]) == ("STAGED", "VEH0142-2026Q2-v1", "2026 Q2", None)
    assert r["path"] == os.path.join(d, "canonical.csv") and r["original_sha256"] == sha256_file(os.path.join(d, "original.ods"))
    open(os.path.join(d, "canonical.csv"), "a").write("x\n")    # tampered: skipped with a note, fallback used
    r = EB.resolve_veh0142(root, str(repo))
    assert r["source"] == "FALLBACK" and any("skipped" in p for p in r["problems"])


# ------------------------------------------------------------------ /c1-refresh
def test_ui_build_button_list_and_downloads(built, tmp_path, monkeypatch):
    import threading
    from flask import Flask
    from data_manager.c1_refresh import config as C, sources, web
    calls, gate = [], threading.Event()

    def fake_run(st, jid, label, command="generate", after=None):
        calls.append((label, command))
        try:
            gate.wait(30)
        finally:
            st.running = None
    monkeypatch.setattr(web, "_run", fake_run)
    monkeypatch.setattr(sources, "current_release", lambda *a, **k: {"release_id": "R-TEST"})
    app = Flask("t", template_folder=os.path.join(REPO, "templates"))
    st = web.init_app(app, C.Workspace(root=str(built["ws"])), memory_mb=1500, timeout_s=60)
    c = app.test_client()
    sid = built["m"]["split_id"]
    page = c.get("/c1-refresh").get_data(as_text=True)
    assert "Build EV body-type split (data only – not shown on the dashboard)" in page
    assert sid in page and "passed" in page and "2026-06" in page and "fallback (test)" in page
    for k, n in EB.OUTPUT_FILES.items():
        assert f"/c1-refresh/ev-bodytype/{sid}/download/{k}" in page
        r = c.get(f"/c1-refresh/ev-bodytype/{sid}/download/{k}")
        assert r.status_code == 200 and r.data == open(built["dir"] / n, "rb").read()
        r.close()
    assert c.get(f"/c1-refresh/ev-bodytype/{sid}/download/../manifest").status_code == 404
    assert c.get(f"/c1-refresh/ev-bodytype/{sid}/download/nope").status_code == 404
    assert c.get("/c1-refresh/ev-bodytype/EVBT-202606-000000000000/download/qa").status_code == 404
    assert c.post("/api/c1-refresh/ev-bodytype", data="x").status_code == 415
    r = c.post("/api/c1-refresh/ev-bodytype", json={})
    assert r.status_code == 202
    jid = r.get_json()["job"]
    assert c.get(f"/api/c1-refresh/jobs/{jid}").get_json()["job"]["kind"] == "ev-bodytype"
    assert c.post("/api/c1-refresh/ev-bodytype", json={}).status_code == 429          # one C1 job at a time
    assert calls == [(None, "ev-bodytype")] and web.WORKER_MODULES["ev-bodytype"] == "data_manager.ev_bodytype"
    gate.set()
    for _ in range(100):
        if not st.running:
            break
        threading.Event().wait(0.05)
    assert not st.running


def test_ui_refused_without_a_verified_release(tmp_path, monkeypatch):
    from flask import Flask
    from data_manager.c1_refresh import config as C, sources, web

    def none(*a, **k):
        raise ValueError("no COMPLETE C1 release")
    monkeypatch.setattr(sources, "current_release", none)
    app = Flask("t", template_folder=os.path.join(REPO, "templates"))
    st = web.init_app(app, C.Workspace(root=str(tmp_path / "ws")))
    r = app.test_client().post("/api/c1-refresh/ev-bodytype", json={})
    assert r.status_code == 409 and "no verified C1 release" in r.get_json()["error"] and not st.running

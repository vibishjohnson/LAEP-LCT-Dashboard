"""
Phase 20: guarded Heat Pump / Solar PV publication. Disposable roots only (fixture files with the real target schemas);
the live repository is only ever asked to refuse.
"""
import hashlib
import json
import os
import subprocess
import sys

import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from data_manager.mcs import candidate as CAND  # noqa: E402
from data_manager.mcs import dashboard_patch as DP  # noqa: E402
from data_manager.mcs import publish as PUB  # noqa: E402
from data_manager.mcs.geography import Geography  # noqa: E402
from data_manager.mcs.store import Store  # noqa: E402
import mcs_fixtures as MF  # noqa: E402
from test_mcs_workflow import PV, april, row, write_csv  # noqa: E402

DNO_H = ["period", "tech_type", "DNO", "actual_install_count", "actual_total_kw", "actual_cumulative_count", "actual_cumulative_kw",
         "dfes_monthly_benchmark", "dfes_cumulative_benchmark", "dfes_scenario", "comparison_unit", "capacity_known_count",
         "capacity_unknown_count", "capacity_coverage_pct", "dfes_opening_stock", "dfes_closing_stock", "comparison_point_type",
         "EV_Type", "variance", "variance_pct", "install_count", "source"]
LA_H = ["period", "tech_type", "LAD22CD", "LAD22NM", "actual_install_count", "actual_total_kw", "actual_cumulative_count",
        "actual_cumulative_kw", "dfes_monthly_benchmark", "dfes_cumulative_benchmark", "dfes_scenario", "comparison_unit", "EV_Type",
        "variance", "variance_pct", "comparison_point_type", "DNO", "LAEP", "capacity_known_count", "capacity_unknown_count",
        "capacity_coverage_pct", "dfes_opening_stock", "dfes_closing_stock"]
LSOA_H = ["period", "tech_type", "LSOA21CD", "DNO", "LAEP", "actual_install_count", "actual_total_kw", "actual_cumulative_count",
          "actual_cumulative_kw", "dfes_monthly_benchmark", "dfes_cumulative_benchmark", "dfes_scenario", "comparison_unit", "EV_Type",
          "variance", "variance_pct", "comparison_point_type", "dfes_opening_stock", "dfes_closing_stock"]
HPA = ["actual_install_count", "actual_total_kw", "actual_cumulative_count", "actual_cumulative_kw", "dfes_opening_stock",
       "dfes_closing_stock", "period_end", "time_grain", "tech_type", "observation_source", "forecast_source", "forecast_scenario",
       "dfes_pathway", "building_block_id", "metric", "is_interpolated", "is_anchor", "source_year", "anchor_date", "value"]


def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def _csv(path, header, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(",".join(header) + "\r\n")
        for r in rows:
            f.write(r + "\r\n")


@pytest.fixture
def env(tmp_path):
    """A disposable root laid out like the repository (repo_root of the MCS store) with fixture targets and inputs."""
    root = tmp_path / "root"
    out = root / "project" / "output_processed"
    integ = out / "integration"
    lk = tmp_path / "lookups"
    lk.mkdir()
    (lk / "pc.csv").write_text("postcode,LSOA21CD\nAB1 1AA,L1\nAB1 1AB,L2\nAB1 1AC,L3\nZZ1 1ZZ,L9\nAB1 1AD,L4\n", encoding="utf-8")
    (lk / "dno.csv").write_text("LSOA21CD,LAD22CD,LAD22NM,Majority Licence area\nL1,E1,Alpha,EPN\nL2,E2,Beta,SPN\nL3,E1,Alpha,EPN\n"
                                "L4,E1,Alpha,LPN\nL9,N1,North,NPG\n", encoding="utf-8")
    (lk / "laep.csv").write_text("ID_CODE,NAME,LAEP\nE1,Alpha,LAEP-X\nE2,Beta,\n", encoding="utf-8")
    geo = Geography({"postcode_lsoa": str(lk / "pc.csv"), "lsoa_dno": str(lk / "dno.csv"), "la_laep": str(lk / "laep.csv")})
    ev = '2025-06,EV,EPN,100.0,,,,,,,Number of vehicles,,,,,,Observation,"BEV, private",,,,C1'
    _csv(str(out / "dashboard_comparison_dno_monthly.csv"), DNO_H,
         [ev, "2025-04,Heat Pump,EPN,10.0,50.0,10.0,50.0,1.0,1.0,,Number of installations,,,,49548.0,86139.0,,,,,,",
          "2025-04,Solar PV,EPN,5.0,20.0,5.0,20.0,1.0,1.0,,Installed capacity (kW),,,,738497.0,811589.0,,,,,,",
          "2025-04,EV Charger,EPN,3.0,21.0,3.0,21.0,,,,Number of chargers,,,,,,,,,,,"])
    for n in ("dashboard_comparison_la.csv", "dashboard_comparison_laep.csv"):
        _csv(str(out / n), LA_H, ["2025-04,EV Charger,E1,Alpha,2.0,14.0,2.0,14.0,,,,Number of chargers,,,,,,,,,,,",
                                  "2025-04,Heat Pump,E1,Alpha,1.0,5.0,1.0,5.0,0.0,0.0,,Number of installations,,0.0,,,,,,,,49548.0,86139.0"])
    _csv(str(out / "dashboard_comparison_lsoa.csv"), LSOA_H,
         ["2025-04,EV,L1,EPN,,7.0,,,,,,,Number of vehicles,BEV,,,,,", "2025-04,Solar PV,L1,EPN,,1.0,4.0,1.0,4.0,0.0,0.0,,kW,,,,,,"])
    _csv(str(integ / "hp_actuals_dno.csv"), ["period", "DNO", *HPA], ["2025-04,EPN,10.0,50.0,10.0,50.0,49548.0,86139.0,2025-04-30,month,Heat Pump,ACTUAL,,,,,monthly_installations,False,False,,,10.0"])
    _csv(str(integ / "hp_actuals_la.csv"), ["period", "LAD22CD", "LAD22NM", *HPA], ["2025-04,E1,Alpha,1.0,5.0,1.0,5.0,49548.0,86139.0,2025-04-30,month,Heat Pump,ACTUAL,,,,,monthly_installations,False,False,,,1.0"])
    _csv(str(integ / "hp_actuals_laep.csv"), ["period", "LAEP", *HPA], ["2025-04,LAEP-X,1.0,5.0,1.0,5.0,49548.0,86139.0,2025-04-30,month,Heat Pump,ACTUAL,,,,,monthly_installations,False,False,,,1.0"])
    (integ / "hp_metadata.json").write_text(json.dumps({"latest_actual_period": "2026-03", "display_end_period": "2026-03", "actual_notes": {}}), encoding="utf-8")
    (integ / "ev_actuals_dno.csv").write_text("period,DNO,value\r\n2025-06,EPN,1\r\n", encoding="utf-8")       # protected neighbour
    (root / "dashboard.html").write_text("<html>fixture page</html>", encoding="utf-8")
    R = MF.lct_row
    os.makedirs(root / "lct")
    MF.lct_file(root / "lct" / "LCT Register.csv", [
        R("K1", "Air Source Heat Pump", "2025-04-20", "5", "kW", "1000000000001", "AB1 1AA"),
        R("K8", "Heat Pump", "2025-04-16", "6", "kW", "1000000000099", "AB1 1AB", dno="SPN"),
        R("K3", "Solar PV", "2025-04-11", "3.6", "kW", "1900000000009", "AB1 1AB", dno="SPN")])
    MF.ecr_file(root / "lct" / "ecr_large.csv")
    d = root / "dfes" / "DFES 2026"
    d.mkdir(parents=True)
    dfes = CAND.default_dfes(str(root))
    MF.dfes_workbook(dfes["Heat Pump"], "Heat Pump", MF.HP_LSOA)
    MF.dfes_workbook(dfes["Solar PV"], "Solar PV", MF.PV_LSOA)
    st = Store(root=str(tmp_path / "ws"), geo=geo, repo_root=str(root)).ensure()
    s, _ = st.add_upload(write_csv(tmp_path / "apr.csv", april()), "UKPN Data for April 2025.csv")
    st.register(s["source_id"], "reviewer")
    return {"root": str(root), "store": st, "tmp": tmp_path, "geo_paths": geo.paths}


def snapshot(root):
    out = {}
    for dp, _, fs in os.walk(root):
        for n in fs:
            p = os.path.join(dp, n)
            rel = os.path.relpath(p, root).replace("\\", "/")
            if not rel.startswith("project/dft_staging"):
                out[rel] = sha(p)
    return out


def built(env):
    m = CAND.build(env["store"], progress=lambda *_: None)
    return m["candidate_id"], m


def approve(env, cid, m):
    return PUB.approve_methodology(env["store"], cid, f"APPROVE METHOD {m['method_sha256'][:16]}", by="tester")


def test_publish_then_rollback_is_byte_exact_and_never_touches_other_rows(env):
    root, st = env["root"], env["store"]
    cid, m = built(env)
    before = snapshot(root)
    p = PUB.plan(root, st, cid)
    assert not p["valid"] and any("not been approved" in x for x in p["problems"])       # methodology approval first
    with pytest.raises(PUB.PublishRefused, match="approval must be exactly"):
        PUB.approve_methodology(st, cid, "APPROVE METHOD wrong")
    approve(env, cid, m)
    p = PUB.plan(root, st, cid)
    assert p["valid"], p["problems"]
    assert snapshot(root) == before                                                    # plan is read-only
    with pytest.raises(PUB.PublishRefused, match="approval must be exactly"):
        PUB.publish(root, st, cid, "PUBLISH HP-SOLAR yes")
    assert snapshot(root) == before
    man = PUB.publish(root, st, cid, p["approval_token"])
    after = snapshot(root)
    changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
    assert changed <= set(PUB.TARGETS) and PUB.MANIFEST in changed                     # nothing outside the allowlist
    for rel in ("dashboard.html", "project/output_processed/integration/ev_actuals_dno.csv"):
        assert after[rel] == before[rel]
    dno = open(os.path.join(root, PUB.COMPARISON["dno"]), encoding="utf-8", newline="").read()
    assert '2025-06,EV,EPN,100.0,,,,,,,Number of vehicles,,,,,,Observation,"BEV, private",,,,C1\r\n' in dno       # EV kept verbatim
    assert "2025-04,EV Charger,EPN,3.0,21.0" in dno
    c = pd.read_csv(os.path.join(root, PUB.COMPARISON["dno"]))
    pv = c[c.tech_type == "Solar PV"]
    assert pv.dfes_opening_stock.isna().all() and pv.dfes_cumulative_benchmark.isna().all()   # no comparison on the current page
    assert set(pv.comparison_unit) == {"Installed capacity (kW), installations of 4 kW or less"}      # approved by user 2026-12-10
    assert set(pv.source) == {"MCS + LCT Register additions (<= 4 kW; MPAN de-duplication)"}
    hp = c[c.tech_type == "Heat Pump"]
    pt = pd.read_csv(os.path.join(st.path("candidates", cid), "policy_totals_dno.csv"))
    b = pt[(pt.policy == "B_MCS_PLUS_LCT_UNCONFIRMED") & (pt.technology == "Heat Pump") & (pt.period == "2025-04")]
    assert hp[hp.period == "2025-04"].actual_install_count.sum() == b.installs.sum()
    la = pd.read_csv(os.path.join(root, PUB.HP_ACTUALS["la"]))
    assert not (la.dfes_opening_stock == 49548.0).any()                                 # no DNO total broadcast to LAs
    assert PUB.status(root)["state"] == "CURRENT" and man["month_modes"]["2025-04"] == "COMBINED"
    assert os.path.exists(os.path.join(root, PUB.SOLAR_SERIES["dno"]))
    with pytest.raises(PUB.PublishRefused, match="approval must be exactly"):
        PUB.rollback(root, "ROLLBACK")
    PUB.rollback(root, f"ROLLBACK HP-SOLAR {man['publication_id']}")
    assert snapshot(root) == before                                                    # byte-identical, new files removed
    assert PUB.status(root)["state"] == "NONE"


def test_stale_candidate_and_changes_after_planning_are_refused(env):
    root, st = env["root"], env["store"]
    cid, m = built(env)
    approve(env, cid, m)
    p = PUB.plan(root, st, cid)
    neighbour = os.path.join(root, "project", "output_processed", "integration", "ev_actuals_dno.csv")
    with open(neighbour, "a", encoding="utf-8") as f:
        f.write("2025-09,EPN,2\r\n")                                                     # a protected file changes after approval
    before = snapshot(root)
    with pytest.raises(PUB.PublishRefused, match="approval must be exactly"):
        PUB.publish(root, st, cid, p["approval_token"])
    assert snapshot(root) == before
    with open(os.path.join(root, PUB.COMPARISON["dno"]), "a", encoding="utf-8", newline="") as f:
        f.write("2025-07,EV,EPN,1.0,,,,,,,x,,,,,,,,,,,\r\n")                             # a published input changes
    p2 = PUB.plan(root, st, cid)
    assert not p2["valid"] and any("not current" in x for x in p2["problems"])


@pytest.mark.parametrize("stage", ["after_manifest_removed", "after_target_0", "after_target_5", "after_target_9", "before_manifest"])
def test_failure_during_writes_restores_every_target(env, monkeypatch, stage):
    root, st = env["root"], env["store"]
    cid, m = built(env)
    approve(env, cid, m)
    p = PUB.plan(root, st, cid)
    before = snapshot(root)
    monkeypatch.setenv("LCT_MCS_PUBLISH_FAULT", f"{stage}:raise")
    with pytest.raises(PUB.PublishRefused, match="injected failure"):
        PUB.publish(root, st, cid, p["approval_token"])
    assert snapshot(root) == before and PUB.status(root)["state"] == "NONE"


def test_interrupted_process_is_recovered(env):
    root, st = env["root"], env["store"]
    cid, m = built(env)
    approve(env, cid, m)
    p = PUB.plan(root, st, cid)
    before = snapshot(root)
    code = ("import sys; sys.path.insert(0, {repo!r});"
            "from data_manager.mcs.geography import Geography; from data_manager.mcs.store import Store; from data_manager.mcs import publish as P;"
            "st = Store(root={ws!r}, geo=Geography({gp!r}), repo_root={root!r});"
            "P.publish({root!r}, st, {cid!r}, {tok!r})").format(repo=ROOT, ws=st.root, gp=env["geo_paths"], root=root, cid=cid, tok=p["approval_token"])
    r = subprocess.run([sys.executable, "-c", code], env={**os.environ, "LCT_MCS_PUBLISH_FAULT": "after_target_3:exit",
                                                         "PYTHONDONTWRITEBYTECODE": "1"}, capture_output=True, text=True)
    assert r.returncode == 70, r.stderr
    s = PUB.status(root)
    assert s["state"] == "INTERRUPTED"
    assert not PUB.plan(root, st, cid)["valid"]                                          # nothing proceeds until recovered
    with pytest.raises(PUB.PublishRefused, match="approval must be exactly"):
        PUB.recover(root, "RECOVER")
    PUB.recover(root, f"RECOVER HP-SOLAR {s['journal']['publication_id']}")
    assert snapshot(root) == before


def test_months_beyond_the_lct_register_are_mcs_only_and_provisional(env):
    root, st = env["root"], env["store"]
    R = MF.lct_row                                    # the register's vintage is 30 April 2025: May is not yet covered
    MF.lct_file(os.path.join(root, "lct", "LCT Register.csv"), [
        R("K1", "Air Source Heat Pump", "2025-04-20", "5", "kW", "1000000000001", "AB1 1AA", modified="2025-04-30"),
        R("K8", "Heat Pump", "2025-04-16", "6", "kW", "1000000000099", "AB1 1AB", dno="SPN", modified="2025-04-30")])
    s, _ = st.add_upload(write_csv(env["tmp"] / "may.csv", [row("2025-05-03", mpan="1000000000077"), row("2025-05-04", tech=PV, cap="4")]),
                         "UKPN Data for May 2025.csv")
    st.register(s["source_id"], "reviewer")
    cid, m = built(env)
    qa = pd.read_csv(os.path.join(st.path("candidates", cid), "qa.csv")).set_index("check")
    assert not qa.passed["lct_vintage_covers_mcs_history"]
    approve(env, cid, m)
    p = PUB.plan(root, st, cid)
    assert p["valid"], p["problems"]
    assert p["preview"]["month_modes"] == {"2025-04": "COMBINED", "2025-05": "MCS_ONLY_PROVISIONAL"}
    assert any("MCS-only" in w for w in p["warnings"])
    PUB.publish(root, st, cid, p["approval_token"])
    c = pd.read_csv(os.path.join(root, PUB.COMPARISON["dno"]))
    hp = c[(c.tech_type == "Heat Pump") & (c.period == "2025-05")]
    assert set(hp.source) == {"MCS only (provisional: LCT Register behind)"}
    meta = json.load(open(os.path.join(root, PUB.HP_METADATA), encoding="utf-8"))
    assert meta["actual_notes"]["mcs_only_periods"] == ["2025-05"] and meta["actual_notes"]["latest_complete_period"] == "2025-04"
    ser = pd.read_csv(os.path.join(root, PUB.SOLAR_SERIES["dno"]))
    may = ser[(ser.period == "2025-05") & (ser.solar_series == "SOLAR_LCT_ADDITIONS_LE4")]
    assert (may.installs.fillna(0) == 0).all() and set(may.month_mode) == {"MCS_ONLY_PROVISIONAL"}   # no LCT additions in an uncovered month
    tot = ser[(ser.period == "2025-05") & (ser.solar_series == "SOLAR_TOTAL_LE4")]
    assert (tot.installs == tot.installs_mcs).all() and (tot.installs_lct == 0).all()
    pv = c[(c.tech_type == "Solar PV") & (c.period == "2025-05")]
    assert set(pv.source) == {"MCS only, <= 4 kW (provisional: LCT Register behind)"}


def test_a_changed_methodology_needs_a_new_approval(env, monkeypatch):
    root, st = env["root"], env["store"]
    cid, m = built(env)
    approve(env, cid, m)
    monkeypatch.setattr(CAND, "OUTPUTS_VERSION", "test-changed")
    cid2, m2 = built(env)
    assert m2["method_sha256"] != m["method_sha256"]
    p = PUB.plan(root, st, cid2)
    assert not p["valid"] and any("approved methodology" in x for x in p["problems"])


def test_data_manager_publication_preview_is_read_only(env, monkeypatch):
    from flask import Flask
    from data_manager.mcs import web
    root, st = env["root"], env["store"]
    cid, m = built(env)
    approve(env, cid, m)
    monkeypatch.setenv("LCT_MCS_PUBLISH_ROOT", root)
    app = Flask(__name__, template_folder=os.path.join(ROOT, "templates"))
    web.init_app(app, st)
    c = app.test_client()
    before = snapshot(root)
    assert c.get(f"/mcs-candidates/{cid}/publication").status_code == 200
    r = c.post(f"/api/mcs/candidates/{cid}/publication-plan").get_json()
    assert r["ok"] and r["valid"], r
    page = c.get(f"/mcs-candidates/{cid}/publication").data
    for s in (b"VALID", b"Approval token", b"PUBLISH HP-SOLAR", b"Rows kept byte for byte", b"MCS + LCT"):
        assert s in page, s
    assert snapshot(root) == before                                         # planning from the UI writes nothing to the root
    assert c.post(f"/api/mcs/candidates/{cid}/publish").status_code in (404, 405)   # no publish endpoint


def test_live_repository_is_refused_without_the_release_switch(env):
    with pytest.raises(PUB.PublishRefused, match="LIVE_RELEASE_ENABLED"):
        PUB.publish(ROOT, env["store"], "MCSC-x", "x")
    with pytest.raises(PUB.PublishRefused, match="LIVE_RELEASE_ENABLED"):
        PUB.publish(ROOT, env["store"], "MCSC-x", "x", allow_live=True)
    with pytest.raises(PUB.PublishRefused, match="LIVE_RELEASE_ENABLED"):
        PUB.rollback(ROOT, "x", allow_live=True)
    with pytest.raises(PermissionError):
        DP.write_dashboard(ROOT, "apply")


def test_dashboard_patch_is_exactly_reversible_and_only_from_the_pinned_page(tmp_path):
    src = open(os.path.join(ROOT, "dashboard.html"), encoding="utf-8", newline="").read()
    if DP.sha256_text(src) != DP.SOURCE_DASHBOARD_SHA256:
        pytest.skip("repository dashboard.html is not the pinned page")
    new = DP.patched_dashboard(src)
    assert DP.sha256_text(new) == DP.PATCHED_DASHBOARD_SHA256
    assert "% of DFES target" in src and "Capacity vs DFES" not in new.split("currentTech === 'Solar PV'")[1].split("EV Vehicles")[0]
    assert DP.original_dashboard(new) == src
    with pytest.raises(ValueError):
        DP.patched_dashboard(new)
    (tmp_path / "dashboard.html").write_text(src, encoding="utf-8", newline="")
    assert DP.state(str(tmp_path)) == "PINNED"
    DP.write_dashboard(str(tmp_path), "apply")
    assert DP.state(str(tmp_path)) == "PATCHED"
    DP.write_dashboard(str(tmp_path), "revert")
    assert sha(tmp_path / "dashboard.html") == DP.SOURCE_DASHBOARD_SHA256

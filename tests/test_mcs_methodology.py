"""
Phase 19C: Heat Pump / Solar PV methodology - evidence-based MCS/LCT matching, policies, local DFES openings,
modelled stock, ECR separation and period flags. Fixture inputs only (no repository data).
"""
import hashlib
import os
import sys

import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from data_manager.mcs import candidate as CAND  # noqa: E402
from data_manager.mcs import dfes as D  # noqa: E402
from data_manager.mcs import ecr as E  # noqa: E402
from data_manager.mcs import matching as M  # noqa: E402
from data_manager.mcs import methodology as Y  # noqa: E402
from data_manager.mcs.geography import Geography  # noqa: E402
from data_manager.mcs.store import Store  # noqa: E402
import mcs_fixtures as MF  # noqa: E402
from test_mcs_workflow import HEADER, row, write_csv  # noqa: E402

R = MF.lct_row


@pytest.fixture
def geo(tmp_path):
    d = tmp_path / "lookups"
    d.mkdir()
    (d / "pc.csv").write_text("postcode,LSOA21CD\nAB1 1AA,L1\nAB1 1AB,L2\nAB1 1AC,L3\nZZ1 1ZZ,L9\nAB1 1AD,L4\n", encoding="utf-8")
    (d / "dno.csv").write_text("LSOA21CD,LAD22CD,LAD22NM,Majority Licence area\nL1,E1,Alpha,EPN\nL2,E2,Beta,SPN\nL3,E3,Gamma,EPN\n"
                               "L4,E1,Alpha,LPN\nL9,N1,North,NPG\n", encoding="utf-8")
    (d / "laep.csv").write_text("ID_CODE,NAME,LAEP\nE1,Alpha,LAEP-X\nE2,Beta,\nE3,Gamma,LAEP-X\n", encoding="utf-8")
    return Geography({"postcode_lsoa": str(d / "pc.csv"), "lsoa_dno": str(d / "dno.csv"), "la_laep": str(d / "laep.csv")})


def mcs_rec(rid, tech, date, mpan, pc, kw=None, geo=None, mst=None):
    loc = geo.locate(pc)
    return {"source": "MCS", "record_id": rid, "technology": tech, "technology_raw": "", "status": "Certified", "domestic": True,
            "date": date, "period": date[:7], "date_status": "VALID", "postcode": loc[1], "scope_status": loc[0], "lsoa21cd": loc[2],
            "dno": loc[3], "lad22cd": loc[4], "laep": loc[5], "native_dno": "", "mpan": mpan if mst in (None, "VALID") else "",
            "mpan_status": mst or "VALID", "kw": kw, "capacity_status": "VALID" if kw else "UNKNOWN", "exact_duplicate": False}


def lct_frame(tmp_path, geo, rows, today=None):
    import datetime as dt
    return M.load_lct(MF.lct_file(tmp_path / "lct.csv", rows), geo, today=today or dt.date(2026, 10, 1))


# ---------------------------------------------------------------- matching evidence
def test_mpan_alone_never_confirms(tmp_path, geo):
    _, lct = lct_frame(tmp_path, geo, [
        R("A", "Heat Pump", "2025-04-10", "6", "kW", "1000000000001", "AB1 1AA"),      # same MPAN + postcode + date -> CONFIRMED
        R("B", "Heat Pump", "2025-04-10", "6", "kW", "1000000000002", "AB1 1AB"),      # same MPAN, other postcode -> POSSIBLE
        R("C", "Heat Pump", "2025-12-30", "6", "kW", "1000000000003", "AB1 1AA"),      # same MPAN + postcode, 263 days -> POSSIBLE
        R("D", "Heat Pump", "2027-01-10", "6", "kW", "1000000000004", "AB1 1AA"),      # > 366 days (and after vintage) -> no pair
        R("E", "Solar PV", "2025-04-10", "4", "kW", "1000000000001", "AB1 1AA"),       # other technology -> never pairs with the HP
    ])
    mcs = pd.DataFrame([mcs_rec(f"m{i}", "Heat Pump", "2025-04-12", f"100000000000{i}", "AB1 1AA", geo=geo) for i in (1, 2, 3, 4)])
    m, l, acc, _ = M.classify(mcs, lct)
    cls = dict(zip(m.record_id, m.match_class))
    assert cls == {"m1": "CONFIRMED", "m2": "POSSIBLE", "m3": "POSSIBLE", "m4": "DISTINCT"}
    assert dict(zip(l.record_id, l.match_class))["E"] == "DISTINCT"
    assert acc.set_index("mcs_id").evidence["m2"] == "postcode differs"
    assert "date gap 262d" in acc.set_index("mcs_id").evidence["m3"]


def test_unusable_mcs_mpan_is_never_reconstructed_or_confirmed(tmp_path, geo):
    _, lct = lct_frame(tmp_path, geo, [R("A", "Solar PV", "2025-12-05", "4", "kW", "2700012345678", "AB1 1AA"),
                                       R("B", "Solar PV", "2025-12-05", "40", "kW", "2700012345679", "AB1 1AB")])
    mcs = pd.DataFrame([mcs_rec("m1", "Solar PV", "2025-12-01", "", "AB1 1AA", kw=4.2, geo=geo, mst="CORRUPTED_SCIENTIFIC"),
                        mcs_rec("m2", "Solar PV", "2025-12-01", "", "AB1 1AB", kw=4.0, geo=geo, mst="CORRUPTED_SCIENTIFIC")])
    m, _, acc, _ = M.classify(mcs, lct)
    cls = dict(zip(m.record_id, m.match_class))
    assert cls["m1"] == "POSSIBLE"                       # postcode + date + capacity: possible, never confirmed
    assert cls["m2"] == "DISTINCT"                       # 40 kW vs 4 kW: gross capacity mismatch, no pair
    assert (m.mpan == "").all()                          # no digits invented


def test_capacity_evidence_solar_only_and_one_to_one(tmp_path, geo):
    _, lct = lct_frame(tmp_path, geo, [R("S", "Solar PV", "2025-04-10", "12", "kW", "1900000000001", "AB1 1AA"),
                                       R("H", "Heat Pump", "2025-04-10", "2", "kW", "1000000000005", "AB1 1AA")])
    mcs = pd.DataFrame([mcs_rec("s1", "Solar PV", "2025-04-10", "1900000000001", "AB1 1AA", kw=4.0, geo=geo),   # ratio 3.0: conflict
                        mcs_rec("h1", "Heat Pump", "2025-04-10", "1000000000005", "AB1 1AA", kw=12.0, geo=geo),  # HP kW never evidence
                        mcs_rec("h2", "Heat Pump", "2025-04-11", "1000000000005", "AB1 1AA", kw=12.0, geo=geo)])  # exact-copy style rival
    m, l, acc, allp = M.classify(mcs, lct)
    cls = dict(zip(m.record_id, m.match_class))
    assert cls["s1"] == "POSSIBLE" and "capacity conflict" in acc.set_index("mcs_id").evidence["s1"]
    assert cls["h1"] == "CONFIRMED" and cls["h2"] == "DISTINCT"          # one LCT record cannot absorb two MCS records
    assert len(allp) == 3 and acc.lct_id.is_unique and acc.mcs_id.is_unique


# ---------------------------------------------------------------- LCT Register loader (units, vintage, duplicates)
def test_lct_units_status_and_vintage(tmp_path, geo):
    info, lct = lct_frame(tmp_path, geo, [
        R("A", "Solar PV", "2025-04-10", "4000", "W", "1", "AB1 1AA"),                 # W -> 4 kW
        R("B", "Solar PV", "2025-04-10", "0.005", "MW", "2", "AB1 1AA"),               # MW -> 5 kW
        R("C", "Solar PV", "2025-04-10", "4", "Unknown", "3", "AB1 1AA"),              # unknown unit: never guessed
        R("D", "Solar PV", "2025-04-10", "1500", "kW", "4", "AB1 1AA"),                # utility-scale
        R("E", "Heat Pump", "2025-04-10", "115255", "kW", "5", "AB1 1AA"),             # implausible heat pump rating
        R("F", "Heat Pump", "2025-04-10", "0", "kW", "6", "AB1 1AA"),                  # zero is not a capacity
        R("G", "Heat Pump", "2026-03-01", "6", "kW", "7", "AB1 1AA", modified="2026-01-15"),   # after vintage
        R("H", "Heat Pump", "2025-04-10", "6", "kW", "8", "ZZ1 1ZZ", dno="EPN"),        # native DNO says UKPN, postcode says not
    ])
    k = lct.set_index("record_id")
    assert k.kw["A"] == pytest.approx(4.0) and k.kw["B"] == pytest.approx(5.0)
    assert k.capacity_status["C"] == "UNKNOWN_UNIT" and pd.isna(k.kw["C"])
    assert k.capacity_status["D"] == "UTILITY_SCALE" and k.capacity_status["E"] == "IMPLAUSIBLE" and pd.isna(k.kw["E"])
    assert k.capacity_status["F"] == "ZERO" and pd.isna(k.kw["F"])
    assert info["latest_modified"] == "2026-01-15" and k.date_status["G"] == "AFTER_VINTAGE"
    assert k.scope_status["H"] == "OUTSIDE_UKPN" and info["native_dno_ukpn_but_located_outside"] == 1


def test_lct_duplicated_input_and_missing_columns_refused(tmp_path, geo):
    with pytest.raises(M.LCTError, match="not unique"):
        lct_frame(tmp_path, geo, [R("A", "Solar PV", "2025-04-10", "4", "kW", "1", "AB1 1AA"),
                                  R("A", "Solar PV", "2025-04-11", "4", "kW", "2", "AB1 1AA")])
    pd.DataFrame([{"MPAN": "1", "Type": "Solar PV"}]).to_csv(tmp_path / "bad.csv", index=False)
    with pytest.raises(M.LCTError, match="missing required columns"):
        M.load_lct(str(tmp_path / "bad.csv"), geo)


# ---------------------------------------------------------------- policies, reconciliation, stock
def _inst(tmp_path, geo):
    _, lct = lct_frame(tmp_path, geo, [
        R("C1", "Heat Pump", "2025-04-12", "6", "kW", "1000000000001", "AB1 1AA"),     # confirmed with m1
        R("P1", "Heat Pump", "2025-04-12", "6", "kW", "1000000000002", "AB1 1AB"),     # possible with m2
        R("D1", "Heat Pump", "2025-05-03", "6", "kW", "1000000000009", "AB1 1AC"),     # distinct, counted
        R("O1", "Heat Pump", "2025-05-03", "6", "kW", "1000000000008", "AB1 1AC", status="Offered"),   # distinct, not counted
        R("U1", "Solar PV", "2025-05-03", "2000", "kW", "1900000000001", "AB1 1AA"),   # utility-scale, never counted
        R("S1", "Solar PV", "2025-05-04", "4", "kW", "1900000000002", "AB1 1AD"),      # distinct small-scale solar
    ])
    mcs = pd.DataFrame([mcs_rec("m1", "Heat Pump", "2025-04-12", "1000000000001", "AB1 1AA", kw=9.0, geo=geo),
                        mcs_rec("m2", "Heat Pump", "2025-04-12", "1000000000002", "AB1 1AA", kw=None, geo=geo),
                        mcs_rec("m3", "Solar PV", "2025-05-02", "1900000000003", "AB1 1AB", kw=3.5, geo=geo)])
    m, l, _, _ = M.classify(mcs, lct)
    return Y.installations(m, l, ["2025-04", "2025-05"])


def test_policies_side_by_side_and_reconcile(tmp_path, geo):
    inst = _inst(tmp_path, geo)
    tot = Y.policy_totals(inst)
    by = tot["dno"].groupby(["policy", "technology"]).installs.sum()
    assert by["A_MCS_ONLY", "Heat Pump"] == 2 and by["B_MCS_PLUS_LCT_UNCONFIRMED", "Heat Pump"] == 4 and by["C_MCS_PLUS_LCT_DISTINCT", "Heat Pump"] == 3
    assert by["A_MCS_ONLY", "Solar PV"] == 1 and by["B_MCS_PLUS_LCT_UNCONFIRMED", "Solar PV"] == 2   # 2 MW record excluded
    kw = tot["dno"].groupby(["policy", "technology"]).kw_known.sum()
    assert kw["B_MCS_PLUS_LCT_UNCONFIRMED", "Solar PV"] == pytest.approx(7.5)
    unk = tot["dno"].groupby(["policy", "technology"]).installs_capacity_unknown.sum()
    assert unk["A_MCS_ONLY", "Heat Pump"] == 1                                # unknown capacity counted, adds no kW
    assert all(ok for _, ok, _ in Y.reconcile(tot))


def test_inconsistent_geographic_totals_detected(tmp_path, geo):
    tot = Y.policy_totals(_inst(tmp_path, geo))
    tot["la"].loc[tot["la"].index[0], "installs"] += 1                         # an LA no longer adds up to its DNO
    res = {n: ok for n, ok, _ in Y.reconcile(tot)}
    assert res["policy_la_equals_dno"] is False and res["policy_lsoa_equals_dno"] is True


def test_modelled_stock_is_opening_plus_flow_on_available_lsoas_only(tmp_path, geo):
    inst = _inst(tmp_path, geo)
    op = pd.DataFrame([{"LSOA21CD": "L1", "dno": "EPN", "lad22cd": "E1", "laep": "LAEP-X", "opening": 100.0, "status": "AVAILABLE"},
                       {"LSOA21CD": "L2", "dno": "SPN", "lad22cd": "E2", "laep": "", "opening": None, "status": "UNAVAILABLE_BLANK_PARAMETER"},
                       {"LSOA21CD": "L3", "dno": "EPN", "lad22cd": "E3", "laep": "LAEP-X", "opening": 10.0, "status": "AVAILABLE"},
                       {"LSOA21CD": "L4", "dno": "LPN", "lad22cd": "E1", "laep": "LAEP-X", "opening": 5.0, "status": "AVAILABLE"}])
    s = Y.stock(inst, op, "Heat Pump", ["2025-04", "2025-05"], "installs")
    b = s[(s.policy == "B_MCS_PLUS_LCT_UNCONFIRMED") & (s.level == "dno")].set_index(["geography", "period"]).modelled_stock
    assert b["EPN", "2025-03"] == 110 and b["EPN", "2025-04"] == 112 and b["EPN", "2025-05"] == 113   # m1, m2 (L1); D1 (L3)
    assert ("SPN", "2025-04") not in b.index                                   # no opening -> not modelled, never zero
    nm = s[(s.policy == "B_MCS_PLUS_LCT_UNCONFIRMED") & (s.level == "not_modelled")].set_index("period").flow
    assert nm["2025-04"] == 1                                                   # P1 sits in L2 (no opening) and is reported


# ---------------------------------------------------------------- DFES workbooks
def test_dfes_opening_unavailable_partial_and_reconciled(tmp_path, geo):
    df, _ = D.extract(MF.dfes_workbook(tmp_path / "hp.xlsx", "Heat Pump", {"L1": (100, 5), "L3": (10, 0), "L2": None, "L4": None}), "Heat Pump")
    op = D.lsoa_opening(df, "Heat Pump", geo)
    st = dict(zip(op.LSOA21CD, op.status))
    assert st == {"L1": "AVAILABLE", "L2": "UNAVAILABLE_BLANK_PARAMETER", "L3": "AVAILABLE", "L4": "UNAVAILABLE_BLANK_PARAMETER"}
    la = D.aggregate(op, "la").set_index("geography")
    assert la.status["E1"] == "PARTIAL" and la.opening_available["E1"] == 105 and la.status["E2"] == "UNAVAILABLE" and pd.isna(la.opening_available["E2"])
    dno = D.aggregate(op, "dno").set_index("geography")
    assert dno.opening_available["EPN"] == 115 and pd.isna(dno.opening_available["LPN"])
    assert la.opening_available.sum() == dno.opening_available.sum() == op.opening.sum()
    assert D.broadcast_suspects(op, {"la": D.aggregate(op, "la"), "dno": dno.reset_index()}).empty


def test_dfes_broadcast_detected():
    op = pd.DataFrame([{"LSOA21CD": c, "dno": "EPN", "lad22cd": l, "laep": "", "opening": 5.0, "status": "AVAILABLE"} for c, l in (("A", "E1"), ("B", "E2"))])
    aggs = {"la": D.aggregate(op, "la"), "dno": D.aggregate(op, "dno")}
    aggs["la"].loc[0, "opening_available"] = 10.0                              # an LA showing the network total
    assert list(D.broadcast_suspects(op, aggs).geography) == ["E1"]


@pytest.mark.parametrize("kwargs,match", [
    ({"unit": "MW"}, "unit must be"),
    ({"years": (2024, 2025)}, "missing columns"),
    ({"scenarios": ("HolisticTransition",)}, "missing scenarios"),
    ({"extra_rows": [["L1", "E1", "", "HolisticTransition", "Domestic heat pump", "Number", -1, 0, 0]]}, "negative|repeats"),
    ({"extra_rows": [["L9", "N1", "", "HolisticTransition", "Domestic heat pump", "Number", None, 0, 0]]}, "missing or non-numeric"),
    ({"extra_rows": [["L9", "N1", "", "HolisticTransition", "Domestic heat pump", "Number", 1, 1, 1]] * 2}, "repeats"),
    ({"sheet": "Sheet1"}, "not found"),
])
def test_dfes_invalid_inputs_refused(tmp_path, kwargs, match):
    p = MF.dfes_workbook(tmp_path / "hp.xlsx", "Heat Pump", MF.HP_LSOA, **kwargs)
    with pytest.raises(D.DFESError, match=match):
        D.extract(p, "Heat Pump")


def test_dfes_negative_value_refused(tmp_path):
    p = MF.dfes_workbook(tmp_path / "pv.xlsx", "Solar PV", {"L1": (-3.0, 2.0)})
    with pytest.raises(D.DFESError, match="negative"):
        D.extract(p, "Solar PV")


def test_dfes_extract_is_cached_by_workbook_hash(tmp_path):
    p = MF.dfes_workbook(tmp_path / "pv.xlsx", "Solar PV", MF.PV_LSOA)
    a, sha = D.extract(p, "Solar PV", cache_dir=str(tmp_path / "cache"))
    b, sha2 = D.extract(p, "Solar PV", cache_dir=str(tmp_path / "cache"))
    assert sha == sha2 and len(os.listdir(tmp_path / "cache")) == 1 and a.y2024.sum() == b.y2024.sum()


# ---------------------------------------------------------------- ECR
def test_ecr_utility_scale_separate(tmp_path, geo):
    info, ecr = E.load(MF.ecr_file(tmp_path / "ecr.csv"), geo)
    assert info["solar_sites"] == 3 and info["connected"] == 2 and info["accepted_to_connect_pipeline"] == 1
    mo = E.monthly(ecr, ["2025-04"])
    assert len(mo) == 1 and mo.mw.sum() == 5.0                                 # wind and pipeline excluded
    rows = [{"Energy Source 1": "Solar", "Connection Status": "Connected", "Date Connected": "2025-04-01",
             "Already connected Registered Capacity (MW)": "0.4", "Licence Area": "Eastern Power Networks (EPN)", "Postcode": "AB1 1AA"}]
    with pytest.raises(E.ECRError, match="below 1 MW"):
        E.load(MF.ecr_file(tmp_path / "small.csv", rows), geo)


# ---------------------------------------------------------------- periods and vintages
def test_period_flags():
    cov = pd.DataFrame({"month": ["2025-04", "2025-05", "2025-06"], "status": ["COVERED", "COVERED", "COVERED"]})
    mcs = pd.DataFrame({"period": ["2025-05"] * 3, "scope_status": ["UKPN"] * 3, "mpan_status": ["CORRUPTED_SCIENTIFIC"] * 3})
    f = Y.period_flags(["2025-04", "2025-05", "2025-06"], cov, mcs, "2025-07-15", "2024-04").set_index("period")
    assert f.status["2025-04"] == "COMPLETE"
    fl = f["flags"]
    assert "MCS_MPAN_UNUSABLE" in fl["2025-05"] and "LCT_REPORTING_LAG" in fl["2025-06"] and "LATEST_MCS_MONTH" in fl["2025-06"]
    assert "LCT_MATCH_EDGE" in Y.period_flags(["2024-04"], cov, mcs, "2026-01-01", "2024-04")["flags"].iloc[0]


def test_candidate_flags_an_lct_register_older_than_the_mcs_history(tmp_path, geo):
    st = Store(root=str(tmp_path / "ws"), geo=geo, repo_root=str(tmp_path)).ensure()
    s, _ = st.add_upload(write_csv(tmp_path / "a.csv", [row("2025-04-02", mpan="1000000000001")]), "UKPN Data for April 2025.csv")
    st.register(s["source_id"], "reviewer")
    lct = MF.lct_file(tmp_path / "old.csv", [R("A", "Heat Pump", "2025-03-01", "6", "kW", "1", "AB1 1AA", modified="2025-03-20")])
    m = CAND.build(st, lct_path=lct, published_dir=str(tmp_path / "none"), dfes_paths={}, ecr_path=str(tmp_path / "no.csv"), progress=lambda *_: None)
    qa = pd.read_csv(os.path.join(st.path("candidates", m["candidate_id"]), "qa.csv")).set_index("check")
    assert not qa.passed["lct_vintage_covers_mcs_history"]                     # incorrect source vintage is a failed check
    assert "2025-03-20" in qa.detail["lct_vintage_covers_mcs_history"]


def test_candidate_refuses_silently_wrong_dfes(tmp_path, geo):
    st = Store(root=str(tmp_path / "ws"), geo=geo, repo_root=str(tmp_path)).ensure()
    s, _ = st.add_upload(write_csv(tmp_path / "a.csv", [row("2025-04-02")]), "UKPN Data for April 2025.csv")
    st.register(s["source_id"], "reviewer")
    bad = MF.dfes_workbook(tmp_path / "pv.xlsx", "Solar PV", MF.PV_LSOA, unit="MW")
    m = CAND.build(st, lct_path=str(tmp_path / "none.csv"), published_dir=str(tmp_path / "none"),
                   dfes_paths={"Solar PV": bad}, ecr_path=str(tmp_path / "no.csv"), progress=lambda *_: None)
    d = st.path("candidates", m["candidate_id"])
    qa = pd.read_csv(os.path.join(d, "qa.csv")).set_index("check")
    assert not qa.passed["solar_dfes_valid"] and "unit must be 'kW'" in qa.detail["solar_dfes_valid"]
    assert not os.path.exists(os.path.join(d, "solar_opening_la.csv"))         # no opening from a wrong-unit workbook


# ---------------------------------------------------------------- Phase 19D: sign-off evidence
def test_recommended_series_rolls_into_the_next_regulatory_year():
    assert [Y.regulatory_year(p) for p in ("2025-03", "2025-04", "2026-03", "2026-04")] == [2024, 2025, 2025, 2026]
    pol = "B_MCS_PLUS_LCT_UNCONFIRMED"
    lv = {"dno": "dno", "la": "lad22cd", "laep": "laep"}
    g = {"dno": "EPN", "la": "E1", "laep": "LAEP-X"}
    totals = {l: pd.DataFrame([{"policy": pol, "period": p, "technology": "Heat Pump", k: g[l], "installs": n, "kw_known": 5.0 * n,
                                "installs_capacity_unknown": 0, "from_mcs": n, "from_lct_possible": 0, "from_lct_distinct": 0}
                               for p, n in (("2026-02", 2), ("2026-03", 3), ("2026-04", 4))]) for l, k in lv.items()}
    agg = lambda v: {l: pd.DataFrame([{"geography": g[l], "opening_available": v, "status": "COMPLETE", "lsoas_unavailable": 0}]) for l in lv}
    periods = pd.DataFrame({"period": ["2026-02", "2026-03", "2026-04"], "status": ["COMPLETE"] * 3, "flags": [""] * 3})
    rec = Y.recommended_series(totals, {}, {"Heat Pump": agg(10.0)}, {"Heat Pump": {2024: agg(10.0), 2025: agg(20.0), 2026: agg(35.0)}},
                               periods, pol, ["2025-04", "2026-02", "2026-03", "2026-04"])["dno"]
    r = rec[rec.technology == "Heat Pump"].set_index("period")
    assert r.fy_cumulative_installs.to_dict() == {"2025-04": 0, "2026-02": 2, "2026-03": 5, "2026-04": 4}   # resets in April
    assert r.dfes_fy_benchmark_flow["2026-03"] == 10.0 and r.dfes_fy_benchmark_flow["2026-04"] == 15.0
    assert (r.dfes_opening == 10.0).all()                                     # the modelled-stock anchor stays 2025-03


def test_window_sensitivity_moves_pairs_between_confirmed_and_possible(tmp_path, geo):
    _, lct = lct_frame(tmp_path, geo, [R("A", "Heat Pump", "2025-06-10", "6", "kW", "1000000000001", "AB1 1AA"),   # 60 days after MCS
                                       R("B", "Heat Pump", "2025-04-12", "6", "kW", "1000000000002", "AB1 1AA")])  # 2 days after MCS
    mcs = pd.DataFrame([mcs_rec("m1", "Heat Pump", "2025-04-11", "1000000000001", "AB1 1AA", geo=geo),
                        mcs_rec("m2", "Heat Pump", "2025-04-10", "1000000000002", "AB1 1AA", geo=geo)])
    months = ["2025-04", "2025-05", "2025-06"]
    tot, cls = Y.window_sensitivity(mcs, lct, months, windows=(30, 90))
    t = tot["dno"].groupby(["window_days", "policy"]).installs.sum()
    assert t[(30, "A_MCS_ONLY")] == t[(90, "A_MCS_ONLY")] == 2                 # A never depends on the window
    assert t[(30, "B_MCS_PLUS_LCT_UNCONFIRMED")] == 3                          # 60-day pair is POSSIBLE at 30 days: counted by B
    assert t[(90, "B_MCS_PLUS_LCT_UNCONFIRMED")] == 2                          # ... and CONFIRMED (a duplicate) at 90 days
    assert t[(30, "C_MCS_PLUS_LCT_DISTINCT")] == t[(90, "C_MCS_PLUS_LCT_DISTINCT")] == 2
    c = cls[(cls.source == "LCT")].groupby(["window_days", "match_class"]).records.sum()
    assert c[(30, "POSSIBLE")] == 1 and c[(90, "CONFIRMED")] == 2


def test_repeat_installations_at_one_premises_are_not_merged_and_assignment_is_order_independent(tmp_path, geo):
    _, lct = lct_frame(tmp_path, geo, [R("A", "Solar PV", "2025-04-03", "4", "kW", "1000000000001", "AB1 1AA")])
    mcs = pd.DataFrame([mcs_rec("m1", "Solar PV", "2025-04-01", "1000000000001", "AB1 1AA", kw=4.0, geo=geo),
                        mcs_rec("m2", "Solar PV", "2025-09-20", "1000000000001", "AB1 1AA", kw=3.0, geo=geo)])   # a second array
    m, l, acc, allp = M.classify(mcs, lct)
    assert len(allp) == 2 and len(acc) == 1                                   # two candidates, one LCT record used once
    assert dict(zip(m.record_id, m.match_class)) == {"m1": "CONFIRMED", "m2": "DISTINCT"}   # the nearer date wins; m2 kept
    _, _, acc2, _ = M.classify(mcs.iloc[::-1].reset_index(drop=True), lct.iloc[::-1].reset_index(drop=True))
    assert acc2.equals(acc)                                                   # deterministic whatever the input order
    inst = Y.installations(m, l, ["2025-04", "2025-09"])
    assert int(inst.B_MCS_PLUS_LCT_UNCONFIRMED.sum()) == 2                    # both MCS installations counted, LCT duplicate not


def test_premises_siblings_are_reported_not_removed(tmp_path, geo):
    _, lct = lct_frame(tmp_path, geo, [R("A", "Heat Pump", "2025-04-03", "6", "kW", "1000000000001", "AB1 1AA"),
                                       R("B", "Heat Pump", "2025-04-03", "6", "kW", "1000000000001", "AB1 1AA")])   # same day, rating
    mcs = pd.DataFrame([mcs_rec("m1", "Heat Pump", "2025-04-01", "1000000000001", "AB1 1AA", geo=geo)])
    mc, lc, _, _ = M.classify(mcs, lct)
    inst = Y.installations(mc, lc, ["2025-04"])
    assert int(inst.B_MCS_PLUS_LCT_UNCONFIRMED.sum()) == 2                    # MCS + the unmatched LCT sibling (not silently dropped)
    s = Y.premises_siblings(inst, lc, "B_MCS_PLUS_LCT_UNCONFIRMED")
    assert s.lct_records.sum() == 1 and s.sibling_same_day.sum() == 1 and s.sibling_same_day_same_rating.sum() == 1


def test_gap_band_evidence_separates_confirm_window_from_possible(tmp_path, geo):
    _, lct = lct_frame(tmp_path, geo, [R("A", "Solar PV", "2025-04-05", "4", "kW", "1000000000001", "AB1 1AA"),
                                       R("B", "Solar PV", "2025-11-01", "4", "kW", "1000000000002", "AB1 1AA")])
    mcs = pd.DataFrame([mcs_rec("m1", "Solar PV", "2025-04-01", "1000000000001", "AB1 1AA", kw=4.0, geo=geo),
                        mcs_rec("m2", "Solar PV", "2025-04-01", "1000000000002", "AB1 1AA", kw=4.0, geo=geo)])
    g = Y.gap_band_evidence(mcs, lct).set_index("gap_band_days")
    assert g.mcs_lct_pairs["0-7"] == 1 and g.mcs_lct_pairs["184-366"] == 1
    assert bool(g.in_confirm_window["91-183"]) and not bool(g.in_confirm_window["184-366"])
    assert g.share_ratio_0_8_to_1_25["0-7"] == 1.0


def test_ons_supplement_adds_only_absent_exact_postcodes(tmp_path):
    from data_manager.mcs import geography as G
    main = tmp_path / "pc.csv"
    main.write_text("postcode,LSOA21CD\nAB1 1AA,L1\n", encoding="utf-8")
    ons = tmp_path / "ons.csv"
    ons.write_text("pcds,doterm,lsoa21cd\nAB1 1AA,,E01000999\nCD1 1AA,202001,E01000002\nEH1 1AA,,S01000001\nZZ9 9ZZ,,\n"
                   "CD1 1AA,,E01000002\n", encoding="utf-8")
    out = tmp_path / "sup.csv"
    info = G.build_ons_supplement(str(ons), str(main), str(out))
    assert info == {"rows": 1, "skipped_in_main": 1, "skipped_no_lsoa": 2}
    assert out.read_text(encoding="utf-8").splitlines() == ["postcode,LSOA21CD", "CD11AA,E01000002"]   # terminated postcodes kept
    dno = tmp_path / "dno.csv"
    dno.write_text("LSOA21CD,LAD22CD,LAD22NM,Majority Licence area\nL1,E1,Alpha,EPN\nE01000002,E2,Beta,SPN\n", encoding="utf-8")
    laep = tmp_path / "laep.csv"
    laep.write_text("ID_CODE,NAME,LAEP\nE1,Alpha,\nE2,Beta,\n", encoding="utf-8")
    g = Geography({"postcode_lsoa": str(main), "lsoa_dno": str(dno), "la_laep": str(laep), "postcode_supplement": str(out)})
    assert g.locate("AB1 1AA")[2] == "L1"                                      # never overrides the main lookup
    assert g.locate("CD1 1AA")[0] == "UKPN" and g.postcode_supplemented == 1
    assert g.locate("CD1 1AB")[0] == "POSTCODE_NOT_IN_LOOKUP"                  # no district / sector inference
    assert "postcode_supplement" not in G.default_paths(str(tmp_path))         # only used once the approved file is placed
    (tmp_path / "lookups").mkdir()
    (tmp_path / G.SUPPLEMENT_FILE).write_text("postcode,LSOA21CD\n", encoding="utf-8")
    assert G.default_paths(str(tmp_path))["postcode_supplement"].endswith("postcode_lsoa21_ons_supplement.csv")


def test_candidate_qa_flags_mixed_geography_and_ecr_sites_in_small_scale(tmp_path, geo):
    st = Store(root=str(tmp_path / "ws"), geo=geo, repo_root=str(tmp_path)).ensure()
    s, _ = st.add_upload(write_csv(tmp_path / "a.csv", [row("2025-04-02", mpan="1000000000009")]), "UKPN Data for April 2025.csv")
    st.register(s["source_id"], "reviewer")
    lct = MF.lct_file(tmp_path / "lct.csv", [R("K1", "Solar PV", "2025-04-12", "40", "kW", "1030000000001", "AB1 1AA")])  # ECR R1's MPAN
    ecr = MF.ecr_file(tmp_path / "ecr.csv")
    kw = dict(lct_path=lct, published_dir=str(tmp_path / "none"), dfes_paths={}, ecr_path=ecr, progress=lambda *_: None)
    m = CAND.build(st, **kw)
    d = st.path("candidates", m["candidate_id"])
    qa = pd.read_csv(os.path.join(d, "qa.csv")).set_index("check")
    assert not qa.passed["no_ecr_site_in_small_scale"] and "1 MPAN matches" in qa.detail["no_ecr_site_in_small_scale"]
    assert qa.passed["sources_use_current_geography"] and qa.passed["recommended_series_reconciles"]
    rec = pd.read_csv(os.path.join(d, "recommended_dno_monthly.csv"))
    assert set(rec.policy) == {Y.RECOMMENDED["policy"]} and rec.period.min() == Y.STOCK_START
    assert m["recommended"]["policy"] == "B_MCS_PLUS_LCT_UNCONFIRMED" and "PROPOSED" in m["recommended"]["status"]
    # the same sources read with a different lookup: the candidate must say the months are not comparable
    other = Geography({**geo.paths, "postcode_supplement": MF.lct_file(tmp_path / "sup.csv", [{"postcode": "QQ1 1QQ", "LSOA21CD": "L1"}])})
    st2 = Store(root=st.root, geo=other, repo_root=str(tmp_path))
    m2 = CAND.build(st2, **kw)
    qa2 = pd.read_csv(os.path.join(st2.path("candidates", m2["candidate_id"]), "qa.csv")).set_index("check")
    assert not qa2.passed["sources_use_current_geography"] and s["source_id"] in qa2.detail["sources_use_current_geography"]
    for c in ("solar_connection_reconciles", "mcs_connection_route_joined", "mcs_capacity_not_used_for_threshold",
              "solar_series_reconciles", "solar_total_is_mcs_plus_lct_additions", "solar_size_filter_le4",
              "solar_lct_additions_mpan_not_in_mcs", "solar_every_record_counted_or_excluded_once",
              "solar_mcs_import_and_non_connected_never_counted", "solar_fallback_months_reported"):
        assert qa.passed[c], c


def test_reanalysis_with_a_supplemented_lookup_keeps_registration_and_provenance(tmp_path, geo):
    from data_manager.mcs.store import SourceError
    st = Store(root=str(tmp_path / "ws"), geo=geo, repo_root=str(tmp_path)).ensure()
    s, _ = st.add_upload(write_csv(tmp_path / "a.csv", [row("2025-04-02", pc="QQ1 1QQ"), row("2025-04-03")]), "UKPN Data for April 2025.csv")
    st.register(s["source_id"], "reviewer")
    orig = st.original_path(s)
    orig_sha = hashlib.sha256(open(orig, "rb").read()).hexdigest()
    old_rec = open(st.records_path(s["source_id"]), "rb").read()
    sup = MF.lct_file(tmp_path / "sup.csv", [{"postcode": "QQ1 1QQ", "LSOA21CD": "L1"}, {"postcode": "AB1 1AA", "LSOA21CD": "L2"}])
    st2 = Store(root=st.root, geo=Geography({**geo.paths, "postcode_supplement": sup}), repo_root=str(tmp_path))
    with pytest.raises(SourceError, match="reviewer name and a reason"):
        st2.reanalyse(s["source_id"], "", "")
    n = st2.reanalyse(s["source_id"], "reviewer", "ONS exact-postcode supplement adopted")
    assert n["status"] == "REGISTERED" and n["classification"]["months"] == ["2025-04"]
    rec = pd.read_csv(st2.records_path(s["source_id"]), dtype=str, keep_default_na=False)
    assert set(rec.scope_status) == {"UKPN"}                                   # QQ1 1QQ recovered
    assert rec.set_index("postcode").lsoa21cd["AB11AA"] == "L1"               # an existing assignment is never overridden
    h = n["reanalyses"][0]
    assert open(os.path.join(st2.root, h["history"], "records.csv"), "rb").read() == old_rec       # previous records kept
    assert hashlib.sha256(open(orig, "rb").read()).hexdigest() == orig_sha                         # original untouched
    assert n["profile"]["geography_lookups"] == st2.geo.sha and any(e["action"] == "reanalysed" for e in st2.events())
    m = CAND.build(st2, lct_path=str(tmp_path / "none.csv"), published_dir=str(tmp_path / "none"), dfes_paths={},
                   ecr_path=str(tmp_path / "no.csv"), progress=lambda *_: None)
    qa = pd.read_csv(os.path.join(st2.path("candidates", m["candidate_id"]), "qa.csv")).set_index("check")
    assert qa.passed["sources_use_current_geography"]
    s2, _ = st2.add_upload(write_csv(tmp_path / "b.csv", [row("2025-05-02")]), "UKPN Data for May 2025.csv")
    with pytest.raises(SourceError, match="only registered sources"):
        st2.reanalyse(s2["source_id"], "reviewer", "x")


# ---------------------------------------------------------------- G98 / G99 (user-approved thresholds)
def _gen_rows(tmp_path):
    from data_manager.mcs import connection as C
    def g(key, type_, date, kw, mpan, phases, status="Connected", init="", cat="Generation"):
        r = R(key, type_, date, kw, "kW", mpan, "AB1 1AA", status=status)
        r.update(No_Phases=phases, Initiate_Request=init, Category=cat)
        return r
    rows = [g("S1", "Solar PV", "2025-05-01", "3.68", "1000000000001", "1"),          # single-phase at the limit -> G98
            g("S2", "Solar PV", "2025-05-01", "3.69", "1000000000002", "1"),          # just above -> G99
            g("S3", "Solar PV", "2025-05-01", "11.04", "1000000000003", "3"),         # three-phase at the limit -> G98
            g("S4", "Solar PV", "2025-05-01", "11.05", "1000000000004", "3"),         # -> G99
            g("S5", "Solar PV", "2025-05-01", "3.0", "1000000000005", "1"),
            g("B5", "Battery Storage", "2025-01-01", "3.0", "1000000000005", "1", cat="Generation + Demand"),  # aggregate 6.0 -> G99
            g("S6", "Solar PV", "2025-05-01", "3.0", "1000000000006", "1"),
            g("M6", "Solar Photovoltaic", "2020-01-01", "4.0", "1000000000006", "", init="MCS_Import"),  # DC only: aggregate incomplete
            g("S7", "Solar PV", "2025-05-01", "3.0", "1000000000007", "0"),          # phase unknown -> UNKNOWN
            g("H7", "Air Source Heat Pump", "2025-01-01", "9", "1000000000007", "1"),  # demand: never part of the aggregate
            g("S8", "Solar PV", "2025-05-01", "3.0", "1000000000008", ""),
            g("B8", "Battery Storage", "2024-01-01", "2.0", "1000000000008", "3", cat="Generation + Demand")]  # premises phase 3
    return C, C.load_lct_generation(MF.lct_file(tmp_path / "gen.csv", rows))


def test_g98_g99_thresholds_use_aggregate_ac_capacity_and_phase(tmp_path):
    C, gen = _gen_rows(tmp_path)
    assert gen.set_index("Key").ac_kw.isna()["M6"]                            # MCS_Import kWp is not an AC rating
    assert "H7" not in set(gen.Key)
    ev = C.lct_ac_evidence({"S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8"}, gen).set_index("Key")
    assert ev.ac_class.to_dict() == {"S1": "G98", "S2": "G99", "S3": "G98", "S4": "G99", "S5": "G99", "S6": "UNKNOWN",
                                     "S7": "UNKNOWN", "S8": "G98"}
    assert ev.ac_basis["S6"] == "AGGREGATE_INCOMPLETE" and ev.ac_basis["S7"] == "NO_PHASE" and ev.phase_basis["S8"] == "PREMISES"
    assert ev.aggregate_ac_kw["S5"] == 6.0


def test_solar_le4_series_counts_mcs_and_lct_additions_by_size_and_mpan():
    """Approved by user 2026-12-10 (S2-S4): per-record <= 4 kW filter for both sources; LCT duplicates by MPAN in any month, any size;
    fallback b (approved by user 2026-12-14): Policy B POSSIBLE match to an MCS record with an unusable MPAN (a CONFIRMED match class
    alone no longer removes anything); MCS_IMPORT and non-Connected rows never counted."""
    from data_manager.mcs import connection as C
    base = {"technology": "Solar PV", "dno": "EPN", "lad22cd": "E1", "laep": "X", "lsoa21cd": "L1", "date": "", "status": "Connected",
            "counted_status": True, "mcs_import": False, "partner": "", "postcode": ""}
    rows = [("MCS", "m1", "2025-05", 4.0, "DISTINCT"), ("MCS", "m2", "2025-05", 4.01, "DISTINCT"), ("MCS", "m3", "2025-05", None, "DISTINCT"),
            ("MCS", "m4", "2025-05", 0.0, "DISTINCT"), ("MCS", "m5", "2025-05", 3.0, "DISTINCT"),     # m5: exact duplicate row
            ("LCT", "k1", "2025-05", 4.0, "DISTINCT"), ("LCT", "k2", "2025-05", 4.01, "DISTINCT"), ("LCT", "k3", "2025-05", None, "DISTINCT"),
            ("LCT", "k4", "2025-05", 3.0, "DISTINCT"),                 # MPAN of an MCS record two years earlier and 10 kW: duplicate
            ("LCT", "k5", "2025-12", 3.0, "CONFIRMED"),                # fallback month, POSSIBLE-type match to mU (postcode PU): duplicate
            ("LCT", "k6", "2025-11", 3.0, "CONFIRMED"),                # no unusable-MPAN MCS record at its postcode: counted
            ("LCT", "k7", "2025-12", 3.0, "POSSIBLE"),                 # Policy B partner mU, but mU already removes k5 (closer date): counted
            ("LCT", "k8", "2025-05", 3.0, "DISTINCT"), ("LCT", "k9", "2025-05", 3.0, "DISTINCT"), ("LCT", "k10", "2026-02", 3.0, "DISTINCT")]
    inst = pd.DataFrame([{**base, "source": s, "record_id": r, "period": p, "kw": kw, "match_class": mc} for s, r, p, kw, mc in rows])
    inst["date"] = inst.period + "-15"
    inst.loc[inst.record_id.isin(["k5", "k7"]), "postcode"] = "PU"
    inst.loc[inst.record_id == "k5", "date"] = "2025-12-11"
    inst.loc[inst.record_id == "k7", "partner"] = "mU"
    inst.loc[inst.record_id == "k8", "mcs_import"] = True
    inst.loc[inst.record_id == "k9", ["status", "counted_status"]] = ["Offered", False]
    mu = pd.DataFrame([{"record_id": "mU", "date": "2025-12-10", "period": "2025-12", "postcode": "PU", "kw": 3.0, "mpan": "",
                        "mpan_status": "CORRUPTED_SCIENTIFIC"}])
    mpan = {"k1": "1000000000001", "k2": "1000000000002", "k4": "1999999999999", "k5": "1000000000005", "k6": "1000000000006",
            "k7": "1000000000007", "k8": "1000000000008", "k10": "1000000000010"}
    covered = [f"2025-{m:02d}" for m in range(4, 13)] + ["2026-01"]                            # 2026-02 not covered by the LCT vintage
    s = C.solar_le4_records(inst, mpan, {"1999999999999"}, ["2025-12"], covered, {"m5"}, mu).set_index("record_id")
    assert s.solar_series.to_dict() == {"m1": "SOLAR_MCS_LE4", "m2": "", "m3": "", "m4": "", "m5": "", "k1": "SOLAR_LCT_ADDITIONS_LE4", "k2": "",
                                        "k3": "", "k4": "", "k5": "", "k6": "SOLAR_LCT_ADDITIONS_LE4", "k7": "SOLAR_LCT_ADDITIONS_LE4",
                                        "k8": "", "k9": "", "k10": ""}
    assert s.exclusion_reason.to_dict() == {"m1": "", "m2": "MCS_ABOVE_4KW", "m3": "MCS_CAPACITY_UNKNOWN", "m4": "MCS_CAPACITY_UNKNOWN",
                                            "m5": "MCS_EXACT_DUPLICATE", "k1": "", "k2": "LCT_ABOVE_4KW", "k3": "LCT_CAPACITY_UNKNOWN",
                                            "k4": "LCT_MCS_MPAN_DUPLICATE", "k5": "LCT_FALLBACK_POLICY_B_DUPLICATE", "k6": "", "k7": "",
                                            "k8": "LCT_MCS_IMPORT", "k9": "LCT_STATUS_NOT_COUNTED", "k10": "LCT_MONTH_NOT_COVERED"}
    assert s.possible_match_unusable_mcs_mpan["k7"] and not s.possible_match_unusable_mcs_mpan["k6"]
    assert bool(((s.solar_series != "") ^ (s.exclusion_reason != "")).all())
    t = C.le4_totals(s.reset_index(), {"dno": ["dno"]})["dno"].set_index(["solar_series", "period"])
    assert t.installs[("SOLAR_TOTAL_LE4", "2025-05")] == 2 and t.kw[("SOLAR_TOTAL_LE4", "2025-05")] == 8.0          # m1 + k1
    assert (t.installs_mcs[("SOLAR_TOTAL_LE4", "2025-05")], t.installs_lct[("SOLAR_TOTAL_LE4", "2025-05")]) == (1, 1)
    assert t.installs[("SOLAR_TOTAL_LE4", "2025-12")] == 1 and t.lct_in_fallback_months[("SOLAR_TOTAL_LE4", "2025-12")] == 1


def test_size_status_boundary_and_units():
    from data_manager.mcs import connection as C
    assert C.size_status([4.0, 4.01, None, 0.0, 3.9999999, 4.0000001, -1, "x"]).tolist() == [
        "LE4", "ABOVE_4KW", "CAPACITY_UNKNOWN", "CAPACITY_UNKNOWN", "LE4", "LE4", "CAPACITY_UNKNOWN", "CAPACITY_UNKNOWN"]
    assert C.LE4_KW == 4.0 and C.SOLAR_METHOD_VERSION == "solar-le4-mpan/2"
    words = " ".join(map(str, [CAND.PRESENTATION["Solar PV"], CAND.DECISIONS, C.SERIES, C.SERIES_ASSUMPTION, Y.RECOMMENDED["solar_series"]]))
    assert "kWp" not in words and " DC" not in words and "4-150" not in words.replace("4-150 kW band is removed", "")      # S1 / S5 relabel


def test_le4_rule_unit_conversion_w_mw_kwp_unknown(tmp_path, geo):
    """Sentinel F6: LCT Generation_Rating + Unit converted to kW (matching.load_lct) and then classified by size_status (<= 4 kW)."""
    from data_manager.mcs import connection as C
    _, lct = lct_frame(tmp_path, geo, [
        R("W1", "Solar PV", "2025-04-10", "4000", "W", "1000000000001", "AB1 1AA"),        # 4.0 kW: in
        R("W2", "Solar PV", "2025-04-10", "4001", "W", "1000000000002", "AB1 1AA"),        # 4.001 kW: out
        R("M1", "Solar PV", "2025-04-10", "0.004", "MW", "1000000000003", "AB1 1AA"),      # 4.0 kW: in
        R("M2", "Solar PV", "2025-04-10", "0.0041", "MW", "1000000000004", "AB1 1AA"),     # 4.1 kW: out
        R("P1", "Solar PV", "2025-04-10", "4", "kWp", "1000000000005", "AB1 1AA"),         # kWp treated as kW: in
        R("P2", "Solar PV", "2025-04-10", "4.5", "kWp", "1000000000006", "AB1 1AA"),       # out
        R("U1", "Solar PV", "2025-04-10", "3", "kVA", "1000000000007", "AB1 1AA")])        # unknown unit: unknown (never <= 4 kW)
    s = lct.set_index("record_id")
    assert s.kw[["W1", "W2", "M1", "M2", "P1", "P2"]].round(6).tolist() == [4.0, 4.001, 4.0, 4.1, 4.0, 4.5]
    assert pd.isna(s.kw["U1"]) and s.capacity_status["U1"] == "UNKNOWN_UNIT"
    got = dict(zip(s.index, C.size_status(s.kw).tolist()))
    assert got == {"W1": "LE4", "W2": "ABOVE_4KW", "M1": "LE4", "M2": "ABOVE_4KW", "P1": "LE4", "P2": "ABOVE_4KW", "U1": "CAPACITY_UNKNOWN"}


def test_mcs_records_are_never_classified_from_dc_kwp(tmp_path):
    C, gen = _gen_rows(tmp_path)
    base = {"technology": "Solar PV", "period": "2025-05", "dno": "EPN", "lad22cd": "E1", "laep": "", "lsoa21cd": "L1",
            "A_MCS_ONLY": True, "B_MCS_PLUS_LCT_UNCONFIRMED": True, "C_MCS_PLUS_LCT_DISTINCT": True}
    inst = pd.DataFrame([
        {**base, "source": "MCS", "record_id": "aaa:2", "kw": 9.9, "match_class": "DISTINCT", "partner": ""},     # notify route, 9.9 kWp
        {**base, "source": "MCS", "record_id": "aaa:3", "kw": 2.0, "match_class": "DISTINCT", "partner": ""},     # apply route, 2 kWp
        {**base, "source": "MCS", "record_id": "aaa:4", "kw": 4.0, "match_class": "CONFIRMED", "partner": "S2"},  # notify, AC says G99
        {**base, "source": "MCS", "record_id": "aaa:5", "kw": 3.0, "match_class": "POSSIBLE", "partner": "S1"}])  # no route, possible only
    routes = pd.DataFrame({"record_key": ["aaa:2", "aaa:3", "aaa:4", "aaa:5"], "route": ["NOTIFY_AFTER", "APPLY_BEFORE", "NOTIFY_AFTER", "NOT_STATED"]})
    s = C.classify_solar(inst, routes, gen).set_index("record_id")
    assert s.connection_class.to_dict() == {"aaa:2": "UNKNOWN", "aaa:3": "UNKNOWN", "aaa:4": "G99", "aaa:5": "UNKNOWN"}
    assert s.connection_basis["aaa:2"] == "MCS_NOTIFY_ROUTE_UNVERIFIED" and s.g98_if_notify_accepted["aaa:2"]   # sensitivity only
    assert s.connection_basis["aaa:3"] == "MCS_APPLY_ROUTE_NO_AC"                            # 2 kWp DC never makes it G98
    assert s.connection_flags["aaa:4"] == "DECLARATION_CONFLICT"
    assert pd.isna(s.phase["aaa:5"])                                                         # POSSIBLE partners lend no AC evidence

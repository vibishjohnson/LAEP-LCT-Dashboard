"""
Phase 19: MCS upload, source QA, expanding history and DRAFT Heat Pump / Solar PV candidates.

Every test runs in a temporary workspace with fixture lookups; nothing reads or writes the repository's live
datasets (the real-file smoke test is opt-in: LCT_MCS_REAL_SMOKE=1).
"""
import csv
import datetime as dt
import hashlib
import io
import json
import os
import stat
import sys

import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from data_manager.mcs import candidate as CAND  # noqa: E402
from data_manager.mcs import contract as K  # noqa: E402
from data_manager.mcs import matching as M  # noqa: E402
from data_manager import lct_register as LR  # noqa: E402
from data_manager.mcs.geography import Geography  # noqa: E402
from data_manager.mcs.store import SourceError, Store  # noqa: E402
import mcs_fixtures as MF  # noqa: E402

HEADER = ["Commissioning Date", "Postcode", "Local Authority", "MPAN", "Total Installed Capacity", "Installation Company Name",
          "Technology Type", "Installation Type"]
HP, PV = "Air Source Heat Pump", "Solar Photovoltaic"


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


@pytest.fixture
def geo(tmp_path):
    d = tmp_path / "lookups"
    d.mkdir()
    (d / "pc.csv").write_text("postcode,LSOA21CD\nAB1 1AA,L1\nAB1 1AB,L2\nAB1 1AC,L3\nZZ1 1ZZ,L9\nAB1 1AD,L4\n", encoding="utf-8")
    (d / "dno.csv").write_text("LSOA21CD,LAD22CD,LAD22NM,Majority Licence area\n"
                               "L1,E1,Alpha,EPN\nL1,E1,Alpha,EPN\nL2,E2,Beta,SPN\nL3,,,EPN\nL4,E1,Alpha,LPN\nL9,N1,North,NPG\n", encoding="utf-8")
    (d / "laep.csv").write_text("ID_CODE,NAME,LAEP\nE1,Alpha,LAEP-X\nE2,Beta,\n", encoding="utf-8")
    return Geography({"postcode_lsoa": str(d / "pc.csv"), "lsoa_dno": str(d / "dno.csv"), "la_laep": str(d / "laep.csv")})


@pytest.fixture
def store(tmp_path, geo):
    return Store(root=str(tmp_path / "ws"), geo=geo, repo_root=str(tmp_path)).ensure()


def write_csv(path, rows, header=HEADER):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow(r)
    return str(path)


def row(date, pc="AB1 1AA", tech=HP, cap="5", mpan="1012345678901", la="Alpha"):
    return [date, pc, la, mpan, cap, "Installer Ltd", tech, "Domestic"]


def april(extra=()):
    return [row("2025-04-01", mpan="1000000000001"), row("2025-04-02", mpan="1000000000002"), row("2025-04-03", tech=PV, cap="4.2"),
            row("02/04/2025", pc="AB1 1AB", tech=PV, cap=""), row("2025-04-05", pc="ZZ1 1ZZ"), row("2025-04-06", pc="XX9 9XX"),
            row("2025-04-07", pc=""), row("2025-04-08", pc="AB1 1AC"), row("2025-04-09", pc="AB1 1AD", cap="0"),
            row("2025-04-01", mpan="1000000000001"), *extra]          # row 10: exact copy of the first


def month_rows(m, n_hp=3, n_pv=2):
    return [row(f"{m}-1{i}", mpan=f"20000000{m[-2:]}{i:03d}") for i in range(n_hp)] + [row(f"{m}-2{i}", tech=PV) for i in range(n_pv)]


# ---------------------------------------------------------------- contract
def test_capacity_units_and_unknown_is_not_zero():
    assert K.parse_capacity("") == (None, "UNKNOWN")
    assert K.parse_capacity(None) == (None, "UNKNOWN")
    assert K.parse_capacity("0") == (0.0, "ZERO")
    assert K.parse_capacity("4.2") == (4.2, "VALID")
    assert K.parse_capacity("4.2 kWp") == (4.2, "VALID")
    assert K.parse_capacity("1.5 MW") == (1500.0, "LARGE")
    assert K.parse_capacity("0.5MW") == (500.0, "VALID")
    assert K.parse_capacity("3500 W") == (3.5, "VALID")
    assert K.parse_capacity("1,200") == (1200.0, "LARGE")
    assert K.parse_capacity("five") == (None, "INVALID")
    assert K.parse_capacity("5 litres") == (None, "INVALID")


def test_dates_mpan_postcode_technology_filename():
    assert K.parse_date("2025-04-01") == ("2025-04-01", "VALID")
    assert K.parse_date("2025-04-01T00:00:00") == ("2025-04-01", "VALID")
    assert K.parse_date("2025-04-01 00:00:00") == ("2025-04-01", "VALID")
    assert K.parse_date("02/04/2025") == ("2025-04-02", "VALID")
    assert K.parse_date("31/12/2025 06:11") == ("2025-12-31", "VALID")
    assert K.parse_date("31/02/2025") == (None, "INVALID")
    assert K.parse_date("April 2025") == (None, "INVALID")
    assert K.parse_date("") == (None, "BLANK")
    assert K.mpan_status("2.70001E+12") == (None, "CORRUPTED_SCIENTIFIC")
    assert K.mpan_status("1012345678901") == ("1012345678901", "VALID")
    assert K.mpan_status("1012345678901.0") == ("1012345678901", "VALID")
    assert K.mpan_status("") == (None, "MISSING")
    assert K.mpan_status("123") == (None, "INVALID")
    assert K.norm_postcode(" ab1 1aa ") == ("AB11AA", "OK")
    assert K.norm_postcode("not a postcode")[1] == "POSTCODE_INVALID"
    assert K.classify_technology("Ground/Water Source Heat Pump") == ("Heat Pump", "Ground/water source")
    assert K.classify_technology("Solar PV")[0] == "Solar PV"
    assert K.classify_technology("Battery Storage")[0] == "Battery Storage"
    assert K.classify_technology("Solar Thermal")[0] == "Other MCS"
    assert K.classify_technology("Tidal")[0] == "UNRECOGNISED"
    assert K.month_from_filename("UKPN Data for April 2025.xlsx") == "2025-04"
    assert K.month_from_filename("UKPN_Data_for_December_2025.csv") == "2025-12"
    assert K.month_from_filename("extract.csv") is None


def test_geography_lookup_checks(geo):
    c = geo.checks()
    assert c["ukpn_lsoas"] == 4 and c["ukpn_lsoas_by_dno"] == {"EPN": 2, "LPN": 1, "SPN": 1}
    assert c["ukpn_lsoas_without_lad"] == 1 and c["ukpn_lads_with_laep"] == 1
    assert geo.locate("AB1 1AA") == ("UKPN", "AB11AA", "L1", "EPN", "E1", "LAEP-X")
    assert geo.locate("AB11AB")[0] == "UKPN" and geo.locate("AB11AB")[5] == ""        # LA without LAEP is legitimate
    assert geo.locate("AB1 1AC")[0] == "UKPN_GEOGRAPHY_INCOMPLETE"
    assert geo.locate("ZZ1 1ZZ")[0] == "OUTSIDE_UKPN"
    assert geo.locate("XX9 9XX")[0] == "POSTCODE_NOT_IN_LOOKUP"
    assert geo.locate("")[0] == "POSTCODE_BLANK"
    assert geo.possible_ukpn("AB19ZZ") and not geo.possible_ukpn("ZZ19ZZ") and not geo.possible_ukpn("")


# ---------------------------------------------------------------- ingestion and source QA
def test_monthly_csv_profile_scope_and_nothing_dropped(store, tmp_path):
    p = write_csv(tmp_path / "UKPN Data for April 2025.csv", april())
    s, dup = store.add_upload(p, "UKPN Data for April 2025.csv")
    assert dup is None and s["status"] == "ANALYSED"
    assert s["classification"]["kind"] == "MONTHLY_EXTRACT" and s["classification"]["months"] == ["2025-04"]
    pr = s["profile"]
    assert pr["rows"] == 10
    assert pr["ukpn"]["rows"] == 6                       # AB11AA x4 (incl. exact copy), AB11AB, AB11AD
    assert pr["ukpn"]["outside_ukpn"] == 1 and pr["ukpn"]["unlocated"] == 2 and pr["ukpn"]["geography_incomplete"] == 1
    assert pr["ukpn"]["by_dno"] == {"EPN": 4, "SPN": 1, "LPN": 1}
    assert pr["exact_duplicate_rows_within_file"] == 1
    assert pr["capacity_status"]["UNKNOWN"] == 1 and pr["capacity_status"]["ZERO"] == 1
    assert pr["ukpn_month_technology"] == {"2025-04|Heat Pump": 4, "2025-04|Solar PV": 2}
    assert pr["ukpn_kw_month_technology"]["2025-04|Solar PV"] == 4.2   # unknown capacity is not added as zero
    rec = pd.read_csv(store.records_path(s["source_id"]), dtype=str, keep_default_na=False)
    assert len(rec) == 10                                 # every row kept with a status
    assert (rec.duplicate_of_row != "").sum() == 1
    assert rec.loc[rec.capacity_status == "UNKNOWN", "capacity_kw"].tolist() == [""]
    assert any("exact copies" in f for f in pr["flags"]) and any("without a local authority" in f for f in pr["flags"])
    assert pr["ukpn"]["unmatched_in_ukpn_postcode_districts"] == {}


def test_unmatched_postcode_in_ukpn_district_is_flagged_not_counted(store, tmp_path):
    p = write_csv(tmp_path / "a.csv", april([row("2025-04-12", pc="AB1 9ZZ")]))
    s, _ = store.add_upload(p, "UKPN Data for April 2025.csv")
    pr = s["profile"]
    assert pr["ukpn"]["rows"] == 6 and pr["ukpn"]["unmatched_in_ukpn_postcode_districts"] == {"Heat Pump": 1}
    assert any("possible UKPN records" in f for f in pr["flags"])
    rec = pd.read_csv(store.records_path(s["source_id"]), dtype=str, keep_default_na=False)
    assert rec.unmatched_in_ukpn_district.tolist().count("Y") == 1   # XX9 9XX (no UKPN district) is not flagged


def test_duplicate_upload_is_recognised_and_original_immutable(store, tmp_path):
    p = write_csv(tmp_path / "a.csv", april())
    s1, _ = store.add_upload(p, "UKPN Data for April 2025.csv")
    s2, dup = store.add_upload(p, "renamed copy April 2025.csv")
    assert dup == s1["source_id"] and s2["source_id"] == s1["source_id"]
    assert len(store.sources()) == 1 and len(os.listdir(store.path("originals"))) == 1
    orig = store.original_path(s1)
    assert sha(orig) == sha(p) == s1["sha256"]
    assert not os.stat(orig).st_mode & stat.S_IWRITE
    assert [e["action"] for e in store.events()] == ["uploaded", "analysed", "duplicate_upload_recognised"]


def test_hashes_and_records_reproducible(geo, tmp_path):
    p = write_csv(tmp_path / "a.csv", april())
    a = Store(root=str(tmp_path / "w1"), geo=geo, repo_root=str(tmp_path)).add_upload(p, "UKPN Data for April 2025.csv")[0]
    b = Store(root=str(tmp_path / "w2"), geo=geo, repo_root=str(tmp_path)).add_upload(p, "UKPN Data for April 2025.csv")[0]
    assert a["sha256"] == b["sha256"] and a["profile"]["records_sha256"] == b["profile"]["records_sha256"]


def _xlsx(path, rows, header_offset=0, sheet="Sheet1"):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    for _ in range(header_offset):
        ws.append(["UKPN Data", None])
    ws.append(HEADER)
    for r in rows:
        ws.append([float(c) if i == 4 and c not in ("",) else (c or None) for i, c in enumerate(r)])
    wb.save(path)
    return str(path)


@pytest.mark.parametrize("ext", [".xlsx", ".xlsm"])
def test_spreadsheet_formats_match_csv(store, tmp_path, ext):
    rows = month_rows("2025-05")
    x = _xlsx(tmp_path / f"m{ext}", rows, header_offset=2, sheet="Sheet2")
    s, _ = store.add_upload(x, f"UKPN Data for May 2025{ext}")
    assert s["status"] == "ANALYSED", s
    assert s["profile"]["format"] == "xlsx" and s["profile"]["header_row"] == 3
    assert s["profile"]["ukpn_month_technology"] == {"2025-05|Heat Pump": 3, "2025-05|Solar PV": 2}
    c = store.add_upload(write_csv(tmp_path / "m.csv", rows), "UKPN Data for May 2025.csv")[0]
    assert c["profile"]["ukpn_kw_month_technology"] == s["profile"]["ukpn_kw_month_technology"]


def test_ods_format(store, tmp_path):
    pytest.importorskip("odf")
    p = str(tmp_path / "m.ods")
    pd.DataFrame(month_rows("2025-05"), columns=HEADER).to_excel(p, engine="odf", index=False)
    s, _ = store.add_upload(p, "UKPN Data for May 2025.ods")
    assert s["status"] == "ANALYSED" and s["profile"]["format"] == "ods"
    assert s["profile"]["ukpn_month_technology"] == {"2025-05|Heat Pump": 3, "2025-05|Solar PV": 2}


def test_not_an_mcs_file_and_unsupported_type(store, tmp_path):
    p = write_csv(tmp_path / "x.csv", [["a", "b"]], header=["foo", "bar"])
    s, _ = store.add_upload(p, "x.csv")
    assert s["status"] == "INVALID" and s["profile"]["classification"]["kind"] == "INVALID"
    with pytest.raises(SourceError):
        store.register(s["source_id"], "reviewer")
    with pytest.raises(SourceError):
        store.add_upload(p, "x.txt")


def test_name_content_mismatch_needs_classification(store, tmp_path):
    p = write_csv(tmp_path / "a.csv", april())
    s, _ = store.add_upload(p, "UKPN Data for May 2025.csv")
    assert s["status"] == "NEEDS_CLASSIFICATION" and s["classification"] is None
    with pytest.raises(SourceError):
        store.register(s["source_id"], "reviewer")
    with pytest.raises(SourceError):
        store.classify(s["source_id"], "MONTHLY_EXTRACT", ["2025-04"], "", "reviewer")      # reason required
    with pytest.raises(SourceError):
        store.classify(s["source_id"], "MONTHLY_EXTRACT", ["2025-05"], "x", "reviewer")     # month not in the file
    s = store.classify(s["source_id"], "MONTHLY_EXTRACT", ["2025-04"], "file misnamed; content is April", "reviewer")
    assert store.register(s["source_id"], "reviewer")["status"] == "REGISTERED"


def test_multi_month_file_needs_reviewer_and_only_chosen_months_count(store, tmp_path):
    p = write_csv(tmp_path / "a.csv", month_rows("2025-04") + month_rows("2025-05") + month_rows("2025-06"))
    s, _ = store.add_upload(p, "MCS extract Q2.csv")
    assert s["status"] == "NEEDS_CLASSIFICATION" and s["proposed_classification"]["months"] == ["2025-04", "2025-05", "2025-06"]
    s = store.classify(s["source_id"], "MULTI_MONTH_EXTRACT", ["2025-05", "2025-06"], "April supplied separately", "reviewer")
    store.register(s["source_id"], "reviewer")
    recs, cov = CAND.history(store)
    assert sorted(recs.period.unique()) == ["2025-05", "2025-06"]
    assert cov.month.tolist() == ["2025-05", "2025-06"]


# ---------------------------------------------------------------- expanding history
def _reg(store, tmp_path, name, rows, **kw):
    s, _ = store.add_upload(write_csv(tmp_path / (name + ".csv"), rows), name + ".csv")
    assert s["status"] == "ANALYSED", s
    return store.register(s["source_id"], "reviewer", **kw)


def test_append_months_and_missing_month_flagged(store, tmp_path):
    _reg(store, tmp_path, "UKPN Data for April 2025", month_rows("2025-04"))
    _reg(store, tmp_path, "UKPN Data for June 2025", month_rows("2025-06"))
    recs, cov = CAND.history(store)
    assert cov.month.tolist() == ["2025-04", "2025-05", "2025-06"]
    assert cov.status.tolist() == ["COVERED", "MISSING", "COVERED"]
    assert "completeness not established" in cov.note.iloc[-1]
    assert len(recs) == 10
    assert CAND.history(store, records=False)[1].equals(cov)          # page coverage (profiles) = record-level coverage


def test_low_volume_month_is_flagged_not_dropped(store, tmp_path):
    for m in ("2025-04", "2025-05", "2025-06"):
        _reg(store, tmp_path, f"m{m}", month_rows(m, n_hp=10, n_pv=10))
    _reg(store, tmp_path, "m2025-07", month_rows("2025-07", n_hp=2, n_pv=10))
    _, cov = CAND.history(store)
    assert cov.set_index("month").status["2025-07"] == "LOW_VOLUME_FLAG"
    assert cov.set_index("month").ukpn_heat_pump["2025-07"] == 2


def test_overlap_refused_replacement_quantified_no_double_counting(store, tmp_path):
    old = _reg(store, tmp_path, "UKPN Data for April 2025", month_rows("2025-04", n_hp=3))
    s, _ = store.add_upload(write_csv(tmp_path / "rev.csv", month_rows("2025-04", n_hp=5)), "UKPN Data for April 2025 revised.csv")
    with pytest.raises(SourceError, match="already owned"):
        store.register(s["source_id"], "reviewer")
    with pytest.raises(SourceError, match="reason"):
        store.register(s["source_id"], "reviewer", replaces=[old["source_id"]])
    new = store.register(s["source_id"], "reviewer", replaces=[old["source_id"]], reason="MCS reissued April")
    assert store.source(old["source_id"])["status"] == "SUPERSEDED"
    rs = {r["technology"]: r for r in new["registration"]["restatement"][old["source_id"]]}
    assert rs["Heat Pump"]["installs_old"] == 3 and rs["Heat Pump"]["installs_new"] == 5 and rs["Heat Pump"]["installs_change"] == 2
    assert rs["Heat Pump"]["kw_change"] == 10.0
    recs, cov = CAND.history(store)
    assert (recs.technology == "Heat Pump").sum() == 5               # only the replacement counts
    assert set(recs.source_id) == {new["source_id"]}
    assert cov.ukpn_heat_pump.tolist() == [5]
    assert len(os.listdir(store.path("originals"))) == 2             # the superseded original is kept


def test_replacement_that_would_leave_a_gap_is_refused(store, tmp_path):
    s, _ = store.add_upload(write_csv(tmp_path / "q.csv", month_rows("2025-04") + month_rows("2025-05")), "q.csv")
    s = store.classify(s["source_id"], "MULTI_MONTH_EXTRACT", ["2025-04", "2025-05"], "two months", "reviewer")
    old = store.register(s["source_id"], "reviewer")
    with pytest.raises(SourceError, match="gap"):
        _reg(store, tmp_path, "UKPN Data for April 2025", month_rows("2025-04", n_hp=4), replaces=[old["source_id"]], reason="x")
    assert store.source(old["source_id"])["status"] == "REGISTERED"


def test_cannot_name_unrelated_source_as_replaced(store, tmp_path):
    a = _reg(store, tmp_path, "UKPN Data for April 2025", month_rows("2025-04"))
    s, _ = store.add_upload(write_csv(tmp_path / "may.csv", month_rows("2025-05")), "UKPN Data for May 2025.csv")
    with pytest.raises(SourceError, match="not overlapping"):
        store.register(s["source_id"], "reviewer", replaces=[a["source_id"]], reason="x")


# ---------------------------------------------------------------- candidates
@pytest.fixture
def comparison_inputs(tmp_path):
    pub = tmp_path / "published"
    integ = pub / "integration"
    integ.mkdir(parents=True)
    pd.DataFrame([{"period": "2025-04", "tech_type": "Heat Pump", "DNO": "EPN", "actual_install_count": 100, "actual_total_kw": 500},
                  {"period": "2025-04", "tech_type": "Solar PV", "DNO": "EPN", "actual_install_count": 50, "actual_total_kw": 200}]
                 ).to_csv(pub / "dashboard_comparison_dno_monthly.csv", index=False)
    pd.DataFrame([{"tech_type": "Heat Pump", "LAD22CD": "E1", "period": "2025-03", "dfes_opening_stock": 49548.0},
                  {"tech_type": "Heat Pump", "LAD22CD": "E2", "period": "2025-03", "dfes_opening_stock": 49548.0}]
                 ).to_csv(pub / "dashboard_comparison_la.csv", index=False)
    pd.DataFrame([{"period": "2025-04", "DNO": "EPN", "dfes_opening_stock": 49548.0}]).to_csv(integ / "hp_actuals_dno.csv", index=False)
    R = MF.lct_row
    lct = MF.lct_file(tmp_path / "LCT Register.csv", [
        R("K1", "Air Source Heat Pump", "2025-04-20", "5", "kW", "1000000000001", "AB1 1AA"),            # confirmed (MPAN+postcode+date)
        R("K2", "Heat Pump", "15/03/2025", "7", "KW", "1000000000002", "AB1 1AA"),                       # confirmed, 18 days apart (March)
        R("K3", "Solar PV", "2025-04-11", "0.004", "MW", "1900000000009", "AB1 1AB", dno="SPN", modified="2026-01-03"),   # distinct, MW -> 4 kW
        R("K4", "Solar PV", "2025-04-11", "4", "kW", "1900000000010", "ZZ1 1ZZ", dno="NPG", modified="2026-01-03"),       # outside UKPN
        R("K5", "EV Charging Point", "2025-04-11", "7", "kW", "1900000000011", "AB1 1AA", modified="2026-01-03"),         # not a candidate technology
        R("K6", "Solar PV", "2026-02-01", "4", "kW", "1900000000012", "AB1 1AA", modified="04/01/2026 06:11"),            # after the register vintage
        R("K7", "Heat Pump", "2025-04-15", "6", "kW", "1012345678901", "AB1 1AB", dno="SPN"),            # possible: MPAN of MCS row 9, postcode differs
        R("K8", "Heat Pump", "2025-04-16", "6", "kW", "1000000000099", "AB1 1AB", dno="SPN"),            # distinct, counted
        R("K9", "Heat Pump", "2025-04-17", "6", "kW", "1000000000098", "AB1 1AB", dno="SPN", status="Offered"),  # distinct, status not counted
        R("K10", "Solar PV", "2025-04-18", "2000", "kW", "1900000000013", "AB1 1AA"),                    # utility-scale: never small-scale
    ])
    dfes = {"Heat Pump": MF.dfes_workbook(tmp_path / "hp.xlsx", "Heat Pump", MF.HP_LSOA),
            "Solar PV": MF.dfes_workbook(tmp_path / "pv.xlsx", "Solar PV", MF.PV_LSOA)}
    return {"lct_path": lct, "published_dir": str(pub), "integration_dir": str(integ), "dfes_paths": dfes,
            "ecr_path": MF.ecr_file(tmp_path / "ecr_large.csv")}


def test_candidate_reconciles_classifies_overlap_and_is_deterministic(store, tmp_path, comparison_inputs):
    _reg(store, tmp_path, "UKPN Data for April 2025", april())
    before = {p: sha(os.path.join(dp, p)) for dp, _, fs in os.walk(comparison_inputs["published_dir"]) for p in fs}
    lct_before = sha(comparison_inputs["lct_path"])
    m1 = CAND.build(store, progress=lambda *_: None, **comparison_inputs)
    assert m1["status"].startswith("DRAFT") and "Disabled" in m1["publication"]
    assert m1["qa"]["passed"] == m1["qa"]["total"], pd.read_csv(os.path.join(store.path("candidates", m1["candidate_id"]), "qa.csv"))
    d = store.path("candidates", m1["candidate_id"])
    dno = pd.read_csv(os.path.join(d, "monthly_dno.csv"))
    hp = dno[dno.technology == "Heat Pump"].set_index("dno")
    assert hp.installs.to_dict() == {"EPN": 3, "LPN": 1}              # exact copy kept; incomplete-geography and out-of-scope excluded
    assert hp.exact_duplicate_rows.sum() == 1
    pv = dno[dno.technology == "Solar PV"].set_index("dno")
    assert pv.installs.to_dict() == {"EPN": 1, "SPN": 1} and pv.installs_capacity_unknown["SPN"] == 1 and pv.kw_known["SPN"] == 0
    assert len(pd.read_csv(os.path.join(d, "flagged_records.csv"))) == 1
    ov = pd.read_csv(os.path.join(d, "overlap.csv")).set_index("technology")
    # one-to-one: the exact copy of row 1 cannot claim the same LCT record; K2 (March) confirms row 2; K7 is POSSIBLE for row 9
    assert ov.mcs_confirmed["Heat Pump"] == 2 and ov.mcs_possible["Heat Pump"] == 1 and ov.mcs_distinct["Heat Pump"] == 1
    assert ov.lct_distinct["Heat Pump"] == 2 and ov.lct_distinct_not_counted_status["Heat Pump"] == 1
    pairs = pd.read_csv(os.path.join(d, "match_pairs.csv"), dtype=str)
    assert set(pairs.lct_id) == {"K1", "K2", "K7"} and pairs.set_index("lct_id")["class"]["K7"] == "POSSIBLE"
    lm = pd.read_csv(os.path.join(d, "lct_register_monthly.csv"))
    assert lm[(lm.technology == "Solar PV") & (lm.dno == "SPN")].kw_known.sum() == 4.0        # MW -> kW; NPG and EV excluded
    v = m1["lct_register"]
    assert v["rows"] == 10 and v["latest_installation_date"] == "2025-04-20" and v["latest_modified"] == "2026-01-04"
    assert v["date_status"]["AFTER_VINTAGE"] == 1 and v["status"]["Offered"] == 1
    cmp_ = pd.read_csv(os.path.join(d, "published_comparison.csv")).set_index("technology")
    hp_c, pv_c = cmp_.loc["Heat Pump"], cmp_.loc["Solar PV"]
    assert (hp_c.installs_A_MCS_ONLY, hp_c.installs_B_MCS_PLUS_LCT_UNCONFIRMED, hp_c.installs_C_MCS_PLUS_LCT_DISTINCT) == (4, 6, 5)
    assert (pv_c.installs_A_MCS_ONLY, pv_c.installs_B_MCS_PLUS_LCT_UNCONFIRMED, pv_c.installs_C_MCS_PLUS_LCT_DISTINCT) == (2, 3, 3)
    assert pv_c.kw_known_B_MCS_PLUS_LCT_UNCONFIRMED == pytest.approx(8.2)                     # 2 MW LCT record never counted
    assert hp_c.published_installs == 100
    hp_la = pd.read_csv(os.path.join(d, "hp_opening_la.csv"), keep_default_na=False).set_index("geography")
    assert hp_la.status["E1"] == "PARTIAL" and float(hp_la.opening_available["E1"]) == 105.0 and hp_la.status["E2"] == "UNAVAILABLE"
    assert hp_la.opening_available["E2"] == ""                                               # never zero, never a DNO total
    vs = pd.read_csv(os.path.join(d, "hp_opening_vs_published_la.csv")).set_index("geography")
    assert vs.loc[["E1", "E2"]].published_is_dno_total.all()                                 # published LA = Network/DNO total
    assert len(pd.read_csv(os.path.join(d, "ecr_solar_utility_monthly.csv"))) == 1
    # deterministic: same inputs -> same candidate, no rebuild
    m2 = CAND.build(store, progress=lambda *_: None, **comparison_inputs)
    assert m2["candidate_id"] == m1["candidate_id"] and m2["seal_sha256"] == m1["seal_sha256"]
    other = Store(root=str(tmp_path / "ws2"), geo=store.geo, repo_root=str(tmp_path)).ensure()
    for s in store.active():
        cp = tmp_path / "copy.csv"
        cp.write_bytes(open(store.original_path(s), "rb").read())
        n, _ = other.add_upload(str(cp), s["original_filename"])
        other.register(n["source_id"], "reviewer")
    m3 = CAND.build(other, progress=lambda *_: None, **comparison_inputs)
    assert m3["candidate_id"] == m1["candidate_id"] and m3["data_sha256"] == m1["data_sha256"]
    # inputs untouched (read-only)
    assert before == {p: sha(os.path.join(dp, p)) for dp, _, fs in os.walk(comparison_inputs["published_dir"]) for p in fs}
    assert lct_before == sha(comparison_inputs["lct_path"])
    # tamper detection
    with open(os.path.join(d, "monthly_dno.csv"), "a") as f:
        f.write("x\n")
    assert CAND.load(store, m1["candidate_id"])[2] == ["monthly_dno.csv"]
    with pytest.raises(ValueError):
        CAND.load(store, "../escape")


def test_candidate_changes_when_a_month_is_replaced(store, tmp_path, comparison_inputs):
    old = _reg(store, tmp_path, "UKPN Data for April 2025", month_rows("2025-04", n_hp=3))
    m1 = CAND.build(store, progress=lambda *_: None, **comparison_inputs)
    _reg(store, tmp_path, "UKPN Data for April 2025 v2", month_rows("2025-04", n_hp=6), replaces=[old["source_id"]], reason="reissued")
    m2 = CAND.build(store, progress=lambda *_: None, **comparison_inputs)
    assert m2["candidate_id"] != m1["candidate_id"]
    dno = pd.read_csv(os.path.join(store.path("candidates", m2["candidate_id"]), "monthly_dno.csv"))
    assert dno[dno.technology == "Heat Pump"].installs.sum() == 6
    assert len(CAND.candidates(store)) == 2


def test_candidate_without_lct_register_or_published_files(store, tmp_path):
    _reg(store, tmp_path, "UKPN Data for April 2025", month_rows("2025-04"))
    m = CAND.build(store, lct_path=str(tmp_path / "none.csv"), published_dir=str(tmp_path / "none"), dfes_paths={},
                   ecr_path=str(tmp_path / "none_ecr.csv"), progress=lambda *_: None)
    assert m["lct_register"]["exists"] is False
    qa = pd.read_csv(os.path.join(store.path("candidates", m["candidate_id"]), "qa.csv")).set_index("check")
    assert not qa.passed["lct_register_available"]                       # missing evidence is a failed check, never silent
    assert set(qa[~qa.passed].index) == {"lct_register_available", "hp_dfes_available", "solar_dfes_available"}


def test_no_candidate_without_registered_sources(store):
    with pytest.raises(ValueError):
        CAND.build(store, progress=lambda *_: None)


# ---------------------------------------------------------------- workspace / fresh clone
def test_workspace_is_isolated_and_git_ignored(tmp_path, geo, monkeypatch):
    monkeypatch.delenv("LCT_MCS_WORKSPACE", raising=False)
    s = Store(geo=geo, repo_root=str(tmp_path)).ensure()
    assert s.root == os.path.join(str(tmp_path), "lct_sources")
    assert open(os.path.join(s.root, ".gitignore")).read().strip().splitlines()[-1] == "*"
    monkeypatch.setenv("LCT_MCS_WORKSPACE", str(tmp_path / "elsewhere"))
    assert Store(geo=geo, repo_root=str(tmp_path)).root == str(tmp_path / "elsewhere")
    with pytest.raises(SourceError):
        s.path("..", "outside")


def test_atomic_rename_retries_transient_windows_lock(tmp_path, monkeypatch):
    from data_manager.mcs import store as ST
    real, calls = os.replace, []

    def flaky(a, b):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError(5, "Access is denied")
        real(a, b)
    monkeypatch.setattr(ST.os, "replace", flaky)
    monkeypatch.setattr(ST.time, "sleep", lambda s: None)
    (tmp_path / "a").write_text("x")
    ST.replace_with_retry(str(tmp_path / "a"), str(tmp_path / "b"))
    assert len(calls) == 3 and (tmp_path / "b").read_text() == "x"
    monkeypatch.setattr(ST.os, "replace", lambda a, b: (_ for _ in ()).throw(PermissionError(5, "denied")))
    with pytest.raises(PermissionError):                               # a persistent lock is still reported
        ST.replace_with_retry(str(tmp_path / "b"), str(tmp_path / "c"))


# ---------------------------------------------------------------- web
@pytest.fixture
def client(store):
    from flask import Flask
    from data_manager.mcs import web
    app = Flask(__name__, template_folder=os.path.join(ROOT, "templates"))
    web.init_app(app, store)
    app.config["TESTING"] = True
    return app.test_client()


def _csv_bytes(rows):
    b = io.StringIO()
    w = csv.writer(b)
    w.writerow(HEADER)
    w.writerows(rows)
    return b.getvalue().encode("utf-8")


def test_web_upload_multiple_review_register_and_candidate(client, store, comparison_inputs, monkeypatch):
    r = client.get("/mcs-sources")
    assert r.status_code == 200 and b"Publish (disabled)" in r.data and b"MCS SOURCES" in r.data
    files = [(io.BytesIO(_csv_bytes(month_rows("2025-04"))), "UKPN Data for April 2025.csv"),
             (io.BytesIO(_csv_bytes(month_rows("2025-05"))), "UKPN Data for May 2025.csv"),
             (io.BytesIO(_csv_bytes(month_rows("2025-04"))), "UKPN Data for April 2025 again.csv"),
             (io.BytesIO(b"x"), "notes.txt")]
    r = client.post("/api/mcs/upload", data={"files": files}, content_type="multipart/form-data")
    j = r.get_json()
    assert [x["ok"] for x in j["results"]] == [True, True, True, False]
    assert j["results"][2]["duplicate_of"] == j["results"][0]["source_id"]
    ids = [x["source_id"] for x in j["results"][:2]]
    assert client.get(f"/mcs-sources/{ids[0]}").status_code == 200
    assert client.get("/mcs-sources/MCS-nope").status_code == 404
    assert client.post(f"/api/mcs/{ids[0]}/register", json={}).status_code == 400
    for i in ids:
        assert client.post(f"/api/mcs/{i}/register", json={"by": "reviewer"}).get_json()["ok"]
    again = client.post(f"/api/mcs/{ids[0]}/register", json={"by": "reviewer"})
    assert again.status_code == 409 and "already registered" in again.get_json()["error"]
    page = client.get("/mcs-sources").data
    assert b"COVERED" in page and b"Register as replacement" not in page
    orig_build = CAND.build
    monkeypatch.setattr(CAND, "build", lambda s, progress=print: orig_build(s, progress=progress, **comparison_inputs))
    r = client.post("/api/mcs/candidates?wait=1")
    assert r.status_code == 202
    st = client.get("/api/mcs/candidates/status").get_json()
    assert st["state"] == "COMPLETE", st
    r = client.get(f"/mcs-candidates/{st['candidate_id']}")
    assert r.status_code == 200 and b"DRAFT" in r.data and b"Outstanding decisions before publication" in r.data
    for section in (b"Corrected totals by policy", b"Source overlap and de-duplication evidence", b"Capacity coverage",
                    b"Corrected opening stock", b"Utility-scale solar", b"Periods: complete vs provisional", b"Presentation labels",
                    b"Proposed methodology configuration", b"awaiting sign-off", b"Matching-window sensitivity",
                    b"Recommended policy", b"not published", b"DFES opening data requests",
                    b"Solar PV by connection class (G98 / G99 / unknown)", b"diagnostic only", b"Illustrative G98 benchmark",
                    b"Solar PV dashboard series", b"SOLAR_TOTAL_LE4", b"(reference only)", b"Publication preview"):
        assert section in r.data, section
    assert b"DOMESTIC_ROOFTOP_MCS" not in r.data and b"kWp" not in r.data                 # approved by user 2026-12-10
    assert client.get("/mcs-candidates/MCSC-missing").status_code == 404
    # no publish endpoint exists
    assert client.post(f"/api/mcs/candidates/{st['candidate_id']}/publish").status_code in (404, 405)


def test_web_classify_and_replacement_flow(client, store, tmp_path):
    a = _reg(store, tmp_path, "UKPN Data for April 2025", month_rows("2025-04"))
    r = client.post("/api/mcs/upload", data={"files": [(io.BytesIO(_csv_bytes(month_rows("2025-04", n_hp=4))), "UKPN Data for May 2025.csv")]},
                    content_type="multipart/form-data")
    sid = r.get_json()["results"][0]["source_id"]
    assert store.source(sid)["status"] == "NEEDS_CLASSIFICATION"
    assert client.post(f"/api/mcs/{sid}/classify", json={"kind": "MONTHLY_EXTRACT", "months": "2025-04", "by": "r"}).status_code == 409
    assert client.post(f"/api/mcs/{sid}/classify", json={"kind": "MONTHLY_EXTRACT", "months": "2025-04", "by": "r", "reason": "misnamed"}).get_json()["ok"]
    assert b"Register as replacement" in client.get("/mcs-sources").data
    assert client.post(f"/api/mcs/{sid}/register", json={"by": "r"}).status_code == 409
    j = client.post(f"/api/mcs/{sid}/register", json={"by": "r", "replaces": [a["source_id"]], "reason": "reissue"}).get_json()
    assert j["ok"] and store.source(a["source_id"])["status"] == "SUPERSEDED"
    assert b"Restatement" in client.get(f"/mcs-sources/{sid}").data


def test_app_registers_mcs_blueprint_without_touching_workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("LCT_MCS_WORKSPACE", str(tmp_path / "ws"))
    import importlib
    mod = importlib.import_module("app_data_manager")
    rules = {r.rule for r in mod.app.url_map.iter_rules()}
    assert {"/mcs-sources", "/api/mcs/upload", "/mcs-candidates/<cid>"} <= rules
    assert not any("publish" in r for r in rules if "mcs" in r)


# ---------------------------------------------------------------- real files (opt-in)
@pytest.mark.skipif(os.environ.get("LCT_MCS_REAL_SMOKE") != "1", reason="set LCT_MCS_REAL_SMOKE=1 to profile a real MCS file")
def test_real_mcs_file_profile(tmp_path):
    import glob
    from data_manager.mcs import geography
    files = sorted(glob.glob(os.path.join(ROOT, "lct", "MCS", "*.csv")))
    assert files
    s = Store(root=str(tmp_path / "ws"), geo=geography.load(ROOT), repo_root=ROOT)
    src, _ = s.add_upload(files[-1], os.path.basename(files[-1]))
    assert src["status"] == "ANALYSED", src.get("profile", {}).get("classification")
    assert src["profile"]["ukpn"]["rows"] > 0


# ---------------------------------------------------------------- single LCT Register registration (shared with the charger candidate)
def _comparison_lct_rows(tmp_path):
    return pd.read_csv(tmp_path / "LCT Register.csv", dtype=str, keep_default_na=False).to_dict("records")


def test_mcs_candidate_reads_the_registered_lct_register(store, tmp_path, comparison_inputs, monkeypatch):
    from data_manager import chargers as CH
    from data_manager.mcs import geography
    monkeypatch.setattr(geography, "load", lambda *a, **k: store.geo)
    _reg(store, tmp_path, "UKPN Data for April 2025", april())
    kw = {k: v for k, v in comparison_inputs.items() if k != "lct_path"}
    m0 = CAND.build(store, progress=lambda *_: None, **kw)                                  # nothing registered: fallback, visible
    assert m0["lct_register"]["registration"]["state"] == "FALLBACK" and "fallback" in m0["warnings"][0]
    assert m0["lct_register"]["registration"]["path"] == os.path.join(str(tmp_path), "lct", "LCT Register.csv")
    rows = _comparison_lct_rows(tmp_path)
    p1 = MF.lct_file_full(tmp_path / "pascal.csv", rows, "PASCAL")
    CH.register_source(store.root, p1, "lct_register", "LCT Register.csv", "reviewer")
    reg1 = CH.registry(store.root)["current"]["lct_register"]
    assert CAND.resolve_paths(store)["lct_path"] == reg1["path"]
    m1 = CAND.build(store, progress=lambda *_: None, **kw)
    assert m1["lct_register"]["sha256"] == reg1["sha256"] == m1["inputs"]["lct_register_sha256"]
    # no registration warning; the only warning is the date-quality report (2026-12-07: dates after the vintage are reported)
    assert m1["warnings"] == CAND.lct_date_warnings(m1["lct_register"]) and all("after the register vintage" in w for w in m1["warnings"])
    assert m1["lct_register"]["registration"]["state"] == "REGISTERED" and m1["lct_register"]["format"] == "PASCAL"
    assert "lct_register_adapter" not in m1["inputs"]                                       # PascalCase: ids as before
    assert CAND.current_inputs(store, **kw)[1] == m1["input_fingerprint"]                   # current
    # a new Databricks extract with the same records replaces it: the old candidate becomes stale; the new one is equivalent
    p2 = MF.lct_file_full(tmp_path / "databricks.csv", rows, "DATABRICKS")
    CH.register_source(store.root, p2, "lct_register", "lct_register_latest.csv", "reviewer", "new Databricks extract")
    assert CAND.current_inputs(store, **kw)[1] != m1["input_fingerprint"]
    m2 = CAND.build(store, progress=lambda *_: None, **kw)
    reg2 = CH.registry(store.root)["current"]["lct_register"]
    assert m2["lct_register"]["sha256"] == reg2["sha256"] and m2["lct_register"]["format"] == "DATABRICKS"
    assert m2["inputs"]["lct_register_adapter"]["version"] == LR.ADAPTER_VERSION and m2["candidate_id"] != m1["candidate_id"]
    assert m2["qa"]["passed"] == m2["qa"]["total"]
    same = [n for n in m1["files_sha256"] if n != "qa.csv"]
    assert [n for n in same if m1["files_sha256"][n] != m2["files_sha256"].get(n)] == []   # identical outputs from either format
    assert {k: m1["lct_register"][k] for k in ("rows", "hp_solar_rows", "latest_modified", "scope", "status", "date_status")} == \
           {k: m2["lct_register"][k] for k in ("rows", "hp_solar_rows", "latest_modified", "scope", "status", "date_status")}


def _mcs_import_register(tmp_path, extra=()):
    R = MF.lct_row
    rows = [{**R("MI1", "Heat Pump", "2025-04-01", "5", "kW", "1000000000001", "AB1 1AA", modified="2026-01-02 08:00:00.5"), "_source": "MCS_IMPORT"},
            {**R("MI2", "Heat Pump", "2025-04-02", "5", "kW", "1000000000002", "AB1 1AA", modified="2026-01-02 08:00:00.5"), "_source": "MCS_IMPORT"},
            {**R("MI0", "Heat Pump", "2024-01-02", "5", "kW", "1000000000077", "AB1 1AA", modified="2026-01-02 08:00:00.5"), "_source": "MCS_IMPORT"},  # outside the months
            {**R("S1", "Heat Pump", "2025-04-16", "6", "kW", "1000000000099", "AB1 1AB", dno="SPN", modified="2026-01-02 08:00:00.5"), "_source": "SAP_CRM"},
            *extra]
    return MF.lct_file_full(tmp_path / "lct_register_latest.csv", rows, "DATABRICKS")


def test_mcs_import_rows_qa_metric_and_threshold(store, tmp_path):
    _reg(store, tmp_path, "UKPN Data for April 2025", april())
    kw = dict(published_dir=str(tmp_path / "none"), dfes_paths={}, ecr_path=str(tmp_path / "none_ecr.csv"), progress=lambda *_: None)
    m = CAND.build(store, lct_path=_mcs_import_register(tmp_path), **kw)
    d = store.path("candidates", m["candidate_id"])
    qa = pd.read_csv(os.path.join(d, "qa.csv")).set_index("check")
    assert qa.passed["lct_mcs_import_rows_matched_reported"] and "lct_mcs_import_rows_matched" not in qa.index   # D3: informational only
    mi = m["lct_register"]["mcs_import"]
    assert (mi["rows_in_mcs_covered_months"], mi["confirmed"], mi["unmatched_not_confirmed"], mi["match_rate_confirmed"]) == (2, 2, 0, 1.0)
    assert mi["threshold_max_unmatched_share"] == CAND.MCS_IMPORT_MAX_UNMATCHED_SHARE == 0.05
    t = pd.read_csv(os.path.join(d, "lct_mcs_import_matching.csv"))
    assert t.mcs_import_rows.sum() == 2 and t.month_covered_by_mcs_source.all()          # MI0 (Jan 2024) is outside the candidate months
    # an MCS_IMPORT row with no MCS partner in a covered month: 1 of 3 unconfirmed (33%). 2026-12-08 (D3): MCS_IMPORT rows are excluded
    # from LCT additions in every policy, so the share is reported (informational), never a gate, and MI3 is not counted
    R = MF.lct_row
    bad = {**R("MI3", "Heat Pump", "2025-04-20", "5", "kW", "1999999999991", "AB1 1AB", dno="SPN", modified="2026-01-02 08:00:00.5"), "_source": "MCS_IMPORT"}
    m2 = CAND.build(store, lct_path=_mcs_import_register(tmp_path, [bad]), **kw)
    qa2 = pd.read_csv(os.path.join(store.path("candidates", m2["candidate_id"]), "qa.csv")).set_index("check")
    det2 = qa2.detail["lct_mcs_import_rows_matched_reported"]
    assert qa2.passed["lct_mcs_import_rows_matched_reported"] and "33.3%" in det2 and det2.startswith("INFO")
    assert set(qa2.index[~qa2.passed.astype(bool)]) <= {"hp_dfes_available", "solar_dfes_available"}   # fixture has no DFES workbooks
    mi2 = m2["lct_register"]["mcs_import"]
    assert (mi2["rows_in_mcs_covered_months"], mi2["confirmed"], mi2["distinct"], mi2["unmatched_share"]) == (3, 2, 1, 0.3333)
    pol = pd.read_csv(os.path.join(store.path("candidates", m2["candidate_id"]), "policy_totals_dno.csv"))
    b = pol[(pol.policy == "B_MCS_PLUS_LCT_UNCONFIRMED") & (pol.technology == "Heat Pump")].installs.sum()
    a = pol[(pol.policy == "A_MCS_ONLY") & (pol.technology == "Heat Pump")].installs.sum()
    assert b - a == 1                                                                       # S1 only: MI3 (MCS_IMPORT) is excluded (D3)
    # PascalCase register (no source column): no MCS_IMPORT check
    p = MF.lct_file(tmp_path / "pascal.csv", [MF.lct_row("K1", "Heat Pump", "2025-04-01", "5", "kW", "1000000000001", "AB1 1AA")])
    m3 = CAND.build(store, lct_path=p, **kw)
    qa3 = pd.read_csv(os.path.join(store.path("candidates", m3["candidate_id"]), "qa.csv")).set_index("check")
    assert "lct_mcs_import_rows_matched_reported" not in qa3.index and "mcs_import" not in m3["lct_register"]


def test_mcs_import_per_month_rate_flag_and_warning(store, tmp_path, monkeypatch):
    """Per-month rate and flag in lct_mcs_import_matching.csv; a WARNING-level QA item (never failing) lists months above
    the per-month limit; the aggregate 5% check is unchanged. (Fixture months are tiny: the minimum row count is lowered.)"""
    monkeypatch.setattr(CAND, "MCS_IMPORT_MONTH_MIN_ROWS", 1)
    _reg(store, tmp_path, "UKPN Data for April 2025", april())
    kw = dict(published_dir=str(tmp_path / "none"), dfes_paths={}, ecr_path=str(tmp_path / "none_ecr.csv"), progress=lambda *_: None)
    m = CAND.build(store, lct_path=_mcs_import_register(tmp_path), **kw)
    d = store.path("candidates", m["candidate_id"])
    t = pd.read_csv(os.path.join(d, "lct_mcs_import_matching.csv"), keep_default_na=False)
    assert {"month_mcs_import_rows", "month_unmatched_not_confirmed", "month_unmatched_share", "month_flag"} <= set(t.columns)
    assert t.month_unmatched_share.tolist() == [0.0] and t.month_flag.tolist() == [""]
    qa = pd.read_csv(os.path.join(d, "qa.csv")).set_index("check")
    assert qa.passed["lct_mcs_import_rows_matched_by_month"] and qa.detail["lct_mcs_import_rows_matched_by_month"].startswith("OK")
    assert m["lct_register"]["mcs_import"]["months_above_month_threshold"] == [] and m["warnings"] == []
    assert CAND.MCS_IMPORT_MONTH_WARN_UNMATCHED_SHARE == m["lct_register"]["mcs_import"]["month_warn_unmatched_share"] == 0.10
    R = MF.lct_row
    bad = {**R("MI3", "Heat Pump", "2025-04-20", "5", "kW", "1999999999991", "AB1 1AB", dno="SPN", modified="2026-01-02 08:00:00.5"), "_source": "MCS_IMPORT"}
    m2 = CAND.build(store, lct_path=_mcs_import_register(tmp_path, [bad]), **kw)
    d2 = store.path("candidates", m2["candidate_id"])
    t2 = pd.read_csv(os.path.join(d2, "lct_mcs_import_matching.csv"), keep_default_na=False)
    apr = t2[t2.period == "2025-04"]
    assert apr.month_mcs_import_rows.tolist() == [3] and apr.month_unmatched_not_confirmed.tolist() == [1]
    assert apr.month_unmatched_share.tolist() == [0.3333] and apr.month_flag.tolist() == ["ABOVE_MONTH_THRESHOLD"]
    qa2 = pd.read_csv(os.path.join(d2, "qa.csv")).set_index("check")
    assert qa2.passed["lct_mcs_import_rows_matched_reported"]                              # D3: aggregate is informational only
    det = qa2.detail["lct_mcs_import_rows_matched_by_month"]
    assert qa2.passed["lct_mcs_import_rows_matched_by_month"] and det.startswith("WARNING") and "2025-04 33.3% of 3" in det
    assert m2["lct_register"]["mcs_import"]["months_above_month_threshold"] == [
        {"period": "2025-04", "rows": 3, "unmatched_not_confirmed": 1, "unmatched_share": 0.3333, "explained_by": None}]
    assert len(m2["warnings"]) == 1 and "2025-04 33.3% of 3" in m2["warnings"][0]
    pol = pd.read_csv(os.path.join(d2, "policy_totals_dno.csv"))                           # D3: MI3 (MCS_IMPORT) not counted
    b = pol[(pol.policy == "B_MCS_PLUS_LCT_UNCONFIRMED") & (pol.technology == "Heat Pump")].installs.sum()
    a = pol[(pol.policy == "A_MCS_ONLY") & (pol.technology == "Heat Pump")].installs.sum()
    assert b - a == 1


def test_mcs_import_month_already_provisional_for_unusable_mpans_is_noted_not_warned(store, tmp_path, monkeypatch):
    _reg(store, tmp_path, "UKPN Data for April 2025", april())
    monkeypatch.setattr(CAND, "_mcs_mpan_unusable_months", lambda *a: {"2025-04"})
    kw = dict(published_dir=str(tmp_path / "none"), dfes_paths={}, ecr_path=str(tmp_path / "none_ecr.csv"), progress=lambda *_: None)
    R = MF.lct_row
    bad = {**R("MI3", "Heat Pump", "2025-04-20", "5", "kW", "1999999999991", "AB1 1AB", dno="SPN", modified="2026-01-02 08:00:00.5"), "_source": "MCS_IMPORT"}
    m = CAND.build(store, lct_path=_mcs_import_register(tmp_path, [bad]), **kw)
    d = store.path("candidates", m["candidate_id"])
    t = pd.read_csv(os.path.join(d, "lct_mcs_import_matching.csv"), keep_default_na=False)
    assert t[t.period == "2025-04"].month_flag.tolist() == ["ABOVE_MONTH_THRESHOLD_PROVISIONAL_MCS_MPAN_UNUSABLE"]
    det = pd.read_csv(os.path.join(d, "qa.csv")).set_index("check").detail["lct_mcs_import_rows_matched_by_month"]
    assert det.startswith("OK") and "already PROVISIONAL for unusable MCS MPANs (noted): 2025-04 33.3% of 3" in det
    assert m["lct_register"]["mcs_import"]["months_above_month_threshold"][0]["explained_by"] == "PROVISIONAL: MCS_MPAN_UNUSABLE"
    assert m["warnings"] == []


def test_mcs_mpan_unusable_months_follow_periods_csv():
    cov = pd.DataFrame({"month": ["2025-11", "2025-12"], "status": ["COVERED", "COVERED"]})
    mcs_c = pd.DataFrame({"period": ["2025-11"] * 4 + ["2025-12"] * 4, "scope_status": "UKPN",
                          "mpan_status": ["VALID"] * 4 + ["INVALID", "INVALID", "INVALID", "VALID"]})
    assert CAND._mcs_mpan_unusable_months(["2025-11", "2025-12"], cov, mcs_c, "2026-09-01") == {"2025-12"}


def test_mcs_candidate_with_the_real_databricks_null_and_z_formats(store, tmp_path):
    """2026-12-07 adapter fix: 'Z' modification stamps give the vintage; 'null' installation dates are missing (LEGACY rows take
    commissioning_date); UKPN Connected rows left without a usable date, and dates after the vintage, are manifest warnings."""
    _reg(store, tmp_path, "UKPN Data for April 2025", april())
    kw = dict(published_dir=str(tmp_path / "none"), dfes_paths={}, ecr_path=str(tmp_path / "none_ecr.csv"), progress=lambda *_: None)
    Z = "2026-11-23T09:52:13.189Z"
    R = lambda k, date, src, comm="", status="Connected": {**MF.lct_row(k, "Heat Pump", date, "5", "kW", "10000000005" + k[-2:], "AB1 1AA",
                                                                         status=status, modified=Z), "Commissioning_Date": comm, "_source": src}
    rows = [R("LG01", "null", "LEGACY", "2025-04-18"), R("SC02", "null", "SAP_CRM", "2025-04-19"), R("SC03", "NULL", "SAP_CRM", status="Offered"),
            R("SC04", "2034-06-12", "SAP_CRM")]
    p = MF.lct_file_full(tmp_path / "db.csv", rows, "DATABRICKS")
    info, lct = M.load_lct(p, store.geo, today=dt.date(2026, 12, 7))
    s = lct.set_index("record_id")
    assert info["latest_modified"] == "2026-11-23" and info["vintage_cutoff"] == "2026-11-23"
    assert (s.date["LG01"], s.date_status["LG01"]) == ("2025-04-18", "VALID")             # LEGACY: commissioning_date fallback
    assert s.date_status.to_dict() == {"LG01": "VALID", "SC02": "INVALID", "SC03": "INVALID", "SC04": "AFTER_VINTAGE"}
    assert info["installation_date_missing_ukpn_connected"] == {"Heat Pump": 1} and info["installation_date_after_vintage_ukpn"] == 1
    m = CAND.build(store, lct_path=p, **kw)
    assert m["lct_register"]["latest_modified"] == "2026-11-23" and m["inputs"]["lct_register_adapter"]["version"] == LR.ADAPTER_VERSION
    w = " ".join(m["warnings"])
    assert "1 UKPN Connected Heat Pump / Solar PV rows have no usable installation date" in w and "excluded from monthly counts" in w
    assert "1 UKPN Heat Pump / Solar PV rows are dated after the register vintage 2026-11-23" in w
    lm = pd.read_csv(os.path.join(store.path("candidates", m["candidate_id"]), "lct_register_monthly.csv"))
    assert lm[lm.period == "2025-04"].installs.sum() == 1                                  # only the LEGACY row (dated from commissioning)


def test_mcs_import_metric_for_pascalcase_initiate_request_keeps_candidate_ids(store, tmp_path):
    """PascalCase export: MCS_IMPORT rows are those with Initiate_Request == "MCS_Import"; the same metric and checks are
    reported, and the fingerprint inputs (so the candidate id) are exactly as before (no adapter entry, no new key)."""
    _reg(store, tmp_path, "UKPN Data for April 2025", april())
    kw = dict(published_dir=str(tmp_path / "none"), dfes_paths={}, ecr_path=str(tmp_path / "none_ecr.csv"), progress=lambda *_: None)
    R = MF.lct_row
    imp = lambda r: {**r, "Initiate_Request": "MCS_Import"}
    rows = [imp(R("MI1", "Heat Pump", "2025-04-01", "5", "kW", "1000000000001", "AB1 1AA", modified="2026-01-02 08:00:00.5")),
            imp(R("MI2", "Heat Pump", "2025-04-02", "5", "kW", "1000000000002", "AB1 1AA", modified="2026-01-02 08:00:00.5")),
            imp(R("MI3", "Heat Pump", "2025-04-20", "5", "kW", "1999999999991", "AB1 1AB", dno="SPN", modified="2026-01-02 08:00:00.5")),
            {**R("S1", "Heat Pump", "2025-04-16", "6", "kW", "1000000000099", "AB1 1AB", dno="SPN", modified="2026-01-02 08:00:00.5"),
             "Initiate_Request": "Customer"}]
    p = MF.lct_file_full(tmp_path / "LCT Register.csv", rows, "PASCAL")
    m = CAND.build(store, lct_path=p, **kw)
    assert "lct_register_adapter" not in m["inputs"]
    assert set(m["inputs"]) == {"sources", "geography_lookups", "lct_register_sha256", "dfes", "ecr_large_sha256", "published", "method"}
    assert CAND.current_inputs(store, lct_path=p, **{k: v for k, v in kw.items() if k != "progress"})[2] == m["candidate_id"]
    mi = m["lct_register"]["mcs_import"]
    assert mi["source_field"].startswith("Initiate_Request") and mi["aggregate_is_gate"] is False
    assert (mi["rows_in_mcs_covered_months"], mi["confirmed"], mi["distinct"], mi["unmatched_share"]) == (3, 2, 1, 0.3333)
    d = store.path("candidates", m["candidate_id"])
    qa = pd.read_csv(os.path.join(d, "qa.csv")).set_index("check")
    assert "lct_mcs_import_rows_matched" not in qa.index                                    # the Databricks gate is not applied
    assert qa.passed["lct_mcs_import_rows_matched_reported"] and qa.detail["lct_mcs_import_rows_matched_reported"].startswith("INFO")
    assert "33.3%" in qa.detail["lct_mcs_import_rows_matched_reported"]
    assert not [c for c in qa.index[~qa.passed.astype(bool)] if "mcs_import" in c]          # no MCS_IMPORT item fails
    # 3 rows < MCS_IMPORT_MONTH_MIN_ROWS (50): the month is above 10% but only noted, not warned
    det = qa.detail["lct_mcs_import_rows_matched_by_month"]
    assert qa.passed["lct_mcs_import_rows_matched_by_month"] and det.startswith("OK")
    assert "fewer than 50 rows (noted, too few to warn): 2025-04 33.3% of 3" in det
    assert mi["month_min_rows"] == CAND.MCS_IMPORT_MONTH_MIN_ROWS == 50
    assert mi["months_above_month_threshold"][0]["explained_by"] == "BELOW_MIN_ROWS: fewer than 50 rows"
    assert not any("PascalCase Initiate_Request" in w for w in m["warnings"])                # D3: informational, no longer a warning
    assert not any("per-month" in w for w in m["warnings"])
    t = pd.read_csv(os.path.join(d, "lct_mcs_import_matching.csv"), keep_default_na=False)
    assert t.mcs_import_rows.sum() == 3 and t.month_flag.tolist() == ["ABOVE_MONTH_THRESHOLD_BELOW_MIN_ROWS"]


def test_outputs_version_is_bumped_and_the_status_page_fingerprint_follows_it(store, tmp_path, monkeypatch):
    """Content-addressed ids never cover different contents: OUTPUTS_VERSION is part of the fingerprint, and the status page
    (review_status.mcs_current_inputs) takes it from the same method_spec, so both call a candidate stale together."""
    from data_manager import review_status as RS
    assert CAND.OUTPUTS_VERSION == "20b.6" and CAND.method_spec()["outputs"] == CAND.OUTPUTS_VERSION
    _reg(store, tmp_path, "UKPN Data for April 2025", april())
    kw = dict(published_dir=str(tmp_path / "none"), dfes_paths={}, ecr_path=str(tmp_path / "none_ecr.csv"),
              lct_path=str(tmp_path / "none_lct.csv"))
    monkeypatch.setattr(CAND, "resolve_paths", lambda st, *a, _r=CAND.resolve_paths, **k: _r(st, **{**kw, **k}))
    cache = RS.HashCache(str(tmp_path / "c.json"))
    fp, cid = CAND.current_inputs(store)[1:]
    rs_fp = RS.mcs_current_inputs(store, cache)[1]       # equality with CAND: test_review_status::test_cached_mcs_fingerprint_equals_candidate_fingerprint
    monkeypatch.setattr(CAND, "OUTPUTS_VERSION", "20b.5")                                   # the previous version
    old_fp, old_cid = CAND.current_inputs(store)[1:]
    assert old_fp != fp and old_cid != cid
    assert RS.mcs_current_inputs(store, cache)[1] != rs_fp                                  # the status page follows the same constant


# ---------------------------------------------------------------- 2026-12-08 approved D2 (HP repeat notifications) and D3 (MCS_IMPORT excluded)
def _lct_kw(tmp_path):
    return dict(published_dir=str(tmp_path / "none"), dfes_paths={}, ecr_path=str(tmp_path / "none_ecr.csv"), progress=lambda *_: None)


def _additions(d, policy="B_MCS_PLUS_LCT_UNCONFIRMED"):
    pol = pd.read_csv(os.path.join(d, "policy_totals_dno.csv"))
    t = lambda p: pol[pol.policy == p].groupby("technology").installs.sum()
    return (t(policy) - t("A_MCS_ONLY")).fillna(0).astype(int).to_dict()


@pytest.mark.parametrize("fmt", ["PASCAL", "DATABRICKS"])
def test_mcs_import_rows_are_excluded_from_lct_additions_in_every_policy(store, tmp_path, fmt):
    _reg(store, tmp_path, "UKPN Data for April 2025", april())
    R = MF.lct_row
    m_ = dict(dno="SPN", modified="2026-01-02 08:00:00.5")
    imp = (lambda r: {**r, "Initiate_Request": "MCS_Import"}) if fmt == "PASCAL" else (lambda r: {**r, "_source": "MCS_IMPORT"})
    rows = [imp(R("MI1", "Heat Pump", "2025-04-20", "5", "kW", "1999999999991", "AB1 1AB", **m_)),    # no MCS partner: would be B and C
            imp(R("MP1", "Solar PV", "2025-04-21", "3", "kW", "1999999999992", "AB1 1AB", **m_)),     # solar MCS_IMPORT, no MCS partner
            imp(R("MI2", "Heat Pump", "2025-04-01", "5", "kW", "1000000000001", "AB1 1AA", modified=m_["modified"])),   # CONFIRMED
            R("S1", "Heat Pump", "2025-04-16", "6", "kW", "1999999999993", "AB1 1AB", **m_),
            R("S2", "Solar PV", "2025-04-17", "3", "kW", "1999999999994", "AB1 1AB", **m_)]
    p = MF.lct_file_full(tmp_path / f"{fmt}.csv", rows, fmt)
    m = CAND.build(store, lct_path=p, **_lct_kw(tmp_path))
    d = store.path("candidates", m["candidate_id"])
    for pol in ("B_MCS_PLUS_LCT_UNCONFIRMED", "C_MCS_PLUS_LCT_DISTINCT"):
        assert _additions(d, pol) == {"Heat Pump": 1, "Solar PV": 1}, pol                    # S1 and S2 only
    qa = pd.read_csv(os.path.join(d, "qa.csv")).set_index("check")
    assert qa.passed["lct_mcs_import_excluded_from_policies"]
    assert set(qa.index[~qa.passed.astype(bool)]) <= {"hp_dfes_available", "solar_dfes_available"}     # fixture has no DFES workbooks
    ex = m["lct_register"]["mcs_import_excluded"]
    assert ex["rows_ukpn_valid_in_months"] == 3 and ex["would_count_policy_b"] == {"Heat Pump": 1, "Solar PV": 1}
    t = pd.read_csv(os.path.join(d, "lct_mcs_import_excluded.csv"))
    assert t.rows.sum() == 3 and t.would_count_policy_b.sum() == 2
    ss = pd.read_csv(os.path.join(d, "solar_series_totals_dno.csv")).groupby("solar_series").installs.sum()
    assert int(ss.get("SOLAR_LCT_ADDITIONS_LE4", 0)) == 1                                   # S2 only (3 kW); MP1 never counted
    le4 = pd.read_csv(os.path.join(d, "solar_le4_records.csv"), keep_default_na=False).set_index("record_id")
    assert le4.exclusion_reason["MP1"] == "LCT_MCS_IMPORT" and le4.solar_series["S2"] == "SOLAR_LCT_ADDITIONS_LE4"
    sc = pd.read_csv(os.path.join(d, "solar_connection_records.csv")).set_index("record_id")
    pols = ["A_MCS_ONLY", "B_MCS_PLUS_LCT_UNCONFIRMED", "C_MCS_PLUS_LCT_DISTINCT"]
    assert "MP1" not in sc.index or not sc.loc["MP1", pols].astype(bool).any()


def test_heat_pump_repeat_notifications_are_counted_once_and_solar_is_unaffected(store, tmp_path):
    _reg(store, tmp_path, "UKPN Data for April 2025", april())
    R = MF.lct_row
    m_ = dict(dno="SPN", modified="2026-01-02 08:00:00.5")
    rows = [R("H1", "Heat Pump", "2025-04-10", "5", "kW", "1999999999981", "AB1 1AB", **m_),
            R("H2", "Heat Pump", "2025-04-10", "5.0", "kW", "1999999999981", "AB1 1AB", **m_),   # repeat of H1 (same MPAN, date, rating)
            R("H3", "Heat Pump", "2025-04-10", "6", "kW", "1999999999981", "AB1 1AB", **m_),     # other rating: kept
            R("H4", "Heat Pump", "2025-04-12", "5", "kW", "1999999999981", "AB1 1AB", **m_),     # other date: kept
            R("X1", "Heat Pump", "2025-04-14", "5", "kW", "1999999999982", "AB1 1AB", status="Exclude", **{k: v for k, v in m_.items()}),
            R("X2", "Heat Pump", "2025-04-14", "5", "kW", "1999999999982", "AB1 1AB", **m_),     # same key as X1 (not counted): X2 counted once, never zero
            R("P1", "Solar PV", "2025-04-15", "3", "kW", "1999999999983", "AB1 1AB", **m_),
            R("P2", "Solar PV", "2025-04-15", "3", "kW", "1999999999983", "AB1 1AB", **m_)]     # identical solar rows: D2 is Heat Pump only
    p = MF.lct_file_full(tmp_path / "rep.csv", rows, "PASCAL")
    m = CAND.build(store, lct_path=p, **_lct_kw(tmp_path))
    d = store.path("candidates", m["candidate_id"])
    assert _additions(d) == {"Heat Pump": 4, "Solar PV": 2}                                  # H1, H3, H4, X2; P1 and P2
    rep = m["lct_register"]["hp_repeat_notifications"]
    assert (rep["removed"], rep["removed_ukpn_connected_in_months"]) == (1, 1)
    t = pd.read_csv(os.path.join(d, "lct_hp_repeat_notifications.csv"))
    assert t.groupby(["period", "dno", "status"]).removed.sum().to_dict() == {("2025-04", "SPN", "Connected"): 1}
    qa = pd.read_csv(os.path.join(d, "qa.csv")).set_index("check")
    assert qa.passed["lct_hp_repeat_notifications_counted_once"]
    assert set(qa.index[~qa.passed.astype(bool)]) <= {"hp_dfes_available", "solar_dfes_available"}     # fixture has no DFES workbooks
    pairs = pd.read_csv(os.path.join(d, "match_pairs.csv"))
    assert "H2" not in set(pairs.lct_id)                                                     # removed before matching


def _rep_frame(status, technology=None, mpan=None, mcs_import=None, scope=None, date_status=None):
    n = len(status)
    return pd.DataFrame({"record_id": [f"r{i}" for i in range(n)], "technology": technology or ["Heat Pump"] * n,
                         "mpan": mpan or ["1"] * n, "date": ["2025-04-01"] * n, "period": ["2025-04"] * n, "rating_key": ["5.0"] * n,
                         "status": status, "scope_status": scope or ["UKPN"] * n, "date_status": date_status or ["VALID"] * n,
                         "mcs_import": mcs_import or [False] * n})


def test_repeat_notification_flags_heat_pump_only_first_in_register_order():
    f = _rep_frame(["Connected"] * 6, technology=["Heat Pump", "Heat Pump", "Heat Pump", "Solar PV", "Solar PV", "Heat Pump"],
                   mpan=["1", "1", "", "2", "2", ""])
    assert M.repeat_notifications(f).tolist() == [False, True, False, False, False, False]  # no MPAN: never a repeat; solar never


def test_repeat_notification_is_counted_once_never_zero_expired_first_connected_second():
    """Approved 2026-12-08 (D2 clarified): de-duplication only among rows that would otherwise be counted. An Expired (or any
    non-counted) first row never suppresses a later Connected row; two Connected rows still count once."""
    assert M.repeat_notifications(_rep_frame(["Expired", "Connected"])).tolist() == [False, False]
    assert M.repeat_notifications(_rep_frame(["Expired", "Connected", "Connected"])).tolist() == [False, False, True]
    assert M.repeat_notifications(_rep_frame(["Connected", "Expired"])).tolist() == [False, False]   # non-counted rows never flagged
    assert M.repeat_notifications(_rep_frame(["Connected", "Connected"], mcs_import=[True, False])).tolist() == [False, False]
    assert M.repeat_notifications(_rep_frame(["Connected", "Connected"], scope=["OUTSIDE_UKPN", "UKPN"])).tolist() == [False, False]
    assert M.repeat_notifications(_rep_frame(["Connected", "Connected"], date_status=["AFTER_VINTAGE", "VALID"])).tolist() == [False, False]
    assert M.repeat_notifications(_rep_frame(["Connected", "Connected"]), months=["2025-05"]).tolist() == [False, False]


def test_expired_first_repeat_does_not_zero_the_connected_heat_pump(store, tmp_path):
    _reg(store, tmp_path, "UKPN Data for April 2025", april())
    R = MF.lct_row
    m_ = dict(dno="SPN", modified="2026-01-02 08:00:00.5")
    rows = [R("E1", "Heat Pump", "2025-04-14", "5", "kW", "1999999999982", "AB1 1AB", status="Expired", **m_),
            R("C1", "Heat Pump", "2025-04-14", "5", "kW", "1999999999982", "AB1 1AB", **m_)]
    m = CAND.build(store, lct_path=MF.lct_file_full(tmp_path / "exp.csv", rows, "PASCAL"), **_lct_kw(tmp_path))
    assert _additions(store.path("candidates", m["candidate_id"]))["Heat Pump"] == 1
    assert m["lct_register"]["hp_repeat_notifications"]["removed"] == 0


def test_mcs_import_rows_are_removed_before_the_policy_matching(store, tmp_path):
    """Approved 2026-12-08 (D3 ordering): an MCS_IMPORT row must not take the MCS partner of another register row. MI2 (gap 0)
    and S2 (gap 8 days) both qualify for the single MCS record at MPAN ...002: with MI2 in the matching S2 stays DISTINCT and
    is counted; with MI2 removed first S2 is CONFIRMED and not counted. The MCS_IMPORT match-rate metric comes from a separate
    diagnostic pass and is unchanged (MI1 and MI2 CONFIRMED)."""
    _reg(store, tmp_path, "UKPN Data for April 2025", april())
    R = MF.lct_row
    s2 = {**R("S2", "Heat Pump", "2025-04-10", "5", "kW", "1000000000002", "AB1 1AA", modified="2026-01-02 08:00:00.5"), "_source": "SAP_CRM"}
    m = CAND.build(store, lct_path=_mcs_import_register(tmp_path, [s2]), **_lct_kw(tmp_path))
    d = store.path("candidates", m["candidate_id"])
    assert _additions(d)["Heat Pump"] == 1                                                   # S1 only; S2 is a confirmed MCS duplicate
    pairs = pd.read_csv(os.path.join(d, "match_pairs.csv"))
    assert "S2" in set(pairs.lct_id) and not set(pairs.lct_id) & {"MI0", "MI1", "MI2"}
    diag = pd.read_csv(os.path.join(d, "match_pairs_mcs_import_diagnostic.csv"))
    assert set(diag.lct_id) == {"MI1", "MI2"}
    mi = m["lct_register"]["mcs_import"]
    assert (mi["rows_in_mcs_covered_months"], mi["confirmed"], mi["unmatched_not_confirmed"]) == (2, 2, 0)
    qa = pd.read_csv(os.path.join(d, "qa.csv")).set_index("check")
    assert qa.passed["lct_mcs_import_excluded_from_policies"] and qa.passed["one_to_one_assignment"]
    assert set(qa.index[~qa.passed.astype(bool)]) <= {"hp_dfes_available", "solar_dfes_available"}

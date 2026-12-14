"""
Solar PV <= 4 kW series (approved by user 2026-12-10, review builds only): end-to-end through candidate.build with fixture inputs.
S1 kW units; S2 per-record <= 4 kW filter (4.0 in, 4.01 out, unknown out) for MCS and LCT; S3 total = MCS + LCT additions;
S4 MPAN de-duplication against MCS solar records of ANY registered month and any size, fallback b (approved by user 2026-12-14:
Policy B POSSIBLE match to an MCS record with an unusable MPAN) for MCS MPANs that are unusable, MCS_IMPORT still excluded; heat pumps
unchanged (Policy B). Fixture inputs only (no repository data).
"""
import os
import sys

import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from data_manager.mcs import candidate as CAND  # noqa: E402
import mcs_fixtures as MF  # noqa: E402
from test_mcs_workflow import HP, PV, _reg, geo, row, store  # noqa: E402,F401  (fixtures)

R = MF.lct_row
M_ = dict(dno="SPN", modified="2026-01-02 08:00:00.5")      # LCT vintage 2026-01-02: months to 2025-12 covered


def _build(store, tmp_path, lct_rows):
    _reg(store, tmp_path, "UKPN Data for April 2024", [row("2024-04-10", tech=PV, cap="3", mpan="1000000000101")])
    _reg(store, tmp_path, "UKPN Data for April 2025", [
        row("2025-04-02", tech=PV, cap="4.0", mpan="1000000000201"),             # MCS 4.0 kW: counted
        row("2025-04-03", tech=PV, cap="4.01", mpan="1000000000202"),            # MCS 4.01 kW: excluded
        row("2025-04-04", tech=PV, cap="", mpan="1000000000203"),                # MCS unknown capacity: excluded
        row("2025-04-06", tech=PV, cap="10", mpan="1000000000205"),              # MCS 10 kW: excluded, but its MPAN de-duplicates
        row("2025-04-07", tech=HP, cap="5", mpan="1000000000301")])
    _reg(store, tmp_path, "UKPN Data for December 2025", [                     # MCS MPANs unusable: PROVISIONAL MCS_MPAN_UNUSABLE
        row("2025-12-05", tech=PV, cap="3.5", mpan="1.00000000040E+12", pc="AB1 1AB"),
        row("2025-12-06", tech=PV, cap="3", mpan="1.00000000041E+12", pc="AB1 1AD")])
    p = MF.lct_file_full(tmp_path / "lct.csv", lct_rows, "PASCAL")
    m = CAND.build(store, lct_path=p, published_dir=str(tmp_path / "none"), dfes_paths={}, ecr_path=str(tmp_path / "none_ecr.csv"),
                   progress=lambda *_: None)
    return m, store.path("candidates", m["candidate_id"])


LCT_ROWS = [   # dates inside the registered months (2024-04, 2025-04, 2025-12); gap months are not candidate months
    R("L1", "Solar PV", "2025-04-10", "4.0", "kW", "1999999999901", "AB1 1AB", **M_),       # 4.0 kW, new MPAN: counted
    R("L2", "Solar PV", "2025-04-11", "4.01", "kW", "1999999999902", "AB1 1AB", **M_),      # 4.01 kW: excluded
    R("L3", "Solar PV", "2025-04-12", "", "kW", "1999999999903", "AB1 1AB", **M_),          # unknown rating: excluded
    R("L3W", "Solar PV", "2025-04-13", "4000", "W", "1999999999904", "AB1 1AB", **M_),      # 4000 W = 4.0 kW: counted
    R("L4", "Solar PV", "2025-04-20", "3", "kW", "1000000000101", "AB1 1AA", modified=M_["modified"]),   # MPAN of the April 2024 MCS record (375 days)
    R("L5", "Solar PV", "2025-04-08", "3", "kW", "1000000000205", "AB1 1AA", modified=M_["modified"]),   # MPAN of the 10 kW MCS record
    {**R("L6", "Solar PV", "2025-04-14", "3", "kW", "1999999999906", "AB1 1AB", **M_), "Initiate_Request": "MCS_Import"},
    R("L7", "Solar PV", "2025-04-15", "3", "kW", "1999999999907", "AB1 1AB", status="Offered", **M_),
    R("F1", "Solar PV", "2025-12-06", "3.5", "kW", "1999999999911", "AB1 1AB", **M_),       # fallback month, POSSIBLE match to an unusable MPAN: removed (fallback b)
    R("F2", "Solar PV", "2025-12-08", "3", "kW", "1000000000201", "AB1 1AA", modified=M_["modified"]),   # fallback month, MPAN in MCS
    R("H1", "Heat Pump", "2025-04-08", "5", "kW", "1000000000301", "AB1 1AA", modified=M_["modified"]),  # HP CONFIRMED: not added
    R("H2", "Heat Pump", "2025-04-20", "5", "kW", "1000000000101", "AB1 1AA", modified=M_["modified"]),  # HP with a solar MCS MPAN: added
    R("H3", "Heat Pump", "2025-04-21", "5", "kW", "1999999999931", "AB1 1AB", **M_)]                     # HP new: added


@pytest.fixture
def cand(store, tmp_path):
    return _build(store, tmp_path, LCT_ROWS)


def test_size_filter_mpan_any_date_mcs_import_and_total(cand):
    m, d = cand
    s = pd.read_csv(os.path.join(d, "solar_le4_records.csv"), keep_default_na=False, dtype={"mpan": str})
    lct = s[s.source == "LCT"].set_index("record_id")
    assert lct.solar_series.to_dict() == {"L1": "SOLAR_LCT_ADDITIONS_LE4", "L2": "", "L3": "", "L3W": "SOLAR_LCT_ADDITIONS_LE4", "L4": "",
                                          "L5": "", "L6": "", "L7": "", "F1": "", "F2": ""}
    assert lct.exclusion_reason.to_dict() == {"L1": "", "L2": "LCT_ABOVE_4KW", "L3": "LCT_CAPACITY_UNKNOWN", "L3W": "", "L4": "LCT_MCS_MPAN_DUPLICATE",
                                              "L5": "LCT_MCS_MPAN_DUPLICATE", "L6": "LCT_MCS_IMPORT", "L7": "LCT_STATUS_NOT_COUNTED",
                                              "F1": "LCT_FALLBACK_POLICY_B_DUPLICATE", "F2": "LCT_MCS_MPAN_DUPLICATE"}
    mcs = s[s.source == "MCS"]
    assert sorted(mcs.exclusion_reason) == ["", "", "", "", "MCS_ABOVE_4KW", "MCS_ABOVE_4KW", "MCS_CAPACITY_UNKNOWN"]   # 4.01, 10, blank out
    assert sorted(mcs[mcs.solar_series == "SOLAR_MCS_LE4"].kw.astype(float)) == [3.0, 3.0, 3.5, 4.0]   # 4.0 kW in (boundary)
    t = pd.read_csv(os.path.join(d, "solar_series_totals_dno.csv"))
    g = t.groupby("solar_series")[["installs", "kw"]].sum()
    assert g.loc["SOLAR_TOTAL_LE4", "installs"] == g.loc["SOLAR_MCS_LE4", "installs"] + g.loc["SOLAR_LCT_ADDITIONS_LE4", "installs"] == 6
    assert g.loc["SOLAR_TOTAL_LE4", "kw"] == pytest.approx(3 + 4.0 + 3.5 + 3 + 4.0 + 4.0)
    assert set(t.unit) == {"kW"}
    qa = pd.read_csv(os.path.join(d, "qa.csv")).set_index("check")
    for c in ("solar_series_reconciles", "solar_total_is_mcs_plus_lct_additions", "solar_size_filter_le4", "solar_lct_additions_mpan_not_in_mcs",
              "solar_every_record_counted_or_excluded_once", "solar_mcs_import_and_non_connected_never_counted"):
        assert qa.passed[c], c
    assert set(qa.index[~qa.passed.astype(bool)]) <= {"hp_dfes_available", "solar_dfes_available"}
    sm = m["solar_series"]["summary"]
    assert sm["all_months"]["excluded"]["LCT_MCS_MPAN_DUPLICATE"] == 3 and sm["all_months"]["counted"]["SOLAR_LCT_ADDITIONS_LE4"]["installs"] == 2
    assert sm["all_months"]["excluded"]["LCT_FALLBACK_POLICY_B_DUPLICATE"] == 1


def test_policy_b_alone_would_have_counted_the_any_date_and_any_size_duplicates(cand):
    """The MPAN rule removes LCT solar records Policy B kept: L4 (552 days after the MCS record) and L5 (capacity 3 vs 10 kW)."""
    _, d = cand
    pol = pd.read_csv(os.path.join(d, "policy_totals_dno.csv"))
    t = lambda p: pol[(pol.policy == p) & (pol.technology == "Solar PV")].installs.sum()
    s = pd.read_csv(os.path.join(d, "solar_le4_records.csv"), keep_default_na=False).set_index("record_id")
    assert s.match_class["L4"] == "DISTINCT" and s.match_class["L5"] in ("POSSIBLE", "DISTINCT")
    assert t("B_MCS_PLUS_LCT_UNCONFIRMED") - t("A_MCS_ONLY") > 3                    # Policy B (diagnostic) still counts them


def test_fallback_month_removes_possible_match_to_unusable_mcs_mpan(cand):
    """Fallback b (approved by user 2026-12-14): F1, a Policy B POSSIBLE match to the December 2025 MCS record with an unusable MPAN
    (was kept under the 2026-12-10 rule), is now an MCS duplicate."""
    m, d = cand
    per = pd.read_csv(os.path.join(d, "periods.csv"), keep_default_na=False).set_index("period")
    assert "MCS_MPAN_UNUSABLE" in per["flags"]["2025-12"]
    assert m["solar_series"]["summary"]["fallback_months"] == ["2025-12"]
    s = pd.read_csv(os.path.join(d, "solar_le4_records.csv"), keep_default_na=False).set_index("record_id")
    assert s.fallback_month["F1"] in (True, "True") and s.match_class["F1"] == "POSSIBLE"
    assert s.exclusion_reason["F1"] == "LCT_FALLBACK_POLICY_B_DUPLICATE" and s.fallback_partner["F1"] == s.partner["F1"]
    assert not s.possible_match_unusable_mcs_mpan["F1"] in (True, "True")          # no longer a counted POSSIBLE match
    assert s.exclusion_reason["F2"] == "LCT_MCS_MPAN_DUPLICATE"                    # the MPAN rule still applies in fallback months
    qa = pd.read_csv(os.path.join(d, "qa.csv")).set_index("check")
    assert "fallback months (MCS MPANs unusable): 2025-12" in qa.detail["solar_fallback_months_reported"]
    assert qa.passed["solar_fallback_b_one_to_one"]
    qa = pd.read_csv(os.path.join(d, "qa.csv")).set_index("check")
    assert "fallback months (MCS MPANs unusable): 2025-12" in qa.detail["solar_fallback_months_reported"]


def test_heat_pumps_keep_policy_b(cand):
    _, d = cand
    pol = pd.read_csv(os.path.join(d, "policy_totals_dno.csv"))
    hp = lambda p: int(pol[(pol.policy == p) & (pol.technology == "Heat Pump")].installs.sum())
    assert hp("B_MCS_PLUS_LCT_UNCONFIRMED") - hp("A_MCS_ONLY") == 2               # H2 and H3; H1 CONFIRMED (MCS preferred)
    rec = pd.read_csv(os.path.join(d, "recommended_dno_monthly.csv"))
    assert set(rec.technology) == {"Heat Pump"} and int(rec.installs.sum()) == hp("B_MCS_PLUS_LCT_UNCONFIRMED") - 0 - int(
        pol[(pol.policy == "B_MCS_PLUS_LCT_UNCONFIRMED") & (pol.technology == "Heat Pump") & (pol.period < "2025-04")].installs.sum())

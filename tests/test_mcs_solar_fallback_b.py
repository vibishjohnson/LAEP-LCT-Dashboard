"""
Solar PV <= 4 kW de-duplication, fallback b (approved by user 2026-12-14, option "b"; review builds only): an LCT solar record not
already removed by MPAN is an MCS duplicate when it has a Policy B POSSIBLE match - same postcode, dates <= 183 days apart, no capacity
conflict (LCT / MCS ratio 0.5-2.0 when both known) - to an MCS solar record whose MPAN is unusable (MPAN status not VALID, or dated in a
PROVISIONAL MCS_MPAN_UNUSABLE month), whatever the LCT record's own month. One-to-one: each MCS record removes at most one LCT record
(closest date, then closest capacity, then LCT Key). Heat pumps unchanged. Fixture inputs only (no repository data).
"""
import os
import sys

import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from data_manager.mcs import candidate as CAND  # noqa: E402
from data_manager.mcs import connection as C  # noqa: E402
import mcs_fixtures as MF  # noqa: E402
from test_mcs_workflow import HP, PV, _reg, geo, row, store  # noqa: E402,F401  (fixtures)

BASE = {"technology": "Solar PV", "dno": "EPN", "lad22cd": "E1", "laep": "X", "lsoa21cd": "L1", "status": "Connected",
        "counted_status": True, "mcs_import": False, "match_class": "DISTINCT", "partner": ""}
COVERED = [f"2025-{m:02d}" for m in range(4, 13)] + ["2026-01", "2026-02"]


def _inst(rows):
    """rows: (source, record_id, date, postcode, kw)."""
    return pd.DataFrame([{**BASE, "source": s, "record_id": r, "date": d, "period": d[:7], "postcode": pc, "kw": kw}
                         for s, r, d, pc, kw in rows])


def _mcs(rows):
    """rows: (record_id, date, postcode, kw, mpan, mpan_status[, exact_duplicate]) as matching.mcs_frame columns."""
    return pd.DataFrame([{"record_id": r[0], "technology": "Solar PV", "date": r[1], "period": r[1][:7], "date_status": "VALID",
                          "postcode": r[2], "kw": r[3], "mpan": r[4], "mpan_status": r[5], "scope_status": "UKPN",
                          "exact_duplicate": r[6] if len(r) > 6 else False} for r in rows])


def _run(lct_rows, mcs_rows, mpan=None, mcs_mpans=(), fallback=("2025-12",)):
    inst = _inst([("MCS", r[0], r[1], r[2], r[3]) for r in mcs_rows] + lct_rows)
    mu = C.mcs_unusable_solar(_mcs(mcs_rows), list(fallback))
    s = C.solar_le4_records(inst, mpan or {}, set(mcs_mpans), list(fallback), COVERED, set(), mu)
    return s.set_index("record_id")


def test_fallback_removes_possible_match_to_unusable_mpan_mcs_record():
    s = _run([("LCT", "k1", "2025-12-10", "P1", 3.0), ("LCT", "k2", "2025-12-10", "P9", 3.0)],
             [("u1", "2025-12-05", "P1", 3.2, "", "CORRUPTED_SCIENTIFIC")])
    assert s.exclusion_reason["k1"] == "LCT_FALLBACK_POLICY_B_DUPLICATE" and s.solar_series["k1"] == ""
    assert s.fallback_partner["k1"] == "u1" and s.fallback_gap_days["k1"] == 5 and s.lct_dedupe["k1"] == "FALLBACK_POLICY_B_DUPLICATE"
    assert s.solar_series["k2"] == "SOLAR_LCT_ADDITIONS_LE4"                          # other postcode: counted
    assert s.solar_series["u1"] == "SOLAR_MCS_LE4"                                    # the MCS record itself is counted


def test_fallback_criteria_window_capacity_and_unknown_capacity():
    s = _run([("LCT", "w1", "2026-06-07", "P1", 3.0),     # 184 days after the MCS record: outside the 183-day window
              ("LCT", "c1", "2025-12-06", "P2", 1.0),     # 1.0 / 2.5 = 0.4 < 0.5: capacity conflict
              ("LCT", "c2", "2025-12-06", "P3", 1.25),    # 1.25 / 2.5 = 0.5: compatible (bound inclusive)
              ("LCT", "n1", "2025-12-06", "P4", 3.0)],    # MCS capacity unknown: no capacity evidence (as Policy B POSSIBLE)
             [("u1", "2025-12-05", "P1", 3.0, "", "CORRUPTED_SCIENTIFIC"), ("u2", "2025-12-05", "P2", 2.5, "", "CORRUPTED_SCIENTIFIC"),
              ("u3", "2025-12-05", "P3", 2.5, "", "CORRUPTED_SCIENTIFIC"), ("u4", "2025-12-05", "P4", None, "", "CORRUPTED_SCIENTIFIC")],
             fallback=("2025-12",))
    assert s.exclusion_reason["w1"] in ("", "LCT_MONTH_NOT_COVERED") and s.fallback_partner["w1"] == ""
    assert s.exclusion_reason["c1"] == "" and s.exclusion_reason["c2"] == "LCT_FALLBACK_POLICY_B_DUPLICATE"
    assert s.exclusion_reason["n1"] == "LCT_FALLBACK_POLICY_B_DUPLICATE" and s.fallback_capacity_evidence["n1"] == ""
    assert s.fallback_capacity_evidence["c2"] in (True, "True")


def test_fallback_is_one_to_one_closest_date_then_capacity_then_key():
    s = _run([("LCT", "a", "2025-12-20", "P1", 3.0), ("LCT", "b", "2025-12-08", "P1", 3.0),          # b closest date to u1
              ("LCT", "c", "2025-12-12", "P2", 2.0), ("LCT", "d", "2025-12-12", "P2", 3.5),          # same gap: d closest capacity
              ("LCT", "f", "2025-12-12", "P3", 3.0), ("LCT", "e", "2025-12-12", "P3", 3.0)],         # full tie: Key e before f
             [("u1", "2025-12-05", "P1", 3.0, "", "CORRUPTED_SCIENTIFIC"), ("u2", "2025-12-10", "P2", 3.6, "", "CORRUPTED_SCIENTIFIC"),
              ("u3", "2025-12-10", "P3", 3.0, "", "CORRUPTED_SCIENTIFIC")])
    removed = sorted(s.index[s.exclusion_reason == "LCT_FALLBACK_POLICY_B_DUPLICATE"])
    assert removed == ["b", "d", "e"]
    assert s.solar_series[["a", "c", "f"]].tolist() == ["SOLAR_LCT_ADDITIONS_LE4"] * 3
    assert s.fallback_partner[s.fallback_partner != ""].is_unique                    # each MCS record removes at most one LCT record


def test_fallback_does_not_fire_for_valid_mpan_mcs_records():
    s = _run([("LCT", "k1", "2025-11-10", "P1", 3.0), ("LCT", "k2", "2025-12-08", "P2", 3.0)],
             [("v1", "2025-11-05", "P1", 3.0, "1000000000001", "VALID"),                 # valid MPAN, ordinary month: MPAN rule only
              ("v2", "2025-12-05", "P2", 3.0, "1000000000002", "VALID")],                # valid MPAN in a fallback month, MPAN shared
             mpan={"k1": "1999999999991", "k2": "1000000000002"}, mcs_mpans={"1000000000001", "1000000000002"})
    assert s.exclusion_reason["k1"] == "" and s.solar_series["k1"] == "SOLAR_LCT_ADDITIONS_LE4"
    assert s.exclusion_reason["k2"] == "LCT_MCS_MPAN_DUPLICATE"
    mu = C.mcs_unusable_solar(_mcs([("v1", "2025-11-05", "P1", 3.0, "1000000000001", "VALID"),
                                    ("x1", "2025-11-05", "P1", 3.0, "", "INVALID", True)]), ["2025-12"])
    assert mu.empty                                                                  # valid MPAN outside fallback months; exact duplicate row


def test_valid_mpan_in_fallback_month_that_removed_by_mpan_does_not_remove_a_second_record():
    s = _run([("LCT", "k1", "2025-12-08", "P1", 3.0), ("LCT", "k2", "2025-12-09", "P1", 3.0)],
             [("v1", "2025-12-05", "P1", 3.0, "1000000000001", "VALID")],
             mpan={"k1": "1000000000001", "k2": "1999999999992"}, mcs_mpans={"1000000000001"})
    assert s.exclusion_reason["k1"] == "LCT_MCS_MPAN_DUPLICATE" and s.exclusion_reason["k2"] == ""


def test_lct_outside_bad_month_with_mcs_partner_in_bad_month_is_removed():
    s = _run([("LCT", "k1", "2025-11-25", "P1", 3.0), ("LCT", "k2", "2026-02-10", "P2", 3.0)],
             [("u1", "2025-12-03", "P1", 3.0, "", "CORRUPTED_SCIENTIFIC"),
              ("u2", "2026-02-01", "P2", 3.0, "", "INVALID")])                          # corrupted MPAN in an ordinary month
    assert s.fallback_month["k1"] in (False, "False") and s.exclusion_reason["k1"] == "LCT_FALLBACK_POLICY_B_DUPLICATE"
    assert s.exclusion_reason["k2"] == "LCT_FALLBACK_POLICY_B_DUPLICATE" and s.fallback_partner["k2"] == "u2"


# ------------------------------------------------------------------ end to end through candidate.build
M_ = dict(dno="SPN", modified="2026-01-02 08:00:00.5")      # LCT vintage 2026-01-02: months to 2025-12 covered
R = MF.lct_row


@pytest.fixture
def cand(store, tmp_path):
    _reg(store, tmp_path, "UKPN Data for November 2025", [row("2025-11-02", tech=PV, cap="3", mpan="1000000000501")])
    _reg(store, tmp_path, "UKPN Data for December 2025", [                     # MCS MPANs unusable: PROVISIONAL MCS_MPAN_UNUSABLE
        row("2025-12-06", tech=PV, cap="3", mpan="1.00000000041E+12", pc="AB1 1AD"),
        row("2025-12-05", tech=HP, cap="8", mpan="1.00000000042E+12", pc="AB1 1AB")])
    lct = [R("G1", "Solar PV", "2025-11-20", "3", "kW", "1999999999921", "AB1 1AD", **M_),   # November (not a bad month), 16 days: removed
           R("G2", "Solar PV", "2025-12-30", "3", "kW", "1999999999922", "AB1 1AD", **M_),   # same MCS record, 24 days: kept (one-to-one)
           R("H1", "Heat Pump", "2025-12-07", "5", "kW", "1999999999931", "AB1 1AB", **M_)]  # HP POSSIBLE to an unusable MCS MPAN: kept
    p = MF.lct_file_full(tmp_path / "lct.csv", lct, "PASCAL")
    m = CAND.build(store, lct_path=p, published_dir=str(tmp_path / "none"), dfes_paths={}, ecr_path=str(tmp_path / "none_ecr.csv"),
                   progress=lambda *_: None)
    return m, store.path("candidates", m["candidate_id"])


def test_end_to_end_fallback_b_one_to_one_outside_bad_month_and_qa(cand):
    m, d = cand
    s = pd.read_csv(os.path.join(d, "solar_le4_records.csv"), keep_default_na=False).set_index("record_id")
    assert s.exclusion_reason["G1"] == "LCT_FALLBACK_POLICY_B_DUPLICATE" and s.solar_series["G2"] == "SOLAR_LCT_ADDITIONS_LE4"
    fp = pd.read_csv(os.path.join(d, "solar_le4_fallback_pairs.csv"), keep_default_na=False)
    assert fp.lct_id.tolist() == ["G1"] and fp.mcs_period.tolist() == ["2025-12"] and fp.lct_in_fallback_month.astype(str).tolist() == ["False"]
    sm = m["solar_series"]["summary"]
    assert sm["all_months"]["excluded"]["LCT_FALLBACK_POLICY_B_DUPLICATE"] == 1 and sm["method"] == "solar-le4-mpan/2"
    assert sm["fallback_rule"] == C.FALLBACK_RULE
    qa = pd.read_csv(os.path.join(d, "qa.csv")).set_index("check")
    for c in ("solar_fallback_b_one_to_one", "solar_lct_additions_mpan_not_in_mcs", "solar_every_record_counted_or_excluded_once"):
        assert qa.passed[c], c


def test_end_to_end_heat_pumps_unchanged(cand):
    _, d = cand
    s = pd.read_csv(os.path.join(d, "solar_le4_records.csv"), keep_default_na=False)
    assert "H1" not in set(s.record_id)                                               # heat pumps never enter the solar rule
    pol = pd.read_csv(os.path.join(d, "policy_totals_dno.csv"))
    hp = lambda p: int(pol[(pol.policy == p) & (pol.technology == "Heat Pump")].installs.sum())
    assert hp("B_MCS_PLUS_LCT_UNCONFIRMED") - hp("A_MCS_ONLY") == 1                  # H1 (POSSIBLE) still counted by Policy B
    rec = pd.read_csv(os.path.join(d, "recommended_dno_monthly.csv"))
    assert set(rec.technology) == {"Heat Pump"} and int(rec[rec.period == "2025-12"].installs.sum()) == 2


def test_outputs_version_bumped():
    assert CAND.OUTPUTS_VERSION == "20b.6" and C.SOLAR_METHOD_VERSION == "solar-le4-mpan/2"

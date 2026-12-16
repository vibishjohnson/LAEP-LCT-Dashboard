"""Phase 22: long-term DFES trackers (data_manager/review_forecasts.py); ED3 sensitivities in test_review_ed3_sensitivity.py."""
import pytest

from data_manager import review_forecasts as F


def test_fy_label_follows_regulatory_year():
    assert F.fy_label(2024) == "2024/25"      # source year 2024 = stock at 31 March 2025
    assert F.fy_label(2032) == "2032/33"
    assert F.fy_label(2050) == "2050/51"


def test_monthly_from_annual_twelve_equal_steps_and_exact_march_values():
    m = F.monthly_from_annual({2025: 120.0, 2026: 240.0, 2027: 180.0}, "2026-03", "2028-03")   # includes a decline
    assert m["2026-03"] == 120.0 and m["2027-03"] == 240.0 and m["2028-03"] == 180.0
    assert m["2026-04"] == 130.0 and m["2027-02"] == 230.0 and m["2027-04"] == 235.0


# The 45% / two-year-delay sensitivities were replaced by the ED3 submitted sensitivities (approved by user 2026-12-15):
# see tests/test_review_ed3_sensitivity.py.


def test_annual_anchors_reads_only_31_march_anchors():
    rows = ["DNO,value,EV_Type,forecast_source,forecast_scenario,period,is_anchor,source_year"]
    for y in (2024, 2025):
        rows.append(f"EPN,{100 + y},BEV,DFES,HolisticTransition,{y + 1}-03,True,{y}")
        rows.append(f"EPN,999,BEV,DFES,HolisticTransition,{y + 1}-06,False,{y + 1}")
    a = F.annual_anchors("\n".join(rows).encode(), "DNO", "EV_Type")
    assert a["EPN"]["dfes"]["BEV"][:3] == [2124.0, 2125.0, None]

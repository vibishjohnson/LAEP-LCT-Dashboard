"""Phase 22: long-term DFES trackers and uptake sensitivities (data_manager/review_forecasts.py)."""
import pytest

from data_manager import review_forecasts as F


def _stock(vals, first=2024):
    return {first + i: v for i, v in enumerate(vals)}


def test_fy_label_follows_regulatory_year():
    assert F.fy_label(2024) == "2024/25"      # source year 2024 = stock at 31 March 2025
    assert F.fy_label(2032) == "2032/33"
    assert F.fy_label(2050) == "2050/51"


def test_hp_sensitivity_example_100k_to_200k_gives_145k():
    st = _stock([50_000, 100_000, 200_000] + [200_000] * 6)          # 2024..2032
    s = F.hp_sensitivity(st)
    assert s[2025] == 100_000                                          # starts at the DFES stock at 31 March 2026
    assert s[2026] == pytest.approx(145_000)


def test_hp_sensitivity_increments_are_45pct_of_dfes_increments_and_stop_2032():
    st = _stock([10, 20, 50, 90, 80, 150, 260, 400, 560, 700])        # includes a decline 2027 -> 2028
    s = F.hp_sensitivity(st)
    assert sorted(s) == list(range(2025, 2033))
    for y in range(2026, 2033):
        assert s[y] - s[y - 1] == pytest.approx(0.45 * (st[y] - st[y - 1]))
    assert s[2028] < s[2027]                                           # genuine negative change preserved
    assert st == _stock([10, 20, 50, 90, 80, 150, 260, 400, 560, 700])  # anchors untouched


def test_hp_sensitivity_is_not_45pct_of_stock():
    st = _stock([0, 100, 200, 300, 400, 500, 600, 700, 800])
    assert F.hp_sensitivity(st)[2032] != pytest.approx(0.45 * st[2032])


def test_hp_components_sum_to_combined():
    dom = _stock([1, 5, 9, 20, 33, 41, 60, 71, 90])
    hyb = _stock([0, 2, 7, 7, 12, 30, 31, 45, 50])
    tot = {y: dom[y] + hyb[y] for y in dom}
    sd, sh, stt = F.hp_sensitivity(dom), F.hp_sensitivity(hyb), F.hp_sensitivity(tot)
    for y in stt:
        assert stt[y] == pytest.approx(sd[y] + sh[y])


def test_ev_delay_example_table():
    st = _stock([100_000, 130_000, 170_000, 220_000, 300_000, 390_000, 480_000, 600_000, 700_000])
    s = F.ev_delay_sensitivity(st)
    assert [s[y] for y in range(2024, 2030)] == [100_000, 100_000, 100_000, 130_000, 170_000, 220_000]
    assert sorted(s) == list(range(2024, 2033))


def test_ev_delay_shifts_additions_by_exactly_two_years():
    st = _stock([10, 13, 17, 22, 30, 25, 40, 61, 70])                # includes a decline 2028 -> 2029
    s = F.ev_delay_sensitivity(st)
    assert s[2024] == st[2024]
    assert s[2025] - s[2024] == 0 and s[2026] - s[2025] == 0
    for y in range(2027, 2033):
        assert s[y] - s[y - 1] == pytest.approx(st[y - 2] - st[y - 3])
    assert s[2027] - s[2026] == st[2025] - st[2024]                    # FY 2027/28 gets the DFES FY 2025/26 addition


def test_ev_delay_is_not_a_shift_of_stock():
    st = _stock([10, 13, 17, 22, 30, 38, 40, 61, 70])
    s = F.ev_delay_sensitivity(st)
    assert s[2028] == pytest.approx(st[2024] + (st[2026] - st[2024]))   # = 17, equals shifted stock only because start is shared
    assert s[2032] == pytest.approx(st[2024] + (st[2030] - st[2024]))


def test_ev_components_sum_to_combined():
    bev = _stock([5, 9, 14, 20, 27, 35, 44, 54, 65])
    phev = _stock([3, 4, 4, 5, 5, 6, 6, 6, 7])
    tot = {y: bev[y] + phev[y] for y in bev}
    sb, sp, stt = F.ev_delay_sensitivity(bev), F.ev_delay_sensitivity(phev), F.ev_delay_sensitivity(tot)
    for y in stt:
        assert stt[y] == pytest.approx(sb[y] + sp[y])


def test_sensitivities_skip_incomplete_series_instead_of_zero_filling():
    full = [float(i) for i in range(len(F.YEARS))]
    gap = list(full)
    gap[3] = None                                                      # source year 2027 missing
    lt = {"la": {"A": {"dfes": {"Lct_BB005": full}}, "B": {"dfes": {"Lct_BB005": gap}}, "C": {"dfes": {"Lct_BB005": full}}}}
    base = {"la": {"A": {"opening": 10.0, "fy_installs": 5.0}, "C": {"opening": None, "fy_installs": 3.0}}}
    out = F.sensitivities(lt, {"la": {"A": {"dfes": {"BEV": full}}}}, base)
    assert "A" in out["hp"]["la"] and "B" not in out["hp"]["la"]
    assert out["hp"]["la"]["A"]["base"] == 15.0
    assert out["hp"]["la"]["C"]["base"] is None                         # no opening: no baseline, not zero
    assert len(out["hp"]["la"]["A"]["uptake"]["Lct_BB005"]) == 85      # March 2026 .. March 2033
    assert len(out["ev"]["la"]["A"]["BEV"]) == 9 and len(out["evm"]["la"]["A"]["BEV"]) == 97
    assert out["hpMonths"][0] == "2026-03" and out["hpMonths"][-1] == "2033-03" and out["evMonths"][-1] == "2033-03"


def test_hp_actual_based_example_120k_baseline():
    st = _stock([150_000, 200_000, 300_000, 420_000, 430_000, 440_000, 450_000, 460_000, 470_000])
    s = F.hp_sensitivity(st, start_value=120_000)
    assert s[2025] == 120_000                                           # actual-based stock at 31 March 2026, not DFES 200,000
    assert s[2026] == pytest.approx(165_000)
    assert s[2027] == pytest.approx(219_000)


def test_hp_monthly_uptake_twelve_equal_steps_and_exact_march_values():
    st = _stock([150_000, 200_000, 300_000, 420_000, 380_000, 440_000, 450_000, 460_000, 470_000])   # includes a decline
    up = F.hp_uptake_monthly(st)
    months = F.month_periods(*F.HP_MONTHS)
    assert len(up) == len(months) == 85 and up[0] == 0
    annual = F.hp_sensitivity(st, start_value=0.0)
    for y in range(2026, 2033):
        i0, i1 = months.index(f"{y}-03"), months.index(f"{y + 1}-03")
        steps = [up[i] - up[i - 1] for i in range(i0 + 1, i1 + 1)]
        assert len(steps) == 12 and max(steps) - min(steps) < 1e-9          # 12 equal monthly additions
        assert sum(steps) == pytest.approx(0.45 * (st[y] - st[y - 1]))     # = 45% of the DFES annual addition
        assert up[i1] == pytest.approx(annual[y])                           # March = annual sensitivity
    assert up[months.index("2029-03")] < up[months.index("2028-03")]        # decline preserved


def test_hp_combined_stock_equals_base_plus_component_uptakes():
    dom = _stock([10, 20, 50, 90, 80, 150, 260, 400, 560])
    hyb = _stock([1, 2, 7, 7, 12, 30, 31, 45, 50])
    entry = {"base": 100.0, "uptake": {"d": F.hp_uptake_monthly(dom), "h": F.hp_uptake_monthly(hyb)}}
    tot = {y: dom[y] + hyb[y] for y in dom}
    exp = F.hp_sensitivity(tot, start_value=100.0)
    got = F.hp_annual_from_embedded(entry, ["d", "h"])
    assert got == pytest.approx([exp[y] for y in range(2025, 2033)])


def test_ev_monthly_flat_two_years_then_equal_steps_matching_annual():
    st = _stock([100_000, 130_000, 170_000, 220_000, 300_000, 390_000, 480_000, 600_000, 700_000])
    ann = F.ev_delay_sensitivity(st)
    m = F.ev_monthly(ann)
    months = F.month_periods(*F.EV_MONTHS)
    assert len(m) == 97 and months[0] == "2025-03" and months[-1] == "2033-03"
    assert all(v == 100_000 for v in m[:months.index("2027-03") + 1])        # no additions April 2025 - March 2027
    for y in range(2024, 2033):
        assert m[months.index(f"{y + 1}-03")] == pytest.approx(ann[y])
    i0 = months.index("2027-03")
    steps = [m[i] - m[i - 1] for i in range(i0 + 1, i0 + 13)]
    assert max(steps) - min(steps) < 1e-9 and steps[0] == pytest.approx((st[2025] - st[2024]) / 12)


def test_annual_anchors_reads_only_31_march_anchors():
    rows = ["DNO,value,EV_Type,forecast_source,forecast_scenario,period,is_anchor,source_year"]
    for y in (2024, 2025):
        rows.append(f"EPN,{100 + y},BEV,DFES,HolisticTransition,{y + 1}-03,True,{y}")
        rows.append(f"EPN,999,BEV,DFES,HolisticTransition,{y + 1}-06,False,{y + 1}")
    a = F.annual_anchors("\n".join(rows).encode(), "DNO", "EV_Type")
    assert a["EPN"]["dfes"]["BEV"][:3] == [2124.0, 2125.0, None]

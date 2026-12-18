"""
Review v1.7 (stakeholder feedback, approved by the user 2026-12-08): common DFES 31 March 2025 baseline, accuracy metrics, area-split
test, LAEP overview and the page helpers. Review v1.8 (option B, approved by the user 2026-12-10): the EV actual is the PUBLISHED C1 stock
after 31 March 2025 (the 31 March 2025 point = DFES of the geography; SMMT nowcast as published); HT / HTB stay rebased; Heat Pump unchanged.
Synthetic fixtures plus one real-value spot check; nothing under lct_sources / project is written (the LA-LAEP lookup and dashboard.html
are read only).
"""
import json
import os
import re
import shutil
import subprocess

import pytest

from data_manager import review_accuracy as RA
from data_manager import review_build as RB

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INT = "project/output_processed/integration"
LOOKUP = os.path.join(REPO, "lookups", "LA-LAEP lookup.csv")


# ------------------------------------------------------------------ rebasing
def test_rebase_shifts_to_the_dfes_start_and_keeps_growth():
    s = {"2025-03": 100.0, "2025-06": 130.0, "2026-03": 180.0}
    r = RA.rebase(s, 90.0)
    assert r == {"2025-03": 90.0, "2025-06": 120.0, "2026-03": 170.0}
    assert all(r[p] - r["2025-03"] == s[p] - s["2025-03"] for p in s)            # own growth since t0 unchanged


def test_rebase_refuses_without_a_dfes_baseline_or_own_t0_value():
    with pytest.raises(RA.NoBaseline, match="no DFES baseline"):
        RA.rebase({"2025-03": 1.0, "2026-03": 2.0}, None)
    with pytest.raises(RA.NoBaseline, match="no DFES baseline"):
        RA.rebase({"2025-03": 1.0}, float("nan"))
    with pytest.raises(RA.NoBaseline, match="no 2025-03 value"):
        RA.rebase({"2026-03": 2.0}, 5.0)
    # v1.8.1 (F1): a DFES 31 March 2025 value of zero is no baseline either (never rebased onto zero)
    with pytest.raises(RA.NoBaseline, match="no DFES baseline"):
        RA.rebase({"2025-03": 1.0, "2026-03": 2.0}, 0.0)
    assert RA.no_baseline(None) and RA.no_baseline(float("nan")) and RA.no_baseline(0) and RA.no_baseline(0.0) and not RA.no_baseline(1e-9)


# ------------------------------------------------------------------ metrics, RAG, effects
def test_rag_thresholds_are_provisional_and_inclusive():
    assert RA.RAG_THRESHOLDS == {"green": 10.0, "amber": 25.0, "label": "provisional thresholds"}
    assert [RA.rag(x) for x in (0, -10, 10, 10.01, -25, 25, 25.01, -40)] == ["green", "green", "green", "amber", "amber", "amber", "red", "red"]
    assert RA.rag(None) is None


def test_metrics_sign_side_closest_effects_and_additions():
    m = RA.metrics(100.0, 50.0, {"dfes": 125.0, "ht": 110.0, "htb": 120.0})
    assert m["series"]["dfes"]["variance"] == -25.0 and m["series"]["dfes"]["pct"] == pytest.approx(-20.0)
    assert m["series"]["dfes"]["side"] == "forecast above actual" and m["series"]["dfes"]["rag"] == "amber"
    assert m["series"]["ht"]["add_ratio"] == pytest.approx(50 / 60) and m["actual_additions"] == 50.0
    assert m["closest"] == "ht" and m["closest_tied"] == ["ht"]
    assert m["laep_effect"] == "closer" and m["tresp_effect"] == "further"     # HT closer than HTB; DFES further than HT
    below = RA.metrics(100.0, 50.0, {"dfes": 80.0, "ht": None, "htb": 100.0})
    assert below["series"]["dfes"]["side"] == "forecast below actual" and below["series"]["dfes"]["pct"] == pytest.approx(25.0)
    assert below["series"]["ht"] is None and below["laep_effect"] == "unavailable" and below["tresp_effect"] == "unavailable"
    assert below["series"]["htb"]["side"] == "forecast equals actual" and below["closest"] == "htb"


def test_equal_effect_and_ties_within_tolerance():
    m = RA.metrics(100.0, 0.0, {"dfes": 90.0, "ht": 110.0, "htb": 110.0 + 1e-9})
    assert m["laep_effect"] == "equal" and m["closest_tied"] == ["ht", "htb"] and m["closest"] == "ht"
    assert RA.effect(10.0, 10.04) == "equal" and RA.effect(10.0, 10.06) == "closer" and RA.effect(-10.06, 10.0) == "further"


def test_zero_forecast_has_no_percentage():
    m = RA.metrics(10.0, 2.0, {"dfes": 0.0, "ht": 5.0, "htb": 5.0})
    assert m["series"]["dfes"] is None and m["series"]["ht"]["pct"] == pytest.approx(100.0)


def _ukpn_real_inputs():
    """UKPN Total EV (BEV + PHEV), embedded values of review builds dm_20261208T142401Z / dm_20261209T164303Z: C1 excl. buses / HGVs
    716,342 (2025-03) and 893,276 (2026-03); DFES 661,867 / 968,363; HT = HTB 712,958.18 at 2025-03; HT 1,012,820.65 and HTB 991,444.47 at 2026-03."""
    e = {"actual": {"2025-03": 716342.0, "2026-03": 893276.0}, "dfes": {"2025-03": 661867.0, "2026-03": 968363.0},
         "ht": {"2025-03": 712958.1796612109, "2026-03": 1012820.6508003878}, "htb": {"2025-03": 712958.1796612109, "2026-03": 991444.4741801418}}
    return {"dno": {"UKPN Total": {"Total": e}}}


def test_real_value_spot_check_ukpn_ev_31_march_2026_published_actual():
    """v1.8 (option B): the actual is the published C1 893,276 (no offset); HT / HTB rebased to DFES 661,867; DFES as published."""
    acc = RA.ev_accuracy(_ukpn_real_inputs(), ["2026-03"])
    e = acc["dno"]["UKPN Total"]["Total"]
    a = e["at"]["2026-03"]
    m = a
    # v1.8.1 (F2): reported as C1 - DFES at 31 March 2025 (positive = the first-quarter step is larger than C1 growth alone)
    assert e["status"] == "ok" and e["dfes0"] == 661867.0 and e["c1_minus_dfes0"] == 54475.0 and "offset" not in e
    assert a["actual"] == 893276.0                                                          # published, not 838,801 (v1.7 rebased)
    assert a["forecasts"]["dfes"] == 968363.0 and round(a["forecasts"]["ht"]) == 961729 and round(a["forecasts"]["htb"]) == 940353
    assert [round(m["series"][s]["pct"], 2) for s in ("dfes", "ht", "htb")] == [-7.75, -7.12, -5.01]
    assert [m["series"][s]["rag"] for s in ("dfes", "ht", "htb")] == ["green", "green", "green"]
    assert m["closest"] == "htb" and m["laep_effect"] == "further" and m["tresp_effect"] == "further"
    # v1.8.1 (F3): geography-specific caveat; the direction is stated for both signs
    assert RA.ev_variance_caveat(e["c1_minus_dfes0"]) == ("EV variance includes the C1 − DFES difference at 31 March 2025 (UKPN +54,475); where "
                                                          "positive, forecasts look closer to actuals than a pure growth comparison; where negative, further.")
    assert RA.ev_variance_caveat(-1234.4, "Essex LAEP") == ("EV variance includes the C1 − DFES difference at 31 March 2025 (Essex LAEP −1,234); where "
                                                            "positive, forecasts look closer to actuals than a pure growth comparison; where negative, further.")
    assert "not available" in RA.ev_variance_caveat(None, "X") and "0" not in RA.ev_variance_caveat(None, "X").split("(")[1].split(")")[0]


# ------------------------------------------------------------------ assembly from embedded-style files
def _ev_files(no_dfes_la=None, no_t0_actual_la=None, zero_dfes_t0=None):
    """zero_dfes_t0 = {la: fuels}: DFES 31 March 2025 value 0 for those LA (and matching LAEP) fuels; later DFES values non-zero."""
    zero_dfes_t0 = zero_dfes_t0 or {}
    acts, fcs = ["period,DNO,EV_Type,install_count"], ["DNO,value,EV_Type,forecast_source,forecast_scenario,period"]
    la_a, la_f = ["period,LAD22CD,EV_Type,value"], ["LAD22CD,value,EV_Type,forecast_source,forecast_scenario,period"]
    lp_a, lp_f = ["period,LAEP,EV_Type,value"], ["LAEP,value,EV_Type,forecast_source,forecast_scenario,period"]
    for d, k in (("EPN", 1), ("LPN", 2), ("SPN", 3)):
        for t, m in (("BEV", 1.0), ("PHEV", 0.5)):
            for p, a in (("2025-03", 100), ("2026-03", 150), ("2026-06", 160)):
                acts.append(f"{p},{d},{t},{int(a * k * m)}")
            for src, sc, v0, v1 in (("DFES", "HolisticTransition", 90, 160), ("NESO", "HolisticTransition", 110, 170), ("NESO", "HolisticTransitionBasic", 110, 165)):
                for p, v in (("2025-03", v0), ("2026-03", v1), ("2026-06", v1 + 5)):
                    fcs.append(f"{d},{v * k * m},{t},{src},{sc},{p}")
    for la, k in (("E1", 1.0), ("E2", 2.0)):
        for t in ("BEV", "PHEV"):
            for p, a in (("2025-03", 10), ("2026-03", 14), ("2026-06", 15)):
                if la == no_t0_actual_la and p == "2025-03":
                    continue
                la_a.append(f"{p},{la},{t},{a * k}")
                lp_a.append(f"{p},L{la},{t},{a * k}")
            for src, sc, v0, v1 in (("DFES", "HolisticTransition", 9, 15), ("NESO", "HolisticTransition", 11, 16), ("NESO", "HolisticTransitionBasic", 11, 15)):
                if src == "DFES" and la == no_dfes_la:
                    continue
                for p, v in (("2025-03", v0), ("2026-03", v1), ("2026-06", v1)):
                    if src == "DFES" and p == "2025-03" and t in zero_dfes_t0.get(la, ()):
                        v = 0
                    la_f.append(f"{la},{v * k},{t},{src},{sc},{p}")
                    lp_f.append(f"L{la},{v * k},{t},{src},{sc},{p}")
    j = lambda rows: ("\n".join(rows) + "\n").encode()
    return {f"{INT}/ev_actuals_dno.csv": j(acts), f"{INT}/monthly_forecast_dno.csv": j(fcs), f"{INT}/ev_actuals_la.csv": j(la_a),
            f"{INT}/monthly_forecast_la.csv": j(la_f), f"{INT}/ev_actuals_laep.csv": j(lp_a), f"{INT}/monthly_forecast_laep.csv": j(lp_f)}


def test_ev_accuracy_end_to_end_published_actual_and_missing_baseline_refused():
    acc = RA.ev_accuracy(RA.ev_inputs(_ev_files(no_dfes_la="E2"), ["2025-03", "2026-03", "2026-06"]), ["2026-03", "2026-06"])
    e = acc["dno"]["UKPN Total"]["Total"]
    # UKPN Total = EPN + LPN + SPN (x 1, 2, 3) and BEV + PHEV (x 1, 0.5): factor 9
    assert e["dfes0"] == 90 * 9 and e["actual0_raw"] == 100 * 9 and e["c1_minus_dfes0"] == 10 * 9          # C1 - DFES at 31 March 2025
    a = e["at"]["2026-03"]
    # v1.8 (option B): actual after 31 March 2025 = the published C1 value (no offset); HT / HTB still rebased to DFES(t0); DFES as published
    assert a["actual"] == 150 * 9 and a["actual_raw"] == 150 * 9 and e["at"]["2026-06"]["actual"] == 160 * 9
    assert a["forecasts"] == {"dfes": 160 * 9, "ht": 90 * 9 + 60 * 9, "htb": 90 * 9 + 55 * 9}
    assert a["series"]["dfes"]["pct"] == pytest.approx((150 - 160) / 160 * 100)
    assert a["actual_additions"] == 150 * 9 - 90 * 9                     # published actual - DFES(t0): includes the DFES - C1 difference
    assert e["at"]["2026-06"]["interpolated_forecasts"] is True and a["interpolated_forecasts"] is False
    assert acc["dno"]["EPN"]["BEV"]["at"]["2026-03"]["actual"] == 150.0
    assert acc["la"]["E1"]["Total"]["status"] == "ok" and acc["la"]["E1"]["Total"]["at"]["2026-03"]["actual"] == 28.0
    assert acc["la"]["E2"]["Total"]["status"] == "no_dfes_baseline" and "at" not in acc["la"]["E2"]["Total"]   # refused, never zero


def test_ev_accuracy_without_a_c1_value_at_t0_still_compares_the_published_actual():
    """Option B needs no C1 31 March 2025 value for the comparison (the actual is not rebased); only the offset is unknown."""
    acc = RA.ev_accuracy(RA.ev_inputs(_ev_files(no_t0_actual_la="E2"), ["2025-03", "2026-03"]), ["2026-03"])
    e = acc["la"]["E2"]["Total"]
    assert e["status"] == "ok" and e["c1_minus_dfes0"] is None and e["actual0_raw"] is None
    assert e["at"]["2026-03"]["actual"] == 56.0 and e["at"]["2026-03"]["forecasts"]["ht"] == 36 + 64 - 44


def test_ev_zero_dfes_t0_is_no_baseline_and_left_out_of_the_area_split():
    """v1.8.1 (F1): a DFES 31 March 2025 value of 0 is no DFES baseline (real cases: North Northamptonshire, Chichester): no comparison,
    no C1 - DFES value, HT / HTB not rebased; the LA's C1 stock is NOT counted as additions in the area-split scaling."""
    acc = RA.ev_accuracy(RA.ev_inputs(_ev_files(zero_dfes_t0={"E2": ("BEV", "PHEV")}), ["2025-03", "2026-03"]), ["2026-03"])
    for ty in ("Total", "BEV", "PHEV"):
        e = acc["la"]["E2"][ty]
        assert e["status"] == "no_dfes_baseline" and e["baseline"] == "zero" and "at" not in e and e.get("c1_minus_dfes0") is None, ty
        assert acc["laep"]["LE2"][ty]["status"] == "no_dfes_baseline"
    assert acc["la"]["E1"]["Total"]["status"] == "ok" and acc["la"]["E1"]["Total"]["baseline"] == "dfes"
    out, k = RA.area_split(acc["la"], acc["la"], "Total", "2026-03")
    # only E1 pools: actual additions 28 - 18 = 10 (E2's published stock 56 is not an addition), DFES additions 30 - 18 = 12
    assert k["dfes"]["las"] == 1 and k["dfes"]["actual_additions"] == pytest.approx(10.0) and k["dfes"]["k"] == pytest.approx(10 / 12)
    assert "E2" not in out and out["E1"]["series"]["dfes"]["forecast"] == pytest.approx(28.0)


def test_ev_zero_dfes_t0_for_one_fuel_only():
    """v1.8.1 (F1): per geography AND fuel (real case: Cherwell PHEV); the other fuel and the Total (non-zero DFES) still compare."""
    acc = RA.ev_accuracy(RA.ev_inputs(_ev_files(zero_dfes_t0={"E2": ("PHEV",)}), ["2025-03", "2026-03"]), ["2026-03"])
    assert acc["la"]["E2"]["PHEV"]["status"] == "no_dfes_baseline" and acc["la"]["E2"]["PHEV"]["baseline"] == "zero"
    assert acc["la"]["E2"]["BEV"]["status"] == "ok" and acc["la"]["E2"]["Total"]["status"] == "ok" and acc["la"]["E2"]["Total"]["dfes0"] == 18.0
    _, k = RA.area_split(acc["la"], acc["la"], "PHEV", "2026-03")
    assert k["dfes"]["las"] == 1


def test_ev_area_split_scales_to_the_sum_of_published_actuals():
    acc = RA.ev_accuracy(RA.ev_inputs(_ev_files(), ["2025-03", "2026-03"]), ["2026-03"])
    out, k = RA.area_split(acc["la"], acc["la"], "Total", "2026-03")
    # E1: actual 28 (published), DFES(t0) 18; E2: 56, 36 -> actual additions 30; DFES additions (30 - 18) + (60 - 36) = 36
    assert k["dfes"]["actual_additions"] == pytest.approx(30.0) and k["dfes"]["k"] == pytest.approx(30 / 36)
    tot = sum(out[g]["series"]["dfes"]["forecast"] for g in ("E1", "E2"))
    assert tot == pytest.approx(28 + 56)                                     # scaled forecasts sum to the published actuals


def _hp_files(zero_la=None):
    """zero_la: an extra LA whose DFES 31 March 2025 values are 0 for both types (real cases: South Holland, Cherwell) and whose actuals
    carry a DFES opening of 0."""
    acts = {"dno": ["period,DNO,actual_install_count,dfes_opening_stock"], "la": ["period,LAD22CD,actual_install_count,dfes_opening_stock"],
            "laep": ["period,LAEP,actual_install_count,dfes_opening_stock"]}
    fcs = {lvl: [f"{g},value,building_block_id,forecast_source,forecast_scenario,period"] for lvl, g in RA.GEO.items()}
    months = [f"2025-{m:02d}" for m in range(4, 13)] + ["2026-01", "2026-02", "2026-03"]
    for lvl, geos in (("dno", ("EPN", "LPN", "SPN")), ("la", ("E1", "E2") + ((zero_la,) if zero_la else ())), ("laep", ("L1",))):
        for g in geos:
            for p in months:
                acts[lvl].append(f"{p},{g},10,{'' if g == 'E2' else 0 if g == zero_la else 30}")
            if g == "E2":
                fcs[lvl] += [f"{g},5,Lct_BB005,NESO,HolisticTransition,2025-03", f"{g},9,Lct_BB005,NESO,HolisticTransition,2026-03"]
                continue
            for bb, share in (("Lct_BB005", 20), ("Lct_BB006", 10)):
                for src, sc, v0, v1 in (("DFES", "HolisticTransition", share, share * 5), ("NESO", "HolisticTransition", share + 2, share * 5 + 2),
                                        ("NESO", "HolisticTransitionBasic", share + 2, share * 2)):
                    fcs[lvl] += [f"{g},{0 if (g == zero_la and src == 'DFES') else v0},{bb},{src},{sc},2025-03", f"{g},{v1},{bb},{src},{sc},2026-03"]
    j = lambda rows: ("\n".join(rows) + "\n").encode()
    files = {f"{INT}/hp_actuals_{lvl}.csv": j(r) for lvl, r in acts.items()}
    files.update({f"{INT}/hp_monthly_forecast_{lvl}.csv": j(r) for lvl, r in fcs.items()})
    hp_ukpn = {"Lct_BB005": {"2025-03": 61.0, "2026-03": 301.0}, "Lct_BB006": {"2025-03": 31.0, "2026-03": 151.0}, "opening": 92.0}
    return files, hp_ukpn


def test_hp_accuracy_position_types_and_ukpn_network_level():
    files, U = _hp_files()
    acc = RA.hp_accuracy(RA.hp_inputs(files, U, ["2025-03", "2026-03"]))
    e = acc["dno"]["EPN"]["Total"]
    a = e["at"]["2026-03"]
    assert e["dfes0"] == 30 and e["opening"] == 30 and a["actual"] == 30 + 120 and a["installs"] == 120
    assert a["forecasts"] == {"dfes": 150.0, "ht": 30 + 154 - 34, "htb": 30 + 60 - 34}
    assert a["series"]["htb"]["add_ratio"] == pytest.approx(120 / 26) and a["series"]["ht"]["pct"] == pytest.approx(0)
    u = acc["dno"]["UKPN Total"]["Total"]
    assert u["dfes0"] == 92.0 and u["opening"] == 92.0 and u["at"]["2026-03"]["actual"] == 92 + 360     # network-level opening, all DNO installs
    assert u["at"]["2026-03"]["forecasts"]["dfes"] == 452.0 and u["at"]["2026-03"]["forecasts"]["ht"] == 92 + 3 * (154 - 34)
    assert acc["dno"]["EPN"]["Domestic"]["status"] == "not_split" and acc["dno"]["EPN"]["Domestic"]["at"]["2026-03"]["actual"] is None
    assert acc["la"]["E2"]["Total"]["status"] == "no_dfes_baseline"            # no DFES series: no rebased HT either


def test_hp_zero_dfes_t0_is_no_baseline_and_left_out_of_the_area_split():
    """v1.8.1 (F1 applied to Heat Pump, real zero DFES 31 March 2025 values exist): every HP Type of the zero LA has no DFES baseline;
    its installed position is not counted as additions in the area-split scaling."""
    files, U = _hp_files(zero_la="E3")
    acc = RA.hp_accuracy(RA.hp_inputs(files, U, ["2025-03", "2026-03"]))
    for ty in ("Total", "Domestic", "Hybrid"):
        e = acc["la"]["E3"][ty]
        assert e["status"] == "no_dfes_baseline" and e["baseline"] == "zero" and "at" not in e, ty
    assert acc["la"]["E1"]["Total"]["status"] == "ok" and acc["la"]["E1"]["Domestic"]["status"] == "not_split"
    _, k = RA.area_split(acc["la"], acc["la"], "Total", "2026-03")
    assert k["dfes"]["las"] == 1 and k["dfes"]["actual_additions"] == pytest.approx(120.0)     # E1 only


def test_hp_zero_opening_is_no_baseline():
    """Zero-as-missing also for the DFES opening carried by the actuals (installed position = opening + installations)."""
    files, U = _hp_files()
    rel = f"{INT}/hp_actuals_la.csv"
    files[rel] = files[rel].replace(b",E1,10,30", b",E1,10,0")
    acc = RA.hp_accuracy(RA.hp_inputs(files, U, ["2025-03", "2026-03"]))
    assert acc["la"]["E1"]["Total"]["status"] == "no_dfes_baseline" and "at" not in acc["la"]["E1"]["Total"]


def test_overview_rows_carry_their_own_c1_minus_dfes_and_caveat():
    """v1.8.1 (F3): each EV LAEP row carries its own C1 - DFES value and caveat (Heat Pump rows: none)."""
    laeps = {"Essex LAEP": {"informed": "Yes", "las": ["X1"]}, "West London LAEP": {"informed": "No", "las": ["W1"]}}
    ev = {"laep": {"Essex LAEP": {"Total": dict(_entry(10, 20, {"dfes": 30, "ht": 30, "htb": 25}), c1_minus_dfes0=1234.0)},
                   "West London LAEP": {"Total": dict(_entry(10, 20, {"dfes": 30, "ht": 25, "htb": 30}), c1_minus_dfes0=-56.0)}}, "la": {}}
    rows = {r["laep"]: r for r in RA.overview(ev, laeps)["rows"]}
    assert rows["Essex LAEP"]["c1_minus_dfes0"] == 1234.0 and rows["Essex LAEP"]["ev_caveat"] == RA.ev_variance_caveat(1234.0, "Essex LAEP")
    assert "(West London LAEP −56)" in rows["West London LAEP"]["ev_caveat"]
    hp = {"laep": {"Essex LAEP": {"Total": _entry(10, 20, {"dfes": 30, "ht": 30, "htb": 25})}}, "la": {}}
    r = RA.overview(hp, laeps)["rows"][0]
    assert r["c1_minus_dfes0"] is None and r["ev_caveat"] is None


# ------------------------------------------------------------------ area-split test, overview, Hounslow, coverage
def _entry(d0, act, f):
    return {"status": "ok", "dfes0": d0, "at": {"2026-03": dict(RA.metrics(act, d0, f), actual=act, forecasts=f)}}


def s_keys_ok(summary):
    """Closer / equal / further counts exist for both effects and add up (with 'unavailable') to the group size."""
    for d in summary.values():
        for b in ("raw", "split"):
            x = d[b]
            if x["ht_closer"] + x["equal"] + x["ht_further"] + x["unavailable"] != d["n"]:
                return False
            if x["dfes_closer"] + x["dfes_equal"] + x["dfes_further"] + x["dfes_unavailable"] != d["n"]:
                return False
    return True


def test_area_split_removes_the_level_bias():
    # forecasts double the actual additions everywhere: same geographic split -> scaled forecasts equal the actuals exactly
    la = {"A": {"Total": _entry(100, 110, {"dfes": 120, "ht": 120, "htb": 130})}, "B": {"Total": _entry(50, 80, {"dfes": 110, "ht": 110, "htb": 90})}}
    out, k = RA.area_split(la, la, "Total", "2026-03")
    assert k["dfes"]["k"] == pytest.approx(0.5) and k["dfes"]["las"] == 2
    assert out["A"]["series"]["dfes"]["variance"] == pytest.approx(0) and out["B"]["series"]["dfes"]["pct"] == pytest.approx(0)
    assert k["htb"]["k"] == pytest.approx(40 / 70)                               # HTB has a different split: errors remain
    assert out["A"]["series"]["htb"]["variance"] != pytest.approx(0)
    assert RA.metrics(110, 100, {"dfes": 120})["series"]["dfes"]["pct"] != 0     # before scaling the level bias is visible


def test_overview_counts_hounslow_and_splits_informed_and_control():
    """v1.10 (approved 2026-12-17): no fixed exclusion - Hounslow is counted (control group, Informed DFES = No); a LAEP is left out of the
    counts only when review_laep_geo says its forecast and actual LSOA lists differ (overview(..., excluded=...))."""
    laeps = {"Hounslow LAEP": {"informed": "No", "las": ["E09000018"]}, "West London LAEP": {"informed": "No", "las": ["W1"]},
             "Essex LAEP": {"informed": "Yes", "las": ["X1"]}, "Brighton LAEP": {"informed": "Yes", "las": ["B1"]}}
    acc = {"laep": {"Hounslow LAEP": {"Total": _entry(10, 20, {"dfes": 11, "ht": 30, "htb": 40})},
                    "West London LAEP": {"Total": _entry(10, 20, {"dfes": 30, "ht": 25, "htb": 30})},
                    "Essex LAEP": {"Total": _entry(10, 20, {"dfes": 30, "ht": 30, "htb": 25})},
                    "Brighton LAEP": {"Total": _entry(10, 20, {"dfes": 22, "ht": 21, "htb": 30})}},
           "la": {"W1": {"Total": _entry(10, 20, {"dfes": 30, "ht": 25, "htb": 30})}, "X1": {"Total": _entry(10, 20, {"dfes": 30, "ht": 30, "htb": 25})}}}
    assert RA.EXCLUDED_LAEPS == {}
    o = RA.overview(acc, laeps)
    rows = {r["laep"]: r for r in o["rows"]}
    assert not rows["Hounslow LAEP"]["excluded"] and "Hounslow LAEP" in o["included"] and o["excluded"] == {}
    assert rows["Hounslow LAEP"]["control"] and rows["West London LAEP"]["control"] and not rows["Essex LAEP"]["control"]
    assert s_keys_ok(o["summary"])
    s = o["summary"]
    assert s["all"]["n"] == 4 and s["informed"]["n"] == 2 and s["control"]["n"] == 2
    assert s["control"]["raw"]["ht_closer"] == 2                                # Hounslow (HT 30 vs HTB 40) and West London
    assert o["total_abs_error"]["raw"]["dfes"] == pytest.approx(9 + 10 + 10 + 2)  # Hounslow counted
    # data-driven exclusion (a LAEP whose LSOA lists differ): left out of the counts with its reason
    why = "forecast and actual LSOA lists differ for this LAEP"
    ox = RA.overview(acc, laeps, excluded={"Hounslow LAEP": why})
    rx = {r["laep"]: r for r in ox["rows"]}
    assert rx["Hounslow LAEP"]["excluded"] and rx["Hounslow LAEP"]["reason"] == why and "Hounslow LAEP" not in ox["included"]
    assert ox["summary"]["all"]["n"] == 3 and ox["excluded"] == {"Hounslow LAEP": why}
    assert ox["total_abs_error"]["raw"]["dfes"] == pytest.approx(10 + 10 + 2)


def test_lookup_coverage_wording_a5():
    laeps, counties = RA.laep_lookup(LOOKUP)
    assert len(laeps) == 14 and sum(len(v["las"]) for v in laeps.values()) == 62 and counties == ["Essex", "Norfolk", "Suffolk"]
    assert RA.coverage_text(laeps, counties) == ("62 local authorities (districts, unitaries and London boroughs) in 14 LAEPs; Essex, Norfolk and "
                                                 "Suffolk County Councils also participate as upper-tier councils.")
    assert {n for n, v in laeps.items() if v["informed"] == "No"} == {"Hounslow LAEP", "Peterborough LAEP", "West London LAEP"}


# ------------------------------------------------------------------ page
def test_version_and_page_anchors_found_once_in_the_reviewed_presentation_page():
    from data_manager.mcs import dashboard_patch as DP
    assert RB.REVIEW_VERSION == "Review v1.10"
    page = DP.patched_dashboard(open(os.path.join(REPO, "dashboard.html"), encoding="utf-8", newline="").read())
    eol = "\r\n" if "\r\n" in page else "\n"
    for o, _ in RB.PAGE_REPLACEMENTS + RB._hp_page_replacements() + RB._solar_page_replacements():
        assert page.count(o.replace("\n", eol)) == 1, o[:80]
    meta = {"built_at": "t", "laep_coverage": "62 local authorities & more",
            "header": {"title": RB.PAGE_TITLE, "updated": "14 December 2026", "latest": "Heat pumps and solar PV to October 2026 · EV chargers to November 2026"}}
    out = RB._transform(page, "{}", "{}", meta, os.path.join(REPO, "review_build", "vendor"))
    assert "62 local authorities &amp; more" in out and "__LAEP_COVERAGE__" not in out and 'id="reviewTabs"' in out and 'id="reviewBasis"' in out
    assert "yAxisTitle = 'Count';" in out and "Count (units in legend" not in out
    # approved presentation change (2026-12-14): header and footer of the viewer edition, no test banner
    assert f"<title>{RB.PAGE_TITLE}</title>" in out and f"<h1>{RB.PAGE_TITLE}</h1>" in out and "Updated 14 December 2026</p>" in out
    assert "Latest data: Heat pumps and solar PV to October 2026 · EV chargers to November 2026</p>" in out
    assert "Prepared by UK Power Networks" in out and "Sources and methodology: see accompanying notes" in out
    assert 'id="reviewBanner"' not in out and "INTERNAL UKPN TEST BUILD" not in out and "reviewVintages" not in out and "__DENY__" not in out
    # Review v1.9 (approved by user 2026-12-10): Solar PV labels in kW, <= 4 kW, MCS + LCT additions; no kWp / DC / AC / G98 / 4-150 kW wording
    sol = out[out.index("} else if (currentTech === 'Solar PV') {"):]
    assert "name: 'Solar PV ≤4 kW installations: capacity added (kW; MCS + LCT Register additions)'," in out
    assert "label: 'Solar PV Capacity Added'," in out and "label: 'Composition'," in out and "label: 'MCS Capacity Added'," not in out
    chk = out.replace(RB.SELFTEST_JS.replace("__DENY__", json.dumps(RB.DENYLIST + RB.JARGON)).replace("\n", eol), "")   # the self-test's own patterns name the old wording
    for w in ("kWp", "MWp", "kW AC", "domestic rooftop", "Domestic Rooftop", "different population", "4–150 kW band", "Additional LCT Register G98"):
        assert w not in chk, w
        # Review v1.9.1 (approved by user 2026-12-14, fallback b): the Solar PV caveat and note name the unusable-meter-number match
        # (viewer wording since the presentation change of 2026-12-14)
        assert out.count("where the MCS meter number is unusable, by postcode, date and capacity, one for one") == 1
        assert "or by postcode, date and capacity where the MCS meter number is unusable" in out
        assert "existing postcode match is used as well" not in out
    assert sol


def test_data_qa_does_not_import_the_accuracy_module():
    src = open(os.path.join(REPO, "data_manager", "review_data_qa.py"), encoding="utf-8").read()
    assert not re.search(r"import\s+[\w., ]*review_accuracy|from\s+[\w.]*review_accuracy\s+import|review_accuracy\s+as\s", src) and "def accuracy_qa(" in src


def _js_function(src, name):
    i = src.index(f"function {name}(")
    j = src.index("{", i)
    depth = 0
    for k in range(j, len(src)):
        depth += {"{": 1, "}": -1}.get(src[k], 0)
        if depth == 0:
            return src[i:k + 1]
    raise AssertionError(name)


NODE = shutil.which("node")


@pytest.mark.skipif(not NODE, reason="node not available")
def test_page_rebasing_ht_htb_only_ev_actual_and_nowcast_published():
    """v1.8 (option B): reviewRebaseRows rebases HT / HTB only; the EV actual and the SMMT nowcast stay as published; the DFES - C1
    difference at 31 March 2025 is reported (offset) but never added."""
    src = RB.REVIEW_JS
    js = "const REVIEW_T0 = '2025-03';\n" + _js_function(src, "reviewRebaseRows") + """
const ev = [{period: '2025-03', actual_install_count: 100, comparison_point_type: 'Observation', dfes_monthly_benchmark: 90, neso_ht: 110, neso_htb: 105, smmt: null},
            {period: '2026-03', actual_install_count: 150, comparison_point_type: 'Observation', dfes_monthly_benchmark: 160, neso_ht: 170, neso_htb: 165, smmt: null},
            {period: '2026-07', actual_install_count: null, comparison_point_type: null, dfes_monthly_benchmark: 170, neso_ht: 175, neso_htb: 170, smmt: 158}];
const i1 = reviewRebaseRows(ev, 'EV Vehicles', true);
const hp = [{period: '2025-03', dfes_monthly_benchmark: 30, neso_ht: 34}, {period: '2026-03', dfes_monthly_benchmark: 150, neso_ht: 148, actual_install_count: 10}];
const i2 = reviewRebaseRows(hp, 'Heat Pump', true);
const nb = [{period: '2025-03', actual_install_count: 5, comparison_point_type: 'Observation', dfes_monthly_benchmark: null, neso_ht: 3}, {period: '2026-03', actual_install_count: 8, comparison_point_type: 'Observation', neso_ht: 9}];
const i3 = reviewRebaseRows(nb, 'EV Vehicles', true);
const pub = [{period: '2025-03', actual_install_count: 100, comparison_point_type: 'Observation', dfes_monthly_benchmark: 90, neso_ht: 110}];
const i4 = reviewRebaseRows(pub, 'EV Vehicles', false);
const z = [{period: '2025-03', actual_install_count: 5, comparison_point_type: 'Observation', dfes_monthly_benchmark: 0, neso_ht: 0, neso_htb: 0},
           {period: '2026-03', actual_install_count: 8, comparison_point_type: 'Observation', dfes_monthly_benchmark: 0, neso_ht: 0, neso_htb: 0}];
const i5 = reviewRebaseRows(z, 'EV Vehicles', true);
const zs = [{period: '2025-03', dfes_monthly_benchmark: '0.0', neso_ht: '0'}, {period: '2026-03', dfes_monthly_benchmark: '0.0', neso_ht: '3'}];
const i6 = reviewRebaseRows(zs, 'Heat Pump', true);
console.log(JSON.stringify({ev, i1, hp, i2, nb, i3, pub, i4, z, i5, zs, i6}));
"""
    o = json.loads(subprocess.run([NODE, "-e", js], capture_output=True, text=True, check=True).stdout)
    assert [r["actual_install_count"] for r in o["ev"]] == [100, 150, None]                                             # published C1
    assert o["ev"][2]["smmt"] == 158                                                                                     # published nowcast
    assert [r["neso_ht"] for r in o["ev"]] == [90, 150, 155] and [r["neso_htb"] for r in o["ev"]] == [90, 150, 155]       # HT / HTB rebased
    assert o["i1"]["c1d"] == 10 and "offset" not in o["i1"] and o["i1"]["a0"] == 100 and o["ev"][1]["dfes_monthly_benchmark"] == 160   # C1 - DFES
    assert o["ev"][1]["_published"]["ht"] == 170
    assert o["hp"][1]["neso_ht"] == 30 + 148 - 34 and o["hp"][1]["actual_install_count"] == 10                           # HP unchanged
    assert o["i3"]["noBaseline"] and o["nb"][1]["actual_install_count"] == 8 and o["nb"][1]["neso_ht"] is None           # HT refused, not zero
    assert o["i4"]["applied"] is False and o["pub"][0]["actual_install_count"] == 100 and o["pub"][0]["neso_ht"] == 110
    # v1.8.1 (F1): a zero DFES 31 March 2025 value is no baseline: HT / HTB not rebased onto zero (not plotted), no C1 - DFES value
    assert o["i5"]["noBaseline"] and o["i5"]["c1d"] is None and [r["neso_ht"] for r in o["z"]] == [None, None] and o["z"][1]["actual_install_count"] == 8
    assert o["i6"]["noBaseline"] and [r["neso_ht"] for r in o["zs"]] == [None, None]                                      # text '0.0' counts as zero


def _ev_series_js(rows, level="LA"):
    """Runs the page's own buildEvSelectedSeries / evOpeningBaseline (dashboard.html, read only) under the v1.8 review overrides."""
    page = open(os.path.join(REPO, "dashboard.html"), encoding="utf-8").read()
    src = RB.REVIEW_JS
    js = ("const EV_BASELINE_PERIOD = '2025-03'; let currentGeographyLevel = %s; const showSmmt = true, showDfes = true, showNesoHt = true, showNesoHtb = true;\n"
          % json.dumps(level)
          + _js_function(page, "evOpeningBaseline") + "\n" + _js_function(page, "buildEvSelectedSeries") + "\nlet reviewEvPlaceholder = false;\n"
          + _js_function(src, "reviewEvOpening") + "\n" + _js_function(src, "reviewEvNoDfesSeries") + "\n" + _js_function(src, "reviewEvOpeningAt") + "\n"
          + _js_function(src, "reviewEvBuild") + """
const pageOpening = evOpeningBaseline, pageBuild = buildEvSelectedSeries;
evOpeningBaseline = rows => reviewEvOpeningAt(rows, currentGeographyLevel, pageOpening);
console.log(JSON.stringify(reviewEvBuild(%s, pageBuild)));
""" % json.dumps(rows))
    return json.loads(subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", check=True).stdout)


@pytest.mark.skipif(not NODE, reason="node not available")
def test_ev_line_starts_at_dfes_then_published_c1_at_every_level():
    rows = [{"period": "2025-03", "actual_install_count": 100, "comparison_point_type": "Observation", "dfes_monthly_benchmark": 90, "neso_ht": 90, "neso_htb": 90, "smmt": None},
            {"period": "2025-06", "actual_install_count": 112, "comparison_point_type": "Observation", "dfes_monthly_benchmark": 100, "neso_ht": 101, "neso_htb": 99, "smmt": None},
            {"period": "2026-03", "actual_install_count": 150, "comparison_point_type": "Observation", "dfes_monthly_benchmark": 160, "neso_ht": 150, "neso_htb": 155, "smmt": None},
            {"period": "2026-04", "actual_install_count": None, "comparison_point_type": None, "dfes_monthly_benchmark": 165, "neso_ht": 155, "neso_htb": 160, "smmt": 154}]
    for level in ("Network", "LA", "LAEP"):
        s = _ev_series_js(rows, level)
        assert [(p["period"], p["value"]) for p in s["observed"]] == [("2025-03", 90), ("2025-06", 112), ("2026-03", 150)], level
        assert s["baselineSource"] == "dfes" and s["smmt"]["points"] == [{"period": "2026-03", "value": 150}, {"period": "2026-04", "value": 154}]


@pytest.mark.skipif(not NODE, reason="node not available")
def test_ev_line_without_dfes_t0_omits_march_2025_and_starts_at_first_c1_value():
    rows = [{"period": "2025-03", "actual_install_count": 100, "comparison_point_type": "Observation", "dfes_monthly_benchmark": None, "smmt": None},
            {"period": "2025-06", "actual_install_count": 112, "comparison_point_type": "Observation", "dfes_monthly_benchmark": None, "smmt": None},
            {"period": "2026-03", "actual_install_count": 150, "comparison_point_type": "Observation", "dfes_monthly_benchmark": None, "smmt": None}]
    s = _ev_series_js(rows, "LA")
    assert [(p["period"], p["value"]) for p in s["observed"]] == [("2025-06", 112), ("2026-03", 150)]       # no 31 March 2025 point, never zero
    assert s["baselineSource"] == "nodfes" and s["latestActualPeriod"] == "2026-03"
    only_t0 = _ev_series_js(rows[:1], "LA")
    assert only_t0 is None


@pytest.mark.skipif(not NODE, reason="node not available")
def test_ev_line_with_zero_dfes_t0_omits_march_2025_and_starts_at_first_c1_value():
    """v1.8.1 (F1): a DFES 31 March 2025 value of 0 (North Northamptonshire, Chichester; Cherwell PHEV) is treated as missing: no
    31 March 2025 point (never plotted at zero), the line starts at the first published C1 value."""
    for zero in (0, 0.0, "0", "0.0"):
        rows = [{"period": "2025-03", "actual_install_count": 658, "comparison_point_type": "Observation", "dfes_monthly_benchmark": zero, "smmt": None},
                {"period": "2025-06", "actual_install_count": 706, "comparison_point_type": "Observation", "dfes_monthly_benchmark": zero, "smmt": None},
                {"period": "2026-03", "actual_install_count": 808, "comparison_point_type": "Observation", "dfes_monthly_benchmark": zero, "smmt": None}]
        for level in ("LA", "LAEP"):
            s = _ev_series_js(rows, level)
            assert [(p["period"], p["value"]) for p in s["observed"]] == [("2025-06", 706), ("2026-03", 808)], (zero, level)
            assert s["baselineSource"] == "nodfes"


@pytest.mark.skipif(not NODE, reason="node not available")
def test_ev_hover_notes_and_first_quarter_annotation_show_c1_minus_dfes():
    """v1.8.1 (F2): the first-quarter wording names C1 - DFES with its sign (positive = the step is larger than C1 growth alone)."""
    src = RB.REVIEW_JS
    js = (_js_function(src, "reviewSigned") + "\n" + _js_function(src, "reviewEvFirstQ") + "\n" + _js_function(src, "reviewEvActualHover") + "\n"
          + _js_function(src, "reviewEvStepAnnotation") + """
const xs = ['2025-03-01', '2025-06-01', '2025-09-01'];
const rb = {c1d: 54475, a0: 716342, dfes0: 661867};
console.log(JSON.stringify({stock: reviewEvActualHover(xs, rb, 'stockChart'), cum: reviewEvActualHover(xs, rb, 'evCumulativeChart'),
  q: reviewEvActualHover(xs.slice(1), rb, 'monthlyChart'), none: reviewEvActualHover(xs, {c1d: null, a0: null, dfes0: 5}, 'stockChart'),
  neg: reviewEvActualHover(xs.slice(1), {c1d: -1200, a0: 10, dfes0: 1210}, 'monthlyChart'),
  ann: reviewEvStepAnnotation({x: xs, y: [661867, 700000, 750000]}, 54475), noAnn: reviewEvStepAnnotation({x: ['2025-03-01'], y: [1]}, 54475),
  nullAnn: reviewEvStepAnnotation({x: xs, y: [1, 2, 3]}, null), fq: reviewEvFirstQ(54475), fqn: reviewEvFirstQ(null)}));
""")
    o = json.loads(subprocess.run([NODE], input=js, capture_output=True, text=True, encoding="utf-8", check=True).stdout)   # stdin: keeps non-ASCII intact on Windows
    # viewer wording (approved presentation change 2026-12-14): "DfT count" instead of C1, same value and sign
    inc = "the step to June 2025 includes the difference between DFES and the DfT count at 31 March 2025 (+54,475)"
    assert o["fq"] == inc and "not available" in o["fqn"]
    assert "starts at the DFES 31 Mar 2025 figure" in o["stock"][0] and "716,342" in o["stock"][0] and "difference +54,475" in o["stock"][0]
    assert "DfT count" in o["stock"][1] and inc in o["stock"][1]
    assert "difference" not in o["stock"][2] and o["stock"][2] == "DfT count (excl. buses and lorries)"
    assert all(inc in t for t in o["cum"][1:])
    assert inc in o["q"][0] and "difference" not in o["q"][1]
    assert "(−1,200)" in o["neg"][0]
    assert "not available" in o["none"][1] and "DFES–C1" not in json.dumps(o, ensure_ascii=False)
    assert not re.search(r"\bC1\b", json.dumps(o, ensure_ascii=False))
    assert o["ann"]["x"] == "2025-06-01" and o["ann"]["y"] == 700000 and o["ann"]["text"] == "step to June 2025 includes the difference<br>between DFES and the DfT count (+54,475)"
    assert o["noAnn"] is None and o["nullAnn"] is None


def test_ev_note_constants_carry_the_approved_wording():
    assert RA.EV_NOTE == ("EV actuals are the published DfT/C1 stock (excl. buses/HGVs). The line starts at the DFES 31 March 2025 value, so the "
                          "first-quarter change (Mar–Jun 2025) includes the C1 − DFES difference at 31 March 2025 ({c1_minus_dfes} at this geography; "
                          "positive = the first-quarter step is larger than C1 growth alone); forecasts HT and HTB are rebased to DFES at 31 March 2025.")
    assert RA.EV_GROWTH_NOTE == ("Growth since 31 March 2025 and the first-quarter change (to June 2025) include the C1 − DFES difference at "
                                 "31 March 2025 ({c1_minus_dfes}).")
    assert "zero" in RA.EV_NO_DFES_NOTE and "never shown as zero" in RA.EV_NO_DFES_NOTE
    assert RA.fmt_signed(-54475.0) == "−54,475" and RA.fmt_signed(1234.4) == "+1,234" and RA.fmt_signed(None) == "not available"
    assert "DFES–C1" not in RA.KEY["actual"] + RA.EV_NOTE + RA.EV_GROWTH_NOTE


def test_page_meta_expected_names_the_2025_03_c1_value():
    """v1.8.1 (F4): ev_exclusion.expected keeps the 2025-03 C1 value as c1_2025_03 (the page plots DFES there), not under "actual"."""
    from data_manager import review_ev_exclusion as EX
    v = {"UKPN Total": {"Total": {"actual": {"2025-03": 716342, "2025-06": 750000}, "nowcast": {"2026-07": 900000}}}}
    out = EX.page_expected(v)
    assert out["UKPN Total"]["Total"] == {"c1_2025_03": 716342, "actual": {"2025-06": 750000}, "nowcast": {"2026-07": 900000}}
    assert v["UKPN Total"]["Total"]["actual"]["2025-03"] == 716342                    # input not mutated


@pytest.mark.skipif(not NODE, reason="node not available")
def test_overview_summary_shows_closer_equal_further_counts():
    src = RB.REVIEW_JS
    js = _js_function(src, "reviewEffectCounts") + """
console.log(JSON.stringify([reviewEffectCounts({closer: 5, equal: 2, further: 6, unavailable: 0}, 13), reviewEffectCounts({closer: 1, equal: 0, further: 0, unavailable: 1}, 2)]));
"""
    o = json.loads(subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", check=True).stdout)
    assert o[0] == "closer 5 · equal 2 · further 6 (of 13)" and o[1] == "closer 1 · equal 0 · further 0 · n/a 1 (of 2)"


@pytest.mark.skipif(not NODE, reason="node not available")
def test_hover_shows_the_as_published_value_of_rebased_lines():
    """Part B: rebased lines carry the as-published value in the hover (customdata), matched by period; blanks are a dash, never zero."""
    src = RB.REVIEW_JS
    js = _js_function(src, "reviewRawCustom") + """
const rows = [{period: '2025-03', _published: {actual: 716342, ht: 712958.2}}, {period: '2026-03', _published: {actual: 893276, ht: null}}];
console.log(JSON.stringify({a: reviewRawCustom(['2025-03-31', '2025-06-30', '2026-03-31'], rows, 'actual'), h: reviewRawCustom(['2025-03', '2026-03'], rows, 'ht'),
                            dup: reviewRawCustom(['2025-03'], rows.concat([{period: '2025-03', _published: {actual: 1}}]), 'actual'), none: reviewRawCustom(['2025-03'], [{period: '2025-03'}], 'actual')}));
"""
    o = json.loads(subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", check=True).stdout)
    assert o["a"] == ["716,342", "—", "893,276"] and o["h"] == ["712,958", "—"]
    assert o["dup"] is None and o["none"] is None                     # ambiguous (several rows per period) or nothing published: no hover value


def test_hp_no_baseline_cards_keep_the_provisional_fy_installations_kpi():
    """D4 / baseline behaviour: areas with no DFES baseline (no accuracy comparison) still show the FY 2025/26 installations KPI labelled PROVISIONAL."""
    src = RB.REVIEW_JS
    body = _js_function(src, "reviewAccuracyKpis")
    nb = body[body.index("e.status === 'no_dfes_baseline'"):body.index("e.status === 'not_split'")]
    assert "reviewFySum(" in nb and "PROVISIONAL" in nb and "Domestic Heat Pump Installations" in nb
    # v1.8.1 (F1): a zero DFES 31 March 2025 value is named as such (the "no DFES 2026 series" wording stays for missing series)
    assert "e.baseline === 'zero'" in nb and "is zero" in nb and "no DFES 2026 series for this area" in nb


def _caveats_js(src, rb, stock_text):
    """Runs the page's reviewRebaseCaveats against stub chart-note elements (no DOM)."""
    txt = {"ev_note": RA.PLAIN_EV_NOTE, "ev_no_dfes_note": RA.PLAIN_EV_NO_DFES_NOTE, "ev_growth_note": RA.PLAIN_EV_GROWTH_NOTE,
           "ev_ht_published": RA.PLAIN_EV_HT_PUBLISHED, "align_note": RA.PLAIN_ALIGN_NOTE}
    js = (f"const REVIEW_TXT = {json.dumps(txt)}; let currentTech = 'EV Vehicles', currentGeographyLevel = 'LA'; const window = {{ __reviewRebase: {json.dumps(rb)} }};\n"
          + "const els = { stockCaveat: { textContent: %s }, monthlyCaveat: { textContent: '' }, evCumulativeCaveat: { textContent: '' } };\n" % json.dumps(stock_text)
          + "const document = { getElementById: id => els[id] || null };\n"
          + "\n".join(_js_function(src, f) for f in ("reviewSigned", "reviewEvC1Text", "reviewEvNote", "reviewRebaseCaveats"))
          + "\nreviewRebaseCaveats(); console.log(JSON.stringify(els.stockCaveat.textContent));")
    return json.loads(subprocess.run([NODE], input=js, capture_output=True, text=True, encoding="utf-8", check=True).stdout)


@pytest.mark.skipif(not NODE, reason="node not available")
def test_no_baseline_stock_note_says_there_is_no_march_2025_point():
    """v1.8.1 (F1): with no DFES baseline (zero DFES 31 March 2025) the page's "All points, including March 2025 ..." sentence is replaced:
    no 31 March 2025 point is plotted, so the note must not describe one."""
    base = ("All points, including March 2025, are calculated quarter-end EV stock estimates. DFES and UKPN lines are independent monthly "
            "interpolated stock trajectories and are not rebased to actuals. Shown to the latest actual observation (2026-06).")
    t = _caveats_js(RB.REVIEW_JS, {"applied": True, "noBaseline": True, "dfes0": 0, "a0": 658, "c1d": None}, base)
    assert t.startswith(RA.PLAIN_EV_NO_DFES_NOTE) and "including March 2025" not in t and "There is no 31 March 2025 point" in t
    assert "Shown to the latest DfT quarter (June 2026)." in t and not re.search(r"\bC1\b|rebased", t)


@pytest.mark.skipif(not NODE, reason="node not available")
def test_ev_stock_note_in_viewer_wording_carries_the_area_value():
    """Approved presentation change (2026-12-14): the EV chart notes use the plain wording with this area's DfT − DFES value."""
    base = ("March 2025 is the selected network area's DFES stock (an opening anchor, not a DVLA-observed value); later points are calculated "
            "quarter-end EV stock estimates. DFES and UKPN lines are independent monthly interpolated stock trajectories and are not rebased to "
            "actuals. Shown to the latest actual observation (2026-06).")
    t = _caveats_js(RB.REVIEW_JS, {"applied": True, "noBaseline": False, "dfes0": 661867, "a0": 716342, "c1d": 54475, "ht0": 1, "htb0": 2}, base)
    assert t.startswith(RA.PLAIN_EV_NOTE.replace("{c1_minus_dfes}", "+54,475")) and RA.PLAIN_ALIGN_NOTE in t
    assert "Later points are DfT quarterly counts." in t and "DVLA" not in t and not re.search(r"\bC1\b|rebased", t)


def test_docs_typographic_minus_and_starting_point_wording():
    """v1.8.1 (F4): tables use the typographic minus; METHODOLOGY says the starting point applies at every level."""
    from data_manager import review_docs as RD
    assert RD.tm(-1234.4) == "−1,234" and RD.tm(1234.4) == "1,234" and RD.tm(-0.4) == "0" and RD.tm(None) == "—"
    assert RD.tm(-12.345, 1, sign=True) == "−12.3" and RD.tm(5, 0, sign=True) == "+5" and RD.tm(-3.21, 1, suffix="%", sign=True) == "−3.2%"
    src = open(os.path.join(REPO, "data_manager", "review_docs.py"), encoding="utf-8").read()
    assert "**Network starting point:**" not in src and "**Starting point at every level" in src and "DFES − C1" not in src


@pytest.mark.skipif(not NODE, reason="node not available")
def test_short_legend_names():
    src = RB.REVIEW_JS
    start = src.index("const REVIEW_SHORT = [")
    end = src.index("]];", start) + 3
    js = src[start:end] + "\n" + _js_function(src, "reviewShort") + """
const names = ['Estimated EV stock', 'DFES', 'UKPN — Holistic Transition before tRESP', 'UKPN — Holistic Transition Basic before tRESP', 'SMMT provisional nowcast',
  'ED3 sensitivity — DFES 2026 Holistic Transition × yearly factor — domestic heat pumps incl. hybrids', 'Installed position: DFES 31 March 2025 stock + domestic heat pump installations since April 2025',
  'DFES — domestic heat pumps incl. hybrids', 'Holistic Transition — hybrid heat pumps', 'Holistic Transition Basic — domestic heat pumps incl. hybrids',
  'HT — Holistic Transition with LAEP, pre-tRESP — BEV', 'HTB — Holistic Transition before LAEP and tRESP — BEV', 'Original DFES 2026 Holistic Transition — BEV',
  'DFES 2026 HT, rooftop ≤4 kW band (reference only)', 'Solar PV ≤4 kW installations: capacity added (kW; MCS + LCT Register additions)',
  'Solar PV ≤4 kW installations: cumulative capacity added since 1 April 2025 (kW; MCS + LCT Register additions)', 'Public charge-point DEVICES first listed on ZapMap (not installation dates)',
  'Charger notifications, non-domestic or unknown property (separate)', 'Domestic charger notifications (LCT Register, Connected; deduplicated)',
  'HT — Holistic Transition with LAEP inputs — BEV', 'HTB — Holistic Transition without LAEP or tRESP inputs — BEV',
  'Public charging devices first listed on ZapMap (not installation dates)', 'Public charging connectors first listed on ZapMap',
  'Vehicle-to-grid (two-way) charger notifications (separate)', 'Net change', 'Domestic charger notifications since 1 April 2025 (LCT Register)'];
console.log(JSON.stringify(names.map(n => reviewShort(n)[0])));
"""
    out = json.loads(subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", check=True).stdout)
    assert out == ["Actual", "DFES 2026", "HT", "HTB", "Estimate", "ED3 sensitivity", "Actual", "DFES 2026", "HT", "HTB", "HT", "HTB", "DFES 2026",
                   "DFES 2026 ≤4 kW (ref.)", "Actual (≤4 kW)", "Actual (≤4 kW)", "Public devices", "Non-domestic / unknown", "Home chargers (actual)",
                   "HT", "HTB", "Public devices", "Public connectors", "Vehicle-to-grid", "Net change", "Home chargers (actual)"]
    assert all(len(n) <= 32 for n in out)


# ------------------------------------------------------------------ approved presentation change (user 2026-12-14): viewer edition
def _deny(text):
    return [t for t, _ in RB.deny_hits(text)]


def test_denylist_is_word_boundary_aware_and_complete():
    want = ["C1", "Policy B", "MCS_IMPORT", "VEH01", "EVBT", "candidate", "review build", "Review v", "NOT LIVE", "seal", "SHA-256", "MCSC-", "EVCC-"]
    assert [d[0] for d in RB.DENYLIST] == want
    for s, term in (("published C1 stock", "C1"), ("Policy B rows", "Policy B"), ("LCT MCS_IMPORT rows", "MCS_IMPORT"), ("DfT VEH0142 shares", "VEH01"),
                    ("split EVBT-202606-f9", "EVBT"), ("sealed candidate", "candidate"), ("an internal review build", "review build"),
                    ("Review v1.9.1", "Review v"), ("TEST BUILD — NOT LIVE", "NOT LIVE"), ("seal 740d82", "seal"), ("SHA-256 abc", "SHA-256"),
                    ("MCSC-2024-04", "MCSC-"), ("EVCC-2025-04", "EVCC-")):
        assert term in _deny(s), (s, term)
    # word boundaries: no hits inside other words or codes
    for s in ("E0C1 C10 AC1 C1D", "Policy Brief", "LAEP accuracy overview", "reviewer", "sealing", "Hounslow LAEP"):
        assert not _deny(s), (s, _deny(s))
    assert _deny("sealed") == ["seal"] and _deny("seals") == ["seal"] and _deny("C1.") == ["C1"] and _deny("(C1)") == ["C1"]


def test_viewer_wording_constants_have_no_internal_terms():
    import json as _j
    txt = RA.plain_text({"constants": {"ukpn_ev_c1_minus_dfes0": 54475.0},
                         "overview": {"ev": {"rows": [{"laep": "Essex LAEP", "c1_minus_dfes0": -1234.4, "ev_caveat": "x"}], "excluded": {"Hounslow LAEP": "y"}},
                                      "hp": {"rows": [], "excluded": {"Hounslow LAEP": "y"}}}})
    flat = _j.dumps(txt, ensure_ascii=False)
    assert not RB.deny_hits(flat) and not RB.deny_hits(RB.HP_FY_PROVISIONAL_PLAIN)
    assert txt["ev_variance_caveat"].count("(UKPN Total +54,475)") == 1 and txt["laep_ev_caveat"]["Essex LAEP"].count("(Essex LAEP −1,234)") == 1
    assert txt["excluded"]["Hounslow LAEP"] == RA.PLAIN_EXCLUDED_REASON and txt["excluded"]["Hounslow LAEP"].startswith("forecast and actual areas differ for this LAEP")
    assert txt["key"]["smmt"].startswith("Estimate – monthly estimate between quarterly DfT releases")
    assert txt["actual"]["EV Vehicles"] == ("Actual – electric vehicles registered in the area (DfT vehicle licensing statistics), excluding buses "
                                            "and lorries.")
    assert RA.PLAIN_EV_NOTE.replace("{c1_minus_dfes}", "+54,475") == (
        "The line starts at the DFES 31 March 2025 figure; the step to June 2025 includes the difference between DFES and the DfT count at "
        "that date (+54,475 here).")
    # the technical constants are unchanged (they stay in the embedded accuracy data and the analyst documents)
    assert RA.EV_NOTE.startswith("EV actuals are the published DfT/C1 stock") and "C1" in RA.KEY["actual"]


def test_header_date_latest_data_line_and_file_name():
    import datetime as _dt
    utc = _dt.timezone.utc
    assert RB.long_date(RB.uk_date(_dt.datetime(2026, 12, 14, 15, 23, tzinfo=utc))) == "14 December 2026"
    assert RB.uk_date(_dt.datetime(2026, 6, 30, 23, 30, tzinfo=utc)).isoformat() == "2026-07-01"        # BST: already 1 July in the UK
    assert RB.uk_date(_dt.datetime(2026, 12, 31, 23, 30, tzinfo=utc)).isoformat() == "2026-12-31"       # GMT
    assert RB.output_name(_dt.date(2026, 12, 14)) == "LCT_Dashboard_2026-12-14.html"
    cut = {"hp_actual": "2026-10", "solar_actual": "2026-10", "chargers_actual": "2026-11", "ev_actual": "2026-06", "ev_nowcast": "2026-08"}
    assert RB.latest_data_line(cut) == ("Heat pumps and solar PV to October 2026 · EV chargers to November 2026 · "
                                        "Electric vehicles to June 2026 (estimates to August 2026)")
    assert RB.latest_data_line(cut, nowcast_shown=False).endswith("Electric vehicles to June 2026")
    assert RB.latest_data_line(dict(cut, solar_actual="2026-09")).startswith("Heat pumps to October 2026 · Solar PV to September 2026 · ")
    assert RB.month_ranges(["2026-05", "2025-12", "2026-10", "2025-04", "2025-05", "2025-06"]) == "April–June 2025, December 2025, May 2026 and October 2026"
    assert RB.month_ranges(["2025-11", "2025-12", "2026-01"]) == "November 2025–January 2026" and RB.month_ranges([]) == ""


def test_output_html_prefers_the_manifest_then_the_new_name_then_the_legacy_name(tmp_path):
    d = tmp_path / "dm_x"
    d.mkdir()
    assert RB.output_html(str(d)).endswith("dashboard_review.html")
    (d / "LCT_Dashboard_2026-12-14.html").write_text("x")
    assert RB.output_html(str(d)).endswith("LCT_Dashboard_2026-12-14.html")
    (d / "other.html").write_text("y")
    (d / "build_manifest.json").write_text(json.dumps({"output": {"file": "other.html"}}))
    assert RB.output_html(str(d)).endswith("other.html")


@pytest.mark.skipif(not NODE, reason="node not available")
def test_estimate_tick_box_shown_for_electric_vehicles_only():
    """Approved 2026-12-14: the "Estimate" (SMMT monthly estimate) tick-box and its label are hidden on Heat Pump, Solar PV and
    EV Chargers and shown on electric vehicles; the page's technology-controls hook applies it on every technology change."""
    src = RB.REVIEW_JS
    override = src[src.index("applyTechControls = function () {"):src.index("// ---- A1: visible series key")]
    assert "reviewApplyEstimateBox();" in override
    js = "let currentTech;\nconst lab = {style: {display: ''}};\nconst document = {getElementById: id => id === 'showSmmtLabel' ? lab : null};\n" \
         + _js_function(src, "reviewApplyEstimateBox") + """
const out = {};
for (const t of ['EV Vehicles', 'Heat Pump', 'Solar PV', 'EV Chargers', 'EV Vehicles']) { currentTech = t; reviewApplyEstimateBox(); out[t] = lab.style.display; }
console.log(JSON.stringify(out));
"""
    o = json.loads(subprocess.run([NODE], input=js, capture_output=True, text=True, encoding="utf-8", check=True).stdout)
    assert o == {"EV Vehicles": "", "Heat Pump": "none", "Solar PV": "none", "EV Chargers": "none"}
    # the label keeps its id and wording in the page markup, so the tick-box itself is unchanged on electric vehicles
    assert any('<label id="showSmmtLabel"><input type="checkbox" id="showSmmt" checked> Estimate</label>' in n for _, n in RB.PAGE_REPLACEMENTS)


def test_page_static_markup_has_no_internal_wording():
    """The viewer edition's static markup (outside scripts and styles, incl. tooltips) carries no denylist / jargon term."""
    from data_manager.mcs import dashboard_patch as DP
    import html as _h
    page = DP.patched_dashboard(open(os.path.join(REPO, "dashboard.html"), encoding="utf-8", newline="").read())
    meta = {"built_at": "t", "laep_coverage": "62 local authorities (districts, unitaries and London boroughs) in 14 LAEPs.",
            "header": {"title": RB.PAGE_TITLE, "updated": "14 December 2026", "latest": "Heat pumps and solar PV to October 2026"}}
    out = RB._transform(page, "{}", "{}", meta, os.path.join(REPO, "review_build", "vendor"))
    body = re.sub(r"<script\b.*?</script>|<style\b.*?</style>|<!--.*?-->", " ", out, flags=re.S | re.I)
    static = _h.unescape(re.sub(r"<[^>]+>", " ", body)) + " ".join(_h.unescape(a) for a in re.findall(r'\btitle="([^"]*)"', body))
    assert not RB.deny_hits(static), RB.deny_hits(static)[:5]
    assert "LSOA (review)" not in static and "Review build only" not in static and "SMMT nowcast" not in static


@pytest.mark.skipif(not NODE, reason="node not available")
def test_page_denylist_scan_flags_internal_terms():
    """The in-page scan (reviewDenyScan, same patterns as RB.DENYLIST + RB.JARGON) finds planted terms and passes plain text."""
    src = RB.SELFTEST_JS.replace("__DENY__", json.dumps(RB.DENYLIST + RB.JARGON))
    js = src[src.index("const REVIEW_DENY = "):src.index("function reviewVisibleText(")] + _js_function(src, "reviewDenyScan") + """
const bad = reviewDenyScan('EV actual = published C1 stock; sealed candidate MCSC-2024-04 (SHA-256 abc); INTERNAL UKPN TEST BUILD — NOT LIVE; Review v1.9.1; VEH0142; EVBT-1');
const good = reviewDenyScan('Electric vehicles registered in the area (DfT vehicle licensing statistics), excluding buses and lorries. LAEP accuracy overview. E01000001');
console.log(JSON.stringify({bad: [...new Set(bad.map(h => h.term))], good}));
"""
    o = json.loads(subprocess.run([NODE], input=js, capture_output=True, text=True, encoding="utf-8", check=True).stdout)
    assert {"C1", "seal", "candidate", "MCSC-", "SHA-256", "NOT LIVE", "Review v", "VEH01", "EVBT"} <= set(o["bad"]) and o["good"] == []

"""ED3 submitted sensitivities (approved by user 2026-12-15; EV option (a), extended 2026-12-15; heat pump UKPN Total = LSOA sum).

  HP   sensitivity(LSOA, y, type) = HP factor(y) x DFES 2026 Holistic Transition (LSOA, y, type), type = domestic heat pump (Lct_BB005)
       and hybrid (Lct_BB006); summed over LSOAs to LA, LAEP, licence area and UKPN Total.
  EV   f_eff(y) = ED3 UKPN BEV-cars total(y) / sum of DFES HT 'BEV Cars' over UKPN LSOAs;
       BEV sensitivity = f_eff(y) x DFES BEV cars + DFES BEV vans, taxis, PHVs, motorcycles (the classes of the dashboard's DFES BEV line);
       PHEV = DFES PHEV (unchanged); EV Total = BEV + PHEV. Shown for EV Type BEV and Total, hidden for PHEV.
  Monthly values: 12 equal steps between 31 March values, 31 March 2026 .. 31 March 2051.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess

import pandas as pd
import pytest

from data_manager import review_forecasts as F

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE = shutil.which("node")

# values supplied by the user on 2026-12-15 (years 2025..2050)
HP_ED3_UKPN = [99498, 132727, 162954, 205821, 234691, 263044, 293895, 323575, 409744, 492453, 914305, 1327661, 1746597, 2158151, 2567060,
               2929275, 3284892, 3643720, 3994994, 4343682, 4688508, 5049339, 5409528, 5769016, 6131749, 6131749]
HP_FACTOR = [0.658897, 0.590291, 0.558023, 0.531453, 0.519878, 0.511319, 0.504108, 0.498609, 0.572281, 0.631712, 0.77335, 0.842167, 0.883781,
             0.911115, 0.930613, 0.94446, 0.955463, 0.964534, 0.972057, 0.978443, 0.983933, 0.988756, 0.992973, 0.996693, 1, 1]
BEV_CARS_ED3_UKPN = [507575.3, 742585.7, 1008436, 1227830, 1592756, 1995948, 2374090, 2733588, 3213816, 3702307, 4241909, 4927818, 5492584,
                     6035470, 6545433, 7025191, 7287348, 7676659, 8034692, 8359309, 8649799, 8903821, 9126663, 9318567, 9480363, 9489150]
BEV_CARS_FACTOR = [0.951275, 0.895516, 0.816917, 0.7, 0.7, 0.7, 0.7, 0.7, 0.732407, 0.762963, 0.791667, 0.818519, 0.843519, 0.866667, 0.887963,
                   0.907407, 0.925, 0.940741, 0.95463, 0.966667, 0.976852, 0.985185, 0.991667, 0.996296, 0.999074, 1]
YC = [f"y{y}" for y in F.YEARS]


class Geo:
    """Minimal stand-in for data_manager.mcs.geography.Geography (lsoa -> (licence area, LA, name); LA -> LAEP)."""
    def __init__(self):
        self.lsoa = {"L1": ("EPN", "LA1", ""), "L2": ("EPN", "LA2", ""), "L3": ("LPN", "LA3", ""), "L4": ("SPN", "LA4", ""),
                     "X9": ("WPD", "LAX", "")}
        self.ukpn_lsoas = ["L1", "L2", "L3", "L4"]
        self.lad_laep = {"LA1": "P1", "LA2": "P1", "LA3": "P2", "LA4": ""}


def _frame(rows):
    """rows: [(LSOA, key, value at every year or [27 values])]."""
    out = []
    for code, key, v in rows:
        vals = v if isinstance(v, list) else [float(v)] * len(F.YEARS)
        out.append([code, key, *vals])
    return pd.DataFrame(out, columns=["LSOA21CD", "key", *YC])


def _factors(hp_tot=None, hp_f=None, ev_tot=None, ev_f=None):
    return {"HP": {"total": hp_tot or HP_ED3_UKPN, "factor": hp_f or HP_FACTOR},
            "BEV_CARS": {"total": ev_tot or BEV_CARS_ED3_UKPN, "factor": ev_f or BEV_CARS_FACTOR}}


def _ev(rows):
    """EV LSOA frame; every LSOA named gets a PHEV_CARS row (0) unless one is given, as every DFES LSOA has one."""
    have = {(c, k) for c, k, _ in rows}
    extra = [(c, "PHEV_CARS", 0) for c in dict.fromkeys(c for c, _, _ in rows) if (c, "PHEV_CARS") not in have]
    return _frame(list(rows) + extra)


# ------------------------------------------------------------------ reference file
def test_factors_file_holds_the_supplied_values_and_provenance():
    f = F.load_ed3_factors(os.path.join(REPO, F.ED3_FACTORS_FILE))
    assert F.ED3_YEARS == list(range(2025, 2051))
    assert f["HP"]["total"] == HP_ED3_UKPN and f["HP"]["factor"] == HP_FACTOR
    assert f["BEV_CARS"]["total"] == BEV_CARS_ED3_UKPN and f["BEV_CARS"]["factor"] == BEV_CARS_FACTOR
    prov = json.load(open(os.path.join(REPO, F.ED3_PROVENANCE_FILE), encoding="utf-8"))
    assert prov["source"].startswith("supplied by user 2026-12-15; ED3 submitted sensitivities")
    assert "scaled so the UKPN total equals the supplied ED3 BEV-cars total" in prov["method"]["BEV_CARS"] and "heat pumps + hybrids" in prov["method"]["HP"]
    assert "factors may exceed 1 (2049–2050, user decision 2026-12-16)" in prov["method"]["BEV_CARS"] and "option a" not in prov["method"]["BEV_CARS"]


def test_factors_file_refuses_missing_years_or_unknown_technology(tmp_path):
    p = tmp_path / "f.csv"
    rows = ["year,technology,ukpn_ed3_total,scaling_factor"] + [f"{y},HP,1,1" for y in range(2025, 2050)] \
        + [f"{y},BEV_CARS,1,1" for y in range(2025, 2051)]                       # HP 2050 missing
    p.write_text("\n".join(rows))
    with pytest.raises(F.SensitivityError, match="HP"):
        F.load_ed3_factors(str(p))
    p.write_text("\n".join(rows + ["2050,HP,1,1", "2030,PHEV,1,1"]))
    with pytest.raises(F.SensitivityError, match="technolog"):
        F.load_ed3_factors(str(p))


# ------------------------------------------------------------------ LSOA factor application and aggregation
def test_hp_factor_applied_per_lsoa_year_and_type_then_summed_to_every_level():
    hp = _frame([("L1", "Lct_BB005", 100), ("L1", "Lct_BB006", 10), ("L2", "Lct_BB005", 200), ("L3", "Lct_BB005", 300),
                 ("L3", "Lct_BB006", 30), ("L4", "Lct_BB005", 400)])
    hp_tot = [f * 1040 for f in HP_FACTOR]                                    # the network total these LSOAs reproduce
    ev = _ev([("L1", "BEV_CARS", 1)])
    sens, qa = F.ed3_sensitivities(hp, ev, _factors(hp_tot=hp_tot, ev_tot=[f * 1 for f in BEV_CARS_FACTOR]), Geo())
    H = sens["hp"]
    for i, f in enumerate(HP_FACTOR):
        assert H["la"]["LA1"]["sens"]["Lct_BB005"][i] == pytest.approx(f * 100)
        assert H["la"]["LA1"]["sens"]["Lct_BB006"][i] == pytest.approx(f * 10)
        assert H["dno"]["EPN"]["sens"]["Lct_BB005"][i] == pytest.approx(f * 300)          # L1 + L2
        assert H["laep"]["P1"]["sens"]["Lct_BB005"][i] == pytest.approx(f * 300)
        assert H["dno"]["UKPN Total"]["sens"]["Lct_BB005"][i] == pytest.approx(f * 1000)   # UKPN Total = LSOA sum
        assert H["dno"]["UKPN Total"]["sens"]["Lct_BB006"][i] == pytest.approx(f * 40)
        assert H["dno"]["UKPN Total"]["dfes"]["Lct_BB005"][i] == pytest.approx(1000)
    assert "LA4" in H["la"] and "" not in H["laep"]                                    # an LA without a LAEP is not put in one
    assert len(H["la"]["LA1"]["sens"]["Lct_BB005"]) == 26                               # FY 2025/26 .. 2050/51
    assert qa["hp"]["max_abs_rel_diff"] < 1e-9


def test_hp_types_are_heat_pumps_and_hybrids_and_lsoa_application_differs_from_total_scaling_only_by_rounding():
    hp = _frame([("L1", "Lct_BB005", list(range(27))), ("L2", "Lct_BB006", [2 * v for v in range(27)])])
    ev = _ev([("L1", "BEV_CARS", 1)])
    tot = [f * (3 * (y - 2024)) for f, y in zip(HP_FACTOR, F.ED3_YEARS)]
    sens, _ = F.ed3_sensitivities(hp, ev, _factors(hp_tot=tot, ev_tot=list(BEV_CARS_FACTOR)), Geo())
    u = sens["hp"]["dno"]["UKPN Total"]["sens"]
    assert set(u) == {"Lct_BB005", "Lct_BB006"}
    assert [a + b for a, b in zip(u["Lct_BB005"], u["Lct_BB006"])] == pytest.approx(tot)


def test_hp_qa_blocks_the_build_when_ukpn_is_more_than_0_1pct_from_the_supplied_total():
    hp = _frame([("L1", "Lct_BB005", 1000)])
    ev = _ev([("L1", "BEV_CARS", 1)])
    ok = [f * 1000 * 1.0009 for f in HP_FACTOR]                                        # 0.09%: passes
    F.ed3_sensitivities(hp, ev, _factors(hp_tot=ok, ev_tot=list(BEV_CARS_FACTOR)), Geo())
    bad = [f * 1000 * 1.0011 for f in HP_FACTOR]                                       # 0.11%: blocks
    with pytest.raises(F.SensitivityError, match="0.1%"):
        F.ed3_sensitivities(hp, ev, _factors(hp_tot=bad, ev_tot=list(BEV_CARS_FACTOR)), Geo())


def test_ev_effective_factor_scales_the_bev_cars_distribution_to_the_exact_ed3_total():
    hp = _frame([("L1", "Lct_BB005", 1)])
    ev = _ev([("L1", "BEV_CARS", 100), ("L2", "BEV_CARS", 300), ("L3", "BEV_CARS", 600), ("L4", "BEV_CARS", 0)])
    ev_tot = [f * 1000 * 1.003 for f in BEV_CARS_FACTOR]                               # supplied totals 0.3% above DFES x factor
    sens, qa = F.ed3_sensitivities(hp, ev, _factors(hp_tot=list(HP_FACTOR), ev_tot=ev_tot), Geo())
    E = sens["ev"]
    for i, y in enumerate(F.ED3_YEARS):
        f_eff = ev_tot[i] / 1000
        assert sens["factors"]["bev_cars_eff"][i] == pytest.approx(f_eff)
        assert qa["ev"]["years"][y]["f_eff_over_factor"] == pytest.approx(1.003)
        assert E["dno"]["UKPN Total"]["sens"]["BEV_CARS"][i] == pytest.approx(ev_tot[i], rel=1e-12)  # UKPN = ED3 total exactly
        assert E["la"]["LA3"]["sens"]["BEV"][i] == pytest.approx(600 * f_eff)                  # distribution = DFES BEV cars
        assert E["dno"]["EPN"]["sens"]["BEV"][i] == pytest.approx(400 * f_eff)
        assert E["la"]["LA4"]["sens"]["BEV"][i] == 0
        assert E["dno"]["UKPN Total"]["dfes"]["BEV"][i] == 1000
    assert sens["factors"]["bev_cars"] == BEV_CARS_FACTOR


def test_ev_guard_blocks_the_build_when_the_effective_factor_is_more_than_1pct_from_the_supplied_factor():
    hp = _frame([("L1", "Lct_BB005", 1)])
    ev = _ev([("L1", "BEV_CARS", 1000)])
    F.ed3_sensitivities(hp, ev, _factors(hp_tot=list(HP_FACTOR), ev_tot=[f * 1000 * 0.991 for f in BEV_CARS_FACTOR]), Geo())
    with pytest.raises(F.SensitivityError, match="wrong source"):
        F.ed3_sensitivities(hp, ev, _factors(hp_tot=list(HP_FACTOR), ev_tot=[f * 1000 * 1.0101 for f in BEV_CARS_FACTOR]), Geo())


def test_lsoas_outside_ukpn_and_heat_pump_areas_without_a_series_are_left_out():
    hp = _frame([("L1", "Lct_BB005", 10), ("X9", "Lct_BB005", 999), ("L3", "Lct_BB005", 5)])
    ev = _ev([("L1", "BEV_CARS", 10), ("X9", "BEV_CARS", 999)])
    sens, qa = F.ed3_sensitivities(hp, ev, _factors(hp_tot=[f * 15 for f in HP_FACTOR], ev_tot=[f * 10 for f in BEV_CARS_FACTOR]), Geo(),
                                   hp_no_series_la=["LA3"])
    assert "LA3" not in sens["hp"]["la"] and "LA1" in sens["hp"]["la"]                 # never shown as an LA line (not zero-filled)
    assert sens["hp"]["dno"]["UKPN Total"]["dfes"]["Lct_BB005"][0] == 15                # X9 (not UKPN) excluded; LA3's LSOA stays in its DNO
    assert qa["scope"]["hp"]["excluded_non_ukpn_lsoas"] == 1 and qa["scope"]["ev"]["excluded_non_ukpn_lsoas"] == 1


# ------------------------------------------------------------------ EV: every BEV class, only the cars scaled (user 2026-12-15)
OTHER = {"BEV_VANS": 10, "BEV_TAXIS": 1, "BEV_PHVS": 2, "BEV_MOTORCYCLES": 3}


def _ev_full():
    rows = []
    for code, cars, scale in (("L1", 100, 1), ("L2", 300, 2), ("L3", 600, 3), ("L4", 0, 4)):
        rows.append((code, "BEV_CARS", cars))
        rows += [(code, k, v * scale) for k, v in OTHER.items()]
        rows += [(code, "PHEV_CARS", 20 * scale), (code, "PHEV_VANS", 5 * scale)]
    return _frame(rows)


def test_ev_bev_sensitivity_is_scaled_cars_plus_the_other_bev_classes_and_phev_is_unchanged():
    hp = _frame([("L1", "Lct_BB005", 1)])
    ev_tot = [f * 1000 * 1.003 for f in BEV_CARS_FACTOR]
    sens, qa = F.ed3_sensitivities(hp, _ev_full(), _factors(hp_tot=list(HP_FACTOR), ev_tot=ev_tot), Geo())
    E, oth = sens["ev"], sum(OTHER.values())                                            # 16 other BEV per scale unit
    for i, y in enumerate(F.ED3_YEARS):
        f = ev_tot[i] / 1000
        la3 = E["la"]["LA3"]
        assert la3["sens"]["BEV"][i] == pytest.approx(600 * f + 3 * oth)                # f_eff x cars + vans, taxis, PHVs, motorcycles
        assert la3["dfes"]["BEV"][i] == pytest.approx(600 + 3 * oth)                     # = the dashboard's DFES BEV composition
        assert la3["dfes"]["BEV"][i] - la3["sens"]["BEV"][i] == pytest.approx((1 - f) * 600)
        assert la3["sens"]["PHEV"][i] == la3["dfes"]["PHEV"][i] == 3 * 25                # plug-in hybrids as DFES
        assert la3["sens"]["BEV_CARS"][i] == pytest.approx(600 * f) and la3["dfes"]["BEV_CARS"][i] == 600
        assert E["la"]["LA4"]["sens"]["BEV"][i] == 4 * oth                              # no cars: nothing scaled
        assert E["dno"]["EPN"]["sens"]["BEV"][i] == pytest.approx(400 * f + 3 * oth)      # L1 + L2
        assert E["laep"]["P1"]["sens"]["BEV"][i] == pytest.approx(400 * f + 3 * oth)
        u = E["dno"]["UKPN Total"]
        assert u["sens"]["BEV_CARS"][i] == pytest.approx(ev_tot[i], rel=1e-12)          # the cars component = the ED3 BEV-cars total
        assert u["sens"]["BEV"][i] == pytest.approx(ev_tot[i] + 10 * oth)
        assert u["sens"]["BEV"][i] <= u["dfes"]["BEV"][i] or f > 1                      # (this test's f_eff exceeds 1 in the last years)
        assert (u["sens"]["BEV"][i] + u["sens"]["PHEV"][i]) - u["sens"]["BEV"][i] == pytest.approx(u["dfes"]["PHEV"][i]) and u["dfes"]["PHEV"][i] == 10 * 25   # Total - BEV = DFES PHEV
        q = qa["ev"]["years"][y]
        assert q["reduction_bev"] == pytest.approx((1 - f) * 1000) and q["sens_total"] == pytest.approx(q["sens_bev"] + 250)
    assert qa["ev"]["max_abs_composition_diff"] < 1e-9
    assert qa["ev"]["classes"] == sorted(["BEV_CARS", *OTHER, "PHEV_CARS", "PHEV_VANS"])
    assert set(E) == {"dno", "la", "laep"} and "" not in E["laep"] and "LA4" in E["la"]


def test_ev_needs_bev_cars_and_phev_rows_and_known_classes():
    hp = _frame([("L1", "Lct_BB005", 1)])
    fac = _factors(hp_tot=list(HP_FACTOR), ev_tot=list(BEV_CARS_FACTOR))
    with pytest.raises(F.SensitivityError, match="PHEV"):
        F.ed3_sensitivities(hp, _frame([("L1", "BEV_CARS", 1)]), fac, Geo())             # no plug-in hybrid rows: never zero-filled
    with pytest.raises(F.SensitivityError, match="BEV cars"):
        F.ed3_sensitivities(hp, _frame([("L1", "BEV_VANS", 1), ("L1", "PHEV_CARS", 1)]), fac, Geo())
    with pytest.raises(F.SensitivityError, match="unknown EV class"):
        F.ed3_sensitivities(hp, _frame([("L1", "BEV_CARS", 1), ("L1", "PHEV_CARS", 1), ("L1", "HGV_X", 1)]), fac, Geo())
    with pytest.raises(F.SensitivityError, match="lacks"):                               # an LSOA (L2) with other BEV but no cars row
        F.ed3_sensitivities(hp, _frame([("L1", "BEV_CARS", 1), ("L1", "PHEV_CARS", 1), ("L2", "BEV_VANS", 1), ("L2", "PHEV_CARS", 1)]), fac, Geo())


def _load_integration_config():
    path = os.path.join(REPO, "integration_runner", "dashboard_integration", "config.py")
    spec = importlib.util.spec_from_file_location("_di_config_for_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_ev_classes_are_exactly_those_of_the_dashboards_dfes_bev_and_phev_lines():
    cfg = _load_integration_config()
    params = {p: k for _, _, prm in F.EV_ED3_SOURCES for p, k in prm.items()}
    assert set(params) == set(cfg.DFES_BEV_PARAMS) | set(cfg.DFES_PHEV_PARAMS)
    assert {p for p, k in params.items() if F.ev_type_of(k) == "BEV"} == set(cfg.DFES_BEV_PARAMS)
    assert {p for p, k in params.items() if F.ev_type_of(k) == "PHEV"} == set(cfg.DFES_PHEV_PARAMS)
    assert [p for p, k in params.items() if k == F.EV_SCALED_KEY] == ["BEV Cars"]
    files = {os.path.basename(w) for w, _, _ in F.EV_ED3_SOURCES}
    assert files == {cfg.DFES_CARS_VANS.name, cfg.DFES_TAXI_PHV.name, cfg.DFES_MOTO.name}
    src = open(os.path.join(REPO, "integration_runner", "dashboard_integration", "anchors.py"), encoding="utf-8").read()
    body = src[src.index("def load_dfes_anchors"):src.index("def build_annual_anchors")]
    sheets = re.findall(r'_read_dfes_sheet\((DFES_\w+), "(\w+)"', body)
    name = {"DFES_CARS_VANS": cfg.DFES_CARS_VANS.name, "DFES_TAXI_PHV": cfg.DFES_TAXI_PHV.name, "DFES_MOTO": cfg.DFES_MOTO.name}
    assert [(name[w], s) for w, s in sheets] == [(os.path.basename(w), s) for w, s, _ in F.EV_ED3_SOURCES]


def test_ev_dfes_lsoa_reads_every_class_from_the_three_workbooks(tmp_path):
    hdr = ["LSOA21CD", "Scenario World", "Parameter", "Unit", *F.YEARS]
    os.makedirs(tmp_path / "dfes" / "DFES 2026")
    by_wb = {}
    for wb, sheet, prm in F.EV_ED3_SOURCES:
        rows = [["L1", "Holistic Transition", p, "Number", *([i + 1] * 27)] for i, p in enumerate(prm)]
        rows += [["L1", "ElectricEngagement", p, "Number", *([99] * 27)] for p in prm]
        by_wb.setdefault(wb, []).append((sheet, rows))
    import openpyxl
    for wb, sheets in by_wb.items():
        book = openpyxl.Workbook()
        book.remove(book.active)
        for sheet, rows in sheets:
            ws = book.create_sheet(sheet)
            ws.append(hdr)
            for r in rows:
                ws.append(r)
        book.save(str(tmp_path / wb))
    df, info = F.ev_dfes_lsoa(str(tmp_path), sha_of=lambda p: "s" * 16)
    assert sorted(df.key) == sorted(["BEV_CARS", "PHEV_CARS", "BEV_VANS", "PHEV_VANS", "BEV_TAXIS", "BEV_PHVS", "BEV_MOTORCYCLES"])
    assert [i["sheet"] for i in info] == ["cars", "vans", "Taxi", "PHV", "motorcycles"] and all(i["rows_selected"] >= 1 for i in info)
    assert df.set_index("key").loc["PHEV_CARS", "y2030"] == 2                              # 'Holistic Transition' (space) selected, other scenario not
    with pytest.raises(F.SensitivityError, match="missing"):
        F.ev_dfes_lsoa(str(tmp_path / "nowhere"))


def test_ev_dfes_must_equal_the_dashboards_dfes_lines():
    hp = _frame([("L1", "Lct_BB005", 1)])
    sens, _ = F.ed3_sensitivities(hp, _ev_full(), _factors(hp_tot=list(HP_FACTOR), ev_tot=[f * 1000 for f in BEV_CARS_FACTOR]), Geo())
    full = lambda v26: [0.0] + list(v26)                                                  # YEARS starts at 2024, ED3 at 2025
    lt = {lvl: {g: {"dfes": {t: full(e["dfes"][t]) for t in ("BEV", "PHEV")}} for g, e in geos.items()} for lvl, geos in sens["ev"].items()}
    assert F.check_ev_dfes_line(sens["ev"], lt)["max_abs_diff"] == 0
    lt["la"]["LA3"]["dfes"]["BEV"][10] += 0.02                                           # e.g. a missing class: blocks the build
    with pytest.raises(F.SensitivityError, match="dashboard's DFES lines"):
        F.check_ev_dfes_line(sens["ev"], lt)
    del lt["la"]["LA3"]
    with pytest.raises(F.SensitivityError, match="no dashboard DFES line"):
        F.check_ev_dfes_line(sens["ev"], lt)


# ------------------------------------------------------------------ source rows (BEV cars only; heat pumps + hybrids)
def _workbook(path, sheet, header, rows):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(header)
    for r in rows:
        ws.append(r)
    wb.save(path)


def test_ev_source_is_holistic_transition_bev_cars_only(tmp_path):
    hdr = ["LSOA21CD", "Scenario World", "Scenario", "Parameter", "Unit", *F.YEARS]
    rows = [["L1", "HolisticTransition", "x", "BEV Cars", "Number", *([5] * 27)],
            ["L1", "HolisticTransition", "x", "PHEV Cars", "Number", *([7] * 27)],
            ["L1", "ElectricEngagement", "x", "BEV Cars", "Number", *([9] * 27)],
            ["L2", "HolisticTransition", "x", "BEV Cars", "Number", *([1] * 27)]]
    p = str(tmp_path / "cars.xlsx")
    _workbook(p, "cars", hdr, rows)
    df, scope = F.dfes_lsoa_annual(p, "cars", {"BEV Cars": "BEV_CARS"})
    assert sorted(df.LSOA21CD) == ["L1", "L2"] and set(df.key) == {"BEV_CARS"}
    assert df.set_index("LSOA21CD").loc["L1", "y2030"] == 5
    assert scope["rows_selected"] == 2 and scope["workbook_rows"] == 4


def test_hp_source_is_holistic_transition_heat_pumps_and_hybrids(tmp_path):
    hdr = ["LSOA21CD", "Scenario World", "Parameter", "Unit", *F.YEARS]
    rows = [["L1", "HolisticTransition", "Domestic heat pump", "Number", *([5] * 27)],
            ["L1", "HolisticTransition", "Domestic hybrid heat pump", "Number", *([2] * 27)],
            ["L1", "HolisticTransition", "Domestic electric resistive heating", "Number", *([50] * 27)],
            ["L1", "FallingBehind", "Domestic heat pump", "Number", *([9] * 27)],
            ["L2", "HolisticTransition", None, "Number", *([None] * 27)]]
    p = str(tmp_path / "heat.xlsx")
    _workbook(p, "Domestic Heating", hdr, rows)
    df, scope = F.dfes_lsoa_annual(p, "Domestic Heating", F.HP_ED3_PARAMS)
    assert sorted(df.key) == ["Lct_BB005", "Lct_BB006"] and list(df.LSOA21CD.unique()) == ["L1"]
    assert scope["rows_selected"] == 2


# ------------------------------------------------------------------ monthly values
def test_monthly_values_are_12_equal_steps_between_march_anchors_from_31_march_2026_to_2051():
    annual = [float((i + 1) ** 2) for i in range(26)]
    months = F.month_periods(*F.ED3_MONTHS)
    m = F.ed3_monthly(annual)
    assert months[0] == "2026-03" and months[-1] == "2051-03" and len(m) == len(months) == 301
    for i, y in enumerate(F.ED3_YEARS):
        assert m[months.index(f"{y + 1}-03")] == annual[i]                           # exact at every 31 March
    for i in range(25):
        a, b = months.index(f"{2026 + i}-03"), months.index(f"{2027 + i}-03")
        steps = [m[k] - m[k - 1] for k in range(a + 1, b + 1)]
        assert len(steps) == 12 and max(steps) - min(steps) < 1e-9 and sum(steps) == pytest.approx(annual[i + 1] - annual[i])


# ------------------------------------------------------------------ page rules (node)
def _js_function(src, name):
    i = src.index(f"function {name}(")
    j = src.index("{", i)
    depth = 0
    for k in range(j, len(src)):
        depth += {"{": 1, "}": -1}.get(src[k], 0)
        if depth == 0:
            return src[i:k + 1]
    raise AssertionError(name)


@pytest.mark.skipif(not NODE, reason="node not available")
def test_page_visibility_rules_heat_pumps_always_ev_bev_and_total_not_phev():
    from data_manager import review_build as RB
    src = RB.REVIEW_JS
    js = "let currentTech, currentEvSubtype, currentHpSubtype;\n" + "\n".join(_js_function(src, n) for n in ("reviewSensShown", "reviewSensLabel")) + """
const out = [];
for (const [t, e, h] of [['Heat Pump', 'Total', 'Total'], ['Heat Pump', 'Total', 'Domestic'], ['Heat Pump', 'Total', 'Hybrid'],
                         ['EV Vehicles', 'BEV', 'Total'], ['EV Vehicles', 'Total', 'Total'], ['EV Vehicles', 'PHEV', 'Total'],
                         ['Solar PV', 'BEV', 'Total'], ['EV Chargers', 'BEV', 'Total']]) {
    currentTech = t; currentEvSubtype = e; currentHpSubtype = h; out.push([reviewSensShown(), reviewSensLabel()]); }
console.log(JSON.stringify(out));
"""
    out = json.loads(subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", check=True).stdout)
    assert out == [[True, "ED3 sensitivity"]] * 5 + [[False, "ED3 sensitivity"]] * 3
    assert "BEV cars only" not in src and "covers cars only" not in src                      # the "(BEV cars only)" labels / notes are gone
    assert "const REVIEW_SENS_PHEV_NOTE = 'ED3 sensitivity is not shown for plug-in hybrids" in src


@pytest.mark.skipif(not NODE, reason="node not available")
def test_page_ev_sensitivity_entry_sums_bev_and_phev_for_total_and_is_null_for_phev():
    from data_manager import review_build as RB
    src = RB.REVIEW_JS
    n = 26
    e = {"dfes": {"BEV": [100.0 + i for i in range(n)], "PHEV": [10.0] * n, "BEV_CARS": [80.0] * n},
         "sens": {"BEV": [90.0 + i for i in range(n)], "PHEV": [10.0] * n, "BEV_CARS": [70.0] * n}}
    S = {"months": F.month_periods(*F.ED3_MONTHS), "ev": {"dno": {"EPN": e}}, "hp": {}}
    js = ("let currentTech = 'EV Vehicles', currentEvSubtype, currentHpSubtype = 'Total';\n"
          f"const __REVIEW_X = {{ sens: {json.dumps(S)} }};\nfunction reviewGeoKey() {{ return ['dno', 'EPN']; }}\n"
          + "\n".join(_js_function(src, f) for f in ("reviewSensShown", "reviewSensMonthly", "reviewIndex", "reviewSum", "reviewTypes", "reviewSensEntry"))
          + "\nconst out = {}; for (const s of ['BEV', 'Total', 'PHEV']) { currentEvSubtype = s; const h = reviewSensEntry();"
            " out[s] = h ? { annual: h.annual, dfes: h.dfes, cars: h.cars, n: h.monthly.length } : null; }\nconsole.log(JSON.stringify(out));")
    out = json.loads(subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", check=True).stdout)
    assert out["PHEV"] is None
    assert out["BEV"]["annual"] == e["sens"]["BEV"] and out["BEV"]["dfes"] == e["dfes"]["BEV"] and out["BEV"]["n"] == 301
    assert out["Total"]["annual"] == [b + p for b, p in zip(e["sens"]["BEV"], e["sens"]["PHEV"])]
    assert out["Total"]["dfes"] == [b + p for b, p in zip(e["dfes"]["BEV"], e["dfes"]["PHEV"])]
    assert out["Total"]["cars"] == {"dfes": e["dfes"]["BEV_CARS"], "sens": e["sens"]["BEV_CARS"]}


@pytest.mark.skipif(not NODE, reason="node not available")
def test_page_monthly_interpolation_matches_python():
    from data_manager import review_build as RB
    annual = [1000.0 * (i + 1) + (i % 3) * 7.5 for i in range(26)]
    js = _js_function(RB.REVIEW_JS, "reviewSensMonthly") + f"\nconsole.log(JSON.stringify(reviewSensMonthly({json.dumps(annual)})));"
    got = json.loads(subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", check=True).stdout)
    assert got == pytest.approx(F.ed3_monthly(annual), rel=1e-12)


def test_plain_english_key_and_no_internal_terms():
    from data_manager import review_accuracy as RA
    from data_manager import review_build as RB
    assert RA.PLAIN_KEY["sens"] == ("ED3 sensitivity – the sensitivity submitted in UK Power Networks' ED3 business plan: DFES 2026 Holistic "
                                    "Transition scaled by a yearly factor (heat pumps and hybrids).")
    # electric vehicles: plain wording (Sentinel F2-F4, user 2026-12-16): factors may exceed 1 in 2049-2050, so not "scaled down"
    assert RA.PLAIN_KEY["sens_ev"] == ("ED3 sensitivity – the sensitivity submitted in UK Power Networks' ED3 business plan: DFES 2026 Holistic "
                                       "Transition with battery-electric cars scaled each year to the ED3 submitted totals (mostly below DFES; "
                                       "slightly above in 2049–2050); other battery-electric vehicles "
                                       "(vans, taxis, private hire, motorcycles) and plug-in hybrids as in DFES.")
    assert RA.plain_text({})["key"]["sens_ev"] == RA.PLAIN_KEY["sens_ev"]
    assert "REVIEW_TXT.key.sens_ev" in RB.REVIEW_JS                                         # the EV key / tooltip use the EV wording
    phev_note = re.search(r"const REVIEW_SENS_PHEV_NOTE = '([^']+)'", RB.REVIEW_JS).group(1)
    fac_note = re.search(r"const REVIEW_SENS_EV_FACTOR_NOTE = '([^']+)'", RB.REVIEW_JS).group(1)
    assert fac_note == "* Factor applied so the UKPN total equals the ED3 submitted total; differs from the supplied factor by up to 0.4%."
    assert "'Yearly factor applied (battery-electric cars)<sup>*</sup>'" in RB.REVIEW_JS and "REVIEW_SENS_EV_FACTOR_NOTE}" in RB.REVIEW_JS
    assert "scaled down" not in RB.REVIEW_JS + RA.PLAIN_KEY["sens_ev"] and "ED3 yearly factor" not in RB.REVIEW_JS + RA.PLAIN_KEY["sens_ev"]
    assert RB.REVIEW_JS.count("scaled each year to the ED3 submitted totals (mostly below DFES; slightly above in 2049–2050)") == 3   # tooltip, caveat, chart description
    for t in ("approved 2026-12-15", "option a", "extended 2026-12-15"):                     # embedded key (accuracy constants): neutral method wording
        assert t not in RA.KEY["sens"]
    for t in (RA.PLAIN_KEY["sens"], RA.PLAIN_KEY["sens_ev"], phev_note, fac_note):
        assert not RB.deny_hits(t)
    assert "45%" not in RB.REVIEW_JS and "two-year" not in RB.REVIEW_JS.lower()

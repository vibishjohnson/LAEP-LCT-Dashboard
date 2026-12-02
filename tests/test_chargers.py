"""Phase 21: EV charger review candidate and its Data Manager registration (fixture data only)."""
import io
import json
import os
import sys

import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from data_manager import chargers as CH  # noqa: E402
from data_manager.mcs.geography import Geography  # noqa: E402


@pytest.fixture
def geo(tmp_path):
    d = tmp_path / "lookups"
    d.mkdir()
    (d / "pc.csv").write_text("postcode,LSOA21CD\nAB1 1AA,L1\nAB1 1AB,L2\nZZ1 1ZZ,L9\n", encoding="utf-8")
    (d / "dno.csv").write_text("LSOA21CD,LAD22CD,LAD22NM,Majority Licence area\nL1,E1,Alpha,EPN\nL2,E2,Beta,SPN\nL9,N1,North,NPG\n", encoding="utf-8")
    (d / "laep.csv").write_text("ID_CODE,NAME,LAEP\nE1,Alpha,LAEP-X\nE2,Beta,\n", encoding="utf-8")
    return Geography({"postcode_lsoa": str(d / "pc.csv"), "lsoa_dno": str(d / "dno.csv"), "la_laep": str(d / "laep.csv")})


def lct(path, rows):
    cols = ["Key", "MPAN", "MPAN_Postcode", "Type", "Category", "Import_Rating", "Unit", "Installation_Date", "DNO", "No_Phases", "Status",
            "Property_Type", "DW_ModifiedDate"]
    pd.DataFrame([dict(zip(cols, r)) for r in rows]).to_csv(path, index=False)
    return str(path)


def zap(path, rows):
    cols = ["date_start_period", "zapmap_connector_uid", "zapmap_evse_uid", "zapmap_device_uid", "zapmap_location_uid", "connector_power_kw",
            "power_band_name", "postal_code", "zapmap_connector_added_date", "zapmap_location_type"]
    pd.DataFrame([dict(zip(cols, r)) for r in rows]).to_csv(path, index=False)
    return str(path)


EV = "EV Charging Point"
LCT_ROWS = [
    ("K1", "1000000000001", "AB1 1AA", EV, "Demand", "7", "KW", "2025-04-10", "EPN", "1", "Connected", "Domestic", "2025-06-30"),
    ("K2", "1000000000001", "AB1 1AA", EV, "Demand", "7", "KW", "2025-04-10", "EPN", "1", "Connected", "Domestic", "2025-06-30"),   # repeat notification
    ("K3", "1000000000001", "AB1 1AA", EV, "Demand", "7", "KW", "2025-05-02", "EPN", "1", "Connected", "Domestic", "2025-06-30"),   # later: another charger
    ("K4", "1000000000004", "AB1 1AB", EV, "Demand", "22", "KW", "2025-04-12", "SPN", "3", "Connected", "Domestic", "2025-06-30"),  # 22 kW home: kept
    ("K5", "1000000000005", "AB1 1AB", EV, "Demand", "7", "KW", "2025-04-12", "SPN", "1", "Offered", "Domestic", "2025-06-30"),     # not counted
    ("K6", "1000000000006", "AB1 1AA", EV, "Demand", "22", "KW", "2025-04-20", "EPN", "3", "Connected", "Non Domestic", "2025-06-30"),
    ("K7", "1000000000007", "AB1 1AA", "V2G - EV Charging Point", "Generation + Demand", "7", "KW", "2025-04-21", "EPN", "1", "Connected", "Domestic", "2025-06-30"),
    ("K8", "1000000000008", "ZZ1 1ZZ", EV, "Demand", "7", "KW", "2025-04-22", "NPG", "1", "Connected", "Domestic", "2025-06-30"),   # outside UKPN
    ("K9", "1000000000009", "AB1 1AA", EV, "Demand", "0", "KW", "2025-05-03", "EPN", "1", "Connected", "Domestic", "2025-06-30"),   # rating unknown
]
ZAP_ROWS = [
    ("2025-06-01", "c1", "e1", "d1", "l1", "7", "1. Slow", "AB1 1AA", "2025-04-05 10:00:00", "On-street"),
    ("2025-06-01", "c2", "e2", "d2", "l1", "7", "1. Slow", "AB1 1AA", "2025-04-05 10:00:00", "On-street"),
    ("2025-06-01", "c3", "e3", "d3", "l2", "150", "4. Ultra-rapid", "AB1 1AB", "2025-05-05 10:00:00", "En-route"),
    ("2025-06-01", "c4", "e3", "d3", "l2", "150", "4. Ultra-rapid", "AB1 1AB", "2025-05-06 10:00:00", "En-route"),   # second connector on one EVSE
    ("2025-06-01", "c5", "e5", "d5", "l5", "50", "3. Rapid", "ZZ1 1ZZ", "2025-04-05 10:00:00", "En-route"),         # outside UKPN
]


def test_charger_series_units_dedup_and_reconciliation(tmp_path, geo):
    m = CH.build(lct(tmp_path / "lct.csv", LCT_ROWS), zap(tmp_path / "zap.csv", ZAP_ROWS), geo, str(tmp_path / "ws"))
    d = tmp_path / "ws" / "chargers" / "candidates" / m["candidate_id"]
    assert m["qa"]["passed"] == m["qa"]["total"] and m["months"] == ["2025-04", "2025-05"]        # June is the register's vintage month
    p = pd.read_csv(d / "private_dno_monthly.csv")
    s = p.groupby("series").chargers.sum().to_dict()
    assert s == {"PRIVATE_DOMESTIC": 4, "PRIVATE_NONDOMESTIC_OR_UNKNOWN": 1, "V2G": 1}         # K1, K3, K4, K9; K2 repeat; K5 offered; K8 outside
    dom = p[p.series == "PRIVATE_DOMESTIC"]
    assert dom.above_7_6kw.sum() == 1 and dom.rating_unknown.sum() == 1 and dom.repeat_premises.sum() == 1
    assert dom.kw_rating_sum.sum() == 7 + 7 + 22                                              # ratings, not premises capacity; 0 kW is unknown
    sn = pd.read_csv(d / "public_dno_snapshot.csv")
    assert (sn.locations.sum(), sn.devices.sum(), sn.evses.sum(), sn.connectors.sum()) == (2, 3, 3, 4)   # units never conflated
    fl = pd.read_csv(d / "public_dno_first_listed_monthly.csv").groupby("period")[["devices_first_listed", "connectors_first_listed"]].sum()
    assert fl.loc["2025-04"].tolist() == [2, 2] and fl.loc["2025-05"].tolist() == [1, 2]     # a device counts in its first-listed month
    scope = pd.read_csv(d / "ukpn_scope.csv")
    assert set(scope.source) == {"LCT Register (EV chargers)", "ZapMap (connectors)"} and "field" in scope
    assert CH.build(str(tmp_path / "lct.csv"), str(tmp_path / "zap.csv"), geo, str(tmp_path / "ws"))["seal_sha256"] == m["seal_sha256"]   # deterministic


def test_bad_inputs_are_refused(tmp_path, geo):
    with pytest.raises(CH.ChargerError, match="missing"):
        CH.lct_chargers(_missing(tmp_path), geo)
    dup = ZAP_ROWS + [ZAP_ROWS[0]]
    with pytest.raises(CH.ChargerError, match="not unique"):
        CH.zapmap(zap(tmp_path / "z.csv", dup), geo)


def _missing(tmp_path):
    pd.DataFrame([{"Key": "a", "Type": EV}]).to_csv(tmp_path / "m.csv", index=False)
    return str(tmp_path / "m.csv")


def test_source_registration_is_immutable_and_replacements_need_a_reason(tmp_path, geo, monkeypatch):
    from data_manager.mcs import geography
    monkeypatch.setattr(geography, "load", lambda *a, **k: geo)
    ws = str(tmp_path / "ws")
    p1 = lct(tmp_path / "lct1.csv", LCT_ROWS)
    reg = CH.register_source(ws, p1, "lct_register", "LCT Register.csv", "reviewer")
    first = reg["current"]["lct_register"]
    assert os.path.exists(first["path"]) and first["summary"]["vintage"] == "2025-06-30"
    p2 = lct(tmp_path / "lct2.csv", LCT_ROWS[:-1])
    with pytest.raises(CH.ChargerError, match="needs a reason"):
        CH.register_source(ws, p2, "lct_register", "LCT Register v2.csv", "reviewer")
    reg = CH.register_source(ws, p2, "lct_register", "LCT Register v2.csv", "reviewer", "refreshed export")
    assert reg["current"]["lct_register"]["replaces"] == first["sha256"] and len(reg["history"]) == 2
    assert os.path.exists(first["path"])                                                       # the previous original is kept
    with pytest.raises(CH.ChargerError):
        CH.register_source(ws, p2, "something", "x.csv", "reviewer")


def test_data_manager_upload_and_build(tmp_path, geo, monkeypatch):
    from flask import Flask
    from data_manager import chargers_web
    from data_manager.mcs import geography
    monkeypatch.setattr(geography, "load", lambda *a, **k: geo)
    app = Flask(__name__, template_folder=os.path.join(ROOT, "templates"))
    chargers_web.init_app(app, str(tmp_path / "ws"))
    c = app.test_client()
    assert c.post("/api/ev-chargers/build").status_code == 409                               # sources first
    for kind, path, name in (("lct_register", lct(tmp_path / "l.csv", LCT_ROWS), "LCT Register.csv"), ("zapmap", zap(tmp_path / "z.csv", ZAP_ROWS), "zapmap.csv")):
        r = c.post("/api/ev-chargers/upload", data={"file": (open(path, "rb"), name), "kind": kind, "by": "reviewer"}, content_type="multipart/form-data")
        assert r.get_json()["ok"], r.get_json()
    r = c.post("/api/ev-chargers/build?wait=1")
    assert r.status_code == 202 and r.get_json()["job"]["state"] == "COMPLETE", r.get_json()
    page = c.get("/ev-chargers").data
    assert b"EVCC-" in page and b"never published" in page
    assert c.post("/api/ev-chargers/publish").status_code in (404, 405)

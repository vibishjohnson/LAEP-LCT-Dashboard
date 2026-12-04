"""Phase 21: EV charger review candidate and its Data Manager registration (fixture data only)."""
import io
import json
import os
import sys

import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from data_manager import chargers as CH  # noqa: E402
from data_manager import fsutil as FS  # noqa: E402
from data_manager import lct_register as LR  # noqa: E402
from data_manager.mcs.geography import Geography  # noqa: E402
import mcs_fixtures as MF  # noqa: E402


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
    pd.DataFrame([dict(zip(cols, r)) for r in rows]).assign(Generation_Rating="0").to_csv(path, index=False)   # MCS column: one registration feeds both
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
    # deterministic: an independent build into a second, empty workspace (not the cached manifest) gives identical outputs
    m2 = CH.build(str(tmp_path / "lct.csv"), str(tmp_path / "zap.csv"), geo, str(tmp_path / "ws2"))
    d2 = tmp_path / "ws2" / "chargers" / "candidates" / m2["candidate_id"]
    assert d2 != d and (d2 / "manifest.json").exists()
    for k in ("candidate_id", "files_sha256", "data_sha256", "seal_sha256", "input_fingerprint", "qa"):
        assert m2[k] == m[k], k
    assert sorted(os.listdir(d2)) == sorted(os.listdir(d))
    for n in m["files_sha256"]:
        assert (d2 / n).read_bytes() == (d / n).read_bytes(), n
    assert CH.build(str(tmp_path / "lct.csv"), str(tmp_path / "zap.csv"), geo, str(tmp_path / "ws"))["seal_sha256"] == m["seal_sha256"]   # cached


def test_candidate_directory_rename_retries_a_transient_windows_lock(tmp_path, geo, monkeypatch):
    """A scanner/indexer briefly holding a just-written file makes the .partial -> final rename fail with PermissionError
    on Windows; the build retries (as promotion._os_replace does) instead of failing."""
    real, calls = os.replace, []

    def flaky(src, dst):
        if str(src).endswith(".partial"):
            calls.append(src)
            if len(calls) <= 2:
                raise PermissionError(13, "Access is denied", str(src))
        return real(src, dst)

    monkeypatch.setattr(CH.os, "replace", flaky)
    m = CH.build(lct(tmp_path / "lct.csv", LCT_ROWS), zap(tmp_path / "zap.csv", ZAP_ROWS), geo, str(tmp_path / "ws"))
    d = tmp_path / "ws" / "chargers" / "candidates" / m["candidate_id"]
    assert len(calls) == 3 and (d / "manifest.json").exists() and not os.path.exists(str(d) + ".partial")


def test_candidate_directory_rename_reraises_a_persistent_lock(tmp_path, geo, monkeypatch):
    real = os.replace

    def locked(src, dst):
        if str(src).endswith(".partial"):
            raise PermissionError(13, "Access is denied", str(src))
        return real(src, dst)

    monkeypatch.setattr(CH.os, "replace", locked)
    monkeypatch.setattr(FS.time, "sleep", lambda s: None)
    with pytest.raises(PermissionError):
        CH.build(lct(tmp_path / "lct.csv", LCT_ROWS), zap(tmp_path / "zap.csv", ZAP_ROWS), geo, str(tmp_path / "ws"))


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


# ---------------------------------------------------------------- single LCT Register registration + column adapter
LCT_COLS = ["Key", "MPAN", "MPAN_Postcode", "Type", "Category", "Import_Rating", "Unit", "Installation_Date", "DNO", "No_Phases", "Status",
            "Property_Type", "DW_ModifiedDate"]


def _dicts(rows, **extra):
    return [{**dict(zip(LCT_COLS, r)), "Generation_Rating": "0", **extra} for r in rows]


def test_adapter_detects_both_real_header_formats(tmp_path):
    p = MF.lct_file_full(tmp_path / "p.csv", _dicts(LCT_ROWS), "PASCAL")
    d = MF.lct_file_full(tmp_path / "d.csv", _dicts(LCT_ROWS), "DATABRICKS")
    assert LR.columns(p) == ("PASCAL", MF.PASCAL_HEADER)
    fmt, hdr = LR.columns(d)
    assert fmt == "DATABRICKS" and set(MF.PASCAL_HEADER) <= set(hdr) and set(LR.DATABRICKS_ONLY) <= set(hdr)
    a = pd.concat(LR.read(p, LCT_COLS))
    b = pd.concat(LR.read(d, LCT_COLS))
    assert set(a.columns) == set(b.columns) == set(LCT_COLS) and a[LCT_COLS].equals(b[LCT_COLS])   # same canonical values from either format


def test_adapter_legacy_dates_mcs_import_and_vintage_field(tmp_path, geo):
    rows = [{**MF.lct_row("A1", "Solar PV", "", "4", "kW", "1000000000001", "AB1 1AA", modified="2026-08-01 10:00:00.1"),
             "Commissioning_Date": "2015-06-01", "_source": "LEGACY"},                           # LEGACY: date only in commissioning_date
            {**MF.lct_row("A2", "Solar PV", "", "4", "kW", "1000000000002", "AB1 1AA", modified="2026-08-01 10:00:00.1"),
             "Commissioning_Date": "2025-06-01", "_source": "SAP_CRM"},                          # not LEGACY: never back-filled
            {**MF.lct_row("A3", "Heat Pump", "2025-05-02", "5", "kW", "1000000000003", "AB1 1AA", modified="2026-09-01 08:50:33.006781"),
             "_source": "MCS_IMPORT"}]
    d = MF.lct_file_full(tmp_path / "d.csv", rows, "DATABRICKS")
    raw = pd.read_csv(d, dtype=str, keep_default_na=False)
    raw.loc[:, "adls_last_merged"] = "2027-01-01 00:00:00.0"                                    # vintage must come from lct_modified_date
    raw.to_csv(d, index=False)
    x = pd.concat(LR.read(d, ["Key", "Installation_Date", "Initiate_Request", "Register_Source", "DW_ModifiedDate"])).set_index("Key")
    assert x.Installation_Date.to_dict() == {"A1": "2015-06-01", "A2": "", "A3": "2025-05-02"}
    assert x.Initiate_Request.to_dict() == {"A1": "", "A2": "", "A3": "MCS_Import"}
    prof = LR.profile(d, geo)
    assert prof["vintage"] == "2026-09-01" and prof["dates_from_commissioning"] == 1 and prof["mcs_import_rows"] == 1
    assert prof["installation_date_blank_by_source"] == {"SAP_CRM": 1}
    assert prof["scope"]["raw"] == 3 and prof["scope"]["EPN"] == 3 and prof["scope"]["excluded"] == 0


def test_dates_from_commissioning_counts_only_rows_actually_filled(tmp_path, geo):
    """A LEGACY row with a blank installation_date AND a blank commissioning_date is not filled; it must not be counted."""
    mk = lambda k, comm, src: {**MF.lct_row(k, "Solar PV", "", "4", "kW", "10000000000" + k[-2:], "AB1 1AA",
                                            modified="2026-08-01 10:00:00.1"), "Commissioning_Date": comm, "_source": src}
    rows = [mk("B01", "2015-06-01", "LEGACY"),    # filled
            mk("B02", "", "LEGACY"),              # blank in both: stays blank, not filled
            mk("B03", "   ", "LEGACY"),           # whitespace only: stays blank, not filled
            mk("B04", "2025-06-01", "SAP_CRM")]   # not LEGACY: never filled
    d = MF.lct_file_full(tmp_path / "d.csv", rows, "DATABRICKS")
    x = pd.concat(LR.read(d, ["Key", "Installation_Date"])).set_index("Key").Installation_Date.str.strip()
    assert (x != "").sum() == 1
    prof = LR.profile(d, geo)
    assert prof["dates_from_commissioning"] == 1
    assert prof["installation_date_blank_by_source"] == {"LEGACY": 2, "SAP_CRM": 1}


def test_unrecognised_or_incomplete_register_fails_loudly(tmp_path, geo):
    pd.DataFrame([{"id": "1", "postcode": "AB1 1AA"}]).to_csv(tmp_path / "x.csv", index=False)
    with pytest.raises(LR.LCTFormatError) as e:
        LR.columns(str(tmp_path / "x.csv"))
    assert "Key" in str(e.value) and "lct_register_key" in str(e.value) and "mpan_postcode" in str(e.value)
    with pytest.raises(CH.ChargerError, match="not recognised"):
        CH.lct_chargers(str(tmp_path / "x.csv"), geo)
    d = MF.lct_file_full(tmp_path / "d.csv", _dicts(LCT_ROWS), "DATABRICKS")
    pd.read_csv(d, dtype=str).drop(columns=["mpan_postcode"]).to_csv(d, index=False)
    with pytest.raises(CH.ChargerError, match="DATABRICKS format.*mpan_postcode"):
        CH.lct_chargers(d, geo)
    from data_manager.mcs import matching as M
    with pytest.raises(M.LCTError, match="mpan_postcode"):
        M.load_lct(d, geo)


def test_registration_needs_columns_of_both_candidates(tmp_path, geo, monkeypatch):
    from data_manager.mcs import geography
    monkeypatch.setattr(geography, "load", lambda *a, **k: geo)
    d = MF.lct_file_full(tmp_path / "d.csv", _dicts(LCT_ROWS), "DATABRICKS")
    pd.read_csv(d, dtype=str).drop(columns=["generation_rating"]).to_csv(d, index=False)      # chargers could use it, MCS could not
    with pytest.raises(CH.ChargerError, match="generation_rating"):
        CH.register_source(str(tmp_path / "ws"), d, "lct_register", "lct.csv", "reviewer")
    assert not os.path.exists(tmp_path / "ws" / "chargers" / "sources.json")


def test_uploads_are_never_stored_in_protected_trees(tmp_path):
    assert LR.protected_tree(str(tmp_path / "lct" / "store"), str(tmp_path)) == "lct"
    assert LR.protected_tree(str(tmp_path / "project" / "x"), str(tmp_path)) == "project"
    assert LR.protected_tree(str(tmp_path / "templates"), str(tmp_path)) == "templates"
    assert LR.protected_tree(str(tmp_path / "lct_sources" / "chargers" / "originals"), str(tmp_path)) is None


def test_lct_register_page_upload_and_charger_build_use_the_registration(tmp_path, geo, monkeypatch):
    from flask import Flask
    from data_manager import chargers_web
    from data_manager.mcs import geography
    monkeypatch.setattr(geography, "load", lambda *a, **k: geo)
    app = Flask(__name__, template_folder=os.path.join(ROOT, "templates"))
    ws = str(tmp_path / "ws")
    chargers_web.init_app(app, ws)
    c = app.test_client()
    page = c.get("/lct-register").data
    assert b"WARNING" in page and b"LCT Register.csv" in page                               # fallback is visible
    rows = _dicts(LCT_ROWS) + [{**_dicts(LCT_ROWS[:1])[0], "Key": "M1", "Type": "Heat Pump", "_source": "MCS_IMPORT"}]
    d1 = MF.lct_file_full(tmp_path / "d1.csv", rows, "DATABRICKS")
    r = c.post("/api/lct-register/upload", data={"file": (open(d1, "rb"), "lct_register_latest.csv"), "by": "reviewer"},
               content_type="multipart/form-data")
    assert r.get_json()["ok"], r.get_json()
    rec = CH.registry(ws)["current"]["lct_register"]
    assert rec["profile"]["format"] == "DATABRICKS" and rec["profile"]["mcs_import_rows"] == 1 and rec["profile"]["rows"] == 10
    assert rec["profile"]["scope"] == {"raw": 10, "in_scope_ukpn": 9, "EPN": 7, "SPN": 2, "LPN": 0, "excluded": 1,
                                       "excluded_reasons": {"OUTSIDE_UKPN": 1}, "in_scope_geography_incomplete": 0}
    assert not os.access(rec["path"], os.W_OK) and LR.protected_tree(rec["path"], ROOT) is None   # read-only, outside protected trees
    page = c.get("/lct-register").data
    assert b"DATABRICKS" in page and b"MCS_IMPORT" in page and b"OUTSIDE_UKPN" in page and b"WARNING" not in page
    d2 = MF.lct_file_full(tmp_path / "d2.csv", rows[:-1], "DATABRICKS")
    r = c.post("/api/lct-register/upload", data={"file": (open(d2, "rb"), "v2.csv"), "by": "reviewer"}, content_type="multipart/form-data")
    assert r.status_code == 409 and "reason" in r.get_json()["error"]
    r = c.post("/api/lct-register/upload", data={"file": (open(d2, "rb"), "v2.csv"), "by": "reviewer", "reason": "new extract"},
               content_type="multipart/form-data")
    assert r.get_json()["ok"]
    reg = CH.registry(ws)
    assert reg["current"]["lct_register"]["replaces"] == rec["sha256"] and os.path.exists(rec["path"]) and len(reg["history"]) == 2
    assert c.post("/api/lct-register/upload", data={"file": (open(d2, "rb"), "v2.csv"), "by": ""},
                  content_type="multipart/form-data").status_code == 409                    # name required
    r = c.post("/api/ev-chargers/upload", data={"file": (open(zap(tmp_path / "z.csv", ZAP_ROWS), "rb"), "zapmap.csv"), "kind": "zapmap", "by": "reviewer"},
               content_type="multipart/form-data")
    assert r.get_json()["ok"]
    r = c.post("/api/ev-chargers/build?wait=1")
    assert r.get_json()["job"]["state"] == "COMPLETE", r.get_json()
    m = CH.candidates(ws)[0]
    assert m["lct_register"]["sha256"] == reg["current"]["lct_register"]["sha256"] and m["lct_register"]["format"] == "DATABRICKS"
    assert LR.resolve(ws, ROOT)["path"] == reg["current"]["lct_register"]["path"]


def test_charger_series_are_identical_from_either_format(tmp_path, geo):
    z = zap(tmp_path / "z.csv", ZAP_ROWS)
    mp = CH.build(MF.lct_file_full(tmp_path / "p.csv", _dicts(LCT_ROWS), "PASCAL"), z, geo, str(tmp_path / "ws"))
    md = CH.build(MF.lct_file_full(tmp_path / "d.csv", _dicts(LCT_ROWS), "DATABRICKS"), z, geo, str(tmp_path / "ws"))
    assert mp["candidate_id"] != md["candidate_id"]                                         # adapter version is part of the fingerprint
    for n in mp["files_sha256"]:
        assert mp["files_sha256"][n] == md["files_sha256"][n], n

"""Publication safety of the packaged page (Sentinel PUB-1 / PUB-2, 2026-12-18; the page is published on a public website, approved by
the user 2026-12-18) and the P3 wording fixes of the same review."""
import base64
import gzip
import inspect
import json

from data_manager import review_browser_test as BT
from data_manager import review_build as RB
from data_manager import review_data_qa as QA

INT = "project/output_processed/integration"
HP_META = {"latest_actual_period": "2026-10", "dfes_workbook": "C:\\Users\\someone\\Desktop\\dfes\\DFES 2026\\workbook.xlsx",
           "file_stats": {"a.csv": {"path": "/home/someone/out/a.csv", "rows": 3}},
           "excluded_lsoas": ["E01001196"],
           "mcs_publication": {"candidate_id": "MCSC-2024-04-2026-10-0000000000", "seal_sha256": "ab" * 32, "method_sha256": "cd" * 32,
                               "labels": {"actuals": "Heat pump installations"}}}
SMMT_MAN = {"schema": "lct-smmt-nowcast-publication/1", "candidate_id": "SMMT-2026-06-to-2026-11-x", "candidate_seal_sha256": "ef" * 32,
            "method_id": "SMMT_METHOD", "baseline_period": "2026-06", "nowcast_months": ["2026-07"], "latest_nowcast_month": "2026-07",
            "c1_release_sources": {"c1_lsoa_path": "experiments/x/C1C-2026Q2-ce41d178/c.csv"}, "input_fingerprint": "12" * 32,
            "files": {"smmt_nowcast_dno.csv": "34" * 32},
            "review_build_source": {"note": "n", "candidate_id": "SMMT-2026-06-to-2026-11-x"},
            "review_build_adjustment": {"note": "buses and HGVs excluded", "split_id": "EVBT-202606-f9b3", "split_seal_sha256": "56" * 32,
                                        "live_files_sha256": {"smmt_nowcast_dno.csv": "78" * 32}}}


def _page(files, x=None, meta=None, code=""):
    emb = {k: base64.b64encode(gzip.compress(v, 9, mtime=0)).decode("ascii") for k, v in files.items()}
    return (f"<html><head><script>\nconst __REVIEW_DATA = {json.dumps(emb)};\nconst __REVIEW_X = {json.dumps(x or {'acc': {}})};\n"
            f"const __REVIEW_META = {json.dumps(meta or {'header': {'title': 'LCT'}})};\n{code}</script></head><body></body></html>")


def _clean_files():
    return {f"{INT}/hp_metadata.json": RB.public_json(json.dumps(HP_META, indent=1).encode())[0],
            f"{INT}/smmt_nowcast_manifest.json": RB.public_json(json.dumps(SMMT_MAN, indent=1).encode())[0],
            f"{INT}/metadata.json": b'{"latest_actual_period": "2026-06"}',
            f"{INT}/ev_actuals_dno.csv": b"period,DNO,EV_Type,install_count\n2026-06,EPN,BEV,123456.5\n"}


# ------------------------------------------------------------------ build-time sanitising (PUB-1 / PUB-2)
def test_public_json_reduces_paths_and_drops_ids_but_keeps_what_the_page_reads():
    out, rep = RB.public_json(json.dumps(HP_META).encode())
    o = json.loads(out)
    assert o["dfes_workbook"] == "workbook.xlsx" and o["file_stats"]["a.csv"]["path"] == "a.csv"
    assert o["latest_actual_period"] == "2026-10" and o["excluded_lsoas"] == ["E01001196"]
    assert o["mcs_publication"] == {"labels": {"actuals": "Heat pump installations"}}
    assert set(rep["removed_keys"]) == {"mcs_publication.candidate_id", "mcs_publication.seal_sha256", "mcs_publication.method_sha256"}
    assert set(rep["paths_reduced_to_file_names"]) == {"dfes_workbook", "file_stats.a.csv.path"}
    s, _ = RB.public_json(json.dumps(SMMT_MAN).encode())
    s = json.loads(s)
    # the page reads baseline_period, nowcast_months and the file SHA-256s (integrity check); data QA reads live_files_sha256
    assert s["baseline_period"] == "2026-06" and s["nowcast_months"] == ["2026-07"] and s["files"] == SMMT_MAN["files"]
    assert s["review_build_adjustment"]["live_files_sha256"] == SMMT_MAN["review_build_adjustment"]["live_files_sha256"]
    for k in ("candidate_id", "candidate_seal_sha256", "method_id", "c1_release_sources", "input_fingerprint", "review_build_source"):
        assert k not in s
    assert "split_id" not in s["review_build_adjustment"] and "split_seal_sha256" not in s["review_build_adjustment"]


def test_public_json_keeps_clean_json_byte_identical_and_never_touches_csv():
    raw = b'{\n "latest_actual_period": "2026-06",\n "qa_pass": true\n}'
    assert RB.public_json(raw) == (raw, None)
    files = {f"{INT}/metadata.json": raw, f"{INT}/x.csv": b"a,b\nC:\\x,1\n", f"{INT}/hp_metadata.json": json.dumps(HP_META).encode()}
    out, rep = RB.public_files(files)
    assert out[f"{INT}/metadata.json"] is raw and out[f"{INT}/x.csv"] is files[f"{INT}/x.csv"]
    assert set(rep) == {f"{INT}/hp_metadata.json"} and rep[f"{INT}/hp_metadata.json"]["source_sha256"] == RB._sha(files[f"{INT}/hp_metadata.json"])


def test_build_embeds_the_publication_safe_copies_and_records_them():
    src = inspect.getsource(RB.build)
    assert "pub_files, sanitised = public_files(files)" in src
    assert "for rel, b in pub_files.items()}" in src and '"publication_sanitised"' in src
    assert '"embedded_files_sha256": {r: _sha(b) for r, b in pub_files.items()}' in src


# ------------------------------------------------------------------ data QA publication-safety check
def test_safety_check_fails_on_the_unsanitised_metadata():
    files = dict(_clean_files())
    files[f"{INT}/hp_metadata.json"] = json.dumps(HP_META, indent=1).encode()          # as the live / staged file
    files[f"{INT}/smmt_nowcast_manifest.json"] = json.dumps(SMMT_MAN, indent=1).encode()
    hits = QA.publication_safety(_page(files))["hits"]
    kinds = {h["pattern"] for h in hits}
    assert "absolute path" in kinds and any(k.startswith("internal id") for k in kinds)
    assert all("someone" not in h["sample"] for h in hits)                              # samples are masked


def test_safety_check_passes_on_sanitised_copies():
    r = QA.publication_safety(_page(_clean_files()))
    assert r["blocks"] == 6 and r["hits"] == []                                        # 4 data files + page data + page metadata


def test_safety_check_catches_every_pattern_in_any_block(monkeypatch, tmp_path):
    cases = {"absolute path": ("x", "see /Users/someone/file"), "username": ("x", "by JOHNS2V"),
             "e-mail address": ("meta", "a@ukpowernetworks.co.uk"), "MPAN-like number (13 or 21 digits)": ("data", "1012345678901"),
             "full UK postcode": ("data", "IP1 2AB"), "internal id (MCSC- / EVCC- / EVBT- / SMMT- / C1C-)": ("x", "EVCC-2025-04"),
             "private marker #1": ("meta", "xSYNTHMARK1x"), "private marker #2": ("x", "SYNTH_MARK_2")}
    monkeypatch.setattr(QA, "PRIVATE_MARKERS_FILE", str(tmp_path / "absent.txt"))
    monkeypatch.setenv(QA.PRIVATE_MARKERS_ENV, "SYNTHMARK1;SYNTH_MARK_2")
    for label, (where, value) in cases.items():
        files = _clean_files()
        x, meta = None, None
        if where == "data":
            files[f"{INT}/ev_actuals_dno.csv"] += f"2026-06,EPN,{value},1\n".encode()
        elif where == "x":
            x = {"acc": {"note": value}}
        else:
            meta = {"header": {"title": value}}
        hits = QA.publication_safety(_page(files, x, meta))["hits"]
        assert [h["pattern"] for h in hits] == [label], (label, hits)


def test_private_markers_from_file_are_detected_in_data_and_page_code_and_fully_masked(monkeypatch, tmp_path):
    mf = tmp_path / "markers.txt"
    mf.write_text("# synthetic markers\n\nSYNTHMARK1\nSYN[0-9]MARK\n", encoding="utf-8")
    monkeypatch.setattr(QA, "PRIVATE_MARKERS_FILE", str(mf))
    monkeypatch.delenv(QA.PRIVATE_MARKERS_ENV, raising=False)
    assert QA.private_markers() == ["SYNTHMARK1", "SYN[0-9]MARK"]
    files = _clean_files()
    files[f"{INT}/ev_actuals_dno.csv"] += b"2026-06,EPN,aSYNTHMARK1b,1\n"
    r = QA.publication_safety(_page(files, code="var k='SYN7MARK';"))
    assert [(h["where"], h["pattern"]) for h in r["hits"]] == [(f"__REVIEW_DATA:{INT}/ev_actuals_dno.csv", "private marker #1"),
                                                               ("page code", "private marker #2")]
    report = json.dumps(r)
    assert "SYNTHMARK1" not in report and "SYN7MARK" not in report and "SYN[0-9]MARK" not in report and "SYNT" not in report


def test_private_markers_absent_is_not_an_error(monkeypatch, tmp_path):
    monkeypatch.setattr(QA, "PRIVATE_MARKERS_FILE", str(tmp_path / "absent.txt"))
    monkeypatch.delenv(QA.PRIVATE_MARKERS_ENV, raising=False)
    assert QA.private_markers() == []
    r = QA.publication_safety(_page(_clean_files(), x={"acc": {"note": "SYNTHMARK1"}}))
    assert r["hits"] == [] and r["blocks"] == 6


def test_private_markers_env_and_file_combine_without_duplicates(monkeypatch, tmp_path):
    mf = tmp_path / "markers.txt"
    mf.write_text("SYNTHMARK1\n", encoding="utf-8")
    monkeypatch.setattr(QA, "PRIVATE_MARKERS_FILE", str(mf))
    monkeypatch.setenv(QA.PRIVATE_MARKERS_ENV, " SYNTHMARK1 ; ;SYNTHMARK3")
    assert QA.private_markers() == ["SYNTHMARK1", "SYNTHMARK3"]


def test_no_private_marker_is_written_in_the_source():
    src = inspect.getsource(QA)
    assert "private marker" in src and "PRIVATE_MARKERS_FILE" in src
    assert all(len(p) == 4 for p in QA.SAFETY_PATTERNS) and not any("marker" in p[0] for p in QA.SAFETY_PATTERNS)


def test_safety_check_ignores_decimals_hashes_and_wording_and_checks_the_page_code():
    files = _clean_files()
    files[f"{INT}/hp_monthly_forecast_la.csv"] = b"E06000031,Peterborough,1291.1666666666667,month\n"    # 13-digit decimal fraction
    x = {"acc": {"h": "e2" + "8" * 14 + "cb", "t": "SMMT-based estimate", "u": "https://example.org/x"}}
    assert QA.publication_safety(_page(files, x))["hits"] == []
    hits = QA.publication_safety(_page(files, code="// built at C:\\Users\\x\n"))["hits"]
    assert [(h["where"], h["pattern"]) for h in hits] == [("page code", "absolute path")]
    # MPAN / postcode patterns are not applied to the page code (inlined minified libraries)
    assert QA.publication_safety(_page(files, code="var a=1012345678901, b='IP1 2AB';"))["hits"] == []


def test_safety_check_reports_a_missing_block():
    page = _page(_clean_files()).replace("const __REVIEW_X = ", "const __OTHER = ")
    assert any(h["pattern"] == "embedded block missing" for h in QA.publication_safety(page)["hits"])


def test_data_qa_runs_the_safety_check_and_compares_sanitised_metadata():
    src = inspect.getsource(QA.run)
    assert "safety = publication_safety(page)" in src and "Publication safety (Sentinel PUB-1)" in src
    assert "RB.public_json(staged_json[f])" in src and "publication_sanitised" in src
    q = inspect.getsource(QA.smmt_candidate_qa)
    assert 'not any(k in smm_emb for k in ("candidate_id", "candidate_seal_sha256", "review_build_source"))' in q


# ------------------------------------------------------------------ P3 wording (Sentinel 2026-12-18)
def test_p3_wording():
    import data_manager.review_accuracy as RA
    assert "Heat pumps stay at 31 March 2026" not in RA.__doc__ and '"hp_t"' in RA.__doc__
    assert "and Heat Pump (31 March 2026)" not in RB.SELFTEST_JS
    assert "Heat Pump (at the latest month, ' + reviewDateLabel(C.hp_t || C.t_main) + ')" in RB.SELFTEST_JS
    # hover text recorded by the browser runner joins Plotly's tspan lines with a space ("Holistic Transition", not "HolisticTransition")
    assert "tspan.line" in BT.HOVER_BOX_JS and ".join(' ')" in BT.HOVER_BOX_JS
    assert "Holistic Transition" in RA.PLAIN_KEY["dfes"] and "HolisticTransition" not in RA.PLAIN_KEY["dfes"]

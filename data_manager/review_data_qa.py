"""
Independent data QA of the packaged review HTML: decode what is actually embedded and compare it with the live files,
the sealed MCS candidate's publication bytes (staged again here) and the charger candidate. Read-only.

  python -m data_manager.review_data_qa <review_dir>        (writes <review_dir>/data_qa_results.json)
"""
import base64
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tempfile

import pandas as pd

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INT = "project/output_processed/integration"
LEVEL_FILES = {"dno": "dashboard_comparison_dno_monthly.csv", "la": "dashboard_comparison_la.csv",
               "laep": "dashboard_comparison_laep.csv", "lsoa": "dashboard_comparison_lsoa.csv"}

# ---- publication safety (Sentinel PUB-1, 2026-12-18; the page is published on a public website, approved by user 2026-12-18).
# Every embedded block is decoded (each __REVIEW_DATA file, __REVIEW_X, __REVIEW_META) and searched; the page code outside the data is
# searched for the identity / path / id patterns (not for MPAN- or postcode-like strings: the inlined libraries are minified code).
# [label, regex, flags, applies to page code too]
SAFETY_PATTERNS = [
    # drive-letter paths need a folder segment and a further separator (C:\dir\..., also JSON-escaped C:\\dir\\...), so escape
    # sequences in minified code (e.g. "a:\n") are not paths
    ["absolute path", r"(?<![A-Za-z0-9])[A-Za-z]:(?:\\{1,2}|/)[A-Za-z0-9_.$~()-]+(?: [A-Za-z0-9_.$~()-]+)*(?:\\|/)|/Users/|/home/", 0, True],
    ["username", r"johns2v", re.I, True],
    ["e-mail address", r"@ukpowernetworks", re.I, True],
    ["MPAN-like number (13 or 21 digits)", r"(?<![0-9A-Za-z.])(?:\d{13}|\d{21})(?![0-9A-Za-z.])", 0, False],
    ["full UK postcode", r"\b(?:GIR ?0AA|[A-Z]{1,2}[0-9][A-Z0-9]? ?[0-9][ABD-HJLNP-UW-Z]{2})\b", 0, False],
    ["internal id (MCSC- / EVCC- / EVBT- / SMMT- / C1C-)", r"\b(?:MCSC|EVCC|EVBT|SMMT|C1C)-\d", 0, True],
]
EMBEDDED_BLOCKS = ("__REVIEW_DATA", "__REVIEW_X", "__REVIEW_META")
# Private markers (security decision, user 2026-12-18): values that must never appear on the page but must not be written into the
# repository either. Loaded at scan time from the git-ignored file below (one regex per line, '#' comments) and from the environment
# variable LCT_PRIVATE_MARKERS (';'-separated). Neither present -> no extra markers. Reported only as "private marker #n", fully masked.
PRIVATE_MARKERS_FILE = os.path.join(REPO, "lct_sources", "publication_private_markers.txt")
PRIVATE_MARKERS_ENV = "LCT_PRIVATE_MARKERS"


def private_markers():
    """Regexes of the private markers (file first, then environment), de-duplicated in order; [] when neither is set."""
    out = []
    if os.path.isfile(PRIVATE_MARKERS_FILE):
        with open(PRIVATE_MARKERS_FILE, encoding="utf-8-sig") as f:
            out += [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith("#")]
    out += [s.strip() for s in os.environ.get(PRIVATE_MARKERS_ENV, "").split(";") if s.strip()]
    return list(dict.fromkeys(out))


def _safety_patterns():
    """SAFETY_PATTERNS plus the private markers ([label, regex, flags, applies to page code too, masked fully])."""
    pats = [p + [False] for p in SAFETY_PATTERNS]
    for i, rx in enumerate(private_markers(), 1):
        try:
            re.compile(rx)
        except re.error:
            rx = re.escape(rx)
        pats.append([f"private marker #{i}", rx, 0, True, True])
    return pats


def _embedded_block(page, name):
    """(start, end, object) of `const <name> = {...};` in the page (JSON object), or None."""
    m = re.search(r"const %s = " % re.escape(name), page)
    if not m:
        return None
    obj, end = json.JSONDecoder().raw_decode(page, m.end())
    return m.start(), end, obj


def publication_safety(page):
    """Publication-safety scan of a packaged page. Returns {"blocks": n, "hits": [{"where", "pattern", "count", "sample"}]}; any hit =
    not safe to publish. Samples are masked (first / last two characters) so the report itself carries no sensitive value."""
    texts, spans = {}, []
    for name in EMBEDDED_BLOCKS:
        b = _embedded_block(page, name)
        if b is None:
            texts[name] = None
            continue
        spans.append(b[:2])
        if name == "__REVIEW_DATA":
            for rel, v in b[2].items():
                texts[f"{name}:{rel}"] = gzip.decompress(base64.b64decode(v)).decode("utf-8", "replace")
        else:
            texts[name] = json.dumps(b[2], ensure_ascii=False)
    shell, pos = [], 0
    for s, e in sorted(spans):
        shell.append(page[pos:s])
        pos = e
    shell.append(page[pos:])
    hits = [{"where": n, "pattern": "embedded block missing", "count": 1, "sample": ""} for n, t in texts.items() if t is None]
    mask = lambda s: s if len(s) <= 4 else f"{s[:2]}…{s[-2:]}"
    patterns = _safety_patterns()
    for where, text, code in [(k, t, False) for k, t in texts.items() if t is not None] + [("page code", "".join(shell), True)]:
        for label, rx, flags, in_code, private in patterns:
            if code and not in_code:
                continue
            found = [m.group(0) for m in re.finditer(rx, text, flags)]
            if found:
                hits.append({"where": where, "pattern": label, "count": len(found), "sample": "(masked)" if private else mask(found[0])})
    return {"blocks": sum(1 for t in texts.values() if t is not None), "hits": hits}


def smmt_candidate_qa(cdir, sn, smm_emb, meta_live, files, check, sha):
    """SMMT nowcast candidate embedded instead of the live nowcast files (approved by user 2026-12-17), checked here independently of
    data_manager.smmt_candidate_builder / review_build: the candidate's manifest seal is recomputed, its files re-hashed, the embedded
    manifest compared with it, and the baseline continuity with the live C1 actuals recomputed from its LSOA file. Returns the
    candidate manifest."""
    man = json.load(open(os.path.join(cdir, "manifest.json"), encoding="utf-8"))
    seal = hashlib.sha256(json.dumps({k: v for k, v in man.items() if k != "seal_sha256"}, sort_keys=True, separators=(",", ":"),
                                     default=str).encode()).hexdigest()
    bad = [rel for rel, h in (man.get("files_sha256") or {}).items()
           if not os.path.exists(os.path.join(cdir, *rel.split("/"))) or sha(open(os.path.join(cdir, *rel.split("/")), "rb").read()) != h]
    check("SMMT nowcast candidate recorded in build_manifest.json is the one embedded: seal recomputed, every candidate file re-hashed, status "
          "VALIDATED, QA all passed, not rejected",
          seal == man.get("seal_sha256") == sn.get("seal_sha256") and man.get("candidate_id") == sn.get("candidate_id") and not bad
          and man.get("status") == "VALIDATED" and man.get("qa_total") and man.get("qa_passed") == man.get("qa_total")
          and not os.path.exists(os.path.join(cdir, "rejection.json")),
          f"{man.get('candidate_id')} seal {seal[:16]}, QA {man.get('qa_passed')}/{man.get('qa_total')}" + (f"; changed: {bad}" if bad else ""))
    names = ("smmt_nowcast_dno.csv", "smmt_nowcast_la.csv", "smmt_nowcast_laep.csv")
    pre = {n: sha(open(os.path.join(cdir, n), "rb").read()) for n in names}
    adj = (smm_emb.get("review_build_adjustment") or {}).get("live_files_sha256") or {}
    check("Embedded SMMT manifest = the candidate (baseline, months; publication-safe: no candidate id or seal in the page copy, the "
          "identity is recorded in build_manifest.json and checked above); every level came from the candidate (pre-exclusion hashes = "
          "the candidate files, none from the live nowcast files)",
          not any(k in smm_emb for k in ("candidate_id", "candidate_seal_sha256", "review_build_source"))
          and smm_emb.get("baseline_period") == man.get("baseline_period") and smm_emb.get("nowcast_months") == man.get("nowcast_months")
          and smm_emb.get("latest_nowcast_month") == man.get("latest_nowcast_month") and adj == pre
          and all(pre[n] == (man.get("files_sha256") or {}).get(n) for n in names),
          f"months {man.get('nowcast_months')}")
    base = man.get("baseline_period")
    months = man.get("nowcast_months") or []
    p0 = pd.Period(base, freq="M") if base else None
    contiguous = bool(months) and months == [str(p0 + i + 1) for i in range(len(months))]
    lsoa = pd.read_csv(os.path.join(cdir, "nowcast_lsoa.csv"), dtype={"LAD22CD": str, "LSOA21CD": str})
    b0 = lsoa[lsoa.period == months[0]] if months else lsoa.iloc[0:0]
    cont = []
    for fa, geo, col in (("ev_actuals_dno.csv", "DNO", "install_count"), ("ev_actuals_la.csv", "LAD22CD", "value"), ("ev_actuals_laep.csv", "LAEP", "value")):
        live = pd.read_csv(os.path.join(REPO, INT, fa), dtype={geo: str})
        live = live[live.period == base].groupby([geo, "EV_Type"])[col].sum()
        cand = b0.dropna(subset=[geo]).groupby([geo, "EV_Type"]).baseline_stock.sum()
        cont.append(len(live) > 0 and set(live.index) == set(cand.index) and (cand.reindex(live.index) == live).all())
    dno_a = pd.read_csv(io.BytesIO(files[f"{INT}/ev_actuals_dno.csv"]))
    dno_n = pd.read_csv(io.BytesIO(files[f"{INT}/smmt_nowcast_dno.csv"]))
    a0 = dno_a[dno_a.period == base].set_index(["DNO", "EV_Type"]).install_count
    n1 = dno_n[dno_n.period == (months[0] if months else None)].set_index(["DNO", "EV_Type"]).value
    step_ok = len(a0) > 0 and set(a0.index) == set(n1.index) and ((n1.reindex(a0.index) - a0) >= 0).all()
    check(f"SMMT nowcast baseline continuity: candidate baseline {base} = latest C1 actual (live metadata and embedded); months contiguous from "
          f"the month after it; the candidate's LSOA baseline stock sums to the live C1 actuals at {base} (DNO, LA, LAEP x fuel); embedded first "
          "nowcast month >= embedded actual at the baseline (both after the bus / HGV exclusion), every licence area and fuel",
          base == meta_live.get("latest_actual_period") == json.loads(files[f"{INT}/metadata.json"]).get("latest_actual_period")
          and contiguous and all(cont) and step_ok,
          f"{base} -> {months[0] if months else '?'}..{months[-1] if months else '?'}; levels reconciled {sum(cont)}/3; "
          f"first-month step {', '.join(f'{d} {f} {int(n1.get((d, f), 0) - v):+,}' for (d, f), v in a0.items())}")
    return man


def run(out_dir):
    sys.path.insert(0, REPO)
    from data_manager.mcs import publish as PUB
    from data_manager.mcs.store import Store
    sha = lambda b: hashlib.sha256(b).hexdigest()
    bm = json.load(open(os.path.join(out_dir, "build_manifest.json"), encoding="utf-8"))
    from data_manager import review_build as RB
    html_path = RB.output_html(out_dir)
    page = open(html_path, encoding="utf-8").read()
    data = json.loads(re.search(r"const __REVIEW_DATA = (\{.*?\});\n", page, re.S).group(1))
    X = json.loads(re.search(r"const __REVIEW_X = (\{.*?\});\n", page, re.S).group(1))
    files = {k: gzip.decompress(base64.b64decode(v)) for k, v in data.items()}
    Q = []

    def check(name, ok, detail=""):
        Q.append({"check": name, "passed": bool(ok), "detail": detail})

    # ---- EV (review builds only, approved 2026-12-03): EV = live - Buses - HGV of the sealed body-type split, recomputed here
    # directly from the split's CSVs and the live files (independent of data_manager.review_ev_exclusion)
    same_files = [f"{INT}/{n}" for n in ("metadata.json", "monthly_forecast_dno.csv", "monthly_forecast_la.csv", "monthly_forecast_laep.csv")]
    same = [f for f in same_files if files[f] == open(os.path.join(REPO, f), "rb").read()]
    check("EV forecast files and EV metadata embedded byte-identical to live (forecasts unchanged)", len(same) == len(same_files), f"{len(same)}/{len(same_files)}")
    evb = bm.get("ev_bodytype")
    check("EV body-type split recorded in the build manifest", bool(evb and evb.get("split_id") and evb.get("seal_sha256")),
          f"{evb.get('split_id')} seal {evb.get('seal_sha256', '')[:16]}" if evb else "missing")
    if evb:
        from data_manager import ev_bodytype as EB
        sdir = evb["dir"]
        c1ws = os.path.dirname(os.path.dirname(sdir))
        ok_seal, detail = EB.verify(c1ws, evb["split_id"])
        sm_ = EB.load(c1ws, evb["split_id"]) if ok_seal else {}
        check("EV body-type split intact, QA passed and the one recorded (seal and file hashes re-verified)",
              ok_seal and sm_.get("seal_sha256") == evb["seal_sha256"] and sm_.get("qa", {}).get("all_passed"), detail)
        lv = {"dno": ("DNO", "ev_actuals_dno.csv", "install_count", "smmt_nowcast_dno.csv", "ev_bodytype_dno.csv"),
              "la": ("LAD22CD", "ev_actuals_la.csv", "value", "smmt_nowcast_la.csv", "ev_bodytype_la.csv"),
              "laep": ("LAEP", "ev_actuals_laep.csv", "value", "smmt_nowcast_laep.csv", "ev_bodytype_laep.csv")}
        base_bh = {}
        for lvl, (geo, fa, col, fn, fs) in lv.items():
            spl = pd.read_csv(os.path.join(sdir, fs), dtype={geo: str})
            spl = spl[spl[geo] != "UKPN"] if lvl == "dno" else spl
            tot = spl.groupby(["period", geo, "Fuel"]).ev_count.sum()
            bh = spl[spl.BodyType.isin(["Buses", "HGV"])].groupby(["period", geo, "Fuel"]).ev_count.sum().reindex(tot.index, fill_value=0)
            live = pd.read_csv(os.path.join(REPO, INT, fa), dtype={geo: str}).set_index(["period", geo, "EV_Type"])[col]
            emb = pd.read_csv(io.BytesIO(files[f"{INT}/{fa}"]), dtype={geo: str}).set_index(["period", geo, "EV_Type"])[col]
            tot.index.names = bh.index.names = live.index.names
            keys_ok = set(live.index) == set(tot.index) == set(emb.index) and len(emb) == len(live)
            check(f"{fa}: split totals (all body types) = live C1 values, every period x {geo} x fuel", keys_ok and (tot.reindex(live.index) == live).all(),
                  f"{len(live)} keys")
            check(f"{fa}: EV = live - Buses - HGV, every period x {geo} x fuel", keys_ok and (emb.reindex(live.index) == live - bh.reindex(live.index)).all(),
                  f"UKPN excluded {int(bh.sum()):,} over {live.index.get_level_values(0).nunique()} periods")
            check(f"{fa}: excluded amount (live - embedded) = split Buses + HGV", keys_ok and ((live - emb.reindex(live.index)) == bh.reindex(live.index)).all(),
                  ", ".join(f"{p} {int(v):,}" for p, v in bh.groupby(level=0).sum().items()))
            le = pd.read_csv(os.path.join(REPO, INT, fa), dtype=str, keep_default_na=False)
            ee = pd.read_csv(io.BytesIO(files[f"{INT}/{fa}"]), dtype=str, keep_default_na=False)
            check(f"{fa}: every column other than {col} identical to live", list(le.columns) == list(ee.columns) and le.drop(columns=col).equals(ee.drop(columns=col)))
            base_bh[lvl] = bh
        smm_live = json.load(open(os.path.join(REPO, INT, "smmt_nowcast_manifest.json"), encoding="utf-8"))
        meta_live = json.load(open(os.path.join(REPO, INT, "metadata.json"), encoding="utf-8"))
        smm_emb = json.loads(files[f"{INT}/smmt_nowcast_manifest.json"])
        # SMMT nowcast source (approved by user 2026-12-17): a sealed SMMT nowcast candidate, else the live nowcast files
        sn = bm.get("smmt_nowcast") or {"source": "live"}
        src_dir, src_name = os.path.join(REPO, INT), "live nowcast files"
        if sn.get("source") == "candidate":
            src_dir = sn["candidate_dir"] if os.path.isabs(sn["candidate_dir"]) else os.path.join(REPO, sn["candidate_dir"])
            src_name = f"SMMT nowcast candidate {sn.get('candidate_id')}"
            smm_src = smmt_candidate_qa(src_dir, sn, smm_emb, meta_live, files, check, sha)
        else:
            smm_src = smm_live
            check("SMMT nowcast source: the live nowcast files (no SMMT nowcast candidate selected); embedded manifest is the live one "
                  "(baseline and months; publication-safe copy without the candidate id)",
                  "candidate_id" not in smm_emb and all(smm_emb.get(k) == smm_live.get(k) for k in ("baseline_period", "nowcast_months", "latest_nowcast_month"))
                  and sn.get("candidate_id") in (None, smm_live.get("candidate_id")),
                  f"live {smm_live.get('candidate_id')}")
        shown = smm_src.get("baseline_period") == meta_live.get("latest_actual_period")
        nres = []
        for lvl, (geo, _, _, fn, _) in lv.items():
            live = pd.read_csv(os.path.join(src_dir, fn), dtype={geo: str})
            emb = pd.read_csv(io.BytesIO(files[f"{INT}/{fn}"]), dtype={geo: str})
            if not shown:
                nres.append(files[f"{INT}/{fn}"] == open(os.path.join(src_dir, fn), "rb").read())
                continue
            b = base_bh[lvl].xs(smm_src["baseline_period"], level=0)
            want = live.value - [int(b[(g, f)]) for g, f in zip(live[geo], live.EV_Type)]
            nres.append(len(emb) == len(live) and (emb.value == want).all() and live.drop(columns="value").equals(emb.drop(columns="value"))
                        and smm_emb["files"][fn] == sha(files[f"{INT}/{fn}"]))
        check(f"SMMT nowcast: every month = {src_name} - Buses - HGV of the latest actual period (held flat), same geography / fuel; manifest hashes match"
              if shown else "SMMT nowcast not shown by the page (stale baseline): embedded unchanged", all(nres),
              f"baseline {smm_src.get('baseline_period')}, months {smm_src.get('nowcast_months')}")
        pre = bm.get("pre_ev_exclusion_sha256") or {}
        adj = {f"{INT}/{n}" for n in ("ev_actuals_dno.csv", "ev_actuals_la.csv", "ev_actuals_laep.csv", "smmt_nowcast_dno.csv", "smmt_nowcast_la.csv",
                                      "smmt_nowcast_laep.csv", "smmt_nowcast_manifest.json")} | {f"project/output_processed/{n}" for n in LEVEL_FILES.values()}
        others = [f for f in files if f not in adj]
        san = ((bm.get("publication_sanitised") or {}).get("files")) or {}
        same_or_sanitised = lambda f: sha(files[f]) == pre[f] or (f in san and san[f].get("source_sha256") == pre[f]
                                                                    and san[f].get("embedded_sha256") == sha(files[f]))
        check("Non-EV technologies unchanged vs inputs: every embedded file other than the EV actuals / nowcast files and the comparison files "
              "equals its pre-exclusion bytes (comparison files: non-EV rows checked below; JSON metadata made publication-safe: the "
              "recorded source hash = its pre-exclusion bytes)",
              set(pre) == set(files) and all(same_or_sanitised(f) for f in others), f"{len(others)} files compared; {len(san)} JSON copies sanitised")
        # Network 31 March 2025 starting point = the DFES opening stock AS PUBLISHED (user decision 2026-12-03; not reduced)
        anc = (bm["ev_bodytype"].get("network_anchor") or {}).get("dfes") or {}
        fc = pd.read_csv(os.path.join(REPO, INT, "monthly_forecast_dno.csv"), dtype={"period": str})
        fc = fc[(fc.forecast_source == "DFES") & (fc.period == "2025-03")]
        page_meta_x = json.loads(re.search(r"const __REVIEW_META = (\{.*?\});\n", page, re.S).group(1)).get("ev_exclusion") or {}
        aok, adet = bool(anc), []
        for area in ("UKPN Total", "EPN", "LPN", "SPN"):
            for fuel in ("Total", "BEV", "PHEV"):
                f_ = fc if area == "UKPN Total" else fc[fc.DNO == area]
                f_ = f_ if fuel == "Total" else f_[f_.EV_Type == fuel]
                dfes = float(f_.value.sum())
                aok = aok and anc.get(area, {}).get(fuel) == dfes and (page_meta_x.get("anchor_dfes") or {}).get(area, {}).get(fuel) == dfes
                if fuel == "Total":
                    adet.append(f"{area} {dfes:,.0f}")
        check("EV Network 31 March 2025 starting point = the live DFES opening stock as published, exactly (UKPN / EPN / LPN / SPN, every fuel)",
              aok, "; ".join(adet))
        # analyst page-data label (Sentinel P3 F4, 2026-12-17): the pre-exclusion nowcast is ev_exclusion.live.<area>.<fuel>.nowcast_source,
        # with ev_exclusion.nowcast_source = "candidate" / "live" equal to the SMMT nowcast source recorded in build_manifest.json
        lx = page_meta_x.get("live") or {}
        check("EV page metadata: the pre-exclusion nowcast is labelled nowcast_source (not live ... nowcast) and ev_exclusion.nowcast_source "
              "names the SMMT nowcast source of this build (candidate / live)",
              page_meta_x.get("nowcast_source") == sn.get("source", "live") and bool(lx)
              and all("nowcast_source" in f_ and "nowcast" not in f_ for a_ in lx.values() for f_ in a_.values()),
              f"nowcast_source {page_meta_x.get('nowcast_source')}; build manifest source {sn.get('source', 'live')}")
        check("EV page: base starting point code unchanged (evOpeningBaseline as live: Network = DFES as published); v1.8 option B (approved "
              "2026-12-10) applied on top: reviewEvOpening starts LA / LAEP at the DFES 31 March 2025 value too (v1.8.1: none when that value is "
              "missing or zero), reviewRebaseRows rebases HT / HTB only (the EV actual and the SMMT nowcast stay published, nothing added); "
              "page metadata names the 31 March 2025 C1 value c1_2025_03 (not an expected actual)",
              "return { source: 'dfes', value: row ? row.dfes_monthly_benchmark : null };" in page and "reviewEvAnchorCut" not in page
              and "return { source: 'actual', value: row && row.comparison_point_type === 'Observation' ? row.actual_install_count : null };" in page
              and "function reviewRebaseRows(" in page and "let reviewBasis = 'rebased';" in page and "function reviewEvOpening(" in page
              and "evOpeningBaseline = function (rows) { return reviewEvOpeningAt(" in page
              and "value: v == null || v === '' || +v === 0 ? null : v" in page and "info.noBaseline = info.dfes0 == null || info.dfes0 === 0;" in page
              and "r.actual_install_count = reb(" not in page and "num(r.smmt) + info.offset" not in page and "num(r.smmt) + info.c1d" not in page
              and all("2025-03" not in (f_.get("actual") or {}) and "c1_2025_03" in f_
                      for a_ in (page_meta_x.get("expected") or {"": {"": {}}}).values() for f_ in a_.values()))
        check("EV body-type split provenance (VEH0142 source, latest quarter, carried-forward periods) recorded in build_manifest.json for analysts; "
              "the page metadata carries no split id, seal or source text (approved presentation change 2026-12-14)",
              "VEH0142" in (bm["ev_bodytype"].get("source") or "") and not any(k in page_meta_x for k in ("split_id", "seal", "source")),
              bm["ev_bodytype"].get("source", ""))
    # Heat Pump monthly forecasts: re-interpolated linearly in the review build (live files unchanged)
    hp_tot = {}
    for lvl, geo_col in (("dno", "DNO"), ("la", "LAD22CD"), ("laep", "LAEP")):
        rel = f"{INT}/hp_monthly_forecast_{lvl}.csv"
        live = pd.read_csv(os.path.join(REPO, rel), dtype=str, keep_default_na=False)
        emb = pd.read_csv(io.BytesIO(files[rel]), dtype=str, keep_default_na=False)
        other = [c for c in live.columns if c != "value"]
        check(f"hp_monthly_forecast_{lvl}: rows, columns and every non-value field identical to live", list(live.columns) == list(emb.columns)
              and len(live) == len(emb) and live[other].equals(emb[other]))
        anc = live.is_anchor.str.lower() == "true"
        check(f"hp_monthly_forecast_{lvl}: all {int(anc.sum())} 31 March anchors identical to live", live.value[anc].equals(emb.value[anc]))
        e = emb.assign(v=pd.to_numeric(emb.value), y=emb.period.str[:4].astype(int), m=emb.period.str[5:7].astype(int))
        e["fy"] = e.y - (e.m < 4).astype(int) + (e.m == 3).astype(int) * 0
        key = [geo_col, "forecast_source", "forecast_scenario", "dfes_pathway", "building_block_id", "technology_detail", "metric"]
        e = e.sort_values(key + ["period"])
        e["step"] = e.groupby(key).v.diff()
        e["ry"] = e.y - (e.m <= 3).astype(int)             # the regulatory year a step belongs to: Apr..Mar (March closes the year)
        spread = e.dropna(subset=["step"]).groupby(key + ["ry"]).step.agg(lambda x: x.max() - x.min())
        scale = e.groupby(key).v.max().clip(lower=1)
        rel_spread = (spread / spread.index.droplevel("ry").map(scale)).max()
        check(f"hp_monthly_forecast_{lvl}: monthly steps equal within every regulatory year (12 equal steps; declines preserved)",
              rel_spread < 1e-9, f"max relative spread {rel_spread:.2e} over {spread.size:,} series-years")
        hp_tot[lvl] = e[(e.forecast_source == "DFES")].groupby("period").v.sum()
    ok = ((hp_tot["la"] - hp_tot["dno"]).abs() < 1e-6 * hp_tot["dno"].abs().clip(lower=1)).all()
    check("HP DFES forecast: sum of LAs = sum of DNOs every month (after re-interpolation)", ok,
          f"March 2026 DNO {hp_tot['dno'].get('2026-03', float('nan')):,.0f}, LA {hp_tot['la'].get('2026-03', float('nan')):,.0f}; "
          f"LAEP {hp_tot['laep'].get('2026-03', float('nan')):,.0f} (LAEPs are a subset)")
    check("HP DFES forecast: LAEP total <= DNO total every month", (hp_tot["laep"] <= hp_tot["dno"] + 1e-6).all())
    # UKPN Total control: re-read the workbook's QC report independently of the build
    import openpyxl
    wbp = bm["hp_dfes_controls"]["source"]["workbook"]
    check("DFES 2026 heating workbook = the one the sealed MCS candidate used", hashlib.sha256(open(wbp, "rb").read()).hexdigest()
          == bm["hp_dfes_controls"]["source"]["sha256"], bm["hp_dfes_controls"]["source"]["sha256"][:16])
    wb = openpyxl.load_workbook(wbp, read_only=True, data_only=True)
    qc = [list(r) for r in wb["QC report"].iter_rows(values_only=True)]
    wb.close()
    net, dis = {}, {}
    hdr = next(r for r in qc if "Network-level (unrounded) or Disaggregated" in r)
    for r in qc:
        if r is not hdr and "UKPN" in r and "HolisticTransition" in r:
            par = next((x for x in r if x in ("Domestic heat pump", "Domestic hybrid heat pump")), None)
            kind = next((x for x in r if isinstance(x, str) and x.startswith(("Network-level", "Disaggregated"))), None)
            if par and kind:
                vals = {int(h): float(v) for h, v in zip(hdr, r) if isinstance(h, (int, float)) and v is not None}
                (net if kind.startswith("Network") else dis)[{"Domestic heat pump": "Lct_BB005", "Domestic hybrid heat pump": "Lct_BB006"}[par]] = vals
    U = X["hpUkpn"]
    bad = [(bb, y) for bb in ("Lct_BB005", "Lct_BB006") for y in range(2024, 2051) if U[bb].get(f"{y + 1}-03") != net[bb][y]]
    check("UKPN Total DFES 31 March values = workbook network-level totals exactly (QC report; domestic and hybrid, 2024-2050)", not bad and len(net) == 2,
          f"2025-03 / 2026-03 / 2027-03: domestic {U['Lct_BB005']['2025-03']:,.1f} / {U['Lct_BB005']['2026-03']:,.1f} / {U['Lct_BB005']['2027-03']:,.1f}; "
          f"hybrid {U['Lct_BB006']['2025-03']:,.1f} / {U['Lct_BB006']['2026-03']:,.1f} / {U['Lct_BB006']['2027-03']:,.1f}" + (f"; mismatches {bad[:5]}" if bad else ""))
    check("UKPN Total 31 March 2025 stock = network-level domestic + hybrid", abs(U["opening"] - net["Lct_BB005"][2024] - net["Lct_BB006"][2024]) < 1e-9, f"{U['opening']:,.1f}")
    spread = 0.0
    for bb in ("Lct_BB005", "Lct_BB006"):
        ser = pd.Series(U[bb]).sort_index()
        st = ser.diff().dropna()
        ry = [int(p[:4]) - (int(p[5:7]) <= 3) for p in st.index]
        spread = max(spread, float(st.groupby(ry).agg(lambda x: x.max() - x.min()).max() / ser.abs().max()))
    check("UKPN Total DFES monthly: 12 equal steps per regulatory year, domestic and hybrid separately", spread < 1e-9, f"max relative spread {spread:.1e}")
    dn = pd.read_csv(io.BytesIO(files[f"{INT}/hp_monthly_forecast_dno.csv"]), dtype=str, keep_default_na=False)
    a = dn[(dn.forecast_source == "DFES") & (dn.is_anchor.str.lower() == "true")]
    sd = a.assign(v=pd.to_numeric(a.value), y=a.source_year.astype(int)).groupby(["building_block_id", "y"]).v.sum()
    check("EPN + LPN + SPN DFES anchors = the workbook's own disaggregated (LSOA) total every year (source-modelled, unchanged)",
          all(abs(sd[(bb, y)] - dis[bb][y]) < 1e-6 for bb in dis for y in range(2024, 2051)),
          f"2024: domestic {sd[('Lct_BB005', 2024)]:,.0f} vs network {net['Lct_BB005'][2024]:,.1f}; hybrid {sd[('Lct_BB006', 2024)]:,.0f} vs network {net['Lct_BB006'][2024]:,.1f} (differences reported, not reconciled)")
    # ---- v1.3 long-term trackers and sensitivities, recomputed here from the LIVE forecast files (independent of the build)
    LT, SN = X["lt"], X["sens"]
    years = list(range(2024, 2051))
    check("Long-term years: source years 2024-2050 labelled FY 2024/25 to FY 2050/51 (31 March of the second year)",
          LT["years"] == years and LT["fy"][0] == "2024/25" and LT["fy"][-1] == "2050/51" and len(LT["fy"]) == 27)
    ser_of = lambda src, sc: "dfes" if src == "DFES" else {"HolisticTransition": "neso_ht", "HolisticTransitionBasic": "neso_htb"}[sc]
    live_anchor = {}
    for kind, stem, tcol in (("ev", "monthly_forecast", "EV_Type"), ("hp", "hp_monthly_forecast", "building_block_id")):
        for lvl, geo_col in (("dno", "DNO"), ("la", "LAD22CD"), ("laep", "LAEP")):
            f_ = pd.read_csv(os.path.join(REPO, INT, f"{stem}_{lvl}.csv"), dtype=str, keep_default_na=False)
            a = f_[f_.is_anchor.str.lower() == "true"]
            if lvl == "dno":
                check(f"{stem}: every series has annual 31 March anchors for source years 2024-2050 (no extension needed)",
                      a.groupby(["DNO", "forecast_source", "forecast_scenario", tcol]).source_year.agg(lambda x: sorted(map(int, x)) == years).all() and (a.period.str[5:7] == "03").all(),
                      f"{a.groupby(['forecast_source', 'forecast_scenario']).ngroups} source / scenario series, last anchor {a.period.max()}")
            for r in a.itertuples(index=False):
                live_anchor[(kind, lvl, str(getattr(r, geo_col)), ser_of(r.forecast_source, r.forecast_scenario), getattr(r, tcol), int(r.source_year))] = float(r.value)
    bad = []
    for (kind, lvl, g, ser, t, y), v in live_anchor.items():
        if kind == "hp" and lvl == "la" and ser == "dfes" and g in bm["hp_no_series_areas"]["la"]:
            continue
        e = LT[kind][lvl].get(g, {}).get(ser, {}).get(t)
        if e is None or e[y - 2024] is None or abs(e[y - 2024] - v) > 1e-6 * max(1, abs(v)):
            bad.append((kind, lvl, g, ser, t, y))
    check("Long-term EV and Heat Pump values = live 31 March anchors for every geography, series and type (no interpolation, recalibration or mixing)",
          not bad, f"{len(live_anchor):,} anchors compared" + (f"; mismatches {bad[:4]}" if bad else ""))
    tot_ok = all(abs(LT[k]["dno"]["UKPN Total"][ser][t][i] - sum(LT[k]["dno"][d][ser][t][i] for d in ("EPN", "LPN", "SPN"))) < 1e-6
                 for k in ("ev", "hp") for ser in LT[k]["dno"]["UKPN Total"] for t in LT[k]["dno"]["UKPN Total"][ser] for i in range(27) if not (k == "hp" and ser == "dfes"))
    hp_ctrl = all(abs(LT["hp"]["dno"]["UKPN Total"]["dfes"][bb][i] - net[bb][2024 + i]) < 1e-9 for bb in ("Lct_BB005", "Lct_BB006") for i in range(27))
    check("Long-term UKPN Total: EV and NESO lines = EPN + LPN + SPN; DFES heat pumps = workbook network-level totals (not redistributed)", tot_ok and hp_ctrl)
    check("Heat Pump areas with no DFES 2026 series carry no long-term DFES or sensitivity values (not zero-filled)",
          all("dfes" not in LT["hp"]["la"].get(la, {}) and la not in SN["hp"].get("la", {}) for la in bm["hp_no_series_areas"]["la"]), str(bm["hp_no_series_areas"]["la"]))
    # solar (Review v1.9, S5 approved 2026-12-10: the <= 4 kW band only): 2024-2026 against the sealed candidate's own LSOA extraction;
    # every year against the workbook's network-level QC totals; no 4-150 kW band embedded anywhere
    cand = pd.read_csv(os.path.join(REPO, "lct_sources", "candidates", bm["mcs_candidate"]["id"], "solar_dfes_lsoa_years.csv"), dtype={"LSOA21CD": str, "lad22cd": str})
    worst = 0.0
    for lvl, col in (("dno", "dno"), ("la", "lad22cd"), ("laep", "laep")):
        c_ = cand[cand[col].fillna("") != ""].groupby([col, "year"])[["small_rooftop_le_4kw"]].sum()
        for (g, y), row in c_.iterrows():
            e = LT["solar"][lvl][str(g)]
            worst = max(worst, abs(e["le4"][y - 2024] - row.small_rooftop_le_4kw))
    check("Long-term Solar PV (kW, <= 4 kW band) = sealed candidate's DFES 2026 LSOA values for 2024-2026 at DNO, LA and LAEP", worst < 1e-6, f"max abs difference {worst:.2e} kW")
    bands = {b for lv_ in LT["solar"].values() for g_ in lv_.values() for b in g_}
    check("Long-term Solar PV embeds the DFES <= 4 kW band only (no 4-150 kW band; S5, approved 2026-12-10)", bands == {"le4"}, f"bands {sorted(bands)}")
    sp = json.load(open(os.path.join(REPO, "lct_sources", "candidates", bm["mcs_candidate"]["id"], "manifest.json"), encoding="utf-8"))["dfes"]["Solar PV"]
    wb = openpyxl.load_workbook(sp["path"], read_only=True, data_only=True)
    qc = [list(r) for r in wb["QC report"].iter_rows(values_only=True)]
    wb.close()
    hdr = next(r for r in qc if "Network-level (unrounded) or Disaggregated" in r)
    band = {"Solar Generation (Small rooftop <=4kW)": "le4"}
    gap, n_qc = 0.0, 0
    for r in qc:
        if r is not hdr and "UKPN" in r and "HolisticTransition" in r and any(isinstance(x, str) and x.startswith("Network-level") for x in r) \
                and any(x in band for x in r):
            b = next(band[x] for x in r if x in band)
            n_qc += 1
            for h, v in zip(hdr, r):
                if isinstance(h, (int, float)) and v is not None:
                    gap = max(gap, abs(LT["solar"]["dno"]["UKPN Total"][b][int(h) - 2024] - float(v)))
    check("Long-term Solar PV UKPN Total = workbook network-level totals (QC report) within rounding, every year 2024-2050, <= 4 kW band", n_qc > 0 and gap < 1.0, f"max difference {gap:.2f} kW")
    # ---- ED3 submitted sensitivities (approved by user 2026-12-15), recomputed here independently of data_manager.review_forecasts:
    # the DFES workbooks and the factors file are read again, LSOAs mapped with the lookups read here (csv module)
    ed3_res = ed3_qa(X, bm, check, files=files)
    # ---- v1.5 actuals-chart cutoffs: detected from the embedded data, cross-checked with the candidates and EV metadata
    from data_manager import review_status as RS
    cut = RS.detect_cutoffs(lambda rel: files.get(rel))
    mman = json.load(open(os.path.join(REPO, "lct_sources", "candidates", bm["mcs_candidate"]["id"], "manifest.json"), encoding="utf-8"))
    cman = json.load(open(os.path.join(REPO, "lct_sources", "chargers", "candidates", bm["charger_candidate"]["id"], "manifest.json"), encoding="utf-8"))
    evm, smm = json.loads(files[f"{INT}/metadata.json"]), json.loads(files[f"{INT}/smmt_nowcast_manifest.json"])
    page_meta = json.loads(re.search(r"const __REVIEW_META = (\{.*?\});\n", page, re.S).group(1))
    check("Actuals-chart cutoffs detected from the data = candidate / release months (Heat Pump and Solar = last MCS candidate month; chargers = charger candidate; "
          "EV = C1 latest actual and SMMT latest nowcast month)",
          cut["hp_actual"] == cut["solar_actual"] == mman["months"][-1] and cut["chargers_actual"] == cman["months"][-1]
          and cut["ev_actual"] == evm["latest_actual_period"] and cut["ev_nowcast"] == smm["latest_nowcast_month"]
          and all(page_meta["cutoffs"].get(k) == v for k, v in cut.items()) and bm.get("cutoffs", {}).get("hp_actual") == cut["hp_actual"],
          ", ".join(f"{k} {v}" for k, v in cut.items()))
    hpa = pd.read_csv(io.BytesIO(files[f"{INT}/hp_actuals_dno.csv"]))
    pt = pd.read_csv(os.path.join(REPO, "lct_sources", "candidates", bm["mcs_candidate"]["id"], "policy_totals_dno.csv"))
    pt = pt[(pt.technology == "Heat Pump") & (pt.period >= "2025-04")]
    modes = bm.get("month_modes") or {}
    want = pd.concat([pt[(pt.policy == "B_MCS_PLUS_LCT_UNCONFIRMED") & pt.period.map(lambda p: modes.get(p) == "COMBINED")],
                      pt[(pt.policy == "A_MCS_ONLY") & pt.period.map(lambda p: modes.get(p) == "MCS_ONLY_PROVISIONAL")]]).groupby("period").installs.sum()
    got = hpa.groupby("period").actual_install_count.sum()
    in_fy = lambda s: s[(s.index >= "2025-04") & (s.index <= "2026-03")]
    check("Heat Pump actual installations = sealed candidate, every embedded month (Policy B where the LCT Register covers the month, else MCS only); "
          "FY 2025/26 and later financial years reported",
          set(got.index) == set(modes) and ((got - want.reindex(got.index).fillna(0)).abs() < 1e-9).all(),
          f"FY 2025/26 embedded {in_fy(got).sum():,.0f}, candidate {in_fy(want).sum():,.0f}; "
          + "; ".join(f"FY {y}/{str(y + 1)[2:]} to {got.index[(got.index >= f'{y}-04') & (got.index <= f'{y + 1}-03')].max()}: "
                      f"{got[(got.index >= f'{y}-04') & (got.index <= f'{y + 1}-03')].sum():,.0f}"
                      for y in sorted({int(p[:4]) - (int(p[5:7]) < 4) for p in got.index}) if y > 2025)
          + f"; months {got.index.min()} to {got.index.max()}")
    later = bm.get("hp_later_fy_dfes_openings") or {}
    ld = later.get("dno") or {}
    check("Heat Pump later financial years: the DFES 31 March openings they carry are NOT used (one continuous position from the 31 March 2025 "
          "stock; diagnostic: DFES opening vs review position at the same date)",
          all(not r.get("used") for rs in ld.values() for r in rs),
          "; ".join(f"{g} {r['anchor_date']}: DFES {r['dfes_opening']:,.0f} vs review {r['review_position']:,.0f} ({r['dfes_minus_review']:+,.0f})"
                    if r.get("review_position") is not None and r.get("dfes_opening") is not None else f"{g} {r['anchor_date']}: DFES {r.get('dfes_opening')}, review position n/a"
                    for g, rs in ld.items() for r in rs) or "single financial year: no later openings")
    shell = re.sub(r"const __REVIEW_DATA = \{.*?\};\n", "", page, flags=re.S)
    shell = re.sub(r"// -+ (?:REVIEW BUILD self-test|visible-text denylist).*?async function reviewShot", "", shell, flags=re.S)   # the self-test's own search patterns
    old = re.compile(r"domestic and commercial|domestic \+ commercial|I&C|mixed coverage|lack DFES|LSOAs missing|LSOAs lack|partial opening|Not like-for-like|"
                     r"no local DFES opening|all heat pumps \(", re.I)
    hits = sorted(set(m.group(0) for m in old.finditer(shell)))
    check("Page code carries no outdated Heat Pump coverage / missing-data wording", not hits, f"found: {hits}" if hits else "searched the page outside the embedded data")
    check("EV Vehicles: the page reads EV only from the embedded integration files (no fall-back to the comparison-file EV rows; LSOA shows no EV)",
          "if (currentTech === 'EV Vehicles' && currentGeographyLevel !== 'LSOA') {" in shell and "currentGeographyLevel !== 'LSOA' && evIntegrationLoaded" not in shell
          and "if (currentTech === 'EV Vehicles') { filteredData = []; return; }" in shell)
    cid = bm["mcs_candidate"]["id"]
    tmp = tempfile.mkdtemp(prefix="review-qa-")
    try:
        for r in [*PUB.TARGETS[:8], "dashboard.html"]:
            d = os.path.join(tmp, *r.split("/"))
            os.makedirs(os.path.dirname(d), exist_ok=True)
            shutil.copy2(os.path.join(REPO, r), d)
        expected = PUB.stage(tmp, Store(root=os.path.join(REPO, "lct_sources")), cid, os.path.join(tmp, "_staged"))["files"]
        staged_json = {r: open(os.path.join(tmp, "_staged", *r.split("/")), "rb").read() for r in expected if r.endswith(".json")
                       and os.path.exists(os.path.join(tmp, "_staged", *r.split("/")))}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    hp = [f"{INT}/hp_actuals_dno.csv", f"{INT}/hp_actuals_la.csv", f"{INT}/hp_actuals_laep.csv", f"{INT}/hp_metadata.json"]
    # publication safety (Sentinel PUB-1, 2026-12-18): JSON metadata is embedded as its publication-safe copy of the staged bytes
    want_hp = {f: (sha(RB.public_json(staged_json[f])[0]) if f in staged_json else expected[f]) for f in hp}
    check("Heat Pump integration files = sealed-candidate publication bytes (hp_metadata.json: its publication-safe copy - absolute paths "
          "reduced to file names, candidate id / seal / method hash removed)", all(sha(files[f]) == want_hp[f] for f in hp),
          ", ".join(f"{f.split('/')[-1]} {sha(files[f])[:12]}" for f in hp))
    for lvl, n in LEVEL_FILES.items():
        rel = f"project/output_processed/{n}"
        live_b = open(os.path.join(REPO, rel), "rb").read()
        live, emb = PUB._split_lines(live_b), PUB._split_lines(files[rel])
        n_ev = sum(1 for _, t in emb[3] if t == "EV")
        drop = (bm.get("comparison_ev_rows_dropped") or {}).get(rel) or {}
        check(f"{n}: no EV rows embedded (the review page reads EV only from the adjusted integration files)", n_ev == 0,
              f"{drop.get('ev_rows_dropped')} live EV rows dropped; {n_ev} embedded")
        non_ev = sha((emb[0].join([emb[1]] + [l for l, t in emb[3] if t != "EV"]) + emb[0]).encode("utf-8"))
        check(f"{n}: non-EV rows byte-identical to the build's rows before the EV rows were dropped", bool(drop) and non_ev == drop.get("non_ev_sha256"),
              f"{sum(1 for _, t in emb[3] if t != 'EV')} rows")
        check(f"{n}: header unchanged", live[1] == emb[1])
    cmp = {lvl: pd.read_csv(io.BytesIO(files[f"project/output_processed/{n}"]), low_memory=False) for lvl, n in LEVEL_FILES.items()}
    fy_tot = {}
    for t in ("Heat Pump", "Solar PV", "EV Charger"):
        tot = {lvl: cmp[lvl][cmp[lvl].tech_type == t].groupby("period").actual_install_count.sum() for lvl in cmp}
        ok = all(((tot[l] - tot["dno"]).abs() < 1e-6).all() for l in ("la", "lsoa")) and (tot["laep"] <= tot["dno"] + 1e-6).all()
        fy_tot[t] = float(tot["dno"][(tot["dno"].index >= "2025-04") & (tot["dno"].index <= "2026-03")].sum())
        check(f"{t}: LSOA = LA = DNO every month; LAEP <= DNO (LAs outside LAEPs)", ok, f"UKPN FY 2025/26 total {fy_tot[t]:,.0f}")
    d = cmp["dno"]
    fy = d[(d.period >= "2025-04") & (d.period <= "2026-03")]
    cdir = os.path.join(REPO, "lct_sources", "chargers", "candidates", bm["charger_candidate"]["id"])
    pv = pd.read_csv(os.path.join(cdir, "private_dno_monthly.csv"))
    dom = pv[pv.series == "PRIVATE_DOMESTIC"].groupby("dno").chargers.sum()
    emb_ev = d[d.tech_type == "EV Charger"].groupby("DNO").actual_install_count.sum()
    dom_fy = pv[(pv.series == "PRIVATE_DOMESTIC") & (pv.period >= "2025-04") & (pv.period <= "2026-03")].groupby("dno").chargers.sum()
    check("EV Charger rows = charger candidate domestic notified chargers (every candidate month; FY 2025/26 reported)",
          (emb_ev.reindex(dom.index) == dom).all() and (fy[fy.tech_type == "EV Charger"].groupby("DNO").actual_install_count.sum().reindex(dom_fy.index) == dom_fy).all(),
          f"all months {dom.to_dict()}; FY 2025/26 {dom_fy.to_dict()}")
    sp = d[d.tech_type == "Solar PV"]
    check("Solar PV rows carry no DFES opening (no fabricated stock position)", sp.dfes_opening_stock.isna().all())
    check("Solar PV benchmark columns are the <=4 kW band reference only",
          set(sp.dfes_scenario.dropna()) == {"HolisticTransition (DFES 2026) <=4 kW rooftop band - reference only"})
    check("Solar PV rows: unit kW, installations of 4 kW or less (comparison_unit); no kWp / DC wording (Review v1.9)",
          set(sp.comparison_unit.dropna()) == {"Installed capacity (kW), installations of 4 kW or less"}
          and not sp.astype(str).apply(lambda c: c.str.contains(r"kWp|\bDC\b", regex=True)).any().any())
    hpl = pd.read_csv(io.BytesIO(files[f"{INT}/hp_actuals_la.csv"]))
    dno_open = set(pd.read_csv(io.BytesIO(files[f"{INT}/hp_actuals_dno.csv"])).dfes_opening_stock.dropna().round(3)) | {49548.0, 14655.0, 18620.0}
    check("Heat Pump LA openings are local (none equals a DNO total, any financial year); unavailable left blank",
          not hpl.dfes_opening_stock.round(3).isin(dno_open).any(), f"blank LAs: {sorted(hpl[hpl.dfes_opening_stock.isna()].LAD22CD.unique())}")
    check("EV Charger rows carry no DFES benchmark", d[d.tech_type == "EV Charger"][["dfes_monthly_benchmark", "dfes_cumulative_benchmark"]].isna().all().all())
    solar_res = solar_qa(files, X, bm, mman, check)
    snap = X["evcSnap"]["dno"]["UKPN Total"]
    check("Public charging units kept separate (locations < devices < EVSEs < connectors)",
          snap["locations"] < snap["devices"] < snap["evses"] < snap["connectors"], str({k: snap[k] for k in ("locations", "devices", "evses", "connectors")}))
    pers = re.compile(r"\b(MPAN|MPAN_Address|Premise Address|Installer Full Name|postal_code|MPAN_Postcode|address_line_1)\b")
    check("No record-level or personal fields embedded", not any(pers.search(files[f].decode("utf-8", "ignore").split("\n")[0]) for f in files),
          "column headers of every embedded file checked")
    check("No external script or stylesheet URLs in the page", not re.search(r'<script[^>]+src=|<link[^>]+href="https?:', page))
    safety = publication_safety(page)
    check("Publication safety (Sentinel PUB-1): every embedded block decoded (each data file, page data, page metadata) carries no absolute "
          "path, username, UKPN e-mail address, MPAN-like 13 / 21-digit number, full UK postcode, internal candidate id (MCSC- / EVCC- / "
          "EVBT- / SMMT- / C1C-) or internal marker; the page code carries no path, username, e-mail, id or marker",
          not safety["hits"] and safety["blocks"] >= 3,
          f"{safety['blocks']} blocks checked; " + ("; ".join(f"{h['where']}: {h['pattern']} x{h['count']} ({h['sample']})" for h in safety["hits"][:8])
                                                     if safety["hits"] else "none found"))
    presentation_qa(page, page_meta, bm, cut, files, html_path, check)
    excl_ = laep_geo_qa(files, X, bm, out_dir, check)
    acc_res = accuracy_qa(files, X, net, check, excluded=excl_, bm=bm)
    acc_res = dict(acc_res, laep_excluded=sorted(excl_ or []))
    res = {"checks": Q, "publication_safety": safety, "fy_2025_26_ukpn": fy_tot, "accuracy": acc_res, "solar_le4": solar_res, "ed3_sensitivity": ed3_res,
           "later_fy_ukpn": {t: {f"FY {y}/{str(y + 1)[2:]}": float(g_.actual_install_count.sum())
                                 for y, g_ in d[(d.tech_type == t) & (d.period >= "2026-04")].assign(y=lambda x: x.period.str[:4].astype(int) - (x.period.str[5:7].astype(int) < 4)).groupby("y")}
                             for t in ("Heat Pump", "Solar PV", "EV Charger")},
           "latest_month_ukpn": {t: {"period": d[(d.tech_type == t) & d.actual_install_count.notna()].period.max(),
                                     "installs": float(d[(d.tech_type == t) & (d.period == d[(d.tech_type == t) & d.actual_install_count.notna()].period.max())].actual_install_count.sum()),
                                     "kw": round(float(d[(d.tech_type == t) & (d.period == d[(d.tech_type == t) & d.actual_install_count.notna()].period.max())].actual_total_kw.sum()), 1)}
                                 for t in ("Heat Pump", "Solar PV", "EV Charger")},
           "fy_dno": fy[fy.tech_type.isin(["Heat Pump", "Solar PV", "EV Charger"])].groupby(["tech_type", "DNO"])[
               ["actual_install_count", "actual_total_kw"]].sum().round(1).reset_index().to_dict("records"),
           "embedded_files": {k: {"bytes": len(v), "sha256": sha(v)} for k, v in files.items()}}
    json.dump(res, open(os.path.join(out_dir, "data_qa_results.json"), "w", encoding="utf-8"), indent=1, default=str)
    return res


def ed3_qa(X, bm, check, files=None):
    """ED3 submitted sensitivities (approved by user 2026-12-15; EV option (a); heat pump UKPN Total = LSOA sum), recomputed from the
    DFES 2026 workbooks, lookups/ed3_sensitivity_factors.csv and the shared lookups with independent loops; compared with the values
    embedded in the page at every geography. Returns per-year UKPN figures and per-licence-area values for the browser runner."""
    import csv
    import openpyxl
    SN = X.get("sens") or {}
    info = (bm.get("long_term_and_sensitivities") or {}).get("ed3_sensitivity") or {}
    years = list(range(2025, 2051))
    shaf = lambda p_: hashlib.sha256(open(p_, "rb").read()).hexdigest()
    fac_p, prov_p = os.path.join(REPO, "lookups", "ed3_sensitivity_factors.csv"), os.path.join(REPO, "lookups", "ed3_sensitivity_factors.provenance.json")
    if not info or not os.path.exists(fac_p):
        check("ED3 sensitivity recorded in the build manifest and factors file present", False)
        return {}
    fac = {}
    with open(fac_p, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            fac.setdefault(r["technology"], {})[int(r["year"])] = (float(r["ukpn_ed3_total"]), float(r["scaling_factor"]))
    prov = json.load(open(prov_p, encoding="utf-8"))
    check("ED3 factors file: HP and BEV_CARS for every year 2025-2050, positive; SHA-256 = the one recorded at build; provenance names the user supply "
          "(2026-12-15) and the EV method (BEV cars scaled so the UKPN total equals the supplied ED3 total)", set(fac) == {"HP", "BEV_CARS"} and all(sorted(v) == years and all(t > 0 and k > 0 for t, k in v.values()) for v in fac.values())
          and shaf(fac_p) == info["factors_file"]["sha256"] and shaf(prov_p) == info["provenance_file"]["sha256"]
          and prov["source"].startswith("supplied by user 2026-12-15") and "scaled so the UKPN total equals the supplied ED3 BEV-cars total" in prov["method"]["BEV_CARS"], info["factors_file"]["sha256"][:16])
    # lookups (UKPN scope: majority licence area EPN / LPN / SPN)
    lsoa = {}
    with open(os.path.join(REPO, "lookups", "LSOA to DNO.csv"), newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if (r.get("Majority Licence area") or "").strip() in ("EPN", "LPN", "SPN"):
                lsoa.setdefault(r["LSOA21CD"].strip(), ((r.get("Majority Licence area") or "").strip(), (r.get("LAD22CD") or "").strip()))
    laep = {}
    with open(os.path.join(REPO, "lookups", "LA-LAEP lookup.csv"), newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if (r.get("ID_CODE") or "").strip():
                laep[r["ID_CODE"].strip()] = (r.get("LAEP") or "").strip()

    def read(path, sheet, params):
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            it = wb[sheet].iter_rows(values_only=True)
            hdr = next(it)
            col = {(str(int(h)) if isinstance(h, (int, float)) else str(h)): i for i, h in reversed(list(enumerate(hdr))) if h is not None}
            out, n_all = {}, 0
            for r in it:
                if not r or all(v is None for v in r):
                    continue
                n_all += 1
                if str(r[col["Scenario World"]] or "").replace(" ", "") == "HolisticTransition" and r[col["Parameter"]] in params:
                    out[(r[col["LSOA21CD"]], params[r[col["Parameter"]]])] = [float(r[col[str(y)]]) for y in years]
        finally:
            wb.close()
        return out, n_all

    src = info["sources"]
    ev_src = (src.get("ev") or {}).get("sheets") or []
    # the EV classes of the dashboard's DFES BEV / PHEV lines, listed here independently (integration_runner/dashboard_integration/anchors.py:116-122)
    ev_want = [("UKPN-electric-car-van-scenarios-LSOA UPDATED.xlsx", "cars", {"BEV Cars": "BEV_CARS", "PHEV Cars": "PHEV_CARS"}),
               ("UKPN-electric-car-van-scenarios-LSOA UPDATED.xlsx", "vans", {"BEV Vans": "BEV_VANS", "PHEV Vans": "PHEV_VANS"}),
               ("UKPN-electric-taxi-phv-scenarios-LSOA UPDATED.xlsx", "Taxi", {"EV Taxis": "BEV_TAXIS"}),
               ("UKPN-electric-taxi-phv-scenarios-LSOA UPDATED.xlsx", "PHV", {"EV PHVs": "BEV_PHVS"}),
               ("UKPN-electric-motorcycle-scenarios-LSOA-w-LAEP UPDATED.xlsx", "motorcycles", {"EV Motorcycles": "BEV_MOTORCYCLES"})]
    ev_path = {s["sheet"]: os.path.join(REPO, *s["workbook"].split("/")) for s in ev_src}
    ok_sha = shaf(src["hp"]["workbook"]) == src["hp"]["sha256"] == bm["hp_dfes_controls"]["source"]["sha256"] \
        and len(ev_src) == len(ev_want) and all(shaf(ev_path[s["sheet"]]) == s["sha256"] for s in ev_src) \
        and [(s["workbook"].split("/")[-1], s["sheet"]) for s in ev_src] == [(w, sh) for w, sh, _ in ev_want]
    check("ED3 sensitivity sources: DFES 2026 heating workbook (the sealed candidate's) and the EV workbooks / sheets of the dashboard's DFES BEV and PHEV lines "
          "(cars, vans, taxis, PHVs, motorcycles) unchanged since the build (SHA-256)", ok_sha,
          f"heating {src['hp']['sha256'][:16]}; " + ", ".join(f"{s['sheet']} {s['sha256'][:12]}" for s in ev_src))
    hp_rows, hp_n = read(src["hp"]["workbook"], "Domestic Heating", {"Domestic heat pump": "Lct_BB005", "Domestic hybrid heat pump": "Lct_BB006"})
    ev_rows, ev_n, ev_scope_n = {}, {}, {}
    for wbn, sheet, params in ev_want:
        rows_, n_ = read(os.path.join(REPO, "dfes", "DFES 2026", wbn), sheet, params)
        ev_rows.update(rows_)
        ev_n[sheet], ev_scope_n[sheet] = n_, len(rows_)
    scope = {}
    for name, rows, n_all in (("hp", hp_rows, hp_n), ("ev", ev_rows, sum(ev_n.values()))):
        ls = {k[0] for k in rows}
        scope[name] = {"workbook_rows": n_all, "rows_selected": len(rows), "source_lsoas": len(ls), "ukpn_lsoas": len(ls & set(lsoa)),
                       "excluded_non_ukpn_lsoas": len(ls - set(lsoa)), "scope_field": "lookups/LSOA to DNO.csv 'Majority Licence area' in EPN / LPN / SPN"}
    check("ED3 sensitivity UKPN scope: rows read, selected (Holistic Transition; heat pumps + hybrids / every EV class), UKPN LSOAs and excluded LSOAs = the build's own counts",
          all(scope["hp"][f] == src["hp"].get(f) for f in ("workbook_rows", "rows_selected"))
          and all(ev_n[s["sheet"]] == s["workbook_rows"] and ev_scope_n[s["sheet"]] == s["rows_selected"] for s in ev_src)
          and all(scope[k]["ukpn_lsoas"] > 0 for k in scope),
          "; ".join(f"{k}: {v['rows_selected']:,} rows, {v['ukpn_lsoas']:,} UKPN LSOAs, {v['excluded_non_ukpn_lsoas']} excluded" for k, v in scope.items()))

    def agg(rows, mult):
        out = {"dno": {}, "la": {}, "laep": {}}
        for (code, key), vals in rows.items():
            if code not in lsoa:
                continue
            dno, la = lsoa[code]
            for lvl, g in (("dno", dno), ("dno", "UKPN Total"), ("la", la), ("laep", laep.get(la, ""))):
                if not g:
                    continue
                for kind in ("dfes", "sens"):
                    acc = out[lvl].setdefault(g, {}).setdefault(kind, {}).setdefault(key, [0.0] * len(years))
                    for i in range(len(years)):
                        acc[i] += vals[i] * (mult[i] if kind == "sens" else 1.0)
        return out
    hp_f = [fac["HP"][y][1] for y in years]
    H = agg(hp_rows, hp_f)
    # EV (extended by the user 2026-12-15): BEV = f_eff x DFES BEV cars + DFES other BEV classes; PHEV = DFES PHEV; cars component kept
    ev_sum = [sum(v[i] for (c, k), v in ev_rows.items() if c in lsoa and k == "BEV_CARS") for i in range(len(years))]
    f_eff = [fac["BEV_CARS"][y][0] / ev_sum[i] for i, y in enumerate(years)]
    E = {"dno": {}, "la": {}, "laep": {}}
    for (code, key), vals in ev_rows.items():
        if code not in lsoa:
            continue
        dno_, la = lsoa[code]
        cls = "BEV" if key.startswith("BEV_") else "PHEV" if key.startswith("PHEV_") else None
        targets = [cls] + (["BEV_CARS"] if key == "BEV_CARS" else [])
        for lvl, g in (("dno", dno_), ("dno", "UKPN Total"), ("la", la), ("laep", laep.get(la, ""))):
            if not g:
                continue
            for kind in ("dfes", "sens"):
                for t in targets:
                    acc = E[lvl].setdefault(g, {}).setdefault(kind, {}).setdefault(t, [0.0] * len(years))
                    for i in range(len(years)):
                        acc[i] += vals[i] * (f_eff[i] if kind == "sens" and key == "BEV_CARS" else 1.0)
    near = lambda a_, b_: a_ is not None and abs(a_ - b_) <= 1e-9 * max(1.0, abs(b_)) + 1e-6
    bad, n = [], 0
    no_series = set(bm.get("hp_no_series_areas", {}).get("la", []))
    for lvl in ("dno", "la", "laep"):
        want = {g: e for g, e in H[lvl].items() if not (lvl == "la" and g in no_series)}
        got = SN.get("hp", {}).get(lvl, {})
        if set(want) != set(got):
            bad.append(f"hp {lvl}: geographies {sorted(set(want) ^ set(got))[:5]}")
        for g, e in want.items():
            for kind in ("dfes", "sens"):
                for bb, vals in e[kind].items():
                    n += 1
                    gv = ((got.get(g) or {}).get(kind) or {}).get(bb) or []
                    if len(gv) != len(years) or not all(near(x, y) for x, y in zip(gv, vals)):
                        bad.append(f"hp {lvl} {g} {kind} {bb}")
        want, got = E[lvl], SN.get("ev", {}).get(lvl, {})
        if set(want) != set(got):
            bad.append(f"ev {lvl}: geographies {sorted(set(want) ^ set(got))[:5]}")
        for g, e in want.items():
            for kind in ("dfes", "sens"):
                if set(((got.get(g) or {}).get(kind) or {})) != {"BEV", "PHEV", "BEV_CARS"}:
                    bad.append(f"ev {lvl} {g} {kind}: series {sorted(((got.get(g) or {}).get(kind) or {}))}")
                for t in ("BEV", "PHEV", "BEV_CARS"):
                    n += 1
                    gv = ((got.get(g) or {}).get(kind) or {}).get(t) or []
                    if len(gv) != len(years) or not all(near(x, y) for x, y in zip(gv, e[kind][t])):
                        bad.append(f"ev {lvl} {g} {kind} {t}")
    check("ED3 sensitivity embedded = independent recalculation at every licence area, UKPN Total (LSOA sum), LA and LAEP: heat pumps = yearly factor x "
          "DFES 2026 Holistic Transition per LSOA, year and type (heat pumps, hybrids); EV BEV = effective factor x DFES BEV cars + DFES BEV vans, taxis, "
          "PHVs and motorcycles per LSOA; PHEV = DFES PHEV cars + vans; original DFES and the cars component alongside",
          not bad and n > 0, f"{n:,} series" + (f"; mismatches {bad[:5]}" if bad else ""))
    check("ED3 heat pump areas without a DFES 2026 series carry no ED3 sensitivity (never zero)", not (no_series & set(SN.get("hp", {}).get("la", {}))), str(sorted(no_series)))
    hp_u = [sum(H["dno"]["UKPN Total"]["sens"][bb][i] for bb in H["dno"]["UKPN Total"]["sens"]) for i in range(len(years))]
    hp_rel = [hp_u[i] / fac["HP"][y][0] - 1 for i, y in enumerate(years)]
    check("ED3 heat pump sensitivity UKPN Total (LSOA sum, heat pumps + hybrids) within 0.1% of the supplied ED3 total every year 2025-2050",
          max(map(abs, hp_rel)) <= 0.001, f"largest difference {max(map(abs, hp_rel)):.5%}")
    U = E["dno"]["UKPN Total"]
    ev_u = list(U["sens"]["BEV_CARS"])
    ev_rel = [ev_u[i] / fac["BEV_CARS"][y][0] - 1 for i, y in enumerate(years)]
    ratio = [f_eff[i] / fac["BEV_CARS"][y][1] for i, y in enumerate(years)]
    check("ED3 EV sensitivity: battery-electric cars component UKPN Total = the supplied ED3 BEV-cars total every year (within 0.001%)", max(map(abs, ev_rel)) <= 1e-5,
          f"largest difference {max(map(abs, ev_rel)):.2e}")
    check("ED3 EV effective factor within 1% of the supplied factor every year (guard against a wrong source); embedded effective and supplied factors = recalculation / file",
          max(abs(r - 1) for r in ratio) <= 0.01 and all(near(a_, b_) for a_, b_ in zip(SN["factors"]["bev_cars_eff"], f_eff))
          and SN["factors"]["bev_cars"] == [fac["BEV_CARS"][y][1] for y in years] and SN["factors"]["hp"] == hp_f
          and SN["totals"]["hp"] == [fac["HP"][y][0] for y in years] and SN["totals"]["bev_cars"] == [fac["BEV_CARS"][y][0] for y in years],
          "f_eff / factor " + ", ".join(f"{y}: {r:.4f}" for y, r in zip(years, ratio) if y in (2025, 2030, 2035, 2050)) + f"; largest deviation {max(abs(r - 1) for r in ratio):.3%}")
    # composition, on the EMBEDDED values at every geography: DFES BEV - S BEV = (1 - f_eff) x DFES cars; S PHEV = DFES PHEV (Total - BEV = PHEV)
    comp, comp_n, emb_ev, exceed = 0.0, 0, SN.get("ev", {}), {}
    for lvl in ("dno", "la", "laep"):
        for g, e in (emb_ev.get(lvl) or {}).items():
            for i in range(len(years)):
                try:
                    comp = max(comp, abs((e["dfes"]["BEV"][i] - e["sens"]["BEV"][i]) - (1 - f_eff[i]) * e["dfes"]["BEV_CARS"][i]),
                               abs((e["sens"]["BEV"][i] + e["sens"]["PHEV"][i]) - e["sens"]["BEV"][i] - e["dfes"]["PHEV"][i]))
                    if e["sens"]["BEV"][i] > e["dfes"]["BEV"][i] + 0.01:
                        exceed.setdefault(years[i], 0)
                        exceed[years[i]] += 1
                except (KeyError, TypeError, IndexError):
                    comp = float("inf")
            comp_n += 1
    check("ED3 EV sensitivity at every licence area, UKPN Total, LA and LAEP (embedded): DFES BEV - sensitivity BEV = (1 - effective factor) x DFES BEV cars "
          "(<= 0.01 vehicles); EV Total sensitivity - BEV sensitivity = DFES PHEV",
          comp <= 0.01 and comp_n > 0, f"{comp_n} geographies; largest difference {comp:.2e}")
    # reported, not a pass / fail check: where the effective factor exceeds 1 the BEV sensitivity is above DFES BEV (by (f_eff - 1) x cars)
    over = {y: {"f_eff": f_eff[years.index(y)], "geographies": n_, "ukpn_excess": U["sens"]["BEV"][years.index(y)] - U["dfes"]["BEV"][years.index(y)]}
            for y, n_ in sorted(exceed.items())}
    # the DFES BEV / PHEV built here = the dashboard's DFES lines: annual 31 March anchors of the embedded monthly forecast files, parsed here
    line_gap, line_bad = 0.0, []
    if files is not None:
        for lvl, gcol in (("dno", "DNO"), ("la", "LAD22CD"), ("laep", "LAEP")):
            f_ = pd.read_csv(io.BytesIO(files[f"{INT}/monthly_forecast_{lvl}.csv"]), dtype=str, keep_default_na=False)
            f_ = f_[(f_.forecast_source == "DFES") & (f_.is_anchor.str.lower() == "true")]
            ref = {}
            for g_, t_, y_, v_ in zip(f_[gcol], f_.EV_Type, f_.source_year.astype(int), pd.to_numeric(f_.value)):
                if y_ in years:
                    ref.setdefault(g_, {}).setdefault(t_, {})[y_] = ref.get(g_, {}).get(t_, {}).get(y_, 0.0) + float(v_)
            if lvl == "dno":
                ref["UKPN Total"] = {t_: {y_: sum(ref[d_][t_][y_] for d_ in ("EPN", "LPN", "SPN")) for y_ in years} for t_ in ("BEV", "PHEV")}
            if set(ref) != set(E[lvl]):
                line_bad.append(f"{lvl}: geographies {sorted(set(ref) ^ set(E[lvl]))[:5]}")
            for g_, e in E[lvl].items():
                for t_ in ("BEV", "PHEV"):
                    for i, y_ in enumerate(years):
                        r_ = (ref.get(g_) or {}).get(t_, {}).get(y_)
                        line_gap = max(line_gap, float("inf") if r_ is None else abs(e["dfes"][t_][i] - r_))
    check("ED3 EV: the DFES BEV (cars + vans + taxis + PHVs + motorcycles) and PHEV (cars + vans) recomputed from the workbooks = the dashboard's DFES BEV / PHEV "
          "lines (31 March anchors of the embedded monthly forecast files) at every licence area, UKPN Total, LA and LAEP, 2025-2050 (<= 0.01)",
          files is not None and not line_bad and line_gap <= 0.01, f"largest difference {line_gap:.2e}" + (f"; {line_bad}" if line_bad else ""))
    mo, (y_, m_) = [], (2026, 3)
    while (y_, m_) <= (2051, 3):
        mo.append(f"{y_}-{m_:02d}")
        y_, m_ = (y_ + 1, 1) if m_ == 12 else (y_, m_ + 1)
    check("ED3 sensitivity years FY 2025/26 to FY 2050/51 and months March 2026 to March 2051 (nothing before 31 March 2026)",
          SN.get("years") == years and SN.get("fy", [None])[0] == "2025/26" and SN["fy"][-1] == "2050/51" and SN.get("months") == mo, f"{len(mo)} months")
    pick = lambda D, area, kind, keys: [sum(D["dno"][area][kind][k][i] for k in keys) for i in range(len(years))]
    dno = {a: {"hp": pick(H, a, "sens", ("Lct_BB005", "Lct_BB006")), "hp_domestic": pick(H, a, "sens", ("Lct_BB005",)), "hp_hybrid": pick(H, a, "sens", ("Lct_BB006",)),
               "hp_dfes": pick(H, a, "dfes", ("Lct_BB005", "Lct_BB006")),
               "ev_bev": pick(E, a, "sens", ("BEV",)), "ev_bev_dfes": pick(E, a, "dfes", ("BEV",)),
               "ev_total": pick(E, a, "sens", ("BEV", "PHEV")), "ev_total_dfes": pick(E, a, "dfes", ("BEV", "PHEV")),
               "bev_cars": pick(E, a, "sens", ("BEV_CARS",)), "bev_cars_dfes": pick(E, a, "dfes", ("BEV_CARS",))}
           for a in ("UKPN Total", "EPN", "LPN", "SPN")}
    return {"years": years, "scope": scope, "dno": dno,
            "hp": {y: {"computed": hp_u[i], "supplied": fac["HP"][y][0], "rel_diff": hp_rel[i], "dfes_lsoa_sum": dno["UKPN Total"]["hp_dfes"][i],
                       "factor": hp_f[i]} for i, y in enumerate(years)},
            "ev": {y: {"dfes_lsoa_sum": ev_sum[i], "supplied_factor": fac["BEV_CARS"][y][1], "f_eff": f_eff[i], "f_eff_over_factor": ratio[i],
                       "computed": ev_u[i], "supplied": fac["BEV_CARS"][y][0], "rel_diff": ev_rel[i],
                       "dfes_bev": U["dfes"]["BEV"][i], "sens_bev": U["sens"]["BEV"][i], "reduction_bev": U["dfes"]["BEV"][i] - U["sens"]["BEV"][i],
                       "dfes_phev": U["dfes"]["PHEV"][i], "dfes_total": U["dfes"]["BEV"][i] + U["dfes"]["PHEV"][i],
                       "sens_total": U["sens"]["BEV"][i] + U["sens"]["PHEV"][i]} for i, y in enumerate(years)},
            "ev_composition_max_abs_diff": comp, "ev_dashboard_line_max_abs_diff": line_gap, "ev_sensitivity_above_dfes_bev": over}


def presentation_qa(page, page_meta, bm, cut, files, html_path, check):
    """Approved presentation change (user 2026-12-14): the page is the viewer edition. Static checks of the packaged HTML (the rendered
    text of every view is checked by the browser test): header title, "Updated <build date, UK>", "Latest data" line recomputed from the
    embedded data, file name, no test banner, and no denylist / jargon term in the static markup (outside scripts and styles, including
    title attributes) or in the viewer wording the page carries in its metadata."""
    import datetime as dt
    import html as H
    from data_manager import review_build as RB
    built = dt.datetime.strptime(bm["built_at"], "%Y-%m-%d %H:%M UTC").replace(tzinfo=dt.timezone.utc)
    uk = RB.uk_date(built)
    evm, smm = json.loads(files[f"{INT}/metadata.json"]), json.loads(files[f"{INT}/smmt_nowcast_manifest.json"])
    shown = smm.get("baseline_period") == evm.get("latest_actual_period")
    latest = RB.latest_data_line(cut, shown)
    def txt(rx):
        m = re.search(rx, page, re.S)
        return H.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""
    h1, upd, lat = txt(r"<h1>(.*?)</h1>"), txt(r'id="lctUpdated">(.*?)</p>'), txt(r'id="lctLatest">(.*?)</p>')
    title = txt(r"<title>(.*?)</title>")
    check(f"Header: title \"{RB.PAGE_TITLE}\", \"Updated {RB.long_date(uk)}\" (UK date of the build), latest-data line recomputed from the embedded data; no test banner",
          h1 == title == RB.PAGE_TITLE and upd == f"Updated {RB.long_date(uk)}" and lat == f"Latest data: {latest}"
          and 'id="reviewBanner"' not in page and "INTERNAL UKPN TEST BUILD" not in page and page_meta.get("header", {}).get("latest") == latest,
          f"{h1} | {upd} | {lat}")
    check("Output file name LCT_Dashboard_<UK build date>.html, as recorded in build_manifest.json",
          os.path.basename(html_path) == RB.output_name(uk) == (bm.get("output") or {}).get("file"), os.path.basename(html_path))
    body = re.sub(r"<script\b.*?</script>|<style\b.*?</style>|<!--.*?-->", " ", page, flags=re.S | re.I)
    attrs = re.findall(r'\b(?:title|placeholder|alt|aria-label)="([^"]*)"', body)
    static = H.unescape(re.sub(r"<[^>]+>", " ", body)) + "\n" + "\n".join(H.unescape(a) for a in attrs)
    hits = RB.deny_hits(static)
    check("Static page text (outside scripts and styles; including title / placeholder attributes) contains no denylist or internal-jargon term",
          not hits, f"{len(static):,} characters checked; " + ("; ".join(f"{t}: …{c}…" for t, c in hits[:6]) if hits else "none found"))

    def strings(o):
        if isinstance(o, str):
            yield o
        elif isinstance(o, dict):
            for v in o.values():
                yield from strings(v)
        elif isinstance(o, list):
            for v in o:
                yield from strings(v)
    viewer = [page_meta.get("text"), page_meta.get("provisional_text"), page_meta.get("header"), (page_meta.get("ev_exclusion") or {}).get("display_note")]
    vhits = RB.deny_hits("\n".join(s for v in viewer for s in strings(v)))
    check("Viewer wording carried in the page metadata (series key, notes, caveats, provisional months, header) contains no denylist or internal-jargon term; "
          "the page metadata carries no build ids, seals or method version",
          not vhits and not any(k in page_meta for k in ("rows", "vintage_line", "version")),
          "; ".join(f"{t}: …{c}…" for t, c in vhits[:6]) if vhits else "none found")
    # the viewer wording carries the same per-area values as the technical caveats embedded with the accuracy data
    X = json.loads(re.search(r"const __REVIEW_X = (\{.*?\});\n", page, re.S).group(1))
    val = lambda s: (re.search(r"\(([^()]*)\); where", s or "") or [None, None])[1]
    T = page_meta.get("text") or {}
    rows = [r for r in X["acc"]["overview"]["ev"]["rows"] if r.get("ev_caveat")]
    bad = [r["laep"] for r in rows if val(r["ev_caveat"]) is None or val(r["ev_caveat"]) != val((T.get("laep_ev_caveat") or {}).get(r["laep"]))]
    uk_ok = val(X["acc"]["constants"]["ev_variance_caveat"]) is not None and val(X["acc"]["constants"]["ev_variance_caveat"]) == val(T.get("ev_variance_caveat"))
    check("Viewer EV caveats carry the same DfT − DFES values at 31 March 2025 as the embedded technical caveats (UKPN Total and every EV LAEP row)",
          uk_ok and rows and not bad, f"UKPN Total ({val(T.get('ev_variance_caveat'))}); {len(rows)} LAEP rows" + (f"; mismatched {bad[:4]}" if bad else ""))


def solar_qa(files, X, bm, mman, check, repo=REPO):
    """Review v1.9.1 (Review v1.9 approved by user 2026-12-10; fallback b approved by user 2026-12-14), recomputed here WITHOUT
    data_manager.mcs.connection: the embedded Solar PV series =
    MCS <= 4 kW (read from the registered MCS sources' record files) + LCT additions <= 4 kW (the candidate's LCT solar rows - UKPN,
    valid date, candidate month - re-checked against the raw LCT Register row: status, MCS_IMPORT, MPAN, Generation_Rating x Unit)
    with the MPAN set rebuilt from the MCS record files (UKPN Solar PV, every registered month, any size) and fallback b recomputed from
    the MCS record files (postcode, date, kW) and the candidate's located LCT postcode and date. Returns figures for the report."""
    from data_manager import lct_register as LR
    from data_manager.mcs.store import Store
    cdir = os.path.join(repo, "lct_sources", "candidates", bm["mcs_candidate"]["id"])
    st = Store(root=os.path.join(repo, "lct_sources"))
    act = st.active()
    srcs = sorted(s["sha256"] for s in act)
    check("Solar QA: the registered MCS sources are exactly the sealed candidate's sources",
          srcs == sorted(s["sha256"] for s in mman["inputs"]["sources"]), f"{len(srcs)} sources")
    use = ["row", "technology", "date", "period", "date_status", "postcode", "scope_status", "dno", "capacity_kw", "mpan", "mpan_status",
           "duplicate_of_row"]
    mr = pd.concat([pd.read_csv(st.records_path(s["source_id"]), dtype=str, keep_default_na=False, usecols=use).pipe(
        lambda r, s=s: r[r.period.isin(s["classification"]["months"]) & (r.technology == "Solar PV")]).assign(
        rid=lambda r, s=s: s["sha256"][:12] + ":" + r.row.astype(str)) for s in act], ignore_index=True)
    mpans = set(mr.mpan[mr.scope_status.isin(["UKPN", "UKPN_GEOGRAPHY_INCOMPLETE"]) & (mr.mpan_status == "VALID") & mr.mpan.str.fullmatch(r"\d{13}")])
    m = mr[(mr.scope_status == "UKPN") & (mr.date_status == "VALID") & mr.period.isin(mman["months"]) & (mr.duplicate_of_row == "")].copy()
    m["kw"] = pd.to_numeric(m.capacity_kw, errors="coerce").round(6)
    m_le4 = m[(m.kw > 0) & (m.kw <= 4.0)]
    # ---- LCT: candidate rows (scope / date / month as located by the candidate) + raw register fields
    rec = pd.read_csv(os.path.join(cdir, "solar_le4_records.csv"), dtype={"mpan": str, "record_id": str}, keep_default_na=False, low_memory=False)
    lr = rec[rec.source == "LCT"].copy()
    lp = mman["lct_register"]["path"]
    check("Solar QA: the LCT Register file is the one the sealed candidate used (SHA-256)",
          hashlib.sha256(open(lp, "rb").read()).hexdigest() == mman["lct_register"]["sha256"], os.path.basename(lp))
    want = set(lr.record_id)
    raw = pd.concat([ch[ch.Key.isin(want)] for ch in LR.read(lp, ["Key", "MPAN", "Status", "Generation_Rating", "Unit", "Initiate_Request"])],
                    ignore_index=True).drop_duplicates("Key").set_index("Key")
    check("Solar QA: every LCT solar row of the candidate found in the raw LCT Register", len(raw) == len(want), f"{len(raw):,} of {len(want):,}")
    lr["raw_status"] = lr.record_id.map(raw.Status.str.strip().str.lower())
    lr["raw_mcs_import"] = lr.record_id.map(raw.Initiate_Request.str.strip() == "MCS_Import").fillna(False).astype(bool)
    mp = raw.MPAN.str.strip().str.replace(r"\.0$", "", regex=True)
    lr["raw_mpan"] = lr.record_id.map(mp.where(mp.str.fullmatch(r"\d{13}"), ""))
    f = raw.Unit.str.strip().str.lower().map({"kw": 1.0, "kwp": 1.0, "mw": 1000.0, "w": 0.001})
    lr["raw_kw"] = lr.record_id.map((pd.to_numeric(raw.Generation_Rating.str.strip().str.replace(",", ""), errors="coerce") * f).round(6))
    per = pd.read_csv(os.path.join(cdir, "periods.csv"), keep_default_na=False)
    fb_months = set(per.period[(per.status == "PROVISIONAL") & per["flags"].str.contains("MCS_MPAN_UNUSABLE")])
    cut = mman["lct_register"].get("vintage_cutoff") or ""
    covered = {p for p in mman["months"] if cut and (pd.Period(p, "M").end_time.strftime("%Y-%m-%d") <= cut)}
    pool = (lr.raw_status == "connected") & ~lr.raw_mcs_import
    dup_mpan = pool & (lr.raw_mpan != "") & lr.raw_mpan.isin(mpans)
    # ---- fallback b (approved by user 2026-12-14), recomputed independently: MCS solar records with an unusable MPAN (not VALID, or dated
    # in a PROVISIONAL MCS_MPAN_UNUSABLE month; UKPN scopes, valid date, not an exact duplicate row; a valid MPAN that removed an LCT
    # record by MPAN is not used again) x LCT records of the pool not removed by MPAN: same non-blank postcode, dates <= 183 days apart,
    # LCT / MCS kW ratio within 0.5-2.0 when both are known (> 0); one-to-one, closest date, then closest kW, then LCT Key, then MCS id
    mu = mr[mr.scope_status.isin(["UKPN", "UKPN_GEOGRAPHY_INCOMPLETE"]) & (mr.date_status == "VALID") & (mr.duplicate_of_row == "")
            & ((mr.mpan_status != "VALID") | mr.period.isin(fb_months))]
    mu = mu[~((mu.mpan_status == "VALID") & mu.mpan.isin(set(lr.raw_mpan[dup_mpan])))]
    cand_l = lr[pool & ~dup_mpan & (lr.postcode != "")][["record_id", "date", "postcode", "raw_kw"]]
    pr = cand_l.merge(mu[mu.postcode != ""][["rid", "date", "postcode", "capacity_kw"]], on="postcode", suffixes=("_l", "_m"))
    pr["gap"] = (pd.to_datetime(pr.date_l) - pd.to_datetime(pr.date_m)).dt.days.abs()
    pr["kl"] = pr.raw_kw.where(pr.raw_kw > 0)
    pr["km"] = pd.to_numeric(pr.capacity_kw, errors="coerce").pipe(lambda k: k.where(k > 0))
    ratio = pr.kl / pr.km
    pr = pr[(pr.gap <= 183) & (ratio.isna() | ((ratio >= 0.5) & (ratio <= 2.0)))]
    pr = pr.assign(kd=(pr.kl - pr.km).abs().round(6).fillna(float("inf"))).sort_values(["gap", "kd", "record_id", "rid"], kind="mergesort")
    took_l, took_m, fb_pair = set(), set(), {}
    for l_, m_ in zip(pr.record_id, pr.rid):
        if l_ not in took_l and m_ not in took_m:
            took_l.add(l_); took_m.add(m_); fb_pair[l_] = m_
    dup_fb = pool & ~dup_mpan & lr.record_id.isin(set(fb_pair))
    got_fb = lr.exclusion_reason == "LCT_FALLBACK_POLICY_B_DUPLICATE"
    same_partner = all(fb_pair.get(k) == v for k, v in zip(lr.record_id[got_fb], lr.fallback_partner[got_fb]))
    check("Solar QA: fallback b (approved by user 2026-12-14) recomputed independently - POSSIBLE match (postcode, <= 183 days, kW ratio "
          "0.5-2.0 when known) to an MCS solar record with an unusable MPAN, one-to-one - removes the same LCT records with the same MCS partners",
          bool((dup_fb == got_fb).all()) and same_partner,
          f"{int(dup_fb.sum()):,} recomputed, {int(got_fb.sum()):,} in the candidate, {int((dup_fb != got_fb).sum())} differ; "
          f"{len(mu):,} MCS solar records with unusable MPANs; partners identical: {same_partner}")
    add = pool & ~dup_mpan & ~dup_fb
    exp = add & (lr.raw_kw > 0) & (lr.raw_kw <= 4.0) & lr.period.isin(covered)
    got = lr.solar_series == "SOLAR_LCT_ADDITIONS_LE4"
    check("Solar QA: LCT additions <= 4 kW recomputed from the raw register (Connected, not MCS_IMPORT, MPAN not in the MCS solar MPAN set, "
          "fallback b for MCS solar records with unusable MPANs, 0 < Generation_Rating x unit <= 4 kW) = the candidate's, record by record",
          bool((exp == got).all()), f"{int(exp.sum()):,} expected, {int(got.sum()):,} in the candidate, {int((exp != got).sum())} differ")
    shared = lr[got & (lr.raw_mpan != "") & lr.raw_mpan.isin(mpans)]
    check("Solar QA: no counted LCT addition shares a valid MPAN with any MCS solar record (any registered month, any size; fallback months included)",
          shared.empty, f"{len(mpans):,} MCS solar MPANs; fallback months {sorted(fb_months)}; {len(shared)} shared")
    check("Solar QA: no MCS_IMPORT or non-Connected LCT row counted", not (got & (lr.raw_mcs_import | (lr.raw_status != "connected"))).any())
    # ---- embedded series = independent MCS <= 4 kW + LCT additions <= 4 kW, every embedded month and DNO; composition (hover) the same
    d = pd.read_csv(io.BytesIO(files["project/output_processed/dashboard_comparison_dno_monthly.csv"]), low_memory=False)
    e = d[d.tech_type == "Solar PV"].groupby(["period", "DNO"])[["actual_install_count", "actual_total_kw"]].sum()
    mi = m_le4.groupby(["period", "dno"]).agg(n=("row", "size"), kw=("kw", "sum"))
    la = lr[exp].groupby(["period", "dno"]).agg(n=("record_id", "size"), kw=("raw_kw", "sum"))
    mi.index.names = la.index.names = e.index.names
    mi, la = mi.reindex(e.index, fill_value=0), la.reindex(e.index, fill_value=0)
    outside = sorted(set(m_le4.period[m_le4.period >= e.index.get_level_values(0).min()]) - set(e.index.get_level_values(0)))
    ok_tot = (e.actual_install_count == mi.n + la.n).all() and ((e.actual_total_kw - mi.kw - la.kw).abs() < 1e-3).all() and not outside
    check("Solar QA: embedded Solar PV (every month x DNO) = MCS <= 4 kW + LCT additions <= 4 kW, installations and kW, recomputed independently",
          bool(ok_tot), f"{len(e)} month x DNO rows; max kW difference {float((e.actual_total_kw - mi.kw - la.kw).abs().max()):.2e}")
    comp = X["solar"]["dno"]
    ok_c = all(abs((comp.get(g, {}).get(p) or {}).get(k, 0) - v) < 1e-3 for (p, g), v in mi.n.items() for k in ("mcs_n",)) and \
        all(abs((comp.get(g, {}).get(p) or {}).get("lct_n", 0) - v) < 1e-3 for (p, g), v in la.n.items()) and \
        all(abs((comp.get(g, {}).get(p) or {}).get("mcs_kw", 0) - v) < 1e-2 for (p, g), v in mi.kw.items()) and \
        all(abs((comp.get(g, {}).get(p) or {}).get("lct_kw", 0) - v) < 1e-2 for (p, g), v in la.kw.items())
    check("Solar QA: embedded MCS / LCT composition (hover and KPI cards) = the independent recomputation, every month and DNO", ok_c)
    # ---- exclusions, recomputed (all candidate months and FY 2025/26)
    def excl(lo, hi):
        mm = m[(m.period >= lo) & (m.period <= hi)]
        ll = lr[add & (lr.period >= lo) & (lr.period <= hi)]
        return {"mcs_above_4kw": int((mm.kw > 4.0).sum()), "mcs_capacity_unknown": int((~(mm.kw > 0)).sum()),
                "lct_above_4kw": int((ll.raw_kw > 4.0).sum()), "lct_capacity_unknown": int((~(ll.raw_kw > 0)).sum()),
                "lct_mpan_duplicates": int((dup_mpan & (lr.period >= lo) & (lr.period <= hi)).sum()),
                "lct_fallback_duplicates": int((dup_fb & (lr.period >= lo) & (lr.period <= hi)).sum())}
    ex_all, ex_fy = excl("0000", "9999"), excl("2025-04", "2026-03")
    cx = mman["solar_series"]["summary"]["all_months"]["excluded"]
    want_ex = {"mcs_above_4kw": "MCS_ABOVE_4KW", "mcs_capacity_unknown": "MCS_CAPACITY_UNKNOWN", "lct_above_4kw": "LCT_ABOVE_4KW",
               "lct_capacity_unknown": "LCT_CAPACITY_UNKNOWN", "lct_mpan_duplicates": "LCT_MCS_MPAN_DUPLICATE",
               "lct_fallback_duplicates": "LCT_FALLBACK_POLICY_B_DUPLICATE"}
    check("Solar QA: excluded counts (above 4 kW, unknown capacity, MPAN and fallback duplicates; all months) recomputed = the candidate's",
          all(ex_all[k] == int(cx.get(v, 0)) for k, v in want_ex.items()), json.dumps(ex_all))
    fy = lambda x: x[(x.index.get_level_values(0) >= "2025-04") & (x.index.get_level_values(0) <= "2026-03")]
    later = lambda x: x[(x.index.get_level_values(0) >= "2026-04") & (x.index.get_level_values(0) <= "2027-03")]
    by = lambda x, c: {**{dno: round(float(v), 3) for dno, v in x.groupby(level=1)[c].sum().items()}, "UKPN": round(float(x[c].sum()), 3)}
    # LCT records removed as MCS duplicates that would otherwise have been counted (<= 4 kW, month covered by the LCT vintage), and all sizes
    would = (lr.raw_kw > 0) & (lr.raw_kw <= 4.0) & lr.period.isin(covered)
    rm = pd.DataFrame({"mpan": dup_mpan & would, "fallback": dup_fb & would, "mpan_all": dup_mpan, "fallback_all": dup_fb,
                       "period": lr.period, "dno": lr.dno}).groupby(["period", "dno"])[["mpan", "fallback", "mpan_all", "fallback_all"]].sum()
    rm = rm.reindex(e.index.union(rm.index), fill_value=0)
    rm.index.names = e.index.names
    rem = lambda x: {c: by(x, c) for c in ("mpan", "fallback", "mpan_all", "fallback_all")}
    fbm_ = lr.period.isin(fb_months)
    fb_by_month = {p: {"in_fallback_month": p in fb_months, "removed_by_fallback": int(n),
                       "removed_by_fallback_le4_counted_month": int((dup_fb & would & (lr.period == p)).sum())}
                   for p, n in lr[dup_fb].period.value_counts().sort_index().items()}
    return {"fallback_months": sorted(fb_months), "mcs_solar_mpans": len(mpans), "mcs_unusable_mpan_records": len(mu),
            "excluded_all_months": ex_all, "excluded_fy_2025_26": ex_fy,
            "fy_2025_26": {"mcs_installs": by(fy(mi), "n"), "mcs_kw": by(fy(mi), "kw"), "lct_installs": by(fy(la), "n"), "lct_kw": by(fy(la), "kw"),
                           "lct_removed": rem(fy(rm))},
            "fy_2026_27_to_date": {"mcs_installs": by(later(mi), "n"), "mcs_kw": by(later(mi), "kw"), "lct_installs": by(later(la), "n"),
                                   "lct_kw": by(later(la), "kw"), "lct_removed": rem(later(rm)), "to": str(e.index.get_level_values(0).max())},
            "lct_removed_by_fallback_by_lct_month": fb_by_month,
            "lct_removed_by_fallback_in_vs_outside_fallback_months": {"in": int((dup_fb & fbm_).sum()), "outside": int((dup_fb & ~fbm_).sum()),
                                                                      "in_le4": int((dup_fb & would & fbm_).sum()),
                                                                      "outside_le4": int((dup_fb & would & ~fbm_).sum())},
            "lct_additions_in_fallback_months_fy": int((exp & lr.period.isin(fb_months) & (lr.period >= "2025-04") & (lr.period <= "2026-03")).sum())}


def accuracy_qa(files, X, net, check, repo=REPO, excluded=None, bm=None):
    """v1.7 (approved 2026-12-08): the page's accuracy cards and LAEP overview (__REVIEW_X.acc) recomputed here from the embedded files with
    independent code (data_manager.review_accuracy is not imported). net = the workbook's network-level heat pump totals read above.
    Returns the recomputed network and LAEP tables (used by the browser runner and the docs)."""
    A = X.get("acc")
    check("v1.7 accuracy figures embedded (__REVIEW_X.acc)", bool(A))
    if not A:
        return {}
    T0, TM = "2025-03", "2026-03"
    C = A["constants"]
    check("Accuracy constants: t0 31 March 2025, main date 31 March 2026, RAG green <= 10% / amber <= 25% / red > 25% labelled provisional, equal within 0.05 pp",
          C["t0"] == T0 and C["t_main"] == TM and C["rag"]["green"] == 10 and C["rag"]["amber"] == 25 and "provisional" in C["rag"]["label"] and C["equal_tol_pp"] == 0.05,
          f"EV dates {C['ev_dates']}, HP dates {C['hp_dates']}")
    # v1.10 (approved 2026-12-17): EV headline date = the latest C1 quarter of the embedded actuals; heat pumps stay at 31 March 2026
    ev_last = max(pd.read_csv(io.BytesIO(files[f"{INT}/ev_actuals_dno.csv"]), dtype={"period": str}).period)
    TE = C.get("ev_t")
    check("v1.10: EV headline date = the latest DfT (C1) quarter of the embedded actuals (forecasts interpolated between 31 March anchors); heat pumps: see the next check",
          TE == max(ev_last, TM) and C.get("ev_dates", [])[-1] == TE and C.get("ev_t_interpolated") == (TE[5:7] != "03"),
          f"EV {TE} (embedded actuals to {ev_last}); interpolation check {C.get('ev_interp_check')}")

    def _mend(p):
        import calendar
        import datetime as _dt
        y, m = int(p[:4]), int(p[5:7])
        return _dt.date(y, m, calendar.monthrange(y, m)[1])

    def interp(get, T):          # independent: straight line between the bracketing 31 March anchors, elapsed days to the month end
        y0 = int(T[:4]) if int(T[5:7]) > 3 else int(T[:4]) - 1
        p0, p1 = f"{y0}-03", f"{y0 + 1}-03"
        if T[5:7] == "03":
            return get(T)
        v0, v1 = get(p0), get(p1)
        if v0 is None or v1 is None:
            return None
        return v0 + (v1 - v0) * (_mend(T) - _mend(p0)).days / (_mend(p1) - _mend(p0)).days
    ser = ("dfes", "ht", "htb")
    rag = lambda p: "green" if abs(p) <= 10 else "amber" if abs(p) <= 25 else "red"
    eff = lambda a, b: "unavailable" if a is None or b is None else ("closer" if abs(a) - abs(b) < -0.05 else "further" if abs(a) - abs(b) > 0.05 else "equal")
    near = lambda a, b: a is not None and b is not None and abs(a - b) <= 1e-6 * max(1.0, abs(b))

    def expected(act, base, fc):
        out = {}
        for s in ser:
            f = fc.get(s)
            out[s] = None if act is None or f is None or f == 0 else {"forecast": f, "variance": act - f, "pct": (act - f) / f * 100, "rag": rag((act - f) / f * 100)}
        have = [s for s in ser if out[s]]
        low = min((abs(out[s]["pct"]) for s in have), default=None)
        tied = [s for s in have if abs(out[s]["pct"]) - low <= 0.05]
        best = tied[0] if tied else None
        p = lambda s: out[s]["pct"] if out[s] else None
        return {"actual": act, "series": out, "forecasts": fc, "closest": best, "closest_tied": tied, "laep_effect": eff(p("ht"), p("htb")), "tresp_effect": eff(p("dfes"), p("ht"))}

    def same(got, want):
        if got is None or (want["actual"] is not None and not near(got.get("actual"), want["actual"])):
            return False
        for s in ser:
            g, w = (got.get("series") or {}).get(s), want["series"][s]
            if (g is None) != (w is None) or (w and not (near(g["forecast"], w["forecast"]) and near(g["pct"], w["pct"]) and g["rag"] == w["rag"])):
                return False
        return got.get("closest") == want["closest"] and list(got.get("closest_tied") or []) == want["closest_tied"] \
            and got.get("laep_effect") == want["laep_effect"] and got.get("tresp_effect") == want["tresp_effect"]

    geo = {"dno": "DNO", "la": "LAD22CD", "laep": "LAEP"}
    CMP = comparable_qa(files, A, bm, check, repo) if bm else {}
    # ---- EV: C1 (buses / HGVs excluded) and DFES / NESO monthly forecasts, straight from the embedded CSVs
    ev_types = {"Total": ["BEV", "PHEV"], "BEV": ["BEV"], "PHEV": ["PHEV"]}
    ev_dates = C["ev_dates"]
    nob = lambda v: v is None or pd.isna(v) or float(v) == 0.0       # v1.8.1 (F1): a missing OR zero DFES 31 March 2025 value is no baseline
    want_ev, bad, n, nb_ev, offs = {}, [], 0, [], {}
    for lvl, gc in geo.items():
        a = pd.read_csv(io.BytesIO(files[f"{INT}/ev_actuals_{lvl}.csv"]), dtype={gc: str, "period": str})
        a["v"] = pd.to_numeric(a["install_count" if lvl == "dno" else "value"])
        f = pd.read_csv(io.BytesIO(files[f"{INT}/monthly_forecast_{lvl}.csv"]), dtype={gc: str, "period": str}, low_memory=False)
        anch = sorted({f"{int(T[:4]) - (int(T[5:7]) <= 3)}-03" for T in ev_dates} | {f"{int(T[:4]) - (int(T[5:7]) <= 3) + 1}-03" for T in ev_dates})
        f = f[f.period.isin([T0] + ev_dates + anch)].copy()
        f["s"] = f.forecast_source.map({"DFES": "dfes"}).fillna(f.forecast_scenario.map({"HolisticTransition": "ht", "HolisticTransitionBasic": "htb"}))
        f.loc[f.forecast_source == "DFES", "s"] = "dfes"
        f["v"] = pd.to_numeric(f.value)
        groups = [(g, a[a[gc] == g], f[f[gc] == g]) for g in sorted(a[gc].unique())]
        if lvl == "dno":
            groups.append(("UKPN Total", a, f))
        for g, ag, fg in groups:
            for ty, types in ev_types.items():
                aa = ag[ag.EV_Type.isin(types)].groupby("period").v.sum().to_dict()
                ff = fg[fg.EV_Type.isin(types)].groupby(["s", "period"]).v.sum().to_dict()
                if lvl == "laep" and str(g) in CMP.get("ev", {}):      # user decision 2026-12-17 (A): only the LSOAs with DFES, HT and HTB data
                    aa, ff = CMP["ev"][str(g)](types)
                d0, a0 = ff.get(("dfes", T0)), aa.get(T0)
                got = (((A["ev"].get(lvl) or {}).get(str(g)) or {}).get(ty)) or {}
                if nob(d0):                                      # no (or zero) DFES 31 March 2025: no comparison, never zero
                    nb_ev.append((lvl, g, ty, "missing" if d0 is None else "zero"))
                    if got.get("status") != "no_dfes_baseline" or got.get("at") or got.get("baseline") != ("missing" if d0 is None else "zero") \
                            or got.get("c1_minus_dfes0") is not None:
                        bad.append((lvl, g, ty, "baseline"))
                    continue
                c1d = None if a0 is None else a0 - d0            # C1 - DFES at 31 March 2025 (reported only; v1.8.1 F2 sign)
                if not (c1d is None and got.get("c1_minus_dfes0") is None) and not near(got.get("c1_minus_dfes0"), c1d):
                    bad.append((lvl, g, ty, "c1_minus_dfes0"))
                offs.setdefault(lvl, {}).setdefault(str(g), {})[ty] = c1d
                for T in ev_dates:
                    if T not in aa:
                        continue
                    n += 1
                    fT = {s: interp(lambda p, s=s: ff.get((s, p)), T) for s in ser}
                    for s in ser:            # v1.10: the interpolated value equals the forecast file's own monthly row (same rule)
                        if T[5:7] != "03" and fT[s] is not None and ff.get((s, T)) is not None and not near(fT[s], ff[(s, T)]):
                            bad.append((lvl, g, ty, T, s, "interpolation"))
                    fc = {"dfes": fT["dfes"], "ht": d0 + fT["ht"] - ff[("ht", T0)] if ("ht", T0) in ff and fT["ht"] is not None else None,
                          "htb": d0 + fT["htb"] - ff[("htb", T0)] if ("htb", T0) in ff and fT["htb"] is not None else None}
                    w = expected(aa[T], d0, fc)                  # v1.8 option B: the published C1 value, no offset
                    want_ev.setdefault(lvl, {}).setdefault(str(g), {}).setdefault(ty, {})[T] = w
                    if not same((got.get("at") or {}).get(T), w) or not near(got.get("dfes0"), d0):
                        bad.append((lvl, g, ty, T))
    check("EV accuracy = independent recalculation for every Network / LA / LAEP geography, EV Type and date (v1.8 option B): actual = the "
          "published C1 value (excl. buses / HGVs; no offset), HT / HTB = DFES(31 Mar 2025) + own growth, DFES as published; C1 - DFES "
          "at 31 March 2025 reported; % variance, RAG, closest, LAEP and tRESP effects; no DFES 31 March 2025 value, or a value of zero "
          "(v1.8.1 F1) -> no comparison",
          not bad and n > 0, f"{n:,} geography x type x date entries; no DFES baseline: {len(nb_ev)} "
          f"(zero: {sorted(f'{l}:{g}:{t}' for l, g, t, w in nb_ev if w == 'zero')}; missing: {sum(1 for x in nb_ev if x[3] == 'missing')})"
          + (f"; mismatches {bad[:4]}" if bad else ""))
    uk_off = offs.get("dno", {}).get("UKPN Total", {}).get("Total")
    sg_ = lambda v: f"{'+' if round(v) > 0 else chr(0x2212) if round(v) < 0 else ''}{abs(round(v)):,}"
    cav_ = lambda v, where: ("EV variance includes the C1 \u2212 DFES difference at 31 March 2025 ("
                             + (f"{where} {sg_(v)}" if v is not None else f"{where}: not available")
                             + "); where positive, forecasts look closer to actuals than a pure growth comparison; where negative, further.")
    want_cav = cav_(uk_off, "UKPN Total")
    lp_cav_bad = [r["laep"] for r in A["overview"]["ev"]["rows"]
                  if (r.get("ev_caveat") or None) != (None if "Total" not in offs.get("laep", {}).get(r["laep"], {}) else cav_(offs["laep"][r["laep"]]["Total"], r["laep"]))
                  or not ((r.get("c1_minus_dfes0") is None and offs.get("laep", {}).get(r["laep"], {}).get("Total") is None)
                          or near(r.get("c1_minus_dfes0"), offs.get("laep", {}).get(r["laep"], {}).get("Total")))]
    check("EV notes (v1.8.1 F2 / F3): approved wording embedded (first-quarter change includes the C1 \u2212 DFES difference, signed); LAEP-overview "
          "variance caveat carries the recomputed UKPN Total C1 \u2212 DFES value and every EV LAEP row its own value and caveat",
          C.get("ev_actual_basis") == "published" and C.get("ev_note", "").startswith("EV actuals are the published DfT/C1 stock (excl. buses/HGVs).")
          and "{c1_minus_dfes} at this geography" in C.get("ev_note", "") and "C1 \u2212 DFES" in C.get("ev_growth_note", "")
          and C.get("ev_variance_caveat") == want_cav and near(C.get("ukpn_ev_c1_minus_dfes0"), uk_off) and not lp_cav_bad
          and "DFES\u2013C1" not in json.dumps(C, ensure_ascii=False),
          (f"UKPN Total C1 \u2212 DFES {sg_(uk_off)}; network " + ", ".join(f"{g} {sg_(offs['dno'][g]['Total'])}" for g in ("EPN", "LPN", "SPN")
                                                                         if offs.get("dno", {}).get(g, {}).get("Total") is not None)
           if uk_off is not None else "no UKPN value") + (f"; LAEP rows wrong: {lp_cav_bad[:4]}" if lp_cav_bad else ""))
    # ---- Heat Pump (user decision 2026-12-17, D): actual = DFES 31 March 2025 opening of the actuals + installations April 2025 to the date, at
    # 31 March 2026 and at the latest actual month TH (forecasts interpolated to that month end, day-based); UKPN Total DFES = workbook network level
    hp_types = {"Total": ["Lct_BB005", "Lct_BB006"], "Domestic": ["Lct_BB005"], "Hybrid": ["Lct_BB006"]}
    hp_last = max(pd.read_csv(io.BytesIO(files[f"{INT}/hp_actuals_dno.csv"]), dtype={"period": str}).dropna(subset=["actual_install_count"]).period)
    TH = C.get("hp_t")
    check("v1.10 (D): heat pump headline date = the latest actual month of the embedded installations (forecasts interpolated between 31 March anchors)",
          TH == max(hp_last, TM) and C.get("hp_dates", [])[-1] == TH, f"heat pumps {TH} (embedded actuals to {hp_last}); interpolation vs the 12-step file rows {C.get('hp_interp_check')}")
    hp_dates = [TM] + ([TH] if TH and TH != TM else [])
    hp_anch = sorted({T0, TM} | set(hp_dates) | {f"{int(T[:4]) - (int(T[5:7]) <= 3)}-03" for T in hp_dates} | {f"{int(T[:4]) - (int(T[5:7]) <= 3) + 1}-03" for T in hp_dates})
    months_to = lambda T: [f"{y}-{m:02d}" for y in range(2025, int(T[:4]) + 1) for m in range(1, 13) if "2025-04" <= f"{y}-{m:02d}" <= T]
    want_hp, bad, n, nb = {}, [], 0, []
    for lvl, gc in geo.items():
        a = pd.read_csv(io.BytesIO(files[f"{INT}/hp_actuals_{lvl}.csv"]), dtype={gc: str, "period": str})
        f = pd.read_csv(io.BytesIO(files[f"{INT}/hp_monthly_forecast_{lvl}.csv"]), dtype={gc: str, "period": str}, low_memory=False)
        f = f[f.period.isin(hp_anch)].copy()
        f["s"] = "dfes"
        f.loc[f.forecast_scenario == "HolisticTransition", "s"] = f.loc[f.forecast_scenario == "HolisticTransition", "forecast_source"].map({"DFES": "dfes", "NESO": "ht"})
        f.loc[f.forecast_scenario == "HolisticTransitionBasic", "s"] = "htb"
        f["v"] = pd.to_numeric(f.value)
        groups = [(g, a[a[gc] == g], f[f[gc] == g]) for g in sorted(set(a[gc].unique()) | set(f[gc].unique()))]
        if lvl == "dno":
            groups.append(("UKPN Total", a, f))
        for g, ag, fg in groups:
            fy = ag[(ag.period >= "2025-04") & (ag.period <= TM)]
            op = fy.dfes_opening_stock.dropna()
            inst_m = ag[ag.period >= "2025-04"].groupby("period").actual_install_count.sum()
            for ty, bbs in hp_types.items():
                ff = fg[fg.building_block_id.isin(bbs)].groupby(["s", "period"]).v.sum().to_dict()
                hp_c = CMP.get("hp", {}).get(str(g)) if lvl == "laep" else None
                if hp_c:                                                   # user decision 2026-12-17 (A): only the LSOAs with forecast data
                    ff = hp_c["ff"](bbs)
                if g == "UKPN Total":
                    for p_ in hp_anch:
                        if p_[5:7] == "03":
                            ff[("dfes", p_)] = sum(net[b][int(p_[:4]) - 1] for b in bbs)
                d0 = ff.get(("dfes", T0)) if fg[fg.building_block_id.isin(bbs) & (fg.s == "dfes")].shape[0] or g == "UKPN Total" else None
                got = (((A["hp"].get(lvl) or {}).get(str(g)) or {}).get(ty)) or {}
                opening = (net["Lct_BB005"][2024] + net["Lct_BB006"][2024]) if g == "UKPN Total" else (float(op.iloc[0]) if len(op) else None)
                im = inst_m
                if hp_c:
                    opening, im = hp_c["opening"], hp_c["inst"]
                why = "missing" if d0 is None else "zero" if float(d0) == 0.0 else None
                if why is None and ty == "Total" and nob(opening):          # v1.8.1 (F1): zero / missing DFES opening in the actuals
                    why = "missing" if opening is None else "zero"
                if why:                                                    # v1.8.1 (F1): missing OR zero DFES 31 March 2025 -> no baseline
                    nb.append((lvl, g, ty, why))
                    if got.get("status") != "no_dfes_baseline" or got.get("at") or got.get("baseline") != why:
                        bad.append((lvl, g, ty, "baseline"))
                    continue
                for T in hp_dates:
                    fT = {s_: interp(lambda p_, s_=s_: ff.get((s_, p_)), T) for s_ in ser}
                    fc = {"dfes": fT["dfes"], "ht": d0 + fT["ht"] - ff[("ht", T0)] if ("ht", T0) in ff and fT["ht"] is not None else None,
                          "htb": d0 + fT["htb"] - ff[("htb", T0)] if ("htb", T0) in ff and fT["htb"] is not None else None}
                    n += 1
                    g_ = (got.get("at") or {}).get(T) or {}
                    if ty != "Total":
                        if got.get("status") != "not_split" or not all(near((g_.get("forecasts") or {}).get(s_), fc[s_]) for s_ in ser):
                            bad.append((lvl, g, ty, T))
                        continue
                    ms = months_to(T)
                    act = None if opening is None or any(m_ not in im.index for m_ in ms) else opening + float(sum(im[m_] for m_ in ms))
                    w = expected(act, d0, fc)
                    for s_ in ser:                                         # actual additions / forecast additions over the same period
                        if w["series"][s_] and act is not None and (fc[s_] - d0) and not near(((g_.get("series") or {}).get(s_) or {}).get("add_ratio"), (act - d0) / (fc[s_] - d0)):
                            bad.append((lvl, g, ty, T, s_, "additions ratio"))
                    want_hp.setdefault(lvl, {}).setdefault(str(g), {}).setdefault(ty, {})[T] = w
                    if not same(g_ or None, w):
                        bad.append((lvl, g, ty, T))
    check("Heat Pump accuracy = independent recalculation for every Network / LA / LAEP geography and HP Type at 31 March 2026 and at the latest month "
          f"{TH} (user decision 2026-12-17, D): actual = DFES 31 March 2025 stock + installations since April 2025 (UKPN Total: workbook network level); "
          "forecasts interpolated to the month end (day-based); HT / HTB = DFES(31 Mar 2025) + own growth; actual additions / forecast additions over the same "
          "period; Domestic / Hybrid forecasts only (installations not split); a missing or zero DFES 31 March 2025 value (or zero opening) = no DFES baseline",
          not bad and n > 0, f"{n:,} entries; no DFES baseline (missing): {sorted({(l, g) for l, g, _, w in nb if w == 'missing'})}; "
          f"(zero): {sorted(f'{l}:{g}:{t}' for l, g, t, w in nb if w == 'zero')}" + (f"; mismatches {bad[:4]}" if bad else ""))
    # ---- LAEP list, coverage wording, Hounslow exclusion, informed / control groups (lookup read here)
    lk = pd.read_csv(os.path.join(repo, "lookups", "LA-LAEP lookup.csv"), dtype=str, keep_default_na=False, encoding="utf-8-sig")
    lk = lk[lk.LAEP != ""]
    low = lk[lk.Type != "Counties"]
    inf = low.groupby("LAEP")["Informed DFES"].first()
    cty = sorted(lk[lk.Type == "Counties"].NAME)
    cov = A["coverage"]
    want_cov = (f"{len(low)} local authorities (districts, unitaries and London boroughs) in {low.LAEP.nunique()} LAEPs; "
                f"{', '.join(cty[:-1])} and {cty[-1]} County Councils also participate as upper-tier councils.")
    user_cov = ("66 local authorities (districts, unitaries and London boroughs) in 14 LAEPs; Essex, Norfolk and Suffolk County Councils also "
                "participate as upper-tier councils.")
    check("Coverage wording on the page = the user-supplied wording (2026-12-17): \"Coverage: 66 local authorities ... upper-tier councils.\"; the count "
          "computed from the LA-LAEP lookup is recorded for analysts only",
          cov["text"] == user_cov and cov.get("computed_text") == want_cov and cov["las"] == len(low) and cov["laeps"] == low.LAEP.nunique(),
          f"page: Coverage: {cov['text']} | computed from the lookup: {want_cov}")
    out = {"network": {}, "laep": {}, "summary": {}}
    excl = set(excluded or ())
    for tech, want in (("ev", want_ev), ("hp", want_hp)):
        O = A["overview"][tech]
        D = TE if tech == "ev" else (TH or TM)       # v1.10: EV at the latest DfT quarter; heat pumps at the latest month (D)
        rows = {r["laep"]: r for r in O["rows"]}
        # area-split test, recomputed: k = sum over LAs of actual additions / forecast additions (rebased, base = DFES 31 March 2025); every
        # LA with a DFES baseline (v1.8.1: non-zero DFES 31 March 2025 value), an actual and a forecast value is in the pool (a zero forecast
        # has no % but its additions count); LAs with a missing or zero DFES 31 March 2025 value are not in `want` and so not in the pool
        la = want.get("la", {})
        base = {g: (((A[tech]["la"].get(g) or {}).get("Total") or {}).get("dfes0")) for g in la}
        k = {}
        for s in ser:
            num = den = 0.0
            for g, ts in la.items():
                w = (ts.get("Total") or {}).get(D)
                if w and w["actual"] is not None and w["forecasts"].get(s) is not None:
                    num += w["actual"] - base[g]
                    den += w["forecasts"][s] - base[g]
            k[s] = num / den if den else None
        bad, cnt = [], {"all": [], "informed": [], "control": []}
        tae = {"raw": {s: 0.0 for s in ser}, "split": {s: 0.0 for s in ser}}
        for name in sorted(inf.index):
            w = ((want.get("laep", {}).get(name) or {}).get("Total") or {}).get(D)
            r = rows.get(name)
            if r is None or w is None:
                bad.append((name, "missing"))
                continue
            d0 = ((A[tech]["laep"].get(name) or {}).get("Total") or {}).get("dfes0")
            ws = expected(w["actual"], d0, {s: (None if w["forecasts"].get(s) is None or k[s] is None else d0 + k[s] * (w["forecasts"][s] - d0)) for s in ser})
            raw_ok = same({"actual": r["actual"], "series": r["series"], "closest": r["closest"], "closest_tied": r.get("closest_tied"),
                           "laep_effect": r["laep_effect"], "tresp_effect": r["tresp_effect"]}, w)
            split_ok = same(dict(r["split"] or {}, actual=r["actual"]), ws)
            if not (raw_ok and split_ok):
                bad.append((name, "rebased values" if not raw_ok else "area-split values"))
            exc = name in excl
            if r["excluded"] != exc or r["informed"] != inf[name] or r["control"] != (inf[name] != "Yes"):
                bad.append((name, "flags"))
            out["laep"].setdefault(tech, []).append({"laep": name, "informed": inf[name], "excluded": exc, "actual": w["actual"],
                                                     **{f"{s}_forecast": (w["series"][s] or {}).get("forecast") for s in ser},
                                                     **{s: (w["series"][s] or {}).get("pct") for s in ser}, **{f"{s}_split": (ws["series"][s] or {}).get("pct") for s in ser},
                                                     "closest": w["closest"], "laep_effect": w["laep_effect"], "tresp_effect": w["tresp_effect"],
                                                     "laep_effect_split": ws["laep_effect"], "tresp_effect_split": ws["tresp_effect"]})
            if not exc:
                for gname in ("all", "informed" if inf[name] == "Yes" else "control"):
                    cnt[gname].append((w["laep_effect"], ws["laep_effect"], w["tresp_effect"], ws["tresp_effect"]))
                for s in ser:
                    tae["raw"][s] += abs(w["series"][s]["variance"])
                    tae["split"][s] += abs(ws["series"][s]["variance"])
        cc = lambda v, i, e: sum(1 for x in v if x[i] == e)
        summ = {g: {"n": len(v), "ht_closer_raw": cc(v, 0, "closer"), "ht_closer_split": cc(v, 1, "closer"),
                    **{f"{k}_{e}_{b}": cc(v, i, e) for (k, b), i in ((("laep", "raw"), 0), (("laep", "split"), 1), (("tresp", "raw"), 2), (("tresp", "split"), 3))
                       for e in ("closer", "equal", "further", "unavailable")}} for g, v in cnt.items()}
        fmap = {("laep", "closer"): "ht_closer", ("laep", "equal"): "equal", ("laep", "further"): "ht_further", ("laep", "unavailable"): "unavailable",
                ("tresp", "closer"): "dfes_closer", ("tresp", "equal"): "dfes_equal", ("tresp", "further"): "dfes_further", ("tresp", "unavailable"): "dfes_unavailable"}
        ok_sum = all(O["summary"][g]["n"] == summ[g]["n"] and all(O["summary"][g][b].get(f) == summ[g][f"{k}_{e}_{b}"] for (k, e), f in fmap.items() for b in ("raw", "split"))
                     for g in cnt)
        ok_tae = all(near(O["total_abs_error"][b][s], tae[b][s]) for b in tae for s in ser)
        check(f"{tech.upper()} LAEP overview = independent recalculation: {len(rows)} LAEPs ({'EV actual published, ' if tech == 'ev' else ''}HT / HTB rebased, and "
              f"area-split values, closest, effects, flags) at {D}; excluded from counts: {sorted(excl) or 'none'} (LSOA-list check); summary closer / equal / further counts "
              f"(LAEP and tRESP effects) by informed / control group; total absolute error per series",
              not bad and ok_sum and ok_tae and len(rows) == inf.size and O["summary"]["all"]["n"] == inf.size - len(excl) and not (excl & set(O["included"]))
              and set(O["excluded"]) == excl and all(v.startswith(EXCLUDED_REASON) for v in O["excluded"].values()) and O.get("date") == D,
              "; ".join(f"{g}: LAEP effect closer/equal/further {s['laep_closer_raw']}/{s['laep_equal_raw']}/{s['laep_further_raw']} of {s['n']} "
                        f"(area-split {s['laep_closer_split']}/{s['laep_equal_split']}/{s['laep_further_split']}); tRESP {s['tresp_closer_raw']}/{s['tresp_equal_raw']}/{s['tresp_further_raw']}"
                        for g, s in summ.items())
              + f"; k {', '.join(f'{s} {v:.3f}' for s, v in k.items() if v is not None)}" + (f"; mismatches {bad[:4]}" if bad else ""))
        out["summary"][tech] = {"groups": summ, "total_abs_error": tae, "k": k}
        out["network"][tech] = {g: {T: {"actual": w_["actual"], **{s: (w_["series"][s] or {}).get("forecast") for s in ser},
                                        **{f"{s}_pct": (w_["series"][s] or {}).get("pct") for s in ser},
                                        **{f"{s}_variance": (w_["series"][s] or {}).get("variance") for s in ser},
                                        "closest": w_["closest"], "laep_effect": w_["laep_effect"], "tresp_effect": w_["tresp_effect"]}
                                    for T, w_ in want["dno"][g]["Total"].items()} for g in ("UKPN Total", "EPN", "LPN", "SPN")}
    u = out["network"]["ev"]["UKPN Total"][TM]
    check("Spot check UKPN Total EV 31 March 2026 (published C1 actual; HT / HTB rebased): actual vs DFES 2026 / HT / HTB",
          all(u.get(f"{s}_pct") is not None for s in ser),
          f"actual {u['actual']:,.0f}; DFES {u['dfes']:,.0f} ({u['dfes_pct']:+.1f}%), HT {u['ht']:,.0f} ({u['ht_pct']:+.1f}%), HTB {u['htb']:,.0f} ({u['htb_pct']:+.1f}%); "
          f"closest {u['closest']}, LAEP effect {u['laep_effect']}, tRESP effect {u['tresp_effect']}")
    if TE and TE != TM:
        u = out["network"]["ev"]["UKPN Total"][TE]
        check(f"Spot check UKPN Total EV at the latest DfT quarter {TE} (published actual; forecasts interpolated; HT / HTB rebased): actual vs DFES 2026 / HT / HTB",
              all(u.get(f"{s}_pct") is not None for s in ser),
              f"actual {u['actual']:,.0f}; DFES {u['dfes']:,.0f} ({u['dfes_pct']:+.1f}%), HT {u['ht']:,.0f} ({u['ht_pct']:+.1f}%), HTB {u['htb']:,.0f} ({u['htb_pct']:+.1f}%); "
              f"closest {u['closest']}, LAEP effect {u['laep_effect']}, tRESP effect {u['tresp_effect']}")
    out["ev_c1_minus_dfes0"] = {g: offs.get("dno", {}).get(g, {}).get("Total") for g in ("UKPN Total", "EPN", "LPN", "SPN")}
    out["ev_t"] = TE
    out["hp_t"] = TH
    for t in ("ev", "hp"):          # user decision 2026-12-17 (A): Hounslow over the LSOAs with forecast data, and the effect counts
        r = next((x for x in out["laep"].get(t, []) if x["laep"] == "Hounslow LAEP"), None)
        g = out["summary"][t]["groups"]
        n_ = ((CMP.get("info") or {}).get(t) or {}).get("Hounslow LAEP")
        fm = lambda v: "n/a" if v is None else f"{v:,.0f}"
        pm = lambda v: "n/a" if v is None else f"{v:+.1f}%"
        check(f"v1.10 (A): {t.upper()} Hounslow LAEP compared over {n_[0] if n_ else '?'} of {n_[1] if n_ else '?'} LSOAs (those with DFES, HT and HTB data); "
              "LAEP-effect counts (all / informed / control) recomputed",
              r is not None and not r["excluded"],
              (f"Hounslow actual {fm(r['actual'])} vs DFES {fm(r['dfes_forecast'])} ({pm(r['dfes'])}), HT {fm(r['ht_forecast'])} ({pm(r['ht'])}), "
               f"HTB {fm(r['htb_forecast'])} ({pm(r['htb'])}); LAEP effect {r['laep_effect']}, tRESP effect {r['tresp_effect']}; " if r else "")
              + "; ".join(f"{k}: HT closer/equal/further {v['laep_closer_raw']}/{v['laep_equal_raw']}/{v['laep_further_raw']} of {v['n']}, "
                          f"DFES vs HT {v['tresp_closer_raw']}/{v['tresp_equal_raw']}/{v['tresp_further_raw']}, area-split HT {v['laep_closer_split']}/{v['laep_equal_split']}/{v['laep_further_split']}"
                          for k, v in g.items()))
    out["comparable"] = {t: {lp: list(v) for lp, v in ((CMP.get("info") or {}).get(t) or {}).items()} for t in ("ev", "hp")}
    out["ev_monthly"], out["ev_estimate"] = ev_monthly_qa(files, A, TE, ev_types, geo, nob, near, check)
    return out


def ev_monthly_qa(files, A, TE, ev_types, geo, nob, near, check):
    """v1.10 (approved by user 2026-12-17), independent of review_accuracy: the EV monthly net change (each DfT quarter's change split equally over its
    months, the first from the DFES 31 March 2025 value; months after the latest DfT quarter = the estimate's monthly change) and the estimate card
    (latest estimate month) at every geography and fuel, from the embedded files."""
    def months_after(p0, p1):
        y, m = int(p0[:4]), int(p0[5:7]); o = []
        while True:
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
            q = f"{y}-{m:02d}"
            if q > p1:
                return o
            o.append(q)
    def series(rel, gc, col):
        x = pd.read_csv(io.BytesIO(files[rel]), dtype={gc: str, "period": str})
        x["v"] = pd.to_numeric(x[col])
        return x
    bad, n, est_bad, uk = [], 0, [], {}
    for lvl, gc in geo.items():
        a = series(f"{INT}/ev_actuals_{lvl}.csv", gc, "install_count" if lvl == "dno" else "value")
        e = series(f"{INT}/smmt_nowcast_{lvl}.csv", gc, "value")
        f = pd.read_csv(io.BytesIO(files[f"{INT}/monthly_forecast_{lvl}.csv"]), dtype={gc: str, "period": str}, low_memory=False)
        f = f[(f.forecast_source == "DFES") & (f.period == "2025-03")].assign(v=lambda x: pd.to_numeric(x.value))
        gs = [(g, a[a[gc] == g], e[e[gc] == g], f[f[gc] == g]) for g in sorted(a[gc].unique()) if lvl != "dno" or g in ("EPN", "LPN", "SPN")]
        if lvl == "dno":
            gs.append(("UKPN Total", a[a[gc].isin(["EPN", "LPN", "SPN"])], e[e[gc].isin(["EPN", "LPN", "SPN"])], f[f[gc].isin(["EPN", "LPN", "SPN"])]))
        for g, ag, eg, fg in gs:
            for ty, types in ev_types.items():
                act = ag[ag.EV_Type.isin(types)].groupby("period").v.sum()
                est = eg[eg.EV_Type.isin(types) & (eg.period > TE)].groupby("period").v.sum()
                d0 = float(fg[fg.EV_Type.isin(types)].v.sum()) if set(types) <= set(fg.EV_Type) else None
                obs = ([] if nob(d0) else [("2025-03", d0)]) + [(p_, float(v_)) for p_, v_ in act.items() if p_ > "2025-03"]
                want = []
                for (p0, v0), (p1, v1) in zip(obs, obs[1:]):
                    ms = months_after(p0, p1)
                    want += [(m_, (v1 - v0) / len(ms), "dft") for m_ in ms]
                if obs and len(est):
                    prev = obs[-1][1]
                    for p_, v_ in est.items():
                        want.append((p_, float(v_) - prev, "estimate"))
                        prev = float(v_)
                got = ((((A.get("ev_monthly") or {}).get(lvl) or {}).get(g) or {}).get(ty)) or []
                n += 1
                if len(got) != len(want) or not all(gp == wp and gs_ == ws_ and near(gv, wv) for (gp, gv, gs_), (wp, wv, ws_) in zip(got, want)):
                    bad.append((lvl, g, ty))
                ge = ((((A.get("ev_estimate") or {}).get(lvl) or {}).get(g) or {}).get(ty))
                we = {"period": est.index[-1], "value": float(est.iloc[-1])} if len(est) else None
                if (ge is None) != (we is None) or (we and (ge["period"] != we["period"] or not near(ge["value"], we["value"]) or ge.get("dft_period") != TE)):
                    est_bad.append((lvl, g, ty))
                if lvl == "dno" and ty == "Total":
                    uk[g] = {"monthly": want, "estimate": we}
    check("v1.10 EV monthly net change = independent recalculation at every Network / LA / LAEP geography and fuel: each DfT quarter's change (published, buses / "
          "HGVs excluded; the first quarter from the DFES 31 March 2025 value) split equally over its months; months after the latest DfT quarter = the "
          "estimate's change from the previous month; months of each quarter add up to the quarter's change",
          n > 0 and not bad, f"{n:,} series; UKPN Total: " + ", ".join(f"{p_} {v_:,.0f} ({s_})" for p_, v_, s_ in (uk.get("UKPN Total") or {}).get("monthly", [])[-7:])
          + (f"; mismatches {bad[:4]}" if bad else ""))
    ue = (uk.get("UKPN Total") or {}).get("estimate") or {}
    check("v1.10 EV estimate card = the latest month of the embedded estimate (SMMT-based, buses / HGVs excluded) at every geography and fuel; none where there is no estimate",
          not est_bad, f"UKPN Total {ue.get('period')} {ue.get('value', 0):,.0f}" + (f"; mismatches {est_bad[:4]}" if est_bad else ""))
    return uk, {g: v.get("estimate") for g, v in uk.items()}


def comparable_qa(files, A, bm, check, repo=REPO):
    """User decision 2026-12-17 (A), recomputed here independently of review_laep_geo / review_accuracy: for each LAEP, the LSOAs where DFES
    (the review's DFES LSOA extracts, cached by workbook SHA-256), HT and HTB (the NESO LSOA files named in build_manifest laep_geography) all
    have rows; where that is fewer than the LAEP's LSOAs, its accuracy inputs are summed over those LSOAs only (EV actual = C1 LSOA output minus
    the split's buses / HGVs; heat pump actual = candidate LSOA DFES opening + embedded LSOA installations). Returns overrides for accuracy_qa."""
    import glob
    d = pd.read_csv(os.path.join(repo, "lookups", "LSOA to DNO.csv"), dtype=str, encoding="utf-8-sig").drop_duplicates("LSOA21CD")
    lk = pd.read_csv(os.path.join(repo, "lookups", "LA-LAEP lookup.csv"), dtype=str, keep_default_na=False, encoding="utf-8-sig")
    lad_laep = {k: v for k, v in zip(lk.ID_CODE, lk.LAEP) if v}
    du = d[d["Majority Licence area"].isin(["EPN", "LPN", "SPN"])]
    auth = {c: lad_laep[l] for c, l in zip(du.LSOA21CD, du.LAD22CD) if l in lad_laep}
    cache = os.path.join(repo, "review_build", "cache")
    srcs = (((bm.get("long_term_and_sensitivities") or {}).get("ed3_sensitivity") or {}).get("sources") or {})

    def extract(sha, sheet):
        for j in glob.glob(os.path.join(cache, f"ed3_lsoa_{sha[:16]}_*.csv.json")):
            if json.load(open(j, encoding="utf-8")).get("sheet") == sheet:
                return pd.read_csv(j[:-5], dtype={"LSOA21CD": str, "key": str})
        raise FileNotFoundError(f"DFES LSOA extract {sha[:16]} / {sheet}")
    try:
        ev_l = pd.concat([extract(x["sha256"], x["sheet"]) for x in srcs["ev"]["sheets"]], ignore_index=True)
        hp_l = extract(srcs["hp"]["sha256"], srcs["hp"]["sheet"])
        nf = (bm.get("laep_geography") or {}).get("neso", {}).get("files") or {}
        neso = {tuple(k.split("|")): pd.read_csv(v["path"], usecols=["LSOA21CD", "year", "forecast_value"], dtype={"LSOA21CD": str}) for k, v in nf.items()}
    except (KeyError, FileNotFoundError, OSError) as e:
        check("v1.10 (A): LAEP accuracy over the LSOAs with forecast data - inputs available for the independent recalculation", False, str(e))
        return {}
    yc = [c for c in ev_l.columns if c.startswith("y")]
    per = lambda y: f"{int(y) + 1}-03"
    sets = {}
    for tech, dfes in (("EV", ev_l), ("HP", hp_l)):
        ks = [k for k in neso if k[0] == tech]
        have = set(dfes.LSOA21CD)
        for k in ks:
            have &= set(neso[k].LSOA21CD)
        sets[tech] = have
    out, info = {"ev": {}, "hp": {}}, {}
    c1 = pd.read_csv(((bm.get("laep_geography") or {}).get("inputs") or {}).get("c1_lsoa", {}).get("path"),
                     usecols=["period", "LSOA21CD", "EV_Type", "final_estimated_stock"], dtype={"LSOA21CD": str, "period": str})
    bt = pd.read_csv(os.path.join(bm["ev_bodytype"]["dir"], "ev_bodytype_lsoa.csv"), dtype={"LSOA21CD": str, "period": str})
    bt = bt[bt.BodyType.isin(["Buses", "HGV"])]
    op = pd.read_csv(os.path.join(repo, "lct_sources", "candidates", bm["mcs_candidate"]["id"], "hp_opening_lsoa.csv"), dtype={"LSOA21CD": str})
    cl = pd.read_csv(io.BytesIO(files["project/output_processed/dashboard_comparison_lsoa.csv"]), dtype={"LSOA21CD": str, "period": str},
                     usecols=["period", "tech_type", "LSOA21CD", "actual_install_count"], low_memory=False)
    cl = cl[(cl.tech_type == "Heat Pump") & (cl.period >= "2025-04")]
    smap = {"HolisticTransition": "ht", "HolisticTransitionBasic": "htb"}
    for lp in sorted(set(auth.values())):
        A_ = {c for c, v in auth.items() if v == lp}
        for tech in ("EV", "HP"):
            Cs = A_ & sets[tech]
            info.setdefault(tech.lower(), {})[lp] = (len(Cs), len(A_))
            if len(Cs) == len(A_) or not Cs:
                continue
            if tech == "EV":
                ca = c1[c1.LSOA21CD.isin(Cs)].groupby(["EV_Type", "period"]).final_estimated_stock.sum()
                cb = bt[bt.LSOA21CD.isin(Cs)].groupby(["Fuel", "period"]).ev_count.sum()
                dv = ev_l[ev_l.LSOA21CD.isin(Cs)].assign(t=lambda x: x.key.str.split("_").str[0]).groupby("t")[yc].sum()
                nv = {(smap[k[1]], k[3]): neso[k][neso[k].LSOA21CD.isin(Cs)].groupby("year").forecast_value.sum() for k in neso if k[0] == "EV"}

                def fn(types, ca=ca, cb=cb, dv=dv, nv=nv):
                    aa = {}
                    for p in sorted({p for (_, p) in ca.index}):
                        aa[p] = float(sum(ca.get((t, p), 0) for t in types)) - float(sum(cb.get((t, p), 0) for t in types))
                    ff = {("dfes", per(c[1:])): float(sum(dv.loc[t, c] for t in types)) for c in yc}
                    for s in ("ht", "htb"):
                        for y in nv[(s, types[0])].index:
                            ff[(s, per(y))] = float(sum(nv[(s, t)].get(y, 0.0) for t in types))
                    return aa, ff
                out["ev"][lp] = fn
            else:
                dv = hp_l[hp_l.LSOA21CD.isin(Cs)].groupby("key")[yc].sum()
                nv = {(smap[k[1]], k[3]): neso[k][neso[k].LSOA21CD.isin(Cs)].groupby("year").forecast_value.sum() for k in neso if k[0] == "HP"}

                def ffn(bbs, dv=dv, nv=nv):
                    ff = {("dfes", per(c[1:])): float(sum(dv.loc[b, c] for b in bbs)) for c in yc}
                    for s in ("ht", "htb"):
                        for y in nv[(s, bbs[0])].index:
                            ff[(s, per(y))] = float(sum(nv[(s, b)].get(y, 0.0) for b in bbs))
                    return ff
                out["hp"][lp] = {"ff": ffn, "opening": float(op[op.LSOA21CD.isin(Cs)].opening.sum()),
                                 "inst": cl[cl.LSOA21CD.isin(Cs)].groupby("period").actual_install_count.sum().reindex(sorted(cl.period.unique()), fill_value=0.0)}
    got = {t: sorted(lp for lp, ts in (A.get(t, {}).get("laep") or {}).items() if any("comparable" in e for e in ts.values())) for t in ("ev", "hp")}
    want = {t: sorted(out[t]) for t in ("ev", "hp")}
    cnt_ok = all(((((A.get(t, {}).get("laep") or {}).get(lp) or {}).get("Total") or {}).get("comparable") or {}) == {"lsoas": info[t][lp][0], "of": info[t][lp][1]}
                 for t in ("ev", "hp") for lp in want[t])
    check("v1.10 (A, user decision 2026-12-17): LAEP accuracy uses only the LSOAs where DFES, HT and HTB all have forecast data - the LAEPs concerned and "
          "their LSOA counts recomputed here (independent of the build) = the embedded ones; the other LAEPs compare every LSOA",
          got == want and cnt_ok,
          "; ".join(f"{t.upper()}: " + ", ".join(f"{lp} {info[t][lp][0]:,} of {info[t][lp][1]:,}" for lp in want[t]) for t in ("ev", "hp"))
          + f"; embedded {got}")
    out["info"] = info
    return out


EXCLUDED_REASON = "forecast and actual LSOA lists"


def laep_geo_qa(files, X, bm, out_dir, check, repo=REPO):
    """v1.10 (approved by user 2026-12-17): LAEP LSOA-list consistency, recomputed here with independent code (data_manager.review_laep_geo is
    not imported). Authoritative list = UKPN LSOAs of lookups/LSOA to DNO.csv (majority licence area EPN / LPN / SPN) with the LAEP of their
    LAD in lookups/LA-LAEP lookup.csv. FLAGS every LAEP whose forecast geography (integration geography_lookup.csv) names a different LSOA set;
    such a LAEP may be counted only when the build showed (NESO LSOA files) that the extra LSOAs carry no forecast in any year and every series
    re-aggregated on the authoritative list equals the embedded LAEP figures. Also re-aggregates the EV actual (C1 LSOA output minus the
    split's buses / HGVs) here. Returns the set of LAEPs that must be excluded."""
    rep = bm.get("laep_geography") or {}
    p = os.path.join(out_dir, rep.get("file") or "laep_lsoa_consistency.csv")
    check("v1.10 LAEP LSOA-list report written by the build (laep_lsoa_consistency.csv, build_manifest laep_geography)", bool(rep) and os.path.exists(p),
          f"status {rep.get('status')}; NESO files: {(rep.get('neso') or {}).get('state')}")
    if not rep or not os.path.exists(p):
        return None
    tab = pd.read_csv(p).set_index("laep")
    d = pd.read_csv(os.path.join(repo, "lookups", "LSOA to DNO.csv"), dtype=str, encoding="utf-8-sig").drop_duplicates("LSOA21CD")
    lk = pd.read_csv(os.path.join(repo, "lookups", "LA-LAEP lookup.csv"), dtype=str, keep_default_na=False, encoding="utf-8-sig")
    lad_laep = {k: v for k, v in zip(lk.ID_CODE, lk.LAEP) if v}
    du = d[d["Majority Licence area"].isin(["EPN", "LPN", "SPN"])]
    auth = {c: lad_laep.get(l, "") for c, l in zip(du.LSOA21CD, du.LAD22CD)}
    gl = pd.read_csv(os.path.join(repo, INT, "geography_lookup.csv"), dtype=str)
    glm = dict(zip(gl.LSOA21CD, gl.LAEP.fillna("")))
    laeps = sorted({v for v in auth.values() if v})
    flagged, rows_bad, must_excl = {}, [], set()
    for lp in laeps:
        A_ = {c for c, v in auth.items() if v == lp}
        G_ = {c for c, v in glm.items() if v == lp}
        r = tab.loc[lp] if lp in tab.index else None
        if r is None or int(r.authoritative_lsoas) != len(A_) or int(r.forecast_geography_lsoas) != len(G_) or int(r.forecast_geography_only_lsoas) != len(G_ - A_):
            rows_bad.append(lp)
        if A_ != G_:
            flagged[lp] = {"authoritative": len(A_), "forecast_geography": len(G_), "forecast_only": len(G_ - A_), "authoritative_only": len(A_ - G_)}
            nz = None if r is None or "neso_boundary_lsoas_with_values" not in r or pd.isna(r.get("neso_boundary_lsoas_with_values")) else int(r.neso_boundary_lsoas_with_values)
            if nz != 0 or not str(r.verdict).startswith("same list") or len(A_ - G_):
                must_excl.add(lp)
        if r is not None:
            diffs = [float(r[c]) for c in tab.columns if c.endswith("max_rel_diff") and not pd.isna(r[c])]
            if any(v > 1e-6 for v in diffs):
                must_excl.add(lp)
    check("v1.10 LAEP LSOA lists: per-LAEP LSOA counts (authoritative list; forecast geography; forecast-only LSOAs) recomputed from the lookups = the build's report; "
          "LAEPs whose forecast and actual LSOA sets differ are FLAGGED (listed in the detail) and counted only when the extra LSOAs carry no forecast and every "
          "series re-aggregated on the authoritative list equals the embedded figures",
          not rows_bad and len(tab) == len(laeps),
          "flagged: " + ("; ".join(f"{k} (authoritative {v['authoritative']}, forecast geography {v['forecast_geography']}, forecast-only {v['forecast_only']})" for k, v in flagged.items()) or "none")
          + f"; must be excluded: {sorted(must_excl) or 'none'}" + (f"; count mismatches {rows_bad[:4]}" if rows_bad else ""))
    # EV actual on the authoritative list, independent of the build: C1 LSOA output minus the split's buses and HGVs
    c1p = ((rep.get("inputs") or {}).get("c1_lsoa") or {}).get("path")
    sdir = (bm.get("ev_bodytype") or {}).get("dir")
    if c1p and sdir and os.path.exists(c1p):
        c1 = pd.read_csv(c1p, usecols=["period", "LSOA21CD", "EV_Type", "final_estimated_stock"], dtype={"LSOA21CD": str, "period": str})
        c1["lp"] = c1.LSOA21CD.map(auth).fillna("")
        s1 = c1[c1.lp != ""].groupby(["lp", "EV_Type", "period"]).final_estimated_stock.sum()
        bt = pd.read_csv(os.path.join(sdir, "ev_bodytype_lsoa.csv"), dtype={"LSOA21CD": str, "period": str})
        bt = bt[bt.BodyType.isin(["Buses", "HGV"])].assign(lp=lambda x: x.LSOA21CD.map(auth).fillna(""))
        s2 = bt[bt.lp != ""].groupby(["lp", "Fuel", "period"]).ev_count.sum()
        emb = pd.read_csv(io.BytesIO(files[f"{INT}/ev_actuals_laep.csv"]), dtype={"LAEP": str, "period": str})
        badv = [(r.LAEP, r.EV_Type, r.period) for r in emb.itertuples()
                if abs(float(s1.get((r.LAEP, r.EV_Type, r.period), 0.0)) - float(s2.get((r.LAEP, r.EV_Type, r.period), 0.0)) - float(r.value)) > 1e-6]
        check("v1.10 EV actual per LAEP = C1 LSOA output minus buses / HGVs, summed here over the authoritative LSOA list (every LAEP, fuel and period)",
              not badv and len(emb) > 0, f"{len(emb)} rows" + (f"; mismatches {badv[:4]}" if badv else ""))
    else:
        check("v1.10 EV actual per LAEP re-aggregated on the authoritative list (C1 LSOA output available)", False, f"C1 LSOA output {c1p}")
    acc_ex = set(((X.get("acc") or {}).get("laep_geo") or {}).get("excluded") or {})
    check("v1.10 LAEP exclusions: the LAEPs left out of the overview counts are exactly those whose LSOA lists differ or could not be confirmed (Hounslow: counted when its "
          "extra forecast-geography LSOAs carry no forecast)", acc_ex == must_excl and set(rep.get("excluded") or {}) == must_excl,
          f"excluded {sorted(acc_ex) or 'none'}")
    return must_excl


if __name__ == "__main__":
    r = run(os.path.abspath(sys.argv[1]))
    for q in r["checks"]:
        print(("PASS " if q["passed"] else "FAIL ") + q["check"], q["detail"])
    print(sum(q["passed"] for q in r["checks"]), "/", len(r["checks"]))

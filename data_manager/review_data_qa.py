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


def run(out_dir):
    sys.path.insert(0, REPO)
    from data_manager.mcs import publish as PUB
    from data_manager.mcs.store import Store
    sha = lambda b: hashlib.sha256(b).hexdigest()
    bm = json.load(open(os.path.join(out_dir, "build_manifest.json"), encoding="utf-8"))
    page = open(os.path.join(out_dir, "dashboard_review.html"), encoding="utf-8").read()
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
        shown = smm_live.get("baseline_period") == meta_live.get("latest_actual_period")
        nres = []
        for lvl, (geo, _, _, fn, _) in lv.items():
            live = pd.read_csv(os.path.join(REPO, INT, fn), dtype={geo: str})
            emb = pd.read_csv(io.BytesIO(files[f"{INT}/{fn}"]), dtype={geo: str})
            if not shown:
                nres.append(files[f"{INT}/{fn}"] == open(os.path.join(REPO, INT, fn), "rb").read())
                continue
            b = base_bh[lvl].xs(smm_live["baseline_period"], level=0)
            want = live.value - [int(b[(g, f)]) for g, f in zip(live[geo], live.EV_Type)]
            nres.append(len(emb) == len(live) and (emb.value == want).all() and live.drop(columns="value").equals(emb.drop(columns="value"))
                        and smm_emb["files"][fn] == sha(files[f"{INT}/{fn}"]))
        check("SMMT nowcast: every month = live - Buses - HGV of the latest actual period (held flat), same geography / fuel; manifest hashes match"
              if shown else "SMMT nowcast not shown by the page (stale baseline): embedded unchanged", all(nres),
              f"baseline {smm_live.get('baseline_period')}, months {smm_live.get('nowcast_months')}")
        pre = bm.get("pre_ev_exclusion_sha256") or {}
        adj = {f"{INT}/{n}" for n in ("ev_actuals_dno.csv", "ev_actuals_la.csv", "ev_actuals_laep.csv", "smmt_nowcast_dno.csv", "smmt_nowcast_la.csv",
                                      "smmt_nowcast_laep.csv", "smmt_nowcast_manifest.json")} | {f"project/output_processed/{n}" for n in LEVEL_FILES.values()}
        others = [f for f in files if f not in adj]
        check("Non-EV technologies unchanged vs inputs: every embedded file other than the EV actuals / nowcast files and the comparison files "
              "equals its pre-exclusion bytes (comparison files: non-EV rows checked below)",
              set(pre) == set(files) and all(sha(files[f]) == pre[f] for f in others), f"{len(others)} files compared")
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
        check("EV page: the starting point is not modified (evOpeningBaseline as live: Network = DFES as published, LA / LAEP = C1 actual)",
              "return { source: 'dfes', value: row ? row.dfes_monthly_benchmark : null };" in page and "reviewEvAnchorCut" not in page
              and "return { source: 'actual', value: row && row.comparison_point_type === 'Observation' ? row.actual_install_count : null };" in page)
        check("EV body-type split source disclosed (VEH0142 source, latest quarter, carried-forward periods) in the page note data",
              page_meta_x.get("source") == bm["ev_bodytype"].get("source") and "VEH0142" in (page_meta_x.get("source") or ""), page_meta_x.get("source", ""))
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
    # solar: 2024-2026 against the sealed candidate's own LSOA extraction; every year against the workbook's network-level QC totals
    cand = pd.read_csv(os.path.join(REPO, "lct_sources", "candidates", bm["mcs_candidate"]["id"], "solar_dfes_lsoa_years.csv"), dtype={"LSOA21CD": str, "lad22cd": str})
    worst = 0.0
    for lvl, col in (("dno", "dno"), ("la", "lad22cd"), ("laep", "laep")):
        c_ = cand[cand[col].fillna("") != ""].groupby([col, "year"])[["small_rooftop_le_4kw", "large_rooftop_4_150kw"]].sum()
        for (g, y), row in c_.iterrows():
            e = LT["solar"][lvl][str(g)]
            worst = max(worst, abs(e["le4"][y - 2024] - row.small_rooftop_le_4kw), abs(e["b4150"][y - 2024] - row.large_rooftop_4_150kw))
    check("Long-term Solar PV (kW, both bands) = sealed candidate's DFES 2026 LSOA values for 2024-2026 at DNO, LA and LAEP", worst < 1e-6, f"max abs difference {worst:.2e} kW")
    sp = json.load(open(os.path.join(REPO, "lct_sources", "candidates", bm["mcs_candidate"]["id"], "manifest.json"), encoding="utf-8"))["dfes"]["Solar PV"]
    wb = openpyxl.load_workbook(sp["path"], read_only=True, data_only=True)
    qc = [list(r) for r in wb["QC report"].iter_rows(values_only=True)]
    wb.close()
    hdr = next(r for r in qc if "Network-level (unrounded) or Disaggregated" in r)
    band = {"Solar Generation (Small rooftop <=4kW)": "le4", "Solar Generation (Large rooftop >4 kW, <=150kW)": "b4150"}
    gap = 0.0
    for r in qc:
        if r is not hdr and "UKPN" in r and "HolisticTransition" in r and any(isinstance(x, str) and x.startswith("Network-level") for x in r):
            b = next(band[x] for x in r if x in band)
            for h, v in zip(hdr, r):
                if isinstance(h, (int, float)) and v is not None:
                    gap = max(gap, abs(LT["solar"]["dno"]["UKPN Total"][b][int(h) - 2024] - float(v)))
    check("Long-term Solar PV UKPN Total = workbook network-level totals (QC report) within rounding, every year 2024-2050, both bands", gap < 1.0, f"max difference {gap:.2f} kW")
    # sensitivities: independent loops over the live anchors
    # ---- sensitivities (v1.4), recomputed here with independent loops
    def ev_ref(st):
        out = [st[2024], st[2024], st[2024]]
        for y in range(2027, 2033):
            out.append(out[-1] + st[y - 2] - st[y - 3])
        return out
    def months(a, b):
        y, m, out = int(a[:4]), int(a[5:]), []
        while f"{y}-{m:02d}" <= b:
            out.append(f"{y}-{m:02d}")
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        return out
    def linear(ann, ps):            # ann {calendar year of March: value}; 12 equal steps between Marches
        out = []
        for p in ps:
            y, m = int(p[:4]), int(p[5:])
            c, k = (y, m - 3) if m >= 4 else (y - 1, m + 9)
            out.append(ann[y] if m == 3 else ann[c] + (ann[c + 1] - ann[c]) * k / 12)
        return out
    HM, EM = months("2026-03", "2033-03"), months("2025-03", "2033-03")
    check("Sensitivity month ranges: Heat Pump March 2026 - March 2033, EV March 2025 - March 2033 (nothing after March 2033)", SN["hpMonths"] == HM and SN["evMonths"] == EM)
    ebad, n = [], 0
    for lvl, geos in LT["ev"].items():
        for g, ser in geos.items():
            for t, vals in (ser.get("dfes") or {}).items():
                st = {2024 + i: v for i, v in enumerate(vals)}
                ann = ev_ref(st)
                mon = linear({2025 + i: v for i, v in enumerate(ann)}, EM)
                got_a, got_m = SN["ev"][lvl][g][t], SN["evm"][lvl][g][t]
                n += 1
                if any(abs(a - b) > 1e-6 * max(1, abs(b)) for a, b in zip(got_a, ann)) or len(got_a) != 9 or len(got_m) != 97                         or any(abs(a - b) > 1e-6 * max(1, abs(b)) for a, b in zip(got_m, mon)) or any(v != st[2024] for v in got_m[:EM.index("2027-03") + 1]):
                    ebad.append((lvl, g, t))
    check("EV sensitivity = independent recalculation (annual FY 2024/25-2032/33 unchanged from v1.3 rule; monthly flat to March 2027, 12 equal steps, March = annual) for every geography and type",
          not ebad and n > 0, f"{n:,} series" + (f"; mismatches {ebad[:4]}" if ebad else ""))
    # heat pump baseline: the installed-position inputs, read again from the embedded actuals files
    base, hbad, hn = {}, [], 0
    for lvl, geo_col in (("dno", "DNO"), ("la", "LAD22CD"), ("laep", "LAEP")):
        a_ = pd.read_csv(io.BytesIO(files[f"{INT}/hp_actuals_{lvl}.csv"]), dtype={geo_col: str})
        for g, grp in a_.groupby(geo_col):
            o = grp.dfes_opening_stock.dropna()
            f = grp[grp.period == "2026-03"].actual_cumulative_count.sum()
            base[(lvl, str(g))] = (float(o.iloc[0]) if len(o) else None, float(f))
    base[("dno", "UKPN Total")] = (net["Lct_BB005"][2024] + net["Lct_BB006"][2024], sum(base[("dno", d)][1] for d in ("EPN", "LPN", "SPN")))
    for lvl, geos in SN["hp"].items():
        for g, e in geos.items():
            o, f = base.get((lvl, g), (None, None))
            exp_b = None if o is None else o + f
            hn += 1
            if (exp_b is None) != (e["base"] is None) or (exp_b is not None and abs(e["base"] - exp_b) > 1e-6):
                hbad.append((lvl, g, "base"))
            d = LT["hp"][lvl][g]["dfes"]
            for t, up in e["uptake"].items():
                dm = linear({2026 + i: d[t][2025 - 2024 + i] for i in range(8)}, HM)
                exp_u = [0.45 * (v - d[t][1]) for v in dm]
                if len(up) != 85 or any(abs(a - b) > 1e-6 * max(1, abs(b)) for a, b in zip(up, exp_u)):
                    hbad.append((lvl, g, t))
    check("Heat Pump sensitivity = independent recalculation for every geography: baseline = DFES 31 March 2025 stock + FY 2025/26 installations; monthly uptake = 45% of the 12-step DFES path since March 2026 (domestic, hybrid)",
          not hbad and hn > 0, f"{hn:,} geographies" + (f"; mismatches {hbad[:4]}" if hbad else ""))
    nb = {lvl: sorted(g for g, e in SN["hp"].get(lvl, {}).items() if e["base"] is None) for lvl in ("dno", "la", "laep")}
    check("Heat Pump geographies without a valid opening get no baseline (not zero)", not any(nb.values()) or all(base.get((l, g), (None,))[0] is None for l in nb for g in nb[l]), str(nb))
    hpT = ("Lct_BB005", "Lct_BB006")
    def ann_hp(lvl, g):
        e = SN["hp"][lvl][g]
        return [e["base"] + sum(e["uptake"][t][HM.index(f"{y + 1}-03")] for t in hpT) for y in range(2025, 2033)]
    u_ann, d_l = ann_hp("dno", "UKPN Total"), LT["hp"]["dno"]["UKPN Total"]["dfes"]
    ok_rule = all(abs((u_ann[i] - u_ann[i - 1]) - 0.45 * sum(d_l[t][i + 1] - d_l[t][i] for t in hpT)) < 1e-6 for i in range(1, 8))
    lic = [sum(ann_hp("dno", d)[i] for d in ("EPN", "LPN", "SPN")) for i in range(8)]
    check("Heat Pump UKPN Total sensitivity: starts at network-level opening + FY installations, increments = 45% of network-level DFES increments; licence-area sum differs by the source opening gap (reported, not reconciled)",
          abs(u_ann[0] - (net["Lct_BB005"][2024] + net["Lct_BB006"][2024] + base[("dno", "UKPN Total")][1])) < 1e-6 and ok_rule,
          f"31 March 2026 UKPN {u_ann[0]:,.0f} vs EPN+LPN+SPN {lic[0]:,.0f}; FY 2032/33 UKPN {u_ann[-1]:,.0f} vs {lic[-1]:,.0f}")
    ev_la = sum(SN["ev"]["la"][g][t][-1] for g in SN["ev"]["la"] for t in ("BEV", "PHEV"))
    ev_u = sum(SN["ev"]["dno"]["UKPN Total"][t][-1] for t in ("BEV", "PHEV"))
    check("EV sensitivity: sum of LAs vs UKPN Total at FY 2032/33 (same source anchors)", abs(ev_la - ev_u) <= 1e-6 * ev_u, f"LAs {ev_la:,.0f} vs UKPN {ev_u:,.0f}")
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
    pb = pt[(pt.technology == "Heat Pump") & (pt.policy == "B_MCS_PLUS_LCT_UNCONFIRMED") & (pt.period >= "2025-04") & (pt.period <= "2026-03")].installs.sum()
    check("Heat Pump actual installations unchanged: FY 2025/26 embedded total = sealed candidate Policy B total = 17,090",
          int(hpa.actual_install_count.sum()) == int(pb) == 17090, f"embedded {hpa.actual_install_count.sum():,.0f}; candidate {pb:,.0f}")
    shell = re.sub(r"const __REVIEW_DATA = \{.*?\};\n", "", page, flags=re.S)
    shell = re.sub(r"// -+ REVIEW BUILD self-test.*?async function reviewShot", "", shell, flags=re.S)   # the self-test's own search patterns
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
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    hp = [f"{INT}/hp_actuals_dno.csv", f"{INT}/hp_actuals_la.csv", f"{INT}/hp_actuals_laep.csv", f"{INT}/hp_metadata.json"]
    check("Heat Pump integration files = sealed-candidate publication bytes", all(sha(files[f]) == expected[f] for f in hp),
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
    emb_ev = fy[fy.tech_type == "EV Charger"].groupby("DNO").actual_install_count.sum()
    check("EV Charger rows = charger candidate domestic notified chargers", (emb_ev.reindex(dom.index) == dom).all(), str(dom.to_dict()))
    sp = d[d.tech_type == "Solar PV"]
    check("Solar PV rows carry no DFES opening (no fabricated stock position)", sp.dfes_opening_stock.isna().all())
    check("Solar PV benchmark columns are the <=4 kW band reference only",
          set(sp.dfes_scenario.dropna()) == {"HolisticTransition (DFES 2026) <=4 kW rooftop band - reference only"})
    hpl = pd.read_csv(io.BytesIO(files[f"{INT}/hp_actuals_la.csv"]))
    check("Heat Pump LA openings are local (none equals a DNO total); unavailable left blank",
          not hpl.dfes_opening_stock.isin([49548.0, 14655.0, 18620.0]).any(), f"blank LAs: {sorted(hpl[hpl.dfes_opening_stock.isna()].LAD22CD.unique())}")
    check("EV Charger rows carry no DFES benchmark", d[d.tech_type == "EV Charger"][["dfes_monthly_benchmark", "dfes_cumulative_benchmark"]].isna().all().all())
    s = X["solar"]["dno"]["UKPN Total"]
    g98 = sum(v.get("g98_n") or 0 for p, v in s.items() if "2025-04" <= p <= "2026-03")
    ss = pd.read_csv(os.path.join(REPO, "lct_sources", "candidates", cid, "solar_series_totals_dno.csv"))
    gc = ss[(ss.solar_series == "LCT_ADDITIONAL_G98") & (ss.period >= "2025-04") & (ss.period <= "2026-03")].installs.sum()
    check("Solar extra series: additional LCT G98 FY total = candidate", round(g98) == round(gc), f"{g98:,.0f} vs {gc:,.0f}")
    snap = X["evcSnap"]["dno"]["UKPN Total"]
    check("Public charging units kept separate (locations < devices < EVSEs < connectors)",
          snap["locations"] < snap["devices"] < snap["evses"] < snap["connectors"], str({k: snap[k] for k in ("locations", "devices", "evses", "connectors")}))
    pers = re.compile(r"\b(MPAN|MPAN_Address|Premise Address|Installer Full Name|postal_code|MPAN_Postcode|address_line_1)\b")
    check("No record-level or personal fields embedded", not any(pers.search(files[f].decode("utf-8", "ignore").split("\n")[0]) for f in files),
          "column headers of every embedded file checked")
    check("No external script or stylesheet URLs in the page", not re.search(r'<script[^>]+src=|<link[^>]+href="https?:', page))
    res = {"checks": Q, "fy_2025_26_ukpn": fy_tot,
           "fy_dno": fy[fy.tech_type.isin(["Heat Pump", "Solar PV", "EV Charger"])].groupby(["tech_type", "DNO"])[
               ["actual_install_count", "actual_total_kw"]].sum().round(1).reset_index().to_dict("records"),
           "embedded_files": {k: {"bytes": len(v), "sha256": sha(v)} for k, v in files.items()}}
    json.dump(res, open(os.path.join(out_dir, "data_qa_results.json"), "w", encoding="utf-8"), indent=1, default=str)
    return res


if __name__ == "__main__":
    r = run(os.path.abspath(sys.argv[1]))
    for q in r["checks"]:
        print(("PASS " if q["passed"] else "FAIL ") + q["check"], q["detail"])
    print(sum(q["passed"] for q in r["checks"]), "/", len(r["checks"]))

"""
Stakeholder documents for an offline review build, generated from its manifests and QA results (no hand edits):
README_REVIEW.md, METHODOLOGY_AND_LIMITATIONS.md, QA_REPORT.md, REVIEW_CHECKLIST.md.

  python -m data_manager.review_docs <review_dir>
"""
import json
import os
import sys

import pandas as pd

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _j(p):
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None


def write(out_dir):
    bm = _j(os.path.join(out_dir, "build_manifest.json"))
    dq = _j(os.path.join(out_dir, "data_qa_results.json")) or {"checks": []}
    bt = _j(os.path.join(out_dir, "browser_test", "browser_test_results.json")) or {}
    mid, cid = bm["mcs_candidate"]["id"], bm["charger_candidate"]["id"]
    mman = _j(os.path.join(REPO, "lct_sources", "candidates", mid, "manifest.json"))
    cdir = os.path.join(REPO, "lct_sources", "chargers", "candidates", cid)
    cman = _j(os.path.join(cdir, "manifest.json"))
    ev_meta = _j(os.path.join(REPO, "project", "output_processed", "integration", "metadata.json"))
    smmt = _j(os.path.join(REPO, "project", "output_processed", "integration", "smmt_nowcast_manifest.json"))
    per = pd.read_csv(os.path.join(REPO, "lct_sources", "candidates", mid, "periods.csv"))
    cper = pd.read_csv(os.path.join(cdir, "periods.csv"))
    pv = pd.read_csv(os.path.join(cdir, "private_dno_monthly.csv"))
    sn = pd.read_csv(os.path.join(cdir, "public_dno_snapshot.csv"))
    fl = pd.read_csv(os.path.join(cdir, "public_dno_first_listed_monthly.csv"))
    ss = pd.read_csv(os.path.join(REPO, "lct_sources", "candidates", mid, "solar_series_totals_dno.csv"))
    pt = pd.read_csv(os.path.join(REPO, "lct_sources", "candidates", mid, "policy_totals_dno.csv"))
    fy = lambda t: t[(t.period >= "2025-04") & (t.period <= "2026-03")]
    hpB = fy(pt[(pt.technology == "Heat Pump") & (pt.policy == "B_MCS_PLUS_LCT_UNCONFIRMED")])
    ser = fy(ss).groupby("solar_series")[["installs", "kw_dc_mcs", "kw_ac_lct", "uncertain_matches"]].sum()
    pvs = fy(pv).groupby("series")[["chargers", "kw_rating_sum", "rating_unknown", "above_7_6kw", "repeat_premises"]].sum()
    out = bm["output"]
    sys.path.insert(0, REPO)
    from data_manager import chargers as CH
    from data_manager.mcs import geography
    _, recs = CH.lct_chargers(cman["lct_register"]["path"], geography.load(REPO))
    w = recs[(recs.scope_status == "UKPN") & (recs.date_status == "VALID") & (recs.period >= "2025-04") & (recs.period <= "2026-03")]
    wd = w[w.series == "PRIVATE_DOMESTIC"]
    dedup = {"connected_domestic_records": len(wd), "same_meter_date_rating_removed": int(wd.duplicate_notification.sum()),
             "counted": int((~wd.duplicate_notification).sum()), "later_repeat_at_same_meter_counted": int((wd.repeat_premises & ~wd.duplicate_notification).sum()),
             "no_meter_number": int((wd.mpan == "").sum()), "all_series_removed": int(w[w.series != ""].duplicate_notification.sum())}
    # Heat Pump DFES coverage evidence (QA only; not shown as dashboard warnings)
    cdir_m = os.path.join(REPO, "lct_sources", "candidates", mid)
    op = pd.read_csv(os.path.join(cdir_m, "hp_opening_lsoa.csv"), dtype=str, keep_default_na=False)
    lk = pd.read_csv(os.path.join(REPO, "lookups", "LSOA to DNO.csv"), dtype=str, encoding="utf-8-sig").drop_duplicates("LSOA21CD").set_index("LSOA21CD")
    share = sum(pd.to_numeric(lk[f"Proportion served by {d}"].str.rstrip("%"), errors="coerce").fillna(0) for d in ("EPN", "LPN", "SPN"))
    op["share0"] = op.LSOA21CD.map(share).fillna(0) == 0
    miss = op[op.status != "AVAILABLE"]
    omit, out_scope = miss[~miss.share0], miss[miss.share0]
    zero_share_all = set(op[op.share0].LSOA21CD)
    plsoa = pd.read_csv(os.path.join(cdir_m, "policy_totals_lsoa.csv"), dtype={"lsoa21cd": str})
    pfy = fy(plsoa[plsoa.policy == "B_MCS_PLUS_LCT_UNCONFIRMED"])
    zs = pfy[pfy.lsoa21cd.isin(zero_share_all)].groupby("technology").installs.sum()
    ctrl = pd.read_csv(os.path.join(out_dir, "hp_dfes_control_qa.csv"))
    hpc = bm.get("hp_dfes_controls", {})
    no_series = bm.get("hp_no_series_areas", {}).get("la", [])
    la_names = lk.drop_duplicates("LAD22CD").set_index("LAD22CD").LAD22NM
    ctab = "\n".join(
        f"| {r.anchor_date} | {r.technology_detail} | {r.ukpn_network_level:,.1f} | {r.EPN_source_modelled:,.0f} | {r.LPN_source_modelled:,.0f} | {r.SPN_source_modelled:,.0f} | "
        f"{r.sum_dno:,.0f} | {r.network_minus_sum_dno:+,.1f} | {r.sum_la:,.0f} | {r.sum_laep:,.0f} |"
        for r in ctrl[ctrl.source_year.isin([2024, 2025, 2026, 2030, 2050])].sort_values(["source_year", "building_block_id"]).itertuples())
    # v1.3 long-term trackers and sensitivities: tables straight from the data embedded in the packaged page
    import re
    page = open(os.path.join(out_dir, "dashboard_review.html"), encoding="utf-8").read()
    cut = bm.get("cutoffs") or {}
    X = json.loads(re.search(r"const __REVIEW_X = (\{.*?\});\n", page, re.S).group(1))
    LT, SN = X.get("lt"), X.get("sens")

    def sens_table(kind, geo, types, first, label):
        lt = sum_types(LT[kind]["dno"][geo]["dfes"], types)
        if kind == "hp":      # v1.4: actual-based 31 March 2026 baseline + embedded uptake (combined view)
            e = SN["hp"]["dno"][geo]
            sv = [e["base"] + sum(e["uptake"][t][SN["hpMonths"].index(f"{y + 1}-03")] for t in types) for y in range(2025, 2033)]
        else:
            sv = sum_types(SN[kind]["dno"][geo], types)
        i0 = LT["years"].index(first)
        o = lt[i0:i0 + len(sv)]
        oa = [None if i == 0 and i0 == 0 else o[i] - (lt[i0 - 1] if i == 0 else o[i - 1]) for i in range(len(o))]   # no source year before 2024
        sa = ["start"] + [f"{sv[i] - sv[i - 1]:,.0f}" for i in range(1, len(sv))]
        fy = LT["fy"][i0:i0 + len(sv)]
        head = f"| {label} | " + " | ".join(fy) + " |\n|---|" + "---|" * len(fy)
        rows = [("Original DFES stock", [f"{v:,.0f}" for v in o]), ("Original annual addition", ["—" if v is None else f"{v:,.0f}" for v in oa]),
                ("Sensitivity annual addition", sa), ("Sensitivity stock", [f"{v:,.0f}" for v in sv]),
                ("Sensitivity minus original", [f"{a - b:,.0f}" for a, b in zip(sv, o)])]
        return head + "\n" + "\n".join(f"| {n} | " + " | ".join(v) + " |" for n, v in rows)

    def sum_types(d, types):
        return [sum(d[t][i] for t in types) for i in range(len(d[types[0]]))]

    lt_tabs = ""
    if LT:
        hpT, evT = ["Lct_BB005", "Lct_BB006"], ["BEV", "PHEV"]
        lt_tabs = "\n\n".join([
            "### Heat Pump sensitivity — 45% of DFES annual uptake from the actual-based 31 March 2026 installed stock (combined view)\n\n"
            + "| Geography | DFES 31 March 2025 stock | FY 2025/26 installations | Estimated installed stock 31 March 2026 (baseline) | DFES stock 31 March 2026 |\n|---|---|---|---|---|\n"
            + "\n".join(f"| {g} | {SN['hp']['dno'][g]['opening']:,.1f} | {SN['hp']['dno'][g]['fy_installs']:,.0f} | {SN['hp']['dno'][g]['base']:,.1f} | "
                        f"{sum(LT['hp']['dno'][g]['dfes'][t][1] for t in hpT):,.1f} |" for g in ("UKPN Total", "EPN", "LPN", "SPN"))
            + "\n\nUKPN Total uses the network-level DFES 31 March 2025 stock; the licence areas use their source-modelled stock, so the UKPN baseline is not "
            + "the sum of the licence-area baselines. Geographies without a DFES 31 March 2025 stock have no baseline: "
            + (", ".join(f"{lvl} {g}" for lvl in ("dno", "la", "laep") for g, e in SN["hp"].get(lvl, {}).items() if e["base"] is None) or "none") + ".\n\n"
            + "**UKPN Total**\n\n" + sens_table("hp", "UKPN Total", hpT, 2025, "UKPN"),
            "**EPN**\n\n" + sens_table("hp", "EPN", hpT, 2025, "EPN"),
            "### EV sensitivity — two-year delay in uptake (BEV + PHEV)\n\n**UKPN Total**\n\n" + sens_table("ev", "UKPN Total", evT, 2024, "UKPN"),
            "**EPN**\n\n" + sens_table("ev", "EPN", evT, 2024, "EPN")])
        sel = [LT["years"].index(y) for y in (2024, 2025, 2030, 2035, 2040, 2045, 2050)]
        def row(name, vals, div=1, d=0):
            return f"| {name} | " + " | ".join(f"{vals[i] / div:,.{d}f}" for i in sel) + " |"

        lt_tabs = ("### Long-term DFES 2026 Holistic Transition values at UKPN Total (final year FY " + LT["fy"][-1] + ")\n\n| Series | "
                   + " | ".join(LT["fy"][i] for i in sel) + " |\n|---|" + "---|" * len(sel) + "\n"
                   + row("EV stock, BEV + PHEV (vehicles)", sum_types(LT["ev"]["dno"]["UKPN Total"]["dfes"], evT)) + "\n"
                   + row("Heat pumps, domestic (network-level)", LT["hp"]["dno"]["UKPN Total"]["dfes"]["Lct_BB005"]) + "\n"
                   + row("Heat pumps, hybrid (network-level)", LT["hp"]["dno"]["UKPN Total"]["dfes"]["Lct_BB006"]) + "\n"
                   + row("Rooftop PV <=4 kW (MW)", LT["solar"]["dno"]["UKPN Total"]["le4"], 1000, 1) + "\n"
                   + row("Rooftop PV 4-150 kW (MW)", LT["solar"]["dno"]["UKPN Total"]["b4150"], 1000, 1) + "\n\n" + lt_tabs)
    size_mb = out["bytes"] / 1e6
    prov = "; ".join(f"{r.period} ({r.flags})" for r in per[per.status == "PROVISIONAL"].itertuples())
    cprov = "; ".join(f"{r.period} ({r.flags})" for r in cper[cper.status == "PROVISIONAL"].itertuples())
    st = bt.get("selftest") or {}
    # ---------------------------------------------------------------- EV exclusion (review builds only, approved 2026-12-03)
    evb = bm.get("ev_bodytype") or {}
    evr = evb.get("report") or {}
    ev_note = evb.get("note") or "EV actuals exclude buses and HGVs (DfT VEH0142 body-type split of the C1 release); forecasts are DFES/NESO as published."

    def ev_table(rows, kind):
        if not rows:
            return f"_No {kind} adjusted._"
        d = pd.DataFrame(rows)
        uk = d.groupby(["period", "fuel"], as_index=False)[["live", "excluded", "review"]].sum().assign(geo="UKPN Total")
        tot = d.groupby(["period", "geo"], as_index=False)[["live", "excluded", "review"]].sum().assign(fuel="BEV + PHEV")
        utot = d.groupby("period", as_index=False)[["live", "excluded", "review"]].sum().assign(geo="UKPN Total", fuel="BEV + PHEV")
        a = pd.concat([utot, uk, tot, d], ignore_index=True)
        order = {"UKPN Total": 0, "EPN": 1, "LPN": 2, "SPN": 3}
        a = a.assign(o1=a.geo.map(order), o2=a.fuel.map({"BEV + PHEV": 0, "BEV": 1, "PHEV": 2})).sort_values(["period", "o1", "o2"])
        return "| Period | Area | Fuel | Live | Buses + HGVs excluded | Review |\n|---|---|---|---|---|---|\n" + "\n".join(
            f"| {r.period} | {r.geo} | {r.fuel} | {int(r.live):,} | {int(r.excluded):,} | {int(r.review):,} |" for r in a.itertuples())
    ev_nc = evr.get("nowcast") or {}
    anc_v = ((evb.get("network_anchor") or {}).get("dfes")) or {}
    anchor_txt = "; ".join(f"{a} {v['Total']:,.0f}" for a, v in anc_v.items()) or "not recorded"
    anchor_note = ("The 31 March 2025 starting point is the DFES opening stock as published. DFES EV stock covers cars, vans, taxis, PHVs and "
                   "motorcycles and excludes buses and HGVs (the DFES HGV/bus workbook is not used), so it is on the same basis as the review "
                   "actuals, which exclude buses and HGVs.")
    cmp_txt = ", ".join(f"{os.path.basename(k)} {v.get('ev_rows_dropped')}" for k, v in (bm.get("comparison_ev_rows_dropped") or {}).items()) or "none recorded"
    ev_section = (f"Split `{evb.get('split_id')}` (seal `{evb.get('seal_sha256')}`), built from the C1 LSOA output SHA-256 "
                  f"`{(evb.get('c1_lsoa_sha256') or '')[:16]}...` of release `{(evb.get('c1_release') or {}).get('release_id') if isinstance(evb.get('c1_release'), dict) else evb.get('c1_release')}`; "
                  f"VEH0142 {(evb.get('veh0142') or {}).get('source')} {(evb.get('veh0142') or {}).get('label') or ''} (latest quarter "
                  f"{(evb.get('veh0142') or {}).get('latest_quarter')}; carried forward: {evb.get('carried_forward_periods') or 'none'}). Split QA: {evb.get('qa_summary')}.\n\n"
                  f"{evb.get('source') or ''}\n\n**{ev_note}**\n\n### C1 actuals (network level)\n{ev_table(evr.get('dno_table'), 'actuals')}\n\n"
                  f"### Network 31 March 2025 starting point (DFES opening stock as published, BEV + PHEV)\n{anchor_txt}\n\n{anchor_note}\n\n"
                  f"Comparison-file copies: EV rows dropped {cmp_txt}.\n\n"
                  f"### SMMT nowcast ({ev_nc.get('state', 'n/a')})\n{ev_nc.get('method', '')}\n\n{ev_table(ev_nc.get('dno_table'), 'nowcast months')}\n") if evb else "_No EV body-type split recorded._\n"
    # ---------------------------------------------------------------- README
    readme = f"""# Four-technology dashboard — {bm.get('version', 'Review')} — INTERNAL UKPN TEST BUILD — NOT LIVE

This is an offline copy for internal stakeholder testing. It is not the published dashboard and it does not approve any methodology
or publication.

## Opening it
1. Save `dashboard_review.html` ({size_mb:.1f} MB, SHA-256 `{out['sha256'][:16]}...`) to an internal location on your computer.
2. **Double-click it.** It opens in **Microsoft Edge** (tested) or Google Chrome. No internet connection, local server or installation is
   needed: the data and the charting libraries (Plotly 1.58.5, PapaParse 5.4.1) are inside the file, and it makes no network requests.
3. The first view appears in about 2 seconds. Local authority and LAEP views are prepared in the background (about {round((st.get('preloadMs') or 10000) / 1000)} seconds in testing;
   the red banner says when they are ready); opening one earlier simply takes a few seconds longer the first time.
4. Firefox and Safari are not supported for this review (untested).

## Reviewing
- Choose a technology, then Network (UKPN / EPN / LPN / SPN), Local Authority, LAEP or **LSOA (review)**.
- The grey "About these figures" note under the KPI cards says exactly what each number counts; legend entries give units and coverage.
- The red banner shows source vintages; "sources, vintages and how to review" lists provisional months and candidates.
- Record feedback in `REVIEW_CHECKLIST.md`.
- The LSOA level is enabled in this review copy only: the live dashboard currently has no LSOA view. EV vehicle data are not available
  at LSOA (the published C1 release is network / LA / LAEP).

## Provenance
- Built {bm['built_at']} with: `{bm['command']}`
- Heat Pump / Solar PV candidate `{mid}` (seal `{bm['mcs_candidate']['seal_sha256'][:16]}`, QA {bm['mcs_candidate']['qa']['passed']}/{bm['mcs_candidate']['qa']['total']})
- EV Charger candidate `{cid}` (seal `{bm['charger_candidate']['seal_sha256'][:16]}`, QA {bm['charger_candidate']['qa']['passed']}/{bm['charger_candidate']['qa']['total']})
- EV body-type split `{evb.get('split_id')}` (seal `{(evb.get('seal_sha256') or '')[:16]}`, QA {evb.get('qa_summary')}): {ev_note}
  {evb.get('source') or ''} {anchor_note}
- Output `dashboard_review.html` SHA-256 `{out['sha256']}`
- Full input and embedded-file hashes: `build_manifest.json`.

## Regenerating after a data refresh
```
python -m data_manager.chargers                                   # new charger candidate if the LCT Register or ZapMap file changed
python -m data_manager.ev_bodytype build                          # EV body-type split of the C1 release in force (buses / HGVs excluded)
python -m data_manager.review_build --out review_build/<name> --mcs-candidate <MCSC-...> --charger-candidate <EVCC-...> --ev-split <EVBT-...>
python -m data_manager.review_data_qa review_build/<name>
python -m data_manager.review_browser_test review_build/<name>
python -m data_manager.review_docs review_build/<name>
```
New MCS months are added through the Data Manager uploader and a new MCS candidate is built there; nothing is edited by hand.

## Sharing restrictions
**Approved internal UK Power Networks distribution only.** The file contains aggregated counts derived from licensed sources (MCS, ZapMap)
and internal connection notifications (LCT Register), including small-area (LSOA) counts. Do not email it outside UKPN, upload it to external
services or AI tools, or publish it. It contains no meter numbers, names, addresses or credentials (checked automatically).
"""
    # ---------------------------------------------------------------- METHODOLOGY
    meth = f"""# Methodology, vintages and limitations (review build)

Status: **review only.** The Heat Pump / Solar PV methodology is PROPOSED (data_manager/mcs/methodology_hp_solar_v1.md) and has
not been approved; the EV Charger series are a new review candidate. Nothing here is published.

## EV (vehicles)
- **{ev_note}** (review builds only; approved 2026-12-03. The live dashboard is unchanged.)
- Actuals: current live C1 release (latest actual {ev_meta.get('latest_actual_period')}) minus the buses and HGVs of the sealed EV body-type
  split `{evb.get('split_id')}` (C1 LSOA stock x DfT VEH0142 local-authority body-type shares, data_manager/ev_bodytype.py) at the same period,
  geography (network / licence area / LA / LAEP) and fuel. Cars, vans, motorcycles, other and unallocated vehicles are kept. The split's own
  totals equal the live C1 values exactly (checked before subtracting).
- Provisional SMMT nowcast `{smmt.get('candidate_id')}` (baseline {smmt.get('baseline_period')}, to {smmt.get('latest_nowcast_month')}); shown as provisional.
  {'The buses and HGVs of the baseline period are subtracted from every nowcast month (held flat; the nowcast is not split by body type).' if ev_nc.get('state') == 'adjusted' else 'Not shown by the page (stale baseline): unchanged.'}
- Forecasts: DFES / UKPN Holistic Transition trajectories as published (not changed).
- **Network starting point:** {anchor_note} At Network level (UKPN Total, EPN, LPN, SPN) the EV charts start on 31 March 2025 from that
  DFES value ({anchor_txt}); LA and LAEP charts start from their C1 31 March 2025 actual (buses and HGVs excluded as above).
- **Split source:** {evb.get('source') or 'not recorded'} Split QA: {evb.get('qa_summary') or 'n/a'}.
- The embedded copies of the `dashboard_comparison_*` files carry **no EV rows** (the page reads EV only from the adjusted integration
  files); their non-EV rows are byte-identical.

## Heat Pump
- Candidate `{mid}`: MCS + LCT Register (Connected only), Policy B: LCT records not confirmed as MCS duplicates are counted; confirmed
  duplicates counted once with MCS preferred; 183-day matching on MPAN + postcode + technology; uncertain matches kept and quantified.
- FY 2025/26: **{int(hpB.installs.sum()):,}** installations (EPN {int(hpB[hpB.dno=='EPN'].installs.sum()):,}, LPN {int(hpB[hpB.dno=='LPN'].installs.sum()):,}, SPN {int(hpB[hpB.dno=='SPN'].installs.sum()):,}); uncertain matches {int(hpB.from_lct_possible.sum()):,}.
- **Reporting assumption: all Heat Pump actual installations are reported as domestic heat pump installations.** This is a project-specific
  reporting convention, not a verified source-level classification: the source records keep their own fields (MCS installation type includes
  Domestic and Commercial; MCS has no hybrid category) and nothing is removed, split or re-counted. The Domestic / Hybrid selector applies to
  DFES / NESO forecasts; installations are shown with HP Type Total.
- **Forecasts:** "Heat Pump forecasts use DFES 2026 model outputs. Local disaggregations may differ from licence-area totals due to source
  modelling and geographic coverage." UKPN Total uses the DFES 2026 workbook's own network-level totals (QC report sheet, 'Network-level
  (unrounded)', Holistic Transition), domestic and hybrid separately, for every year 2024-2050, and for the UKPN 31 March 2025 stock
  ({hpc.get('opening_2025_03_31', 0):,.1f}). The workbook gives **no EPN / LPN / SPN totals**, so licence areas, LAs and LAEPs keep the source-modelled
  (LSOA) values; the UKPN control is not redistributed and no local value is imputed. Differences are reported in QA_REPORT.md.
- **Actual vs DFES:** shown side by side (FY installations and DFES FY uptake), with no percentage and no Ahead / Behind. After the domestic
  relabelling the regulatory year (April-March) and the annual-flow basis match, but the measures are still not fully equivalent: actuals are
  gross notified installations (MCS plus LCT records not confirmed as duplicates; the domestic label is an assumption and hybrids cannot be
  identified), DFES uptake is a change in modelled stock (domestic heat pumps incl. hybrids); local DFES excludes LSOAs the heating model does
  not cover while actuals include them; and actuals are allocated by the majority-licence lookup.
- Areas with no DFES 2026 Heat Pump series ({', '.join(f'{la_names.get(c, c)} ({c})' for c in no_series)}) show actual installations and a neutral
  "no DFES 2026 series for this area" state: no zero forecast line, no position line built on a missing stock.

## Long-term forecasts to 2050 and uptake sensitivities (review build {bm.get('version', '')})
- **Long-Term Forecast to 2050** (EV, Heat Pump, Solar PV): the annual 31 March values of the source forecasts, plotted as published (no
  interpolation, extension or recalibration to actuals / nowcasts). Source year Y = stock or capacity at 31 March Y+1 = end of FY Y/Y+1; every
  source provides 2024-2050, so the charts run FY 2024/25 to FY 2050/51. EV and Heat Pump lines follow the Series tick-boxes and the EV Type /
  HP Type selectors. UKPN Total heat pumps (DFES) use the workbook's network-level totals; EPN / LPN / SPN, LA and LAEP use the source-modelled
  values; EV and NESO / UKPN lines at UKPN Total are EPN + LPN + SPN. Solar PV shows the DFES 2026 Holistic Transition rooftop **<= 4 kW** and
  **4-150 kW** bands in MW (DFES size bands, not domestic or G98 classifications; aggregated from the workbook's LSOA values with the shared
  lookup, matching the network-level totals within 0.1 kW). EV chargers: no comparable long-term forecast (DFES forecasts vehicles).
- **Heat Pump Sensitivity — 45% of DFES Annual Uptake** (illustrative, not a DFES scenario; Review v1.4): S(FY 2025/26) = the dashboard's
  estimated installed heat pump stock at 31 March 2026 = DFES 31 March 2025 stock + installations in FY 2025/26 (the installed-position value;
  an actual-based estimate, not a stock census); S(y) = S(y-1) + 0.45 x (DFES(y) - DFES(y-1)) to FY 2032/33, each year's uptake spread over 12
  equal months. UKPN Total uses the network-level DFES stock and increments; licence areas, LAs and LAEPs their source-modelled values; areas
  without a DFES 31 March 2025 stock have no baseline. Installations are not split by heat pump type, so the Domestic and Hybrid views show the
  45% uptake only (no cumulative line and no allocated starting stock).
- **Actuals charts end at the latest actual month** (Review v1.5), detected from the data each build embeds (not hard-coded): Heat Pump
  {cut.get('hp_actual')}, Solar PV {cut.get('solar_actual')}, EV chargers {cut.get('chargers_actual')} (ZapMap public listings to {cut.get('zapmap_listed')}, blank after),
  EV C1 actuals {cut.get('ev_actual')} and SMMT nowcast {cut.get('ev_nowcast')} (the EV charts end at the nowcast month while it is shown, otherwise
  at the latest actual). DFES, NESO and sensitivity overlays on those charts are clipped to the same month; the source forecasts are not truncated.
  When a new candidate adds months, the charts extend automatically.
- **Sensitivity overlays** ("Sensitivity" tick-box): clipped to the chart period. The Heat Pump installed-stock chart shows the sensitivity
  anchor at 31 March 2026 (= the installed-position value); monthly sensitivity additions start in April 2026, so they appear only once actuals
  run past March 2026. EV overlays show the delayed sensitivity over the displayed period (no additional EVs before April 2027). The full
  sensitivities to March 2033 and the long-term forecasts to FY 2050/51 are in their own charts. Annual charts, tables and overlays use the
  same embedded values (data_manager/review_forecasts.py).
- **EV Sensitivity — Two-Year Delay in Uptake** (illustrative, not a DFES scenario): S(FY 2024/25) = DFES stock at 31 March 2025; no additions
  in FY 2025/26 and FY 2026/27; from FY 2027/28 the DFES annual addition of two years earlier (FY 2027/28 receives the DFES FY 2025/26 addition)
  to FY 2032/33. BEV and PHEV separately; no C1 actuals or SMMT nowcast are used.
- Both sensitivities use DFES 2026 Holistic Transition, the only DFES scenario in the dashboard's forecast files (the DFES workbooks also hold
  Electric Engagement, Hydrogen Evolution and Falling Behind, which this dashboard does not load). Sensitivities are calculated in
  `data_manager/review_forecasts.py` (unit-tested) from the annual anchors and embedded; LSOA level shows no long-term or sensitivity charts.

## Forecast monthly interpolation (Heat Pump; review build {bm.get('version', '')})
- DFES 2026 and NESO values are annual stocks anchored at 31 March (regulatory year Y = stock at 31 March Y+1; source_year 2024 -> 31 March
  2025). The live monthly files interpolate between anchors by elapsed calendar days, so monthly additions vary with month length (for
  example EPN 3,007 / 3,108 / 2,807 in 30-day / 31-day months / February 2026), which showed as a zig-zag in the monthly charts.
- This review build rebuilds every non-anchor month at DNO, LA and LAEP grain from the files' own anchors with 12 equal steps:
  value = A(start) + (A(end) - A(start)) x months elapsed / 12. Anchors and all other fields are unchanged; declines between anchors are
  preserved; monthly additions are constant within each regulatory year and change only in April; cumulative stock never resets.
- Domestic and hybrid DFES series are interpolated separately (the HP Type selector chooses domestic, hybrid or their sum). EV forecasts
  are unchanged (they use the same elapsed-day convention; not in scope). The live files are untouched.
- Solar PV references were already linear: each band's monthly value is (31 March end - 31 March start) / 12 for its own band.

## Solar PV
- Domestic rooftop series: all unique in-scope MCS solar installations (project assumption: treated as domestic), capacity in **kWp DC**.
  FY 2025/26: **{int(ser.loc['DOMESTIC_ROOFTOP_MCS','installs']):,}** installations, {ser.loc['DOMESTIC_ROOFTOP_MCS','kw_dc_mcs']:,.0f} kWp.
- Additional LCT Register G98 installations not confirmed as MCS duplicates: {int(ser.loc['LCT_ADDITIONAL_G98','installs']):,} ({ser.loc['LCT_ADDITIONAL_G98','kw_ac_lct']:,.0f} kW **AC**; uncertain
  matches {int(ser.loc['LCT_ADDITIONAL_G98','uncertain_matches']):,}); shown as a separate line, never added to MCS kWp. Broader small-scale count: {int(ser.loc['BROADER_SMALL_SCALE','installs']):,}.
- LCT G99 ({int(ser.loc['LCT_ADDITIONAL_G99','installs']):,}) and unknown-class ({int(ser.loc['LCT_ADDITIONAL_UNKNOWN','installs']):,}) LCT installations and ECR utility-scale (>= 1 MW) are reported separately
  (embedded series files), not on the main charts.
- DFES 2026 Holistic Transition rooftop <= 4 kW and 4-150 kW bands are **reference lines only** (a different population; about 45% of
  MCS systems exceed 4 kWp). No Ahead/Behind, no percentage of DFES and no DFES-opening-based installed-capacity position is shown.

## EV Chargers (new review candidate `{cid}`)
| Series | Unit | FY 2025/26 (UKPN) |
|---|---|---|
| Domestic notified chargers (LCT Register, Domestic property, Connected) | chargers (devices) | **{int(pvs.loc['PRIVATE_DOMESTIC','chargers']):,}** |
| Non-domestic or unknown-property notified chargers | chargers | {int(pvs.loc['PRIVATE_NONDOMESTIC_OR_UNKNOWN','chargers']):,} |
| V2G (bidirectional) chargers | chargers | {int(pvs.loc['V2G','chargers']) if 'V2G' in pvs.index else 0:,} |
| Public devices first listed on ZapMap | devices | {int(fy(fl).devices_first_listed.sum()):,} |
| Public connectors first listed on ZapMap | connectors | {int(fy(fl).connectors_first_listed.sum()):,} |
| Public charging at the ZapMap snapshot ({cman['zapmap']['latest_added'][:10]}) | locations / devices / EVSEs / connectors | {int(sn.locations.sum()):,} / {int(sn.devices.sum()):,} / {int(sn.evses.sum()):,} / {int(sn.connectors.sum()):,} |

- The live dashboard's EV Charger series added LCT notifications (<= 7.6 kW) and ZapMap **connectors** into one count (FY 60,931). The review
  build replaces it with domestic notified chargers and shows public charging as separate traces in its own units.
- Legacy 7.6 kW cut-off removed: {int(pvs.loc['PRIVATE_DOMESTIC','above_7_6kw']):,} domestic chargers above 7.6 kW (3-phase 11 / 22 kW) are now kept.
- **Notifications, not verified devices.** The domestic series counts LCT Register notifications (Connected). In FY 2025/26 (UKPN) there were
  {dedup['connected_domestic_records']:,} Connected domestic notifications: {dedup['same_meter_date_rating_removed']:,} repeated an earlier one exactly
  (same meter number, installation date and rating) and are counted once, leaving **{dedup['counted']:,}**. Of these, {dedup['later_repeat_at_same_meter_counted']:,}
  are later notifications at a meter that already had one; they are counted as additional chargers (a second or replacement charger is plausible)
  and flagged. {dedup['no_meter_number']:,} have no usable meter number and cannot be de-duplicated. Without a device serial number the register
  cannot prove unique devices.
- kW is the **sum of charger ratings**, not demand or premises capacity; {int(pvs.loc['PRIVATE_DOMESTIC','rating_unknown']):,} domestic chargers have no rating (counted, no kW).
- Accepted / Offered / Exclude records are reported, never counted. No DFES charger forecast exists.
- **ZapMap units:** a location (site) has one or more devices (charge points); a device has one or more EVSEs (independently usable outlets); an
  EVSE has one or more connectors (plug types). Counts are never added across units. Monthly public values are devices / connectors **first
  listed** in that month (not installed); the file is a snapshot listed at {cman['zapmap']['latest_added'][:10]}, removed devices are absent, and
  months after the snapshot are blank (not zero).

## Vintages and provisional periods
- MCS sources {mman['months'][0]} to {mman['months'][-1]}; LCT Register vintage {mman['lct_register']['latest_modified']}; ZapMap snapshot {cman['zapmap']['latest_added'][:10]}.
- Heat Pump / Solar provisional months: {prov}.
- EV Charger provisional months: {cprov}.

## Outstanding limitations
- 378 MCS records in UKPN postcode districts still have unmatched postcodes (listed, not counted).
- DFES 2026 heating model coverage (QA_REPORT.md, "Heat Pump DFES controls and coverage"); DFES 2026 solar shows an unusual EPN step (with the DFES team).
- December 2025 MCS MPANs unusable (duplicates there matched on postcode, date and capacity only).
- ZapMap: {cman['zapmap']['scope'].get('POSTCODE_NOT_IN_LOOKUP', 0):,} connectors (mostly Scotland / Northern Ireland) have postcodes outside the England / Wales lookup; GB-wide file filtered to UKPN by postcode.
- LSOA view (review only): main series only (public charging, LCT G98 and DFES 4-150 kW lines are shown at Network, LA and LAEP levels); no EV
  vehicle data at LSOA.
- LAEPs cover {bm.get('laep_las', 62)} of {bm.get('ukpn_las', 121)} UKPN local authorities: LAEP figures are not comparable with UKPN totals and are never shown as a share of them.
- Repeat-notification rule for chargers (same MPAN, date and rating = one charger) is an assumption for review.

## Data classification
Internal - UK Power Networks. Contains aggregated counts derived from the LCT Register (internal connection notifications), MCS installation
data (licensed for UKPN use) and ZapMap (commercially licensed; redistribution restricted). No MPANs, addresses, installer names or other
record-level personal data are embedded (checked automatically). Small-area (LSOA) counts can be low; do not share outside the approved internal
audience or publish without the separate approvals and licence checks.
"""
    # ---------------------------------------------------------------- QA REPORT
    rows = "\n".join(f"| {'PASS' if q['passed'] else 'FAIL'} | {q['check']} | {q.get('detail', '')} |" for q in dq["checks"])
    cases = st.get("cases", [])
    bad_cases = [c["label"] for c in cases if c.get("missing")]
    brow = "\n".join(f"| {'PASS' if c['passed'] else 'FAIL'} | {c['check']} | {', '.join(f'{k} {v:,.0f}' if isinstance(v, (int, float)) and not isinstance(v, bool) else '' for k, v in c.items() if k in ('ukpn_total', 'la_total', 'laep_total')).strip(', ')} |"
                     for c in st.get("checks", []))
    shots = "\n".join(f"| {s['view']} | `browser_test/{s['file']}` | {'ready' if s.get('ready') else 'NOT READY'}{' / ' + s['error'] if s.get('error') else ''} | {' · '.join((s.get('kpis') or [])[:4])[:220]} |"
                      for s in bt.get("screenshots", []))
    qa = f"""# QA report (review build)

Output `dashboard_review.html`: {out['bytes']:,} bytes, SHA-256 `{out['sha256']}`; {bm['embedded_uncompressed_bytes']:,} bytes of data embedded (gzip).

## Source candidates
- Heat Pump / Solar PV `{mid}`: QA {bm['mcs_candidate']['qa']['passed']}/{bm['mcs_candidate']['qa']['total']}, seal `{bm['mcs_candidate']['seal_sha256']}`
- EV Charger `{cid}`: QA {bm['charger_candidate']['qa']['passed']}/{bm['charger_candidate']['qa']['total']}, seal `{bm['charger_candidate']['seal_sha256']}`
- EV body-type split `{evb.get('split_id')}`: QA {evb.get('qa_summary') or str((evb.get('qa') or {}).get('passed')) + '/' + str((evb.get('qa') or {}).get('total'))}, seal `{evb.get('seal_sha256')}`

## EV body-type exclusion (buses and HGVs)
{ev_section}

## Data integrity (decoded from the packaged HTML: `python -m data_manager.review_data_qa`) - {sum(q['passed'] for q in dq['checks'])}/{len(dq['checks'])} passed
| Result | Check | Detail |
|---|---|---|
{rows}

## Browser test (`python -m data_manager.review_browser_test`)
- Browser: {(bt.get('browser') or {}).get('product', 'not run')}, headless, **network forced offline** (DevTools offline emulation and an unreachable proxy).
- Non-file network requests made by the page: {bt.get('network_requests_non_file')}
- First data ready after {bt.get('first_data_seconds')} s; background preparation of LA / LAEP views {round((st.get('preloadMs') or 0) / 1000)} s; full self-test {bt.get('selftest_seconds')} s.
- Self-test cases (technology x geography selections driven through the real controls): {len(cases)}; missing selections: {bad_cases or 'none'}.
- Page errors recorded by the page: {st.get('errors')}; console errors: {bt.get('console_errors')}; uncaught exceptions: {bt.get('exceptions')}.
- Phone width (390 px) horizontal overflow: {bt.get('mobile_overflow_px')} px.

| Result | In-page check | Totals |
|---|---|---|
{brow}

### Screenshots
| View | File | State | KPIs shown |
|---|---|---|---|
{shots}

Full per-case results (KPI text, chart titles, trace names, point counts and sums): `browser_test/browser_test_results.json`.

## Long-term forecasts and sensitivities (values embedded in the page)
{lt_tabs}

## Heat Pump DFES controls and coverage (reported here, not on the dashboard)
Source: `{os.path.basename(hpc.get('source', {}).get('workbook', ''))}` (SHA-256 `{hpc.get('source', {}).get('sha256', '')[:16]}...`), sheet "QC report",
{hpc.get('source', {}).get('rows', '')}. Licence-area values are the source's own LSOA outputs summed by majority licence area; the source
provides no EPN / LPN / SPN totals. Differences are not reconciled or allocated. Full table (2024-2050): `hp_dfes_control_qa.csv`.

| 31 March | Type | UKPN network-level (used for UKPN Total) | EPN | LPN | SPN | EPN+LPN+SPN | network - sum | sum of LAs | sum of LAEPs |
|---|---|---|---|---|---|---|---|---|---|
{ctab}

LAEPs cover {bm.get('laep_las', 62)} of {bm.get('ukpn_las', 121)} UKPN local authorities, so the LAEP sum is a subset.

Heat pump model coverage (source evidence, Phase 21C investigation; no values imputed, no zeros substituted):
- {len(omit)} UKPN LSOAs (100% UKPN customer share) have no output from the DFES 2026 domestic heating model (one blank-parameter row per
  scenario, zero in every year, also blank in the domestic district-heating workbook) although other DFES models (for example EVs) cover them:
  {omit.lad22cd.nunique()} LAs, largest {', '.join(f'{la_names.get(k, k)} {v}' for k, v in omit.lad22cd.value_counts().head(5).items())}. Data request with the DFES team.
- {len(out_scope)} LSOAs have 0% UKPN customer share in every licence area (also blank) but carry an EPN / LPN / SPN majority-licence label in the
  shared lookup ({out_scope.lad22cd.nunique()} LAs, e.g. {', '.join(f'{la_names.get(k, k)} {v}' for k, v in out_scope.lad22cd.value_counts().head(5).items())}). Documented scope issue: the lookup and
  existing actuals are unchanged here; all {len(zero_share_all)} zero-share LSOAs hold {int(zs.get('Heat Pump', 0)):,} heat pump and {int(zs.get('Solar PV', 0)):,} solar PV
  installations in FY 2025/26 (Policy B) that the dashboard counts as UKPN.
- Areas with no DFES series at all: {', '.join(f'{la_names.get(c, c)} ({c})' for c in no_series)}.
"""
    # ---------------------------------------------------------------- CHECKLIST
    chk = f"""# Review checklist — {bm.get('version', 'Review')}

Mark each item Agree / Comment. Note the technology, area and month for anything that looks wrong.

1. [ ] The "INTERNAL UKPN TEST BUILD — NOT LIVE" banner, vintages and provisional months are clear.
2. [ ] EV vehicles: C1 actuals and the SMMT provisional nowcast exclude buses and HGVs (lower than the live dashboard by the excluded
       amounts in QA_REPORT.md); forecasts unchanged. The note "{ev_note}" is clear.
3. [ ] Heat Pump: installations reported as "domestic heat pump installations" (reporting convention), with Actual vs DFES shown side by side
       (no percentage, no Ahead / Behind), is acceptable.
4. [ ] Heat Pump: UKPN Total DFES lines use the DFES 2026 network-level totals; EPN / LPN / SPN, LA and LAEP lines use the source model's local
       values. Areas without a DFES series (North Northamptonshire, Chichester) read clearly.
5. [ ] Solar PV: all MCS installations as "domestic rooftop" (kWp DC), LCT G98 additions shown separately (kW AC), DFES bands as references.
6. [ ] EV Chargers: domestic charger notifications (de-duplicated) as the main series; public charging as ZapMap devices / EVSEs / connectors
       / locations, first listed, snapshot {cman['zapmap']['latest_added'][:10]}.
7. [ ] Spot-check at least one LA, one LAEP and one LSOA you know well.
7a. [ ] Long-Term Forecast to 2050 (EV, Heat Pump, Solar PV) and the two illustrative sensitivities (Heat Pump 45% of DFES annual uptake;
        EV two-year delay) are clear and clearly separate from official DFES scenarios.
8. [ ] Anything missing that you need before a publication decision.
"""
    for n, t in (("README_REVIEW.md", readme), ("METHODOLOGY_AND_LIMITATIONS.md", meth), ("QA_REPORT.md", qa), ("REVIEW_CHECKLIST.md", chk)):
        with open(os.path.join(out_dir, n), "w", encoding="utf-8", newline="\n") as f:
            f.write(t)


if __name__ == "__main__":
    write(os.path.abspath(sys.argv[1]))
    print("written")

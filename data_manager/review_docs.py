"""
Analyst documents for a dashboard build, generated from its manifests and QA results (no hand edits):
README.md, METHODOLOGY_AND_LIMITATIONS.md, QA_REPORT.md, REVIEW_CHECKLIST.md (technical detail; the page itself is viewer wording).

  python -m data_manager.review_docs <review_dir>
"""
import json
import os
import sys

import pandas as pd

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _j(p):
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None


def tm(v, d=0, suffix="", sign=False):
    """Table number with the typographic minus (v1.8.1, F4): -1234.4 -> '−1,234'; sign=True adds '+' to positives; a value that rounds
    to zero has no sign; None / NaN -> '—'."""
    if v is None or pd.isna(v):
        return "—"
    r = round(float(v), d)
    if r == 0:
        r = 0.0
    body = f"{abs(r):,.{d}f}{suffix}"
    return ("−" if r < 0 else "+" if (sign and r > 0) else "") + body


def _solar_removed_md(sol_sum, dq):
    """Review v1.9.1 (fallback b approved by user 2026-12-14): Solar PV <= 4 kW composition and LCT records removed as MCS duplicates
    (by MPAN / by fallback b), per FY and DNO, from data QA's independent recomputation ('solar_le4' in data_qa_results.json); removed =
    LCT records of 4 kW or less in months the LCT vintage covers, i.e. what would otherwise have been counted."""
    sq = (dq or {}).get("solar_le4") or {}
    if not sq:
        return "(data QA figures not available)"
    out = ["", "", "| Period | Area | MCS ≤4 kW | LCT additions ≤4 kW | LCT removed by MPAN (≤4 kW) | LCT removed by fallback b (≤4 kW) | Solar PV ≤4 kW total |",
           "|---|---|---|---|---|---|---|"]
    for lab, k in (("FY 2025/26", "fy_2025_26"), (f"FY 2026/27 to {(sq.get('fy_2026_27_to_date') or {}).get('to', '')}", "fy_2026_27_to_date")):
        f = sq.get(k) or {}
        rm = f.get("lct_removed") or {}
        for a in ("UKPN", "EPN", "LPN", "SPN"):
            g = lambda d, a=a: int(round((d or {}).get(a, 0)))
            m_, l_ = g(f.get("mcs_installs")), g(f.get("lct_installs"))
            out.append(f"| {lab} | {a} | {m_:,} | {l_:,} | {g(rm.get('mpan')):,} | {g(rm.get('fallback')):,} | {m_ + l_:,} |")
    io_ = sq.get("lct_removed_by_fallback_in_vs_outside_fallback_months") or {}
    out += ["", f"  Removed by fallback b, by the LCT record's own month: dated in an unusable-MPAN month {io_.get('in', 0):,} "
                f"({io_.get('in_le4', 0):,} of 4 kW or less in covered months), dated outside {io_.get('outside', 0):,} ({io_.get('outside_le4', 0):,})."]
    return "\n".join(out)


def ed3_tables(SN, ed3):
    """Analyst tables of the ED3 sensitivity (approved by user 2026-12-15) from the embedded values and the build's QA record."""
    if not SN or "factors" not in SN:
        return "(no ED3 sensitivity embedded)"
    yrs, qa = SN["years"], ed3.get("qa") or {}
    hq, eq = qa.get("hp", {}).get("years", {}), qa.get("ev", {}).get("years", {})
    g = lambda d, y: d.get(y) or d.get(str(y)) or {}
    hpT = ("Lct_BB005", "Lct_BB006")
    u = SN["hp"]["dno"]["UKPN Total"]
    hp_c = [sum(u["sens"][t][i] for t in hpT) for i in range(len(yrs))]
    hp_d = [sum(u["dfes"][t][i] for t in hpT) for i in range(len(yrs))]
    EU = SN["ev"]["dno"]["UKPN Total"]
    ev_c, ev_d = EU["sens"]["BEV_CARS"], EU["dfes"]["BEV_CARS"]
    t1 = ("### Heat pumps (heat pumps + hybrids): computed UKPN Total (LSOA sum) vs the supplied ED3 total\n\n"
          "| FY | DFES HT LSOA sum | Factor | Computed | Supplied | Difference |\n|---|---|---|---|---|---|\n"
          + "\n".join(f"| {fy} | {d:,.0f} | {f:.6f} | {c:,.1f} | {t:,.0f} | {c / t - 1:+.5%} |"
                      for fy, d, f, c, t in zip(SN["fy"], hp_d, SN["factors"]["hp"], hp_c, SN["totals"]["hp"])))
    t2 = ("### Electric vehicles: battery-electric cars component, effective factor vs the supplied factor (option (a))\n\n"
          "| FY | DFES HT BEV cars LSOA sum | Supplied factor | DFES x supplied factor | vs supplied total | Effective factor | Effective / supplied | Cars in sensitivity UKPN | Supplied total |\n"
          "|---|---|---|---|---|---|---|---|---|\n"
          + "\n".join(f"| {fy} | {d:,.0f} | {f:.6f} | {d * f:,.1f} | {d * f / t - 1:+.3%} | {fe:.6f} | {fe / f:.5f} | {c:,.1f} | {t:,.1f} |"
                      for fy, d, f, fe, c, t in zip(SN["fy"], ev_d, SN["factors"]["bev_cars"], SN["factors"]["bev_cars_eff"], ev_c, SN["totals"]["bev_cars"])))
    t2b = ("### Electric vehicles: ED3 sensitivity shown on the dashboard, UKPN Total (BEV = cars x effective factor + DFES vans, taxis, PHVs, "
           "motorcycles; Total = BEV + DFES PHEV)\n\n"
           "| FY | DFES BEV | of which BEV cars | BEV sensitivity | Reduction | DFES PHEV | DFES Total | Total sensitivity |\n|---|---|---|---|---|---|---|---|\n"
           + "\n".join(f"| {fy} | {EU['dfes']['BEV'][i]:,.0f} | {EU['dfes']['BEV_CARS'][i]:,.0f} | {EU['sens']['BEV'][i]:,.0f} | "
                       f"{EU['dfes']['BEV'][i] - EU['sens']['BEV'][i]:,.0f} ({(EU['dfes']['BEV'][i] - EU['sens']['BEV'][i]) / EU['dfes']['BEV'][i]:.1%}) | "
                       f"{EU['dfes']['PHEV'][i]:,.0f} | {EU['dfes']['BEV'][i] + EU['dfes']['PHEV'][i]:,.0f} | {EU['sens']['BEV'][i] + EU['sens']['PHEV'][i]:,.0f} |"
                       for i, fy in enumerate(SN["fy"])))
    sel = [yrs.index(y) for y in (2025, 2030, 2035, 2050)]
    rows = []
    for a in ("UKPN Total", "EPN", "LPN", "SPN"):
        h, e = SN["hp"]["dno"][a], SN["ev"]["dno"][a]
        rows.append(f"| {a} | heat pumps + hybrids | " + " | ".join(f"{sum(h['sens'][t][i] for t in hpT):,.0f}" for i in sel) + " |")
        rows.append(f"| {a} | of which hybrids | " + " | ".join(f"{h['sens']['Lct_BB006'][i]:,.0f}" for i in sel) + " |")
        rows.append(f"| {a} | EV BEV (DFES) | " + " | ".join(f"{e['dfes']['BEV'][i]:,.0f}" for i in sel) + " |")
        rows.append(f"| {a} | EV BEV sensitivity | " + " | ".join(f"{e['sens']['BEV'][i]:,.0f}" for i in sel) + " |")
        rows.append(f"| {a} | of which BEV cars | " + " | ".join(f"{e['sens']['BEV_CARS'][i]:,.0f}" for i in sel) + " |")
        rows.append(f"| {a} | EV Total sensitivity | " + " | ".join(f"{e['sens']['BEV'][i] + e['sens']['PHEV'][i]:,.0f}" for i in sel) + " |")
    t3 = ("### ED3 sensitivity by licence area (31 March of the second year)\n\n| Area | Series | " + " | ".join(SN["fy"][i] for i in sel)
          + " |\n|---|---|" + "---|" * len(sel) + "\n" + "\n".join(rows)
          + "\n\nUKPN Total is the sum of every UKPN LSOA (= EPN + LPN + SPN).")
    sc = ed3.get("sources") or {}
    srcs = [("HP", sc["hp"])] if sc.get("hp") else []
    srcs += [(f"EV {s.get('sheet')}", s) for s in ((sc.get("ev") or {}).get("sheets") or [])]
    evq = qa.get("ev") or {}
    t4 = "### Sources and UKPN scope\n\n" + "\n".join(
        f"- {k}: `{os.path.basename(v.get('workbook', ''))}` (SHA-256 `{(v.get('sha256') or '')[:16]}...`), sheet \"{v.get('sheet')}\", "
        f"{v.get('scenario')} {', '.join(v.get('parameters') or [])}: {v.get('workbook_rows', 0):,} rows read, {v.get('rows_selected', 0):,} selected, "
        f"{v.get('lsoas', 0):,} LSOAs" for k, v in srcs) \
        + "\n" + "\n".join(f"- UKPN scope ({k}) by {s_.get('scope_field', '')}: {s_.get('source_lsoas', 0):,} source LSOAs, {s_.get('ukpn_lsoas', 0):,} UKPN LSOAs, "
                           f"{s_.get('excluded_non_ukpn_lsoas', 0):,} excluded" for k, s_ in (qa.get("scope") or {}).items()) \
        + (f"\n- EV classes: {', '.join(evq.get('classes') or [])}; composition as the dashboard's DFES lines ({(sc.get('ev') or {}).get('composition_ref', '')}); "
           f"DFES BEV / PHEV vs the dashboard's DFES lines: largest difference {((evq.get('dashboard_dfes_line') or {}).get('max_abs_diff') or 0):.2e}; "
           f"DFES BEV - sensitivity BEV vs (1 - f_eff) x DFES cars: largest difference {(evq.get('max_abs_composition_diff') or 0):.2e}" if evq else "") \
        + (f"\n- Factors: `{(ed3.get('factors_file') or {}).get('path')}` (SHA-256 `{((ed3.get('factors_file') or {}).get('sha256') or '')[:16]}...`)" if ed3 else "")
    return "\n\n".join([t1, t2, t2b, t3, t4])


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
    sn = bm.get("smmt_nowcast") or {}
    if sn.get("source") == "candidate":           # approved by user 2026-12-17: the selected SMMT nowcast candidate, not the live files
        smmt = {k: sn.get(k) for k in ("candidate_id", "baseline_period", "latest_nowcast_month", "nowcast_months")}
    smmt_src = (f"sealed SMMT nowcast candidate (seal `{(sn.get('seal_sha256') or '')[:16]}`, QA {sn.get('qa')}) embedded instead of the live "
                f"nowcast files `{(sn.get('live_nowcast_not_used') or {}).get('candidate_id')}` (to {(sn.get('live_nowcast_not_used') or {}).get('latest_nowcast_month')})"
                if sn.get("source") == "candidate" else (sn.get("note") or "live nowcast files (no SMMT nowcast candidate selected)"))
    # analyst page data (Sentinel P3 F4): the pre-exclusion nowcast is ev_exclusion.live.<area>.<fuel>.nowcast_source, from this source
    smmt_src += f"; page data: `ev_exclusion.nowcast_source` = `{sn.get('source', 'live')}`"
    per = pd.read_csv(os.path.join(REPO, "lct_sources", "candidates", mid, "periods.csv"))
    cper = pd.read_csv(os.path.join(cdir, "periods.csv"))
    pv = pd.read_csv(os.path.join(cdir, "private_dno_monthly.csv"))
    sn = pd.read_csv(os.path.join(cdir, "public_dno_snapshot.csv"))
    fl = pd.read_csv(os.path.join(cdir, "public_dno_first_listed_monthly.csv"))
    ss = pd.read_csv(os.path.join(REPO, "lct_sources", "candidates", mid, "solar_series_totals_dno.csv"))
    pt = pd.read_csv(os.path.join(REPO, "lct_sources", "candidates", mid, "policy_totals_dno.csv"))
    fy = lambda t: t[(t.period >= "2025-04") & (t.period <= "2026-03")]
    hpB = fy(pt[(pt.technology == "Heat Pump") & (pt.policy == "B_MCS_PLUS_LCT_UNCONFIRMED")])
    ser = fy(ss).groupby("solar_series")[["installs", "kw", "installs_mcs", "kw_mcs", "installs_lct", "kw_lct", "lct_in_fallback_months"]].sum()
    sol_sum = (mman.get("solar_series") or {}).get("summary") or {}
    sol_fy_ex = (sol_sum.get("fy_2025_26") or {}).get("excluded") or {}
    sx = lambda k: int(sol_fy_ex.get(k, 0))
    sget = lambda k, c: float(ser.loc[k, c]) if k in ser.index else 0.0
    pvs = fy(pv).groupby("series")[["chargers", "kw_rating_sum", "rating_unknown", "above_7_6kw", "repeat_premises"]].sum()
    # D1 (approved 2026-12-08): domestic classification routes, FY 2025/26 (UKPN), from the charger candidate
    rp = os.path.join(cdir, "private_domestic_routes.csv")
    routes = fy(pd.read_csv(rp)).groupby("domestic_route").chargers.sum() if os.path.exists(rp) else pd.Series(dtype=int)
    rt = lambda k: int(routes.get(k, 0))
    dcl = cman.get("domestic_classification") or {}
    # D2 / D3 (approved 2026-12-08): what the MCS candidate removed / excluded
    hp_rep = (mman.get("lct_register") or {}).get("hp_repeat_notifications") or {}
    mi_ex = (mman.get("lct_register") or {}).get("mcs_import_excluded") or {}
    out = bm["output"]
    sys.path.insert(0, REPO)
    from data_manager import chargers as CH
    from data_manager.mcs import geography
    from data_manager.review_build import HP_FY_PROVISIONAL as HP_PROV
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
        f"{r.sum_dno:,.0f} | {tm(r.network_minus_sum_dno, 1, sign=True)} | {r.sum_la:,.0f} | {r.sum_laep:,.0f} |"
        for r in ctrl[ctrl.source_year.isin([2024, 2025, 2026, 2030, 2050])].sort_values(["source_year", "building_block_id"]).itertuples())
    # v1.3 long-term trackers and sensitivities: tables straight from the data embedded in the packaged page
    import re
    from data_manager.review_build import output_html
    html_path = output_html(out_dir)
    html_name = os.path.basename(html_path)
    page = open(html_path, encoding="utf-8").read()
    cut = bm.get("cutoffs") or {}
    X = json.loads(re.search(r"const __REVIEW_X = (\{.*?\});\n", page, re.S).group(1))
    LT, SN = X.get("lt"), X.get("sens")

    def sum_types(d, types):
        return [sum(d[t][i] for t in types) for i in range(len(d[types[0]]))]

    lt_tabs = ""
    if LT:
        hpT, evT = ["Lct_BB005", "Lct_BB006"], ["BEV", "PHEV"]
        ed3 = (bm.get("long_term_and_sensitivities") or {}).get("ed3_sensitivity") or {}
        lt_tabs = ed3_tables(SN, ed3)
        sel = [LT["years"].index(y) for y in (2024, 2025, 2030, 2035, 2040, 2045, 2050)]
        def row(name, vals, div=1, d=0):
            return f"| {name} | " + " | ".join(f"{vals[i] / div:,.{d}f}" for i in sel) + " |"

        lt_tabs = ("### Long-term DFES 2026 Holistic Transition values at UKPN Total (final year FY " + LT["fy"][-1] + ")\n\n| Series | "
                   + " | ".join(LT["fy"][i] for i in sel) + " |\n|---|" + "---|" * len(sel) + "\n"
                   + row("EV stock, BEV + PHEV (vehicles)", sum_types(LT["ev"]["dno"]["UKPN Total"]["dfes"], evT)) + "\n"
                   + row("Heat pumps, domestic (network-level)", LT["hp"]["dno"]["UKPN Total"]["dfes"]["Lct_BB005"]) + "\n"
                   + row("Heat pumps, hybrid (network-level)", LT["hp"]["dno"]["UKPN Total"]["dfes"]["Lct_BB006"]) + "\n"
                   + row("Rooftop PV <=4 kW (MW)", LT["solar"]["dno"]["UKPN Total"]["le4"], 1000, 1) + "\n\n" + lt_tabs)
    size_mb = out["bytes"] / 1e6
    # ---------------------------------------------------------------- v1.7 forecast accuracy (approved 2026-12-08): tables from the embedded figures
    ACC = X.get("acc") or {}
    acc_md, cov_text = "", (ACC.get("coverage") or {}).get("text") or f"{bm.get('laep_las', 62)} local authorities in LAEPs"
    if ACC:
        AC, SH = ACC["constants"], ACC["constants"]["short"]
        pc = lambda m: "—" if not m else f"{tm(m['pct'], 1, '%', sign=True)} ({m['rag']})"
        n0 = lambda v: tm(v)
        sg = lambda v: "n/a" if v is None else tm(v, sign=True)
        clo = lambda a: "—" if not a or not a.get("closest") else " = ".join(SH[s] for s in (a.get("closest_tied") or [a["closest"]]))

        def nb_txt(tech):    # v1.8.1 (F1): LA-level geographies without a DFES baseline, with the types affected and why (missing / zero)
            xs = []
            for g, ts in sorted(ACC[tech].get("la", {}).items()):
                hit = [(ty, e.get("baseline")) for ty, e in ts.items() if e.get("status") == "no_dfes_baseline"]
                if hit:
                    xs.append(f"{la_names.get(g, g)} ({g}: {', '.join(ty for ty, _ in hit)}; {'/'.join(sorted({b or 'missing' for _, b in hit}))})")
            return "; ".join(xs) or "none"

        def net_tab(tech):
            rows = []
            for g in ("UKPN Total", "EPN", "LPN", "SPN"):
                e = ACC[tech]["dno"][g]["Total"]
                for T, a in sorted((e.get("at") or {}).items()):
                    rows.append(f"| {g} | {T}{' (forecasts interpolated)' if a.get('interpolated_forecasts') else ''} | {n0(e.get('dfes0'))} | "
                            + (f"{sg(e.get('c1_minus_dfes0'))} | " if tech == "ev" else "") + f"{n0(a['actual'])} | "
                                + " | ".join(f"{n0((a['series'][s] or {}).get('forecast'))} | {n0((a['series'][s] or {}).get('variance'))} | {pc(a['series'][s])}" for s in ("dfes", "ht", "htb"))
                                + f" | {clo(a)} | {a['laep_effect']} | {a['tresp_effect']} |"
                                + (" " + " / ".join("—" if not a["series"][s] or a["series"][s].get("add_ratio") is None else tm(a['series'][s]['add_ratio'], 2) for s in ("dfes", "ht", "htb")) + " |" if tech == "hp" else ""))
            head = ("| Area | Date | DFES 31 Mar 2025 (start) | " + ("C1 − DFES at 31 Mar 2025 | Actual (published C1) | " if tech == "ev" else "Actual | ")
                    + " | ".join(f"{SH[s]} | actual − {SH[s]} | % {SH[s]}" for s in ("dfes", "ht", "htb"))
                    + " | Closest | LAEP effect (HT vs HTB) | tRESP effect (DFES vs HT) |" + (" Actual ÷ forecast additions (DFES / HT / HTB) |" if tech == "hp" else ""))
            return head + "\n|" + "---|" * (head.count("|") - 1) + "\n" + "\n".join(rows)

        def laep_tab(tech):
            O = ACC["overview"][tech]
            rows = []
            ev = tech == "ev"
            for r in O["rows"]:
                sp = r.get("split") or {}
                rows.append(f"| {r['laep']}{' †' if r['excluded'] else ''} | {r['informed']}{' (control)' if r['control'] else ''} | {n0(r['actual'])} | "
                            + (f"{sg(r.get('c1_minus_dfes0'))} | " if ev else "")
                            + " | ".join(pc((r['series'] or {}).get(s)) for s in ("dfes", "ht", "htb")) + f" | {clo(r)} | {r['laep_effect']} | {r['tresp_effect']} | "
                            + " | ".join(pc((sp.get('series') or {}).get(s)) for s in ("dfes", "ht", "htb")) + f" | {clo(sp)} | {sp.get('laep_effect', '—')} | {sp.get('tresp_effect', '—')} |")
            head = (f"| LAEP | Informed DFES | {'Actual (published C1)' if ev else 'Actual'} | " + ("C1 − DFES at 31 Mar 2025 | " if ev else "")
                    + "% DFES 2026 | % HT | % HTB | Closest | LAEP effect | tRESP effect | "
                    "Area-split % DFES 2026 | Area-split % HT | Area-split % HTB | Closest (area-split) | LAEP effect (area-split) | tRESP effect (area-split) |")
            s = O["summary"]
            share = lambda x, n: f"{x} of {n} ({100 * x / n:.0f}%)" if n else "—"
            ce = lambda d, k: (f"closer {d['ht_closer']} · equal {d['equal']} · further {d['ht_further']}" + (f" · n/a {d['unavailable']}" if d['unavailable'] else "")) if k == "laep" else \
                (f"closer {d['dfes_closer']} · equal {d['dfes_equal']} · further {d['dfes_further']}" + (f" · n/a {d.get('dfes_unavailable', 0)}" if d.get('dfes_unavailable') else ""))
            summ = "\n".join(f"| {lab} | {s[g]['n']} | {ce(s[g]['raw'], 'laep')} | {ce(s[g]['split'], 'laep')} | "
                             f"{ce(s[g]['raw'], 'tresp')} | {ce(s[g]['split'], 'tresp')} |"
                             for g, lab in (("all", "All LAEPs counted"), ("informed", "Informed DFES = Yes"), ("control", "Control (Informed DFES = No)")))
            tae = "\n".join(f"| {lab} | " + " | ".join(n0(O['total_abs_error'][b][x]) for x in ("dfes", "ht", "htb")) + " |" for b, lab in (("raw", "HT / HTB rebased"), ("split", "Area-split test")))
            k = O["scaling"]
            return (head + "\n|" + "---|" * (head.count("|") - 1) + "\n" + "\n".join(rows)
                    + "\n\n| Group | LAEPs | LAEP effect: HT vs HTB (HT / HTB rebased) | LAEP effect (area-split) | tRESP effect: DFES vs HT (HT rebased) | tRESP effect (area-split) |\n|---|---|---|---|---|---|\n" + summ
                    + "\n\n| Total absolute error over counted LAEPs | DFES 2026 | HT | HTB |\n|---|---|---|---|\n" + tae
                    + f"\n\nArea-split scaling k (sum over {k['dfes']['las']} UKPN LAs of actual additions ÷ forecast additions): "
                    + ", ".join(f"{SH[x]} {k[x]['k']:.3f}" for x in ("dfes", "ht", "htb") if k[x]["k"] is not None)
                    + f". Every forecast above the actual in {O['all_forecasts_above']} of {s['all']['n']} counted LAEPs.")
        # v1.10 (approved by user 2026-12-17): LAEP LSOA-list consistency (data_manager.review_laep_geo), from the build manifest
        LGm = bm.get("laep_geography") or {}
        pc1 = lambda v: "n/a" if v is None else f"{100 * v:.1f}%"
        lg_rows = "\n".join(
            f"| {r['laep']} | {r['authoritative_lsoas']:,} | {r['forecast_geography_lsoas']:,} | {r['forecast_geography_only_lsoas']} | {r.get('c1_lsoas', 0):,} | "
            f"{r.get('neso_ev_lsoas', 'n/a')} | {r.get('neso_boundary_lsoas_with_values', 'n/a')} | "
            f"{pc1(r.get('neso_uncovered_ev_actual_share'))} | {pc1(r.get('neso_uncovered_hp_installs_share'))} | {r['verdict']} |"
            for r in LGm.get("rows") or [])
        laep_geo_md = (f"""- **LAEP geography (Review v1.10, approved by the user 2026-12-17):** one authoritative LSOA -> LAEP list for every series:
  {(LGm.get('authoritative') or {}).get('definition', '')} ({(LGm.get('authoritative') or {}).get('lsoas', 0):,} UKPN LSOAs, {(LGm.get('authoritative') or {}).get('lsoas_with_laep', 0):,}
  in an LAEP). It is the LSOA list of the DFES 2026 workbooks (which carry no LAEP column), of the C1 EV LSOA output and of the MCS / charger
  candidates. The forecast files are aggregated with the integration geography (`geography_lookup.csv`), which also maps NESO "HT-only boundary"
  LSOAs (majority licence area outside UKPN) to an LAEP. Every series re-aggregated on the authoritative list equals the embedded LAEP figures
  (largest relative difference ≤ {LGm.get('tolerance_rel', 1e-6)}; NESO LSOA files: {(LGm.get('neso') or {}).get('state')}); status **{LGm.get('status')}**;
  excluded: {', '.join(LGm.get('excluded') or {}) or 'none'}. Full table: `{LGm.get('file', 'laep_lsoa_consistency.csv')}`.

| LAEP | Authoritative LSOAs | Forecast-geography LSOAs | Forecast-only LSOAs | C1 LSOAs | LSOAs with NESO (HT / HTB) rows | Forecast-only LSOAs with a NESO value | EV in LSOAs without NESO rows | HP installs in LSOAs without NESO rows | Verdict |
|---|---|---|---|---|---|---|---|---|---|
{lg_rows}

""" if LGm else "")
        cmpi = ACC.get("laep_comparable") or {}
        cmp_md = "; ".join(f"{t.upper()} " + ", ".join(f"{lp} {r['lsoas']:,} of {r['of']:,}" for lp, r in rs.items() if r.get('replaced'))
                           for t, rs in cmpi.items()) or "none"
        acc_md = f"""## Forecast accuracy and the common DFES 31 March 2025 baseline (review build {bm.get('version', '')}; approved by the user 2026-12-08; EV option B approved 2026-12-10)
Series (user definitions): **{AC['key']['dfes']}**; **{AC['key']['ht']}**; **{AC['key']['htb']}**. HT vs HTB = the effect of LAEP data;
DFES vs HT = the effect of tRESP. {AC['key']['sens']}. {AC['key']['smmt']}. {AC['key']['actual']}.

- **Common baseline (methodology change, approved):** for EV and Heat Pump, at every geography (Network, LA, LAEP) and type, HT and HTB are
  rebased to the DFES 31 March 2025 value of the same geography and type: rebased(t) = DFES(t0) + (series(t) − series(t0)), t0 = 31 March 2025.
  DFES and the ED3 sensitivities are unchanged (already DFES-based); the heat pump actual is already DFES 31 March 2025 stock + installations.
  Without a DFES 31 March 2025 value — or with a DFES 31 March 2025 value of **zero** (Review v1.8.1, approved 2026-12-10) — nothing is rebased
  or plotted ("no DFES baseline"; never zero), there is no accuracy comparison and the area is left out of the area-split scaling (its stock is
  not counted as additions). "{AC['rebase_note']}" The page has an
  "HT / HTB rebased (default) / as published" switch; cards and the overview always use the rebased HT / HTB.
- **No DFES baseline in this build** (missing or zero DFES 31 March 2025 value; LA level, types affected): EV {nb_txt('ev')}. Heat Pump {nb_txt('hp')}.
  Per fuel / HP Type and level: `build_manifest.json` → `accuracy.no_dfes_baseline`.
- **EV actual (Review v1.8, option B, approved by the user 2026-12-10):** at every level and fuel the 31 March 2025 point is the DFES 31 March 2025
  value of that geography / fuel (none where it is missing or zero: the line starts at the first published C1 value); every later point is the
  **published** C1 value (excluding buses / HGVs) with no offset; the SMMT nowcast is published too. Page note: "{AC.get('ev_note', '')}"
  (C1 − DFES value per geography in the chart note, hover and card; the June 2025 step is annotated; positive = the first-quarter step is
  larger than C1 growth alone, negative = smaller).
  Without a DFES 31 March 2025 value: "{AC.get('ev_no_dfes_note', '')}" Accuracy cards and the LAEP overview compare the published EV actual with
  DFES / rebased HT / rebased HTB (area-split test scales to the sum of the published actuals). **{AC.get('ev_variance_caveat', '')}**
  Each LAEP row of the overview shows its own C1 − DFES value and caveat.
  Network C1 − DFES at 31 March 2025: {', '.join(f"{g} {sg(ACC['ev']['dno'][g]['Total'].get('c1_minus_dfes0'))}" for g in ('UKPN Total', 'EPN', 'LPN', 'SPN'))}.
- **Accuracy cards** (EV and Heat Pump; Solar PV and EV chargers keep their cards — Solar PV has DFES bands only and no HT / HTB, chargers have no
  forecast): actual, and for DFES 2026, HT and HTB the rebased forecast, actual − forecast and % = (actual − forecast) ÷ forecast (negative =
  forecast above actual) with RAG green ≤ {AC['rag']['green']}%, amber ≤ {AC['rag']['amber']}%, red > {AC['rag']['amber']}% (**{AC['rag']['label']}**); closest
  forecast (lowest |%|; ties within {AC['equal_tol_pp']} pp shown together); LAEP effect (green = HT closer than HTB, red = further, grey = equal /
  unavailable) and tRESP effect (DFES vs HT). **Dates (Review v1.10, approved by the user 2026-12-17):** EV cards and the EV LAEP overview at the
  latest C1 quarter (**{AC.get('ev_t')}**), with DFES / HT / HTB interpolated linearly between their 31 March anchors ({' and '.join(AC.get('ev_interp_anchors') or [])};
  {AC.get('ev_interp_rule', '')}; largest relative difference from the forecast files' own monthly rows {AC.get('ev_interp_check', 0):.1e}); the overview's network
  table also shows 31 March 2026. **Heat pumps (user decision 2026-12-17):** compared at the latest actual month (**{AC.get('hp_t')}**): installed position =
  DFES 31 March 2025 opening + installations April 2025 to that month (provisional); DFES / HT / HTB interpolated between their 31 March anchors
  ({' and '.join(AC.get('hp_interp_anchors') or [])}) by days elapsed, as for EV (the charts' heat pump forecast lines use 12 equal monthly steps; largest
  relative difference at that month {AC.get('hp_interp_check', 0):.1e}); actual ? forecast additions over the same period; FY 2025/26 installations kept as a
  second line on the card; 31 March 2026 kept in the network table. Heat pump: the actual is DFES 31 March 2025 stock + provisional FY 2025/26 installations (Policy B), so
  the comparison is effectively FY installations vs forecast additions; cards also show actual additions ÷ forecast additions.
- **Area-split test** (LAEP overview): each forecast's additions since 31 March 2025 are scaled so their sum over the UKPN local authorities with data
  equals the actual additions there; the scaled forecast is then compared with the actual (removes the level bias; tests the geographic split).
- **LAEP overview tab:** 14 LAEPs; summary counts of closer / equal / further for the LAEP effect (HT vs HTB) and the tRESP effect (DFES vs HT);
  LAEPs left out of the counts: **{', '.join(ACC['overview']['ev']['excluded']) or 'none'}** (data-driven since Review v1.10: only LAEPs whose forecast and
  actual LSOA lists differ or cannot be confirmed; see "LAEP geography" below). LAEPs whose "Informed DFES" flag is No (Peterborough, West London,
  Hounslow) are the control group. Coverage (page wording, user-supplied 2026-12-17): "Coverage: {cov_text}" (computed from the LA-LAEP lookup:
  "{(ACC.get('coverage') or {}).get('computed_text', '')}"; {(ACC.get('coverage') or {}).get('las')} lower-tier LAs).
- **LAEP accuracy over the areas with forecast data (user decision 2026-12-17):** for each LAEP the accuracy comparison (LAEP cards, overview,
  area-split test, effect counts) adds up actuals and forecasts over the LSOAs where DFES, HT and HTB all have forecast data; charts and the
  headline actual keep every LSOA. LAEPs concerned: {cmp_md}.
{laep_geo_md}
- **Caveats:** short overlap (31 March 2025 start to 31 March 2026; EV to the latest C1 quarter); where every forecast overshoots, "closest"
  favours the lowest forecast; DFES 2026 was published in March 2026 (close to a nowcast at 31 March 2026); heat pump actuals are provisional;
  EV actuals exclude buses and HGVs while the DFES EV stock includes motorcycles, taxis and PHVs; {AC.get('ev_variance_caveat', '')} Solar PV
  and chargers are not assessable.
- Figures: `data_manager/review_accuracy.py` (unit-tested; embedded), recomputed independently by `review_data_qa` and compared with the rendered
  cards and tables by the browser test.

### EV vehicles (BEV + PHEV) — network
{net_tab('ev')}

### Heat pumps (domestic incl. hybrids) — network
{net_tab('hp')}

### EV vehicles — LAEPs at {ACC['overview']['ev'].get('date')} († excluded from counts)
{laep_tab('ev')}

### Heat pumps — LAEPs at {ACC['overview']['hp'].get('date')} († excluded from counts)
{laep_tab('hp')}
"""
    prov = "; ".join(f"{r.period} ({r.flags})" for r in per[per.status == "PROVISIONAL"].itertuples())
    cprov = "; ".join(f"{r.period} ({r.flags})" for r in cper[cper.status == "PROVISIONAL"].itertuples())
    mpan_m = [pd.Timestamp(p + "-01").strftime("%B %Y") for p in per[per["flags"].fillna("").astype(str).str.contains("MCS_MPAN_UNUSABLE")].period]
    mpan_txt = (" and ".join(mpan_m) + " MCS MPANs unusable") if mpan_m else "No month with unusable MCS MPANs"
    # ---------------------------------------------------------------- months after March 2026 (candidates spanning several financial years)
    lat = bm.get("hp_later_fy_dfes_openings") or {}
    lat_rows = "\n".join(f"| {g} | {r['anchor_date']} | {r['dfes_opening']:,.0f} | "
                         + (f"{r['review_position']:,.0f} | {tm(r['dfes_minus_review'], sign=True)} |" if r.get("review_position") is not None else "n/a | n/a |")
                         for g, rs in (lat.get("dno") or {}).items() for r in rs if r.get("dfes_opening") is not None)
    multi_fy = (f"""## Months after March 2026 (candidates spanning several financial years; review build {bm.get('version', '')})
- Data run to: Heat Pump {cut.get('hp_actual')}, Solar PV {cut.get('solar_actual')}, EV chargers {cut.get('chargers_actual')}, EV C1 {cut.get('ev_actual')}
  (SMMT nowcast {cut.get('ev_nowcast')}). Monthly charts run from April 2025 to those months; provisional months are listed below and in the page note.
- **Cumulative lines are one continuous total from 1 April 2025.** The publication files carry financial-year-to-date cumulative columns and,
  for heat pumps, a DFES opening per financial year (the DFES stock at 31 March of that year's start). The review page adds each later year to the
  previous years' closing totals, so nothing resets in April. The Heat Pump installed position stays anchored at the **DFES 31 March 2025 stock
  only** plus every installation since April 2025; it is never re-anchored to a later DFES 31 March value (that would put a step in the line).
  The later DFES openings are reported below as a diagnostic only.
- **FY figures stay FY 2025/26** (KPI cards, Actual vs DFES, QA totals, the heat pump installed position at 31 March 2026). Each later financial
  year the data reach gets one extra "FY ... to Date" card (sum of its months to the latest month). Solar PV's DFES <=4 kW band reference
  accumulates each year's band uptake / 12 per month over the same months; it remains a reference only (no percentage).
- EV is unchanged (C1 actuals and SMMT nowcast, buses and HGVs excluded; Network start = DFES 31 March 2025 stock as published).

| Heat Pump area | DFES stock at | DFES value (not used) | Review position at the same date | DFES minus review |
|---|---|---|---|---|
{lat_rows or '| (single financial year: no later DFES openings) | | | | |'}

UKPN Total uses the network-level DFES values; EPN / LPN / SPN the source-modelled ones. The review position is the DFES 31 March 2025 stock plus
gross notified installations (Policy B), so the difference mixes model and data
differences and is not a reconciliation. LA / LAEP values: `hp_later_fy_dfes_openings.csv`.
""")
    st = bt.get("selftest") or {}
    # ---------------------------------------------------------------- EV exclusion (review builds only, approved 2026-12-03)
    evb = bm.get("ev_bodytype") or {}
    evr = evb.get("report") or {}
    ev_note = evb.get("note") or "EV actuals exclude buses and HGVs (DfT VEH0142 body-type split of the C1 release); forecasts are DFES/NESO as published."

    def ev_table(rows, kind, src="Live"):
        if not rows:
            return f"_No {kind} adjusted._"
        d = pd.DataFrame(rows)
        uk = d.groupby(["period", "fuel"], as_index=False)[["live", "excluded", "review"]].sum().assign(geo="UKPN Total")
        tot = d.groupby(["period", "geo"], as_index=False)[["live", "excluded", "review"]].sum().assign(fuel="BEV + PHEV")
        utot = d.groupby("period", as_index=False)[["live", "excluded", "review"]].sum().assign(geo="UKPN Total", fuel="BEV + PHEV")
        a = pd.concat([utot, uk, tot, d], ignore_index=True)
        order = {"UKPN Total": 0, "EPN": 1, "LPN": 2, "SPN": 3}
        a = a.assign(o1=a.geo.map(order), o2=a.fuel.map({"BEV + PHEV": 0, "BEV": 1, "PHEV": 2})).sort_values(["period", "o1", "o2"])
        return f"| Period | Area | Fuel | {src} | Buses + HGVs excluded | Review |\n|---|---|---|---|---|---|\n" + "\n".join(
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
                  f"### SMMT nowcast ({ev_nc.get('state', 'n/a')})\nSource: {smmt_src}.\n\n{ev_nc.get('method', '')}\n\n"
                  f"{ev_table(ev_nc.get('dno_table'), 'nowcast months', 'Candidate' if sn.get('source') == 'candidate' else 'Live')}\n") if evb else "_No EV body-type split recorded._\n"
    # ---------------------------------------------------------------- README
    pg = bm.get("page") or {}
    readme = f"""# LAEP Low Carbon Technology Dashboard — update of {pg.get('updated', bm['built_at'])} — analyst notes

`{html_name}` is the dashboard as pushed on {pg.get('updated', bm['built_at'])} (header: "Updated {pg.get('updated', '')}";
latest data: {pg.get('latest_data', 'see build_manifest.json')}). The page carries viewer wording only; the technical detail (method
versions, candidate ids, seals, hashes) is in this folder's notes and `build_manifest.json`.

**Produced by the LCT Data Manager** (`data_manager.review_build`, method {bm.get('version', '')}) into this new folder. The live repository
`dashboard.html`, `project/output_processed/**`, release pins and candidates are unchanged (input hashes re-checked after the build:
`live_inputs_sha256` in `build_manifest.json`). Promotion and rollback stay disabled; this is not a change to the live dashboard.

## Opening it
1. Save `{html_name}` ({size_mb:.1f} MB, SHA-256 `{out['sha256'][:16]}...`) to an internal location on your computer.
2. **Double-click it.** It opens in **Microsoft Edge** (tested) or Google Chrome. No internet connection, local server or installation is
   needed: the data and the charting libraries (Plotly 1.58.5, PapaParse 5.4.1) are inside the file, and it makes no network requests.
3. The first view appears in about 2 seconds. Local authority and LAEP views are prepared in the background (about {round((st.get('preloadMs') or 10000) / 1000)} seconds in testing;
   a short line under the header says when they are ready); opening one earlier simply takes a few seconds longer the first time.
4. Firefox and Safari are not supported (untested).

## Using it
- Choose a technology, then Network (UKPN / EPN / LPN / SPN), Local Authority, LAEP or LSOA.
- Page order (Review v1.10): headline cards, the series key, the charts, then every note below the charts ("About these figures", the
  forecast-accuracy explanation, each chart's note, the long-term and ED3 sensitivity notes and table, LAEP coverage). Hovers describe each line.
- Electric vehicles (Review v1.10, approved 2026-12-17): the "Actual" card is the latest DfT figure ({(ACC.get('constants') or {}).get('ev_t', '')})
  and the accuracy cards compare the forecasts at that date (interpolated between their 31 March figures); an "Estimate · <month>" card shows the
  latest SMMT-based estimate (provisional). Charts: installed stock first, then the monthly net change (each DfT quarter split equally over its three
  months; months after the latest DfT quarter from the estimate, a dashed lighter part of the same line). The cumulative net additions chart was removed.
- EV chargers: the home-charger series is labelled "Home chargers (actual)".
- Heat pumps (user decision 2026-12-17): the "Actual" card is the installed position at the latest month ({(ACC.get('constants') or {}).get('hp_t', '')};
  DFES 31 March 2025 figure + installations since April 2025, provisional), compared with forecasts interpolated to that date; FY 2025/26
  installations are a second line. LAEP accuracy compares only the areas with forecast data (e.g. Hounslow 6 of 8); charts keep every area.
- Switching to Local Authority, LAEP or LSOA now opens an area straight away (the area containing the previous selection, else the first
  in the list); the Local Authority list shows each council once (it previously repeated each council once per data row).
- Provenance (sources, vintages, provisional months with their reasons) is listed below and in `build_manifest.json` (`sources_and_vintages`);
  the page itself shows only plain-English provisional notes.
- Record analyst feedback in `REVIEW_CHECKLIST.md`.
- The LSOA level is not in the live dashboard. EV vehicle data are not available at LSOA (the published C1 release is network / LA / LAEP).

## Provenance
- Built {bm['built_at']} with: `{bm['command']}`
- Heat Pump / Solar PV candidate `{mid}` (seal `{bm['mcs_candidate']['seal_sha256'][:16]}`, QA {bm['mcs_candidate']['qa']['passed']}/{bm['mcs_candidate']['qa']['total']})
- EV Charger candidate `{cid}` (seal `{bm['charger_candidate']['seal_sha256'][:16]}`, QA {bm['charger_candidate']['qa']['passed']}/{bm['charger_candidate']['qa']['total']})
- EV body-type split `{evb.get('split_id')}` (seal `{(evb.get('seal_sha256') or '')[:16]}`, QA {evb.get('qa_summary')}): {ev_note}
  {evb.get('source') or ''} {anchor_note}
- Output `{html_name}` SHA-256 `{out['sha256']}`
- Full input and embedded-file hashes: `build_manifest.json`.

## Sources and vintages
{chr(10).join(f"- **{k}**: {v}" for k, v in (bm.get('sources_and_vintages') or []))}

## Regenerating after a data refresh
```
python -m data_manager.chargers                                   # new charger candidate if the LCT Register or ZapMap file changed
python -m data_manager.ev_bodytype build                          # EV body-type split of the C1 release in force (buses / HGVs excluded)
python -m data_manager.review_build --out review_build/<name> --mcs-candidate <MCSC-...> --charger-candidate <EVCC-...> --ev-split <EVBT-...>
python -m data_manager.review_data_qa review_build/<name>
python -m data_manager.review_browser_test review_build/<name>
python -m data_manager.review_docs review_build/<name>
```
Or use "Build dashboard update" on the Data Manager's /data-status page. New MCS months are added through the Data Manager uploader and a
new MCS candidate is built there; nothing is edited by hand.

## Sharing restrictions
**Approved internal UK Power Networks distribution only** until a publication decision is made. The file contains aggregated counts derived
from licensed sources (MCS, ZapMap) and internal connection notifications (LCT Register), including small-area (LSOA) counts. Do not email it
outside UKPN, upload it to external services or AI tools, or publish it. It contains no meter numbers, names, addresses or credentials
(checked automatically).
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
  Source: {smmt_src}.
  {'The buses and HGVs of the baseline period are subtracted from every nowcast month (held flat; the nowcast is not split by body type).' if ev_nc.get('state') == 'adjusted' else 'Not shown by the page (stale baseline): unchanged.'}
- Forecasts: DFES / UKPN Holistic Transition trajectories as published (not changed).
- **Review v1.10 (approved by the user 2026-12-17):** (a) headline "Actual" card = the latest C1 quarter ({(ACC.get('constants') or {}).get('ev_t', '')});
  accuracy at that date with DFES / HT / HTB interpolated linearly between their 31 March anchors (elapsed days to the month end: the forecast
  files' own monthly rule; checked against their monthly rows); the EV LAEP overview uses the same date. (b) "Estimate · <month>" card = the latest
  month of the embedded SMMT-based estimate (buses / HGVs excluded), per geography and fuel; hidden without an estimate or with the Estimate
  tick-box off. (c) Monthly net change chart (replaces the quarterly chart): each C1 quarter's change (buses / HGVs excluded; the first quarter
  from the DFES 31 March 2025 value, option B) split equally over its months (exact division; decimals kept, displayed rounded); months after the
  latest C1 quarter = estimate(month) - previous month; one "Net change" line, estimate months a dashed lighter segment joined at the latest DfT month (user decision 2026-12-17); forecast bars = each forecast's monthly
  change; computed in `review_accuracy.ev_monthly_change` (unit-tested), recomputed by data QA and checked in the browser (months of each quarter add
  up to the quarter's change). (d) The cumulative net additions chart is removed. Heat pumps are compared at their latest actual month (user decision 2026-12-17).
- **Starting point at every level (Network, LA, LAEP):** {anchor_note} Every EV chart starts on 31 March 2025 from the DFES value of the
  selected geography and fuel ({anchor_txt} at Network level; from Review v1.8, option B, approved 2026-12-10, LA and LAEP charts too); every
  later point is the published C1 value (no offset), so the first-quarter change includes the C1 − DFES difference at 31 March 2025 (positive =
  a larger first-quarter step). HT and HTB are rebased to the DFES 31 March 2025 value. Where that DFES value is missing or zero (Review
  v1.8.1) there is no DFES baseline: no 31 March 2025 point (the line starts at the first published C1 value), no rebasing, no comparison.
- **Split source:** {evb.get('source') or 'not recorded'} Split QA: {evb.get('qa_summary') or 'n/a'}.
- The embedded copies of the `dashboard_comparison_*` files carry **no EV rows** (the page reads EV only from the adjusted integration
  files); their non-EV rows are byte-identical.

## Heat Pump
- Candidate `{mid}`: MCS + LCT Register (Connected only), Policy B: LCT records not confirmed as MCS duplicates are counted; confirmed
  duplicates counted once with MCS preferred; 183-day matching on MPAN + postcode + technology; uncertain matches kept and quantified.
- FY 2025/26: **{int(hpB.installs.sum()):,}** installations (EPN {int(hpB[hpB.dno=='EPN'].installs.sum()):,}, LPN {int(hpB[hpB.dno=='LPN'].installs.sum()):,}, SPN {int(hpB[hpB.dno=='SPN'].installs.sum()):,}); uncertain matches {int(hpB.from_lct_possible.sum()):,}.
- **{HP_PROV}** (D4, approved by user 2026-12-08.)
- Approved by user 2026-12-08: **repeat LCT heat pump notifications count once, never zero** (D2: same MPAN, installation date and rating,
  de-duplicated only among rows that would otherwise be counted; the first such row in register order is kept; {hp_rep.get('removed', 0):,} rows removed before matching, {hp_rep.get('removed_ukpn_connected_in_months', 0):,} of them UKPN Connected in the
  candidate months), and **LCT Register rows imported from MCS (MCS_IMPORT) are never counted as LCT additions** (D3, Heat Pump and Solar PV,
  every policy; they would have added {', '.join(f'{t} {n:,}' for t, n in sorted((mi_ex.get('would_count_policy_b') or {}).items())) or 'none'} to Policy B over the candidate months). They are
  removed before the policy matching; their MCS match rate (separate diagnostic pass) is reported for information only.
- **Reporting assumption: all Heat Pump actual installations are reported as domestic heat pump installations.** This is a project-specific
  reporting convention, not a verified source-level classification: the source records keep their own fields (MCS installation type includes
  Domestic and Commercial; MCS has no hybrid category) and nothing is removed, split or re-counted. The Domestic / Hybrid selector applies to
  DFES / NESO forecasts; installations are shown with HP Type Total.
- **Forecasts:** "Heat Pump forecasts use DFES 2026 model outputs. Local disaggregations may differ from licence-area totals due to source
  modelling and geographic coverage." UKPN Total uses the DFES 2026 workbook's own network-level totals (QC report sheet, 'Network-level
  (unrounded)', Holistic Transition), domestic and hybrid separately, for every year 2024-2050, and for the UKPN 31 March 2025 stock
  ({hpc.get('opening_2025_03_31', 0):,.1f}). The workbook gives **no EPN / LPN / SPN totals**, so licence areas, LAs and LAEPs keep the source-modelled
  (LSOA) values; the UKPN control is not redistributed and no local value is imputed. Differences are reported in QA_REPORT.md.
- **Actual vs DFES:** until Review v1.6 shown side by side with no percentage; from Review v1.7 (approved 2026-12-08) the accuracy cards show
  % variance against DFES 2026, HT and HTB on the common DFES 31 March 2025 baseline (see "Forecast accuracy" below; no Ahead / Behind wording). The
  measures are still not fully equivalent: actuals are
  gross notified installations (MCS plus LCT records not confirmed as duplicates; the domestic label is an assumption and hybrids cannot be
  identified), DFES uptake is a change in modelled stock (domestic heat pumps incl. hybrids); local DFES excludes LSOAs the heating model does
  not cover while actuals include them; and actuals are allocated by the majority-licence lookup.
- Areas with no DFES 2026 Heat Pump series ({', '.join(f'{la_names.get(c, c)} ({c})' for c in no_series)}) show actual installations and a neutral
  "no DFES 2026 series for this area" state: no zero forecast line, no position line built on a missing stock.

## Long-term forecasts to 2050 and the ED3 sensitivity (review build {bm.get('version', '')})
- **Long-Term Forecast to 2050** (EV, Heat Pump, Solar PV): the annual 31 March values of the source forecasts, plotted as published (no
  interpolation, extension or recalibration to actuals / nowcasts). Source year Y = stock or capacity at 31 March Y+1 = end of FY Y/Y+1; every
  source provides 2024-2050, so the charts run FY 2024/25 to FY 2050/51. EV and Heat Pump lines follow the Series tick-boxes and the EV Type /
  HP Type selectors. UKPN Total heat pumps (DFES) use the workbook's network-level totals; EPN / LPN / SPN, LA and LAEP use the source-modelled
  values; EV and NESO / UKPN lines at UKPN Total are EPN + LPN + SPN. Solar PV shows the DFES 2026 Holistic Transition rooftop **<= 4 kW**
  band only in MW (Review v1.9, approved by user 2026-12-10: the 4-150 kW band is no longer shown or embedded; aggregated from the workbook's
  LSOA values with the shared lookup, matching the network-level totals within 0.1 kW). EV chargers: no comparable long-term forecast (DFES forecasts vehicles).
- **ED3 sensitivity** (approved by user 2026-12-15; replaces the 45% / two-year-delay sensitivities): the sensitivity submitted in UK Power
  Networks' ED3 business plan, not a DFES scenario. Yearly UKPN totals and scaling factors as supplied by the user (2026-12-15):
  `lookups/ed3_sensitivity_factors.csv` with `lookups/ed3_sensitivity_factors.provenance.json`. **Convention:** source year Y = stock at 31 March
  Y+1, so the values run FY 2025/26 (31 March 2026) to FY 2050/51 (31 March 2051); confirmed against the supplied figures (heat pumps 2025:
  DFES LSOA sum 151,007 x 0.658897 = 99,498). Monthly values are 12 equal steps between the 31 March values; there is nothing before 31 March 2026.
- **Heat pumps:** S(LSOA, y, type) = factor(y) x DFES 2026 Holistic Transition (LSOA, y, type) for "Domestic heat pump" (Lct_BB005) and
  "Domestic hybrid heat pump" (Lct_BB006), sheet "Domestic Heating" of the heating workbook (the sealed candidate's); summed over UKPN LSOAs
  (majority licence area in the shared lookup) to LA, LAEP, licence area and UKPN Total. UKPN Total = the LSOA sum (approved 2026-12-15), so
  in the ED3 sensitivity chart the original DFES line at UKPN Total is the LSOA sum, while the long-term chart and the monthly charts keep the
  workbook's network-level DFES totals (unchanged). Shown for every HP Type (Total, heat pumps, hybrids). Build-blocking QA: UKPN within 0.1%
  of the supplied total every year.
- **Electric vehicles (option (a), approved 2026-12-15; extended by the user 2026-12-15 to every battery-electric class):** f_eff(y) =
  supplied UKPN BEV-cars total(y) / sum over UKPN LSOAs of DFES 2026 Holistic Transition "BEV Cars" (sheet "cars" of the car / van workbook).
  BEV S(LSOA, y) = f_eff(y) x DFES BEV cars(LSOA, y) + DFES BEV vans, taxis, PHVs and motorcycles (LSOA, y); PHEV S = DFES PHEV cars + vans
  (unchanged); EV Total S = BEV S + DFES PHEV. The classes and sheets are exactly those of the dashboard's DFES BEV / PHEV lines
  (`integration_runner/dashboard_integration/anchors.py:116-122`, `config.py:66-76`); the build checks that the DFES BEV / PHEV rebuilt from
  them equal the dashboard's DFES anchors at every geography. LSOA values are summed to LA, LAEP, licence area and UKPN Total. The supplied
  factor applied directly to the cars distribution misses the supplied totals by 0.05-0.36%, so the effective factor is used and the UKPN cars
  component equals the supplied total exactly; f_eff is reported next to the supplied factor (table below). Build-blocking QA: cars component
  UKPN = supplied total (<= 0.001%); |f_eff / supplied factor - 1| <= 1% (wrong source); DFES BEV - S BEV = (1 - f_eff) x DFES BEV cars and
  S PHEV = DFES PHEV at every geography (<= 0.01). Where f_eff exceeds 1 (the years with a negative reduction in the table below) the
  sensitivity is above DFES by (f_eff - 1) x DFES BEV cars. Shown with EV Type BEV and Total, labelled "ED3 sensitivity"; hidden for EV Type PHEV
  (plug-in hybrids are unchanged from DFES; the series key says so).
- **Where it is shown:** an overlay on the Heat Pump monthly and installed-stock charts and on the EV stock and monthly net change charts (the
  sensitivity's change each month from April 2026), clipped to each chart's period (latest actual / estimate month) with the "Sensitivity"
  tick-box (the EV cumulative chart was removed in Review v1.10); a purple line on the long-term chart (FY 2025/26 to FY 2050/51, with the tick-box);
  and the ED3 sensitivity chart and table (FY 2025/26 to FY 2050/51: original DFES on the same LSOA basis, yearly factor, sensitivity,
  additions). Calculated in `data_manager/review_forecasts.py` (unit-tested), embedded once; LSOA level shows no long-term or sensitivity charts.
- **Actuals charts end at the latest actual month** (Review v1.5), detected from the data each build embeds (not hard-coded): Heat Pump
  {cut.get('hp_actual')}, Solar PV {cut.get('solar_actual')}, EV chargers {cut.get('chargers_actual')} (ZapMap public listings to {cut.get('zapmap_listed')}, blank after),
  EV C1 actuals {cut.get('ev_actual')} and SMMT nowcast {cut.get('ev_nowcast')} (the EV charts end at the nowcast month while it is shown, otherwise
  at the latest actual). DFES, NESO and sensitivity overlays on those charts are clipped to the same month; the source forecasts are not truncated.
  When a new candidate adds months, the charts extend automatically.

## Forecast monthly interpolation (Heat Pump; review build {bm.get('version', '')})
- DFES 2026 and NESO values are annual stocks anchored at 31 March (regulatory year Y = stock at 31 March Y+1; source_year 2024 -> 31 March
  2025). The live monthly files interpolate between anchors by elapsed calendar days, so monthly additions vary with month length (for
  example EPN 3,007 / 3,108 / 2,807 in 30-day / 31-day months / February 2026), which showed as a zig-zag in the monthly charts.
- This review build rebuilds every non-anchor month at DNO, LA and LAEP grain from the files' own anchors with 12 equal steps:
  value = A(start) + (A(end) - A(start)) x months elapsed / 12. Anchors and all other fields are unchanged; declines between anchors are
  preserved; monthly additions are constant within each regulatory year and change only in April; cumulative stock never resets.
- Domestic and hybrid DFES series are interpolated separately (the HP Type selector chooses domestic, hybrid or their sum). EV forecasts
  are unchanged (they use the same elapsed-day convention; not in scope). The live files are untouched.
- Solar PV references were already linear: the <= 4 kW band's monthly value is (31 March end - 31 March start) / 12.

## Solar PV (Review v1.9.1 — Review v1.9 approved by user 2026-12-10; fallback b approved by user 2026-12-14; review builds only)
- **Units:** MCS Total Installed Capacity is **kW** (not kWp DC) and LCT Register Generation_Rating is kW (unit-converted); both are added
  into one series.
- **Size filter:** only installations of **4 kW or less** count, per record (MCS capacity <= 4.0 kW; LCT Generation_Rating <= 4.0 kW).
  Installations above 4 kW or without a usable capacity (blank, unparseable or zero) are excluded. FY 2025/26 excluded: MCS above 4 kW
  **{sx('MCS_ABOVE_4KW'):,}**, MCS unknown capacity **{sx('MCS_CAPACITY_UNKNOWN'):,}**; LCT (not MCS duplicates) above 4 kW **{sx('LCT_ABOVE_4KW'):,}**,
  unknown **{sx('LCT_CAPACITY_UNKNOWN'):,}**.
- **Data-quality note:** records under 0.5 kW are counted (614 FY-wide); they are likely unit or entry errors but are allowed by the
  "0 < kW <= 4" rule.
- **Solar PV = MCS <= 4 kW + LCT Register additions <= 4 kW** (one series, kW and installations; the MCS / LCT split is in the hover and the
  Composition card). FY 2025/26 (UKPN): **{int(sget('SOLAR_TOTAL_LE4', 'installs')):,}** installations, {sget('SOLAR_TOTAL_LE4', 'kw'):,.0f} kW =
  MCS {int(sget('SOLAR_MCS_LE4', 'installs')):,} ({sget('SOLAR_MCS_LE4', 'kw'):,.0f} kW) + LCT additions {int(sget('SOLAR_LCT_ADDITIONS_LE4', 'installs')):,}
  ({sget('SOLAR_LCT_ADDITIONS_LE4', 'kw'):,.0f} kW; {int(sget('SOLAR_LCT_ADDITIONS_LE4', 'lct_in_fallback_months')):,} of them dated in fallback months).
- **De-duplication (Solar PV only):** an LCT Register solar record (Connected, UKPN, valid date, not MCS_IMPORT) is not counted when its
  valid 13-digit MPAN has an MCS solar record in **any** registered month ({mman['months'][0]} to {mman['months'][-1]}), whatever its date or size.
  FY 2025/26: {sx('LCT_MCS_MPAN_DUPLICATE'):,} LCT records removed this way. **Fallback b (approved by user 2026-12-14):** an LCT record
  not removed by MPAN is also a duplicate when it is a Policy B POSSIBLE match to an MCS solar record whose MPAN is unusable (MPAN not valid,
  or dated in a month whose MCS MPANs are unusable: {', '.join(sol_sum.get('fallback_months') or []) or 'none'}; {int(sol_sum.get('mcs_unusable_mpan_records') or 0):,}
  such MCS records), whatever the LCT record's own month. Exact criteria: Solar PV on both sides; the same non-blank postcode; installation
  dates at most 183 days apart; no capacity conflict (when both capacities are known, LCT Generation_Rating / MCS Total Installed Capacity
  between 0.5 and 2.0 inclusive; an unknown MCS capacity is no evidence either way, as in Policy B POSSIBLE). One-to-one: each MCS record
  removes at most one LCT record (closest date, then closest capacity, then LCT Key, then MCS record id); a valid MPAN in an unusable month
  that already removed an LCT record by MPAN is not used again; MCS exact-duplicate rows are not used.
  FY 2025/26: {sx('LCT_FALLBACK_POLICY_B_DUPLICATE'):,} further LCT records removed (all sizes; pairs in solar_le4_fallback_pairs.csv of the candidate).
  {_solar_removed_md(sol_sum, dq)}
  LCT additions count only in months the LCT Register vintage covers in full. Heat pumps keep Policy B unchanged.
- The **G98 / G99** classification is no longer used or shown (the candidate keeps it as diagnostic output).
- DFES 2026 Holistic Transition rooftop **<= 4 kW band only** is a **reference line** (the 4-150 kW band is removed). No Ahead/Behind, no
  percentage of DFES and no DFES-opening-based installed-capacity position is shown. Provisional months are flagged as before.
- Utility-scale (>= 1 MW) ECR solar stays a separate series (embedded series files), not on the main charts.

## EV Chargers (new review candidate `{cid}`)
| Series | Unit | FY 2025/26 (UKPN) |
|---|---|---|
| Domestic notified chargers (LCT Register, Connected; Property_Type Domestic, or blank with rating <= 7.6 kW or unknown) | chargers (devices) | **{int(pvs.loc['PRIVATE_DOMESTIC','chargers']):,}** |
| Non-domestic or unknown-property notified chargers (incl. blank Property_Type above 7.6 kW) | chargers | {int(pvs.loc['PRIVATE_NONDOMESTIC_OR_UNKNOWN','chargers']):,} |
| V2G (bidirectional) chargers | chargers | {int(pvs.loc['V2G','chargers']) if 'V2G' in pvs.index else 0:,} |
| Public devices first listed on ZapMap | devices | {int(fy(fl).devices_first_listed.sum()):,} |
| Public connectors first listed on ZapMap | connectors | {int(fy(fl).connectors_first_listed.sum()):,} |
| Public charging at the ZapMap snapshot ({cman['zapmap']['latest_added'][:10]}) | locations / devices / EVSEs / connectors | {int(sn.locations.sum()):,} / {int(sn.devices.sum()):,} / {int(sn.evses.sum()):,} / {int(sn.connectors.sum()):,} |

- The live dashboard's EV Charger series added LCT notifications (<= 7.6 kW) and ZapMap **connectors** into one count (FY 60,931). The review
  build replaces it with domestic notified chargers and shows public charging as separate traces in its own units.
- Legacy 7.6 kW cut-off removed: {int(pvs.loc['PRIVATE_DOMESTIC','above_7_6kw']):,} domestic chargers above 7.6 kW (3-phase 11 / 22 kW) are now kept.
- **Blank property type (D1, approved by user 2026-12-08):** a Connected charger whose Property_Type is blank is domestic when its rating is
  7.6 kW or less or unknown, otherwise non-domestic; "Domestic" and "Non Domestic" are used as recorded and any other value (e.g. "Unknown")
  stays non-domestic / unknown. FY 2025/26 (UKPN) domestic by route: Property_Type Domestic {rt('PROPERTY_TYPE_DOMESTIC'):,}; blank, <= 7.6 kW
  {rt('BLANK_RATING_LE_7_6KW'):,}; blank, rating unknown {rt('BLANK_RATING_UNKNOWN'):,}. Non-domestic: blank, > 7.6 kW {rt('BLANK_RATING_ABOVE_7_6KW'):,};
  Non Domestic {rt('PROPERTY_TYPE_NON_DOMESTIC'):,}; other {rt('PROPERTY_TYPE_OTHER'):,}. Over the whole candidate {dcl.get('blank_share', 0):.1%} of counted
  Connected chargers have a blank Property_Type; the domestic share is {dcl.get('domestic_share', 0):.1%} (Property_Type Domestic alone:
  {dcl.get('domestic_share_property_type_only', 0):.1%}).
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

{acc_md}
{multi_fy}
## Vintages and provisional periods
- MCS sources {mman['months'][0]} to {mman['months'][-1]}; LCT Register vintage {mman['lct_register']['latest_modified']}; ZapMap snapshot {cman['zapmap']['latest_added'][:10]}.
- Heat Pump / Solar provisional months: {prov}.
- EV Charger provisional months: {cprov}.

## Outstanding limitations
- 378 MCS records in UKPN postcode districts still have unmatched postcodes (listed, not counted).
- DFES 2026 heating model coverage (QA_REPORT.md, "Heat Pump DFES controls and coverage"); DFES 2026 solar shows an unusual EPN step (with the DFES team).
- {mpan_txt} (duplicates there matched on postcode, date and capacity only).
- ZapMap: {cman['zapmap']['scope'].get('POSTCODE_NOT_IN_LOOKUP', 0):,} connectors (mostly Scotland / Northern Ireland) have postcodes outside the England / Wales lookup; GB-wide file filtered to UKPN by postcode.
- LSOA view (review only): main series only (public charging lines and the Solar PV MCS / LCT Register split are shown at Network, LA and LAEP levels); no EV
  vehicle data at LSOA.
- LAEP coverage: {cov_text} LAEP figures are not comparable with UKPN totals and are never shown as a share of them.
- Repeat-notification rule for chargers (same MPAN, date and rating = one charger) is an assumption for review; status is not part of the
  charger key: where the first row in register order is not Connected, the repeat is not counted. Heat pumps (D2, approved 2026-12-08) count
  a repeat once, never zero: only rows that would otherwise be counted (Connected, UKPN, valid date, not MCS_IMPORT) are de-duplicated.
- {HP_PROV}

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
    lay_rows = "\n".join(f"| {r['viewport']} | {r['view']} | {'PASS' if r['ok'] else 'FAIL'} | {len(r.get('charts') or [])} | "
                         f"{'; '.join(c['id'] + ': ' + ', '.join(c['overlaps']) for c in r.get('charts') or [] if c.get('overlaps')) or 'none'} | "
                         f"{', '.join('`browser_test/' + f + '`' for f in r.get('screenshots') or [])} |" for r in bt.get("layout") or [])
    qa = f"""# QA report (review build)

Output `{html_name}`: {out['bytes']:,} bytes, SHA-256 `{out['sha256']}`; {bm['embedded_uncompressed_bytes']:,} bytes of data embedded (gzip).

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

### Legend / axis layout check (Review v1.7, A2)
Plotly's rendered DOM boxes (legend vs plot area, x / y tick labels and axis titles; legend and tick labels inside the chart) at each viewport;
125% zoom on a 1366 x 768 screen is emulated as a 1093 x 614 CSS-pixel viewport at device scale factor 1.25.

| Viewport | View | Result | Charts | Overlaps | Screenshots |
|---|---|---|---|---|---|
{lay_rows or '| (browser layout check not run) | | | | | |'}

## Long-term forecasts and the ED3 sensitivity (values embedded in the page)
{lt_tabs}

## Heat Pump DFES controls and coverage (reported here, not on the dashboard)
Source: `{os.path.basename(hpc.get('source', {}).get('workbook', ''))}` (SHA-256 `{hpc.get('source', {}).get('sha256', '')[:16]}...`), sheet "QC report",
{hpc.get('source', {}).get('rows', '')}. Licence-area values are the source's own LSOA outputs summed by majority licence area; the source
provides no EPN / LPN / SPN totals. Differences are not reconciled or allocated. Full table (2024-2050): `hp_dfes_control_qa.csv`.

| 31 March | Type | UKPN network-level (used for UKPN Total) | EPN | LPN | SPN | EPN+LPN+SPN | network - sum | sum of LAs | sum of LAEPs |
|---|---|---|---|---|---|---|---|---|---|
{ctab}

LAEP coverage: {cov_text} The LAEP sum is therefore a subset of UKPN.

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

1. [ ] The header ("{pg.get('title', 'LAEP Low Carbon Technology Dashboard')}", "Updated {pg.get('updated', '')}", latest data per technology),
       the plain-English notes and the provisional notes are clear; no internal wording is visible.
2. [ ] EV vehicles: C1 actuals and the SMMT provisional nowcast exclude buses and HGVs (lower than the live dashboard by the excluded
       amounts in QA_REPORT.md); forecasts unchanged. The note "{ev_note}" is clear.
3. [ ] Heat Pump: installations reported as "domestic heat pump installations" (reporting convention); the accuracy cards (actual = DFES
       31 March 2025 stock + provisional FY 2025/26 installations, % variance against DFES 2026 / HT / HTB, actual ÷ forecast additions) read clearly.
4. [ ] Heat Pump: UKPN Total DFES lines use the DFES 2026 network-level totals; EPN / LPN / SPN, LA and LAEP lines use the source model's local
       values. Areas without a DFES series (North Northamptonshire, Chichester) read clearly.
5. [ ] Solar PV (Review v1.9.1): installations of 4 kW or less only, MCS + LCT Register additions (LCT records whose meter has no MCS solar
       record and that are not a postcode / date / capacity match to an MCS solar record with an unusable MPAN), capacity in kW, one series
       with the MCS / LCT split in the hover and the Composition card; DFES ≤4 kW band as a reference only.
6. [ ] EV Chargers: domestic charger notifications (de-duplicated) as the main series; public charging as ZapMap devices / EVSEs / connectors
       / locations, first listed, snapshot {cman['zapmap']['latest_added'][:10]}.
7. [ ] Spot-check at least one LA, one LAEP and one LSOA you know well.
7a. [ ] Long-Term Forecast to 2050 (EV, Heat Pump, Solar PV) and the ED3 sensitivity (approved 2026-12-15: DFES 2026 Holistic Transition x
        the supplied yearly factor; heat pumps incl. hybrids at every HP Type; electric vehicles with EV Type BEV and Total: battery-electric
        cars scaled, other battery-electric vehicles and plug-in hybrids as in DFES; hidden for PHEV)
        are clear and clearly separate from official DFES scenarios.
7b. [ ] Review v1.7: short legend names (Actual, DFES 2026, HT, HTB, Estimate, ED3 sensitivity) with the series key and hover descriptions;
        no legend / axis overlap on your screen (also at 125% zoom); selector tooltips.
7c. [ ] Review v1.8 / v1.8.1: EV actual = published C1 after a DFES 31 March 2025 start (the first-quarter change includes the C1 − DFES
        difference at 31 March 2025, signed; note, hover and annotation show it per area); HT / HTB start at the DFES 31 March 2025 value ("HT / HTB
        rebased", default; "as published" switch). Areas with a missing or zero DFES 31 March 2025 value (e.g. North Northamptonshire, Chichester)
        show no 31 March 2025 point and "no DFES baseline".
7d. [ ] Review v1.7: accuracy cards (EV, Heat Pump) — % variance, RAG (provisional thresholds), closest forecast, LAEP effect (HT vs HTB) and
        tRESP effect (DFES vs HT) — and the "LAEP accuracy overview" tab (LAEPs counted on one LSOA list; Hounslow counted since Review v1.10,
        control group, area-split test, caveats).
7e. [ ] Review v1.10: EV "Actual" card at the latest DfT quarter, forecasts interpolated to that date; "Estimate · <month>" card (provisional);
        notes below the charts; EV stock chart first, then the monthly net change line (estimate months dashed); heat pump cards at the latest month; no cumulative chart; hover labels
        stay on screen near the right edge; "Home chargers (actual)" on the charger views; switching to Local Authority / LAEP / LSOA opens an
        area at once; no repeated councils in the Local Authority list.
8. [ ] Months after March 2026 (if present): cumulative lines continue without a step or reset in April 2026; FY 2025/26 cards plus the
       "FY ... to Date" card read clearly (see "Months after March 2026" in METHODOLOGY_AND_LIMITATIONS.md).
9. [ ] Anything missing that you need before a publication decision.
"""
    for n, t in (("README.md", readme), ("METHODOLOGY_AND_LIMITATIONS.md", meth), ("QA_REPORT.md", qa), ("REVIEW_CHECKLIST.md", chk)):
        with open(os.path.join(out_dir, n), "w", encoding="utf-8", newline="\n") as f:
            f.write(t)


if __name__ == "__main__":
    write(os.path.abspath(sys.argv[1]))
    print("written")

"""
Browser test of the packaged review HTML: drives headless Edge (or Chrome) over the DevTools protocol with a minimal
stdlib WebSocket client. The browser is forced offline (network emulation + dead proxy); the page's own #selftest walks
all four technologies across Network / LA / LAEP selections; console errors, exceptions and any non-file network
request are recorded; screenshots (desktop and phone width) are saved.

  python -m data_manager.review_browser_test <review_dir> [--browser "C:\\...\\msedge.exe"]
     -> <review_dir>/browser_test/browser_test_results.json and *.png
"""
import base64, json, os, socket, struct, subprocess, sys, tempfile, time, urllib.request
PORT = 9339


class WS:
    def __init__(self, url):
        host, rest = url[len("ws://"):].split("/", 1)
        h, p = host.split(":")
        self.s = socket.create_connection((h, int(p)), timeout=600)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET /{rest} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.s.recv(4096)
        assert b" 101 " in buf.split(b"\r\n")[0], buf[:200]
        self.rest = buf.split(b"\r\n\r\n", 1)[1]
        self.id = 0
        self.events = []

    def _recv_exact(self, n):
        while len(self.rest) < n:
            chunk = self.s.recv(1 << 20)
            if not chunk:
                raise ConnectionError("closed")
            self.rest += chunk
        out, self.rest = self.rest[:n], self.rest[n:]
        return out

    def _frame(self):
        b1, b2 = self._recv_exact(2)
        ln = b2 & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", self._recv_exact(2))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", self._recv_exact(8))[0]
        return b1 & 0x0F, b1 & 0x80, self._recv_exact(ln)

    def recv(self):
        data, op0 = b"", None
        while True:
            op, fin, payload = self._frame()
            if op == 9:
                continue
            op0 = op0 if op == 0 else op
            data += payload
            if fin:
                return json.loads(data.decode("utf-8"))

    def send(self, method, **params):
        self.id += 1
        msg = json.dumps({"id": self.id, "method": method, "params": params}).encode()
        hdr = bytes([0x81])
        n = len(msg)
        hdr += bytes([0x80 | n]) if n < 126 else (bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536 else bytes([0x80 | 127]) + struct.pack(">Q", n))
        mask = os.urandom(4)
        self.s.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(msg)))
        while True:
            m = self.recv()
            if m.get("id") == self.id:
                return m.get("result", m)
            self.events.append(m)


def shot(ws, path):
    r = ws.send("Page.captureScreenshot", format="png")
    if "data" not in r:
        return str(r)[:300]
    open(path, "wb").write(base64.b64decode(r["data"]))
    return None


def evaluate(ws, expr):
    r = ws.send("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
    return (r.get("result") or {}).get("value")


def wait_for(ws, expr, timeout):
    t = time.time()
    while time.time() - t < timeout:
        v = evaluate(ws, expr)
        if v:
            return v, time.time() - t
        time.sleep(1)
    return None, time.time() - t


def ev_exclusion_checks(out_dir, st):
    """Runner checks (independent of the page and of data_manager.review_ev_exclusion): the EV values the page PLOTTED in the
    self-test = live C1 / SMMT values minus the Buses + HGV of the sealed split named in build_manifest.json, read straight
    from the split's CSVs and the live files (review builds exclude buses and HGVs, approved 2026-12-03)."""
    import pandas as pd
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    integ = os.path.join(repo, "project", "output_processed", "integration")
    bm = json.load(open(os.path.join(out_dir, "build_manifest.json"), encoding="utf-8"))
    evb = bm.get("ev_bodytype")
    if not evb:
        return [{"check": "[runner] EV body-type split recorded in build_manifest.json", "passed": False}]
    lv = {"Network": ("DNO", "ev_actuals_dno.csv", "install_count", "smmt_nowcast_dno.csv", "ev_bodytype_dno.csv"),
          "LA": ("LAD22CD", "ev_actuals_la.csv", "value", "smmt_nowcast_la.csv", "ev_bodytype_la.csv"),
          "LAEP": ("LAEP", "ev_actuals_laep.csv", "value", "smmt_nowcast_laep.csv", "ev_bodytype_laep.csv")}
    smm = json.load(open(os.path.join(integ, "smmt_nowcast_manifest.json"), encoding="utf-8"))
    ndir = integ                      # SMMT nowcast source (approved by user 2026-12-17): the candidate recorded in the build manifest, else live
    sn = bm.get("smmt_nowcast") or {}
    if sn.get("source") == "candidate":
        ndir = sn["candidate_dir"] if os.path.isabs(sn["candidate_dir"]) else os.path.join(repo, sn["candidate_dir"])
        smm = json.load(open(os.path.join(ndir, "manifest.json"), encoding="utf-8"))
    meta = json.load(open(os.path.join(integ, "metadata.json"), encoding="utf-8"))
    shown = smm.get("baseline_period") == meta.get("latest_actual_period")
    exp, live_v = {}, {}
    for level, (geo, fa, col, fn, fs) in lv.items():
        sp = pd.read_csv(os.path.join(evb["dir"], fs), dtype={geo: str})
        sp = sp[sp[geo] != "UKPN"] if level == "Network" else sp
        bh = sp[sp.BodyType.isin(["Buses", "HGV"])].groupby(["period", geo, "Fuel"]).ev_count.sum()
        a = pd.read_csv(os.path.join(integ, fa), dtype={geo: str})
        a["bh"] = [int(bh.get((p, g, f), 0)) for p, g, f in zip(a.period, a[geo], a.EV_Type)]
        n = pd.read_csv(os.path.join(ndir, fn), dtype={geo: str}) if shown else pd.DataFrame(columns=[geo, "EV_Type", "period", "value"])
        n["bh"] = [int(bh.get((smm.get("baseline_period"), g, f), 0)) for g, f in zip(n[geo], n.EV_Type)]
        exp[level] = (geo, a.rename(columns={col: "live"})[["period", geo, "EV_Type", "live", "bh"]],
                      n.rename(columns={"value": "live"})[["period", geo, "EV_Type", "live", "bh"]])

    def want(level, area, fuel):
        geo, a, n = exp[level]
        sel = (lambda d: d if area == "UKPN Total" else d[d[geo] == area]) if level == "Network" else (lambda d: d[d[geo] == area])
        f = (lambda d: d) if fuel == "Total" else (lambda d: d[d.EV_Type == fuel])
        A, N = f(sel(a)), f(sel(n))
        return ({p: int(g.live.sum() - g.bh.sum()) for p, g in A.groupby("period")}, {p: int(g.live.sum() - g.bh.sum()) for p, g in N.groupby("period")},
                {p: int(g.live.sum()) for p, g in A.groupby("period")})

    def trace(c, name, chart="stockChart"):
        return next((t for t in ((c.get("raw") or {}).get(chart) or []) if t.get("name") == name), None)

    def at(t, p):
        xs = [x[:7] for x in t["x"]]
        return t["y"][xs.index(p)] if p in xs else None

    # Network 31 March 2025 starting point: the live DFES opening stock as published (user decision 2026-12-03; not reduced). v1.8 (option B,
    # approved 2026-12-10): every EV actual line starts at the DFES 31 March 2025 value of its own geography and fuel (LA / LAEP too); every later
    # point is the published value (live - Buses - HGV), with no offset; the SMMT nowcast is published too
    fcs = {}
    for level, (geo, *_rest) in lv.items():
        f_ = pd.read_csv(os.path.join(integ, f"monthly_forecast_{ {'Network': 'dno', 'LA': 'la', 'LAEP': 'laep'}[level]}.csv"), dtype={"period": str, geo: str}, low_memory=False)
        fcs[level] = f_[(f_.forecast_source == "DFES") & (f_.period == "2025-03")]
    fc = fcs["Network"]

    def anchor(area, fuel, level="Network"):
        geo = lv[level][0]
        x = fcs[level] if (level == "Network" and area == "UKPN Total") else fcs[level][fcs[level][geo] == area]
        return float((x if fuel == "Total" else x[x.EV_Type == fuel]).value.sum())

    near = lambda x, y: x is not None and abs(x - y) <= 1e-6 * max(1, abs(y))
    cases = [c for c in st.get("cases", []) if not c.get("missing") and c.get("tech") == "EV Vehicles" and c.get("level") in lv
             and not any(k in c.get("label", "") for k in ("nowcast off", "sensitivity off", "as published"))]
    bad, n_pts = [], 0
    for c in cases:
        area = c["area"] if c["level"] == "Network" else (c["la"] if c["level"] == "LA" else c["laep"])
        fuel = c.get("subtype") or "Total"
        A, N, _ = want(c["level"], area, fuel)
        d0 = anchor(area, fuel, c["level"])
        t = trace(c, "Estimated EV stock")
        for p, v in A.items():
            if p == "2025-03" and d0 == 0:                   # v1.8.1 (F1): zero / missing DFES 31 March 2025 -> no point there (never zero)
                n_pts += 1
                if t is None or at(t, p) is not None:
                    bad.append(f"{c['label']} {p}: page {None if t is None else at(t, p)} vs expected no point (no DFES baseline)")
                continue
            v = d0 if p == "2025-03" else v                   # option B: 2025-03 = the DFES value exactly; later = published
            n_pts += 1
            if t is None or not near(at(t, p), v):
                bad.append(f"{c['label']} {p}: page {None if t is None else at(t, p)} vs expected {v}")
        nt = trace(c, "SMMT provisional nowcast")
        for p, v in N.items():
            n_pts += 1
            if nt is None or not near(at(nt, p), v):
                bad.append(f"{c['label']} nowcast {p}: page {None if nt is None else at(nt, p)} vs expected {v}")
    A, N, L = want("Network", "UKPN Total", "Total")
    last = meta.get("latest_actual_period")
    uk = next((c for c in cases if c["level"] == "Network" and c["area"] == "UKPN Total" and c.get("subtype") == "Total"), None)
    t = trace(uk, "Estimated EV stock") if uk else None
    kp = " | ".join((uk or {}).get("kpis") or [])
    a0 = anchor("UKPN Total", "Total")
    nb = trace(uk, "Net change", "monthlyChart") if uk else None      # v1.10: monthly net change (the cumulative chart was removed)
    exp_cum, exp_q1 = A.get(last, 0) - a0, A.get("2025-06", 0) - a0       # both include the C1 - DFES difference at 31 March 2025
    q1 = None if nb is None else sum((at(nb, m) or 0.0) for m in ("2025-04", "2025-05", "2025-06"))
    cum = None if nb is None else sum(v for x, v in zip(nb.get("x", []), nb.get("y", [])) if v is not None and x[:7] <= last)
    c1d = A.get("2025-03", 0) - a0
    zero_cases = sorted({f"{c['level']} {c['la'] if c['level'] == 'LA' else c['laep'] if c['level'] == 'LAEP' else c['area']} {c.get('subtype') or 'Total'}"
                         for c in cases if anchor(c["area"] if c["level"] == "Network" else (c["la"] if c["level"] == "LA" else c["laep"]), c.get("subtype") or "Total", c["level"]) == 0})
    return [
        {"check": "[runner] EV stock and SMMT nowcast points plotted at every Network / LA / LAEP case and EV Type: 31 March 2025 = the DFES value "
                  "of the geography as published (v1.8.1: no point where that DFES value is zero or missing); later points and the nowcast = the "
                  "published values (live - Buses - HGV of the split), no offset (recomputed from the split CSVs and the live files)",
         "passed": bool(cases) and not bad, "points": n_pts, "cases": len(cases), "no_dfes_baseline_cases": zero_cases, "mismatches": bad[:10]},
        {"check": f"[runner] UKPN Total EV stock 2026-03: C1 {L.get('2026-03', 0):,} - {L.get('2026-03', 0) - A.get('2026-03', 0):,} buses/HGVs "
                  f"= {A.get('2026-03', 0):,} plotted as published; {last}: {A.get(last, 0):,} (shown on the actual card)",
         "passed": t is not None and near(at(t, "2026-03"), A.get("2026-03", 0)) and near(at(t, last), A.get(last, 0)) and f"{A.get(last, 0):,}" in kp,
         "page_2026_03": None if t is None else at(t, "2026-03"), "page_latest": None if t is None else at(t, last), "kpis": kp[:300]},
        {"check": f"[runner] UKPN Total 31 March 2025 starting point = DFES opening stock as published {a0:,.0f} (exact); first-quarter change to 2025-06 "
                  f"= {exp_q1:,.0f} (C1 growth {A.get('2025-06', 0) - A.get('2025-03', 0):,.0f} plus the C1 - DFES difference {c1d:+,.0f}) = the April-June 2025 "
                  f"monthly net change bars; the monthly bars to {last} add up to the net additions since 31 March 2025 = {exp_cum:,.0f}",
         "passed": t is not None and at(t, "2025-03") == a0 and q1 is not None and near(q1, exp_q1) and cum is not None and near(cum, exp_cum),
         "page_anchor": None if t is None else at(t, "2025-03"), "page_q1_months_sum": q1, "page_months_sum_to_latest": cum},
        nowcast_source_check(uk, trace, smm, sn, shown),
    ]


def nowcast_source_check(uk, trace, smm, sn, shown):
    """[runner] the UKPN Total nowcast the page plotted covers exactly the months of the SMMT nowcast source named in build_manifest.json
    (the selected candidate, approved by user 2026-12-17, else the live nowcast files)."""
    src = f"candidate {sn.get('candidate_id')}" if sn.get("source") == "candidate" else "live nowcast files"
    want = list(smm.get("nowcast_months") or []) if shown else []
    nt = trace(uk, "SMMT provisional nowcast") if uk else None
    got = sorted({x[:7] for x in (nt or {}).get("x", [])} - {smm.get("baseline_period")})
    return {"check": f"[runner] SMMT nowcast plotted (UKPN Total) for exactly the months of the {src}: "
                     f"{want[0] if want else '-'} to {want[-1] if want else '-'}",
            "passed": uk is not None and got == want, "page_months": got, "source_months": want}


def accuracy_checks(out_dir, st):
    """Runner checks: the accuracy cards and the LAEP overview the page RENDERED = the figures review_data_qa recomputed independently
    (data_qa_results.json, 'accuracy')."""
    dq = json.load(open(os.path.join(out_dir, "data_qa_results.json"), encoding="utf-8")) if os.path.exists(os.path.join(out_dir, "data_qa_results.json")) else {}
    q = dq.get("accuracy") or {}
    if not q:
        return [{"check": "[runner] accuracy cards vs data QA: data_qa_results.json with 'accuracy' present", "passed": False}]
    near = lambda x, y: x is not None and y is not None and abs(float(x) - float(y)) <= 1e-6 * max(1, abs(float(y)))
    bad, n = [], 0
    for c in st.get("cases", []):
        if c.get("missing") or c.get("level") != "Network" or c.get("subtype") != "Total" or c.get("sensOn") is False:
            continue
        tech = {"EV Vehicles": "ev", "Heat Pump": "hp"}.get(c.get("tech"))
        if not tech:
            continue
        T = (q.get("ev_t") or "2026-03") if tech == "ev" else (q.get("hp_t") or "2026-03")      # v1.10: EV latest DfT quarter; heat pumps latest month (D)
        w = ((q.get("network") or {}).get(tech) or {}).get(c["area"], {}).get(T)
        acc = (c.get("cards") or {}).get("acc") or {}
        n += 1
        if not w or not near((acc.get("actual") or {}).get("value"), w["actual"]):
            bad.append(f"{c['label']} actual")
            continue
        for s in ("dfes", "ht", "htb"):
            if not near((acc.get(s) or {}).get("pct"), w[f"{s}_pct"]) or not near((acc.get(s) or {}).get("forecast"), w[s]):
                bad.append(f"{c['label']} {s}")
        eff = (c.get("cards") or {}).get("effects") or {}
        if eff.get("laep") != w["laep_effect"] or eff.get("tresp") != w["tresp_effect"] or (acc.get("closest") or {}).get("value") != w["closest"]:
            bad.append(f"{c['label']} closest / effects")
    ov_bad = []
    for tech in ("ev", "hp"):
        rows = ((st.get("overview") or {}).get(tech) or {}).get("laep") or []
        want = {r["laep"]: r for r in (q.get("laep") or {}).get(tech, [])}
        if len(rows) != len(want) or not rows:
            ov_bad.append(f"{tech}: {len(rows)} rows rendered vs {len(want)} recomputed")
            continue
        for r in rows:
            w = want.get(r["laep"])
            exp = [w[s] for s in ("dfes", "ht", "htb") if w and w[s] is not None] + [w[f"{s}_split"] for s in ("dfes", "ht", "htb") if w and w[f"{s}_split"] is not None]
            if not w or len(r["pct"]) != len(exp) or not all(near(a, b) for a, b in zip(r["pct"], exp)) or r["excluded"] != w["excluded"] \
                    or r["effects"][:4] != [w["laep_effect"], w["tresp_effect"], w["laep_effect_split"], w["tresp_effect_split"]]:
                ov_bad.append(f"{tech} {r['laep']}")
    summ = {t: {g: v for g, v in (q.get("summary") or {}).get(t, {}).get("groups", {}).items()} for t in ("ev", "hp")}
    # v1.8 (P3): closer / equal / further counts of both effects (rebased and area-split) as rendered (data-* attributes) = data QA's counts
    cnt_ok = lambda w, s: all(str(w.get(f"{k}_{e}_{b}")) == str((s.get("counts") or {}).get(f"{k}{b.capitalize()}{e.capitalize()}"))
                              for k in ("laep", "tresp") for b in ("raw", "split") for e in ("closer", "equal", "further", "unavailable"))
    sbad = [f"{t} {s.get('group')}" for t in ("ev", "hp") for s in ((st.get("overview") or {}).get(t) or {}).get("summary") or []
            if summ[t].get(s["group"], {}).get("ht_closer_raw") != s["htCloserRaw"] or summ[t].get(s["group"], {}).get("ht_closer_split") != s["htCloserSplit"]
            or not cnt_ok(summ[t].get(s["group"], {}), s)]
    return [{"check": "[runner] accuracy cards at UKPN Total / EPN / LPN / SPN (EV at the latest DfT quarter: actual published, forecasts interpolated, HT / HTB rebased; Heat Pump at the latest month, forecasts interpolated) = data QA's independent recalculation (actual, forecasts, "
                      "% variance, closest, LAEP and tRESP effects)", "passed": n >= 8 and not bad, "cases": n, "mismatches": bad[:10]},
            {"check": "[runner] LAEP overview tables rendered (EV and Heat Pump) = data QA's independent recalculation (% variance with HT / HTB rebased and "
                      "area-split, effects, LAEP exclusions from the LSOA-list check, closer / equal / further counts of both effects by group)", "passed": not ov_bad and not sbad, "mismatches": (ov_bad + sbad)[:10]}]


def solar_checks(out_dir, st):
    """Review v1.9.1 (v1.9 approved by user 2026-12-10; fallback b approved by user 2026-12-14): what the page renders for Solar PV at
    UKPN Total / EPN / LPN / SPN = data QA's independent recomputation (data_qa_results.json, 'solar_le4'): FY 2025/26 installations
    (MCS + LCT additions, <= 4 kW) on the KPI card, the MCS / LCT split on the Composition card and in the cumulative hover composition at
    March 2026 and at the latest month (FY 2025/26 + FY 2026/27 to date, fallback b applied); the chart note names fallback b."""
    p = os.path.join(out_dir, "data_qa_results.json")
    sq = (json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}).get("solar_le4")
    if not sq:
        return [{"check": "[runner] Solar PV vs data QA: data_qa_results.json with 'solar_le4' present", "passed": False}]
    fy, fy2 = sq["fy_2025_26"], sq.get("fy_2026_27_to_date") or {}
    bad, n, n_late = [], 0, 0
    for c in st.get("cases") or []:
        if c.get("missing") or c.get("tech") != "Solar PV" or c.get("level") != "Network":
            continue
        n += 1
        key = "UKPN" if c["area"] == "UKPN Total" else c["area"]
        mi, li = int(round(fy["mcs_installs"].get(key, 0))), int(round(fy["lct_installs"].get(key, 0)))
        kp = " | ".join(c.get("kpis") or [])
        if f"{mi + li:,}" not in kp or f"MCS {mi:,} · DNO {li:,}" not in kp:
            bad.append(f"{c['area']}: KPI cards do not show {mi + li:,} = MCS {mi:,} + DNO notifications {li:,}")
        if "unusable" not in (c.get("caveat") or "") or "postcode, date and capacity" not in (c.get("caveat") or ""):
            bad.append(f"{c['area']}: chart note does not describe the duplicate rule for unusable MCS meter numbers (fallback b)")
        t = next((t for t in ((c.get("raw") or {}).get("stockChart") or []) if str(t.get("name", "")).startswith("Solar PV ≤4 kW")), None)
        comp, xs = (t or {}).get("comp") or [], [x[:7] for x in (t or {}).get("x") or []]
        i = xs.index("2026-03") if "2026-03" in xs and xs[0] == "2025-04" else None      # cumulative composition since 1 April 2025
        cm, cl = (comp[i]["mcs_n"], comp[i]["lct_n"]) if comp and i is not None else (None, None)
        if cm != mi or cl != li:
            bad.append(f"{c['area']}: hover composition FY 2025/26 MCS {cm} / LCT {cl} vs data QA {mi} / {li}")
        to = fy2.get("to")
        if to and to in xs and xs[0] == "2025-04" and comp:
            n_late += 1
            j = xs.index(to)
            m2, l2 = mi + int(round(fy2["mcs_installs"].get(key, 0))), li + int(round(fy2["lct_installs"].get(key, 0)))
            if (comp[j]["mcs_n"], comp[j]["lct_n"]) != (m2, l2):
                bad.append(f"{c['area']}: hover composition to {to} MCS {comp[j]['mcs_n']} / LCT {comp[j]['lct_n']} vs data QA {m2} / {l2}")
    return [{"check": "[runner] Solar PV (Review v1.9.1) at UKPN Total / EPN / LPN / SPN: FY 2025/26 installation card = MCS + LCT additions (<= 4 kW), "
                      "Composition card and cumulative hover composition at March 2026 and at the latest month (FY 2026/27 to date) = data QA's "
                      "independent recalculation (MPAN rule + fallback b); chart note describes fallback b", "passed": n >= 4 and not bad,
             "cases": n, "cases_latest_month": n_late, "mismatches": bad[:10]}]


def ed3_sensitivity_checks(out_dir, st):
    """Runner checks (approved by user 2026-12-15): the ED3 sensitivity the page PLOTTED = data QA's independent recalculation from the
    workbooks and lookups/ed3_sensitivity_factors.csv (data_qa_results.json, 'ed3_sensitivity'): the ED3 sensitivity chart at UKPN Total /
    EPN / LPN / SPN for every HP Type and for EV Type BEV; the monthly overlay on the stock charts = 12 equal steps between those annual values
    (recomputed here in Python); no ED3 sensitivity for EV Type Total / PHEV."""
    p = os.path.join(out_dir, "data_qa_results.json")
    q = (json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}).get("ed3_sensitivity")
    if not q:
        return [{"check": "[runner] ED3 sensitivity vs data QA: data_qa_results.json with 'ed3_sensitivity' present", "passed": False}]
    years = q["years"]
    near = lambda x, y: x is not None and abs(x - y) <= 1e-6 * max(1.0, abs(y))

    def monthly(annual):           # {'YYYY-MM': value}: exact at 31 March, 12 equal steps in between (independent of the page's JS)
        out = {}
        for i, y in enumerate(years):
            out[f"{y + 1}-03"] = annual[i]
            if i:
                for k in range(1, 12):
                    m = 3 + k
                    out[f"{y if m <= 12 else y + 1}-{(m - 1) % 12 + 1:02d}"] = annual[i - 1] + (annual[i] - annual[i - 1]) * k / 12
        return out
    key = {("Heat Pump", "Total"): "hp", ("Heat Pump", "Domestic"): "hp_domestic", ("Heat Pump", "Hybrid"): "hp_hybrid",
           ("EV Vehicles", "BEV"): "ev_bev", ("EV Vehicles", "Total"): "ev_total"}
    orig_key = {"hp": "hp_dfes", "ev_bev": "ev_bev_dfes", "ev_total": "ev_total_dfes"}
    bad, n_chart, n_month, no_bad, n_ev = [], 0, 0, [], 0
    for c in st.get("cases") or []:
        if c.get("missing") or c.get("level") != "Network" or c.get("area") not in q["dno"]:
            continue
        k = key.get((c.get("tech"), c.get("subtype") or "Total"))
        if c.get("tech") == "EV Vehicles" and k is None:
            if any(t.get("sens") for ts in (c.get("raw") or {}).values() for t in ts) or (c.get("longTerm") or {}).get("sens"):
                no_bad.append(c["label"])
            continue
        if k is None:
            continue
        want = q["dno"][c["area"]][k]
        sens = (c.get("longTerm") or {}).get("sens") or []
        n_chart += 1
        n_ev += c.get("tech") == "EV Vehicles"
        if len(sens) != 2 or len(sens[1]["y"]) != len(years) or not all(near(a, b) for a, b in zip(sens[1]["y"], want)):
            bad.append(f"{c['label']}: ED3 sensitivity chart")
        orig = q["dno"][c["area"]][orig_key[k]] if k in orig_key else None
        if orig is not None and len(sens) == 2 and not all(near(a, b) for a, b in zip(sens[0]["y"], orig)):
            bad.append(f"{c['label']}: original DFES (LSOA basis)")
        if c.get("sensOn") is False:
            continue
        t = next((t for t in ((c.get("raw") or {}).get("stockChart") or []) if t.get("sens")), None)
        if t is None:
            bad.append(f"{c['label']}: no stock-chart overlay")
            continue
        mw = monthly(want)
        for x, v in zip(t["x"], t["y"]):
            p_ = x[:7]
            if v is None:
                if p_ >= "2026-03":
                    bad.append(f"{c['label']} {p_}: blank overlay")
                continue
            n_month += 1
            if p_ not in mw or not near(v, mw[p_]):
                bad.append(f"{c['label']} {p_}: page {v} vs {mw.get(p_)}")
    return [{"check": "[runner] ED3 sensitivity at UKPN Total / EPN / LPN / SPN (heat pumps: Total, heat pumps, hybrids; EV Type BEV and Total: battery-electric "
                      "cars x effective factor + other battery-electric vehicles and plug-in hybrids as DFES) = data QA's independent recalculation from the DFES "
                      "workbooks and the supplied factors (annual chart values and original DFES; monthly overlay on the stock chart = 12 equal steps between "
                      "31 March values, recomputed here)", "passed": n_chart >= 24 and n_ev >= 8 and n_month > 0 and not bad,
             "chart_cases": n_chart, "ev_cases": n_ev, "overlay_points": n_month, "mismatches": bad[:10]},
            {"check": "[runner] EV Type PHEV (Network): no ED3 sensitivity traces or chart", "passed": not no_bad, "mismatches": no_bad[:10]}]


# A2 legend / axis layout check: viewports (CSS px) and device scale factors; 125% zoom on a 1366 x 768 screen = 1093 x 614 CSS px at 1.25
LAYOUT_VIEWPORTS = [("1366x768", 1366, 768, 1.0), ("1920x1080", 1920, 1080, 1.0), ("1366x768_zoom125", 1093, 614, 1.25)]
LAYOUT_VIEWS = [("EV Vehicles|Network|UKPN Total", "ev_ukpn"), ("Heat Pump|Network|UKPN Total", "hp_ukpn"), ("Solar PV|Network|UKPN Total", "solar_ukpn"),
                ("EV Chargers|Network|UKPN Total", "chargers_ukpn"), ("EV Vehicles|LAEP|West London LAEP", "ev_west_london_laep"),
                ("Heat Pump|LA|E07000202", "hp_ipswich_la")]


# v1.10 (approved by user 2026-12-17): hover labels must stay fully inside the viewport, also at the right edge of a chart
HOVER_VIEWPORTS = [("1366x768", 1366, 768), ("1920x1080", 1920, 1080)]
HOVER_VIEWS = [("EV Vehicles|Network|UKPN Total", "ev_ukpn", ("stockChart", "monthlyChart")), ("Heat Pump|Network|UKPN Total", "hp_ukpn", ("stockChart",)),
               ("EV Chargers|Network|UKPN Total", "chargers_ukpn", ("stockChart",))]
HOVER_JS = """(() => { const gd = document.getElementById('%s'); if (!gd || !gd._fullLayout) return null;
  const xa = gd._fullLayout.xaxis, ya = gd._fullLayout.yaxis, r = gd.getBoundingClientRect();
  let last = null; (gd.data || []).forEach(t => (t.x || []).forEach((x, i) => { if (t.y && t.y[i] != null && (last === null || xa.d2l(x) > xa.d2l(last))) last = x; }));
  if (last === null) return null;
  return { x: r.left + xa._offset + xa.l2p(xa.d2l(last)), y: r.top + ya._offset + ya._length * %s, last: String(last) }; })()"""
HOVER_BOX_JS = """(() => { const gd = document.getElementById('%s'); const hl = gd && gd.querySelector('.hoverlayer');
  const kids = hl ? Array.from(hl.children).filter(k => k.getBoundingClientRect().width > 0) : [];
  if (!kids.length) return { shown: false, vw: window.innerWidth, vh: window.innerHeight };
  const bs = kids.map(k => k.getBoundingClientRect());
  // hover text as read: Plotly draws each line as a tspan.line, so the lines are joined with a space (textContent would run the
  // last word of one line into the first of the next, e.g. "Holistic" + "Transition")
  const txt = Array.from(hl.querySelectorAll('text')).map(t => { const ls = Array.from(t.querySelectorAll('tspan.line'));
      return ls.length ? ls.map(l => l.textContent).join(' ') : t.textContent; }).join(' ').replace(/\\s+/g, ' ').trim();
  return { shown: true, l: Math.min(...bs.map(b => b.left)), t: Math.min(...bs.map(b => b.top)), r: Math.max(...bs.map(b => b.right)), b: Math.max(...bs.map(b => b.bottom)),
           vw: window.innerWidth, vh: window.innerHeight, text: txt.slice(0, 200) }; })()"""


def hover_checks(ws, url, outd):
    """Moves the mouse (DevTools Input events, as a user would) onto the LAST x point of each chart at 1366 x 768 and 1920 x 1080 (chart
    scrolled into view; cursor at 30% and 70% of the plot height) and checks the rendered hover label's bounding box lies fully inside the
    viewport. Screenshots browser_test/27_hover_right_edge_<viewport>_<view>_<chart>.png."""
    res = []
    for vname, w, h in HOVER_VIEWPORTS:
        ws.send("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=False)
        for spec, name, charts in HOVER_VIEWS:
            ws.send("Page.navigate", url="about:blank")
            time.sleep(0.5)
            ws.send("Page.navigate", url=url + "#shot=" + spec.replace(" ", "%20"))
            time.sleep(1)
            ok, _ = wait_for(ws, "document.title === 'SHOT READY'", 300)
            time.sleep(2)
            for cid in charts:
                for frac in ("0.3", "0.7"):
                    evaluate(ws, f"document.getElementById('{cid}').scrollIntoView({{block: 'center'}}); true")
                    time.sleep(0.6)
                    pt = evaluate(ws, HOVER_JS % (cid, frac))
                    box = None
                    if pt:
                        ws.send("Input.dispatchMouseEvent", type="mouseMoved", x=max(0, pt["x"] - 30), y=pt["y"])
                        time.sleep(0.2)
                        ws.send("Input.dispatchMouseEvent", type="mouseMoved", x=pt["x"], y=pt["y"])
                        time.sleep(0.8)
                        box = evaluate(ws, HOVER_BOX_JS % cid)
                    inside = bool(box and box.get("shown") and box["l"] >= -0.5 and box["t"] >= -0.5 and box["r"] <= box["vw"] + 0.5 and box["b"] <= box["vh"] + 0.5)
                    fn = None
                    if frac == "0.3":
                        fn = f"27_hover_right_edge_{vname}_{name}_{cid}.png"
                        shot(ws, os.path.join(outd, fn))
                    res.append({"viewport": vname, "view": spec, "chart": cid, "cursor_height": frac, "ready": bool(ok), "point": pt, "box": box,
                                "inside": inside, "screenshot": fn})
                    ws.send("Input.dispatchMouseEvent", type="mouseMoved", x=5, y=5)
                    time.sleep(0.2)
    return res


def layout_checks(ws, url, outd):
    """Navigate each view at each viewport, run the page's reviewLayoutCheck() (Plotly's rendered DOM boxes: legend vs plot area, x / y
    tick labels and axis titles) and save screenshots of the stock chart and the quarterly / monthly chart (scrolled into view)."""
    res = []
    for vname, w, h, dsf in LAYOUT_VIEWPORTS:
        ws.send("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=dsf, mobile=False)
        for spec, name in LAYOUT_VIEWS:
            ws.send("Page.navigate", url="about:blank")
            time.sleep(0.5)
            ws.send("Page.navigate", url=url + "#shot=" + spec.replace(" ", "%20"))
            time.sleep(1)
            ok, _ = wait_for(ws, "document.title === 'SHOT READY'", 300)
            time.sleep(2.5)
            chk = evaluate(ws, "JSON.stringify(reviewLayoutCheck())")
            chk = json.loads(chk) if chk else []
            files = []
            for cid in ("stockChart", "monthlyChart"):
                evaluate(ws, f"(document.getElementById('{cid}') || document.body).closest('.chart-container').scrollIntoView({{block: 'start'}}); window.scrollBy(0, -10); true")
                time.sleep(0.8)
                fn = f"layout_{vname}_{name}_{cid}.png"
                shot(ws, os.path.join(outd, fn))
                files.append(fn)
            res.append({"viewport": vname, "css": [w, h], "device_scale_factor": dsf, "view": spec, "ready": bool(ok), "charts": chk,
                        "ok": bool(ok) and bool(chk) and all(c["ok"] and not c.get("inPlotTitle") for c in chk), "screenshots": files})
    return res


def main():
    """Runs only as a script (pytest collects *_test.py files: importing this module must not launch a browser)."""
    try:                       # v1.8.1: check names carry the typographic minus; never fail on a cp1252 console
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
    EDGE = sys.argv[sys.argv.index("--browser") + 1] if "--browser" in sys.argv else r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    HERE = tempfile.mkdtemp(prefix="review-browser-")
    from data_manager import review_build as RB
    HTML = RB.output_html(os.path.abspath(sys.argv[1]))
    OUTD = os.path.join(os.path.abspath(sys.argv[1]), "browser_test")
    os.makedirs(OUTD, exist_ok=True)
    URL = "file:///" + HTML.replace("\\", "/").replace(" ", "%20")
    prof = os.path.join(HERE, "edge_cdp_profile")
    proc = subprocess.Popen([EDGE, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", f"--remote-debugging-port={PORT}",
                             f"--user-data-dir={prof}", "--proxy-server=http://127.0.0.1:9", "--proxy-bypass-list=<-loopback>",
                             "--window-size=1440,1000", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    results = {"url": URL}
    try:
        for _ in range(60):
            try:
                targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json"))
                page = next(t for t in targets if t["type"] == "page")
                break
            except Exception:
                time.sleep(0.5)
        ws = WS(page["webSocketDebuggerUrl"])
        for m in ("Runtime.enable", "Page.enable", "Network.enable", "Log.enable"):
            ws.send(m)
        ws.send("Network.emulateNetworkConditions", offline=True, latency=0, downloadThroughput=-1, uploadThroughput=-1)
        results["browser"] = ws.send("Browser.getVersion")
        t0 = time.time()
        ws.send("Page.navigate", url=URL + "#selftest")
        loaded, secs = wait_for(ws, "typeof stageData !== 'undefined' && stageData && stageData.length > 0", 300)
        results["first_data_seconds"] = round(secs, 1)
        done, secs = wait_for(ws, "document.title === 'SELFTEST DONE'", 1800)
        results["selftest_seconds"] = round(time.time() - t0, 1)
        results["selftest"] = json.loads(evaluate(ws, "document.getElementById('reviewSelfTestResult') ? document.getElementById('reviewSelfTestResult').textContent : 'null'") or "null")
        if results["selftest"]:
            results["selftest"].setdefault("checks", []).extend(ev_exclusion_checks(os.path.abspath(sys.argv[1]), results["selftest"]))
            results["selftest"]["checks"].extend(accuracy_checks(os.path.abspath(sys.argv[1]), results["selftest"]))
            results["selftest"]["checks"].extend(solar_checks(os.path.abspath(sys.argv[1]), results["selftest"]))
            results["selftest"]["checks"].extend(ed3_sensitivity_checks(os.path.abspath(sys.argv[1]), results["selftest"]))
        json.dump(results, open(os.path.join(OUTD, "browser_test_results.json"), "w"), indent=1, default=str)
        shots = [("Heat Pump|Network|UKPN Total", "01_heat_pump_ukpn"), ("Solar PV|Network|EPN", "02_solar_epn"), ("EV Chargers|Network|LPN", "03_ev_chargers_lpn"),
                 ("EV Vehicles|Network|SPN", "04_ev_spn"), ("Solar PV|LA|E07000202", "05_solar_ipswich"), ("Heat Pump|LAEP|Essex LAEP", "06_hp_essex_laep"),
                 ("EV Chargers|LA|E09000033", "07_ev_chargers_westminster"), ("Heat Pump|LA|E06000061", "08_hp_north_northants_no_dfes_series"), ("Heat Pump|LA|E07000202", "10_hp_ipswich_la"),
                 ("Heat Pump|Network|EPN", "11_hp_epn"), ("Heat Pump|Network|LPN", "12_hp_lpn"), ("Heat Pump|Network|SPN", "13_hp_spn"),
                 ("Heat Pump|LA|E09000006", "14_hp_bromley_la"), ("Heat Pump|LAEP|West London LAEP", "15_hp_west_london_laep"),
                 ("EV Vehicles|Network|UKPN Total", "16_ev_total_ukpn_ed3_sensitivity"), ("EV Vehicles|Network|EPN", "17_ev_epn_long_term"),
                 ("Solar PV|Network|UKPN Total", "18_solar_ukpn_long_term"), ("EV Vehicles|LA|E07000202", "19_ev_ipswich_long_term"),
                 ("EV Chargers|Network|UKPN Total", "20_ev_chargers_no_long_term"),
                 ("EV Vehicles|Network|UKPN Total|BEV", "22_ev_bev_ukpn_ed3_sensitivity"), ("Heat Pump|Network|EPN|Hybrid", "23_hp_hybrid_epn_ed3_sensitivity"),
                 ("EV Vehicles|Network|UKPN Total|PHEV", "24_ev_phev_ukpn_ed3_hidden")]
        results["screenshots"] = []
        deny_views = []          # runner's own denylist scan (Python regex on the page's visible text, incl. tooltips / legends / hovers)

        def deny_scan(view):
            vis = evaluate(ws, "reviewVisibleText()") or ""
            deny_views.append({"view": view, "chars": len(vis), "hits": [{"term": t, "context": c} for t, c in RB.deny_hits(vis)][:10]})
        # header close-up (title, update date, latest-data line) at a normal desktop size
        ws.send("Emulation.setDeviceMetricsOverride", width=1440, height=900, deviceScaleFactor=1, mobile=False)
        ws.send("Page.navigate", url="about:blank")
        time.sleep(0.5)
        ws.send("Page.navigate", url=URL + "#shot=" + "Heat Pump|Network|UKPN Total".replace(" ", "%20"))
        time.sleep(1)
        ok, _ = wait_for(ws, "document.title === 'SHOT READY'", 300)
        time.sleep(2)
        evaluate(ws, "window.scrollTo(0, 0); true")
        err = shot(ws, os.path.join(OUTD, "00_header.png"))
        results["header_text"] = evaluate(ws, "document.querySelector('header') ? document.querySelector('header').innerText : null")
        results["screenshots"].append({"view": "Header (Heat Pump, UKPN Total)", "file": "00_header.png", "ready": bool(ok), "kpis": [], "error": err})
        ws.send("Emulation.setDeviceMetricsOverride", width=1440, height=4300, deviceScaleFactor=1, mobile=False)   # tall enough for the v1.3 long-term and sensitivity charts
        for spec, name in shots:
            ws.send("Page.navigate", url="about:blank")          # full reload for every view (a hash change alone does not reload)
            time.sleep(0.5)
            ws.send("Page.navigate", url=URL + "#shot=" + spec.replace(" ", "%20"))
            time.sleep(1)
            ok, secs = wait_for(ws, "document.title === 'SHOT READY'", 300)
            time.sleep(3)
            err = shot(ws, os.path.join(OUTD, name + ".png"))
            kp = evaluate(ws, "Array.from(document.querySelectorAll('#kpis .kpi-card')).map(c => c.innerText.replace(/\\s+/g,' ').trim())")
            est = evaluate(ws, "(() => { const l = document.getElementById('showSmmtLabel'); return !!l && l.offsetParent !== null && getComputedStyle(l).display !== 'none'; })()")
            deny_scan(spec)
            results["screenshots"].append({"view": spec, "file": name + ".png", "ready": bool(ok), "kpis": kp, "estimate_box_visible": est, "error": err})
        # v1.7 LAEP accuracy overview tab (EV and Heat Pump)
        for t in ("ev", "hp"):
            ws.send("Page.navigate", url="about:blank")
            time.sleep(0.5)
            ws.send("Page.navigate", url=URL + "#shot=" + "EV Vehicles|Network|UKPN Total".replace(" ", "%20"))
            time.sleep(1)
            ok, _ = wait_for(ws, "document.title === 'SHOT READY'", 300)
            evaluate(ws, f"reviewOvTech = '{t}'; reviewShowTab('overview'); window.scrollTo(0, 0); true")
            time.sleep(1.5)
            err = shot(ws, os.path.join(OUTD, f"21_laep_overview_{t}.png"))
            deny_scan(f"LAEP accuracy overview ({t.upper()})")
            results["screenshots"].append({"view": f"LAEP accuracy overview ({t.upper()})", "file": f"21_laep_overview_{t}.png", "ready": bool(ok), "kpis": [], "error": err})
        results["deny_scan"] = deny_views
        if results.get("selftest"):
            # approved 2026-12-14: the "Estimate" tick-box is for electric vehicles only (runner's own DOM reading of every screenshot view after a full reload)
            sv = [s for s in results["screenshots"] if "|" in s["view"]]
            bad_e = [f"{s['view']}: {'visible' if s.get('estimate_box_visible') else 'hidden'}" for s in sv
                     if bool(s.get("estimate_box_visible")) != s["view"].startswith("EV Vehicles|")]
            techs = {s["view"].split("|")[0] for s in sv}
            results["selftest"]["checks"].append({"check": "[runner] \"Estimate\" tick-box visible on every electric-vehicle view and hidden on every Heat Pump, Solar PV and EV Chargers view (screenshot views, full reload each)",
                                                  "passed": {"EV Vehicles", "Heat Pump", "Solar PV", "EV Chargers"} <= techs and not bad_e, "views": len(sv), "mismatches": bad_e[:10]})
        if results.get("selftest"):
            dh = [f"{v['view']}: {h['term']} …{h['context']}…" for v in deny_views for h in v["hits"]]
            results["selftest"]["checks"].append({"check": f"[runner] visible text (page text, tooltips, options, legends, hovers, annotations, axis titles) of {len(deny_views)} views "
                                                           f"incl. the LAEP overview contains none of: {', '.join(t for t, _, _ in RB.DENYLIST + RB.JARGON)} (Python regex, independent of the page's own scan)",
                                                  "passed": len(deny_views) >= 20 and all(v["chars"] > 500 for v in deny_views) and not dh, "views": len(deny_views), "mismatches": dh[:10]})
            hd = results.get("header_text") or ""
            bm_ = json.load(open(os.path.join(os.path.abspath(sys.argv[1]), "build_manifest.json"), encoding="utf-8"))
            pg = bm_.get("page") or {}
            results["selftest"]["checks"].append({"check": "[runner] header shows the title, \"Updated <date>\" and \"Latest data\" line recorded in build_manifest.json",
                                                  "passed": bool(pg) and pg.get("title", "?") in hd and f"Updated {pg.get('updated')}" in hd and f"Latest data: {pg.get('latest_data')}" in hd,
                                                  "header": hd})
        # v1.7 A2: legend / axis overlap check at 1366 x 768, 1920 x 1080 and 125% zoom (Plotly's rendered DOM boxes) with screenshots
        results["layout"] = layout_checks(ws, URL, OUTD)
        # v1.10 (approved 2026-12-17): hover label at the right edge of the charts stays inside the viewport (1366 x 768, 1920 x 1080)
        results["hover"] = hover_checks(ws, URL, OUTD)
        bad_h = [f"{r['viewport']} {r['view']} {r['chart']} @{r['cursor_height']}: {r['box']}" for r in results["hover"] if not r["inside"]]
        if results.get("selftest"):
            results["selftest"]["checks"].append({"check": "[runner] v1.10 hover label fully inside the viewport when hovering the LAST x point (right edge) of the EV stock and monthly net change charts, "
                                                           "the Heat Pump and EV charger stock charts, at 1366x768 and 1920x1080 (real mouse events; cursor at 30% and 70% of the plot height); "
                                                           "screenshots browser_test/27_hover_right_edge_*.png",
                                                  "passed": len(results["hover"]) >= 16 and not bad_h, "hovers": len(results["hover"]), "mismatches": bad_h[:10]})
        # v1.10 screenshots at a normal desktop size: EV UKPN top of the page (cards, key, first chart) and the EV monthly net change chart
        ws.send("Emulation.setDeviceMetricsOverride", width=1440, height=900, deviceScaleFactor=1, mobile=False)
        for spec, name, target in (("EV Vehicles|Network|UKPN Total", "25_ev_ukpn_top", None), ("EV Vehicles|Network|UKPN Total", "26_ev_monthly_net_change", "monthlyChart"),
                                   ("EV Chargers|Network|UKPN Total", "28_ev_chargers_ukpn_top", None), ("EV Vehicles|Network|UKPN Total", "29_ev_ukpn_notes", "reviewNotes")):
            ws.send("Page.navigate", url="about:blank")
            time.sleep(0.5)
            ws.send("Page.navigate", url=URL + "#shot=" + spec.replace(" ", "%20"))
            time.sleep(1)
            ok, _ = wait_for(ws, "document.title === 'SHOT READY'", 300)
            time.sleep(2.5)
            evaluate(ws, "window.scrollTo(0, 0); true" if not target else
                     f"(document.getElementById('{target}').closest('.chart-container') || document.getElementById('{target}')).scrollIntoView({{block: 'start'}}); window.scrollBy(0, -10); true")
            time.sleep(1)
            err = shot(ws, os.path.join(OUTD, name + ".png"))
            results["screenshots"].append({"view": spec + (f" ({target})" if target else " (top of page)"), "file": name + ".png", "ready": bool(ok), "kpis": [], "error": err})
        bad_l = [f"{r['viewport']} {r['view']}: " + "; ".join(f"{c['id']} {c['overlaps'] or ('in-plot title' if c.get('inPlotTitle') else '')}" for c in r["charts"] if not c["ok"] or c.get("inPlotTitle"))
                 for r in results["layout"] if not r["ok"]]
        if results.get("selftest"):
            results["selftest"]["checks"].append({"check": "[runner] A2: no legend / axis-label / axis-title / plot-area overlap at 1366x768, 1920x1080 and 125% zoom (1366x768 screen), "
                                                           f"{len(LAYOUT_VIEWS)} views each (EV, Heat Pump, Solar PV, chargers, LAEP, LA); screenshots browser_test/layout_*.png",
                                                  "passed": bool(results["layout"]) and not bad_l, "views": len(results["layout"]),
                                                  "charts_checked": sum(len(r["charts"]) for r in results["layout"]), "mismatches": bad_l[:10]})
        ws.send("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=2, mobile=True)
        ws.send("Page.navigate", url="about:blank")
        time.sleep(0.5)
        ws.send("Page.navigate", url=URL + "#shot=" + "Solar PV|Network|UKPN Total".replace(" ", "%20"))
        time.sleep(1)
        wait_for(ws, "document.title === 'SHOT READY'", 300)
        time.sleep(3)
        results["mobile_screenshot_error"] = shot(ws, os.path.join(OUTD, "09_mobile_solar.png"))
        results["mobile_overflow_px"] = evaluate(ws, "document.documentElement.scrollWidth - window.innerWidth")
        results["mobile_widest_elements"] = evaluate(ws, "Array.from(document.querySelectorAll('body *')).filter(e => e.getBoundingClientRect().right > window.innerWidth + 1)"
                                                     ".slice(0, 8).map(e => (e.id || e.className || e.tagName) + ':' + Math.round(e.getBoundingClientRect().right))")
        # events captured while waiting (console, exceptions, network)
        ev = ws.events
        results["console_errors"] = [e["params"]["args"][0].get("value") for e in ev if e.get("method") == "Runtime.consoleAPICalled" and e["params"]["type"] == "error"][:30]
        results["exceptions"] = [e["params"]["exceptionDetails"].get("text") + " " + str((e["params"]["exceptionDetails"].get("exception") or {}).get("description", ""))[:200]
                                 for e in ev if e.get("method") == "Runtime.exceptionThrown"][:30]
        results["network_requests_non_file"] = sorted({e["params"]["request"]["url"][:120] for e in ev if e.get("method") == "Network.requestWillBeSent"
                                                       and not e["params"]["request"]["url"].startswith(("file:", "data:", "blob:", "about:", "edge:", "chrome:"))})
        results["browser_internal_requests_ignored"] = "edge:// and chrome:// browser-UI resources are not requests made by the page"
        results["log_entries"] = [e["params"]["entry"]["text"][:200] for e in ev if e.get("method") == "Log.entryAdded" and e["params"]["entry"]["level"] == "error"][:20]
    finally:
        try:
            ws.send("Browser.close")
        except Exception:
            pass
        time.sleep(2)
        proc.kill()
    json.dump(results, open(os.path.join(OUTD, "browser_test_results.json"), "w"), indent=1, default=str)
    st = results.get("selftest") or {}
    print("browser", (results.get("browser") or {}).get("product"), "| first data", results.get("first_data_seconds"), "s | selftest", results.get("selftest_seconds"), "s")
    print("cases", len(st.get("cases", [])), "missing", [c["label"] for c in st.get("cases", []) if c.get("missing")])
    print("checks", [(c["check"], c["passed"]) for c in st.get("checks", [])])
    print("page errors", st.get("errors"), "| console errors", results.get("console_errors"), "| exceptions", results.get("exceptions"))
    print("non-file network requests", results.get("network_requests_non_file"), "| mobile overflow px", results.get("mobile_overflow_px"))


if __name__ == "__main__":
    main()

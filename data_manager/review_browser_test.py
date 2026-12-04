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
    meta = json.load(open(os.path.join(integ, "metadata.json"), encoding="utf-8"))
    shown = smm.get("baseline_period") == meta.get("latest_actual_period")
    exp, live_v = {}, {}
    for level, (geo, fa, col, fn, fs) in lv.items():
        sp = pd.read_csv(os.path.join(evb["dir"], fs), dtype={geo: str})
        sp = sp[sp[geo] != "UKPN"] if level == "Network" else sp
        bh = sp[sp.BodyType.isin(["Buses", "HGV"])].groupby(["period", geo, "Fuel"]).ev_count.sum()
        a = pd.read_csv(os.path.join(integ, fa), dtype={geo: str})
        a["bh"] = [int(bh.get((p, g, f), 0)) for p, g, f in zip(a.period, a[geo], a.EV_Type)]
        n = pd.read_csv(os.path.join(integ, fn), dtype={geo: str}) if shown else pd.DataFrame(columns=[geo, "EV_Type", "period", "value"])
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

    # Network 31 March 2025 starting point: the live DFES opening stock as published (user decision 2026-12-03; not reduced)
    fc = pd.read_csv(os.path.join(integ, "monthly_forecast_dno.csv"), dtype={"period": str})
    fc = fc[(fc.forecast_source == "DFES") & (fc.period == "2025-03")]

    def anchor(area, fuel):
        x = fc if area == "UKPN Total" else fc[fc.DNO == area]
        return float((x if fuel == "Total" else x[x.EV_Type == fuel]).value.sum())

    cases = [c for c in st.get("cases", []) if not c.get("missing") and c.get("tech") == "EV Vehicles" and c.get("level") in lv
             and not any(k in c.get("label", "") for k in ("nowcast off", "sensitivity off"))]
    bad, n_pts = [], 0
    for c in cases:
        area = c["area"] if c["level"] == "Network" else (c["la"] if c["level"] == "LA" else c["laep"])
        A, N, _ = want(c["level"], area, c.get("subtype") or "Total")
        t = trace(c, "Estimated EV stock")
        for p, v in A.items():
            if c["level"] == "Network" and p == "2025-03":
                v = anchor(area, c.get("subtype") or "Total")   # Network: the DFES opening stock as published, exactly
            n_pts += 1
            if t is None or at(t, p) != v:
                bad.append(f"{c['label']} {p}: page {None if t is None else at(t, p)} vs expected {v}")
        nt = trace(c, "SMMT provisional nowcast")
        for p, v in N.items():
            n_pts += 1
            if nt is None or at(nt, p) != v:
                bad.append(f"{c['label']} nowcast {p}: page {None if nt is None else at(nt, p)} vs expected {v}")
    A, N, L = want("Network", "UKPN Total", "Total")
    last = meta.get("latest_actual_period")
    uk = next((c for c in cases if c["level"] == "Network" and c["area"] == "UKPN Total" and c.get("subtype") == "Total"), None)
    t = trace(uk, "Estimated EV stock") if uk else None
    kp = " | ".join((uk or {}).get("kpis") or [])
    a0 = anchor("UKPN Total", "Total")
    cu = trace(uk, "Estimated cumulative net stock additions", "evCumulativeChart") if uk else None
    qb = trace(uk, "Estimated quarterly net stock change", "monthlyChart") if uk else None
    exp_cum, exp_q1 = A.get(last, 0) - a0, A.get("2025-06", 0) - a0
    near = lambda x, y: x is not None and abs(x - y) <= 1e-6 * max(1, abs(y))
    return [
        {"check": "[runner] EV stock and SMMT nowcast points plotted at every Network / LA / LAEP case and EV Type = live - Buses - HGV of the split; "
                  "Network 31 March 2025 starting point = live DFES opening stock as published (exact); LA / LAEP 2025-03 = adjusted C1 actual "
                  "(recomputed from the split CSVs and the live files)", "passed": bool(cases) and not bad, "points": n_pts, "cases": len(cases), "mismatches": bad[:10]},
        {"check": f"[runner] UKPN Total EV stock 2026-03 = {L.get('2026-03', 0):,} - {L.get('2026-03', 0) - A.get('2026-03', 0):,} buses/HGVs "
                  f"= {A.get('2026-03', 0):,}; {last} = {A.get(last, 0):,} (Latest Actual Stock KPI)",
         "passed": t is not None and at(t, "2026-03") == A.get("2026-03") and at(t, last) == A.get(last) and f"{A.get(last, 0):,}" in kp,
         "page_2026_03": None if t is None else at(t, "2026-03"), "page_latest": None if t is None else at(t, last), "kpis": kp[:200]},
        {"check": f"[runner] UKPN Total 31 March 2025 starting point = DFES opening stock as published {a0:,.0f} (exact); first-quarter change to 2025-06 "
                  f"= {exp_q1:,.0f}; cumulative net additions to {last} = {exp_cum:,.0f}",
         "passed": t is not None and at(t, "2025-03") == a0 and qb is not None and near(at(qb, "2025-06"), exp_q1) and cu is not None and near(at(cu, last), exp_cum),
         "page_anchor": None if t is None else at(t, "2025-03"), "page_q1": None if qb is None else at(qb, "2025-06"), "page_cumulative": None if cu is None else at(cu, last)},
    ]


def main():
    """Runs only as a script (pytest collects *_test.py files: importing this module must not launch a browser)."""
    EDGE = sys.argv[sys.argv.index("--browser") + 1] if "--browser" in sys.argv else r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    HERE = tempfile.mkdtemp(prefix="review-browser-")
    HTML = os.path.join(os.path.abspath(sys.argv[1]), "dashboard_review.html")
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
        json.dump(results, open(os.path.join(OUTD, "browser_test_results.json"), "w"), indent=1, default=str)
        shots = [("Heat Pump|Network|UKPN Total", "01_heat_pump_ukpn"), ("Solar PV|Network|EPN", "02_solar_epn"), ("EV Chargers|Network|LPN", "03_ev_chargers_lpn"),
                 ("EV Vehicles|Network|SPN", "04_ev_spn"), ("Solar PV|LA|E07000202", "05_solar_ipswich"), ("Heat Pump|LAEP|Essex LAEP", "06_hp_essex_laep"),
                 ("EV Chargers|LA|E09000033", "07_ev_chargers_westminster"), ("Heat Pump|LA|E06000061", "08_hp_north_northants_no_dfes_series"), ("Heat Pump|LA|E07000202", "10_hp_ipswich_la"),
                 ("Heat Pump|Network|EPN", "11_hp_epn"), ("Heat Pump|Network|LPN", "12_hp_lpn"), ("Heat Pump|Network|SPN", "13_hp_spn"),
                 ("Heat Pump|LA|E09000006", "14_hp_bromley_la"), ("Heat Pump|LAEP|West London LAEP", "15_hp_west_london_laep"),
                 ("EV Vehicles|Network|UKPN Total", "16_ev_ukpn_long_term_and_delay"), ("EV Vehicles|Network|EPN", "17_ev_epn_long_term_and_delay"),
                 ("Solar PV|Network|UKPN Total", "18_solar_ukpn_long_term"), ("EV Vehicles|LA|E07000202", "19_ev_ipswich_long_term_and_delay"),
                 ("EV Chargers|Network|UKPN Total", "20_ev_chargers_no_long_term")]
        results["screenshots"] = []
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
            results["screenshots"].append({"view": spec, "file": name + ".png", "ready": bool(ok), "kpis": kp, "error": err})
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

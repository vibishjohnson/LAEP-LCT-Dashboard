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

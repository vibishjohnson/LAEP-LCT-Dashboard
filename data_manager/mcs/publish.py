"""
Guarded Heat Pump / Solar PV publication from a sealed MCS candidate (Phase 20). Patterned on the C1 release and the
SMMT publication: plan (read-only) -> exact approval token -> locked, journalled, backed-up, verified writes -> manifest
last -> rollback / recover. Nothing here runs against the live repository unless allow_live AND the C1 release switch
(release_config.LIVE_RELEASE_ENABLED) are both on; every rehearsal uses a disposable copy.

Exact publication targets (relative to the root); nothing else may change:
  project/output_processed/dashboard_comparison_{dno_monthly,la,laep,lsoa}.csv   ROWS with tech_type "Heat Pump" or
        "Solar PV" only; every other line (EV, EV Charger) is kept byte-for-byte, in order (checked after writing)
  project/output_processed/integration/hp_actuals_{dno,la,laep}.csv            whole files (Heat Pump only)
  project/output_processed/integration/hp_metadata.json                        actual_notes / latest period / provenance
  project/output_processed/integration/solar_pv_series_{dno,la,laep}.csv       new: every solar series, kept apart
  project/output_processed/integration/solar_pv_utility_scale_ecr.csv          new: ECR >= 1 MW, MW
  project/output_processed/integration/hp_solar_publication.json               manifest (written last, removed first)

Values published:
  Heat Pump   Policy B (183-day window, Connected LCT only, MCS preferred, POSSIBLE kept) for months the LCT Register
              covers; months after its vintage are MCS-only and PROVISIONAL (month_modes in the manifest). Openings
              are local DFES 2026 (start / end of each regulatory year); UNAVAILABLE geographies are left blank.
  Solar PV    (approved by user 2026-12-10) the dashboard series is SOLAR_TOTAL_LE4 = MCS installations <= 4 kW + LCT Register
              additions <= 4 kW (MPAN de-duplication; fallback b for MCS records with unusable MPANs, approved by user 2026-12-14), in kW and
              installations; LCT additions only in months the LCT Register covers (as Heat Pump). DFES opening columns are
              left blank (no opening exists for this series); the <=4 kW band FY uptake is written to the benchmark
              columns only when the approved presentation patch (dashboard_patch.py) is the live page, so the current
              page can never show an actual-versus-DFES judgement. The MCS / LCT composition and the ECR series are in the
              solar_pv_series files.

  dashboard.html   when the live page is the current pinned page (dashboard_patch.SOURCE), the approved HP / Solar
                   presentation patch is written in the SAME transaction and the C1 pin log gets the matching re-pin entry
                   (only the reviewed pair, accepted by c1_release.DASHBOARD_REPIN); any failure restores data and page
                   together and appends the reverse pin entry if needed, so the page never shows the new solar data
                   without its presentation (or the old data with the new labels)

Approvals (separate): the methodology (its SHA-256, approve_methodology) once per method version; the dashboard re-pin
token "REPIN dashboard.html <old16> <new16>"; and each publication with the token printed by plan(), which binds the
candidate seal and the exact before/after/protected state.
"""
import csv
import getpass
import hashlib
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import uuid
from datetime import datetime, timezone

import pandas as pd

from . import candidate as CAND
from . import dashboard_patch as DP
from . import methodology as Y

OUT_REL = "project/output_processed"
INT_REL = f"{OUT_REL}/integration"
COMPARISON = {"dno": f"{OUT_REL}/dashboard_comparison_dno_monthly.csv", "la": f"{OUT_REL}/dashboard_comparison_la.csv",
              "laep": f"{OUT_REL}/dashboard_comparison_laep.csv", "lsoa": f"{OUT_REL}/dashboard_comparison_lsoa.csv"}
HP_ACTUALS = {"dno": f"{INT_REL}/hp_actuals_dno.csv", "la": f"{INT_REL}/hp_actuals_la.csv", "laep": f"{INT_REL}/hp_actuals_laep.csv"}
HP_METADATA = f"{INT_REL}/hp_metadata.json"
SOLAR_SERIES = {"dno": f"{INT_REL}/solar_pv_series_dno.csv", "la": f"{INT_REL}/solar_pv_series_la.csv",
                "laep": f"{INT_REL}/solar_pv_series_laep.csv"}
SOLAR_ECR = f"{INT_REL}/solar_pv_utility_scale_ecr.csv"
MANIFEST = f"{INT_REL}/hp_solar_publication.json"
TARGETS = (*COMPARISON.values(), *HP_ACTUALS.values(), HP_METADATA, *SOLAR_SERIES.values(), SOLAR_ECR, MANIFEST)
TECHS = ("Heat Pump", "Solar PV")
STAGING_REL = "project/dft_staging"
BACKUP_REL = f"{STAGING_REL}/mcs_publish_backups"
LOG_REL = f"{STAGING_REL}/mcs_publish_log.jsonl"
JOURNAL_REL = f"{STAGING_REL}/mcs_publish_journal.json"
LOCK_REL = f"{STAGING_REL}/mcs_publish.lock"
PIN_LOG_REL = "experiments/ev_redistribution_c1/release/state/pins/pin_log.json"
PROTECTED_ROOTS = ("dashboard.html", OUT_REL, PIN_LOG_REL)
ALLOWED_QA_FAILURES_WHEN_MCS_ONLY = {"lct_vintage_covers_mcs_history"}
DASHBOARD = "dashboard.html"
LEVEL_KEY = {"dno": "dno", "la": "lad22cd", "laep": "laep", "lsoa": "lsoa21cd"}
APPROVAL_FILE = ("approvals", "methodology_approval.json")


class PublishRefused(Exception):
    pass


# ------------------------------------------------------------------ small helpers
def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha_bytes(b):
    return hashlib.sha256(b).hexdigest()


def _sha_json(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _p(root, rel):
    return os.path.join(root, *rel.split("/"))


def _repo():
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def is_live(root):
    return os.path.normcase(os.path.realpath(root)) == os.path.normcase(os.path.realpath(_repo()))


def _release_cfg():
    sys.path.insert(0, os.path.join(_repo(), "experiments", "ev_redistribution_c1", "release"))
    import release_config as cfg   # noqa: E402
    return cfg


def _guard_live(root, allow_live):
    if is_live(root) and not (allow_live and _release_cfg().LIVE_RELEASE_ENABLED):
        raise PublishRefused("writing to the live repository needs explicit approval (allow_live) and LIVE_RELEASE_ENABLED=True")


def _fault(root, stage):
    """Test-only interruption points (LCT_MCS_PUBLISH_FAULT="<stage>:raise|exit"); never active on the live repository."""
    if is_live(root):
        return
    for item in filter(None, os.environ.get("LCT_MCS_PUBLISH_FAULT", "").split(",")):
        st, _, mode = item.partition(":")
        if st == stage and mode == "raise":
            raise PublishRefused(f"injected failure at {stage}")
        if st == stage and mode == "exit":
            os._exit(70)


def _log(root, rec):
    p = _p(root, LOG_REL)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, default=str) + "\n")


def _month_end(m):
    return CAND._month_end(m)


# ------------------------------------------------------------------ protected state
def protected_snapshot(root, also_skip=()):
    """{relative path: sha256} for dashboard.html, every file under project/output_processed except the targets, and the
    C1 pin log: none of these may change in a publication or rollback (dashboard and pin log are checked separately
    when the release includes the presentation patch)."""
    out, skip = {}, set(TARGETS) | set(also_skip)
    for base in PROTECTED_ROOTS:
        p = _p(root, base)
        if os.path.isfile(p):
            if base not in skip:
                out[base] = _sha_file(p)
        elif os.path.isdir(p):
            for d, _, files in os.walk(p):
                for n in files:
                    rel = os.path.relpath(os.path.join(d, n), root).replace("\\", "/")
                    if rel not in skip and not n.endswith(".tmp"):
                        out[rel] = _sha_file(os.path.join(d, n))
    return out


def external_checks(root):
    """C1 (verify_current) and SMMT (status) as seen from this root; 'unavailable' when the root has no such state."""
    res = {}
    try:
        sys.path.insert(0, os.path.join(_repo(), "experiments", "ev_redistribution_c1", "release"))
        import c1_quarterly_release as cq   # noqa: E402
        v = cq.verify_current(os.path.abspath(root))
        res["c1"] = {"ok": v["ok"], "problems": v["problems"], "release_id": (v.get("current_release") or {}).get("release_id")}
    except Exception as e:   # noqa: BLE001 - recorded
        res["c1"] = {"unavailable": f"{type(e).__name__}: {str(e)[:160]}"}
    try:
        from data_manager import smmt_publish
        s = smmt_publish.status(os.path.abspath(root))
        res["smmt"] = {"state": s.get("state"), "candidate_id": s.get("candidate_id")}
    except Exception as e:   # noqa: BLE001
        res["smmt"] = {"unavailable": f"{type(e).__name__}: {str(e)[:160]}"}
    return res


# ------------------------------------------------------------------ C1 dashboard pin (reviewed pair only)
def _c1():
    sys.path.insert(0, os.path.join(_repo(), "experiments", "ev_redistribution_c1", "release"))
    import c1_release as rel   # noqa: E402
    return rel


def repin_token():
    return f"REPIN {DASHBOARD} {DP.SOURCE_DASHBOARD_SHA256[:16]} {DP.PATCHED_DASHBOARD_SHA256[:16]}"


def dashboard_plan(root):
    """What the release does with dashboard.html: INCLUDE (pinned page -> patched page + re-pin), ALREADY_PATCHED, or a
    problem. The C1 allowlist must accept exactly the reviewed pair and its reverse."""
    st = DP.state(root) if os.path.exists(_p(root, DASHBOARD)) else "ABSENT"
    out = {"state": st, "include": st == "PINNED", "repin_token": repin_token(), "problems": []}
    if st in ("PINNED", "PATCHED"):
        try:
            rel = _c1()
            pins = rel.effective_pins(os.path.abspath(root))
            pair = (DP.SOURCE_DASHBOARD_SHA256, DP.PATCHED_DASHBOARD_SHA256)
            out["allowlist_accepts_pair"] = pair in rel.DASHBOARD_REPIN and pair[::-1] in rel.DASHBOARD_REPIN
            out["effective_pin"] = pins.get(DASHBOARD)
            want = DP.SOURCE_DASHBOARD_SHA256 if st == "PINNED" else DP.PATCHED_DASHBOARD_SHA256
            if out["effective_pin"] != want:
                out["problems"].append(f"dashboard.html pin {str(out['effective_pin'])[:16]} does not match the page {want[:16]}")
            if st == "PINNED" and not out["allowlist_accepts_pair"]:
                out["problems"].append("C1 re-pin allowlist (c1_release.DASHBOARD_REPIN) does not yet accept the reviewed HP / Solar "
                                       f"dashboard pair {pair[0][:16]} <-> {pair[1][:16]} (separately approved protected change)")
        except Exception as e:   # noqa: BLE001
            out["problems"].append(f"C1 pin state unreadable: {type(e).__name__}: {e}")
    return out


def pins_consistent(root):
    """Every C1-pinned file equals its effective pin (after the pin log)."""
    rel = _c1()
    r = os.path.abspath(root)
    pins = rel.effective_pins(r)
    bad = [k for k, h in pins.items() if not os.path.isfile(_p(r, k)) or _sha_file(_p(r, k)) != h]
    return not bad, bad


def _append_pin(root, old, new, approve, reason):
    """Append one sealed, hash-chained dashboard.html entry to the C1 pin log (mirrors repin_dashboard.repin)."""
    rel = _c1()
    root_path, _ = rel.canonical_root(os.path.abspath(root))
    with rel.ReleaseLock(root_path, "repin", "c1-00000000-repin"):
        pins = rel.effective_pins(root_path)
        if pins.get(DASHBOARD) != old:
            raise PublishRefused(f"dashboard pin is {str(pins.get(DASHBOARD))[:16]}, expected {old[:16]}")
        if (old, new) not in rel.DASHBOARD_REPIN:
            raise PublishRefused("the C1 allowlist does not accept this dashboard change")
        if rel.sha256_file(rel.safe_path(root_path, DASHBOARD)) != new:
            raise PublishRefused("dashboard.html is not the page being pinned")
        others = [k for k, h in pins.items() if k != DASHBOARD and (not rel.safe_path(root_path, k).is_file()
                                                                    or rel.sha256_file(rel.safe_path(root_path, k)) != h)]
        if others:
            raise PublishRefused(f"other pinned files differ from their pins: {others}")
        entries = rel.read_pin_log(root_path)
        entry = {"seq": len(entries), "path": DASHBOARD, "old_sha256": old, "new_sha256": new, "approved_by": getpass.getuser(),
                 "host": socket.gethostname(), "approved_at": rel.now_utc(), "approval_token": approve, "reason": reason,
                 "checks": {"approved_dashboard_change": True, "other_pinned_files_unchanged": True},
                 "prev_entry_sha256": entries[-1]["entry_sha256"] if entries else ""}
        entry["entry_sha256"] = rel.seal_entry(entry)
        rel._makedirs(root_path, ["pins"])
        rel._write_replace(root_path, rel.safe_path(root_path, rel.PIN_LOG_REL),
                           (json.dumps(entries + [entry], indent=2, sort_keys=True) + "\n").encode("utf-8"))
        rel.read_pin_log(root_path)
    return entry


def _write_dashboard(root, data):
    dst = _p(root, DASHBOARD)
    tmp = f"{dst}.{uuid.uuid4().hex[:6]}.tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, dst)


# ------------------------------------------------------------------ methodology approval
def methodology_approval(store):
    p = store.path(*APPROVAL_FILE)
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None


def approve_methodology(store, cid, approve, by=None):
    """Record approval of the candidate's methodology (its method SHA-256). Later candidates built with the same
    methodology need no new approval; any code or rule change gives a new SHA-256 and needs one."""
    man, _, bad = CAND.load(store, cid)
    if bad:
        raise PublishRefused(f"candidate files changed since sealing: {bad}")
    msha = man.get("method_sha256")
    if msha != CAND.method_sha256():
        raise PublishRefused("candidate was built with a different methodology version than the current code")
    token = f"APPROVE METHOD {msha[:16]}"
    if approve != token:
        raise PublishRefused(f"approval must be exactly: {token}")
    rec = {"method_sha256": msha, "approved_by": by or getpass.getuser(), "host": socket.gethostname(), "approved_at": _now(),
           "candidate_reviewed": cid, "candidate_seal_sha256": man["seal_sha256"], "decisions": man.get("outstanding_decisions"),
           "presentation": man.get("presentation"), "approval_token": approve}
    prev = methodology_approval(store)
    rec["previous"] = prev
    p = store.path(*APPROVAL_FILE)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rec, f, indent=1, default=str)
    os.replace(tmp, p)
    store.event("methodology_approved", None, method_sha256=msha, candidate_id=cid, by=rec["approved_by"])
    return rec


# ------------------------------------------------------------------ translation (candidate -> dashboard files)
def _read(d, n):
    p = os.path.join(d, n)
    return pd.read_csv(p, low_memory=False, dtype={"lsoa21cd": str, "lad22cd": str, "laep": str, "dno": str, "LSOA21CD": str}) \
        if os.path.exists(p) else pd.DataFrame()


def month_modes(man, months):
    """COMBINED when the LCT Register vintage covers the whole month, else MCS_ONLY_PROVISIONAL."""
    cut = (man.get("lct_register") or {}).get("vintage_cutoff") or ""
    return {m: "COMBINED" if cut and _month_end(m) <= cut else "MCS_ONLY_PROVISIONAL" for m in months}


def _fy_index(p):
    return (int(p[5:7]) - 4) % 12 + 1


def _grid(tot, key, geos, months, cols):
    g = pd.MultiIndex.from_product([sorted(geos), months], names=["geography", "period"]).to_frame(index=False)
    t = tot.rename(columns={key: "geography"})
    t = t[t.geography.isin(set(geos))].groupby(["geography", "period"], as_index=False)[cols].sum() if len(t) else \
        pd.DataFrame(columns=["geography", "period", *cols])
    x = g.merge(t, on=["geography", "period"], how="left")
    x[cols] = x[cols].astype(float).fillna(0.0)
    x["ry"] = x.period.map(Y.regulatory_year)
    x["fy_k"] = x.period.map(_fy_index)
    x["cum_installs"] = x.groupby(["geography", "ry"]).installs.cumsum()
    x["cum_kw"] = x.groupby(["geography", "ry"]).kw.cumsum().round(6)
    return x


def _dfes_years(lsoa_years, key, value_cols, statuses=None):
    """{(geography, year): value} summed over AVAILABLE LSOAs; geographies whose status is UNAVAILABLE are omitted."""
    y = lsoa_years[lsoa_years.status == "AVAILABLE"].copy()
    y["v"] = y[value_cols].apply(pd.to_numeric, errors="coerce").fillna(0.0).sum(axis=1)
    k = "LSOA21CD" if key == "lsoa21cd" else key
    s = y.groupby([k, "year"]).v.sum()
    out = {(g, int(yr)): float(v) for (g, yr), v in s.items()}
    if statuses is not None:
        out = {kk: v for kk, v in out.items() if statuses.get(kk[0]) != "UNAVAILABLE"}
    return out


def _with_dfes(x, years):
    x["fy_start"] = [years.get((g, r - 1)) for g, r in zip(x.geography, x.ry)]
    x["fy_end"] = [years.get((g, r)) for g, r in zip(x.geography, x.ry)]
    flow = pd.to_numeric(x.fy_end, errors="coerce") - pd.to_numeric(x.fy_start, errors="coerce")
    x["bench_m"] = (flow / 12).round(6)
    x["bench_cum"] = (flow * x.fy_k / 12).round(6)
    return x


def translate(d, man, geo, solar_reference):
    """Every target's new content from a candidate folder. Returns {"frames": {(tech, level): frame}, "series": {...},
    "ecr": frame, "modes": {...}}."""
    months = [m for m in man["months"] if m >= Y.STOCK_START]
    modes = month_modes(man, months)
    lsoas = sorted(geo.ukpn_lsoas)
    frames = {}
    # ---- Heat Pump: Policy B where the LCT Register covers the month, otherwise MCS only (provisional)
    hp_years = _read(d, "hp_dfes_lsoa_years.csv")
    for lvl, key in LEVEL_KEY.items():
        pt = _read(d, f"policy_totals_{lvl}.csv")
        pt = pt[pt.technology == "Heat Pump"]
        pick = pt[((pt.policy == "B_MCS_PLUS_LCT_UNCONFIRMED") & pt.period.map(lambda m: modes.get(m) == "COMBINED")) |
                  ((pt.policy == "A_MCS_ONLY") & pt.period.map(lambda m: modes.get(m) == "MCS_ONLY_PROVISIONAL"))]
        pick = pick.rename(columns={"kw_known": "kw", "installs_capacity_unknown": "unknown"})
        if lvl == "lsoa":
            geos, statuses = lsoas, dict(zip(hp_years[hp_years.year == D_OPEN()].LSOA21CD, hp_years[hp_years.year == D_OPEN()].status)) if len(hp_years) else {}
        else:
            op = _read(d, f"hp_opening_{lvl}.csv")
            geos = [g for g in op.geography.dropna().astype(str) if g] if len(op) else sorted(pick[key].dropna().unique())
            statuses = dict(zip(op.geography.astype(str), op.status)) if len(op) else {}
        x = _grid(pick, key, geos, months, ["installs", "kw", "unknown"])
        frames[("Heat Pump", lvl)] = _with_dfes(x, _dfes_years(hp_years, key, ["domestic_heat_pump", "domestic_hybrid_heat_pump"], statuses)
                                                if len(hp_years) else {})
        frames[("Heat Pump", lvl)]["opening_status"] = frames[("Heat Pump", lvl)].geography.map(statuses).fillna("")
    # ---- Solar PV (approved by user 2026-12-10): installations <= 4 kW, MCS + LCT additions (kW); DFES <=4 kW band only as a
    # labelled reference. The candidate counts LCT additions only in months the LCT Register covers (same rule as month_modes).
    pv_years = _read(d, "solar_dfes_lsoa_years.csv")
    for lvl, key in LEVEL_KEY.items():
        st = _read(d, f"solar_series_totals_{lvl}.csv")
        dom = st[st.solar_series == "SOLAR_TOTAL_LE4"].assign(unknown=0.0)
        if lvl == "lsoa":
            geos = lsoas
        else:
            op = _read(d, f"solar_opening_{lvl}.csv")
            geos = [g for g in op.geography.dropna().astype(str) if g] if len(op) else sorted(dom[key].dropna().unique())
        x = _grid(dom, key, geos, months, ["installs", "kw", "unknown"])
        x = _with_dfes(x, _dfes_years(pv_years, key, ["small_rooftop_le_4kw"]) if len(pv_years) else {})
        if not solar_reference:
            x[["bench_m", "bench_cum"]] = None
        x[["fy_start", "fy_end"]] = None                    # no opening for this series
        frames[("Solar PV", lvl)] = x
    # ---- the Solar PV <= 4 kW series with its MCS / LCT composition, and ECR utility scale
    series = {}
    for lvl in ("dno", "la", "laep"):
        s = _read(d, f"recommended_solar_{lvl}_monthly.csv")
        if len(s):
            s = s[s.period.isin(months)].copy()
            s["month_mode"] = s.period.map(modes)
            s.loc[s.month_mode != "COMBINED", "note"] = "LCT Register does not yet cover this month: MCS only, provisional"
        series[lvl] = s
    ecr = _read(d, "ecr_solar_utility_monthly.csv")
    if len(ecr):
        ecr = ecr[ecr.period.isin(months)].assign(series="ECR_UTILITY_SCALE_SOLAR", unit="MW",
                                                   note="ECR connected solar sites >= 1 MW; separate from rooftop and small-scale series")
    return {"frames": frames, "series": series, "ecr": ecr, "modes": modes, "months": months}


def D_OPEN():
    from . import dfes as D
    return D.OPENING_YEAR


def _scenario(tech, solar_reference):
    if tech == "Heat Pump":
        return "HolisticTransition (DFES 2026, local)"
    return "HolisticTransition (DFES 2026) <=4 kW rooftop band - reference only" if solar_reference else ""


def _comparison_rows(x, tech, lvl, header, geo, man, solar_reference, periods):
    lad_name = {}
    for _, (dno, lad, nm) in geo.lsoa.items():
        if lad and nm:
            lad_name.setdefault(lad, nm)
    known = x.installs - x.unknown
    rows = pd.DataFrame({
        "period": x.period, "tech_type": tech,
        "actual_install_count": x.installs, "actual_total_kw": x.kw.round(6), "actual_cumulative_count": x.cum_installs,
        "actual_cumulative_kw": x.cum_kw, "dfes_monthly_benchmark": x.bench_m, "dfes_cumulative_benchmark": x.bench_cum,
        "dfes_scenario": _scenario(tech, solar_reference),
        "comparison_unit": "Number of installations" if tech == "Heat Pump" else "Installed capacity (kW), installations of 4 kW or less",
        "capacity_known_count": known, "capacity_unknown_count": x.unknown,
        "capacity_coverage_pct": (100 * known / x.installs.where(x.installs > 0)).round(6),
        "dfes_opening_stock": x.fy_start, "dfes_closing_stock": x.fy_end,
        "source": "MCS + LCT Register (Policy B)" if tech == "Heat Pump" else "MCS + LCT Register additions (<= 4 kW; MPAN de-duplication)"})
    if tech == "Heat Pump":
        rows["source"] = [("MCS + LCT Register (Policy B)" if man["_modes"].get(p) == "COMBINED" else "MCS only (provisional: LCT Register behind)")
                          for p in x.period]
    else:
        rows["source"] = [("MCS + LCT Register additions (<= 4 kW; MPAN de-duplication)" if man["_modes"].get(p) == "COMBINED"
                           else "MCS only, <= 4 kW (provisional: LCT Register behind)") for p in x.period]
    if lvl == "dno":
        rows["DNO"] = x.geography
    elif lvl == "la":
        rows["LAD22CD"] = x.geography
        rows["LAD22NM"] = x.geography.map(lad_name)
    elif lvl == "laep":
        rows["LAEP"] = x.geography
    else:
        rows["LSOA21CD"] = x.geography
        rows["DNO"] = x.geography.map(lambda c: geo.lsoa.get(c, ("", "", ""))[0])
        rows["LAEP"] = x.geography.map(lambda c: geo.lad_laep.get(geo.lsoa.get(c, ("", "", ""))[1], ""))
    for c in header:
        if c not in rows:
            rows[c] = None
    return rows[header]


def _hp_rows(x, lvl, header, geo):
    lad_name = {}
    for _, (dno, lad, nm) in geo.lsoa.items():
        if lad and nm:
            lad_name.setdefault(lad, nm)
    rows = pd.DataFrame({"period": x.period, "actual_install_count": x.installs, "actual_total_kw": x.kw.round(6),
                         "actual_cumulative_count": x.cum_installs, "actual_cumulative_kw": x.cum_kw,
                         "dfes_opening_stock": x.fy_start, "dfes_closing_stock": x.fy_end,
                         "period_end": x.period.map(_month_end), "time_grain": "month", "tech_type": "Heat Pump",
                         "observation_source": "ACTUAL", "metric": "monthly_installations", "is_interpolated": False,
                         "is_anchor": False, "value": x.installs})
    if lvl == "dno":
        rows["DNO"] = x.geography
    elif lvl == "la":
        rows["LAD22CD"] = x.geography
        rows["LAD22NM"] = x.geography.map(lad_name)
    else:
        rows["LAEP"] = x.geography
    for c in header:
        if c not in rows:
            rows[c] = None
    return rows[header]


def _csv_text(df, eol, header=True):
    buf = io.StringIO()
    df.to_csv(buf, index=False, header=header, lineterminator=eol)
    return buf.getvalue()


def _split_lines(data):
    """(eol, header line, [(line, tech_type)]) for a comparison file; refuses multi-line records."""
    text = data.decode("utf-8")
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(eol)
    if lines and lines[-1] == "":
        lines = lines[:-1]
    head = next(csv.reader([lines[0]]))
    ti = head.index("tech_type")
    out = []
    for ln in lines[1:]:
        rec = next(csv.reader([ln]))
        if len(rec) != len(head):
            raise PublishRefused("comparison file has a record spanning several lines or a wrong field count; not rewritten")
        out.append((ln, rec[ti]))
    return eol, lines[0], head, out


def preserved_digest(data):
    """(rows, sha256) of the lines that are not Heat Pump / Solar PV (must be identical before and after)."""
    _, _, _, rows = _split_lines(data)
    keep = [ln for ln, t in rows if t not in TECHS]
    return len(keep), _sha_bytes("\n".join(keep).encode("utf-8"))


def stage(root, store, cid, out_dir):
    """Write every target's proposed bytes under out_dir (same relative paths). Returns the staging report."""
    man, d, bad = CAND.load(store, cid)
    if bad:
        raise PublishRefused(f"candidate files changed since sealing: {bad}")
    geo = store.geo
    dstate = DP.state(root) if os.path.exists(_p(root, DASHBOARD)) else "ABSENT"
    solar_reference = dstate in ("PINNED", "PATCHED")          # the page after this release is the presentation page
    tr = translate(d, man, geo, solar_reference)
    man = {**man, "_modes": tr["modes"]}
    periods = _read(d, "periods.csv")
    files, report = {}, {"solar_reference": solar_reference, "modes": tr["modes"], "months": tr["months"]}

    def put(rel, data):
        p = _p(out_dir, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)
        files[rel] = _sha_bytes(data)

    preserved = {}
    for lvl, rel in COMPARISON.items():
        src = _p(root, rel)
        if not os.path.exists(src):
            raise PublishRefused(f"target {rel} is missing")
        data = open(src, "rb").read()
        eol, hline, head, rows = _split_lines(data)
        new = pd.concat([_comparison_rows(tr["frames"][(t, lvl)], t, lvl, head, geo, man, solar_reference, periods) for t in TECHS],
                        ignore_index=True)
        block = _csv_text(new, eol, header=False).split(eol)[:-1]
        first = next((i for i, (_, t) in enumerate(rows) if t in TECHS), len(rows))
        keep = [ln for ln, t in rows if t not in TECHS]
        before_first = sum(1 for _, t in rows[:first] if t not in TECHS)
        out = [hline] + keep[:before_first] + block + keep[before_first:]
        put(rel, (eol.join(out) + eol).encode("utf-8"))
        preserved[rel] = preserved_digest(data)
    for lvl, rel in HP_ACTUALS.items():
        src = _p(root, rel)
        data = open(src, "rb").read()
        eol = "\r\n" if b"\r\n" in data else "\n"
        head = next(csv.reader([data.decode("utf-8").split(eol)[0]]))
        put(rel, _csv_text(_hp_rows(tr["frames"][("Heat Pump", lvl)], lvl, head, geo), eol).encode("utf-8"))
    meta = json.load(open(_p(root, HP_METADATA), encoding="utf-8"))
    hp_dno = tr["frames"][("Heat Pump", "dno")]
    last = tr["months"][-1]
    meta["latest_actual_period"] = last
    meta["display_end_period"] = max(meta.get("display_end_period") or last, last)
    meta["actual_notes"] = {
        "source": "MCS + LCT Register, Policy B (data_manager/mcs, sealed candidate)", "grain": "month",
        "window": f"{tr['months'][0]} to {last}", "latest_complete_period": max((m for m, v in tr["modes"].items() if v == "COMBINED"), default=None),
        "provisional_periods": [m for m in tr["months"] if (periods.set_index("period").status.get(m) == "PROVISIONAL")] if len(periods) else [],
        "mcs_only_periods": [m for m, v in tr["modes"].items() if v != "COMBINED"],
        "n_dno": int(len(tr["frames"][("Heat Pump", "dno")])), "n_la": int(len(tr["frames"][("Heat Pump", "la")])),
        "n_laep": int(len(tr["frames"][("Heat Pump", "laep")])), "dno_install_sum": float(hp_dno.installs.sum()),
        "openings": "local DFES 2026 HolisticTransition per regulatory year; UNAVAILABLE areas blank, PARTIAL areas sum available LSOAs"}
    meta["mcs_publication"] = {"candidate_id": cid, "seal_sha256": man["seal_sha256"], "method_sha256": man.get("method_sha256"),
                               "labels": (man.get("presentation") or {}).get("Heat Pump")}
    put(HP_METADATA, (json.dumps(meta, indent=1, default=str) + "\n").encode("utf-8"))
    for lvl, rel in SOLAR_SERIES.items():
        put(rel, _csv_text(tr["series"][lvl], "\n").encode("utf-8"))
    put(SOLAR_ECR, _csv_text(tr["ecr"], "\n").encode("utf-8"))
    if dstate == "PINNED":
        with open(_p(root, DASHBOARD), encoding="utf-8", newline="") as f:
            put(DASHBOARD, DP.patched_dashboard(f.read()).encode("utf-8"))
    report.update(files=files, preserved=preserved, frames=tr["frames"], dashboard_state=dstate)
    return report


# ------------------------------------------------------------------ plan (read-only)
def _totals_before(root):
    out = {}
    try:
        c = pd.read_csv(_p(root, COMPARISON["dno"]), low_memory=False)
        c = c[c.tech_type.isin(TECHS)]
        for (t, dno), g in c.groupby(["tech_type", "DNO"]):
            out[f"{t}|{dno}"] = {"months": int(g.period.nunique()), "installs": float(g.actual_install_count.sum()),
                                 "kw": round(float(g.actual_total_kw.sum()), 3)}
    except Exception:   # noqa: BLE001
        pass
    return out


def plan(root, store, cid, out_dir=None):
    """Read-only. Validates the candidate, methodology approval, sources, QA, reconciliation and protected state, stages
    the proposed files (in out_dir, or a temporary folder that is removed) and returns the before/after preview and the
    exact approval token."""
    root = os.path.abspath(root)
    problems, warnings = [], []
    man, d, bad = CAND.load(store, cid)
    if bad:
        problems.append(f"candidate files changed since sealing: {bad}")
    seal = CAND._sha_json({k: v for k, v in man.items() if k not in ("created_at", "seal_sha256")})
    if seal != man.get("seal_sha256"):
        problems.append("candidate manifest does not match its seal")
    _, fp, cur_id = CAND.current_inputs(store, published_dir=_p(root, OUT_REL), integration_dir=_p(root, INT_REL))
    if fp != man.get("input_fingerprint"):
        problems.append(f"candidate is not current (sources, lookups, register, DFES, ECR, published files or method changed); "
                        f"current inputs give {cur_id}")
    appr = methodology_approval(store)
    if not appr:
        problems.append("methodology has not been approved (publish.approve_methodology)")
    elif appr.get("method_sha256") != man.get("method_sha256"):
        problems.append(f"approved methodology {appr.get('method_sha256', '')[:16]} differs from the candidate's {str(man.get('method_sha256'))[:16]}")
    months = [m for m in man["months"] if m >= Y.STOCK_START]
    modes = month_modes(man, months)
    mcs_only = [m for m, v in modes.items() if v != "COMBINED"]
    qa = _read(d, "qa.csv")
    failed = set(qa.check[~qa.passed.astype(bool)]) if len(qa) else {"qa.csv missing"}
    allowed = ALLOWED_QA_FAILURES_WHEN_MCS_ONLY if mcs_only else set()
    if failed - allowed:
        problems.append(f"candidate QA failures: {sorted(failed - allowed)}")
    if failed & allowed:
        warnings.append(f"LCT Register is behind the MCS history: {mcs_only} published MCS-only and provisional")
    cov = _read(d, "coverage.csv")
    if len(cov):
        miss = cov[cov.status == "MISSING"].month.tolist()
        if miss:
            problems.append(f"months without a registered MCS source: {miss}")
        low = cov[cov.status == "LOW_VOLUME_FLAG"].month.tolist()
        if low:
            warnings.append(f"low-volume months flagged (published, provisional): {low}")
    for rel in TARGETS:
        if rel not in (MANIFEST, *SOLAR_SERIES.values(), SOLAR_ECR) and not os.path.exists(_p(root, rel)):
            problems.append(f"target {rel} does not exist")
    if os.path.exists(_p(root, JOURNAL_REL)):
        problems.append("an interrupted publication must be recovered first (recover)")
    dash = dashboard_plan(root)
    if dash["state"] in ("PINNED", "PATCHED"):
        problems += dash["problems"]
    elif is_live(root):
        problems.append(f"dashboard.html is {dash['state']}, neither the pinned page nor the approved HP / Solar presentation page")
    tg = (*TARGETS, DASHBOARD) if dash["include"] else TARGETS
    before = {rel: (_sha_file(_p(root, rel)) if os.path.exists(_p(root, rel)) else None) for rel in tg}
    protected = protected_snapshot(root, (DASHBOARD, PIN_LOG_REL) if dash["include"] else ())
    ext = external_checks(root)
    tmp = out_dir or tempfile.mkdtemp(prefix="mcs-publish-plan-")
    preview, after = {}, {}
    try:
        if not problems or out_dir:
            rep = stage(root, store, cid, tmp)
            after = rep["files"]
            fr = rep["frames"]
            for t in TECHS:
                tot = lambda lvl: fr[(t, lvl)].groupby("period")[["installs", "kw"]].sum()
                if not (((tot("la") - tot("dno")).abs() < 1e-6).all().all() and ((tot("lsoa") - tot("dno")).abs() < 1e-6).all().all()
                        and (tot("laep") <= tot("dno") + 1e-6).all().all()):
                    problems.append(f"{t}: staged LSOA / LA totals do not equal DNO totals (or LAEP exceeds DNO)")
            aft = {}
            for t in TECHS:
                for dno, g in fr[(t, "dno")].groupby("geography"):
                    aft[f"{t}|{dno}"] = {"months": int(g.period.nunique()), "installs": float(g.installs.sum()), "kw": round(float(g.kw.sum()), 3)}
            preview = {"totals_before": _totals_before(root), "totals_after": aft, "preserved_rows": rep["preserved"],
                       "solar_reference_filled": rep["solar_reference"], "month_modes": rep["modes"]}
    finally:
        if not out_dir:
            shutil.rmtree(tmp, ignore_errors=True)
    digest = _sha_json({"before": before, "after": after, "protected": protected, "seal": man.get("seal_sha256"),
                        "dashboard": {k: v for k, v in dash.items() if k != "problems"},
                        "pin_log": _sha_file(_p(root, PIN_LOG_REL)) if os.path.exists(_p(root, PIN_LOG_REL)) else None})
    return {"root": root, "live": is_live(root), "candidate_id": cid, "seal_sha256": man.get("seal_sha256"),
            "method_sha256": man.get("method_sha256"), "valid": not problems, "problems": problems, "warnings": warnings,
            "targets_before": before, "targets_after": after, "protected_files": len(protected),
            "protected_sha256": _sha_json(protected), "external_checks": ext, "preview": preview, "plan_sha256": digest,
            "approval_token": f"PUBLISH HP-SOLAR {cid} {str(man.get('seal_sha256'))[:12]} {digest[:12]}",
            "dashboard": dash, "current": current(root)}


# ------------------------------------------------------------------ publish / rollback / recover
class _Lock:
    def __init__(self, root):
        self.p = _p(root, LOCK_REL)

    def __enter__(self):
        os.makedirs(os.path.dirname(self.p), exist_ok=True)
        try:
            fd = os.open(self.p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise PublishRefused(f"another publication holds the lock ({LOCK_REL})")
        os.write(fd, json.dumps({"pid": os.getpid(), "at": _now()}).encode())
        os.close(fd)
        return self

    def __exit__(self, *a):
        if os.path.exists(self.p):
            os.remove(self.p)


def current(root):
    p = _p(root, MANIFEST)
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None


def _bk(backup, rel):
    """Flat backup file name (keeps backup paths short on Windows)."""
    return os.path.join(backup, f"{TARGETS.index(rel) if rel in TARGETS else 99:02d}_{os.path.basename(rel)}")


def _restore(root, backup, before):
    """Put every target back to its recorded state (files absent before are removed); verify the hashes."""
    for rel, h in before.items():
        dst = _p(root, rel)
        if h is None:
            if os.path.exists(dst):
                os.remove(dst)
            continue
        src = _bk(backup, rel)
        tmp = f"{dst}.{uuid.uuid4().hex[:6]}.tmp"
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst)
    bad = [rel for rel, h in before.items() if (h is None and os.path.exists(_p(root, rel))) or
           (h is not None and _sha_file(_p(root, rel)) != h)]
    if bad:
        raise PublishRefused(f"restore did not reproduce {bad}; backup kept at {backup}")


def publish(root, store, cid, approve, allow_live=False, repin_approve=None):
    root = os.path.abspath(root)
    _guard_live(root, allow_live)
    with _Lock(root):
        p = plan(root, store, cid)
        if not p["valid"]:
            raise PublishRefused("; ".join(p["problems"]))
        if approve != p["approval_token"]:
            raise PublishRefused(f"approval must be exactly: {p['approval_token']}")
        include = p["dashboard"]["include"]
        if include and repin_approve != p["dashboard"]["repin_token"]:
            raise PublishRefused(f"the dashboard presentation change needs its own approval, exactly: {p['dashboard']['repin_token']}")
        pin_appended = False
        pub_id = "HPS-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
        backup = _p(root, f"{BACKUP_REL}/{pub_id}")
        os.makedirs(backup)
        for rel, h in p["targets_before"].items():
            if h is not None:
                shutil.copy2(_p(root, rel), _bk(backup, rel))
        bad_backup = [rel for rel, h in p["targets_before"].items() if h is not None and _sha_file(_bk(backup, rel)) != h]
        if bad_backup:
            raise PublishRefused(f"backup copy mismatch {bad_backup}; nothing was changed")
        if include and os.path.exists(_p(root, PIN_LOG_REL)):
            shutil.copy2(_p(root, PIN_LOG_REL), os.path.join(backup, "pin_log.json"))
        journal = {"publication_id": pub_id, "candidate_id": cid, "backup": os.path.relpath(backup, root).replace("\\", "/"),
                   "targets_before": p["targets_before"], "dashboard_included": include, "pin_appended": False, "started_at": _now()}
        with open(_p(root, JOURNAL_REL), "w", encoding="utf-8") as f:
            json.dump(journal, f, indent=1)
        stage_dir = tempfile.mkdtemp(prefix="mcs-pub-")
        try:
            rep = stage(root, store, cid, stage_dir)
            if rep["files"] != p["targets_after"]:
                raise PublishRefused("staged files differ from the approved plan")
            if os.path.exists(_p(root, MANIFEST)):                       # withdraw the old manifest first
                os.remove(_p(root, MANIFEST))
            _fault(root, "after_manifest_removed")
            for i, rel in enumerate(r for r in TARGETS if r != MANIFEST):   # data first; the page follows in the same transaction
                dst = _p(root, rel)
                tmp = f"{dst}.{uuid.uuid4().hex[:6]}.tmp"
                shutil.copyfile(os.path.join(stage_dir, *rel.split("/")), tmp)
                if _sha_file(tmp) != p["targets_after"][rel]:
                    os.remove(tmp)
                    raise PublishRefused(f"copy of {rel} does not match the plan")
                os.replace(tmp, dst)
                _fault(root, f"after_target_{i}")
            if include:
                _write_dashboard(root, open(os.path.join(stage_dir, DASHBOARD), "rb").read())
                _fault(root, "after_dashboard")
            # post-publication checks: exact bytes, preserved rows, protected files, C1 / SMMT unchanged
            mism = [rel for rel, h in p["targets_after"].items() if _sha_file(_p(root, rel)) != h]
            rows_changed = [rel for rel in COMPARISON.values()
                            if preserved_digest(open(_p(root, rel), "rb").read()) != tuple(rep["preserved"][rel])]
            prot = _sha_json(protected_snapshot(root, (DASHBOARD, PIN_LOG_REL) if include else ())) != p["protected_sha256"]
            ext = external_checks(root)
            ext_changed = ext != p["external_checks"]
            if mism or rows_changed or prot or ext_changed:
                raise PublishRefused(f"post-publication check failed: mismatched {mism}, other rows changed {rows_changed}, "
                                     f"protected files changed {prot}, C1/SMMT changed {ext_changed}")
            if include:
                _append_pin(root, DP.SOURCE_DASHBOARD_SHA256, DP.PATCHED_DASHBOARD_SHA256, repin_approve,
                            f"HP / Solar PV presentation patch (data_manager.mcs.dashboard_patch) applied with publication {pub_id}")
                pin_appended = True
                journal["pin_appended"] = True
                with open(_p(root, JOURNAL_REL), "w", encoding="utf-8") as f:
                    json.dump(journal, f, indent=1)
                ok, bad_pins = pins_consistent(root)
                if not ok:
                    raise PublishRefused(f"pinned files differ from the pin log after re-pin: {bad_pins}")
                _fault(root, "after_repin")
            _fault(root, "before_manifest")
            manifest = {"publication_id": pub_id, "candidate_id": cid, "seal_sha256": p["seal_sha256"], "method_sha256": p["method_sha256"],
                        "methodology_approval": {k: v for k, v in (methodology_approval(store) or {}).items() if k != "previous"},
                        "approval_token": approve, "published_by": getpass.getuser(), "host": socket.gethostname(),
                        "published_at": _now(), "months": rep["months"], "month_modes": rep["modes"],
                        "solar_reference_filled": rep["solar_reference"], "targets_before": p["targets_before"],
                        "targets_after": p["targets_after"], "preserved_rows": rep["preserved"],
                        "protected_sha256": p["protected_sha256"], "external_checks": p["external_checks"],
                        "backup": journal["backup"], "previous_publication": (p["current"] or {}).get("publication_id"),
                        "dashboard_included": include, "dashboard_before": p["targets_before"].get(DASHBOARD),
                        "dashboard_after": p["targets_after"].get(DASHBOARD)}
            tmp = _p(root, MANIFEST) + f".{uuid.uuid4().hex[:6]}.tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                json.dump(manifest, f, indent=1, default=str)
            os.replace(tmp, _p(root, MANIFEST))
        except BaseException as e:
            try:
                _restore(root, backup, p["targets_before"])
                if pin_appended:
                    _append_pin(root, DP.PATCHED_DASHBOARD_SHA256, DP.SOURCE_DASHBOARD_SHA256, repin_approve,
                                f"publication {pub_id} failed after the re-pin: dashboard restored to the pinned page")
                os.remove(_p(root, JOURNAL_REL))
                _log(root, {"action": "publish_failed_restored", "publication_id": pub_id, "error": str(e)[:300], "at": _now()})
            except Exception as e2:   # noqa: BLE001
                _log(root, {"action": "publish_failed_restore_failed", "publication_id": pub_id, "error": str(e2)[:300], "at": _now()})
            raise
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)
        os.remove(_p(root, JOURNAL_REL))
        _log(root, {"action": "publish", "publication_id": pub_id, "candidate_id": cid, "at": manifest["published_at"],
                    "backup": manifest["backup"]})
        store.event("published", None, publication_id=pub_id, candidate_id=cid, root=root)
        return manifest


def rollback(root, approve, allow_live=False):
    """Return every target to its state before the current publication (byte-identical), manifest included."""
    root = os.path.abspath(root)
    _guard_live(root, allow_live)
    with _Lock(root):
        cur = current(root)
        if not cur:
            raise PublishRefused("no Heat Pump / Solar PV publication is current")
        token = f"ROLLBACK HP-SOLAR {cur['publication_id']}"
        if approve != token:
            raise PublishRefused(f"approval must be exactly: {token}")
        inc = bool(cur.get("dashboard_included"))
        skip = (DASHBOARD, PIN_LOG_REL) if inc else ()
        prot = _sha_json(protected_snapshot(root, skip))
        ext = external_checks(root)
        _restore(root, _p(root, cur["backup"]), cur["targets_before"])
        if inc:
            _append_pin(root, DP.PATCHED_DASHBOARD_SHA256, DP.SOURCE_DASHBOARD_SHA256, approve,
                        f"publication {cur['publication_id']} rolled back: dashboard restored to the pinned page")
            ok, bad_pins = pins_consistent(root)
            if not ok:
                raise PublishRefused(f"pinned files differ from the pin log after rollback: {bad_pins}")
        if _sha_json(protected_snapshot(root, skip)) != prot or external_checks(root) != ext:
            raise PublishRefused("rollback changed files outside the publication targets")
        rec = {"action": "rollback", "publication_id": cur["publication_id"], "candidate_id": cur["candidate_id"], "at": _now(),
               "restored": cur["targets_before"]}
        _log(root, rec)
        return rec


def recover(root, approve, allow_live=False):
    """Finish an interrupted publication (journal present): restore every target from its backup."""
    root = os.path.abspath(root)
    _guard_live(root, allow_live)
    jp = _p(root, JOURNAL_REL)
    if not os.path.exists(jp):
        raise PublishRefused("no interrupted publication")
    j = json.load(open(jp, encoding="utf-8"))
    token = f"RECOVER HP-SOLAR {j['publication_id']}"
    if approve != token:
        raise PublishRefused(f"approval must be exactly: {token}")
    _restore(root, _p(root, j["backup"]), j["targets_before"])
    if j.get("pin_appended"):
        _append_pin(root, DP.PATCHED_DASHBOARD_SHA256, DP.SOURCE_DASHBOARD_SHA256, approve,
                    f"interrupted publication {j['publication_id']} recovered: dashboard restored to the pinned page")
    os.remove(jp)
    if os.path.exists(_p(root, LOCK_REL)):
        os.remove(_p(root, LOCK_REL))
    for d_, _, files in os.walk(_p(root, OUT_REL)):
        for n in files:
            if n.endswith(".tmp") and any(os.path.join(d_, n).startswith(_p(root, t)) for t in TARGETS):
                os.remove(os.path.join(d_, n))
    rec = {"action": "recover", "publication_id": j["publication_id"], "at": _now()}
    _log(root, rec)
    return rec


def status(root):
    root = os.path.abspath(root)
    if os.path.exists(_p(root, JOURNAL_REL)):
        return {"state": "INTERRUPTED", "journal": json.load(open(_p(root, JOURNAL_REL), encoding="utf-8"))}
    cur = current(root)
    if not cur:
        return {"state": "NONE"}
    bad = [rel for rel, h in cur["targets_after"].items() if not os.path.exists(_p(root, rel)) or _sha_file(_p(root, rel)) != h]
    return {"state": "ALTERED" if bad else "CURRENT", "publication_id": cur["publication_id"], "candidate_id": cur["candidate_id"],
            "mismatched": bad, "month_modes": cur.get("month_modes")}


def main(argv=None):
    import argparse
    from .store import Store
    ap = argparse.ArgumentParser(description="Heat Pump / Solar PV publication (status | plan | approve-method | publish | rollback | recover)")
    ap.add_argument("operation", choices=["status", "plan", "approve-method", "publish", "rollback", "recover"])
    ap.add_argument("--root", required=True)
    ap.add_argument("--workspace", help="MCS workspace (default: <repo>/lct_sources)")
    ap.add_argument("--candidate")
    ap.add_argument("--approve", default="")
    ap.add_argument("--repin-approve", default=None, help="publish: the dashboard re-pin token (when the release includes the page)")
    ap.add_argument("--allow-live", action="store_true")
    ap.add_argument("--out", help="plan: keep the staged files here")
    a = ap.parse_args(argv)
    st = Store(root=a.workspace) if a.workspace else Store()
    try:
        if a.operation == "status":
            out = status(a.root)
        elif a.operation == "plan":
            out = plan(a.root, st, a.candidate, a.out)
        elif a.operation == "approve-method":
            out = approve_methodology(st, a.candidate, a.approve)
        elif a.operation == "publish":
            out = publish(a.root, st, a.candidate, a.approve, allow_live=a.allow_live, repin_approve=a.repin_approve)
        elif a.operation == "rollback":
            out = rollback(a.root, a.approve, allow_live=a.allow_live)
        else:
            out = recover(a.root, a.approve, allow_live=a.allow_live)
        print(json.dumps(out, indent=1, default=str))
    except PublishRefused as e:
        print(json.dumps({"error": "PublishRefused", "message": str(e)}, indent=1))
        sys.exit(2)


if __name__ == "__main__":
    main()

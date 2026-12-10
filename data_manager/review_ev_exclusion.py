"""
REVIEW BUILDS ONLY: EV actuals without buses and HGVs (approved 2026-12-03: "in the dashboard, lets not show buses and hgvs";
standing decision D1 - review builds only, the live dashboard and project/output_processed/** stay frozen).

The review build takes a sealed EV body-type split (data_manager.ev_bodytype, EVBT-*) of the C1 release in force and writes
adjusted copies of the EV files INSIDE the review build only:

  actuals   ev_actuals_{dno,la,laep}.csv: for every period x geography x EV_Type (BEV / PHEV),
            review value = live C1 value - (Buses + HGV of the split at the same level). Before subtracting, the split's own
            per-level totals (all body types) must equal the live C1 values exactly, key for key; otherwise the build is refused.
  nowcast   smmt_nowcast_{dno,la,laep}.csv (months after the last C1 quarter): the Buses + HGV of the latest actual period
            (the nowcast baseline) at the same geography / fuel are subtracted, held flat. If the nowcast is not shown by the
            page (its baseline is not the latest actual, or its files do not match its manifest) nothing is changed.
            The embedded copy of smmt_nowcast_manifest.json gets the adjusted files' SHA-256 (the page checks them) and a
            "review_build_adjustment" record.
  kept      Cars, Vans, Motorcycles, Other and UNALLOCATED. Forecasts (monthly_forecast_*), metadata.json and every non-EV file
            are not touched. Every other byte of an adjusted CSV is kept (a round-trip guard refuses files that pandas would
            not reproduce exactly).
"""
import hashlib
import io
import json
import os
import re

import pandas as pd

INT = "project/output_processed/integration"
EXCLUDED = ("Buses", "HGV")
FUELS = ("BEV", "PHEV")
NOTE = ("EV actuals exclude buses and HGVs (DfT VEH0142 body-type split of the C1 release); "
        "forecasts are DFES/NESO as published.")
# level -> (geography column, actuals file, actuals value column, nowcast file)
LEVELS = {"dno": ("DNO", "ev_actuals_dno.csv", "install_count", "smmt_nowcast_dno.csv"),
          "la": ("LAD22CD", "ev_actuals_la.csv", "value", "smmt_nowcast_la.csv"),
          "laep": ("LAEP", "ev_actuals_laep.csv", "value", "smmt_nowcast_laep.csv")}
SPLIT_FILES = {"dno": "ev_bodytype_dno.csv", "la": "ev_bodytype_la.csv", "laep": "ev_bodytype_laep.csv"}
SMMT_MANIFEST = f"{INT}/smmt_nowcast_manifest.json"
METADATA = f"{INT}/metadata.json"
ID_RE = r"^EVBT-\d{6}-[0-9a-f]{12}$"


class ExclusionError(ValueError):
    pass


def adjusted_files():
    """Embedded files this module may change (relative paths)."""
    return [f"{INT}/{v[1]}" for v in LEVELS.values()] + [f"{INT}/{v[3]}" for v in LEVELS.values()] + [SMMT_MANIFEST]


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def default_c1_workspace():
    from data_manager.c1_refresh import config as C
    return C.Workspace().root


def current_c1_lsoa():
    """The C1 LSOA output of the C1 release in force (verified against its seals): {release_id, path, sha256}."""
    from data_manager.c1_refresh import sources
    from data_manager.ev_bodytype import sha256_file
    cur = sources.current_release(verify_inputs=True)
    p = os.path.join(cur["root"], *cur["lsoa_rel"].split("/"))
    return {"release_id": cur["release_id"], "path": os.path.abspath(p), "sha256": sha256_file(p)}


def split_dir(c1_workspace, sid):
    from data_manager import ev_bodytype as EB
    return os.path.join(os.path.abspath(c1_workspace), EB.SUBDIR, sid)


def validate_split(sid, c1_workspace=None, current_c1_sha=None, current_veh0142=None):
    """Refuse a split that is missing, not sealed / intact, QA-failed or (when current_c1_sha / current_veh0142 are given)
    built from another C1 LSOA output than the release in force, or from another VEH0142 than the one the split builder would
    resolve now (ev_bodytype.resolve_veh0142). Returns its manifest."""
    from data_manager import ev_bodytype as EB
    c1_workspace = c1_workspace or default_c1_workspace()
    if not sid:
        raise ExclusionError("choose an EV body-type split (EVBT-...): review builds exclude buses and HGVs from EV actuals")
    if not re.match(ID_RE, sid) or not os.path.isfile(os.path.join(split_dir(c1_workspace, sid), "manifest.json")):
        raise ExclusionError(f"EV body-type split {sid} not found in {os.path.join(os.path.abspath(c1_workspace), EB.SUBDIR)}")
    try:
        m = EB.load(c1_workspace, sid)
    except (OSError, ValueError) as e:
        raise ExclusionError(f"EV body-type split {sid} is not sealed: {e}")
    if not m.get("qa", {}).get("all_passed"):
        raise ExclusionError(f"EV body-type split {sid} failed QA")
    ok, detail = EB.verify(c1_workspace, sid)
    if not ok:
        raise ExclusionError(f"EV body-type split {sid} changed since sealing: {detail}")
    if current_c1_sha is not None or current_veh0142 is not None:
        check_current(m, current_c1_sha, current_veh0142)
    return m


def current_veh0142(registry_root=None):
    """The VEH0142 the split builder would use now: ev_bodytype.resolve_veh0142 (latest intact STAGED version of the DfT store,
    else ev/VEH0142.csv), the same resolution as build_current. Read-only; re-hashes the files."""
    from data_manager import ev_bodytype as EB
    return EB.resolve_veh0142(registry_root)


def check_current(m, current_c1_sha, current_veh0142=None):
    """Refuse a split manifest not built from the C1 LSOA output of the C1 release in force (when current_c1_sha is given) or
    not built from the VEH0142 the split builder would resolve now (when current_veh0142 is given)."""
    if current_c1_sha is not None and m["inputs"]["c1_lsoa"]["sha256"] != current_c1_sha:
        raise ExclusionError(f"EV body-type split {m['split_id']} is stale: it was built from a C1 LSOA output (SHA-256 "
                             f"{m['inputs']['c1_lsoa']['sha256'][:12]}) that is not the one of the C1 release in force "
                             f"({current_c1_sha[:12]}); build a new split on /c1-refresh")
    if current_veh0142 is None:
        return
    have = ((m.get("inputs") or {}).get("veh0142") or {}).get("sha256")
    want = current_veh0142.get("sha256")
    if have and want and have == want:
        return
    used = m.get("veh0142") or {}
    used_txt = (f"VEH0142 {used.get('source', '?')} SHA-256 {(have or 'not recorded')[:12]}, latest quarter {used.get('latest_quarter') or '?'}")
    if current_veh0142.get("source") == "STAGED":
        raise ExclusionError(f"EV body-type split {m['split_id']} is stale – newer VEH0142 staged, rebuild split: it was built from "
                             f"{used_txt}; the DfT store now has {current_veh0142.get('label')} (version {current_veh0142.get('version_id')}, "
                             f"{current_veh0142.get('quarter')}, canonical SHA-256 {(want or '?')[:12]}); build a new split on /c1-refresh")
    raise ExclusionError(f"EV body-type split {m['split_id']} is stale – VEH0142 input changed, rebuild split: it was built from "
                         f"{used_txt}; the split builder would now use {current_veh0142.get('source')} {current_veh0142.get('path')} "
                         f"(SHA-256 {(want or '?')[:12]}); build a new split on /c1-refresh")


def newest_valid(c1_workspace=None, current_c1_sha=None, current_veh0142=None):
    """Newest split that passes validate_split (None if there is none)."""
    from data_manager import ev_bodytype as EB
    c1_workspace = c1_workspace or default_c1_workspace()
    for s in EB.list_splits(c1_workspace):
        sid = s["manifest"].get("split_id")
        if not s["sealed_ok"]:
            continue
        try:
            validate_split(sid, c1_workspace, current_c1_sha, current_veh0142)
            return sid
        except ExclusionError:
            continue
    return None


# ------------------------------------------------------------------ arithmetic
def split_tables(d, lvl):
    """(totals, excluded) Series indexed (period, geography, fuel) from the split file of one level (DNO level: EPN/LPN/SPN
    rows; the split's own UKPN rows are checked against them)."""
    geo = LEVELS[lvl][0]
    s = pd.read_csv(os.path.join(d, SPLIT_FILES[lvl]), dtype={geo: str, "period": str})
    if lvl == "dno":
        uk = s[s[geo] == "UKPN"]
        s = s[s[geo] != "UKPN"]
        a = s.groupby(["period", "Fuel", "BodyType"])["ev_count"].sum().sort_index()
        b = uk.groupby(["period", "Fuel", "BodyType"])["ev_count"].sum().sort_index()
        if not a.equals(b.reindex(a.index)) or set(a.index) != set(b.index):
            raise ExclusionError("split ev_bodytype_dno.csv: UKPN rows differ from EPN + LPN + SPN")
    if s.duplicated(["period", geo, "Fuel", "BodyType"]).any():
        raise ExclusionError(f"split {SPLIT_FILES[lvl]}: duplicate period x {geo} x fuel x body type rows")
    key = ["period", geo, "Fuel"]
    tot = s.groupby(key)["ev_count"].sum()
    exc = s[s["BodyType"].isin(EXCLUDED)].groupby(key)["ev_count"].sum().reindex(tot.index, fill_value=0)
    tot.index.names = exc.index.names = ["period", "geo", "fuel"]
    return tot.astype("int64"), exc.astype("int64")


def _int(v, what):
    if re.fullmatch(r"-?\d+", v):
        return int(v), ""
    if re.fullmatch(r"-?\d+\.0+", v):
        return int(v.split(".")[0]), v[v.index("."):]
    raise ExclusionError(f"{what}: value {v!r} is not a whole number")


def _read(data, what):
    text = data.decode("utf-8")
    eol = "\r\n" if "\r\n" in text else "\n"
    df = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False)
    if df.to_csv(index=False, lineterminator=eol).encode("utf-8") != data:
        raise ExclusionError(f"{what}: cannot be rewritten byte-for-byte (unexpected CSV formatting); refusing to adjust it")
    return df, eol


def _subtract(data, what, geo, col, fuel_col, excluded_for):
    """Rewrite one CSV: value column minus excluded_for(row) per row; every other byte kept. Returns (bytes, rows)."""
    df, eol = _read(data, what)
    rows = []
    for i, r in df.iterrows():
        live, suffix = _int(r[col], what)
        x = excluded_for(r)
        new = live - x
        if new < 0:
            raise ExclusionError(f"{what}: {r['period']} {r[geo]} {r[fuel_col]}: buses + HGVs {x} exceed the value {live}")
        df.at[i, col] = f"{new}{suffix}"
        rows.append({"period": r["period"], "geo": r[geo], "fuel": r[fuel_col], "live": live, "excluded": x, "review": new})
    return df.to_csv(index=False, lineterminator=eol).encode("utf-8"), pd.DataFrame(rows, columns=["period", "geo", "fuel", "live", "excluded", "review"])


def apply(files, sdir, split_manifest=None):
    """Return (new_files, report). files: {relative path: bytes} of the review build (live EV copies). Only the files of
    adjusted_files() can change; raises ExclusionError when the split does not reconcile with the live C1 values."""
    out = dict(files)
    report = {"note": NOTE, "excluded_body_types": list(EXCLUDED), "levels": {}, "nowcast": {}}
    tables = {}
    for lvl, (geo, fn, col, _) in LEVELS.items():
        rel = f"{INT}/{fn}"
        tot, exc = split_tables(sdir, lvl)
        live = pd.read_csv(io.BytesIO(files[rel]), dtype={geo: str, "period": str})
        if live.duplicated(["period", geo, "EV_Type"]).any():
            raise ExclusionError(f"{fn}: duplicate period x {geo} x EV_Type rows")
        lv = live.set_index(["period", geo, "EV_Type"])[col]
        lv.index.names = ["period", "geo", "fuel"]
        if set(lv.index) != set(tot.index):
            raise ExclusionError(f"split {SPLIT_FILES[lvl]} and live {fn} cover different period x {geo} x fuel keys "
                                 f"({len(set(tot.index) - set(lv.index))} only in the split, {len(set(lv.index) - set(tot.index))} only live)")
        diff = (lv.astype("int64") != tot.reindex(lv.index))
        if diff.any():
            k = list(diff[diff].index[:3])
            raise ExclusionError(f"split {SPLIT_FILES[lvl]} totals differ from the live C1 values in {fn} for {int(diff.sum())} keys, e.g. {k}; "
                                 f"the split is not of the live C1 release")
        tables[lvl] = exc
        out[rel], rows = _subtract(files[rel], fn, geo, col, "EV_Type", lambda r, e=exc, g=geo: int(e[(r["period"], r[g], r["EV_Type"])]))
        report["levels"][lvl] = {"file": fn, "rows": int(len(rows)), "keys_reconciled": int(len(tot)),
                                 "excluded_total_by_period_fuel": {f"{p}|{f}": int(v) for (p, f), v in rows.groupby(["period", "fuel"]).excluded.sum().items()}}
        if lvl == "dno":
            report["dno_table"] = rows.to_dict("records")
    # ---- SMMT nowcast: held flat at the latest actual period's buses + HGVs
    man = json.loads(files[SMMT_MANIFEST])
    meta = json.loads(files[METADATA])
    base = man.get("baseline_period")
    names = [v[3] for v in LEVELS.values()]
    intact = all(man.get("files", {}).get(n) == _sha(files[f"{INT}/{n}"]) for n in names)
    if base != meta.get("latest_actual_period") or not intact:
        report["nowcast"] = {"state": "not shown by the page (baseline is not the latest actual, or files differ from the manifest): unchanged",
                             "baseline_period": base, "latest_actual_period": meta.get("latest_actual_period"), "files_match_manifest": intact}
        return out, report
    nrep = {"state": "adjusted", "baseline_period": base, "method": "buses + HGVs of the baseline (latest actual) period at the same geography "
            "and fuel subtracted from every nowcast month (held flat)", "levels": {}}
    new_hashes = {}
    for lvl, (geo, _, _, fn) in LEVELS.items():
        rel = f"{INT}/{fn}"
        exc = tables[lvl]

        def flat(r, e=exc, g=geo):
            k = (base, r[g], r["EV_Type"])
            if k not in e.index:
                raise ExclusionError(f"{fn}: no split value for {k} (baseline period {base})")
            return int(e[k])
        out[rel], rows = _subtract(files[rel], fn, geo, "value", "EV_Type", flat)
        new_hashes[fn] = _sha(out[rel])
        nrep["levels"][lvl] = {"file": fn, "rows": int(len(rows)), "months": sorted(rows.period.unique()),
                               "excluded_by_period_fuel": {f"{p}|{f}": int(v) for (p, f), v in rows.groupby(["period", "fuel"]).excluded.sum().items()}}
        if lvl == "dno":
            nrep["dno_table"] = rows.to_dict("records")
    m2 = dict(man)
    m2["files"] = {**man.get("files", {}), **new_hashes}
    m2["review_build_adjustment"] = {"note": NOTE, "split_id": (split_manifest or {}).get("split_id"),
                                     "split_seal_sha256": (split_manifest or {}).get("seal_sha256"), "method": nrep["method"],
                                     "live_files_sha256": {n: man["files"][n] for n in names}}
    eol = "\r\n" if b"\r\n" in files[SMMT_MANIFEST] else "\n"
    out[SMMT_MANIFEST] = (json.dumps(m2, indent=1).replace("\n", eol) + eol).encode("utf-8")
    report["nowcast"] = nrep
    return out, report


def network_values(files, periods=None):
    """{area: {fuel: {period: value}}} for UKPN Total / EPN / LPN / SPN and fuels Total / BEV / PHEV from the embedded DNO actuals
    and (if shown) nowcast files: the values the page plots at Network level."""
    a = pd.read_csv(io.BytesIO(files[f"{INT}/ev_actuals_dno.csv"]), dtype={"period": str})
    n = pd.read_csv(io.BytesIO(files[f"{INT}/smmt_nowcast_dno.csv"]), dtype={"period": str})
    rows = pd.concat([a.rename(columns={"install_count": "v"})[["period", "DNO", "EV_Type", "v"]],
                      n.rename(columns={"value": "v"})[["period", "DNO", "EV_Type", "v"]].assign(nowcast=True)], ignore_index=True)
    rows["nowcast"] = rows.get("nowcast", False)
    rows["nowcast"] = rows["nowcast"].fillna(False).astype(bool)
    out = {}
    for area in ("UKPN Total", "EPN", "LPN", "SPN"):
        r = rows if area == "UKPN Total" else rows[rows.DNO == area]
        for fuel in ("Total", "BEV", "PHEV"):
            x = r if fuel == "Total" else r[r.EV_Type == fuel]
            out.setdefault(area, {})[fuel] = {"actual": {p: int(v) for p, v in x[~x.nowcast].groupby("period").v.sum().items()},
                                              "nowcast": {p: int(v) for p, v in x[x.nowcast].groupby("period").v.sum().items()}}
    return out


def page_expected(values, period=None):
    """F4 (v1.8.1): copy of network_values() for the page metadata (ev_exclusion.expected) with the C1 value at the anchor period moved
    out of "actual" into "c1_2025_03": the page plots the DFES value there, so that C1 number is not an expected plotted actual."""
    period = period or ANCHOR_PERIOD
    out = {}
    for area, fuels in values.items():
        for fuel, v in fuels.items():
            act = dict(v.get("actual") or {})
            out.setdefault(area, {})[fuel] = {"c1_2025_03": act.pop(period, None), "actual": act, "nowcast": dict(v.get("nowcast") or {})}
    return out

# ------------------------------------------------------------------ Sentinel follow-up (2026-12-03)
ANCHOR_PERIOD = "2025-03"          # the page's EV_BASELINE_PERIOD: Network charts open from the DFES 31 March 2025 stock
NETWORK_AREAS = (("UKPN Total", "UKPN"), ("EPN", "EPN"), ("LPN", "LPN"), ("SPN", "SPN"))
COMPARISON = [f"project/output_processed/dashboard_comparison_{x}.csv" for x in ("dno_monthly", "la", "laep", "lsoa")]
# User decision 2026-12-03: the Network 31 March 2025 starting point is the DFES opening stock AS PUBLISHED (not reduced)
ANCHOR_NOTE = ("The 31 March 2025 starting point is the DFES opening stock as published. DFES EV stock covers cars, vans, taxis, PHVs and "
               "motorcycles and excludes buses and HGVs (the DFES HGV/bus workbook is not used), so it is on the same basis as the review "
               "actuals, which exclude buses and HGVs.")


def dfes_anchor(files, period=ANCHOR_PERIOD):
    """{area: {Total, BEV, PHEV}}: the embedded DFES value at `period` (monthly_forecast_dno.csv, forecast_source DFES), summed
    as the page sums it."""
    f = pd.read_csv(io.BytesIO(files[f"{INT}/monthly_forecast_dno.csv"]), dtype={"period": str})
    f = f[(f.forecast_source == "DFES") & (f.period == period)]
    out = {}
    for area, dno in NETWORK_AREAS:
        x = f if dno == "UKPN" else f[f.DNO == dno]
        out[area] = {"Total": float(x.value.sum()), **{t: float(x[x.EV_Type == t].value.sum()) for t in FUELS}}
    return out


def qa_summary(sdir, m=None):
    """'12 passed, 0 failed, 2 info' from the split's qa.csv (statuses PASS / FAIL / INFO / WARN)."""
    try:
        q = pd.read_csv(os.path.join(sdir, "qa.csv"))
        c = q.status.value_counts().to_dict()
    except (OSError, ValueError, AttributeError):
        qa = (m or {}).get("qa") or {}
        c = {"PASS": qa.get("passed", 0), "FAIL": qa.get("failed", 0), "INFO": (qa.get("total") or 0) - (qa.get("passed") or 0) - (qa.get("failed") or 0)}
    s = f"{c.get('PASS', 0)} passed, {c.get('FAIL', 0)} failed, {c.get('INFO', 0)} info"
    return s + (f", {c['WARN']} warn" if c.get("WARN") else "")


def source_text(m):
    """One line disclosing the split's VEH0142 source, latest VEH0142 quarter and carried-forward C1 quarters."""
    v = m.get("veh0142") or {}
    sha = str(v.get("sha256") or "")[:12]
    if v.get("source") == "STAGED":
        src = f"staged VEH0142 version {v.get('version_id')} ({v.get('label')})"
    elif v.get("source") == "PRODUCTION":
        src = f"production file ev/VEH0142.csv (SHA-256 {sha}; validated by the DfT store; no newer version staged)"
    else:
        src = f"fallback file ev/VEH0142.csv (SHA-256 {sha}; no VEH0142 staged in the DfT store)"
    cf = m.get("carried_forward_periods") or []
    return (f"Body-type split {m.get('split_id')}: {src}; latest VEH0142 quarter {v.get('latest_quarter')}; "
            f"C1 quarters using carried-forward shares: {', '.join(cf) if cf else 'none'}.")


def _non_ev(data):
    from data_manager.mcs import publish as PUB
    eol, hline, _, rows = PUB._split_lines(data)
    if (eol.join([hline] + [ln for ln, _ in rows]) + eol).encode("utf-8") != data:
        raise ExclusionError("comparison file cannot be split into lines byte-for-byte")
    return eol, hline, rows


def non_ev_digest(data):
    """SHA-256 of the header and every non-EV line of a comparison CSV (order kept)."""
    eol, hline, rows = _non_ev(data)
    return _sha((eol.join([hline] + [ln for ln, t in rows if t != "EV"]) + eol).encode("utf-8"))


def drop_ev_rows(data):
    """(bytes without the EV lines, EV lines dropped). Every other line is kept byte-for-byte and in order."""
    eol, hline, rows = _non_ev(data)
    keep = [ln for ln, t in rows if t != "EV"]
    return (eol.join([hline] + keep) + eol).encode("utf-8"), len(rows) - len(keep)

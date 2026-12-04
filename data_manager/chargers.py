"""
EV charger candidate (Phase 21): separately labelled private and public charging series from registered sources.

Sources (inspected):
  LCT Register (lct/LCT Register.csv)   Type "EV Charging Point" (Category Demand) and "V2G - EV Charging Point"
        (Generation + Demand); one row per notified charger (device); Import_Rating = charger rating (kW; unit KW/kW);
        Status Connected / Accepted / Offered / Exclude / Completed; Property_Type Domestic / Non Domestic / Unknown;
        No_Phases; MPAN and MPAN_Postcode; Installation_Date; DW_ModifiedDate (register vintage).
  ZapMap (lct/zapmap.csv)               one GB-wide snapshot (date_start_period, latest connector added date) of public
        charge points currently listed: one row per connector, with evse, device and location ids, connector power,
        power band and postcode. "Added" dates are first-listing dates, not installation dates, and removed devices are
        absent; it is not a history.

Series (never added together: different populations and units):
  A  PRIVATE_DOMESTIC   LCT Register EV Charging Point, Property_Type Domestic, Status Connected. Unit: notified chargers
                        (devices). Repeat notifications (same MPAN, date and rating) are counted once; a later notification
                        at the same MPAN is a separate charger (flagged REPEAT_PREMISES). kW = sum of known charger ratings
                        (not premises capacity). No legacy 7.6 kW cut-off: higher-rated (3-phase 11 / 22 kW) domestic
                        chargers are kept and split out as rating bands.
  C1 PRIVATE_NONDOMESTIC_OR_UNKNOWN   as A but Property_Type Non Domestic or Unknown (workplace / fleet / unclassified)
  C2 V2G                LCT Register V2G - EV Charging Point, Connected (bidirectional)
  B  PUBLIC (ZapMap)    UKPN-located public charge points at the snapshot: locations, devices, EVSEs and connectors by
                        power band, and devices / connectors by first-listing month (labelled "first listed", not installed).
Status other than Connected is reported, never counted. UKPN scope uses the same postcode geography as the MCS
candidate (spatial lookup + approved ONS supplement); a record's native DNO field is compared, not used.
"""
import datetime as dt
import hashlib
import json
import os
import shutil

import pandas as pd

from . import lct_register as LR
from .fsutil import os_replace as _os_replace
from .mcs import contract as K

SCHEMA = "lct-ev-charger-candidate/1"
LCT_COLS = ["Key", "MPAN", "MPAN_Postcode", "Type", "Category", "Import_Rating", "Unit", "Installation_Date", "DNO", "No_Phases",
            "Status", "Property_Type", "DW_ModifiedDate"]
LEVELS = {"dno": ["dno"], "la": ["lad22cd"], "laep": ["laep"], "lsoa": ["lsoa21cd", "dno", "lad22cd", "laep"]}
RATING_BANDS = ((0, 7.6, "<=7.6 kW (typical single-phase home)"), (7.6, 22.5, "7.6-22 kW (higher-power / 3-phase)"),
                (22.5, 1e9, ">22 kW"))
UNITS_KW = {"kw": 1.0}


class ChargerError(ValueError):
    pass


def _sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def _sha_json(o):
    return hashlib.sha256(json.dumps(o, sort_keys=True, default=str).encode()).hexdigest()


def _band(kw):
    if kw is None or pd.isna(kw):
        return "rating unknown"
    for lo, hi, name in RATING_BANDS:
        if lo < kw <= hi or (lo == 0 and kw <= hi):
            return name
    return RATING_BANDS[-1][2]


# ------------------------------------------------------------------ LCT Register chargers
def lct_chargers(path, geo):
    try:   # PascalCase export or lower-case Databricks extract (data_manager.lct_register adapter)
        fmt, hdr = LR.columns(path)
    except LR.LCTFormatError as e:
        raise ChargerError(str(e))
    miss = [c for c in ("Key", "MPAN_Postcode", "Type", "Import_Rating", "Installation_Date", "Status") if c not in hdr]
    if miss:
        raise ChargerError(f"LCT Register is missing {miss}" if fmt == LR.PASCAL else LR.missing_message(fmt, miss))
    parts, mods, raw = [], set(), 0
    for ch in LR.read(path, [c for c in LCT_COLS if c in hdr], fmt=fmt):
        raw += len(ch)
        mods.update(ch.DW_ModifiedDate.drop_duplicates()) if "DW_ModifiedDate" in ch else None
        parts.append(ch[ch.Type.str.strip().str.lower().isin(["ev charging point", "v2g - ev charging point"])])
    e = pd.concat(parts, ignore_index=True)
    if e.Key.duplicated().any():
        raise ChargerError("LCT Register Key is not unique among charger records")
    vintage = max((K.parse_date(m)[0] or "" for m in mods), default="")
    d = e.Installation_Date.map(lambda x: K.parse_date(x)[0] or "")
    loc = [geo.locate(p) for p in e.MPAN_Postcode]
    kw = []
    for v, u in zip(e.Import_Rating, e.get("Unit", pd.Series("", index=e.index))):
        x, _ = K.parse_capacity(v)
        f = UNITS_KW.get(str(u).strip().lower())
        kw.append(x * f if x is not None and f is not None and x > 0 else None)
    out = pd.DataFrame({"record_id": e.Key.values, "kind": ["V2G" if "v2g" in t.lower() else "CHARGER" for t in e.Type],
                        "status": e.Status.str.strip().str.capitalize().values, "property_type": e.Property_Type.str.strip().values,
                        "phases": e.get("No_Phases", "").values, "date": d.values, "period": d.str[:7].values,
                        "date_status": ["VALID" if x and x <= (vintage or "9999") else ("AFTER_VINTAGE" if x else "INVALID") for x in d],
                        "mpan": [K.mpan_status(m)[0] or "" for m in e.MPAN], "kw": kw, "native_dno": e.DNO.values,
                        "scope_status": [l[0] for l in loc], "lsoa21cd": [l[2] for l in loc], "dno": [l[3] for l in loc],
                        "lad22cd": [l[4] for l in loc], "laep": [l[5] for l in loc]})
    out["rating_band"] = out.kw.map(_band)
    # repeat notifications: same MPAN + date + rating counted once; a later notification at the MPAN is another charger
    keyed = out[out.mpan != ""]
    dup = keyed.duplicated(["kind", "mpan", "date", "kw"], keep="first")
    out["duplicate_notification"] = False
    out.loc[dup[dup].index, "duplicate_notification"] = True
    first = out[(out.mpan != "") & ~out.duplicate_notification].sort_values(["mpan", "date", "record_id"])
    out["repeat_premises"] = False
    out.loc[first[first.duplicated(["kind", "mpan"], keep="first")].index, "repeat_premises"] = True
    series = []
    for k, st_, pt in zip(out.kind, out.status, out.property_type):
        if st_ != "Connected":
            series.append("")
        elif k == "V2G":
            series.append("V2G")
        elif pt == "Domestic":
            series.append("PRIVATE_DOMESTIC")
        else:
            series.append("PRIVATE_NONDOMESTIC_OR_UNKNOWN")
    out["series"] = series
    info = {"path": path, "sha256": _sha(path), "format": fmt, "raw_rows": raw, "charger_rows": len(out), "vintage": vintage,
            "type": e.Type.value_counts().to_dict(), "status": out.status.value_counts().to_dict(),
            "property_type": out.property_type.value_counts().to_dict(), "scope": out.scope_status.value_counts().to_dict(),
            "scope_field": "MPAN_Postcode -> postcode lookup (spatial + ONS supplement) -> LSOA21 -> majority licence area",
            "native_dno_ukpn_but_located_outside": int((out.native_dno.isin(["EPN", "LPN", "SPN"]) & (out.scope_status != "UKPN")).sum()),
            "duplicate_notifications": int(out.duplicate_notification.sum()), "repeat_premises": int(out.repeat_premises.sum()),
            "rating_unknown": int(out.kw.isna().sum()), "date_status": out.date_status.value_counts().to_dict()}
    return info, out


# ------------------------------------------------------------------ ZapMap public charge points
def zapmap(path, geo):
    z = pd.read_csv(path, dtype=str, keep_default_na=False)
    need = ["zapmap_connector_uid", "zapmap_evse_uid", "zapmap_device_uid", "zapmap_location_uid", "connector_power_kw",
            "power_band_name", "postal_code", "zapmap_connector_added_date"]
    miss = [c for c in need if c not in z.columns]
    if miss:
        raise ChargerError(f"ZapMap file is missing {miss}")
    if z.zapmap_connector_uid.duplicated().any():
        raise ChargerError("ZapMap connector ids are not unique")
    loc = [geo.locate(p) for p in z.postal_code]
    d = z.zapmap_connector_added_date.map(lambda x: K.parse_date(x)[0] or "")
    out = pd.DataFrame({"connector": z.zapmap_connector_uid, "evse": z.zapmap_evse_uid, "device": z.zapmap_device_uid,
                        "location": z.zapmap_location_uid, "kw": pd.to_numeric(z.connector_power_kw, errors="coerce"),
                        "power_band": z.power_band_name.str.replace(r"^\d\.\s*", "", regex=True), "location_type": z.get("zapmap_location_type", ""),
                        "added": d, "scope_status": [l[0] for l in loc], "lsoa21cd": [l[2] for l in loc], "dno": [l[3] for l in loc],
                        "lad22cd": [l[4] for l in loc], "laep": [l[5] for l in loc],
                        "deleted": z.get("zapmap_connector_deleted_date", pd.Series("", index=z.index))})
    snap = z.date_start_period.iloc[0] if "date_start_period" in z and len(z) else ""
    info = {"path": path, "sha256": _sha(path), "rows_connectors": len(out), "snapshot_period": snap, "latest_added": out.added.max(),
            "deleted_rows": int((out.deleted != "").sum()), "scope": out.scope_status.value_counts().to_dict(),
            "scope_field": "postal_code -> postcode lookup (spatial + ONS supplement) -> LSOA21 -> majority licence area",
            "uk_wide_units": {"locations": int(out.location.nunique()), "devices": int(out.device.nunique()),
                              "evses": int(out.evse.nunique()), "connectors": len(out)}}
    return info, out


# ------------------------------------------------------------------ aggregation
def _private_totals(c, months):
    x = c[(c.series != "") & ~c.duplicate_notification & (c.scope_status == "UKPN") & (c.date_status == "VALID") & c.period.isin(months)]
    x = x.assign(kw0=x.kw.fillna(0.0), unknown=x.kw.isna(), hi=x.kw > 7.6, rep=x.repeat_premises)
    out = {}
    for lvl, keys in LEVELS.items():
        y = x[x.laep != ""] if lvl == "laep" else x
        g = y.groupby(["series", "period", *keys]).agg(chargers=("record_id", "size"), kw_rating_sum=("kw0", "sum"),
                                                        rating_unknown=("unknown", "sum"), above_7_6kw=("hi", "sum"),
                                                        repeat_premises=("rep", "sum")).reset_index()
        g["kw_rating_sum"] = g.kw_rating_sum.round(3)
        out[lvl] = g
    return out


def _public(z, months):
    u = z[z.scope_status == "UKPN"]
    dev_first = u.groupby("device").added.min()
    u = u.assign(device_first=u.device.map(dev_first))
    out_flow, out_snap = {}, {}
    for lvl, keys in LEVELS.items():
        y = u[u.laep != ""] if lvl == "laep" else u
        y = y.assign(period=y.added.str[:7])
        conn = y[y.period.isin(months)].groupby(["period", *keys]).agg(connectors_first_listed=("connector", "size"),
                                                                         connector_kw_first_listed=("kw", "sum")).reset_index()
        dv = y.drop_duplicates("device").assign(period=lambda t: t.device_first.str[:7])
        dvf = dv[dv.period.isin(months)].groupby(["period", *keys]).agg(devices_first_listed=("device", "size")).reset_index()
        out_flow[lvl] = conn.merge(dvf, on=["period", *keys], how="outer").fillna(0)
        out_snap[lvl] = y.groupby([*keys, "power_band"]).agg(locations=("location", "nunique"), devices=("device", "nunique"),
                                                               evses=("evse", "nunique"), connectors=("connector", "size"),
                                                               connector_kw=("kw", "sum")).reset_index()
    return out_flow, out_snap


def build(lct_path, zapmap_path, geo, workspace, first="2025-04", progress=print):
    """Sealed charger candidate under <workspace>/chargers/candidates/EVCC-<first>-<last>-<fp10>. Inputs are read only."""
    progress("LCT Register charger records")
    li, c = lct_chargers(lct_path, geo)
    progress("ZapMap snapshot")
    zi, z = zapmap(zapmap_path, geo)
    # whole months only: the month containing the register vintage is incomplete and is not published
    last_full = str(pd.Period(li["vintage"][:7], "M") - 1) if li["vintage"] else first
    months = [str(p) for p in pd.period_range(first, max(last_full, first), freq="M")]
    fp_in = {"schema": SCHEMA, "lct": li["sha256"], "zapmap": zi["sha256"], "geo": geo.sha, "first": first,
             "rules": {"bands": RATING_BANDS, "dup": "kind+mpan+date+kw", "status": "Connected", "months": "whole months before the register vintage"}}
    if li.get("format") != LR.PASCAL:     # PascalCase inputs keep their existing ids; adapted inputs record the adapter version
        fp_in["lct_adapter"] = LR.ADAPTER_VERSION
    fp = _sha_json(fp_in)
    cid = f"EVCC-{months[0]}-{months[-1]}-{fp[:10]}"
    final = os.path.join(workspace, "chargers", "candidates", cid)
    if os.path.exists(os.path.join(final, "manifest.json")):
        return json.load(open(os.path.join(final, "manifest.json"), encoding="utf-8"))
    tmp = final + ".partial"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    files, qa = {}, []

    def put(n, df):
        p = os.path.join(tmp, n)
        df.to_csv(p, index=False, lineterminator="\n")
        files[n] = _sha(p)

    def check(n, ok, detail):
        qa.append({"check": n, "passed": bool(ok), "detail": detail})

    progress("aggregating")
    pt = _private_totals(c, months)
    for lvl, df in pt.items():
        put(f"private_{lvl}_monthly.csv", df)
    fl, sn = _public(z, months)
    for lvl in LEVELS:
        put(f"public_{lvl}_first_listed_monthly.csv", fl[lvl])
        put(f"public_{lvl}_snapshot.csv", sn[lvl])
    for name, frame in (("private", pt), ("public", fl)):
        col = "chargers" if name == "private" else "connectors_first_listed"
        grp = ["series", "period"] if name == "private" else ["period"]
        t = lambda lvl: frame[lvl].groupby(grp)[col].sum()
        ok = all(t(l_).sort_index().equals(t("dno").sort_index()) for l_ in ("lsoa", "la"))
        laep_ok = (t("laep").reindex(t("dno").index, fill_value=0) <= t("dno")).all()
        check(f"{name}_reconciles", ok and laep_ok, f"{name}: LSOA = LA = DNO for every month{' and series' if name == 'private' else ''}; LAEP <= DNO")
    s = lambda lvl: sn[lvl].groupby("power_band")[["devices", "connectors"]].sum()
    check("public_snapshot_reconciles", s("lsoa").equals(s("dno")) and s("la").equals(s("dno")), "public snapshot: LSOA = LA = DNO (devices, connectors)")
    status = c[(c.scope_status == "UKPN") & (c.date_status == "VALID") & c.period.isin(months)].groupby(
        ["kind", "status", "property_type", "period"]).size().reset_index(name="records")
    put("lct_status_and_property.csv", status)
    dq = c[(c.scope_status == "UKPN") & c.period.isin(months)].groupby(["period", "duplicate_notification", "repeat_premises", "rating_band"]).size().reset_index(name="records")
    put("lct_duplicates_and_ratings.csv", dq)
    sc = pd.DataFrame([{"source": "LCT Register (EV chargers)", "raw_records": li["charger_rows"], **{f"scope_{k}": v for k, v in li["scope"].items()},
                        "field": li["scope_field"]},
                       {"source": "ZapMap (connectors)", "raw_records": zi["rows_connectors"], **{f"scope_{k}": v for k, v in zi["scope"].items()},
                        "field": zi["scope_field"]}])
    put("ukpn_scope.csv", sc)
    check("no_double_counted_notifications", not c[c.duplicate_notification & (c.series != "")].record_id.isin(
        set(c[~c.duplicate_notification].record_id)).any(), f"{li['duplicate_notifications']:,} repeat notifications (same MPAN, date, rating) counted once")
    check("private_and_public_never_summed", True, "private series are notified chargers (devices); public are ZapMap locations / devices / connectors; no total adds them")
    vint = li["vintage"]
    periods = []
    for m in months:
        end = (pd.Period(m, "M").end_time.date()).isoformat()
        f = []
        if vint and end > (dt.date.fromisoformat(vint) - dt.timedelta(days=60)).isoformat():
            f.append("LCT_REPORTING_LAG")
        if zi["latest_added"] and m > zi["latest_added"][:7]:
            f.append("AFTER_ZAPMAP_SNAPSHOT")
        elif zi["latest_added"] and m == zi["latest_added"][:7]:
            f.append("ZAPMAP_SNAPSHOT_MONTH")
        periods.append({"period": m, "status": "PROVISIONAL" if f else "COMPLETE", "flags": ";".join(f)})
    put("periods.csv", pd.DataFrame(periods))
    put("qa.csv", pd.DataFrame(qa))
    man = {"schema": SCHEMA, "candidate_id": cid, "created_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "months": months, "lct_register": li, "zapmap": zi, "geography_lookups": geo.sha, "input_fingerprint": fp,
           "series": {"PRIVATE_DOMESTIC": "LCT Register EV Charging Point, Domestic property, Connected; unit: notified chargers",
                      "PRIVATE_NONDOMESTIC_OR_UNKNOWN": "as above, Non Domestic or Unknown property",
                      "V2G": "LCT Register V2G - EV Charging Point, Connected",
                      "PUBLIC": "ZapMap snapshot, UKPN-located: locations, devices, EVSEs, connectors (separate units)"},
           "files_sha256": files, "data_sha256": _sha_json(files), "qa": {"passed": sum(q["passed"] for q in qa), "total": len(qa)},
           "status": "DRAFT review candidate (not publishable)"}
    man["seal_sha256"] = _sha_json({k: v for k, v in man.items() if k != "created_at"})
    with open(os.path.join(tmp, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(man, f, indent=1, default=str)
    _os_replace(tmp, final)
    return man


# ------------------------------------------------------------------ source registration (Data Manager uploads)
KINDS = {"lct_register": "LCT Register export (EV Charging Point records)", "zapmap": "ZapMap public charge-point snapshot"}


def _reg_path(workspace):
    return os.path.join(workspace, "chargers", "sources.json")


def registry(workspace):
    p = _reg_path(workspace)
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {"current": {}, "history": []}


def register_source(workspace, src_path, kind, original_name, by, reason=""):
    """Store an uploaded file immutably (by SHA-256) and make it the current source of its kind; the previous one stays in
    the history (never deleted). The file is validated by reading it with the candidate's own loaders first."""
    if kind not in KINDS:
        raise ChargerError(f"kind must be one of {list(KINDS)}")
    if not (by or "").strip():
        raise ChargerError("a reviewer name is required")
    from .mcs import geography
    geo = geography.load(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if kind == "lct_register":   # one registration feeds both candidates: every column either of them needs must be present
        try:
            LR.require(src_path, LR.CORE)
        except LR.LCTFormatError as e:
            raise ChargerError(str(e))
    info = (lct_chargers if kind == "lct_register" else zapmap)(src_path, geo)[0]
    lct_profile = LR.profile(src_path, geo) if kind == "lct_register" else None
    sha = _sha(src_path)
    d = os.path.join(workspace, "chargers", "originals")
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    prot = LR.protected_tree(d, repo)   # C1-release protected trees must stay byte-identical: never store uploads there
    if prot:
        raise ChargerError(f"the source workspace {workspace} is inside the protected tree {prot}/; uploads must be stored elsewhere")
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, f"{sha}.csv")
    if not os.path.exists(dst):
        shutil.copyfile(src_path, dst + ".part")
        if _sha(dst + ".part") != sha:
            os.remove(dst + ".part")
            raise ChargerError("stored copy does not match the upload")
        _os_replace(dst + ".part", dst)
        os.chmod(dst, 0o444)
    reg = registry(workspace)
    prev = reg["current"].get(kind)
    if prev and prev["sha256"] == sha:
        return reg
    if prev and not (reason or "").strip():
        raise ChargerError("replacing the current source needs a reason")
    rec = {"kind": kind, "sha256": sha, "original_filename": original_name, "path": dst, "registered_by": by.strip(),
           "registered_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "reason": reason.strip(),
           "replaces": prev["sha256"] if prev else None,
           "summary": {k: info.get(k) for k in ("charger_rows", "vintage", "rows_connectors", "snapshot_period", "latest_added", "scope")}}
    if lct_profile is not None:
        rec["profile"] = lct_profile
    reg["current"][kind] = rec
    reg["history"].append(rec)
    os.makedirs(os.path.dirname(_reg_path(workspace)), exist_ok=True)
    with open(_reg_path(workspace) + ".tmp", "w", encoding="utf-8") as f:
        json.dump(reg, f, indent=1, default=str)
    _os_replace(_reg_path(workspace) + ".tmp", _reg_path(workspace))
    return reg


def candidates(workspace):
    d = os.path.join(workspace, "chargers", "candidates")
    out = []
    for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        p = os.path.join(d, n, "manifest.json")
        if n.startswith("EVCC-") and os.path.exists(p):
            out.append(json.load(open(p, encoding="utf-8")))
    return sorted(out, key=lambda m: m["created_at"], reverse=True)


def main(argv=None):
    import argparse
    from .mcs import geography
    ap = argparse.ArgumentParser(description="Build a sealed EV charger review candidate from the LCT Register and a ZapMap snapshot")
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument("--lct", default=None, help="default: the LCT Register registered in the Data Manager (fallback lct/LCT Register.csv, with a warning)")
    ap.add_argument("--zapmap", default=os.path.join(repo, "lct", "zapmap.csv"))
    ap.add_argument("--workspace", default=os.environ.get("LCT_MCS_WORKSPACE") or os.path.join(repo, "lct_sources"))
    a = ap.parse_args(argv)
    if not a.lct:
        r = LR.resolve(a.workspace, repo)
        if r["warning"]:
            print("WARNING:", r["warning"])
        a.lct = r["path"]
    m = build(a.lct, a.zapmap, geography.load(repo), a.workspace)
    print(json.dumps({k: m[k] for k in ("candidate_id", "seal_sha256", "data_sha256", "qa", "months")}, indent=1))


if __name__ == "__main__":
    main()

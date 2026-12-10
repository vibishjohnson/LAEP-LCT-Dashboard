"""
LCT Register: one registration and one column adapter for every consumer (MCS candidate, charger candidate).

Registration
  The operator extracts the register from Databricks and registers the CSV on /lct-register (or /ev-chargers).
  It is stored once, read-only, by SHA-256 under <workspace>/chargers/originals/ (workspace = LCT_MCS_WORKSPACE or
  <repo>/lct_sources; never inside lct/, project/ or templates/, which are C1-release protected trees). Previous
  versions stay in the history; replacing needs a name and a reason (data_manager.chargers.register_source).
  resolve() returns the registered file for both candidates; without a registration it falls back to
  lct/LCT Register.csv and says so (warning text carried into candidate manifests and pages).

Column adapter (two formats, checked against the real files lct/LCT Register.csv and lct/lct_register_latest.csv)
  PASCAL      legacy export: Key, MPAN, MPAN_Postcode, Type, ..., DW_ModifiedDate (44 columns). Read unchanged.
  DATABRICKS  lower-case extract (47 columns): every PascalCase column has a lower-case counterpart (MAPPING), plus
              agreed_limited_export, source (SAP_CRM / LEGACY / MCS_IMPORT) and adls_last_merged.
  Value evidence behind the mapping (rows matched on content - MPAN + technology (+ date) - because Key values are
  NOT a shared identity between the two exports: on equal Key values the MPAN agrees in 0% of rows):
    - Type: Databricks uses consolidated names ("Heat Pump", "Solar PV"; no "Air Source Heat Pump" /
      "Solar Photovoltaic"); contract.classify_technology maps both spellings to the same technology. "Solar & Battery"
      (Databricks only) is not a recognised technology under the existing classifier (reported, not reclassified).
    - Status, DNO, Unit, Category, No_Phases: same value domains (Databricks adds Status "Expired"; Unit "MW" exists).
    - Generation_Rating: SAP_CRM rows matched on MPAN + technology + date agree in 98.4% of pairs.
    - Installation_Date: ISO dates in both. Databricks LEGACY rows have NO installation_date (169,965 of 169,965); their
      commissioning_date equals the legacy export's Installation_Date in 97.9% of uniquely matched pairs (the legacy
      export's own Commissioning_Date agrees in 5.5%). So for source = LEGACY only, a blank installation_date is taken
      from commissioning_date (counted and reported: dates_from_commissioning). No other row is back-filled.
    - source = MCS_IMPORT corresponds to the legacy export's Initiate_Request = "MCS_Import" (55,531 MPAN + technology
      matches; dates agree 88.5%, ratings 97.4%); Initiate_Request is set to "MCS_Import" for those rows so their MCS
      array rating is not used as AC capacity (connection.load_lct_generation), as for the legacy export.
    - Vintage (DW_ModifiedDate) <- lct_modified_date. lct_modified_date equals adls_last_merged in 100% of rows of the
      real extract; lct_modified_date is chosen because it is the register's record-modification time (the meaning of
      DW_ModifiedDate) while adls_last_merged is a lake-merge time that could diverge in future extracts.

Adapter version 2 (approved fix 2026-12-07, real export 'DFES 2027 lct register.csv', SHA-256 320a8b10...7a7d):
    - The export writes missing values as the literal string 'null' (e.g. installation_date in all 169,965 LEGACY rows and
      14,157 SAP_CRM rows). For the DATABRICKS format only, every column's null tokens (NULL_TOKENS, any case, surrounding
      whitespace ignored) and whitespace-only values are read as missing ('') before mapping, so the LEGACY
      commissioning_date fallback applies. The PASCAL format is read exactly as before.
    - lct_modified_date is written as '2026-11-23T09:52:13.189Z' (parsed by mcs.contract.parse_date since 2026-12-07).
    - Rows still without a usable installation date are not dated (never invented): they are excluded from monthly counts
      and reported (profile: installation_date_missing_*; candidate manifests: warning when UKPN Connected rows have none).
      Dates after the register vintage are reported as a warning count (candidates keep treating them as AFTER_VINTAGE).
Profiles stored at registration carry the adapter version that computed them; current_profile() recomputes a profile made
by an older adapter into <workspace>/cache/lct_register_profiles/ (keyed by file SHA-256 + adapter version), so a stale
profile is refreshed without a re-upload and the registration record (sources.json) is never rewritten.
"""
import collections
import datetime as dt
import json
import os
import threading

import pandas as pd

ADAPTER_VERSION = "lct-register-adapter/2"
NULL_TOKENS = ("null", "none", "nan")   # compared case-insensitively after stripping; DATABRICKS format only
PASCAL, DATABRICKS = "PASCAL", "DATABRICKS"
# canonical (PascalCase) -> Databricks column
MAPPING = {
    "Key": "lct_register_key", "MPAN": "mpan", "MPAN_Address": "mpan_address", "MPAN_Postcode": "mpan_postcode",
    "MPAN_Easting": "mpan_easting", "MPAN_Northing": "mpan_northing", "Type": "type", "Category": "category",
    "Generation_Rating": "generation_rating", "Import_Rating": "import_rating", "Export_Rating": "export_rating", "Unit": "unit",
    "Installation_Date": "installation_date", "DNO": "dno", "No_Phases": "no_phases", "LV_Feeder_Way": "lv_feeder_way",
    "Substation_Name": "substation_name", "Substation_Alias": "substation_alias", "Transformer_Ref": "transformer_ref",
    "MPAN_Count": "mpan_count", "Equipment": "equipment_number", "SiteName": "site_name", "SiteNumber": "site_number",
    "ONANRating": "onan_rating", "EquipmentClassDesc": "equipment_class_desc", "TX_No_Phases": "tx_no_phases",
    "Site_Easting": "site_easting", "Site_Northing": "site_northing", "Status": "status", "Assumed_Rating": "assumed_rating",
    "DW_CreatedDate": "lct_created_date", "DW_ModifiedDate": "lct_modified_date", "Property_Type": "property_type", "Area": "area",
    "Transaction_Type": "transaction_type", "Initiate_Request": "initiate_request", "Feeder": "feeder", "Primary": "primary",
    "Commissioning_Date": "commissioning_date", "EquipmentClass": "equipment_class", "Service_Request": "service_request",
    "General_Enquiry": "general_enquiry", "Quote_Number": "quote_number", "Sales_Order": "sales_order",
    # Databricks-only columns, exposed under canonical names (never present in the PASCAL format)
    "Register_Source": "source", "Agreed_Limited_Export": "agreed_limited_export", "ADLS_Last_Merged": "adls_last_merged",
}
DATABRICKS_ONLY = ("Register_Source", "Agreed_Limited_Export", "ADLS_Last_Merged")
# columns at least one consumer requires (matching.load_lct, chargers.lct_chargers); used to explain a refused file
CORE = ("Key", "MPAN", "MPAN_Postcode", "Type", "Generation_Rating", "Import_Rating", "Unit", "Installation_Date", "DNO", "Status")
MCS_IMPORT = "MCS_IMPORT"
LEGACY = "LEGACY"
CHARGER_TYPES = ("ev charging point", "v2g - ev charging point")
UKPN = ("EPN", "SPN", "LPN")
FALLBACK_REL = os.path.join("lct", "LCT Register.csv")
PROTECTED_UPLOAD_TREES = ("lct", "project", "templates")   # subset of release_config.PROTECTED_TREES relevant to uploads


def protected_tree(path, repo_root):
    """The protected tree (lct / project / templates of repo_root) that contains `path`, else None."""
    p = os.path.abspath(path)
    for rel in PROTECTED_UPLOAD_TREES:
        prot = os.path.abspath(os.path.join(repo_root, rel))
        try:
            if os.path.commonpath([p, prot]) == prot:
                return rel
        except ValueError:   # different drives
            continue
    return None


class LCTFormatError(ValueError):
    pass


def _raw_header(path):
    return list(pd.read_csv(path, nrows=0).columns)


def detect(header):
    """PASCAL or DATABRICKS from a header; LCTFormatError listing the missing columns of both formats otherwise."""
    h = set(header)
    if MAPPING["Key"] in h:
        return DATABRICKS
    if "Key" in h:
        return PASCAL
    miss_p = [c for c in CORE if c not in h]
    miss_d = [MAPPING[c] for c in CORE if MAPPING[c] not in h]
    raise LCTFormatError("LCT Register format not recognised, missing required columns: neither the PascalCase export (missing " + ", ".join(miss_p) +
                         ") nor the Databricks extract (missing " + ", ".join(miss_d) + ")")


def columns(path):
    """(format, canonical header) of the file. The canonical header lists PascalCase names available through the adapter."""
    raw = _raw_header(path)
    fmt = detect(raw)
    if fmt == PASCAL:
        return fmt, raw
    have = set(raw)
    return fmt, [c for c, d in MAPPING.items() if d in have]


def missing_message(fmt, missing):
    names = missing if fmt == PASCAL else [f"{MAPPING.get(c, c)} (-> {c})" for c in missing]
    return f"LCT Register ({fmt} format) is missing required columns {names}"


def require(path, needed):
    """(format, canonical header); LCTFormatError naming the missing columns in the file's own format."""
    fmt, hdr = columns(path)
    miss = [c for c in needed if c not in hdr]
    if miss:
        raise LCTFormatError(missing_message(fmt, miss))
    return fmt, hdr


def _blank_nulls(ch):
    """DATABRICKS chunk with null tokens and whitespace-only values replaced by '' in every column (other values unchanged)."""
    for c in ch.columns:
        s = ch[c].str.strip()
        miss = (s == "") | s.str.lower().isin(NULL_TOKENS)
        if miss.any():
            ch[c] = ch[c].mask(miss, "")
    return ch


def _read_databricks_raw(path, usecols, chunksize=200000):
    """Raw DATABRICKS chunks (lower-case names) with null tokens read as missing."""
    for ch in pd.read_csv(path, usecols=usecols, dtype=str, keep_default_na=False, chunksize=chunksize):
        yield _blank_nulls(ch)


def read(path, wanted, chunksize=200000, fmt=None):
    """Chunks with canonical columns (those of `wanted` the file has), every value a string, blanks ''.
    PASCAL files are read exactly as before (same usecols, dtype, NA handling). DATABRICKS rows have null tokens read as
    missing (every column), are renamed, LEGACY rows without installation_date take commissioning_date, and MCS_IMPORT rows
    get Initiate_Request "MCS_Import"."""
    fmt = fmt or columns(path)[0]
    if fmt == PASCAL:
        hdr = _raw_header(path)
        yield from pd.read_csv(path, usecols=[c for c in wanted if c in hdr], dtype=str, keep_default_na=False, chunksize=chunksize)
        return
    raw = set(_raw_header(path))
    want = [c for c in wanted if MAPPING.get(c) in raw]
    extra = []
    if "Installation_Date" in want or "Initiate_Request" in wanted:
        extra = [c for c in ("Register_Source", "Commissioning_Date") if MAPPING[c] in raw and c not in want]
    use = [MAPPING[c] for c in want + extra]
    inv = {MAPPING[c]: c for c in want + extra}
    for ch in _read_databricks_raw(path, use, chunksize):
        ch = ch.rename(columns=inv)
        src = ch["Register_Source"].str.strip().str.upper() if "Register_Source" in ch else None
        if "Installation_Date" in ch and src is not None and "Commissioning_Date" in ch:
            fill = (src == LEGACY) & (ch.Installation_Date.str.strip() == "")
            ch.loc[fill, "Installation_Date"] = ch.loc[fill, "Commissioning_Date"]
        if "Initiate_Request" in wanted and src is not None:
            if "Initiate_Request" not in ch:
                ch["Initiate_Request"] = ""
            ch.loc[src == MCS_IMPORT, "Initiate_Request"] = "MCS_Import"
        yield ch[[c for c in wanted if c in ch.columns]]


# ------------------------------------------------------------------ registration (shared by both candidates)
def registered(workspace):
    """The current registration record (dict) or None. Stored by data_manager.chargers (kind lct_register)."""
    from . import chargers as CH
    return CH.registry(workspace)["current"].get("lct_register")


def fallback_warning(path):
    return (f"No LCT Register is registered in the Data Manager: using the fallback file {path}. Register the Databricks "
            f"extract on /lct-register so both candidates use the same recorded file.")


def resolve(workspace, repo_root):
    """{path, registered, sha256 (registered only), registration, warning} of the LCT Register both candidates must use."""
    rec = registered(workspace)
    if rec:
        return {"path": rec["path"], "registered": True, "sha256": rec["sha256"], "registration": rec, "warning": None}
    p = os.path.join(repo_root, FALLBACK_REL)
    return {"path": p, "registered": False, "sha256": None, "registration": None, "warning": fallback_warning(p)}


# ------------------------------------------------------------------ profile (shown on the upload page)
def profile(path, geo):
    """Format, rows, vintage, UKPN scope (postcode lookup, same as the candidates), technologies and MCS_IMPORT counts.
    Every row is counted in exactly one scope class; nothing is dropped."""
    from .mcs import contract as K
    fmt, hdr = columns(path)
    wanted = [c for c in ("Key", "MPAN_Postcode", "Type", "DNO", "Status", "Installation_Date", "DW_ModifiedDate",
                          "Register_Source", "Initiate_Request") if c in hdr]
    rows, mods = 0, set()
    pcs, tech, raw_type, status, native, src = (collections.Counter() for _ in range(6))
    blank_date, legacy_filled = collections.Counter(), 0
    located = {}                     # postcode -> geo.locate result (each postcode located once, as before)
    dated = collections.Counter()    # (source, technology, status, in UKPN scope, parsed installation date or '') -> rows

    def located_in_ukpn(pc):
        if pc not in located:
            located[pc] = geo.locate(pc)
        return located[pc][0] in ("UKPN", "UKPN_GEOGRAPHY_INCOMPLETE")

    for ch in read(path, wanted, fmt=fmt):
        rows += len(ch)
        if "DW_ModifiedDate" in ch:
            mods.update(ch.DW_ModifiedDate.drop_duplicates())
        pcs.update(ch.MPAN_Postcode)
        raw_type.update(ch.Type.str.strip())
        t = ch.Type.str.strip().str.lower()
        cls = t.map(lambda x: "EV Charger" if x in CHARGER_TYPES else K.classify_technology(x)[0])
        tech.update(cls)
        status.update(ch.Status.str.strip()) if "Status" in ch else None
        native.update(ch.DNO.str.strip().where(ch.DNO.str.strip().isin(UKPN), "other / blank")) if "DNO" in ch else None
        s = ch["Register_Source"].str.strip() if "Register_Source" in ch else (
            ch.Initiate_Request.str.strip().map(lambda x: "MCS_Import (Initiate_Request)" if x == "MCS_Import" else "(no source column)")
            if "Initiate_Request" in ch else pd.Series("(no source column)", index=ch.index))
        src.update(s)
        blank_date.update(s[ch.Installation_Date.str.strip() == ""])
        d = ch.Installation_Date.map(lambda x: K.parse_date(x)[0] or "")
        st = ch.Status.str.strip() if "Status" in ch else pd.Series("", index=ch.index)
        dated.update(zip(s, cls, st, ch.MPAN_Postcode.map(located_in_ukpn), d))
    if fmt == DATABRICKS and "Commissioning_Date" in hdr and "Register_Source" in hdr:
        # only rows read() actually fills: LEGACY, missing installation_date and a non-missing commissioning_date
        for ch in _read_databricks_raw(path, [MAPPING["Installation_Date"], MAPPING["Register_Source"], MAPPING["Commissioning_Date"]]):
            legacy_filled += int(((ch[MAPPING["Register_Source"]].str.strip().str.upper() == LEGACY)
                                  & (ch[MAPPING["Installation_Date"]].str.strip() == "")
                                  & (ch[MAPPING["Commissioning_Date"]].str.strip() != "")).sum())
    scope, by_dno = collections.Counter(), collections.Counter()
    for pc, n in pcs.items():
        st, _, _, dno, _, _ = located[pc] if pc in located else geo.locate(pc)
        scope[st] += n
        if st in ("UKPN", "UKPN_GEOGRAPHY_INCOMPLETE"):
            by_dno[dno] += n
    in_scope = sum(by_dno.values())
    vintage = max((K.parse_date(m)[0] or "" for m in mods), default="")
    raw_cols = _raw_header(path)
    return {"format": fmt, "adapter": ADAPTER_VERSION, "rows": rows, "vintage": vintage,
            "vintage_field": "DW_ModifiedDate" if fmt == PASCAL else "lct_modified_date (-> DW_ModifiedDate)",
            "columns": len(raw_cols),
            "unmapped_columns": [c for c in raw_cols if c not in (set(MAPPING.values()) if fmt == DATABRICKS else set(MAPPING))],
            "scope_field": "MPAN_Postcode -> postcode lookup (spatial + ONS supplement) -> LSOA21 -> majority licence area",
            "scope": {"raw": rows, "in_scope_ukpn": in_scope, **{d: int(by_dno.get(d, 0)) for d in UKPN},
                      "excluded": rows - in_scope,
                      "excluded_reasons": {k: int(v) for k, v in sorted(scope.items()) if k not in ("UKPN", "UKPN_GEOGRAPHY_INCOMPLETE")},
                      "in_scope_geography_incomplete": int(scope.get("UKPN_GEOGRAPHY_INCOMPLETE", 0))},
            "native_dno": dict(native), "technology": dict(tech.most_common()), "type": dict(raw_type.most_common()),
            "status": dict(status.most_common()), "source": dict(src.most_common()),
            "mcs_import_rows": int(src.get(MCS_IMPORT, 0) + src.get("MCS_Import (Initiate_Request)", 0)),
            "installation_date_blank_by_source": dict(blank_date), "dates_from_commissioning": legacy_filled,
            **_date_quality(dated, vintage)}


def _date_quality(dated, vintage):
    """Rows without a usable installation date (blank or unparseable after the adapter; never dated, so excluded from monthly
    counts) and rows dated after the register vintage, with the warnings shown on /lct-register and /data-status."""
    miss_src, miss_ukpn, miss_conn = collections.Counter(), collections.Counter(), collections.Counter()
    after, after_rows, after_ukpn, after_max = collections.Counter(), 0, 0, ""
    for (s, t, st, ukpn, d), n in dated.items():
        if not d:
            miss_src[s] += n
            if ukpn:
                miss_ukpn[(s, t, st)] += n
                if st.capitalize() == "Connected":
                    miss_conn[t] += n
        elif vintage and d > vintage:
            after[(s, t)] += n
            after_rows += n
            after_ukpn += n if ukpn else 0
            after_max = max(after_max, d)
    warnings = []
    n_conn = sum(miss_conn.values())
    if n_conn:
        warnings.append(f"{n_conn:,} UKPN Connected rows have no usable installation date ("
                        + ", ".join(f"{t} {v:,}" for t, v in miss_conn.most_common()) + "): they are not dated (no date is "
                        "invented) and are excluded from monthly counts")
    if after_rows:
        warnings.append(f"{after_rows:,} rows ({after_ukpn:,} in UKPN scope) have an installation date after the register vintage "
                        f"{vintage} (latest {after_max}): the candidates treat them as AFTER_VINTAGE (not counted)")
    return {"installation_date_missing_by_source": dict(miss_src.most_common()),
            "installation_date_missing_ukpn": [{"source": s, "technology": t, "status": st, "rows": n}
                                               for (s, t, st), n in sorted(miss_ukpn.items(), key=lambda kv: (-kv[1], kv[0]))],
            "installation_date_missing_ukpn_connected": dict(miss_conn.most_common()),
            "installation_date_after_vintage": {"rows": after_rows, "ukpn": after_ukpn, "max": after_max,
                                                "by_source_technology": [{"source": s, "technology": t, "rows": n}
                                                                         for (s, t), n in sorted(after.items(), key=lambda kv: (-kv[1], kv[0]))]},
            "warnings": warnings}


# ------------------------------------------------------------------ profile refresh (adapter version changed since registration)
PROFILE_CACHE_REL = ("cache", "lct_register_profiles")
REFRESH_RETRY_SECONDS = 600
_REFRESH, _REFRESH_LOCK = {}, threading.Lock()


def _now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def profile_cache_path(workspace, sha, repo_root=None):
    """<workspace>/cache/lct_register_profiles/<sha>__<adapter>.json, or None (memory only) inside a protected tree."""
    p = os.path.join(os.path.abspath(workspace), *PROFILE_CACHE_REL, f"{sha}__{ADAPTER_VERSION.replace('/', '_')}.json")
    return None if repo_root and protected_tree(p, repo_root) else p


def _read_cache(path, sha):
    """The cache entry if it was computed for this file and this adapter version, else None."""
    try:
        with open(path, encoding="utf-8") as f:
            c = json.load(f)
    except (OSError, ValueError, TypeError):
        return None
    if (not isinstance(c, dict) or c.get("sha256") != sha or c.get("adapter") != ADAPTER_VERSION
            or not isinstance(c.get("profile"), dict) or c["profile"].get("adapter") != ADAPTER_VERSION):
        return None
    return c


def _write_cache(path, sha, prof, computed_at):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"sha256": sha, "adapter": ADAPTER_VERSION, "computed_at": computed_at, "profile": prof}, f, indent=1, default=str)
    os.replace(tmp, path)


def _compute(rec, cache_path, repo_root, geo):
    if geo is None:
        from .mcs import geography
        geo = geography.load(repo_root)
    prof, at = profile(rec["path"], geo), _now()
    if cache_path:
        _write_cache(cache_path, rec["sha256"], prof, at)
    return prof, at


def current_profile(rec, workspace, repo_root, geo=None, wait=False):
    """The registration's profile as the current adapter computes it, without re-upload and without rewriting sources.json.
    {state, profile, note, stored_adapter, computed_at}; state:
      CURRENT     the profile stored at registration was computed by this adapter version
      REFRESHED   recomputed for this file SHA-256 + adapter version (workspace cache, or memory in a protected tree)
      REFRESHING  being recomputed in a background thread (profile None; never blocks a page); wait=True computes now
      FAILED      the recomputation failed (retried after REFRESH_RETRY_SECONDS)
    None when nothing is registered."""
    if not rec:
        return None
    stored = rec.get("profile") or {}
    old = stored.get("adapter") or "no adapter recorded"
    if stored.get("adapter") == ADAPTER_VERSION:
        return {"state": "CURRENT", "profile": stored, "note": None, "stored_adapter": old, "computed_at": rec.get("registered_at")}
    sha = rec["sha256"]
    cp = profile_cache_path(workspace, sha, repo_root)
    key = (os.path.abspath(workspace), sha, ADAPTER_VERSION)

    def done(prof, at):
        return {"state": "REFRESHED", "profile": prof, "stored_adapter": old, "computed_at": at,
                "note": f"profile recomputed with {ADAPTER_VERSION} at {at} (the profile stored at registration was computed with "
                        f"{old}); the registered file and its registration record are unchanged"}

    c = _read_cache(cp, sha) if cp else None
    if c:
        return done(c["profile"], c.get("computed_at"))
    if wait:
        return done(*_compute(rec, cp, repo_root, geo))
    with _REFRESH_LOCK:
        job = _REFRESH.get(key)
        if job and job["state"] == "DONE":
            return done(job["profile"], job["computed_at"])
        if job and job["state"] == "FAILED" and dt.datetime.now().timestamp() - job["at"] < REFRESH_RETRY_SECONDS:
            return {"state": "FAILED", "profile": None, "stored_adapter": old, "computed_at": None,
                    "note": f"the profile stored at registration was computed with {old}; recomputing it with {ADAPTER_VERSION} failed: "
                            f"{job['error']} (retried automatically)"}
        if not job or job["state"] != "RUNNING":
            def run():
                try:
                    prof, at = _compute(rec, cp, repo_root, geo)
                    upd = {"state": "DONE", "profile": prof, "computed_at": at}
                except Exception as e:      # noqa: BLE001 - shown on the pages
                    upd = {"state": "FAILED", "error": f"{type(e).__name__}: {e}", "at": dt.datetime.now().timestamp()}
                with _REFRESH_LOCK:
                    _REFRESH[key].update(upd)
            t = threading.Thread(target=run, name=f"lct-profile-{sha[:12]}", daemon=True)
            _REFRESH[key] = {"state": "RUNNING", "thread": t}
            t.start()
    return {"state": "REFRESHING", "profile": None, "stored_adapter": old, "computed_at": None,
            "note": f"the profile stored at registration was computed with {old}; it is being recomputed with {ADAPTER_VERSION} in the "
                    f"background (a few minutes for a full extract): reload the page"}


def wait_for_refresh(timeout=None):
    """Join running profile refreshes (tests, scripts); True when none is still running."""
    with _REFRESH_LOCK:
        threads = [j["thread"] for j in _REFRESH.values() if j.get("thread") is not None]
    for t in threads:
        t.join(timeout)
    return not any(t.is_alive() for t in threads)

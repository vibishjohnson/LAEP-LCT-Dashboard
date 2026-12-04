"""
EV body-type split (data only - not shown on the dashboard).

Approved 2026-12-03 ("use C1 but layer in the veh0142 step just for data purposes but not change anything in the actual
dashboard"). Splits the C1 EV actuals of the C1 release in force into body types with the DfT VEH0142 local-authority
body-type shares, using the method of scripts/01_ev_processing.py (process_veh0142 / allocate_lsoa_bodytypes):

  totals   C1 final_estimated_stock per UKPN LSOA21 x quarter x fuel (BEV / PHEV), from the sealed C1 LSOA output of the
           release in force (data_manager.c1_refresh.sources.current_release). C1 itself is never re-run or changed.
  shares   VEH0142, Keepership = Total, fuel mapped as script 01 map_fuel_to_ev (BEV = Battery electric; PHEV = Plug-in
           hybrid electric petrol + diesel; range-extended / others excluded), body types standardised as script 01
           (Cars, Vans, Motorcycles, Buses, HGV, Other), per district LAD (E06/E07/E08/E09 only - county, region and nation
           rows would double count) x quarter x fuel. Share = body-type count / LAD-fuel total.
  split    largest-remainder rounding within each LSOA x quarter x fuel, so body-type counts sum exactly to the C1 total.
           Exact ties between fractional parts go to the alphabetically earlier body type (deliberate, deterministic; see
           largest_remainder_round_stable - script 01's np.argsort is not stable, so on exact ties it can pick another
           body type: 46 of 487,044 real cells differ by +-1 between Buses / Motorcycles, totals unaffected).
           No VEH0142 rows for the LAD / quarter / fuel -> BodyType UNALLOCATED (as script 01). A LAD / quarter / fuel whose
           VEH0142 total is zero is also UNALLOCATED: a deliberate improvement over script 01, which would give all body
           types share 0 and then hand the remainder units to arbitrary body types.
           C1 quarters after the latest VEH0142 quarter carry the latest shares forward (carried_forward = True).
           A build with any FAILed QA check is never sealed: a diagnostic copy goes to ev_bodytype/failed/ (not listed,
           not downloadable, never reused) and the build raises QAFailed.

Geography is the C1 integration geography: LSOA21 -> DNO / LAD22 from lookups/LSOA to DNO.csv (Majority Licence area in
EPN / LPN / SPN = UKPN scope), LAEP from project/output_processed/integration/geography_lookup.csv (LSOAs without a LAEP are
left out of the LAEP file, as in ev_actuals_laep.csv).

VEH0142 source: the latest STAGED VEH0142 version in the DfT ingestion store (LCT_SOURCE_REGISTRY; its canonical table),
else ev/VEH0142.csv: noted as the production source when the store has validated those bytes (its cached production
profile; identical bytes cannot be staged), otherwise used as a fallback with a visible warning.

Outputs: one sealed, read-only folder per input set, <C1 workspace>/ev_bodytype/<split id>/ (LCT_C1_WORKSPACE, default
<repo>/c1_candidates, git-ignored). The id is derived from the input SHA-256s and METHOD_VERSION; an existing split is
reused, never overwritten. Nothing is written under lct/, project/, templates/, ev/ or lookups/, and nothing here is read by
the dashboard or a review build.

  python -m data_manager.ev_bodytype build        build (or reuse) the split for the current inputs
  python -m data_manager.ev_bodytype verify <id>  re-check the seal and file hashes
"""

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import uuid

import numpy as np
import pandas as pd

from data_manager.fsutil import os_replace as _os_replace

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
METHOD_VERSION = "ev-bodytype-c1-veh0142/1"
SCHEMA = "ev-bodytype-split/1"
SUBDIR = "ev_bodytype"
UKPN = ("EPN", "LPN", "SPN")
FUELS = ("BEV", "PHEV")
UNALLOCATED = "UNALLOCATED"
DISTRICT_RE = r"^E0[6-9]\d{6}$"          # unitary (E06), non-metropolitan district (E07), metropolitan district (E08), London borough (E09)
FALLBACK_VEH0142_REL = "ev/VEH0142.csv"
LSOA_DNO_REL = "lookups/LSOA to DNO.csv"
GEOGRAPHY_REL = "project/output_processed/integration/geography_lookup.csv"
ACTUALS_REL = "project/output_processed/integration"
ACTUALS = {"dno": "ev_actuals_dno.csv", "la": "ev_actuals_la.csv", "laep": "ev_actuals_laep.csv"}
OUTPUT_FILES = {"lsoa": "ev_bodytype_lsoa.csv", "la": "ev_bodytype_la.csv", "laep": "ev_bodytype_laep.csv",
                "dno": "ev_bodytype_dno.csv", "qa": "qa.csv", "manifest": "manifest.json"}
PROTECTED = ("lct", "project", "templates", "ev", "lookups")
METHOD_TEXT = (
    "C1 EV actuals (final_estimated_stock per UKPN LSOA21 x quarter x BEV/PHEV, from the sealed C1 LSOA output of the C1 "
    "release in force) split into body types with DfT VEH0142 local-authority shares, as scripts/01_ev_processing.py: "
    "Keepership = Total; BEV = Battery electric, PHEV = Plug-in hybrid electric (petrol) + (diesel), other fuels excluded; "
    "body types standardised (Cars, Vans, Motorcycles, Buses, HGV, Other); district LAD codes E06/E07/E08/E09 only; "
    "share = body-type count / LAD x quarter x fuel total; LSOA21 -> LAD22 / DNO from lookups/LSOA to DNO.csv; "
    "largest-remainder rounding within each LSOA x quarter x fuel so the body types sum exactly to the C1 total (exact ties "
    "to the alphabetically earlier body type); no VEH0142 rows -> UNALLOCATED (as script 01); zero LAD total -> UNALLOCATED "
    "(deliberate: script 01 would allocate to arbitrary body types); quarters after the latest VEH0142 quarter use the latest shares "
    "(carried_forward = True). Data only: not read by the dashboard.")


class QAFailed(ValueError):
    """A QA check FAILed: the split is not sealed (diagnostic copy in ev_bodytype/failed/)."""


# ------------------------------------------------------------------ pure helpers, ported unchanged from scripts/01_ev_processing.py
# (script 01 is not imported: it is a script with module-level configuration. tests/test_ev_bodytype.py checks parity.)
BODYTYPE_MAP = {
    "light goods vehicles": "Vans",
    "heavy goods vehicles": "HGV",
    "buses and coaches": "Buses",
    "cars": "Cars",
    "motorcycles": "Motorcycles",
    "other vehicles": "Other",
}


def select_keepership_total_if_present(df, keepership_col):
    """If any keepership value contains 'TOTAL' (case-insensitive), keep only those; otherwise keep all. (script 01)"""
    if keepership_col not in df.columns:
        return df, []
    ks = df[keepership_col].astype(str)
    unique_vals = sorted(set(ks.str.strip()))
    has_total = ks.str.contains("total", case=False, na=False)
    used = []
    if has_total.any():
        df = df[has_total].copy()
        used = sorted(set(df[keepership_col].astype(str).str.strip()))
    return df, unique_vals if not used else used


def detect_quarter_columns(columns):
    """Quarter columns like '2025 Q2'. (script 01)"""
    quarter_re = re.compile(r"^\d{4}\sQ[1-4]$")
    return [c for c in columns if quarter_re.match(str(c))]


def quarter_label_to_period(quarter_label):
    """'YYYY Qn' -> 'YYYY-MM' (quarter-end month; the C1 / integration period key)."""
    year_str, q_str = quarter_label.split()
    return f"{int(year_str)}-{int(q_str[1]) * 3:02d}"


def clean_numeric_series(s):
    """Remove commas, non-numeric -> NaN. (script 01)"""
    s = s.astype(str).str.replace(",", "", regex=False).str.strip()
    s = s.replace({"[x]": np.nan, "[c]": np.nan})
    return pd.to_numeric(s, errors="coerce")


def largest_remainder_round(values, target_total):
    """Largest remainder method (script 01): floor, then +1 to the largest fractional parts to reach target_total."""
    if len(values) == 0:
        return values
    floors = np.floor(values)
    fracs = values - floors
    floor_sum = floors.sum()
    remaining = int(round(target_total - floor_sum))
    if remaining > 0:
        order = np.argsort(-fracs)
        for idx in order[:remaining]:
            floors[idx] += 1
    elif remaining < 0:
        order = np.argsort(fracs)
        for idx in order[: -remaining]:
            if floors[idx] > 0:
                floors[idx] -= 1
    return floors.astype(int)


def largest_remainder_round_stable(values, target_total):
    """The rule this split uses: script 01's largest_remainder_round with a stable sort, so exact ties between fractional
    parts go to the earlier value (body types are in alphabetical order). Deliberate and deterministic; script 01's
    default np.argsort (introsort) does not guarantee tie order, e.g. fractions [0.69, 0.77, 0.69, 0, 0.84] are ordered
    4, 1, 2, 0 on numpy 2.2.6, here 4, 1, 0, 2. Only exact ties differ; totals are identical."""
    values = np.asarray(values, dtype=float)
    if len(values) == 0:
        return values
    floors = np.floor(values)
    fracs = values - floors
    remaining = int(round(target_total - floors.sum()))
    if remaining > 0:
        for idx in np.argsort(-fracs, kind="stable")[:remaining]:
            floors[idx] += 1
    elif remaining < 0:
        for idx in np.argsort(fracs, kind="stable")[: -remaining]:
            if floors[idx] > 0:
                floors[idx] -= 1
    return floors.astype(int)


def map_fuel_to_ev(fuel_series):
    """'BEV' / 'PHEV' / NaN - same definition as script 01 and the approved C1 actuals."""
    f = fuel_series.astype(str).str.upper().str.strip()
    is_bev = f == "BATTERY ELECTRIC"
    is_phev = (~is_bev) & f.str.startswith("PLUG-IN HYBRID", na=False)
    mapped = pd.Series(index=f.index, dtype="object")
    mapped[is_bev] = "BEV"
    mapped[is_phev] = "PHEV"
    return mapped


def standardise_bodytype(bodytype):
    bt = bodytype.astype(str)
    lower = bt.str.lower().str.strip()
    mapped = lower.map(BODYTYPE_MAP)
    return mapped.where(~mapped.isna(), bt.str.title())


# ------------------------------------------------------------------ method
def veh0142_shares(path):
    """(shares, stats). shares: LAD22CD, shares_period, Fuel, BodyType, value, share - district LADs only, LAD-fuel totals > 0."""
    raw = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    stats = {"rows_raw": int(len(raw))}
    df, used = select_keepership_total_if_present(raw, "Keepership")
    stats["keepership_used"] = used
    stats["rows_keepership_total"] = int(len(df))
    df = df.copy()
    df["Fuel_raw"] = df["Fuel"]
    df["Fuel"] = map_fuel_to_ev(df["Fuel"])
    df = df[df["Fuel"].notna()].copy()
    stats["rows_ev_fuel"] = int(len(df))
    df["BodyType_std"] = standardise_bodytype(df["BodyType"])
    df = df[~df["BodyType_std"].str.lower().eq("total")].copy()
    stats["rows_ev_fuel_bodytype"] = int(len(df))
    df["LAD22CD"] = df["ONS Code"].astype(str).str.strip()
    district = df["LAD22CD"].str.match(DISTRICT_RE)
    stats["rows_excluded_non_district_by_code_prefix"] = {k: int(v) for k, v in df.loc[~district, "LAD22CD"].str[:3].value_counts().sort_index().items()}
    df = df[district].copy()
    stats["rows_district"] = int(len(df))
    stats["duplicate_district_rows"] = int(df.duplicated([c for c in ("LAD22CD", "Fuel_raw", "BodyType", "Keepership") if c in df]).sum())
    quarter_cols = detect_quarter_columns(df.columns.tolist())
    if not quarter_cols:
        raise ValueError(f"no quarter columns in {path}")
    long = df[["LAD22CD", "Fuel", "BodyType_std"] + quarter_cols].melt(
        id_vars=["LAD22CD", "Fuel", "BodyType_std"], var_name="q", value_name="raw")
    long["value"] = clean_numeric_series(long["raw"]).fillna(0)
    long["shares_period"] = long["q"].map(quarter_label_to_period)
    g = long.groupby(["LAD22CD", "shares_period", "Fuel", "BodyType_std"], as_index=False)["value"].sum()
    g = g.rename(columns={"BodyType_std": "BodyType"})
    tot = g.groupby(["LAD22CD", "shares_period", "Fuel"])["value"].transform("sum")
    stats["lad_period_fuel_zero_total"] = int(g.loc[tot <= 0].drop_duplicates(["LAD22CD", "shares_period", "Fuel"]).shape[0])
    g = g[tot > 0].copy()
    g["share"] = g["value"] / tot[tot > 0]
    periods = sorted(long["shares_period"].unique())
    stats["periods"] = [periods[0], periods[-1]] if periods else []
    stats["latest_period"] = periods[-1] if periods else None
    stats["latest_quarter"] = max(quarter_cols, key=lambda q: (int(q[:4]), int(q[-1])))
    return g.reset_index(drop=True), stats


def shares_period_map(c1_periods, veh_periods):
    """{C1 period: (shares period or None, carried_forward)}: same quarter if VEH0142 has it, else the latest earlier one."""
    vp = sorted(set(veh_periods))
    latest = vp[-1] if vp else None
    out = {}
    for p in sorted(c1_periods):
        if p in vp:
            out[p] = (p, False)
        elif latest and p > latest:
            out[p] = (latest, True)
        else:
            out[p] = (None, False)
    return out


def allocate(totals, shares):
    """totals: period, LSOA21CD, LAD22CD, Fuel, total, shares_period, carried_forward. shares: LAD22CD, shares_period, Fuel,
    BodyType, share. Returns the LSOA x body type rows (ev_count integers summing to each total).

    Vectorised form of largest_remainder_round_stable applied per LSOA x quarter x fuel, body types in alphabetical order
    (the order script 01 gets from groupby). Exact ties in the fractional parts go to the alphabetically earlier body type
    - a deliberate, deterministic rule; script 01's unstable np.argsort may pick another body type on exact ties (totals
    are identical). Groups needing a downward adjustment (floating drift only) use the scalar function itself."""
    keys = ["period", "LSOA21CD", "Fuel"]
    m = totals.merge(shares[["LAD22CD", "shares_period", "Fuel", "BodyType", "share"]], on=["LAD22CD", "shares_period", "Fuel"], how="left")
    un = m[m["share"].isna()].copy()
    un["BodyType"] = UNALLOCATED
    un["ev_count"] = un["total"].astype(np.int64)
    a = m[m["share"].notna()].sort_values(keys + ["BodyType"], kind="mergesort").reset_index(drop=True)
    raw = a["total"].to_numpy(float) * a["share"].to_numpy(float)
    fl = np.floor(raw)
    a["_fl"], a["_frac"] = fl, raw - fl
    gid = a.groupby(keys, sort=False).ngroup().to_numpy()
    a["_gid"] = gid
    a["_pos"] = a.groupby("_gid").cumcount()
    rem = (a["total"] - a.groupby("_gid")["_fl"].transform("sum")).round().astype(np.int64)
    n = a.groupby("_gid")["_gid"].transform("size")
    order = a.sort_values(["_gid", "_frac", "_pos"], ascending=[True, False, True], kind="mergesort")
    rank = order.groupby("_gid").cumcount().reindex(a.index)
    a["ev_count"] = (a["_fl"] + (rank < rem).astype(float)).astype(np.int64)
    odd = (rem < 0) | (rem > n)
    for g in np.unique(gid[odd.to_numpy()]):
        idx = a.index[a["_gid"] == g]
        a.loc[idx, "ev_count"] = largest_remainder_round_stable(raw[idx], float(a.loc[idx[0], "total"]))
    cols = ["period", "LSOA21CD", "LAD22CD", "Fuel", "BodyType", "ev_count", "shares_period", "carried_forward", "share"]
    out = pd.concat([a[cols], un.assign(share=np.nan)[cols]], ignore_index=True)
    return out


# ------------------------------------------------------------------ inputs
def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def seal(obj):
    body = {k: v for k, v in obj.items() if k != "seal_sha256"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sqlite_ro(path, query):
    """Rows from a private temporary copy of the store database (review_status._sqlite_ro: the store gets no side files)."""
    from data_manager.review_status import _sqlite_ro as ro
    return [dict(r) for r in ro(path, query)]


def fallback_warning(path):
    return (f"No VEH0142 is staged in the DfT ingestion store and {FALLBACK_VEH0142_REL} has not been validated as its production "
            f"source: using the fallback file {path} unvalidated. Upload VEH0142 on /dft-ingest: a newer quarter can be staged; a "
            f"file identical to production is validated (and then recorded here as the production source) but cannot be staged.")


def production_note(quarter):
    return (f"VEH0142: using production file {FALLBACK_VEH0142_REL} (latest quarter {quarter}); no newer version staged on "
            f"/dft-ingest")


def _production_profile(registry_root, sha):
    """The DfT store's cached validation profile of the production VEH0142 with these bytes (written by the ingestion worker
    when it compares an upload with ev/VEH0142.csv), or None. Read-only."""
    try:
        from data_manager.ingestion.contracts import CONTRACTS
        if CONTRACTS["VEH0142"].production_file != FALLBACK_VEH0142_REL.split("/")[-1]:
            return None
        p = os.path.join(registry_root, "production_profiles", f"VEH0142_{sha}.json")
        with open(p, encoding="utf-8") as f:
            prof = json.load(f)
    except (OSError, ValueError, KeyError, ImportError):
        return None
    val = prof.get("validation")
    if prof.get("dataset", "VEH0142") != "VEH0142" or not isinstance(val, dict) or val.get("errors") or not prof.get("latest_quarter"):
        return None
    return prof


def resolve_veh0142(registry_root=None, repo_root=REPO):
    """Latest intact STAGED VEH0142 version of the DfT ingestion store (its canonical table), else ev/VEH0142.csv: source
    PRODUCTION (an informational note) when the store has validated those bytes as its production source, otherwise
    FALLBACK with a warning. Read-only on the store."""
    if registry_root is None:
        from data_manager.ingestion.config import Settings
        registry_root = Settings().registry_root
    db = os.path.join(registry_root, "registry.db")
    problems = []
    if os.path.exists(db):
        try:
            rows = _sqlite_ro(db, "SELECT * FROM versions WHERE dataset = 'VEH0142' AND status = 'STAGED' ORDER BY period_end DESC, id DESC")
        except sqlite3.Error as e:
            rows = []
            problems.append(f"DfT store unreadable: {e}")
        for v in rows:
            d = os.path.abspath(os.path.join(registry_root, *v["path"].split("/")))
            try:
                man_p = os.path.join(d, "manifest.json")
                if sha256_file(man_p) != v["manifest_sha256"]:
                    raise ValueError("manifest does not match the registry")
                man = json.load(open(man_p, encoding="utf-8"))
                bad = [n for n, i in man["files"].items() if sha256_file(os.path.join(d, n)) != i["sha256"]]
                if bad or man.get("version_id") != v["id"]:
                    raise ValueError(f"stored files changed: {bad}")
                canon = os.path.join(d, "canonical.csv")
                return {"source": "STAGED", "path": canon, "sha256": sha256_file(canon), "label": v["label"],
                        "quarter": v["period_label"], "version_id": v["id"], "original_sha256": v["sha256"],
                        "original_filename": v["original_filename"], "format": v["format"], "staged_at": v["staged_at"],
                        "registry_root": os.path.abspath(registry_root), "warning": None, "problems": problems}
            except (OSError, ValueError, KeyError) as e:
                problems.append(f"{v['label']} skipped: {e}")
    p = os.path.join(repo_root, *FALLBACK_VEH0142_REL.split("/"))
    sha = sha256_file(p)
    prof = _production_profile(registry_root, sha)
    if prof:        # ev/VEH0142.csv is the store's validated production source: identical bytes cannot be staged (expected)
        return {"source": "PRODUCTION", "path": p, "sha256": sha, "label": None, "quarter": prof["latest_quarter"],
                "registry_root": os.path.abspath(registry_root), "warning": production_note(prof["latest_quarter"]),
                "problems": problems}
    return {"source": "FALLBACK", "path": p, "sha256": sha, "label": None, "quarter": None,
            "registry_root": os.path.abspath(registry_root), "warning": fallback_warning(p), "problems": problems}


def current_inputs(registry_root=None):
    """Inputs of the split for the C1 release in force (verified against its seals) and the latest VEH0142."""
    from data_manager.c1_refresh import sources
    cur = sources.current_release(verify_inputs=True)
    root = cur["root"]
    return {"c1_lsoa": os.path.join(root, *cur["lsoa_rel"].split("/")),
            "lsoa_dno": os.path.join(root, *LSOA_DNO_REL.split("/")),
            "geography": os.path.join(root, *GEOGRAPHY_REL.split("/")),
            "actuals_dir": os.path.join(root, *ACTUALS_REL.split("/")),
            "veh0142": resolve_veh0142(registry_root),
            "release": {"release_id": cur["release_id"], "kind": cur["kind"], "manifest_sha256": cur["manifest_sha256"],
                        "periods": cur["periods"], "c1_lsoa_rel": cur["lsoa_rel"], "target_sha256": cur["target_sha256"]}}


def split_id(input_shas, last_period):
    h = hashlib.sha256(json.dumps({"method": METHOD_VERSION, "inputs": input_shas}, sort_keys=True).encode()).hexdigest()
    return f"EVBT-{last_period.replace('-', '')}-{h[:12]}"


def _guard(out_root, repo_root=REPO):
    p = os.path.abspath(out_root)
    for rel in PROTECTED:
        prot = os.path.abspath(os.path.join(repo_root, rel))
        try:
            inside = os.path.commonpath([p, prot]) == prot
        except ValueError:          # different drives
            inside = False
        if inside:
            raise ValueError(f"refusing to write the body-type split under {rel}/ (protected tree): {p}")


# ------------------------------------------------------------------ build
def _qa_row(rows, check, ok, detail, status=None):
    rows.append({"check": check, "status": status or ("PASS" if ok else "FAIL"), "detail": detail})


def build(workspace_root, c1_lsoa, lsoa_dno, geography, actuals_dir, veh0142, release=None, progress=None, repo_root=REPO):
    """Build (or reuse) the sealed split. Returns its manifest (with "reused")."""
    say = progress or (lambda s: None)
    out_root = os.path.join(os.path.abspath(workspace_root), SUBDIR)
    _guard(out_root, repo_root)
    say("hashing inputs")
    inputs = {"c1_lsoa": c1_lsoa, "lsoa_dno": lsoa_dno, "geography_lookup": geography, "veh0142": veh0142["path"],
              **{f"ev_actuals_{k}": os.path.join(actuals_dir, n) for k, n in ACTUALS.items()}}
    shas = {k: sha256_file(p) for k, p in inputs.items()}
    if veh0142.get("sha256") and veh0142["sha256"] != shas["veh0142"]:
        raise ValueError("VEH0142 bytes changed since they were resolved")
    say("reading C1 totals")
    c1 = pd.read_csv(c1_lsoa, dtype={"LSOA21CD": str, "LAD22CD": str, "DNO": str, "period": str})
    need = ["period", "LSOA21CD", "EV_Type", "final_estimated_stock"]
    miss = [c for c in need if c not in c1.columns]
    if miss:
        raise ValueError(f"C1 LSOA output lacks {miss}")
    periods = sorted(c1["period"].unique())
    sid = split_id(shas, periods[-1])
    final = os.path.join(out_root, sid)
    if os.path.exists(os.path.join(final, "manifest.json")):
        man = load(workspace_root, sid)
        if not man.get("qa", {}).get("all_passed"):
            raise QAFailed(f"{final} holds a split whose QA failed; it is not reused (remove it to rebuild)")
        return {**man, "reused": True}

    warnings = [w for w in [veh0142.get("warning")] + list(veh0142.get("problems") or []) if w]
    qa = []
    # geography (C1 integration geography)
    look = pd.read_csv(lsoa_dno, dtype=str, encoding="utf-8-sig")
    look_raw = len(look)
    look_valid = look.dropna(subset=["LSOA21CD"])
    canon = look_valid[look_valid["Majority Licence area"].isin(UKPN)][["LSOA21CD", "Majority Licence area", "LAD22CD", "LAD22NM"]]
    canon = canon.rename(columns={"Majority Licence area": "DNO"})
    if canon["LSOA21CD"].duplicated().any():
        raise ValueError("duplicate LSOA21CD in the UKPN rows of the LSOA to DNO lookup")
    laep = pd.read_csv(geography, dtype=str)[["LSOA21CD", "LAEP"]]
    if laep["LSOA21CD"].duplicated().any():
        raise ValueError("duplicate LSOA21CD in the geography lookup")
    canon = canon.merge(laep, on="LSOA21CD", how="left").set_index("LSOA21CD")

    c1_raw = len(c1)
    c1 = c1[c1["EV_Type"].isin(FUELS)].copy()
    in_scope = c1["LSOA21CD"].isin(canon.index)
    c1_scope = {"raw": c1_raw, "in_scope_ukpn": int(in_scope.sum()), "excluded": int(c1_raw - in_scope.sum()),
                "field": "LSOA21CD -> lookups/LSOA to DNO.csv 'Majority Licence area' in EPN/LPN/SPN"}
    c1 = c1[in_scope].copy()
    stock = c1["final_estimated_stock"]
    _qa_row(qa, "c1_totals_valid", pd.api.types.is_integer_dtype(stock) and not (stock < 0).any()
            and not c1.duplicated(["period", "LSOA21CD", "EV_Type"]).any(),
            f"{len(c1):,} C1 rows; integer, non-negative, unique period x LSOA x fuel")
    geo = canon.loc[c1["LSOA21CD"]]
    mism = {}
    for col in ("DNO", "LAD22CD"):
        if col in c1.columns:
            mism[col] = int((c1[col].to_numpy() != geo[col].to_numpy()).sum())
    _qa_row(qa, "geography_matches_c1", not any(mism.values()),
            f"C1 file DNO / LAD22CD differ from the lookup on {mism} rows" if mism else "C1 file has no DNO/LAD22CD columns")
    c1["DNO"], c1["LAD22CD"] = geo["DNO"].to_numpy(), geo["LAD22CD"].to_numpy()
    missing_lsoas = sorted(set(canon.index) - set(c1["LSOA21CD"]))
    per_count = c1.groupby("period")["LSOA21CD"].nunique().to_dict()
    _qa_row(qa, "c1_covers_all_ukpn_lsoas", not missing_lsoas and all(v == len(canon) for v in per_count.values()),
            f"{len(canon):,} UKPN LSOAs in the lookup; per period {per_count}; missing {missing_lsoas[:5]}")

    say("VEH0142 shares")
    shares, vstats = veh0142_shares(veh0142["path"])
    ukpn_lads = set(canon["LAD22CD"])
    shares = shares[shares["LAD22CD"].isin(ukpn_lads)].copy()
    _qa_row(qa, "veh0142_district_rows_unique", vstats["duplicate_district_rows"] == 0,
            f"{vstats['duplicate_district_rows']} duplicate district rows; excluded non-district rows by code prefix: "
            f"{vstats['rows_excluded_non_district_by_code_prefix']}")
    spmap = shares_period_map(periods, shares["shares_period"].unique() if len(shares) else [])
    carried = [p for p, (_, cf) in spmap.items() if cf]
    if carried:
        warnings.append(f"C1 quarters {carried} are after the latest VEH0142 quarter {vstats['latest_quarter']}: "
                        f"its shares are carried forward (carried_forward = True)")
    no_sp = [p for p, (s, _) in spmap.items() if s is None]
    if no_sp:
        warnings.append(f"C1 quarters {no_sp} are before the first VEH0142 quarter: their stock is UNALLOCATED")
    sums = shares.groupby(["LAD22CD", "shares_period", "Fuel"])["share"].sum()
    _qa_row(qa, "shares_valid", bool(((shares["share"] >= 0) & (shares["share"] <= 1)).all()) and bool(np.allclose(sums, 1.0, atol=1e-9)),
            f"{len(sums):,} LAD x quarter x fuel share sets; all shares in [0,1]; max |sum-1| = "
            f"{float(np.abs(sums - 1).max()) if len(sums) else 0:.2e}")

    say("allocating")
    totals = c1.rename(columns={"EV_Type": "Fuel", "final_estimated_stock": "total"})[["period", "LSOA21CD", "LAD22CD", "Fuel", "total"]].copy()
    totals["shares_period"] = totals["period"].map(lambda p: spmap[p][0])
    totals["carried_forward"] = totals["period"].map(lambda p: spmap[p][1])
    lsoa = allocate(totals, shares)
    lsoa["DNO"] = canon.loc[lsoa["LSOA21CD"], "DNO"].to_numpy()
    lsoa = lsoa.sort_values(["period", "LSOA21CD", "Fuel", "BodyType"], kind="mergesort").reset_index(drop=True)
    lsoa_out = lsoa[["period", "LSOA21CD", "LAD22CD", "DNO", "Fuel", "BodyType", "ev_count", "shares_period", "carried_forward"]]

    # QA: conservation and reconciliation
    placed = lsoa.groupby(["period", "LSOA21CD", "Fuel"])["ev_count"].sum()
    src = totals.set_index(["period", "LSOA21CD", "Fuel"])["total"]
    diff = (placed.reindex(src.index).fillna(-1) != src)
    _qa_row(qa, "lsoa_conservation", not diff.any(),
            f"{len(src):,} LSOA x quarter x fuel groups; {int(diff.sum())} whose body types do not sum exactly to the C1 total")
    _qa_row(qa, "no_negative_counts", not (lsoa["ev_count"] < 0).any(), f"min ev_count {int(lsoa['ev_count'].min())}")
    _qa_row(qa, "unique_keys", not lsoa.duplicated(["period", "LSOA21CD", "Fuel", "BodyType"]).any(), "period x LSOA x fuel x body type")
    un = lsoa[lsoa["BodyType"] == UNALLOCATED]
    un_n = int(un["ev_count"].sum())
    _qa_row(qa, "unallocated", True, f"{len(un):,} LSOA x quarter x fuel groups, {un_n:,} vehicles without VEH0142 shares "
            f"(BodyType UNALLOCATED)", status="INFO" if un_n == 0 else "WARN")
    if un_n:
        warnings.append(f"{un_n:,} vehicles are UNALLOCATED (no VEH0142 shares for their LAD / quarter / fuel)")

    keys = ["period", "shares_period", "carried_forward"]
    dno = lsoa.groupby(keys + ["DNO", "Fuel", "BodyType"], as_index=False, dropna=False)["ev_count"].sum()
    uk = lsoa.groupby(keys + ["Fuel", "BodyType"], as_index=False, dropna=False)["ev_count"].sum().assign(DNO="UKPN")
    dno = pd.concat([dno, uk], ignore_index=True)[["period", "DNO", "Fuel", "BodyType", "ev_count", "shares_period", "carried_forward"]]
    la_names = canon.drop_duplicates("LAD22CD").set_index("LAD22CD")["LAD22NM"]
    la = lsoa.groupby(keys + ["LAD22CD", "Fuel", "BodyType"], as_index=False, dropna=False)["ev_count"].sum()
    la.insert(0, "LAD22NM", la["LAD22CD"].map(la_names))
    la = la[["period", "LAD22CD", "LAD22NM", "Fuel", "BodyType", "ev_count", "shares_period", "carried_forward"]]
    lsoa["LAEP"] = canon.loc[lsoa["LSOA21CD"], "LAEP"].to_numpy()
    lp = lsoa.dropna(subset=["LAEP"]).groupby(keys + ["LAEP", "Fuel", "BodyType"], as_index=False, dropna=False)["ev_count"].sum()
    lp = lp[["period", "LAEP", "Fuel", "BodyType", "ev_count", "shares_period", "carried_forward"]]

    act = {k: pd.read_csv(os.path.join(actuals_dir, n)) for k, n in ACTUALS.items()}
    a = act["dno"].groupby(["period", "DNO", "EV_Type"])["install_count"].sum()
    b = dno[dno["DNO"] != "UKPN"].groupby(["period", "DNO", "Fuel"])["ev_count"].sum()
    b.index.names = a.index.names
    a_uk = act["dno"].groupby(["period", "EV_Type"])["install_count"].sum()
    b_uk = dno[dno["DNO"] == "UKPN"].groupby(["period", "Fuel"])["ev_count"].sum()
    b_uk.index.names = a_uk.index.names
    ok_dno = a.sort_index().equals(b.reindex(a.index).sort_index()) and set(b.index) == set(a.index)
    ok_uk = a_uk.sort_index().equals(b_uk.reindex(a_uk.index).sort_index()) and set(b_uk.index) == set(a_uk.index)
    _qa_row(qa, "dno_totals_equal_c1_actuals", ok_dno, f"{len(a)} period x DNO x fuel totals vs {ACTUALS['dno']}")
    _qa_row(qa, "ukpn_totals_equal_c1_actuals", ok_uk, f"{len(a_uk)} period x fuel totals vs the UKPN sum of {ACTUALS['dno']}")
    for k, col, frame, fcol in (("la", "LAD22CD", la, "LAD22CD"), ("laep", "LAEP", lp, "LAEP")):
        x = act[k].groupby(["period", col, "EV_Type"])["value"].sum()
        y = frame.groupby(["period", fcol, "Fuel"])["ev_count"].sum()
        y.index.names = x.index.names
        okk = set(x.index) == set(y.index) and bool((x.sort_index() == y.reindex(x.index).sort_index()).all())
        _qa_row(qa, f"{k}_totals_equal_c1_actuals", okk, f"{len(x)} period x {col} x fuel totals vs {ACTUALS[k]}")

    v_ukpn = int(shares.drop_duplicates(["LAD22CD"]).shape[0])
    scope = {
        "c1_lsoa": c1_scope,
        "lsoa_dno_lookup": {"raw": look_raw, "in_scope_ukpn": int(len(canon)), "excluded": int(look_raw - len(canon)),
                            "by_dno": canon["DNO"].value_counts().sort_index().to_dict(), "field": "Majority Licence area (EPN/LPN/SPN)"},
        "veh0142": {"raw": vstats["rows_raw"], "keepership_total": vstats["rows_keepership_total"], "ev_fuel": vstats["rows_ev_fuel"],
                    "ev_fuel_bodytype": vstats["rows_ev_fuel_bodytype"], "district_rows": vstats["rows_district"],
                    "excluded_non_district_by_code_prefix": vstats["rows_excluded_non_district_by_code_prefix"],
                    "ukpn_lads_with_shares": v_ukpn, "ukpn_lads": len(ukpn_lads),
                    "field": "ONS Code (district LAD, E06/E07/E08/E09) in the LAD22CDs of UKPN LSOAs; other LADs not used"},
        "outputs": {"lsoa": int(lsoa_out["LSOA21CD"].nunique()), "lads": int(la["LAD22CD"].nunique()), "laeps": int(lp["LAEP"].nunique()),
                    "lsoas_without_laep": int(canon["LAEP"].isna().sum())},
    }
    _qa_row(qa, "scope", True, json.dumps({k: {kk: vv for kk, vv in v.items() if kk in ("raw", "in_scope_ukpn", "excluded", "district_rows",
                                                                                      "ukpn_lads_with_shares", "ukpn_lads")}
                                           for k, v in scope.items() if k != "outputs"}), status="INFO")
    qa_df = pd.DataFrame(qa, columns=["check", "status", "detail"])
    passed = int((qa_df["status"] == "PASS").sum())
    failed = int((qa_df["status"] == "FAIL").sum())

    say("writing")
    os.makedirs(out_root, exist_ok=True)
    gi = os.path.join(out_root, ".gitignore")
    if not os.path.exists(gi):
        with open(gi, "w", encoding="utf-8") as f:
            f.write("# EV body-type splits (data only): large, never committed.\n*\n")
    tmp = os.path.join(out_root, f".{sid}.tmp-{uuid.uuid4().hex[:8]}")
    os.makedirs(tmp)
    try:
        frames = {"lsoa": lsoa_out, "la": la, "laep": lp, "dno": dno, "qa": qa_df}
        for k, f in frames.items():
            f.to_csv(os.path.join(tmp, OUTPUT_FILES[k]), index=False, lineterminator="\n")
        files = {OUTPUT_FILES[k]: {"sha256": sha256_file(os.path.join(tmp, OUTPUT_FILES[k])), "rows": int(len(f))} for k, f in frames.items()}
        tot = dno[dno["DNO"] == "UKPN"].groupby("period")["ev_count"].sum()
        manifest = {
            "schema": SCHEMA, "split_id": sid, "method_version": METHOD_VERSION, "method": METHOD_TEXT, "created_at": now(),
            "status": "DATA ONLY (not shown on the dashboard; not a release input)" if failed == 0 else
                      "QA FAILED (diagnostic copy only: not a valid split, not listed, not downloadable)",
            "c1_release": release,
            "inputs": {k: {"path": os.path.abspath(p), "sha256": shas[k], "bytes": os.path.getsize(p)} for k, p in inputs.items()},
            "veh0142": {k: v for k, v in veh0142.items() if k not in ("problems",)} | {"latest_quarter": vstats["latest_quarter"],
                                                                                     "keepership_used": vstats["keepership_used"],
                                                                                     "lad_period_fuel_zero_total": vstats["lad_period_fuel_zero_total"]},
            "code_sha256": {"data_manager/ev_bodytype.py": sha256_file(os.path.abspath(__file__))},
            "periods": periods, "shares_period": {p: s for p, (s, _) in spmap.items()}, "carried_forward_periods": carried,
            "counts": {"ukpn_total_by_period": {p: int(v) for p, v in tot.items()}, "unallocated_vehicles": un_n,
                       "unallocated_groups": int(len(un))},
            "scope": scope, "qa": {"passed": passed, "failed": failed, "total": len(qa_df), "all_passed": failed == 0},
            "warnings": warnings, "files_sha256": {n: i["sha256"] for n, i in files.items()}, "file_rows": {n: i["rows"] for n, i in files.items()},
        }
        manifest["seal_sha256"] = seal(manifest)
        with open(os.path.join(tmp, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2, sort_keys=True, default=str)
        for n in os.listdir(tmp):
            os.chmod(os.path.join(tmp, n), stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
        if failed:
            # Never sealed under the split id: kept for diagnosis in failed/ (not listed, no downloads, never reused), so a
            # later build with the same inputs runs again.
            dest = os.path.join(out_root, "failed", f"{sid}-{dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}")
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            _os_replace(tmp, dest)
            bad = qa_df.loc[qa_df["status"] == "FAIL", "check"].tolist()
            raise QAFailed(f"QA failed ({', '.join(bad)}); split {sid} not sealed; diagnostic copy in {dest}")
        if os.path.exists(final):                  # built concurrently with the same inputs: keep the existing one
            raise FileExistsError(final)
        _os_replace(tmp, final)
    except FileExistsError:
        _rmtree(tmp)
        return {**load(workspace_root, sid), "reused": True}
    except QAFailed:
        raise
    except Exception:
        _rmtree(tmp)
        raise
    return {**load(workspace_root, sid), "reused": False}


def _rmtree(p):
    def onerr(func, path, _):
        os.chmod(path, stat.S_IWRITE)
        func(path)
    shutil.rmtree(p, onerror=onerr)


def build_current(workspace_root, registry_root=None, progress=None):
    say = progress or (lambda s: None)
    say("resolving the C1 release in force")
    i = current_inputs(registry_root)
    return build(workspace_root, i["c1_lsoa"], i["lsoa_dno"], i["geography"], i["actuals_dir"], i["veh0142"], i["release"], progress)


# ------------------------------------------------------------------ listing / verification (UI)
def load(workspace_root, sid):
    p = os.path.join(os.path.abspath(workspace_root), SUBDIR, sid, "manifest.json")
    m = json.load(open(p, encoding="utf-8"))
    if m.get("seal_sha256") != seal(m):
        raise ValueError(f"split {sid} manifest seal is invalid")
    return m


def verify(workspace_root, sid):
    """(ok, detail): manifest seal and every output file's SHA-256."""
    try:
        m = load(workspace_root, sid)
    except (OSError, ValueError) as e:
        return False, str(e)
    d = os.path.join(os.path.abspath(workspace_root), SUBDIR, sid)
    bad = [n for n, h in m["files_sha256"].items() if not os.path.exists(os.path.join(d, n)) or sha256_file(os.path.join(d, n)) != h]
    return (not bad), (f"changed or missing: {bad}" if bad else "seal and file hashes verified")


def list_splits(workspace_root):
    """Sealed splits, newest first: [{manifest, sealed_ok, error}] (file presence checked; hashes on verify)."""
    root = os.path.join(os.path.abspath(workspace_root), SUBDIR)
    out = []
    for n in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        if not n.startswith("EVBT-") or not os.path.isdir(os.path.join(root, n)):
            continue
        try:
            m = load(workspace_root, n)
            present = all(os.path.exists(os.path.join(root, n, f)) for f in m["files_sha256"])
            passed = bool(m.get("qa", {}).get("all_passed"))
            out.append({"manifest": m, "sealed_ok": present and passed,
                        "error": None if present and passed else ("QA failed" if not passed else "output files missing")})
        except (OSError, ValueError, KeyError) as e:
            out.append({"manifest": {"split_id": n}, "sealed_ok": False, "error": str(e)})
    return sorted(out, key=lambda s: s["manifest"].get("created_at", ""), reverse=True)


def file_path(workspace_root, sid, key):
    """Absolute path of a valid split's output file by key (lsoa / la / laep / dno / qa / manifest), or None (unknown,
    invalid seal or QA failed)."""
    if key not in OUTPUT_FILES or not re.match(r"^EVBT-\d{6}-[0-9a-f]{12}$", sid or ""):
        return None
    p = os.path.join(os.path.abspath(workspace_root), SUBDIR, sid, OUTPUT_FILES[key])
    if not os.path.isfile(p):
        return None
    try:
        ok = bool(load(workspace_root, sid).get("qa", {}).get("all_passed"))
    except (OSError, ValueError):
        ok = False
    return p if ok else None


# ------------------------------------------------------------------ worker / command line
def _job_status(ws_root, job, **fields):
    if not job:
        return
    p = os.path.join(ws_root, "jobs", f"{job}.json")
    cur = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}
    cur.update(fields)
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(cur, f, indent=1, default=str)
    _os_replace(p + ".tmp", p)


def main(argv):
    from data_manager.c1_refresh import config as C
    ws_root = C.Workspace().root
    job = os.environ.get("LCT_C1_JOB")
    cmd = argv[1] if len(argv) > 1 else ""
    try:
        if cmd in ("build", "ev-bodytype"):
            _job_status(ws_root, job, state="RUNNING", stage="ev body-type split", started=now())
            m = build_current(ws_root, progress=lambda s: _job_status(ws_root, job, stage=s))
            _job_status(ws_root, job, state="COMPLETE", stage="done", finished=now(), split_id=m["split_id"], reused=m["reused"],
                        qa_all_passed=m["qa"]["all_passed"])
            out = {k: m[k] for k in ("split_id", "reused", "qa", "carried_forward_periods", "counts", "warnings")}
        elif cmd == "verify":
            ok, detail = verify(ws_root, argv[2])
            out = {"ok": ok, "detail": detail}
        else:
            raise SystemExit(__doc__)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - recorded for the UI, then re-raised
        _job_status(ws_root, job, state="FAILED", error=f"{type(e).__name__}: {e}", finished=now())
        raise
    print(json.dumps(out, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

"""
Expanding MCS history and DRAFT Heat Pump / Solar PV candidates (never publishable from this module).

History: every month owned by exactly one active registered source (store.register enforces this), from the first
to the last registered month. Missing months are listed; months whose UKPN volume is below half the median of the
other months are flagged (a flag, not a decision). The latest registered month is never assumed complete.

Candidate (deterministic for the same inputs and method; id = MCSC-<first>-<last>-<fingerprint>):
  monthly_{lsoa,la,laep,dno}.csv     observed MCS installs, known kW, unknown capacity (UKPN, valid dates)
  coverage.csv, periods.csv          month -> owning source; COMPLETE / PROVISIONAL with reasons
  match_pairs.csv                    accepted MCS-LCT pairs with class and evidence (LCT Key kept as provenance)
  match_window_evidence.csv          date-gap evidence behind the matching window
  overlap.csv, lct_register_monthly.csv, lct_status_sensitivity.csv   classes by month; LCT by status and class
  policy_totals_{lsoa,la,laep,dno}.csv   installs / kW for each documented policy (methodology.POLICIES)
  published_comparison.csv           published dashboard values vs every policy, month by month
  {hp,solar}_opening_{lsoa,la,laep,dno}.csv, *_opening_vs_published_la.csv, *_dfes_scenarios.csv   local DFES openings
  hp_modelled_stock.csv, solar_modelled_capacity.csv   opening + cumulative flows (modelled, per policy)
  solar_le4_records.csv, solar_le4_exclusions.csv, solar_le4_fallback_pairs.csv, solar_series_totals_{lsoa,la,laep,dno}.csv,
  recommended_solar_{dno,la,laep}_monthly.csv, solar_series_dfes_comparison.csv   Solar PV <= 4 kW series (MCS + LCT additions, MPAN
  de-duplication; approved by user 2026-12-10; fallback b for unusable MCS MPANs approved by user 2026-12-14)
  solar_connection_*.csv, solar_g98_dfes_comparison.csv   G98 / G99 classification (diagnostic only)
  ecr_solar_utility_monthly.csv, lct_solar_utility_scale.csv   utility-scale solar kept apart
  flagged_records.csv, scope_and_exclusions.csv, unmatched_postcodes_in_ukpn_districts.csv, qa.csv, manifest.json
"""
import datetime as dt
import hashlib
import json
import os
import statistics

import pandas as pd

from .. import lct_register as LR
from . import connection as C
from . import contract as K
from . import dfes as D
from . import ecr as E
from . import matching as M
from . import methodology as Y
from .store import Store, now, replace_with_retry, sha256_file

SCHEMA = "lct-mcs-candidate/2"
OUTPUTS_VERSION = "20b.6"     # bump when output files change for the same inputs and method, so ids never collide
# 20b.6 (2026-12-14, approved by user: option "b"): Solar PV fallback b (connection.FALLBACK_RULE, SOLAR_METHOD_VERSION solar-le4-mpan/2) -
# an LCT solar record not removed by MPAN is a duplicate when it has a Policy B POSSIBLE match (same postcode, <= 183 days, no capacity
# conflict) to an MCS solar record with an unusable MPAN, whatever its own month; one-to-one (closest date, closest capacity, LCT Key).
# Replaces the 2026-12-10 "Policy B CONFIRMED in fallback months" fallback (it could not fire: CONFIRMED needs the MPAN). New
# solar_le4_fallback_pairs.csv; solar_le4_records.csv gains postcode and fallback_* columns; qa.csv gains solar_fallback_b_one_to_one;
# manifest solar_series.summary gains fallback_rule, fy_2026_27 and lct_removed. Heat pumps unchanged. Every MCSC id changes
# (MCSC-2024-04-2026-10-dd8d8ae045 is stale).
# 20b.5 (2026-12-10, approved by user: "1) yes 2) a, 3) yes, 4) a"): Solar PV <= 4 kW series (connection.SOLAR_METHOD_VERSION) -
# MCS <= 4 kW + LCT additions <= 4 kW, MCS-LCT solar de-duplication by MPAN in any registered month (Policy B CONFIRMED as the
# fallback in months with unusable MCS MPANs), kW units, DFES <= 4 kW band only; new solar_le4_records.csv / solar_le4_exclusions.csv,
# new content of solar_series_totals_*.csv, solar_series_dfes_comparison.csv and recommended_solar_*_monthly.csv; G98 / G99 kept as
# diagnostic output only. Heat pumps unchanged. Every MCSC id changes (MCSC-2024-04-2026-10-a96903f2ff is stale).
# 20b.4 (2026-12-08, approved by user): D2 counts a repeat once, never zero - de-duplication only among rows that would otherwise
# be counted (Connected, UKPN, valid date, candidate month, not MCS_IMPORT); D3 ordering - MCS_IMPORT rows removed before the
# policy matching, their match classes from a separate diagnostic pass (match_pairs_mcs_import_diagnostic.csv). Every MCSC id
# changes (MCSC-2024-04-2026-10-70fde13c5a is stale).
# 20b.3 (2026-12-08, approved by user): D2 heat pump repeat notifications removed before matching (lct_hp_repeat_notifications.csv);
# D3 MCS_IMPORT rows excluded from LCT additions in every policy (lct_mcs_import_excluded.csv; QA lct_mcs_import_excluded_from_policies;
# lct_mcs_import_rows_matched is informational for both formats: lct_mcs_import_rows_matched_reported). Every MCSC id changes
# (MCSC-2024-04-2026-10-bd32b8ecbf is stale).
# 20b.2 (2026-12-02): lct_mcs_import_matching.csv gains per-month columns; qa.csv gains lct_mcs_import_rows_matched_by_month and,
# for the PascalCase export, lct_mcs_import_rows_matched_reported. Every MCSC id changes (MCSC-2024-04-2026-03-1cdf909bb4 is stale).
# Reference share for LCT Register MCS_IMPORT rows left unconfirmed as MCS duplicates in months owned by a registered MCS source
# (lct_mcs_import_rows_matched_reported). Since D3 (2026-12-08) MCS_IMPORT rows are never counted, so the share is informational
# (a matching-quality signal) and no longer a gate. Basis: see MCS_IMPORT_THRESHOLD_BASIS.
MCS_IMPORT_MAX_UNMATCHED_SHARE = 0.05
MCS_IMPORT_THRESHOLD_BASIS = (
    "Real Databricks extract lct_register_latest.csv (vintage 2026-09-01) against the 24 registered MCS months 2024-04..2026-03: "
    "30,688 UKPN MCS_IMPORT rows, 30,167 CONFIRMED (98.3%), 166 POSSIBLE, 355 DISTINCT -> 1.7% not confirmed. Per month the share "
    "is 0-7% except December 2025 (59-71%: MCS MPANs unusable, matches only POSSIBLE). 5% leaves ~3x headroom over the observed "
    "aggregate yet fails if matching breaks for about two months' volume (e.g. a second unusable-MPAN month) or systematically.")
# Per-month view of the same metric (lct_mcs_import_rows_matched_by_month): a WARNING, never a failing check. The aggregate
# limit above stays the gate (Databricks extract). Basis: see MCS_IMPORT_MONTH_THRESHOLD_BASIS. The limits are not separate
# fingerprint inputs (they decide no pass/fail, policy or counted value); the outputs they add are covered by OUTPUTS_VERSION.
MCS_IMPORT_MONTH_WARN_UNMATCHED_SHARE = 0.10
# A month with fewer MCS_IMPORT rows than this is noted, never warned, whatever its share (approved 2026-12-02).
MCS_IMPORT_MONTH_MIN_ROWS = 50
MCS_IMPORT_MONTH_THRESHOLD_BASIS = (
    "Same real extract as MCS_IMPORT_THRESHOLD_BASIS (~1,300 UKPN MCS_IMPORT rows per covered month): the not-confirmed share is "
    "0-7% in every month except December 2025 (59-71%: MCS MPANs unusable, already PROVISIONAL with reason MCS_MPAN_UNUSABLE). "
    "10% is above the normal monthly range, so a month above it is unusual and is listed for review. It warns rather than fails: "
    "one poor month is diluted in the aggregate (which is the gate), and a month already PROVISIONAL for unusable MCS MPANs is "
    "noted as explained rather than warned. Minimum 50 rows: below it a share is too noisy to warn on (with 20-30 rows, 3 "
    "unconfirmed rows already exceed 10%; the real PascalCase export has 16-36 MCS_Import rows a month from 2025-04 and in "
    "2024-08), so such a month is noted with its counts, not warned.")
MCS_IMPORT_SOURCE_FIELDS = {"register_source": "Register_Source == MCS_IMPORT (Databricks extract)",
                            "initiate_request": "Initiate_Request == MCS_Import (PascalCase export)"}
DECISIONS = [   # proposed for methodology sign-off (Phase 19D); none is a publication authorisation
    "1. Policy B (Heat Pump; Solar PV since 2026-12-10: decision 7): MCS + Connected LCT installations not CONFIRMED as MCS "
    "duplicates (A and C kept for comparison: policy_totals_*.csv, published_comparison.csv)",
    "2. Confirmed duplicates: the MCS record is preferred; the LCT Key is retained as provenance (match_pairs.csv)",
    "3. Uncertain (POSSIBLE) matches stay identifiable and quantified: B - C, window_sensitivity_*.csv, premises_siblings.csv",
    "4. LCT Register: 'Connected' only; 'Offered' / 'Accepted' are reported, never counted as actuals (lct_status_sensitivity.csv)",
    "5. Heat Pump actuals labelled 'all heat pumps' (domestic + commercial, hybrids not identifiable); Domestic / Hybrid "
    "selectors apply to DFES forecasts only",
    "6. Heat Pump opening: DFES 2026 LSOA values aggregated to LA / LAEP / DNO; the 224 blank-parameter LSOAs stay UNAVAILABLE "
    "(LAs PARTIAL / UNAVAILABLE) pending UKPN's DFES team (dfes_opening_requests.csv); never imputed, never a DNO total",
    "7. Solar PV dashboard series (approved by user 2026-12-10; replaces the Phase 19D domestic-rooftop / LCT G98 series): units kW "
    "(MCS Total Installed Capacity and LCT Generation_Rating); only installations of 4 kW or less count, per record (MCS capacity "
    "<= 4.0 kW, LCT Generation_Rating <= 4.0 kW; above 4 kW or unknown capacity excluded and counted by reason, "
    "solar_le4_exclusions.csv); Solar PV = MCS <= 4 kW + LCT additions <= 4 kW (one series, kW and installations, composition kept: "
    "solar_series_totals_*.csv, recommended_solar_*); an LCT Connected solar record (UKPN, valid date, not MCS_IMPORT) is a duplicate "
    "when its valid MPAN has an MCS solar record in any registered month (any date, any size); fallback b (approved by user 2026-12-14): "
    "an LCT record not removed by MPAN is also a duplicate when it is a Policy B POSSIBLE match (same postcode, dates <= 183 days apart, "
    "no capacity conflict) to an MCS solar record whose MPAN is unusable (MPAN not valid, or dated in a PROVISIONAL MCS_MPAN_UNUSABLE "
    "month), whatever the LCT record's own month, one-to-one (closest date, then closest capacity, then LCT Key; "
    "solar_le4_fallback_pairs.csv); LCT additions only in months the "
    "LCT Register vintage covers in full. DFES reference: DFES 2026 HolisticTransition <= 4 kW rooftop band only; no accuracy percentage. "
    "G98 / G99 (approved thresholds: single-phase <= 3.68 kW, three-phase <= 11.04 kW aggregate) is diagnostic output only "
    "(solar_connection_*.csv, solar_g98_dfes_comparison.csv), not used or presented",
    "8. Postcodes: ADOPTED (Phase 20B) - lookups/postcode_lsoa21_ons_supplement.csv supplements only postcodes absent from the "
    "spatial lookup with exact ONS PCD_OA21 (May 2025) matches; existing assignments never overridden; no district / sector "
    "inference; provenance in lookups/postcode_lsoa21_ons_supplement.provenance.json; sources re-analysed with history kept",
    "9. ECR connected solar >= 1 MW is a separate utility-scale series; nothing >= 1 MW and no ECR MPAN enters small-scale flows",
    "10. PROVISIONAL months shown with reasons (periods.csv): latest MCS month, LCT reporting lag, LCT match edge and the "
    "December 2025 MCS extract whose MPANs are unusable (a corrected extract can replace it through the uploader)",
    "11. D2 (approved by user 2026-12-08): LCT Register Heat Pump repeat notifications - same MPAN, installation date and rating "
    "(kW) - count once, never zero: only rows that would otherwise be counted (Connected, UKPN, valid date, not MCS_IMPORT) are "
    "de-duplicated; the first such row in register order is kept and the others are removed before matching and counting "
    "(lct_hp_repeat_notifications.csv). A non-counted row (e.g. Expired) never suppresses a Connected row. Heat Pump only; Solar PV unchanged",
    "12. D3 (approved by user 2026-12-08): LCT Register MCS_IMPORT rows (Databricks source MCS_IMPORT; PascalCase Initiate_Request "
    "MCS_Import) are excluded from LCT additions in every policy for Heat Pump and Solar PV (lct_mcs_import_excluded.csv) and are "
    "removed before the policy matching, so they cannot take an MCS partner from another register row; a separate diagnostic "
    "matching pass reports their MCS match rate (informational, no longer a gate; match_pairs_mcs_import_diagnostic.csv)",
    "13. D4 (approved by user 2026-12-08): FY 2025/26 heat pump figures are labelled PROVISIONAL in review builds: FY 2025/26 heat "
    "pump additions may change as later MCS months confirm LCT Register records as MCS duplicates",
    "14. Solar PV units, size filter and de-duplication (approved by user 2026-12-10, review builds only): see decision 7; heat pumps "
    "keep Policy B unchanged; provisional-month flags kept for Solar PV. Fallback b for MCS solar records with unusable MPANs approved "
    "by user 2026-12-14 (option b; connection.FALLBACK_RULE)",
]


# Labels a publication must use (dashboard.html is not changed here): what each series is, and what it is not.
PRESENTATION = {
    "Heat Pump": {
        "actuals": "Heat pump installations (MCS-certified, plus LCT Register under the chosen policy): air, ground/water and "
                   "exhaust-air source; domestic and commercial; hybrid systems are not identified in either source",
        "domestic_hybrid_selector": "Domestic / hybrid split available for DFES forecasts only; actual installations cannot be split",
        "opening": "DFES 2026 local opening (31 Mar 2025): domestic heat pumps + domestic hybrid heat pumps, HolisticTransition; "
                   "PARTIAL where LSOAs have no DFES value; never a Network/DNO total",
        "stock": "Modelled stock = local opening + cumulative installations since April 2025 (modelled, not observed)",
        "benchmark": "DFES FY implied uptake = DFES 2026 HolisticTransition stock at 31 Mar 2026 minus stock at 31 Mar 2025 "
                     "(domestic + hybrid), for the same local geography",
        "caveats": ["Includes LCT Register installations not confirmed as MCS duplicates; uncertain matches are counted "
                    "and quantified separately",
                    "Some LSOAs have no DFES opening: the local opening and modelled stock are PARTIAL there, never estimated",
                    "Actuals include commercial heat pumps; the DFES opening is domestic only",
                    "PROVISIONAL: FY 2025/26 heat pump additions may change as later MCS months confirm LCT Register records as MCS "
                    "duplicates (approved by user 2026-12-08)"],
    },
    "Solar PV": {   # approved by user 2026-12-10 (decision 7): <= 4 kW, MCS + LCT additions, kW
        "chart_title_monthly": "Solar PV (installations of 4 kW or less): monthly capacity added (kW)",
        "chart_title_capacity": "Solar PV (installations of 4 kW or less): cumulative capacity added since 1 April 2025 (kW)",
        "actuals": "Solar PV installations of 4 kW or less in the UK Power Networks area: MCS-certified installations plus LCT "
                   "Register Connected installations whose meter (MPAN) has no MCS solar record",
        "actuals_trace": "Solar PV <= 4 kW: MCS + LCT Register additions (kW)",
        "composition": "Each point shows its MCS and LCT Register parts (installations and kW)",
        "separate_series": "ECR solar sites of 1 MW and above are utility-scale and reported separately in MW",
        "capacity": "MCS Total Installed Capacity and LCT Register Generation_Rating are both kW and are added into one total. "
                    "Installations above 4 kW or without a recorded capacity are excluded (counted by reason)",
        "dfes_reference": "DFES 2026 Holistic Transition rooftop <= 4 kW band is shown as a reference trajectory only; no "
                          "performance percentage is calculated",
        "dfes_trace_le4": "DFES 2026 HT, rooftop <= 4 kW band (reference only)",
        "stock": "No installed-capacity position is shown: there is no DFES opening for this series",
        "utility_scale": "ECR connected solar sites >= 1 MW, by connection month (MW); not part of the <= 4 kW series",
        "g98": "Connection class (G98 / G99) is diagnostic output only (solar_connection_*.csv): not used by the series and not presented",
        "assumption": C.SERIES_ASSUMPTION,
        "caveats": ["Only installations of 4 kW or less are counted (MCS capacity and LCT Generation_Rating, kW); larger and "
                    "unknown-capacity installations are excluded",
                    "LCT Register installations are counted when their MPAN has no MCS solar record (any month, any size) and they "
                    "are not a postcode, date and capacity match to an MCS solar record with an unusable MPAN (one-to-one; approved "
                    "by user 2026-12-14)",
                    "The DFES <= 4 kW rooftop band is a reference trajectory; no actual-versus-DFES percentage is shown",
                    "Utility-scale (>= 1 MW) solar is excluded and shown separately",
                    "DFES references use DFES 2026; the previously published series used DFES 2025 combined rooftop values"],
    },
    "periods": "PROVISIONAL months are shown with their reasons (periods.csv); the latest month is never presented as complete",
    "period_reasons": {
        "LATEST_MCS_MONTH": "Latest month received from MCS: late certifications are still expected",
        "LCT_REPORTING_LAG": "LCT Register entries for this month may still be arriving",
        "MCS_MPAN_UNUSABLE": "MCS supplied MPANs in an unusable format this month: duplicates with the LCT Register are "
                             "matched on postcode, date and capacity only",
        "LCT_MATCH_EDGE": "Near the start of the matched history: some LCT duplicates may fall outside the comparison window",
    },
}


def _sha_json(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode("utf-8")).hexdigest()


HISTORY_COLUMNS = ["row", "technology", "technology_detail", "date", "date_status", "period", "postcode", "scope_status", "lsoa21cd",
                   "dno", "lad22cd", "laep", "capacity_kw", "capacity_status", "mpan", "mpan_status", "duplicate_of_row",
                   "unmatched_in_ukpn_district", "installation_type"]


def history(store, records=True):
    """(Heat Pump / Solar PV records, all scopes, in the months owned by active sources; coverage DataFrame).
    records=False builds coverage from the stored source profiles only (same UKPN, valid-date counts; used by pages)."""
    owners = store.month_owners()
    frames, cov = [], []
    if not records:
        prof = {s["source_id"]: s["profile"]["ukpn_month_technology"] for s in store.active()}
    for s in store.active() if records else []:
        rec = pd.read_csv(store.records_path(s["source_id"]), dtype=str, keep_default_na=False, usecols=HISTORY_COLUMNS)
        rec = rec[rec.period.isin(s["classification"]["months"]) & rec.technology.isin(K.CANDIDATE_TECHNOLOGIES)]
        rec = rec.assign(source_id=s["source_id"])
        frames.append(rec)
    recs = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["period", "source_id", "technology"])
    if owners:
        first, last = min(owners), max(owners)
        p, end = pd.Period(first, "M"), pd.Period(last, "M")
        vols = {}
        while p <= end:
            m = str(p)
            sid = owners.get(m)
            if not records:
                vols[m] = {t: int(prof[sid].get(f"{m}|{t}", 0)) if sid else 0 for t in K.CANDIDATE_TECHNOLOGIES}
            else:
                r = recs[(recs.period == m) & (recs.scope_status == "UKPN") & (recs.date_status == "VALID")] if sid else recs.iloc[0:0]
                vols[m] = {t: int((r.technology == t).sum()) for t in K.CANDIDATE_TECHNOLOGIES}
            src = store.source(sid) if sid else None
            cov.append({"month": m, "source_id": sid or "", "kind": src["classification"]["kind"] if src else "",
                        "original_filename": src["original_filename"] if src else "",
                        **{f"ukpn_{t.replace(' ', '_').lower()}": vols[m][t] for t in K.CANDIDATE_TECHNOLOGIES},
                        "status": "COVERED" if sid else "MISSING", "note": "" if sid else "no registered source for this month"})
            p += 1
        for t in K.CANDIDATE_TECHNOLOGIES:
            col = f"ukpn_{t.replace(' ', '_').lower()}"
            covered = [c[col] for c in cov if c["status"] == "COVERED"]
            med = statistics.median(covered) if covered else 0
            for c in cov:
                if c["status"] == "COVERED" and med and c[col] < 0.5 * med:
                    c["status"] = "LOW_VOLUME_FLAG"
                    c["note"] = (c["note"] + f"{t} {c[col]} < half the median {med:.0f}; ").strip()
        if cov:
            cov[-1]["note"] = (cov[-1]["note"] + " latest registered month: completeness not established").strip()
    return recs, pd.DataFrame(cov)


# ------------------------------------------------------------------ candidate
def default_dfes(repo):
    d = os.path.join(repo, "dfes", "DFES 2026")
    return {"Heat Pump": os.path.join(d, "UKPN-domestic-heating-scenarios-LSOA-w-LAEP.xlsx"),
            "Solar PV": os.path.join(d, "UKPN-rooftop-PV-scenarios-LSOA-w-LAEP UPDATED.xlsx")}


def _month_end(m):
    y, mo = int(m[:4]), int(m[5:])
    return (dt.date(y + (mo == 12), mo % 12 + 1, 1) - dt.timedelta(days=1)).isoformat()


def resolve_paths(store, lct_path=None, published_dir=None, integration_dir=None, dfes_paths=None, ecr_path=None):
    repo = store.repo_root
    published_dir = published_dir or os.path.join(repo, "project", "output_processed")
    # LCT Register: the file registered in the Data Manager (shared with the charger candidate); lct/LCT Register.csv only as
    # a fallback, reported by lct_registration() and in the manifest
    return {"lct_path": lct_path or LR.resolve(store.root, repo)["path"], "published_dir": published_dir,
            "integration_dir": integration_dir or os.path.join(published_dir, "integration"),
            "dfes_paths": dfes_paths if dfes_paths is not None else default_dfes(repo),
            "ecr_path": ecr_path or os.path.join(repo, "lct", "ecr_large.csv")}


def lct_registration(store, lct_path=None):
    """How the LCT Register was chosen: EXPLICIT_PATH (caller / tests), REGISTERED (Data Manager) or FALLBACK (with warning)."""
    if lct_path:
        return {"state": "EXPLICIT_PATH", "path": lct_path, "warning": None}
    r = LR.resolve(store.root, store.repo_root)
    rec = r["registration"] or {}
    return {"state": "REGISTERED" if r["registered"] else "FALLBACK", "path": r["path"], "warning": r["warning"],
            **{k: rec.get(k) for k in ("sha256", "original_filename", "registered_by", "registered_at", "reason")}}


def lct_date_warnings(lct_info):
    """Manifest warnings (reported, not QA failures; counting unchanged) for UKPN Heat Pump / Solar PV register rows that
    have no usable installation date (never dated: excluded from monthly counts) or are dated after the register vintage."""
    out = []
    conn = lct_info.get("installation_date_missing_ukpn_connected") or {}
    if sum(conn.values()):
        out.append(f"LCT Register: {sum(conn.values()):,} UKPN Connected Heat Pump / Solar PV rows have no usable installation date ("
                   + ", ".join(f"{t} {n:,}" for t, n in sorted(conn.items())) + "): they are not dated (no date is invented) and are "
                   "excluded from monthly counts")
    after = lct_info.get("installation_date_after_vintage_ukpn") or 0
    if after:
        out.append(f"LCT Register: {after:,} UKPN Heat Pump / Solar PV rows are dated after the register vintage "
                   f"{lct_info.get('vintage_cutoff')} (latest {lct_info.get('installation_date_after_vintage_max')}): "
                   f"AFTER_VINTAGE, not counted")
    return out


def _lct_adapter_inputs(path):
    """Fingerprint entry for a register read through the column adapter (None for the PascalCase export, so existing
    candidate ids are unchanged)."""
    try:
        fmt = LR.columns(path)[0] if path and os.path.exists(path) else None
    except (ValueError, OSError):
        return None
    if fmt in (None, LR.PASCAL):
        return None
    return {"version": LR.ADAPTER_VERSION, "format": fmt, "mcs_import_max_unmatched_share": MCS_IMPORT_MAX_UNMATCHED_SHARE}


def _pascal_mcs_import_keys(path):
    """Keys of PascalCase register rows with Initiate_Request == "MCS_Import" (read-only), or None when the export has no
    Initiate_Request column. Used only for the MCS_IMPORT QA metric; matching and policies never read it."""
    try:
        if "Initiate_Request" not in LR.columns(path)[1]:
            return None
    except (ValueError, OSError):
        return None
    keys = set()
    for ch in LR.read(path, ["Key", "Initiate_Request"], fmt=LR.PASCAL):
        keys.update(ch.Key[ch.Initiate_Request.str.strip() == "MCS_Import"])
    return keys


def _mcs_mpan_unusable_months(months, cov, mcs_c, lct_vintage):
    """Months periods.csv marks PROVISIONAL with reason MCS_MPAN_UNUSABLE (same function and arguments as periods.csv)."""
    p = Y.period_flags(months, cov, mcs_c, lct_vintage, months[0])
    return set(p.period[(p.status == "PROVISIONAL") & p["flags"].str.split(";").map(lambda f: "MCS_MPAN_UNUSABLE" in f)])


def method_spec():
    """The methodology definition every candidate is fingerprinted with (approval is given to its SHA-256)."""
    return {"schema": SCHEMA, "outputs": OUTPUTS_VERSION, "matching": M.METHOD_VERSION, "rules": M.RULES, "policies": list(Y.POLICIES),
            "dfes_scenario": D.DASHBOARD_SCENARIO, "opening_year": D.OPENING_YEAR, "stock_start": Y.STOCK_START,
            "lct_lag_days": Y.LCT_LAG_DAYS, "presentation_sha256": _sha_json(PRESENTATION),
            "decisions_sha256": _sha_json(DECISIONS), "recommended": Y.RECOMMENDED,
            "sensitivity_windows": list(Y.SENSITIVITY_WINDOWS),
            "solar_series": {"method": C.SOLAR_METHOD_VERSION, "assumption": C.SERIES_ASSUMPTION, "series": C.SERIES,
                             "le4_kw": C.LE4_KW, "mpan_scopes": list(C.UKPN_SCOPES), "exclusion_reasons": C.EXCLUSION_REASONS,
                             "fallback_rule": C.FALLBACK_RULE},
            "solar_connection": {"method": C.METHOD_VERSION, "thresholds_kw": C.THRESHOLDS_KW, "mcs_routes": C.MCS_ROUTES}}


def method_sha256():
    return _sha_json(method_spec())


def current_inputs(store, *, hasher=None, geography_sha=None, **paths):
    """(inputs, fingerprint, candidate id) of the candidate the current sources, lookups and files would give; used by
    publication to prove that a candidate is current. hasher(path) -> SHA-256 hex and geography_sha (the store.geo.sha dict)
    let the status page supply cached values (review_status.mcs_current_inputs); the defaults hash every file and load the
    lookups. They change how values are obtained, never which values make up the fingerprint."""
    pth = resolve_paths(store, **paths)
    active = store.active()
    hasher = hasher or sha256_file
    sha_or_none = lambda p: hasher(p) if p and os.path.exists(p) else None
    pub = [os.path.join(pth["published_dir"], n) for n in ("dashboard_comparison_dno_monthly.csv", "dashboard_comparison_la.csv",
                                                             "dashboard_comparison_laep.csv")] + [os.path.join(pth["integration_dir"], "hp_actuals_dno.csv")]
    inputs = {"sources": sorted(({"sha256": s["sha256"], "months": s["classification"]["months"], "kind": s["classification"]["kind"],
                                  "records_sha256": s["profile"]["records_sha256"]} for s in active), key=lambda x: x["months"]),
              "geography_lookups": geography_sha if geography_sha is not None else store.geo.sha,
              "lct_register_sha256": sha_or_none(pth["lct_path"]),
              "dfes": {t: sha_or_none(p) for t, p in sorted(pth["dfes_paths"].items())},
              "ecr_large_sha256": sha_or_none(pth["ecr_path"]),
              "published": {os.path.basename(p): sha_or_none(p) for p in pub},
              "method": method_spec()}
    adapter = _lct_adapter_inputs(pth["lct_path"])
    if adapter:
        inputs["lct_register_adapter"] = adapter
    fp = _sha_json(inputs)
    months = sorted(store.month_owners())
    return inputs, fp, (f"MCSC-{months[0]}-{months[-1]}-{fp[:10]}" if months else None)


def build(store, lct_path=None, published_dir=None, integration_dir=None, dfes_paths=None, ecr_path=None, progress=print):
    store.ensure()
    geo = store.geo
    lct_reg = lct_registration(store, lct_path)
    if lct_reg["warning"]:
        progress("WARNING: " + lct_reg["warning"])
    pth = resolve_paths(store, lct_path, published_dir, integration_dir, dfes_paths, ecr_path)
    lct_path, published_dir, integration_dir = pth["lct_path"], pth["published_dir"], pth["integration_dir"]
    dfes_paths, ecr_path = pth["dfes_paths"], pth["ecr_path"]
    active = store.active()
    if not active:
        raise ValueError("no registered MCS sources")
    progress("assembling history")
    recs, cov = history(store)
    # data files identify sources by content (SHA-256), not by workspace-local source ids, so the same files give the
    # same candidate in any workspace or clone; the id -> sha mapping is in the manifest
    sid_sha = {s["source_id"]: s["sha256"] for s in active}
    recs = recs.assign(source_sha256=recs.source_id.map(sid_sha)).drop(columns=["source_id"])
    cov_out = cov.assign(source_sha256=cov.source_id.map(sid_sha).fillna("")).drop(columns=["source_id"]) if len(cov) else cov
    pub_file = os.path.join(published_dir, "dashboard_comparison_dno_monthly.csv")
    pub_la = os.path.join(published_dir, "dashboard_comparison_la.csv")
    pub_laep = os.path.join(published_dir, "dashboard_comparison_laep.csv")
    hp_dno = os.path.join(integration_dir, "hp_actuals_dno.csv")
    inputs, _, _ = current_inputs(store, **pth)
    fingerprint = _sha_json(inputs)
    months = sorted(store.month_owners())
    cid = f"MCSC-{months[0]}-{months[-1]}-{fingerprint[:10]}"
    final = store.path("candidates", cid)
    if os.path.exists(os.path.join(final, "manifest.json")):
        return json.load(open(os.path.join(final, "manifest.json"), encoding="utf-8"))
    tmp = final + ".partial"
    if os.path.exists(tmp):
        import shutil
        shutil.rmtree(tmp)
    os.makedirs(tmp)
    files, qa = {}, []

    def put(name, df):
        p = os.path.join(tmp, name)
        df.to_csv(p, index=False, lineterminator="\n")
        files[name] = sha256_file(p)

    def check(name, ok, detail):
        qa.append({"check": name, "passed": bool(ok), "detail": detail})

    # ---- observed MCS aggregates (UKPN, valid dates, candidate technologies)
    progress("aggregating MCS records")
    r = recs[(recs.scope_status == "UKPN") & (recs.date_status == "VALID") & recs.technology.isin(K.CANDIDATE_TECHNOLOGIES)].copy()
    r["kw"] = pd.to_numeric(r.capacity_kw, errors="coerce")
    r["known"] = r.kw.notna()
    keys = {"lsoa": ["period", "technology", "lsoa21cd", "dno", "lad22cd", "laep"], "la": ["period", "technology", "lad22cd"],
            "laep": ["period", "technology", "laep"], "dno": ["period", "technology", "dno"]}
    agg = {}
    for lvl, k in keys.items():
        src = r if lvl != "laep" else r[r.laep != ""]
        g = src.groupby(k, sort=True).agg(installs=("row", "size"), kw_known=("kw", "sum"), installs_capacity_unknown=("known", lambda x: int((~x).sum())),
                                           exact_duplicate_rows=("duplicate_of_row", lambda x: int((x != "").sum()))).reset_index()
        g["kw_known"] = g.kw_known.round(6)
        agg[lvl] = g
        put(f"monthly_{lvl}.csv", g)
    tot = lambda df: df.groupby(["period", "technology"]).installs.sum()
    check("lsoa_equals_dno", tot(agg["lsoa"]).equals(tot(agg["dno"])), "MCS: LSOA totals = DNO totals for every month and technology")
    check("la_equals_dno", tot(agg["la"]).equals(tot(agg["dno"])), "MCS: LA totals = DNO totals (every UKPN record has an LA)")
    la_laep = agg["la"].assign(laep=agg["la"].lad22cd.map(lambda l: geo.lad_laep.get(l, "")))
    via = la_laep[la_laep.laep != ""].groupby(["period", "technology", "laep"]).installs.sum()
    check("laep_equals_sum_of_las", via.equals(agg["laep"].set_index(["period", "technology", "laep"]).installs), "MCS: each LAEP = sum of its mapped LAs")
    kw_l, kw_d = agg["lsoa"].groupby(["period", "technology"]).kw_known.sum(), agg["dno"].groupby(["period", "technology"]).kw_known.sum()
    check("kw_lsoa_equals_dno", ((kw_l - kw_d).abs() < 1e-6).all(), "MCS: known kW reconciles LSOA = DNO")
    flagged = recs[recs.scope_status == "UKPN_GEOGRAPHY_INCOMPLETE"]
    put("flagged_records.csv", flagged)
    check("no_unflagged_geography_gaps", True, f"{len(flagged)} UKPN records without an LA are listed in flagged_records.csv (not dropped silently)")
    excluded = recs.assign(in_ukpn_postcode_district=recs.unmatched_in_ukpn_district == "Y").groupby(
        ["technology", "scope_status", "in_ukpn_postcode_district", "date_status"]).size().reset_index(name="rows")
    put("scope_and_exclusions.csv", excluded)
    maybe = recs[recs.unmatched_in_ukpn_district == "Y"]
    put("unmatched_postcodes_in_ukpn_districts.csv", maybe)
    check("possible_ukpn_losses_reported", True, f"{len(maybe)} Heat Pump / Solar PV records have postcodes missing from the lookup but in "
          f"UKPN postcode districts (listed, not counted; review or update the lookup)")
    put("coverage.csv", cov_out)
    stale = [s["source_id"] for s in active if s.get("profile", {}).get("geography_lookups") != geo.sha]
    check("sources_use_current_geography", not stale,
          f"every registered source was analysed with the current geography lookups" if not stale else
          f"{len(stale)} sources were analysed with other lookups ({', '.join(stale)}): re-analyse them before comparing months")

    # ---- LCT Register (read-only) and installation-level matching
    progress("reading the LCT Register (read-only)")
    lct_info, lct = M.load_lct(lct_path, geo)
    lct_info["sha256"] = inputs["lct_register_sha256"]
    lct_info["registration"] = lct_reg
    if lct_info.get("exists"):
        lu = lct[(lct.scope_status == "UKPN") & (lct.date_status == "VALID")]
        lct_info["latest_installation_date"] = lu.date.max() if len(lu) else ""
        last_end = _month_end(months[-1])
        check("lct_vintage_covers_mcs_history", lct_info["vintage_cutoff"] >= last_end,
              f"LCT Register vintage {lct_info['latest_modified'] or 'unknown'} vs latest MCS month end {last_end} "
              f"(an older register would understate LCT evidence for recent months)")
    else:
        lct = pd.DataFrame(columns=["source", "record_id", "technology", "technology_raw", "status", "domestic", "date", "period", "date_status",
                                    "postcode", "scope_status", "lsoa21cd", "dno", "lad22cd", "laep", "native_dno", "mpan", "mpan_status", "kw",
                                    "capacity_status"])
        check("lct_register_available", False, f"LCT Register not found at {lct_path}: combined policies equal MCS only")
    progress("classifying MCS / LCT matches (evidence-based, one-to-one)")
    # ---- D2 (approved 2026-12-08): heat pump repeat notifications counted once, never zero (removed before matching and
    # counting). Only rows that would otherwise be counted take part (Connected, UKPN, valid date, candidate month, not MCS_IMPORT).
    rep = M.repeat_notifications(lct, months=months)
    rm = lct[rep]
    rm_counted = rm[(rm.scope_status == "UKPN") & (rm.date_status == "VALID") & rm.period.isin(months)
                    & rm.status.isin(M.RULES["lct_counted_status"])] if len(rm) else rm
    put("lct_hp_repeat_notifications.csv", rm.assign(kw0=pd.to_numeric(rm.kw, errors="coerce").fillna(0.0)).groupby(
        ["period", "technology", "dno", "scope_status", "status"], dropna=False).agg(removed=("record_id", "size"), kw_known=("kw0", "sum")).reset_index()
        if len(rm) else pd.DataFrame(columns=["period", "technology", "dno", "scope_status", "status", "removed", "kw_known"]))
    lct = lct[~rep]
    lct_info["hp_repeat_notifications"] = {
        "rule": "Heat Pump rows with the same MPAN, installation date and rating (kW) count once, never zero: de-duplicated only "
                "among rows that would otherwise be counted (Connected, UKPN, valid date, candidate month, not MCS_IMPORT); first "
                "such row in register order kept (approved by user 2026-12-08)", "removed": int(len(rm)),
        "removed_by_status": {str(k): int(v) for k, v in rm.status.value_counts().items()} if len(rm) else {},
        "removed_by_source": ({str(k): int(v) for k, v in rm.register_source.value_counts().items()} if "register_source" in rm and len(rm) else {}),
        "removed_ukpn_connected_in_months": int(len(rm_counted)),
        "removed_ukpn_connected_by_period_dno": ({f"{p}|{d}": int(n) for (p, d), n in rm_counted.groupby(["period", "dno"]).size().items()}
                                                if len(rm_counted) else {})}
    left = int(M.repeat_notifications(lct, months=months).sum())
    check("lct_hp_repeat_notifications_counted_once", left == 0,
          f"{len(rm):,} LCT Heat Pump repeat notifications removed before matching ({len(rm_counted):,} UKPN Connected in the candidate "
          f"months; non-counted rows never suppress a counted row); {left} repeats left")
    mcs_f = M.mcs_frame(r.assign(installation_type=r.get("installation_type", "")))
    # ---- D3 ordering (approved 2026-12-08): MCS_IMPORT rows are removed BEFORE the matching used for the policies, so they never
    # take an MCS partner from another register row. A separate diagnostic pass with them included gives their match classes
    # (the informational MCS_IMPORT match-rate metric); those rows join lct_c with match_pass "diagnostic_mcs_import" and count
    # in no policy.
    lct_mi = lct["mcs_import"].astype(bool) if "mcs_import" in lct else pd.Series(False, index=lct.index)
    mcs_c, lct_c, acc, allp = M.classify(mcs_f, lct[~lct_mi])
    lct_c = lct_c.assign(match_pass="policy")
    if lct_mi.any():
        _, lct_d, acc_d, _ = M.classify(mcs_f, lct)
        lct_c = pd.concat([lct_c, lct_d[lct_mi.values].assign(match_pass="diagnostic_mcs_import")], ignore_index=True)
        put("match_pairs_mcs_import_diagnostic.csv", acc_d[acc_d.lct_id.isin(set(lct.record_id[lct_mi]))].reset_index(drop=True))
    put("match_pairs.csv", acc)
    put("match_window_evidence.csv", M.window_evidence(mcs_f, lct))
    check("one_to_one_assignment", acc.mcs_id.is_unique and acc.lct_id.is_unique,
          f"{len(acc)} accepted pairs from {len(allp)} candidates; each MCS and LCT record used at most once")
    l_in = lct_c[(lct_c.scope_status == "UKPN") & (lct_c.date_status == "VALID") & lct_c.period.isin(months)]
    ov = []
    for (p_, t_), g in mcs_c.groupby(["period", "technology"]):
        lg = l_in[(l_in.period == p_) & (l_in.technology == t_)]
        ov.append({"period": p_, "technology": t_, "mcs_ukpn": len(g), "mcs_mpan_unusable": int((g.mpan_status != "VALID").sum()),
                   "mcs_confirmed": int((g.match_class == "CONFIRMED").sum()), "mcs_possible": int((g.match_class == "POSSIBLE").sum()),
                   "mcs_distinct": int((g.match_class == "DISTINCT").sum()), "lct_ukpn": len(lg),
                   "lct_counted_status": int(lg.status.isin(M.RULES["lct_counted_status"]).sum()),
                   "lct_confirmed": int((lg.match_class == "CONFIRMED").sum()), "lct_possible": int((lg.match_class == "POSSIBLE").sum()),
                   "lct_distinct": int((lg.match_class == "DISTINCT").sum()),
                   "lct_distinct_not_counted_status": int(((lg.match_class == "DISTINCT") & ~lg.status.isin(M.RULES["lct_counted_status"])).sum()),
                   "lct_utility_scale": int((lg.capacity_status == "UTILITY_SCALE").sum())})
    put("overlap.csv", pd.DataFrame(ov))
    lm = l_in.groupby(["period", "technology", "dno", "status", "match_class"]).agg(
        installs=("record_id", "size"), kw_known=("kw", lambda x: round(float(pd.to_numeric(x).sum()), 6)),
        installs_capacity_unknown=("kw", lambda x: int(pd.isna(x).sum()))).reset_index()
    put("lct_register_monthly.csv", lm)

    # ---- MCS_IMPORT register rows: copies of MCS certificates, identified by Register_Source == MCS_IMPORT (Databricks extract)
    # or Initiate_Request == "MCS_Import" (PascalCase export). They go through the same matching as every register row, but since
    # D3 (approved 2026-12-08) they are never counted as LCT additions in any policy; the share left unconfirmed in months owned by
    # a registered MCS source is therefore an informational matching-quality metric for both formats (never a gate; per month: warning only).
    mi, mi_field, mi_warnings = None, None, []
    if "register_source" in lct_c:
        mi, mi_field = l_in[l_in.register_source == LR.MCS_IMPORT], "register_source"
    elif lct_info.get("exists") and lct_info.get("format") == LR.PASCAL:
        keys = _pascal_mcs_import_keys(lct_path)
        if keys is not None:
            mi, mi_field = l_in[l_in.record_id.isin(keys)], "initiate_request"
    if mi is not None:
        covered = set(cov.month[cov.status != "MISSING"]) if len(cov) else set()
        g = mi.assign(confirmed=mi.match_class == "CONFIRMED", possible=mi.match_class == "POSSIBLE", distinct=mi.match_class == "DISTINCT",
                      counted=mi.status.isin(M.RULES["lct_counted_status"])).groupby(["period", "technology"]).agg(
            mcs_import_rows=("record_id", "size"), confirmed=("confirmed", "sum"), possible=("possible", "sum"),
            distinct=("distinct", "sum"), counted_status=("counted", "sum")).reset_index()
        g["unmatched_not_confirmed"] = g.mcs_import_rows - g.confirmed
        g["match_rate_confirmed"] = (g.confirmed / g.mcs_import_rows).round(4)
        g["month_covered_by_mcs_source"] = g.period.isin(covered)
        # per month (all technologies): the same rate, repeated on each technology row of that month
        mpan_months = _mcs_mpan_unusable_months(months, cov, mcs_c, lct_info.get("vintage_cutoff", ""))
        pm = g.groupby("period")[["mcs_import_rows", "unmatched_not_confirmed"]].sum()
        pm_share = (pm.unmatched_not_confirmed / pm.mcs_import_rows).round(4)
        g["month_mcs_import_rows"] = g.period.map(pm.mcs_import_rows).astype(int)
        g["month_unmatched_not_confirmed"] = g.period.map(pm.unmatched_not_confirmed).astype(int)
        g["month_unmatched_share"] = g.period.map(pm_share)
        above = g.month_covered_by_mcs_source & (g.month_unmatched_share > MCS_IMPORT_MONTH_WARN_UNMATCHED_SHARE)
        g["month_flag"] = ""
        g.loc[above, "month_flag"] = "ABOVE_MONTH_THRESHOLD"
        g.loc[above & (g.month_mcs_import_rows < MCS_IMPORT_MONTH_MIN_ROWS), "month_flag"] = "ABOVE_MONTH_THRESHOLD_BELOW_MIN_ROWS"
        g.loc[above & g.period.isin(mpan_months), "month_flag"] = "ABOVE_MONTH_THRESHOLD_PROVISIONAL_MCS_MPAN_UNUSABLE"
        put("lct_mcs_import_matching.csv", g)
        cv = g[g.month_covered_by_mcs_source]
        n, conf, poss = int(cv.mcs_import_rows.sum()), int(cv.confirmed.sum()), int(cv.possible.sum())
        share = (n - conf) / n if n else 0.0
        by_t = {t: {"rows": int(x.mcs_import_rows.sum()), "confirmed": int(x.confirmed.sum()), "possible": int(x.possible.sum()),
                    "distinct": int(x.distinct.sum())} for t, x in cv.groupby("technology")}
        flagged = g[g.month_flag != ""].drop_duplicates("period").sort_values("period")
        why = {"ABOVE_MONTH_THRESHOLD_PROVISIONAL_MCS_MPAN_UNUSABLE": "PROVISIONAL: MCS_MPAN_UNUSABLE",
               "ABOVE_MONTH_THRESHOLD_BELOW_MIN_ROWS": f"BELOW_MIN_ROWS: fewer than {MCS_IMPORT_MONTH_MIN_ROWS} rows"}
        month_rows = [{"period": r_.period, "rows": int(r_.month_mcs_import_rows), "unmatched_not_confirmed": int(r_.month_unmatched_not_confirmed),
                       "unmatched_share": float(r_.month_unmatched_share), "explained_by": why.get(r_.month_flag)}
                      for r_ in flagged.itertuples()]
        unexplained = [x for x in month_rows if not x["explained_by"]]
        # Informational for both formats since D3 (approved 2026-12-08): MCS_IMPORT rows are excluded from every policy, so an
        # unconfirmed MCS_IMPORT row no longer adds an MCS certificate copy on top of MCS. (Before: gate for the Databricks extract.)
        gate = False
        lct_info["mcs_import"] = {"source_field": MCS_IMPORT_SOURCE_FIELDS[mi_field], "aggregate_is_gate": gate,
                                  "rows_ukpn_in_candidate_months": int(g.mcs_import_rows.sum()), "rows_in_mcs_covered_months": n,
                                  "confirmed": conf, "possible": poss, "distinct": int(cv.distinct.sum()), "unmatched_not_confirmed": n - conf,
                                  "unmatched_share": round(share, 4), "match_rate_confirmed": round(conf / n, 4) if n else None,
                                  "threshold_max_unmatched_share": MCS_IMPORT_MAX_UNMATCHED_SHARE, "threshold_basis": MCS_IMPORT_THRESHOLD_BASIS,
                                  "by_technology": by_t,
                                  "month_warn_unmatched_share": MCS_IMPORT_MONTH_WARN_UNMATCHED_SHARE,
                                  "month_min_rows": MCS_IMPORT_MONTH_MIN_ROWS,
                                  "month_threshold_basis": MCS_IMPORT_MONTH_THRESHOLD_BASIS,
                                  "months_above_month_threshold": month_rows}
        agg = (f"LCT Register MCS_IMPORT rows (UKPN, valid dates) in months owned by a registered MCS source: {n:,}; CONFIRMED as MCS "
               f"{conf:,}, POSSIBLE {poss:,}, DISTINCT {n - conf - poss:,}; not confirmed {n - conf:,} = {share:.1%} "
               f"(reference {MCS_IMPORT_MAX_UNMATCHED_SHARE:.0%}{', exceeded' if share > MCS_IMPORT_MAX_UNMATCHED_SHARE else ''})")
        check("lct_mcs_import_rows_matched_reported", True,   # informational: never fails the candidate
              f"INFO: {agg}. {MCS_IMPORT_SOURCE_FIELDS[mi_field]}. Informational only: MCS_IMPORT rows are excluded from LCT additions "
              f"in every policy (D3, approved 2026-12-08), so unconfirmed rows add nothing to Policy B; the rate is a matching-quality signal")
        fmt_m = lambda xs: ", ".join(f"{x['period']} {x['unmatched_share']:.1%} of {x['rows']:,}" for x in xs)
        mpan_noted = [x for x in month_rows if (x["explained_by"] or "").startswith("PROVISIONAL")]
        small_noted = [x for x in month_rows if (x["explained_by"] or "").startswith("BELOW_MIN_ROWS")]
        detail = (f"{'WARNING' if unexplained else 'OK'}: per-month not-confirmed share of MCS_IMPORT rows (limit "
                  f"{MCS_IMPORT_MONTH_WARN_UNMATCHED_SHARE:.0%} per month, months with at least {MCS_IMPORT_MONTH_MIN_ROWS} rows; "
                  f"warning only; lct_mcs_import_matching.csv month_flag). ")
        detail += f"Above the limit, not explained: {fmt_m(unexplained)}. " if unexplained else "No unexplained month above the limit. "
        if mpan_noted:
            detail += f"Above the limit, already PROVISIONAL for unusable MCS MPANs (noted): {fmt_m(mpan_noted)}. "
        if small_noted:
            detail += f"Above the limit with fewer than {MCS_IMPORT_MONTH_MIN_ROWS} rows (noted, too few to warn): {fmt_m(small_noted)}."
        check("lct_mcs_import_rows_matched_by_month", True, detail.strip())   # WARNING level: never fails the candidate
        if unexplained:
            mi_warnings.append(f"LCT Register MCS_IMPORT rows: months above the {MCS_IMPORT_MONTH_WARN_UNMATCHED_SHARE:.0%} per-month "
                               f"not-confirmed limit (review the MCS-LCT matching for them): {fmt_m(unexplained)}")

    # ---- policies (side by side; none adopted here)
    progress("policy totals and reconciliation")
    inst = Y.installations(mcs_c, lct_c, months)
    totals = Y.policy_totals(inst)
    for lvl, df in totals.items():
        put(f"policy_totals_{lvl}.csv", df)
    for name, ok, detail in Y.reconcile(totals):
        check(name, ok, detail)
    check("utility_scale_excluded_from_small_scale", not inst[inst.utility_scale.astype(bool) & inst[list(Y.POLICIES)].any(axis=1)].shape[0],
          "no LCT solar record >= 1 MW is counted in any small-scale policy (ECR utility-scale kept separate)")
    # ---- D3 (approved 2026-12-08): MCS_IMPORT rows excluded from LCT additions in every policy (Heat Pump and Solar PV)
    lmi = inst[(inst.source == "LCT") & inst.mcs_import.fillna(False).astype(bool)]
    lmi = lmi.assign(would_b=lmi.counted_status.astype(bool) & ~lmi.utility_scale.astype(bool) & (lmi.match_class != "CONFIRMED"),
                     would_c=lmi.counted_status.astype(bool) & ~lmi.utility_scale.astype(bool) & (lmi.match_class == "DISTINCT"),
                     kw0=pd.to_numeric(lmi.kw, errors="coerce").fillna(0.0))
    gx = lmi.groupby(["period", "technology", "dno", "status", "match_class"]).agg(
        rows=("record_id", "size"), would_count_policy_b=("would_b", "sum"), would_count_policy_c=("would_c", "sum"),
        kw_known=("kw0", "sum")).reset_index()
    gx["kw_known"] = gx.kw_known.round(6)
    put("lct_mcs_import_excluded.csv", gx)
    wb = {t: int(v) for t, v in lmi.groupby("technology").would_b.sum().items()}
    lct_info["mcs_import_excluded"] = {
        "rule": "MCS_IMPORT register rows never count as LCT additions in any policy (approved by user 2026-12-08)",
        "rows_ukpn_valid_in_months": int(len(lmi)), "would_count_policy_b": wb,
        "would_count_policy_c": {t: int(v) for t, v in lmi.groupby("technology").would_c.sum().items()}}
    counted_mi = int((inst.mcs_import.fillna(False).astype(bool) & inst[list(Y.POLICIES)].any(axis=1)).sum())
    check("lct_mcs_import_excluded_from_policies", counted_mi == 0,
          f"{len(lmi):,} UKPN MCS_IMPORT register rows (valid dates, candidate months) are counted in no policy; they would have added "
          + (", ".join(f"{t} {n:,}" for t, n in sorted(wb.items())) or "none") + " to Policy B" + (f"; {counted_mi} counted" if counted_mi else ""))
    sens = l_in.assign(counted=l_in.status.isin(M.RULES["lct_counted_status"])).groupby(["period", "technology", "status", "match_class", "capacity_status"]).size().reset_index(name="lct_records")
    put("lct_status_sensitivity.csv", sens)
    put("published_comparison.csv", Y.published_comparison(totals["dno"], pd.read_csv(pub_file, low_memory=False) if os.path.exists(pub_file) else pd.DataFrame()))

    # ---- matching-window sensitivity, gap-band evidence and same-premises siblings (evidence only; nothing adopted)
    progress("matching-window sensitivity")
    # D3 ordering: re-matched without MCS_IMPORT rows (as the policy matching); the candidate's own window without them too
    inst_p = inst[~inst.mcs_import.fillna(False).astype(bool)]
    wtot, wcls = Y.window_sensitivity(mcs_f, lct[~lct_mi], months, known={M.RULES["window_days"]: (inst_p, totals)})
    for lvl, df in wtot.items():
        put(f"window_sensitivity_{lvl}.csv", df)
    put("window_sensitivity_classes.csv", wcls)
    wt = wtot["dno"].groupby(["window_days", "policy", "technology"]).installs.sum().unstack("window_days")
    ws_ = sorted(Y.SENSITIVITY_WINDOWS)
    a_same = all((wt.loc["A_MCS_ONLY"][w] == wt.loc["A_MCS_ONLY"][ws_[0]]).all() for w in ws_) if "A_MCS_ONLY" in wt.index.get_level_values(0) else True
    b_mono = all((wt.loc["B_MCS_PLUS_LCT_UNCONFIRMED"][x] >= wt.loc["B_MCS_PLUS_LCT_UNCONFIRMED"][y]).all() for x, y in zip(ws_, ws_[1:])) \
        if "B_MCS_PLUS_LCT_UNCONFIRMED" in wt.index.get_level_values(0) else True
    check("window_sensitivity_consistent", a_same and b_mono,
          f"windows {ws_}: policy A unchanged; policy B never rises as the window widens (wider window = more confirmed duplicates)")
    put("match_gap_bands.csv", Y.gap_band_evidence(mcs_f, lct))
    put("premises_siblings.csv", Y.premises_siblings(inst, lct_c, Y.RECOMMENDED["policy"]))

    # ---- local DFES openings (geography-correct) and modelled stock / capacity
    dfes_info, openings, yearly, stocks, requests = {}, {}, {}, {}, []
    pub_dno_openings = set()
    for f_ in (hp_dno, pub_file):
        if os.path.exists(f_):
            pf = pd.read_csv(f_, low_memory=False)
            if "dfes_opening_stock" in pf:
                pub_dno_openings |= set(pf.dfes_opening_stock.dropna().round(3))
    pla = pd.read_csv(pub_la, low_memory=False) if os.path.exists(pub_la) else pd.DataFrame()
    if len(pla) and not {"tech_type", "LAD22CD", "dfes_opening_stock"} <= set(pla.columns):
        pla = pd.DataFrame()
    for tech, short, measure in (("Heat Pump", "hp", "installs"), ("Solar PV", "solar", "kw")):
        path = dfes_paths.get(tech)
        if not path or not os.path.exists(path):
            check(f"{short}_dfes_available", False, f"{tech} DFES workbook not found: no local opening, no modelled stock")
            continue
        progress(f"{tech}: local DFES opening (LSOA workbook)")
        try:
            df, wsha = D.extract(path, tech, cache_dir=store.path("dfes_cache"))
        except D.DFESError as e:
            check(f"{short}_dfes_valid", False, str(e))
            continue
        dfes_info[tech] = {"path": path, "sha256": wsha, "scenario": D.DASHBOARD_SCENARIO, "opening_year": D.OPENING_YEAR,
                           "year_convention": "regulatory year: 2024 = Apr 2024 - Mar 2025 (stock at 2025-03-31)",
                           "unit": D.SPECS[tech]["unit"], "parameters": list(D.SPECS[tech]["parameters"])}
        op = D.lsoa_opening(df, tech, geo)
        put(f"{short}_opening_lsoa.csv", op)
        aggs = {lvl: D.aggregate(op, lvl) for lvl in ("la", "laep", "dno")}
        for lvl, a in aggs.items():
            put(f"{short}_opening_{lvl}.csv", a)
        s_ls = float(op.opening.dropna().sum())
        s_la, s_dno = float(aggs["la"].opening_available.fillna(0).sum()), float(aggs["dno"].opening_available.fillna(0).sum())
        laep_via = op[(op.laep != "") & (op.status == "AVAILABLE")].groupby("laep").opening.sum()
        laep_ok = ((aggs["laep"].set_index("geography").opening_available.fillna(0).reindex(laep_via.index) - laep_via).abs() < 1e-6).all()
        check(f"{short}_opening_reconciles", abs(s_ls - s_la) < 1e-6 and abs(s_ls - s_dno) < 1e-6 and laep_ok,
              f"{tech} opening: LSOA {s_ls:,.1f} = LA {s_la:,.1f} = DNO {s_dno:,.1f}; each LAEP = sum of its LSOAs")
        un = aggs["la"][aggs["la"].status != "COMPLETE"]
        dnovals = set(aggs["dno"].opening_available.dropna().round(3))
        la_eq_dno = D.broadcast_suspects(op, aggs)
        check(f"{short}_no_network_totals_as_local", la_eq_dno.empty,
              f"{tech}: no LA opening equals a DNO total; {int((op.status != 'AVAILABLE').sum())} LSOAs without DFES opening; "
              f"{int((un.status == 'PARTIAL').sum())} LAs PARTIAL, {int((un.status == 'UNAVAILABLE').sum())} UNAVAILABLE ({', '.join(un[un.status == 'UNAVAILABLE'].geography)})")
        put(f"{short}_dfes_scenarios.csv", D.scenario_table(df, tech, geo))
        if len(pla):
            pv_ = pla[pla.tech_type == tech].groupby("LAD22CD").dfes_opening_stock.first()
            cmp_ = aggs["la"][["geography", "status", "opening_available"]].assign(
                published_opening=lambda x: x.geography.map(pv_),
                published_is_dno_total=lambda x: x.published_opening.round(3).isin(pub_dno_openings | dnovals))
            put(f"{short}_opening_vs_published_la.csv", cmp_)
        stocks[tech] = Y.stock(inst, op, tech, months, measure)
        put(f"{short}_modelled_{'stock' if measure == 'installs' else 'capacity'}.csv", stocks[tech])
        openings[tech] = aggs
        ops = {y: (op if y == D.OPENING_YEAR else D.lsoa_opening(df, tech, geo, year=y)) for y in D.YEARS}
        yearly[tech] = {y: {lvl: D.aggregate(op_y, lvl) for lvl in ("la", "laep", "dno")} for y, op_y in ops.items()}
        vc = [c for c in ops[D.OPENING_YEAR].columns if c not in ("LSOA21CD", "dno", "lad22cd", "laep", "status")]
        put(f"{short}_dfes_lsoa_years.csv", pd.concat([o_[["LSOA21CD", "dno", "lad22cd", "laep", "status", *vc]].assign(year=y)
                                                       for y, o_ in ops.items()], ignore_index=True))
        # missing openings (blank-parameter / absent LSOAs) vs genuinely observed zeros, for the DFES data request
        zero = op[(op.status == "AVAILABLE") & (op.opening == 0)]
        dfes_info[tech].update(lsoas_available=int((op.status == "AVAILABLE").sum()), lsoas_available_zero=len(zero),
                               lsoas_unavailable=int((op.status != "AVAILABLE").sum()))
        miss = op[op.status != "AVAILABLE"]
        if len(miss):
            raw = df[df.LSOA21CD.isin(set(miss.LSOA21CD))]
            yc = [f"y{y}" for y in D.YEARS]
            src = raw.groupby("LSOA21CD").agg(dfes_rows=("scenario", "size"), dfes_scenarios=("scenario", lambda s: ";".join(sorted(set(s)))),
                                              dfes_parameters=("parameter", lambda s: ";".join(sorted(set(p or "(blank)" for p in s)))))
            src["dfes_max_abs_value_all_years"] = raw.groupby("LSOA21CD")[yc].apply(lambda x: float(x.abs().max().max()))
            ui = inst[inst.technology == tech]
            for _, m_ in miss.iterrows():
                c = m_.LSOA21CD
                s_ = src.loc[c] if c in src.index else None
                requests.append({"technology": tech, "LSOA21CD": c, "dno": m_.dno, "lad22cd": m_.lad22cd,
                                 "lad22nm": geo.lsoa.get(c, ("", "", ""))[2], "laep": m_.laep, "status": m_.status,
                                 "dfes_rows": int(s_.dfes_rows) if s_ is not None else 0,
                                 "dfes_scenarios": s_.dfes_scenarios if s_ is not None else "",
                                 "dfes_parameters": s_.dfes_parameters if s_ is not None else "",
                                 "dfes_max_abs_value_all_years": float(s_.dfes_max_abs_value_all_years) if s_ is not None else None,
                                 "mcs_installs_in_history": int(((ui.source == "MCS") & (ui.lsoa21cd == c)).sum()),
                                 "request": "confirm the opening (stock at 2025-03-31) and forecast values for this UKPN LSOA"})

    # ---- ECR utility-scale solar (>= 1 MW), separate from small-scale flows
    progress("ECR utility-scale solar")
    try:
        ecr_info, ecr = E.load(ecr_path, geo)
    except E.ECRError as e:
        ecr_info, ecr = {"path": ecr_path, "error": str(e)}, pd.DataFrame()
        check("ecr_valid", False, str(e))
    ecr_info["sha256"] = inputs["ecr_large_sha256"]
    if len(ecr):
        put("ecr_solar_utility_monthly.csv", E.monthly(ecr, months))
        ut = lct_c[(lct_c.capacity_status == "UTILITY_SCALE") & lct_c.period.isin(months)]
        put("lct_solar_utility_scale.csv", E.match_lct(ut, ecr)[["record_id", "period", "date", "status", "dno", "lad22cd", "postcode", "kw", "ecr_match"]])
    counted = set(inst.record_id[inst[list(Y.POLICIES)].any(axis=1)])
    ecr_mpans = set(ecr.export_mpan) - {""} if len(ecr) else set()
    hit = [x for f_ in (mcs_c, lct_c) for x in f_.record_id[f_.record_id.isin(counted) & f_.mpan.isin(ecr_mpans)]]
    big = inst[inst[list(Y.POLICIES)].any(axis=1) & (inst.technology == "Solar PV") & (inst.kw >= M.RULES["solar_utility_kw"])]
    check("no_ecr_site_in_small_scale", not hit and big.empty,
          f"no counted small-scale record (any policy) shares one of the {len(ecr_mpans)} export MPANs of the {len(ecr)} ECR solar sites, and none is "
          f">= {M.RULES['solar_utility_kw']:.0f} kW" + (f"; found {len(hit)} MPAN matches, {len(big)} records >= 1 MW" if hit or not big.empty else ""))
    periods = Y.period_flags(months, cov, mcs_c, lct_info.get("vintage_cutoff", ""), months[0])
    put("periods.csv", periods)
    if requests:
        put("dfes_opening_requests.csv", pd.DataFrame(requests))

    # ---- Solar PV G98 / G99 / UNKNOWN (notification capacity and phase; diagnostic only since 2026-12-10), separate from ECR utility scale
    progress("Solar PV G98 / G99 classification (diagnostic only since 2026-12-10)")
    gen = C.load_lct_generation(lct_path)
    routes = C.mcs_routes(store, active)
    sol = C.classify_solar(inst, routes, gen)
    sol["dfes_band"] = C.size_band(sol)
    keep = ["source", "record_id", "period", "lsoa21cd", "dno", "lad22cd", "laep", "kw", "match_class", "partner", *Y.POLICIES,
            "mcs_route", "phase", "own_ac_kw", "aggregate_ac_kw", "aggregate_complete", "ac_class", "ac_basis",
            "connection_class", "connection_basis", "connection_flags", "g98_if_notify_accepted", "dfes_band"]
    put("solar_connection_records.csv", sol[keep])
    ctot = C.class_totals(sol, Y.POLICIES, Y.LEVELS)
    for lvl, df in ctot.items():
        put(f"solar_connection_totals_{lvl}.csv", df)
    ok_c = True
    for lvl, keys in Y.LEVELS.items():
        a = ctot[lvl].groupby(["policy", "period", *keys])[["installs", "kw_known"]].sum()
        b = totals[lvl][totals[lvl].technology == "Solar PV"].groupby(["policy", "period", *keys])[["installs", "kw_known"]].sum()
        ok_c &= a.index.equals(b.index) and (a.installs == b.installs).all() and ((a.kw_known - b.kw_known).abs() < 1e-6).all()
    check("solar_connection_reconciles", ok_c, "Solar PV G98 + G99 + UNKNOWN = small-scale policy totals for every policy, month and "
          "LSOA / LA / LAEP / DNO (installs, kW); ECR utility scale is outside both")
    ms = sol[sol.source == "MCS"]
    joined = int((ms.mcs_route != "").sum())
    check("mcs_connection_route_joined", joined == len(ms), f"{joined:,} of {len(ms):,} counted MCS solar records joined to their "
          f"'Connection To Electricity' value by source row")
    dc = sol[(sol.connection_basis == "AC_THRESHOLD") & (sol.source == "MCS") & (sol.match_class != "CONFIRMED")]
    check("mcs_capacity_not_used_for_threshold", dc.empty, "diagnostic G98/G99: the thresholds are applied only to LCT notification "
          "ratings (own record or CONFIRMED partner); MCS Total Installed Capacity is never compared with them")
    val = sol[(sol.source == "MCS") & sol.ac_class.isin(["G98", "G99"])]
    ev_rows = [{"view": "route_vs_ac_evidence", "a": r, "b": c, "records": int(n)}
               for (r, c), n in val.groupby(["mcs_route", "ac_class"]).size().items()]
    for p in Y.POLICIES:
        x = sol[sol[p].astype(bool)]
        ev_rows += [{"view": f"basis|{p}", "a": c, "b": b, "records": int(n)} for (c, b), n in x.groupby(["connection_class", "connection_basis"]).size().items()]
        ev_rows += [{"view": f"flags|{p}", "a": f, "b": "", "records": int(n)} for f, n in x[x.connection_flags != ""].connection_flags.value_counts().items()]
        ev_rows += [{"view": f"dfes_band|{p}", "a": c, "b": b, "records": len(g), "kw_known": round(float(g.kw.sum()), 3),
                     "ac_kw_known": round(float(pd.to_numeric(g.own_ac_kw, errors="coerce").sum()), 3)}
                    for (c, b), g in x[x.period >= Y.STOCK_START].groupby(["connection_class", "dfes_band"])]
    put("solar_connection_evidence.csv", pd.DataFrame(ev_rows))
    put("solar_g98_dfes_comparison.csv", C.dfes_comparison(yearly.get("Solar PV", {}), sol, Y.RECOMMENDED["policy"], Y.STOCK_START))

    # ---- dashboard Solar PV series (approved by user 2026-12-10, decision 7): installations of 4 kW or less, MCS + LCT additions
    # (LCT solar records de-duplicated against MCS by MPAN in any registered month; fallback b, approved by user 2026-12-14: Policy B
    # POSSIBLE match to an MCS solar record with an unusable MPAN, one-to-one); kW; G98 / G99 above is diagnostic only
    progress("Solar PV <= 4 kW series (MCS + LCT additions, MPAN de-duplication)")
    pf = periods.assign(f_=periods["flags"].fillna("").astype(str))
    fallback = sorted(pf.period[(pf.status == "PROVISIONAL") & pf.f_.str.split(";").map(lambda f: "MCS_MPAN_UNUSABLE" in f)])
    cut = (lct_info.get("vintage_cutoff") or "") if lct_info.get("exists") else ""
    covered = [m for m in months if cut and _month_end(m) <= cut]         # same rule as publish.month_modes (heat pumps)
    mcs_mpans = C.mcs_solar_mpans(recs)
    lv = lct_c[lct_c.mpan_status == "VALID"] if "mpan_status" in lct_c else lct_c.iloc[0:0]
    mcs_u = C.mcs_unusable_solar(mcs_c, fallback)          # fallback b (approved by user 2026-12-14): MCS solar records, unusable MPAN
    sle = C.solar_le4_records(inst, dict(zip(lv.record_id, lv.mpan)), mcs_mpans, fallback, covered,
                              set(mcs_c.record_id[mcs_c.exact_duplicate.astype(bool)]), mcs_u)
    put("solar_le4_records.csv", sle[["source", "record_id", "period", "date", "status", "postcode", "lsoa21cd", "dno", "lad22cd", "laep",
                                      "kw", "size_status", "mpan", "mcs_import", "match_class", "partner", "fallback_month", "lct_dedupe",
                                      "fallback_partner", "fallback_gap_days", "fallback_kw_diff", "fallback_capacity_evidence",
                                      "solar_series", "exclusion_reason", "possible_match_unusable_mcs_mpan"]])
    fbp = C.le4_fallback_pairs(sle, mcs_u)
    put("solar_le4_fallback_pairs.csv", fbp)
    put("solar_le4_exclusions.csv", C.le4_exclusions(sle))
    stot = C.le4_totals(sle, Y.LEVELS)
    for lvl, df in stot.items():
        put(f"solar_series_totals_{lvl}.csv", df)
    sv = lambda lvl: stot[lvl].groupby(["solar_series", "period"])[["installs", "kw"]].sum()
    ok_s = all(sv(l_).index.equals(sv("dno").index) and ((sv(l_) - sv("dno")).abs() < 1e-6).all().all() for l_ in ("lsoa", "la"))
    ls_ = stot["lsoa"][stot["lsoa"].laep != ""].groupby(["solar_series", "period", "laep"]).installs.sum()
    ok_s &= ls_.sort_index().equals(stot["laep"].set_index(["solar_series", "period", "laep"]).installs.sort_index())
    check("solar_series_reconciles", ok_s, "every Solar PV <= 4 kW series: LSOA = LA = DNO (installs, kW) and each LAEP = sum of its "
          "LSOAs, every month")
    part = lambda k: stot["dno"][stot["dno"].solar_series == k].set_index(["period", "dno"])[["installs", "kw"]]
    t_, m_, l_ = part("SOLAR_TOTAL_LE4"), part("SOLAR_MCS_LE4"), part("SOLAR_LCT_ADDITIONS_LE4")
    ok_t = (set(m_.index) | set(l_.index)) == set(t_.index) and \
        ((t_ - m_.reindex(t_.index, fill_value=0) - l_.reindex(t_.index, fill_value=0)).abs() < 1e-6).all().all()
    check("solar_total_is_mcs_plus_lct_additions", ok_t, f"Solar PV <= 4 kW = MCS <= 4 kW ({int(m_.installs.sum()):,}; "
          f"{m_.kw.sum():,.1f} kW) + LCT additions <= 4 kW ({int(l_.installs.sum()):,}; {l_.kw.sum():,.1f} kW) for every month and DNO")
    cnt, rsn = sle[sle.solar_series != ""], sle.exclusion_reason.value_counts()
    n_ = lambda k: int(rsn.get(k, 0))
    check("solar_size_filter_le4", bool(((cnt.kw > 0) & (cnt.kw.round(6) <= C.LE4_KW)).all()),
          f"every counted Solar PV record has 0 < capacity <= {C.LE4_KW:g} kW; excluded above 4 kW: MCS {n_('MCS_ABOVE_4KW'):,}, LCT "
          f"{n_('LCT_ABOVE_4KW'):,}; unknown capacity: MCS {n_('MCS_CAPACITY_UNKNOWN'):,}, LCT {n_('LCT_CAPACITY_UNKNOWN'):,} (all months)")
    lc = cnt[cnt.source == "LCT"]
    shared = lc[(lc.mpan != "") & lc.mpan.isin(mcs_mpans)]
    check("solar_lct_additions_mpan_not_in_mcs", shared.empty,
          f"no counted LCT solar addition shares a valid MPAN with any UKPN MCS solar record ({len(mcs_mpans):,} MPANs, every registered "
          f"month, any size); duplicates removed by MPAN {n_('LCT_MCS_MPAN_DUPLICATE'):,}, by fallback b (POSSIBLE match to an MCS "
          f"record with an unusable MPAN) {n_('LCT_FALLBACK_POLICY_B_DUPLICATE'):,}" + (f"; {len(shared)} found" if len(shared) else ""))
    mu_ids = set(mcs_u.record_id)
    fb_ok = (fbp.lct_id.is_unique and fbp.mcs_id.is_unique and bool(fbp.mcs_id.isin(mu_ids).all())
             and bool((pd.to_numeric(fbp.date_gap_days) <= M.RULES["window_days"]).all())
             and len(fbp) == n_("LCT_FALLBACK_POLICY_B_DUPLICATE"))
    check("solar_fallback_b_one_to_one", fb_ok,
          f"fallback b (approved by user 2026-12-14): {len(fbp):,} LCT solar records removed, each paired with a different MCS solar record "
          f"with an unusable MPAN ({len(mu_ids):,} such MCS records), same postcode, <= {M.RULES['window_days']} days, no capacity conflict "
          f"({int((fbp.capacity_evidence.astype(str) != 'True').sum()):,} with unknown MCS capacity); LCT dated in fallback months "
          f"{int(fbp.lct_in_fallback_month.astype(bool).sum()):,}, outside {int((~fbp.lct_in_fallback_month.astype(bool)).sum()):,}")
    pa = int(totals["dno"][(totals["dno"].technology == "Solar PV") & (totals["dno"].policy == "A_MCS_ONLY")].installs.sum())
    ok_one = bool(((sle.solar_series != "") ^ (sle.exclusion_reason != "")).all()) and int((sle.source == "MCS").sum()) == pa
    check("solar_every_record_counted_or_excluded_once", ok_one,
          f"every Solar PV record is counted in one series or excluded with one reason; MCS records = Policy A ({pa:,})")
    ok_mi = not cnt.mcs_import.fillna(False).astype(bool).any() and bool(lc.status.isin(M.RULES["lct_counted_status"]).all())
    check("solar_mcs_import_and_non_connected_never_counted", ok_mi,
          f"no MCS_IMPORT row ({n_('LCT_MCS_IMPORT'):,} excluded) and no LCT row with a status other than Connected "
          f"({n_('LCT_STATUS_NOT_COUNTED'):,} excluded) is counted")
    pu = sle[sle.possible_match_unusable_mcs_mpan.astype(bool)]
    check("solar_fallback_months_reported", True,   # informational
          f"INFO: fallback months (MCS MPANs unusable): {', '.join(fallback) or 'none'}; counted LCT additions dated in them "
          f"{int(lc.fallback_month.astype(bool).sum()):,}; counted LCT additions whose Policy B partner is a POSSIBLE postcode match to an "
          f"MCS record with an unusable MPAN (not taken by fallback b): {len(pu):,} ({int(pu.fallback_month.astype(bool).sum()):,} in fallback months); "
          f"LCT additions in months not covered by the LCT Register vintage: {n_('LCT_MONTH_NOT_COVERED'):,}")

    def _removed(x):
        """LCT solar records removed by MPAN and by fallback b: per regulatory year x DNO, and by LCT month (in / outside fallback months)."""
        x = x[x.lct_dedupe.isin(["MCS_MPAN_DUPLICATE", "FALLBACK_POLICY_B_DUPLICATE"])]
        le4_ = x.size_status == "LE4"
        x = x.assign(fy=x.period.map(lambda p: f"{Y.regulatory_year(p)}/{str(Y.regulatory_year(p) + 1)[2:]}"), le4=le4_)
        by = lambda g: {k: int(v) for k, v in g.items()}
        return {"by_fy_dno": [{"fy": f, "dno": d_, "rule": r_, "records": int(len(g)), "records_le4": int(g.le4.sum()),
                               "kw_le4": round(float(g[g.le4].kw.sum()), 3)}
                              for (f, d_, r_), g in x.groupby(["fy", "dno", "lct_dedupe"])],
                "by_lct_month": [{"period": p_, "rule": r_, "in_fallback_month": bool(p_ in fallback), "records": int(len(g)),
                                  "records_le4": int(g.le4.sum())} for (p_, r_), g in x.groupby(["period", "lct_dedupe"])],
                "fallback_in_vs_outside_fallback_months": by(x[x.lct_dedupe == "FALLBACK_POLICY_B_DUPLICATE"].fallback_month.astype(bool)
                                                             .map({True: "in", False: "outside"}).value_counts())}

    def _summ(x):
        c_ = x[x.solar_series != ""]
        return {"counted": {k: {"installs": int((c_.solar_series == k).sum()), "kw": round(float(c_[c_.solar_series == k].kw.sum()), 3)}
                            for k in ("SOLAR_MCS_LE4", "SOLAR_LCT_ADDITIONS_LE4")},
                "excluded": {k: int(v) for k, v in x[x.exclusion_reason != ""].exclusion_reason.value_counts().sort_index().items()},
                "lct_possible_match_unusable_mcs_mpan": int(x.possible_match_unusable_mcs_mpan.astype(bool).sum())}
    solar_le4_info = {"method": C.SOLAR_METHOD_VERSION, "fallback_months": fallback, "lct_covered_through": covered[-1] if covered else None,
                      "mcs_solar_mpans": len(mcs_mpans), "mcs_unusable_mpan_records": len(mcs_u), "fallback_rule": C.FALLBACK_RULE,
                      "all_months": _summ(sle), "fy_2025_26": _summ(sle[(sle.period >= Y.STOCK_START) & (sle.period <= "2026-03")]),
                      "fy_2026_27": _summ(sle[(sle.period >= "2026-04") & (sle.period <= "2027-03")]),
                      "lct_removed": _removed(sle)}
    put("solar_series_dfes_comparison.csv", C.le4_dfes(yearly.get("Solar PV", {}), stot["dno"], Y.STOCK_START))

    # ---- staging preview of the proposed policy in dashboard terms (not published; publication needs sign-off)
    progress("recommended-policy staging preview")
    rec = Y.recommended_series(totals, stocks, openings, yearly, periods, Y.RECOMMENDED["policy"], months)
    rec = {lvl: df[df.technology == "Heat Pump"].reset_index(drop=True) for lvl, df in rec.items()}   # solar: recommended_solar_*
    for lvl, df in rec.items():
        put(f"recommended_{lvl}_monthly.csv", df)
    for lvl, df in C.le4_staging(stot, yearly.get("Solar PV", {}), periods, months, Y.STOCK_START).items():
        put(f"recommended_solar_{lvl}_monthly.csv", df)
    pb = Y.RECOMMENDED["policy"]
    for lvl, key in (("dno", "dno"), ("la", "lad22cd"), ("laep", "laep")):
        g = ctot[lvl][(ctot[lvl].policy == pb) & (ctot[lvl].period >= Y.STOCK_START)].rename(columns={key: "geography"})
        g = g.drop(columns=[k for k in Y.LEVELS[lvl] if k != key and k in g.columns]).sort_values(["connection_class", "geography", "period"])
        g["regulatory_year"] = g.period.map(Y.regulatory_year)
        for c in ("installs", "kw_known", "ac_kw_known"):
            g[f"fy_cumulative_{c}"] = g.groupby(["connection_class", "geography", "regulatory_year"])[c].cumsum().round(6)
        put(f"recommended_solar_connection_{lvl}_monthly.csv", g.reset_index(drop=True))
    rs = lambda lvl: rec[lvl].groupby(["technology", "period"])[["installs", "kw_known"]].sum()
    ok_rec = all(((rs(l_) - rs("dno")).abs() < 1e-6).all().all() for l_ in ("la",)) and \
        (rs("laep").reindex(rs("dno").index, fill_value=0) <= rs("dno") + 1e-6).all().all()
    pol = totals["dno"][(totals["dno"].policy == Y.RECOMMENDED["policy"]) & (totals["dno"].period >= Y.STOCK_START) & (totals["dno"].technology == "Heat Pump")]
    ok_tot = abs(pol.installs.sum() - rec["dno"].installs.sum()) < 1e-6
    check("recommended_series_reconciles", ok_rec and ok_tot,
          f"Heat Pump {Y.RECOMMENDED['policy']} staging series: LA = DNO, LAEP <= DNO and DNO = policy totals for every month from {Y.STOCK_START}")

    put("qa.csv", pd.DataFrame(qa))
    manifest = {"schema": SCHEMA, "candidate_id": cid, "created_at": now(), "status": "DRAFT (not publishable)",
                "technologies": list(K.CANDIDATE_TECHNOLOGIES), "months": months, "inputs": inputs, "input_fingerprint": fingerprint,
                "source_ids_in_this_workspace": {sid: sid_sha[sid] for sid in sorted(sid_sha)},
                "lct_register": lct_info, "dfes": dfes_info, "ecr": ecr_info, "policies": Y.POLICIES, "matching_rules": M.RULES,
                "warnings": [w for w in (lct_reg["warning"], *mi_warnings, *lct_date_warnings(lct_info)) if w],
                "geography_checks": geo.checks(), "files_sha256": files,
                "data_sha256": _sha_json({k: v for k, v in files.items()}),
                "qa": {"passed": sum(q["passed"] for q in qa), "total": len(qa)},
                "coverage": {"missing_months": [c for c in cov.month[cov.status == "MISSING"]] if len(cov) else [],
                             "low_volume_months": [c for c in cov.month[cov.status == "LOW_VOLUME_FLAG"]] if len(cov) else []},
                "method_sha256": method_sha256(),
                "outstanding_decisions": DECISIONS,
                "solar_series": {"method": C.SOLAR_METHOD_VERSION, "assumption": C.SERIES_ASSUMPTION, "series": C.SERIES,
                                 "le4_kw": C.LE4_KW, "exclusion_reasons": C.EXCLUSION_REASONS,
                                 "dfes_proxy": "DFES 2026 HolisticTransition <=4 kW rooftop band (reference only)", "summary": solar_le4_info},
                "recommended": Y.RECOMMENDED,
                "presentation": PRESENTATION,
                "publication": "Disabled: methodology sign-off, release protections and user approval are not yet in place."}
    manifest["seal_sha256"] = _sha_json({k: v for k, v in manifest.items() if k != "created_at"})
    with open(os.path.join(tmp, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=1, default=str)
    replace_with_retry(tmp, final)
    store.event("candidate_built", None, candidate_id=cid, months=months, data_sha256=manifest["data_sha256"])
    return manifest


def load(store, cid):
    if not cid.startswith("MCSC-") or "/" in cid or "\\" in cid or ".." in cid:
        raise ValueError("invalid candidate id")
    d = store.path("candidates", cid)
    man = json.load(open(os.path.join(d, "manifest.json"), encoding="utf-8"))
    bad = [n for n, h in man["files_sha256"].items() if sha256_file(os.path.join(d, n)) != h]
    return man, d, bad


def candidates(store):
    d = store.path("candidates")
    out = []
    for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        p = os.path.join(d, n, "manifest.json")
        if n.startswith("MCSC-") and os.path.exists(p):
            out.append(json.load(open(p, encoding="utf-8")))
    return sorted(out, key=lambda m: m["created_at"], reverse=True)

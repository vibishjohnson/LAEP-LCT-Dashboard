"""
Analyse one MCS file in a single streaming pass (CSV / XLSX / XLSM / ODS via data_manager.ingestion.readers).

Every data row is written to records.csv with its original row number and explicit statuses; nothing is dropped,
de-duplicated or zero-filled. The profile reports raw / valid / excluded counts, UKPN scope (field, counts), date and
capacity status, MPAN usability, exact duplicate rows within the file, and a proposed classification:

  MONTHLY_EXTRACT      >= 98% of dated rows in one month (and any month named in the file name agrees)
  otherwise            NEEDS_CLASSIFICATION, with the observed months (a reviewer chooses MULTI_MONTH_EXTRACT or
                       CUMULATIVE_SNAPSHOT); a file whose name and content disagree is never auto-classified.
"""
import collections
import csv
import datetime as dt
import hashlib
import os

from data_manager.ingestion import readers
from data_manager.ingestion.config import Settings

from . import contract as K

RECORD_COLUMNS = ["row", "technology_raw", "technology", "technology_detail", "date", "date_status", "period",
                  "postcode", "scope_status", "lsoa21cd", "dno", "lad22cd", "laep", "capacity_kw", "capacity_status",
                  "mpan", "mpan_status", "installation_type", "renewable_system_design", "row_sha", "duplicate_of_row",
                  "unmatched_in_ukpn_district"]
MONTHLY_SHARE = 0.98


def reader_format(path, original_name):
    """The existing sniffer; .xlsm (an XLSX container; macros are never run by openpyxl) is read as XLSX."""
    name = original_name or os.path.basename(path)
    if name.lower().endswith(".xlsm"):
        name = name[:-5] + ".xlsx"
    return readers.sniff_format(path, name)


def _heads(path, fmt, settings):
    out = {}
    for s in readers.sheet_names(path, fmt, settings):
        rows = readers.iter_rows(path, fmt, s, settings)
        head = []
        try:
            for r in rows:
                head.append(r)
                if len(head) >= K.HEADER_SEARCH_ROWS:
                    break
        finally:
            if hasattr(rows, "close"):
                rows.close()
        out[s] = head
    return out


def analyse(path, original_name, geo, out_dir, settings=None, today=None):
    """Returns the profile dict; writes <out_dir>/records.csv."""
    settings = settings or Settings()
    today = today or dt.date.today()
    fmt = reader_format(path, original_name)
    heads = _heads(path, fmt, settings)
    matches = [(s, *K.find_header(h)) for s, h in heads.items()]
    matches = [(s, i, cols) for s, i, cols in matches if i is not None]
    prof = {"format": fmt, "sheets": list(heads), "original_filename": original_name, "checks": [], "flags": []}

    def check(name, ok, detail, blocking=True):
        prof["checks"].append({"check": name, "status": "PASS" if ok else ("FAIL" if blocking else "WARN"), "detail": detail})
        return ok

    if not check("header_found", bool(matches),
                 f"MCS header in sheet {matches[0][0]!r} row {matches[0][1] + 1}" if matches else
                 f"no sheet has the MCS columns {list(K.REQUIRED)} within its first {K.HEADER_SEARCH_ROWS} rows"):
        prof["classification"] = {"kind": "INVALID", "months": [], "reasons": ["not an MCS installation file"]}
        return prof
    if len(matches) > 1:
        prof["flags"].append(f"MCS header found in {len(matches)} sheets {[m[0] for m in matches]}; the first is used")
    sheet, hidx, cols = matches[0]
    prof.update(sheet=sheet, header_row=hidx + 1, columns={k: v for k, v in cols.items()})
    missing_optional = [c for c in K.ALIASES if c not in cols]
    if missing_optional:
        prof["flags"].append(f"optional columns absent: {missing_optional}")

    os.makedirs(out_dir, exist_ok=True)
    cnt = collections.Counter
    raw_rows = blank_rows = 0
    tech_n, scope_n, date_n, mpan_n, cap_n = cnt(), cnt(), cnt(), cnt(), cnt()
    months_all, month_tech_ukpn = cnt(), cnt()
    kw_ukpn = collections.defaultdict(float)
    cap_status_tech = cnt()
    future_rows = 0
    dup_rows = 0
    first_seen = {}
    unrecognised = cnt()
    by_dno = cnt()
    possible_ukpn = cnt()
    lads = set()
    rows = readers.iter_rows(path, fmt, sheet, settings)
    rec_f = open(os.path.join(out_dir, "records.csv"), "w", newline="", encoding="utf-8")
    rec_w = csv.writer(rec_f, lineterminator="\n")
    rec_w.writerow(RECORD_COLUMNS)
    try:
        for i, r in enumerate(rows):
            if i <= hidx:
                continue
            if not r or not any(str(c).strip() for c in r):
                blank_rows += 1
                continue
            raw_rows += 1
            get = lambda c: (r[cols[c]] if c in cols and cols[c] < len(r) else "")
            row_no = i + 1
            row_sha = hashlib.sha256("\x1f".join(str(c) for c in r).encode("utf-8")).hexdigest()
            dup_of = first_seen.get(row_sha)
            if dup_of:
                dup_rows += 1
            else:
                first_seen[row_sha] = row_no
            tech, detail = K.classify_technology(get("Technology Type"))
            tech_n[tech] += 1
            if tech == "UNRECOGNISED":
                unrecognised[str(get("Technology Type")).strip()] += 1
            date, dst = K.parse_date(get("Commissioning Date"))
            period = date[:7] if date else ""
            if date and date > today.isoformat():
                dst = "FUTURE"
                future_rows += 1
            date_n[dst] += 1
            if period and dst == "VALID":
                months_all[period] += 1
            scope, pc, lsoa, dno, lad, laep = geo.locate(get("Postcode"))
            scope_n[scope] += 1
            maybe_ukpn = scope == "POSTCODE_NOT_IN_LOOKUP" and geo.possible_ukpn(pc)
            if maybe_ukpn:
                possible_ukpn[tech] += 1
            kw, cst = K.parse_capacity(get("Total Installed Capacity"))
            cap_n[cst] += 1
            cap_status_tech[(tech, cst)] += 1
            mpan, mst = K.mpan_status(get("MPAN"))
            mpan_n[mst] += 1
            if scope == "UKPN" and dst == "VALID":
                month_tech_ukpn[(period, tech)] += 1
                if kw is not None:
                    kw_ukpn[(period, tech)] += kw
                by_dno[dno] += 1
                lads.add(lad)
            yield_row = [row_no, str(get("Technology Type")).strip(), tech, detail, date or "", dst, period, pc or "", scope, lsoa, dno,
                         lad, laep, "" if kw is None else repr(kw), cst, mpan or "", mst, str(get("Installation Type")).strip(),
                         str(get("Renewable System Design")).strip(), row_sha, dup_of or "", "Y" if maybe_ukpn else ""]
            rec_w.writerow(yield_row)
    finally:
        rec_f.close()
        if hasattr(rows, "close"):
            rows.close()

    dated = sum(months_all.values())
    prof.update({
        "rows": raw_rows, "blank_rows_skipped": blank_rows, "technologies": dict(tech_n), "unrecognised_technology": dict(unrecognised),
        "date_status": dict(date_n), "scope_status": dict(scope_n), "capacity_status": dict(cap_n),
        "capacity_status_by_technology": {f"{t}|{s}": n for (t, s), n in sorted(cap_status_tech.items())},
        "mpan_status": dict(mpan_n), "exact_duplicate_rows_within_file": dup_rows, "future_dated_rows": future_rows,
        "months": dict(sorted(months_all.items())),
        "ukpn": {"field": "Postcode -> postcode_lsoa21_lookup_spatial -> LSOA to DNO (Majority Licence area)",
                 "rows": scope_n.get("UKPN", 0), "geography_incomplete": scope_n.get("UKPN_GEOGRAPHY_INCOMPLETE", 0),
                 "outside_ukpn": scope_n.get("OUTSIDE_UKPN", 0),
                 "unlocated": sum(scope_n.get(s, 0) for s in ("POSTCODE_NOT_IN_LOOKUP", "POSTCODE_INVALID", "POSTCODE_BLANK")),
                 "unmatched_in_ukpn_postcode_districts": dict(possible_ukpn),
                 "by_dno": dict(by_dno), "local_authorities": len(lads)},
        "ukpn_month_technology": {f"{p}|{t}": n for (p, t), n in sorted(month_tech_ukpn.items())},
        "ukpn_kw_month_technology": {f"{p}|{t}": round(v, 6) for (p, t), v in sorted(kw_ukpn.items())},
        "records_sha256": _file_sha(os.path.join(out_dir, "records.csv")),
    })
    check("data_rows", raw_rows > 0, f"{raw_rows:,} data rows")
    check("dates_valid", date_n.get("VALID", 0) > 0, f"{date_n.get('VALID', 0):,} valid commissioning dates; "
          f"{date_n.get('INVALID', 0)} invalid, {date_n.get('BLANK', 0)} blank, {future_rows} future-dated (kept, flagged)")
    check("technology_recognised", not unrecognised, "all Technology Type values recognised" if not unrecognised else
          f"unrecognised Technology Type values kept as UNRECOGNISED: {dict(unrecognised)}", blocking=False)
    check("capacity_values", cap_n.get("INVALID", 0) == 0, f"capacity: {dict(cap_n)} (UNKNOWN = blank, never zero)", blocking=False)
    check("ukpn_records_present", scope_n.get("UKPN", 0) > 0, f"{scope_n.get('UKPN', 0):,} UKPN records of {raw_rows:,}")
    if mpan_n.get("CORRUPTED_SCIENTIFIC"):
        prof["flags"].append(f"{mpan_n['CORRUPTED_SCIENTIFIC']:,} MPANs stored in scientific notation (unusable for matching)")
    if dup_rows:
        prof["flags"].append(f"{dup_rows:,} rows are exact copies of an earlier row in the same file (kept; not de-duplicated)")
    if possible_ukpn:
        prof["flags"].append(f"{sum(possible_ukpn.values()):,} postcodes not in the lookup lie in postcode districts that contain UKPN "
                             f"postcodes (possible UKPN records, not counted): {dict(possible_ukpn)}")
    if scope_n.get("UKPN_GEOGRAPHY_INCOMPLETE"):
        prof["flags"].append(f"{scope_n['UKPN_GEOGRAPHY_INCOMPLETE']} UKPN records without a local authority (flagged, kept)")
    prof["classification"] = propose_classification(months_all, dated, original_name)
    return prof


def _file_sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def propose_classification(months, dated, original_name):
    named = K.month_from_filename(original_name)
    reasons = []
    if not dated:
        return {"kind": "INVALID", "months": [], "named_month": named, "reasons": ["no valid commissioning dates"]}
    top, n = months.most_common(1)[0]
    share = n / dated
    ordered = sorted(months)
    if share >= MONTHLY_SHARE:
        reasons.append(f"{share:.1%} of dated rows are in {top}")
        if named and named != top:
            reasons.append(f"file name names {named} but the content is {top}: confirm before registering")
            return {"kind": "NEEDS_CLASSIFICATION", "suggested": "MONTHLY_EXTRACT", "months": [top], "named_month": named, "reasons": reasons}
        if not named:
            reasons.append("no month in the file name (content decides)")
        return {"kind": "MONTHLY_EXTRACT", "months": [top], "named_month": named, "reasons": reasons}
    reasons.append(f"dated rows span {len(ordered)} months ({ordered[0]}..{ordered[-1]}); largest month {top} holds {share:.1%}")
    reasons.append("a reviewer must choose MULTI_MONTH_EXTRACT (only these months) or CUMULATIVE_SNAPSHOT (replaces every covered month)")
    return {"kind": "NEEDS_CLASSIFICATION", "suggested": "MULTI_MONTH_EXTRACT", "months": ordered, "named_month": named, "reasons": reasons}

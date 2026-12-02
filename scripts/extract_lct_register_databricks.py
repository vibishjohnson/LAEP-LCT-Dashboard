#!/usr/bin/env python3
"""
Extract the full LCT Register from Databricks to CSV.

Source table : enterprisedata_prod_gold.lct.lct_register  (SELECT *, no filtering)
Outputs      : lct/lct_register_latest.csv                      (atomically replaced)
               lct/databricks_exports/lct_register_YYYYMMDD_HHMMSS.csv  (timestamped copy)

Both outputs contain personal data (MPANs / addresses) and are git-ignored.
`lct/LCT Register.csv` is never read or modified by this script.

Rows are streamed from the SQL warehouse in batches straight to a temp file, so
the table is never held in memory. On any error, if zero rows are returned, or if
the new row count is below 90% of the existing latest file (override: --allow-shrink),
the existing lct_register_latest.csv is left untouched and temp files are removed.
If latest cannot be replaced (e.g. open in Excel) the new data remains in the
timestamped copy and the script exits non-zero.

Authentication:
  * Default: interactive Azure AD / Databricks OAuth (U2M) in the browser.
  * Optional: a personal access token via env var DATABRICKS_TOKEN (never a CLI arg).
  Tokens are never printed or written to disk by this script.

Usage:
  python scripts/extract_lct_register_databricks.py --http-path /sql/1.0/warehouses/<id>
  (or set DATABRICKS_HTTP_PATH)
"""

import argparse
import csv
import os
import shutil
import sys
import tempfile
from collections import Counter
from datetime import date, datetime, timezone

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LCT_DIR = os.path.join(PROJECT_ROOT, "lct")

DEFAULT_HOST = "adb-9003727040148802.2.azuredatabricks.net"
TABLE = "enterprisedata_prod_gold.lct.lct_register"
LATEST_NAME = "lct_register_latest.csv"
EXPORTS_SUBDIR = "databricks_exports"
DEFAULT_BATCH_SIZE = 50_000
# Block replacing latest if the new extract has fewer than this fraction of existing rows.
SHRINK_THRESHOLD = 0.9
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S.%f"

# UKPN scope (CLAUDE.md): licence areas EPN, SPN, LPN, determined from the `dno` column.
UKPN_DNOS = {"EPN", "SPN", "LPN"}
SCOPE_FIELD = "dno"


class ExtractError(Exception):
    """Raised for user-facing failures (missing config, zero rows, ...)."""


def format_value(value):
    """CSV text for a single value; matches the existing manual export.

    None -> ''; datetime -> 'YYYY-MM-DD HH:MM:SS.ffffff' (tz-aware converted to UTC, tz
    dropped); date -> 'YYYY-MM-DD'. datetime is checked first (it subclasses date).
    """
    if value is None:
        return ""
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value.strftime(TIMESTAMP_FORMAT)
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def count_data_rows(path, chunk_size=1 << 20):
    """Cheap streamed line count minus the header (no CSV parsing). None if file absent.

    Note: quoted fields containing newlines would be over-counted (conservative for the
    shrink guard: it can only make the guard stricter, never looser).
    """
    if not os.path.exists(path):
        return None
    lines = 0
    last = b""
    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            lines += chunk.count(b"\n")
            last = chunk[-1:]
    if last and last != b"\n":
        lines += 1  # final line without trailing newline
    return max(lines - 1, 0)


def read_header(path):
    """Header row of an existing CSV, or None if the file does not exist."""
    if not os.path.exists(path):
        return None
    with open(path, newline="", encoding="utf-8-sig") as f:
        return next(csv.reader(f), [])


def report_header_diff(old_header, new_header):
    """Print added/removed columns versus the existing latest file (warning only)."""
    if old_header is None:
        print(f"  No existing {LATEST_NAME}; header comparison skipped.")
        return
    added = [c for c in new_header if c not in old_header]
    removed = [c for c in old_header if c not in new_header]
    if not added and not removed:
        same_order = list(old_header) == list(new_header)
        print(f"  Header matches existing file ({len(new_header)} columns"
              f"{'' if same_order else ', ORDER DIFFERS'}).")
        if not same_order:
            print("  WARNING: column order differs from existing file.")
        return
    print("  WARNING: header differs from existing file.")
    if added:
        print(f"    Added columns   ({len(added)}): {', '.join(added)}")
    if removed:
        print(f"    Removed columns ({len(removed)}): {', '.join(removed)}")


def report_scope(total, dno_counts, scope_col_found):
    """UKPN scope report required by CLAUDE.md. Extract itself is not filtered."""
    print("\nUKPN scope report (extract is NOT filtered; counts are informational):")
    print(f"  Total raw records        : {total:,}")
    if not scope_col_found:
        print(f"  WARNING: column '{SCOPE_FIELD}' not found - UKPN scope could not be determined.")
        return
    in_scope = sum(v for k, v in dno_counts.items() if k in UKPN_DNOS)
    print(f"  Records in UKPN scope    : {in_scope:,}")
    for dno in ("EPN", "SPN", "LPN"):
        print(f"    {dno}: {dno_counts.get(dno, 0):,}")
    print(f"  Records excluded non-UKPN: {total - in_scope:,}")
    other = {k: v for k, v in dno_counts.items() if k not in UKPN_DNOS}
    if other:
        for k, v in sorted(other.items(), key=lambda kv: -kv[1]):
            print(f"    {k!r}: {v:,}")
    print(f"  Field used               : '{SCOPE_FIELD}' column "
          f"(trimmed, upper-cased, must be one of {sorted(UKPN_DNOS)})")


def _remove_quietly(path):
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError as exc:
            print(f"  WARNING: could not remove temp file {path}: {exc}")


def stream_to_csv(cursor, out_file, batch_size):
    """Stream cursor results to an open text file. Returns (header, rows, dno_counts, found)."""
    header = [d[0] for d in cursor.description]
    lower = [h.lower() for h in header]
    dno_idx = lower.index(SCOPE_FIELD) if SCOPE_FIELD in lower else None

    writer = csv.writer(out_file, lineterminator="\n")
    writer.writerow(header)

    total = 0
    dno_counts = Counter()
    while True:
        batch = cursor.fetchmany(batch_size)
        if not batch:
            break
        for row in batch:
            writer.writerow([format_value(v) for v in row])
            if dno_idx is not None:
                dno_counts[format_value(row[dno_idx]).strip().upper()] += 1
        total += len(batch)
        print(f"  ... {total:,} rows written", flush=True)
    return header, total, dno_counts, dno_idx is not None


def run_extract(connect, host, http_path, lct_dir=LCT_DIR, batch_size=DEFAULT_BATCH_SIZE,
                limit=None, auth_type="databricks-oauth", now=None, allow_shrink=False):
    """
    Run the extract. `connect` is a callable compatible with databricks.sql.connect
    (injected so tests can mock it). Returns the path(s) written.

    With `limit`, only a timestamped sample is written; lct_register_latest.csv is untouched.
    If the new row count is below SHRINK_THRESHOLD of the existing latest file, latest is
    not replaced (the timestamped copy is still kept) unless `allow_shrink` is True.
    """
    if not http_path:
        raise ExtractError(
            "SQL warehouse HTTP path is required. Pass --http-path "
            "or set the DATABRICKS_HTTP_PATH environment variable "
            "(Databricks UI: SQL Warehouses > <warehouse> > Connection details)."
        )
    if not host:
        raise ExtractError("Databricks host is required (--host or DATABRICKS_SERVER_HOSTNAME).")
    if limit is not None and limit <= 0:
        raise ExtractError("--limit must be a positive integer.")

    exports_dir = os.path.join(lct_dir, EXPORTS_SUBDIR)
    os.makedirs(exports_dir, exist_ok=True)
    latest_path = os.path.join(lct_dir, LATEST_NAME)
    stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    suffix = f"_limit{limit}" if limit is not None else ""
    stamped_path = os.path.join(exports_dir, f"lct_register_{stamp}{suffix}.csv")

    query = f"SELECT * FROM {TABLE}" + (f" LIMIT {int(limit)}" if limit is not None else "")

    conn_kwargs = {"server_hostname": host, "http_path": http_path}
    token = os.environ.get("DATABRICKS_TOKEN")
    if token:
        conn_kwargs["access_token"] = token
        auth_desc = "personal access token from DATABRICKS_TOKEN"
    else:
        conn_kwargs["auth_type"] = auth_type
        auth_desc = f"interactive OAuth (auth_type={auth_type})"

    print(f"Host     : {host}")
    print(f"HTTP path: {http_path}")
    print(f"Auth     : {auth_desc}")
    print(f"Query    : {query}")

    tmp_path = None
    tmp_stamped = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=".lct_register_latest.", suffix=".tmp",
                                        dir=exports_dir if limit is not None else lct_dir)
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as out:
            conn = connect(**conn_kwargs)
            try:
                cursor = conn.cursor()
                try:
                    cursor.execute(query)
                    header, total, dno_counts, found = stream_to_csv(cursor, out, batch_size)
                finally:
                    cursor.close()
            finally:
                conn.close()
            out.flush()
            os.fsync(out.fileno())

        if total == 0:
            raise ExtractError(f"Query returned zero rows; {LATEST_NAME} left unchanged.")

        report_scope(total, dno_counts, found)
        print("\nHeader comparison vs existing latest file:")
        report_header_diff(read_header(latest_path), header)

        if limit is not None:
            os.replace(tmp_path, stamped_path)
            tmp_path = None
            print(f"\n--limit used: wrote sample only to {stamped_path}")
            print(f"{LATEST_NAME} NOT modified.")
            return [stamped_path]

        # Timestamped copy first (via temp in the same folder), then atomically replace latest.
        fd2, tmp_stamped = tempfile.mkstemp(prefix=".lct_register_export.", suffix=".tmp",
                                            dir=exports_dir)
        os.close(fd2)
        shutil.copyfile(tmp_path, tmp_stamped)
        os.replace(tmp_stamped, stamped_path)
        tmp_stamped = None

        existing_rows = count_data_rows(latest_path)
        if existing_rows and total < SHRINK_THRESHOLD * existing_rows:
            msg = (f"New extract has {total:,} rows, below {SHRINK_THRESHOLD:.0%} of the "
                   f"existing {LATEST_NAME} ({existing_rows:,} rows).")
            if not allow_shrink:
                raise ExtractError(
                    f"{msg} {LATEST_NAME} left unchanged. New data kept in timestamped "
                    f"copy: {stamped_path}. Re-run with --allow-shrink to replace anyway.")
            print(f"\n  WARNING: {msg} Replacing anyway (--allow-shrink).")

        try:
            os.replace(tmp_path, latest_path)
        except OSError as exc:
            raise ExtractError(
                f"Could not replace {latest_path} ({exc.__class__.__name__}: {exc}). "
                f"Is it open in Excel or another program? {LATEST_NAME} was left unchanged. "
                f"New data is in the timestamped copy: {stamped_path}") from exc
        tmp_path = None

        print(f"\nWrote {total:,} rows:")
        print(f"  {latest_path}")
        print(f"  {stamped_path}")
        return [latest_path, stamped_path]
    finally:
        _remove_quietly(tmp_path)
        _remove_quietly(tmp_stamped)


def _positive_int(text):
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid int value: {text!r}")
    if value <= 0:
        raise argparse.ArgumentTypeError(f"must be a positive integer (got {value})")
    return value


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description=f"Extract the full LCT Register ({TABLE}) from Databricks to "
                    f"lct/{LATEST_NAME} plus a timestamped copy in lct/{EXPORTS_SUBDIR}/. "
                    "Auth: interactive OAuth, or a PAT via env var DATABRICKS_TOKEN."
    )
    p.add_argument("--host", default=os.environ.get("DATABRICKS_SERVER_HOSTNAME", DEFAULT_HOST),
                   help="Workspace hostname (env DATABRICKS_SERVER_HOSTNAME; default %(default)s)")
    p.add_argument("--http-path", default=os.environ.get("DATABRICKS_HTTP_PATH"),
                   help="SQL warehouse HTTP path (env DATABRICKS_HTTP_PATH). Required.")
    p.add_argument("--auth-type", default="databricks-oauth",
                   help="Connector auth_type for interactive login (default %(default)s). "
                        "Ignored if DATABRICKS_TOKEN is set.")
    p.add_argument("--batch-size", type=_positive_int, default=DEFAULT_BATCH_SIZE,
                   help="Rows fetched per batch, > 0 (default %(default)s)")
    p.add_argument("--limit", type=_positive_int, default=None,
                   help="Test run: fetch only N rows (> 0) to a timestamped sample file; "
                        f"{LATEST_NAME} is NOT modified.")
    p.add_argument("--allow-shrink", action="store_true",
                   help=f"Replace {LATEST_NAME} even if the new extract has fewer than "
                        f"{SHRINK_THRESHOLD * 100:.0f}%% of its existing rows (blocked by default).")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    print("=" * 70)
    print("LCT Register - Databricks extract")
    print("=" * 70)
    try:
        if not args.http_path:
            # Fail before importing the connector so the message is clear.
            run_extract(None, args.host, args.http_path)
        try:
            from databricks import sql as dbsql
        except ImportError:
            raise ExtractError("databricks-sql-connector is not installed "
                               "(pip install databricks-sql-connector).")
        run_extract(dbsql.connect, args.host, args.http_path, batch_size=args.batch_size,
                    limit=args.limit, auth_type=args.auth_type,
                    allow_shrink=args.allow_shrink)
    except ExtractError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

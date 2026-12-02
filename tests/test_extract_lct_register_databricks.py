"""Tests for scripts/extract_lct_register_databricks.py using a mocked connector (no network).

All file I/O uses tmp_path; real data files under lct/ are never touched.
"""
import csv
import importlib.util
import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SPEC = importlib.util.spec_from_file_location(
    "extract_lct_register_databricks",
    os.path.join(ROOT, "scripts", "extract_lct_register_databricks.py"),
)
X = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(X)

HEADER = ["lct_register_key", "mpan", "dno", "generation_rating", "installation_date", "lct_created_date"]
ROWS = [
    (1, "1000000000001", "EPN", Decimal("6.99"), date(2025, 3, 6), datetime(2026, 5, 18, 10, 41, 25, 492883)),
    (2, "1000000000002", "SPN", None, None, None),
    (3, "1000000000003", " lpn ", 3.0, date(2025, 1, 1), None),
    (4, "1000000000004", "NPG", 1.5, date(2025, 1, 2), None),
    (5, "1000000000005", None, 2.0, date(2025, 1, 3), None),
]
FIXED_NOW = datetime(2026, 12, 1, 9, 30, 0)


class FakeCursor:
    def __init__(self, header, rows, fail_after_batches=None):
        self.description = [(h, "string", None, None, None, None, None) for h in header]
        self._rows = list(rows)
        self._fail_after = fail_after_batches
        self._batches = 0
        self.executed = None
        self.closed = False

    def execute(self, query):
        self.executed = query

    def fetchmany(self, n):
        if self._fail_after is not None and self._batches >= self._fail_after:
            raise RuntimeError("simulated connection drop")
        self._batches += 1
        out, self._rows = self._rows[:n], self._rows[n:]
        return out

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.closed = False

    def cursor(self):
        return self._cursor

    def close(self):
        self.closed = True


def make_connect(cursor, captured=None):
    def connect(**kwargs):
        if captured is not None:
            captured.update(kwargs)
        return FakeConnection(cursor)
    return connect


@pytest.fixture
def lct_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABRICKS_TOKEN", raising=False)
    d = tmp_path / "lct"
    d.mkdir()
    return d


def write_existing_latest(lct_dir):
    p = lct_dir / X.LATEST_NAME
    p.write_text("lct_register_key,mpan,dno,old_col\nX,Y,EPN,Z\n", encoding="utf-8")
    return p, p.read_bytes()


def leftover_tmp_files(lct_dir):
    return [str(p) for p in lct_dir.rglob("*.tmp")]


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.reader(f))


def test_streams_rows_to_latest_and_timestamped_copy(lct_dir, capsys):
    captured = {}
    cur = FakeCursor(HEADER, ROWS)
    paths = X.run_extract(make_connect(cur, captured), "host.example", "/sql/1.0/warehouses/abc",
                          lct_dir=str(lct_dir), batch_size=2, now=FIXED_NOW)

    latest = lct_dir / X.LATEST_NAME
    stamped = lct_dir / X.EXPORTS_SUBDIR / "lct_register_20261201_093000.csv"
    assert paths == [str(latest), str(stamped)]
    assert cur.executed == f"SELECT * FROM {X.TABLE}"
    assert captured["auth_type"] == "databricks-oauth" and "access_token" not in captured

    rows = read_csv(latest)
    assert rows[0] == HEADER
    assert len(rows) == 1 + len(ROWS)
    # Formatting matches the existing manual export (None -> '', ISO dates/timestamps)
    assert rows[1] == ["1", "1000000000001", "EPN", "6.99", "2025-03-06", "2026-05-18 10:41:25.492883"]
    assert rows[2] == ["2", "1000000000002", "SPN", "", "", ""]
    assert b"\r\n" not in latest.read_bytes()
    assert stamped.read_bytes() == latest.read_bytes()
    assert leftover_tmp_files(lct_dir) == []
    assert cur.closed


def test_scope_counts(lct_dir, capsys):
    X.run_extract(make_connect(FakeCursor(HEADER, ROWS)), "h", "/p", lct_dir=str(lct_dir),
                  batch_size=2, now=FIXED_NOW)
    out = capsys.readouterr().out
    assert "Total raw records        : 5" in out
    assert "Records in UKPN scope    : 3" in out     # EPN, SPN, ' lpn ' (trimmed/upper)
    assert "EPN: 1" in out and "SPN: 1" in out and "LPN: 1" in out
    assert "Records excluded non-UKPN: 2" in out     # NPG and blank
    assert "'NPG': 1" in out and "'': 1" in out
    # Extract itself is unfiltered
    assert len(read_csv(lct_dir / X.LATEST_NAME)) == 6


def test_header_diff_reported(lct_dir, capsys):
    write_existing_latest(lct_dir)
    X.run_extract(make_connect(FakeCursor(HEADER, ROWS)), "h", "/p", lct_dir=str(lct_dir),
                  now=FIXED_NOW)
    out = capsys.readouterr().out
    assert "WARNING: header differs" in out
    assert "generation_rating" in out and "old_col" in out


def test_zero_rows_leaves_latest_unchanged(lct_dir):
    latest, before = write_existing_latest(lct_dir)
    with pytest.raises(X.ExtractError, match="zero rows"):
        X.run_extract(make_connect(FakeCursor(HEADER, [])), "h", "/p", lct_dir=str(lct_dir),
                      now=FIXED_NOW)
    assert latest.read_bytes() == before
    assert leftover_tmp_files(lct_dir) == []
    assert list((lct_dir / X.EXPORTS_SUBDIR).iterdir()) == []


def test_mid_stream_error_leaves_latest_unchanged(lct_dir):
    latest, before = write_existing_latest(lct_dir)
    cur = FakeCursor(HEADER, ROWS, fail_after_batches=1)
    with pytest.raises(RuntimeError, match="simulated"):
        X.run_extract(make_connect(cur), "h", "/p", lct_dir=str(lct_dir), batch_size=2,
                      now=FIXED_NOW)
    assert latest.read_bytes() == before
    assert leftover_tmp_files(lct_dir) == []
    assert list((lct_dir / X.EXPORTS_SUBDIR).iterdir()) == []


def test_limit_writes_sample_only(lct_dir):
    latest, before = write_existing_latest(lct_dir)
    cur = FakeCursor(HEADER, ROWS[:2])
    paths = X.run_extract(make_connect(cur), "h", "/p", lct_dir=str(lct_dir), limit=2,
                          now=FIXED_NOW)
    assert cur.executed == f"SELECT * FROM {X.TABLE} LIMIT 2"
    assert latest.read_bytes() == before
    assert paths == [str(lct_dir / X.EXPORTS_SUBDIR / "lct_register_20261201_093000_limit2.csv")]
    assert leftover_tmp_files(lct_dir) == []


def test_token_from_env_used_and_not_printed(lct_dir, monkeypatch, capsys):
    monkeypatch.setenv("DATABRICKS_TOKEN", "dapi-SECRET-VALUE")
    captured = {}
    X.run_extract(make_connect(FakeCursor(HEADER, ROWS), captured), "h", "/p",
                  lct_dir=str(lct_dir), now=FIXED_NOW)
    assert captured["access_token"] == "dapi-SECRET-VALUE"
    assert "auth_type" not in captured
    assert "SECRET" not in capsys.readouterr().out


def test_missing_http_path_errors_clearly(lct_dir, monkeypatch, capsys):
    with pytest.raises(X.ExtractError, match="DATABRICKS_HTTP_PATH"):
        X.run_extract(make_connect(FakeCursor(HEADER, ROWS)), "h", None, lct_dir=str(lct_dir))
    # CLI path: env unset, no flag -> exit code 2 with clear stderr message, no connector import needed
    monkeypatch.delenv("DATABRICKS_HTTP_PATH", raising=False)
    assert X.main([]) == 2
    assert "--http-path" in capsys.readouterr().err


# --- F1: timestamp formatting matches existing lct_register_latest.csv -----------------

def test_datetime_formatting_zero_microseconds_and_tz_aware():
    # Zero microseconds must still carry the .ffffff fraction
    assert X.format_value(datetime(2026, 1, 2, 3, 4, 5)) == "2026-01-02 03:04:05.000000"
    # tz-aware: converted to UTC, no "+00:00" suffix
    assert X.format_value(datetime(2026, 1, 2, 3, 4, 5, 7, tzinfo=timezone.utc)) \
        == "2026-01-02 03:04:05.000007"
    bst = timezone(timedelta(hours=1))
    assert X.format_value(datetime(2026, 6, 1, 0, 30, 0, tzinfo=bst)) == "2026-05-31 23:30:00.000000"
    # date stays ISO date (datetime subclass check must not swallow it)
    assert X.format_value(date(2025, 3, 6)) == "2025-03-06"


# --- F2: shrink guard ------------------------------------------------------------------

def write_existing_latest_rows(lct_dir, n_rows):
    p = lct_dir / X.LATEST_NAME
    lines = [",".join(HEADER)] + [f"{i},M{i},EPN,1,2025-01-01," for i in range(n_rows)]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p, p.read_bytes()


def test_shrink_blocked_keeps_latest_and_timestamped_copy(lct_dir):
    latest, before = write_existing_latest_rows(lct_dir, 10)   # 5 new rows < 90% of 10
    with pytest.raises(X.ExtractError, match="--allow-shrink"):
        X.run_extract(make_connect(FakeCursor(HEADER, ROWS)), "h", "/p", lct_dir=str(lct_dir),
                      now=FIXED_NOW)
    assert latest.read_bytes() == before
    stamped = lct_dir / X.EXPORTS_SUBDIR / "lct_register_20261201_093000.csv"
    assert len(read_csv(stamped)) == 1 + len(ROWS)
    assert leftover_tmp_files(lct_dir) == []


def test_shrink_allowed_with_override(lct_dir, capsys):
    latest, _ = write_existing_latest_rows(lct_dir, 10)
    X.run_extract(make_connect(FakeCursor(HEADER, ROWS)), "h", "/p", lct_dir=str(lct_dir),
                  now=FIXED_NOW, allow_shrink=True)
    assert len(read_csv(latest)) == 1 + len(ROWS)
    assert "--allow-shrink" in capsys.readouterr().out
    assert X.parse_args(["--allow-shrink"]).allow_shrink is True


# --- F3: replace failure (e.g. latest open in Excel) -----------------------------------

def test_replace_failure_leaves_latest_unchanged(lct_dir, monkeypatch):
    latest, before = write_existing_latest(lct_dir)
    real_replace = os.replace

    def fake_replace(src, dst):
        if os.path.abspath(dst) == os.path.abspath(str(latest)):
            raise PermissionError(13, "Permission denied")
        return real_replace(src, dst)

    monkeypatch.setattr(X.os, "replace", fake_replace)
    stamped = lct_dir / X.EXPORTS_SUBDIR / "lct_register_20261201_093000.csv"
    with pytest.raises(X.ExtractError, match="left unchanged") as ei:
        X.run_extract(make_connect(FakeCursor(HEADER, ROWS)), "h", "/p", lct_dir=str(lct_dir),
                      now=FIXED_NOW)
    assert str(stamped) in str(ei.value)
    assert latest.read_bytes() == before
    assert len(read_csv(stamped)) == 1 + len(ROWS)
    assert leftover_tmp_files(lct_dir) == []


# --- F6: CLI argument validation -------------------------------------------------------

@pytest.mark.parametrize("argv", [["--batch-size", "0"], ["--batch-size", "-5"], ["--limit", "0"]])
def test_non_positive_cli_ints_rejected(argv, capsys):
    with pytest.raises(SystemExit) as ei:
        X.parse_args(argv)
    assert ei.value.code == 2
    assert "positive integer" in capsys.readouterr().err

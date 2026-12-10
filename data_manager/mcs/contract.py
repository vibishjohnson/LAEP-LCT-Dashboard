"""
MCS installation-record contract (checked against the real monthly "UKPN Data for <Month> <Year>" extracts,
CSV/XLSX/XLSM, April 2024 to December 2025).

One row per certified installation. Columns seen in the real files (names vary slightly between months):
  Commissioning Date, Postcode, Local Authority, MPAN, Total Installed Capacity, Estimated Annual Generation,
  Installation|Installer Company Name, Technology Type, End User Installation Type, Renewable System Design,
  Overall Cost, Battery ..., Installation Type, Connection To Electricity
Dates are ISO (YYYY-MM-DD, or YYYY-MM-DDT00:00:00 from Excel) or DD/MM/YYYY. Capacity is numeric kW (no unit
token in the real files); a blank capacity is UNKNOWN, never zero. Some MPANs were mangled into scientific
notation by a spreadsheet (e.g. 2.70001E+12) and cannot be used for matching.
ISO timestamps may carry fractional seconds and a trailing 'Z' (UTC), as the Databricks LCT Register export writes
lct_modified_date ('2026-11-23T09:52:13.189Z'; approved adapter fix 2026-12-07); the date is taken as written (the UTC
date). Other UTC offsets are not accepted (their calendar date would be ambiguous).
"""
import re

HEADER_SEARCH_ROWS = 40
REQUIRED = ("Commissioning Date", "Postcode", "Technology Type", "Total Installed Capacity")
ALIASES = {                       # canonical name -> accepted header spellings (case-insensitive, trimmed)
    "Commissioning Date": ("Commissioning Date",),
    "Postcode": ("Postcode",),
    "Technology Type": ("Technology Type",),
    "Total Installed Capacity": ("Total Installed Capacity",),
    "MPAN": ("MPAN",),
    "Local Authority": ("Local Authority",),
    "Installation Type": ("Installation Type",),
    "End User Installation Type": ("End User Installation Type",),
    "Renewable System Design": ("Renewable System Design",),
    "Installation Company Name": ("Installation Company Name", "Installer Company Name"),
    "Estimated Annual Generation": ("Estimated Annual Generation",),
}

# Technology Type -> (technology, detail). Only Heat Pump and Solar PV feed candidates; the rest are kept and counted.
TECHNOLOGY = {
    "air source heat pump": ("Heat Pump", "Air source"),
    "ground/water source heat pump": ("Heat Pump", "Ground/water source"),
    "exhaust air heat pump": ("Heat Pump", "Exhaust air"),
    "solar photovoltaic": ("Solar PV", "Solar PV"),
    "battery storage": ("Battery Storage", "Battery Storage"),
    "solar thermal": ("Other MCS", "Solar Thermal"),
    "solar heating": ("Other MCS", "Solar Heating"),
    "biomass": ("Other MCS", "Biomass"),
    "wind turbine": ("Other MCS", "Wind Turbine"),
}
CANDIDATE_TECHNOLOGIES = ("Heat Pump", "Solar PV")
MAX_MCS_KW = 1000.0               # MCS is a small-scale scheme; larger values are flagged, not dropped

ISO_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?Z?)?$")
UK_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?$")
POSTCODE_RE = re.compile(r"^[A-Z]{1,2}\d[A-Z\d]?\d[A-Z]{2}$")
MPAN_RE = re.compile(r"^\d{13}$")
SCI_RE = re.compile(r"^\d(?:\.\d+)?E\+\d+$", re.IGNORECASE)
CAP_RE = re.compile(r"^\s*([\d,]*\.?\d+)\s*([A-Za-z]*)\s*$")
MONTHS = {m: i for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august",
                                       "september", "october", "november", "december"), 1)}
NAME_MONTH_RE = re.compile(r"(january|february|march|april|may|june|july|august|september|october|november|december)\D{0,3}(\d{4})",
                           re.IGNORECASE)


def norm(h):
    return " ".join(str(h or "").split()).lower()


def find_header(head_rows):
    """(row index, {canonical: column index}) of the first row holding every required column, else (None, {})."""
    wanted = {c: {norm(a) for a in ALIASES[c]} for c in ALIASES}
    for i, row in enumerate(head_rows[:HEADER_SEARCH_ROWS]):
        cells = [norm(c) for c in row]
        cols = {}
        for canon, names in wanted.items():
            for j, c in enumerate(cells):
                if c in names:
                    cols[canon] = j
                    break
        if all(r in cols for r in REQUIRED):
            return i, cols
    return None, {}


def classify_technology(raw):
    t = norm(raw)
    if not t:
        return "UNRECOGNISED", ""
    if t in TECHNOLOGY:
        return TECHNOLOGY[t]
    if "heat pump" in t:
        return "Heat Pump", "Other heat pump"
    if "photovoltaic" in t or t in ("solar pv",):
        return "Solar PV", "Solar PV"
    return "UNRECOGNISED", str(raw).strip()


def parse_date(raw):
    """('YYYY-MM-DD', 'VALID') or (None, 'BLANK'|'INVALID'). Only unambiguous formats are accepted."""
    s = str(raw or "").strip()
    if not s:
        return None, "BLANK"
    m = ISO_RE.match(s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        m = UK_RE.match(s)
        if not m:
            return None, "INVALID"
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
    import datetime as dt
    try:
        dt.date(y, mo, d)
    except ValueError:
        return None, "INVALID"
    if y < 2000:
        return None, "INVALID"
    return f"{y:04d}-{mo:02d}-{d:02d}", "VALID"


def parse_capacity(raw):
    """(kW or None, status): VALID, ZERO, UNKNOWN (blank), INVALID, LARGE (> MAX_MCS_KW, value kept)."""
    s = str(raw or "").strip()
    if not s:
        return None, "UNKNOWN"
    m = CAP_RE.match(s)
    if not m:
        return None, "INVALID"
    v = float(m.group(1).replace(",", ""))
    unit = m.group(2).lower()
    if unit in ("", "kw", "kwp", "kwe"):
        kw = v
    elif unit in ("mw", "mwp", "mwe"):
        kw = v * 1000.0
    elif unit in ("w", "wp"):
        kw = v / 1000.0
    else:
        return None, "INVALID"
    if kw == 0:
        return 0.0, "ZERO"
    return kw, ("LARGE" if kw > MAX_MCS_KW else "VALID")


def norm_postcode(raw):
    s = re.sub(r"\s+", "", str(raw or "")).upper()
    if not s:
        return None, "POSTCODE_BLANK"
    return s, ("OK" if POSTCODE_RE.match(s) else "POSTCODE_INVALID")


def mpan_status(raw):
    s = str(raw or "").strip()
    if not s:
        return None, "MISSING"
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    if MPAN_RE.match(s):
        return s, "VALID"
    if SCI_RE.match(s):
        return None, "CORRUPTED_SCIENTIFIC"
    return None, "INVALID"


def month_from_filename(name):
    """'YYYY-MM' named in the file name (a hint only, compared with the content), or None."""
    m = NAME_MONTH_RE.search(name or "")
    return f"{int(m.group(2)):04d}-{MONTHS[m.group(1).lower()]:02d}" if m else None

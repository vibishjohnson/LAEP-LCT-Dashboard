"""
UKPN geography for installation records: postcode -> LSOA21CD -> DNO, LAD22CD and LAEP.

Lookups (all committed in the repository; paths overridable for tests):
  lookups/postcode_lsoa21_lookup_spatial.csv   postcode, LSOA21CD
  lookups/LSOA to DNO.csv                      LSOA21CD, LAD22CD, LAD22NM, Majority Licence area (canonical UKPN LSOAs)
  lookups/LA-LAEP lookup.csv                   ID_CODE (LAD22CD), LAEP (blank when the LA is in no LAEP)
Every record gets a status; nothing is dropped here. A UKPN record without an LA is GEOGRAPHY_INCOMPLETE (flagged);
an LA without a LAEP is legitimate (NO_LAEP) and is counted separately.
"""
import csv
import hashlib
import os

from . import contract as K

UKPN = ("EPN", "LPN", "SPN")
_CACHE = {}


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _district(pc):
    """Outward code of a normalised postcode (inward code is always the last three characters)."""
    return pc[:-3]


# Optional, approved exact-postcode supplement (built by build_ons_supplement). Used only when the file exists; adopting
# it changes the geography fingerprint, so registered sources must be re-analysed (candidate QA checks this).
SUPPLEMENT_FILE = os.path.join("lookups", "postcode_lsoa21_ons_supplement.csv")


def default_paths(root):
    p = {"postcode_lsoa": os.path.join(root, "lookups", "postcode_lsoa21_lookup_spatial.csv"),
         "lsoa_dno": os.path.join(root, "lookups", "LSOA to DNO.csv"),
         "la_laep": os.path.join(root, "lookups", "LA-LAEP lookup.csv")}
    if os.path.exists(os.path.join(root, SUPPLEMENT_FILE)):
        p["postcode_supplement"] = os.path.join(root, SUPPLEMENT_FILE)
    return p


def build_ons_supplement(ons_csv, main_lookup, out_path):
    """Exact postcode -> LSOA21 rows from an ONS PCD_OA21_LSOA21 lookup (columns pcds, lsoa21cd) for postcodes absent
    from the main lookup, England / Wales LSOAs only (live and terminated postcodes). Never overrides, never infers
    from districts or sectors. Returns {"rows": n, "skipped_in_main": n, "skipped_no_lsoa": n}."""
    have = set()
    with open(main_lookup, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            have.add("".join((row.get("postcode") or "").split()).upper())
    n = skip_main = skip_lsoa = 0
    seen = set()
    tmp = out_path + ".part"
    with open(ons_csv, newline="", encoding="utf-8-sig") as f, open(tmp, "w", newline="", encoding="utf-8") as o:
        w = csv.writer(o, lineterminator="\n")
        w.writerow(["postcode", "LSOA21CD"])
        for row in csv.DictReader(f):
            pc = "".join((row.get("pcds") or "").split()).upper()
            lsoa = (row.get("lsoa21cd") or "").strip()
            if not pc or pc in seen:
                continue
            if pc in have:
                skip_main += 1
                continue
            if not lsoa.startswith(("E01", "W01")):
                skip_lsoa += 1
                continue
            seen.add(pc)
            w.writerow([pc, lsoa])
            n += 1
    os.replace(tmp, out_path)
    return {"rows": n, "skipped_in_main": skip_main, "skipped_no_lsoa": skip_lsoa}


class Geography:
    def __init__(self, paths):
        self.paths = dict(paths)
        self.sha = {k: _sha(p) for k, p in self.paths.items()}
        self.postcode = {}
        self.postcode_conflicts = 0
        with open(self.paths["postcode_lsoa"], newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                pc = "".join((row.get("postcode") or "").split()).upper()
                lsoa = (row.get("LSOA21CD") or "").strip()
                if not pc or not lsoa:
                    continue
                prev = self.postcode.get(pc)
                if prev and prev != lsoa:
                    self.postcode_conflicts += 1          # first mapping kept; conflicts reported
                    continue
                self.postcode[pc] = lsoa
        # optional exact postcode supplement (e.g. ONS PCD_OA21 best-fit): fills postcodes absent from the main
        # lookup only; never overrides an existing mapping and never infers from districts or sectors
        self.postcode_supplemented = 0
        if self.paths.get("postcode_supplement"):
            with open(self.paths["postcode_supplement"], newline="", encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    pc = "".join((row.get("postcode") or "").split()).upper()
                    lsoa = (row.get("LSOA21CD") or "").strip()
                    if pc and lsoa and pc not in self.postcode:
                        self.postcode[pc] = lsoa
                        self.postcode_supplemented += 1
        self.lsoa = {}
        self.lsoa_dno_conflicts = 0
        with open(self.paths["lsoa_dno"], newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                code = (row.get("LSOA21CD") or "").strip()
                dno = (row.get("Majority Licence area") or "").strip()
                rec = (dno, (row.get("LAD22CD") or "").strip(), (row.get("LAD22NM") or "").strip())
                if code in self.lsoa and self.lsoa[code] != rec:
                    self.lsoa_dno_conflicts += 1
                    continue
                self.lsoa[code] = rec
        self.lad_laep, self.lad_name = {}, {}
        with open(self.paths["la_laep"], newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                lad = (row.get("ID_CODE") or "").strip()
                if lad:
                    self.lad_laep[lad] = (row.get("LAEP") or "").strip()
                    self.lad_name[lad] = (row.get("NAME") or "").strip()
        self.ukpn_lsoas = sorted(c for c, r in self.lsoa.items() if r[0] in UKPN)
        ukpn_set = set(self.ukpn_lsoas)
        # outward codes (e.g. "IP1") with at least one UKPN postcode: an unmatched postcode there may be a lost UKPN record
        self.ukpn_districts = {_district(pc) for pc, l in self.postcode.items() if l in ukpn_set}
        self.ukpn_lads = sorted({self.lsoa[c][1] for c in self.ukpn_lsoas if self.lsoa[c][1]})

    def possible_ukpn(self, pc):
        """True when an unmatched (normalised) postcode lies in a postcode district that contains UKPN postcodes."""
        return bool(pc) and _district(pc) in self.ukpn_districts

    @property
    def fingerprint(self):
        return hashlib.sha256("|".join(f"{k}={v}" for k, v in sorted(self.sha.items())).encode()).hexdigest()

    def checks(self):
        """Lookup validation (reported with every source and candidate)."""
        no_lad = [c for c in self.ukpn_lsoas if not self.lsoa[c][1]]
        lad_not_in_laep_lookup = [l for l in self.ukpn_lads if l not in self.lad_laep]
        return {"postcodes": len(self.postcode), "postcode_conflicts": self.postcode_conflicts, "ukpn_postcode_districts": len(self.ukpn_districts),
                "postcodes_from_supplement": self.postcode_supplemented,
                "ukpn_lsoas": len(self.ukpn_lsoas), "ukpn_lsoas_by_dno": {d: sum(1 for c in self.ukpn_lsoas if self.lsoa[c][0] == d) for d in UKPN},
                "lsoa_dno_conflicting_rows": self.lsoa_dno_conflicts, "ukpn_lsoas_without_lad": len(no_lad),
                "ukpn_lads": len(self.ukpn_lads), "ukpn_lads_missing_from_laep_lookup": lad_not_in_laep_lookup,
                "ukpn_lads_with_laep": sum(1 for l in self.ukpn_lads if self.lad_laep.get(l)),
                "lookup_sha256": self.sha}

    def locate(self, postcode_raw):
        """(scope_status, postcode, lsoa, dno, lad, laep). scope_status: UKPN, UKPN_GEOGRAPHY_INCOMPLETE, OUTSIDE_UKPN,
        POSTCODE_NOT_IN_LOOKUP, POSTCODE_INVALID, POSTCODE_BLANK."""
        pc, st = K.norm_postcode(postcode_raw)
        if st != "OK":
            return st, pc, "", "", "", ""
        lsoa = self.postcode.get(pc)
        if not lsoa:
            return "POSTCODE_NOT_IN_LOOKUP", pc, "", "", "", ""
        dno, lad, _ = self.lsoa.get(lsoa, ("", "", ""))
        if dno not in UKPN:
            return "OUTSIDE_UKPN", pc, lsoa, "", "", ""
        if not lad:
            return "UKPN_GEOGRAPHY_INCOMPLETE", pc, lsoa, dno, "", ""
        return "UKPN", pc, lsoa, dno, lad, self.lad_laep.get(lad, "")


def load(root=None, paths=None):
    """Cached Geography for a set of lookup files (re-read when any file changes)."""
    paths = paths or default_paths(root)
    key = tuple(sorted((k, p, os.path.getmtime(p), os.path.getsize(p)) for k, p in paths.items()))
    if key not in _CACHE:
        _CACHE.clear()
        _CACHE[key] = Geography(paths)
    return _CACHE[key]

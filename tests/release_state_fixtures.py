"""
Internally consistent C1 / SMMT release states for tests, built only in disposable environments.

Tests must not depend on a developer's personal release records (release/state is git-ignored), on the live
repository being at any particular release, or on a local SMMT database. Each state below is constructed from
committed, sealed inputs and verified as it is built (fail closed on any mismatch):

  Method A state  denv.build(..., baseline='method_a') plus the pinned pre-release dashboard.html and metadata.json
                  (release_config.PINNED_SHA256), no release records and no pin log.
  October state   the Method A state after a real Method A -> C1 promotion by c1_release.py, giving a sealed
                  OCTOBER_RELEASE_ID record created here. Its EV actuals equal the real October release bytes (the June
                  package's previous_target_sha256), which is checked.
  June state      the October state after the sealed June Option B package, promoted by c1_quarterly_release.py with
                  a DRY_RUN authorisation. The package is copied and re-bound to the synthetic October manifest:
                  only previous_manifest_sha256 changes and the package seal is recomputed; payload, candidate,
                  source set, decision record and restatement report keep their sealed hashes.

The repository's dashboard.html and metadata.json may hold the published June versions. The pre-release versions are
derived deterministically (smmt_dashboard_patch.original_dashboard; the single latest_actual_period field) and must
hash to the pinned values, otherwise the fixture raises.
"""
import json
import os
import shutil
import sqlite3
import stat
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
import sys  # noqa: E402
sys.path.insert(0, str(REPO))
from data_manager.c1_refresh import config as C, release_readiness as rr  # noqa: E402,F401  (puts the release dir on sys.path)
from data_manager import smmt_dashboard_patch as dpatch  # noqa: E402
import c1_quarterly_release as cq  # noqa: E402
import c1_release as rel  # noqa: E402
import disposable_env as denv  # noqa: E402
import release_config as cfg  # noqa: E402

OCTOBER_RELEASE_ID = 'c1-20261014-ukpn-ev'
JUNE_RELEASE_ID = 'c1-20261020-ukpn-ev-2026q2'
JUNE_CANDIDATE_ID = 'C1C-2026Q2-ce41d178-20261015T130154'
ARCHIVE_REL = f'experiments/ev_redistribution_c1/quarterly_archive/{JUNE_CANDIDATE_ID}'
ARCHIVE = REPO.joinpath(*ARCHIVE_REL.split('/'))
META_REL = f'{cfg.INTEGRATION_REL}/metadata.json'

# The verified SMMT monthly registrations (April-August 2026) behind the published nowcast, for a deterministic database.
SMMT_ENTRIES = [(11, 2026, 4, 39084, 2194, 20597, 0), (12, 2026, 5, 43931, 2085, 22167, 0), (13, 2026, 6, 63950, 3154, 26702, 0),
                (14, 2026, 7, 43106, 3994, 23359, 0), (15, 2026, 8, 28063, 2148, 9803, 0)]
# Published July-August 2026 nowcast from those entries on the June 2026 C1 baseline.
JUNE_NOWCAST_AUGUST = {'UKPN': {'BEV': 651671, 'PHEV': 335057}, 'EPN': {'BEV': 322496, 'PHEV': 160333},
                       'LPN': {'BEV': 130313, 'PHEV': 76454}, 'SPN': {'BEV': 198862, 'PHEV': 98270}}


def _sha(b):
    import hashlib
    return hashlib.sha256(b).hexdigest()


# ------------------------------------------------------------------ pinned pre-release text files
def pinned_dashboard_bytes():
    """The pinned pre-SMMT dashboard.html (51fcb61f), from the repository page whether it is pinned or patched."""
    text = (REPO / 'dashboard.html').read_bytes().decode('utf-8')
    if dpatch.dashboard_sha256(text) == dpatch.PATCHED_DASHBOARD_SHA256:
        text = dpatch.original_dashboard(text)                     # exact inverse; raises on any other version
    data = text.encode('utf-8')
    if _sha(data) != cfg.PINNED_SHA256['dashboard.html']:
        raise RuntimeError('repository dashboard.html is neither the pinned page nor its approved SMMT patch')
    return data


def patched_dashboard_text():
    """The approved SMMT-loader page (f93b0b5c), derived from the pinned page."""
    return dpatch.patched_dashboard(pinned_dashboard_bytes().decode('utf-8'))


def pinned_metadata_bytes():
    """The pinned pre-June metadata.json (latest_actual_period 2026-03)."""
    data = (REPO / META_REL).read_bytes()
    if _sha(data) != cfg.PINNED_SHA256[META_REL]:
        meta = json.loads(data)
        old, new = b'"latest_actual_period": "2026-03"', f'"latest_actual_period": "{meta.get("latest_actual_period")}"'.encode()
        if data.count(new) == 1:
            data = data.replace(new, old)
    if _sha(data) != cfg.PINNED_SHA256[META_REL]:
        raise RuntimeError('repository metadata.json does not reduce to the pinned pre-release version')
    return data


def _write(path, data):
    p = Path(path)
    if p.exists():
        os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
    p.write_bytes(data)


# ------------------------------------------------------------------ states
def build_method_a_env(dest, template=None, verify=True):
    """Pre-October starting state (Method A targets, pinned dashboard and metadata, no release state).

    verify=False skips the pin check (only for roots that are deliberately invalid, e.g. over the Windows path limit)."""
    denv.build(dest, template)
    _write(Path(dest) / 'dashboard.html', pinned_dashboard_bytes())
    _write(Path(dest).joinpath(*META_REL.split('/')), pinned_metadata_bytes())
    integ = Path(dest).joinpath(*cfg.INTEGRATION_REL.split('/'))
    for p in integ.glob('smmt_nowcast*'):            # denv copies the live integration folder; no SMMT publication pre-release
        os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
        p.unlink()
    if not verify:
        return Path(dest)
    pins = rel.effective_pins(dest)
    bad = [p for p, h in pins.items() if rel.sha256_file(rel.safe_path(dest, p)) != h]
    if bad:
        raise RuntimeError(f'Method A fixture does not match its pins: {bad}')
    return Path(dest)


def build_october_env(dest, template=None):
    """Published October C1 state with a synthetic, sealed OCTOBER_RELEASE_ID record created by c1_release.py.

    With a template (an earlier October env), large unchanged files are hard-linked and the template's release record
    is copied, which reproduces the same sealed state without promoting again."""
    if template is not None and rel.state_path(template, 'releases', OCTOBER_RELEASE_ID).exists():
        build_method_a_env(dest, template)
        for n in cfg.TARGET_NAMES:
            _write(Path(dest).joinpath(*cfg.INTEGRATION_REL.split('/'), n),
                   Path(template).joinpath(*cfg.INTEGRATION_REL.split('/'), n).read_bytes())
        shutil.copytree(Path(template).joinpath(*cfg.STATE_REL.split('/')), Path(dest).joinpath(*cfg.STATE_REL.split('/')),
                        dirs_exist_ok=True)
    else:
        build_method_a_env(dest, template)
        pf = rel.preflight(str(dest))
        if not pf['ok']:
            raise RuntimeError(f"October fixture preflight failed: {[c for c in pf['checks'] if not c['pass']]}")
        rel.promote(str(dest), OCTOBER_RELEASE_ID, rel.confirm_token('PROMOTE', OCTOBER_RELEASE_ID, pf['digest']))
    vc = cq.verify_current(str(dest))
    if not (vc['ok'] and vc['current_release']['release_id'] == OCTOBER_RELEASE_ID):
        raise RuntimeError(f'October fixture does not verify: {vc["problems"]}')
    pm = json.loads((ARCHIVE / 'package' / 'package_manifest.json').read_text(encoding='utf-8'))
    live = cq.live_hashes(str(dest))
    if any(live[n] != pm['previous_target_sha256'][n] for n in cfg.TARGET_NAMES):
        raise RuntimeError('synthetic October release does not reproduce the real October EV actuals bytes')
    return Path(dest)


def add_ev_source(env):
    """ev/df_VEH0135.csv: the October release's VEH0135 (used by the March-baseline SMMT nowcast)."""
    os.makedirs(Path(env) / 'ev', exist_ok=True)
    shutil.copyfile(REPO / 'ev' / 'df_VEH0135.csv', Path(env) / 'ev' / 'df_VEH0135.csv')


def add_archive(env):
    """The committed June 2026 C1 archive (candidate LSOA output and VEH0135 source) inside the environment."""
    dst = Path(env).joinpath(*ARCHIVE_REL.split('/'))
    if not dst.exists():
        shutil.copytree(ARCHIVE, dst)
    return dst


def rebound_june_package(env, dest):
    """Copy of the sealed June Option B package re-bound to env's (synthetic) October release manifest."""
    d = Path(dest)
    shutil.copytree(ARCHIVE / 'package', d)
    for p in d.rglob('*'):
        if p.is_file():
            os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
    pmj = json.loads((d / 'package_manifest.json').read_text(encoding='utf-8'))
    octo = rel.load_manifest(str(env), OCTOBER_RELEASE_ID)
    if pmj['previous_release_id'] != OCTOBER_RELEASE_ID or pmj['previous_target_sha256'] != {n: octo['targets'][n]['new_sha256'] for n in cfg.TARGET_NAMES}:
        raise RuntimeError('June package does not continue from the October EV actuals')
    pmj['previous_manifest_sha256'] = octo['manifest_sha256']
    pmj['seal_sha256'] = cq.candidate_seal({k: v for k, v in pmj.items() if k != 'seal_sha256'})
    (d / 'package_manifest.json').write_text(json.dumps(pmj, indent=2, sort_keys=True), encoding='utf-8')
    return d, cq.load_package(d)                                    # full re-verification of the package


def promote_june(env, work, release_id=JUNE_RELEASE_ID):
    """Promote the re-bound June package on an October env (DRY_RUN authorisation; disposable roots only)."""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    pkg, pm = rebound_june_package(env, work / f'pkg-{release_id}')
    auth = rr.write_authorisation(str(work / f'auth-{release_id}.json'), pm, release_id)
    pf = cq.preflight(str(env), str(pkg), auth, release_id)
    if not pf['ok']:
        raise RuntimeError(f"June fixture preflight failed: {[c for c in pf['checks'] if not c['pass']]}")
    m = cq.promote(str(env), str(pkg), auth, release_id, rel.confirm_token('PROMOTE', release_id, pf['digest']))
    vc = cq.verify_current(str(env))
    if not (m['status'] == 'COMPLETE' and vc['ok'] and vc['current_release']['release_id'] == release_id):
        raise RuntimeError(f'June fixture does not verify: {vc["problems"]}')
    return m


def build_june_env(dest, work, template=None, release_id=JUNE_RELEASE_ID):
    """Published June C1 state (six quarters to 2026-06) with the archive and VEH0135 the SMMT builder needs."""
    build_october_env(dest, template)
    add_ev_source(dest)
    add_archive(dest)
    promote_june(dest, work, release_id)
    return Path(dest)


def remove_env(path):
    if path and os.path.exists(path):
        rr.remove_env(str(path))


# ------------------------------------------------------------------ SMMT
def smmt_db(path, entries=SMMT_ENTRIES):
    """SQLite database with the smmt_entries table (current rows only) for SMmtCandidateBuilder(db_path=...)."""
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE smmt_entries (id INTEGER, year INTEGER, month INTEGER, bev_cars INTEGER, bev_vans INTEGER, "
                "phev_cars INTEGER, phev_vans INTEGER, entered_at TEXT, notes TEXT, is_current INTEGER)")
    con.executemany("INSERT INTO smmt_entries VALUES (?,?,?,?,?,?,?,'fixture','',1)", entries)
    con.commit()
    con.close()
    return str(path)

"""
Proposed dashboard.html presentation change for the Heat Pump / Solar PV publication (Phase 20). NOT applied to the live
page: dashboard.html is pinned by the C1 release protections, and its pin log accepts only the dashboard hashes listed in
c1_release.DASHBOARD_REPIN. Adopting this change therefore needs (1) approval of this patch, (2) a reviewed change adding
(PINNED -> PATCHED) and its reverse to DASHBOARD_REPIN, (3) LIVE_RELEASE_ENABLED for the release and (4) the re-pin.

Solar PV (the user's presentation contract):
  * the series is labelled "domestic rooftop (MCS)" with MCS array capacity in kWp (DC);
  * the Ahead/Behind status and "% of DFES target" KPI are removed: the DFES <=4 kW size band is a different population
    (and capacity basis), so it is shown only as a separately labelled reference;
  * the capacity chart no longer adds a DFES opening to MCS additions (there is no opening for the MCS domestic-assumed
    population): it shows cumulative MCS capacity added since 1 April next to the cumulative <=4 kW band uptake.
Heat Pump: caveats state what the actuals include and that Domestic / Hybrid selectors are forecast-only.

The data publication (data_manager/mcs/publish.py) fills the Solar DFES reference columns only when this page is in
place; with the current page they are left blank, so no misleading comparison can be drawn either way.
"""
import hashlib
import os

SOURCE_DASHBOARD_SHA256 = "f93b0b5c0c3efd39363a0013e0cb6f755f62fcbf295d13ffa126c799c40f6f6f"   # current effective pin
PATCHED_DASHBOARD_SHA256 = "048a260ef9fc6131fa7129981b171d9faf4f7c07a0ef7dd74e2c35fd56cc6129"   # patched_dashboard(pinned page)

HP_NOTE = (" Heat pump actuals are all MCS-certified heat pumps (domestic and commercial) plus LCT Register installations"
           " not confirmed as duplicates; Domestic / Hybrid splits apply to DFES forecasts only.")

REPLACEMENTS = [
    # Solar KPIs: no ahead/behind or percentage across different populations
    ('''                kpis.push({
                    label: 'Known Capacity Added',
                    value: (lastMonth.actual_cumulative_kw / 1000).toLocaleString(undefined, {maximumFractionDigits: 1}),
                    unit: 'MW'
                });
                kpis.push({
                    label: 'DFES FY Capacity Uptake',
                    value: lastMonth.dfes_cumulative_benchmark ? (lastMonth.dfes_cumulative_benchmark / 1000).toLocaleString(undefined, {maximumFractionDigits: 1}) : '—',
                    unit: 'MW (annual)'
                });

                const comparison = lastMonth.dfes_cumulative_benchmark ?
                    lastMonth.actual_cumulative_kw - lastMonth.dfes_cumulative_benchmark : 0;
                const pct = lastMonth.dfes_cumulative_benchmark ?
                    (100 * lastMonth.actual_cumulative_kw / lastMonth.dfes_cumulative_benchmark).toFixed(0) : '—';
                const status = comparison >= 0 ? 'ahead' : 'behind';

                kpis.push({
                    label: 'Capacity vs DFES',
                    value: comparison >= 0 ? 'Ahead' : 'Behind',
                    unit: `${pct}% of DFES target`,
                    comparison: status
                });
''',
     '''                kpis.push({
                    label: 'MCS Capacity Added',
                    value: (lastMonth.actual_cumulative_kw / 1000).toLocaleString(undefined, {maximumFractionDigits: 1}),
                    unit: 'MWp DC, financial year to date'
                });
                kpis.push({
                    label: 'DFES ≤4 kW Band (reference)',
                    value: lastMonth.dfes_cumulative_benchmark ? (lastMonth.dfes_cumulative_benchmark / 1000).toLocaleString(undefined, {maximumFractionDigits: 1}) : '—',
                    unit: 'MW, year to date; different population, not compared'
                });
                kpis.push({
                    label: 'Series',
                    value: 'Domestic rooftop',
                    unit: 'all MCS solar PV, treated as domestic (project assumption)'
                });
'''),
    # Solar monthly chart
    ("chartTitle = 'Monthly Solar PV Capacity Added';",
     "chartTitle = 'Domestic Rooftop Solar PV (MCS): Monthly Capacity Added';"),
    ("name: 'Actual capacity added',", "name: 'MCS-certified installations (domestic rooftop, kWp DC)',"),
    ("name: 'DFES implied monthly capacity uptake',",
     "name: 'DFES 2026 HT, rooftop ≤4 kW band (reference; different population)',"),
    ("yAxisTitle = 'Capacity (kW)';", "yAxisTitle = 'Capacity added (MCS kWp DC; DFES kW)';"),
    ("document.getElementById('monthlyCaveat').textContent = 'Actual capacity reflects installations with known capacity data only. "
     "DFES implied monthly capacity represents annual additions divided by 12.';",
     "document.getElementById('monthlyCaveat').textContent = 'All MCS-certified solar PV installations, treated as domestic rooftop "
     "PV for this dashboard (project assumption). Capacity is MCS array capacity (kWp, DC) for installations with a recorded "
     "capacity. The DFES 2026 Holistic Transition ≤4 kW rooftop band (annual additions / 12) is a reference for a different "
     "population and is not used to judge performance. LCT Register G98/G99 installations and utility-scale (≥1 MW) solar "
     "are reported separately.';"),
    # Solar capacity chart: no opening-based position
    ("chartTitle = 'Installed Capacity Trajectory';",
     "chartTitle = 'Domestic Rooftop Solar PV (MCS): Cumulative Capacity Added Since 1 April';"),
    ("const openingCapacity = stockData[0]?.dfes_opening_stock || 0;",
     "const openingCapacity = 0;   // no DFES opening exists for the MCS domestic-assumed population"),
    ("name: 'Actual capacity position',", "name: 'MCS cumulative capacity added (kWp DC)',"),
    ("y: stockData.map(d => d.dfes_opening_stock + d.dfes_cumulative_benchmark),",
     "y: stockData.map(d => d.dfes_cumulative_benchmark),"),
    ("name: 'DFES capacity trajectory',",
     "name: 'DFES 2026 HT ≤4 kW band, cumulative uptake (reference; different population)',"),
    ("yAxisTitle = 'Installed Capacity (kW)';", "yAxisTitle = 'Cumulative capacity added (MCS kWp DC; DFES kW)';"),
    ("caveat = 'Actual capacity position is built from opening capacity plus cumulative monthly additions. Data reflects "
     "known-capacity installations only.';",
     "caveat = 'Cumulative MCS array capacity (kWp, DC) added since 1 April. No installed-capacity position is shown because DFES "
     "has no opening for this population; the ≤4 kW band line is a reference only.';"),
    # Heat Pump caveats
    ("document.getElementById('monthlyCaveat').textContent = 'Actuals are monthly installations. DFES, Holistic Transition and "
     "Holistic Transition Basic monthly values are month-on-month changes in interpolated stock and are not rebased to actuals.';",
     "document.getElementById('monthlyCaveat').textContent = 'Actuals are monthly installations. DFES, Holistic Transition and "
     "Holistic Transition Basic monthly values are month-on-month changes in interpolated stock and are not rebased to actuals."
     + HP_NOTE + "';"),
    ("caveat = 'Actual stock is opening stock plus cumulative monthly additions. DFES, Holistic Transition and Holistic Transition "
     "Basic are independent interpolated stock trajectories and are not rebased to actuals.';",
     "caveat = 'Actual stock is opening stock plus cumulative monthly additions. DFES, Holistic Transition and Holistic Transition "
     "Basic are independent interpolated stock trajectories and are not rebased to actuals. Openings are local DFES 2026 values; "
     "areas with LSOAs lacking a DFES value are partial." + HP_NOTE + "';"),
]


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pairs(eol):
    return [(o.replace("\n", eol), n.replace("\n", eol)) for o, n in REPLACEMENTS]


def patched_dashboard(source_text):
    """The proposed page, from the current pinned page only. Raises when the source is not that page or an anchor is
    not found exactly once."""
    if sha256_text(source_text) != SOURCE_DASHBOARD_SHA256:
        raise ValueError("dashboard.html is not the current pinned page; the HP / Solar presentation patch is not applied")
    out = source_text
    for old, new in _pairs("\r\n" if "\r\n" in source_text else "\n"):
        if out.count(old) != 1:
            raise ValueError(f"patch anchor not found exactly once: {old.strip()[:80]!r}")
        out = out.replace(old, new)
    return out


def original_dashboard(patched_text):
    """Exact inverse of patched_dashboard (byte-identical pinned page)."""
    if sha256_text(patched_text) != patched_sha256_for(patched_text):
        raise ValueError("dashboard.html is not the approved patched page")
    out = patched_text
    for old, new in reversed(_pairs("\r\n" if "\r\n" in patched_text else "\n")):
        if out.count(new) != 1:
            raise ValueError(f"revert anchor not found exactly once: {new.strip()[:80]!r}")
        out = out.replace(new, old)
    if sha256_text(out) != SOURCE_DASHBOARD_SHA256:
        raise ValueError("revert did not reproduce the pinned dashboard.html")
    return out


def patched_sha256_for(_text=None, root=None):
    """SHA-256 of the proposed page (PATCHED_DASHBOARD_SHA256 once recorded, else computed from the repository page)."""
    if PATCHED_DASHBOARD_SHA256:
        return PATCHED_DASHBOARD_SHA256
    repo = root or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    with open(os.path.join(repo, "dashboard.html"), encoding="utf-8", newline="") as f:
        src = f.read()
    return sha256_text(patched_dashboard(src)) if sha256_text(src) == SOURCE_DASHBOARD_SHA256 else None


def state(root):
    """PINNED (current page), PATCHED (the proposed page) or OTHER."""
    with open(os.path.join(root, "dashboard.html"), encoding="utf-8", newline="") as f:
        text = f.read()
    h = sha256_text(text)
    if h == SOURCE_DASHBOARD_SHA256:
        return "PINNED"
    try:
        original_dashboard(text)
        return "PATCHED"
    except ValueError:
        return "OTHER"


def write_dashboard(root, action, allow_live=False):
    """apply | revert in <root>/dashboard.html (atomic). The live repository is refused unless allow_live and the
    live-release switch are both on; the C1 re-pin is a separate, approved step."""
    import sys
    import uuid
    root = os.path.abspath(root)
    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if os.path.normcase(os.path.realpath(root)) == os.path.normcase(os.path.realpath(repo)):
        sys.path.insert(0, os.path.join(repo, "experiments", "ev_redistribution_c1", "release"))
        import release_config as cfg   # noqa: E402
        if not (allow_live and cfg.LIVE_RELEASE_ENABLED):
            raise PermissionError("changing the live dashboard.html is part of an approved release (allow_live and LIVE_RELEASE_ENABLED)")
    path = os.path.join(root, "dashboard.html")
    with open(path, encoding="utf-8", newline="") as f:
        text = f.read()
    new = patched_dashboard(text) if action == "apply" else original_dashboard(text) if action == "revert" else None
    if new is None:
        raise ValueError("action must be apply or revert")
    tmp = f"{path}.{uuid.uuid4().hex[:6]}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(new)
    os.replace(tmp, path)
    return {"action": action, "old_sha256": sha256_text(text), "new_sha256": sha256_text(new)}

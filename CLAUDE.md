# LAEP LCT Dashboard — Development Guide

## ⚠️ CRITICAL SCOPE RULE

**This dashboard is for UK Power Networks only.**

Valid licence areas: **EPN, SPN, LPN only.**

Some source datasets (MCS, LCT Register, external sources) cover the entire UK. **Before comparing totals, validating deduplication, or diagnosing differences between pipelines, first confirm that EVERY dataset has been filtered to UKPN scope.**

For each data source you inspect or modify, explicitly report:
1. Total raw records
2. Records within UKPN scope (EPN, SPN, LPN)
3. Records excluded as non-UKPN
4. The field/lookup used to determine UKPN scope

**Do not compare UK-wide records against UKPN-only records.** All downstream comparisons and deduplication analysis must use UKPN-only records.

---

## Architecture

### Consumers and data lineage

| Consumer | Reads | Produced by |
|---|---|---|
| Streamlit app `app.py` | `project/output_processed/dashboard_data_dno.csv`, `dashboard_data_lsoa.csv` | Pipeline 1 (`scripts/04_all_tech_processing.py`, plus scripts 11–13) |
| Live `dashboard.html` (legacy, frozen) | `project/output_processed/dashboard_comparison_*.csv` and `project/output_processed/integration/*` (`dashboard.html:585-758,909-910`) | `dashboard_comparison_*`: historically Pipeline 2 stages 2E/2F; `integration/*`: C1 and SMMT release steps (not re-verified) |
| Data Manager review builds | sealed MCS and charger candidates, a sealed EV body-type split, live C1 EV actuals, the selected SMMT nowcast candidate (or the live nowcast files) | LCT Data Manager (`app_data_manager.py`) |
| Live site `UKPN-DSO/LCT-tracker-dashboard` (GitHub Pages) | a checked Data Manager build's `LCT_Dashboard_<date>.html` (embedded JSON metadata made publication-safe) | `data_manager/dashboard_publish.py` (pull request, merged in GitHub) |

**Live site (approved by user 2026-12-18):** the public GitHub repository `UKPN-DSO/LCT-tracker-dashboard`, served by GitHub Pages (https://ukpn-dso.github.io/LCT-tracker-dashboard/; `index.html` = latest page, `archive/LCT_Dashboard_<date>.html` per month, `CHANGELOG.md`). It is published monthly through pull requests opened by the Data Manager publish step (`data_manager/dashboard_publish.py`; "Publish to live site" on `/data-status`) from a checked build and merged by a person in GitHub; the tool never pushes to `main` (except the one-time bootstrap of the empty repository) and its working copy is `lct_sources/publish/LCT-tracker-dashboard` (git-ignored). The repository-root `dashboard.html` and `project/output_processed/**` are legacy and frozen (`data_manager/review_ev_exclusion.py:1-3`); the legacy promotion / rollback routes stay disabled. Pipeline 2 cannot be re-run on new data: stage 2D raises unless the removed-record count equals a hard-coded `11177` plus solar suppressions (`scripts/update_lct_dashboard.py:1192-1198`). Do not re-run Pipeline 2 or regenerate the legacy live files without explicit instruction.

### Pipelines

- **Pipeline 1:** `scripts/04_all_tech_processing.py` → `project/output_processed/dashboard_data_*.csv` (consumed by `app.py`).
- **Pipeline 2:** `scripts/update_lct_dashboard.py` → `output/*.csv`; its stage 2E/2F scripts historically wrote the `dashboard_comparison_*` files read by the live `dashboard.html`.

Pipeline 2 may eventually replace or feed the app, but no migration decision has been made. Do not connect it to the app or treat it as production-equivalent without explicit instruction and validation.

Scripts `11_merge_march_forecast_into_actuals.py`, `12_merge_april_forecast_into_actuals.py`, and `13_apply_cumulative_actuals.py` modify Pipeline 1 outputs to inject forecast data for future periods.

### LCT Data Manager (`python app_data_manager.py`)

- Builds write a new `review_build/dm_<timestamp>/` folder; they never change `dashboard.html`, live files, release pins, the release switch or candidates (`data_manager/review_status.py:1-3`).
- Legacy `POST /api/promote` and `POST /api/rollback` always return 403 and write nothing (`app_data_manager.py:366-374,405-413`). `LIVE_RELEASE_ENABLED = False` (`experiments/ev_redistribution_c1/release/release_config.py:14`).
- Menu (`templates/base.html:206-218`): `/data-status`, `/mcs-sources`, `/lct-register`, `/ev-chargers`, `/dft-ingest`, `/dft-sources`, `/c1-refresh`, `/smmt`, `/smmt-nowcast`; `/dft-update`, `/promotion-history`, `/rollback-options` are legacy.
- Workspaces: MCS / LCT Register / chargers under `LCT_MCS_WORKSPACE` (default `lct_sources/`, `data_manager/mcs/store.py:63`); DfT registry under `LCT_SOURCE_REGISTRY` (default `source_registry/`, `data_manager/ingestion/config.py:22`); C1 candidates and EV splits under `LCT_C1_WORKSPACE` (default `c1_candidates/`, `data_manager/c1_refresh/config.py:85`). Nothing is written under `lct/`, `project/` or `templates/`.
- **`/data-status`:** source table with Due indicators (`data_manager/review_status.py:41-49`): MCS and SMMT monthly; DfT VEH0135 quarterly; LCT Register and ZapMap 92 days; ECR 183 days. These thresholds are defaults pending user confirmation. File hashes on the page come from a cache at `lct_sources/cache/sha256_cache.json` (indicator only; the build gate always re-hashes, `review_status.py:11-17`). The same cache is used to list SMMT nowcast candidates and choose the default one; the chosen candidate is then re-checked without it.
- **Review-build gate:** `review_status.validate_selection` refuses anything that is not a sealed, intact, QA-passed, current MCS candidate and charger candidate plus a valid EV body-type split of the C1 release in force, and checks the SMMT nowcast choice (`review_status.py:817-882`). CLI: `python -m data_manager.review_build --out <folder>`; omitted ids default to the newest current candidates, the newest valid split and the newest valid SMMT nowcast candidate, and are still validated; `--smmt-candidate LIVE` uses the live nowcast files (`data_manager/review_build.py:2650-2697`).
- Procedures: `HOW_TO_UPDATE_DATA.md`, `OPERATOR_RUNBOOK.md`.
- **Publish step (approved by user 2026-12-18):** `python -m data_manager.dashboard_publish --build review_build/<folder>` (or "Publish to live site" on `/data-status`, offered only for builds whose data QA and browser test all passed) re-validates the build (page SHA-256, data QA incl. the publication-safety check, browser test, publication-safety scan and denylist on the page), pushes branch `publish/<YYYY-MM-DD>` (index.html, archive copy never overwritten, CHANGELOG line) by explicit URL and prints the pull-request link; never pushes `main` except `--bootstrap` of an empty repository. Embedded JSON copies in builds are made publication-safe at build time (`review_build.public_json`: absolute paths → file names, candidate ids / seals / method hashes removed; recorded in `build_manifest.json` "publication_sanitised").

### Sources in the Data Manager

- **MCS:** register on `/mcs-sources` → MCS candidate (Heat Pump / Solar PV).
- **LCT Register:** extracted manually from Databricks and registered on `/lct-register`; one registration feeds both the MCS and charger candidates. `data_manager/lct_register.py` adapts the PascalCase export and the lower-case Databricks extract; without a registration it falls back to `lct/LCT Register.csv` with a warning (`lct_register.py:1-12`). Currently registered: `LCT Register.csv`, vintage 2026-04-07 (`lct_sources/chargers/sources.json:3-14`). "Solar & Battery" rows are reported, not classified (`lct_register.py:18-19`).
- **ZapMap:** registered on `/ev-chargers`.
- **EV (C1):** EV totals come from DfT VEH0135 through the C1 method (`experiments/ev_redistribution_c1`, `data_manager/c1_refresh`). Flow: upload on `/dft-ingest` → "Register for C1 refresh" on the source version (`templates/dft_sources.html:53`) → run baseline reproduction on `/c1-refresh` (`templates/c1_refresh.html:35`) → generate C1 candidate.
- **EV body types:** `data_manager/ev_bodytype.py` splits C1 LSOA totals by VEH0142 LA body-type shares (method of `scripts/01_ev_processing.py`) into sealed `EVBT-*` splits under `c1_candidates/ev_bodytype/`, built on `/c1-refresh` (`ev_bodytype.py:1-40`). Review builds subtract Buses and HGV from EV actuals (`data_manager/review_ev_exclusion.py:1-27`). In review builds the EV 31 March 2025 start is the DFES value at every level (Network, LA, LAEP) and fuel; later points are the published C1 values (no offset); HT and HTB are rebased to the DFES 31 March 2025 value; a zero or missing DFES 31 March 2025 value means no DFES baseline (no 31 March 2025 point, no rebasing, no accuracy comparison, never shown as zero) (`data_manager/review_accuracy.py:12-24`, Review v1.8.1). Forecasts are unchanged. VEH0145 is not used (no reference in code).
- `scripts/01_ev_processing.py` is the legacy VEH0135 + VEH0142 script with its own redistribution; it is not app-facing.
- **ED3 sensitivity (review builds):** from `lookups/ed3_sensitivity_factors.csv` (user-supplied 2026-12-15; provenance `.provenance.json`): HP = DFES 2026 HT heat pumps + hybrids × factor per LSOA; EV = BEV cars scaled to the ED3 totals + other BEV (+ PHEV for Total), none for the PHEV view; factors may exceed 1 in 2049–2050 (user 2026-12-16). Replaced the earlier 45% / two-year-delay approximations (`data_manager/review_forecasts.py`).
- **SMMT:** `/smmt` entries → `/smmt-nowcast` candidate (sealed under `project/dft_staging/smmt_candidates/`). Dashboard updates (review builds) use the newest validated SMMT nowcast candidate: sealed, files intact, QA passed, not rejected, built from the current inputs, and with a baseline equal to the current C1 latest actual (approved by user 2026-12-17). It is selectable on `/data-status`; the "Live nowcast files" option (value `LIVE`) is an explicit choice and is never replaced by a candidate. With no valid candidate the live nowcast files are used. Buses and HGVs are excluded from the nowcast in the same way as for the live files. The live nowcast files under `project/output_processed/integration/` are not changed (`data_manager/review_status.py:687-815`, `data_manager/review_build.py:2213-2258`).
- **Deferred:** bringing ECR (large and small registers) into Solar PV and Battery Storage, and the "Solar & Battery" type. ECR large is still read by the MCS candidate as a separate utility-scale solar series (`review_status.py:507`). The SmartConnect Device report is not used (no reference in `data_manager/`).

## Critical Hardcoded Values

**Date range:** Pipeline 1 filters to Apr 2025–Mar 2026 in `scripts/04_all_tech_processing.py` lines 84 and 157. Changing this range may also require reviewing scripts 11–13 and forecast input files. Do not assume changing script 04 alone is sufficient.

**Technologies:** "Heat Pump", "Solar PV", "Battery Storage", "EV Charger" (string matching in `get_technology_type()` function). Pipeline 2 uses "EV Charging" instead of "EV Charger" — this inconsistency is documented but not standardized.

**DNO/License areas:** EPN, SPN, LPN (queried from LSOA lookup table).

**Capacity unit:** kW in Pipeline 1, MW in Pipeline 2.

**Pipeline 2 stage 2D:** `expected_total = 11177 + solar_suppressed_count` (`scripts/update_lct_dashboard.py:1192`); the stage fails on any other count.

## Data Locations

**Inputs (source data):**
- MCS monthly files: registered on `/mcs-sources` (Data Manager workspace); Pipeline 1 reads `lct/MCS/` (xlsx and csv)
- LCT Register: registered on `/lct-register` (Data Manager); fallback `lct/LCT Register.csv`. Pipeline 1 reads `lct/LCT Register.csv` (or `lct/lct_register_latest.csv` if using newer Databricks export)
- Lookups: `lookups/postcode_lsoa21_lookup_spatial.csv`, `lookups/LSOA to DNO.csv`
- Forecasts: `project/output_processed/dfes_*.csv` (pre-computed DFES projections)
- ECR large: `lct/ecr_large.csv` (manual file)

**Outputs (Pipeline 1, app-facing):**
- `project/output_processed/dashboard_data_dno.csv` (DNO-level aggregation)
- `project/output_processed/dashboard_data_lsoa.csv` (LSOA-level detail)

**Outputs read by live `dashboard.html` (frozen):**
- `project/output_processed/dashboard_comparison_{dno_monthly,lsoa,la,laep}.csv`
- `project/output_processed/integration/*`

**Generated (ignored by git):**
- `output/` (Pipeline 2 reports)
- `lct_run.log` (runtime log)
- `lct/lct_register_latest.csv` (Databricks export, externally refreshed)
- `review_build/dm_*/`, `lct_sources/`, `c1_candidates/` (Data Manager outputs and workspaces)

## Processing Logic

**Pipeline 1 deduplication:** Uses MPAN-only cross-source deduplication. An LCT Register record is removed whenever its MPAN appears in MCS, regardless of month or technology. Pipeline 2 uses MPAN + Month + Technology as the deduplication key. This difference materially affects reported totals: the two approaches differ by approximately 136k installations and 977 MW of capacity. The choice of deduplication strategy must not be changed without explicit validation.

**Technology classification:** Pattern matching in `get_technology_type()`. Unrecognized strings return None and are dropped.

**Capacity parsing:** Numeric extraction with unit conversion (MW→kW, W→kW).

**Geographic allocation:** Postcode → LSOA21CD via postcode lookup; LSOA21CD → DNO via LSOA-to-DNO lookup.

**Data Manager MCS candidate:** Policy B = MCS plus LCT Register "Connected" records not CONFIRMED as MCS duplicates (MCS preferred; POSSIBLE matches kept and counted). This is proposed for methodology sign-off (`data_manager/mcs/candidate.py:66-68`) and differs from Pipeline 1's MPAN-only rule; do not change either without explicit validation. Since 2026-12-10 (approved by user, review builds only) Policy B applies to Heat Pump only: the Data Manager Solar PV series counts installations of 4 kW or less (MCS Total Installed Capacity and LCT Generation_Rating, both kW) = MCS ≤ 4 kW + LCT Register additions ≤ 4 kW. LCT solar ≤4 kW removed if its valid MPAN has any MCS solar record; otherwise (fallback b, approved by user 2026-12-14) removed if it matches one-to-one (same postcode, ≤183 days, capacity ratio 0.5–2.0 when known) an MCS solar record with an unusable MPAN (`solar-le4-mpan/2`); fallback considers LCT records of any size (Sentinel 2026-12-14: more accurate). DFES ≤ 4 kW band reference only; G98 / G99 diagnostic only (`data_manager/mcs/connection.py`).

## Validation & Testing

Automated tests (pytest):
- `tests/` + `integration_runner/tests/`: about 558 tests, about 67 minutes (session record 2026-12-04, `HOW_TO_UPDATE_DATA.md:210`).
- `experiments/ev_redistribution_c1/tests/`: about 28 minutes (session record, not re-verified). One known stale test: `test_prerequisites.py::test_metadata_change_is_only_the_ev_vintage_artefact`.
- Run with `PYTHONDONTWRITEBYTECODE=1` and `-p no:cacheprovider`, and point `LCT_SOURCE_REGISTRY`, `LCT_MCS_WORKSPACE` and `LCT_C1_WORKSPACE` at temporary folders. Do not run suites alongside builds. In PowerShell, pandas warnings can make the exit code 1; read the summary line.

Pipeline changes still need manual validation. After running Pipeline 1, verify:
- Record counts do not drop unexpectedly (check printed output)
- Total capacity and installation counts by technology are reasonable
- No months missing (should span Apr 2025–Mar 2026)

Changes to capacity parsing, tech classification, or geographic allocation can materially change reported totals. Treat these as business-logic changes requiring validation.

## Important: Do Not Casually Merge Pipelines

Pipeline 1 and Pipeline 2 have different:
- Output schemas (column names, units, aggregation levels are incompatible)
- Deduplication logic (MPAN-only vs. MPAN+Month+Tech)
- Data sources (Pipeline 2 also ingests ECR, ZapMap, SmartConnect)

Do not attempt to "unify" or "refactor" them as part of another task. Reconnection requires schema translation and careful validation. Do not connect Pipeline 2 outputs, Data Manager candidates or review builds to the legacy repository-root `dashboard.html` without an approved release. Checked Data Manager builds reach the public site only through `data_manager/dashboard_publish.py` (approved by user 2026-12-18).

## Scripts to Ignore

Do not assume these are part of the production workflow:
- `debug_*.py`, `diagnose_*.py`, `check_*.py`, and `scripts/test_*.py` (one-off exploratory checks). This does not apply to the maintained pytest suites in `tests/`, `integration_runner/tests/` and `experiments/ev_redistribution_c1/tests/`.
- `02_lct_actuals_processing*.py` variants (experimental, superseded)
- Scripts 01, 05–10 (separate workflows for EV and forecast generation)

## Git & Large Files

- **Preserve .gitattributes and Git LFS configuration.** Do not remove or rewrite it.
- **Do not remove existing Git LFS-tracked files** unless explicitly asked.
- **Files in .gitignore must not be committed.**
- **Do not auto-commit new large data extracts.** Confirm first whether they are repository dependencies or externally refreshed source data. `lct/lct_register_latest.csv` is intentionally ignored—it is an external Databricks extract meant to be refreshed manually outside git.

## Making Changes Safely

1. **Understand before modifying:** Read the relevant source script and data assumptions first.
2. **Validation after logic changes:** Run Pipeline 1 (and scripts 11–13 if applicable), then verify totals by technology, DNO, time, and geography. Document material differences.
3. **Do not edit generated CSVs directly:** Fix the processing code instead.
4. **No unrelated cleanup:** Do not refactor or migrate architecture as a side effect of a bug fix or feature.
5. **Test the modified pipeline:** Re-run the affected scripts and confirm the app still loads and displays correctly.

## Change Control Policy

When a session receives an instruction containing words like "analyze," "inspect," "review," "validate," "compare," "investigate," or an explicit statement like "do not modify files," treat the entire task as **READ-ONLY**.

- Do not edit repository files unless the current user instruction explicitly authorizes implementation or modification.
- Do not stage changes (git add) unless explicitly asked to commit.
- Do not create commits unless explicitly asked to commit.
- Do not push to remote unless explicitly asked to push.
- Do not modify CLAUDE.md itself merely because a new rule or fact is discovered during analysis; propose the update first and wait for approval.
- If a change appears important or urgent during a read-only task, report it as a recommendation and wait for explicit authorization before proceeding.

A useful discovery during analysis is not implicit permission to modify the repository. Always confirm scope with the user first.

---

## Evidence status (updated 2026-12-07; user approved the update 2026-12-07)

- **Verified facts:** file and line references above were checked against the repository on 2026-12-07.
- **Inferred behaviour:** "live files frozen" is based on the review-build-only design, the 403 legacy routes, `LIVE_RELEASE_ENABLED = False` and the Pipeline 2 hard-coded check.
- **Unverified assumptions:** test counts and run times (session records); which steps last wrote `integration/*`.
- **Open questions:** Due thresholds (92 / 183 days); Policy B sign-off; licence for the public site repository (no LICENSE file; user to decide). The `/data-status` VEH0135 row text says "VEH0142 … no dashboard consumer" (`data_manager/review_status.py:471`); VEH0142 is now used by review builds through the EV body-type split.
- **Required validation:** re-check this file after any change to the release switch, the review-build gate or the Due rules.

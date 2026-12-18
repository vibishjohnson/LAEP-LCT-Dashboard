# How to update the data and rebuild the review dashboard

_Last reviewed: 2026-12-02 (approved documentation package item 7). Scope: UK Power Networks only (EPN, SPN, LPN)._

Everything below is done in the **LCT Data Manager** (`python app_data_manager.py`, then open http://localhost:5000). No Python
files need editing. Builds never publish: they write a new folder under `review_build\` and never change `dashboard.html`, live
files, release pins, the release switch or candidates. **Live site (approved by user 2026-12-18):** the public GitHub repository
[UKPN-DSO/LCT-tracker-dashboard](https://github.com/UKPN-DSO/LCT-tracker-dashboard), served by GitHub Pages at
https://ukpn-dso.github.io/LCT-tracker-dashboard/. It is updated monthly with a checked build, through a pull request opened by the
Data Manager's **Publish to live site** step (section 9) and merged by a person in GitHub. The repository-root `dashboard.html` is a
legacy page and stays frozen.

- The legacy **PRODUCTION HISTORY** / **ROLLBACK** pages are still in the menu, but the legacy promote and rollback actions are
  disabled: `POST /api/promote` and `POST /api/rollback` always answer **403** and write nothing (`app_data_manager.py:365-373`,
  `app_data_manager.py:404-412`).
- Changes to the legacy live files (`dashboard.html`, `project\output_processed\`) are possible only through the guarded release
  steps, with explicit approval; the release switch `LIVE_RELEASE_ENABLED` is `False`
  (`experiments/ev_redistribution_c1/release/release_config.py:14`). The public site is published separately (section 9).
- **DFT UPDATE** (`/dft-update`) is a legacy page: its upload panel now only links to DFT INGEST and SOURCE VERSIONS
  (`templates/dft_update.html:153-168`).

### What the legacy repository-root dashboard.html reads (frozen)

The live `dashboard.html` reads `project/output_processed/dashboard_comparison_*.csv` (`dashboard.html:585`, `:651`, `:698`, `:758`)
and files under `project/output_processed/integration/` (EV actuals and forecast/nowcast files, plus `hp_*` files;
`dashboard.html:810-983`). The `dashboard_comparison_*` files were produced historically by Pipeline 2 stages 2E/2F
(`scripts/stage_2f_dashboard_comparison.py:13`, `:560`). Pipeline 2 cannot be re-run on new data: stage 2D raises an error unless
the removed-record count equals a hard-coded `11177` plus solar suppressions (`scripts/update_lct_dashboard.py:1192-1198`). The live
files are therefore **frozen**; who owns a future live refresh is a deferred decision (see Open questions).

## 0. Start on DATA STATUS & REVIEW BUILD

Start every refresh on **DATA STATUS & REVIEW BUILD** (`/data-status`). For every source it shows: where to update it (link),
the file or registration in use (**REGISTERED** or **FALLBACK** with a warning), vintage, latest period, a short SHA-256, a **Due**
indicator, the candidates built from an older copy (**stale**) and candidate warnings (`templates/review_builds.html:18-31`,
`data_manager/review_status.py:368-497`). It also lists the sealed candidates (QA, intact, current or stale) and every review build
with the candidates it used.

Due indicators are reminders only, not policy (`data_manager/review_status.py:39-48`, `:171-183`):

| Source | Rule | Due when |
|---|---|---|
| MCS monthly files, SMMT | monthly | latest month is before the previous calendar month |
| DfT VEH0135 | quarterly | latest quarter is before the last completed calendar quarter |
| LCT Register, ZapMap | age | vintage more than **92** days old |
| ECR large / small | age | vintage more than **183** days old |

The 92- and 183-day thresholds are defaults **pending user confirmation**.

File hashes on this page come from a cache under the Data Manager workspace (`lct_sources\cache\sha256_cache.json` by default),
reused only when path, size and modification time are unchanged; the review-build gate always re-hashes
(`data_manager/review_status.py:10-14`, `:114-118`).

## 1. MCS monthly files (Heat Pump and Solar PV)

1. **MCS SOURCES** (`/mcs-sources`): upload one or more files (`.csv`, `.xlsx`, `.xlsm`, `.ods`; at most 40 files per upload and
   200 MB per file by default, `data_manager/mcs/web.py:24-25`) with **Upload and analyse**. Each file is stored unchanged
   (read-only, by SHA-256), profiled and checked (months, postcodes, UKPN scope, duplicates).
2. **Classify** if asked: a single-month file is recognised automatically as `MONTHLY_EXTRACT`; a file covering several months is
   `MULTI_MONTH_EXTRACT` (choose the months it should own); a cumulative export is `CUMULATIVE_SNAPSHOT`. A name and a reason are required.
3. **Register** it. A month can be owned by one source only.
   **Replacing a historical month** (revised or corrected extract): register the new file as a replacement of exactly the source that
   owns that month, with a reason (**Register as replacement**). The old source becomes SUPERSEDED (kept, never deleted) and the page
   shows the restatement (UKPN installations and kW before and after).
4. **Build the candidate** (same page, button **Generate draft candidate from registered sources**,
   `templates/mcs_sources.html:84`). The candidate combines all registered MCS months with the registered LCT Register (section 2)
   and the ECR large file (section 5), using the agreed method: Policy B = MCS plus LCT Register "Connected" records not confirmed as
   MCS duplicates (183-day match on MPAN, postcode and technology; MCS preferred; uncertain matches kept and counted) for **Heat
   Pump**. **Solar PV** (approved by user 2026-12-10, review builds only; `data_manager/mcs/connection.py`, `solar-le4-mpan/2`): only
   installations of **4 kW or less** count (MCS Total Installed Capacity and LCT Generation_Rating, both **kW**; above 4 kW or unknown
   capacity excluded and counted in `solar_le4_exclusions.csv`); Solar PV = MCS ≤ 4 kW + LCT Register additions ≤ 4 kW, where an LCT
   solar record (Connected, UKPN, valid date, not MCS_IMPORT) is a duplicate when its valid MPAN has an MCS solar record in **any**
   registered month (any date, any size), or (fallback b, approved by user 2026-12-14) when it is a postcode + date (≤ 183 days) +
   capacity (no conflict) match to an MCS solar record with an unusable MPAN, one MCS record removing at most one LCT record
   (`solar_le4_fallback_pairs.csv`). The DFES ≤ 4 kW
   rooftop band is the only Solar PV reference; G98 / G99 is diagnostic output only. Months with
   reporting lags or unusable MPANs are marked **PROVISIONAL** with the reason. The candidate is sealed (SHA-256) and runs its QA; it
   is a review candidate, not a publication.

## 2. LCT Register (one registration for MCS and EV chargers)

1. Extract the register manually from Databricks (no automated feed).
2. Upload it on **LCT REGISTER** (`/lct-register`, button **Register LCT Register**). A name ("by") is required, and a reason when
   replacing a registration (`data_manager/chargers_web.py:49-52`). Two formats are accepted and detected from the header
   (`data_manager/lct_register.py:12-14`, `:90-100`):
   - the **PascalCase** export (`Key, MPAN, MPAN_Postcode, Type, …`), read unchanged;
   - the lower-case **Databricks** extract (`lct_register_key, mpan, …, source, adls_last_merged`), mapped column by column by the
     adapter in `data_manager/lct_register.py`.
   A file matching neither is refused with the missing columns of both formats.
3. The file is stored once, read-only, by SHA-256 in the Data Manager workspace (not in `lct\`); earlier registrations stay in the
   history (`data_manager/lct_register.py:4-9`).
4. **One registration feeds both** the MCS candidate (Heat Pump / Solar PV) and the EV charger candidate
   (`data_manager/lct_register.py:168-175`, `data_manager/mcs/candidate.py:222`, `:229-234`). Rebuild **both** candidates after
   registering a new extract; the status page marks older candidates **stale**.
5. **Fallback:** without a registration, both candidates read `lct\LCT Register.csv` and carry a visible warning ("No LCT Register is
   registered in the Data Manager: using the fallback file …"), shown on `/data-status` and written into the candidate
   (`data_manager/lct_register.py:163-175`, `data_manager/mcs/candidate.py:313-314`, `:751`).

**QA on MCS_IMPORT rows.** LCT Register rows that are copies of MCS certificates (`source = MCS_IMPORT` in the Databricks extract;
`Initiate_Request = MCS_Import` in the PascalCase export) are **excluded from LCT additions in every policy** for Heat Pump and Solar PV
(D3, approved by user 2026-12-08; `lct_mcs_import_excluded.csv`, QA `lct_mcs_import_excluded_from_policies`) and are removed before
the matching used for the policies. A separate diagnostic matching pass (with them included) gives their match rate in the MCS
candidate QA, **for information only** (no longer a gate):
- aggregate share not confirmed as MCS (both formats): `lct_mcs_import_rows_matched_reported` (never fails; 5% shown as a reference);
- per month: **warning only** when a month owned by a registered MCS source has **> 10%** not confirmed and **≥ 50** MCS_IMPORT rows
  (`lct_mcs_import_rows_matched_by_month`; months already PROVISIONAL for unusable MCS MPANs are noted, not warned).

**Heat pump repeat notifications** (D2, approved by user 2026-12-08): LCT Register Heat Pump rows with the same MPAN, installation date
and rating count once, never zero (de-duplicated only among rows that would otherwise be counted - Connected, UKPN, valid date, not
MCS_IMPORT; first such row in register order kept; removed before matching; `lct_hp_repeat_notifications.csv`). Solar PV is not
de-duplicated this way (Solar PV uses the MPAN rule in section 1, approved 2026-12-10). **FY 2025/26 heat pump figures are PROVISIONAL** in review builds (D4): they may change as later MCS months confirm
LCT Register records as MCS duplicates.

**"Solar & Battery"** rows (Databricks extract only) are not a recognised technology under the existing classifier: they are
reported in the profile, not reclassified (`data_manager/lct_register.py:19-20`).

## 3. EV chargers (LCT Register and ZapMap)

**EV CHARGERS** (`/ev-chargers`):
1. The LCT Register registered in section 2 is used (the same registration; it can also be registered here as kind `lct_register`).
2. Register the new ZapMap snapshot as kind **zapmap** (`.csv`; name required, reason required when replacing; previous files are
   kept) with **Register source**.
3. **Build charger candidate.** The button refuses (409) unless **both** an LCT Register and a ZapMap snapshot are registered
   (`data_manager/chargers_web.py:79-84`). If ZapMap is not registered, `/data-status` shows a FALLBACK warning for `lct\zapmap.csv`.

Domestic charger notifications (Connected, repeat notifications counted once) and public charging (ZapMap devices / connectors by
first-listing month) are kept separate. Months after the ZapMap snapshot are blank, never zero.

### 3a. ZapMap: automated monthly SFTP download (approved by user 2026-12-16)

ZapMap publishes `monitor_locations_v1/<YYYY>/<MM>/monitor_locations_v1_<YYYY>_<MM>_*.csv` on `sftp.zapmap.com` (user `ukpn`) on the
2nd working day of each month. `data_manager/zapmap_sftp.py` downloads and registers it; step 2 above (manual upload) still works.

**One-time setup** (in the project folder):
1. `python -m data_manager.zapmap_sftp set-password` — type the SFTP password at the hidden prompt (twice). It is stored in Windows
   Credential Manager (service `lct-zapmap-sftp`, user `ukpn`), never in a file. Key-based login instead (preferred, ask the ZapMap
   account manager): put the private key **outside the project folder** and set the user environment variable
   `setx LCT_ZAPMAP_SFTP_KEY "C:\Users\<you>\.ssh\zapmap_ukpn"` (an encrypted key's passphrase: `set-password --key-passphrase`).
2. `python -m data_manager.zapmap_sftp test-connection` — checks the server's pinned host key
   (RSA `SHA256:+ltlJ9OBsbDG5+9AYUD/yAC5zI4WfI5OtDSphDyUVf4`), logs in and lists the newest month. `--no-auth` checks only the
   handshake and host key.
3. `powershell -ExecutionPolicy Bypass -File scripts\schedule_zapmap_sftp.ps1` — a Task Scheduler task "LCT ZapMap SFTP download"
   runs `fetch` every weekday at 08:00, as you, only when you are logged on (no Windows password stored). Remove it with
   `-Unschedule`. A custom workspace: `-Workspace <folder>`.

**What `fetch` does** (`python -m data_manager.zapmap_sftp fetch [--month YYYY-MM]`; default the newest month on the server):
- Downloads to `<LCT_MCS_WORKSPACE or lct_sources>\zapmap_sftp\<YYYY-MM>\parts\` (temporary file, atomic rename, read-only, never
  overwritten; the folder is git-ignored). Several parts are joined into one `..._combined.csv` with one header.
- Skips the month when the same SHA-256 is already registered (ALREADY_REGISTERED; nothing downloaded again).
- Checks the columns the charger candidate needs (`data_manager/chargers.py` `ZAPMAP_REQUIRED`). Any missing → **SCHEMA_MISMATCH**,
  not registered; the column comparison is in `<month>\schema_check.json`. No column mapping is invented.
- Profiles the file: UKPN scope (EPN / SPN / LPN / excluded, `postal_code` → postcode lookup → LSOA21 → licence area) and the row
  change against the current registration (warning above ±20%).
- Registers it exactly like the `/ev-chargers` upload (kind `zapmap`), name "ZapMap monitor locations <YYYY-MM> (SFTP)", reason
  "Automated monthly SFTP download"; the previous registration stays in the history. **No candidate is built**: build the charger
  candidate on `/ev-chargers` when ready.
- Appends one line to `<workspace>\zapmap_sftp\runs.jsonl`: time, month, files, SHA-256, rows, status (OK / ALREADY_REGISTERED /
  NOT_YET_AVAILABLE / SCHEMA_MISMATCH / AUTH_FAILED / HOSTKEY_MISMATCH / ERROR), message (no secrets).
  `python -m data_manager.zapmap_sftp status` shows the recent runs.

`/data-status` (ZapMap row) shows the last automated run and the next expected release: data month M from the **3rd weekday
(Mon–Fri) of month M+1**. UK bank holidays are not considered, so after a bank holiday the file may arrive a weekday later.
NOT_YET_AVAILABLE means the newest month on the server is registered and that date has passed; ALREADY_REGISTERED means up to date.
A SCHEMA_MISMATCH / AUTH_FAILED / HOSTKEY_MISMATCH / ERROR run is shown as a warning. Recovery: `OPERATOR_RUNBOOK.md` (Troubleshooting).

**Security:** ZapMap data is licensed: it stays in the workspace and is never committed or uploaded. Never share or write down the
SFTP credentials (not in chat, e-mail, files or command lines); prefer key-based authentication; rotate the password with ZapMap
periodically and after any suspected disclosure, then run `set-password` again.

**Domestic chargers with a blank property type** (D1, approved by user 2026-12-08; `data_manager/chargers.py`, `evcc-method/2`): a
Connected charger whose Property_Type is blank counts as domestic when its rating (Import_Rating, kW) is 7.6 kW or less or unknown,
otherwise as non-domestic. "Domestic" and "Non Domestic" are used as recorded; other values such as "Unknown" stay non-domestic / unknown.
The candidate reports counts per route (`private_domestic_routes.csv`, manifest `domestic_classification`) and warns (QA
`property_type_blank_share`, never failing) when more than 10% of counted UKPN Connected chargers have a blank Property_Type.

## 4. EV vehicles (C1 actuals and SMMT nowcast)

These follow their own guarded release workflow and are **never** changed by a review build, which always uses the current live
release files (`templates/review_builds.html:55-56`). After an approved C1 or SMMT release, the next review build picks it up
automatically. The status page flags a nowcast whose baseline is not the latest C1 actual as stale. **Review builds only** (approved
2026-12-03) show EV actuals and the SMMT nowcast **without buses and HGVs** (section 6); the live dashboard and live files are unchanged.

### 4a. DfT VEH0135 → C1 actuals (quarterly)

1. **DFT INGEST** (`/dft-ingest`): upload the DfT file. It is streamed to staging, identified from its content and validated; then
   save it to staging (**Save <dataset> <quarter> to staging**). The streamed upload has its own limit, 1024 MB by default
   (`LCT_INGEST_MAX_UPLOAD_MB`, `data_manager/ingestion/config.py:28`).
   **Scripted uploads** (e.g. through the `/api/ingest` endpoints): keep the Data Manager process running until the job reaches
   READY, FAILED, REJECTED or STAGED (`data_manager/ingestion/registry.py:92`). A restart interrupts any job still processing; it is
   then marked "processing interrupted (application restarted); use Retry" — press **Retry** for it (`registry.py:234-246`).
2. On **SOURCE VERSIONS** (`/dft-sources`) or the version page, click **Register for C1 refresh** (shown for staged VEH0135 CSV
   versions; `templates/dft_sources.html:53`, `templates/dft_version.html:37`).
3. **C1 REFRESH** (`/c1-refresh`): **Run baseline reproduction** of the live release (candidates cannot be generated until it passes),
   then **Generate C1 candidate** for the registered version (`templates/c1_refresh.html:34-46`).
4. On the candidate page: review QA and historical revisions, **Record decision** (option A append only / B restate with approval /
   C reject or defer), and, once approved for a future release, **Run disposable dry run** (temporary copy outside the repository)
   (`templates/c1_candidate.html:113-153`). The page has no publication control; production publication is disabled.

Only **VEH0135** feeds the dashboard (C1 EV actuals, BEV/PHEV split). VEH0142, VEH0105 and VEH0125 are accepted and validated by
ingestion but have no dashboard consumer (`data_manager/review_status.py:459`). VEH0145 is not used (no reference in `data_manager/`).

A file **identical to the current production source** (`ev\<file>`) is validated but cannot be saved to staging ("identical to the
current production source; nothing to stage", `data_manager/ingestion/registry.py:310-311`). This is expected — for example
VEH0142 while `ev\VEH0142.csv` is still the latest quarter. The EV body-type split then uses that production file and notes
"VEH0142: using production file ev/VEH0142.csv (latest quarter …); no newer version staged on /dft-ingest"; it warns about a fallback
only when the store has not validated `ev\VEH0142.csv` (`data_manager/ev_bodytype.py`, `resolve_veh0142`).

### 4b. SMMT → provisional EV nowcast (monthly)

1. **SMMT INPUT** (`/smmt`): enter month, year, BEV cars, BEV vans, PHEV cars, PHEV vans (optional notes) and **Validate & Save**.
   Existing months can be corrected (**Edit**, with version **History**).
2. **SMMT NOWCAST** (`/smmt-nowcast`): **GENERATE NOWCAST CANDIDATE** (all contiguous SMMT months after the latest C1 actual,
   `app_data_manager.py:294-302`). A candidate generated from older SMMT figures becomes STALE.
3. Preview a validated candidate at `/smmt-preview/<candidate id>/dashboard.html` (yellow "PREVIEW — not published" banner; the live
   dashboard is unchanged; `data_manager/smmt_web.py:178-195`).

## 5. ECR, Battery Storage and SmartConnect

- **ECR large** (`lct\ecr_large.csv`, sites ≥ 1 MW) is still read by the MCS candidate as a separate utility-scale solar series
  (`data_manager/mcs/candidate.py:225`, `data_manager/mcs/ecr.py:4`). There is **no upload page**: update it by replacing the file
  (manual file drop), then rebuild the MCS candidate. `/data-status` shows its vintage (latest "Date Connected") and stale candidates.
- **ECR small** (`lct\ecr_small.csv`) and the **Battery Storage** integration are **deferred** by the user; ECR small is shown on
  `/data-status` for status only and is not used (`data_manager/review_status.py:482-496`).
- The **SmartConnect Device report** is no longer used (no reference in `data_manager/`).

## 6. Build the review dashboard

On `/data-status` -> **Build Latest Review Dashboard**: choose the current MCS and charger candidates and an **EV body-type split**
(EVBT-…, newest valid listed first), type both candidate ids to confirm and tick the review-only box.
`review_status.validate_selection` accepts only intact, QA-passed candidates built from the **current** sources and an intact,
QA-passed split built from the C1 LSOA output of the C1 release in force; stale, missing, tampered or failed-QA inputs are refused with
the reason (`data_manager/review_status.py:626-681`, `data_manager/review_web.py:55-82`). The build writes `review_build\dm_<timestamp>\`
(never overwrites), then runs the embedded-data QA and writes the review documents. The result shows the HTML path, SHA-256 and
data-QA count.

**EV in review builds excludes buses and HGVs** (approved 2026-12-03; review builds only, the live dashboard is unchanged): EV actuals
= live C1 value − Buses − HGV of the selected split at the same period / area / fuel; SMMT nowcast months subtract the latest actual
period's Buses + HGV (held flat); forecasts are unchanged (`data_manager/review_ev_exclusion.py`). If no split is listed, build one on
**C1 REFRESH** or with `python -m data_manager.ev_bodytype build` (writes only `c1_candidates\ev_bodytype\`). A new C1 release makes
older splits stale.

The command line `python -m data_manager.review_build --out review_build\<name>` applies the same validation (refused, exit code 2);
omitted `--mcs-candidate`, `--charger-candidate` and `--ev-split` default to the newest current / valid ones
(`data_manager/review_build.py:1358-1395`). The `/data-status` page remains the normal route.

Latest verified build (2026-12-04): `review_build\dm_20261204T101642Z` — MCS `MCSC-2024-04-2026-03-d97a5412ac`, chargers
`EVCC-2025-04-2026-03-9a2eadec3e`, EV split `EVBT-202606-7b49f5641cda`; data QA 79/79, browser test 42/42
(`review_build/dm_20261204T101642Z/QA_REPORT.md`). UKPN EV 2026-03: 893,276 (live 898,042 − 4,766 buses / HGVs). The Network
31 March 2025 starting point is the DFES opening stock as published (UKPN 661,867): DFES EV stock excludes buses and HGVs, the same basis
as the review actuals.

The actuals charts end automatically at the latest actual month in the data (Heat Pump / Solar PV: last MCS month; chargers: last
charger-candidate month; EV: latest C1 actual, or the SMMT nowcast month while it is shown). Long-term forecasts (to FY 2050/51) and
the sensitivities (to FY 2032/33) are in their own charts.

## 7. Validate it

A successful build is **not** a browser test. In the project folder run:

```
python -m data_manager.review_browser_test review_build\dm_<timestamp>
python -m data_manager.review_docs review_build\dm_<timestamp>
```

The browser test opens the file offline in headless Edge, walks every technology, geography and selector, checks rendered values and
saves screenshots in `browser_test\`; `QA_REPORT.md` then lists the data-QA and browser results. Open `dashboard_review.html` by
double-clicking it.

## 8. Operator tips

- **Smoke tests:** point the stores at a temporary folder so nothing real is registered: `LCT_SOURCE_REGISTRY` moves the DfT source
  registry (`data_manager/ingestion/config.py:22`); `LCT_MCS_WORKSPACE` moves the MCS / LCT Register / charger workspace
  (`data_manager/mcs/store.py:63`, `data_manager/chargers_web.py:25`).
- Do not run the test suite in parallel with a build.
- In PowerShell, pandas warnings written to stderr can make the exit code 1 even when the command succeeded: read the command's
  final RESULT/summary line, not only the exit code.
- The full test suite (`pytest`, folder `tests\`) takes about 67 minutes (558 tests; session record 2026-12-04: 555 passed and the
  2 failures were test-environment assumptions, since fixed in `tests/ingestion/test_app_integration.py`). Point the stores at
  temporary folders.
- Registering a file with **identical bytes** again (LCT Register, ZapMap) keeps existing candidates current: candidates identify
  sources by content SHA-256 (`data_manager/mcs/candidate.py:326`).
- Upload limits: 512 MiB per request for the Data Manager (larger bodies get a readable **413** "Upload too large",
  `app_data_manager.py:38`, `:63-73`); the streamed DfT upload keeps its own 1024 MB limit; MCS files 200 MB each.

## 9. Publish the monthly update to the live site (approved by user 2026-12-18)

Monthly, after section 7 shows every check passed:

1. **Build** (section 6) → **review** (section 7: data QA and browser test all passed; open the page and spot-check it).
2. **Publish:** on `/data-status`, in **Dashboard builds**, the row of the build shows **Publish to live site** (only for builds whose
   data QA and browser test all passed). Tick "I have reviewed this build and want to open a publication pull request" and press the
   button. The job runs in the background (`python -m data_manager.dashboard_publish --build review_build\<folder>`, which you can also
   run in the project folder; add `--dry-run` to check and plan without committing):
   - it checks the build again: page SHA-256 = `build_manifest.json`, data QA all passed (including the publication-safety check),
     browser test all passed, publication-safety scan and wording denylist re-run on the page;
   - it fetches the live repository's `main` into the publish working copy (`lct_sources\publish\LCT-tracker-dashboard`,
     git-ignored), creates branch `publish/<YYYY-MM-DD>` with `index.html` (the new page), `archive\LCT_Dashboard_<YYYY-MM-DD>.html`
     (never overwritten with different content) and a `CHANGELOG.md` line, commits and pushes the branch. It never pushes to `main`.
   - The job shows the **pull-request link**
     `https://github.com/UKPN-DSO/LCT-tracker-dashboard/compare/main...publish/<YYYY-MM-DD>?expand=1`.
3. **Merge in GitHub:** open the link, create the pull request, check the changed files (three files), and merge it.
4. **Check the site:** the Pages workflow (Actions tab) deploys `main` within a few minutes; open
   https://ukpn-dso.github.io/LCT-tracker-dashboard/ and check the "Updated" date and the "Latest data" line.

Refusals (the job state REFUSED, nothing pushed): a failed or missing check; the page changed after the build; the branch for that
date already exists (merge or delete its pull request first); an archive file for that date already exists with different content;
the build is already the live page. Every action is logged in `lct_sources\publish\publish_log.jsonl`. Git asks for GitHub sign-in
through its own credential manager; no credential is stored by the Data Manager.

One-time set-up (done once for the empty repository): `python -m data_manager.dashboard_publish --bootstrap` pushes README,
`.github/workflows/pages.yml`, `.nojekyll` and a placeholder `index.html` to `main`; then in GitHub **Settings → Pages → Source:
GitHub Actions**. The bootstrap refuses a repository that is not empty.

## Review build or publication?

| | Build (`review_build\`) | Live site (GitHub Pages) |
|---|---|---|
| Where | new `review_build\<folder>\LCT_Dashboard_<date>.html` | `UKPN-DSO/LCT-tracker-dashboard`: `index.html` + `archive\` |
| How | `/data-status` → Build dashboard update | `/data-status` → Publish to live site → pull request merged in GitHub |
| Approval | build checks (data QA, browser test) | a person reviews the build and merges the pull request |
| Changes `dashboard.html`, `project\output_processed\`, pins or release switch | never | never |

The repository-root `dashboard.html` and `project\output_processed\` stay frozen (legacy); the legacy promote / rollback actions stay
disabled (403).

---

## Evidence

### Verified facts (checked against the repository on 2026-12-02)
- Routes: `app_data_manager.py:94-412`; `data_manager/chargers_web.py:34-79`; `data_manager/review_web.py:37-55`;
  `data_manager/mcs/web.py:52-289`; `data_manager/smmt_web.py:100-198`; `data_manager/ingestion/web.py:95-354`;
  `data_manager/c1_refresh/web.py:61-295`. Menu: `templates/base.html` nav (HOME … ROLLBACK).
- `/api/promote` and `/api/rollback` return 403 and write nothing (`app_data_manager.py:365-373`, `:404-412`).
- `LIVE_RELEASE_ENABLED = False` (`experiments/ev_redistribution_c1/release/release_config.py:14`).
- LCT Register: single registration, two-format adapter, fallback with warning (`data_manager/lct_register.py:1-35`, `:90-100`, `:157-175`).
- MCS_IMPORT QA thresholds 5% / 10% / 50 rows and gate vs reported behaviour (`data_manager/mcs/candidate.py:44-53`, `:436-521`).
- Due rules and thresholds 92 / 183 days (`data_manager/review_status.py:39-48`, `:171-183`).
- Pipeline 2 hard-coded removal check (`scripts/update_lct_dashboard.py:1192-1198`); live dashboard file reads (`dashboard.html:585-983`).
- Latest review build candidates and data QA 55/55 (`review_build/dm_20261202T141633Z/QA_REPORT.md:6-9`).

### Inferred behaviour
- Because both candidates resolve the LCT Register through `lct_register.resolve`, registering a new extract makes both existing
  MCS and charger candidates stale until rebuilt (inferred from `data_manager/review_status.py:406` and `:553-568`).

### Unverified assumptions (reported in session 2026-12-02, not re-checked in code for this document)
- Browser test result 37/37 for `dm_20261202T141633Z`.
- Test-suite size and duration (558 tests, ~67 min, session record 2026-12-04); PowerShell exit-code behaviour; advice not to run
  tests in parallel with builds.
- Reference build `dm_20261204T101642Z`: data QA 79/79 and browser 42/42 (`review_build/dm_20261204T101642Z/QA_REPORT.md:131`,
  browser table); identical-bytes re-registration keeping candidates current (session record 2026-12-04).
- The newer Databricks extract roughly doubles LCT Solar PV additions compared with the older export, because records changed status
  from Offered to Connected (observed under the pre-2026-12-10 Solar PV method).
- The earlier 409 on `/smmt-preview/<cid>/dashboard.html` is fixed (the route still returns 409 if the candidate is not VALIDATED or
  the preview page cannot be prepared, `data_manager/smmt_web.py:184-189`).
- Chart end-month behaviour described in section 6 was carried over from the previous version of this guide and not re-checked.

### Open questions
- Who owns a future refresh of the frozen legacy files (`dashboard.html`, `project/output_processed/`); the public site is published
  from Data Manager builds (approved by user 2026-12-18).
- Licence for the public repository (no LICENSE file added; user to decide).
- Confirm the Due thresholds (92 days LCT Register / ZapMap, 183 days ECR) — defaults pending user confirmation.
- Classification of LCT Register "Solar & Battery" rows (currently reported only).
- ECR small and Battery Storage integration (deferred by the user).

### Required validation
- After the first publication: check the pull request contains exactly `index.html`, the archive file and `CHANGELOG.md`, and that
  the site shows the build's "Updated" date.
- After the Forge change to `data_manager/review_build.py` lands, confirm the CLI refuses stale / QA-failed candidates and update section 6.
- Confirm the Due thresholds with the user and record the decision.

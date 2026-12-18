# LCT Data Manager — Operator Runbook

_Last updated: 2026-12-02 (approved documentation package item 7). Scope: UK Power Networks only (EPN, SPN, LPN)._
Step-by-step detail for each source: `HOW_TO_UPDATE_DATA.md`.

> **Builds and the live site.** The Data Manager produces dashboard builds in `review_build\`; a build never publishes. The live site
> (approved by user 2026-12-18) is the public repository [UKPN-DSO/LCT-tracker-dashboard](https://github.com/UKPN-DSO/LCT-tracker-dashboard)
> on GitHub Pages (https://ukpn-dso.github.io/LCT-tracker-dashboard/), updated monthly through a pull request opened by
> **Publish to live site** on `/data-status` and merged by a person in GitHub (section **MONTHLY PUBLICATION** below).
> There is no "Promote to Production" step: the legacy promote and rollback actions are disabled and answer **403**
> (`app_data_manager.py:365-373`, `:404-412`); the release switch `LIVE_RELEASE_ENABLED` is off
> (`experiments/ev_redistribution_c1/release/release_config.py:14`). The repository-root `dashboard.html` and its files in
> `project\output_processed\` are legacy and frozen.

---

## START

```
python app_data_manager.py
```
Open http://localhost:5000 (`app_data_manager.py:426`), then go to **DATA STATUS & REVIEW BUILD** (`/data-status`). Every refresh
starts and ends there: it shows each source's Due indicator, REGISTERED / FALLBACK state, stale candidates and warnings.

Menu (`templates/base.html`): HOME · SMMT INPUT · SMMT NOWCAST · DFT UPDATE (legacy page, links to ingestion) · DFT INGEST ·
SOURCE VERSIONS · C1 REFRESH · LCT REGISTER · MCS SOURCES · EV CHARGERS · DATA STATUS & REVIEW BUILD · PRODUCTION HISTORY (legacy,
read-only) · ROLLBACK (legacy; rollback disabled).

---

## MONTHLY CHECKLIST

Due rule: monthly sources are DUE when their latest month is before the previous calendar month (`data_manager/review_status.py:171-176`).

- [ ] `/data-status`: note which sources show **DUE** and any **WARNING** / **FALLBACK**.
- [ ] **MCS** (`/mcs-sources`): upload the new monthly file → **Classify** if asked (name + reason) → **Register** (or
      **Register as replacement** for a revised month) → **Generate draft candidate from registered sources**. Check the candidate QA.
- [ ] **SMMT** (`/smmt`): enter month, year, BEV cars, BEV vans, PHEV cars, PHEV vans → **Validate & Save**.
- [ ] **SMMT nowcast** (`/smmt-nowcast`): **GENERATE NOWCAST CANDIDATE** → open the candidate → check the EPN / SPN / LPN figures and QA →
      preview at `/smmt-preview/<candidate id>/dashboard.html` (banner "PREVIEW — not published"; live dashboard unchanged).
- [ ] If the LCT Register or ZapMap is due (see quarterly list), refresh it now so the candidates below are current.
- [ ] Build and validate the review dashboard (section **EVERY REFRESH** below).
- [ ] Publish it to the live site (section **MONTHLY PUBLICATION** below).

## QUARTERLY CHECKLIST

Due rules: DfT VEH0135 is DUE when its latest quarter is before the last completed calendar quarter; LCT Register and ZapMap when their
vintage is more than 92 days old; ECR when more than 183 days old (thresholds are defaults pending user confirmation;
`data_manager/review_status.py:39-48`).

- [ ] **DfT VEH0135** (C1 EV actuals): download the raw file (do not edit it) → **DFT INGEST** (`/dft-ingest`) upload → check the
      validation → **Save … to staging** → on **SOURCE VERSIONS** (`/dft-sources`) or the version page **Register for C1 refresh** →
      **C1 REFRESH** (`/c1-refresh`) **Run baseline reproduction** (must PASS) → **Generate C1 candidate** → on the candidate page review
      QA and historical revisions → **Record decision** (A / B / C) → when approved for a future release, **Run disposable dry run**.
      Nothing here publishes. Only VEH0135 feeds the dashboard; VEH0142 / VEH0105 / VEH0125 are accepted but have no dashboard
      consumer; VEH0145 is not used.
      A file identical to the current production source (e.g. VEH0142 = `ev\VEH0142.csv`) is validated but **cannot be staged**
      ("identical to the current production source; nothing to stage", `data_manager/ingestion/registry.py:311`) — expected; the EV
      body-type split then notes "VEH0142: using production file ev/VEH0142.csv (latest quarter …); no newer version staged".
      **Scripted uploads:** keep the Data Manager running until the job is READY / FAILED / REJECTED / STAGED
      (`registry.py:92`); a job interrupted by a restart shows "use Retry" — press **Retry** (`registry.py:234-246`).
- [ ] **LCT Register**: extract manually from Databricks → **LCT REGISTER** (`/lct-register`) **Register LCT Register** (name; reason
      when replacing). Either the PascalCase export or the lower-case Databricks extract is accepted. Then rebuild **both** the MCS
      candidate and the charger candidate (not needed if the bytes are identical: candidates identify sources by SHA-256 and stay
      current, `data_manager/mcs/candidate.py:326`).
- [ ] **ZapMap**: downloaded and registered automatically from SFTP (setup and details: `HOW_TO_UPDATE_DATA.md` section 3a). Check the
      ZapMap row on `/data-status` shows the last automated run OK for the expected month (or `python -m data_manager.zapmap_sftp status`),
      then **EV CHARGERS** (`/ev-chargers`) → **Build charger candidate**. Manual fallback: register the snapshot as kind `zapmap`.
- [ ] **ECR large** (only if a new file is supplied): replace `lct\ecr_large.csv` (no upload page) → rebuild the MCS candidate.
      ECR small and Battery Storage are deferred; the SmartConnect Device report is not used.
- [ ] Build and validate the review dashboard (below).

## EVERY REFRESH: BUILD AND VALIDATE THE REVIEW DASHBOARD

1. `/data-status` → **Build Latest Review Dashboard**: select the **current** MCS and charger candidates (not marked STALE) and an
   **EV body-type split** (EVBT-…; review builds exclude buses and HGVs from EV actuals — none listed? build one on **C1 REFRESH** or
   `python -m data_manager.ev_bodytype build`), type both candidate ids, tick the review-only box, submit. Candidates or splits that are
   stale, tampered or failed QA are refused with the reason (`data_manager/review_status.py:626-681`).
2. Wait for the job state `BUILT_AND_DATA_QA_PASSED` (`data_manager/review_web.py:76`). Output: `review_build\dm_<timestamp>\`.
3. In the project folder:
   ```
   python -m data_manager.review_browser_test review_build\dm_<timestamp>
   python -m data_manager.review_docs review_build\dm_<timestamp>
   ```
4. Open `QA_REPORT.md` in the build folder: data QA and browser checks must all pass. Open `dashboard_review.html` (red
   "INTERNAL UKPN TEST BUILD — NOT LIVE" banner) and spot-check EPN / SPN / LPN.

Use the page. `python -m data_manager.review_build` applies the same validation (refused, exit code 2); omitted ids default to the
newest current candidates and the newest valid EV split.

EV in review builds only: actuals = live C1 − buses − HGVs of the split; SMMT nowcast months subtract the latest actual's buses + HGVs
(held flat); forecasts unchanged. The live dashboard still shows all body types.

Reference build (2026-12-04): `review_build\dm_20261204T101642Z` — `MCSC-2024-04-2026-03-d97a5412ac`,
`EVCC-2025-04-2026-03-9a2eadec3e`, `EVBT-202606-7b49f5641cda`, data QA 79/79, browser 42/42 (`review_build/dm_20261204T101642Z/QA_REPORT.md`).

## MONTHLY PUBLICATION (live site; approved by user 2026-12-18)

1. **Build** the dashboard update and **review** it (section above): data QA and browser test all passed; page spot-checked.
2. **Publish:** `/data-status` → **Dashboard builds** → on the build's row tick "I have reviewed this build and want to open a
   publication pull request" → **Publish to live site**. (Command line: `python -m data_manager.dashboard_publish --build
   review_build\<folder>`; `--dry-run` checks and plans only.) The job re-checks the build (page SHA-256, data QA, browser test,
   publication safety, wording), pushes branch `publish/<YYYY-MM-DD>` (new `index.html`, `archive\LCT_Dashboard_<YYYY-MM-DD>.html`,
   a `CHANGELOG.md` line) and shows the pull-request link. It never pushes to `main`.
3. **Merge the pull request in GitHub** (open the link → Create pull request → check the three files → Merge).
4. **Check the site** a few minutes later: https://ukpn-dso.github.io/LCT-tracker-dashboard/ shows the new "Updated" date
   (deployment progress: the repository's Actions tab).

If the job is REFUSED, read the reason (failed check, page changed after the build, branch for that date already exists, archive for
that date exists with different content, build already live); nothing was pushed. Log: `lct_sources\publish\publish_log.jsonl`.

## LIVE PUBLICATION OF THE LEGACY FILES

Not available from the Data Manager: the repository-root `dashboard.html` and `project\output_processed\` are frozen. The C1 candidate
page states "Production publication is disabled" and names the separate release tool, which needs PRODUCTION authorisation, the release
switch and explicit confirmation (`templates/c1_candidate.html:117-119`). Do not attempt it without a cited human approval.

---

## TROUBLESHOOTING

### "… is stale: … have changed since it was built" (review build refused, HTTP 409)
**Cause:** a source (MCS sources, LCT Register, ZapMap, lookups, DFES, ECR large) changed after the candidate was built
(`data_manager/review_status.py:551-568`). This is a safety check.
- Build a new candidate on MCS SOURCES or EV CHARGERS, then select it. Do not try to reuse the stale one.

### "failed QA" or "changed since sealing" (review build refused)
- Failed QA: open the candidate page, read the failing check, fix the input and rebuild the candidate.
- Changed since sealing: candidate files were altered. Do not use it; build a new candidate and report it.

### FALLBACK warning: "No LCT Register is registered in the Data Manager: using the fallback file …"
**Cause:** no registration on `/lct-register`, so candidates read `lct\LCT Register.csv` (`data_manager/lct_register.py:163-175`).
- Register the Databricks extract on **LCT REGISTER**, then rebuild both candidates. The equivalent ZapMap warning is fixed by
  registering the snapshot on **EV CHARGERS**.

### "LCT Register format not recognised, missing required columns …"
**Cause:** the header matches neither the PascalCase export nor the Databricks extract (`data_manager/lct_register.py:90-100`).
- Re-extract with the standard columns; do not rename columns by hand.

### MCS candidate QA fails on `lct_mcs_import_rows_matched`
**Cause:** with the Databricks extract, more than 5% of MCS_IMPORT rows were not confirmed as MCS duplicates
(`data_manager/mcs/candidate.py:44`, `:500-501`). Per-month warnings (> 10%, ≥ 50 rows) do not fail the candidate.
- Do not override. Report the months listed in the check detail (`lct_mcs_import_matching.csv`, `month_flag`).

### "register both sources first (lct_register, zapmap)" when building the charger candidate
- Register the LCT Register (on LCT REGISTER) and the ZapMap snapshot (on EV CHARGERS), then build again (`data_manager/chargers_web.py:82-84`).

### ZapMap automated SFTP download (`/data-status` warning or `python -m data_manager.zapmap_sftp status`)
Setup: `HOW_TO_UPDATE_DATA.md` section 3a. Every run is a line in `<workspace>\zapmap_sftp\runs.jsonl`.
- **SCHEMA_MISMATCH**: ZapMap's file lacks columns the charger candidate needs (or its parts have different headers). Nothing was
  registered; the current ZapMap registration is unchanged. Open `<workspace>\zapmap_sftp\<YYYY-MM>\schema_check.json` and report the
  column difference to the data owner. Do not rename columns by hand or invent a mapping: a mapping is a code change that needs
  approval. Until then the previous snapshot stays in use (or register a corrected file manually on EV CHARGERS).
- **AUTH_FAILED**: password missing, wrong or expired, or a key problem. Confirm the credentials with the ZapMap account manager, run
  `python -m data_manager.zapmap_sftp set-password`, then `test-connection`. A key inside the project folder is refused: move it out
  and update `LCT_ZAPMAP_SFTP_KEY`.
- **HOSTKEY_MISMATCH**: the server presented a different host key; the connection was dropped before login. **Do not work around it.**
  Ask ZapMap to confirm the new fingerprint through a trusted channel; changing the pinned value (`HOST_KEY_SHA256` in
  `data_manager/zapmap_sftp.py`) is a reviewed code change.
- **ERROR**: read the message (network, server file changed after download, another fetch running, workspace inside a protected tree).
  A downloaded file is never overwritten: if ZapMap re-issued a month, move `<workspace>\zapmap_sftp\<YYYY-MM>\` aside and run `fetch`.
- **NOT_YET_AVAILABLE** for several days after the expected date: check ZapMap's notices or ask the account manager; nothing to fix locally.
- Scheduled task: see it in Task Scheduler ("LCT ZapMap SFTP download"). It runs only when you are logged on. Remove it with
  `powershell -ExecutionPolicy Bypass -File scripts\schedule_zapmap_sftp.ps1 -Unschedule`.
- Never paste the SFTP password or private key into chat, e-mail, tickets or files. If it may have been disclosed, ask ZapMap to
  rotate it and run `set-password` again.

### "a review build is already running" / "a candidate is already being built" (HTTP 429)
- Wait for the current job to finish (the page shows its state) and retry.

### "Upload too large" (HTTP 413)
- The Data Manager accepts up to **512 MiB** per request (`app_data_manager.py:38`, `:63-73`). MCS files are limited to 200 MB each and
  40 files per upload (`data_manager/mcs/web.py:24-25`). The streamed DfT upload on `/dft-ingest` has its **own** limit, 1024 MB by default
  (`LCT_INGEST_MAX_UPLOAD_MB`; `data_manager/ingestion/config.py:28`, `data_manager/ingestion/web.py:160-161`).

### SMMT preview returns 409
- The preview only opens **validated** candidates (`data_manager/smmt_web.py:184-185`); open the candidate page and check its state.
- The earlier 409 for validated candidates has been fixed (session record, 2026-12-02). If it recurs, record the message shown and report it.

### "Generate C1 candidate" is greyed out
- The baseline reproduction has not passed yet: run **Run baseline reproduction** on `/c1-refresh` and wait for PASSED
  (`templates/c1_refresh.html:34-35`, `:46`). The button also needs a VEH0135 version registered with **Register for C1 refresh**.

### "Legacy promotion is disabled …" / "Legacy rollback is disabled …" (HTTP 403)
- Expected. The Data Manager produces review builds only (`app_data_manager.py:39-46`).

### A command ends with exit code 1 in PowerShell
- pandas warnings on stderr can make PowerShell report exit code 1 although the command succeeded: read the final RESULT / summary line
  of the output (session record, 2026-12-02).

---

## SAFE TESTING

- For smoke tests, set `LCT_SOURCE_REGISTRY` (DfT source registry) and `LCT_MCS_WORKSPACE` (MCS / LCT Register / charger workspace)
  to a temporary folder (`data_manager/ingestion/config.py:22`, `data_manager/mcs/store.py:63`).
- Do not run the test suite at the same time as a build. The full suite (`pytest`) takes about 67 minutes (558 tests; 2026-12-04:
  555 passed and the 2 failures were test-environment assumptions, since fixed; session record).

---

## WHAT NOT TO DO

❌ Edit raw DfT, MCS, LCT Register or ZapMap files before uploading (no deleting metadata rows, no renaming columns)  
❌ Edit CSV files, `dashboard.html` or anything in `project\output_processed\` directly  
❌ Copy files into `lct\` instead of registering them (exception: `lct\ecr_large.csv`, which has no upload page)  
❌ Select a STALE or failed-QA candidate, or use the review-build command line without explicit current candidate ids  
❌ Treat a review build as a publication, or attempt live publication without a cited approval  
❌ Bypass validation steps  

---

## EVIDENCE

### Verified facts (checked against the repository on 2026-12-02)
- Menu from `templates/base.html`; routes in `app_data_manager.py` and `data_manager/*web.py`, `data_manager/*/web.py`.
- Legacy promote / rollback return 403 (`app_data_manager.py:365-373`, `:404-412`); `LIVE_RELEASE_ENABLED = False`
  (`experiments/ev_redistribution_c1/release/release_config.py:14`).
- Upload limits 512 MiB / 1024 MB / 200 MB (`app_data_manager.py:38`, `data_manager/ingestion/config.py:28`, `data_manager/mcs/web.py:24`).
- Due rules (`data_manager/review_status.py:39-48`, `:171-183`); review-build gate (`data_manager/review_status.py:534-571`).
- Reference build data QA 55/55 (`review_build/dm_20261202T141633Z/QA_REPORT.md:9`).

### Inferred behaviour
- Registering a new LCT Register makes both existing MCS and charger candidates stale until rebuilt (from
  `data_manager/review_status.py:406`, `:553-568`).

### Unverified assumptions (session record 2026-12-02; not re-checked in code)
- Browser test 37/37 for the 2026-12-02 reference build; PowerShell exit-code behaviour; the SMMT preview 409 fix.
- Session record 2026-12-04: 558 tests / ~67 min; reference build `dm_20261204T101642Z` data QA 79/79
  (`QA_REPORT.md:131`) and browser 42/42.

### Open questions
- Owner of any future refresh of the frozen live files (decision deferred).
- Due thresholds 92 / 183 days: defaults pending user confirmation.
- ECR small and Battery Storage integration: deferred by the user.

### Required validation
- After the Forge change to `data_manager/review_build.py`, confirm the CLI refuses stale / QA-failed candidates and update this runbook.

---

**Last Updated:** 2026-12-02

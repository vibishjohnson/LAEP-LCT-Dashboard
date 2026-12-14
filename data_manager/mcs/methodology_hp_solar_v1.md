# Heat Pump and Solar PV publication methodology - version 1 (PROPOSED)

Status: **PROPOSED - NOT APPROVED.** This record does not authorise publication. It becomes the approved methodology only when the
user signs off this exact candidate (approval token below), which records the approval in the MCS workspace.

| Item | Value |
|---|---|
| Methodology version | hp-solar-publication/1 (candidate schema lct-mcs-candidate/2, outputs 20b.1) |
| Method SHA-256 | 6a7430d2c299805d4bbec84ea59b27b2d3de8afad4f8dbf4875dfac975ac7139 |
| Candidate | MCSC-2024-04-2026-03-1cdf909bb4 |
| Candidate seal SHA-256 | f3928361036fa77014b83b23886d652efee95c269f2ee3ad0d528305122ec70b |
| Candidate data SHA-256 | 0fc2e5ed441d9de2aad57441a8d961e33ed8ff8de48d1f92e01664c789f34cac |
| Input fingerprint | 1cdf909bb48cedfe969509b9460866e36df3ac5c51b6d763d8cbae529ba9db8e |
| Months | 2024-04 to 2026-03 (publication from 2025-04) |
| QA | 26/26 |
| LCT Register | sha 61e365d5d6b39b10..., vintage 2026-04-07 |
| Geography | spatial postcode lookup + ONS May 2025 exact-postcode supplement (lookups/postcode_lsoa21_ons_supplement.csv, sha 04e9d11e6af4f4e0...) |
| DFES | DFES 2026, HolisticTransition (Heat Pump and rooftop PV workbooks) |
| Dashboard presentation | f93b0b5c0c3efd39 -> 048a260ef9fc6131 (separate approval) |

## Heat Pump

- Policy B: MCS plus Connected LCT Register installations not CONFIRMED as MCS duplicates.
- Matching: same technology + valid MPAN + postcode + dates within 183 days = CONFIRMED (never MPAN alone); same MPAN with a different postcode, a 184-366 day gap or a capacity conflict, or an unusable MCS MPAN with postcode/date agreement = POSSIBLE; one-to-one, deterministic assignment.
- Only LCT records with status Connected are counted; Offered / Accepted are reported, never counted.
- Confirmed duplicates are counted once; the MCS record is preferred and the LCT Key is kept (match_pairs.csv).
- Uncertain (POSSIBLE) matches are retained, flagged and quantified (policy B minus C; window sensitivity 30/90/183 days).
- Actuals are labelled all heat pumps (domestic and commercial); Domestic / Hybrid selectors apply to DFES forecasts only.
- Openings: local DFES 2026 values aggregated from LSOAs; LSOAs without a DFES value stay unavailable (areas partial or unavailable), never imputed and never a DNO total.

## Solar PV (approved by user 2026-12-10; review builds only - replaces the Phase 19D rules below)

- Units: MCS Total Installed Capacity is kW (not kWp DC); LCT Register Generation_Rating is kW (unit-converted). Both are added into one series.
- Size filter: only installations of 4 kW or less count, per record: MCS capacity <= 4.0 kW; LCT Generation_Rating <= 4.0 kW. Records above 4 kW or without a usable capacity (blank, unparseable or zero) are excluded and counted by reason (solar_le4_exclusions.csv). Applies to every Solar PV series and KPI.
- Solar PV = MCS <= 4 kW (exact duplicate rows within a file removed) + LCT Register additions <= 4 kW: one series in kW and installations, with its MCS / LCT composition (solar_series_totals_*.csv, recommended_solar_*; series SOLAR_MCS_LE4, SOLAR_LCT_ADDITIONS_LE4, SOLAR_TOTAL_LE4).
- De-duplication (Solar PV only): an LCT solar record (Connected, UKPN, valid date, candidate month, not MCS_IMPORT) is a duplicate and not counted when its valid 13-digit MPAN has an MCS Solar PV record (UKPN) in ANY registered month (2024-04 to the latest), whatever its date or size. Fallback b (approved by user 2026-12-14, replaces the 2026-12-10 fallback "Policy B CONFIRMED in months with unusable MCS MPANs", which could not remove anything because CONFIRMED needs the MPAN): an LCT record of the same pool not removed by MPAN is also a duplicate when it has a Policy B POSSIBLE match to an MCS Solar PV record whose MPAN is unusable - MPAN status not VALID in any month, or any MCS record dated in a PROVISIONAL MCS_MPAN_UNUSABLE month (e.g. 2025-12 and 2026-05) - whatever the LCT record's own month. Criteria (those of the Policy B POSSIBLE class for an unusable MCS MPAN): Solar PV on both sides; same non-blank postcode; installation dates at most 183 days apart; no capacity conflict (both known: LCT Generation_Rating / MCS capacity within 0.5-2.0 inclusive; unknown MCS capacity is no evidence). One-to-one: each MCS record removes at most one LCT record (closest date, then closest capacity, then LCT Key, then MCS record id); MCS exact-duplicate rows are not used; a valid MPAN in an unusable month that already removed an LCT record by MPAN is not used again (connection.FALLBACK_RULE; pairs in solar_le4_fallback_pairs.csv). LCT additions count only in months the LCT Register vintage covers in full (as heat pumps). Heat pumps keep Policy B unchanged.
- G98 / G99 is not used for the dashboard series and not presented; the candidate keeps it as diagnostic output (solar_connection_*.csv, solar_g98_dfes_comparison.csv).
- DFES reference: the DFES 2026 HolisticTransition rooftop <= 4 kW band only (the 4-150 kW band is removed); no ahead/behind, no percentage of DFES, no DFES-opening-based stock position. Provisional-month flags kept.
- ECR connected solar >= 1 MW stays a separate MW series.

Superseded Phase 19D rules (the record's candidate MCSC-2024-04-2026-03-1cdf909bb4 used them):

- Domestic rooftop series: all unique in-scope MCS solar installations (exact duplicate rows within a file removed), treated as domestic under the user's explicit project assumption; G98/G99 class never filters MCS records.
- Broader small-scale series: domestic plus Connected LCT G98 installations not confirmed as MCS duplicates (Policy B); uncertain matches flagged.
- LCT G99 and unknown-class additions were separate series.
- MCS capacity was labelled DC kWp and LCT AC kW, reported separately; DFES <= 4 kW and 4-150 kW bands were both shown as references.

## Periods and sources

- Months are PROVISIONAL with reasons: latest MCS month, LCT reporting lag (60 days), LCT match edge, December 2025 unusable MCS MPANs, low-volume flags.
- Months not covered by the LCT Register vintage are published MCS-only and provisional; a month becomes combined only when the register covers it.
- Missing MCS months block publication; replacements use the uploader's explicit replacement workflow.

## Caveats to be shown

- Heat Pump: Includes LCT Register installations not confirmed as MCS duplicates; uncertain matches are counted and quantified separately
- Heat Pump: Some LSOAs have no DFES opening: the local opening and modelled stock are PARTIAL there, never estimated
- Heat Pump: Actuals include commercial heat pumps; the DFES opening is domestic only
- Solar PV (2026-12-10): Only installations of 4 kW or less are counted (MCS capacity and LCT Generation_Rating, kW); larger and unknown-capacity installations are excluded
- Solar PV (2026-12-10): LCT Register installations are counted when their MPAN has no MCS solar record (any month, any size) and they are not a postcode, date and capacity match to an MCS solar record with an unusable MPAN (one-to-one; approved by user 2026-12-14)
- Solar PV (2026-12-10): The DFES <= 4 kW rooftop band is a reference trajectory; no actual-versus-DFES percentage is shown
- Solar PV: Utility-scale (>= 1 MW) solar is excluded and shown separately
- Solar PV: DFES references use DFES 2026; the previously published series used DFES 2025 combined rooftop values

## Recorded decisions (candidate manifest)

- 1. Policy B: MCS + Connected LCT installations not CONFIRMED as MCS duplicates (A and C kept for comparison: policy_totals_*.csv, published_comparison.csv)
- 2. Confirmed duplicates: the MCS record is preferred; the LCT Key is retained as provenance (match_pairs.csv)
- 3. Uncertain (POSSIBLE) matches stay identifiable and quantified: B - C, window_sensitivity_*.csv, premises_siblings.csv
- 4. LCT Register: 'Connected' only; 'Offered' / 'Accepted' are reported, never counted as actuals (lct_status_sensitivity.csv)
- 5. Heat Pump actuals labelled 'all heat pumps' (domestic + commercial, hybrids not identifiable); Domestic / Hybrid selectors apply to DFES forecasts only
- 6. Heat Pump opening: DFES 2026 LSOA values aggregated to LA / LAEP / DNO; the 224 blank-parameter LSOAs stay UNAVAILABLE (LAs PARTIAL / UNAVAILABLE) pending UKPN's DFES team (dfes_opening_requests.csv); never imputed, never a DNO total
- 7. (Superseded 2026-12-10, see below.) Solar PV dashboard series: Domestic Rooftop PV = ALL in-scope MCS solar installations (project-specific assumption; exact duplicate rows within a file removed), never filtered by connection class; additional Connected LCT G98 installations not represented in MCS (Policy B) form a separately reported broader small-scale series; LCT G99 / UNKNOWN additions and ECR >= 1 MW stay separate (solar_series_*.csv, recommended_solar_*). Benchmark proxy: DFES 2026 HolisticTransition <= 4 kW rooftop band, regulatory year 2024 = stock at 2025-03-31 (the combined-rooftop benchmark is not used for domestic). G98 (approved thresholds: single-phase <= 3.68 kW, three-phase <= 11.04 kW aggregate AC) is reported separately from G99 and UNKNOWN (solar_connection_*.csv); the MCS connect-and-notify declaration is contradicted by AC evidence in 23% of testable cases, so it is a sensitivity (g98_if_notify_accepted), not a designation; DFES has no G98 split, so the rooftop benchmark is not a G98 benchmark (solar_g98_dfes_comparison.csv)
- 8. Postcodes: ADOPTED (Phase 20B) - lookups/postcode_lsoa21_ons_supplement.csv supplements only postcodes absent from the spatial lookup with exact ONS PCD_OA21 (May 2025) matches; existing assignments never overridden; no district / sector inference; provenance in lookups/postcode_lsoa21_ons_supplement.provenance.json; sources re-analysed with history kept
- 9. ECR connected solar >= 1 MW is a separate utility-scale series; nothing >= 1 MW and no ECR MPAN enters small-scale flows
- 10. PROVISIONAL months shown with reasons (periods.csv): latest MCS month, LCT reporting lag, LCT match edge and the December 2025 MCS extract whose MPANs are unusable (a corrected extract can replace it through the uploader)

## Changes approved by the user on 2026-12-08 (after this record's candidate; candidate outputs 20b.4, matching mcs-lct-match/2)

Approved by user 2026-12-08 ("1) 7.6kW, 2) yes, 3) yes, 4) yes"; D2 scope and D3 ordering clarified by the user the same day). The
headline values and approval text below belong to the older candidate MCSC-2024-04-2026-03-1cdf909bb4 and do not include these changes.

- 11. D2 Heat Pump repeat notifications: LCT Register Heat Pump rows with the same MPAN, installation date and rating (Generation_Rating
  in kW) count once, never zero. Only rows that would otherwise be counted (Connected, UKPN, valid date, not MCS_IMPORT) are
  de-duplicated: the first such row in register order is kept and the others are removed before matching and counting
  (lct_hp_repeat_notifications.csv; QA lct_hp_repeat_notifications_counted_once). A non-counted row (e.g. Expired) never suppresses a
  Connected row. Solar PV is unchanged.
- 12. D3 MCS_IMPORT rows (Databricks source = MCS_IMPORT; PascalCase Initiate_Request = "MCS_Import") are excluded from LCT additions in
  every policy (A, B, C) for Heat Pump and Solar PV (lct_mcs_import_excluded.csv; QA lct_mcs_import_excluded_from_policies). They are
  removed before the matching used for the policies, so they cannot take an MCS partner from another register row; a separate diagnostic
  matching pass with them included reports their MCS match rate as an informational QA item (lct_mcs_import_rows_matched_reported;
  match_pairs_mcs_import_diagnostic.csv); it is no longer a gate.
- 13. D4 FY 2025/26 heat pump figures are labelled PROVISIONAL in review builds: "FY 2025/26 heat pump additions may change as later MCS
  months confirm LCT Register records as MCS duplicates."
- D1 (EV charger candidate, data_manager/chargers.py, evcc-method/2): a Connected charger with a blank Property_Type is domestic when its
  rating (Import_Rating, kW) is <= 7.6 kW or unknown, otherwise non-domestic; Domestic / Non Domestic / other values (e.g. "Unknown") are
  unchanged. QA warns when more than 10% of counted UKPN Connected chargers have a blank Property_Type.

## Changes approved by the user on 2026-12-10 (candidate outputs 20b.5, Review v1.9; review builds only)

Approved by user 2026-12-10 ("1) yes 2) a, 3) yes, 4) a"). Solar PV only; heat pumps unchanged.

- 7 (replaced) / 14. Solar PV: units kW (S1); installations of 4 kW or less only, per record, above 4 kW / unknown capacity excluded and
  counted (S2); Solar PV = MCS <= 4 kW + LCT additions <= 4 kW, one series with its composition (S3); LCT solar records de-duplicated against
  MCS by valid MPAN in any registered month, any size, with the Policy B match as the fallback in months with unusable MCS MPANs; MCS_IMPORT
  still excluded (S4); DFES <= 4 kW band only (S5); provisional-month flags kept, no accuracy percentage (S6). Implementation:
  data_manager/mcs/connection.py (SOLAR_METHOD_VERSION solar-le4-mpan/1), candidate files solar_le4_records.csv, solar_le4_exclusions.csv,
  solar_series_totals_*.csv, recommended_solar_*_monthly.csv, solar_series_dfes_comparison.csv. G98 / G99 is diagnostic output only.

## Change approved by the user on 2026-12-14 (candidate outputs 20b.6, Review v1.9.1; review builds only)

Approved by user 2026-12-14 (option "b": treat postcode + date + capacity matches as duplicates for MCS records with unusable MPANs).
Solar PV only; heat pumps unchanged.

- 14 (amended). Solar PV fallback b replaces the 2026-12-10 fallback (see "Solar PV" above for the exact criteria): an LCT solar record not
  removed by MPAN is an MCS duplicate when it is a Policy B POSSIBLE match (same postcode, <= 183 days, no capacity conflict) to an MCS
  solar record with an unusable MPAN, whatever its own month; one-to-one (closest date, closest capacity, LCT Key). Implementation:
  data_manager/mcs/connection.py (SOLAR_METHOD_VERSION solar-le4-mpan/2, FALLBACK_RULE, fallback_assign), new candidate file
  solar_le4_fallback_pairs.csv, QA solar_fallback_b_one_to_one; review data QA recomputes it independently.

## Headline values in this candidate (April 2025 - March 2026, UKPN; old Phase 19D solar method)

- Heat Pump Policy B: 17,090 installations; MCS 13,025; LCT not confirmed 4,065 (of which uncertain 751).
- Solar PV domestic rooftop (MCS): 53,026 installations, 256,942 kW (then labelled kWp DC; all sizes).
- Solar PV broader small-scale: 56,242 installations (LCT G98 additions 3,216, 10,201 kW; uncertain 926). Separate: LCT G99 2,156, LCT unknown 116. (Old method; see 2026-12-10.)

## Approval text (for the user)

> I approve methodology 6a7430d2c299805d (hp-solar-publication/1) as recorded in this document, for candidate MCSC-2024-04-2026-03-1cdf909bb4 (seal f3928361036fa770). This approves the methodology only; the dashboard presentation change and the publication each need their own approval.

Recorded with: `python -m data_manager.mcs.publish approve-method --root . --candidate MCSC-2024-04-2026-03-1cdf909bb4 --approve "APPROVE METHOD 6a7430d2c299805d"`

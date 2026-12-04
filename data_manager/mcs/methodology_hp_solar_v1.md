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

## Solar PV

- Domestic rooftop series: all unique in-scope MCS solar installations (exact duplicate rows within a file removed), treated as domestic under the user's explicit project assumption; G98/G99 class never filters MCS records.
- Broader small-scale series: domestic plus Connected LCT G98 installations not confirmed as MCS duplicates (Policy B); uncertain matches flagged.
- LCT G99 and unknown-class additions are separate series; ECR connected solar >= 1 MW is a separate MW series.
- Connection class (supplementary): G98 = single-phase <= 3.68 kW or three-phase <= 11.04 kW aggregate registered AC at the premises (LCT notifications); G99 above; otherwise UNKNOWN; never from MCS DC kWp.
- Capacity: MCS DC kWp and LCT AC kW are reported separately and never combined into one capacity total.
- DFES 2026 HolisticTransition <= 4 kW and 4-150 kW rooftop bands are shown only as labelled reference trajectories; no ahead/behind, no percentage of DFES, no DFES-opening-based stock position.

## Periods and sources

- Months are PROVISIONAL with reasons: latest MCS month, LCT reporting lag (60 days), LCT match edge, December 2025 unusable MCS MPANs, low-volume flags.
- Months not covered by the LCT Register vintage are published MCS-only and provisional; a month becomes combined only when the register covers it.
- Missing MCS months block publication; replacements use the uploader's explicit replacement workflow.

## Caveats to be shown

- Heat Pump: Includes LCT Register installations not confirmed as MCS duplicates; uncertain matches are counted and quantified separately
- Heat Pump: Some LSOAs have no DFES opening: the local opening and modelled stock are PARTIAL there, never estimated
- Heat Pump: Actuals include commercial heat pumps; the DFES opening is domestic only
- Solar PV: All MCS solar PV installations are treated as domestic rooftop PV (project assumption); MCS also certifies some commercial and larger systems
- Solar PV: DFES rooftop size bands are reference trajectories for a different population (about 45% of MCS systems are above 4 kWp); no actual-versus-DFES percentage is shown
- Solar PV: MCS capacity is array (DC) kWp, LCT capacity is AC kW, and DFES does not state AC or DC: capacities are never combined
- Solar PV: Utility-scale (>= 1 MW) solar is excluded and shown separately
- Solar PV: DFES references use DFES 2026; the previously published series used DFES 2025 combined rooftop values

## Recorded decisions (candidate manifest)

- 1. Policy B: MCS + Connected LCT installations not CONFIRMED as MCS duplicates (A and C kept for comparison: policy_totals_*.csv, published_comparison.csv)
- 2. Confirmed duplicates: the MCS record is preferred; the LCT Key is retained as provenance (match_pairs.csv)
- 3. Uncertain (POSSIBLE) matches stay identifiable and quantified: B - C, window_sensitivity_*.csv, premises_siblings.csv
- 4. LCT Register: 'Connected' only; 'Offered' / 'Accepted' are reported, never counted as actuals (lct_status_sensitivity.csv)
- 5. Heat Pump actuals labelled 'all heat pumps' (domestic + commercial, hybrids not identifiable); Domestic / Hybrid selectors apply to DFES forecasts only
- 6. Heat Pump opening: DFES 2026 LSOA values aggregated to LA / LAEP / DNO; the 224 blank-parameter LSOAs stay UNAVAILABLE (LAs PARTIAL / UNAVAILABLE) pending UKPN's DFES team (dfes_opening_requests.csv); never imputed, never a DNO total
- 7. Solar PV dashboard series: Domestic Rooftop PV = ALL in-scope MCS solar installations (project-specific assumption; exact duplicate rows within a file removed), never filtered by connection class; additional Connected LCT G98 installations not represented in MCS (Policy B) form a separately reported broader small-scale series; LCT G99 / UNKNOWN additions and ECR >= 1 MW stay separate (solar_series_*.csv, recommended_solar_*). Benchmark proxy: DFES 2026 HolisticTransition <= 4 kW rooftop band, regulatory year 2024 = stock at 2025-03-31 (the combined-rooftop benchmark is not used for domestic). G98 (approved thresholds: single-phase <= 3.68 kW, three-phase <= 11.04 kW aggregate AC) is reported separately from G99 and UNKNOWN (solar_connection_*.csv); the MCS connect-and-notify declaration is contradicted by AC evidence in 23% of testable cases, so it is a sensitivity (g98_if_notify_accepted), not a designation; DFES has no G98 split, so the rooftop benchmark is not a G98 benchmark (solar_g98_dfes_comparison.csv)
- 8. Postcodes: ADOPTED (Phase 20B) - lookups/postcode_lsoa21_ons_supplement.csv supplements only postcodes absent from the spatial lookup with exact ONS PCD_OA21 (May 2025) matches; existing assignments never overridden; no district / sector inference; provenance in lookups/postcode_lsoa21_ons_supplement.provenance.json; sources re-analysed with history kept
- 9. ECR connected solar >= 1 MW is a separate utility-scale series; nothing >= 1 MW and no ECR MPAN enters small-scale flows
- 10. PROVISIONAL months shown with reasons (periods.csv): latest MCS month, LCT reporting lag, LCT match edge and the December 2025 MCS extract whose MPANs are unusable (a corrected extract can replace it through the uploader)

## Headline values in this candidate (April 2025 - March 2026, UKPN)

- Heat Pump Policy B: 17,090 installations; MCS 13,025; LCT not confirmed 4,065 (of which uncertain 751).
- Solar PV domestic rooftop (MCS): 53,026 installations, 256,942 kWp DC.
- Solar PV broader small-scale: 56,242 installations (LCT G98 additions 3,216, 10,201 kW AC; uncertain 926). Separate: LCT G99 2,156, LCT unknown 116.

## Approval text (for the user)

> I approve methodology 6a7430d2c299805d (hp-solar-publication/1) as recorded in this document, for candidate MCSC-2024-04-2026-03-1cdf909bb4 (seal f3928361036fa770). This approves the methodology only; the dashboard presentation change and the publication each need their own approval.

Recorded with: `python -m data_manager.mcs.publish approve-method --root . --candidate MCSC-2024-04-2026-03-1cdf909bb4 --approve "APPROVE METHOD 6a7430d2c299805d"`

# Reference-library change summary

Release metadata outside every TOML loader schema. The single fenced JSON block
uses schema 1. Each entry has a stable `id`, ISO `date`, `title`, a short `reason`
(two sentences at most), optional longer `detail`, affected canonical `standards`,
and `importance` (`critical`, `recommended`, `documentation`). Existing `why`
entries remain readable for compatibility. Full unrounded scientific assignments
and uncertainties are retained in the details and in the library itself.

Studio shows an entry only if at least one of its affected standards actually
differs from the active library. Revisions and this summary alone never trigger
a data update. `minimum_studio` covers the complete snapshot; keep it outside
strict format-2 TOML schemas so older loaders can ignore this metadata.

```upbrpy-standards-json
{
  "schema": 1,
  "minimum_studio": "0.1.15",
  "entries": [
    {
      "id": "2026-12-05-mr-hfo",
      "date": "2026-12-05",
      "title": "MR-HFO uses published total-Pb ratios",
      "standards": [
        "MR-HFO",
        "IOLITE_H_HFO"
      ],
      "importance": "critical",
      "reason": "Corrects the HFO import to the published dark-domain material, whose total-Pb ratios include common Pb. Select MR-HFO or HFO explicitly and review affected reductions.",
      "detail": "The old HFO import did not represent the published dark-domain material. MR-HFO now uses Courtney-Davies et al. (2021), Table 3: 206Pb/238U total 0.12216 ± 0.0021, 207Pb/235U total 15.424 ± 0.25 and 207Pb/206Pb total 0.9167 ± 0.0061 (absolute 2s). These include common Pb and must not be used as radiogenic-only targets. The former IOLITE_H_HFO identifier is removed; select MR-HFO or HFO explicitly."
    },
    {
      "id": "2026-12-05-wc1-initial-pb",
      "date": "2026-12-05",
      "title": "WC-1: initial Pb is not radiogenic Pb",
      "standards": [
        "IOLITE_WC_1"
      ],
      "importance": "critical",
      "reason": "Corrects a common-Pb ratio that was labelled as radiogenic Pb; the radiogenic target is now derived from the unchanged age and U-Pb assignment. Recompute reductions that used the old radiogenic target.",
      "detail": "Roberts et al. (2017) reports 207Pb/206Pb = 0.85 ± 0.04 (2s) as initial/common Pb. It was incorrectly labelled as a radiogenic ratio. It is now 207Pb/206Pb_i. The radiogenic Pb-Pb target is derived from the unchanged 254.4 Ma age and U-Pb assignment, approximately 0.0513246. Recompute reductions that used the old radiogenic target."
    },
    {
      "id": "2026-12-05-ltse-model",
      "date": "2026-12-05",
      "title": "LTSE: correct model initial Pb",
      "standards": [
        "LTSE"
      ],
      "importance": "critical",
      "reason": "Corrects LTSE initial Pb to the Stacey–Kramers model rather than a measured assignment. Radiogenic ratios are unchanged, but reference-initial common-Pb corrections may change.",
      "detail": "Initial Pb is a Stacey-Kramers model at 560.83 Ma, not a measured assignment. Recalculation gives 206Pb/204Pb_i = 17.817981877915678, 207Pb/204Pb_i = 15.576762037367164 and 208Pb/204Pb_i = 37.59403107446067. Radiogenic LTSE ratios are unchanged; reference-initial common-Pb corrections can change."
    },
    {
      "id": "2026-12-05-iolite-placeholders",
      "date": "2026-12-05",
      "title": "Remove zero placeholders and unavailable Th-Pb targets",
      "standards": [
        "IOLITE_A_MAD",
        "IOLITE_A_MCCLURE",
        "IOLITE_Z_PLESOVICE",
        "IOLITE_Z_TEMORA2",
        "IOLITE_Z_GJ1",
        "IOLITE_Z_MANIITSOQ",
        "IOLITE_A_DURANGO",
        "IOLITE_NIST_614_NEW"
      ],
      "importance": "critical",
      "reason": "Removes empty zero placeholders and prevents unsupported Th-Pb targets from being derived for MAD, McClure, Plešovice and Temora2. Supported U-Pb and Pb-Pb systems remain usable.",
      "detail": "Twenty-one zero ratios and eleven zero concentrations were placeholders, not measured zero quantities. They are now absent. Th-Pb is explicitly unavailable for imported MAD, McClure, Plesovice and Temora2, so Studio will not derive Th-Pb from a concordia age. Supported systems remain usable, with an omission notice. GJ1 retains its nonzero Th-Pb value. Concentration values were not taken from uncertainty fields."
    },
    {
      "id": "2026-12-05-nist-fc1-sources",
      "date": "2026-12-05",
      "title": "Clarify NIST and historical FC1 sources",
      "standards": [
        "NIST610",
        "NIST612",
        "FC1"
      ],
      "importance": "documentation",
      "reason": "Corrects the source attribution and caveats for NIST610/612 without changing their numerical assignments. Historical FC1 attribution is superseded by the Swanson-Hysell et al. (2021) update.",
      "detail": "NIST610/612 Pb/U and Pb/Th values came from the Boise compilation, not Woodhead and Hergt. Their numerical assignments are retained, with depleted-uranium and unresolved mass-basis caveats. Historical FC1 compilation attribution was corrected; its current values are superseded by the Swanson-Hysell 2021 update."
    },
    {
      "id": "2026-12-05-fc1-2021",
      "date": "2026-12-05",
      "title": "FC1: adopt Swanson-Hysell et al. (2021)",
      "standards": [
        "FC1"
      ],
      "importance": "critical",
      "reason": "Replaces the Paces & Miller (1993) FC1 assignments with Swanson-Hysell et al. (2021) reference ages and derived weighted-mean radiogenic targets. Recomputed FC1-calibrated U-Pb and Pb-Pb results will change.",
      "detail": "Direct radiogenic ratios are analytical-error-weighted means derived from all ten Table DR1 fractions z18–z27, not published weighted-mean ratios. 206Pb/238U* is 0.1852894162586702 ± 0.000029057328949201066, 207Pb/235U* is 1.944687832672765 ± 0.0005257706056556679 and 207Pb/206Pb* is 0.07611928246989288 ± 0.000009657432370474284 (absolute analytical 2s standard errors, no MSWD inflation). Reference ages are 1095.81 ± 1.14 Ma (full 95% Z uncertainty) and 1098.21 ± 0.25 Ma (analytical 2s). Source ratios retain 238U/235U = 137.88; the modern 137.818 Pb-Pb equivalent is 1097.31 Ma. The assumed 1099 Ma concordia age is removed. Concentrations and unresolved legacy initial Pb are unchanged. Recomputed FC1-calibrated U-Pb and Pb-Pb results change."
    },
    {
      "id": "2026-12-05-fc1-derived-thpb",
      "date": "2026-12-05",
      "title": "FC1: explicit age-derived Th-Pb target",
      "standards": [
        "FC1"
      ],
      "importance": "recommended",
      "reason": "Assigns a provisional Th-Pb target derived from the U-Pb date, assuming Th-Pb concordance. It is not directly measured and carries no assigned uncertainty; the 2021 U-Pb and Pb-Pb assignments are unchanged.",
      "detail": "208Pb/232Th* = 0.05571176661958388 is derived from the 1095.81 Ma U-Pb date using lambda232 = 4.9475e-11 per year. This provisional assignment assumes Th-Pb concordance; it is not measured and has no assigned uncertainty. Paces and Miller (1993), Table 2, provides only a consistency check. All three direct 2021 ratios and both reference ages are retained."
    }
  ]
}
```

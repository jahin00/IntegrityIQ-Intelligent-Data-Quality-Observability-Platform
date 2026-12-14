# Screenshots to capture — IntegrityIQ v8.0.0

Eight shots, all by Jahin on his Windows machine (the real browser/app
window is the visual test). Consistent setup for every shot:

- Launch via **Launch IntegrityIQ.bat**, app window maximised, **light
  theme** (sidebar Theme = Light), zoom 100%.
- Stop any old version fully first; confirm the footer reads **v8.0.0**.
- No personal files, API keys or real customer data in frame — bundled
  samples only.
- Save PNGs into `docs/img/` with the exact filenames below (README links
  01–04 already; add the rest to README/portfolio when captured).
- Crop to the app window only; keep the sidebar + status strip visible —
  they are part of the product story.

| # | File | Screen | Data | Must be visible |
|---|---|---|---|---|
| 01 | `docs/img/01-home.png` | Home (Run Center) | Messy orders sample loaded | One-liner, dataset selector, last run, open actions (4 Critical / 78 verify-first / 4 quarantined), status strip with 97.89 + FAIL |
| 02 | `docs/img/02-gate-issues.png` | Gate & Issues | Messy sample | Gate FAIL banner, score 97.89, 42.4% records affected, dimension scorecard, top of issue register (18 signatures, SLA/overdue) |
| 03 | `docs/img/03-remediation.png` | Fix → Remediation | Messy sample, before applying fixes | Current → suggested + reason rows, safe vs verify-first split, Apply ALL safe fixes + undo controls |
| 04 | `docs/img/04-certification.png` | Certify & Publish → Quarantine & Certification | Messy sample | 199 certified / 4 quarantined, 2.19% value held, reason codes, reconciliation line, certificate panel (REJECTED state is fine — it is the honest demo) |
| 05 | `docs/img/05-rules-contract.png` | Rules & Contract | Messy sample | DQ-001…DQ-016 table with severity/owner/SLA/status, freshness DQ-016, contract download/validate section |
| 06 | `docs/img/06-multi-table.png` | Rules & Contract → Multi-Table Checks | Demo bundle loaded + checks run | 13 check results (6 fail / 1 warning / 6 pass), fan-out factor 1.0495, a MySQL twin query expanded |
| 07 | `docs/img/07-aislewise.png` | Certify & Publish → Aislewise | Retail sample | Revenue 13,366,403.41, churn 70 / at-risk value, Sylhet −31.0%, December index 118 (whichever sub-view shows the most; Executive/Sales preferred) |
| 08 | `docs/img/08-report.png` | HTML certification report in browser | Generated from messy sample | Standalone report: gate decision, score + scorecard, quarantine reconciliation, certificate ID, sign-off line |

Optional 09: dark-theme Home (`docs/img/09-home-dark.png`) to show the
toggle — only if dark grids look clean in your run; if anything looks off,
screenshot it and send it back for fixing instead of publishing it.

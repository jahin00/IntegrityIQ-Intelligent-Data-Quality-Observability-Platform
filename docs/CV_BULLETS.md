# CV bullets — IntegrityIQ (measured numbers only)

## Project title options

- **IntegrityIQ — Local-First Data Quality Gate, with Aislewise Retail BI**
  (Python, pandas, Streamlit, SQLite, MySQL 8.0, Power BI/DAX)
- **IntegrityIQ v8.0 — Data Quality, Governance & Certification Workbench**
- **Aislewise — Retail & E-commerce Business Intelligence Platform**
  (retail module of IntegrityIQ; name picked by Jahin, 14 Dec 2026)

## Bullets (pick 3, keep the numbers exactly as written)

- Built IntegrityIQ, a local-first data-quality gate (Python/pandas/
  Streamlit/SQLite) running intake → profiling → 16-rule catalogue
  (DQ-001…DQ-016) → issue register with owners/SLAs → remediation →
  quarantine → certification, where any Critical issue blocks publishing
  regardless of score; on a 203-row messy sample it detected 116 issues
  (score 97.89, gate FAIL), auto-applied 40 logged safe fixes (score 99.11)
  and held 78 verify-first items for human confirmation instead of
  inventing values, quarantining 4 rows carrying 2.19% of value with an
  exactly reconciled certified/quarantined split.
- Engineered the governance spine: SHA-256 dataset registry/versioning,
  persisted rule configuration with change audit, data contracts enforced
  at intake, decision log with approval/undo restoring originals
  cell-for-cell, certification records with ruleset/evidence hashes and
  expiry, standalone HTML report, and a headless CLI with scheduler exit
  codes (PASS/WARNINGS 0, FAIL 1, INCOMPLETE 2).
- Proved correctness instead of claiming it: seeded-defect benchmark
  precision 0.9431 / recall 1.0000 (680 TP, 41 FP, 0 FN), generated MySQL
  check SQL executed against a database twin matching pandas on 32/32
  comparisons, and 92 automated tests covering lifecycle, undo,
  certification states, planted multi-table defects (FK orphans, join
  fan-out) and hostile-file intake.
- Delivered the Aislewise BI handoff: retail star schema (measured grain, surrogate
  keys, Unknown member) with source-to-warehouse reconciliation at zero
  unexplained difference (4,589 source rows → 4,454 fact + 135 cancelled;
  revenue 13,366,403.41), churn/revenue-at-risk (70 customers,
  1,434,842.93), seasonality and channel-ROI analytics, plus generated
  Power BI DAX measures and a metric dictionary.

## Do not write

- "Live MySQL" / "connected to production database" — SQL is generated and
  parity-executed on a SQLite twin; say exactly that if asked.
- Benchmark precision/recall as real-file accuracy — synthetic separated
  defects.
- A .pbix deliverable until the hand-built report exists
  (docs/PBIX_GUIDE.md) and its numbers are checked.
- Aislewise as a standalone product separate from IntegrityIQ — it is
  the retail module of IntegrityIQ; present it that way.

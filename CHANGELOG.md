# Changelog — IntegrityIQ

## v8.0.0 — Release (14 Dec 2026)
The v8.0 finishing plan is complete: six phases turning the v7.1 governance
layer into a finished, organised, end-to-end product. No engine/detection
change in this release — packaging and documentation only, plus version
strings. Regression lock held throughout: messy sample **97.89 / 116 /
gate FAIL**, quarantine **199/4 (2.19%)**, **78 verify-first**, **99.11**,
86/203 records affected; retail **4,589 rows, revenue 13,366,403.41, 70
high-churn, 1,434,842.93 at risk, Sylhet −31.0%, December index 118**.
Retail module named **Aislewise** — Retail & E-commerce Business
Intelligence Platform (Jahin's pick, 14 Dec 2026; Basketline not chosen).
IntegrityIQ remains the parent platform. **92 tests** passing.

### Phase 6 — Packaging & release (this entry)
- README rewritten in final form (positioning, pipeline, quickstart,
  measured sample results, rules catalogue, honest comparison, limitations).
- New `docs/`: CASE_STUDY, DEMO_SCRIPT (2-min + 7-min), SCREENSHOTS shot
  list, PBIX_GUIDE (hand-build the Power BI report, exact check values),
  ARCHITECTURE, CV_BULLETS (measured numbers only; retail module: Aislewise).
- `LICENSE` (MIT), version 8.0.0 in app footer + `cli.py --version`,
  requirements pinned to tested ranges, stale naming/claims removed.
- Release zips: `integrityiq-complete.zip` + `integrityiq-v8.0.0.zip`,
  fresh-clone simulated (unzip → tests + CLI) before shipping.

### Phases 1–5 (summary; detail in entries below)
1. **Foundations** — SQLite store (dataset registry/SHA-256 versioning,
   persisted rule config + master lists, rule-change audit), data
   contracts, DQ-016 freshness, headless CLI with exit codes.
2. **Workflow & UI** — eight pipeline screens, Home/Run Center, persistent
   status strip, light theme default + dark toggle, dimension scorecard,
   plain naming, empty states.
3. **Governance** — issue register lifecycle, decision log with
   approval/undo, quarantine reason codes + reconciliation invariant,
   certification record + standalone HTML report, gate INCOMPLETE state.
4. **Multi-table & warehouse** — relational checks (PK/FK orphans,
   composite keys, fan-out, header-vs-lines) with MySQL twins; star schema
   measured grain, surrogate keys + Unknown member, source-to-warehouse
   reconciliation at zero unexplained.
5. **Proof & hardening** — seeded-defect benchmark (precision 0.9431 /
   recall 1.0000), SQL parity executed 32/32 (SQLite twin, not live MySQL),
   AI offline fallback + payload preview, hardened intake (Bangla numerals,
   currency, +880), formula-injection-safe exports, localhost binding,
   measured performance table.

### Still open (maintainer-only)
Screenshots (docs/SCREENSHOTS.md), hand-built .pbix (docs/PBIX_GUIDE.md),
visual check on Windows, GitHub push/release.
Live MySQL execution and live AI calls remain untested and unclaimed.

## v8.0 Phase 5 — Proof & Hardening (14 Dec 2026)
Fifth phase of the v8.0 finishing plan. Regression lock held: messy
sample **97.89 / 116 / gate FAIL**, quarantine **199/4 (2.19%)**,
**78 verify-first**, **99.11**; retail **4,589 rows, revenue
13,366,403.41, 70 high-churn, 1,434,843 at risk, Sylhet −31.0%,
December index 118**. Retail module not yet renamed at that phase (named Aislewise 14 Dec 2026). Tests: **92 total**
(8 + 12 + 9 + 18 + 17 + 28).

### Added
- **`benchmark.py` + `BENCHMARK.md`** — seeded-defect benchmark: clean
  synthetic orders (seed 42, 2,000 rows, 0 issues pre-injection), defects
  at known locations, exact (row, column, type) matching. Measured
  **precision 0.9431 / recall 1.0000** (680 TP, 41 FP, 0 FN); 11 types at
  1.0/1.0; outlier precision 0.6667 (zero-qty totals read as IQR outliers,
  documented); 1 timeline-gap flag from the genuine pre-2099 silence.
- **`parity.py` + `PARITY.md`** — generated MySQL check SQL executed
  against a SQLite twin (sample + demo bundle): **32 executed comparisons,
  32 matched, 0 mismatched**. DDL, UPDATE templates and twin-less detectors
  listed per-check as not executed. Explicitly not live MySQL.
- **`intake.py`** — shared hardened intake for app + CLI: empty/header-only
  plain-English refusal (CLI exit 2, never fake PASS), duplicate-header
  renaming with note, BOM/cp1252, Bangla numerals, currency amounts
  (৳/Tk/BDT, whole-cell only), +880 phone recognition, single-column and
  all-null-column safety, intake notes surfaced in UI/CLI.
- **`exports.py`** — formula-injection neutralisation for every CSV/Excel
  export path (downloads, evidence pack, editable workbook, warehouse pack).
- **`perf_benchmark.py`** — full-analysis timing at 10k/50k/100k rows:
  **3.59s / 16.95s / 33.32s** best-of-2 on the build VM (labelled as such);
  UI warns >50k, suggests sample mode/headless >100k.
- **`test_phase5.py`** — 28 checks (benchmark floors at measured values,
  parity, AI fallback/payload, intake fixtures, security, perf smoke).

### Changed
- `ai_story.py` — deterministic offline narrative (labelled, number-verified)
  + exact payload preview; UI shows payload before any external call and
  offers the offline summary beside Generate.
- `dq_engine.py` — day-first date option (`profile_dataframe(dayfirst=)`,
  sidebar toggle + CLI `--dayfirst`, default off); BD-mobile columns typed
  text with `phone (BD mobile)` semantic hint in column stats; SQL
  identifier/literal quoting hardened (doubled backticks, escaped literals)
  for DDL, checks, fix templates and the playground examples.
- `app.py` / `cli.py` — hardened intake, intake notes, zero-row guard,
  large-dataset warnings, formula-safe exports.
- Launcher + `.streamlit/config.toml` — bind **127.0.0.1**, usage stats off.
  `.gitignore` verified covering `*.db`, `runs/`, `.env`; grep audit: no
  code path persists an API key.

### Untested, plainly
Live MySQL execution (SQLite twin only), live AI calls, Windows `.bat`
double-click, visual UI in a real browser, real file-upload interaction
(AppTest cannot drive uploaders).

## v8.0 Phase 4 — Multi-table & Warehouse (14 Dec 2026)
Fourth phase of the v8.0 finishing plan. Regression lock held: messy
sample **97.89 / 116 / gate FAIL**, quarantine **199/4 (2.19%)**,
**78 verify-first**, **99.11**; retail **4,589 rows, revenue
13,366,403.41, 70 high-churn, 1,434,843 at risk, Sylhet −31.0%,
December index 118**. Detection and retail analytics unchanged; retail
module not yet renamed at that phase (named Aislewise 14 Dec 2026).

### Added
- **`relational.py`** — multi-table bundle (max 5 tables) with declared
  relationships: primary-key uniqueness (declared/id-like, composite),
  foreign-key orphans with LEFT JOIN semantics (composite keys; NULL FK
  counted separately, never an orphan), dimension fan-out (affected child
  rows, extra joined rows, multiplication factor), header-vs-lines
  aggregate reconciliation with tolerance and orphan-line count. Every
  check returns a structured result plus a MySQL 8.0 twin query with
  quoted identifiers; `build_sql_pack` emits all twins as one `.sql`.
- **Demo bundle** (`demo_bundle()` + `samples_multitable/*.csv` +
  `generate_multitable_sample.py`): deterministic planted defects —
  customers 50, products 21 (P005 duplicated), orders 100 (4 orphan
  customers, 3 NULL customer FKs, 2 composite region breaks, 6 headers
  +250.00 over their lines), order_items 202 (5 orphan products, 2 lines
  with no order, P005 on exactly 10 lines → items→products LEFT JOIN
  returns 212 rows, factor 1.0495). Ground truth in
  `DEMO_GROUND_TRUTH`, asserted exactly.
- **UI:** Rules & Contract gains a **Multi-Table Checks** sub-view —
  demo-bundle one-click load, CSV/Excel secondary-table upload, optional
  current-dataset table, PK pickers, relationship builder (composite via
  multiselect), optional header-vs-lines setup, results table with
  per-check detail/examples/SQL, `.sql` + CSV downloads, plain empty
  states. Nav map updated in `workflow.py`.
- **Warehouse hardening** (`retail_intel.py`, additive): measured fact
  grain statement (retail sample: one row per order, 4,454 = 4,454
  distinct order_ids; repeated order_ids → one row per order line),
  surrogate keys (`*_sk`) beside natural keys with Unknown member
  (`*_sk = -1`) for NULL/unmatched FKs, source-to-warehouse
  reconciliation (rows and parseable revenue partitioned fact +
  cancelled + invalid; retail unexplained difference 0 rows / 0.00),
  star-schema RI tests (5 FKs, 0 orphans), source-to-target mapping.
  Warehouse pack grows to 12 files (mapping, reconciliation CSV/MD, RI
  tests); Retail → Inventory & Warehouse shows grain, reconciliation,
  RI tests and mapping. DAX measures unchanged (natural keys kept).
- `test_phase4.py` — 17 checks. All suites pass on pandas 2.1 and 3.1
  (8/8 + 12/12 + 9/9 + 18/18 + 17/17); AppTest 45 renders (8 screens +
  sub-views, empty + sample + retail, demo bundle load/run/downloads)
  zero exceptions.

## v8.0 Phase 3 — Governance (14 Dec 2026)
Third phase of the v8.0 finishing plan: findings become a managed
process (`governance.py`, store schema v3 migrated in place). Regression
lock held: **97.89 / 116 / gate FAIL**, quarantine **199/4 (2.19%)**,
**78 verify-first**, **99.11**, 86/203 records affected. Detection
unchanged; retail module not yet renamed at that phase (named Aislewise 14 Dec 2026).

### Added
- **Issue register** (`issues` + `issue_occurrences`): one record per
  fault signature (column + issue type) with severity/owner/SLA due
  date, per-run affected-count trend, lifecycle open → acknowledged →
  in_progress → resolved / accepted_risk. Absent signatures auto-resolve
  (never deleted), returning faults reopen, accepted_risk requires a
  note, overdue flags past the SLA due date. UI in Gate & Issues with
  severity/owner/status filters; CLI syncs the register per recorded run.
- **Decision log** (`decisions` + append-only `decision_events`): safe
  auto-fixes, user-confirmed verify-first values and manual edits as
  proposed → approved/rejected → applied → undone. Verify-first approval
  UI (user supplies the confirmed value — never invented), undo-last and
  undo-all restoring original values exactly, including snapshotted
  duplicate rows.
- **Quarantine reason codes** (`DQ-004: … [Critical]` per row) and an
  asserted reconciliation invariant — source = certified + quarantined
  in rows and measure value (duplicates documented: certified set holds
  them until the DQ-013 fix). Release path verified: fixed Critical rows
  move to certified on re-split.
- **Certification records** (`certifications`): UUID, dataset
  version/hash, ruleset hash, evidence manifest (SHA-256 per file),
  30-day expiry, states CERTIFIED / CONDITIONALLY_CERTIFIED (explicit
  acceptance of listed non-critical exceptions only) / REJECTED
  (Critical can never be bypassed). Validity reads SUPERSEDED (dataset
  changed) / INVALIDATED (rules changed) / EXPIRED. UI in Certify &
  Publish with history.
- **Standalone HTML certification report** (inline CSS, no external
  assets; numbers test-matched to the app) and evidence pack now
  carrying `certification_report.html`, `run_summary.md` and
  `manifest.json`.
- **Gate states** PASS / PASS WITH WARNINGS / FAIL / INCOMPLETE in the
  status strip and CLI (exit 0 / 0 / 1 / 2). Rules evaluate in
  isolation: a throwing rule is status ERROR and the gate INCOMPLETE.
- `test_phase3.py` — 18 checks. All suites pass on pandas 2.1 and 3.1
  (8/8 + 12/12 + 9/9 + 18/18); AppTest 34 renders (8 screens +
  sub-views, empty + sample, certificate issuance, safe-fix decisions,
  evidence-pack build) zero exceptions.

## v8.0 Phase 2 — Workflow & UI (14 Dec 2026)
Second phase of the v8.0 finishing plan. Same engine, same features,
reorganised into the working pipeline. Regression lock held throughout:
messy sample **97.89 / 116 issues / gate FAIL**, quarantine **199/4
(2.19%)**, **78 verify-first** after safe fixes, score **99.11**,
86/203 records affected (42.4%). Detection logic unchanged.

### Added
- `workflow.py` — pure organisation layer: eight-screen `SCREENS`,
  `NAV_MAP` (every legacy view placed exactly once), product one-liner,
  score-vs-gate line, `records_affected`, `next_best_action`, advisory
  `dimension_scorecard` (formula documented; dimension issue counts sum
  to the headline count — sample 48+22+6+34+6 = 116).
- **Home / Run Center** — one-liner, dataset selector, last run from the
  store, open actions (Critical blocking / verify-first remaining /
  quarantined rows), recent datasets and runs; Executive Overview as the
  second Home view.
- **Persistent status strip** on every screen: dataset + version,
  rows × columns, score, gate badge, Critical count, % records affected,
  score-vs-gate explanation, next-best-action button.
- **Dimension scorecard** on Gate & Issues (advisory display only).
- **Empty states** on every screen when no dataset is loaded.
- `test_phase2.py` — 9 known-outcome checks (regression lock, scorecard
  reconciliation/formula, records-affected, theme persistence, nav-map
  completeness, next-action routing). 9/9 pass.

### Changed
- Navigation: flat top tabs → **eight workflow screens** in the sidebar
  (Home · Intake & Profile · Rules & Contract · Gate & Issues · Fix ·
  Certify & Publish · Monitor · Reports & Settings), sub-views per screen,
  only the selected screen renders. Quality Ops split across Rules &
  Contract / Fix (Audit Replay) / Certify & Publish (Quarantine) /
  Monitor (Run History); Issues split Gate & Issues (queue/reading) vs
  Fix → Remediation (edit/apply); Columns split Profile vs Missing Data;
  KPIs & story split KPIs & BI vs Story & AI; session history moved to
  Monitor; AI settings moved to Reports & Settings → Settings.
- **Light theme by default** (off-white/white/slate BI palette,
  `.streamlit/config.toml` base = light) with a sidebar Light/Dark toggle
  persisted in `app_settings`. De-glassed: solid panels, hairline borders,
  no blur/glow, no count-up animations, warp-starfield hero removed.
- Plain naming: Missing Lab → Missing Data, Fix Studio → Remediation,
  Glass Dashboard → Executive Overview, Drift → Data Drift, MySQL Pack →
  SQL & Warehouse Pack, Certification ZIP → Certification Evidence Pack
  (download file renamed accordingly).
- pandas 3 fix: `apply_fixes` (and manual-edit saves in the app) cast
  string-dtype columns to object before writing mixed fix values — the
  audit replay crashed on a fresh pandas 3 install; regression exact on
  pandas 2.1 and 3.1.


## v8.0 Phase 1 — Foundations (14 Dec 2026)
First phase of the v8.0 finishing plan (four-AI review: ChatGPT, Gemini,
Claude, DeepSeek). Regression lock held throughout: messy sample
**97.89 / 116 issues / gate FAIL**, quarantine **199/4 (2.19%)**,
**78 verify-first** remaining after safe fixes, score **99.11**.
`dq_engine.py` detection logic unchanged.

### Added
- `store.py` — SQLite store schema v2 in the existing
  `integrityiq_history.db` (migrated in place; v7.1 run history intact):
  `schema_version`, `datasets`, `dataset_versions` (SHA-256 registry —
  identical re-upload = same version, changed data = new version;
  metadata/schema/hash only, no raw rows), `rule_configs`,
  `reference_lists`, `rule_change_audit`, `app_settings`.
- `contract.py` — data contracts: build from a known-good frame,
  JSON/YAML export/import (PyYAML; JSON works without it), intake
  validation (missing required column = Critical, named; type mismatch;
  null in non-nullable; numeric range breach) and schema diff.
  No expression evaluation — contracts are data.
- **DQ-016 freshness** rule (newest primary-date record vs configurable
  `max_age_days`, default 30; future-dated newest record = fresh, DQ-007
  covers future dates). Governance view only — headline unchanged.
- `cli.py` — headless `run` (score/issues/gate/rules/freshness, dataset
  registration + run recording, optional `report.json`, exit codes
  0 PASS / 1 FAIL / 2 error) and `contract` drafting commands.
  Reproduces the golden numbers on the bundled sample, exit 1.
- `test_phase1.py` — 12 known-outcome checks (persistence, audit,
  versioning, contract, freshness, CLI, v7.1 history). 12/12 pass.
- `.gitignore`, `.env.example`; `pyyaml` added to requirements.

### Changed
- pandas 3 compatibility: null-like normalisation used `dtype == object`,
  which misses pandas 3's string dtype and silently changed the sample
  regression (97.94/108) on a fresh install. Fixed to `is_string_dtype`
  in app/CLI/engine/test intake — regression exact on pandas 2.1 and 3.1.
- Quality Ops tab: loads persisted rule settings + saved master lists,
  master-list **file upload** (CSV/TXT) beside paste, freshness max-age
  input, **Save rule settings + master list** button (writes rule-change
  audit), dataset name/version/hash caption, data-contract
  download + validate section. All other tabs unchanged.
- Dataset registration runs alongside run-history recording on load.

## v7.1 — Quality Ops (13 Dec 2026)
Governance layer over the unchanged engine (`quality_ops.py`): rules
engine DQ-001…DQ-015 (severity/owner/SLA/thresholds, enable/disable,
identifier-uniqueness + referential-integrity rules), SQLite run-history
monitoring (new/recurring/resolved signatures), quarantine flow
(sample 199 certified / 4 quarantined, 2.19% of value), diff & audit
replay (116 → 78 issues, 97.89 → 99.11), metric dictionary, PSI drift
advisory, validation suite 8/8. Regression: 97.89 / 116 / gate FAIL.

## Earlier
- v7.0 Retail & E-commerce Intelligence — now **Aislewise** (star schema, RFM churn,
  seasonality, channel ROI, inventory, warehouse + DAX packs).
- v6.x Glass command-centre dashboard, auto-KPI + Power BI starter pack,
  Deep Analytics, software-mode launchers.
- v5.x Editable Issues/Columns, drift vs baseline, export centre;
  paired date-order + timeline-gap checks.

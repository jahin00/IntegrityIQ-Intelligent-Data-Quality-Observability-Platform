# IntegrityIQ — a local-first data-quality gate

**IntegrityIQ decides whether a dataset is fit to publish, shows why, helps
fix it safely, and issues a certificate.** Upload a CSV/Excel file and it runs
the full operation a business data team runs — intake, profiling, a quality
gate, an issue register with owners and SLAs, remediation that refuses to
invent values, quarantine, certification with tamper-evident evidence, and
monitoring over time — then hands the certified data to **Aislewise**,
its retail module (Retail & E-commerce Business Intelligence Platform),
— star schema,
MySQL 8.0 checks and Power BI DAX. Everything runs on your machine; raw rows
never leave it.

**Python · pandas · Streamlit · Plotly · SQLite · MySQL 8.0 (generated SQL) ·
Power BI (DAX + warehouse packs)** · v8.0.0

![Home / Run Center](docs/img/01-home.png)
![Gate & Issues — score, gate, dimension scorecard](docs/img/02-gate-issues.png)
![Remediation — current → suggested, verify-first](docs/img/03-remediation.png)
![Certification — quarantine split and certificate](docs/img/04-certification.png)

> Screenshots are captured by the maintainer — see
> [docs/SCREENSHOTS.md](docs/SCREENSHOTS.md) for the shot list. Until then
> these image links are placeholders.

## Why it exists

Most portfolio "data cleaning" projects delete rows and call the result clean.
IntegrityIQ is built around the opposite discipline:

- **Score = health, Gate = policy.** A dataset can score 97.89/100 and still
  **FAIL** publishing because one Critical issue (a negative price) blocks it.
  An average must never hide a financial error.
- **Verify-first, never invent.** Safe fixes (trim whitespace, standardise
  `dhaka`/`DHAKA` → `Dhaka`, median/mode fills with reasons, exact duplicates)
  auto-apply with a full decision log and undo. A missing name, email or date
  is **never fabricated** — it is routed to a human with the reason stated.
- **Evidence, not assertions.** Every run is registered by SHA-256, every
  certificate carries a ruleset hash and a per-file evidence manifest, and
  detection accuracy is *measured* (seeded-defect benchmark) rather than
  claimed.

## Key capabilities

- **Intake & profiling** — CSV/Excel, hardened intake (BOM/cp1252, duplicate
  headers, Bangla numerals, `৳`/`Tk`/`BDT` amounts, +880 mobile recognition,
  day-first date toggle), type + semantic detection, auto-detected KPIs with
  formula/source/confidence, deep analytics (distribution shape, entropy,
  concentration/HHI, correlations, missing-data structure).
- **Rules & contract** — formal catalogue **DQ-001…DQ-016** (definition,
  severity, owner, SLA, fix policy, tunable threshold, enable/disable),
  persisted across restarts with a rule-change audit log; master-list
  referential checks (DQ-015, paste or upload); freshness (DQ-016); a
  **data contract** (JSON/YAML) drafted from a known-good file and enforced
  at intake — a renamed column fails by name. **Multi-table checks** across
  up to 5 tables: PK uniqueness, FK orphans (composite keys; NULL FK counted
  separately, never an orphan), dimension fan-out, header-vs-lines
  reconciliation — each with its MySQL twin query.
- **Gate & issues** — five-dimension scorecard (completeness, validity,
  uniqueness, consistency, timeliness; counts sum to the headline issue
  count), % of records affected, and a durable **issue register**
  (open → acknowledged → in progress → resolved / accepted-risk-with-note,
  SLA due dates, overdue flags, auto-resolve/reopen across runs).
- **Fix** — Remediation (`current → suggested` + reason + owner for every bad
  value), Missing Data column-wise/row-wise/editable with per-column
  downloads, verify-first approval with a user-confirmed value, decision log
  with **undo last / undo all** restoring the original cell-for-cell, and
  Audit Replay (before/after diff before anything is applied).
- **Certify & publish** — quarantine with per-row reason codes and an
  asserted reconciliation invariant (**source = certified + quarantined**,
  rows and value); certification record (UUID, dataset + ruleset hashes,
  30-day expiry, CERTIFIED / CONDITIONALLY_CERTIFIED / REJECTED —
  acceptance can never bypass a Critical; SUPERSEDED/INVALIDATED if data or
  rules change); standalone HTML report; Certification Evidence Pack ZIP
  with `manifest.json` SHA-256 hashes. **Aislewise** (the retail module of
  IntegrityIQ — Retail & E-commerce Business Intelligence Platform): churn tiers
  and revenue at risk, declining regions, seasonality index, channel ROI
  (only when ad spend exists), inventory months-of-cover — over a star
  schema with measured grain, surrogate keys, Unknown member and
  source-to-warehouse reconciliation (zero unexplained). MySQL 8.0 pack
  (DDL, checks, reviewed UPDATE templates) and Power BI starter/warehouse
  packs (DAX measures, metric dictionary, data dictionary).
- **Monitor** — SQLite run history, score trend, new/recurring/resolved
  signatures, PSI data-drift advisory, baseline-file comparison.
- **Story & AI** — deterministic offline narrative (no key, no network), or
  OpenAI / Grok / Ollama over an **aggregate-only insight pack** — raw rows
  are never sent, the exact payload is previewable before any call, and a
  number verifier flags any figure in the AI text that cannot be traced to
  the pack. Keys are read at runtime and never saved.
- **Headless CLI** — the same pipeline for scheduling, with scheduler-grade
  exit codes (below).

## Pipeline

```mermaid
flowchart LR
    A[Intake<br/>upload + contract] --> B[Profile<br/>types, KPIs]
    B --> C[Rules<br/>DQ-001…016]
    C --> D{Quality gate<br/>any Critical?}
    D -->|FAIL| E[Issue register<br/>owner + SLA]
    E --> F[Fix<br/>safe auto / verify-first]
    F --> G[Re-validate]
    G --> D
    D -->|PASS / WARNINGS| H[Quarantine split<br/>certified vs held]
    H --> I[Certificate<br/>+ evidence pack]
    I --> J[Publish<br/>star schema · MySQL · DAX]
    J --> K[Monitor<br/>history · drift]
    K -.next file.-> A
```

The eight app screens follow this order: **Home → Intake & Profile →
Rules & Contract → Gate & Issues → Fix → Certify & Publish → Monitor →
Reports & Settings**, with a persistent status strip (dataset + version,
score, gate badge, Critical count, % records affected, next-best-action).

## Quickstart

### Windows (desktop-app mode, works offline after first run)

1. Double-click **`Launch IntegrityIQ.bat`** — first run creates a private
   environment and installs dependencies (internet once); later runs are
   fully offline. The app opens in its own window (Edge/Chrome app mode),
   bound to `127.0.0.1:8501`.
2. **`Make Desktop Shortcut.bat`** puts an IntegrityIQ icon on the Desktop.
3. **`Stop IntegrityIQ.bat`** shuts the background engine down.
4. In the sidebar pick **Messy orders sample** or **Retail sample**, or
   upload your own CSV/Excel.

### Terminal (any OS)

```bash
cd integrityiq-complete
python -m venv .venv && .venv/bin/pip install -r requirements.txt   # Windows: .venv\Scripts\pip
.venv/bin/streamlit run app.py
```

### Headless CLI (scheduling / CI)

```bash
python cli.py run --input orders.csv [--contract contract.json] [--out reports/]
python cli.py contract --input orders.csv --out contract.json   # or .yaml
python cli.py --version
```

Exit codes: **0** PASS / PASS WITH WARNINGS · **1** FAIL (or Critical
contract violation) · **2** INCOMPLETE (a rule itself errored — an unchecked
dataset never passes) or input error. On the bundled messy sample the CLI
reproduces **97.89 / 116 issues / FAIL** and exits **1**.

## Sample results (measured, reproducible)

Bundled messy-orders sample (203 rows, defects planted on purpose):

| Measure | Value |
|---|---|
| Quality score | **97.89 / 100** |
| Issues detected | **116** (4 Critical, 62 High, 29 Medium, 21 Low) |
| Gate | **FAIL** — blocked by Critical issues |
| Records affected | 86 / 203 = **42.4%** |
| After safe fixes | score **99.11**, 116 → **78** issues (all verify-first), 40 changes logged |
| Quarantine split | **199 certified / 4 quarantined**; 71,185.35 of 3,247,325.36 held (**2.19%**) |
| Revenue as-is vs trusted | 3,247,325.36 vs 2,447,564.64 (−24.6%); leader Sylhet 692,412.79 (22.3%, standardised groups) |

Bundled Aislewise retail sample (4,589 orders, 2025, planted patterns):
revenue **13,366,403.41** over 4,454 live orders (135 cancelled excluded,
reconciliation unexplained = 0), **70** high-churn customers,
**1,434,842.93** revenue at risk, Sylhet **−31.0%** (last 3m vs prior 3m),
December seasonality index **118**, channel ROI Website 1,475% / WhatsApp
640% / Facebook 289%.

Proof artefacts (regenerate any time):

| Proof | Result | How |
|---|---|---|
| Seeded-defect benchmark | **precision 0.9431, recall 1.0000** (680 TP, 41 FP, 0 FN; 11 detector types at 1.0/1.0) | `python benchmark.py` → [BENCHMARK.md](BENCHMARK.md) |
| SQL parity | **32 executed comparisons, 32 matched, 0 mismatched** (SQLite twin — *not* live MySQL, stated in the report) | `python parity.py` → [PARITY.md](PARITY.md) |
| Performance | full analysis 10k rows **3.59s**, 50k **16.95s**, 100k **33.32s** (build VM, best of 2; your laptop will differ) | `python perf_benchmark.py` |
| Tests | **92 checks**, all passing (below) | six suites |

## Rules catalogue (summary)

| ID | Rule | Severity | Fix policy |
|---|---|---|---|
| DQ-001 | Required values present | High | mixed |
| DQ-002 | Values parse as their detected type | High | verify-first |
| DQ-003 | Email addresses are well-formed | Medium | mixed |
| DQ-004 | Business-positive fields are never negative | **Critical** | verify-first |
| DQ-005 | Quantity at least 1 on a transaction line | High | verify-first |
| DQ-006 | Values inside the normal range (IQR) | Medium | verify-first |
| DQ-007 | No future-dated records | High | verify-first |
| DQ-008 | No stray whitespace in categories | Low | safe |
| DQ-009 | One written form per category | Low | safe |
| DQ-010 | Cross-field arithmetic holds (total = price × qty) | High | verify-first |
| DQ-011 | End date not before start date | **Critical** | verify-first |
| DQ-012 | No unexplained timeline silence | Medium | verify-first |
| DQ-013 | No exact duplicate records | High | safe |
| DQ-014 | Identifier values are unique | High | verify-first |
| DQ-015 | Foreign keys exist in their master list | High | verify-first |
| DQ-016 | Data is fresh (newest record within max age) | High | verify-first |

Each rule also carries an owner role, SLA (Critical 4h · High 24h · Medium
72h · Low 1 week) and a tunable tolerated-failure threshold. Disabling a
rule removes it from the rule pass-rate, never from the evidence, and never
changes the headline score or gate.

## Data contract example

Drafted from a known-good file (`python cli.py contract …`), reviewed by a
human, then enforced on future files. Contracts are data only — nothing in
them is executed.

```yaml
contract: messy_orders
version: 1
dataset:
  grain: one row per record (confirm and edit)
schema:
  required_columns: [order_id, customer_name, email, city, category,
                     product_price, quantity, total_amount, order_date,
                     payment_method]
  columns:
    order_id:      {type: numeric,     nullable: false, min: 1001.0, max: 1200.0}
    email:         {type: email,       nullable: true}
    product_price: {type: numeric,     nullable: true}
    order_date:    {type: date,        nullable: true}
    # …one entry per column
gate:
  block_on: [critical]
  min_score: 95.0
```

A missing/renamed required column is a **Critical violation named
explicitly**, with a schema diff (added / missing / type-changed).

## How it differs from Great Expectations / Soda / dbt / Monte Carlo

Honestly: those are mature specialist products and IntegrityIQ does not
replace any of them. Great Expectations and Soda are code/YAML-first
validation frameworks for engineering pipelines; dbt tests transformations
inside a warehouse; Monte Carlo is a hosted observability platform.
IntegrityIQ borrows their core ideas — expectation-style rules, data
contracts, store-failures quarantine, freshness/volume/schema monitoring —
and packages them as **one local, no-code, end-to-end workbench** a data
analyst can run on a laptop against a file, including the parts those tools
leave to you: remediation with approval/undo, quarantine with reason codes,
certification evidence, and the BI handoff (star schema, MySQL, DAX). No
cloud account, no warehouse, no raw data leaving the machine.

## Architecture

Modular monolith, engine separated from UI so the CLI and tests drive the
same code as the app. Full detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

```
app.py            Streamlit UI — 8 workflow screens, status strip
cli.py            headless run/contract, exit codes
dq_engine.py      profiling, scorecard, detection, fixes, MySQL generation
quality_ops.py    DQ-001…016 rules, quarantine, audit replay, drift, metric dictionary
governance.py     gate states, issue register, decision log, certification, HTML report
store.py          SQLite store: dataset registry/versioning, rule config, audit
contract.py       data contracts (JSON/YAML), validation, schema diff
relational.py     multi-table checks + MySQL twins, planted-defect demo bundle
retail_intel.py   Aislewise retail BI, star schema, reconciliation, DAX
intake.py         hardened file intake (shared app + CLI)
exports.py        formula-injection-safe CSV/Excel
ai_story.py       aggregate insight pack, providers, number verifier, offline fallback
workflow.py       navigation map, dimension scorecard, next-best-action
benchmark.py · parity.py · perf_benchmark.py   proof artefacts
```

Runtime state lives in `integrityiq_history.db` beside the app (SQLite,
metadata/schema/hashes only — **never your rows**; delete it to reset).
The app binds `127.0.0.1` only, usage stats off, exports neutralise
spreadsheet formula injection, generated SQL quotes identifiers so a hostile
column header stays inert, and AI keys are read at runtime and never saved.

## Testing

92 known-outcome checks across six suites — run any or all:

```bash
python test_validation_suite.py   #  8 — corrupted-dataset proof + sample regression
python test_phase1.py             # 12 — persistence, versioning, contracts, CLI
python test_phase2.py             #  9 — nav map, scorecard, records-affected
python test_phase3.py             # 18 — register lifecycle, undo, certification, INCOMPLETE
python test_phase4.py             # 17 — planted multi-table defects, warehouse reconciliation
python test_phase5.py             # 28 — benchmark floors, parity, intake, security
```

Verified on pandas 2.1 and 3.1. The messy-sample regression
(**97.89 / 116 / FAIL / 199-4 / 2.19% / 78 verify-first / 99.11**) and the
Aislewise retail numbers above are locked by these suites.

## Limitations (stated, not hidden)

- **Single headline dataset** at a time; cross-table integrity is checked in
  the Multi-Table bundle (≤5 tables), not by joining the headline analysis.
- **SQL is generated, parity-executed on a SQLite twin** — a live MySQL run
  is the final proof and is not claimed. UPDATE templates are review-only by
  design; nothing writes back to a database automatically.
- **No .pbix is generated** (programmatic .pbix is fragile). The warehouse
  pack + DAX + [docs/PBIX_GUIDE.md](docs/PBIX_GUIDE.md) are the handoff; the
  report itself is hand-built in Power BI Desktop.
- **Benchmark is synthetic** separated defects; overlapping real-world
  defects can mask each other. It is not a real-file accuracy claim.
- Median/mode fills are *suggestions with reasons*, not truth. Performance
  is comfortable to ~50k rows interactively (warns above; headless CLI or
  sample mode above 100k).
- Local single-user tool: no auth, RBAC, cloud hosting or scheduling daemon
  (schedule `cli.py` with Task Scheduler/cron). AI live calls need your own
  key or a local Ollama; the offline narrative needs neither.

## Docs

- [docs/CASE_STUDY.md](docs/CASE_STUDY.md) — problem, decisions, measured results
- [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md) — 2-minute and 7-minute walkthroughs
- [HOW-TO-DEMO.md](HOW-TO-DEMO.md) — interview talk track + honest answers
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · [docs/PBIX_GUIDE.md](docs/PBIX_GUIDE.md) · [docs/SCREENSHOTS.md](docs/SCREENSHOTS.md) · [docs/CV_BULLETS.md](docs/CV_BULLETS.md)
- [BENCHMARK.md](BENCHMARK.md) · [PARITY.md](PARITY.md) · [CHANGELOG.md](CHANGELOG.md)

## Licence

MIT — see [LICENSE](LICENSE). Copyright © 2026 Jahin Ahnaf Tasin.

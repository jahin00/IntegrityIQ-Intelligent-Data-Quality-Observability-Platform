# Case study — IntegrityIQ: a data-quality gate that refuses to invent data

## The problem

Business reporting fails quietly. A file arrives with negative prices,
duplicate rows, `dhaka`/`DHAKA`/`Dhaka` as three separate cities, totals that
don't equal price × quantity — and a dashboard publishes anyway, because the
average quality "looks fine". The usual portfolio response is a cleaning
script: drop the bad rows, fill the blanks, show a chart. That approach
destroys evidence and, worse, fabricates records — a mode-filled email
attaches one customer's address to another customer.

I wanted to build the thing a data team actually operates: not a checker,
but a **gate** — a repeatable process that decides whether a dataset is fit
to publish, shows exactly why, helps fix what is safely fixable, holds the
rest with reasons, and issues a certificate someone can audit later.

## Constraints

- **Local-first.** The data this is aimed at (orders, customer records,
  healthcare-adjacent extracts) should not need a cloud account to be
  checked. Everything runs on one laptop, offline after install; the AI
  layer, when used at all, receives aggregates only.
- **No silent mutation.** Every change must be proposed with a reason,
  recorded, and reversible. Anything the system cannot know — a name, an
  email, a date — it must refuse to invent.
- **Honest numbers.** Every figure shown to a user, a manager or a recruiter
  had to be reproducible from a test, a benchmark or a reconciliation — not
  estimated, not rounded into a story.

## Decisions and trade-offs

**Critical blocks publishing, whatever the score.** The headline score is a
health average; the gate is policy. On the bundled messy sample the score is
97.89/100 and the gate still FAILs, because four negative prices are
Critical. Showing both numbers together — with "% of records affected"
(86/203 = 42.4%) beside them — is the product's central honesty mechanism:
a high score can never launder a financial error. The gate also has an
INCOMPLETE state: if a rule itself errors, the dataset is *unchecked*, and
an unchecked dataset never passes.

**Verify-first remediation.** Safe fixes (whitespace, category case,
median/mode fills, exact duplicates) auto-apply into a decision log with
undo that restores the original cell-for-cell, duplicates included.
Verify-first items need a human-confirmed value typed in, or a rejection
that changes nothing. This is slower than auto-imputing everything — that
is the point. The 78 verify-first items left after safe fixes on the sample
are exactly the human queue a real team would work.

**Quarantine instead of deletion.** Rows carrying Critical issues are held
with per-row reason codes (`DQ-004: Invalid value (negative) in
product_price [Critical]`); the certified remainder moves forward. The
split must reconcile — source = certified + quarantined, rows *and* value,
asserted in code (sample: 203 = 199 + 4; 3,247,325.36 = 3,176,140.01 +
71,185.35). Certification then records dataset hash, ruleset hash, evidence
manifest and expiry, and turns SUPERSEDED/INVALIDATED if data or rules
change afterwards. Conditional certification exists for warnings, but
acceptance can never bypass a Critical.

**Spine before breadth.** An external four-model review (ChatGPT, Gemini,
Claude, DeepSeek) agreed the early versions had breadth without a spine:
session-state features, unpersisted config, generated-but-unexecuted SQL.
v8.0 therefore spent five phases on foundations before packaging — dataset
registry with SHA-256 versioning, persisted rule config with a change audit
(the audit trail previously covered data fixes but not rule edits), data
contracts enforced at intake, an issue register lifecycle, multi-table
relational checks with fan-out detection, and proof artefacts. **Aislewise**, the retail
BI module of IntegrityIQ (Retail & E-commerce Business Intelligence
Platform), became a downstream pack that consumes certified data, not a
second product.

**Proof over claims.** Detection accuracy is measured with a seeded-defect
benchmark: clean synthetic orders, defects injected at known locations,
exact (row, column, type) matching — precision 0.9431, recall 1.0000, with
the false positives explained (zero-quantity totals legitimately read as
IQR outliers) rather than tuned away. Generated SQL is executed against a
database twin and every count compared with pandas: 32/32 matched, with the
non-executable parts (DDL, review-only UPDATEs, regex/IQR detectors) listed
instead of claimed. It says plainly that live MySQL is the final proof not
yet run.

## Results

On the messy sample: 116 issues found, gate FAIL, safe fixes lift the score
97.89 → 99.11 leaving a 78-item human queue, 2.19% of value quarantined.
On the Aislewise retail sample (4,589 orders): revenue 13,366,403.41 reconciled to
the source with zero unexplained difference, 70 high-churn customers
carrying 1,434,842.93 at risk, a −31.0% declining region, December
seasonality index 118 — each planted pattern found by the analysis, each
number locked by tests. 92 automated checks cover governance lifecycle,
undo, certification states, planted multi-table defects, hostile-file
intake (Bangla numerals, currency amounts, cp1252, duplicate headers) and
formula-injection-safe exports. Full analysis runs ~3.6s at 10k rows,
~33s at 100k (build VM).

## What I'd do differently

Start with the persistent spine (registry, contracts, decision log) before
the analytics breadth — retrofitting governance under a feature-rich UI cost
more than building it first. Measure detection accuracy from the first
detector, not phase five. And name the retail pack early: it stayed
unnamed until Jahin picked **Aislewise** on 14 Dec 2026, which delayed
screenshots and repo polish.

## Stack

Python, pandas, Streamlit, Plotly, SQLite (metadata store), MySQL 8.0
(generated checks/DDL with executed parity), Power BI DAX + star-schema
warehouse packs, optional OpenAI/Grok/Ollama over aggregate-only payloads
with post-generation number verification. Windows desktop-app launcher,
headless CLI with scheduler exit codes, MIT licence.

# Demo scripts — IntegrityIQ v8.0.0

Two versions, same numbers. Load the **Messy orders sample** before you start
(sidebar → Data source), light theme, status strip visible. Every number
below is on screen — if a number differs, stop and check; do not improvise.

## 2-minute version

| Time | Click / show | Say |
|---|---|---|
| 0:00 | **Home (Run Center)** | "IntegrityIQ is a local-first data-quality gate. It decides whether a dataset is fit to publish, shows why, helps fix it safely, and issues a certificate. This is a 203-order sample with the mess planted on purpose." |
| 0:20 | Status strip (any screen) | "Score **97.89** — but the gate says **FAIL**. Four negative prices are Critical, and one Critical blocks publishing whatever the average says. Score is health, gate is policy. **86 of 203 records — 42.4%** — carry an issue." |
| 0:45 | **Gate & Issues** | "116 issues, five dimensions that sum back to 116, and behind them **18 fault signatures** in a register — owner, SLA, lifecycle. Nothing gets deleted; resolved faults reopen if they return." |
| 1:05 | **Fix → Remediation**, click **Apply ALL safe fixes** | "Safe fixes apply with a decision log — 40 changes, score **99.11**, and undo restores the file cell-for-cell. The **78 left are verify-first**: the system refuses to invent a name, an email or a date. That refusal is the professional judgment." |
| 1:35 | **Certify & Publish → Quarantine & Certification** | "Operations can't stop, so the 4 Critical rows are quarantined with reason codes and **199 certified rows** move forward — **2.19%** of value held, split reconciles exactly. Issue a certificate now and it records **REJECTED** — acceptance can never bypass a Critical." |
| 1:55 | Close | "Same pipeline headless via `cli.py` for scheduling, accuracy measured by a seeded benchmark — recall 1.0, precision 0.943 — and generated SQL executed and matched 32 of 32. Proof, not promises." |

## 7-minute version

| Time | Click / show | Say / prove |
|---|---|---|
| 0:00–0:40 | **Home** + status strip | Problem in one sentence, then score-vs-gate (97.89 vs FAIL, 4 Criticals, 42.4% affected) and the next-best-action button. |
| 0:40–1:20 | **Intake & Profile** | Types/semantics auto-detected; KPIs with formula + confidence; revenue as-is **3,247,325.36** vs trusted **2,447,564.64** — "the gap is the flagged rows, that's the risk in money"; leader **Sylhet 692,412.79 (22.3%)** on standardised groups, not Cumilla on raw spellings. |
| 1:20–2:10 | **Rules & Contract** | DQ-001…DQ-016 catalogue (owner/SLA/threshold), settings persist + rule-change audit, dataset registered by hash. Download the contract: "next month's file is validated against what this dataset promises; a renamed column fails at intake, by name." DQ-016 freshness. |
| 2:10–3:00 | **Gate & Issues** | Dimension scorecard summing to 116; issue register lifecycle, SLA overdue flags, accepted-risk needs a note; business rules a single column can't break alone — **13 rows where total ≠ price × quantity**, date-order, the sample's genuine 138-day timeline gap. |
| 3:00–4:00 | **Fix** (Remediation → Missing Data → Audit Replay) | Current → suggested + reason; verify-first approval (type a confirmed value, or reject); Apply ALL safe fixes → 40 logged decisions, 116 → 78, 97.89 → 99.11, undo; Missing Data per-column download (email worst, 12 missing); Audit Replay diff before applying anything. |
| 4:00–4:45 | **Certify & Publish → Quarantine & Certification** | Reason codes, 203 = 199 + 4 and value reconciliation asserted; Issue certificate → **REJECTED** while Criticals remain; HTML report standalone; Evidence Pack with manifest SHA-256 hashes. |
| 4:45–5:45 | **Rules & Contract → Multi-Table Checks** (Load demo bundle → Run) then **Retail sample → Certify & Publish → Aislewise** | Planted relational defects: 4 orphan customers, 3 NULL FKs counted separately, composite-key breaks, duplicated product → fan-out **212 rows from 202** ("join then sum and you've invented money"), 6 headers +250 over their lines; every check with MySQL twin. Aislewise (IntegrityIQ retail module): revenue **13,366,403.41**, **70** high-churn / **1,434,842.93** at risk, Sylhet **−31.0%**, December index **118**, warehouse reconciliation zero unexplained. |
| 5:45–6:30 | **Certify & Publish → SQL & Warehouse Pack / Downloads** | MySQL DDL + `IS NULL` checks + duplicate `GROUP BY … HAVING` + reviewed UPDATE templates; Power BI starter/warehouse packs with DAX + metric dictionary. Say plainly: "The .pbix is hand-built from this pack — guide included; generated SQL parity was executed on a SQLite twin, 32/32, live MySQL is the final proof." |
| 6:30–7:00 | **Monitor** + **Reports & Settings → Story & AI** | Run history new/recurring/resolved; PSI drift advisory (never touches the score); AI payload preview — aggregates only, key not in payload — offline summary first, then provider + number verifier. Close with benchmark/parity/test counts (**92 tests**) and what you'd build next. |

## If asked

Use the honest answers in [HOW-TO-DEMO.md](../HOW-TO-DEMO.md) — including
what **not** to claim (live MySQL, benchmark as real-file accuracy,
auto-fixes as "correct values").

# Architecture — IntegrityIQ v8.0.0

Modular monolith: one local process, engine separated from UI so the app,
the CLI and the tests all drive the same code. No microservices, no cloud,
no auth — deliberately (see README limitations).

## Layers

```
┌ Presentation ────────────────────────────────────────────────────┐
│ app.py        Streamlit, 8 workflow screens, status strip,       │
│               light/dark theme, only the selected screen renders │
│ cli.py        headless run/contract, exit codes 0/1/2            │
├ Application ─────────────────────────────────────────────────────┤
│ workflow.py   nav map, dimension scorecard, records-affected,    │
│               next-best-action                                   │
│ governance.py gate states, issue register, decision log,         │
│               certification, HTML report, evidence pack          │
├ Engines ─────────────────────────────────────────────────────────┤
│ dq_engine.py    profiling, scorecard, detection, fixes, KPIs,    │
│                 deep analytics, MySQL generation                 │
│ quality_ops.py  DQ-001…016 evaluation, quarantine, audit replay, │
│                 PSI drift advisory, metric dictionary            │
│ relational.py   multi-table PK/FK/fan-out/reconciliation checks  │
│ retail_intel.py Aislewise retail BI, star schema, DAX      │
│ contract.py     data contracts: build/validate/schema diff       │
│ ai_story.py     aggregate insight pack, providers, verifier,     │
│                 deterministic offline narrative                  │
├ Infrastructure ──────────────────────────────────────────────────┤
│ intake.py     hardened CSV/Excel intake (app + CLI shared)       │
│ exports.py    formula-injection-safe CSV/Excel writers           │
│ store.py      SQLite metadata store + migrations                 │
└──────────────────────────────────────────────────────────────────┘
Proof: benchmark.py (seeded precision/recall) · parity.py (SQL executed
vs pandas) · perf_benchmark.py (10k/50k/100k timing) · 92 tests, 6 suites.
```

Design rules that hold across layers:

- **Detection never mutates.** Fixes are proposals → decisions → applied
  changes, each recorded; undo restores originals exactly.
- **Governance views never change the headline.** Rules evaluation, drift
  advisory and dimension scorecard explain the score/gate; they do not move
  them. Disabling a rule removes it from the pass-rate, never the evidence.
- **Rule isolation.** A rule that throws is marked ERROR and the gate
  becomes INCOMPLETE — an unchecked dataset never passes.
- **Verify-first.** Identity/date/outlier values are never invented;
  approval requires a human-confirmed value.

## Pipeline (7 stages, 8 screens)

Intake (contract enforced, dataset registered by SHA-256) → Profiling →
Quality Gate (score vs policy; any Critical blocks) → Triage (issue
register: owner, SLA, lifecycle) → Remediation (safe auto / verify-first,
decision log, undo) → Re-validation → Certification (quarantine split,
certificate, evidence pack) → Publish (star schema, MySQL pack, DAX) →
Monitor (run history, drift, baseline comparison).

## Data model (SQLite, `integrityiq_history.db`)

Metadata only — **raw uploaded rows are never stored**. Schema v3, migrated
in place from earlier versions; delete the file to reset.

| Table | Holds |
|---|---|
| `schema_version` | migration level |
| `datasets` / `dataset_versions` | registry: name, source file, SHA-256 of canonical data, version no, rows/cols, schema JSON (identical re-upload = same version; changed data = new version) |
| `dq_runs` | run history: dataset, score, gate, issue counts by severity, signatures |
| `rule_configs` | persisted DQ rule enabled/threshold/severity/owner/SLA |
| `rule_change_audit` | every rule edit, old → new, timestamped |
| `reference_lists` | saved DQ-015 master lists |
| `issues` / `issue_occurrences` | register: signature (column + type), severity, owner, first/last seen run, status, SLA due, resolved run, note; per-run affected counts |
| `decisions` / `decision_events` | every fix: row/column, old → new, kind (auto/verify/manual), status (proposed/approved/rejected/applied/undone), append-only event history |
| `certifications` | cert UUID, dataset version + hash, ruleset hash, score/gate/state, clean/quarantined counts + values, evidence manifest, issued/expiry |
| `app_settings` | theme mode and other persisted preferences |

## Security & privacy

- **Local-first:** Streamlit binds `127.0.0.1` only (config + launcher),
  usage stats off, works offline; Ollama path keeps even AI on-machine.
- **AI boundary:** providers receive an aggregate insight pack only — no
  raw rows, names or emails. The exact payload is previewable in the UI
  before any call; the API key travels in a header, never in the payload,
  and is never saved (read from UI field or environment at runtime).
  Generated narrative is number-verified against the pack; a deterministic
  offline narrative needs no key at all.
- **Export safety:** CSV/Excel writers neutralise formula injection
  (text cells starting `= + - @` are apostrophe-prefixed; real numbers
  untouched) on every download path.
- **SQL safety:** generated MySQL quotes identifiers (doubled backticks)
  and escapes literals — a hostile column header stays one inert
  identifier (tested). UPDATE templates are review-only; nothing writes
  back to a database automatically. The in-app SQL playground is a local
  demo executor over the loaded file, labelled as such.
- **Repo hygiene:** `.gitignore` excludes `*.db`, `runs/`, `.env`, venvs;
  `.env.example` documents optional keys with placeholders only.

## Performance shape

Vectorised pandas detection (whole-column masks, loop only over actual
issues), `@st.cache_data` analysis, single-screen rendering, lazy evidence
pack builds, fragments for AI/SQL panels. Measured full analysis
(build VM): 10k rows 3.59s · 50k 16.95s · 100k 33.32s. UI warns above
50k rows and suggests sample mode / headless CLI above 100k.

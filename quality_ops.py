"""
IntegrityIQ v7.1 — Quality Operations layer
============================================
Implements the not-yet-done suggestions from the ChatGPT + Gemini portfolio
critiques (13 Dec 2026), as a governance layer OVER the existing engine:

1. Reusable Data Quality Rules Engine — formal rule catalogue (DQ-001...),
   each rule with definition, target, severity, owner, SLA and a configurable
   threshold (max failed rows allowed). Rules can be enabled/disabled.
   The rules layer EVALUATES the issues the engine already found; it does not
   change the headline score, issue count or gate. Disabling a rule removes it
   from the rule pass-rate, never from the evidence.
2. Historical run monitoring — SQLite metadata store of analysis runs
   (score, gate, issue counts by severity, issue signatures) with
   new vs recurring vs resolved comparison against the previous run.
3. Quarantine flow — rows carrying Critical issues are quarantined with
   reasons and measure impact; the rest form the certified set (no Critical
   issues). The gate rule is unchanged: any Critical still blocks publishing
   the FULL dataset — quarantine is the operational path around it.
4. Diff & Audit Replay — before/after summary of applying the safe fixes
   (simulated, non-destructive) plus an exportable replay table.
5. Metric dictionary — generated dictionary for the auto-detected KPIs
   (definition, formula, source fields, grain, caveats).
6. Statistical drift advisory — Population Stability Index (PSI) between the
   first and second half of the file (by primary date), per column, with
   plain-language interpretation. ADVISORY ONLY: it never changes the
   headline score or issue count.

Verify-first principle is unchanged throughout: nothing here invents a name,
email or date, and no fix policy is loosened.

v8.0 Phase 1 adds DQ-016 (freshness) to the catalogue. Persistence of rule
config / master lists / dataset registry lives in store.py (same SQLite
file); the run-history functions below are unchanged.
"""

import hashlib
import json
import math
import os
import sqlite3
from datetime import datetime, timezone

import numpy as np
import pandas as pd

# --------------------------------------------------------------------------
# 1. RULES ENGINE
# --------------------------------------------------------------------------
# fix_policy: "safe" = may auto-apply with audit log; "verify-first" = a human
# must confirm against the source before any change (identity/date/outlier/
# business-rule values are never invented or silently rewritten).
RULE_CATALOGUE = [
    {"rule_id": "DQ-001", "name": "Required values present", "issue_type": "Missing value",
     "definition": "No required field is empty. Identity/date fields are verify-first; numeric/category gaps may take a documented statistical fill.",
     "target": "Every column", "severity": "High", "owner": "Data Owner / Steward", "sla_hours": 24, "fix_policy": "mixed"},
    {"rule_id": "DQ-002", "name": "Values parse as their detected type", "issue_type": "Unsupported / invalid format",
     "definition": "Every present value in a numeric/date column can be read as that type; unparseable values are dropped by MySQL/BI tools.",
     "target": "Numeric & date columns", "severity": "High", "owner": "Data Steward", "sla_hours": 24, "fix_policy": "verify-first"},
    {"rule_id": "DQ-003", "name": "Email addresses are well-formed", "issue_type": "Invalid email format",
     "definition": "Email values match a valid address pattern. Trim/lower-case is safe; a guessed address is a false contact.",
     "target": "Email columns", "severity": "Medium", "owner": "Operations", "sla_hours": 72, "fix_policy": "mixed"},
    {"rule_id": "DQ-004", "name": "Business-positive fields are never negative", "issue_type": "Invalid value (negative)",
     "definition": "Price/amount/quantity/age-style fields must be >= 0. A negative is a sign or entry error and blocks publishing.",
     "target": "Positive-hint numeric columns", "severity": "Critical", "owner": "Data Owner", "sla_hours": 4, "fix_policy": "verify-first"},
    {"rule_id": "DQ-005", "name": "Quantity is at least 1 on a transaction line", "issue_type": "Invalid value (zero quantity)",
     "definition": "A zero-quantity order/transaction line is not a real transaction — cancelled line or missed entry.",
     "target": "Quantity columns", "severity": "High", "owner": "Data Owner", "sla_hours": 24, "fix_policy": "verify-first"},
    {"rule_id": "DQ-006", "name": "Values inside the normal range (IQR)", "issue_type": "Outlier",
     "definition": "Numeric values lie within 1.5xIQR of the quartiles. Outside values may be real extremes or typos — verify, never clamp silently.",
     "target": "Numeric columns", "severity": "Medium", "owner": "Analyst", "sla_hours": 72, "fix_policy": "verify-first"},
    {"rule_id": "DQ-007", "name": "No future-dated records", "issue_type": "Date anomaly (future date)",
     "definition": "Record dates are not in the future. Usually a year typo or wrong system date.",
     "target": "Date columns", "severity": "High", "owner": "Data Owner", "sla_hours": 24, "fix_policy": "verify-first"},
    {"rule_id": "DQ-008", "name": "No stray whitespace in categories", "issue_type": "Inconsistent format (whitespace)",
     "definition": "Category values carry no leading/trailing spaces, which would create fake separate groups in GROUP BY.",
     "target": "Categorical/text columns", "severity": "Low", "owner": "Data Steward", "sla_hours": 168, "fix_policy": "safe"},
    {"rule_id": "DQ-009", "name": "One written form per category", "issue_type": "Inconsistent category (case variant)",
     "definition": "The same category is written one way (majority form), so reports do not split one group into two.",
     "target": "Categorical/text columns", "severity": "Low", "owner": "Data Steward", "sla_hours": 168, "fix_policy": "safe"},
    {"rule_id": "DQ-010", "name": "Cross-field arithmetic holds (total = price x qty)", "issue_type": "Cross-field mismatch (total ≠ price × qty)",
     "definition": "Where price, quantity and total fields coexist, total equals price x quantity within tolerance.",
     "target": "Price/quantity/total triple", "severity": "High", "owner": "Analyst", "sla_hours": 24, "fix_policy": "verify-first"},
    {"rule_id": "DQ-011", "name": "End date not before start date", "issue_type": "Date order violation (end before start)",
     "definition": "Paired dates (created/closed, admission/discharge, order/ship...) are in a possible order. An impossible record blocks publishing.",
     "target": "Paired date columns", "severity": "Critical", "owner": "Data Owner", "sla_hours": 4, "fix_policy": "verify-first"},
    {"rule_id": "DQ-012", "name": "No unexplained timeline silence", "issue_type": "Timeline gap (missing period)",
     "definition": "The primary date column has no silence longer than max(30 days, 5x the median gap) — a longer silence usually means a missing extract.",
     "target": "Primary date column", "severity": "Medium", "owner": "Data Engineer", "sla_hours": 72, "fix_policy": "verify-first"},
    {"rule_id": "DQ-013", "name": "No exact duplicate records", "issue_type": "Duplicate row",
     "definition": "No record appears twice verbatim; duplicates double-count revenue and KPIs.",
     "target": "Entire row", "severity": "High", "owner": "Data Steward", "sla_hours": 24, "fix_policy": "safe"},
    {"rule_id": "DQ-014", "name": "Identifier values are unique", "issue_type": None,
     "definition": "Row-identifier columns (order_id, case_id, ticket_id, ...) hold one row per identifier. Entity foreign keys (customer_id, product_id) repeat legitimately and are checked by DQ-015 instead.",
     "target": "Row-identifier columns", "severity": "High", "owner": "Data Owner", "sla_hours": 24, "fix_policy": "verify-first"},
    {"rule_id": "DQ-015", "name": "Foreign keys exist in their master list", "issue_type": None,
     "definition": "Referential integrity: every foreign-key value exists in the supplied master list. Evaluated only when a master list is provided.",
     "target": "Foreign-key columns (when master supplied)", "severity": "High", "owner": "Data Owner", "sla_hours": 24, "fix_policy": "verify-first"},
    {"rule_id": "DQ-016", "name": "Data is fresh (newest record within max age)", "issue_type": None,
     "definition": "Freshness: the newest value in the primary date column is no older than max_age_days (default 30) before the as-of date. Stale data is the most common production failure — the extract simply stopped arriving. A future-dated newest record counts as fresh here (DQ-007 flags future dates separately).",
     "target": "Primary date column", "severity": "High", "owner": "Data Engineer", "sla_hours": 24, "fix_policy": "verify-first"},
]

DEFAULT_MAX_AGE_DAYS = 30

# Row-identifier columns only: customer_id / product_id repeat legitimately on
# transaction lines (they are foreign keys, checked by DQ-015), so uniqueness
# applies to identifiers of the ROW itself (order/case/ticket/invoice/...).
_ROW_ID_HINTS = ("order", "case", "ticket", "invoice", "transaction", "record", "claim", "booking")


def _is_id_like(col: str) -> bool:
    cl = col.lower()
    if cl == "id" or cl.endswith("_id") and any(h in cl for h in _ROW_ID_HINTS):
        return True
    return cl.endswith("id") and any(h in cl for h in _ROW_ID_HINTS)


def identifier_duplicates(df: pd.DataFrame) -> dict:
    """Rows whose identifier value appears more than once, per ID-like column."""
    out = {}
    for c in df.columns:
        if _is_id_like(c):
            s = df[c].dropna().astype(str)
            dup_vals = s[s.duplicated(keep=False)]
            out[c] = {"failed_rows": int(len(dup_vals)),
                      "duplicated_values": sorted(dup_vals.unique().tolist())[:20]}
    return out


def freshness_check(df: pd.DataFrame, types: dict, max_age_days: int = DEFAULT_MAX_AGE_DAYS,
                    as_of=None) -> dict:
    """DQ-016 freshness: newest primary-date value vs the as-of date.

    Returns {evaluated, column, newest, age_days, max_age_days, stale, note}.
    A future-dated newest record has negative age and is FRESH by this rule —
    future dates are DQ-007's concern, not staleness. Not evaluated when the
    dataset has no usable date column.
    """
    from datetime import date as _date
    if as_of is None:
        as_of = _date.today()
    elif isinstance(as_of, str):
        as_of = pd.to_datetime(as_of).date()
    elif hasattr(as_of, "date"):
        as_of = as_of.date()
    date_cols = [c for c, t in (types or {}).items() if t == "date" and c in df.columns]
    if not date_cols:
        return {"evaluated": False, "column": None, "newest": None, "age_days": None,
                "max_age_days": int(max_age_days), "stale": False,
                "note": "No date column detected — freshness cannot be evaluated."}
    primary = next((c for c in date_cols if "creat" in c.lower()), date_cols[0])
    parsed = pd.to_datetime(df[primary], errors="coerce", format="mixed")
    if not parsed.notna().any():
        return {"evaluated": False, "column": primary, "newest": None, "age_days": None,
                "max_age_days": int(max_age_days), "stale": False,
                "note": f"No parseable dates in {primary} — freshness cannot be evaluated."}
    newest = parsed.max().date()
    age = (as_of - newest).days
    stale = age > int(max_age_days)
    if age < 0:
        note = (f"Newest {primary} is {newest} ({-age} day(s) after the as-of date {as_of}) — "
                "fresh by this rule; DQ-007 covers future dates.")
    elif stale:
        note = (f"Newest {primary} is {newest}, {age} day(s) before {as_of} — older than the "
                f"{int(max_age_days)}-day limit. The extract may have stopped arriving.")
    else:
        note = f"Newest {primary} is {newest}, {age} day(s) before {as_of} — within the {int(max_age_days)}-day limit."
    return {"evaluated": True, "column": primary, "newest": str(newest),
            "age_days": int(age), "max_age_days": int(max_age_days),
            "stale": bool(stale), "note": note}


def _evaluate_one_rule(rule, df, types, issues, cfg, fk_checks, as_of,
                       issue_counts, id_dups):
    """(failed, evaluated, note) for one catalogue rule. May raise — the
    caller isolates the failure as status ERROR (Phase 3)."""
    rid = rule["rule_id"]
    if rid == "DQ-014":
        failed = int(sum(v["failed_rows"] for v in id_dups.values()))
        cols = ", ".join(id_dups) if id_dups else "none found"
        return failed, bool(id_dups), f"ID columns checked: {cols}"
    if rid == "DQ-015":
        if not fk_checks:
            return 0, False, ("No master list supplied — supply one to "
                              "evaluate referential integrity.")
        failed, detail = 0, []
        for col, valid in fk_checks.items():
            if col in df.columns:
                valid_set = {str(v) for v in valid}
                s = df[col]
                bad = int((s.notna() & ~s.astype(str).isin(valid_set)).sum())
                failed += bad
                detail.append(f"{col}: {bad} unknown")
        return failed, True, "; ".join(detail)
    if rid == "DQ-016":
        fresh = freshness_check(
            df, types,
            max_age_days=int(cfg.get("max_age_days", DEFAULT_MAX_AGE_DAYS)),
            as_of=as_of)
        failed = 1 if (fresh["evaluated"] and fresh["stale"]) else 0
        return failed, fresh["evaluated"], fresh["note"]
    return int(issue_counts.get(rule["issue_type"], 0)), True, ""


def evaluate_rules(df: pd.DataFrame, types: dict, issues: pd.DataFrame,
                   config: dict = None, fk_checks: dict = None, as_of=None) -> pd.DataFrame:
    """Evaluate the rule catalogue against the engine's issues (+ rules-layer
    checks DQ-014/DQ-015/DQ-016 computed from the data).

    config: {rule_id: {"enabled": bool, "threshold": int}} — threshold is the
    maximum number of failed rows tolerated before the rule FAILs (default 0).
    DQ-016 also accepts config["DQ-016"]["max_age_days"] (default 30); its
    threshold stays the tolerated stale-row count (0 = any staleness fails,
    reported as 1 failed unit: the dataset itself).
    fk_checks: {column: iterable_of_valid_values} for DQ-015.
    as_of: freshness reference date (default today).

    Phase 3: every rule is isolated. A rule that throws (broken config,
    unexpected data) is marked status ERROR with the reason in its note —
    it never silently passes, and governance.gate_state turns any ERROR
    into gate INCOMPLETE.

    This is a governance view: it never alters the headline score/issues.
    """
    config = config or {}
    n = max(len(df), 1)
    issue_counts = {}
    if issues is not None and len(issues):
        issue_counts = issues["issue_type"].value_counts().to_dict()
    id_dups = identifier_duplicates(df)

    def _row(rule, enabled, threshold, failed, status, note):
        return {
            "rule_id": rule["rule_id"], "rule": rule["name"],
            "definition": rule["definition"], "target": rule["target"],
            "severity": rule["severity"], "owner": rule["owner"],
            "sla_hours": rule["sla_hours"], "fix_policy": rule["fix_policy"],
            "enabled": enabled, "threshold_max_failures": threshold,
            "failed_count": failed, "checked_rows": int(len(df)),
            "failure_rate_pct": round(failed / n * 100, 2),
            "status": status, "note": note,
        }

    rows = []
    for rule in RULE_CATALOGUE:
        cfg = config.get(rule["rule_id"], {}) or {}
        try:
            enabled = bool(cfg.get("enabled", True))
            threshold = int(cfg.get("threshold", 0))
            failed, evaluated, note = _evaluate_one_rule(
                rule, df, types, issues, cfg, fk_checks, as_of,
                issue_counts, id_dups)
        except Exception as exc:
            rows.append(_row(rule, True, 0, 0, "ERROR",
                             f"Rule could not be evaluated: {exc}"))
            continue
        if not enabled:
            status = "Disabled"
        elif not evaluated:
            status = "Not evaluated"
        elif failed <= threshold:
            status = "Pass"
        else:
            status = "Fail"
        rows.append(_row(rule, enabled, threshold, failed, status, note))
    return pd.DataFrame(rows)


def rules_summary(rules: pd.DataFrame) -> dict:
    active = rules[rules["status"].isin(["Pass", "Fail"])]
    return {
        "rules_total": int(len(rules)),
        "rules_evaluated": int(len(active)),
        "rules_passed": int((active["status"] == "Pass").sum()),
        "rules_failed": int((active["status"] == "Fail").sum()),
        "rules_disabled": int((rules["status"] == "Disabled").sum()),
        "rules_not_evaluated": int((rules["status"] == "Not evaluated").sum()),
        "rules_error": int((rules["status"] == "ERROR").sum()),
        "pass_rate_pct": round(float((active["status"] == "Pass").mean() * 100), 1) if len(active) else None,
    }


# --------------------------------------------------------------------------
# 2. HISTORICAL RUN MONITORING (SQLite)
# --------------------------------------------------------------------------
def default_history_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "integrityiq_history.db")


def _connect(db_path: str) -> sqlite3.Connection:
    con = sqlite3.connect(db_path)
    con.execute("""
        CREATE TABLE IF NOT EXISTS dq_runs (
            run_id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_at TEXT NOT NULL,
            dataset_name TEXT,
            n_rows INTEGER, n_cols INTEGER,
            score REAL, gate TEXT,
            issues_total INTEGER,
            critical INTEGER, high INTEGER, medium INTEGER, low INTEGER,
            signatures TEXT
        )""")
    return con


def issue_signature(issue_row) -> str:
    """Stable identity of an issue across runs of the same dataset family:
    column + type + offending value (row position alone is not stable)."""
    raw = f"{issue_row['column']}|{issue_row['issue_type']}|{issue_row['current_value']}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:12]


def record_run(db_path: str, dataset_name: str, n_rows: int, n_cols: int,
               score: float, gate: str, issues: pd.DataFrame) -> int:
    """Append one analysis run to the history store. Returns the run_id.
    Creates the DB/table on first use; safe to call on every new dataset."""
    sev = {"Critical": 0, "High": 0, "Medium": 0, "Low": 0}
    sigs = []
    if issues is not None and len(issues):
        for k, v in issues["severity"].value_counts().items():
            if k in sev:
                sev[k] = int(v)
        sigs = sorted({issue_signature(r) for _, r in issues.iterrows()})
    con = _connect(db_path)
    try:
        cur = con.execute(
            "INSERT INTO dq_runs (run_at, dataset_name, n_rows, n_cols, score, gate,"
            " issues_total, critical, high, medium, low, signatures)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (datetime.now(timezone.utc).isoformat(timespec="seconds"), dataset_name,
             int(n_rows), int(n_cols), float(score), gate,
             int(len(issues)) if issues is not None else 0,
             sev["Critical"], sev["High"], sev["Medium"], sev["Low"],
             json.dumps(sigs)))
        con.commit()
        return int(cur.lastrowid)
    finally:
        con.close()


def load_runs(db_path: str, limit: int = 50) -> pd.DataFrame:
    """Run history, oldest first. Empty frame when no DB/runs yet (first run)."""
    cols = ["run_id", "run_at", "dataset_name", "n_rows", "n_cols", "score", "gate",
            "issues_total", "critical", "high", "medium", "low"]
    if not os.path.exists(db_path):
        return pd.DataFrame(columns=cols)
    con = _connect(db_path)
    try:
        df = pd.read_sql_query(
            f"SELECT {', '.join(cols)} FROM dq_runs ORDER BY run_id DESC LIMIT ?",
            con, params=(int(limit),))
    finally:
        con.close()
    return df.sort_values("run_id").reset_index(drop=True)


def run_comparison(db_path: str) -> dict:
    """Latest run vs the one before it: score movement, new / recurring /
    resolved issue signatures, and an SLA-style open-issue summary.
    Returns None when fewer than two runs are stored."""
    if not os.path.exists(db_path):
        return None
    con = _connect(db_path)
    try:
        rows = con.execute(
            "SELECT run_id, run_at, dataset_name, score, gate, issues_total,"
            " critical, high, medium, low, signatures FROM dq_runs"
            " ORDER BY run_id DESC LIMIT 2").fetchall()
    finally:
        con.close()
    if len(rows) < 2:
        return None
    (cur, prev) = rows[0], rows[1]
    cur_sigs = set(json.loads(cur[10] or "[]"))
    prev_sigs = set(json.loads(prev[10] or "[]"))
    return {
        "current_run_id": cur[0], "previous_run_id": prev[0],
        "current_dataset": cur[2], "previous_dataset": prev[2],
        "score_current": cur[3], "score_previous": prev[3],
        "score_change": round(float(cur[3]) - float(prev[3]), 2),
        "gate_current": cur[4], "gate_previous": prev[4],
        "issues_current": cur[5], "issues_previous": prev[5],
        "new_issues": int(len(cur_sigs - prev_sigs)),
        "recurring_issues": int(len(cur_sigs & prev_sigs)),
        "resolved_issues": int(len(prev_sigs - cur_sigs)),
        "sla_summary": [
            {"severity": "Critical", "open": int(cur[6]), "sla_hours": 4},
            {"severity": "High", "open": int(cur[7]), "sla_hours": 24},
            {"severity": "Medium", "open": int(cur[8]), "sla_hours": 72},
            {"severity": "Low", "open": int(cur[9]), "sla_hours": 168},
        ],
    }


# --------------------------------------------------------------------------
# 3. QUARANTINE FLOW
# --------------------------------------------------------------------------
def quarantine_split(df: pd.DataFrame, typed: pd.DataFrame, issues: pd.DataFrame,
                     measure: str = None) -> dict:
    """Split rows into certified (no Critical issue) vs quarantined (carries at
    least one Critical issue), with reasons and measure impact.

    The gate is unchanged — Critical issues still block publishing the full
    dataset. Quarantine is the operational path: publish the certified set,
    hold the quarantined rows for owner review. Certified rows may still
    carry High/Medium/Low issues; that is stated, not hidden.
    """
    crit = issues[issues["severity"] == "Critical"] if issues is not None and len(issues) else pd.DataFrame(
        columns=["row_index", "column", "issue_type", "severity"])
    crit_rows = sorted(set(crit["row_index"].tolist())) if len(crit) else []
    crit_set = set(crit_rows)
    is_quarantined = df.index.isin(crit_set)
    certified = df[~is_quarantined].copy()
    quarantined = df[is_quarantined].copy()

    # Phase 3: reason CODES — every quarantined row names the failing rule
    # IDs (DQ-004 etc.), issue type, column and severity, so the owner can
    # work the row without reopening the issue queue.
    rule_of_type = {r["issue_type"]: r["rule_id"] for r in RULE_CATALOGUE
                    if r["issue_type"]}
    if len(quarantined):
        reasons, codes = {}, {}
        for ridx, g in crit.groupby("row_index"):
            reasons[ridx] = "; ".join(sorted({f"{r.issue_type} in {r.column}" for r in g.itertuples()}))
            codes[ridx] = "; ".join(sorted({
                f"{rule_of_type.get(r.issue_type, 'DQ-???')}: {r.issue_type} "
                f"in {r.column} [{r.severity}]" for r in g.itertuples()}))
        counts = crit.groupby("row_index").size()
        quarantined["_quarantine_reasons"] = [reasons.get(i, "") for i in quarantined.index]
        quarantined["_quarantine_reason_codes"] = [codes.get(i, "") for i in quarantined.index]
        quarantined["_critical_issue_count"] = [int(counts.get(i, 0)) for i in quarantined.index]

    summary = {
        "total_rows": int(len(df)),
        "certified_rows": int(len(certified)),
        "quarantined_rows": int(len(quarantined)),
        "quarantined_pct": round(len(quarantined) / max(len(df), 1) * 100, 2),
        "critical_issues": int(len(crit)),
        "measure": measure,
    }
    if measure and measure in df.columns:
        vals = pd.to_numeric(typed[measure], errors="coerce") if typed is not None and measure in typed.columns \
            else pd.to_numeric(df[measure], errors="coerce")
        summary["measure_total_as_is"] = round(float(vals.sum()), 2)
        summary["measure_certified"] = round(float(vals[~is_quarantined].sum()), 2)
        summary["measure_quarantined"] = round(float(vals[is_quarantined].sum()), 2)
        total = summary["measure_total_as_is"]
        summary["measure_quarantined_pct"] = round(summary["measure_quarantined"] / total * 100, 2) if total else 0.0
    # Reconciliation invariant (Phase 3): every source row is in exactly
    # one of certified / quarantined, and the measure values add back to
    # the as-is total. Asserted here so a split bug can never ship silently.
    # Duplicates note: the split runs on SOURCE rows before any fix, so an
    # exact duplicate (DQ-013, High) sits in the certified set with its
    # value counted there until the duplicate fix is applied — the value
    # reconciliation is against the as-is total, not the trusted total.
    assert summary["certified_rows"] + summary["quarantined_rows"] == summary["total_rows"], \
        "quarantine reconciliation failed: certified + quarantined != source rows"
    summary["reconciliation"] = {
        "rows_ok": True,
        "rows_equation": (f"{summary['total_rows']:,} source = "
                          f"{summary['certified_rows']:,} certified + "
                          f"{summary['quarantined_rows']:,} quarantined"),
    }
    if measure and "measure_total_as_is" in summary:
        value_gap = round(summary["measure_certified"] + summary["measure_quarantined"]
                          - summary["measure_total_as_is"], 2)
        assert abs(value_gap) <= 0.01, \
            f"quarantine value reconciliation failed: gap {value_gap}"
        summary["reconciliation"]["value_ok"] = True
        summary["reconciliation"]["value_equation"] = (
            f"{summary['measure_total_as_is']:,.2f} as-is = "
            f"{summary['measure_certified']:,.2f} certified + "
            f"{summary['measure_quarantined']:,.2f} quarantined")
    reason_breakdown = (crit.groupby(["issue_type", "column"]).size().reset_index(name="critical_issues")
                        .sort_values("critical_issues", ascending=False)) if len(crit) else pd.DataFrame(
        columns=["issue_type", "column", "critical_issues"])
    if len(reason_breakdown):
        reason_breakdown.insert(0, "rule_id",
                                reason_breakdown["issue_type"].map(rule_of_type))
    return {"certified": certified, "quarantined": quarantined,
            "summary": summary, "reason_breakdown": reason_breakdown}


# --------------------------------------------------------------------------
# 4. DIFF & AUDIT REPLAY
# --------------------------------------------------------------------------
def build_audit_replay(df: pd.DataFrame, typed: pd.DataFrame, types: dict,
                       issues: pd.DataFrame, score_before: float, gate_before: str,
                       measure: str = None) -> dict:
    """Simulate applying the safe fixes (non-destructive) and diff before/after:
    rows, issues by severity, score, gate, measure total, auto-fixed vs
    verify-first-remaining counts. Returns a summary table, the change log,
    and one combined replay table ready for CSV export.
    """
    from dq_engine import apply_fixes, profile_dataframe, scorecard, detect_issues, final_gate

    cleaned, audit = apply_fixes(df, typed, types, issues, only_safe=True)
    prof_after = profile_dataframe(cleaned)
    sc_after = scorecard(cleaned, prof_after["typed"], prof_after["types"])
    issues_after = detect_issues(cleaned, prof_after["typed"], prof_after["types"])
    gate_after = final_gate(sc_after, issues_after)

    def sev_count(iss, sev):
        return int((iss["severity"] == sev).sum()) if iss is not None and len(iss) else 0

    def measure_total(frame, typed_frame):
        if not measure or measure not in frame.columns:
            return None
        src = typed_frame[measure] if typed_frame is not None and measure in typed_frame.columns else frame[measure]
        return round(float(pd.to_numeric(src, errors="coerce").sum()), 2)

    cell_changes = int((audit["column"] != "(entire row)").sum()) if len(audit) else 0
    rows_removed = int(len(df) - len(cleaned))
    verify_first_remaining = int(len(issues_after))
    summary_rows = [
        ("Rows", len(df), len(cleaned)),
        ("Issues (total)", int(len(issues)), int(len(issues_after))),
        ("Critical issues", sev_count(issues, "Critical"), sev_count(issues_after, "Critical")),
        ("High issues", sev_count(issues, "High"), sev_count(issues_after, "High")),
        ("Medium issues", sev_count(issues, "Medium"), sev_count(issues_after, "Medium")),
        ("Low issues", sev_count(issues, "Low"), sev_count(issues_after, "Low")),
        ("Quality score", score_before, sc_after["overall"]),
        ("Gate", gate_before, gate_after),
    ]
    mt_before, mt_after = measure_total(df, typed), measure_total(cleaned, prof_after["typed"])
    if measure and mt_before is not None:
        summary_rows.append((f"{measure} total", mt_before, mt_after))
    summary = pd.DataFrame(
        [{"metric": m, "before": b, "after": a,
          "change": (round(float(a) - float(b), 2) if isinstance(a, (int, float)) and isinstance(b, (int, float)) else "—")}
         for m, b, a in summary_rows])

    replay_parts = [summary.assign(section="summary").rename(
        columns={"metric": "item", "before": "before_or_old", "after": "after_or_new", "change": "change_or_reason"})]
    if len(audit):
        changes = audit.copy()
        changes["section"] = "change"
        changes = changes.rename(columns={"issue_type": "item", "old_value": "before_or_old",
                                          "new_value": "after_or_new", "reason": "change_or_reason"})
        replay_parts.append(changes[["section", "item", "before_or_old", "after_or_new", "change_or_reason",
                                     "row_index", "column"]])
    replay = pd.concat(replay_parts, ignore_index=True, sort=False)

    return {
        "summary": summary, "changes": audit, "replay_table": replay,
        "cleaned": cleaned, "issues_after": issues_after,
        "score_after": sc_after["overall"], "gate_after": gate_after,
        "auto_fixed_changes": cell_changes, "duplicate_rows_removed": rows_removed,
        "verify_first_remaining": verify_first_remaining,
        "measure_before": mt_before, "measure_after": mt_after,
    }


# --------------------------------------------------------------------------
# 5. METRIC DICTIONARY
# --------------------------------------------------------------------------
_GRAIN_BY_CATEGORY = {
    "Volume": "Whole file (one value per extract)",
    "Measure": "Whole file total / per-record average, as named",
    "Financial": "Whole file (derived from two measure fields)",
    "Rate": "Share of records in the file",
    "Operational time": "Per completed record pair, averaged",
    "Trend": "Calendar month",
    "Concentration": "Per group, share of whole-file total",
}
_CAVEAT_BY_CATEGORY = {
    "Volume": "Row count includes duplicates until DQ-013 passes.",
    "Measure": "As-is total: includes rows flagged invalid/outlier until remediated — compare with the trusted total.",
    "Financial": "Derived: confirm the cost field's scope with Finance before publishing margin.",
    "Rate": "Outcome vocabulary was detected, not handed down by the business — confirm the definition.",
    "Operational time": "Impossible date pairs (end before start) are excluded and flagged under DQ-011.",
    "Trend": "The latest month may be partial — check the date range before acting on movement.",
    "Concentration": "Grouped on standardised categories so case variants do not split a leader.",
}


def metric_dictionary(kpis: pd.DataFrame) -> pd.DataFrame:
    """Generated metric dictionary for the auto-detected KPIs: the contract a
    BI consumer needs — definition, formula, source fields, grain, caveats."""
    cols = ["metric", "category", "definition", "formula", "source_fields", "grain",
            "unit", "current_value", "confidence", "caveats", "dax_measure"]
    if kpis is None or not len(kpis):
        return pd.DataFrame(columns=cols)
    rows = []
    for _, k in kpis.iterrows():
        cat = str(k.get("category", ""))
        caveat = _CAVEAT_BY_CATEGORY.get(cat, "Confirm the business definition before publishing.")
        if str(k.get("confidence", "")) == "Medium":
            caveat += " Medium confidence: the meaning was inferred from field names/values."
        rows.append({
            "metric": k.get("kpi", ""), "category": cat,
            "definition": k.get("interpretation", ""), "formula": k.get("formula", ""),
            "source_fields": k.get("based_on", ""),
            "grain": _GRAIN_BY_CATEGORY.get(cat, "Whole file"),
            "unit": k.get("unit", ""), "current_value": k.get("display_value", ""),
            "confidence": k.get("confidence", ""), "caveats": caveat,
            "dax_measure": k.get("dax", ""),
        })
    return pd.DataFrame(rows, columns=cols)


# --------------------------------------------------------------------------
# 6. STATISTICAL DRIFT ADVISORY (PSI, first half vs second half)
# --------------------------------------------------------------------------
def _psi(expected_shares, actual_shares) -> float:
    eps = 1e-4
    total = 0.0
    for e, a in zip(expected_shares, actual_shares):
        e = max(float(e), eps)
        a = max(float(a), eps)
        total += (a - e) * math.log(a / e)
    return float(total)


def _psi_label(psi: float) -> str:
    if psi < 0.10:
        return "Stable — distribution barely moved"
    if psi < 0.25:
        return "Moderate shift — worth a look"
    return "Significant shift — investigate before trusting trends across the halves"


def drift_advisory(df: pd.DataFrame, typed: pd.DataFrame, types: dict) -> dict:
    """PSI between the first and second half of the file, split at the median
    of the primary date column (row order when no date column exists).

    ADVISORY ONLY — a distribution shift can be real business change. It never
    changes the headline score or issue count.
    """
    n = len(df)
    if n < 40:
        return {"available": False, "reason": f"Only {n} rows — PSI needs at least 40 rows to mean anything.",
                "table": pd.DataFrame()}
    date_cols = [c for c, t in types.items() if t == "date"]
    order = np.arange(n)
    split_basis = "row order (no date column found)"
    if date_cols:
        primary = next((c for c in date_cols if "creat" in c.lower()), date_cols[0])
        d = pd.to_datetime(typed[primary], errors="coerce")
        if d.notna().sum() >= 40:
            order = np.argsort(d.fillna(d.max()).to_numpy())
            split_basis = f"median of {primary}"
    half = n // 2
    first_idx, second_idx = order[:half], order[half:]

    rows = []
    for col, t in types.items():
        null_first = float(df[col].iloc[first_idx].isna().mean() * 100)
        null_second = float(df[col].iloc[second_idx].isna().mean() * 100)
        psi = None
        if t == "numeric":
            vals = pd.to_numeric(typed[col], errors="coerce").to_numpy(dtype=float)
            a, b = vals[first_idx], vals[second_idx]
            a, b = a[~np.isnan(a)], b[~np.isnan(b)]
            if len(a) >= 20 and len(b) >= 20 and np.nanstd(a) > 0:
                edges = np.unique(np.quantile(a, np.linspace(0, 1, 11)))
                if len(edges) >= 4:
                    edges[0], edges[-1] = -np.inf, np.inf
                    e_shares = np.histogram(a, bins=edges)[0] / len(a)
                    a_shares = np.histogram(b, bins=edges)[0] / len(b)
                    psi = _psi(e_shares, a_shares)
        elif t in ("categorical", "text"):
            from dq_engine import standardise_series
            s = standardise_series(df[col])  # case variants are ONE category, not drift
            a = s.iloc[first_idx].dropna()
            b = s.iloc[second_idx].dropna()
            if len(a) >= 20 and len(b) >= 20:
                cats = a.value_counts(normalize=True).head(10).index.tolist()
                if "__other__" not in cats:
                    cats = cats + ["__other__"]
                def shares(series):
                    vc = series.value_counts(normalize=True)
                    out = [float(vc.get(c, 0.0)) for c in cats[:-1]]
                    out.append(max(0.0, 1.0 - sum(out)))
                    return out
                psi = _psi(shares(a), shares(b))
        if psi is None and abs(null_second - null_first) < 1.0:
            continue
        rows.append({
            "column": col, "type": t,
            "psi": round(psi, 4) if psi is not None else None,
            "interpretation": _psi_label(psi) if psi is not None else "Too little data for PSI — null-rate shift only",
            "null_rate_first_half_pct": round(null_first, 2),
            "null_rate_second_half_pct": round(null_second, 2),
            "null_rate_shift_pp": round(null_second - null_first, 2),
        })
    table = pd.DataFrame(rows)
    if len(table):
        table = table.sort_values("psi", ascending=False, na_position="last").reset_index(drop=True)
    flagged = int((table["psi"] >= 0.25).sum()) if len(table) and table["psi"].notna().any() else 0
    return {"available": True, "split_basis": split_basis, "table": table,
            "significant_columns": flagged,
            "note": "Advisory only: PSI flags distribution movement between the file's two halves. "
                    "It does not change the quality score or issue count — a shift can be real business change."}

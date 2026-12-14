"""
IntegrityIQ v8.0 Phase 2 — workflow organisation layer
======================================================
Pure, testable helpers behind the Phase 2 UI reorganisation. Nothing here
touches detection, scoring or the gate: the headline score / issue count /
gate come from dq_engine exactly as before. This module only decides
*where* existing views live, *what to do next*, and how the advisory
dimension scorecard is derived from the issues the engine already found.
"""

import pandas as pd

# --------------------------------------------------------------------------
# Navigation: 8 workflow screens, every legacy view mapped exactly once.
# --------------------------------------------------------------------------
SCREENS = [
    "Home",
    "Intake & Profile",
    "Rules & Contract",
    "Gate & Issues",
    "Fix",
    "Certify & Publish",
    "Monitor",
    "Reports & Settings",
]

# Legacy tab -> (screen, sub-view). Split legacy tabs (Issues, Columns,
# Quality Ops, KPIs & story, History & SQL) appear once per destination
# section, keyed "Tab — section" so completeness can be tested.
NAV_MAP = {
    "Overview (Executive Overview)": ("Home", "Executive Overview"),
    "Columns — Profile": ("Intake & Profile", "Profile"),
    "Analytics (Deep Analytics)": ("Intake & Profile", "Deep Analytics"),
    "Quality Ops — Rules engine + master lists": ("Rules & Contract", "Rules & Contract"),
    "Quality Ops — Data contract": ("Rules & Contract", "Rules & Contract"),
    "Multi-Table Checks (Phase 4 relational bundle)": ("Rules & Contract", "Multi-Table Checks"),
    "Issues — Queue table + Reading": ("Gate & Issues", "Gate & Issues"),
    "Issues — Edit & apply + safe fixes (Remediation)": ("Fix", "Remediation"),
    "Columns — Missing by column/row + Edit incomplete rows (Missing Data)": ("Fix", "Missing Data"),
    "Quality Ops — Diff & Audit Replay": ("Fix", "Audit Replay"),
    "Quality Ops — Quarantine": ("Certify & Publish", "Quarantine & Certification"),
    "Aislewise": ("Certify & Publish", "Aislewise"),
    "KPIs & story — KPIs, business impact, metric dictionary": ("Certify & Publish", "KPIs & BI"),
    "History & SQL — MySQL pack + playground (SQL & Warehouse Pack)": ("Certify & Publish", "SQL & Warehouse Pack"),
    "Export — downloads, workbook, Certification Evidence Pack, Power BI pack": ("Certify & Publish", "Downloads & Evidence Pack"),
    "Quality Ops — Run history (SQLite)": ("Monitor", "Run History"),
    "History & SQL — session run history": ("Monitor", "Run History"),
    "Drift (Data Drift: PSI advisory + baseline compare)": ("Monitor", "Data Drift"),
    "KPIs & story — Story + AI Story": ("Reports & Settings", "Story & AI"),
    "Appearance + AI settings (sidebar)": ("Reports & Settings", "Settings"),
}

PRODUCT_ONE_LINER = (
    "IntegrityIQ is a local-first data-quality gate: it decides whether a "
    "dataset is fit to publish, shows why, helps fix it safely, and issues "
    "a certificate."
)

SCORE_VS_GATE = ("Score = health, Gate = policy: any Critical issue blocks "
                 "publishing, however high the score.")


def records_affected(issues: pd.DataFrame, n_rows: int) -> dict:
    """Distinct records carrying at least one issue, and their share.

    Row indices are the engine's row_index values; duplicates in the issue
    queue (several issues on one record) count once.
    """
    n = max(int(n_rows), 0)
    if issues is None or not len(issues) or "row_index" not in issues:
        affected = 0
    else:
        affected = int(issues["row_index"].nunique())
    pct = round(affected / n * 100, 1) if n else 0.0
    return {"affected_records": affected, "total_records": n,
            "affected_pct": pct, "clean_records": max(n - affected, 0),
            "clean_pct": round(100 - pct, 1) if n else 0.0}


def next_best_action(has_dataset: bool, gate: str = "", critical: int = 0,
                     issues_total: int = 0) -> dict:
    """The single most useful next step, as {label, screen}."""
    if not has_dataset:
        return {"label": "▶ Load the messy sample", "screen": "Home",
                "action": "load_sample"}
    if critical and critical > 0:
        return {"label": f"▶ Review {critical} Critical issue(s) blocking the gate",
                "screen": "Gate & Issues", "action": "navigate"}
    if issues_total and issues_total > 0:
        return {"label": "▶ Fix the remaining issues", "screen": "Fix",
                "action": "navigate"}
    return {"label": "▶ Certify & publish", "screen": "Certify & Publish",
            "action": "navigate"}


# --------------------------------------------------------------------------
# Advisory dimension scorecard (display only — never feeds score/gate)
# --------------------------------------------------------------------------
# Every engine issue_type maps to exactly one dimension, so the dimension
# issue counts sum back to the headline issue count (reconciliation).
DIMENSION_OF_ISSUE = {
    "Missing value": "Completeness",
    "Unsupported / invalid format": "Validity",
    "Invalid email format": "Validity",
    "Invalid value (negative)": "Validity",
    "Invalid value (zero quantity)": "Validity",
    "Outlier": "Validity",
    "Inconsistent format (whitespace)": "Consistency",
    "Inconsistent category (case variant)": "Consistency",
    "Cross-field mismatch (total ≠ price × qty)": "Consistency",
    "Date order violation (end before start)": "Consistency",
    "Duplicate row": "Uniqueness",
    "Date anomaly (future date)": "Timeliness",
    "Timeline gap (missing period)": "Timeliness",
}

DIMENSIONS = ["Completeness", "Validity", "Uniqueness", "Consistency",
              "Timeliness"]

DIMENSION_FORMULA = (
    "Advisory dimension score = 100 × (1 − dimension issues ÷ checked units), "
    "floored at 0. Checked units: Completeness/Validity/Consistency = all "
    "cells (rows × columns); Uniqueness = rows; Timeliness = date cells "
    "(rows × date columns; 100 when the file has no date column and no "
    "timeliness issues). Each issue belongs to exactly one dimension, so "
    "dimension issue counts sum to the headline issue count. This scorecard "
    "is advisory display only — it does not change the headline score or gate."
)


def dimension_scorecard(df: pd.DataFrame, types: dict,
                        issues: pd.DataFrame) -> pd.DataFrame:
    """Five-dimension advisory scorecard reconciled to the issue queue."""
    n_rows = len(df)
    n_cols = len(df.columns)
    date_cols = sum(1 for t in (types or {}).values() if t == "date")
    denominators = {
        "Completeness": n_rows * n_cols,
        "Validity": n_rows * n_cols,
        "Uniqueness": n_rows,
        "Consistency": n_rows * n_cols,
        "Timeliness": n_rows * date_cols,
    }
    counts = {d: 0 for d in DIMENSIONS}
    unmapped = 0
    if issues is not None and len(issues) and "issue_type" in issues:
        for itype, n in issues["issue_type"].value_counts().items():
            dim = DIMENSION_OF_ISSUE.get(itype)
            if dim is None:
                unmapped += int(n)
            else:
                counts[dim] += int(n)
    rows = []
    for dim in DIMENSIONS:
        denom = denominators[dim]
        if denom > 0:
            score = max(0.0, 100.0 * (1 - counts[dim] / denom))
        else:
            score = 100.0 if counts[dim] == 0 else 0.0
        rows.append({
            "dimension": dim,
            "score": round(float(score), 2),
            "issues": int(counts[dim]),
            "checked_units": int(denom),
            "issue_types": ", ".join(sorted(
                t for t, d in DIMENSION_OF_ISSUE.items() if d == dim)),
        })
    out = pd.DataFrame(rows)
    out.attrs["unmapped_issues"] = unmapped
    out.attrs["total_issues"] = int(out["issues"].sum()) + unmapped
    return out

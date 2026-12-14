"""
IntegrityIQ v8.0 Phase 5 — SQL parity execution
===============================================
Generated SQL is only trustworthy if it returns the same counts as the
pandas engine. This module EXECUTES the generated check SQL against a
SQLite (stdlib) twin of the data and compares every count.

Honesty boundary: this is NOT live MySQL execution. SQLite accepts MySQL
backtick quoting, TRIM(), COUNT/GROUP BY/HAVING and LEFT JOIN with the same
semantics for these checks, so the generated SELECT statements run
unchanged. What does NOT run here, and is listed per-check in PARITY.md:
the CREATE TABLE DDL (ENGINE=InnoDB / AUTO_INCREMENT), the review-only
UPDATE fix templates (never auto-executed anywhere), and detectors with
no generated SQL twin (email regex, IQR outliers, unsupported-format —
typed loading erases the raw text — category case variants whose
semantics depend on collation, timeline gaps).

Run:  python parity.py   -> prints table, rewrites PARITY.md
"""

import os
import sqlite3
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dq_engine import (detect_issues, mysql_create_and_checks,
                       mysql_fix_suggestions, profile_dataframe, quote_ident)
from intake import read_table_path
import quality_ops as qo
import relational as rel

HERE = os.path.dirname(os.path.abspath(__file__))


def _typed_frame(df, typed, types):
    """Frame as a warehouse would hold it: numbers numeric, dates ISO text,
    missing NULL. Unparseable numeric/date values become NULL (that is what
    a typed load does — see the unsupported-format note in PARITY.md)."""
    out = pd.DataFrame(index=df.index)
    for col, t in types.items():
        if t == "numeric":
            out[col] = pd.to_numeric(typed[col], errors="coerce")
        elif t == "date":
            out[col] = pd.to_datetime(typed[col], errors="coerce").dt.strftime("%Y-%m-%d")
        else:
            out[col] = df[col].where(df[col].notna(), None)
    return out


def _load(con, name, frame):
    frame.to_sql(name, con, index=False, if_exists="replace")


def _scalar(con, sql):
    return con.execute(sql).fetchone()[0]


def _statements(sql_text):
    parts = []
    for chunk in sql_text.split(";\n"):
        stmt = "\n".join(l for l in chunk.splitlines()
                         if not l.strip().startswith("--")).strip()
        if stmt:
            parts.append(stmt)
    return parts


def run_parity() -> dict:
    rows = []

    def add(source, check, pandas_count, sql_count, note=""):
        rows.append({"source": source, "check": check,
                     "pandas": None if pandas_count is None else int(pandas_count),
                     "sql_sqlite": None if sql_count is None else int(sql_count),
                     "match": (pandas_count is not None and sql_count is not None
                               and int(pandas_count) == int(sql_count)),
                     "note": note})

    # ---- 1. Messy sample: execute the GENERATED MySQL check statements ----
    df, _ = read_table_path(os.path.join(HERE, "sample_messy_orders.csv"))
    prof = profile_dataframe(df)
    types, typed = prof["types"], prof["typed"]
    issues = detect_issues(df, typed, types)
    con = sqlite3.connect(":memory:")
    _load(con, "uploaded_data", _typed_frame(df, typed, types))
    generated = mysql_create_and_checks("uploaded_data", types)
    for stmt in _statements(generated):
        upper = stmt.upper()
        if upper.startswith("CREATE TABLE"):
            add("MySQL pack (generated)", "CREATE TABLE DDL", None, None,
                "Not executed: ENGINE=InnoDB / AUTO_INCREMENT are MySQL-only. "
                "Column types/quoting inspected, not run.")
            continue
        if "AS `MISSING_" in upper:
            col = stmt.split("AS `missing_")[1].split("`")[0].replace("``", "`")
            # Typed warehouse load: unparseable values also land as NULL, so
            # SQL missing = pandas missing + unsupported-format for typed cols.
            unsupported = int(((issues["issue_type"] ==
                                "Unsupported / invalid format")
                               & (issues["column"] == col)).sum())
            add("MySQL pack (generated)", f"Missing in {col}",
                int(df[col].isna().sum()) + unsupported, _scalar(con, stmt),
                (f"pandas {int(df[col].isna().sum())} missing + {unsupported} "
                 "unsupported-format (typed load lands both as NULL)."
                 if unsupported else ""))
        elif "< 0" in stmt:
            col = stmt.split("WHERE `")[1].split("`")[0].replace("``", "`")
            sql_n = len(con.execute(stmt).fetchall())
            add("MySQL pack (generated)", f"Negatives in {col}",
                int((pd.to_numeric(typed[col], errors="coerce") < 0).sum()),
                sql_n)
        elif "GROUP BY" in upper and "HAVING" in upper:
            groups = con.execute(stmt).fetchall()
            cnt_idx = len(df.columns)  # SELECT *, COUNT(*) AS cnt
            sql_n = sum(int(g[cnt_idx]) for g in groups)
            add("MySQL pack (generated)", "Duplicate rows (both copies)",
                int((issues["issue_type"] == "Duplicate row").sum()), sql_n,
                "SQL returns one row per duplicate group; counts compared "
                "as SUM(cnt) vs flagged rows.")
        elif "TOTAL_ROWS" in upper:
            add("MySQL pack (generated)", "Total rows", len(df),
                _scalar(con, stmt))
    fix_sql = mysql_fix_suggestions(issues, "uploaded_data")
    add("MySQL pack (generated)", "UPDATE fix templates", None, None,
        f"{fix_sql.count('UPDATE ')} template(s) generated, deliberately "
        "never executed — review-only by design in MySQL too.")

    # ---- 2. Hand-written SQLite equivalents for other rules (labelled) ----
    def equiv(check, pandas_count, sql, note=""):
        add("Rule equivalent (translated)", check, pandas_count,
            _scalar(con, sql), note)

    equiv("Cross-field mismatch (DQ-010)",
          int((issues["issue_type"] ==
               "Cross-field mismatch (total ≠ price × qty)").sum()),
          "SELECT COUNT(*) FROM uploaded_data WHERE product_price IS NOT NULL "
          "AND quantity IS NOT NULL AND total_amount IS NOT NULL AND "
          "ABS(total_amount - product_price*quantity) > "
          "MAX(1.0, ABS(product_price*quantity)*0.01)",
          "SQLite MAX(a,b) scalar = MySQL GREATEST(a,b).")
    equiv("Zero quantity (DQ-005)",
          int((issues["issue_type"] == "Invalid value (zero quantity)").sum()),
          "SELECT COUNT(*) FROM uploaded_data WHERE quantity = 0")
    equiv("Future order_date (DQ-007)",
          int(((issues["issue_type"] == "Date anomaly (future date)")
               & (issues["column"] == "order_date")).sum()),
          "SELECT COUNT(*) FROM uploaded_data WHERE order_date > "
          "date('now', '+1 day')",
          "Engine compares against now+1 day; sample future dates are far "
          "enough that the boundary cannot flip the count.")
    id_dups = qo.identifier_duplicates(df)
    for col, info in id_dups.items():
        equiv(f"Identifier duplicates {col} (DQ-014)", info["failed_rows"],
              f"SELECT COALESCE(SUM(cnt),0) FROM (SELECT COUNT(*) AS cnt "
              f"FROM uploaded_data WHERE {quote_ident(col)} IS NOT NULL "
              f"GROUP BY {quote_ident(col)} HAVING COUNT(*) > 1)")
    fresh = qo.freshness_check(df, types)
    sql_max = _scalar(con, "SELECT MAX(order_date) FROM uploaded_data")
    add("Rule equivalent (translated)", "Freshness newest order_date (DQ-016)",
        None, None,
        f"pandas newest = {fresh.get('newest')}, SQL MAX = {sql_max} — "
        f"{'identical' if str(fresh.get('newest')) == str(sql_max) else 'DIFFER'}"
        " (date compared as text, not a count).")

    for check, why in [
        ("Invalid email format (DQ-003)",
         "No generated SQL; SQLite has no regex operator and MySQL REGEXP "
         "semantics differ — not executed."),
        ("Outlier IQR (DQ-006)",
         "No generated SQL; neither SQLite nor MySQL has a native quartile "
         "aggregate — not executed."),
        ("Unsupported / invalid format (DQ-002)",
         "Typed loading turns unparseable values into NULL, erasing the "
         "evidence; the raw-text check has no SQL twin — not executed."),
        ("Whitespace / case variants (DQ-008/DQ-009)",
         "No generated SQL; case-variant semantics depend on collation "
         "(MySQL ci vs SQLite binary) — not executed."),
        ("Timeline gap (DQ-012)",
         "No generated SQL twin — not executed."),
    ]:
        add("Not executed", check, None, None, why)
    con.close()

    # ---- 3. Demo bundle: execute every relational MySQL twin ----
    demo = rel.demo_bundle()
    results = rel.run_bundle_checks(
        demo["tables"], relationships=demo["relationships"],
        pk_specs=demo["pk_specs"], reconciliation=demo["reconciliation"])
    con = sqlite3.connect(":memory:")
    for name, frame in demo["tables"].items():
        _load(con, name, frame.where(frame.notna(), None))
    for r in results:
        stmts = _statements(r["sql"])
        if r["check_type"] == "primary_key":
            groups = con.execute(stmts[0]).fetchall()
            excess = sum(int(g[-1]) - 1 for g in groups)
            nulls = int(_scalar(con, stmts[1]))
            sql_n = excess + nulls
            note = "SUM(row_count-1) over dup groups + NULL-key count."
        elif r["check_type"] == "foreign_key":
            groups = con.execute(stmts[0]).fetchall()
            sql_n = sum(int(g[-1]) for g in groups)
            note = "SUM(orphan_rows) over orphan groups; NULL FKs excluded."
        elif r["check_type"] == "fanout":
            child_rows, joined_rows = con.execute(stmts[0]).fetchone()
            sql_n = int(joined_rows) - int(child_rows)
            add("Relational twin (generated)", r["name"] + " — extra joined rows",
                r["extra_joined_rows"], sql_n,
                f"child {child_rows}, joined {joined_rows}, factor "
                f"{joined_rows / child_rows:.4f} both sides.")
            continue
        elif r["check_type"] == "aggregate_reconciliation":
            sql_n = len(con.execute(stmts[0]).fetchall())
            note = "HAVING ABS(difference) > tolerance; SQLite accepts the " \
                   "select-alias in HAVING as MySQL does."
        else:
            continue
        add("Relational twin (generated)", r["name"], r["failed_count"],
            sql_n, note)
    con.close()

    table = pd.DataFrame(rows)
    executed = table[table["pandas"].notna()]
    return {"table": table, "executed": int(len(executed)),
            "matched": int(executed["match"].sum()),
            "mismatched": int((~executed["match"]).sum())}


def parity_markdown(result: dict) -> str:
    t = result["table"]
    lines = [
        "# IntegrityIQ SQL parity report",
        "",
        "Generated by `python parity.py`. Generated MySQL check SQL executed "
        "against a SQLite (stdlib) twin of the messy sample and the "
        "multi-table demo bundle; every count compared with the pandas "
        "engine. **This is not live MySQL execution** — SQLite accepts "
        "backtick quoting, TRIM, COUNT/GROUP BY/HAVING and LEFT JOIN with "
        "the same semantics for these SELECT checks, so they run unchanged. "
        "DDL (ENGINE=InnoDB), review-only UPDATE templates and detectors "
        "without a SQL twin are listed as not executed, with reasons.",
        "",
        f"Executed comparisons: {result['executed']}, matched "
        f"{result['matched']}, mismatched {result['mismatched']}.",
        "",
        "| Source | Check | pandas | SQL (SQLite) | Match | Note |",
        "|---|---|---:|---:|:---:|---|",
    ]
    for r in t.itertuples():
        p = "—" if pd.isna(r.pandas) else int(r.pandas)
        s = "—" if pd.isna(r.sql_sqlite) else int(r.sql_sqlite)
        m = "—" if pd.isna(r.pandas) else ("✅" if r.match else "❌")
        lines.append(f"| {r.source} | {r.check} | {p} | {s} | {m} | {r.note} |")
    lines += ["",
              "Translation notes: the only translations are in the rows "
              "labelled 'Rule equivalent (translated)' (SQLite MAX(a,b) for "
              "MySQL GREATEST, date('now','+1 day') for the engine's "
              "now-plus-one-day). Generated statements ran byte-for-byte "
              "except comment stripping. A live-MySQL run remains the "
              "final proof and is not claimed here.", ""]
    return "\n".join(lines)


if __name__ == "__main__":
    result = run_parity()
    md = parity_markdown(result)
    out_path = os.path.join(HERE, "PARITY.md")
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(md)
    print(result["table"][["source", "check", "pandas", "sql_sqlite", "match"]]
          .to_string(index=False))
    print(f"\nexecuted {result['executed']}, matched {result['matched']}, "
          f"mismatched {result['mismatched']}")
    print(f"Wrote {out_path}")

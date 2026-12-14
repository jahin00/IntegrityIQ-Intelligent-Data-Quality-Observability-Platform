"""
IntegrityIQ — validation test suite (v7.1)
==========================================
Proof, not promises: a deliberately corrupted dataset with KNOWN expected
outcomes, run through the real engine + rules layer. Every test prints
test / expected / actual / pass-fail. Exit code 0 only if all pass.

Run:  python test_validation_suite.py

Planted faults (one per test):
  T1 duplicate order_id (different customer — not an exact duplicate row)
  T2 missing customer_name (identity field)
  T3 negative quantity
  T4 invalid order_date ("not-a-date")
  T5 unknown product_id (foreign key not in the master list)
  T6 VALID zero-revenue promo order (price 0 x qty 1 = total 0) — must NOT
     be flagged Critical; a free/promo order is legitimate business
  T7 missing optional description — warning-level (Medium), never Critical
  T8 bundled messy sample regression: score 97.89 / 116 issues / gate FAIL
"""

import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dq_engine import (NULL_LIKE, profile_dataframe, scorecard, detect_issues, final_gate)
import quality_ops as qo

PRODUCT_MASTER = ["P-001", "P-002", "P-003", "P-004", "P-005"]


def build_corrupted() -> pd.DataFrame:
    rows = []
    prices = [10, 25, 40, 55, 70, 85, 100, 120, 140, 160, 180, 200, 220, 240, 260, 280, 300, 35, 65, 95, 115, 135, 155, 175]
    for i, price in enumerate(prices):
        qty = 1 + (i % 3)
        rows.append({
            "order_id": str(1001 + i),
            "customer_name": f"Customer {i + 1}",
            "product_id": PRODUCT_MASTER[i % len(PRODUCT_MASTER)],
            "description": f"Standard item {i + 1}",
            "product_price": str(price),
            "quantity": str(qty),
            "total_amount": str(price * qty),
            "order_date": f"2025-{(i % 9) + 1:02d}-{(i % 27) + 1:02d}",
        })
    df = pd.DataFrame(rows)
    # T1: duplicate identifier, different customer (not an exact duplicate row)
    dup = df.iloc[[0]].copy()
    dup["customer_name"] = "Different Person"
    df = pd.concat([df, dup], ignore_index=True)
    # T2: missing identity
    df.loc[3, "customer_name"] = np.nan
    # T3: negative quantity (total kept arithmetically consistent: 50 x -2 = -100)
    df.loc[5, ["product_price", "quantity", "total_amount"]] = ["50", "-2", "-100"]
    # T4: invalid date
    df.loc[7, "order_date"] = "not-a-date"
    # T5: unknown foreign key
    df.loc[9, "product_id"] = "P-999"
    # T6: valid promo order — zero price, zero total, arithmetic holds
    promo = pd.DataFrame([{"order_id": "2001", "customer_name": "Promo Customer",
                           "product_id": "P-001", "description": "Free promo item",
                           "product_price": "0", "quantity": "1", "total_amount": "0",
                           "order_date": "2025-05-15"}])
    df = pd.concat([df, promo], ignore_index=True)
    # T7: missing optional description
    df.loc[11, "description"] = np.nan
    return df


def normalise(df: pd.DataFrame) -> pd.DataFrame:
    """Same intake normalisation the app applies."""
    df = df.replace(r"^\s*$", np.nan, regex=True)
    for c in df.columns:
        if pd.api.types.is_string_dtype(df[c]):  # object (pandas<3) or string dtype (pandas>=3)
            m = df[c].astype(str).str.strip().str.lower().isin(NULL_LIKE)
            df.loc[m, c] = np.nan
    return df


def main() -> int:
    df = normalise(build_corrupted())
    prof = profile_dataframe(df)
    issues = detect_issues(df, prof["typed"], prof["types"])
    rules = qo.evaluate_rules(df, prof["types"], issues,
                              fk_checks={"product_id": PRODUCT_MASTER})
    rule = {r.rule_id: r for r in rules.itertuples()}

    def issues_at(row, col=None):
        sel = issues[issues["row_index"] == row]
        if col:
            sel = sel[sel["column"] == col]
        return sel

    promo_row = int(df.index[df["order_id"] == "2001"][0])
    promo_issues = issues_at(promo_row)
    desc_issues = issues_at(11, "description")

    tests = [
        ("T1 duplicate order_id flagged (DQ-014)",
         "DQ-014 Fail, >=2 failed rows",
         f"DQ-014 {rule['DQ-014'].status}, {rule['DQ-014'].failed_count} failed rows",
         rule["DQ-014"].status == "Fail" and rule["DQ-014"].failed_count >= 2),
        ("T2 missing customer_name flagged High (identity, verify-first)",
         "Missing value / High at row 3",
         "; ".join(f"{r.issue_type}/{r.severity}" for r in issues_at(3, "customer_name").itertuples()) or "none",
         any(r.issue_type == "Missing value" and r.severity == "High"
             for r in issues_at(3, "customer_name").itertuples())),
        ("T3 negative quantity flagged Critical (DQ-004)",
         "Invalid value (negative) / Critical at row 5",
         "; ".join(f"{r.issue_type}/{r.severity} in {r.column}" for r in issues_at(5).itertuples()) or "none",
         any(r.issue_type == "Invalid value (negative)" and r.severity == "Critical"
             for r in issues_at(5).itertuples())),
        ("T4 invalid order_date flagged (unsupported format)",
         "Unsupported / invalid format at row 7",
         "; ".join(f"{r.issue_type}/{r.severity}" for r in issues_at(7, "order_date").itertuples()) or "none",
         any(r.issue_type == "Unsupported / invalid format"
             for r in issues_at(7, "order_date").itertuples())),
        ("T5 unknown product_id flagged (DQ-015 referential integrity)",
         "DQ-015 Fail, 1 failed row",
         f"DQ-015 {rule['DQ-015'].status}, {rule['DQ-015'].failed_count} failed row(s)",
         rule["DQ-015"].status == "Fail" and rule["DQ-015"].failed_count == 1),
        ("T6 valid zero-revenue promo order NOT flagged Critical",
         "no Critical issue on the promo row",
         "; ".join(f"{r.issue_type}/{r.severity}" for r in promo_issues.itertuples()) or "no issues",
         not (promo_issues["severity"] == "Critical").any() if len(promo_issues) else True),
        ("T7 missing optional description is warning-level, not Critical",
         "Missing value at Medium (or lower) severity",
         "; ".join(f"{r.issue_type}/{r.severity}" for r in desc_issues.itertuples()) or "none",
         len(desc_issues) > 0 and not (desc_issues["severity"] == "Critical").any()),
    ]

    sample_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sample_messy_orders.csv")
    if os.path.exists(sample_path):
        sdf = normalise(pd.read_csv(sample_path, dtype=str, keep_default_na=False))
        sprof = profile_dataframe(sdf)
        ssc = scorecard(sdf, sprof["typed"], sprof["types"])
        siss = detect_issues(sdf, sprof["typed"], sprof["types"])
        sgate = final_gate(ssc, siss)
        tests.append((
            "T8 messy sample regression (headline unchanged by v7.1 layer)",
            "score 97.89 / 116 issues / gate FAIL",
            f"score {ssc['overall']} / {len(siss)} issues / gate {sgate}",
            ssc["overall"] == 97.89 and len(siss) == 116 and sgate.startswith("FAIL")))
    else:
        tests.append(("T8 messy sample regression", "sample file present",
                      "sample_messy_orders.csv NOT FOUND", False))

    print("IntegrityIQ validation suite — corrupted dataset with known outcomes")
    print("=" * 100)
    all_pass = True
    for name, expected, actual, ok in tests:
        all_pass = all_pass and bool(ok)
        print(f"[{'PASS' if ok else 'FAIL'}] {name}")
        print(f"       expected: {expected}")
        print(f"       actual:   {actual}")
    print("=" * 100)
    print(f"{sum(1 for t in tests if t[3])}/{len(tests)} tests passed")
    return 0 if all_pass else 1


if __name__ == "__main__":
    sys.exit(main())

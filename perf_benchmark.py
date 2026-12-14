"""
IntegrityIQ v8.0 Phase 5 — performance benchmark
================================================
Times the full analysis (profile + scorecard + issue detection + missing
tables + deep analysis + KPI detection + insights — the same work the app's
run_analysis does, minus Streamlit rendering) on synthetic orders-like data
at 10k / 50k / 100k rows. Measured numbers only, labelled with the machine
they were measured on; your laptop will differ.

Run:  python perf_benchmark.py
"""

import os
import platform
import sys
import time

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from benchmark import clean_dataset
from dq_engine import (build_deep_analysis, build_insights, clean_null_like,
                       detect_issues, detect_kpis, missing_by_column,
                       missing_by_row, profile_dataframe, scorecard)


def scaled(n: int) -> pd.DataFrame:
    base = clean_dataset(2000)
    reps = (n + len(base) - 1) // len(base)
    df = pd.concat([base] * reps, ignore_index=True).iloc[:n].copy()
    df["order_id"] = [f"ORD-{i:07d}" for i in range(n)]
    df["email"] = [f"user{i}@example.com" for i in range(n)]
    return df


def full_analysis(df: pd.DataFrame) -> dict:
    work = clean_null_like(df.copy())
    prof = profile_dataframe(work)
    sc = scorecard(work, prof["typed"], prof["types"])
    issues = detect_issues(work, prof["typed"], prof["types"])
    mc = missing_by_column(work)
    return {"score": sc["overall"], "issues": len(issues),
            "deep": build_deep_analysis(work, prof["types"], prof["typed"],
                                        issues, mc),
            "kpis": detect_kpis(work, prof["types"], prof["typed"], issues),
            "insights": build_insights(work, prof["types"], prof["typed"],
                                       sc, issues, mc),
            "mr": missing_by_row(work)}


def run_perf(sizes=(10_000, 50_000, 100_000), reps=2) -> pd.DataFrame:
    rows = []
    for n in sizes:
        df = scaled(n)
        times = []
        result = None
        for _ in range(reps):
            start = time.perf_counter()
            result = full_analysis(df)
            times.append(time.perf_counter() - start)
        rows.append({"rows": n, "columns": len(df.columns),
                     "seconds_best_of_%d" % reps: round(min(times), 2),
                     "seconds_all": [round(t, 2) for t in times],
                     "score": result["score"], "issues": result["issues"]})
    return pd.DataFrame(rows)


if __name__ == "__main__":
    table = run_perf()
    print(f"Machine: {platform.platform()} | Python {platform.python_version()}"
          f" | pandas {pd.__version__}")
    print(table.to_string(index=False))
    print("\nUI guidance shipped with these numbers: warning above 50,000 "
          "rows, sample-mode suggestion above 100,000 rows.")

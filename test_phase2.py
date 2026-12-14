"""
IntegrityIQ v8.0 Phase 2 — workflow & UI test suite
===================================================
Dimension scorecard reconciliation, records-affected math, theme setting
persistence, navigation-map completeness and next-best-action routing,
each with known expected outcomes on the bundled sample. Uses a throwaway
SQLite file — never the app's real integrityiq_history.db.

Run:  python test_phase2.py      (exit 0 only if all pass)
"""

import os
import sys
import tempfile

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import store
from dq_engine import (profile_dataframe, scorecard, detect_issues,
                       final_gate, NULL_LIKE)
from workflow import (SCREENS, NAV_MAP, records_affected, next_best_action,
                      dimension_scorecard, DIMENSION_OF_ISSUE)


def load_sample():
    df = pd.read_csv(os.path.join(HERE, "sample_messy_orders.csv"),
                     dtype=str, keep_default_na=False)
    df = df.replace(r"^\s*$", np.nan, regex=True)
    for c in df.columns:
        if pd.api.types.is_string_dtype(df[c]):
            m = df[c].astype(str).str.strip().str.lower().isin(NULL_LIKE)
            df.loc[m, c] = np.nan
    return df


def main() -> int:
    tests = []

    def check(name, expected, actual, ok):
        tests.append((name, expected, actual, bool(ok)))

    df = load_sample()
    prof = profile_dataframe(df)
    sc = scorecard(df, prof["typed"], prof["types"])
    issues = detect_issues(df, prof["typed"], prof["types"])
    gate = final_gate(sc, issues)

    # W1 regression lock still exact after the UI reorganisation
    check("W1 regression lock (score / issues / gate)",
          "97.89 / 116 / FAIL",
          f"{sc['overall']} / {len(issues)} / {gate.split('—')[0].strip()}",
          sc["overall"] == 97.89 and len(issues) == 116
          and gate.startswith("FAIL"))

    # W2 dimension scorecard reconciles to the headline issue count
    dim = dimension_scorecard(df, prof["types"], issues)
    by_dim = dict(zip(dim["dimension"], dim["issues"]))
    check("W2 dimension issues sum to headline count",
          "48+22+6+34+6 = 116, 0 unmapped",
          f"{by_dim} sum={int(dim['issues'].sum())} "
          f"unmapped={dim.attrs['unmapped_issues']}",
          by_dim == {"Completeness": 48, "Validity": 22, "Uniqueness": 6,
                     "Consistency": 34, "Timeliness": 6}
          and int(dim["issues"].sum()) == 116
          and dim.attrs["unmapped_issues"] == 0)

    # W3 dimension scores follow the documented formula
    scores = dict(zip(dim["dimension"], dim["score"]))
    units = dict(zip(dim["dimension"], dim["checked_units"]))
    expected_scores = {
        d: round(max(0.0, 100.0 * (1 - by_dim[d] / units[d])), 2)
        for d in by_dim}
    check("W3 dimension scores = 100 x (1 - issues/checked units)",
          str(expected_scores), str(scores),
          scores == expected_scores
          and units["Completeness"] == 203 * 10
          and units["Uniqueness"] == 203)

    # W4 every engine issue type on the sample maps to one dimension
    unmapped_types = sorted(set(issues["issue_type"]) - set(DIMENSION_OF_ISSUE))
    check("W4 all sample issue types mapped to a dimension",
          "none unmapped", f"unmapped={unmapped_types}",
          not unmapped_types)

    # W5 records affected: distinct rows, clean complement
    aff = records_affected(issues, len(df))
    check("W5 records affected (distinct rows)",
          "86 affected / 203 = 42.4%, 117 clean = 57.6%",
          f"{aff['affected_records']} / {aff['total_records']} = "
          f"{aff['affected_pct']}%, clean {aff['clean_records']} = "
          f"{aff['clean_pct']}%",
          aff == {"affected_records": 86, "total_records": 203,
                  "affected_pct": 42.4, "clean_records": 117,
                  "clean_pct": 57.6})

    # W6 records affected edge cases: no issues / no rows
    empty = records_affected(pd.DataFrame(columns=["row_index"]), 10)
    zero = records_affected(issues, 0)
    check("W6 records affected edge cases",
          "no issues -> 0.0% affected, 100% clean; 0 rows -> 0.0%",
          f"empty={empty}, zero={zero}",
          empty["affected_pct"] == 0.0 and empty["clean_pct"] == 100.0
          and zero["affected_pct"] == 0.0)

    with tempfile.TemporaryDirectory() as tmp:
        db = os.path.join(tmp, "test.db")
        # W7 theme setting persistence round-trip via the store
        store.set_setting("theme_mode", "Dark", db_path=db)
        dark = store.get_setting("theme_mode", "Light", db_path=db)
        store.set_setting("theme_mode", "Light", db_path=db)
        light = store.get_setting("theme_mode", "Dark", db_path=db)
        default = store.get_setting("never_set", "Light", db_path=db)
        check("W7 theme_mode persistence round-trip",
              "Dark -> Dark, Light -> Light, unset -> default Light",
              f"dark={dark}, light={light}, default={default}",
              dark == "Dark" and light == "Light" and default == "Light")

    # W8 navigation map completeness: 8 screens, every legacy view placed,
    #    every destination is a real screen
    legacy_tabs = ["Overview", "Issues", "Quality Ops", "Columns",
                   "Analytics", "Aislewise", "Drift",
                   "KPIs & story", "History & SQL", "Export"]
    covered = {tab: any(k.startswith(tab) for k in NAV_MAP)
               for tab in legacy_tabs}
    destinations = {screen for screen, _sub in NAV_MAP.values()}
    check("W8 nav map covers every legacy view into the 8 screens",
          "10/10 legacy tabs covered; destinations subset of SCREENS; "
          "all 8 screens used",
          f"covered={covered}, destinations={sorted(destinations)}",
          len(SCREENS) == 8 and all(covered.values())
          and destinations == set(SCREENS))

    # W9 next-best-action routing
    routes = [
        next_best_action(False)["action"],
        next_best_action(True, "FAIL — blocked", critical=4,
                         issues_total=116)["screen"],
        next_best_action(True, "WARNING", critical=0,
                         issues_total=5)["screen"],
        next_best_action(True, "PASS", critical=0,
                         issues_total=0)["screen"],
    ]
    check("W9 next-best-action routing",
          "load_sample / Gate & Issues / Fix / Certify & Publish",
          " / ".join(routes),
          routes == ["load_sample", "Gate & Issues", "Fix",
                     "Certify & Publish"])

    print("IntegrityIQ v8.0 Phase 2 suite — workflow & UI")
    print("=" * 100)
    all_pass = True
    for name, expected, actual, ok in tests:
        all_pass = all_pass and ok
        print(f"[{'PASS' if ok else 'FAIL'}] {name}")
        print(f"       expected: {expected}")
        print(f"       actual:   {actual}")
    print("=" * 100)
    print(f"{sum(1 for t in tests if t[3])}/{len(tests)} tests passed")
    return 0 if all_pass else 1


if __name__ == "__main__":
    sys.exit(main())

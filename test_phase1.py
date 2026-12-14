"""
IntegrityIQ v8.0 Phase 1 — foundations test suite
==================================================
Persistence, dataset versioning, data contracts, DQ-016 freshness and the
headless CLI, each with known expected outcomes. Uses a throwaway SQLite
file in a temp directory — never the app's real integrityiq_history.db.

Run:  python test_phase1.py      (exit 0 only if all pass)
"""

import json
import os
import subprocess
import sys
import tempfile

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import store
import quality_ops as qo
from contract import (build_contract, contract_to_json, contract_to_yaml,
                      parse_contract, validate_contract, schema_diff)
from dq_engine import profile_dataframe


def sample_df():
    return pd.DataFrame({
        "order_id": ["1", "2", "3"],
        "customer_name": ["A", "B", "C"],
        "product_price": ["10", "20", "30"],
        "order_date": ["2026-12-01", "2026-12-05", "2026-12-10"],
    })


def main() -> int:
    tests = []

    def check(name, expected, actual, ok):
        tests.append((name, expected, actual, bool(ok)))

    with tempfile.TemporaryDirectory() as tmp:
        db = os.path.join(tmp, "test.db")
        df = sample_df()
        prof = profile_dataframe(df)

        # P1 persistence round-trip: config survives a fresh connection
        store.init_store(db)
        cfg = {"DQ-001": {"enabled": True, "threshold": 5},
               "DQ-006": {"enabled": False, "threshold": 0},
               "DQ-016": {"enabled": True, "threshold": 0, "max_age_days": 45}}
        store.save_rule_config(cfg, db_path=db)
        loaded = store.load_rule_config(db)  # new connection inside
        check("P1 rule config persistence round-trip",
              "DQ-001 threshold 5, DQ-006 disabled, DQ-016 max_age_days 45",
              f"DQ-001 threshold {loaded.get('DQ-001', {}).get('threshold')}, "
              f"DQ-006 enabled {loaded.get('DQ-006', {}).get('enabled')}, "
              f"DQ-016 max_age_days {loaded.get('DQ-016', {}).get('max_age_days')}",
              loaded["DQ-001"]["threshold"] == 5
              and loaded["DQ-006"]["enabled"] is False
              and loaded["DQ-016"]["max_age_days"] == 45)

        # P2 rule-change audit: editing a saved config logs old -> new
        cfg2 = dict(cfg)
        cfg2["DQ-001"] = {"enabled": True, "threshold": 2}
        n_audit = store.save_rule_config(cfg2, db_path=db)
        audit = store.load_rule_change_audit(db)
        hit = audit[(audit["rule_id"] == "DQ-001") & (audit["field"] == "threshold")]
        check("P2 rule-change audit entry written",
              "1 entry: DQ-001 threshold 5 -> 2",
              f"{n_audit} entr(ies); " + ("; ".join(
                  f"{r.rule_id} {r.field} {r.old} -> {r.new}" for r in hit.itertuples()) or "none"),
              n_audit == 1 and len(hit) == 1
              and hit.iloc[0]["old"] == "5" and hit.iloc[0]["new"] == "2")

        # P3 master list persistence
        store.save_reference_list("product_id", ["P-001", "P-002", "P-001"],
                                  source="test", db_path=db)
        vals = store.load_reference_list("product_id", db)
        check("P3 reference list persistence (deduplicated)",
              "['P-001', 'P-002']", str(vals), vals == ["P-001", "P-002"])

        # P4 dataset versioning: identical re-upload = same version
        id1, v1, new1 = store.register_dataset("orders.csv", df, types=prof["types"], db_path=db)
        id2, v2, new2 = store.register_dataset("orders.csv", df.copy(), types=prof["types"], db_path=db)
        check("P4 identical re-upload keeps version",
              "v1 new, then v1 not-new, same dataset id",
              f"v{v1} new={new1}, then v{v2} new={new2}, ids {id1}/{id2}",
              v1 == 1 and new1 and v2 == 1 and not new2 and id1 == id2)

        # P5 changed data = new version, old version retained
        df_changed = df.copy()
        df_changed.loc[0, "product_price"] = "11"
        _id3, v3, new3 = store.register_dataset("orders.csv", df_changed,
                                                types=prof["types"], db_path=db)
        info = store.dataset_info("orders.csv", db)
        check("P5 changed data creates version 2",
              "v2 new, registry latest_version 2",
              f"v{v3} new={new3}, latest={info['version_no'] if info else None}",
              v3 == 2 and new3 and info["version_no"] == 2)

        # P6 contract export/import round-trip (JSON + YAML when available)
        contract = build_contract(df, prof["types"], "orders")
        back_json = parse_contract(contract_to_json(contract), "json")
        ok_json = back_json == contract
        try:
            back_yaml = parse_contract(contract_to_yaml(contract), "yaml")
            ok_yaml = back_yaml["schema"]["required_columns"] == contract["schema"]["required_columns"]
            yaml_note = "yaml round-trip ok"
        except ValueError as exc:  # PyYAML missing: JSON-only is acceptable, said plainly
            ok_yaml, yaml_note = True, f"yaml unavailable ({exc})"
        check("P6 contract export/import round-trip",
              "JSON identical; YAML identical or plainly unavailable",
              f"json identical={ok_json}; {yaml_note}", ok_json and ok_yaml)

        # P7 contract validation: missing required column is named, Critical
        broken = df.drop(columns=["customer_name"])
        viol = validate_contract(broken, contract)
        hit = viol[(viol["column"] == "customer_name")
                   & (viol["violation"] == "Missing required column")]
        diff = schema_diff(broken, contract, prof["types"])
        check("P7 missing required column named (Critical) + schema diff",
              "Critical violation naming customer_name; diff missing=[customer_name]",
              f"{len(viol)} violation(s); diff missing={diff['missing']}",
              len(hit) == 1 and hit.iloc[0]["severity"] == "Critical"
              and diff["missing"] == ["customer_name"])

        # P8 contract holds on the drafting frame (no violations invented)
        viol_self = validate_contract(df, contract)
        check("P8 contract holds on its own drafting data",
              "0 violations", f"{len(viol_self)} violation(s)", len(viol_self) == 0)

        # P9 freshness: stale fails DQ-016, fresh passes, future = fresh
        stale = df.copy()
        stale["order_date"] = ["2025-01-01", "2025-01-05", "2025-01-10"]
        sprof = profile_dataframe(stale)
        fresh_stale = qo.freshness_check(stale, sprof["types"], max_age_days=30,
                                         as_of="2026-12-14")
        fresh_ok = qo.freshness_check(df, prof["types"], max_age_days=30,
                                      as_of="2026-12-14")
        future = df.copy()
        future["order_date"] = ["2027-03-01", "2027-03-10", "2027-03-15"]
        fprof = profile_dataframe(future)
        fresh_future = qo.freshness_check(future, fprof["types"], max_age_days=30,
                                          as_of="2026-12-14")
        rules_stale = qo.evaluate_rules(stale, sprof["types"], pd.DataFrame(
            columns=["issue_type", "severity"]), as_of="2026-12-14")
        dq16 = rules_stale[rules_stale["rule_id"] == "DQ-016"].iloc[0]
        check("P9 DQ-016 freshness (stale fails / fresh passes / future fresh)",
              "stale=True + rule Fail; fresh stale=False; future stale=False",
              f"stale={fresh_stale['stale']} (age {fresh_stale['age_days']}d), "
              f"rule {dq16['status']}; fresh={fresh_ok['stale']}; "
              f"future={fresh_future['stale']} (age {fresh_future['age_days']}d)",
              fresh_stale["stale"] and dq16["status"] == "Fail"
              and not fresh_ok["stale"] and not fresh_future["stale"])

        # P10 CLI golden numbers + exit code 1 on the bundled sample
        sample = os.path.join(HERE, "sample_messy_orders.csv")
        out_dir = os.path.join(tmp, "out")
        proc = subprocess.run(
            [sys.executable, os.path.join(HERE, "cli.py"), "run",
             "--input", sample, "--db", os.path.join(tmp, "cli.db"),
             "--out", out_dir],
            capture_output=True, text=True, timeout=300)
        report = {}
        report_path = os.path.join(out_dir, "report.json")
        if os.path.exists(report_path):
            with open(report_path, encoding="utf-8") as fh:
                report = json.load(fh)
        check("P10 CLI golden numbers + exit 1 on sample",
              "exit 1; score 97.89; 116 issues; gate FAIL",
              f"exit {proc.returncode}; score {report.get('score')}; "
              f"issues {report.get('issues_total')}; gate {report.get('gate')}",
              proc.returncode == 1 and report.get("score") == 97.89
              and report.get("issues_total") == 116
              and str(report.get("gate", "")).startswith("FAIL"))

        # P11 CLI error path: missing input exits 2, plain message
        proc_err = subprocess.run(
            [sys.executable, os.path.join(HERE, "cli.py"), "run",
             "--input", os.path.join(tmp, "does_not_exist.csv")],
            capture_output=True, text=True, timeout=60)
        check("P11 CLI missing input exits 2",
              "exit 2 with ERROR message",
              f"exit {proc_err.returncode}; {proc_err.stderr.strip()[:80]}",
              proc_err.returncode == 2 and "ERROR" in proc_err.stderr)

        # P12 v7.1 run history still works in the migrated store
        qo.record_run(db, "orders.csv", 3, 4, 99.0, "PASS", pd.DataFrame(
            columns=["severity", "column", "issue_type", "current_value"]))
        runs = qo.load_runs(db)
        check("P12 v7.1 run history intact in schema-v2 store",
              "1 run loaded, score 99.0",
              f"{len(runs)} run(s), score {runs.iloc[0]['score'] if len(runs) else None}",
              len(runs) == 1 and float(runs.iloc[0]["score"]) == 99.0)

    print("IntegrityIQ v8.0 Phase 1 suite — foundations")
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

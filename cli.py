"""
IntegrityIQ v8.0.0 — headless CLI
========================================
The pipeline without the browser, so it can be scheduled (Windows Task
Scheduler / cron) and scripted:

    python cli.py run --input orders.csv [--contract contract.json]
                      [--db path] [--out dir] [--max-age-days N]
                      [--as-of YYYY-MM-DD] [--no-record]
    python cli.py contract --input orders.csv --out contract.json
    python cli.py contract --input orders.csv --out contract.yaml

`run` prints score / issues / gate / rules summary, registers the dataset
version and records the run in the SQLite store (unless --no-record), and
writes report.json into --out when given.

Gate states (Phase 3): PASS / PASS WITH WARNINGS / FAIL / INCOMPLETE
(a rule that could not be evaluated — never a silent pass).
Exit codes (for schedulers): 0 = PASS or PASS WITH WARNINGS, 1 = FAIL,
2 = INCOMPLETE or error (unreadable input, bad contract, ...). A contract
with Critical violations also fails the run (exit 1) even if the quality
gate passes.
"""

import argparse
import io
import json
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dq_engine import profile_dataframe, scorecard, detect_issues, final_gate
from intake import IntakeError, normalise_frame, read_table_path
import governance as gov
import quality_ops as qo
import store
from contract import build_contract, load_contract, save_contract, validate_contract, schema_diff


def normalise(df: pd.DataFrame) -> pd.DataFrame:
    """Same hardened intake normalisation the app applies (Phase 5)."""
    return normalise_frame(df)


def read_input(path: str) -> pd.DataFrame:
    """Hardened intake: BOM/cp1252, duplicate headers, Bangla numerals,
    currency amounts. Empty/header-only raise IntakeError (exit 2, never
    a fake PASS on zero rows)."""
    df, notes = read_table_path(path)
    for note in notes:
        print(f"Intake note: {note}", file=sys.stderr)
    return df


def analyse(df: pd.DataFrame, dayfirst: bool = False) -> dict:
    prof = profile_dataframe(df, dayfirst=dayfirst)
    sc = scorecard(df, prof["typed"], prof["types"])
    issues = detect_issues(df, prof["typed"], prof["types"])
    return {"types": prof["types"], "typed": prof["typed"], "sc": sc,
            "issues": issues, "gate": final_gate(sc, issues)}


def cmd_run(args) -> int:
    try:
        df = read_input(args.input)
        contract = load_contract(args.contract) if args.contract else None
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    res = analyse(df, dayfirst=getattr(args, 'dayfirst', False))
    sc, issues = res["sc"], res["issues"]

    db_path = args.db or store.default_db_path()
    config = {}
    dataset_version = None
    try:
        store.init_store(db_path)
        config = store.load_rule_config(db_path)
    except Exception:
        config = {}
    if args.max_age_days is not None:
        config.setdefault("DQ-016", {"enabled": True, "threshold": 0})
        config["DQ-016"]["max_age_days"] = int(args.max_age_days)

    fk_checks = None
    try:
        lists = store.list_reference_lists(db_path)
        # A stored master list named after a column applies to that column.
        fk_checks = {name: store.load_reference_list(name, db_path)
                     for name in lists["name"].tolist() if name in df.columns} or None
    except Exception:
        fk_checks = None

    rules = qo.evaluate_rules(df, res["types"], issues, config=config,
                              fk_checks=fk_checks, as_of=args.as_of)
    gate_info = gov.gate_state(issues, rules, base_gate=res["gate"])
    gate = gate_info["label"]
    rs = qo.rules_summary(rules)
    fresh = qo.freshness_check(df, res["types"],
                               max_age_days=int((config.get("DQ-016") or {}).get(
                                   "max_age_days", qo.DEFAULT_MAX_AGE_DAYS)),
                               as_of=args.as_of)

    violations = validate_contract(df, contract) if contract else pd.DataFrame()
    diff = schema_diff(df, contract, res["types"]) if contract else None
    contract_critical = int((violations["severity"] == "Critical").sum()) if len(violations) else 0

    name = os.path.basename(args.input)
    run_id = None
    if not args.no_record:
        try:
            _ds_id, dataset_version, _is_new = store.register_dataset(
                name, df, source_file=args.input, types=res["types"], db_path=db_path)
            run_id = qo.record_run(db_path, name, len(df), len(df.columns),
                                   sc["overall"], gate, issues)
            gov.sync_issue_register(db_path, run_id, issues,
                                    dataset_name=name)
        except Exception as exc:
            print(f"WARNING: could not write to the history store ({exc}) — "
                  "results above are unaffected.", file=sys.stderr)

    sev = issues["severity"].value_counts().to_dict() if len(issues) else {}
    print(f"IntegrityIQ run — {name}")
    print(f"  Rows x columns : {len(df):,} x {len(df.columns)}"
          + (f"  (dataset version {dataset_version})" if dataset_version else ""))
    print(f"  Quality score  : {sc['overall']} / 100")
    print(f"  Issues         : {len(issues)}"
          f"  (Critical {sev.get('Critical', 0)}, High {sev.get('High', 0)},"
          f" Medium {sev.get('Medium', 0)}, Low {sev.get('Low', 0)})")
    print(f"  Gate           : {gate}")
    print(f"  Rules          : {rs['rules_passed']}/{rs['rules_evaluated']} passed"
          f" ({rs['pass_rate_pct']}%), {rs['rules_failed']} failed,"
          f" {rs['rules_disabled']} disabled, {rs['rules_not_evaluated']} not evaluated")
    failed_rules = rules[rules["status"] == "Fail"]
    for r in failed_rules.itertuples():
        print(f"    FAIL {r.rule_id} {r.rule} — {r.failed_count} failed")
    for r in rules[rules["status"] == "ERROR"].itertuples():
        print(f"    ERROR {r.rule_id} {r.rule} — {r.note}")
    print(f"  Freshness      : {fresh['note']}")
    if contract:
        print(f"  Contract       : {contract.get('contract', '(unnamed)')} — "
              f"{len(violations)} violation(s), {contract_critical} critical; "
              f"schema added={diff['added']} missing={diff['missing']} "
              f"type_changed={[t['column'] for t in diff['type_changed']]}")
        for v in violations.itertuples():
            print(f"    [{v.severity}] {v.column}: {v.violation} — {v.detail}")
    if run_id is not None:
        print(f"  Recorded       : run #{run_id} in {db_path}")

    if args.out:
        try:
            os.makedirs(args.out, exist_ok=True)
            report = {
                "dataset": name, "rows": int(len(df)), "cols": int(len(df.columns)),
                "dataset_version": dataset_version, "run_id": run_id,
                "score": sc["overall"], "gate": gate,
                "gate_state": gate_info["state"], "issues_total": int(len(issues)),
                "issues_by_severity": {k: int(sev.get(k, 0))
                                       for k in ("Critical", "High", "Medium", "Low")},
                "rules": rs,
                "failed_rules": failed_rules[["rule_id", "rule", "failed_count"]]
                                .to_dict("records"),
                "freshness": fresh,
                "contract_violations": violations.to_dict("records") if len(violations) else [],
                "schema_diff": diff,
            }
            out_path = os.path.join(args.out, "report.json")
            with open(out_path, "w", encoding="utf-8") as fh:
                json.dump(report, fh, indent=2, ensure_ascii=False, default=str)
            print(f"  Report         : {out_path}")
        except Exception as exc:
            print(f"ERROR: could not write report to {args.out}: {exc}", file=sys.stderr)
            return 2

    code = gov.gate_exit_code(gate_info["state"])
    if code == 0 and contract_critical:
        code = 1
    return code


def cmd_contract(args) -> int:
    try:
        df = read_input(args.input)
        prof = profile_dataframe(df, dayfirst=getattr(args, 'dayfirst', False))
        name = args.name or os.path.splitext(os.path.basename(args.input))[0]
        contract = build_contract(df, prof["types"], name, grain=args.grain)
        save_contract(contract, args.out)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"Contract written to {args.out} "
          f"({len(contract['schema']['required_columns'])} required columns). "
          "Review nullable flags and numeric ranges before enforcing it — "
          "they are drafted from this file's observed values.")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="cli.py", description="IntegrityIQ headless pipeline (v8.0.0)")
    parser.add_argument("--version", action="version", version="IntegrityIQ 8.0.0")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Validate a dataset; exit 0 PASS/WARNINGS / 1 FAIL / 2 INCOMPLETE or error")
    p_run.add_argument("--input", required=True, help="CSV/TSV/Excel file to validate")
    p_run.add_argument("--contract", help="Contract JSON/YAML to enforce at intake")
    p_run.add_argument("--db", help="SQLite store path (default: integrityiq_history.db beside the app)")
    p_run.add_argument("--out", help="Directory for report.json")
    p_run.add_argument("--max-age-days", type=int, help="DQ-016 freshness limit in days (default 30 or saved setting)")
    p_run.add_argument("--as-of", help="Freshness reference date YYYY-MM-DD (default today)")
    p_run.add_argument("--dayfirst", action="store_true",
                       help="Read ambiguous dates as DD/MM/YYYY (Bangladesh/UK convention)")
    p_run.add_argument("--no-record", action="store_true",
                       help="Do not register the dataset / record the run in the store")
    p_run.set_defaults(func=cmd_run)

    p_con = sub.add_parser("contract", help="Draft a data contract from a known-good file")
    p_con.add_argument("--input", required=True, help="CSV/TSV/Excel file to draft from")
    p_con.add_argument("--out", required=True, help="Output path (.json or .yaml)")
    p_con.add_argument("--name", help="Contract name (default: input file stem)")
    p_con.add_argument("--grain", help="Dataset grain, e.g. 'one row per order line'")
    p_con.add_argument("--dayfirst", action="store_true",
                       help="Read ambiguous dates as DD/MM/YYYY")
    p_con.set_defaults(func=cmd_contract)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

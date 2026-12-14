"""
IntegrityIQ v8.0 Phase 3 — governance test suite
=================================================
Issue-register lifecycle, decision log + undo, quarantine reason codes +
reconciliation + release, certification states/invalidation, standalone
HTML report numbers, evidence-pack manifest, and gate INCOMPLETE on rule
error — each with known expected outcomes. Throwaway SQLite files only;
never the app's real integrityiq_history.db.

Run:  python test_phase3.py      (exit 0 only if all pass)
"""

import io
import json
import os
import sys
import tempfile
import zipfile

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import governance as gov
import quality_ops as qo
import store
from dq_engine import (NULL_LIKE, apply_fixes, detect_issues, final_gate,
                       profile_dataframe, scorecard)
from workflow import dimension_scorecard, records_affected


def load_sample():
    df = pd.read_csv(os.path.join(HERE, "sample_messy_orders.csv"),
                     dtype=str, keep_default_na=False)
    df = df.replace(r"^\s*$", np.nan, regex=True)
    for c in df.columns:
        if pd.api.types.is_string_dtype(df[c]):
            m = df[c].astype(str).str.strip().str.lower().isin(NULL_LIKE)
            df.loc[m, c] = np.nan
    return df


def analyse(df):
    prof = profile_dataframe(df)
    sc = scorecard(df, prof["typed"], prof["types"])
    issues = detect_issues(df, prof["typed"], prof["types"])
    return prof, sc, issues


def frames_equal_values(a, b):
    a, b = a.reset_index(drop=True), b.reset_index(drop=True)
    if a.shape != b.shape or list(a.columns) != list(b.columns):
        return False
    for c in a.columns:
        for x, y in zip(a[c], b[c]):
            if pd.isna(x) and pd.isna(y):
                continue
            if str(x) != str(y):
                return False
    return True


def main() -> int:
    tests = []

    def check(name, expected, actual, ok):
        tests.append((name, expected, actual, bool(ok)))

    tmp = tempfile.mkdtemp(prefix="iq_phase3_")
    db = os.path.join(tmp, "gov.db")

    df = load_sample()
    prof, sc, issues = analyse(df)
    types, typed = prof["types"], prof["typed"]
    gate = final_gate(sc, issues)
    rules = qo.evaluate_rules(df, types, issues)
    gate_info = gov.gate_state(issues, rules, base_gate=gate)

    # G1 regression lock
    check("G1 regression lock (score / issues / gate / records affected)",
          "97.89 / 116 / FAIL / 86 of 203",
          f"{sc['overall']} / {len(issues)} / {gate_info['state']} / "
          f"{records_affected(issues, len(df))['affected_records']} of {len(df)}",
          sc["overall"] == 97.89 and len(issues) == 116
          and gate_info["state"] == "FAIL"
          and gate_info["label"] == "FAIL — blocked by Critical issue(s)"
          and records_affected(issues, len(df))["affected_records"] == 86)

    # G2 register: first sync creates open items with SLA due dates
    c1 = gov.sync_issue_register(db, 1, issues, "sample",
                                 run_at="2026-12-14T00:00:00+00:00")
    reg = gov.load_issue_register(db, now="2026-12-14T01:00:00+00:00")
    crit_reg = reg[reg["issue_type"] == "Invalid value (negative)"]
    check("G2 register created (signatures, open, Critical due +4h)",
          "18 new / all open / due 2026-12-14T04:00",
          f"{c1['new']} new / {sorted(reg['status'].unique())} / "
          f"due {crit_reg.iloc[0]['due_at']}",
          c1["new"] == 18 and (reg["status"] == "open").all()
          and crit_reg.iloc[0]["due_at"].startswith("2026-12-14T04:00")
          and int(crit_reg.iloc[0]["latest_affected"]) == 4)

    # G3 lifecycle: clean run resolves everything, fault returning reopens
    clean = df.copy()
    # fix only the Critical negatives -> that signature resolves, others stay
    fixed = clean.copy()
    for c in fixed.columns:
        if pd.api.types.is_string_dtype(fixed[c]):
            fixed[c] = fixed[c].astype(object)
    neg_rows = issues[(issues["severity"] == "Critical")]["row_index"].tolist()
    for idx in neg_rows:
        fixed.loc[idx, "product_price"] = 999.0
    _, _, issues2 = analyse(fixed)
    c2 = gov.sync_issue_register(db, 2, issues2, "sample",
                                 run_at="2026-12-15T00:00:00+00:00")
    reg2 = gov.load_issue_register(db)
    crit2 = reg2[reg2["issue_type"] == "Invalid value (negative)"].iloc[0]
    check("G3 absent signature resolves (kept, resolved_run set, trend kept)",
          "1 resolved / status resolved / run 2 / trend run1:4",
          f"{c2['resolved']} resolved / {crit2['status']} / "
          f"run {crit2['resolved_run']} / {crit2['trend']}",
          c2["resolved"] == 1 and crit2["status"] == "resolved"
          and int(crit2["resolved_run"]) == 2
          and "run 1: 4" in crit2["trend"])
    c3 = gov.sync_issue_register(db, 3, issues, "sample",
                                 run_at="2026-12-16T00:00:00+00:00")
    reg3 = gov.load_issue_register(db)
    crit3 = reg3[reg3["issue_type"] == "Invalid value (negative)"].iloc[0]
    check("G4 returning fault reopens (first_seen kept)",
          "1 reopened / open / first_seen_run 1",
          f"{c3['reopened']} reopened / {crit3['status']} / "
          f"first {crit3['first_seen_run']}",
          c3["reopened"] == 1 and crit3["status"] == "open"
          and int(crit3["first_seen_run"]) == 1)

    # G5 accepted risk requires a note
    sig = crit3["signature"]
    try:
        gov.update_issue_status(db, sig, "accepted_risk")
        accepted_without_note = "allowed (BUG)"
    except ValueError:
        accepted_without_note = "refused"
    gov.update_issue_status(db, sig, "accepted_risk",
                            note="Finance confirmed sign convention; accepted by Jahin.")
    reg4 = gov.load_issue_register(db)
    row4 = reg4[reg4["signature"] == sig].iloc[0]
    check("G5 accepted_risk needs a note, then persists",
          "refused without note / accepted_risk with note",
          f"{accepted_without_note} / {row4['status']}",
          accepted_without_note == "refused"
          and row4["status"] == "accepted_risk" and "Finance" in row4["note"])

    # G6 overdue flag from SLA due date
    reg_late = gov.load_issue_register(db, now="2027-01-01T00:00:00+00:00")
    open_late = reg_late[reg_late["status"].isin(gov.OPEN_STATUSES)]
    check("G6 SLA overdue flags open items past due",
          "all open overdue by 2027-01-01",
          f"{int(open_late['overdue'].sum())}/{len(open_late)} overdue",
          len(open_late) > 0 and open_late["overdue"].all())

    # G7 decision log: safe fixes recorded, undo-all restores exactly
    cleaned, audit = apply_fixes(df, typed, types, issues, only_safe=True)
    ids = gov.record_safe_fix_decisions(db, df, audit, "sample", 1)
    dec = gov.load_decisions(db, "sample")
    restored, undone = gov.undo_decisions(db, cleaned, "sample")
    check("G7 undo-all restores original values exactly (incl. duplicates)",
          "40 decisions / 203 rows / cell-identical",
          f"{len(ids)} decisions / {len(restored)} rows / "
          f"identical={frames_equal_values(df, restored)}",
          len(ids) == 40 and len(undone) == 40
          and frames_equal_values(df, restored)
          and (gov.load_decisions(db, "sample")["status"] == "undone").all())

    # G8 verify-first decision lifecycle proposed->approved->applied->undo
    did = gov.record_decision(db, 11, "product_price", -999.0, 999.0,
                              kind="verify", status="proposed",
                              reason="Confirmed against invoice.",
                              dataset_name="sample", dataset_version=1)
    gov.set_decision_status(db, did, "approved", "Approved by user.")
    work2 = df.copy()
    for c in work2.columns:
        if pd.api.types.is_string_dtype(work2[c]):
            work2[c] = work2[c].astype(object)
    work2.loc[11, "product_price"] = 999.0
    gov.set_decision_status(db, did, "applied", "Applied.")
    work3, undone1 = gov.undo_decisions(db, work2, "sample", last_only=True)
    check("G8 verify decision approve/apply/undo-last",
          "value 999 applied, undo restores -999",
          f"applied={work2.loc[11, 'product_price']} "
          f"undone={undone1} restored={work3.loc[11, 'product_price']}",
          undone1 == [did] and float(work3.loc[11, "product_price"]) == -999.0)

    # G9 quarantine reason codes + reconciliation invariant
    quar = qo.quarantine_split(df, typed, issues, measure="total_amount")
    qs = quar["summary"]
    codes = quar["quarantined"]["_quarantine_reason_codes"].tolist()
    check("G9 quarantine codes + reconciliation (199/4, 2.19%)",
          "DQ-004 codes / 203=199+4 / 3,247,325.36=3,176,140.01+71,185.35",
          f"{codes[0]} / {qs['reconciliation']['rows_equation']} / "
          f"{qs['reconciliation']['value_equation']}",
          qs["certified_rows"] == 199 and qs["quarantined_rows"] == 4
          and qs["measure_quarantined_pct"] == 2.19
          and all(c.startswith("DQ-004:") and "[Critical]" in c for c in codes)
          and qs["reconciliation"]["rows_ok"]
          and qs["reconciliation"]["value_ok"])

    # G10 quarantine release after fixing Critical rows
    prof2 = profile_dataframe(fixed)
    quar2 = qo.quarantine_split(fixed, prof2["typed"], issues2,
                                measure="total_amount")
    released = gov.quarantine_release(quar, quar2)
    check("G10 release path (fixed Critical rows move to certified)",
          "4 released / 0 quarantined after fix",
          f"{released} / {quar2['summary']['quarantined_rows']} quarantined",
          released == sorted(neg_rows)
          and quar2["summary"]["quarantined_rows"] == 0)

    # G11 certification: Critical can never be conditional
    cert_rejected = gov.issue_certificate(
        db, "sample", 1, store.canonical_hash(df), 1, sc["overall"],
        gate_info["label"], issues, qs, config={},
        evidence_files={"issue_queue.csv": b"a,b\n1,2\n"},
        accept_exceptions=True, issued_at="2026-12-14T00:00:00+00:00")
    check("G11 Critical present -> REJECTED even when accepting exceptions",
          "REJECTED / manifest hash present / +30d expiry",
          f"{cert_rejected['state']} / "
          f"{list(cert_rejected['manifest'])} / {cert_rejected['expires_at'][:10]}",
          cert_rejected["state"] == "REJECTED"
          and cert_rejected["manifest"]["issue_queue.csv"]["sha256"]
          and cert_rejected["expires_at"].startswith("2027-01-13"))

    # G12 conditional needs explicit acceptance; clean certifies
    try:
        gov.issue_certificate(db, "sample", 2, "hash2", 2, 99.0,
                              "PASS WITH WARNINGS", issues2,
                              quar2["summary"], accept_exceptions=False)
        conditional = "issued without acceptance (BUG)"
    except ValueError:
        conditional = "refused without acceptance"
    cert_cond = gov.issue_certificate(
        db, "sample", 2, "hash2", 2, 99.0, "PASS WITH WARNINGS",
        issues2, quar2["summary"], accept_exceptions=True,
        issued_at="2026-12-14T00:00:00+00:00")
    empty_issues = issues.iloc[0:0]
    cert_clean = gov.issue_certificate(
        db, "clean", 1, "hash3", 3, 100.0, "PASS", empty_issues,
        {"certified_rows": 10, "quarantined_rows": 0})
    check("G12 conditional acceptance + clean CERTIFIED",
          "refused / CONDITIONALLY_CERTIFIED with exceptions / CERTIFIED",
          f"{conditional} / {cert_cond['state']} "
          f"({len(cert_cond['exceptions'])} exception types) / "
          f"{cert_clean['state']}",
          conditional == "refused without acceptance"
          and cert_cond["state"] == "CONDITIONALLY_CERTIFIED"
          and len(cert_cond["exceptions"]) > 0
          and cert_clean["state"] == "CERTIFIED")

    # G13 invalidation: dataset change supersedes, rule change invalidates
    v_same = gov.certificate_validity(
        cert_cond, current_dataset_hash="hash2",
        current_ruleset_hash=gov.ruleset_hash({}),
        now="2026-12-20T00:00:00+00:00")
    v_data = gov.certificate_validity(
        cert_cond, current_dataset_hash="different",
        current_ruleset_hash=gov.ruleset_hash({}),
        now="2026-12-20T00:00:00+00:00")
    v_rules = gov.certificate_validity(
        cert_cond, current_dataset_hash="hash2",
        current_ruleset_hash=gov.ruleset_hash(
            {"DQ-001": {"enabled": False, "threshold": 0}}),
        now="2026-12-20T00:00:00+00:00")
    v_exp = gov.certificate_validity(
        cert_cond, current_dataset_hash="hash2",
        current_ruleset_hash=gov.ruleset_hash({}),
        now="2027-02-01T00:00:00+00:00")
    check("G13 validity ACTIVE/SUPERSEDED/INVALIDATED/EXPIRED",
          "ACTIVE / SUPERSEDED / INVALIDATED / EXPIRED",
          f"{v_same['validity']} / {v_data['validity']} / "
          f"{v_rules['validity']} / {v_exp['validity']}",
          [v_same["validity"], v_data["validity"], v_rules["validity"],
           v_exp["validity"]] ==
          ["ACTIVE", "SUPERSEDED", "INVALIDATED", "EXPIRED"])

    # G14 HTML report carries exact numbers + cert id, self-contained
    replay = qo.build_audit_replay(df, typed, types, issues,
                                   sc["overall"], gate, measure="total_amount")
    ctx = {
        "dataset_name": "sample_messy_orders.csv (built-in)",
        "dataset_version": 1, "rows": len(df), "cols": len(df.columns),
        "score": sc["overall"], "gate": gate_info,
        "dimensions": dimension_scorecard(df, types, issues),
        "issues": issues, "rules": rules, "quarantine": qs,
        "remediation": {"auto_fixed_changes": replay["auto_fixed_changes"],
                        "duplicate_rows_removed": replay["duplicate_rows_removed"],
                        "verify_first_remaining": replay["verify_first_remaining"],
                        "score_after": replay["score_after"]},
        "register": gov.load_issue_register(db),
        "certificate": cert_rejected,
        "generated_at": "2026-12-14T00:00:00+00:00",
    }
    report = gov.build_html_report(ctx)
    needles = ["97.89", "116", "FAIL — blocked by Critical issue(s)",
               cert_rejected["cert_id"], "REJECTED",
               "203 source = 199 certified + 4 quarantined",
               "3,247,325.36", "71,185.35", "78", "99.11", "DQ-004",
               "Sign-off"]
    missing = [n for n in needles if n not in report]
    check("G14 HTML report exact numbers + cert id, no external assets",
          "all needles present / no http refs",
          f"missing={missing} / http={'http://' in report or 'https://' in report}",
          not missing and "http://" not in report
          and "https://" not in report and replay["verify_first_remaining"] == 78
          and replay["score_after"] == 99.11)

    # G15 evidence pack manifest hashes verify
    pack_bytes, manifest = gov.build_evidence_pack(
        {"certification_report.html": report.encode("utf-8"),
         "issue_queue.csv": issues.to_csv(index=False).encode("utf-8")}, ctx)
    with zipfile.ZipFile(io.BytesIO(pack_bytes)) as z:
        names = z.namelist()
        man = json.loads(z.read("manifest.json"))
        import hashlib
        ok_hash = all(
            hashlib.sha256(z.read(n)).hexdigest() == man["files"][n]["sha256"]
            for n in man["files"])
        summary_md = z.read("run_summary.md").decode("utf-8")
    check("G15 evidence pack manifest + run summary",
          "manifest.json + run_summary.md + report, hashes verify",
          f"{sorted(names)} hashes_ok={ok_hash}",
          ok_hash and "manifest.json" in names
          and "run_summary.md" in names
          and "97.89" in summary_md and "FAIL" in summary_md)

    # G16 gate INCOMPLETE on broken rule config, never PASS
    broken = qo.evaluate_rules(
        df, types, issues,
        config={"DQ-016": {"enabled": True, "threshold": 0,
                           "max_age_days": "not-a-number"}})
    g_inc = gov.gate_state(empty_issues, broken, base_gate="PASS")
    check("G16 broken rule -> ERROR + gate INCOMPLETE (exit 2)",
          "DQ-016 ERROR / INCOMPLETE / exit 2",
          f"{broken.loc[broken['rule_id'] == 'DQ-016', 'status'].iloc[0]} / "
          f"{g_inc['state']} / exit {gov.gate_exit_code(g_inc['state'])}",
          g_inc["state"] == "INCOMPLETE"
          and gov.gate_exit_code("INCOMPLETE") == 2
          and gov.gate_exit_code("PASS") == 0
          and gov.gate_exit_code("PASS WITH WARNINGS") == 0
          and gov.gate_exit_code("FAIL") == 1)

    # G17 gate PASS / PASS WITH WARNINGS states
    g_pass = gov.gate_state(empty_issues, rules, base_gate="PASS")
    g_warn = gov.gate_state(issues2, qo.evaluate_rules(fixed, prof2["types"],
                                                       issues2),
                            base_gate="PASS")
    check("G17 PASS when clean, PASS WITH WARNINGS when non-critical remain",
          "PASS / PASS WITH WARNINGS",
          f"{g_pass['state']} / {g_warn['state']} ({g_warn['issues_total']} issues)",
          g_pass["state"] == "PASS"
          and g_warn["state"] == "PASS WITH WARNINGS"
          and g_warn["critical"] == 0)

    # G18 schema v3 migration preserves v2 data
    db2 = os.path.join(tmp, "v2.db")
    store.init_store(db2)
    store.register_dataset("keepme", df, db_path=db2)
    store.save_rule_config({"DQ-001": {"enabled": False, "threshold": 3}},
                           db_path=db2)
    version = store.init_store(db2)  # idempotent re-migrate
    info = store.dataset_info("keepme", db2)
    cfg = store.load_rule_config(db2)
    check("G18 store schema v3, v2 data preserved",
          "version 3 / dataset kept / config kept",
          f"version {version} / {info['name'] if info else None} / "
          f"DQ-001 enabled={cfg['DQ-001']['enabled']}",
          version == 3 and info is not None
          and cfg["DQ-001"]["enabled"] is False)

    width = max(len(t[0]) for t in tests)
    print("=" * 100)
    print("IntegrityIQ v8.0 Phase 3 governance suite")
    print("=" * 100)
    passed = 0
    for name, expected, actual, ok in tests:
        passed += ok
        print(f"[{'PASS' if ok else 'FAIL'}] {name.ljust(width)}")
        print(f"       expected: {expected}")
        print(f"       actual:   {actual}")
    print("=" * 100)
    print(f"{passed}/{len(tests)} tests passed")
    return 0 if passed == len(tests) else 1


if __name__ == "__main__":
    sys.exit(main())

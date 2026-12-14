"""
IntegrityIQ v8.0 Phase 5 — proof & hardening test suite
=======================================================
Seeded-defect benchmark floors (measured values), SQL parity execution,
deterministic AI fallback + payload preview, intake hardening fixtures
(empty/header-only/duplicate headers/BOM/cp1252/Bangla numerals/currency/
+880 phone/day-first), formula-injection + hostile-identifier quoting,
localhost binding, API-key non-persistence, performance smoke.
Regression numbers locked.

Run:  python test_phase5.py      (exit 0 only if all pass)
"""

import io
import os
import subprocess
import sys
import zipfile

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from ai_story import (build_insight_pack, deterministic_narrative,
                      payload_preview, verify_numbers)
from benchmark import run_benchmark
from dq_engine import (detect_issues, final_gate, mysql_create_and_checks,
                       mysql_fix_suggestions, profile_dataframe, quote_ident,
                       quote_literal, scorecard)
from exports import neutralise_formula_cells, safe_csv_bytes
from intake import IntakeError, read_table_bytes
from parity import run_parity
from perf_benchmark import full_analysis, scaled


def main():
    tests = []

    def check(name, expected, actual, ok):
        tests.append((name, expected, actual, bool(ok)))

    # ---- regression lock through the hardened intake ----
    with open(os.path.join(HERE, "sample_messy_orders.csv"), "rb") as fh:
        df, _notes = read_table_bytes(fh.read(), "sample_messy_orders.csv")
    prof = profile_dataframe(df)
    sc = scorecard(df, prof["typed"], prof["types"])
    issues = detect_issues(df, prof["typed"], prof["types"])
    check("R1 regression 97.89/116/FAIL via hardened intake",
          "97.89 / 116 / FAIL",
          f"{sc['overall']} / {len(issues)} / {final_gate(sc, issues)[:4]}",
          sc["overall"] == 97.89 and len(issues) == 116
          and final_gate(sc, issues).startswith("FAIL"))

    # ---- seeded-defect benchmark (floors = measured values) ----
    bench = run_benchmark()
    t = bench["table"].set_index("issue_type")
    check("B1 clean dataset has zero issues before injection", "0",
          str(bench["clean_issues"]), bench["clean_issues"] == 0)
    core = ["Missing value", "Invalid email format",
            "Invalid value (negative)", "Invalid value (zero quantity)",
            "Date anomaly (future date)",
            "Inconsistent format (whitespace)",
            "Inconsistent category (case variant)",
            "Cross-field mismatch (total ≠ price × qty)",
            "Date order violation (end before start)", "Duplicate row",
            "Identifier duplicate (DQ-014)"]
    check("B2 core detectors precision=recall=1.0 (measured)",
          "11 types at 1.0/1.0",
          "; ".join(f"{c} {t.loc[c,'precision']}/{t.loc[c,'recall']}"
                    for c in core),
          all(t.loc[c, "precision"] == 1.0 and t.loc[c, "recall"] == 1.0
              for c in core))
    check("B3 outlier recall 1.0, precision 0.6667 (zero-qty totals, documented)",
          "recall 1.0, precision 0.6667, FP 40",
          f"recall {t.loc['Outlier','recall']}, precision "
          f"{t.loc['Outlier','precision']}, FP {t.loc['Outlier','false_positives']}",
          t.loc["Outlier", "recall"] == 1.0
          and abs(t.loc["Outlier", "precision"] - 0.6667) < 0.001
          and t.loc["Outlier", "false_positives"] == 40)
    tp = int(t["true_positives"].sum()); fp = int(t["false_positives"].sum())
    fn = int(t["false_negatives"].sum())
    check("B4 overall precision 0.9431 / recall 1.0000 (680 TP, 41 FP, 0 FN)",
          "0.9431 / 1.0000", f"{tp/(tp+fp):.4f} / {tp/(tp+fn):.4f} "
          f"({tp} TP, {fp} FP, {fn} FN)",
          (tp, fp, fn) == (680, 41, 0))

    # ---- SQL parity execution ----
    parity = run_parity()
    check("P1 SQL parity: every executed comparison matches",
          "32 executed, 32 matched, 0 mismatched",
          f"{parity['executed']} executed, {parity['matched']} matched, "
          f"{parity['mismatched']} mismatched",
          parity["executed"] == 32 and parity["mismatched"] == 0)
    not_exec = parity["table"][parity["table"]["source"] == "Not executed"]
    check("P2 non-executable checks listed with reasons (no live-MySQL claim)",
          "5 not-executed rows with notes",
          f"{len(not_exec)} rows",
          len(not_exec) == 5 and not_exec["note"].str.len().min() > 20)

    # ---- AI deterministic fallback + payload preview ----
    from dq_engine import missing_by_column
    pack = build_insight_pack(df, prof["types"], prof["typed"], sc,
                              final_gate(sc, issues), issues,
                              missing_by_column(df))
    out = deterministic_narrative(pack)
    check("A1 offline narrative labelled, exact score/gate/issues, verified",
          "label + 97.89 + FAIL + 116, suspicious []",
          f"suspicious={out['suspicious_numbers']}",
          "Offline deterministic" in out["story"] and "97.89" in out["story"]
          and "FAIL" in out["story"] and "116" in out["story"]
          and out["suspicious_numbers"] == []
          and verify_numbers(out["story"], pack) == [])
    preview = payload_preview(pack, provider_name="OpenAI (ChatGPT)",
                              model="gpt-4o-mini")
    preview_text = str(preview)
    check("A2 payload preview exact, no raw rows, no key material",
          "messages present, contains_raw_rows False, no customer name",
          f"raw={preview['contains_raw_rows']}",
          preview["contains_raw_rows"] is False
          and len(preview["messages"]) == 2
          and "Nusrat" not in preview_text
          and "api_key" not in preview_text.lower().replace("api key", ""))

    # ---- intake hardening fixtures ----
    def intake(raw, name="x.csv"):
        return read_table_bytes(raw, name)

    for label, raw, needle in [
            ("empty file", b"", "empty (0 bytes)"),
            ("header-only", b"a,b,c\n", "zero data rows"),
            ("blank lines", b"\n\n\n", "no data rows")]:
        try:
            intake(raw)
            msg = "no error raised"
        except IntakeError as exc:
            msg = str(exc)
        check(f"I-{label}: plain-English IntakeError, no fake PASS",
              f"message containing '{needle}'", msg, needle in msg)

    d, notes = intake(b"a,a,b\n1,2,3\n")
    check("I-duplicate headers renamed with note", "a, a__2, b + note",
          f"{list(d.columns)} {notes}",
          list(d.columns) == ["a", "a__2", "b"] and bool(notes))
    d, _ = intake(b"\xef\xbb\xbfname,city\nRahim,Dhaka\n")
    check("I-BOM stripped", "columns name,city", str(list(d.columns)),
          list(d.columns) == ["name", "city"])
    d, notes = intake("name,city\nJosé,Dhaka\n".encode("cp1252"))
    check("I-cp1252 decoded with note", "José + cp1252 note",
          f"{d.iloc[0,0]} {notes}",
          d.iloc[0, 0] == "José" and any("cp1252" in n for n in notes))
    d, _ = intake("order_id,total_amount,phone\n"
                  "1,\"৳১,২৫০.৫০\",+8801712345678\n"
                  "2,Tk 500,01712345678\n"
                  "3,\"BDT 2,000\",01312345678\n".encode("utf-8"))
    p = profile_dataframe(d)
    check("I-Bangla numerals + currency amounts become numbers",
          "1250.50 / 500 / 2000, total_amount numeric",
          f"{d['total_amount'].tolist()} {p['types']['total_amount']}",
          d["total_amount"].tolist() == ["1250.50", "500", "2000"]
          and p["types"]["total_amount"] == "numeric")
    hints = dict(zip(p["column_stats"]["column"],
                     p["column_stats"]["semantic_hint"]))
    check("I-+880 phone recognised in profiling, not typed numeric",
          "phone (BD mobile), type text",
          f"{hints.get('phone')}, type {p['types']['phone']}",
          hints.get("phone") == "phone (BD mobile)"
          and p["types"]["phone"] == "text")
    d, notes = intake(b"amount\n100\n200\n")
    p1 = profile_dataframe(d)
    check("I-single column profiles without crash + note",
          "numeric + single-column note",
          f"{p1['types']} {notes}",
          p1["types"]["amount"] == "numeric"
          and any("Single-column" in n for n in notes))
    d, notes = intake(b"a,b\n1,\n2,\n")
    p2 = profile_dataframe(d)
    iss2 = detect_issues(d, p2["typed"], p2["types"])
    check("I-all-null column kept, every row missing, no crash",
          "2 missing issues in b + note",
          f"{int(((iss2['column']=='b')).sum())} {notes}",
          int((iss2["column"] == "b").sum()) == 2
          and any("completely empty" in n for n in notes))
    d, _ = intake(b"id,order_date\n1,03/04/2026\n2,04/05/2026\n3,05/06/2026\n")
    month_first = profile_dataframe(d)["typed"]["order_date"].iloc[0]
    day_first = profile_dataframe(d, dayfirst=True)["typed"]["order_date"].iloc[0]
    check("I-day-first toggle changes ambiguous date reading",
          "03/04 -> Mar 4 default, Apr 3 day-first",
          f"{month_first.date()} / {day_first.date()}",
          str(month_first.date()) == "2026-03-04"
          and str(day_first.date()) == "2026-04-03")

    # CLI: header-only exits 2, sample exits 1
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        bad = os.path.join(tmp, "header_only.csv")
        with open(bad, "wb") as fh:
            fh.write(b"a,b\n")
        r_bad = subprocess.run([sys.executable, os.path.join(HERE, "cli.py"),
                                "run", "--input", bad, "--no-record"],
                               capture_output=True, text=True)
        r_ok = subprocess.run([sys.executable, os.path.join(HERE, "cli.py"),
                               "run", "--input",
                               os.path.join(HERE, "sample_messy_orders.csv"),
                               "--no-record"], capture_output=True, text=True)
    check("I-CLI header-only exit 2 (never PASS), sample exit 1",
          "2 / 1", f"{r_bad.returncode} / {r_ok.returncode}",
          r_bad.returncode == 2 and r_ok.returncode == 1
          and "zero data rows" in r_bad.stderr)

    # ---- security ----
    evil = pd.DataFrame({"name": ["=2+2", "+cmd", "-2+2", "@SUM(A1:A9)",
                                  "  =HYPERLINK(x)", "normal", -5],
                         "amount": [1, 2, 3, 4, 5, 6, -7]})
    safe = neutralise_formula_cells(evil)
    csv_text = safe_csv_bytes(evil).decode("utf-8")
    check("S1 formula injection neutralised in CSV export",
          "apostrophe-prefixed =, +, -, @ cells; numbers untouched",
          csv_text.replace("\n", " | "),
          safe["name"].tolist()[:5] == ["'=2+2", "'+cmd", "'-2+2",
                                        "'@SUM(A1:A9)", "'  =HYPERLINK(x)"]
          and safe["name"].tolist()[5] == "normal"
          and safe["amount"].tolist()[-1] == -7)
    hostile = 'x"; DROP TABLE t; --'
    sql = mysql_create_and_checks("t; DROP TABLE u",
                                  {hostile: "numeric", "total_amount": "numeric"})
    check("S2 hostile identifier safely quoted in generated SQL",
          "backtick-quoted, embedded backticks doubled",
          quote_ident(hostile),
          quote_ident(hostile) == f"`{hostile}`"
          and quote_ident("a`b") == "`a``b`"
          and "`t; DROP TABLE u`" in sql
          and "DROP TABLE t; --`" in sql)
    fix = mysql_fix_suggestions(pd.DataFrame([{
        "issue_type": "Invalid email format", "column": hostile,
        "row_index": 1, "current_value": "o'brien", "suggested_value": "a@b.c",
        "reason": "test"}]), "tbl")
    check("S3 fix-template literals escaped",
          "'o''brien' in UPDATE", fix.splitlines()[-1],
          "'o''brien'" in fix and quote_literal("o'brien") == "'o''brien'")
    with open(os.path.join(HERE, ".streamlit", "config.toml")) as fh:
        config = fh.read()
    with open(os.path.join(HERE, "Launch IntegrityIQ.bat")) as fh:
        launcher = fh.read()
    with open(os.path.join(HERE, ".gitignore")) as fh:
        gitignore = fh.read()
    check("S4 localhost bind + usage stats off (config and launcher)",
          "127.0.0.1 + gatherUsageStats false both places",
          "config/launcher checked",
          'address = "127.0.0.1"' in config
          and "gatherUsageStats = false" in config
          and "--server.address 127.0.0.1" in launcher
          and "--browser.gatherUsageStats false" in launcher)
    check("S5 .gitignore covers db/runs/.env",
          "*.db, runs/, .env present", gitignore.replace("\n", " "),
          "*.db" in gitignore and "runs/" in gitignore
          and "\n.env" in gitignore)
    # API keys never persisted: no code writes a key to store/db/file.
    offenders = []
    for fname in os.listdir(HERE):
        if fname.endswith(".py") and not fname.startswith("test_"):
            with open(os.path.join(HERE, fname), encoding="utf-8") as fh:
                for line in fh:
                    low = line.lower()
                    if ("api_key" in low or "ai_key" in low) and any(
                            w in low for w in ("set_setting", "insert",
                                               "to_csv", "write(",
                                               "session_state.ai_key_"
                                               "persist")):
                        offenders.append(f"{fname}: {line.strip()}")
    check("S6 API keys never persisted (grep audit)",
          "no key-writing code paths", "; ".join(offenders) or "none found",
          not offenders)

    # ---- performance smoke (full table in README from perf_benchmark.py) ----
    import time
    start = time.perf_counter()
    result = full_analysis(scaled(10_000))
    elapsed = time.perf_counter() - start
    check("F1 full analysis 10k rows completes, clean score/issues",
          "score 100, 0 issues, seconds reported",
          f"score {result['score']}, issues {result['issues']}, "
          f"{elapsed:.2f}s on this machine",
          result["score"] == 100.0 and result["issues"] == 0)

    width = max(len(t[0]) for t in tests)
    print("=" * 100)
    print("IntegrityIQ v8.0 Phase 5 proof & hardening suite")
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

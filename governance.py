"""
IntegrityIQ v8.0 Phase 3 — Governance
======================================
The layer that turns findings into a managed process (four-AI consensus,
14 Dec 2026). Everything persists in the same SQLite store (schema v3):

1. Issue register — one durable record per issue SIGNATURE (column +
   issue type), with lifecycle open -> acknowledged -> in_progress ->
   resolved / accepted_risk, SLA due date, per-run affected counts.
   Resolved signatures are never deleted; if the fault returns the issue
   reopens. Accepted risk requires a written note.
2. Decision log — every data change is a decision (proposed -> approved /
   rejected -> applied -> undone) with an immutable event history. Safe
   auto-fixes, user-confirmed verify-first values and manual edits all
   land here; undo restores the original values exactly. Nothing is ever
   invented: a verify-first decision carries the value the USER supplied.
3. Certification — a formal record (UUID, dataset version + hash, ruleset
   hash, evidence manifest with SHA-256 per file, 30-day expiry) in one
   of CERTIFIED / CONDITIONALLY_CERTIFIED / REJECTED. Conditional means
   the user explicitly accepted listed non-critical exceptions; a
   Critical issue can NEVER be conditionally certified. If the dataset
   or rule config changes afterwards the certificate shows
   SUPERSEDED / INVALIDATED instead of silently staying "valid".
4. Standalone HTML certification report — one self-contained file (inline
   CSS, no external assets) whose numbers match the app exactly.
5. Gate states — PASS / PASS WITH WARNINGS / FAIL / INCOMPLETE. A rule
   that errors makes the gate INCOMPLETE, never PASS.

Detection, scoring and the sample regression (97.89 / 116 / FAIL /
199-4 quarantine) are untouched: this module governs, it does not detect.
"""

import hashlib
import html
import io
import json
import os
import sqlite3
import uuid
import zipfile
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

import store as iq_store
from quality_ops import RULE_CATALOGUE

ISSUE_STATUSES = ["open", "acknowledged", "in_progress", "resolved",
                  "accepted_risk"]
OPEN_STATUSES = ("open", "acknowledged", "in_progress")
DECISION_KINDS = ("auto", "verify", "manual")
DECISION_STATUSES = ("proposed", "approved", "rejected", "applied", "undone")
CERT_STATES = ("CERTIFIED", "CONDITIONALLY_CERTIFIED", "REJECTED")
CERT_VALIDITY_DAYS = 30

_RULE_OF_TYPE = {r["issue_type"]: r["rule_id"] for r in RULE_CATALOGUE
                 if r["issue_type"]}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_ts(ts):
    if ts is None:
        return datetime.now(timezone.utc)
    if isinstance(ts, datetime):
        return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _connect(db_path=None) -> sqlite3.Connection:
    iq_store.init_store(db_path)
    con = sqlite3.connect(db_path or iq_store.default_db_path())
    con.row_factory = sqlite3.Row
    return con


# --------------------------------------------------------------------------
# 5. GATE STATES
# --------------------------------------------------------------------------
def gate_state(issues: pd.DataFrame, rules: pd.DataFrame = None,
               base_gate: str = "") -> dict:
    """The publication gate as an explicit state.

    INCOMPLETE  a rule could not be evaluated (status ERROR) — the dataset
                was not fully checked, so it must never read as PASS.
    FAIL        at least one Critical issue blocks publishing.
    PASS WITH WARNINGS  no Critical, but non-critical issues remain (or the
                score gate warned) — publishable only with eyes open.
    PASS        no issues at all.
    """
    critical = high = total = 0
    if issues is not None and len(issues):
        total = int(len(issues))
        critical = int((issues["severity"] == "Critical").sum())
        high = int((issues["severity"] == "High").sum())
    error_rules = []
    if rules is not None and len(rules) and "status" in rules:
        error_rules = rules.loc[rules["status"] == "ERROR", "rule_id"].tolist()
    if error_rules:
        state = "INCOMPLETE"
        label = ("INCOMPLETE — rule(s) could not be evaluated: "
                 + ", ".join(error_rules))
        reason = ("The dataset was not fully checked. Fix the rule "
                  "configuration/data and re-run; an unchecked dataset "
                  "never passes.")
    elif critical:
        state = "FAIL"
        label = "FAIL — blocked by Critical issue(s)"
        reason = f"{critical} Critical issue(s) block publishing the full dataset."
    elif total or str(base_gate).startswith("WARNING"):
        state = "PASS WITH WARNINGS"
        label = (f"PASS WITH WARNINGS — {total} non-critical issue(s) remain"
                 if total else "PASS WITH WARNINGS — score gate warning")
        reason = ("No Critical issues, but the remaining findings should be "
                  "fixed or explicitly accepted before publishing.")
    else:
        state = "PASS"
        label = "PASS"
        reason = "No issues found."
    return {"state": state, "label": label, "reason": reason,
            "critical": critical, "high": high, "issues_total": total,
            "error_rules": error_rules}


def gate_exit_code(state: str) -> int:
    """CLI exit code for a gate state: 0 PASS / PASS WITH WARNINGS,
    1 FAIL, 2 INCOMPLETE (or error)."""
    if state in ("PASS", "PASS WITH WARNINGS"):
        return 0
    if state == "FAIL":
        return 1
    return 2


# --------------------------------------------------------------------------
# 1. ISSUE REGISTER
# --------------------------------------------------------------------------
def register_signature(column: str, issue_type: str) -> str:
    """Stable register identity: the same fault (column + type) across runs,
    however many rows it touches each time."""
    raw = f"{column}|{issue_type}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:12]


def sync_issue_register(db_path, run_id, issues: pd.DataFrame,
                        dataset_name: str = None, run_at=None) -> dict:
    """Fold one recorded run into the register.

    Present signatures upsert (first_seen kept, last_seen + occurrence
    count updated; a resolved signature that reappears REOPENS).
    Previously-open signatures absent from this run become resolved
    (resolved_run set, record kept forever). accepted_risk is a human
    decision and is never auto-resolved or auto-reopened.
    Returns {new, reopened, resolved, present} counts.
    """
    when = _parse_ts(run_at)
    when_iso = when.isoformat(timespec="seconds")
    present = {}
    if issues is not None and len(issues):
        for (col, itype), g in issues.groupby(["column", "issue_type"]):
            sig = register_signature(str(col), str(itype))
            first = g.iloc[0]
            present[sig] = {
                "column": str(col), "issue_type": str(itype),
                "severity": str(first["severity"]),
                "owner": str(first["owner_role"]),
                "sla_hours": int(first["sla_hours"]),
                "affected": int(len(g)),
            }
    counts = {"new": 0, "reopened": 0, "resolved": 0, "present": len(present)}
    con = _connect(db_path)
    try:
        existing = {r["signature"]: dict(r) for r in
                    con.execute("SELECT * FROM issues").fetchall()}
        for sig, info in present.items():
            con.execute(
                "INSERT OR REPLACE INTO issue_occurrences"
                " (run_id, signature, affected_count, seen_at) VALUES (?, ?, ?, ?)",
                (run_id, sig, info["affected"], when_iso))
            old = existing.get(sig)
            if old is None:
                due = (when + timedelta(hours=info["sla_hours"])).isoformat(timespec="seconds")
                con.execute(
                    "INSERT INTO issues (signature, dataset_name, rule_id,"
                    " issue_type, column_name, severity, owner, sla_hours,"
                    " first_seen_run, last_seen_run, first_seen_at, last_seen_at,"
                    " status, due_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)",
                    (sig, dataset_name, _RULE_OF_TYPE.get(info["issue_type"]),
                     info["issue_type"], info["column"], info["severity"],
                     info["owner"], info["sla_hours"], run_id, run_id,
                     when_iso, when_iso, due))
                counts["new"] += 1
            elif old["status"] == "resolved":
                due = (when + timedelta(hours=info["sla_hours"])).isoformat(timespec="seconds")
                con.execute(
                    "UPDATE issues SET status='open', resolved_run=NULL,"
                    " last_seen_run=?, last_seen_at=?, due_at=?, severity=?,"
                    " owner=?, sla_hours=? WHERE signature=?",
                    (run_id, when_iso, due, info["severity"], info["owner"],
                     info["sla_hours"], sig))
                counts["reopened"] += 1
            else:
                con.execute(
                    "UPDATE issues SET last_seen_run=?, last_seen_at=?,"
                    " severity=?, owner=?, sla_hours=? WHERE signature=?",
                    (run_id, when_iso, info["severity"], info["owner"],
                     info["sla_hours"], sig))
        for sig, old in existing.items():
            if sig not in present and old["status"] in OPEN_STATUSES:
                con.execute(
                    "UPDATE issues SET status='resolved', resolved_run=?"
                    " WHERE signature=?", (run_id, sig))
                counts["resolved"] += 1
        con.commit()
        return counts
    finally:
        con.close()


def update_issue_status(db_path, signature: str, status: str,
                        note: str = None) -> None:
    """Move one register issue. accepted_risk REQUIRES a note — accepting
    a risk silently is exactly what the register exists to prevent."""
    if status not in ISSUE_STATUSES:
        raise ValueError(f"Unknown issue status '{status}'. "
                         f"Use one of: {', '.join(ISSUE_STATUSES)}.")
    if status == "accepted_risk" and not (note and str(note).strip()):
        raise ValueError("Accepted risk requires a note explaining why the "
                         "risk is acceptable and who accepted it.")
    con = _connect(db_path)
    try:
        cur = con.execute(
            "UPDATE issues SET status=?, note=COALESCE(?, note)"
            " WHERE signature=?", (status, note, signature))
        if cur.rowcount == 0:
            raise ValueError(f"No register issue with signature {signature}.")
        con.commit()
    finally:
        con.close()


def load_issue_register(db_path=None, severity=None, owner=None,
                        status=None, now=None) -> pd.DataFrame:
    """Register with per-signature affected-count trend and SLA overdue flag."""
    con = _connect(db_path)
    try:
        reg = pd.read_sql_query("SELECT * FROM issues ORDER BY"
                                " CASE severity WHEN 'Critical' THEN 0"
                                " WHEN 'High' THEN 1 WHEN 'Medium' THEN 2"
                                " ELSE 3 END, first_seen_at", con)
        occ = pd.read_sql_query(
            "SELECT run_id, signature, affected_count FROM issue_occurrences"
            " ORDER BY run_id", con)
    finally:
        con.close()
    if not len(reg):
        return reg.assign(trend=pd.Series(dtype=str),
                          overdue=pd.Series(dtype=bool),
                          latest_affected=pd.Series(dtype=int))
    trends, latest = {}, {}
    for sig, g in occ.groupby("signature"):
        trends[sig] = " → ".join(f"run {int(r.run_id)}: {int(r.affected_count)}"
                                  for r in g.itertuples())
        latest[sig] = int(g.iloc[-1]["affected_count"])
    reg["trend"] = reg["signature"].map(trends).fillna("")
    reg["latest_affected"] = reg["signature"].map(latest).fillna(0).astype(int)
    when = _parse_ts(now)
    reg["overdue"] = [
        bool(s in OPEN_STATUSES and d and _parse_ts(d) < when)
        for s, d in zip(reg["status"], reg["due_at"])]
    if severity:
        reg = reg[reg["severity"].isin(severity)]
    if owner:
        reg = reg[reg["owner"].isin(owner)]
    if status:
        reg = reg[reg["status"].isin(status)]
    return reg.reset_index(drop=True)


# --------------------------------------------------------------------------
# 2. DECISION LOG + APPROVAL / UNDO
# --------------------------------------------------------------------------
def _encode_value(v) -> str:
    """Type-tagged JSON so undo restores the exact original value
    (NaN vs empty string vs 999.0 vs '999' are different facts)."""
    if v is None or (isinstance(v, float) and np.isnan(v)) or v is pd.NA:
        return json.dumps({"t": "null"})
    if isinstance(v, (bool, np.bool_)):
        return json.dumps({"t": "bool", "v": bool(v)})
    if isinstance(v, (int, np.integer)):
        return json.dumps({"t": "int", "v": int(v)})
    if isinstance(v, (float, np.floating)):
        return json.dumps({"t": "float", "v": float(v)})
    return json.dumps({"t": "str", "v": str(v)})


def _decode_value(s):
    if s is None:
        return None
    try:
        d = json.loads(s)
    except (TypeError, ValueError):
        return s
    if not isinstance(d, dict) or "t" not in d:
        return s
    if d["t"] == "null":
        return np.nan
    return d.get("v")


def _log_event(con, decision_id, event, detail=""):
    con.execute("INSERT INTO decision_events (decision_id, ts, event, detail)"
                " VALUES (?, ?, ?, ?)", (decision_id, _now(), event, detail))


def record_decision(db_path, row_ref, column, old_value, new_value,
                    kind="manual", status="applied", reason="",
                    dataset_name=None, dataset_version=None,
                    snapshot=None) -> int:
    """Write one decision + its first event. Returns the decision id."""
    if kind not in DECISION_KINDS:
        raise ValueError(f"Unknown decision kind '{kind}'.")
    if status not in DECISION_STATUSES:
        raise ValueError(f"Unknown decision status '{status}'.")
    con = _connect(db_path)
    try:
        cur = con.execute(
            "INSERT INTO decisions (ts, dataset_name, dataset_version, row_ref,"
            " column_name, old_value, new_value, kind, status, reason,"
            " snapshot_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (_now(), dataset_name,
             str(dataset_version) if dataset_version is not None else None,
             str(row_ref), str(column), _encode_value(old_value),
             _encode_value(new_value), kind, status, reason,
             json.dumps(snapshot) if snapshot is not None else None))
        did = int(cur.lastrowid)
        _log_event(con, did, status, reason)
        con.commit()
        return did
    finally:
        con.close()


def set_decision_status(db_path, decision_id: int, status: str,
                        detail: str = "") -> None:
    """Transition a decision; the event history is append-only, so the
    full proposed -> approved -> applied -> undone trail survives."""
    if status not in DECISION_STATUSES:
        raise ValueError(f"Unknown decision status '{status}'.")
    con = _connect(db_path)
    try:
        cur = con.execute("UPDATE decisions SET status=? WHERE id=?",
                          (status, int(decision_id)))
        if cur.rowcount == 0:
            raise ValueError(f"No decision with id {decision_id}.")
        _log_event(con, int(decision_id), status, detail)
        con.commit()
    finally:
        con.close()


def record_safe_fix_decisions(db_path, before_df: pd.DataFrame,
                              audit: pd.DataFrame, dataset_name=None,
                              dataset_version=None) -> list:
    """Decision records for an apply_fixes audit log. Cell changes record
    old/new exactly; the duplicate-removal entry snapshots the removed
    rows (with positions) so undo can put them back."""
    ids = []
    if audit is None or not len(audit):
        return ids
    for r in audit.itertuples():
        if r.column == "(entire row)":
            dup_mask = before_df.duplicated(keep="first")
            removed = before_df[dup_mask]
            snapshot = [{"position": int(pos),
                         "values": {str(c): _encode_value(v)
                                    for c, v in row.items()}}
                        for pos, (_, row) in enumerate(before_df.iterrows())
                        if dup_mask.iloc[pos]]
            ids.append(record_decision(
                db_path, "-", "(entire row)", r.old_value, r.new_value,
                kind="auto", status="applied",
                reason=f"Duplicate row removal: {r.reason}",
                dataset_name=dataset_name, dataset_version=dataset_version,
                snapshot=snapshot))
        else:
            ids.append(record_decision(
                db_path, r.row_index, r.column, r.old_value, r.new_value,
                kind="auto", status="applied",
                reason=f"{r.issue_type}: {r.reason}",
                dataset_name=dataset_name, dataset_version=dataset_version))
    return ids


def load_decisions(db_path=None, dataset_name=None, limit=200) -> pd.DataFrame:
    con = _connect(db_path)
    try:
        q = ("SELECT id, ts, dataset_name, dataset_version, row_ref,"
             " column_name, old_value, new_value, kind, status, reason"
             " FROM decisions")
        params = []
        if dataset_name:
            q += " WHERE dataset_name = ?"
            params.append(dataset_name)
        q += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        df = pd.read_sql_query(q, con, params=params)
    finally:
        con.close()
    if len(df):
        df["old_display"] = df["old_value"].apply(
            lambda s: "" if _decode_value(s) is np.nan or
            (isinstance(_decode_value(s), float) and np.isnan(_decode_value(s)))
            else str(_decode_value(s)))
        df["new_display"] = df["new_value"].apply(
            lambda s: "" if isinstance(_decode_value(s), float)
            and np.isnan(_decode_value(s)) else str(_decode_value(s)))
    return df


def _undo_one(con, row, df: pd.DataFrame) -> pd.DataFrame:
    """Restore one applied decision's original value(s) in df."""
    out = df.copy()
    for c in out.columns:
        if pd.api.types.is_string_dtype(out[c]):
            out[c] = out[c].astype(object)
    if row["column_name"] == "(entire row)" and row["snapshot_json"]:
        snapshot = json.loads(row["snapshot_json"])
        records = []
        for item in snapshot:
            rec = {c: _decode_value(v) for c, v in item["values"].items()}
            rec["_iq_position"] = item["position"]
            records.append(rec)
        if records:
            restored = pd.DataFrame(records)
            current = out.reset_index(drop=True).copy()
            current["_iq_position"] = [p + 0.5 for p in range(len(current))]
            # Original positions interleave: kept rows held the other slots.
            kept_positions = sorted(set(range(len(current) + len(restored)))
                                    - {r["_iq_position"] for r in records})
            if len(kept_positions) == len(current):
                current["_iq_position"] = kept_positions
            merged = pd.concat([current, restored], ignore_index=True)
            merged = merged.sort_values("_iq_position").drop(
                columns=["_iq_position"]).reset_index(drop=True)
            return merged[[c for c in df.columns if c in merged.columns]]
        return out
    col = row["column_name"]
    if col not in out.columns:
        raise ValueError(f"Cannot undo: column '{col}' is not in the dataset.")
    try:
        idx = int(row["row_ref"])
    except (TypeError, ValueError):
        idx = row["row_ref"]
    if idx not in out.index:
        # After duplicate removal the frame was re-indexed; fall back to
        # positional row_ref when it is inside the frame.
        if isinstance(idx, int) and 0 <= idx < len(out):
            idx = out.index[idx]
        else:
            raise ValueError(f"Cannot undo: row {row['row_ref']} is not in "
                             "the current dataset.")
    out.loc[idx, col] = _decode_value(row["old_value"])
    return out


def undo_decisions(db_path, df: pd.DataFrame, dataset_name=None,
                   last_only=False):
    """Undo applied decisions (latest first), restoring original values
    exactly and marking each decision undone (history preserved).
    Returns (df, [undone decision ids])."""
    con = _connect(db_path)
    try:
        q = "SELECT * FROM decisions WHERE status='applied'"
        params = []
        if dataset_name:
            q += " AND dataset_name = ?"
            params.append(dataset_name)
        q += " ORDER BY id DESC"
        if last_only:
            q += " LIMIT 1"
        rows = [dict(r) for r in con.execute(q, params).fetchall()]
        undone = []
        out = df
        for row in rows:
            out = _undo_one(con, row, out)
            con.execute("UPDATE decisions SET status='undone' WHERE id=?",
                        (row["id"],))
            _log_event(con, row["id"], "undone",
                       "Original value restored by undo.")
            undone.append(int(row["id"]))
        con.commit()
        return out, undone
    finally:
        con.close()


# --------------------------------------------------------------------------
# 3. CERTIFICATION
# --------------------------------------------------------------------------
def ruleset_hash(config: dict = None) -> str:
    """Hash of the effective ruleset: catalogue identity + saved config.
    Any rule edit changes it, which is what invalidates certificates."""
    payload = {
        "catalogue": [(r["rule_id"], r["severity"], r["owner"],
                       r["sla_hours"], r["fix_policy"])
                      for r in RULE_CATALOGUE],
        "config": config or {},
    }
    raw = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def evidence_manifest(files: dict) -> dict:
    """{filename: {sha256, bytes}} for evidence file contents."""
    return {name: {"sha256": hashlib.sha256(data).hexdigest(),
                   "bytes": len(data)}
            for name, data in sorted((files or {}).items())}


def issue_certificate(db_path, dataset_name, dataset_version, dataset_hash,
                      run_id, score, gate_label, issues: pd.DataFrame,
                      quarantine_summary: dict, config: dict = None,
                      evidence_files: dict = None,
                      accept_exceptions: bool = False,
                      issued_at=None) -> dict:
    """Issue a certificate record and return it as a dict.

    State rules (no exceptions):
      Critical issues present            -> REJECTED (acceptance cannot
                                            bypass a Critical failure)
      No issues                          -> CERTIFIED
      Non-critical issues + explicit
        acceptance of the listed
        exceptions                       -> CONDITIONALLY_CERTIFIED
      Non-critical issues, not accepted  -> ValueError (fix them or
                                            accept them explicitly)
    """
    critical = int((issues["severity"] == "Critical").sum()) \
        if issues is not None and len(issues) else 0
    total = int(len(issues)) if issues is not None else 0
    exceptions = []
    if issues is not None and len(issues):
        non_crit = issues[issues["severity"] != "Critical"]
        exceptions = [{"issue_type": str(t), "count": int(n)}
                      for t, n in non_crit["issue_type"].value_counts().items()]
    if critical:
        state = "REJECTED"
    elif total == 0:
        state = "CERTIFIED"
        exceptions = []
    elif accept_exceptions:
        state = "CONDITIONALLY_CERTIFIED"
    else:
        raise ValueError(
            f"{total} non-critical issue(s) remain. Fix them, or explicitly "
            "accept the listed exceptions to issue a conditional certificate.")
    when = _parse_ts(issued_at)
    cert = {
        "cert_id": str(uuid.uuid4()),
        "dataset_name": dataset_name,
        "dataset_version": dataset_version,
        "dataset_hash": dataset_hash,
        "run_id": run_id,
        "ruleset_hash": ruleset_hash(config),
        "score": float(score),
        "gate": gate_label,
        "state": state,
        "clean_rows": int(quarantine_summary.get("certified_rows", 0)),
        "quarantined_rows": int(quarantine_summary.get("quarantined_rows", 0)),
        "clean_value": quarantine_summary.get("measure_certified"),
        "quarantined_value": quarantine_summary.get("measure_quarantined"),
        "measure": quarantine_summary.get("measure"),
        "exceptions": exceptions if state == "CONDITIONALLY_CERTIFIED" else [],
        "manifest": evidence_manifest(evidence_files),
        "issued_at": when.isoformat(timespec="seconds"),
        "expires_at": (when + timedelta(days=CERT_VALIDITY_DAYS)).isoformat(timespec="seconds"),
    }
    con = _connect(db_path)
    try:
        con.execute(
            "INSERT INTO certifications (cert_id, dataset_name,"
            " dataset_version, dataset_hash, run_id, ruleset_hash, score,"
            " gate, state, clean_rows, quarantined_rows, clean_value,"
            " quarantined_value, measure, exceptions_json, manifest_json,"
            " issued_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cert["cert_id"], cert["dataset_name"], cert["dataset_version"],
             cert["dataset_hash"], cert["run_id"], cert["ruleset_hash"],
             cert["score"], cert["gate"], cert["state"], cert["clean_rows"],
             cert["quarantined_rows"], cert["clean_value"],
             cert["quarantined_value"], cert["measure"],
             json.dumps(cert["exceptions"]), json.dumps(cert["manifest"]),
             cert["issued_at"], cert["expires_at"]))
        con.commit()
    finally:
        con.close()
    return cert


def certificate_validity(cert: dict, current_dataset_hash=None,
                         current_ruleset_hash=None, now=None) -> dict:
    """ACTIVE / SUPERSEDED (dataset changed) / INVALIDATED (rules changed)
    / EXPIRED, with the reason. A certificate never silently stays valid
    after its evidence base moves."""
    when = _parse_ts(now)
    if cert.get("expires_at") and _parse_ts(cert["expires_at"]) < when:
        return {"validity": "EXPIRED",
                "reason": f"Expired {cert['expires_at']} (30-day validity)."}
    if current_dataset_hash and cert.get("dataset_hash") \
            and current_dataset_hash != cert["dataset_hash"]:
        return {"validity": "SUPERSEDED",
                "reason": "The dataset changed after this certificate was "
                          "issued — certify the new version."}
    if current_ruleset_hash and cert.get("ruleset_hash") \
            and current_ruleset_hash != cert["ruleset_hash"]:
        return {"validity": "INVALIDATED",
                "reason": "Rule configuration changed after this certificate "
                          "was issued — the ruleset it was judged under no "
                          "longer applies."}
    return {"validity": "ACTIVE", "reason": "Evidence base unchanged."}


def list_certifications(db_path=None, dataset_name=None,
                        current_dataset_hash=None,
                        current_ruleset_hash=None) -> pd.DataFrame:
    con = _connect(db_path)
    try:
        q = "SELECT * FROM certifications"
        params = []
        if dataset_name:
            q += " WHERE dataset_name = ?"
            params.append(dataset_name)
        q += " ORDER BY issued_at DESC"
        df = pd.read_sql_query(q, con, params=params)
    finally:
        con.close()
    if len(df):
        vals = [certificate_validity(
                    r, current_dataset_hash, current_ruleset_hash)
                for r in df.to_dict("records")]
        df["validity"] = [v["validity"] for v in vals]
        df["validity_reason"] = [v["reason"] for v in vals]
    return df


def quarantine_release(before: dict, after: dict) -> list:
    """Row indices quarantined before and certified after (the release
    path: fix/re-validate, rows no longer Critical move to certified)."""
    before_q = set(before["quarantined"].index.tolist())
    after_q = set(after["quarantined"].index.tolist())
    return sorted(before_q - after_q)


# --------------------------------------------------------------------------
# 4. STANDALONE HTML REPORT + EVIDENCE PACK
# --------------------------------------------------------------------------
def _fmt(v, digits=2):
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:,.{digits}f}"
    return f"{v:,}" if isinstance(v, int) else html.escape(str(v))


def build_html_report(ctx: dict) -> str:
    """Self-contained certification report. ctx keys: dataset_name,
    dataset_version, rows, cols, score, gate (gate_state dict), dimensions
    (DataFrame), issues (DataFrame), rules (DataFrame), quarantine
    (summary dict), remediation (dict), register (DataFrame), certificate
    (dict or None), generated_at. Every number is taken from ctx verbatim
    so the report matches the app exactly."""
    esc = html.escape
    gate = ctx.get("gate") or {}
    q = ctx.get("quarantine") or {}
    cert = ctx.get("certificate")
    issues = ctx.get("issues")
    sev_counts = {}
    if issues is not None and len(issues):
        sev_counts = issues["severity"].value_counts().to_dict()
    top_risks = []
    if issues is not None and len(issues):
        grouped = (issues.groupby(["issue_type", "severity"]).size()
                   .reset_index(name="n"))
        order = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}
        grouped["_r"] = grouped["severity"].map(order)
        grouped = grouped.sort_values(["_r", "n"], ascending=[True, False])
        top_risks = grouped.head(5).to_dict("records")
    dims_html = ""
    dims = ctx.get("dimensions")
    if dims is not None and len(dims):
        dims_html = "".join(
            f"<tr><td>{esc(str(r.dimension))}</td><td>{r.score:.2f}</td>"
            f"<td>{int(r.issues):,}</td><td>{int(r.checked_units):,}</td></tr>"
            for r in dims.itertuples())
    rules_html = ""
    rules = ctx.get("rules")
    if rules is not None and len(rules):
        rules_html = "".join(
            f"<tr><td>{esc(str(r.rule_id))}</td><td>{esc(str(r.rule))}</td>"
            f"<td>{esc(str(r.severity))}</td><td>{int(r.failed_count):,}</td>"
            f"<td>{esc(str(r.status))}</td></tr>"
            for r in rules.itertuples())
    risks_html = "".join(
        f"<li><b>{esc(str(r['severity']))}</b> — {esc(str(r['issue_type']))}: "
        f"{int(r['n']):,} issue(s)</li>" for r in top_risks) \
        or "<li>No issues found.</li>"
    rem = ctx.get("remediation") or {}
    reg = ctx.get("register")
    open_items = "—"
    if reg is not None and len(reg):
        open_n = int(reg["status"].isin(OPEN_STATUSES).sum())
        overdue_n = int(reg["overdue"].sum()) if "overdue" in reg else 0
        open_items = (f"{open_n} open register item(s), "
                      f"{overdue_n} past SLA due date.")
    if cert:
        cert_html = (
            f"<p><b>Certificate ID:</b> {esc(str(cert['cert_id']))}<br>"
            f"<b>State:</b> {esc(str(cert['state']))}<br>"
            f"<b>Issued:</b> {esc(str(cert['issued_at']))} · "
            f"<b>Expires:</b> {esc(str(cert['expires_at']))}<br>"
            f"<b>Ruleset hash:</b> <code>{esc(str(cert['ruleset_hash'])[:16])}…</code>"
            f" · <b>Dataset hash:</b> <code>{esc(str(cert.get('dataset_hash') or '')[:16])}…</code></p>")
        if cert.get("exceptions"):
            cert_html += "<p><b>Accepted exceptions:</b> " + "; ".join(
                f"{esc(str(e['issue_type']))} × {int(e['count'])}"
                for e in cert["exceptions"]) + "</p>"
    else:
        cert_html = "<p>No certificate issued yet for this run.</p>"
    recon = (q.get("reconciliation") or {})
    measure_line = ""
    if q.get("measure") and "measure_total_as_is" in q:
        measure_line = (f"<p>{esc(str(q['measure']))}: as-is "
                        f"{_fmt(q['measure_total_as_is'])} = certified "
                        f"{_fmt(q['measure_certified'])} + quarantined "
                        f"{_fmt(q['measure_quarantined'])} "
                        f"({q.get('measure_quarantined_pct', 0)}% held).</p>")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>IntegrityIQ Certification Report — {esc(str(ctx.get('dataset_name', '')))}</title>
<style>
body{{font-family:'Segoe UI',system-ui,sans-serif;color:#0f172a;background:#f8fafc;
margin:0;padding:32px;}}
main{{max-width:880px;margin:auto;background:#ffffff;border:1px solid #e2e8f0;
border-radius:12px;padding:32px 40px;}}
h1{{font-size:1.5rem;margin:0 0 4px;}} h2{{font-size:1.05rem;margin:28px 0 8px;
border-bottom:1px solid #e2e8f0;padding-bottom:6px;}}
table{{border-collapse:collapse;width:100%;font-size:.9rem;}}
td,th{{border:1px solid #e2e8f0;padding:6px 10px;text-align:left;}}
th{{background:#f1f5f9;}} .gate{{font-size:1.1rem;font-weight:700;}}
.meta{{color:#475569;font-size:.9rem;}} code{{font-size:.85em;}}
.signoff{{margin-top:36px;border-top:1px solid #e2e8f0;padding-top:16px;}}
</style></head><body><main>
<h1>IntegrityIQ Certification Report</h1>
<p class="meta">Dataset: <b>{esc(str(ctx.get('dataset_name', '')))}</b>
{f" · version {ctx['dataset_version']}" if ctx.get('dataset_version') else ''}
 · {_fmt(ctx.get('rows'))} rows × {_fmt(ctx.get('cols'))} columns
 · Generated {esc(str(ctx.get('generated_at') or _now()))} (UTC)</p>
<h2>Gate decision</h2>
<p class="gate">{esc(str(gate.get('label', '')))}</p>
<p>{esc(str(gate.get('reason', '')))}</p>
<p>Quality score: <b>{float(ctx.get('score', 0)):.2f} / 100</b> ·
Issues: <b>{int(gate.get('issues_total', 0)):,}</b>
(Critical {int(sev_counts.get('Critical', 0)):,},
High {int(sev_counts.get('High', 0)):,},
Medium {int(sev_counts.get('Medium', 0)):,},
Low {int(sev_counts.get('Low', 0)):,})</p>
<p class="meta">Score = health, Gate = policy: any Critical issue blocks
publishing, however high the score.</p>
<h2>Dimension scorecard (advisory)</h2>
<table><tr><th>Dimension</th><th>Score</th><th>Issues</th><th>Checked units</th></tr>
{dims_html}</table>
<h2>Top risks</h2><ul>{risks_html}</ul>
<h2>Rules evaluation</h2>
<table><tr><th>Rule</th><th>Name</th><th>Severity</th><th>Failed</th><th>Status</th></tr>
{rules_html}</table>
<h2>Remediation summary</h2>
<p>Safe auto-fixes available: {_fmt(rem.get('auto_fixed_changes'))} cell
change(s), {_fmt(rem.get('duplicate_rows_removed'))} duplicate row(s) removed;
verify-first issues remaining after safe fixes:
{_fmt(rem.get('verify_first_remaining'))}; score after safe fixes:
{float(rem['score_after']):.2f} / 100.</p>
<h2>Quarantine reconciliation</h2>
<p>{esc(str(recon.get('rows_equation', '')))}.
Certified rows carry no Critical issues (they may still carry
High/Medium/Low findings).</p>
{measure_line}
<h2>Open items</h2><p>{esc(open_items)}</p>
<h2>Certificate</h2>
{cert_html}
<div class="signoff"><p>Sign-off: ______________________ &nbsp; Date: ____________</p>
<p class="meta">Generated locally by IntegrityIQ. Raw rows never left this
machine; this report carries aggregates and evidence hashes only.</p></div>
</main></body></html>"""


def run_summary_md(ctx: dict) -> str:
    gate = ctx.get("gate") or {}
    q = ctx.get("quarantine") or {}
    cert = ctx.get("certificate")
    lines = [
        "# IntegrityIQ run summary",
        "",
        f"- Dataset: {ctx.get('dataset_name', '')}"
        + (f" (version {ctx['dataset_version']})"
           if ctx.get("dataset_version") else ""),
        f"- Rows × columns: {ctx.get('rows', '—')} × {ctx.get('cols', '—')}",
        f"- Quality score: {float(ctx.get('score', 0)):.2f} / 100",
        f"- Gate: {gate.get('label', '')}",
        f"- Issues: {int(gate.get('issues_total', 0)):,} "
        f"(Critical {int(gate.get('critical', 0)):,})",
        f"- Quarantine: {(q.get('reconciliation') or {}).get('rows_equation', '—')}",
    ]
    if q.get("measure") and "measure_total_as_is" in q:
        lines.append(f"- {q['measure']}: {(q.get('reconciliation') or {}).get('value_equation', '')}")
    if cert:
        lines += [f"- Certificate: {cert['cert_id']} ({cert['state']}), "
                  f"issued {cert['issued_at']}, expires {cert['expires_at']}"]
    else:
        lines.append("- Certificate: none issued for this run")
    lines += ["", "Score = health, Gate = policy: any Critical issue blocks "
              "publishing, however high the score.", ""]
    return "\n".join(lines)


def build_evidence_pack(files: dict, ctx: dict = None):
    """Zip evidence files + manifest.json (SHA-256 per file) +
    run_summary.md. The manifest hashes every file except itself.
    Returns (zip_bytes, manifest dict)."""
    files = dict(files or {})
    if ctx is not None:
        files.setdefault("run_summary.md",
                         run_summary_md(ctx).encode("utf-8"))
    manifest = {
        "generated_at": _now(),
        "dataset": (ctx or {}).get("dataset_name"),
        "gate": ((ctx or {}).get("gate") or {}).get("label"),
        "score": (ctx or {}).get("score"),
        "certificate_id": ((ctx or {}).get("certificate") or {}).get("cert_id"),
        "files": evidence_manifest(files),
        "note": "manifest.json hashes every file in this pack except itself.",
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
        z.writestr("manifest.json",
                   json.dumps(manifest, indent=2, ensure_ascii=False))
    return buf.getvalue(), manifest

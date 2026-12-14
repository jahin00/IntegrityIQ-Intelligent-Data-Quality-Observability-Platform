"""
IntegrityIQ v8.0 — persistent store (SQLite, schema v3; Phase 1 + Phase 3)
================================================================
The durable spine the v7.1 governance layer was missing. Everything lives in
the SAME database file as the v7.1 run history (integrityiq_history.db,
beside the app) and is migrated in place:

  schema_version      migration bookkeeping
  datasets            logical dataset identity (name, source file, hash)
  dataset_versions    immutable versions: rows/cols/schema/hash per version
  rule_configs        persisted DQ rule settings (enabled/threshold/...)
  reference_lists     persisted master lists for DQ-015
  rule_change_audit   who/what/when for rule edits (the other half of the
                      audit trail — v7.1 only audited data fixes)
  app_settings        small key/value settings (e.g. freshness max age)
  dq_runs             v7.1 run history (created here too, same DDL as
                      quality_ops, so either module can initialise the file)
  issues              Phase 3 issue register (one row per signature,
                      lifecycle status, SLA due date) + issue_occurrences
  decisions           Phase 3 decision log (proposed/approved/rejected/
                      applied/undone) + decision_events (immutable history)
  certifications      Phase 3 certificate records (state, ruleset hash,
                      evidence manifest, expiry)

Privacy rule: NO raw uploaded rows are stored — metadata, schema and hashes
only. All paths are __file__-relative unless a caller passes an explicit path.
"""

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone

import pandas as pd

SCHEMA_VERSION = 3


def default_db_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "integrityiq_history.db")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect(db_path: str = None) -> sqlite3.Connection:
    con = sqlite3.connect(db_path or default_db_path())
    con.row_factory = sqlite3.Row
    return con


# --------------------------------------------------------------------------
# Schema + migrations
# --------------------------------------------------------------------------
_DDL_V2 = [
    """CREATE TABLE IF NOT EXISTS schema_version (
        version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS datasets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE,
        source_file TEXT,
        sha256 TEXT,
        created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS dataset_versions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        dataset_id INTEGER NOT NULL REFERENCES datasets(id),
        version_no INTEGER NOT NULL,
        rows INTEGER, cols INTEGER,
        schema_json TEXT,
        sha256 TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(dataset_id, version_no),
        UNIQUE(dataset_id, sha256))""",
    """CREATE TABLE IF NOT EXISTS rule_configs (
        rule_id TEXT PRIMARY KEY,
        enabled INTEGER NOT NULL DEFAULT 1,
        threshold INTEGER NOT NULL DEFAULT 0,
        severity TEXT, owner TEXT, sla_hours INTEGER,
        updated_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS reference_lists (
        name TEXT PRIMARY KEY,
        source TEXT,
        values_json TEXT NOT NULL,
        updated_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS rule_change_audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL, rule_id TEXT NOT NULL, field TEXT NOT NULL,
        old TEXT, new TEXT)""",
    """CREATE TABLE IF NOT EXISTS app_settings (
        key TEXT PRIMARY KEY, value TEXT)""",
    # v7.1 run history — identical DDL to quality_ops._connect so the two
    # modules share one file safely.
    """CREATE TABLE IF NOT EXISTS dq_runs (
        run_id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_at TEXT NOT NULL,
        dataset_name TEXT,
        n_rows INTEGER, n_cols INTEGER,
        score REAL, gate TEXT,
        issues_total INTEGER,
        critical INTEGER, high INTEGER, medium INTEGER, low INTEGER,
        signatures TEXT)""",
]


# v8.0 Phase 3 — governance tables (issue register, decision log,
# certifications). Added by migration v3; v2 files upgrade in place and
# keep every existing row.
_DDL_V3 = [
    """CREATE TABLE IF NOT EXISTS issues (
        signature TEXT PRIMARY KEY,
        dataset_name TEXT,
        rule_id TEXT, issue_type TEXT, column_name TEXT,
        severity TEXT, owner TEXT, sla_hours INTEGER,
        first_seen_run INTEGER, last_seen_run INTEGER,
        first_seen_at TEXT, last_seen_at TEXT,
        status TEXT NOT NULL DEFAULT 'open',
        due_at TEXT, resolved_run INTEGER, note TEXT)""",
    """CREATE TABLE IF NOT EXISTS issue_occurrences (
        run_id INTEGER NOT NULL, signature TEXT NOT NULL,
        affected_count INTEGER NOT NULL, seen_at TEXT,
        PRIMARY KEY (run_id, signature))""",
    """CREATE TABLE IF NOT EXISTS decisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL, dataset_name TEXT, dataset_version TEXT,
        row_ref TEXT, column_name TEXT,
        old_value TEXT, new_value TEXT,
        kind TEXT NOT NULL DEFAULT 'manual',
        status TEXT NOT NULL DEFAULT 'proposed',
        reason TEXT, snapshot_json TEXT)""",
    """CREATE TABLE IF NOT EXISTS decision_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        decision_id INTEGER NOT NULL, ts TEXT NOT NULL,
        event TEXT NOT NULL, detail TEXT)""",
    """CREATE TABLE IF NOT EXISTS certifications (
        cert_id TEXT PRIMARY KEY,
        dataset_name TEXT, dataset_version INTEGER, dataset_hash TEXT,
        run_id INTEGER, ruleset_hash TEXT,
        score REAL, gate TEXT, state TEXT NOT NULL,
        clean_rows INTEGER, quarantined_rows INTEGER,
        clean_value REAL, quarantined_value REAL, measure TEXT,
        exceptions_json TEXT, manifest_json TEXT,
        issued_at TEXT NOT NULL, expires_at TEXT NOT NULL)""",
]


def init_store(db_path: str = None) -> int:
    """Create/migrate the store in place. Idempotent; safe on a v7.1 file
    that only has dq_runs, and on a Phase 1/2 schema-v2 file (migration v3
    only ADDS governance tables). Returns the schema version."""
    con = _connect(db_path)
    try:
        for ddl in _DDL_V2 + _DDL_V3:
            con.execute(ddl)
        row = con.execute("SELECT MAX(version) FROM schema_version").fetchone()
        current = row[0] if row and row[0] is not None else 0
        for version in range(current + 1, SCHEMA_VERSION + 1):
            con.execute("INSERT OR IGNORE INTO schema_version (version, applied_at)"
                        " VALUES (?, ?)", (version, _now()))
        con.commit()
        return SCHEMA_VERSION
    finally:
        con.close()


# --------------------------------------------------------------------------
# Dataset registry + versioning
# --------------------------------------------------------------------------
def canonical_hash(df: pd.DataFrame) -> str:
    """SHA-256 of the canonical CSV bytes of the frame (values only, no
    index, LF line endings). Identical data -> identical hash, whatever
    file it arrived in."""
    raw = df.to_csv(index=False, lineterminator="\n").encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def register_dataset(name: str, df: pd.DataFrame, source_file: str = None,
                     types: dict = None, db_path: str = None):
    """Register a dataset load. Returns (dataset_id, version_no, is_new_version).

    Same name + same content hash  -> existing version, is_new_version False
    (re-uploading the identical file never creates a duplicate version).
    Same name + changed content    -> new version_no, old versions kept.
    Only metadata/schema/hash are stored, never the rows themselves.
    """
    init_store(db_path)
    digest = canonical_hash(df)
    schema = {str(c): (types or {}).get(c, str(df[c].dtype)) for c in df.columns}
    con = _connect(db_path)
    try:
        row = con.execute("SELECT id FROM datasets WHERE name = ?", (name,)).fetchone()
        if row is None:
            cur = con.execute(
                "INSERT INTO datasets (name, source_file, sha256, created_at)"
                " VALUES (?, ?, ?, ?)", (name, source_file, digest, _now()))
            dataset_id = int(cur.lastrowid)
        else:
            dataset_id = int(row["id"])
        existing = con.execute(
            "SELECT version_no FROM dataset_versions"
            " WHERE dataset_id = ? AND sha256 = ?", (dataset_id, digest)).fetchone()
        if existing is not None:
            con.commit()
            return dataset_id, int(existing["version_no"]), False
        top = con.execute(
            "SELECT COALESCE(MAX(version_no), 0) FROM dataset_versions"
            " WHERE dataset_id = ?", (dataset_id,)).fetchone()[0]
        version_no = int(top) + 1
        con.execute(
            "INSERT INTO dataset_versions"
            " (dataset_id, version_no, rows, cols, schema_json, sha256, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (dataset_id, version_no, int(len(df)), int(len(df.columns)),
             json.dumps(schema), digest, _now()))
        con.execute("UPDATE datasets SET source_file = ?, sha256 = ? WHERE id = ?",
                    (source_file, digest, dataset_id))
        con.commit()
        return dataset_id, version_no, True
    finally:
        con.close()


def dataset_info(name: str, db_path: str = None):
    """Latest registry facts for a dataset name, or None if unregistered."""
    init_store(db_path)
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT d.id, d.name, d.source_file, v.version_no, v.rows, v.cols,"
            " v.sha256, v.created_at FROM datasets d"
            " JOIN dataset_versions v ON v.dataset_id = d.id"
            " WHERE d.name = ? ORDER BY v.version_no DESC LIMIT 1",
            (name,)).fetchone()
        return dict(row) if row else None
    finally:
        con.close()


def list_datasets(db_path: str = None) -> pd.DataFrame:
    init_store(db_path)
    con = _connect(db_path)
    try:
        return pd.read_sql_query(
            "SELECT d.name, d.source_file, COUNT(v.id) AS versions,"
            " MAX(v.version_no) AS latest_version, MAX(v.created_at) AS last_seen"
            " FROM datasets d LEFT JOIN dataset_versions v ON v.dataset_id = d.id"
            " GROUP BY d.id ORDER BY d.name", con)
    finally:
        con.close()


# --------------------------------------------------------------------------
# Rule configuration persistence + change audit
# --------------------------------------------------------------------------
_CONFIG_FIELDS = ("enabled", "threshold", "severity", "owner", "sla_hours")


def _normalise_cfg(cfg: dict) -> dict:
    out = {}
    if "enabled" in cfg:
        out["enabled"] = bool(cfg["enabled"])
    if "threshold" in cfg:
        out["threshold"] = int(cfg["threshold"])
    for f in ("severity", "owner"):
        if cfg.get(f) is not None:
            out[f] = str(cfg[f])
    if cfg.get("sla_hours") is not None:
        out["sla_hours"] = int(cfg["sla_hours"])
    return out


def load_rule_config(db_path: str = None) -> dict:
    """Persisted rule config {rule_id: {enabled, threshold, ...}}.
    Empty dict when nothing has been saved yet (catalogue defaults apply).
    DQ-016's max_age_days rides along from app_settings when set."""
    init_store(db_path)
    con = _connect(db_path)
    try:
        rows = con.execute("SELECT * FROM rule_configs").fetchall()
    finally:
        con.close()
    config = {}
    for r in rows:
        cfg = {"enabled": bool(r["enabled"]), "threshold": int(r["threshold"])}
        for f in ("severity", "owner", "sla_hours"):
            if r[f] is not None:
                cfg[f] = r[f]
        config[r["rule_id"]] = cfg
    max_age = get_setting("freshness_max_age_days", db_path=db_path)
    if max_age is not None:
        config.setdefault("DQ-016", {"enabled": True, "threshold": 0})
        config["DQ-016"]["max_age_days"] = int(max_age)
    return config


def save_rule_config(config: dict, defaults: dict = None,
                     db_path: str = None) -> int:
    """Persist rule config and audit every field that changed.

    The audit diffs against the previously stored config; on the very first
    save it diffs against `defaults` (the catalogue) when supplied, so
    changing a default is recorded but merely saving defaults is not noise.
    Returns the number of audit entries written.
    """
    init_store(db_path)
    old = load_rule_config(db_path)
    audit_rows = []
    con = _connect(db_path)
    try:
        for rule_id, raw_cfg in (config or {}).items():
            cfg = _normalise_cfg(raw_cfg)
            if "max_age_days" in (raw_cfg or {}):
                prev_age = (old.get(rule_id) or {}).get("max_age_days")
                new_age = int(raw_cfg["max_age_days"])
                if prev_age is not None and int(prev_age) != new_age:
                    audit_rows.append((rule_id, "max_age_days", str(prev_age), str(new_age)))
                _set_setting(con, "freshness_max_age_days", new_age)
            base = old.get(rule_id)
            if base is None and defaults:
                base = _normalise_cfg(defaults.get(rule_id, {}))
            if base:
                for field in _CONFIG_FIELDS:
                    if field in cfg and field in base and cfg[field] != base[field]:
                        audit_rows.append((rule_id, field, str(base[field]), str(cfg[field])))
            con.execute(
                "INSERT INTO rule_configs"
                " (rule_id, enabled, threshold, severity, owner, sla_hours, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(rule_id) DO UPDATE SET"
                " enabled=excluded.enabled, threshold=excluded.threshold,"
                " severity=excluded.severity, owner=excluded.owner,"
                " sla_hours=excluded.sla_hours, updated_at=excluded.updated_at",
                (rule_id, int(cfg.get("enabled", True)), int(cfg.get("threshold", 0)),
                 cfg.get("severity"), cfg.get("owner"), cfg.get("sla_hours"), _now()))
        for rule_id, field, old_v, new_v in audit_rows:
            con.execute("INSERT INTO rule_change_audit (ts, rule_id, field, old, new)"
                        " VALUES (?, ?, ?, ?, ?)", (_now(), rule_id, field, old_v, new_v))
        con.commit()
        return len(audit_rows)
    finally:
        con.close()


def load_rule_change_audit(db_path: str = None, limit: int = 100) -> pd.DataFrame:
    init_store(db_path)
    con = _connect(db_path)
    try:
        return pd.read_sql_query(
            "SELECT ts, rule_id, field, old, new FROM rule_change_audit"
            " ORDER BY id DESC LIMIT ?", con, params=(int(limit),))
    finally:
        con.close()


# --------------------------------------------------------------------------
# Reference (master) lists for DQ-015
# --------------------------------------------------------------------------
def save_reference_list(name: str, values, source: str = None,
                        db_path: str = None) -> int:
    """Persist a master list. Returns the number of distinct values stored."""
    init_store(db_path)
    vals = sorted({str(v).strip() for v in values if str(v).strip()})
    con = _connect(db_path)
    try:
        con.execute(
            "INSERT INTO reference_lists (name, source, values_json, updated_at)"
            " VALUES (?, ?, ?, ?)"
            " ON CONFLICT(name) DO UPDATE SET source=excluded.source,"
            " values_json=excluded.values_json, updated_at=excluded.updated_at",
            (name, source, json.dumps(vals), _now()))
        con.commit()
        return len(vals)
    finally:
        con.close()


def load_reference_list(name: str, db_path: str = None):
    """Stored master-list values, or None when no list of that name exists."""
    init_store(db_path)
    con = _connect(db_path)
    try:
        row = con.execute("SELECT values_json FROM reference_lists WHERE name = ?",
                          (name,)).fetchone()
        return json.loads(row["values_json"]) if row else None
    finally:
        con.close()


def list_reference_lists(db_path: str = None) -> pd.DataFrame:
    init_store(db_path)
    con = _connect(db_path)
    try:
        df = pd.read_sql_query(
            "SELECT name, source, values_json, updated_at FROM reference_lists"
            " ORDER BY name", con)
    finally:
        con.close()
    if len(df):
        df["values"] = df["values_json"].apply(lambda s: len(json.loads(s)))
        df = df.drop(columns=["values_json"])
    return df


# --------------------------------------------------------------------------
# App settings
# --------------------------------------------------------------------------
def _set_setting(con, key: str, value) -> None:
    con.execute(
        "INSERT INTO app_settings (key, value) VALUES (?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(value)))


def set_setting(key: str, value, db_path: str = None) -> None:
    init_store(db_path)
    con = _connect(db_path)
    try:
        _set_setting(con, key, value)
        con.commit()
    finally:
        con.close()


def get_setting(key: str, default=None, db_path: str = None):
    init_store(db_path)
    con = _connect(db_path)
    try:
        row = con.execute("SELECT value FROM app_settings WHERE key = ?",
                          (key,)).fetchone()
    finally:
        con.close()
    if row is None:
        return default
    try:
        return json.loads(row["value"])
    except (TypeError, ValueError):
        return row["value"]

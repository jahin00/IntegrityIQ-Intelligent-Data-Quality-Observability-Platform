"""
IntegrityIQ v8.0 Phase 1 — data contracts
==========================================
A contract is what a dataset PROMISES to provide: required columns, the type
and nullability of each, numeric ranges, and the publication gate. It is
checked at intake, before profiling results are trusted — the producer /
consumer boundary the v8 reviews asked for (dbt/Soda style, local-first).

    build_contract(df, types, name)  -> contract dict from a known-good frame
    contract_to_json / contract_to_yaml / parse_contract / load_contract
    validate_contract(df, contract)  -> violations DataFrame (empty = holds)
    schema_diff(df, contract)        -> added / missing / type-changed columns

Safety: contracts are DATA. Nothing in a contract is ever eval'd — checks are
a fixed set (presence, type parse, nullability, numeric range) with
parameters taken from the file. YAML needs PyYAML (in requirements); without
it, JSON works and YAML raises a plain-English error.
"""

import json
import os

import numpy as np
import pandas as pd

CONTRACT_VERSION = 1
_KNOWN_TYPES = ("numeric", "date", "email", "categorical", "text")


def _yaml():
    try:
        import yaml
        return yaml
    except ImportError:
        return None


# --------------------------------------------------------------------------
# Build
# --------------------------------------------------------------------------
def build_contract(df: pd.DataFrame, types: dict, name: str,
                   grain: str = None, min_score: float = 95.0) -> dict:
    """Draft a contract from a frame believed good. Review before enforcing:
    nullable=False is only set where the draft data has no nulls, and numeric
    min/max are the observed range (widen them for real feeds)."""
    columns = {}
    for col in df.columns:
        t = (types or {}).get(col, "text")
        spec = {"type": t if t in _KNOWN_TYPES else "text",
                "nullable": bool(df[col].isna().any())}
        if spec["type"] == "numeric":
            vals = pd.to_numeric(df[col], errors="coerce").dropna()
            if len(vals):
                spec["min"] = float(vals.min())
                spec["max"] = float(vals.max())
        columns[str(col)] = spec
    return {
        "contract": str(name),
        "version": CONTRACT_VERSION,
        "dataset": {"grain": grain or "one row per record (confirm and edit)"},
        "schema": {
            "required_columns": [str(c) for c in df.columns],
            "columns": columns,
        },
        "gate": {"block_on": ["critical"], "min_score": float(min_score)},
    }


# --------------------------------------------------------------------------
# Serialise / parse (JSON always; YAML when PyYAML is installed)
# --------------------------------------------------------------------------
def contract_to_json(contract: dict) -> str:
    return json.dumps(contract, indent=2, ensure_ascii=False)


def contract_to_yaml(contract: dict) -> str:
    yaml = _yaml()
    if yaml is None:
        raise ValueError("YAML export needs PyYAML — install it with "
                         "'pip install pyyaml', or use the JSON contract instead.")
    return yaml.safe_dump(contract, sort_keys=False, allow_unicode=True)


def parse_contract(text: str, fmt: str = None) -> dict:
    """Parse contract text. fmt: 'json' | 'yaml' | None (sniff: leading '{'
    means JSON, otherwise YAML). Raises ValueError with a plain message."""
    if fmt is None:
        fmt = "json" if text.lstrip().startswith("{") else "yaml"
    try:
        if fmt == "json":
            data = json.loads(text)
        elif fmt in ("yaml", "yml"):
            yaml = _yaml()
            if yaml is None:
                raise ValueError("This is a YAML contract but PyYAML is not "
                                 "installed — 'pip install pyyaml', or supply "
                                 "the contract as JSON.")
            data = yaml.safe_load(text)
        else:
            raise ValueError(f"Unknown contract format '{fmt}' — use JSON or YAML.")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Could not read the contract ({fmt}): {exc}") from exc
    if not isinstance(data, dict) or "schema" not in data:
        raise ValueError("That file is not an IntegrityIQ contract — it has no "
                         "'schema' section. Download a contract from Quality "
                         "Ops to see the expected shape.")
    return data


def load_contract(path: str) -> dict:
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    with open(path, "r", encoding="utf-8") as fh:
        return parse_contract(fh.read(), fmt=ext if ext in ("json", "yaml", "yml") else None)


def save_contract(contract: dict, path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    text = contract_to_yaml(contract) if ext in (".yaml", ".yml") else contract_to_json(contract)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


# --------------------------------------------------------------------------
# Validate
# --------------------------------------------------------------------------
def _is_null_like(s: pd.Series) -> pd.Series:
    return s.isna() | (s.astype(str).str.strip() == "")


def validate_contract(df: pd.DataFrame, contract: dict) -> pd.DataFrame:
    """Check a frame against a contract. Returns one row per violation
    (column, violation, severity, failed_rows, detail); empty = contract holds.
    A missing required column is Critical and named explicitly."""
    schema = (contract or {}).get("schema", {}) or {}
    required = schema.get("required_columns", []) or []
    col_specs = schema.get("columns", {}) or {}
    rows = []

    def add(column, violation, severity, failed, detail):
        rows.append({"column": column, "violation": violation,
                     "severity": severity, "failed_rows": int(failed),
                     "detail": detail})

    for col in required:
        if col not in df.columns:
            add(col, "Missing required column", "Critical", len(df),
                f"Contract requires '{col}' but the file does not contain it — "
                "wrong file, renamed column, or upstream schema change.")

    for col, spec in col_specs.items():
        if col not in df.columns:
            if col not in required:
                add(col, "Missing contract column", "Critical", len(df),
                    f"Contract describes '{col}' but the file does not contain it.")
            continue
        spec = spec or {}
        s = df[col]
        nulls = _is_null_like(s)
        if spec.get("nullable") is False and int(nulls.sum()):
            add(col, "Null in non-nullable column", "High", int(nulls.sum()),
                f"'{col}' is declared non-nullable but {int(nulls.sum())} row(s) are empty.")
        present = s[~nulls]
        ctype = spec.get("type")
        if ctype == "numeric" and len(present):
            vals = pd.to_numeric(present, errors="coerce")
            bad = int(vals.isna().sum())
            if bad:
                add(col, "Type mismatch (not numeric)", "High", bad,
                    f"{bad} value(s) in '{col}' cannot be read as numbers.")
            good = vals.dropna()
            lo, hi = spec.get("min"), spec.get("max")
            if lo is not None and int((good < float(lo)).sum()):
                add(col, "Range breach (below contract minimum)", "Medium",
                    int((good < float(lo)).sum()),
                    f"'{col}' minimum is {float(lo):g}; smallest value seen is {float(good.min()):g}.")
            if hi is not None and int((good > float(hi)).sum()):
                add(col, "Range breach (above contract maximum)", "Medium",
                    int((good > float(hi)).sum()),
                    f"'{col}' maximum is {float(hi):g}; largest value seen is {float(good.max()):g}.")
        elif ctype == "date" and len(present):
            parsed = pd.to_datetime(present, errors="coerce", format="mixed")
            bad = int(parsed.isna().sum())
            if bad:
                add(col, "Type mismatch (not a date)", "High", bad,
                    f"{bad} value(s) in '{col}' cannot be read as dates.")
    return pd.DataFrame(rows, columns=["column", "violation", "severity",
                                       "failed_rows", "detail"])


def schema_diff(df: pd.DataFrame, contract: dict, types: dict = None) -> dict:
    """Structural difference between a frame and a contract:
    added (in file, not contract), missing (in contract, not file),
    type_changed (detected type differs from the contract's, when the
    caller supplies detected types)."""
    schema = (contract or {}).get("schema", {}) or {}
    contract_cols = list((schema.get("columns", {}) or {}).keys())
    for c in schema.get("required_columns", []) or []:
        if c not in contract_cols:
            contract_cols.append(c)
    file_cols = [str(c) for c in df.columns]
    added = [c for c in file_cols if c not in contract_cols]
    missing = [c for c in contract_cols if c not in file_cols]
    type_changed = []
    if types:
        for col, spec in (schema.get("columns", {}) or {}).items():
            expected = (spec or {}).get("type")
            detected = types.get(col)
            if expected and detected and col in file_cols and expected != detected:
                type_changed.append({"column": col, "contract_type": expected,
                                     "detected_type": detected})
    return {"added": added, "missing": missing, "type_changed": type_changed,
            "matches": not (added or missing or type_changed)}

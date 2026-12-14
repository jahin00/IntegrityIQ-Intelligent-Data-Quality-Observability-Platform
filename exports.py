"""
IntegrityIQ v8.0 Phase 5 — safe exports
=======================================
Spreadsheet formula injection: a cell whose text starts with =, +, - or @
(after optional leading spaces/tabs) is executed as a formula when the CSV /
Excel file is opened. Uploaded data is untrusted, so every CSV/Excel export
prefixes such cells with an apostrophe, which spreadsheets display as the
literal text. Numbers (real numeric dtypes, and negative numbers stored as
numbers) are untouched — only text cells are neutralised.
"""

import pandas as pd

_FORMULA_STARTERS = ("=", "+", "-", "@", "\t=", "\r=")


def _neutralise_value(value):
    if isinstance(value, str):
        stripped = value.lstrip(" \t\r")
        if stripped[:1] in ("=", "+", "-", "@"):
            return "'" + value
    return value


def neutralise_formula_cells(df: pd.DataFrame) -> pd.DataFrame:
    """Copy of df with formula-looking text cells (and headers) prefixed."""
    out = df.copy()
    out.columns = [_neutralise_value(str(c)) if isinstance(c, str) else c
                   for c in out.columns]
    for c in out.columns:
        if pd.api.types.is_string_dtype(out[c]) or out[c].dtype == object:
            out[c] = out[c].map(_neutralise_value)
    return out


def safe_csv_bytes(df: pd.DataFrame) -> bytes:
    return neutralise_formula_cells(df).to_csv(index=False).encode("utf-8")


def safe_frame_for_excel(df: pd.DataFrame) -> pd.DataFrame:
    return neutralise_formula_cells(df)

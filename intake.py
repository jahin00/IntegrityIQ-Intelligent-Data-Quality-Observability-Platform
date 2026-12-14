"""
IntegrityIQ v8.0 Phase 5 — hardened intake
==========================================
One shared front door for files (app upload + CLI), so both paths behave
identically on awkward real-world files:

  * empty file / header-only file  -> plain-English IntakeError, never a
    fake PASS on zero rows
  * duplicate headers              -> renamed name, name__2, ... with a note
  * UTF-8 BOM and cp1252/latin-1   -> decoded, with a note when cp1252 was used
  * Bangla numerals (০১২৩৪৫৬৭৮৯)   -> converted to ASCII digits
  * currency amounts (৳1,250.50 / Tk 500 / BDT 2,000) -> plain numbers
  * thousand separators (1,250.50) -> plain numbers
  * null-like strings ('N/A', '-', 'null', ...) -> real missing values

Values are only rewritten when the WHOLE cell is a number once the currency
prefix / separators / Bangla digits are removed — a name or note that merely
contains digits is never touched. Identity values are never invented here;
this module only makes existing values readable.
"""

import io
import re

import numpy as np
import pandas as pd

from dq_engine import NULL_LIKE


class IntakeError(ValueError):
    """Plain-English intake failure the UI/CLI can show as-is."""


_BANGLA_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
# Whole-cell money/number: optional currency marker, optional sign, digits
# with optional thousand separators and decimals. Nothing else allowed.
_MONEY_RE = re.compile(
    r"^\s*(?:৳|tk\.?|bdt|taka)?\s*([+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[+-]?\d+(?:\.\d+)?)\s*$",
    re.IGNORECASE)
# Bangladeshi mobile: +8801XXXXXXXXX / 8801... / 01XXXXXXXXX (operator 013-019)
_BD_PHONE_RE = re.compile(r"^(?:\+?880|0)1[3-9]\d{8}$")


def _clean_numeric_cell(value):
    """Return the plain-number string for a whole-cell money/number value,
    else the value unchanged. Bangla digits are converted first."""
    if not isinstance(value, str):
        return value
    text = value.translate(_BANGLA_DIGITS)
    m = _MONEY_RE.match(text)
    if m and (text.strip() != m.group(1).replace(",", "")):
        return m.group(1).replace(",", "")
    if text != value and _MONEY_RE.match(text):
        return text.strip().replace(",", "")
    return value


def normalise_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Null-like -> NaN; Bangla digits / currency / separators -> numbers."""
    df = df.copy()
    df = df.replace(r"^\s*$", np.nan, regex=True)
    for c in df.columns:
        if pd.api.types.is_string_dtype(df[c]):  # object (<3) or string (>=3)
            cleaned = df[c].map(_clean_numeric_cell)
            df[c] = cleaned
            m = df[c].astype(str).str.strip().str.lower().isin(NULL_LIKE)
            df.loc[m, c] = np.nan
    return df


def dedupe_headers(df: pd.DataFrame):
    """Rename duplicate/blank headers (name, name__2, column_3) + notes."""
    notes, seen, cols = [], {}, []
    for i, raw in enumerate(df.columns):
        name = str(raw).strip() or f"column_{i + 1}"
        if name in seen:
            seen[name] += 1
            new = f"{name}__{seen[name]}"
            notes.append(f"Duplicate header '{name}' renamed to '{new}' so "
                         "both columns stay visible and addressable.")
            name = new
        else:
            seen[name] = 1
        cols.append(name)
    out = df.copy()
    out.columns = cols
    return out, notes


def _decode_csv(raw: bytes):
    """utf-8-sig first (strips BOM), cp1252 fallback. Returns (text, note)."""
    try:
        return raw.decode("utf-8-sig"), None
    except UnicodeDecodeError:
        return (raw.decode("cp1252", errors="replace"),
                "File was not UTF-8; decoded as cp1252 (Windows) so accented "
                "characters stay readable.")


def read_table_bytes(raw: bytes, filename: str):
    """Bytes -> (normalised DataFrame, notes). Raises IntakeError with a
    plain-English message for empty / header-only / unreadable files."""
    name = (filename or "upload").lower()
    notes = []
    if not raw:
        raise IntakeError("That file is empty (0 bytes) — there is nothing "
                          "to analyse. Export the data again and retry.")
    try:
        if name.endswith((".xlsx", ".xls")):
            df = pd.read_excel(io.BytesIO(raw), dtype=str, header=None)
        else:
            text, note = _decode_csv(raw)
            if note:
                notes.append(note)
            if not text.strip():
                raise IntakeError("That file contains no data rows — only "
                                  "blank lines. Nothing was analysed, so no "
                                  "quality verdict is claimed.")
            sep = "\t" if name.endswith(".tsv") else ","
            # header=None so duplicate headers survive to dedupe_headers
            # instead of pandas silently mangling them to name.1
            df = pd.read_csv(io.StringIO(text), sep=sep, dtype=str,
                             keep_default_na=False, header=None)
    except IntakeError:
        raise
    except Exception as exc:
        raise IntakeError(f"Could not read '{filename}' as a CSV/Excel table "
                          f"({exc}). Check the file opens in Excel and has a "
                          "header row, then retry.") from exc
    if len(df):
        df.columns = [str(c) for c in df.iloc[0].tolist()]
        df = df.iloc[1:].reset_index(drop=True)
    if df.shape[1] == 0:
        raise IntakeError(f"'{filename}' has no columns — is it really a "
                          "CSV/Excel data file with a header row?")
    df, header_notes = dedupe_headers(df)
    notes.extend(header_notes)
    if len(df) == 0:
        raise IntakeError(f"'{filename}' has a header row "
                          f"({', '.join(map(str, df.columns[:6]))}) but zero "
                          "data rows. Nothing was analysed, so no quality "
                          "verdict is claimed — add rows and retry.")
    df = normalise_frame(df)
    all_null = [str(c) for c in df.columns if df[c].isna().all()]
    if all_null:
        notes.append("Column(s) completely empty: " + ", ".join(all_null) +
                     " — kept visible; every row counts as missing there.")
    if len(df.columns) == 1:
        notes.append("Single-column file: profiling still runs, but "
                     "cross-field and grouping checks need more columns.")
    return df, notes


def read_table_path(path: str):
    import os
    if not os.path.exists(path):
        raise IntakeError(f"Input file not found: {path}")
    with open(path, "rb") as fh:
        return read_table_bytes(fh.read(), os.path.basename(path))


def semantic_hint(series: pd.Series, detected_type: str) -> str:
    """Human meaning hint for profiling: phone / email / identifier / money /
    date / category / number / text. Recognition only — never rewrites data.
    Bangladeshi mobiles (+8801..., 01...) are recognised explicitly."""
    clean = series.dropna().astype(str).str.strip()
    if clean.empty:
        return "empty"
    compact = clean.str.replace(r"[\s\-()]", "", regex=True)
    if compact.str.match(_BD_PHONE_RE).mean() > 0.7:
        return "phone (BD mobile)"
    if detected_type == "email":
        return "email"
    name = str(series.name or "").lower()
    if name == "id" or name.endswith("_id"):
        return "identifier"
    if detected_type == "date":
        return "date"
    if detected_type == "numeric":
        if any(h in name for h in ("price", "amount", "total", "revenue",
                                   "cost", "salary")):
            return "money / measure"
        return "number"
    if detected_type == "categorical":
        return "category"
    return "text"

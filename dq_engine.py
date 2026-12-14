"""
IntegrityIQ Complete — Data Quality Engine (pure Python, no Streamlit)
=======================================================================
This module is the brain. app.py is only the face.

What it does, in business language:
  1. Profiles any CSV / Excel file automatically
  2. Scores it on 5 dimensions (like a real Data Quality Scorecard)
  3. Finds issues ROW-wise and COLUMN-wise separately
  4. For every bad value, recommends WHAT it should be changed to, and WHY
  5. Can apply those fixes automatically (with a full audit log)
  6. Generates MySQL 8.0 queries that do the same checks in a warehouse

Learning note for Jahin: every function here is small and testable.
Run `python dq_engine.py` and it self-tests on the messy sample.
"""

import re
import numpy as np
import pandas as pd

# Values humans type when they mean "empty" — treat as missing, not as data
NULL_LIKE = {"", "na", "n/a", "null", "none", "nan", "-", "--", "#", "?", "unknown date", "tbd"}
POSITIVE_HINTS = ("price", "amount", "revenue", "salary", "age", "quantity", "qty", "cost", "total", "marks", "score")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# --------------------------------------------------------------------------
# 1. LOADING — CSV + Excel, any sheet
# --------------------------------------------------------------------------
def load_any_file(uploaded_bytes, filename: str) -> pd.DataFrame:
    """Load CSV / TSV / Excel from bytes. Used by app.py (Streamlit upload)."""
    import io
    name = filename.lower()
    if name.endswith(".xlsx") or name.endswith(".xls"):
        return pd.read_excel(io.BytesIO(uploaded_bytes))
    sep = "\t" if name.endswith(".tsv") else ","
    return pd.read_csv(io.BytesIO(uploaded_bytes), sep=sep, dtype=str, keep_default_na=False)


def clean_null_like(df: pd.DataFrame) -> pd.DataFrame:
    """Turn 'N/A', '-', 'null' strings into real NaN so pandas can count them."""
    out = df.copy()
    for c in out.columns:
        if pd.api.types.is_string_dtype(out[c]):  # object (pandas<3) or string dtype (pandas>=3)
            stripped = out[c].astype(str).str.strip()
            mask = stripped.str.lower().isin(NULL_LIKE) | (out[c].isna())
            # keep original for non-null-like, set NaN for null-like / empty
            out[c] = out[c].where(~((stripped.str.lower().isin(NULL_LIKE)) | (stripped == "")), np.nan)
    return out


# --------------------------------------------------------------------------
# 2. TYPE INFERENCE
# --------------------------------------------------------------------------
def infer_column_type(s: pd.Series, dayfirst: bool = False) -> str:
    """Returns: numeric | date | email | categorical | text"""
    clean = s.dropna()
    if clean.empty:
        return "text"
    # Bangladeshi mobile (+8801... / 01...): parses as a number but is an
    # identifier — outlier/arithmetic checks on it would be nonsense.
    _compact = clean.astype(str).str.replace(r"[\s\-()]", "", regex=True)
    if _compact.str.match(r"^(?:\+?880|0)1[3-9]\d{8}$").mean() > 0.7:
        return "text"
    # email?
    sample = clean.astype(str).head(50)
    if sample.str.match(EMAIL_RE).mean() > 0.7:
        return "email"
    # numeric?
    numeric = pd.to_numeric(clean, errors="coerce")
    if numeric.notna().mean() > 0.85:
        return "numeric"
    # date?
    # name hint helps: a column called *_date / *_at with mostly-parseable values is a date col
    name_hint = any(h in s.name.lower() for h in ("date", "_at", "time")) if s.name else False
    dates = pd.to_datetime(clean, errors="coerce", format="mixed", dayfirst=dayfirst)
    if dates.notna().mean() > 0.8 or (name_hint and dates.notna().mean() > 0.5):
        return "date"
    # categorical = few distinct values
    if clean.nunique() <= max(20, len(clean) * 0.05):
        return "categorical"
    return "text"


def profile_dataframe(df_raw: pd.DataFrame, dayfirst: bool = False) -> dict:
    """dayfirst=True reads ambiguous dates as DD/MM/YYYY (Bangladesh/UK
    convention) instead of MM/DD/YYYY. Default False preserves every
    previously verified number; the app exposes it as an intake toggle."""
    """Full profile: types, per-column stats, per-row stats."""
    df = clean_null_like(df_raw.astype(str).replace(r"^\s*$", np.nan, regex=True) if False else df_raw.copy())
    # Re-clean properly: original may be mixed types from read_csv(dtype=str) path or native
    types, col_stats = {}, []
    typed = pd.DataFrame(index=df.index)
    for col in df.columns:
        t = infer_column_type(df[col].astype(str).where(df[col].notna(), np.nan) if pd.api.types.is_string_dtype(df[col]) else df[col], dayfirst=dayfirst)
        types[col] = t
        s = df[col]
        if t == "numeric":
            typed[col] = pd.to_numeric(s, errors="coerce")
        elif t == "date":
            typed[col] = pd.to_datetime(s, errors="coerce", format="mixed", dayfirst=dayfirst)
        else:
            typed[col] = s

        missing = int(s.isna().sum())
        try:
            from intake import semantic_hint as _semantic_hint
            _hint = _semantic_hint(s, t)
        except Exception:
            _hint = t
        col_stats.append({
            "column": col, "detected_type": t, "semantic_hint": _hint,
            "missing_count": missing,
            "missing_pct": round(missing / max(len(df), 1) * 100, 2),
            "unique_values": int(s.nunique(dropna=True)),
            "duplicate_values": int(len(s) - s.nunique(dropna=True) - missing) if False else int(s.duplicated().sum()),
        })
    return {"types": types, "column_stats": pd.DataFrame(col_stats), "typed": typed, "cleaned_input": df}


# --------------------------------------------------------------------------
# 3. SCORECARD — 5 dimensions, 0-100 each (business scorecard)
# --------------------------------------------------------------------------
def scorecard(df: pd.DataFrame, typed: pd.DataFrame, types: dict) -> dict:
    n = max(len(df), 1)
    completeness = 100 - (df.isna().sum().sum() / max(df.size, 1) * 100)

    # uniqueness: duplicate rows penalty
    dup_rows = int(df.duplicated().sum())
    uniqueness = 100 - (dup_rows / n * 100)

    # validity: % of typed values that parsed successfully (numeric/date/email)
    invalid_total, checked = 0, 0
    for col, t in types.items():
        if t in ("numeric", "date", "email"):
            checked += int(df[col].notna().sum())
            invalid_total += int(typed[col].isna().sum() - df[col].isna().sum())
    validity = 100 - (max(invalid_total, 0) / max(checked, 1) * 100) if checked else 100.0

    # consistency: category case/whitespace variants
    inconsistent = 0
    cat_checked = 0
    for col, t in types.items():
        if t in ("categorical", "text"):
            vals = df[col].dropna().astype(str)
            cat_checked += len(vals)
            canonical = vals.str.strip().str.lower()
            # values that differ from their group canonical count as inconsistent instances
            inconsistent += int((vals != vals.str.strip()).sum())
            # case variants: same lower, different raw
            grouped = pd.DataFrame({"raw": vals, "canon": canonical})
            variants = grouped.groupby("canon")["raw"].nunique()
            inconsistent += int((variants[variants > 1].sum()))
    consistency = 100 - (inconsistent / max(cat_checked, 1) * 100) if cat_checked else 100.0
    consistency = max(0.0, consistency)

    # timeliness: future dates + very old dates penalty
    date_cols = [c for c, t in types.items() if t == "date"]
    late = 0; total_dates = 0
    if date_cols:
        now = pd.Timestamp.now()
        for c in date_cols:
            d = typed[c].dropna()
            total_dates += len(d)
            late += int((d > now + pd.Timedelta(days=1)).sum())
    timeliness = 100 - (late / max(total_dates, 1) * 100) if total_dates else 100.0

    scores = {
        "Completeness": round(float(completeness), 2),
        "Validity": round(float(validity), 2),
        "Uniqueness": round(float(uniqueness), 2),
        "Consistency": round(float(consistency), 2),
        "Timeliness": round(float(timeliness), 2),
    }
    overall = round(float(np.mean(list(scores.values()))), 2)
    gate = "PASS" if overall >= 90 else ("WARNING" if overall >= 75 else "FAIL")
    return {"dimensions": scores, "overall": overall, "gate": gate, "duplicate_rows": dup_rows}


# --------------------------------------------------------------------------
# 4. ISSUE DETECTION — row-wise AND column-wise
# --------------------------------------------------------------------------
def detect_issues(df: pd.DataFrame, typed: pd.DataFrame, types: dict) -> pd.DataFrame:
    """Returns one row per ISSUE INSTANCE: row_index, column, issue_type, severity,
       current_value, suggested_value, reason, owner_role, sla_hours.

       v2 — VECTORIZED: per-column stats and category-canonical maps are computed
       ONCE per column, checks run as whole-column masks, and Python only loops
       over rows that actually have an issue. (The old version looped over every
       row and recomputed the full column inside the loop for category checks —
       fine at 200 rows, unusable at 20,000.)"""
    issues = []

    def add(row_idx, col, itype, sev, current, suggested, reason, owner, sla):
        issues.append({
            "row_index": int(row_idx), "column": col, "issue_type": itype,
            "severity": sev, "current_value": "" if current is None or (isinstance(current, float) and pd.isna(current)) else str(current),
            "suggested_value": "" if suggested is None or (isinstance(suggested, float) and pd.isna(suggested)) else str(suggested),
            "reason": reason, "owner_role": owner, "sla_hours": sla,
            "status": "Open",
        })

    now_plus = pd.Timestamp.now() + pd.Timedelta(days=1)

    for col, t in types.items():
        s = df[col]
        col_l = col.lower()
        is_missing = s.isna().to_numpy()
        present = ~is_missing

        # ---- per-column stats, computed ONCE ----
        median_val = None; lo = hi = None
        if t == "numeric":
            num = typed[col]
            median_val = num.median()
            q1, q3 = num.quantile(0.25), num.quantile(0.75)
            iqr = q3 - q1
            if pd.notna(iqr) and iqr > 0:
                lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        mode_val = None
        if t in ("categorical", "text", "email"):
            _m = s.dropna().astype(str).mode()
            mode_val = _m.iloc[0] if not _m.empty else "Unknown"
        # category canonical map: lower-case group -> (majority raw form, has_variant)
        canonical_of = {}
        if t in ("categorical", "text"):
            vals = s.dropna().astype(str)
            if len(vals):
                grp = pd.DataFrame({"raw": vals.to_numpy(), "canon": vals.str.lower().to_numpy()})
                stats = grp.groupby("canon")["raw"].agg([lambda x: x.mode().iloc[0], "nunique"])
                for canon_key, (majority, nun) in stats.iterrows():
                    canonical_of[canon_key] = (majority, nun > 1)

        raw_str = s.astype(str).to_numpy()  # only meaningful where present
        decided = {}  # row position -> issue tuple (first matching rule wins, same priority as before)

        # ---- MISSING (highest priority) ----
        for pos in np.where(is_missing)[0]:
            if t == "numeric":
                decided[pos] = ("Missing value", "High" if col_l in POSITIVE_HINTS else "Medium", None, median_val,
                                f"Empty. Most typical (median) value in this column is {median_val}. Median-fill is a safe statistical fix for a numeric field — it keeps the row usable without inventing an extreme.",
                                "Data Steward", 24)
            elif t == "date":
                decided[pos] = ("Missing value", "High", None, "",
                                "Empty date breaks time reporting. Do NOT invent a date — ask source system / owner to confirm, or leave blank and exclude from trend.",
                                "Data Owner", 24)
            elif t == "email" or any(h in col_l for h in ("name", "email", "phone", "id", "address")):
                decided[pos] = ("Missing value", "High", None, "",
                                "Empty identity field (name/email/ID). NEVER fill this with another person's value or the mode — that creates a false record. Get the real value from the source system or mark the row incomplete.",
                                "Data Owner", 24)
            else:
                decided[pos] = ("Missing value", "Medium", None, mode_val if t == "categorical" else "Unknown",
                                f"Empty category. Most common value is '{mode_val}'. Mode-fill is suggested for a category field only — confirm with source if this row is unusual.",
                                "Data Steward", 24)

        # ---- UNSUPPORTED (typed parse failed, raw present) ----
        if t in ("numeric", "date"):
            bad = present & typed[col].isna().to_numpy()
            for pos in np.where(bad)[0]:
                if pos in decided: continue
                decided[pos] = ("Unsupported / invalid format", "High", s.iloc[pos], median_val if t == "numeric" else "",
                                "Value cannot be read as " + t + ". It will be dropped by MySQL / BI tools. Replace with a valid " + t + " value or the column median after confirming source.",
                                "Data Steward", 24)

        # ---- EMAIL validity ----
        if t == "email":
            present_str = pd.Series(np.where(present, raw_str, ""))
            invalid = present & ~present_str.str.strip().str.match(EMAIL_RE).fillna(False).to_numpy()
            for pos in np.where(invalid)[0]:
                if pos in decided: continue
                tidy = raw_str[pos].strip().lower()
                ok = bool(EMAIL_RE.match(tidy))
                decided[pos] = ("Invalid email format", "Medium", s.iloc[pos], tidy if ok else "",
                                "Not a valid email format. " + ("Trimming/lower-casing fixes it — safe fix shown." if ok else "No automatic fix exists — a guessed email would be a false contact. Owner must supply the correct address."),
                                "Operations", 72)

        # ---- NUMERIC business rules ----
        if t == "numeric":
            numv = pd.to_numeric(typed[col], errors="coerce").to_numpy(dtype=float)
            is_qty = any(h in col_l for h in ("quantity", "qty"))
            is_positive_field = any(h in col_l for h in POSITIVE_HINTS)
            for pos in np.where(present & ~np.isnan(numv))[0]:
                if pos in decided: continue
                v = numv[pos]
                if is_qty and v == 0:
                    decided[pos] = ("Invalid value (zero quantity)", "High", s.iloc[pos], 1,
                                    "Quantity of 0 on an order/transaction line is not a real transaction — usually a cancelled line that should be removed or a missed entry. Suggested minimum valid value is 1; verify with source.",
                                    "Data Owner", 24)
                elif is_positive_field and v < 0:
                    decided[pos] = ("Invalid value (negative)", "Critical", s.iloc[pos], abs(v),
                                    "This field should never be negative in business (price/age/quantity). Likely a sign / entry error. Suggested: absolute value — verify with source invoice/record.",
                                    "Data Owner", 4)
                elif lo is not None and (v < lo or v > hi):
                    clamp = min(max(v, lo), hi)
                    decided[pos] = ("Outlier", "Medium", s.iloc[pos], round(float(clamp), 2),
                                    f"Far outside normal range for this column (IQR bounds {lo:.2f} to {hi:.2f}). Could be a real extreme or a typo (extra zero). Suggested: clamp to boundary only after verification.",
                                    "Analyst", 72)

        # ---- DATE anomalies ----
        if t == "date":
            dv = typed[col]
            future = present & np.asarray(dv > now_plus, dtype=bool)  # NaT comparisons evaluate to False
            for pos in np.where(future)[0]:
                if pos in decided: continue
                decided[pos] = ("Date anomaly (future date)", "High", s.iloc[pos], "",
                                "Date is in the future. Usually a year typo (e.g. 2026 vs 2016) or wrong system date. Confirm with source — do not auto-change.",
                                "Data Owner", 24)

        # ---- TEXT/CATEGORY consistency ----
        if t in ("categorical", "text"):
            for pos in np.where(present)[0]:
                if pos in decided: continue
                val = s.iloc[pos]
                if not isinstance(val, str):
                    continue
                if val != val.strip():
                    decided[pos] = ("Inconsistent format (whitespace)", "Low", val, val.strip(),
                                    "Leading/trailing spaces create fake separate categories in Power BI / MySQL GROUP BY. Trim it.",
                                    "Data Steward", 168)
                else:
                    entry = canonical_of.get(val.lower())
                    if entry and entry[1] and val != entry[0]:
                        decided[pos] = ("Inconsistent category (case variant)", "Low", val, entry[0],
                                        f"Same category written differently — '{val}' vs majority form '{entry[0]}'. Standardise to the majority form so reports don't split one category into two.",
                                        "Data Steward", 168)

        for pos in sorted(decided):
            itype, sev, _cur, sugg, reason, owner, sla = decided[pos]
            add(df.index[pos], col, itype, sev, None if itype == "Missing value" else s.iloc[pos], sugg, reason, owner, sla)

    # --- CROSS-FIELD check: total should equal price x quantity ---
    # A row can pass every single-column check and still be WRONG as a record.
    _price_c = next((c for c, t in types.items() if t == "numeric" and ("price" in c.lower())), None)
    _qty_c = next((c for c, t in types.items() if t == "numeric" and any(h in c.lower() for h in ("quantity", "qty"))), None)
    _total_c = next((c for c, t in types.items() if t == "numeric" and ("total" in c.lower() or "amount" in c.lower()) and c not in (_price_c, _qty_c)), None)
    if _price_c and _qty_c and _total_c:
        _p = pd.to_numeric(typed[_price_c], errors="coerce")
        _q = pd.to_numeric(typed[_qty_c], errors="coerce")
        _t = pd.to_numeric(typed[_total_c], errors="coerce")
        _expected = _p * _q
        _ok = _p.notna() & _q.notna() & _t.notna()
        _mismatch = _ok & ((_t - _expected).abs() > np.maximum(1.0, _expected.abs() * 0.01))
        # NOTE: a cross-field failure is reported even if the same cell already
        # has a single-column issue (e.g. Outlier) — they are different facts,
        # and skipping them undercounts how many records fail basic arithmetic.
        for pos in np.where(_mismatch.to_numpy())[0]:
            idx_label = df.index[pos]
            add(idx_label, _total_c, "Cross-field mismatch (total ≠ price × qty)", "High",
                df[_total_c].iloc[pos], round(float(_expected.iloc[pos]), 2),
                f"Business rule broken: {_total_c} should equal {_price_c} × {_qty_c} = {float(_expected.iloc[pos]):,.2f}, but the file shows {df[_total_c].iloc[pos]}. One of the three values is wrong — revenue reports using this row are wrong either way. Suggested: recomputed total, after verifying price and quantity with the source.",
                "Analyst", 24)

    # --- PAIRED DATE-ORDER check: an end/close date must not precede its start/create date ---
    # Each date can be perfectly VALID alone while the RECORD is impossible
    # (a case closed before it was created). This is a business-rule class that
    # single-column checks cannot see — in one real customer-care file it
    # affected 23% of all records.
    _DATE_PAIRS = [("creat", "clos"), ("creat", "complet"), ("creat", "resolv"),
                   ("start", "end"), ("open", "clos"), ("open", "complet"),
                   ("admis", "discharg"), ("checkin", "checkout"), ("order", "ship"),
                   ("issu", "expir"), ("begin", "end"), ("hire", "terminat"),
                   ("birth", "death"), ("request", "resolv")]
    _date_cols = [c for c, t in types.items() if t == "date"]
    _paired_ends = set()
    for _start_tok, _end_tok in _DATE_PAIRS:
        _starts = [c for c in _date_cols if _start_tok in c.lower()]
        _ends = [c for c in _date_cols if _end_tok in c.lower() and c not in _starts and c not in _paired_ends]
        if _starts and _ends:
            _s_col, _e_col = _starts[0], _ends[0]
            _paired_ends.add(_e_col)
            _sv = pd.to_datetime(typed[_s_col], errors="coerce")
            _ev = pd.to_datetime(typed[_e_col], errors="coerce")
            _bad = (_sv.notna() & _ev.notna() & (_ev < _sv)).to_numpy()
            for pos in np.where(_bad)[0]:
                add(df.index[pos], _e_col, "Date order violation (end before start)", "Critical",
                    df[_e_col].iloc[pos], "",
                    f"Impossible record: '{_e_col}' ({df[_e_col].iloc[pos]}) is EARLIER than '{_s_col}' ({df[_s_col].iloc[pos]}). The case cannot close before it is created — one of the two dates is wrong (or a default/epoch date leaked into one of them). No safe automatic fix exists: verify against the source system and correct the wrong date there.",
                    "Data Owner", 4)

    # --- TIMELINE GAP check: long silences in the primary date column ---
    # A transactional file that goes silent for a month usually lost an extract
    # or had an ingestion outage — trend reports across the gap are meaningless.
    if _date_cols:
        _primary = next((c for c in _date_cols if "creat" in c.lower()), _date_cols[0])
        _d_all = pd.to_datetime(typed[_primary], errors="coerce")
        _d = _d_all.dropna()
        if _d.nunique() >= 10 and (_d.max() - _d.min()).days >= 90:
            _uniq = np.sort(_d.unique())
            _diffs = np.diff(_uniq).astype("timedelta64[D]").astype(int)
            _med_gap = float(np.median(_diffs)) if len(_diffs) else 0.0
            _thresh = max(30, 5 * _med_gap)
            for _gi in np.where(_diffs > _thresh)[0]:
                _gap_start = pd.Timestamp(_uniq[_gi])
                _gap_end = pd.Timestamp(_uniq[_gi + 1])
                _first_after = _d_all[_d_all == _gap_end]
                _label = _first_after.index[0] if len(_first_after) else df.index[0]
                add(_label, _primary, "Timeline gap (missing period)", "Medium",
                    f"{_gap_start.date()} → {_gap_end.date()}", "",
                    f"No records for {int(_diffs[_gi])} days between {_gap_start.date()} and {_gap_end.date()} in '{_primary}' — far beyond this file's typical gap of {_med_gap:.0f} day(s) (flag threshold {int(_thresh)} days). A silence this long usually means a missing extract or an ingestion outage. Verify against the source system before trusting any trend that crosses this period.",
                    "Data Engineer", 72)

    # --- DUPLICATE ROWS (row-level) ---
    dup_mask = df.duplicated(keep=False)
    for idx in df.index[dup_mask]:
        add(idx, "(entire row)", "Duplicate row", "High", "duplicate of another row", "",
            "Exact duplicate — counts twice in revenue / KPI reports. Suggested action: keep first occurrence, remove this copy after confirming no unique ID differs.",
            "Data Steward", 24)

    return pd.DataFrame(issues) if issues else pd.DataFrame(columns=[
        "row_index", "column", "issue_type", "severity", "current_value",
        "suggested_value", "reason", "owner_role", "sla_hours", "status"])




def standardise_series(s: pd.Series) -> pd.Series:
    """Map category values to their canonical majority form (trimmed, case-standardised).
    Grouping by the RAW column splits 'Dhaka' / 'dhaka' / 'DHAKA' into fake separate
    groups — every KPI, leader and chart must group by THIS instead."""
    vals = s.astype(str).where(s.notna(), np.nan)
    present = vals.dropna().str.strip()
    if present.empty:
        return s
    grp = pd.DataFrame({"raw": present.to_numpy(), "key": present.str.lower().to_numpy()})
    canon = grp.groupby("key")["raw"].agg(lambda x: x.mode().iloc[0])
    return vals.apply(lambda v: canon.get(str(v).strip().lower()) if pd.notna(v) else np.nan)


_MEASURE_PRIORITY = ("total", "revenue", "amount", "sales", "price", "cost")
def pick_measure(types: dict):
    nums = [c for c, t in types.items() if t == "numeric" and not c.lower().endswith("_id") and c.lower() != "id"]
    if not nums:
        return None
    def rank(c):
        for r, h in enumerate(_MEASURE_PRIORITY):
            if h in c.lower():
                return r
        return 99
    return sorted(nums, key=rank)[0]


def pick_group(types: dict):
    cats = [c for c, t in types.items() if t == "categorical"
            and not any(h in c.lower() for h in ("name", "email", "phone"))]
    return cats[0] if cats else None


def trusted_total(df: pd.DataFrame, typed: pd.DataFrame, measure: str, issues: pd.DataFrame):
    """(raw_total, trusted_total) — trusted excludes rows where the measure itself
    is flagged Critical/High/Outlier/Cross-field, i.e. rows a finance team would
    not book yet. This pair is the honest way to show a KPI on dirty data."""
    vals = pd.to_numeric(typed[measure], errors="coerce")
    raw = float(vals.sum())
    if issues is None or not len(issues):
        return raw, raw
    bad_rows = set(issues.loc[(issues["column"] == measure) &
                              (issues["issue_type"].isin(["Invalid value (negative)", "Invalid value (zero quantity)",
                                                          "Outlier", "Cross-field mismatch (total ≠ price × qty)",
                                                          "Unsupported / invalid format"])), "row_index"].tolist())
    mask = pd.Series([idx not in bad_rows for idx in df.index], index=df.index)
    return raw, float(vals[mask].sum())


def build_insights(df: pd.DataFrame, types: dict, typed: pd.DataFrame, sc: dict,
                   issues: pd.DataFrame, mc: pd.DataFrame) -> list:
    """Meaningful outcomes BEYOND error counts — each with evidence, business
    meaning, and a recommended action. Every number is computed, never invented."""
    out = []
    n = len(df)
    issue_rows = set(issues["row_index"].tolist()) if len(issues) else set()
    clean_rows = n - len([i for i in df.index if i in issue_rows])
    out.append({"icon": "✅", "title": "Analysis-ready rows",
                "evidence": f"{clean_rows:,} of {n:,} rows ({clean_rows / max(n,1) * 100:.1f}%) have NO issue of any type and can be analysed today.",
                "meaning": "This is the share of the dataset a manager can trust right now, before any remediation.",
                "action": "Publish KPIs from clean rows with a footnote, or hold publishing until the gate passes — but never mix both silently."})

    measure, group = pick_measure(types), pick_group(types)
    if measure and group:
        raw_total, trusted = trusted_total(df, typed, measure, issues)
        if raw_total:
            delta = (raw_total - trusted) / abs(raw_total) * 100
            out.append({"icon": "💰", "title": f"{measure}: reported vs trusted",
                        "evidence": f"As-is total is {raw_total:,.2f}; excluding rows where {measure} itself is invalid, an outlier, or fails the price × quantity rule, the trusted total is {trusted:,.2f} — a difference of {delta:.1f}%.",
                        "meaning": "Reporting the as-is figure would overstate the business result by that difference.",
                        "action": "Use the trusted figure externally; keep the as-is figure only as a data-quality talking point."})
        std = standardise_series(df[group])
        agg = pd.DataFrame({"g": std, "v": pd.to_numeric(typed[measure], errors="coerce")}).dropna(subset=["g"]).groupby("g")["v"].sum().sort_values(ascending=False)
        raw_groups = int(df[group].nunique())
        if len(agg):
            share = agg.iloc[0] / agg.sum() * 100 if agg.sum() else 0
            out.append({"icon": "🏆", "title": f"Leader (standardised): {agg.index[0]}",
                        "evidence": f"{agg.index[0]} leads {group} with {agg.iloc[0]:,.2f} of {measure} ({share:.1f}% share) across {std.nunique()} true groups. The raw column shows {raw_groups} groups — case/space variants were splitting real groups and understating leaders.",
                        "meaning": "Rankings computed on raw categories are wrong rankings. Standardise first, rank second." if raw_groups != int(std.nunique()) else "Category values are already consistent, so this ranking is reliable.",
                        "action": "Apply the case-standardisation fix, then re-rank." if raw_groups != int(std.nunique()) else "No action needed on grouping."})
            if share >= 40:
                out.append({"icon": "⚠️", "title": "Concentration risk",
                            "evidence": f"The top {group} holds {share:.1f}% of {measure} — above the 40% watch level.",
                            "meaning": "The business result depends heavily on one segment; a problem there moves the whole number.",
                            "action": "Report the top segment separately and track its data quality first."})

    if mc is not None and len(mc) and mc["missing_count"].max() > 0:
        worst = mc.iloc[0]
        incomplete_pct = float((df.isna().any(axis=1)).mean() * 100)
        out.append({"icon": "🕳️", "title": f"Missing-data pattern: {worst['column']} is the weakest field",
                    "evidence": f"{worst['column']} is missing {int(worst['missing_count'])} values ({worst['missing_pct']}%). Overall {incomplete_pct:.1f}% of rows are incomplete.",
                    "meaning": "Any report grouped or filtered by this field silently drops or misstates those rows.",
                    "action": f"Send the per-column file for {worst['column']} to its owner first — it is the highest-leverage fix."})

    if len(issues) and "Cross-field mismatch (total ≠ price × qty)" in set(issues["issue_type"]):
        cnt = int((issues["issue_type"] == "Cross-field mismatch (total ≠ price × qty)").sum())
        out.append({"icon": "🧮", "title": "Records that fail basic arithmetic",
                    "evidence": f"{cnt} rows have total ≠ price × quantity, although each value looks valid on its own.",
                    "meaning": "Single-column checks miss these; only cross-field business rules catch them. Revenue from these rows is wrong whichever value you trust.",
                    "action": "Verify price and quantity against source documents, then recompute the total."})

    date_cols = [c for c, t in types.items() if t == "date"]
    if measure and date_cols:
        ts = pd.DataFrame({"d": typed[date_cols[0]], "v": pd.to_numeric(typed[measure], errors="coerce")}).dropna().sort_values("d")
        if len(ts) >= 10:
            mid = ts["d"].median()
            first, second = ts.loc[ts["d"] <= mid, "v"].sum(), ts.loc[ts["d"] > mid, "v"].sum()
            if first:
                change = (second - first) / abs(first) * 100
                out.append({"icon": "📈", "title": "Trend (two halves of the period)",
                            "evidence": f"{measure} in the second half of the period is {second:,.2f} vs {first:,.2f} in the first half ({change:+.1f}%).",
                            "meaning": "A first directional read — confirm on trusted rows before attributing it to business performance, because dirty rows are unevenly distributed over time.",
                            "action": "Re-check this trend after remediation; if it survives cleaning, it is a real business signal."})

    nums = [c for c, t in types.items() if t == "numeric"]
    if len(nums) >= 2:
        corr = typed[nums].corr().abs()
        corr_vals = corr.values.copy()  # .copy() matters: on newer pandas/NumPy the
        # correlation result can be a READ-ONLY array, and fill_diagonal writes in place
        np.fill_diagonal(corr_vals, 0)
        a, b = np.unravel_index(corr_vals.argmax(), corr_vals.shape)
        r = float(typed[nums[a]].corr(typed[nums[b]]))
        if abs(r) >= 0.3:
            out.append({"icon": "🔗", "title": f"Strongest relationship: {nums[a]} ↔ {nums[b]}",
                        "evidence": f"Correlation is {r:.2f} across the numeric fields.",
                        "meaning": "These two move together — useful for sanity checks (if one moves and the other doesn't, suspect the data, not the business).",
                        "action": "Use the pair as a monitoring check in future loads."})

    keys = [c for c in types if df[c].notna().all() and df[c].nunique() == n and n > 0]
    if keys:
        out.append({"icon": "🔑", "title": f"Candidate key column: {keys[0]}",
                    "evidence": f"{keys[0]} is present and unique in all {n:,} rows.",
                    "meaning": "A reliable key makes deduplication, joins and issue tracking exact instead of fuzzy.",
                    "action": f"Enforce uniqueness of {keys[0]} at intake (MySQL UNIQUE constraint in the generated pack)."})
    return out


def _pct(part, whole):
    return round(float(part) / max(float(whole), 1.0) * 100, 2)


def _shannon_entropy(values: pd.Series) -> float:
    """Diversity of a categorical/text field, in bits. 0 means one value only;
    higher values mean the field is spread across more categories."""
    counts = values.value_counts(normalize=True)
    counts = counts[counts > 0]
    return round(float(-(counts * np.log2(counts)).sum()), 3) if len(counts) else 0.0


def build_deep_analysis(df: pd.DataFrame, types: dict, typed: pd.DataFrame,
                        issues: pd.DataFrame, mc: pd.DataFrame) -> dict:
    """Expanded analysis parameters beyond the headline scorecard.

    This is deliberately descriptive: it does NOT change the quality score or
    invent new issue types. It measures distribution shape, missing-data
    structure, relationships, category concentration, text patterns and date
    behaviour so an analyst can decide what deserves investigation.
    """
    n = max(len(df), 1)
    total_cells = max(int(df.size), 1)
    missing_cells = int(df.isna().sum().sum())
    issue_rows = set(issues["row_index"].tolist()) if issues is not None and len(issues) else set()
    affected_rows = len([idx for idx in df.index if idx in issue_rows])
    affected_cells = 0
    if issues is not None and len(issues):
        cell_issues = issues[issues["column"] != "(entire row)"]
        affected_cells = int(cell_issues[["row_index", "column"]].drop_duplicates().shape[0])

    summary = {
        "rows": int(len(df)),
        "columns": int(len(df.columns)),
        "total_cells": int(df.size),
        "memory_mb": round(float(df.memory_usage(deep=True).sum()) / (1024 * 1024), 2),
        "missing_cells": missing_cells,
        "missing_cell_pct": _pct(missing_cells, total_cells),
        "duplicate_rows": int(df.duplicated().sum()),
        "duplicate_row_pct": _pct(int(df.duplicated().sum()), n),
        "issue_count": int(len(issues)) if issues is not None else 0,
        "issue_density_per_1000_rows": round((len(issues) / n * 1000), 2) if issues is not None else 0.0,
        "affected_rows": int(affected_rows),
        "affected_row_pct": _pct(affected_rows, n),
        "affected_cells": affected_cells,
        "affected_cell_pct": _pct(affected_cells, total_cells),
        "complete_rows": int(df.notna().all(axis=1).sum()),
        "complete_row_pct": _pct(int(df.notna().all(axis=1).sum()), n),
        "type_counts": pd.Series(types).value_counts().to_dict() if types else {},
    }

    # ---- numeric distribution parameters ----
    numeric_rows = []
    numeric_cols = [c for c, t in types.items() if t == "numeric"]
    for col in numeric_cols:
        s = pd.to_numeric(typed[col], errors="coerce")
        clean = s.dropna()
        if clean.empty:
            continue
        q1, median, q3 = clean.quantile([0.25, 0.5, 0.75])
        iqr = float(q3 - q1)
        iqr_outliers = int((((s < q1 - 1.5 * iqr) | (s > q3 + 1.5 * iqr)) & s.notna()).sum()) if iqr > 0 else 0
        med = float(median)
        mad = float((clean - med).abs().median())
        if mad > 0:
            robust_z = 0.6745 * (s - med) / mad
            mad_outliers = int(((robust_z.abs() > 3.5) & s.notna()).sum())
        else:
            mad_outliers = 0
        mean = float(clean.mean())
        std = float(clean.std()) if len(clean) > 1 else 0.0
        numeric_rows.append({
            "column": col, "count": int(len(clean)), "missing_pct": _pct(int(s.isna().sum()), n),
            "unique_values": int(clean.nunique()), "unique_ratio_pct": _pct(int(clean.nunique()), max(len(clean), 1)),
            "mean": round(mean, 4), "median": round(med, 4), "std_dev": round(std, 4),
            "coefficient_of_variation_pct": round(abs(std / mean) * 100, 2) if mean else 0.0,
            "min": round(float(clean.min()), 4), "p25": round(float(q1), 4), "p75": round(float(q3), 4),
            "max": round(float(clean.max()), 4), "range": round(float(clean.max() - clean.min()), 4),
            "iqr": round(iqr, 4), "skewness": round(float(clean.skew()), 3) if len(clean) > 2 else 0.0,
            "kurtosis": round(float(clean.kurtosis()), 3) if len(clean) > 3 else 0.0,
            "zero_pct": _pct(int((clean == 0).sum()), len(clean)),
            "negative_pct": _pct(int((clean < 0).sum()), len(clean)),
            "iqr_outliers": iqr_outliers, "iqr_outlier_pct": _pct(iqr_outliers, len(clean)),
            "mad_outliers": mad_outliers, "mad_outlier_pct": _pct(mad_outliers, len(clean)),
        })
    numeric_profile = pd.DataFrame(numeric_rows)

    # ---- category / text / email parameters ----
    text_rows = []
    text_cols = [c for c, t in types.items() if t in ("categorical", "text", "email")]
    for col in text_cols:
        raw = df[col]
        present = raw.dropna().astype(str)
        if present.empty:
            continue
        trimmed = present.str.strip()
        standardised = trimmed.str.lower()
        value_counts = standardised.value_counts()
        top_share = float(value_counts.iloc[0] / len(present) * 100) if len(value_counts) else 0.0
        raw_by_key = pd.DataFrame({"key": standardised.to_numpy(), "raw": trimmed.to_numpy()})
        variant_groups = int((raw_by_key.groupby("key")["raw"].nunique() > 1).sum())
        lengths = trimmed.str.len()
        text_rows.append({
            "column": col, "detected_type": types[col], "present_count": int(len(present)),
            "missing_pct": _pct(int(raw.isna().sum()), n), "unique_values": int(present.nunique()),
            "standardised_unique_values": int(standardised.nunique()),
            "unique_ratio_pct": _pct(int(present.nunique()), len(present)),
            "top_value": str(value_counts.index[0]) if len(value_counts) else "",
            "top_value_share_pct": round(top_share, 2),
            "entropy_bits": _shannon_entropy(standardised),
            "avg_length": round(float(lengths.mean()), 2), "median_length": round(float(lengths.median()), 2),
            "max_length": int(lengths.max()), "whitespace_pct": _pct(int((present != trimmed).sum()), len(present)),
            "case_variant_groups": variant_groups,
            "constant_or_near_constant": "Yes" if top_share >= 99 else "No",
        })
    text_profile = pd.DataFrame(text_rows)

    # ---- date / timeliness parameters ----
    date_rows = []
    date_cols = [c for c, t in types.items() if t == "date"]
    today = pd.Timestamp.now().normalize()
    for col in date_cols:
        s = pd.to_datetime(typed[col], errors="coerce")
        clean = s.dropna().sort_values()
        if clean.empty:
            continue
        unique_dates = clean.dt.normalize().drop_duplicates().sort_values()
        gaps = unique_dates.diff().dt.days.dropna()
        monthly_counts = clean.dt.to_period("M").value_counts().sort_index()
        monthly_cv = round(float(monthly_counts.std() / monthly_counts.mean() * 100), 2) if len(monthly_counts) > 1 and monthly_counts.mean() else 0.0
        date_rows.append({
            "column": col, "count": int(len(clean)), "missing_pct": _pct(int(s.isna().sum()), n),
            "earliest": str(clean.min().date()), "latest": str(clean.max().date()),
            "range_days": int((clean.max() - clean.min()).days),
            "age_of_latest_days": int((today - clean.max().normalize()).days),
            "future_count": int((clean > today + pd.Timedelta(days=1)).sum()),
            "future_pct": _pct(int((clean > today + pd.Timedelta(days=1)).sum()), len(clean)),
            "unique_dates": int(len(unique_dates)),
            "records_per_active_day": round(len(clean) / max(len(unique_dates), 1), 2),
            "median_gap_days": round(float(gaps.median()), 2) if len(gaps) else 0.0,
            "max_gap_days": int(gaps.max()) if len(gaps) else 0,
            "weekend_pct": _pct(int(clean.dt.dayofweek.ge(5).sum()), len(clean)),
            "monthly_volume_cv_pct": monthly_cv,
        })
    date_profile = pd.DataFrame(date_rows)

    # ---- correlations: strongest numeric relationships ----
    correlation_rows = []
    if len(numeric_cols) >= 2:
        # Cap the matrix at the 25 most variable numeric fields for responsiveness.
        variances = {c: float(pd.to_numeric(typed[c], errors="coerce").var()) for c in numeric_cols}
        corr_cols = [c for c, _ in sorted(variances.items(), key=lambda kv: kv[1], reverse=True)[:25]]
        corr = typed[corr_cols].corr()
        for i, a in enumerate(corr_cols):
            for b in corr_cols[i + 1:]:
                r = corr.loc[a, b]
                if pd.notna(r) and abs(float(r)) >= 0.10:
                    shared = int(typed[[a, b]].notna().all(axis=1).sum())
                    correlation_rows.append({
                        "field_a": a, "field_b": b, "correlation": round(float(r), 3),
                        "abs_correlation": round(abs(float(r)), 3),
                        "direction": "Positive" if r > 0 else "Negative",
                        "strength": "Strong" if abs(float(r)) >= 0.70 else ("Moderate" if abs(float(r)) >= 0.40 else "Weak"),
                        "shared_non_missing_rows": shared,
                    })
        correlation_rows = sorted(correlation_rows, key=lambda x: x["abs_correlation"], reverse=True)[:15]
    correlations = pd.DataFrame(correlation_rows)

    # ---- missing-data structure ----
    missing_counts = df.isna().sum(axis=1)
    dist = missing_counts.value_counts().sort_index()
    missing_distribution = pd.DataFrame({
        "missing_fields_per_row": dist.index.astype(int),
        "rows": dist.values.astype(int),
        "row_pct": [_pct(v, n) for v in dist.values],
    })
    co_missing_rows = []
    missing_cols = [c for c in df.columns if int(df[c].isna().sum()) > 0]
    if len(missing_cols) >= 2:
        # Rank by missing count and cap the pair matrix at 30 fields.
        missing_cols = sorted(missing_cols, key=lambda c: int(df[c].isna().sum()), reverse=True)[:30]
        mask = df[missing_cols].isna().to_numpy(dtype=float)
        overlap = mask.T @ mask
        totals = mask.sum(axis=0)
        for i, a in enumerate(missing_cols):
            for j, b in enumerate(missing_cols):
                if j <= i:
                    continue
                both = int(overlap[i, j])
                if both:
                    co_missing_rows.append({
                        "field_a": a, "field_b": b, "both_missing_rows": both,
                        "both_missing_pct": _pct(both, n),
                        "when_a_missing_b_missing_pct": _pct(both, totals[i]),
                        "when_b_missing_a_missing_pct": _pct(both, totals[j]),
                    })
        co_missing_rows = sorted(co_missing_rows, key=lambda x: x["both_missing_rows"], reverse=True)[:15]
    co_missing = pd.DataFrame(co_missing_rows)

    # ---- category concentration against the main measure ----
    concentration = {}
    group_col, measure_col = pick_group(types), pick_measure(types)
    if group_col and measure_col:
        grouped = pd.DataFrame({
            "group": standardise_series(df[group_col]),
            "value": pd.to_numeric(typed[measure_col], errors="coerce"),
        }).dropna(subset=["group"])
        totals = grouped.groupby("group")["value"].sum().sort_values(ascending=False)
        total_value = float(totals.sum())
        if total_value:
            shares = totals / total_value * 100
            concentration = {
                "group_column": group_col, "measure_column": measure_col,
                "groups": int(len(totals)), "top_1_share_pct": round(float(shares.iloc[0]), 2),
                "top_3_share_pct": round(float(shares.head(3).sum()), 2),
                "top_5_share_pct": round(float(shares.head(5).sum()), 2),
                "hhi_0_to_10000": round(float(((shares / 100) ** 2).sum() * 10000), 1),
                "table": pd.DataFrame({"group": totals.index, "total": totals.values,
                                       "share_pct": shares.values.round(2)}).head(15),
            }

    # ---- plain-English parameter summary ----
    parameter_rows = [
        {"parameter": "Missing-cell rate", "value": f"{summary['missing_cell_pct']}%", "interpretation": "Share of the whole table that is empty; lower is better."},
        {"parameter": "Complete-row rate", "value": f"{summary['complete_row_pct']}%", "interpretation": "Rows usable without treating or excluding any field."},
        {"parameter": "Issue density", "value": f"{summary['issue_density_per_1000_rows']} per 1,000 rows", "interpretation": "Normalises issue volume so files of different sizes can be compared."},
        {"parameter": "Affected-row rate", "value": f"{summary['affected_row_pct']}%", "interpretation": "Rows touched by at least one detected issue."},
        {"parameter": "Duplicate-row rate", "value": f"{summary['duplicate_row_pct']}%", "interpretation": "Exact repeated records that can double-count KPIs."},
    ]
    if len(numeric_profile):
        most_variable = numeric_profile.sort_values("coefficient_of_variation_pct", ascending=False).iloc[0]
        parameter_rows.append({"parameter": "Most variable numeric field", "value": str(most_variable["column"]),
                               "interpretation": f"Coefficient of variation is {most_variable['coefficient_of_variation_pct']}% — spread is large relative to its mean."})
        most_skewed = numeric_profile.reindex(numeric_profile["skewness"].abs().sort_values(ascending=False).index).iloc[0]
        parameter_rows.append({"parameter": "Most skewed numeric field", "value": str(most_skewed["column"]),
                               "interpretation": f"Skewness is {most_skewed['skewness']}; the mean may misrepresent a typical record."})
    if len(text_profile):
        dominant = text_profile.sort_values("top_value_share_pct", ascending=False).iloc[0]
        parameter_rows.append({"parameter": "Most dominant category value", "value": f"{dominant['column']} = {dominant['top_value']}",
                               "interpretation": f"It accounts for {dominant['top_value_share_pct']}% of populated values in that field."})
    if concentration:
        parameter_rows.append({"parameter": "Category concentration (HHI)", "value": f"{concentration['hhi_0_to_10000']}",
                               "interpretation": "0 means perfectly spread; above 2,500 is highly concentrated in standard HHI interpretation."})
    parameters = pd.DataFrame(parameter_rows)

    return {
        "summary": summary, "parameters": parameters, "numeric_profile": numeric_profile,
        "text_profile": text_profile, "date_profile": date_profile, "correlations": correlations,
        "missing_distribution": missing_distribution, "co_missing": co_missing,
        "concentration": concentration,
    }


_SUCCESS_VALUES = {"closed", "resolved", "completed", "complete", "done", "success", "successful",
                   "paid", "delivered", "approved", "won", "converted", "booked", "confirmed", "fixed", "verified"}
_FAILURE_VALUES = {"cancelled", "canceled", "failed", "rejected", "denied", "lost", "refunded", "churned", "declined"}
_RATIO_PAIRS = [("click", "impression", "Click-through rate"), ("conversion", "visit", "Conversion rate"),
                ("conversion", "session", "Conversion rate"), ("order", "visit", "Order conversion rate"),
                ("open", "sent", "Open rate"), ("response", "sent", "Response rate"),
                ("signup", "visit", "Signup conversion rate"), ("booking", "visit", "Booking conversion rate")]


def _fmt_kpi_value(v: float, unit: str) -> str:
    if unit == "%":
        return f"{v:,.1f}%"
    if unit == "days":
        return f"{v:,.1f} days"
    if unit == "count":
        return f"{v:,.0f}"
    if unit == "x":
        return f"{v:,.2f}x"
    return f"{v:,.2f}"


def detect_kpis(df: pd.DataFrame, types: dict, typed: pd.DataFrame, issues: pd.DataFrame = None) -> pd.DataFrame:
    """Automatically detect BUSINESS KPIs from the file's own semantics.

    Detection is evidence-based, never decorative: column-name meaning, detected
    types, value patterns (status vocabularies, yes/no fields), date pairs
    (created -> closed) and the primary measure/group pair. Every KPI carries
    its formula and the fields it came from, plus a confidence level — semantic
    inferences are labelled Medium so nobody mistakes them for definitions
    handed down by the business.
    """
    rows = []
    n = max(len(df), 1)

    def add(kpi, category, value, unit, formula, based_on, confidence, interpretation, priority, dax=""):
        try:
            v = float(value)
        except Exception:
            return
        if not np.isfinite(v):
            return
        rows.append({"kpi": kpi, "category": category, "value": round(v, 4),
                     "display_value": _fmt_kpi_value(v, unit), "unit": unit,
                     "formula": formula, "based_on": based_on, "confidence": confidence,
                     "interpretation": interpretation, "priority": priority, "dax": dax})

    def is_id_like(c):
        cl = c.lower()
        return cl == "id" or cl.endswith("_id") or cl.endswith("id") and any(h in cl for h in ("order", "case", "customer", "user", "patient", "account", "ticket", "invoice", "product"))

    # ---- volume ----
    add("Records", "Volume", len(df), "count", "COUNT of rows", "entire file", "High",
        "Total records in this extract.", 1, "Records = COUNTROWS ( Data )")

    # ---- entities / identifiers ----
    entity_cols = [c for c in types if is_id_like(c) or c.lower().endswith("number") or c.lower().endswith("code")]
    for c in entity_cols[:3]:
        distinct = int(df[c].nunique())
        add(f"Distinct {c}", "Volume", distinct, "count", f"COUNT DISTINCT {c}", c, "High",
            f"Unique {c} values — the real number of distinct entities, which can differ from the row count.",
            2, f"Distinct {c} = DISTINCTCOUNT ( Data[{c}] )")
    entity_for_value = next((c for c in entity_cols if any(h in c.lower() for h in ("customer", "patient", "client", "account", "user"))), None)

    # ---- numeric measures: totals + averages ----
    measures = [c for c, t in types.items() if t == "numeric" and not is_id_like(c)]
    def measure_rank(c):
        for r, h in enumerate(("total", "revenue", "amount", "sales", "income", "price", "cost", "quantity", "qty")):
            if h in c.lower():
                return r
        return 99
    measures_sorted = sorted(measures, key=measure_rank)
    primary_measure = measures_sorted[0] if measures_sorted else None
    for c in measures_sorted[:4]:
        s = pd.to_numeric(typed[c], errors="coerce")
        add(f"Total {c}", "Measure", s.sum(), "number", f"SUM({c})", c, "High",
            f"Headline total of {c} across all records.", 3, f"Total {c} = SUM ( Data[{c}] )")
        add(f"Average {c}", "Measure", s.mean(), "number", f"AVERAGE({c})", c, "High",
            f"Typical {c} per record — compare with the median in Analytics if the field is skewed.", 4,
            f"Average {c} = AVERAGE ( Data[{c}] )")
    if primary_measure and entity_for_value:
        s = pd.to_numeric(typed[primary_measure], errors="coerce")
        distinct_entities = max(int(df[entity_for_value].nunique()), 1)
        add(f"{primary_measure} per {entity_for_value}", "Measure", s.sum() / distinct_entities, "number",
            f"SUM({primary_measure}) / COUNT DISTINCT {entity_for_value}", f"{primary_measure}, {entity_for_value}", "Medium",
            "Value generated per distinct entity — a productivity / value-density KPI.", 5)

    # ---- derived financials: profit + margin ----
    rev_col = next((c for c in measures if any(h in c.lower() for h in ("revenue", "sales", "income"))), None)
    cost_col = next((c for c in measures if any(h in c.lower() for h in ("cost", "expense")) and c != rev_col), None)
    if rev_col and cost_col:
        rev = float(pd.to_numeric(typed[rev_col], errors="coerce").sum())
        cost = float(pd.to_numeric(typed[cost_col], errors="coerce").sum())
        if rev:
            add("Total profit (derived)", "Financial", rev - cost, "number", f"SUM({rev_col}) - SUM({cost_col})",
                f"{rev_col}, {cost_col}", "Medium", "Derived from the revenue-like and cost-like fields found in the file.", 5,
                "Total profit (derived) = [Total " + rev_col + "] - [Total " + cost_col + "]")
            add("Profit margin (derived)", "Financial", (rev - cost) / abs(rev) * 100, "%",
                f"(SUM({rev_col}) - SUM({cost_col})) / SUM({rev_col})", f"{rev_col}, {cost_col}", "Medium",
                "Share of revenue kept after the cost field — derived, so confirm the cost field's scope with Finance.", 5)

    # ---- curated ratio pairs (clicks/impressions, conversions/visits, ...) ----
    used_ratio_names = set()
    for num_hint, den_hint, label in _RATIO_PAIRS:
        num_c = next((c for c in measures if num_hint in c.lower()), None)
        den_c = next((c for c in measures if den_hint in c.lower() and c != num_c), None)
        if num_c and den_c and label not in used_ratio_names:
            den = float(pd.to_numeric(typed[den_c], errors="coerce").sum())
            num = float(pd.to_numeric(typed[num_c], errors="coerce").sum())
            if den and 0 <= num / den <= 1.2:
                used_ratio_names.add(label)
                add(label, "Rate", num / den * 100, "%", f"SUM({num_c}) / SUM({den_c})", f"{num_c}, {den_c}", "Medium",
                    "Detected from the numerator/denominator field pair in the file.", 6)

    # ---- status / outcome rates + binary yes-rates ----
    for c, t in types.items():
        if t not in ("categorical", "text"):
            continue
        std = standardise_series(df[c]).astype(str).str.strip().str.lower()
        present = std[std != "nan"]
        if present.empty:
            continue
        uniq = set(present.unique())
        if uniq and uniq <= {"yes", "no"} or uniq <= {"y", "n"} or uniq <= {"true", "false"}:
            yes_rate = float(present.isin(["yes", "y", "true"]).mean() * 100)
            add(f"'Yes' rate — {c}", "Rate", yes_rate, "%", f"share of {c} = Yes", c, "High",
                "Binary field converted to a rate.", 6)
            continue
        if any(h in c.lower() for h in ("status", "state", "outcome", "result", "stage")) and len(uniq) <= 40:
            succ = present.isin(_SUCCESS_VALUES)
            fail = present.isin(_FAILURE_VALUES)
            if succ.any():
                vals = sorted(set(present[succ].unique()))
                dax = ("Completion rate - " + c + " = DIVIDE ( CALCULATE ( COUNTROWS ( Data ), Data[" + c + "] IN { "
                       + ", ".join('"' + v.title() + '"' for v in vals) + " } ), COUNTROWS ( Data ) )")
                add(f"Completion rate — {c}", "Rate", float(succ.mean() * 100), "%",
                    f"share of {c} in {{{', '.join(vals)}}}", c, "Medium",
                    "Outcome vocabulary detected in the status field (closed / resolved / completed / paid / delivered…). Confirm the business's own definition before publishing.", 6, dax)
            if fail.any():
                add(f"Failure / cancellation rate — {c}", "Rate", float(fail.mean() * 100), "%",
                    f"share of {c} in failure vocabulary", c, "Medium",
                    "Cancelled / failed / rejected / denied outcomes detected in the status field.", 6)

    # ---- date-pair durations (created -> closed etc.) + throughput ----
    date_cols = [c for c, t in types.items() if t == "date"]
    _pairs = [("creat", "clos"), ("creat", "complet"), ("creat", "resolv"), ("start", "end"),
              ("open", "clos"), ("admis", "discharg"), ("order", "ship"), ("request", "resolv")]
    paired_ends = set()
    for s_tok, e_tok in _pairs:
        s_col = next((c for c in date_cols if s_tok in c.lower()), None)
        e_col = next((c for c in date_cols if e_tok in c.lower() and c != s_col and c not in paired_ends), None)
        if s_col and e_col:
            paired_ends.add(e_col)
            sv = pd.to_datetime(typed[s_col], errors="coerce")
            ev = pd.to_datetime(typed[e_col], errors="coerce")
            dur = (ev - sv).dt.total_seconds() / 86400
            valid = dur[dur >= 0].dropna()
            if len(valid) >= 10:
                add(f"Average cycle time — {s_col} → {e_col}", "Operational time", valid.mean(), "days",
                    f"AVERAGE({e_col} - {s_col}) over valid pairs", f"{s_col}, {e_col}", "Medium",
                    f"Computed on {len(valid):,} records where the end date is not before the start date; impossible pairs are excluded and flagged in Issues.",
                    7, f"Average cycle time - {s_col} to {e_col} = AVERAGEX ( FILTER ( Data, Data[{e_col}] >= Data[{s_col}] ), DATEDIFF ( Data[{s_col}], Data[{e_col}], DAY ) )")
                add(f"Median cycle time — {s_col} → {e_col}", "Operational time", valid.median(), "days",
                    f"MEDIAN({e_col} - {s_col}) over valid pairs", f"{s_col}, {e_col}", "Medium",
                    "Median cycle time resists the skew that long-running cases add to the average.", 7)
                add(f"Completed within 7 days — {s_col} → {e_col}", "Operational time", float((valid <= 7).mean() * 100), "%",
                    f"share of valid pairs with {e_col} - {s_col} <= 7 days", f"{s_col}, {e_col}", "Medium",
                    "An SLA-style speed KPI derived from the same date pair.", 7)
            break
    if date_cols:
        primary_date = next((c for c in date_cols if "creat" in c.lower()), date_cols[0])
        d = pd.to_datetime(typed[primary_date], errors="coerce").dropna()
        if len(d):
            active_days = max(int(d.dt.normalize().nunique()), 1)
            add("Records per active day", "Volume", len(d) / active_days, "number",
                f"COUNT / distinct days in {primary_date}", primary_date, "High",
                "Throughput on days that actually have records (calendar gaps excluded).", 8)
            monthly = d.dt.to_period("M").value_counts().sort_index()
            if primary_measure:
                ts = pd.DataFrame({"m": pd.to_datetime(typed[primary_date], errors="coerce").dt.to_period("M"),
                                   "v": pd.to_numeric(typed[primary_measure], errors="coerce")}).dropna().groupby("m")["v"].sum().sort_index()
            else:
                ts = monthly
            if len(ts) >= 2 and float(ts.iloc[-2]) != 0:
                growth = (float(ts.iloc[-1]) - float(ts.iloc[-2])) / abs(float(ts.iloc[-2])) * 100
                label_measure = primary_measure if primary_measure else "Records"
                add(f"Latest month vs previous — {label_measure}", "Trend", growth, "%",
                    "last monthly total vs the month before", f"{primary_date}" + (f", {primary_measure}" if primary_measure else ""),
                    "Medium", "Month-on-month movement. The latest month may be partial — check the date range before acting on it.", 8)

    # ---- leader / concentration on the primary group ----
    group_col = pick_group(types)
    if group_col and primary_measure:
        std = standardise_series(df[group_col])
        agg = pd.DataFrame({"g": std, "v": pd.to_numeric(typed[primary_measure], errors="coerce")}).dropna(subset=["g"]).groupby("g")["v"].sum().sort_values(ascending=False)
        if len(agg) and agg.sum():
            leader = str(agg.index[0])
            add(f"Leader share — {leader} ({group_col})", "Concentration", float(agg.iloc[0] / agg.sum() * 100), "%",
                f"SUM({primary_measure}) for top {group_col} / total", f"{group_col}, {primary_measure}", "High",
                "Grouped on standardised categories, so case variants do not split a leader.", 9)

    out = pd.DataFrame(rows)
    if len(out):
        out = out.sort_values(["priority", "kpi"]).drop_duplicates(subset=["kpi"]).head(20).reset_index(drop=True)
    return out


def build_powerbi_dax(kpis: pd.DataFrame, table_name: str = "Data") -> str:
    """DAX measures for the auto-detected KPIs that translate cleanly.
    Trend/concentration KPIs are included as comments — they need the model's
    calendar table, and pretending otherwise would produce broken measures."""
    lines = ["-- IntegrityIQ — auto-generated DAX measures",
             f"-- Import the CSV as a table named '{table_name}', then create these measures.",
             "-- Measures marked [check] use detected outcome vocabulary: confirm the business definition first.", ""]
    if kpis is None or not len(kpis):
        lines.append("-- No KPIs were detected.")
        return "\n".join(lines)
    for _, k in kpis.iterrows():
        dax = str(k.get("dax", "") or "")
        if dax:
            flag = " [check]" if k.get("confidence") == "Medium" and "Completion rate" in str(k.get("kpi", "")) else ""
            lines.append(f"-- {k['kpi']}  (detected value: {k['display_value']}){flag}")
            lines.append(dax)
            lines.append("")
        else:
            lines.append(f"-- {k['kpi']}  (detected value: {k['display_value']}) — recreate in Power BI with a calendar table / time intelligence; no direct DAX emitted.")
    return "\n".join(lines)


def compare_with_baseline(base_df: pd.DataFrame, base_res: dict, cur_df: pd.DataFrame, cur_res: dict) -> dict:
    """Drift comparison vs a baseline snapshot (e.g. last month's extract).
    Returns schema changes, headline deltas and per-numeric-column distribution shift.
    All numbers computed from the two profiled frames — nothing estimated."""
    base_types, cur_types = base_res["types"], cur_res["types"]
    base_cols, cur_cols = set(base_types), set(cur_types)
    schema_rows = []
    for c in sorted(cur_cols - base_cols):
        schema_rows.append({"column": c, "change": "ADDED in current", "baseline_type": "—", "current_type": cur_types[c]})
    for c in sorted(base_cols - cur_cols):
        schema_rows.append({"column": c, "change": "REMOVED since baseline", "baseline_type": base_types[c], "current_type": "—"})
    for c in sorted(base_cols & cur_cols):
        if base_types[c] != cur_types[c]:
            schema_rows.append({"column": c, "change": "TYPE CHANGED", "baseline_type": base_types[c], "current_type": cur_types[c]})
    shift_rows = []
    for c in sorted(base_cols & cur_cols):
        if base_types[c] == "numeric" and cur_types[c] == "numeric":
            b = pd.to_numeric(base_res["typed"][c], errors="coerce")
            u = pd.to_numeric(cur_res["typed"][c], errors="coerce")
            b_mean, u_mean = float(b.mean()), float(u.mean())
            shift_rows.append({
                "column": c,
                "baseline_mean": round(b_mean, 2), "current_mean": round(u_mean, 2),
                "mean_change_pct": round((u_mean - b_mean) / abs(b_mean) * 100, 1) if b_mean else 0.0,
                "baseline_missing_pct": round(float(base_df[c].isna().mean() * 100), 2),
                "current_missing_pct": round(float(cur_df[c].isna().mean() * 100), 2),
            })
    return {
        "schema_changes": pd.DataFrame(schema_rows) if schema_rows else pd.DataFrame(columns=["column", "change", "baseline_type", "current_type"]),
        "distribution_shift": pd.DataFrame(shift_rows) if shift_rows else pd.DataFrame(),
        "summary": {
            "baseline_rows": int(len(base_df)), "current_rows": int(len(cur_df)),
            "row_change": int(len(cur_df) - len(base_df)),
            "baseline_score": base_res["sc"]["overall"], "current_score": cur_res["sc"]["overall"],
            "score_change": round(cur_res["sc"]["overall"] - base_res["sc"]["overall"], 2),
            "baseline_issues": int(len(base_res["issues"])), "current_issues": int(len(cur_res["issues"])),
        },
    }


def final_gate(sc: dict, issues: pd.DataFrame) -> str:
    """Business gate rule: the numeric score matters, BUT a single Critical issue
    (e.g. a negative price) blocks publishing regardless of the average score.
    This is how real quality gates work — averages hide financial errors."""
    if issues is not None and len(issues):
        if (issues["severity"] == "Critical").any():
            return "FAIL — blocked by Critical issue(s)"
        if (issues["severity"] == "High").sum() >= 10:
            return "WARNING — many High issues"
    return sc["gate"]


# --------------------------------------------------------------------------
# 5. MISSING ANALYSIS — separate ROW-wise and COLUMN-wise views
# --------------------------------------------------------------------------
def missing_by_column(df: pd.DataFrame) -> pd.DataFrame:
    out = []
    for c in df.columns:
        m = int(df[c].isna().sum())
        out.append({"column": c, "missing_count": m,
                    "missing_pct": round(m / max(len(df), 1) * 100, 2),
                    "present_count": int(len(df) - m),
                    "action": "Download column file below to fix only this column" if m else "OK — no missing"})
    return pd.DataFrame(out).sort_values("missing_pct", ascending=False)


def missing_by_row(df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    miss_counts = df.isna().sum(axis=1)
    for idx in df.index[miss_counts > 0]:
        rows.append({"row_index": int(idx),
                     "missing_count": int(miss_counts.loc[idx]),
                     "missing_columns": ", ".join(df.columns[df.loc[idx].isna()].tolist()),
                     "completeness_pct": round(100 - miss_counts.loc[idx] / max(len(df.columns), 1) * 100, 1)})
    return pd.DataFrame(rows) if rows else pd.DataFrame(columns=["row_index", "missing_count", "missing_columns", "completeness_pct"])


# --------------------------------------------------------------------------
# 6. APPLY FIXES — automation with audit log
# --------------------------------------------------------------------------
def apply_fixes(df: pd.DataFrame, typed: pd.DataFrame, types: dict, issues: pd.DataFrame, only_safe=True):
    """
    Returns (cleaned_df, audit_log_df).
    only_safe=True: applies only low-risk fixes (trim, standardise case, median-fill numeric missing,
    clamp is NOT auto-applied, future dates are NOT auto-changed — those need human confirmation).
    """
    cleaned = df.copy()
    # pandas >= 3 string dtype rejects float fix values; object columns
    # hold the mixed raw/fixed values this frame has always carried.
    for _c in cleaned.columns:
        if pd.api.types.is_string_dtype(cleaned[_c]):
            cleaned[_c] = cleaned[_c].astype(object)
    audit = []
    safe_types = {"Missing value", "Inconsistent format (whitespace)", "Inconsistent category (case variant)", "Invalid email format"}
    for _, iss in issues.iterrows():
        if only_safe and iss["issue_type"] not in safe_types:
            continue
        col, idx = iss["column"], iss["row_index"]
        if col == "(entire row)" or col not in cleaned.columns:
            continue
        if iss["suggested_value"] == "":
            continue
        old = cleaned.loc[idx, col]
        new = iss["suggested_value"]
        # numeric columns: store as number
        if types.get(col) == "numeric":
            try: new = float(new)
            except Exception: pass
        cleaned.loc[idx, col] = new
        audit.append({"row_index": idx, "column": col, "issue_type": iss["issue_type"],
                      "old_value": old, "new_value": new, "reason": iss["reason"]})
    # duplicates: drop exact duplicates (safe, logged)
    before = len(cleaned)
    cleaned = cleaned.drop_duplicates()
    if len(cleaned) < before:
        audit.append({"row_index": "-", "column": "(entire row)", "issue_type": "Duplicate row",
                      "old_value": f"{before - len(cleaned)} duplicate rows", "new_value": "removed",
                      "reason": "Exact duplicates removed, first occurrence kept."})
    return cleaned.reset_index(drop=True), pd.DataFrame(audit)


# --------------------------------------------------------------------------
# 7. MYSQL 8.0 — the same checks as real SQL (this is the interview part)
# --------------------------------------------------------------------------
def quote_ident(name) -> str:
    """MySQL identifier quoting: wrap in backticks, double embedded ones.
    A hostile header like  x"; DROP TABLE t; --  stays one inert identifier."""
    return "`" + str(name).replace("`", "``") + "`"


def quote_literal(value) -> str:
    """MySQL string literal: single-quoted, quotes/backslashes escaped."""
    text = str(value).replace("\\", "\\\\").replace("'", "''")
    return "'" + text + "'"


def mysql_create_and_checks(table: str, types: dict) -> str:
    """Generate MySQL DDL + validation queries. Backticks, ENGINE=InnoDB — pure MySQL."""
    col_sql = []
    type_map = {"numeric": "DECIMAL(18,2)", "date": "DATE", "email": "VARCHAR(255)", "categorical": "VARCHAR(100)", "text": "VARCHAR(500)"}
    for c, t in types.items():
        col_sql.append(f"  {quote_ident(c)} {type_map.get(t, 'VARCHAR(500)')}")
    ddl = f"CREATE TABLE {quote_ident(table)} (\n  `row_id` INT AUTO_INCREMENT PRIMARY KEY,\n" + ",\n".join(col_sql) + "\n) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;"

    checks = [ddl, "\n-- ===== DATA QUALITY CHECKS (MySQL) ====="]
    for c, t in types.items():
        safe = quote_ident(c)
        checks.append(f"-- Missing in {c}:\nSELECT COUNT(*) AS {quote_ident('missing_' + str(c))} FROM {quote_ident(table)} WHERE {safe} IS NULL OR TRIM({safe}) = '';")
        if t == "numeric" and any(h in c.lower() for h in POSITIVE_HINTS):
            checks.append(f"-- Invalid negatives in {c}:\nSELECT * FROM {quote_ident(table)} WHERE {safe} < 0;")
    checks.append(f"-- Duplicate rows:\nSELECT *, COUNT(*) AS cnt FROM {quote_ident(table)} GROUP BY {', '.join(quote_ident(c) for c in types)} HAVING cnt > 1;")
    checks.append("-- Completeness scorecard:\nSELECT COUNT(*) AS total_rows FROM " + quote_ident(table) + "; -- extend per column with SUM(CASE WHEN col IS NULL THEN 1 ELSE 0 END)")
    return "\n\n".join(checks)


def mysql_fix_suggestions(issues: pd.DataFrame, table: str) -> str:
    """One UPDATE template per issue type — shows the fix IN MySQL, not just Python."""
    if issues.empty:
        return "-- No issues: no UPDATEs needed."
    lines = ["-- ===== SUGGESTED FIXES IN MySQL (review before running) =====",
             "-- Pattern: UPDATE table SET col = <suggested> WHERE row_id = <row> AND col <=> <current>;"]
    for itype, group in issues.groupby("issue_type"):
        ex = group.iloc[0]
        lines.append(f"\n-- {itype} in {quote_ident(ex['column'])} ({len(group)} rows) — e.g. row {ex['row_index']}: "
                     f"{quote_literal(ex['current_value'])} -> {quote_literal(ex['suggested_value'])}\n"
                     f"-- Reason: {ex['reason']}")
        if ex["column"] != "(entire row)" and ex["suggested_value"]:
            lines.append(f"UPDATE {quote_ident(table)} SET {quote_ident(ex['column'])} = {quote_literal(ex['suggested_value'])} WHERE {quote_ident(ex['column'])} = {quote_literal(ex['current_value'])}; -- review row-by-row in app first")
    return "\n".join(lines)


# --------------------------------------------------------------------------
if __name__ == "__main__":
    # Self-test on a tiny messy frame
    demo = pd.DataFrame({
        "customer": ["Rahim", "Karim ", None, "Rahim"],
        "city": ["Dhaka", "dhaka", "DHAKA", "Dhaka"],
        "amount": [1000, -500, None, 1000],
        "order_date": ["2024-01-05", "2027-01-01", "not-a-date", "2024-01-05"],
        "email": ["a@b.com", "BAD", "c@d.com", "a@b.com"],
    })
    prof = profile_dataframe(demo)
    sc = scorecard(demo, prof["typed"], prof["types"])
    iss = detect_issues(demo, prof["typed"], prof["types"])
    print("Types:", prof["types"]); print("Scorecard:", sc); print(f"Issues found: {len(iss)}")
    print(iss[["row_index", "column", "issue_type", "severity", "current_value", "suggested_value"]].to_string())
    print("\nMissing by column:\n", missing_by_column(demo).to_string())
    print("\nMissing by row:\n", missing_by_row(demo).to_string())
    assert len(iss) >= 5, "self-test: expected issues"
    print("\nSELF-TEST PASSED")

"""
IntegrityIQ v8.0 Phase 4 — multi-table relational checks
==========================================================
A bundle of up to five tables with declared relationships, checked the way a
warehouse load would be checked before anyone trusts a join:

1. Primary-key uniqueness (declared, or the table's own id-like column).
2. Foreign-key orphans with LEFT JOIN semantics — child rows whose key has
   no parent. Composite keys are first-class. A NULL foreign key is counted
   separately and is NOT an orphan (SQL: a NULL FK joins to nothing, but it
   is a completeness question, not a referential-integrity violation).
3. Dimension fan-out — duplicate parent keys multiply child rows on join;
   the check reports affected child rows, extra joined rows and the exact
   multiplication factor, so nobody discovers it as inflated revenue later.
4. Cross-table aggregate reconciliation — header total vs the sum of its
   line totals, with tolerance; orphan lines are counted, not hidden.

Every check returns a structured result plus a MySQL 8.0 twin query (quoted
identifiers) that reproduces the same check in the database. Keys are
compared as trimmed strings (1, 1.0 and "1" are the same key; "001" keeps its
leading zeros because it was never a number).
"""

from collections import Counter
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

MAX_TABLES = 5
EXAMPLE_CAP = 10


# --------------------------------------------------------------------------
# Bundle + relationship declarations
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Relationship:
    """child_table.child_columns -> parent_table.parent_columns (composite ok)."""
    child_table: str
    child_columns: tuple
    parent_table: str
    parent_columns: tuple
    name: str = ""

    def label(self) -> str:
        return self.name or (
            f"{self.child_table}.({', '.join(self.child_columns)}) -> "
            f"{self.parent_table}.({', '.join(self.parent_columns)})")


def validate_bundle(tables: dict) -> dict:
    """Normalise + guard a {name: DataFrame} bundle (max 5 tables)."""
    if not tables:
        raise ValueError("No tables in the bundle — load at least two tables "
                         "(a child and its parent) to run relational checks.")
    if len(tables) > MAX_TABLES:
        raise ValueError(f"Bundle holds {len(tables)} tables; the limit is "
                         f"{MAX_TABLES} per bundle. Split the check into two bundles.")
    out = {}
    for name, frame in tables.items():
        if not isinstance(frame, pd.DataFrame):
            raise ValueError(f"Table '{name}' is not a table of rows/columns.")
        out[str(name)] = frame
    return out


def _require_columns(tables, table, columns):
    if table not in tables:
        raise ValueError(f"Table '{table}' is not in the bundle "
                         f"(have: {', '.join(tables)}).")
    missing = [c for c in columns if c not in tables[table].columns]
    if missing:
        raise ValueError(f"Table '{table}' has no column(s): {', '.join(missing)} "
                         f"(has: {', '.join(map(str, tables[table].columns))}).")


# --------------------------------------------------------------------------
# Key handling
# --------------------------------------------------------------------------
def _key_value(v):
    """One key component as a comparable string, or None for null/blank."""
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(v, (float, np.floating)) and float(v).is_integer():
        return str(int(v))
    s = str(v).strip()
    if s == "" or s.lower() in ("nan", "none", "null"):
        return None
    return s


def key_tuples(df: pd.DataFrame, columns) -> list:
    """Row keys as tuples; a row with any null component keys to None."""
    cols = [df[c].tolist() for c in columns]
    keys = []
    for row in zip(*cols):
        parts = tuple(_key_value(v) for v in row)
        keys.append(None if any(p is None for p in parts) else parts)
    return keys


def _examples(keys, cap=EXAMPLE_CAP):
    seen, out = set(), []
    for k in keys:
        if k is not None and k not in seen:
            seen.add(k)
            out.append(" | ".join(k))
            if len(out) >= cap:
                break
    return out


def quote_ident(name) -> str:
    """MySQL backtick quoting; embedded backticks are doubled."""
    return "`" + str(name).replace("`", "``") + "`"


def _join_condition(child_alias, child_cols, parent_alias, parent_cols):
    return " AND ".join(
        f"{child_alias}.{quote_ident(c)} = {parent_alias}.{quote_ident(p)}"
        for c, p in zip(child_cols, parent_cols))


def _result(check_id, check_type, name, status, failed, checked, detail,
            sql, examples=None, null_fk=0, extra=None):
    rate = round(failed / checked * 100, 2) if checked else 0.0
    return {
        "check_id": check_id, "check_type": check_type, "name": name,
        "status": status, "failed_count": int(failed),
        "checked_count": int(checked), "rate_pct": rate,
        "null_fk_count": int(null_fk), "examples": examples or [],
        "detail": detail, "sql": sql, **(extra or {}),
    }


# --------------------------------------------------------------------------
# 1. Primary-key uniqueness
# --------------------------------------------------------------------------
def guess_pk_column(table_name: str, df: pd.DataFrame):
    """The table's own identifier: `id`, `<singular>_id`, else first *_id.

    Foreign keys (customer_id on orders) also end in _id, so the table's own
    name wins; declared keys always override this guess.
    """
    cols = [str(c) for c in df.columns]
    if "id" in cols:
        return "id"
    singular = str(table_name).lower().rstrip("s")
    for c in cols:
        if c.lower() == f"{singular}_id":
            return c
    for c in cols:
        if c.lower().endswith("_id"):
            return c
    return None


def check_primary_key(tables, table, columns=None, check_id="REL-PK"):
    tables = validate_bundle(tables)
    if columns is None:
        guess = guess_pk_column(table, tables[table]) if table in tables else None
        if guess is None:
            raise ValueError(f"No id-like column found on '{table}' — declare "
                             "the primary-key column(s) explicitly.")
        columns = (guess,)
    columns = tuple(columns)
    _require_columns(tables, table, columns)
    keys = key_tuples(tables[table], columns)
    null_keys = sum(1 for k in keys if k is None)
    counts = Counter(k for k in keys if k is not None)
    dup_values = {k: n for k, n in counts.items() if n > 1}
    excess = sum(n - 1 for n in dup_values.values())
    failed = excess + null_keys
    col_sql = ", ".join(quote_ident(c) for c in columns)
    sql = (f"-- Primary-key uniqueness: {table}({', '.join(columns)})\n"
           f"SELECT {col_sql}, COUNT(*) AS row_count\n"
           f"FROM {quote_ident(table)}\n"
           f"GROUP BY {col_sql}\n"
           f"HAVING COUNT(*) > 1;\n"
           f"-- plus NULL keys (a primary key may not be NULL):\n"
           f"SELECT COUNT(*) AS null_key_rows FROM {quote_ident(table)} "
           f"WHERE {' OR '.join(quote_ident(c) + ' IS NULL' for c in columns)};")
    status = "pass" if failed == 0 else "fail"
    detail = (f"{len(keys):,} rows, {len(counts):,} distinct keys, "
              f"{len(dup_values)} duplicated key value(s) "
              f"({excess} excess row(s)), {null_keys} NULL key row(s).")
    return _result(check_id, "primary_key",
                   f"PK unique: {table}({', '.join(columns)})", status,
                   failed, len(keys), detail, sql,
                   examples=_examples(sorted(dup_values)),
                   extra={"duplicated_values": len(dup_values),
                          "excess_rows": int(excess),
                          "null_key_rows": int(null_keys)})


# --------------------------------------------------------------------------
# 2. Foreign-key orphans (LEFT JOIN semantics) + 3. fan-out
# --------------------------------------------------------------------------
def check_foreign_key(tables, rel: Relationship, check_id="REL-FK"):
    tables = validate_bundle(tables)
    _require_columns(tables, rel.child_table, rel.child_columns)
    _require_columns(tables, rel.parent_table, rel.parent_columns)
    if len(rel.child_columns) != len(rel.parent_columns):
        raise ValueError("Child and parent key must have the same number of "
                         f"columns ({len(rel.child_columns)} vs "
                         f"{len(rel.parent_columns)}).")
    child_keys = key_tuples(tables[rel.child_table], rel.child_columns)
    parent_keys = key_tuples(tables[rel.parent_table], rel.parent_columns)
    parent_set = {k for k in parent_keys if k is not None}
    null_fk = sum(1 for k in child_keys if k is None)
    orphans = [k for k in child_keys if k is not None and k not in parent_set]
    checked = len(child_keys) - null_fk
    cond = _join_condition("c", rel.child_columns, "p", rel.parent_columns)
    child_cols_sql = ", ".join(f"c.{quote_ident(c)}" for c in rel.child_columns)
    not_null = " AND ".join(f"c.{quote_ident(c)} IS NOT NULL"
                             for c in rel.child_columns)
    sql = (f"-- FK orphans (LEFT JOIN semantics): {rel.label()}\n"
           f"-- NULL foreign keys are excluded here and counted separately.\n"
           f"SELECT {child_cols_sql}, COUNT(*) AS orphan_rows\n"
           f"FROM {quote_ident(rel.child_table)} AS c\n"
           f"LEFT JOIN {quote_ident(rel.parent_table)} AS p ON {cond}\n"
           f"WHERE {not_null}\n"
           f"  AND p.{quote_ident(rel.parent_columns[0])} IS NULL\n"
           f"GROUP BY {child_cols_sql};")
    status = "pass" if not orphans else "fail"
    detail = (f"{len(orphans):,} orphan row(s) of {checked:,} non-NULL "
              f"foreign keys; {null_fk:,} NULL FK row(s) counted separately "
              f"(not orphans); {len(set(orphans))} distinct orphan key(s).")
    return _result(check_id, "foreign_key", f"FK orphans: {rel.label()}",
                   status, len(orphans), checked, detail, sql,
                   examples=_examples(orphans), null_fk=null_fk,
                   extra={"distinct_orphan_keys": len(set(orphans))})


def check_fanout(tables, rel: Relationship, check_id="REL-FANOUT"):
    """Duplicate parent keys multiply child rows on join — measure it."""
    tables = validate_bundle(tables)
    _require_columns(tables, rel.child_table, rel.child_columns)
    _require_columns(tables, rel.parent_table, rel.parent_columns)
    child_keys = key_tuples(tables[rel.child_table], rel.child_columns)
    parent_counts = Counter(k for k in
                            key_tuples(tables[rel.parent_table],
                                       rel.parent_columns) if k is not None)
    dup_parent = {k: n for k, n in parent_counts.items() if n > 1}
    affected = extra = 0
    for k in child_keys:
        if k is not None and k in dup_parent:
            affected += 1
            extra += dup_parent[k] - 1
    joined = len(child_keys) + extra
    factor = round(joined / len(child_keys), 4) if child_keys else 1.0
    cond = _join_condition("c", rel.child_columns, "p", rel.parent_columns)
    sql = (f"-- Fan-out: duplicate parent keys multiply child rows on join\n"
           f"-- {rel.label()}\n"
           f"SELECT COUNT(*) AS child_rows,\n"
           f"       (SELECT COUNT(*) FROM {quote_ident(rel.child_table)} AS c\n"
           f"        LEFT JOIN {quote_ident(rel.parent_table)} AS p ON {cond}\n"
           f"       ) AS joined_rows\n"
           f"FROM {quote_ident(rel.child_table)};")
    status = "pass" if extra == 0 else "warning"
    detail = (f"{len(dup_parent)} duplicated parent key(s); {affected:,} "
              f"child row(s) match them, so a LEFT JOIN returns "
              f"{joined:,} rows from {len(child_keys):,} child rows "
              f"(multiplication factor {factor}). Revenue summed after this "
              f"join would be inflated by the duplicated matches.")
    return _result(check_id, "fanout", f"Fan-out: {rel.label()}", status,
                   affected, len(child_keys), detail, sql,
                   examples=_examples(sorted(dup_parent)),
                   extra={"duplicated_parent_keys": len(dup_parent),
                          "extra_joined_rows": int(extra),
                          "joined_rows": int(joined),
                          "multiplication_factor": factor})


# --------------------------------------------------------------------------
# 4. Cross-table aggregate reconciliation (header vs lines)
# --------------------------------------------------------------------------
def check_aggregate_reconciliation(tables, header_table, header_key,
                                   header_total, line_table, line_fk,
                                   line_total, tolerance=0.01,
                                   check_id="REL-RECON"):
    tables = validate_bundle(tables)
    _require_columns(tables, header_table, (header_key, header_total))
    _require_columns(tables, line_table, (line_fk, line_total))
    headers = tables[header_table]
    lines = tables[line_table]
    h_keys = key_tuples(headers, (header_key,))
    h_totals = pd.to_numeric(headers[header_total], errors="coerce").tolist()
    l_keys = key_tuples(lines, (line_fk,))
    l_totals = pd.to_numeric(lines[line_total], errors="coerce").tolist()
    line_sums, orphan_lines = Counter(), 0
    header_set = {k for k in h_keys if k is not None}
    for k, v in zip(l_keys, l_totals):
        if k is None or k not in header_set:
            orphan_lines += 1
        elif pd.notna(v):
            line_sums[k] += float(v)
    mismatches = []
    for k, total in zip(h_keys, h_totals):
        if k is None or pd.isna(total):
            continue
        calc = round(line_sums.get(k, 0.0), 2)
        if abs(float(total) - calc) > tolerance:
            mismatches.append((k, round(float(total), 2), calc,
                               round(float(total) - calc, 2)))
    checked = sum(1 for k, t in zip(h_keys, h_totals)
                  if k is not None and pd.notna(t))
    sql = (f"-- Header vs lines reconciliation (tolerance {tolerance})\n"
           f"SELECT h.{quote_ident(header_key)}, "
           f"h.{quote_ident(header_total)} AS header_total,\n"
           f"       COALESCE(SUM(l.{quote_ident(line_total)}), 0) AS lines_total,\n"
           f"       h.{quote_ident(header_total)} - "
           f"COALESCE(SUM(l.{quote_ident(line_total)}), 0) AS difference\n"
           f"FROM {quote_ident(header_table)} AS h\n"
           f"LEFT JOIN {quote_ident(line_table)} AS l\n"
           f"  ON l.{quote_ident(line_fk)} = h.{quote_ident(header_key)}\n"
           f"GROUP BY h.{quote_ident(header_key)}, "
           f"h.{quote_ident(header_total)}\n"
           f"HAVING ABS(difference) > {tolerance};")
    status = "pass" if not mismatches else "fail"
    detail = (f"{len(mismatches)} of {checked:,} headers disagree with the "
              f"sum of their lines (tolerance {tolerance}); "
              f"{orphan_lines} line(s) belong to no header and are excluded "
              f"from every header sum.")
    return _result(check_id, "aggregate_reconciliation",
                   f"Header = sum(lines): {header_table}.{header_total} vs "
                   f"{line_table}.{line_total}", status,
                   len(mismatches), checked, detail, sql,
                   examples=[f"{' | '.join(k)}: header {h:,.2f} vs lines "
                             f"{c:,.2f} (diff {d:+,.2f})"
                             for k, h, c, d in mismatches[:EXAMPLE_CAP]],
                   extra={"orphan_lines": int(orphan_lines),
                          "tolerance": tolerance})


# --------------------------------------------------------------------------
# Runner + SQL pack
# --------------------------------------------------------------------------
def run_bundle_checks(tables, relationships=(), pk_specs=None,
                      reconciliation=None) -> list:
    """All checks for a bundle. pk_specs: {table: columns or None}."""
    tables = validate_bundle(tables)
    results = []
    if pk_specs is None:
        pk_specs = {name: None for name in tables}
    for i, (table, cols) in enumerate(pk_specs.items(), 1):
        results.append(check_primary_key(tables, table, cols,
                                         check_id=f"REL-PK-{i}"))
    for i, rel in enumerate(relationships, 1):
        results.append(check_foreign_key(tables, rel, check_id=f"REL-FK-{i}"))
        results.append(check_fanout(tables, rel, check_id=f"REL-FANOUT-{i}"))
    if reconciliation:
        results.append(check_aggregate_reconciliation(
            tables, check_id="REL-RECON-1", **reconciliation))
    return results


def results_frame(results) -> pd.DataFrame:
    cols = ["check_id", "check_type", "name", "status", "failed_count",
            "checked_count", "rate_pct", "null_fk_count", "detail"]
    return pd.DataFrame([{c: r.get(c) for c in cols} for r in results],
                        columns=cols)


def build_sql_pack(results, bundle_name="multi-table bundle") -> str:
    lines = [f"-- IntegrityIQ multi-table checks (MySQL 8.0) — {bundle_name}",
             "-- Each query reproduces one check in the database.",
             "-- NULL foreign keys are not orphans; they are counted separately.",
             ""]
    for r in results:
        lines.append(f"-- [{r['check_id']}] {r['name']} — {r['status'].upper()}"
                     f" ({r['failed_count']} failed of {r['checked_count']} checked)")
        lines.append(r["sql"])
        lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Deterministic demo bundle with planted defects (ground truth documented)
# --------------------------------------------------------------------------
DEMO_GROUND_TRUTH = {
    "tables": {"customers": 50, "products": 21, "orders": 100,
               "order_items": 202},
    # products: P005 appears twice -> 1 duplicated value, 1 excess row
    "pk_products_failed": 1,
    # orders 1-4 reference CUST-901..904 (absent); orders 5-7 NULL customer
    "fk_orders_customer_orphans": 4,
    "fk_orders_customer_null": 3,
    # composite (customer_id, region): the 4 unknown customers + orders 8-9
    # whose region disagrees with their customer's region
    "fk_orders_customer_region_orphans": 6,
    # 5 lines reference PX-901..905; 2 lines belong to ORD-901/902
    "fk_items_product_orphans": 5,
    "fk_items_order_orphans": 2,
    # P005 is on exactly 10 lines and duplicated in products:
    # LEFT JOIN items->products returns 202 + 10 = 212 rows, factor 212/202
    "fanout_items_product_affected": 10,
    "fanout_items_product_extra": 10,
    "fanout_items_product_joined": 212,
    "fanout_items_product_factor": round(212 / 202, 4),
    # 6 headers carry +250.00 over the sum of their lines
    "recon_mismatches": 6,
    "recon_orphan_lines": 2,
}

_REGIONS = ["Dhaka", "Chattogram", "Khulna", "Rajshahi", "Sylhet", "Barishal"]


def demo_bundle() -> dict:
    """Synthetic retail bundle, seed-fixed by construction (no RNG drift).

    Returns {tables, relationships, pk_specs, reconciliation, ground_truth}.
    Every defect count in DEMO_GROUND_TRUTH is planted deliberately and
    asserted exactly by test_phase4.py.
    """
    customers = pd.DataFrame({
        "customer_id": [f"CUST-{i:03d}" for i in range(1, 51)],
        "customer_name": [f"Customer {i:03d}" for i in range(1, 51)],
        "region": [_REGIONS[(i - 1) % len(_REGIONS)] for i in range(1, 51)],
    })
    products = pd.DataFrame({
        "product_id": [f"P{i:03d}" for i in range(1, 21)] + ["P005"],
        "product_name": [f"Product {i:03d}" for i in range(1, 21)]
                        + ["Product 005 (duplicate master row)"],
        "category": [["Grocery", "Electronics", "Beauty & Care",
                      "Household"][(i - 1) % 4] for i in range(1, 21)]
                    + ["Grocery"],
        "unit_price": [100.0 + 25 * i for i in range(1, 21)] + [225.0],
    })
    price = {f"P{i:03d}": 100.0 + 25 * i for i in range(1, 21)}

    items = []
    for order_no in range(1, 101):
        for line_no in (1, 2):
            idx = (order_no - 1) * 2 + (line_no - 1)   # 0..199
            pid = f"P{(idx * 7) % 20 + 1:03d}"          # each product x10
            qty = idx % 3 + 1
            items.append({
                "order_id": f"ORD-{order_no:03d}", "line_no": line_no,
                "product_id": pid, "quantity": qty,
                "line_total": round(price[pid] * qty, 2),
            })
    # 5 orphan product references (lines chosen off P005 so its count stays 10)
    planted = 0
    for row in items:
        if planted < 5 and row["product_id"] != "P005":
            row["product_id"] = f"PX-{901 + planted}"
            planted += 1
    # 2 lines belonging to no order
    items.append({"order_id": "ORD-901", "line_no": 1, "product_id": "P001",
                  "quantity": 1, "line_total": 111.0})
    items.append({"order_id": "ORD-902", "line_no": 1, "product_id": "P002",
                  "quantity": 1, "line_total": 222.0})
    order_items = pd.DataFrame(items)

    line_sums = (order_items[~order_items["order_id"].isin(["ORD-901", "ORD-902"])]
                 .groupby("order_id")["line_total"].sum())
    orders = []
    for order_no in range(1, 101):
        cust_no = (order_no - 1) % 50 + 1
        customer_id = f"CUST-{cust_no:03d}"
        region = _REGIONS[(cust_no - 1) % len(_REGIONS)]
        if order_no <= 4:
            customer_id = f"CUST-{900 + order_no}"       # orphan customers
        elif order_no <= 7:
            customer_id = None                            # NULL foreign key
        elif order_no in (8, 9):
            region = "Sylhet" if region != "Sylhet" else "Dhaka"  # composite break
        total = round(float(line_sums[f"ORD-{order_no:03d}"]), 2)
        if order_no % 17 == 0:                            # 17,34,51,68,85 + 100
            total = round(total + 250.0, 2)
        if order_no == 100:
            total = round(total + 250.0, 2)
        orders.append({
            "order_id": f"ORD-{order_no:03d}", "customer_id": customer_id,
            "region": region,
            "order_date": f"2026-{(order_no - 1) % 12 + 1:02d}-15",
            "order_total": total,
        })
    orders = pd.DataFrame(orders)

    tables = {"customers": customers, "products": products,
              "orders": orders, "order_items": order_items}
    relationships = [
        Relationship("orders", ("customer_id",), "customers", ("customer_id",)),
        Relationship("orders", ("customer_id", "region"),
                     "customers", ("customer_id", "region"),
                     name="orders.(customer_id, region) -> customers.(customer_id, region) [composite]"),
        Relationship("order_items", ("order_id",), "orders", ("order_id",)),
        Relationship("order_items", ("product_id",), "products", ("product_id",)),
    ]
    return {
        "tables": tables,
        "relationships": relationships,
        "pk_specs": {"customers": ("customer_id",),
                     "products": ("product_id",),
                     "orders": ("order_id",),
                     "order_items": ("order_id", "line_no")},
        "reconciliation": {"header_table": "orders", "header_key": "order_id",
                           "header_total": "order_total",
                           "line_table": "order_items", "line_fk": "order_id",
                           "line_total": "line_total", "tolerance": 0.01},
        "ground_truth": dict(DEMO_GROUND_TRUTH),
    }

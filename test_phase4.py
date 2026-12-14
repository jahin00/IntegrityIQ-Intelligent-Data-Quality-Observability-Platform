"""
IntegrityIQ v8.0 Phase 4 — multi-table & warehouse test suite
==============================================================
Planted-defect demo bundle (exact counts), composite keys, NULL foreign
keys, fan-out factor, header-vs-lines reconciliation, MySQL twin SQL,
truthful fact grain, surrogate keys + Unknown member, source-to-warehouse
reconciliation with zero unexplained difference, star-schema RI tests and
warehouse-pack contents. Retail regression numbers locked.

Run:  python test_phase4.py      (exit 0 only if all pass)
"""

import io
import os
import sys
import zipfile

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import relational as rel
from retail_intel import (analyse_retail, build_star_schema,
                          build_warehouse_pack, source_to_target_mapping,
                          warehouse_reconciliation)


def main():
    tests = []

    def check(name, expected, actual, ok):
        tests.append((name, expected, actual, bool(ok)))

    bundle = rel.demo_bundle()
    tables, gt = bundle["tables"], bundle["ground_truth"]
    results = rel.run_bundle_checks(tables, bundle["relationships"],
                                    bundle["pk_specs"],
                                    bundle["reconciliation"])
    by_id = {r["check_id"]: r for r in results}

    # R1 demo bundle shape + shipped CSVs match the generator
    csv_shapes = {}
    for name in tables:
        frame = pd.read_csv(os.path.join(HERE, "samples_multitable",
                                         f"{name}.csv"))
        csv_shapes[name] = len(frame)
    check("R1 demo bundle tables + samples_multitable CSVs match",
          str(gt["tables"]), str(csv_shapes),
          csv_shapes == gt["tables"]
          and {n: len(f) for n, f in tables.items()} == gt["tables"])

    # R2 primary keys: only products fails, by exactly the planted duplicate
    pk = {r["name"]: r for r in results if r["check_type"] == "primary_key"}
    check("R2 PK uniqueness (products duplicate P005 only)",
          "products fail=1, others pass",
          "; ".join(f"{r['name']} {r['status']}={r['failed_count']}"
                    for r in pk.values()),
          by_id["REL-PK-2"]["failed_count"] == gt["pk_products_failed"]
          and by_id["REL-PK-2"]["examples"] == ["P005"]
          and all(by_id[i]["status"] == "pass"
                  for i in ("REL-PK-1", "REL-PK-3", "REL-PK-4")))

    # R3 FK orphans exact on every planted relationship
    check("R3 FK orphan counts exact",
          "orders->customers 4, items->orders 2, items->products 5",
          f"{by_id['REL-FK-1']['failed_count']}, "
          f"{by_id['REL-FK-3']['failed_count']}, "
          f"{by_id['REL-FK-4']['failed_count']}",
          by_id["REL-FK-1"]["failed_count"] == gt["fk_orders_customer_orphans"]
          and by_id["REL-FK-3"]["failed_count"] == gt["fk_items_order_orphans"]
          and by_id["REL-FK-4"]["failed_count"] == gt["fk_items_product_orphans"]
          and by_id["REL-FK-1"]["examples"] ==
          ["CUST-901", "CUST-902", "CUST-903", "CUST-904"])

    # R4 NULL foreign keys counted separately, never as orphans
    check("R4 NULL FK separate from orphans",
          "3 NULL, checked denominator 97 (100-3)",
          f"null={by_id['REL-FK-1']['null_fk_count']}, "
          f"checked={by_id['REL-FK-1']['checked_count']}",
          by_id["REL-FK-1"]["null_fk_count"] == gt["fk_orders_customer_null"]
          and by_id["REL-FK-1"]["checked_count"] == 97)

    # R5 composite key catches region breaks the single key cannot see
    check("R5 composite FK (customer_id, region) orphans",
          "6 composite vs 4 single-key",
          f"{by_id['REL-FK-2']['failed_count']} vs "
          f"{by_id['REL-FK-1']['failed_count']}",
          by_id["REL-FK-2"]["failed_count"]
          == gt["fk_orders_customer_region_orphans"])

    # R6 fan-out: duplicated P005 multiplies its 10 lines
    fan = by_id["REL-FANOUT-4"]
    check("R6 fan-out factor exact (items -> products)",
          "warning, 10 affected, +10 rows, 212 joined, factor 1.0495",
          f"{fan['status']}, {fan['failed_count']} affected, "
          f"+{fan['extra_joined_rows']}, {fan['joined_rows']} joined, "
          f"factor {fan['multiplication_factor']}",
          fan["status"] == "warning"
          and fan["failed_count"] == gt["fanout_items_product_affected"]
          and fan["extra_joined_rows"] == gt["fanout_items_product_extra"]
          and fan["joined_rows"] == gt["fanout_items_product_joined"]
          and fan["multiplication_factor"] == gt["fanout_items_product_factor"]
          and all(by_id[i]["status"] == "pass"
                  for i in ("REL-FANOUT-1", "REL-FANOUT-2", "REL-FANOUT-3")))

    # R7 header-vs-lines reconciliation exact
    recon = by_id["REL-RECON-1"]
    check("R7 header = sum(lines) mismatches exact",
          "6 mismatches (+250.00 each), 2 orphan lines",
          f"{recon['failed_count']} mismatches, "
          f"{recon['orphan_lines']} orphan lines, e.g. {recon['examples'][0]}",
          recon["failed_count"] == gt["recon_mismatches"]
          and recon["orphan_lines"] == gt["recon_orphan_lines"]
          and all("diff +250.00" in e for e in recon["examples"]))

    # R8 MySQL twins: LEFT JOIN, quoted identifiers, pack completeness
    pack_sql = rel.build_sql_pack(results, "demo bundle")
    fk_sql = by_id["REL-FK-1"]["sql"]
    check("R8 MySQL twin SQL (LEFT JOIN + quoted identifiers)",
          "LEFT JOIN `customers`, p.`customer_id` IS NULL, all check IDs",
          fk_sql.splitlines()[2] if len(fk_sql.splitlines()) > 2 else fk_sql,
          "LEFT JOIN `customers` AS p" in fk_sql
          and "p.`customer_id` IS NULL" in fk_sql
          and "c.`customer_id` IS NOT NULL" in fk_sql
          and all(r["check_id"] in pack_sql for r in results)
          and "HAVING COUNT(*) > 1" in by_id["REL-PK-2"]["sql"]
          and "ABS(difference) > 0.01" in recon["sql"])

    # R9 composite + NULL-component semantics on a synthetic pair
    synth = {
        "parent": pd.DataFrame({"a": ["1", "1", "2"], "b": ["x", "y", "x"]}),
        "child": pd.DataFrame({"a": ["1", "1", "2", None, "3"],
                               "b": ["x", "z", "x", "x", "x"]}),
    }
    synth_fk = rel.check_foreign_key(
        synth, rel.Relationship("child", ("a", "b"), "parent", ("a", "b")))
    check("R9 composite synthetic: 2 orphans, 1 NULL-component row separate",
          "failed 2, null 1, checked 4",
          f"failed {synth_fk['failed_count']}, "
          f"null {synth_fk['null_fk_count']}, "
          f"checked {synth_fk['checked_count']}",
          synth_fk["failed_count"] == 2 and synth_fk["null_fk_count"] == 1
          and synth_fk["checked_count"] == 4)

    # R10 bundle guards fail plainly
    errors = []
    try:
        rel.validate_bundle({f"t{i}": pd.DataFrame() for i in range(6)})
    except ValueError as exc:
        errors.append(str(exc))
    try:
        rel.check_foreign_key(tables, rel.Relationship(
            "orders", ("nope",), "customers", ("customer_id",)))
    except ValueError as exc:
        errors.append(str(exc))
    check("R10 bundle guards (max 5 tables, missing column named)",
          "2 plain ValueErrors",
          " | ".join(errors),
          len(errors) == 2 and "limit is 5" in errors[0]
          and "nope" in errors[1])

    # R11 retail regression locked
    retail = analyse_retail(pd.read_csv(
        os.path.join(HERE, "retail_sample_orders.csv")))
    sylhet = retail["regions"].iloc[0]
    check("R11 retail regression (rows/revenue/churn/Sylhet/Dec)",
          "4,589 rows, 13,366,403.41, 70 churn, 1,434,843 at risk, "
          "Sylhet -31.0%, Dec index 118",
          f"{retail['etl']['rows_in']} rows, "
          f"{retail['kpis']['total_revenue']:,.2f}, "
          f"{retail['customers_at_risk']} churn, "
          f"{retail['revenue_at_risk']:,.0f} at risk, "
          f"{sylhet['region']} {sylhet['growth_pct']}%, "
          f"{retail['peak_month']['month']} index "
          f"{retail['peak_month']['index']:.0f}",
          retail["etl"]["rows_in"] == 4589
          and retail["kpis"]["total_revenue"] == 13366403.41
          and retail["customers_at_risk"] == 70
          and round(retail["revenue_at_risk"]) == 1434843
          and sylhet["region"] == "Sylhet" and sylhet["growth_pct"] == -31.0
          and retail["peak_month"]["month"] == "Dec"
          and retail["peak_month"]["index"] == 118)

    # R12 grain statement measured from the data (sample: per order)
    grain = retail["grain"]
    check("R12 fact grain truthful on retail sample",
          "one row per order, 4,454 = 4,454 distinct",
          grain["statement"],
          grain["grain"] == "one row per order"
          and grain["fact_rows"] == 4454
          and grain["distinct_order_ids"] == 4454)

    # R13 grain flips to order-line when order_ids repeat
    lines_df = pd.DataFrame({
        "order_id": ["O1", "O1", "O2"],
        "order_date": ["2026-01-01", "2026-01-01", "2026-01-02"],
        "customer_id": ["C1", "C1", "C2"], "product": ["A", "B", "A"],
        "quantity": [1, 2, 1], "unit_price": [10.0, 20.0, 10.0],
        "total_amount": [10.0, 40.0, 10.0]})
    lines_retail = analyse_retail(lines_df)
    check("R13 grain = order line when order_id repeats",
          "one row per order line, 3 rows / 2 orders",
          lines_retail["grain"]["statement"],
          lines_retail["grain"]["grain"] == "one row per order line"
          and lines_retail["grain"]["distinct_order_ids"] == 2)

    # R14 surrogate keys + Unknown member (-1), NULL FK lands on Unknown
    dims = build_star_schema(retail)
    unknown_ok = all(
        (dims[d].iloc[0][sk] == -1 and dims[d].iloc[0][key] == "Unknown")
        for d, sk, key in [("dim_product", "product_sk", "product_key"),
                           ("dim_customer", "customer_sk", "customer_key"),
                           ("dim_region", "region_sk", "region_key"),
                           ("dim_channel", "channel_sk", "channel_key")])
    null_df = lines_df.copy()
    null_df.loc[0, "customer_id"] = None
    null_fact = build_star_schema(analyse_retail(null_df))["fact_sales"]
    check("R14 surrogate keys + Unknown member (-1)",
          "Unknown row in 4 dims; NULL customer -> customer_sk -1",
          f"dims ok={unknown_ok}, fact sk range "
          f"{dims['fact_sales']['product_sk'].min()}-"
          f"{dims['fact_sales']['product_sk'].max()}, "
          f"null-customer sk={null_fact['customer_sk'].iloc[0]}",
          unknown_ok
          and int(null_fact["customer_sk"].iloc[0]) == -1
          and dims["fact_sales"]["customer_sk"].between(1, 320).all()
          and len(dims["dim_customer"]) == 321
          and len(dims["dim_product"]) == 31)

    # R15 source-to-warehouse reconciliation: zero unexplained
    rec = warehouse_reconciliation(retail)
    check("R15 warehouse reconciliation zero unexplained",
          "0 rows, 0.00 revenue; 4,589 = 4,454 + 135 + 0; "
          "13,784,398.16 = 13,366,403.41 + 417,994.75 + 0",
          f"{rec['rows_unexplained']} rows, "
          f"{rec['revenue_unexplained']:,.2f} revenue, status {rec['status']}",
          rec["rows_unexplained"] == 0 and rec["revenue_unexplained"] == 0
          and rec["status"] == "pass"
          and retail["etl"]["rows_cancelled_valid"] == 135
          and retail["etl"]["revenue_source_parseable"] == 13784398.16
          and retail["etl"]["revenue_cancelled_valid"] == 417994.75)

    # R16 star-schema RI tests all pass, orphans zero
    check("R16 star-schema RI tests",
          "5 FKs, all pass, 0 orphans",
          "; ".join(f"{r.fact_foreign_key} {r.status}={r.orphan_rows}"
                    for r in rec["ri_tests"].itertuples()),
          len(rec["ri_tests"]) == 5
          and (rec["ri_tests"]["status"] == "pass").all()
          and int(rec["ri_tests"]["orphan_rows"].sum()) == 0)

    # R17 warehouse pack contents + mapping
    pack = zipfile.ZipFile(io.BytesIO(build_warehouse_pack(retail)))
    names = pack.namelist()
    mapping = source_to_target_mapping(retail)
    readme = pack.read("README_warehouse.md").decode()
    check("R17 warehouse pack (mapping/reconciliation/RI/grain)",
          "12 files incl. mapping+recon+RI; grain in README",
          f"{len(names)} files: {', '.join(names)}",
          {"source_to_target_mapping.csv", "warehouse_reconciliation.csv",
           "warehouse_reconciliation.md", "star_schema_ri_tests.csv",
           "fact_sales.csv", "retail_measures.dax"} <= set(names)
          and "one row per order" in readme
          and (mapping["target"].str.contains("dim_customer")).any()
          and "13,366,403.41" in pack.read(
              "warehouse_reconciliation.md").decode())

    width = max(len(t[0]) for t in tests)
    print("=" * 100)
    print("IntegrityIQ v8.0 Phase 4 multi-table & warehouse suite")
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

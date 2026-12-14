"""
Aislewise — Retail & E-commerce Business Intelligence Platform,
the retail module / BI layer of IntegrityIQ (v7).

Takes a raw transactional extract (orders/order-lines, as a business actually
exports it) and builds the end-to-end analytics workflow:

    raw file -> column mapping -> ETL/validation summary -> star schema
    (fact_sales + dimensions) -> the six business questions -> evidence-backed
    recommendations -> a Power BI warehouse pack (fact/dims + Aislewise DAX).

Every number is computed from the file itself. Where a question cannot be
answered from the columns present (no customer column -> no churn; no stock
column -> no reorder points), the module says so plainly instead of guessing.
"""
import io
from exports import safe_csv_bytes
import math
import re
import zipfile

import numpy as np
import pandas as pd

# --------------------------------------------------------------------------
# 1. COLUMN MAPPING — recognise the retail roles in arbitrary headers
# --------------------------------------------------------------------------
ROLE_PATTERNS = [
    ("date", [r"order.?date", r"invoice.?date", r"purchase.?date", r"transaction.?date", r"sale.?date", r"^date$"]),
    ("order_id", [r"order.?id", r"invoice.?(no|number|id)", r"transaction.?id", r"order.?number", r"order.?no"]),
    ("customer_id", [r"customer.?id", r"client.?id", r"buyer.?id", r"customer.?number", r"cust.?id"]),
    ("customer_name", [r"customer.?name", r"client.?name", r"buyer.?name"]),
    ("product", [r"product.?(name|title)", r"^product$", r"item.?name", r"stock.?code", r"^sku$", r"description"]),
    ("category", [r"categor", r"department", r"product.?type", r"item.?type"]),
    ("region", [r"region", r"^country$", r"^city$", r"^state$", r"district", r"division", r"^zone$", r"^area$"]),
    ("channel", [r"channel", r"sales.?channel", r"^source$", r"^medium$", r"campaign"]),
    ("quantity", [r"quantity", r"^qty$", r"units.?(sold)?", r"^units$"]),
    ("unit_price", [r"unit.?price", r"^price$", r"item.?price", r"^rate$"]),
    ("revenue", [r"total.?amount", r"line.?total", r"revenue", r"sales.?amount", r"order.?total", r"^total$", r"^sales$", r"^amount$"]),
    ("cost", [r"^cogs$", r"unit.?cost", r"purchase.?price", r"^cost$"]),
    ("ad_spend", [r"ad.?spend", r"marketing.?spend", r"spend.?allocated", r"campaign.?cost", r"marketing.?cost"]),
    ("stock", [r"stock.?on.?hand", r"current.?stock", r"stock.?level", r"^inventory$", r"inventory.?level", r"on.?hand"]),
    ("status", [r"order.?status", r"^status$"]),
]

CANCEL_WORDS = ("cancel", "refund", "return", "void", "failed")


def map_columns(df: pd.DataFrame) -> dict:
    """role -> actual column name (or None). First strong match wins; a column
    can serve only one role."""
    norm = {c: re.sub(r"[^a-z0-9]+", " ", str(c).lower()).strip() for c in df.columns}
    used, mapping = set(), {}
    for role, patterns in ROLE_PATTERNS:
        hit = None
        for col, n in norm.items():
            if col in used:
                continue
            if any(re.search(p, n) for p in patterns):
                hit = col
                break
        mapping[role] = hit
        if hit:
            used.add(hit)
    return mapping


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.astype(str).str.replace(r"[^0-9.\-]", "", regex=True), errors="coerce")


def _clean_cat(s: pd.Series) -> pd.Series:
    return (s.astype(str).str.strip().str.replace(r"\s+", " ", regex=True)
             .replace({"": np.nan, "nan": np.nan, "None": np.nan, "null": np.nan}))


def fact_grain(live: pd.DataFrame, has_order_id: bool) -> dict:
    """Truthful fact grain, measured from the data — never assumed.

    One row per order only when order_id is present and unique among live
    rows; repeated order_ids mean order lines; no order_id means the grain
    is simply one row per usable source sales row.
    """
    rows = int(len(live))
    if has_order_id and "order_id" in live:
        distinct = int(live["order_id"].nunique(dropna=True))
        repeated = int(live["order_id"].duplicated(keep=False).sum())
        null_ids = int(live["order_id"].isna().sum())
        if repeated == 0 and null_ids == 0:
            statement = ("fact_sales grain: one row per order "
                         f"({rows:,} fact rows = {distinct:,} distinct order_ids, "
                         "no repeats).")
            grain = "one row per order"
        else:
            statement = ("fact_sales grain: one row per order line "
                         f"({rows:,} fact rows over {distinct:,} distinct "
                         f"order_ids; {repeated:,} rows share an order_id"
                         + (f", {null_ids:,} rows have no order_id" if null_ids else "")
                         + ").")
            grain = "one row per order line"
        return {"grain": grain, "statement": statement, "fact_rows": rows,
                "distinct_order_ids": distinct, "repeated_order_rows": repeated,
                "null_order_ids": null_ids}
    return {"grain": "one row per usable source sales row",
            "statement": ("fact_sales grain: one row per usable source sales "
                          f"row ({rows:,} fact rows; no order_id column was "
                          "found, so order vs order-line cannot be told apart)."),
            "fact_rows": rows, "distinct_order_ids": None,
            "repeated_order_rows": None, "null_order_ids": None}


# --------------------------------------------------------------------------
# 2. CORE ANALYSIS
# --------------------------------------------------------------------------
def analyse_retail(df: pd.DataFrame) -> dict:
    m = map_columns(df)
    out = {"mapping": m, "available": False, "reason": ""}
    if df is None or not len(df):
        out["reason"] = "No data loaded."
        return out
    has_date = m["date"] is not None
    has_rev = m["revenue"] is not None or (m["quantity"] is not None and m["unit_price"] is not None)
    if not (has_date and has_rev):
        missing = []
        if not has_date:
            missing.append("an order/transaction date column")
        if not has_rev:
            missing.append("a revenue column (or quantity + unit price)")
        out["reason"] = ("Aislewise needs " + " and ".join(missing) +
                         ". The columns found are listed in the mapping — rename a column or use a transactional extract (orders / order lines).")
        out["coverage"] = {r: (c or "— not found —") for r, c in m.items()}
        return out

    d = pd.DataFrame(index=df.index)
    d["date"] = pd.to_datetime(df[m["date"]], errors="coerce")
    if m["revenue"] is not None:
        d["revenue"] = _num(df[m["revenue"]])
    else:
        d["revenue"] = _num(df[m["quantity"]]) * _num(df[m["unit_price"]])
    d["quantity"] = _num(df[m["quantity"]]) if m["quantity"] else np.nan
    d["unit_price"] = _num(df[m["unit_price"]]) if m["unit_price"] else np.nan
    d["cost_total"] = (_num(df[m["quantity"]]) * _num(df[m["cost"]])) if (m["cost"] and m["quantity"]) else np.nan
    d["ad_spend"] = _num(df[m["ad_spend"]]) if m["ad_spend"] else np.nan
    d["stock"] = _num(df[m["stock"]]) if m["stock"] else np.nan
    for role in ("order_id", "customer_id", "customer_name", "product", "category", "region", "channel"):
        d[role] = _clean_cat(df[m[role]]) if m[role] else np.nan
    cancelled = pd.Series(False, index=df.index)
    if m["status"]:
        st = df[m["status"]].astype(str).str.lower()
        cancelled = st.str.contains("|".join(CANCEL_WORDS), na=False)
    d["cancelled"] = cancelled

    valid = d[d["date"].notna() & d["revenue"].notna()]
    live = valid[~valid["cancelled"]].copy()
    # Phase 4: mutually-exclusive ETL partition for source-to-warehouse
    # reconciliation (additive; existing etl keys/numbers unchanged).
    cancelled_valid = valid[valid["cancelled"]]
    invalid = d[~(d["date"].notna() & d["revenue"].notna())]
    out["etl"] = {"rows_in": int(len(df)), "rows_valid": int(len(valid)),
                  "rows_used": int(len(live)), "rows_cancelled_excluded": int(cancelled.sum()),
                  "rows_dropped_no_date_or_revenue": int(len(df) - len(valid)),
                  "date_min": live["date"].min(), "date_max": live["date"].max(),
                  "rows_cancelled_valid": int(len(cancelled_valid)),
                  "rows_invalid": int(len(invalid)),
                  "revenue_source_parseable": round(float(d["revenue"].sum(skipna=True)), 2),
                  "revenue_fact": round(float(live["revenue"].sum()), 2),
                  "revenue_cancelled_valid": round(float(cancelled_valid["revenue"].sum()), 2),
                  "revenue_invalid_with_revenue": round(float(invalid["revenue"].sum(skipna=True)), 2),
                  "rows_revenue_unparseable": int(d["revenue"].isna().sum())}
    if not len(live):
        out["reason"] = "No usable sales rows after validation (dates/revenue unparseable or all orders cancelled)."
        out["coverage"] = {r: (c or "— not found —") for r, c in m.items()}
        return out
    out["available"] = True
    out["coverage"] = {r: (c or "— not found —") for r, c in m.items()}
    live["year_month"] = live["date"].dt.to_period("M")
    live["month"] = live["date"].dt.month
    orders = live["order_id"].nunique() if m["order_id"] else len(live)
    out["grain"] = fact_grain(live, bool(m["order_id"]))
    total_rev = float(live["revenue"].sum())
    span_days = max((live["date"].max() - live["date"].min()).days, 1)
    months_span = max(span_days / 30.44, 0.1)

    # ---- headline KPIs ----
    out["kpis"] = {
        "total_revenue": round(total_rev, 2),
        "orders": int(orders),
        "avg_order_value": round(total_rev / orders, 2) if orders else 0.0,
        "units_sold": float(live["quantity"].sum()) if m["quantity"] else None,
        "customers": int(live["customer_id"].nunique()) if m["customer_id"] else None,
        "gross_margin_pct": (round(float((live["revenue"].sum() - live["cost_total"].sum()) / live["revenue"].sum() * 100), 1)
                             if live["cost_total"].notna().any() and live["revenue"].sum() else None),
        "cancelled_share_pct": round(float(cancelled.sum()) / max(len(df), 1) * 100, 1),
        "avg_monthly_revenue": round(total_rev / months_span, 2),
    }

    # ---- monthly series + trend ----
    monthly = live.groupby("year_month")["revenue"].agg(["sum", "count"]).reset_index()
    monthly.columns = ["year_month", "revenue", "lines"]
    monthly["month_label"] = monthly["year_month"].astype(str)
    out["monthly"] = monthly
    if len(monthly) >= 2:
        out["trend_last_vs_prev_pct"] = round(float((monthly["revenue"].iloc[-1] - monthly["revenue"].iloc[-2])
                                                    / monthly["revenue"].iloc[-2] * 100), 1) if monthly["revenue"].iloc[-2] else None
    else:
        out["trend_last_vs_prev_pct"] = None

    # ---- Q1: top products & categories ----
    if m["product"]:
        g = live.groupby("product").agg(revenue=("revenue", "sum"), units=("quantity", "sum"),
                                        lines=("revenue", "size")).reset_index()
        g["share_pct"] = (g["revenue"] / total_rev * 100).round(1)
        out["top_products"] = g.sort_values("revenue", ascending=False).head(15).reset_index(drop=True)
    if m["category"]:
        g = live.groupby("category").agg(revenue=("revenue", "sum"), units=("quantity", "sum"),
                                         lines=("revenue", "size")).reset_index()
        g["share_pct"] = (g["revenue"] / total_rev * 100).round(1)
        out["categories"] = g.sort_values("revenue", ascending=False).reset_index(drop=True)

    # ---- Q2: churn risk (recency / frequency / monetary) ----
    if m["customer_id"]:
        last_day = live["date"].max()
        cust = live.groupby("customer_id").agg(last_purchase=("date", "max"),
                                               orders=("order_id", "nunique") if m["order_id"] else ("date", "size"),
                                               monetary=("revenue", "sum"),
                                               first_purchase=("date", "min")).reset_index()
        cust["recency_days"] = (last_day - cust["last_purchase"]).dt.days
        high_t = max(90, span_days * 0.45)
        med_t = max(45, span_days * 0.22)
        cust["risk"] = np.where(cust["recency_days"] > high_t, "High",
                                np.where(cust["recency_days"] > med_t, "Medium", "Low"))
        out["churn"] = cust.sort_values(["risk", "monetary"], ascending=[True, False]).reset_index(drop=True)
        out["churn_thresholds"] = {"high_days": int(high_t), "medium_days": int(med_t)}
        out["revenue_at_risk"] = round(float(cust.loc[cust["risk"] == "High", "monetary"].sum()), 2)
        out["customers_at_risk"] = int((cust["risk"] == "High").sum())

    # ---- Q3: declining regions (last 3 months vs prior 3) ----
    if m["region"] and len(monthly) >= 4:
        periods = sorted(live["year_month"].unique())
        last3, prior3 = periods[-3:], periods[-6:-3]
        cur = live[live["year_month"].isin(last3)].groupby("region")["revenue"].sum()
        pri = live[live["year_month"].isin(prior3)].groupby("region")["revenue"].sum()
        reg = pd.DataFrame({"region": cur.index, "last_3m": cur.values}).merge(
            pd.DataFrame({"region": pri.index, "prior_3m": pri.values}), on="region", how="left").fillna(0)
        reg["growth_pct"] = np.where(reg["prior_3m"] > 0, (reg["last_3m"] - reg["prior_3m"]) / reg["prior_3m"] * 100, np.nan)
        reg["growth_pct"] = reg["growth_pct"].round(1)
        out["regions"] = reg.sort_values("growth_pct").reset_index(drop=True)
        out["region_window"] = f"{last3[0]} – {last3[-1]} vs {prior3[0]} – {prior3[-1]}" if len(prior3) else ""

    # ---- Q4: seasonality (calendar month across the data) ----
    seas = live.groupby("month")["revenue"].agg(["sum", "mean", "count"]).reset_index()
    seas.columns = ["month", "revenue", "avg_line_revenue", "lines"]
    seas["month_name"] = pd.to_datetime(seas["month"], format="%m").dt.strftime("%b")
    seas["index_vs_avg"] = (seas["revenue"] / seas["revenue"].mean() * 100).round(0)
    out["seasonality"] = seas
    peak = seas.loc[seas["revenue"].idxmax()]
    out["peak_month"] = {"month": peak["month_name"], "revenue": round(float(peak["revenue"]), 2),
                         "index": float(peak["index_vs_avg"])}

    # ---- Q5: channel performance / ROI ----
    if m["channel"]:
        ch = live.groupby("channel").agg(revenue=("revenue", "sum"),
                                         orders=("order_id", "nunique") if m["order_id"] else ("revenue", "size"),
                                         spend=("ad_spend", "sum")).reset_index()
        ch["aov"] = (ch["revenue"] / ch["orders"]).round(2)
        ch["share_pct"] = (ch["revenue"] / total_rev * 100).round(1)
        if live["ad_spend"].notna().any() and (ch["spend"] > 0).any():
            ch["roi_pct"] = np.where(ch["spend"] > 0, (ch["revenue"] - ch["spend"]) / ch["spend"] * 100, np.nan).round(1)
        else:
            ch["roi_pct"] = np.nan
            ch = ch.drop(columns=["spend"])
        out["channels"] = ch.sort_values("revenue", ascending=False).reset_index(drop=True)

    # ---- Q6: inventory cover & reorder suggestions ----
    if m["product"]:
        inv = live.groupby("product").agg(units_sold=("quantity", "sum"),
                                          revenue=("revenue", "sum")).reset_index()
        inv["units_per_month"] = (inv["units_sold"] / months_span).round(1)
        if m["stock"]:
            stk = live.groupby("product")["stock"].max().reset_index()
            inv = inv.merge(stk, on="product", how="left")
            inv["months_of_cover"] = np.where(inv["units_per_month"] > 0,
                                              (inv["stock"] / inv["units_per_month"]).round(1), np.nan)
            inv["suggested_reorder_qty"] = np.where(
                inv["months_of_cover"] < 2,
                np.ceil(inv["units_per_month"] * 2 - inv["stock"]).clip(lower=0), 0).astype(float)
            inv["flag"] = np.where(inv["months_of_cover"] < 1, "🔴 Reorder now",
                                   np.where(inv["months_of_cover"] < 2, "🟠 Reorder soon",
                                            np.where(inv["months_of_cover"] > 6, "🔵 Overstocked", "🟢 Healthy")))
            inv = inv.sort_values("months_of_cover").reset_index(drop=True)
        out["inventory"] = inv

    out["recommendations"] = build_recommendations(out)
    out["fact"] = live
    return out


def build_recommendations(r: dict) -> list:
    """Evidence-backed recommendations — every line carries its number."""
    recs = []
    if "categories" in r and len(r["categories"]):
        top = r["categories"].iloc[0]
        recs.append({"finding": f"{top['category']} is the revenue engine at {top['share_pct']:.1f}% of sales",
                     "evidence": f"{top['category']} generated {top['revenue']:,.0f} of {r['kpis']['total_revenue']:,.0f} total revenue.",
                     "action": "Protect its stock availability and feature it first in campaigns; a stock-out here costs more than anywhere else."})
    if "regions" in r and len(r["regions"]):
        worst = r["regions"].iloc[0]
        if pd.notna(worst["growth_pct"]) and worst["growth_pct"] < 0:
            recs.append({"finding": f"{worst['region']} is declining ({worst['growth_pct']:.1f}%)",
                         "evidence": f"Revenue fell from {worst['prior_3m']:,.0f} to {worst['last_3m']:,.0f} ({r.get('region_window', '')}).",
                         "action": f"Investigate {worst['region']} before spending more there: check stock-outs, delivery coverage and local competitors; run a targeted recovery offer."})
    if r.get("revenue_at_risk"):
        recs.append({"finding": f"{r['customers_at_risk']} customers are at high churn risk",
                     "evidence": f"They represent {r['revenue_at_risk']:,.0f} in past revenue and have not ordered in over {r['churn_thresholds']['high_days']} days.",
                     "action": "Send a win-back offer to the high-risk list this week and track reactivation separately — cheaper than acquiring replacements."})
    if "peak_month" in r:
        recs.append({"finding": f"Demand peaks in {r['peak_month']['month']} (seasonality index {r['peak_month']['index']:.0f})",
                     "evidence": f"{r['peak_month']['month']} revenue is {r['peak_month']['revenue']:,.0f} against an average month indexed at 100.",
                     "action": f"Build stock and schedule campaigns 4–6 weeks before {r['peak_month']['month']}; do not judge a campaign launched in the trough by peak-month standards."})
    if "channels" in r and len(r["channels"]):
        ch = r["channels"]
        if ch["roi_pct"].notna().any():
            best = ch.loc[ch["roi_pct"].idxmax()]
            recs.append({"finding": f"{best['channel']} returns the best marketing ROI ({best['roi_pct']:.0f}%)",
                         "evidence": f"{best['channel']}: {best['revenue']:,.0f} revenue on {best['spend']:,.0f} spend, AOV {best['aov']:,.0f}.",
                         "action": f"Shift budget toward {best['channel']} in steps (10–20% at a time) and re-measure — do not move it all at once."})
        else:
            best = ch.iloc[0]
            recs.append({"finding": f"{best['channel']} is the largest channel ({best['share_pct']:.1f}% of revenue)",
                         "evidence": f"AOV on {best['channel']} is {best['aov']:,.0f}. ROI cannot be ranked — no ad-spend column was found.",
                         "action": "Add channel spend to the data feed so budget decisions use ROI, not just revenue share."})
    if "inventory" in r and "flag" in r["inventory"].columns:
        urgent = r["inventory"][r["inventory"]["flag"].str.startswith("🔴")]
        if len(urgent):
            names = ", ".join(urgent["product"].head(3).astype(str))
            recs.append({"finding": f"{len(urgent)} products will stock out within a month",
                         "evidence": f"Lowest cover: {names} — cover is stock divided by average monthly units sold.",
                         "action": "Raise purchase orders for the red-flagged products now, using the suggested reorder quantities in the Inventory view."})
    return recs


# --------------------------------------------------------------------------
# 3. STAR SCHEMA + WAREHOUSE PACK + DAX
# --------------------------------------------------------------------------
UNKNOWN_SK = -1
UNKNOWN_LABEL = "Unknown"


def _surrogate_dim(natural_values, key_name, sk_name, extra=None):
    """Dimension frame: surrogate key + natural key (+ attributes).

    Surrogates are assigned 1..n in sorted natural-key order (deterministic
    across runs on the same data). Row -1 is the unknown/not-applicable
    member that unmatched or NULL fact foreign keys point at, so joins never
    silently drop fact rows.
    """
    values = sorted({str(v) for v in natural_values if pd.notna(v)})
    frame = pd.DataFrame({sk_name: range(1, len(values) + 1),
                          key_name: values})
    if extra is not None:
        frame = frame.merge(extra, on=key_name, how="left")
    unknown = {sk_name: UNKNOWN_SK, key_name: UNKNOWN_LABEL}
    for col in frame.columns:
        if col not in unknown:
            unknown[col] = pd.NaT if ("date" in col or "purchase" in col) else UNKNOWN_LABEL
    frame = pd.concat([pd.DataFrame([unknown]), frame], ignore_index=True)
    frame[sk_name] = frame[sk_name].astype(int)
    return frame


def _sk_lookup(dim, key_name, sk_name):
    return {str(k): int(v) for k, v in zip(dim[key_name], dim[sk_name])
            if int(v) != UNKNOWN_SK}


def build_star_schema(r: dict) -> dict:
    """fact_sales + conformed dimensions, as DataFrames.

    Grain is measured, not assumed (see fact_grain). Every dimension carries
    a surrogate key (*_sk, -1 = unknown member) beside its natural key
    (*_key, kept for the DAX measures and human readability); fact rows with
    a NULL/unmatched natural key get *_sk = -1 instead of dropping out of
    joins. date_key (YYYYMMDD) is the date surrogate; fact dates are always
    valid after ETL, so dim_date needs no unknown row (a NULL date would
    also break Power BI date-table marking).
    """
    live = r["fact"]

    product_extra = None
    if live["product"].notna().any():
        product_extra = (live.groupby("product", dropna=True)
                         .agg(category=("category", "first")).reset_index()
                         .rename(columns={"product": "product_key"}))
        product_extra["product_key"] = product_extra["product_key"].astype(str)
    dim_product = _surrogate_dim(live["product"], "product_key", "product_sk",
                                 product_extra)
    if "category" not in dim_product.columns:
        dim_product["category"] = UNKNOWN_LABEL
    dim_product = dim_product[["product_sk", "product_key", "category"]]

    customer_extra = None
    if live["customer_id"].notna().any():
        customer_extra = (live.groupby("customer_id", dropna=True)
                          .agg(customer_name=("customer_name", "first"),
                               first_purchase=("date", "min"),
                               last_purchase=("date", "max")).reset_index()
                          .rename(columns={"customer_id": "customer_key"}))
        customer_extra["customer_key"] = customer_extra["customer_key"].astype(str)
    dim_customer = _surrogate_dim(live["customer_id"], "customer_key",
                                  "customer_sk", customer_extra)
    for col in ("customer_name", "first_purchase", "last_purchase"):
        if col not in dim_customer.columns:
            dim_customer[col] = UNKNOWN_LABEL if col == "customer_name" else pd.NaT
    dim_customer = dim_customer[["customer_sk", "customer_key",
                                 "customer_name", "first_purchase",
                                 "last_purchase"]]

    dim_region = _surrogate_dim(live["region"], "region_key", "region_sk")
    dim_channel = _surrogate_dim(live["channel"], "channel_key", "channel_sk")

    def sk_series(series, dim, key_name, sk_name):
        lookup = _sk_lookup(dim, key_name, sk_name)
        return series.map(lambda v: lookup.get(str(v), UNKNOWN_SK)
                          if pd.notna(v) else UNKNOWN_SK).astype(int)

    fact = pd.DataFrame({
        "date_key": live["date"].dt.strftime("%Y%m%d").astype(int),
        "order_id": live["order_id"],
        "customer_key": live["customer_id"],
        "customer_sk": sk_series(live["customer_id"], dim_customer,
                                 "customer_key", "customer_sk"),
        "product_key": live["product"],
        "product_sk": sk_series(live["product"], dim_product,
                                "product_key", "product_sk"),
        "region_key": live["region"],
        "region_sk": sk_series(live["region"], dim_region,
                               "region_key", "region_sk"),
        "channel_key": live["channel"],
        "channel_sk": sk_series(live["channel"], dim_channel,
                                "channel_key", "channel_sk"),
        "quantity": live["quantity"], "unit_price": live["unit_price"],
        "revenue": live["revenue"].round(2),
        "cost_total": live["cost_total"], "ad_spend": live["ad_spend"],
    })
    dim_date = (live[["date"]].drop_duplicates().assign(
        date_key=lambda x: x["date"].dt.strftime("%Y%m%d").astype(int),
        year=lambda x: x["date"].dt.year, month=lambda x: x["date"].dt.month,
        month_name=lambda x: x["date"].dt.strftime("%b"),
        quarter=lambda x: x["date"].dt.quarter,
        year_month=lambda x: x["date"].dt.strftime("%Y-%m"))
        .sort_values("date_key"))
    return {
        "fact_sales": fact,
        "dim_date": dim_date[["date_key", "date", "year", "month",
                              "month_name", "quarter", "year_month"]],
        "dim_product": dim_product,
        "dim_customer": dim_customer,
        "dim_region": dim_region,
        "dim_channel": dim_channel,
    }


def source_to_target_mapping(r: dict) -> pd.DataFrame:
    """Source column -> warehouse target, with the transformation applied."""
    m = r.get("mapping", {})
    rows = []

    def add(role, target, transform):
        rows.append({"source_column": m.get(role) or "— not found —",
                     "role": role, "target": target,
                     "transformation": transform})

    add("date", "fact_sales.date_key + dim_date",
        "Parse date; date_key = YYYYMMDD integer; dim_date attributes derived")
    add("order_id", "fact_sales.order_id",
        "Trimmed text, kept as the degenerate dimension / grain identifier")
    add("customer_id", "fact_sales.customer_key/customer_sk -> dim_customer",
        "Trimmed text natural key; surrogate assigned in sorted order; "
        "NULL/unmatched -> customer_sk -1 (Unknown)")
    add("customer_name", "dim_customer.customer_name", "First value per customer")
    add("product", "fact_sales.product_key/product_sk -> dim_product",
        "Trimmed text natural key; surrogate in sorted order; "
        "NULL/unmatched -> product_sk -1 (Unknown)")
    add("category", "dim_product.category", "First category per product")
    add("region", "fact_sales.region_key/region_sk -> dim_region",
        "Trimmed text; NULL/unmatched -> region_sk -1 (Unknown)")
    add("channel", "fact_sales.channel_key/channel_sk -> dim_channel",
        "Trimmed text; NULL/unmatched -> channel_sk -1 (Unknown)")
    add("quantity", "fact_sales.quantity", "Numeric parse (symbols stripped)")
    add("unit_price", "fact_sales.unit_price", "Numeric parse (symbols stripped)")
    if m.get("revenue"):
        add("revenue", "fact_sales.revenue",
            "Numeric parse, rounded to 2dp in the fact")
    else:
        rows.append({"source_column": f"{m.get('quantity')} x {m.get('unit_price')}",
                     "role": "revenue (derived)", "target": "fact_sales.revenue",
                     "transformation": "quantity x unit_price (no revenue "
                                       "column in source), rounded to 2dp"})
    add("cost", "fact_sales.cost_total", "quantity x unit cost")
    add("ad_spend", "fact_sales.ad_spend", "Numeric parse")
    add("stock", "inventory analysis only (not loaded to fact)",
        "Latest stock per product drives months-of-cover")
    add("status", "ETL filter (not loaded)",
        "Cancelled/refund/return/void/failed rows excluded from fact and "
        "accounted in warehouse reconciliation")
    return pd.DataFrame(rows)


def warehouse_reconciliation(r: dict) -> dict:
    """Source-to-warehouse reconciliation + star-schema RI test results.

    Rows partition exactly: source = fact + cancelled (valid) + invalid
    (unparseable date/revenue). Parseable revenue partitions the same way;
    rows whose revenue itself is unparseable are counted and excluded from
    the money reconciliation (their value is unknown, not zero). Unexplained
    difference must be 0 — anything else is a load bug, reported as such.
    """
    etl = r["etl"]
    dims = build_star_schema(r)
    fact = dims["fact_sales"]
    fact_rows = int(len(fact))
    fact_revenue = round(float(fact["revenue"].sum()), 2)
    rows_unexplained = int(etl["rows_in"] - fact_rows
                           - etl.get("rows_cancelled_valid", 0)
                           - etl.get("rows_invalid", 0))
    revenue_unexplained = round(
        etl.get("revenue_source_parseable", fact_revenue) - fact_revenue
        - etl.get("revenue_cancelled_valid", 0.0)
        - etl.get("revenue_invalid_with_revenue", 0.0), 2)
    summary = pd.DataFrame([
        {"measure": "Source rows", "value": etl["rows_in"]},
        {"measure": "Fact rows loaded (live sales)", "value": fact_rows},
        {"measure": "Excluded: cancelled/returned (valid rows)",
         "value": etl.get("rows_cancelled_valid", 0)},
        {"measure": "Excluded: invalid (unparseable date/revenue)",
         "value": etl.get("rows_invalid", 0)},
        {"measure": "Unexplained row difference", "value": rows_unexplained},
        {"measure": "Source revenue (parseable rows)",
         "value": etl.get("revenue_source_parseable")},
        {"measure": "Fact revenue", "value": fact_revenue},
        {"measure": "Excluded revenue: cancelled/returned",
         "value": etl.get("revenue_cancelled_valid")},
        {"measure": "Excluded revenue: invalid rows with revenue",
         "value": etl.get("revenue_invalid_with_revenue")},
        {"measure": "Rows with unparseable revenue (value unknown)",
         "value": etl.get("rows_revenue_unparseable")},
        {"measure": "Unexplained revenue difference",
         "value": revenue_unexplained},
    ])
    ri_rows = []
    for fk, sk, dim_name, dim_key, dim_sk in [
            ("customer_key", "customer_sk", "dim_customer",
             "customer_key", "customer_sk"),
            ("product_key", "product_sk", "dim_product",
             "product_key", "product_sk"),
            ("region_key", "region_sk", "dim_region", "region_key", "region_sk"),
            ("channel_key", "channel_sk", "dim_channel",
             "channel_key", "channel_sk"),
            ("date_key", "date_key", "dim_date", "date_key", "date_key")]:
        dim = dims[dim_name]
        natural = {str(v) for v in dim[dim_key] if str(v) != UNKNOWN_LABEL} \
            if dim_name != "dim_date" else {str(v) for v in dim[dim_key]}
        orphans = int(sum(1 for v in fact[fk]
                          if pd.notna(v) and str(v) not in natural))
        unknown_rows = int((fact[sk] == UNKNOWN_SK).sum()) \
            if dim_name != "dim_date" else 0
        ri_rows.append({
            "fact_foreign_key": f"fact_sales.{fk}",
            "dimension": f"{dim_name}.{dim_key}",
            "orphan_rows": orphans,
            "unknown_member_rows": unknown_rows,
            "status": "pass" if orphans == 0 else "fail",
        })
    grain = r.get("grain") or fact_grain(
        r["fact"], bool(r.get("mapping", {}).get("order_id")))
    return {
        "grain": grain, "summary": summary,
        "ri_tests": pd.DataFrame(ri_rows),
        "rows_unexplained": rows_unexplained,
        "revenue_unexplained": revenue_unexplained,
        "fact_rows": fact_rows, "fact_revenue": fact_revenue,
        "status": "pass" if rows_unexplained == 0
                  and revenue_unexplained == 0
                  and all(x["status"] == "pass" for x in ri_rows) else "fail",
    }



def _md_table(frame) -> str:
    """Minimal GitHub-flavoured markdown table (no tabulate dependency)."""
    cols = [str(c) for c in frame.columns]
    lines = ["| " + " | ".join(cols) + " |",
             "|" + "|".join("---" for _ in cols) + "|"]
    for row in frame.itertuples(index=False):
        cells = []
        for v in row:
            if isinstance(v, float):
                cells.append(f"{v:,.2f}")
            else:
                cells.append(str(v).replace("|", "\\|"))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def build_warehouse_pack(r: dict) -> bytes:
    dims = build_star_schema(r)
    recon = warehouse_reconciliation(r)
    mapping = source_to_target_mapping(r)
    readme = ("# Aislewise warehouse pack (star schema) — IntegrityIQ retail module\n\n"
              f"- **{recon['grain']['statement']}**\n"
              "- **fact_sales** — keys + quantity, unit_price, revenue, cost, ad spend. "
              "Natural keys (*_key) sit beside surrogate keys (*_sk); "
              "NULL/unmatched foreign keys point at the Unknown member "
              "(*_sk = -1) instead of dropping out of joins.\n"
              "- **dim_date / dim_product / dim_customer / dim_region / "
              "dim_channel** — conformed dimensions with surrogate keys "
              "(date_key YYYYMMDD is the date surrogate).\n"
              "- **retail_measures.dax** — Power BI measures written against "
              "a table named `fact_sales` (natural keys).\n"
              "- **source_to_target_mapping.csv** — every source column, its "
              "warehouse target and transformation.\n"
              "- **warehouse_reconciliation.csv/.md** — source rows/revenue "
              "partitioned into fact + cancelled + invalid; unexplained "
              f"difference: {recon['rows_unexplained']} rows, "
              f"{recon['revenue_unexplained']:,.2f} revenue.\n"
              "- **star_schema_ri_tests.csv** — fact foreign keys checked "
              "against their dimensions (orphans must be 0).\n\n"
              "In Power BI Desktop: Get Data -> each CSV, then in Model view "
              "drag relationships fact_sales[date_key] -> dim_date[date_key], "
              "fact_sales[product_sk] -> dim_product[product_sk] (or the "
              "natural *_key columns), etc. Star schema: single-direction "
              "filters from dimensions to the fact.\n")
    recon_md = ("# Warehouse reconciliation\n\n"
                f"{recon['grain']['statement']}\n\n"
                + _md_table(recon["summary"])
                + "\n\n## Star-schema referential-integrity tests\n\n"
                + _md_table(recon["ri_tests"]) + "\n")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, frame in dims.items():
            z.writestr(f"{name}.csv", safe_csv_bytes(frame))
        z.writestr("retail_measures.dax", retail_dax())
        z.writestr("source_to_target_mapping.csv", safe_csv_bytes(mapping))
        z.writestr("warehouse_reconciliation.csv",
                   safe_csv_bytes(recon["summary"]))
        z.writestr("warehouse_reconciliation.md", recon_md)
        z.writestr("star_schema_ri_tests.csv",
                   safe_csv_bytes(recon["ri_tests"]))
        z.writestr("README_warehouse.md", readme)
    return buf.getvalue()


def retail_dax() -> str:
    return """-- Aislewise — Retail & E-commerce Business Intelligence Platform (IntegrityIQ retail module) — DAX measures for Power BI
-- Table names assumed: fact_sales (fact), dim_date, dim_product, dim_customer, dim_region, dim_channel
-- Rename tables to match and every measure works unchanged.

Total Revenue = SUM ( fact_sales[revenue] )
Total Orders = DISTINCTCOUNT ( fact_sales[order_id] )
Units Sold = SUM ( fact_sales[quantity] )
Avg Order Value = DIVIDE ( [Total Revenue], [Total Orders] )
Customers = DISTINCTCOUNT ( fact_sales[customer_key] )

Revenue PY =
CALCULATE ( [Total Revenue], SAMEPERIODLASTYEAR ( dim_date[date] ) )

Revenue YoY % =
DIVIDE ( [Total Revenue] - [Revenue PY], [Revenue PY] )

Revenue Share % (of all products) =
DIVIDE ( [Total Revenue], CALCULATE ( [Total Revenue], REMOVEFILTERS ( dim_product ) ) )

Ad Spend = SUM ( fact_sales[ad_spend] )
Marketing ROI % = DIVIDE ( [Total Revenue] - [Ad Spend], [Ad Spend] ) * 100

Gross Margin % =
DIVIDE ( [Total Revenue] - SUM ( fact_sales[cost_total] ), [Total Revenue] ) * 100

-- Churn risk: customers whose last purchase is 90+ days before the latest date in the data
Customers At Risk =
VAR LastDataDate = MAX ( dim_date[date] )
RETURN
COUNTROWS (
    FILTER (
        VALUES ( fact_sales[customer_key] ),
        CALCULATE ( MAX ( fact_sales[date_key] ) ) <= VALUE ( FORMAT ( LastDataDate - 90, "yyyymmdd" ) )
    )
)
"""

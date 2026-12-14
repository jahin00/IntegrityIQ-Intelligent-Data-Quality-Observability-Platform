"""Deterministic retail sample for Aislewise, IntegrityIQ's retail module (v7).
Planted ground truth: December demand peak, Sylhet declining in Q4, a customer
cohort that churns after June, per-channel ad spend, and a few products with
critically low / excessive stock cover."""
import numpy as np
import pandas as pd

rng = np.random.default_rng(42)
CATALOG = [
    ("Wireless Earbuds", "Electronics", 1850), ("Bluetooth Speaker", "Electronics", 3200),
    ("Smart Watch", "Electronics", 4500), ("Phone Case", "Electronics", 450),
    ("USB-C Cable", "Electronics", 350), ("Power Bank 10000mAh", "Electronics", 1650),
    ("Men's Polo Shirt", "Fashion", 950), ("Women's Kurti", "Fashion", 1450),
    ("Denim Jeans", "Fashion", 1750), ("Sneakers", "Fashion", 2900),
    ("Handbag", "Fashion", 2200), ("Sunglasses", "Fashion", 850),
    ("Basmati Rice 5kg", "Grocery", 620), ("Soybean Oil 2L", "Grocery", 380),
    ("Lentils 1kg", "Grocery", 165), ("Tea 400g", "Grocery", 320),
    ("Honey 500g", "Grocery", 550), ("Spice Combo Pack", "Grocery", 480),
    ("Face Wash", "Beauty & Care", 420), ("Shampoo 340ml", "Beauty & Care", 380),
    ("Moisturiser", "Beauty & Care", 650), ("Lipstick", "Beauty & Care", 550),
    ("Electric Kettle", "Home & Living", 1550), ("LED Table Lamp", "Home & Living", 1150),
    ("Bedsheet Set", "Home & Living", 1350), ("Storage Box Set", "Home & Living", 780),
    ("Water Bottle 1L", "Sports & Fitness", 520), ("Yoga Mat", "Sports & Fitness", 1250),
    ("Dumbbell 5kg Pair", "Sports & Fitness", 2100), ("Resistance Bands", "Sports & Fitness", 640),
]
prod_names = [p[0] for p in CATALOG]
prod_cat = {p[0]: p[1] for p in CATALOG}
prod_price = {p[0]: p[2] for p in CATALOG}
prod_w = rng.uniform(0.4, 1.6, len(CATALOG)); prod_w /= prod_w.sum()

REGIONS = ["Dhaka", "Chattogram", "Khulna", "Rajshahi", "Sylhet", "Barishal"]
REGION_W = np.array([0.38, 0.20, 0.12, 0.11, 0.11, 0.08])
CHANNELS = ["Website", "Facebook", "Retail Store", "WhatsApp"]
CHANNEL_W = np.array([0.34, 0.33, 0.21, 0.12])
MONTHLY_SPEND = {"Website": 25000, "Facebook": 95000, "Retail Store": 0, "WhatsApp": 18000}
SEASON = {1: .82, 2: .85, 3: .92, 4: .95, 5: 1.0, 6: 1.02, 7: .98, 8: .97, 9: 1.0, 10: 1.05, 11: 1.18, 12: 1.38}
CUSTOMERS = [f"CUST-{i:04d}" for i in range(1, 321)]
CHURNERS = set(rng.choice(CUSTOMERS, size=70, replace=False))  # stop ordering after June

rows, oid = [], 100000
month_weights = np.array([SEASON[m] for m in range(1, 13)]); month_weights /= month_weights.sum()
for _ in range(5200):
    month = int(rng.choice(range(1, 13), p=month_weights))
    cust = str(rng.choice(CUSTOMERS))
    if cust in CHURNERS and month > 6:
        continue  # churned: no orders after June (dropping, not reassigning, keeps seasonality clean)
    day = int(rng.integers(1, 29))
    region = str(rng.choice(REGIONS, p=REGION_W))
    if region == "Sylhet" and month >= 10 and rng.random() < 0.5:  # planted Q4 decline
        region = "Dhaka"
    product = str(rng.choice(prod_names, p=prod_w))
    qty = int(rng.integers(1, 5))
    price = round(prod_price[product] * float(rng.uniform(0.9, 1.1)), 2)
    oid += 1
    rows.append({"order_id": f"ORD-{oid}", "order_date": f"2025-{month:02d}-{day:02d}",
                 "customer_id": cust, "product": product, "category": prod_cat[product],
                 "region": region, "channel": str(rng.choice(CHANNELS, p=CHANNEL_W)),
                 "quantity": qty, "unit_price": price, "total_amount": round(qty * price, 2),
                 "order_status": "Cancelled" if rng.random() < 0.03 else "Completed"})
df = pd.DataFrame(rows)
# allocate monthly channel spend evenly across that channel-month's lines
df["order_date"] = pd.to_datetime(df["order_date"])
df["_m"] = df["order_date"].dt.month
counts = df.groupby(["channel", "_m"]).size().rename("n").reset_index()
df = df.merge(counts, on=["channel", "_m"], how="left")
df["ad_spend_allocated"] = [round(MONTHLY_SPEND[c] / n, 2) if MONTHLY_SPEND[c] else 0.0
                            for c, n in zip(df["channel"], df["n"])]
# stock snapshot per product: mostly 2-4 months cover, a few critical, a few overstocked
units_pm = df[df["order_status"] == "Completed"].groupby("product")["quantity"].sum() / 12.0
cover = {}
names = list(units_pm.index)
for i, p in enumerate(names):
    cover[p] = 0.5 if i % 11 == 0 else (8.0 if i % 13 == 0 else float(rng.uniform(2, 4)))
df["stock_on_hand"] = [int(round(units_pm[p] * cover[p])) for p in df["product"]]
df = df.drop(columns=["_m", "n"]).sort_values("order_date").reset_index(drop=True)
df["order_date"] = df["order_date"].dt.strftime("%Y-%m-%d")
df.to_csv("retail_sample_orders.csv", index=False)
live = df[df["order_status"] == "Completed"]
print(f"rows={len(df)} live={len(live)} revenue={live['total_amount'].sum():,.2f} "
      f"customers={live['customer_id'].nunique()} churn_cohort={len(CHURNERS)}")
print("Sylhet last3 vs prior3:",
      live[live.region == 'Sylhet'].groupby(pd.to_datetime(live[live.region == 'Sylhet']['order_date']).dt.month)['total_amount'].sum().to_dict())

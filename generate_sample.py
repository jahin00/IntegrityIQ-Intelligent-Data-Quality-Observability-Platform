"""
Generate the built-in messy sample: 200 e-commerce orders with REALISTIC mess.
Every mess type maps to an IntegrityIQ check — this is your demo dataset.
Run: python generate_sample.py  ->  sample_messy_orders.csv
"""
import random
import numpy as np
import pandas as pd

random.seed(42); np.random.seed(42)

cities = ["Dhaka", "Chattogram", "Khulna", "Rajshahi", "Sylhet", "Cumilla"]
cats = ["Electronics", "Clothing", "Groceries", "Furniture", "Pharmacy"]
names = ["Rahim Uddin", "Fatema Akter", "Karim Islam", "Nusrat Jahan", "Tanvir Hasan",
         "Sharmin Sultana", "Arif Chowdhury", "Mim Akter", "Sabbir Rahman", "Priya Das"]

rows = []
for i in range(1, 201):
    cat = random.choice(cats)
    price = round(random.uniform(200, 8000), 2)
    qty = random.randint(1, 5)
    rows.append({
        "order_id": 1000 + i,
        "customer_name": random.choice(names),
        "email": f"customer{i}@example.com",
        "city": random.choice(cities),
        "category": cat,
        "product_price": price,
        "quantity": qty,
        "total_amount": round(price * qty, 2),
        "order_date": f"2026-{random.randint(1,10):02d}-{random.randint(1,28):02d}",
        "payment_method": random.choice(["bKash", "Card", "Cash on Delivery", "Nagad"]),
    })
df = pd.DataFrame(rows)

# ---- inject mess (documented, countable) ----
# 1. Missing values (~6% in 4 columns)
for col, n, seed in [("customer_name", 10, 21), ("email", 12, 22), ("product_price", 9, 23), ("order_date", 8, 24)]:
    idx = df.sample(n=n, random_state=seed).index
    df.loc[idx, col] = np.nan
# null-like strings instead of blanks
df.loc[df.sample(n=5, random_state=2).index, "city"] = "N/A"
df.loc[df.sample(n=4, random_state=3).index, "payment_method"] = "-"
# 2. Category inconsistency: case + whitespace variants
for i in df.sample(n=14, random_state=4).index:
    df.loc[i, "city"] = str(df.loc[i, "city"]).lower()
for i in df.sample(n=8, random_state=5).index:
    df.loc[i, "category"] = " " + str(df.loc[i, "category"]) + " "
# 3. Invalid: negative price, impossible quantity
df.loc[df.sample(n=4, random_state=6).index, "product_price"] = -999
df.loc[df.sample(n=3, random_state=7).index, "quantity"] = 0
# 4. Outliers: extra zero
for i in df.sample(n=5, random_state=8).index:
    df.loc[i, "total_amount"] = float(df.loc[i, "total_amount"]) * 10
# 5. Invalid emails
for i in df.sample(n=6, random_state=9).index:
    df.loc[i, "email"] = "not-an-email"
# 6. Future dates + one unparsable date
for i in df.sample(n=5, random_state=10).index:
    df.loc[i, "order_date"] = "2027-03-15"
df.loc[df.sample(n=1, random_state=11).index, "order_date"] = "32/13/2026"
# 7. Unsupported values in a numeric column (text in price)
df.loc[df.sample(n=3, random_state=12).index, "product_price"] = "free"
# 8. Exact duplicate rows
df = pd.concat([df, df.iloc[[10, 50, 120]]], ignore_index=True)

df.to_csv("sample_messy_orders.csv", index=False)
print(f"Wrote sample_messy_orders.csv: {len(df)} rows (incl. 3 duplicates), {df.shape[1]} cols")
print("Mess injected: missing ~39 + 9 null-like | case variants 14 | whitespace 8 | negatives 4 | qty=0 x3")
print("               outliers x5 | bad emails 6 | future dates 5 | bad date 1 | text-in-price 3 | duplicates 3")

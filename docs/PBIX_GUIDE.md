# Build the Power BI report by hand — from the Aislewise warehouse pack

Aislewise is the retail module of IntegrityIQ (Retail & E-commerce
Business Intelligence Platform); IntegrityIQ is the parent platform.

IntegrityIQ deliberately does **not** generate a `.pbix` (the format is
fragile to synthesise). This guide is the handoff: you build a real
3-page report in Power BI Desktop from the generated star schema + DAX, and
check every number against the app. All check values below come from the
bundled retail sample as computed by `retail_intel.py` — if your report
shows different numbers, the model is wrong, not the guide.

## 1. Get the pack

In the app: sidebar Data source → **Retail sample** →
**Certify & Publish → Aislewise → Inventory & Warehouse** →
download the **warehouse pack**. It contains 12 files:

`fact_sales.csv` · `dim_date.csv` · `dim_product.csv` · `dim_customer.csv` ·
`dim_region.csv` · `dim_channel.csv` · `retail_measures.dax` ·
`source_to_target_mapping.csv` · `warehouse_reconciliation.csv/.md` ·
`star_schema_ri_tests.csv` · `README_warehouse.md`

Unzip to a folder, e.g. `C:\IntegrityIQ\warehouse\`.

## 2. Import (Power Query)

Power BI Desktop → **Get data → Text/CSV** → import the six table CSVs
(`fact_sales` + five dims). In Power Query for each table:

- Set types explicitly: keys (`*_key`, `*_sk`, `date_key`, `order_id`) =
  Text (except `*_sk`/`date_key` = Whole Number), `quantity` = Whole Number,
  `unit_price`/`revenue`/`cost_total`/`ad_spend` = Decimal Number,
  `dim_date[date]` = Date.
- **Do not** let Power BI auto-create relationships or summarise keys:
  select each key column → Column tools → **Summarization: Don't summarize**.
- `cost_total` is empty on the retail sample (no cost column in source) —
  that is expected; Gross Margin % will be blank, and that is honest.

Expected row counts after load (check in Data view):

| Table | Rows |
|---|---:|
| fact_sales | 4,454 |
| dim_date | 336 |
| dim_product | 31 (30 products + Unknown −1) |
| dim_customer | 321 (320 customers + Unknown −1) |
| dim_region | 7 (6 regions + Unknown −1) |
| dim_channel | 5 (4 channels + Unknown −1) |

## 3. Relationships (Model view)

Create single-direction (dimension → fact) relationships on the natural
keys the DAX assumes:

- `dim_date[date_key]` → `fact_sales[date_key]`
- `dim_product[product_key]` → `fact_sales[product_key]`
- `dim_customer[customer_key]` → `fact_sales[customer_key]`
- `dim_region[region_key]` → `fact_sales[region_key]`
- `dim_channel[channel_key]` → `fact_sales[channel_key]`

Then: select `dim_date` → **Mark as date table** (date column `date`) so
time intelligence works. Hide the `*_sk` surrogate columns and fact key
columns from report view (keep them in the model — they prove the warehouse
design; the DAX uses natural keys).

## 4. Measures

Open `retail_measures.dax`, and create each measure on `fact_sales`
(Modeling → New measure, paste one at a time): Total Revenue, Total Orders,
Units Sold, Avg Order Value, Customers, Revenue PY, Revenue YoY %,
Revenue Share % (of all products), Ad Spend, Marketing ROI %,
Gross Margin %, Customers At Risk. Format: revenue/AOV/ad spend as currency
(2 dp or 0 dp — be consistent), percents as Percentage (1 dp).

**Check values with no filters applied — your report must show exactly:**

| Measure | Expected |
|---|---:|
| Total Revenue | **13,366,403.41** |
| Total Orders | **4,454** |
| Units Sold | **11,114** |
| Avg Order Value | **3,000.99** |
| Customers | **320** |
| Ad Spend | **1,610,880.65** (= 289,924.71 + 1,111,895.03 + 209,060.91; Retail Store spend 0) |
| Marketing ROI % (overall) | **729.8%** — verify: (13,366,403.41 − 1,610,880.65) / 1,610,880.65 |
| Gross Margin % | blank (no cost data — do not invent one) |
| Customers At Risk | **72** — see note below |

> **Customers At Risk note (read before demoing):** the DAX measure counts
> customers whose last purchase is 90+ days before the latest date
> (2025-12-28) = **72**. The app's churn model is stricter — High risk is
> recency over 162 days = **70 customers / 1,434,842.93 revenue at risk**.
> Both are correct under their own definition; say which one you are
> showing. If you want them to match, change `90` in the DAX to `162` and
> the measure will read 70.

## 5. Page 1 — Executive

- Cards: Total Revenue, Total Orders, Avg Order Value, Customers,
  Marketing ROI %.
- Line/column chart: Total Revenue by `dim_date[year_month]` (sort by
  year_month). Check: **Dec 2025 = 1,317,885.04**, the peak month;
  Jan 2025 = 984,555.00.
- Bar chart: Total Revenue by `dim_region[region_key]`. Check the story
  with a visual-level check in the app: Sylhet last-3m 198,887.52 vs prior
  288,234.46 = **−31.0%** (2025-10–12 vs 2025-07–09). Reproduce with two
  cards filtered on year_month ranges, or a small table — do not hard-code
  the −31.0% as text without the filtered values beside it.
- Slicers: year_month, region, channel, category.

## 6. Page 2 — Product

- Table/bar: Total Revenue + Revenue Share % by `dim_product[product_key]`.
  Check top rows: **Smart Watch 1,868,691.50 (14.0%)**, Bluetooth Speaker
  1,070,016.79 (8.0%), Sneakers 991,031.27 (7.4%), Power Bank 10000mAh
  973,905.10 (7.3%).
- Bar: Total Revenue by `dim_product[category]`. Check: **Electronics
  4,998,180.94 (37.4%)**, Fashion 3,452,159.92 (25.8%), Home & Living
  2,243,026.22 (16.8%).
- Seasonality check (table by `dim_date[month]`): December revenue
  1,317,885.04 is index **118** vs the average month (=100) in the app.
  Power BI shows the revenue; the index is the app's calculation — label it
  as such if you display it.

## 7. Page 3 — Customer & Channel

- Cards: Customers (320), Customers At Risk (72 by DAX definition — see
  note), plus a text box stating the app's High-risk figure: **70 customers,
  1,434,842.93 past revenue, no order in over 162 days**.
- Table: Total Revenue, Total Orders, Marketing ROI % by
  `dim_channel[channel_key]`. Check: Website revenue 4,567,510.51, ROI
  **1,475.4%**; WhatsApp 1,547,022.55, ROI **640.0%**; Facebook
  4,323,319.15, ROI **288.8%**; Retail Store 2,928,551.20, ROI blank
  (no ad spend — correct, not an error).
- Optional: revenue by region table to support the Sylhet story.

## 8. Finish and save evidence

1. Page titles + a footer text box: "Source: IntegrityIQ warehouse pack
   (retail sample, synthetic). Fact grain: one row per order — 4,454 fact
   rows = 4,454 distinct order_ids. Reconciliation: 4,589 source =
   4,454 fact + 135 cancelled excluded, unexplained 0."
2. Save as `IntegrityIQ_Aislewise.pbix` beside the pack (Aislewise is the
   IntegrityIQ retail module).
3. Screenshot each page + Model view → `docs/img/pbix-01-executive.png`,
   `pbix-02-product.png`, `pbix-03-customer-channel.png`,
   `pbix-04-model.png`.
4. Re-check every number in §4–§7 against the screenshots before using
   them anywhere (CV, portfolio, interview). If a number moved, find out
   why — usually an auto-relationship, a summarised key, or a filter left on.

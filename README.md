# Competitor Pricing & Promotion Tracker

An automated daily Competitive Intelligence & Pricing ETL pipeline tracking **40 canonical Smartphone & Tablet SKUs** across **3 major Vietnamese retailers** (**Tiki**, **CellphoneS**, and **FPT Shop**) via their Public JSON/GraphQL APIs. Clean daily snapshots load idempotently into **PostgreSQL**, record operational run health in `etl_run_logs`, export static charts and `summary.json`, and feed analytical SQL views powering a 2-page **Power BI `.pbip` Dashboard** for Pricing and Category Management teams.

**Tech Stack:** `Python 3.13` · `Pandas` · `Matplotlib` · `SQLAlchemy` · `PostgreSQL` · `SQL Window Views` · `Power BI (TMDL / PBIR)` · `GitHub Actions` · `pytest`

---

## 1. Architecture & Class Design

```mermaid
flowchart LR
    API["Retailer Public APIs: Tiki, CellphoneS, FPT Shop"] -->|"requests + Retry + time.sleep"| SCR["pricing_tracker.scrapers"]
    MAP["data/external/sku_mapping.csv"] -->|"Canonical SKU IDs / Slugs"| SCR
    SCR -->|"Immutable JSON Snapshot"| RAW["data/raw/YYYY-MM-DD/"]
    RAW -->|"Read-only RawSnapshotLoader"| CLN["pricing_tracker.cleaner (PriceCleaner)"]
    MAP -->|"validate='many_to_one'"| CLN
    CLN -->|"Clean CSV Snapshot"| PROC["data/processed/"]
    CLN -->|"Validated DataFrames"| LDR["pricing_tracker.loader (PostgresLoader)"]
    LDR -->|"UPSERT + etl_run_logs"| PG["PostgreSQL"]
    PG -->|"Analytical Views"| VW["sql/analytics_views.sql"]
    VW -->|"Import Mode"| PBI["Power BI 2-Page Dashboard"]
    CLN -->|"In-stock KPIs"| ANL["pricing_tracker.analyzer (PricingAnalyzer)"]
    ANL -->|"summary.json"| OUT["outputs/"]
    ANL -->|"PNG charts (150 dpi)"| VIZ["pricing_tracker.visualizer (PricingVisualizer)"]
```

### Class Architecture

| Class | File | Responsibility |
|---|---|---|
| `PricingTrackerError` (+ 5 subclasses) | [src/pricing_tracker/base.py](src/pricing_tracker/base.py) | Typed exception hierarchy (`ConfigError`, `ScraperError`, `MissingColumnError`, `DataValidationError`, `DatabaseLoadError`) caught cleanly by `run.py`. |
| `BaseScraper(ABC)` | [src/pricing_tracker/base.py](src/pricing_tracker/base.py) | Abstract base scraper centralizing HTTP retry sessions, timeouts, rate limiting, and immutable raw JSON archiving. |
| `PipelineConfig` | [src/pricing_tracker/config.py](src/pricing_tracker/config.py) | Loads and validates `config.yaml` paths, thresholds, and retailer settings via `@classmethod from_yaml()`. |
| `TikiScraper`, `CellphoneSScraper`, `FptShopScraper` | [src/pricing_tracker/scrapers.py](src/pricing_tracker/scrapers.py) | Concrete retailer scrapers implementing Public JSON/GraphQL fetch and normalization logic. |
| `RawSnapshotLoader` | [src/pricing_tracker/scrapers.py](src/pricing_tracker/scrapers.py) | Read-only loader for replaying immutable JSON snapshots from `data/raw/` offline. |
| `CleaningReport` | [src/pricing_tracker/cleaner.py](src/pricing_tracker/cleaner.py) | Immutable dataclass tracking row counts, missing/invalid values, duplicates, standardization, and orphan keys. |
| `PriceCleaner` | [src/pricing_tracker/cleaner.py](src/pricing_tracker/cleaner.py) | Pure, immutable cleaner validating schema, filtering anomalies, deduplicating, computing discounts, and merging SKU mappings. |
| `PostgresLoader` | [src/pricing_tracker/loader.py](src/pricing_tracker/loader.py) | Manages SQLAlchemy engine from `DATABASE_URL`, runs SQL DDL/views, executes idempotent `UPSERT`, and writes `etl_run_logs`. |
| `PricingAnalyzer` | [src/pricing_tracker/analyzer.py](src/pricing_tracker/analyzer.py) | Computes in-stock market benchmarks, Price Index, win rates, price-tier summaries, and exports `outputs/summary.json`. |
| `PricingPipeline` | [src/pricing_tracker/analyzer.py](src/pricing_tracker/analyzer.py) | Composes all collaborators via `__init__` to orchestrate `--stage` execution (`extract`, `clean`, `load`, `analyze`, `visualize`, `all`). |
| `PricingVisualizer` | [src/pricing_tracker/visualizer.py](src/pricing_tracker/visualizer.py) | Exports 150-dpi static PNG charts to `outputs/charts/` using matplotlib's non-interactive `Agg` backend. |

---

## 2. KPI Dictionary ([sql/analytics_views.sql](sql/analytics_views.sql))

| View | Key Metrics | Formula / Logic |
|---|---|---|
| `vw_daily_price_metrics` | **Discount Depth (%)**, **Price Index**, **Lowest Price**, **Gap to Min (%)**, **Price Tier**, **Price Change Flag** | `market_avg_price` and `market_min_price` use `FILTER (WHERE f.is_in_stock)` so OOS listings do not skew benchmarks; `price_tier` buckets `Budget` (`< 7M`), `Mid-range` (`7M–15M`), `Flagship` (`>= 15M`); `LAG(sale_price)` flags `FIRST_SEEN`, `INCREASE`, `DECREASE`, `UNCHANGED`. |
| `vw_fake_discount_alerts` | **Fake Discount Flag** | Flags `TRUE` when `original_price` jumps `>= 5%` vs. 7-day rolling calendar minimum (`RANGE BETWEEN INTERVAL '7 days'`), headline `discount_pct` increases, and `sale_price >= 98%` of 14-day rolling calendar average (`RANGE BETWEEN INTERVAL '14 days'`). |
| `vw_oos_summary` | **OOS Rate (%)**, **Max OOS Streak** | `oos_days / observed_days × 100` plus longest consecutive calendar-day out-of-stock streak via Gaps-and-Islands (`crawl_date - ROW_NUMBER()`). |

---

## 3. Key Market Findings (5-Day Aggregate: `2026-12-20` to `2026-12-25`, 455 Rows / 40 SKUs)

Source: `outputs/summary.json` generated offline via `python run.py --stage all --from-raw all --skip-db` across **5 observed crawl dates** (`2026-12-20`, `2026-12-22`, `2026-12-23`, `2026-12-24`, `2026-12-25`; `CleaningReport`: `819` raw rows deduplicated of `364` same-day re-crawl duplicates to `455` clean rows, `0` missing, `0` invalid, `0` orphan keys):

- **Price Dynamics (`price_changes`):** Out of `455` SKU-retailer observations, `91` are `FIRST_SEEN` baseline entries, `324` (`71.2%`) remained `UNCHANGED`, **`20` recorded price `INCREASE`s**, and **`20` recorded price `DECREASE`s**. Overall average headline discount is **`12.90%`** with **`0.66%`** OOS rate (`3/455` rows, all on CellphoneS).
- **Retailer Price Position (In-Stock):**
  - **Tiki (`95` obs, `0.0%` OOS):** lowest average Price Index (**`99.94`**), **`57.89%`** Lowest-Price Win Rate, **`5.80%`** avg gap to minimum, **`11.23%`** avg discount.
  - **FPT Shop (`200` obs, `0.0%` OOS):** **`99.99`** Price Index, highest **Lowest-Price Win Rate (`59.50%`)**, **`3.73%`** avg gap to minimum, deepest headline discount (**`14.06%`**).
  - **CellphoneS (`160` obs / `157` in-stock, `1.88%` OOS):** **`100.05`** Price Index, **`46.50%`** Lowest-Price Win Rate, tightest avg gap to minimum (**`2.94%`**), **`12.43%`** avg discount.
- **Discount Depth by Price Tier & Brand:**
  - **Mid-range (`7M–15M VND`):** deepest tier discount at **`14.16%`** (`121` obs, `13` SKUs, avg sale `10.74M VND`), ahead of **Budget (`< 7M`)** at **`13.86%`** (`86` obs, `7` SKUs, avg sale `5.14M VND`) and **Flagship (`>= 15M`)** at **`11.95%`** (`248` obs, `24` SKUs, avg sale `28.98M VND`).
  - **Xiaomi** leads average markdowns (**`17.35%`**, avg sale `10.12M VND`), followed by **Samsung** (**`16.04%`**, `15.03M VND`), **OPPO** (**`9.29%`**, `26.26M VND`), and **Apple** (**`5.90%`**, `31.79M VND`).
- **Peak Price Dispersion:** `OPPO-FINDX9S-12-256` recorded the widest in-stock spread at **`41.17%`** (`19.12M` to `26.99M VND` on `2026-12-22`), maintaining a **`35.94%`** gap (`19.12M` to `25.99M VND`) across the other 4 crawl dates.

---

## 4. Data Quality & Operational Reliability

- **Immutable Raw Layer:** Every live crawl writes a timestamped snapshot under `data/raw/YYYY-MM-DD/`; offline replays via `--from-raw` read those files without modifying them.
- **Defect Handling (`PriceCleaner`):** Separately validates empty frames (`DataValidationError`), missing required columns (`MissingColumnError`), and all-null columns (`DataValidationError`). Drops rows with null/non-numeric prices, `price <= 0`, `sale_price < min_valid_price_vnd`, or `sale_price > original_price`, deduplicates on `(canonical_sku_id, retailer_id, crawl_date)`, and logs `left/right/merged` and orphan SKU counts.
- **Operational Logging (`etl_run_logs`):** Each database-enabled run inserts one row per retailer recording `expected_skus`, `scraped_rows`, `cleaned_rows`, `dropped_anomalies`, `coverage_pct`, `status` (`SUCCESS` when `coverage_pct >= min_coverage_pct`, else `PARTIAL`), and `duration_sec`.
- **Public API Limitations:** Public JSON/GraphQL endpoints reflect catalog/list prices at crawl time and do not capture member-only vouchers, flash-sale coupons, or checkout payment promos; FPT Shop relies on paginated category search (`max_pages_per_category: 6`), so unlisted SKUs require pagination tuning.

---

## 5. Pricing Decision Playbook (KPI-Driven Action Matrix)

| KPI Signal | Market Interpretation | Recommended Pricing Action |
|---|---|---|
| `Price Index < 95` (`>= 5%` below market avg) | Aggressive competitor flash voucher or platform subsidy undercutting market equilibrium | Match net price via time-boxed voucher or bundle value-add instead of cutting permanent list price |
| `price_change_pct <= -5%` across `>= 2` retailers | Broad market markdown or lifecycle price reset | Re-benchmark target retail price, check vendor rebate support, and align before traffic share erodes |
| `is_fake_discount = TRUE` | Competitor inflated `original_price` before a campaign while keeping effective `sale_price` flat | Hold margin—avoid reactive discounting and emphasize transparent net pricing |
| `is_in_stock = FALSE` & `max_oos_streak_days >= 3` | Sustained rival supply constraint creating temporary unmet demand | Pause deep promotional cuts on that SKU, recapture 2–3% margin, and reallocate paid search budget |

---

## 6. Power BI Dashboard (2-Page Pricing Monitor)

![Power BI Star Schema Data Model](powerbi/screenshots/data_model_star_schema.png)

![Page 1: Market Price Position & Index](powerbi/screenshots/page1_market_position.png)

![Page 2: Price History & Promotion Alerts](powerbi/screenshots/page2_price_alerts.png)

Built in Git-friendly PBIP format (TMDL + PBIR) importing `dim_products`, all 3 analytical views, a dynamic `dim_date` calendar, and 17 DAX measures ([powerbi/measures.dax](powerbi/measures.dax); setup details in [powerbi/powerbi_build_guide.md](powerbi/powerbi_build_guide.md)).

---

## 7. Quickstart

1. **Set up Python environment & run offline tests (18/18 pass):**
   ```bash
   python -m venv .venv
   # Windows PowerShell: .venv\Scripts\Activate.ps1
   # macOS/Linux: source .venv/bin/activate
   pip install -r requirements.txt
   pytest -v
   ```
2. **Configure PostgreSQL:** Create database `pricing_tracker`, copy `.env.example` to `.env`, and set `DATABASE_URL` (`run.py` applies schema and views automatically).
3. **Run the CLI pipeline (`run.py`):**
   ```bash
   # Full live ETL: extract -> clean -> load -> analyze -> visualize
   python run.py --stage all

   # Replay offline from a single raw snapshot date without calling APIs or DB
   python run.py --stage all --from-raw 2026-12-25 --skip-db

   # Replay and aggregate across all available snapshot dates
   python run.py --stage all --from-raw all --skip-db

   # Run a specific stage
   python run.py --stage analyze --from-raw 2026-12-25 --skip-db
   ```
4. **Open & Refresh Power BI:** Open [powerbi/Competitor_Pricing_Tracker.pbip](powerbi/Competitor_Pricing_Tracker.pbip) in Power BI Desktop and click **Home → Refresh**.

---

## 8. Repository Structure

```text
competitor-pricing-tracker/
├── .github/workflows/daily_crawl.yml       # CI pytest on push + manual workflow_dispatch (cron-ready)
├── data/
│   ├── external/sku_mapping.csv            # Master catalog mapping 40 SKUs across 3 retailers
│   ├── raw/                                # Immutable raw JSON snapshots (gitignored)
│   └── processed/                          # Daily cleaned CSV snapshots (gitignored)
├── outputs/                                # Generated summary.json, charts/*.png, pipeline.log (gitignored)
├── powerbi/                                # PBIP (TMDL + PBIR), measures.dax, build guide, screenshots
├── sql/
│   ├── schema.sql                          # dim_products, fact_daily_prices, etl_run_logs DDL
│   └── analytics_views.sql                 # vw_daily_price_metrics, vw_fake_discount_alerts, vw_oos_summary
├── src/pricing_tracker/
│   ├── __init__.py                         # Thin public facade (__all__)
│   ├── base.py                             # PricingTrackerError hierarchy & BaseScraper(ABC)
│   ├── config.py                           # PipelineConfig YAML loader & validator
│   ├── scrapers.py                         # Tiki, CellphoneS, FPT Shop scrapers & RawSnapshotLoader
│   ├── cleaner.py                          # CleaningReport & immutable PriceCleaner
│   ├── loader.py                           # PostgresLoader (UPSERT + etl_run_logs)
│   ├── analyzer.py                         # PricingAnalyzer & composed PricingPipeline
│   └── visualizer.py                       # PricingVisualizer (150-dpi static PNG charts)
├── tests/
│   ├── fixtures/                           # Small (< 100 KB) offline CSV/JSON/YAML fixtures
│   ├── test_scrapers.py                    # Scraper parsing & RawSnapshotLoader tests
│   ├── test_cleaner.py                     # CleaningReport, immutability & 3 mandatory edge cases
│   ├── test_analyzer.py                    # Hand-calculated in-stock KPIs, summary & chart tests
│   └── test_pipeline.py                    # Config validation, facade & offline E2E pipeline tests
├── config.yaml                             # Relative paths, thresholds, HTTP & retailer configs
├── requirements.txt                        # Pinned Python dependencies (==)
├── run.py                                  # Single root CLI entrypoint (argparse)
├── .env.example                            # DATABASE_URL template
└── README.md
```

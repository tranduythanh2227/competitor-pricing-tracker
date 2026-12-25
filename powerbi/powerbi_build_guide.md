# Power BI Project (`.pbip`) Setup & Operations Guide

Operational runbook for opening `Competitor_Pricing_Tracker.pbip`, connecting to PostgreSQL, running daily refreshes, migrating to Cloud PostgreSQL, and exporting `.pbix` packages.

---

## 1. Prerequisites & Preview Features

1. **Power BI Desktop (2024+)** with PBIP, TMDL, and PBIR support enabled:
   - Go to **File → Options and settings → Options → Preview features** and enable:
     - `Power BI project (.pbip) save option`
     - `Store semantic model using TMDL format`
     - `Store reports using enhanced metadata format (PBIR)`
   - Restart Power BI Desktop after enabling.
2. **PostgreSQL Service Running:**
   - Ensure PostgreSQL is accepting connections on `localhost:5432` and database `pricing_tracker` exists (on Windows, verify service `postgresql-x64-18` is `Running`; set Startup Type to `Automatic` for daily local runs).
   - Run `python src/main.py` at least once so `dim_products`, `fact_daily_prices`, and all 3 analytical views are populated.

---

## 2. First-Time Open & Credential Setup

1. Open `powerbi/Competitor_Pricing_Tracker.pbip` directly in **Power BI Desktop** (or via **File → Open report → Browse this device** and select **Power BI Project Files (*.pbip)**).
2. On the **Home** ribbon, click **Refresh**.
3. In the **PostgreSQL database** dialog, select the **Database** tab:
   - Enter your PostgreSQL username (e.g., `postgres`) and password, then click **Connect**.
   - Credentials are stored locally by Power BI Desktop and are never written into TMDL files.
4. **Local SSL Warning:** If connecting to local PostgreSQL without SSL, Power BI prompts *"We were unable to connect to the data source using an encrypted connection."* Click **OK** to allow an unencrypted connection for `localhost` only.
5. **Privacy Levels:** If prompted, select **Private** for `localhost:5432` and click **Save**.
6. Wait for Import refresh to load `dim_products`, `vw_daily_price_metrics`, `vw_fake_discount_alerts`, `vw_oos_summary`, rebuild `dim_date`, and recalculate all 17 DAX measures.

---

## 3. Daily Refresh Runbook & Troubleshooting

- **Import Mode Behavior:** Power BI imports from PostgreSQL views (not local CSV files), so visuals do not auto-refresh after the Python ETL completes.
- **Daily Sequence:**
  1. Run `.venv\Scripts\python.exe src\main.py` (safe to re-run on the same day; `fact_daily_prices` uses `ON CONFLICT DO UPDATE`).
  2. Open `powerbi/Competitor_Pricing_Tracker.pbip` and click **Home → Refresh** (saved credentials are reused automatically).
- **Troubleshooting (`Connection refused`):** Verify the PostgreSQL service is `Running`. If the service was `Stopped` during the Python run, `src/main.py` saves raw JSON and processed CSV snapshots locally before failing at the database load step.

---

## 4. Migrating to Cloud PostgreSQL (Neon / Supabase)

No table queries need manual edits—all 4 PostgreSQL queries reference the shared `Server` and `Database` Power Query parameters:

1. In Power BI Desktop, go to **Home → Transform data → Edit parameters**.
2. Update `Server` (e.g., `<host>:5432`) and `Database`, then click **Close & Apply** and **Refresh** (cloud databases enforce SSL by default).
3. Publish to **Power BI Service** and configure **Scheduled Refresh** (no On-Premises Data Gateway required).
4. In GitHub (**Settings → Secrets and variables → Actions**), add your Cloud `DATABASE_URL` secret and uncomment the `schedule:` block in `.github/workflows/daily_crawl.yml` for hands-free daily crawls.

---

## 5. Exporting to `.pbix`

1. After refreshing and verifying both report pages, click **File → Save As**.
2. Set **Save as type** to **Power BI Files (*.pbix)** and save as `Competitor_Pricing_Tracker.pbix`.
3. `.pbix` files are excluded via `.gitignore` to keep the Git repository lightweight; commit `.pbip` TMDL/PBIR sources instead.

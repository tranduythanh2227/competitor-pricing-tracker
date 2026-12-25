-- PostgreSQL Schema for Competitor Pricing & Promotion Tracker
-- Grain of fact_daily_prices: 1 row per (canonical_sku_id, retailer_id, crawl_date)

CREATE TABLE IF NOT EXISTS dim_products (
    canonical_sku_id VARCHAR(64) PRIMARY KEY,
    brand            VARCHAR(100) NOT NULL,
    model_name       VARCHAR(255) NOT NULL,
    category         VARCHAR(100) NOT NULL,
    spec_variant     VARCHAR(150) NOT NULL,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS fact_daily_prices (
    canonical_sku_id VARCHAR(64) NOT NULL REFERENCES dim_products(canonical_sku_id),
    retailer_id      VARCHAR(50) NOT NULL,
    crawl_date       DATE NOT NULL,
    original_price   NUMERIC(14, 2) NOT NULL CHECK (original_price > 0),
    sale_price       NUMERIC(14, 2) NOT NULL CHECK (sale_price > 0 AND sale_price <= original_price),
    discount_pct     NUMERIC(5, 2) NOT NULL CHECK (discount_pct >= 0 AND discount_pct <= 100),
    is_in_stock      BOOLEAN NOT NULL,
    product_url      TEXT,
    crawled_at       TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (canonical_sku_id, retailer_id, crawl_date)
);

CREATE INDEX IF NOT EXISTS idx_fact_daily_prices_crawl_date
    ON fact_daily_prices (crawl_date);

CREATE INDEX IF NOT EXISTS idx_fact_daily_prices_retailer_date
    ON fact_daily_prices (retailer_id, crawl_date);

CREATE INDEX IF NOT EXISTS idx_dim_products_brand_category
    ON dim_products (brand, category);

CREATE TABLE IF NOT EXISTS etl_run_logs (
    run_id            BIGSERIAL PRIMARY KEY,
    crawl_date        DATE NOT NULL,
    retailer_id       VARCHAR(50) NOT NULL,
    expected_skus     INTEGER NOT NULL CHECK (expected_skus >= 0),
    scraped_rows      INTEGER NOT NULL CHECK (scraped_rows >= 0),
    cleaned_rows      INTEGER NOT NULL CHECK (cleaned_rows >= 0),
    dropped_anomalies INTEGER NOT NULL CHECK (dropped_anomalies >= 0),
    coverage_pct      NUMERIC(5, 2) NOT NULL CHECK (coverage_pct >= 0 AND coverage_pct <= 100),
    status            VARCHAR(20) NOT NULL,
    duration_sec      NUMERIC(10, 2) NOT NULL CHECK (duration_sec >= 0),
    executed_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_etl_run_logs_crawl_date
    ON etl_run_logs (crawl_date, retailer_id);

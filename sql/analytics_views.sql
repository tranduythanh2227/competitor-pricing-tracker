-- Analytical Views for Competitor Pricing & Promotion Tracker (PostgreSQL)
-- Views:
--   1. vw_daily_price_metrics  : Discount Depth, Price Index, Price Change Flag (LAG)
--   2. vw_fake_discount_alerts : Fake Discount Detection (7d list-price jump vs 14d avg sale)
--   3. vw_oos_summary          : Out-of-Stock Rate & Max Consecutive OOS Streak

CREATE OR REPLACE VIEW vw_daily_price_metrics AS
WITH base_prices AS (
    SELECT
        f.canonical_sku_id,
        p.brand,
        p.model_name,
        p.category,
        p.spec_variant,
        f.retailer_id,
        f.crawl_date,
        f.original_price,
        f.sale_price,
        f.discount_pct,
        f.is_in_stock,
        f.product_url,
        f.crawled_at,
        AVG(f.sale_price) FILTER (WHERE f.is_in_stock) OVER (
            PARTITION BY f.canonical_sku_id, f.crawl_date
        ) AS market_avg_price,
        MIN(f.sale_price) FILTER (WHERE f.is_in_stock) OVER (
            PARTITION BY f.canonical_sku_id, f.crawl_date
        ) AS market_min_price,
        COUNT(*) OVER (
            PARTITION BY f.canonical_sku_id, f.crawl_date
        ) AS retailers_observed,
        LAG(f.sale_price) OVER (
            PARTITION BY f.canonical_sku_id, f.retailer_id
            ORDER BY f.crawl_date
        ) AS prev_sale_price
    FROM fact_daily_prices AS f
    INNER JOIN dim_products AS p
        ON f.canonical_sku_id = p.canonical_sku_id
)
SELECT
    canonical_sku_id,
    brand,
    model_name,
    category,
    spec_variant,
    retailer_id,
    crawl_date,
    original_price,
    sale_price,
    discount_pct,
    is_in_stock,
    product_url,
    crawled_at,
    ROUND(market_avg_price, 2) AS market_avg_price,
    market_min_price,
    retailers_observed,
    ROUND(sale_price / NULLIF(market_avg_price, 0) * 100.0, 2) AS price_index,
    prev_sale_price,
    sale_price - prev_sale_price AS price_change_vnd,
    ROUND(
        (sale_price - prev_sale_price) / NULLIF(prev_sale_price, 0) * 100.0,
        2
    ) AS price_change_pct,
    CASE
        WHEN prev_sale_price IS NULL THEN 'FIRST_SEEN'
        WHEN sale_price > prev_sale_price THEN 'INCREASE'
        WHEN sale_price < prev_sale_price THEN 'DECREASE'
        ELSE 'UNCHANGED'
    END AS price_change_flag,
    CASE
        WHEN is_in_stock AND market_min_price IS NOT NULL AND sale_price = market_min_price
        THEN TRUE
        ELSE FALSE
    END AS is_lowest_price,
    ROUND(
        (sale_price - market_min_price) / NULLIF(market_min_price, 0) * 100.0,
        2
    ) AS gap_to_min_pct,
    CASE
        WHEN sale_price < 7000000 THEN 'Budget'
        WHEN sale_price < 15000000 THEN 'Mid-range'
        ELSE 'Flagship'
    END AS price_tier
FROM base_prices;


CREATE OR REPLACE VIEW vw_fake_discount_alerts AS
WITH rolling_baseline AS (
    SELECT
        f.canonical_sku_id,
        p.brand,
        p.model_name,
        p.category,
        p.spec_variant,
        f.retailer_id,
        f.crawl_date,
        f.original_price,
        f.sale_price,
        f.discount_pct,
        f.is_in_stock,
        MIN(f.original_price) OVER (
            PARTITION BY f.canonical_sku_id, f.retailer_id
            ORDER BY f.crawl_date
            RANGE BETWEEN INTERVAL '7 days' PRECEDING AND INTERVAL '1 day' PRECEDING
        ) AS prev_7d_min_original_price,
        AVG(f.sale_price) OVER (
            PARTITION BY f.canonical_sku_id, f.retailer_id
            ORDER BY f.crawl_date
            RANGE BETWEEN INTERVAL '14 days' PRECEDING AND INTERVAL '1 day' PRECEDING
        ) AS prev_14d_avg_sale_price,
        LAG(f.discount_pct) OVER (
            PARTITION BY f.canonical_sku_id, f.retailer_id
            ORDER BY f.crawl_date
        ) AS prev_discount_pct
    FROM fact_daily_prices AS f
    INNER JOIN dim_products AS p
        ON f.canonical_sku_id = p.canonical_sku_id
)
SELECT
    canonical_sku_id,
    brand,
    model_name,
    category,
    spec_variant,
    retailer_id,
    crawl_date,
    original_price,
    sale_price,
    discount_pct,
    is_in_stock,
    prev_7d_min_original_price,
    ROUND(prev_14d_avg_sale_price, 2) AS prev_14d_avg_sale_price,
    ROUND(
        (original_price - prev_7d_min_original_price)
        / NULLIF(prev_7d_min_original_price, 0) * 100.0,
        2
    ) AS original_price_jump_pct,
    ROUND(
        (sale_price - prev_14d_avg_sale_price)
        / NULLIF(prev_14d_avg_sale_price, 0) * 100.0,
        2
    ) AS sale_vs_14d_avg_pct,
    CASE
        WHEN prev_7d_min_original_price IS NOT NULL
         AND prev_14d_avg_sale_price IS NOT NULL
         AND original_price >= prev_7d_min_original_price * 1.05
         AND discount_pct > COALESCE(prev_discount_pct, 0)
         AND sale_price >= prev_14d_avg_sale_price * 0.98
        THEN TRUE
        ELSE FALSE
    END AS is_fake_discount
FROM rolling_baseline;


CREATE OR REPLACE VIEW vw_oos_summary AS
WITH oos_obs AS (
    SELECT
        canonical_sku_id,
        retailer_id,
        crawl_date,
        crawl_date - (
            ROW_NUMBER() OVER (
                PARTITION BY canonical_sku_id, retailer_id
                ORDER BY crawl_date
            )
        )::INT AS island_key
    FROM fact_daily_prices
    WHERE is_in_stock = FALSE
),
oos_streaks AS (
    SELECT
        canonical_sku_id,
        retailer_id,
        COUNT(*) AS streak_days
    FROM oos_obs
    GROUP BY canonical_sku_id, retailer_id, island_key
),
max_streaks AS (
    SELECT
        canonical_sku_id,
        retailer_id,
        MAX(streak_days) AS max_oos_streak_days
    FROM oos_streaks
    GROUP BY canonical_sku_id, retailer_id
),
agg_oos AS (
    SELECT
        canonical_sku_id,
        retailer_id,
        COUNT(*) AS observed_days,
        SUM(CASE WHEN is_in_stock = FALSE THEN 1 ELSE 0 END) AS oos_days,
        SUM(CASE WHEN is_in_stock = TRUE THEN 1 ELSE 0 END) AS in_stock_days,
        ROUND(
            100.0 * SUM(CASE WHEN is_in_stock = FALSE THEN 1 ELSE 0 END)
            / NULLIF(COUNT(*), 0),
            2
        ) AS oos_rate_pct,
        MAX(crawl_date) AS last_crawl_date
    FROM fact_daily_prices
    GROUP BY canonical_sku_id, retailer_id
)
SELECT
    a.canonical_sku_id,
    p.brand,
    p.model_name,
    p.category,
    p.spec_variant,
    a.retailer_id,
    a.observed_days,
    a.oos_days,
    a.in_stock_days,
    a.oos_rate_pct,
    COALESCE(ms.max_oos_streak_days, 0) AS max_oos_streak_days,
    a.last_crawl_date
FROM agg_oos AS a
INNER JOIN dim_products AS p
    ON a.canonical_sku_id = p.canonical_sku_id
LEFT JOIN max_streaks AS ms
    ON a.canonical_sku_id = ms.canonical_sku_id
   AND a.retailer_id = ms.retailer_id;

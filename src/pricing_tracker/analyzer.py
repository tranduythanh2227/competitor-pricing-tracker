"""Market KPI analyzer and composed end-to-end PricingPipeline orchestrator."""

from __future__ import annotations

from datetime import datetime
import json
import logging
from pathlib import Path
import time
from typing import Any

import numpy as np
import pandas as pd

from .base import (
    BaseScraper,
    DataValidationError,
    MissingColumnError,
    VN_TZ,
)
from .cleaner import PriceCleaner
from .config import PipelineConfig
from .loader import PostgresLoader
from .scrapers import RawSnapshotLoader
from .visualizer import PricingVisualizer

logger = logging.getLogger(__name__)

_ANALYZER_REQUIRED_COLS: tuple[str, ...] = (
    "canonical_sku_id",
    "brand",
    "model_name",
    "retailer_id",
    "crawl_date",
    "original_price",
    "sale_price",
    "discount_pct",
    "is_in_stock",
)


class PricingAnalyzer:
    """Computes competitive pricing KPIs, market summaries, and JSON reports."""

    def __init__(
        self,
        budget_max_vnd: float = 7_000_000.0,
        midrange_max_vnd: float = 15_000_000.0,
    ) -> None:
        """Initialize analyzer price-tier boundaries.

        Args:
            budget_max_vnd: Exclusive upper threshold for Budget tier in VND.
            midrange_max_vnd: Exclusive upper threshold for Mid-range tier in VND.
        """
        self.budget_max_vnd = float(budget_max_vnd)
        self.midrange_max_vnd = float(midrange_max_vnd)

    def _classify_tier(self, sale_price: float) -> str:
        """Classify a single VND sale price into Budget, Mid-range, or Flagship."""
        if sale_price < self.budget_max_vnd:
            return "Budget"
        if sale_price < self.midrange_max_vnd:
            return "Mid-range"
        return "Flagship"

    def enrich_metrics(self, cleaned_df: pd.DataFrame) -> pd.DataFrame:
        """Enrich cleaned price rows with in-stock market benchmarks and KPIs.

        Computes market_avg_price and market_min_price using in-stock rows only,
        mirroring SQL FILTER (WHERE f.is_in_stock). Does not mutate input.

        Args:
            cleaned_df: Cleaned DataFrame returned by PriceCleaner.clean().

        Returns:
            Enriched copy with benchmark, index, win, gap, and tier columns.

        Raises:
            DataValidationError: If cleaned_df is empty.
            MissingColumnError: If required analytical columns are missing.
        """
        if cleaned_df.empty:
            raise DataValidationError(
                "Input cleaned DataFrame is empty; cannot compute pricing metrics."
            )
        missing = sorted(set(_ANALYZER_REQUIRED_COLS) - set(cleaned_df.columns))
        if missing:
            raise MissingColumnError(
                f"Missing required column(s) for analysis: {', '.join(missing)}"
            )

        out = cleaned_df.copy()
        out["sale_price"] = pd.to_numeric(out["sale_price"], errors="coerce")
        out["original_price"] = pd.to_numeric(out["original_price"], errors="coerce")
        out["discount_pct"] = pd.to_numeric(out["discount_pct"], errors="coerce")
        out["is_in_stock"] = out["is_in_stock"].astype(bool)

        in_stock_bench = (
            out.loc[out["is_in_stock"]]
            .groupby(["canonical_sku_id", "crawl_date"], as_index=False)["sale_price"]
            .agg(market_avg_price="mean", market_min_price="min")
        )
        in_stock_bench["market_avg_price"] = in_stock_bench["market_avg_price"].round(2)

        out = out.merge(
            in_stock_bench,
            on=["canonical_sku_id", "crawl_date"],
            how="left",
            validate="many_to_one",
        )
        out["price_index"] = (
            out["sale_price"] / out["market_avg_price"].replace(0, np.nan) * 100.0
        ).round(2)
        out["is_lowest_price"] = (
            out["is_in_stock"]
            & out["market_min_price"].notna()
            & (out["sale_price"] == out["market_min_price"])
        )
        out["gap_to_min_pct"] = (
            (out["sale_price"] - out["market_min_price"])
            / out["market_min_price"].replace(0, np.nan)
            * 100.0
        ).round(2)
        out["price_tier"] = out["sale_price"].map(self._classify_tier)
        return out

    def summarize(self, enriched_df: pd.DataFrame) -> dict[str, Any]:
        """Aggregate market-level KPIs and human-readable pricing findings.

        Args:
            enriched_df: Enriched DataFrame produced by enrich_metrics().

        Returns:
            Structured summary dictionary suitable for JSON export.

        Raises:
            DataValidationError: If enriched_df is empty.
        """
        if enriched_df.empty:
            raise DataValidationError(
                "Input enriched DataFrame is empty; cannot summarize market."
            )

        in_stock = enriched_df.loc[enriched_df["is_in_stock"].astype(bool)]
        bench_df = in_stock if not in_stock.empty else enriched_df

        by_retailer: list[dict[str, Any]] = []
        for retailer_id, grp in enriched_df.groupby("retailer_id"):
            grp_in = grp.loc[grp["is_in_stock"].astype(bool)]
            idx_src = grp_in if not grp_in.empty else grp
            avg_idx = idx_src["price_index"].dropna().mean()
            avg_gap = idx_src["gap_to_min_pct"].dropna().mean()
            win_rate = float(grp_in["is_lowest_price"].mean() * 100.0) if len(grp_in) else 0.0
            oos_rate = float((~grp["is_in_stock"].astype(bool)).mean() * 100.0)
            by_retailer.append(
                {
                    "retailer_id": str(retailer_id),
                    "observations": int(len(grp)),
                    "in_stock_observations": int(len(grp_in)),
                    "avg_price_index": round(float(avg_idx), 2) if pd.notna(avg_idx) else None,
                    "lowest_price_win_rate_pct": round(win_rate, 2),
                    "avg_gap_to_min_pct": (
                        round(float(avg_gap), 2) if pd.notna(avg_gap) else None
                    ),
                    "avg_discount_pct": round(float(grp["discount_pct"].mean()), 2),
                    "oos_rate_pct": round(oos_rate, 2),
                }
            )
        by_retailer.sort(
            key=lambda r: r["avg_price_index"] if r["avg_price_index"] is not None else 9999.0
        )

        by_brand: list[dict[str, Any]] = []
        for brand, grp in bench_df.groupby("brand"):
            by_brand.append(
                {
                    "brand": str(brand),
                    "sku_count": int(grp["canonical_sku_id"].nunique()),
                    "observations": int(len(grp)),
                    "avg_sale_price_vnd": round(float(grp["sale_price"].mean()), 2),
                    "avg_discount_pct": round(float(grp["discount_pct"].mean()), 2),
                    "avg_price_index": round(float(grp["price_index"].dropna().mean()), 2),
                }
            )
        by_brand.sort(key=lambda r: r["avg_sale_price_vnd"], reverse=True)

        by_price_tier: list[dict[str, Any]] = []
        tier_order = {"Budget": 0, "Mid-range": 1, "Flagship": 2}
        for tier, grp in enriched_df.groupby("price_tier"):
            by_price_tier.append(
                {
                    "price_tier": str(tier),
                    "observations": int(len(grp)),
                    "sku_count": int(grp["canonical_sku_id"].nunique()),
                    "avg_sale_price_vnd": round(float(grp["sale_price"].mean()), 2),
                    "avg_discount_pct": round(float(grp["discount_pct"].mean()), 2),
                }
            )
        by_price_tier.sort(key=lambda r: tier_order.get(r["price_tier"], 99))

        spread_df = (
            bench_df.groupby(["canonical_sku_id", "brand", "model_name", "crawl_date"])
            .agg(
                min_price=("sale_price", "min"),
                max_price=("sale_price", "max"),
                retailers=("retailer_id", "nunique"),
            )
            .reset_index()
        )
        spread_df = spread_df.loc[spread_df["retailers"] >= 2].copy()
        spread_df["spread_vnd"] = spread_df["max_price"] - spread_df["min_price"]
        spread_df["spread_pct"] = (
            spread_df["spread_vnd"] / spread_df["min_price"].replace(0, np.nan) * 100.0
        ).round(2)
        top_spread = (
            spread_df.sort_values("spread_pct", ascending=False)
            .head(5)[
                [
                    "canonical_sku_id",
                    "brand",
                    "model_name",
                    "crawl_date",
                    "min_price",
                    "max_price",
                    "spread_pct",
                ]
            ]
            .to_dict("records")
        )

        price_changes = self._compute_price_changes(enriched_df)
        dates = sorted(enriched_df["crawl_date"].astype(str).unique().tolist())

        summary: dict[str, Any] = {
            "generated_at": datetime.now(VN_TZ).isoformat(),
            "overview": {
                "total_rows": int(len(enriched_df)),
                "tracked_skus": int(enriched_df["canonical_sku_id"].nunique()),
                "retailers": sorted(enriched_df["retailer_id"].astype(str).unique().tolist()),
                "crawl_dates": dates,
                "overall_avg_discount_pct": round(float(enriched_df["discount_pct"].mean()), 2),
                "overall_oos_rate_pct": round(
                    float((~enriched_df["is_in_stock"].astype(bool)).mean() * 100.0), 2
                ),
            },
            "by_retailer": by_retailer,
            "by_brand": by_brand,
            "by_price_tier": by_price_tier,
            "price_changes": price_changes,
            "top_price_dispersion_skus": top_spread,
        }
        summary["key_findings"] = self._build_findings(summary)
        return summary

    @staticmethod
    def _compute_price_changes(enriched_df: pd.DataFrame) -> dict[str, int]:
        """Count FIRST_SEEN, INCREASE, DECREASE, and UNCHANGED price events."""
        ordered = enriched_df.sort_values(
            ["canonical_sku_id", "retailer_id", "crawl_date"]
        ).copy()
        ordered["prev_price"] = ordered.groupby(
            ["canonical_sku_id", "retailer_id"]
        )["sale_price"].shift(1)
        counts = {
            "FIRST_SEEN": int(ordered["prev_price"].isna().sum()),
            "INCREASE": int((ordered["sale_price"] > ordered["prev_price"]).sum()),
            "DECREASE": int((ordered["sale_price"] < ordered["prev_price"]).sum()),
            "UNCHANGED": int((ordered["sale_price"] == ordered["prev_price"]).sum()),
        }
        return counts

    @staticmethod
    def _build_findings(summary: dict[str, Any]) -> list[str]:
        """Generate concise data-backed finding statements from summary metrics."""
        findings: list[str] = []
        retailers = summary["by_retailer"]
        if retailers:
            cheapest = retailers[0]
            findings.append(
                f"{cheapest['retailer_id'].upper()} holds the lowest average Price Index "
                f"({cheapest['avg_price_index']:.2f}) with a "
                f"{cheapest['lowest_price_win_rate_pct']:.1f}% Lowest-Price Win Rate."
            )
            top_discount = max(retailers, key=lambda r: r["avg_discount_pct"])
            findings.append(
                f"{top_discount['retailer_id'].upper()} shows the deepest headline discount "
                f"at {top_discount['avg_discount_pct']:.2f}%."
            )
        tiers = summary["by_price_tier"]
        if tiers:
            deepest_tier = max(tiers, key=lambda t: t["avg_discount_pct"])
            findings.append(
                f"{deepest_tier['price_tier']} tier records the highest average discount "
                f"({deepest_tier['avg_discount_pct']:.2f}% across {deepest_tier['observations']} "
                "observations)."
            )
        top_spread = summary["top_price_dispersion_skus"]
        if top_spread:
            item = top_spread[0]
            findings.append(
                f"Widest observed price gap is on {item['canonical_sku_id']} "
                f"({item['spread_pct']:.2f}% spread between min and max in-stock prices)."
            )
        return findings

    def export_summary(self, summary: dict[str, Any], output_path: Path) -> Path:
        """Write summary dictionary to UTF-8 JSON file.

        Args:
            summary: Summary dictionary generated by summarize().
            output_path: Destination JSON file path.

        Returns:
            Path to the written JSON file.
        """
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        logger.info("Exported market summary -> %s", output_path)
        return output_path

    def __repr__(self) -> str:
        """Return readable representation of PricingAnalyzer."""
        return (
            f"PricingAnalyzer(budget_max={self.budget_max_vnd:.0f}, "
            f"midrange_max={self.midrange_max_vnd:.0f})"
        )


class PricingPipeline:
    """Composes scrapers, cleaner, loader, analyzer, and visualizer into stages."""

    def __init__(
        self,
        config: PipelineConfig,
        scrapers: list[BaseScraper],
        cleaner: PriceCleaner,
        loader: PostgresLoader | None,
        analyzer: PricingAnalyzer,
        visualizer: PricingVisualizer,
    ) -> None:
        """Inject pipeline collaborators via composition.

        Args:
            config: Validated PipelineConfig instance.
            scrapers: List of enabled retailer BaseScraper instances.
            cleaner: PriceCleaner instance.
            loader: Optional PostgresLoader instance (None when skipping DB).
            analyzer: PricingAnalyzer instance.
            visualizer: PricingVisualizer instance.
        """
        self.config = config
        self.scrapers = scrapers
        self.cleaner = cleaner
        self.loader = loader
        self.analyzer = analyzer
        self.visualizer = visualizer

    def __len__(self) -> int:
        """Return number of configured retailer scrapers."""
        return len(self.scrapers)

    def __repr__(self) -> str:
        """Return compact representation of PricingPipeline."""
        names = [s.retailer_id for s in self.scrapers]
        return f"PricingPipeline(scrapers={names}, db_enabled={self.loader is not None})"

    def _load_mapping(self) -> pd.DataFrame:
        """Read canonical SKU mapping CSV file."""
        return pd.read_csv(self.config.sku_mapping_file, dtype=str).fillna("")

    def extract(
        self, crawl_date: str, from_raw: str | None = None
    ) -> tuple[pd.DataFrame, dict[str, dict[str, Any]]]:
        """Extract raw pricing rows from live APIs or offline raw snapshots.

        Args:
            crawl_date: Target crawl date (YYYY-MM-DD) or 'all'.
            from_raw: Optional date string (YYYY-MM-DD) or 'all' to load offline.

        Returns:
            Tuple of (raw_df, per_retailer_metrics).
        """
        mapping_df = self._load_mapping()
        sku_rows = mapping_df.to_dict("records")
        raw_loader = RawSnapshotLoader(self.config.raw_dir)
        retailer_stats: dict[str, dict[str, Any]] = {}

        if from_raw:
            is_all = from_raw.strip().lower() == "all"
            start = time.perf_counter()
            raw_df = (
                raw_loader.load_all_dates()
                if is_all
                else raw_loader.load_date(from_raw)
            )
            elapsed = time.perf_counter() - start
            num_dates = (
                max(1, int(raw_df["crawl_date"].nunique()))
                if is_all and not raw_df.empty and "crawl_date" in raw_df.columns
                else 1
            )
            for scraper in self.scrapers:
                per_day_expected = sum(
                    1
                    for r in sku_rows
                    if str(r.get(scraper.mapping_column, "")).strip()
                )
                ret_mask = (
                    raw_df["retailer_id"].astype(str).str.lower()
                    == scraper.retailer_id
                ) if not raw_df.empty else pd.Series(dtype=bool)
                scraped = int(ret_mask.sum()) if not raw_df.empty else 0
                per_day_scraped: dict[str, int] = {}
                if is_all and not raw_df.empty and "crawl_date" in raw_df.columns:
                    day_counts = (
                        raw_df.loc[ret_mask, "crawl_date"].astype(str).value_counts()
                    )
                    per_day_scraped = {
                        str(k): int(v) for k, v in day_counts.to_dict().items()
                    }
                retailer_stats[scraper.retailer_id] = {
                    "expected_skus": per_day_expected * num_dates,
                    "per_day_expected": per_day_expected,
                    "scraped_rows": scraped,
                    "per_day_scraped": per_day_scraped,
                    "duration_sec": round(elapsed / max(len(self.scrapers), 1), 2),
                }
            return raw_df, retailer_stats

        raw_paths: list[Path] = []
        for scraper in self.scrapers:
            start = time.perf_counter()
            expected = sum(
                1 for r in sku_rows if str(r.get(scraper.mapping_column, "")).strip()
            )
            snapshots, records = scraper.fetch_all(sku_rows, crawl_date)
            raw_paths.append(
                scraper.save_raw(snapshots, records, self.config.raw_dir, crawl_date)
            )
            retailer_stats[scraper.retailer_id] = {
                "expected_skus": expected,
                "scraped_rows": len(records),
                "duration_sec": round(time.perf_counter() - start, 2),
            }
        raw_df = raw_loader.load_paths(raw_paths)
        return raw_df, retailer_stats

    def clean(
        self, raw_df: pd.DataFrame, crawl_date: str
    ) -> tuple[pd.DataFrame, Path]:
        """Clean raw records, validate quality, and save processed CSV snapshot."""
        mapping_df = self._load_mapping()
        cleaned_df = self.cleaner.clean(raw_df, mapping_df)
        csv_path = self.cleaner.save_processed(
            cleaned_df, self.config.processed_dir, crawl_date
        )
        return cleaned_df, csv_path

    def load(
        self,
        cleaned_df: pd.DataFrame,
        crawl_date: str,
        retailer_stats: dict[str, dict[str, Any]],
    ) -> int:
        """Apply schema/views, UPSERT tables, and write etl_run_logs records."""
        if self.loader is None:
            logger.info("Skipping database load (loader is None).")
            return 0
        mapping_df = self._load_mapping()
        self.loader.execute_sql_file(self.config.schema_sql)
        self.loader.upsert_products(mapping_df)
        loaded_rows = self.loader.upsert_daily_prices(cleaned_df)
        self.loader.execute_sql_file(self.config.analytics_views_sql)

        if crawl_date.lower() == "all":
            days = (
                sorted(cleaned_df["crawl_date"].astype(str).unique().tolist())
                if not cleaned_df.empty
                else []
            )
            for day in days:
                day_df = cleaned_df.loc[cleaned_df["crawl_date"].astype(str) == day]
                for scraper in self.scrapers:
                    rid = scraper.retailer_id
                    default_meta = {
                        "per_day_expected": 0,
                        "expected_skus": 0,
                        "per_day_scraped": {},
                        "duration_sec": 0.0,
                    }
                    meta = retailer_stats.get(rid, default_meta)
                    expected = int(meta.get("per_day_expected", meta["expected_skus"]))
                    cleaned_cnt = int(
                        (day_df["retailer_id"].astype(str).str.lower() == rid).sum()
                    )
                    scraped = int(meta.get("per_day_scraped", {}).get(day, cleaned_cnt))
                    dropped = max(0, scraped - cleaned_cnt)
                    coverage = (
                        min(100.0, cleaned_cnt / expected * 100.0)
                        if expected > 0
                        else 0.0
                    )
                    status = (
                        "SUCCESS"
                        if coverage >= self.config.min_coverage_pct
                        else "PARTIAL"
                    )
                    self.loader.log_etl_run(
                        crawl_date=day,
                        retailer_id=rid,
                        expected_skus=expected,
                        scraped_rows=scraped,
                        cleaned_rows=cleaned_cnt,
                        dropped_anomalies=dropped,
                        coverage_pct=coverage,
                        status=status,
                        duration_sec=round(float(meta["duration_sec"]) / max(len(days), 1), 2),
                    )
            return loaded_rows

        for scraper in self.scrapers:
            rid = scraper.retailer_id
            default_meta = {"expected_skus": 0, "scraped_rows": 0, "duration_sec": 0.0}
            meta = retailer_stats.get(rid, default_meta)
            expected = int(meta["expected_skus"])
            scraped = int(meta["scraped_rows"])
            cleaned_cnt = int(
                (cleaned_df["retailer_id"].astype(str).str.lower() == rid).sum()
            ) if not cleaned_df.empty else 0
            dropped = max(0, scraped - cleaned_cnt)
            coverage = (
                min(100.0, cleaned_cnt / expected * 100.0) if expected > 0 else 0.0
            )
            status = "SUCCESS" if coverage >= self.config.min_coverage_pct else "PARTIAL"
            self.loader.log_etl_run(
                crawl_date=crawl_date,
                retailer_id=rid,
                expected_skus=expected,
                scraped_rows=scraped,
                cleaned_rows=cleaned_cnt,
                dropped_anomalies=dropped,
                coverage_pct=coverage,
                status=status,
                duration_sec=float(meta["duration_sec"]),
            )
        return loaded_rows

    def analyze(self, cleaned_df: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, Any]]:
        """Enrich cleaned data with KPIs and export outputs/summary.json."""
        enriched_df = self.analyzer.enrich_metrics(cleaned_df)
        summary = self.analyzer.summarize(enriched_df)
        if self.cleaner.last_report is not None:
            summary["cleaning_report"] = self.cleaner.last_report.to_dict()
        self.analyzer.export_summary(summary, self.config.summary_json)
        return enriched_df, summary

    def visualize(
        self, enriched_df: pd.DataFrame, summary: dict[str, Any] | None = None
    ) -> list[Path]:
        """Generate static PNG charts in outputs/charts/."""
        return self.visualizer.generate_charts(enriched_df, summary)

    def _load_existing_processed(self, crawl_date: str) -> pd.DataFrame:
        """Read an existing processed CSV snapshot for standalone downstream stages."""
        csv_path = self.config.processed_dir / f"prices_{crawl_date}.csv"
        if not csv_path.is_file():
            raise DataValidationError(f"Processed CSV not found: {csv_path}")
        return pd.read_csv(csv_path)

    def run(
        self,
        stage: str = "all",
        from_raw: str | None = None,
        skip_db: bool = False,
    ) -> dict[str, Any]:
        """Execute one pipeline stage or the complete end-to-end flow.

        Args:
            stage: One of extract, clean, load, analyze, visualize, all.
            from_raw: Optional YYYY-MM-DD folder or 'all' to run offline.
            skip_db: If True, skips PostgreSQL UPSERT and logging.

        Returns:
            Dictionary detailing completed stages and key output metrics.
        """
        normalized_from_raw = (
            "all"
            if from_raw and from_raw.strip().lower() == "all"
            else from_raw
        )
        crawl_date = normalized_from_raw or datetime.now(VN_TZ).strftime("%Y-%m-%d")
        result: dict[str, Any] = {"crawl_date": crawl_date, "stages": []}

        if stage == "extract":
            raw_df, stats = self.extract(crawl_date, from_raw=normalized_from_raw)
            result["raw_rows"] = len(raw_df)
            result["retailer_stats"] = stats
            result["stages"].append("extract")
            return result

        if stage == "clean":
            raw_df, _ = self.extract(crawl_date, from_raw=normalized_from_raw)
            cleaned_df, csv_path = self.clean(raw_df, crawl_date)
            result["cleaned_rows"] = len(cleaned_df)
            result["processed_csv"] = str(csv_path)
            result["stages"].append("clean")
            return result

        if stage == "load":
            cleaned_df = self._load_existing_processed(crawl_date)
            if not skip_db:
                stats = {
                    s.retailer_id: {
                        "expected_skus": int(
                            (self._load_mapping()[s.mapping_column].str.strip() != "").sum()
                        ),
                        "scraped_rows": int(
                            (
                                cleaned_df["retailer_id"].astype(str).str.lower()
                                == s.retailer_id
                            ).sum()
                        ),
                        "duration_sec": 0.0,
                    }
                    for s in self.scrapers
                }
                result["loaded_rows"] = self.load(cleaned_df, crawl_date, stats)
            result["stages"].append("load")
            return result

        if stage == "analyze":
            cleaned_df = self._load_existing_processed(crawl_date)
            _, summary = self.analyze(cleaned_df)
            result["summary_json"] = str(self.config.summary_json)
            result["summary"] = summary
            result["stages"].append("analyze")
            return result

        if stage == "visualize":
            cleaned_df = self._load_existing_processed(crawl_date)
            enriched_df, summary = self.analyze(cleaned_df)
            charts = self.visualize(enriched_df, summary)
            result["charts"] = [str(p) for p in charts]
            result["stages"].append("visualize")
            return result

        raw_df, retailer_stats = self.extract(crawl_date, from_raw=normalized_from_raw)
        result["stages"].append("extract")

        cleaned_df, csv_path = self.clean(raw_df, crawl_date)
        result["cleaned_rows"] = len(cleaned_df)
        result["processed_csv"] = str(csv_path)
        result["stages"].append("clean")

        if not skip_db and self.loader is not None:
            result["loaded_rows"] = self.load(cleaned_df, crawl_date, retailer_stats)
            result["stages"].append("load")

        enriched_df, summary = self.analyze(cleaned_df)
        result["summary_json"] = str(self.config.summary_json)
        result["summary"] = summary
        result["stages"].append("analyze")

        charts = self.visualize(enriched_df, summary)
        result["charts"] = [str(p) for p in charts]
        result["stages"].append("visualize")
        return result

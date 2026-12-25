"""Thin public facade for the competitor pricing tracker package."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from .analyzer import PricingAnalyzer
from .cleaner import DEFAULT_REQUIRED_COLUMNS, CleaningReport, PriceCleaner
from .scrapers import RawSnapshotLoader
from .visualizer import PricingVisualizer

__all__ = [
    "load_raw_data",
    "clean_prices",
    "get_cleaning_stats",
    "aggregate_metrics",
    "summarize_market",
    "generate_charts",
]


def load_raw_data(raw_dir: Path | str, crawl_date: str | None = None) -> pd.DataFrame:
    """Load raw JSON snapshots from disk without modifying source files.

    Args:
        raw_dir: Directory containing YYYY-MM-DD raw snapshot subfolders.
        crawl_date: Optional specific date folder; loads all dates if omitted.

    Returns:
        Concatenated raw records DataFrame.
    """
    loader = RawSnapshotLoader(raw_dir)
    if crawl_date:
        return loader.load_date(crawl_date)
    return loader.load_all_dates()


def clean_prices(
    raw_df: pd.DataFrame,
    mapping_df: pd.DataFrame,
    required_columns: tuple[str, ...] = DEFAULT_REQUIRED_COLUMNS,
    min_valid_price: float = 0.0,
) -> pd.DataFrame:
    """Validate, deduplicate, and merge raw pricing rows with canonical SKUs.

    Args:
        raw_df: Raw retailer price DataFrame.
        mapping_df: Canonical SKU mapping DataFrame.
        required_columns: Required column names in raw_df.
        min_valid_price: Minimum valid sale price threshold in VND.

    Returns:
        Cleaned DataFrame.
    """
    cleaner = PriceCleaner(
        required_columns=required_columns, min_valid_price=min_valid_price
    )
    return cleaner.clean(raw_df, mapping_df)


def get_cleaning_stats(
    raw_df: pd.DataFrame,
    mapping_df: pd.DataFrame,
    required_columns: tuple[str, ...] = DEFAULT_REQUIRED_COLUMNS,
    min_valid_price: float = 0.0,
) -> CleaningReport:
    """Run cleaning and return the immutable CleaningReport statistics object.

    Args:
        raw_df: Raw retailer price DataFrame.
        mapping_df: Canonical SKU mapping DataFrame.
        required_columns: Required column names in raw_df.
        min_valid_price: Minimum valid sale price threshold in VND.

    Returns:
        CleaningReport populated by the cleaning pass.
    """
    cleaner = PriceCleaner(
        required_columns=required_columns, min_valid_price=min_valid_price
    )
    cleaner.clean(raw_df, mapping_df)
    assert cleaner.last_report is not None
    return cleaner.last_report


def aggregate_metrics(
    cleaned_df: pd.DataFrame,
    budget_max_vnd: float = 7_000_000.0,
    midrange_max_vnd: float = 15_000_000.0,
) -> pd.DataFrame:
    """Compute in-stock market benchmarks, Price Index, gaps, and price tiers.

    Args:
        cleaned_df: Cleaned pricing DataFrame.
        budget_max_vnd: Exclusive upper threshold for Budget tier in VND.
        midrange_max_vnd: Exclusive upper threshold for Mid-range tier in VND.

    Returns:
        Enriched pricing metrics DataFrame.
    """
    analyzer = PricingAnalyzer(
        budget_max_vnd=budget_max_vnd, midrange_max_vnd=midrange_max_vnd
    )
    return analyzer.enrich_metrics(cleaned_df)


def summarize_market(
    enriched_df: pd.DataFrame,
    budget_max_vnd: float = 7_000_000.0,
    midrange_max_vnd: float = 15_000_000.0,
) -> dict[str, Any]:
    """Generate market-level summary KPIs and key findings dictionary.

    Args:
        enriched_df: Enriched pricing metrics DataFrame.
        budget_max_vnd: Exclusive upper threshold for Budget tier in VND.
        midrange_max_vnd: Exclusive upper threshold for Mid-range tier in VND.

    Returns:
        JSON-serializable summary dictionary.
    """
    analyzer = PricingAnalyzer(
        budget_max_vnd=budget_max_vnd, midrange_max_vnd=midrange_max_vnd
    )
    return analyzer.summarize(enriched_df)


def generate_charts(
    enriched_df: pd.DataFrame,
    charts_dir: Path | str,
    summary: dict[str, Any] | None = None,
    dpi: int = 150,
) -> list[Path]:
    """Export static analytical PNG charts without interactive display.

    Args:
        enriched_df: Enriched pricing metrics DataFrame.
        charts_dir: Target output directory for PNG charts.
        summary: Optional precomputed summary dictionary.
        dpi: Output resolution in DPI.

    Returns:
        List of generated PNG file paths.
    """
    visualizer = PricingVisualizer(charts_dir=charts_dir, dpi=dpi)
    return visualizer.generate_charts(enriched_df, summary=summary)

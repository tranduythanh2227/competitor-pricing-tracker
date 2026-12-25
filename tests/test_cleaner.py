"""Offline unit tests for PriceCleaner, CleaningReport, and edge cases."""

from __future__ import annotations

from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pricing_tracker.base import DataValidationError, MissingColumnError  # noqa: E402
from pricing_tracker.cleaner import OUTPUT_COLUMNS, PriceCleaner  # noqa: E402

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture()
def sample_mapping() -> pd.DataFrame:
    """Load small canonical SKU mapping fixture."""
    return pd.read_csv(FIXTURES_DIR / "sku_mapping_sample.csv", dtype=str).fillna("")


def _row(
    sku: str,
    retailer: str,
    orig: object,
    sale: object,
    stock: object = True,
    crawled_at: str = "2026-12-20T01:00:00+00:00",
) -> dict[str, object]:
    return {
        "canonical_sku_id": sku,
        "retailer_id": retailer,
        "crawl_date": "2026-12-20",
        "original_price": orig,
        "sale_price": sale,
        "is_in_stock": stock,
        "product_url": f"https://example.com/{retailer}/{sku}",
        "crawled_at": crawled_at,
    }


def test_clean_normal_case_and_report(sample_mapping: pd.DataFrame) -> None:
    """Valid multi-retailer records merge cleanly and populate CleaningReport."""
    raw_df = pd.DataFrame(
        [
            _row("SAMSUNG-S26U-12-256", "tiki", 36_000_000, 28_800_000, True),
            _row("SAMSUNG-S26U-12-256", "fptshop", 40_000_000, 32_000_000, True),
            _row("XIAOMI-RN15-6-128", "cellphones", 10_000_000, 9_000_000, "false"),
        ]
    )
    cleaner = PriceCleaner()
    cleaned = cleaner.clean(raw_df, sample_mapping)
    assert list(cleaned.columns) == OUTPUT_COLUMNS
    assert len(cleaned) == 3
    assert cleaner.last_report is not None
    assert len(cleaner.last_report) == 3
    assert cleaned.loc[cleaned["retailer_id"] == "tiki", "discount_pct"].iloc[0] == 20.0
    assert not bool(
        cleaned.loc[cleaned["retailer_id"] == "cellphones", "is_in_stock"].iloc[0]
    )


def test_clean_empty_dataframe_raises(sample_mapping: pd.DataFrame) -> None:
    """Empty raw DataFrame raises DataValidationError."""
    cleaner = PriceCleaner()
    with pytest.raises(DataValidationError, match="empty"):
        cleaner.clean(pd.DataFrame(), sample_mapping)


def test_clean_missing_required_column_raises(sample_mapping: pd.DataFrame) -> None:
    """Missing required column raises MissingColumnError naming the column."""
    bad_df = pd.DataFrame(
        [_row("SAMSUNG-S26U-12-256", "tiki", 35_000_000, 33_000_000)]
    ).drop(columns=["sale_price"])
    cleaner = PriceCleaner()
    with pytest.raises(MissingColumnError, match="sale_price"):
        cleaner.clean(bad_df, sample_mapping)


def test_clean_all_null_column_raises(sample_mapping: pd.DataFrame) -> None:
    """Required column containing only nulls raises DataValidationError."""
    bad_df = pd.DataFrame(
        [
            _row("SAMSUNG-S26U-12-256", "tiki", 35_000_000, np.nan),
            _row("XIAOMI-RN15-6-128", "fptshop", 10_000_000, None),
        ]
    )
    cleaner = PriceCleaner()
    with pytest.raises(DataValidationError, match="sale_price"):
        cleaner.clean(bad_df, sample_mapping)


def test_clean_immutability_and_idempotency(sample_mapping: pd.DataFrame) -> None:
    """clean() never mutates input DataFrame and yields identical results twice."""
    raw_df = pd.DataFrame(
        [
            _row(" SAMSUNG-S26U-12-256 ", " TIKI ", 20_000_000, 17_000_000),
            _row("XIAOMI-RN15-6-128", "FptShop", 10_000_000, 9_000_000),
        ]
    )
    snapshot = raw_df.copy(deep=True)
    cleaner = PriceCleaner()

    first = cleaner.clean(raw_df, sample_mapping)
    report_first = cleaner.last_report
    second = cleaner.clean(raw_df, sample_mapping)
    report_second = cleaner.last_report

    pd.testing.assert_frame_equal(raw_df, snapshot)
    pd.testing.assert_frame_equal(first, second)
    assert report_first == report_second
    assert "CleaningReport" in repr(report_first)


def test_clean_counts_anomalies_duplicates_and_standardization(
    sample_mapping: pd.DataFrame,
) -> None:
    """Hand-calculated counts match CleaningReport fields exactly."""
    raw_df = pd.DataFrame(
        [
            _row(
                " SAMSUNG-S26U-12-256 ",
                " TIKI ",
                20_000_000,
                17_000_000,
                True,
                "2026-12-20T01:00:00Z",
            ),
            _row(
                "SAMSUNG-S26U-12-256",
                "tiki",
                20_000_000,
                16_000_000,
                True,
                "2026-12-20T02:00:00Z",
            ),
            _row("SAMSUNG-S26U-12-256", "fptshop", 20_000_000, np.nan, True),  # missing
            _row("SAMSUNG-S26U-12-256", "cellphones", 20_000_000, 25_000_000, True),  # invalid
            _row("UNKNOWN-SKU", "tiki", 10_000_000, 9_000_000, True),  # orphan_left
        ]
    )
    cleaner = PriceCleaner(min_valid_price=100_000)
    cleaned = cleaner.clean(raw_df, sample_mapping)
    report = cleaner.last_report
    assert report is not None
    assert len(cleaned) == 1
    assert cleaned.iloc[0]["sale_price"] == 16_000_000
    assert report.input_rows == 5
    assert report.output_rows == 1
    assert report.missing_values == 1
    assert report.invalid_values == 1
    assert report.duplicates == 1
    assert report.standardized_categories == 1
    assert report.orphan_left == 1
    assert report.orphan_right == 2

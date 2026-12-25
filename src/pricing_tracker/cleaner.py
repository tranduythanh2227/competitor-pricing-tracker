"""Immutable price data cleaner, SKU mapping merger, and data quality report."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Iterable

import pandas as pd

from .base import DataValidationError, MissingColumnError

logger = logging.getLogger(__name__)

DEFAULT_REQUIRED_COLUMNS: tuple[str, ...] = (
    "canonical_sku_id",
    "retailer_id",
    "crawl_date",
    "original_price",
    "sale_price",
    "is_in_stock",
    "product_url",
    "crawled_at",
)
OUTPUT_COLUMNS: list[str] = [
    "canonical_sku_id",
    "brand",
    "model_name",
    "category",
    "spec_variant",
    "retailer_id",
    "crawl_date",
    "original_price",
    "sale_price",
    "discount_pct",
    "is_in_stock",
    "product_url",
    "crawled_at",
]
_TRUE_TOKENS = frozenset({"true", "1", "yes", "y", "t"})
_FALSE_TOKENS = frozenset({"false", "0", "no", "n", "f"})


@dataclass(frozen=True)
class CleaningReport:
    """Immutable summary of data quality counts from one cleaning pass."""

    input_rows: int
    output_rows: int
    missing_values: int
    duplicates: int
    invalid_values: int
    standardized_categories: int
    orphan_left: int = 0
    orphan_right: int = 0

    def to_dict(self) -> dict[str, int]:
        """Serialize report metrics as a plain dictionary.

        Returns:
            Dictionary mapping metric names to integer counts.
        """
        return {
            "input_rows": self.input_rows,
            "output_rows": self.output_rows,
            "missing_values": self.missing_values,
            "duplicates": self.duplicates,
            "invalid_values": self.invalid_values,
            "standardized_categories": self.standardized_categories,
            "orphan_left": self.orphan_left,
            "orphan_right": self.orphan_right,
        }

    def __len__(self) -> int:
        """Return number of cleaned output rows."""
        return self.output_rows

    def __repr__(self) -> str:
        """Return compact representation of cleaning statistics."""
        return (
            f"CleaningReport(in={self.input_rows}, out={self.output_rows}, "
            f"missing={self.missing_values}, dup={self.duplicates}, "
            f"invalid={self.invalid_values}, std={self.standardized_categories})"
        )


def _parse_bool_scalar(value: object) -> bool | None:
    """Parse boolean, numeric flag, or string token into bool or None."""
    if value is None or pd.isna(value):
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(int(value))
    token = str(value).strip().lower()
    if token in _TRUE_TOKENS:
        return True
    if token in _FALSE_TOKENS:
        return False
    return None


class PriceCleaner:
    """Pure, immutable cleaner that validates, deduplicates, and merges SKU data."""

    def __init__(
        self,
        required_columns: Iterable[str] = DEFAULT_REQUIRED_COLUMNS,
        min_valid_price: float = 0.0,
    ) -> None:
        """Initialize cleaner validation rules.

        Args:
            required_columns: Columns required in raw input DataFrames.
            min_valid_price: Minimum valid sale_price threshold in VND.
        """
        self.required_columns = tuple(required_columns)
        self.min_valid_price = float(min_valid_price)
        self._last_report: CleaningReport | None = None

    @property
    def last_report(self) -> CleaningReport | None:
        """Return CleaningReport from the most recent clean() call."""
        return self._last_report

    @staticmethod
    def compute_discount_pct(
        original_price: pd.Series, sale_price: pd.Series
    ) -> pd.Series:
        """Compute rounded percentage discount from original and sale price series.

        Args:
            original_price: Series of positive original/list prices.
            sale_price: Series of sale prices.

        Returns:
            Series of discount percentages rounded to 2 decimal places.
        """
        return ((original_price - sale_price) / original_price * 100.0).round(2)

    def _validate_inputs(
        self, raw_df: pd.DataFrame, mapping_df: pd.DataFrame
    ) -> None:
        """Validate non-empty raw input, required columns, and non-null columns."""
        if raw_df.empty:
            raise DataValidationError(
                "Input raw DataFrame is empty; cannot clean zero rows."
            )
        missing_cols = sorted(set(self.required_columns) - set(raw_df.columns))
        if missing_cols:
            raise MissingColumnError(
                f"Missing required column(s) in raw data: {', '.join(missing_cols)}"
            )
        for col in self.required_columns:
            if raw_df[col].isna().all():
                raise DataValidationError(
                    f"Required column '{col}' contains only null values."
                )

        required_map_cols = {
            "canonical_sku_id",
            "brand",
            "model_name",
            "category",
            "spec_variant",
        }
        missing_map = sorted(required_map_cols - set(mapping_df.columns))
        if missing_map:
            raise MissingColumnError(
                f"Missing required column(s) in SKU mapping: {', '.join(missing_map)}"
            )

    def clean(
        self, raw_df: pd.DataFrame, mapping_df: pd.DataFrame
    ) -> pd.DataFrame:
        """Validate, clean, deduplicate, and merge raw prices with SKU catalog.

        Does not mutate input DataFrames and never writes files to disk.

        Args:
            raw_df: Raw retailer price records DataFrame.
            mapping_df: Canonical SKU dimension mapping DataFrame.

        Returns:
            Cleaned DataFrame conforming to OUTPUT_COLUMNS.

        Raises:
            DataValidationError: If raw_df is empty or a required column is all-null.
            MissingColumnError: If a required column is missing from input tables.
        """
        self._validate_inputs(raw_df, mapping_df)

        df = raw_df.copy()
        input_rows = len(df)

        sku_raw = df["canonical_sku_id"].astype(str)
        sku_std = sku_raw.str.strip()
        ret_raw = df["retailer_id"].astype(str)
        ret_std = ret_raw.str.strip().str.lower()
        std_count = int(((sku_raw != sku_std) | (ret_raw != ret_std)).sum())

        df["canonical_sku_id"] = sku_std
        df["retailer_id"] = ret_std
        df["original_price"] = pd.to_numeric(df["original_price"], errors="coerce")
        df["sale_price"] = pd.to_numeric(df["sale_price"], errors="coerce")
        parsed_stock = df["is_in_stock"].map(_parse_bool_scalar)
        df["crawl_date"] = pd.to_datetime(
            df["crawl_date"], errors="coerce"
        ).dt.strftime("%Y-%m-%d")

        missing_mask = (
            df["original_price"].isna()
            | df["sale_price"].isna()
            | df["crawl_date"].isna()
            | parsed_stock.isna()
        )
        missing_values = int(missing_mask.sum())

        invalid_mask = (~missing_mask) & (
            (df["original_price"] <= 0)
            | (df["sale_price"] <= 0)
            | (df["sale_price"] < self.min_valid_price)
            | (df["sale_price"] > df["original_price"])
        )
        invalid_values = int(invalid_mask.sum())

        drop_mask = missing_mask | invalid_mask
        if (dropped := int(drop_mask.sum())) > 0:
            logger.warning(
                "Dropping %d anomaly row(s) (missing=%d, invalid=%d).",
                dropped,
                missing_values,
                invalid_values,
            )
        df = df.loc[~drop_mask].copy()
        df["is_in_stock"] = parsed_stock.loc[~drop_mask].astype(bool)

        if df.empty:
            self._last_report = CleaningReport(
                input_rows=input_rows,
                output_rows=0,
                missing_values=missing_values,
                duplicates=0,
                invalid_values=invalid_values,
                standardized_categories=std_count,
            )
            return pd.DataFrame(columns=OUTPUT_COLUMNS)

        before_dedup = len(df)
        df = (
            df.sort_values("crawled_at", kind="mergesort")
            .drop_duplicates(
                subset=["canonical_sku_id", "retailer_id", "crawl_date"], keep="last"
            )
            .reset_index(drop=True)
        )
        duplicates = before_dedup - len(df)
        df["discount_pct"] = self.compute_discount_pct(
            df["original_price"], df["sale_price"]
        )

        dim_cols = [
            "canonical_sku_id",
            "brand",
            "model_name",
            "category",
            "spec_variant",
        ]
        mapping_clean = (
            mapping_df[dim_cols].drop_duplicates(subset=["canonical_sku_id"]).copy()
        )
        mapping_clean["canonical_sku_id"] = (
            mapping_clean["canonical_sku_id"].astype(str).str.strip()
        )
        cat_raw = mapping_clean["category"].astype(str)
        cat_std = cat_raw.str.strip()
        std_count += int((cat_raw != cat_std).sum())
        mapping_clean["category"] = cat_std

        left_keys = set(df["canonical_sku_id"])
        right_keys = set(mapping_clean["canonical_sku_id"])
        orphan_left = sorted(left_keys - right_keys)
        orphan_right = sorted(right_keys - left_keys)

        merged = pd.merge(
            df,
            mapping_clean,
            on="canonical_sku_id",
            how="inner",
            validate="many_to_one",
        )
        logger.info(
            "SKU merge | left=%d | right=%d | merged=%d | orphan_left=%d | orphan_right=%d",
            len(df),
            len(mapping_clean),
            len(merged),
            len(orphan_left),
            len(orphan_right),
        )
        if orphan_left:
            logger.warning("Orphan scraped SKU keys not in mapping: %s", orphan_left[:10])

        result = merged[OUTPUT_COLUMNS].reset_index(drop=True)
        self._last_report = CleaningReport(
            input_rows=input_rows,
            output_rows=len(result),
            missing_values=missing_values,
            duplicates=duplicates,
            invalid_values=invalid_values,
            standardized_categories=std_count,
            orphan_left=len(orphan_left),
            orphan_right=len(orphan_right),
        )
        return result

    def save_processed(
        self, cleaned_df: pd.DataFrame, processed_dir: Path, crawl_date: str
    ) -> Path:
        """Write cleaned daily dataset to data/processed/prices_YYYY-MM-DD.csv.

        Args:
            cleaned_df: Cleaned DataFrame to persist.
            processed_dir: Target output directory for processed CSV snapshots.
            crawl_date: Date string formatted as YYYY-MM-DD.

        Returns:
            Path to the written CSV file.
        """
        processed_dir.mkdir(parents=True, exist_ok=True)
        output_path = processed_dir / f"prices_{crawl_date}.csv"
        cleaned_df.to_csv(output_path, index=False, encoding="utf-8")
        logger.info("Saved %d cleaned rows -> %s", len(cleaned_df), output_path)
        return output_path

    def __repr__(self) -> str:
        """Return readable representation of PriceCleaner."""
        return (
            f"PriceCleaner(min_valid_price={self.min_valid_price}, "
            f"required_columns={len(self.required_columns)})"
        )

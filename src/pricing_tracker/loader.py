"""PostgreSQL idempotent UPSERT loader and ETL run observability logger."""

from __future__ import annotations

import logging
import os
from pathlib import Path
import re

from dotenv import load_dotenv
import pandas as pd
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    create_engine,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from .base import DatabaseLoadError

logger = logging.getLogger(__name__)
metadata = MetaData()

dim_products_table = Table(
    "dim_products",
    metadata,
    Column("canonical_sku_id", String(64), primary_key=True),
    Column("brand", String(100), nullable=False),
    Column("model_name", String(255), nullable=False),
    Column("category", String(100), nullable=False),
    Column("spec_variant", String(150), nullable=False),
    Column("updated_at", DateTime(timezone=True), server_default=func.now()),
)

fact_daily_prices_table = Table(
    "fact_daily_prices",
    metadata,
    Column("canonical_sku_id", String(64), primary_key=True),
    Column("retailer_id", String(50), primary_key=True),
    Column("crawl_date", Date, primary_key=True),
    Column("original_price", Numeric(14, 2), nullable=False),
    Column("sale_price", Numeric(14, 2), nullable=False),
    Column("discount_pct", Numeric(5, 2), nullable=False),
    Column("is_in_stock", Boolean, nullable=False),
    Column("product_url", Text),
    Column("crawled_at", DateTime(timezone=True), nullable=False),
)

etl_run_logs_table = Table(
    "etl_run_logs",
    metadata,
    Column("run_id", BigInteger, primary_key=True, autoincrement=True),
    Column("crawl_date", Date, nullable=False),
    Column("retailer_id", String(50), nullable=False),
    Column("expected_skus", Integer, nullable=False),
    Column("scraped_rows", Integer, nullable=False),
    Column("cleaned_rows", Integer, nullable=False),
    Column("dropped_anomalies", Integer, nullable=False),
    Column("coverage_pct", Numeric(5, 2), nullable=False),
    Column("status", String(20), nullable=False),
    Column("duration_sec", Numeric(10, 2), nullable=False),
    Column("executed_at", DateTime(timezone=True), server_default=func.now()),
)


class PostgresLoader:
    """Idempotent PostgreSQL loader supporting UPSERT and etl_run_logs tracking."""

    def __init__(
        self, database_url: str | None = None, engine: Engine | None = None
    ) -> None:
        """Initialize loader with an explicit engine or DATABASE_URL environment var.

        Args:
            database_url: Optional PostgreSQL connection URL override.
            engine: Optional pre-constructed SQLAlchemy Engine.

        Raises:
            DatabaseLoadError: If no engine is given and DATABASE_URL is missing.
        """
        if engine is not None:
            self.engine = engine
            self._masked_url = self._mask_url(str(engine.url))
            return

        load_dotenv()
        raw_url = (database_url or os.getenv("DATABASE_URL", "")).strip()
        if not raw_url:
            raise DatabaseLoadError(
                "DATABASE_URL is not set in environment or .env file."
            )
        normalized = self._normalize_url(raw_url)
        try:
            self.engine = create_engine(normalized, pool_pre_ping=True)
        except SQLAlchemyError as exc:
            raise DatabaseLoadError(f"Failed to create PostgreSQL engine: {exc}") from exc
        self._masked_url = self._mask_url(normalized)

    @staticmethod
    def _normalize_url(url: str) -> str:
        """Normalize postgres:// or postgresql:// URLs to psycopg2 dialect."""
        if url.startswith("postgres://"):
            return "postgresql+psycopg2://" + url[len("postgres://") :]
        if url.startswith("postgresql://"):
            return "postgresql+psycopg2://" + url[len("postgresql://") :]
        return url

    @staticmethod
    def _mask_url(url: str) -> str:
        """Redact password component from a database URL for safe logging."""
        return re.sub(r"://([^:/?#]+):([^@]+)@", r"://\1:***@", url)

    def execute_sql_file(self, sql_path: Path) -> None:
        """Execute a PostgreSQL DDL or view SQL script idempotently.

        Args:
            sql_path: Path to the SQL script file.

        Raises:
            DatabaseLoadError: If file is missing or SQL execution fails.
        """
        if not sql_path.is_file():
            raise DatabaseLoadError(f"SQL script not found: {sql_path}")
        try:
            sql_text = sql_path.read_text(encoding="utf-8")
            with self.engine.begin() as conn:
                conn.execute(text(sql_text))
        except (OSError, SQLAlchemyError) as exc:
            raise DatabaseLoadError(
                f"Failed executing SQL file {sql_path}: {exc}"
            ) from exc
        logger.info("Applied SQL script: %s", sql_path)

    def upsert_products(self, mapping_df: pd.DataFrame) -> int:
        """Idempotently UPSERT canonical product catalog into dim_products.

        Args:
            mapping_df: Canonical SKU mapping DataFrame.

        Returns:
            Number of rows upserted.

        Raises:
            DatabaseLoadError: If database write fails.
        """
        cols = [
            "canonical_sku_id",
            "brand",
            "model_name",
            "category",
            "spec_variant",
        ]
        records = (
            mapping_df[cols]
            .drop_duplicates(subset=["canonical_sku_id"])
            .to_dict("records")
        )
        if not records:
            return 0

        stmt = pg_insert(dim_products_table).values(records)
        upsert = stmt.on_conflict_do_update(
            index_elements=["canonical_sku_id"],
            set_={
                **{c: getattr(stmt.excluded, c) for c in cols[1:]},
                "updated_at": func.now(),
            },
        )
        try:
            with self.engine.begin() as conn:
                conn.execute(upsert)
        except SQLAlchemyError as exc:
            raise DatabaseLoadError(f"Failed upserting dim_products: {exc}") from exc
        logger.info("Upserted %d rows into dim_products.", len(records))
        return len(records)

    def upsert_daily_prices(self, cleaned_df: pd.DataFrame) -> int:
        """Idempotently UPSERT daily retailer prices into fact_daily_prices.

        Args:
            cleaned_df: Cleaned daily pricing DataFrame.

        Returns:
            Number of rows upserted.

        Raises:
            DatabaseLoadError: If database write fails.
        """
        if cleaned_df.empty:
            logger.warning("No cleaned price rows to upsert into fact_daily_prices.")
            return 0

        fact_cols = [
            "canonical_sku_id",
            "retailer_id",
            "crawl_date",
            "original_price",
            "sale_price",
            "discount_pct",
            "is_in_stock",
            "product_url",
            "crawled_at",
        ]
        records = cleaned_df[fact_cols].to_dict("records")
        stmt = pg_insert(fact_daily_prices_table).values(records)
        upsert = stmt.on_conflict_do_update(
            index_elements=["canonical_sku_id", "retailer_id", "crawl_date"],
            set_={c: getattr(stmt.excluded, c) for c in fact_cols[3:]},
        )
        try:
            with self.engine.begin() as conn:
                conn.execute(upsert)
        except SQLAlchemyError as exc:
            raise DatabaseLoadError(
                f"Failed upserting fact_daily_prices: {exc}"
            ) from exc
        logger.info("Upserted %d rows into fact_daily_prices.", len(records))
        return len(records)

    def log_etl_run(
        self,
        crawl_date: str,
        retailer_id: str,
        expected_skus: int,
        scraped_rows: int,
        cleaned_rows: int,
        dropped_anomalies: int,
        coverage_pct: float,
        status: str,
        duration_sec: float,
    ) -> int:
        """Insert one operational observability record into etl_run_logs.

        Args:
            crawl_date: Crawl date string (YYYY-MM-DD).
            retailer_id: Retailer identifier.
            expected_skus: Mapped SKU count expected for the retailer.
            scraped_rows: Raw records fetched from API or snapshot.
            cleaned_rows: Valid rows surviving cleaning.
            dropped_anomalies: Rows dropped due to missing/invalid/duplicate rules.
            coverage_pct: Cleaned coverage percentage vs expected_skus.
            status: Run status label (e.g. SUCCESS, PARTIAL, FAILED).
            duration_sec: Elapsed runtime in seconds.

        Returns:
            Number of inserted log rows (1).

        Raises:
            DatabaseLoadError: If database insert fails.
        """
        payload = {
            "crawl_date": crawl_date,
            "retailer_id": retailer_id,
            "expected_skus": int(expected_skus),
            "scraped_rows": int(scraped_rows),
            "cleaned_rows": int(cleaned_rows),
            "dropped_anomalies": int(dropped_anomalies),
            "coverage_pct": round(float(coverage_pct), 2),
            "status": str(status)[:20],
            "duration_sec": round(float(duration_sec), 2),
        }
        try:
            with self.engine.begin() as conn:
                conn.execute(etl_run_logs_table.insert().values(**payload))
        except SQLAlchemyError as exc:
            raise DatabaseLoadError(f"Failed inserting etl_run_logs: {exc}") from exc
        logger.info(
            "Logged ETL run | date=%s | retailer=%s | coverage=%.2f%% | status=%s",
            crawl_date,
            retailer_id,
            payload["coverage_pct"],
            payload["status"],
        )
        return 1

    def __repr__(self) -> str:
        """Return safe representation with masked database credentials."""
        return f"PostgresLoader(url={self._masked_url!r})"

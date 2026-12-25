"""Core exceptions and abstract base scraper for the pricing tracker package."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import time
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logger = logging.getLogger(__name__)
VN_TZ = timezone(timedelta(hours=7))


class PricingTrackerError(Exception):
    """Base exception for all domain errors in pricing_tracker."""


class ConfigError(PricingTrackerError):
    """Raised when config.yaml is missing, malformed, or fails validation."""


class ScraperError(PricingTrackerError):
    """Raised when API collection or raw snapshot loading fails."""


class MissingColumnError(PricingTrackerError):
    """Raised when a required DataFrame column is missing."""


class DataValidationError(PricingTrackerError):
    """Raised when input data fails structural or domain validation checks."""


class DatabaseLoadError(PricingTrackerError):
    """Raised when PostgreSQL connection, DDL, or UPSERT operations fail."""


class BaseScraper(ABC):
    """Abstract base scraper with HTTP retry, rate-limiting, and raw JSON archiving."""

    def __init__(
        self, retailer_id: str, retailer_cfg: dict[str, Any], http_cfg: dict[str, Any]
    ) -> None:
        """Initialize scraper session and retailer configuration.

        Args:
            retailer_id: Canonical lowercase retailer identifier.
            retailer_cfg: Retailer-specific configuration dictionary.
            http_cfg: Shared HTTP client configuration dictionary.
        """
        self._retailer_id = self.normalize_key(retailer_id).lower()
        self.base_url: str = retailer_cfg["base_url"]
        self.rate_limit_sec: float = float(retailer_cfg.get("rate_limit_sec", 0.5))
        self.mapping_column: str = retailer_cfg["mapping_column"]
        self.timeout_sec: int = int(http_cfg.get("timeout_sec", 15))
        self.session = self._build_session(http_cfg)

    @property
    def retailer_id(self) -> str:
        """Return canonical retailer identifier."""
        return self._retailer_id

    @staticmethod
    def utc_now_iso() -> str:
        """Return current UTC timestamp formatted as ISO-8601 string."""
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def normalize_key(value: Any) -> str:
        """Convert an identifier value to a stripped string."""
        if value is None:
            return ""
        return str(value).strip()

    def __repr__(self) -> str:
        """Return readable representation of the scraper instance."""
        return (
            f"{self.__class__.__name__}(retailer_id={self._retailer_id!r}, "
            f"mapping_column={self.mapping_column!r})"
        )

    def _build_session(self, http_cfg: dict[str, Any]) -> requests.Session:
        """Create a requests.Session with retry on transient HTTP errors."""
        session = requests.Session()
        retry = Retry(
            total=int(http_cfg.get("max_retries", 3)),
            backoff_factor=float(http_cfg.get("backoff_factor", 1.0)),
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET", "POST"}),
        )
        adapter = HTTPAdapter(max_retries=retry)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        session.headers.update(
            {
                "User-Agent": http_cfg["user_agent"],
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8",
            }
        )
        return session

    def _request_json(
        self,
        url: str,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """Execute an HTTP request with timeout, error isolation, and rate limit."""
        try:
            resp = self.session.request(
                method=method,
                url=url,
                json=payload,
                headers=extra_headers,
                timeout=self.timeout_sec,
            )
            resp.raise_for_status()
            return resp.json()
        except (requests.RequestException, ValueError) as exc:
            logger.warning("[%s] Request failed for %s: %s", self._retailer_id, url, exc)
            return None
        finally:
            time.sleep(self.rate_limit_sec)

    @abstractmethod
    def fetch_sku(self, sku_row: dict[str, Any]) -> dict[str, Any] | None:
        """Fetch raw JSON payload for one mapped SKU.

        Args:
            sku_row: Row dictionary from sku_mapping.csv.

        Returns:
            Raw JSON response dictionary, or None if unavailable.
        """

    @abstractmethod
    def parse_record(
        self, raw_payload: dict[str, Any], sku_row: dict[str, Any], crawl_date: str
    ) -> dict[str, Any] | None:
        """Normalize a raw retailer payload into the standard intermediate schema.

        Args:
            raw_payload: Raw JSON dictionary fetched from the retailer API.
            sku_row: Row dictionary from sku_mapping.csv.
            crawl_date: Date string in YYYY-MM-DD format.

        Returns:
            Standardized record dictionary, or None if unparseable.
        """

    def fetch_all(
        self, sku_rows: list[dict[str, Any]], crawl_date: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Collect raw payloads and normalized records for all mapped SKUs.

        Args:
            sku_rows: List of row dictionaries from sku_mapping.csv.
            crawl_date: Date string in YYYY-MM-DD format.

        Returns:
            Tuple of (raw_snapshots, parsed_records).
        """
        raw_snapshots: list[dict[str, Any]] = []
        parsed_records: list[dict[str, Any]] = []
        targets = [r for r in sku_rows if self.normalize_key(r.get(self.mapping_column, ""))]

        logger.info("[%s] Starting crawl for %d mapped SKUs.", self._retailer_id, len(targets))
        for row in targets:
            sku_id = row["canonical_sku_id"]
            try:
                raw_payload = self.fetch_sku(row)
                if not raw_payload:
                    continue
                raw_snapshots.append({"canonical_sku_id": sku_id, "payload": raw_payload})
                parsed = self.parse_record(raw_payload, row, crawl_date)
                if parsed:
                    parsed_records.append(parsed)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[%s] Skip SKU %s: %s", self._retailer_id, sku_id, exc)

        logger.info(
            "[%s] Collected %d/%d SKU records.",
            self._retailer_id,
            len(parsed_records),
            len(targets),
        )
        return raw_snapshots, parsed_records

    def save_raw(
        self,
        raw_snapshots: list[dict[str, Any]],
        parsed_records: list[dict[str, Any]],
        raw_dir: Path,
        crawl_date: str,
    ) -> Path:
        """Persist an immutable timestamped JSON snapshot to data/raw/YYYY-MM-DD/.

        Args:
            raw_snapshots: Raw API payloads keyed by canonical_sku_id.
            parsed_records: Normalized records matching the intermediate schema.
            raw_dir: Root raw snapshot directory.
            crawl_date: Date string in YYYY-MM-DD format.

        Returns:
            Path to the newly created JSON snapshot file.
        """
        day_dir = raw_dir / crawl_date
        day_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(VN_TZ).strftime("%H%M%S")
        output_path = day_dir / f"{self._retailer_id}_{stamp}.json"
        envelope = {
            "retailer_id": self._retailer_id,
            "crawl_date": crawl_date,
            "captured_at": self.utc_now_iso(),
            "record_count": len(parsed_records),
            "records": parsed_records,
            "raw_payloads": raw_snapshots,
        }
        output_path.write_text(
            json.dumps(envelope, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        logger.info("[%s] Saved raw snapshot -> %s", self._retailer_id, output_path)
        return output_path

    def _build_record(
        self,
        sku_row: dict[str, Any],
        crawl_date: str,
        retailer_sku: str,
        product_name: str,
        original_price: Any,
        sale_price: Any,
        is_in_stock: bool,
        product_url: str,
    ) -> dict[str, Any]:
        """Construct a standardized intermediate price record."""
        return {
            "canonical_sku_id": sku_row["canonical_sku_id"],
            "retailer_id": self._retailer_id,
            "retailer_sku": retailer_sku,
            "product_name": product_name,
            "crawl_date": crawl_date,
            "original_price": original_price,
            "sale_price": sale_price,
            "is_in_stock": is_in_stock,
            "product_url": product_url,
            "crawled_at": self.utc_now_iso(),
        }

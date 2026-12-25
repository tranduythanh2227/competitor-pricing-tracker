"""Retailer Public API scrapers and offline read-only raw snapshot loader."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import re
from typing import Any, Iterable

import pandas as pd

from .base import BaseScraper, ScraperError
from .config import PipelineConfig

logger = logging.getLogger(__name__)
_DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class TikiScraper(BaseScraper):
    """Scraper for Tiki public product detail JSON API (v2)."""

    def fetch_sku(self, sku_row: dict[str, Any]) -> dict[str, Any] | None:
        """Fetch product JSON from Tiki v2 API."""
        product_id = self.normalize_key(sku_row[self.mapping_column])
        return self._request_json(f"{self.base_url}/{product_id}")

    def parse_record(
        self, raw_payload: dict[str, Any], sku_row: dict[str, Any], crawl_date: str
    ) -> dict[str, Any] | None:
        """Parse Tiki product payload into the standard intermediate schema."""
        sale = raw_payload.get("price")
        orig = raw_payload.get("original_price") or raw_payload.get("list_price") or sale
        return self._build_record(
            sku_row=sku_row,
            crawl_date=crawl_date,
            retailer_sku=str(raw_payload.get("id", sku_row[self.mapping_column])),
            product_name=raw_payload.get("name", ""),
            original_price=orig,
            sale_price=sale,
            is_in_stock=raw_payload.get("inventory_status") == "available",
            product_url=raw_payload.get("short_url", ""),
        )


class CellphoneSScraper(BaseScraper):
    """Scraper for CellphoneS GraphQL product API."""

    def __init__(
        self, retailer_id: str, retailer_cfg: dict[str, Any], http_cfg: dict[str, Any]
    ) -> None:
        """Initialize CellphoneS GraphQL scraper parameters."""
        super().__init__(retailer_id, retailer_cfg, http_cfg)
        self.province_id = int(retailer_cfg.get("province_id", 30))
        self.in_stock_id = int(retailer_cfg.get("in_stock_id", 46))

    def fetch_sku(self, sku_row: dict[str, Any]) -> dict[str, Any] | None:
        """Fetch product pricing node from CellphoneS GraphQL endpoint."""
        product_id = self.normalize_key(sku_row[self.mapping_column])
        query = (
            "query ($id: ID!, $provinceId: Int!) { "
            "product(id: $id, provinceId: $provinceId) { "
            "general { product_id name sku url_path } "
            "filterable { price special_price stock_available_id } } }"
        )
        payload = {
            "query": query,
            "variables": {"id": product_id, "provinceId": self.province_id},
        }
        data = self._request_json(self.base_url, method="POST", payload=payload)
        return ((data or {}).get("data") or {}).get("product")

    def parse_record(
        self, raw_payload: dict[str, Any], sku_row: dict[str, Any], crawl_date: str
    ) -> dict[str, Any] | None:
        """Parse CellphoneS GraphQL product payload into standard schema."""
        general = raw_payload.get("general") or {}
        filt = raw_payload.get("filterable") or {}
        orig, special = filt.get("price"), filt.get("special_price")
        sale = special if special and float(special) > 0 else orig
        url_path = general.get("url_path", "")
        return self._build_record(
            sku_row=sku_row,
            crawl_date=crawl_date,
            retailer_sku=str(general.get("product_id", sku_row[self.mapping_column])),
            product_name=general.get("name", ""),
            original_price=orig,
            sale_price=sale,
            is_in_stock=filt.get("stock_available_id") == self.in_stock_id,
            product_url=f"https://cellphones.com.vn/{url_path}" if url_path else "",
        )


class FptShopScraper(BaseScraper):
    """Scraper for FPT Shop public category search API with in-memory slug index."""

    def __init__(
        self, retailer_id: str, retailer_cfg: dict[str, Any], http_cfg: dict[str, Any]
    ) -> None:
        """Initialize FPT Shop category search scraper parameters."""
        super().__init__(retailer_id, retailer_cfg, http_cfg)
        self.order_channel = str(retailer_cfg.get("order_channel", "1"))
        self.categories = list(retailer_cfg.get("categories", ["dien-thoai"]))
        self.page_size = int(retailer_cfg.get("page_size", 24))
        self.max_pages = int(retailer_cfg.get("max_pages_per_category", 6))
        self.in_stock_code = int(retailer_cfg.get("in_stock_code", 11))
        self._catalog_index: dict[str, dict[str, Any]] | None = None

    def _load_catalog_index(self) -> dict[str, dict[str, Any]]:
        """Fetch paginated category listings once to avoid redundant per-SKU calls."""
        index: dict[str, dict[str, Any]] = {}
        headers = {"order-channel": self.order_channel}
        for cat_slug in self.categories:
            for page_idx in range(self.max_pages):
                payload = {
                    "sortMethod": "noi-bat",
                    "slug": cat_slug,
                    "skipCount": page_idx * self.page_size,
                    "maxResultCount": self.page_size,
                    "categoryType": "category",
                }
                data = self._request_json(
                    self.base_url, method="POST", payload=payload, extra_headers=headers
                )
                if data is None:
                    logger.warning(
                        "[%s] Failed page %d for %s; skipping page.",
                        self.retailer_id,
                        page_idx,
                        cat_slug,
                    )
                    continue
                items = data.get("items") or []
                for item in items:
                    if item.get("slug"):
                        index[item["slug"]] = item
                if len(items) < self.page_size:
                    break
        logger.info("[%s] Indexed %d catalog items.", self.retailer_id, len(index))
        return index

    def fetch_sku(self, sku_row: dict[str, Any]) -> dict[str, Any] | None:
        """Look up SKU item in the cached FPT Shop category catalog index."""
        if self._catalog_index is None:
            self._catalog_index = self._load_catalog_index()
        return self._catalog_index.get(self.normalize_key(sku_row[self.mapping_column]))

    def parse_record(
        self, raw_payload: dict[str, Any], sku_row: dict[str, Any], crawl_date: str
    ) -> dict[str, Any] | None:
        """Parse FPT Shop catalog item payload into standard schema."""
        first_sku = (raw_payload.get("skus") or [{}])[0]
        status_code = (first_sku.get("statusOnWeb") or {}).get("code")
        slug = raw_payload.get("slug", "")
        return self._build_record(
            sku_row=sku_row,
            crawl_date=crawl_date,
            retailer_sku=str(first_sku.get("sku", slug)),
            product_name=raw_payload.get("name", ""),
            original_price=raw_payload.get("originalPrice"),
            sale_price=raw_payload.get("currentPrice"),
            is_in_stock=status_code == self.in_stock_code,
            product_url=f"https://fptshop.com.vn/{slug}" if slug else "",
        )


class RawSnapshotLoader:
    """Read-only loader for immutable JSON snapshots stored under data/raw/."""

    def __init__(self, raw_dir: Path | str) -> None:
        """Initialize loader bound to a raw snapshot root directory.

        Args:
            raw_dir: Directory containing YYYY-MM-DD raw snapshot folders.
        """
        self.raw_dir = Path(raw_dir)

    def list_available_dates(self) -> list[str]:
        """List sorted YYYY-MM-DD snapshot directories available in raw_dir.

        Returns:
            Sorted list of date folder names.
        """
        if not self.raw_dir.is_dir():
            return []
        return sorted(
            entry.name
            for entry in self.raw_dir.iterdir()
            if entry.is_dir() and _DATE_DIR_RE.match(entry.name)
        )

    def load_date(self, crawl_date: str) -> pd.DataFrame:
        """Load and concatenate all JSON snapshots for a specific crawl_date.

        Args:
            crawl_date: Date folder name formatted as YYYY-MM-DD.

        Returns:
            Concatenated raw records DataFrame.

        Raises:
            ScraperError: If the date folder or JSON snapshots do not exist.
        """
        day_dir = self.raw_dir / crawl_date
        if not day_dir.is_dir():
            raise ScraperError(f"Raw snapshot directory not found: {day_dir}")
        paths = sorted(day_dir.glob("*.json"))
        if not paths:
            raise ScraperError(f"No JSON snapshots found in directory: {day_dir}")
        return self.load_paths(paths)

    def load_all_dates(self) -> pd.DataFrame:
        """Load and concatenate JSON snapshots across all available dates.

        Returns:
            Concatenated raw records DataFrame across all snapshot dates.

        Raises:
            ScraperError: If no snapshot dates or JSON files exist.
        """
        dates = self.list_available_dates()
        if not dates:
            raise ScraperError(f"No raw date directories found in: {self.raw_dir}")
        paths: list[Path] = []
        for crawl_date in dates:
            paths.extend(sorted((self.raw_dir / crawl_date).glob("*.json")))
        if not paths:
            raise ScraperError(f"No JSON snapshots found under: {self.raw_dir}")
        return self.load_paths(paths)

    def load_paths(self, raw_paths: Iterable[Path]) -> pd.DataFrame:
        """Read immutable raw JSON snapshots and stack rows via pd.concat.

        Args:
            raw_paths: Iterable of snapshot JSON file paths.

        Returns:
            Concatenated DataFrame of raw records.

        Raises:
            ScraperError: If a snapshot file is missing or contains invalid JSON.
        """
        paths = list(raw_paths)
        frames: list[pd.DataFrame] = []
        for path in paths:
            if not path.is_file():
                raise ScraperError(f"Raw snapshot file not found: {path}")
            try:
                envelope = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ScraperError(f"Failed to read snapshot {path}: {exc}") from exc
            recs = envelope.get("records", [])
            if recs:
                frames.append(pd.DataFrame(recs))

        if not frames:
            logger.warning("No records found across %d raw snapshot(s).", len(paths))
            return pd.DataFrame()

        combined = pd.concat(frames, axis=0, ignore_index=True)
        logger.info("Concatenated %d rows from %d snapshot(s).", len(combined), len(frames))
        return combined

    def __repr__(self) -> str:
        """Return readable representation of RawSnapshotLoader."""
        return (
            f"RawSnapshotLoader(raw_dir={str(self.raw_dir)!r}, "
            f"available_dates={len(self.list_available_dates())})"
        )


SCRAPER_REGISTRY: dict[str, type[BaseScraper]] = {
    "tiki": TikiScraper,
    "cellphones": CellphoneSScraper,
    "fptshop": FptShopScraper,
}


def build_scrapers(config: PipelineConfig | dict[str, Any]) -> list[BaseScraper]:
    """Instantiate all enabled retailer scrapers defined in configuration.

    Args:
        config: PipelineConfig instance or compatible config dictionary.

    Returns:
        List of enabled BaseScraper subclass instances.
    """
    if isinstance(config, PipelineConfig):
        http_cfg = config.http_config
        retailers_cfg = config.retailers_config
    else:
        http_cfg = config["http"]
        retailers_cfg = config["retailers"]

    scrapers: list[BaseScraper] = []
    for retailer_id, cfg in retailers_cfg.items():
        if cfg.get("enabled", True) and retailer_id in SCRAPER_REGISTRY:
            scrapers.append(SCRAPER_REGISTRY[retailer_id](retailer_id, cfg, http_cfg))
    return scrapers

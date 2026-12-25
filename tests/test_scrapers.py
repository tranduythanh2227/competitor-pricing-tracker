"""Offline unit tests for retailer scrapers and RawSnapshotLoader."""

from __future__ import annotations

from pathlib import Path
import shutil
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pricing_tracker.base import ScraperError  # noqa: E402
from pricing_tracker.scrapers import (  # noqa: E402
    CellphoneSScraper,
    FptShopScraper,
    RawSnapshotLoader,
    TikiScraper,
)

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
HTTP_CFG = {"timeout_sec": 5, "max_retries": 1, "user_agent": "test-agent"}


def test_tiki_parse_record_uses_list_price_fallback() -> None:
    """TikiScraper falls back to list_price when original_price is missing."""
    scraper = TikiScraper(
        "tiki",
        {"base_url": "https://example.invalid", "mapping_column": "tiki_id"},
        HTTP_CFG,
    )
    sku_row = {"canonical_sku_id": "SKU-1", "tiki_id": "123"}
    payload = {
        "id": 123,
        "name": "Demo Phone",
        "price": 9_000_000,
        "list_price": 10_000_000,
        "inventory_status": "available",
        "short_url": "https://tiki.vn/p123",
    }
    rec = scraper.parse_record(payload, sku_row, "2026-12-20")
    assert rec is not None
    assert rec["retailer_id"] == "tiki"
    assert rec["original_price"] == 10_000_000
    assert rec["sale_price"] == 9_000_000
    assert rec["is_in_stock"] is True


def test_cellphones_parse_record_special_price_fallback() -> None:
    """CellphoneSScraper uses price when special_price is zero."""
    scraper = CellphoneSScraper(
        "cellphones",
        {
            "base_url": "https://example.invalid",
            "mapping_column": "cellphones_id",
            "in_stock_id": 46,
        },
        HTTP_CFG,
    )
    sku_row = {"canonical_sku_id": "SKU-2", "cellphones_id": "456"}
    payload = {
        "general": {"product_id": 456, "name": "Demo CPS", "url_path": "demo.html"},
        "filterable": {"price": 12_000_000, "special_price": 0, "stock_available_id": 46},
    }
    rec = scraper.parse_record(payload, sku_row, "2026-12-20")
    assert rec is not None
    assert rec["sale_price"] == 12_000_000
    assert rec["original_price"] == 12_000_000
    assert rec["is_in_stock"] is True
    assert rec["product_url"] == "https://cellphones.com.vn/demo.html"


def test_fptshop_parse_record_stock_and_url() -> None:
    """FptShopScraper parses stock status code and canonical product URL."""
    scraper = FptShopScraper(
        "fptshop",
        {
            "base_url": "https://example.invalid",
            "mapping_column": "fptshop_slug",
            "in_stock_code": 11,
        },
        HTTP_CFG,
    )
    sku_row = {"canonical_sku_id": "SKU-3", "fptshop_slug": "dien-thoai/demo"}
    payload = {
        "slug": "dien-thoai/demo",
        "name": "Demo FPT",
        "originalPrice": 15_000_000,
        "currentPrice": 13_500_000,
        "skus": [{"sku": "001", "statusOnWeb": {"code": 99}}],
    }
    rec = scraper.parse_record(payload, sku_row, "2026-12-20")
    assert rec is not None
    assert rec["sale_price"] == 13_500_000
    assert rec["is_in_stock"] is False
    assert rec["product_url"] == "https://fptshop.com.vn/dien-thoai/demo"


def test_raw_snapshot_loader_reads_fixture_and_raises_missing(tmp_path: Path) -> None:
    """RawSnapshotLoader loads fixture JSON offline and raises on missing date."""
    raw_dir = tmp_path / "raw"
    day_dir = raw_dir / "2026-12-20"
    day_dir.mkdir(parents=True)
    shutil.copy2(FIXTURES_DIR / "raw_snapshot_sample.json", day_dir / "sample.json")

    loader = RawSnapshotLoader(raw_dir)
    assert loader.list_available_dates() == ["2026-12-20"]
    df = loader.load_date("2026-12-20")
    assert len(df) == 6
    assert "RawSnapshotLoader" in repr(loader)

    with pytest.raises(ScraperError, match="2099-01-01"):
        loader.load_date("2099-01-01")

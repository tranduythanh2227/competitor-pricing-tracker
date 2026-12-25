"""Offline unit tests for PricingAnalyzer, hand-calculated KPIs, and visualizer."""

from __future__ import annotations

import json
from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pricing_tracker.analyzer import PricingAnalyzer  # noqa: E402
from pricing_tracker.base import DataValidationError, MissingColumnError  # noqa: E402
from pricing_tracker.cleaner import PriceCleaner  # noqa: E402
from pricing_tracker.scrapers import RawSnapshotLoader  # noqa: E402
from pricing_tracker.visualizer import PricingVisualizer  # noqa: E402

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture()
def enriched_fixture() -> tuple[pd.DataFrame, pd.DataFrame, dict[str, int]]:
    """Build cleaned + enriched DataFrame from local JSON/CSV fixtures."""
    mapping_df = pd.read_csv(FIXTURES_DIR / "sku_mapping_sample.csv", dtype=str).fillna("")
    raw_df = RawSnapshotLoader(FIXTURES_DIR).load_paths(
        [FIXTURES_DIR / "raw_snapshot_sample.json"]
    )
    cleaner = PriceCleaner(min_valid_price=100_000)
    cleaned = cleaner.clean(raw_df, mapping_df)
    assert cleaner.last_report is not None
    analyzer = PricingAnalyzer(budget_max_vnd=7_000_000, midrange_max_vnd=15_000_000)
    enriched = analyzer.enrich_metrics(cleaned)
    return cleaned, enriched, cleaner.last_report.to_dict()


def test_kpi_invariants_hand_calculated_in_stock(
    enriched_fixture: tuple[pd.DataFrame, pd.DataFrame, dict[str, int]],
) -> None:
    """In-stock benchmarks exclude OOS prices and match hand-calculated KPIs."""
    _, enriched, report_dict = enriched_fixture
    assert report_dict["input_rows"] == 6
    assert report_dict["output_rows"] == 6

    s26 = enriched.loc[enriched["canonical_sku_id"] == "SAMSUNG-S26U-12-256"]
    tiki = s26.loc[s26["retailer_id"] == "tiki"].iloc[0]
    fpt = s26.loc[s26["retailer_id"] == "fptshop"].iloc[0]
    cps = s26.loc[s26["retailer_id"] == "cellphones"].iloc[0]

    # OOS CellphoneS price (15M) must NOT skew market_avg (20M) or market_min (17M)
    assert tiki["market_avg_price"] == pytest.approx(20_000_000.0, abs=1e-2)
    assert tiki["market_min_price"] == pytest.approx(17_000_000.0, abs=1e-2)
    assert tiki["discount_pct"] == pytest.approx(15.0, abs=1e-2)
    assert fpt["discount_pct"] == pytest.approx(8.0, abs=1e-2)
    assert tiki["price_index"] == pytest.approx(85.0, abs=1e-2)
    assert fpt["price_index"] == pytest.approx(115.0, abs=1e-2)
    assert bool(tiki["is_lowest_price"]) is True
    assert bool(fpt["is_lowest_price"]) is False
    assert bool(cps["is_lowest_price"]) is False
    assert tiki["gap_to_min_pct"] == pytest.approx(0.0, abs=1e-2)
    assert fpt["gap_to_min_pct"] == pytest.approx(35.29, abs=1e-2)

    # Price tier checks
    assert tiki["price_tier"] == "Flagship"
    rn15 = enriched.loc[enriched["canonical_sku_id"] == "XIAOMI-RN15-6-128"].iloc[0]
    oppo = enriched.loc[enriched["canonical_sku_id"] == "OPPO-A5-6-128"].iloc[0]
    assert rn15["price_tier"] == "Mid-range"
    assert oppo["price_tier"] == "Budget"


def test_enrich_metrics_edge_cases() -> None:
    """PricingAnalyzer raises explicit custom errors on empty or incomplete frames."""
    analyzer = PricingAnalyzer()
    with pytest.raises(DataValidationError, match="empty"):
        analyzer.enrich_metrics(pd.DataFrame())
    with pytest.raises(MissingColumnError, match="sale_price"):
        analyzer.enrich_metrics(pd.DataFrame([{"canonical_sku_id": "X"}]))


def test_summarize_and_export_summary_json(
    tmp_path: Path,
    enriched_fixture: tuple[pd.DataFrame, pd.DataFrame, dict[str, int]],
) -> None:
    """Summary JSON exports UTF-8 metrics and human-readable key_findings."""
    _, enriched, _ = enriched_fixture
    analyzer = PricingAnalyzer()
    summary = analyzer.summarize(enriched)
    out_path = analyzer.export_summary(summary, tmp_path / "summary.json")

    assert out_path.is_file()
    loaded = json.loads(out_path.read_text(encoding="utf-8"))
    assert loaded["overview"]["total_rows"] == 6
    assert loaded["overview"]["tracked_skus"] == 3
    assert len(loaded["key_findings"]) >= 3
    assert any(r["retailer_id"] == "tiki" for r in loaded["by_retailer"])


def test_visualizer_exports_charts(
    tmp_path: Path,
    enriched_fixture: tuple[pd.DataFrame, pd.DataFrame, dict[str, int]],
) -> None:
    """PricingVisualizer writes 2 non-empty PNG charts without GUI interaction."""
    _, enriched, _ = enriched_fixture
    summary = PricingAnalyzer().summarize(enriched)
    viz = PricingVisualizer(charts_dir=tmp_path / "charts", dpi=150)
    paths = viz.generate_charts(enriched, summary=summary)

    assert len(paths) == 2
    for chart in paths:
        assert chart.is_file()
        assert chart.suffix == ".png"
        assert chart.stat().st_size > 1_000
    assert "PricingVisualizer" in repr(viz)

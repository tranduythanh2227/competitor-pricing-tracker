"""Offline tests for PipelineConfig, public facade __all__, and PricingPipeline."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pricing_tracker  # noqa: E402
from pricing_tracker.analyzer import PricingAnalyzer, PricingPipeline  # noqa: E402
from pricing_tracker.base import ConfigError  # noqa: E402
from pricing_tracker.cleaner import PriceCleaner  # noqa: E402
from pricing_tracker.config import PipelineConfig  # noqa: E402
from pricing_tracker.scrapers import build_scrapers  # noqa: E402
from pricing_tracker.visualizer import PricingVisualizer  # noqa: E402

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def test_pipeline_config_validation_errors(tmp_path: Path) -> None:
    """PipelineConfig raises ConfigError on missing files or invalid bounds."""
    with pytest.raises(ConfigError, match="not found"):
        PipelineConfig.from_yaml(tmp_path / "missing.yaml")

    bad_cfg = tmp_path / "bad.yaml"
    bad_cfg.write_text("paths: {}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="http"):
        PipelineConfig.from_yaml(bad_cfg)

    valid_text = (FIXTURES_DIR / "config_sample.yaml").read_text(encoding="utf-8")
    bad_thresh = tmp_path / "bad_thresh.yaml"
    bad_thresh.write_text(
        valid_text.replace("min_coverage_pct: 80.0", "min_coverage_pct: 150.0"),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="min_coverage_pct"):
        PipelineConfig.from_yaml(bad_thresh)


def test_public_facade_exports(tmp_path: Path) -> None:
    """Thin __init__ facade exposes all required functions in __all__."""
    expected = {
        "load_raw_data",
        "clean_prices",
        "get_cleaning_stats",
        "aggregate_metrics",
        "summarize_market",
        "generate_charts",
    }
    assert expected.issubset(set(pricing_tracker.__all__))

    raw_dir = tmp_path / "raw"
    day_dir = raw_dir / "2026-12-20"
    day_dir.mkdir(parents=True)
    shutil.copy2(FIXTURES_DIR / "raw_snapshot_sample.json", day_dir / "sample.json")

    raw_df = pricing_tracker.load_raw_data(raw_dir, crawl_date="2026-12-20")
    mapping_df = pd.read_csv(FIXTURES_DIR / "sku_mapping_sample.csv", dtype=str).fillna("")
    cleaned = pricing_tracker.clean_prices(raw_df, mapping_df)
    stats = pricing_tracker.get_cleaning_stats(raw_df, mapping_df)
    enriched = pricing_tracker.aggregate_metrics(cleaned)
    summary = pricing_tracker.summarize_market(enriched)
    charts = pricing_tracker.generate_charts(enriched, tmp_path / "charts", summary=summary)

    assert len(cleaned) == 6
    assert stats.output_rows == 6
    assert len(charts) == 2


def test_pipeline_end_to_end_from_raw_skip_db(tmp_path: Path) -> None:
    """PricingPipeline runs offline from raw snapshot and writes all artifacts."""
    cfg_path = tmp_path / "config.yaml"
    shutil.copy2(FIXTURES_DIR / "config_sample.yaml", cfg_path)
    shutil.copy2(FIXTURES_DIR / "sku_mapping_sample.csv", tmp_path / "sku_mapping.csv")

    raw_day = tmp_path / "raw" / "2026-12-20"
    raw_day.mkdir(parents=True)
    shutil.copy2(FIXTURES_DIR / "raw_snapshot_sample.json", raw_day / "sample.json")

    config = PipelineConfig.from_yaml(cfg_path, root_dir=tmp_path)
    pipeline = PricingPipeline(
        config=config,
        scrapers=build_scrapers(config),
        cleaner=PriceCleaner(
            required_columns=config.required_columns,
            min_valid_price=config.min_valid_price_vnd,
        ),
        loader=None,
        analyzer=PricingAnalyzer(
            budget_max_vnd=config.budget_max_vnd,
            midrange_max_vnd=config.midrange_max_vnd,
        ),
        visualizer=PricingVisualizer(charts_dir=config.charts_dir, dpi=150),
    )
    assert len(pipeline) == 3
    assert "PricingPipeline" in repr(pipeline)

    res = pipeline.run(stage="all", from_raw="2026-12-20", skip_db=True)
    assert res["stages"] == ["extract", "clean", "analyze", "visualize"]
    assert res["cleaned_rows"] == 6
    assert Path(res["processed_csv"]).is_file()
    assert config.summary_json.is_file()
    summary = json.loads(config.summary_json.read_text(encoding="utf-8"))
    assert "cleaning_report" in summary
    assert len(res["charts"]) == 2


def test_pipeline_from_raw_all_multi_day(tmp_path: Path) -> None:
    """--from-raw all combines multiple snapshot dates and counts price changes."""
    cfg_path = tmp_path / "config.yaml"
    shutil.copy2(FIXTURES_DIR / "config_sample.yaml", cfg_path)
    shutil.copy2(FIXTURES_DIR / "sku_mapping_sample.csv", tmp_path / "sku_mapping.csv")

    raw_day1 = tmp_path / "raw" / "2026-12-20"
    raw_day2 = tmp_path / "raw" / "2026-12-21"
    raw_day1.mkdir(parents=True)
    raw_day2.mkdir(parents=True)
    shutil.copy2(FIXTURES_DIR / "raw_snapshot_sample.json", raw_day1 / "sample.json")

    day2_payload = json.loads(
        (FIXTURES_DIR / "raw_snapshot_sample.json").read_text(encoding="utf-8")
    )
    day2_payload["crawl_date"] = "2026-12-21"
    for idx, rec in enumerate(day2_payload["records"]):
        rec["crawl_date"] = "2026-12-21"
        rec["crawled_at"] = "2026-12-21T01:00:00+00:00"
        if idx == 0:
            rec["sale_price"] = 18_000_000  # increase vs 17M
        elif idx == 1:
            rec["sale_price"] = 22_000_000  # decrease vs 23M
    (raw_day2 / "sample.json").write_text(
        json.dumps(day2_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    config = PipelineConfig.from_yaml(cfg_path, root_dir=tmp_path)
    pipeline = PricingPipeline(
        config=config,
        scrapers=build_scrapers(config),
        cleaner=PriceCleaner(
            required_columns=config.required_columns,
            min_valid_price=config.min_valid_price_vnd,
        ),
        loader=None,
        analyzer=PricingAnalyzer(
            budget_max_vnd=config.budget_max_vnd,
            midrange_max_vnd=config.midrange_max_vnd,
        ),
        visualizer=PricingVisualizer(charts_dir=config.charts_dir, dpi=150),
    )

    res = pipeline.run(stage="all", from_raw="all", skip_db=True)
    assert res["crawl_date"] == "all"
    assert res["cleaned_rows"] == 12
    summary = json.loads(config.summary_json.read_text(encoding="utf-8"))
    assert summary["overview"]["crawl_dates"] == ["2026-12-20", "2026-12-21"]
    assert summary["overview"]["total_rows"] == 12
    assert summary["price_changes"] == {
        "FIRST_SEEN": 6,
        "INCREASE": 1,
        "DECREASE": 1,
        "UNCHANGED": 4,
    }
    assert len(res["charts"]) == 2


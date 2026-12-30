"""Single root CLI entrypoint for Competitor Pricing & Promotion Tracker."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from pricing_tracker.analyzer import PricingAnalyzer, PricingPipeline  # noqa: E402
from pricing_tracker.base import PricingTrackerError  # noqa: E402
from pricing_tracker.cleaner import PriceCleaner  # noqa: E402
from pricing_tracker.config import PipelineConfig  # noqa: E402
from pricing_tracker.loader import PostgresLoader  # noqa: E402
from pricing_tracker.scrapers import build_scrapers  # noqa: E402
from pricing_tracker.visualizer import PricingVisualizer  # noqa: E402

_STAGE_CHOICES: tuple[str, ...] = (
    "extract",
    "clean",
    "load",
    "analyze",
    "visualize",
    "all",
)


def _configure_logging(log_path: Path, level_name: str) -> None:
    """Configure file logging to outputs/pipeline.log without noisy stdout dumps."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    level = getattr(logging, level_name.upper(), logging.INFO)
    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)
    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for pipeline execution.

    Args:
        argv: Optional list of command-line arguments.

    Returns:
        Parsed argparse.Namespace instance.
    """
    parser = argparse.ArgumentParser(
        description="Competitor Pricing & Promotion Tracker ETL CLI"
    )
    parser.add_argument(
        "--stage",
        choices=_STAGE_CHOICES,
        default="all",
        help="Pipeline stage to execute (default: all).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "config.yaml",
        help="Path to YAML configuration file.",
    )
    parser.add_argument(
        "--from-raw",
        dest="from_raw",
        type=str,
        default=None,
        metavar="YYYY-MM-DD|all",
        help="Replay offline from data/raw/YYYY-MM-DD or all dates without APIs.",
    )
    parser.add_argument(
        "--skip-db",
        action="store_true",
        help="Skip PostgreSQL UPSERT and etl_run_logs insertion.",
    )
    return parser.parse_args(argv)


def _safe_write(stream: object, text: str) -> None:
    """Write to stdout/stderr only when available (pythonw.exe sets them to None)."""
    if stream is not None:
        stream.write(text)  # type: ignore[union-attr]


def main(argv: list[str] | None = None) -> int:
    """Run the requested pipeline stage and return a process exit code.

    Args:
        argv: Optional list of command-line arguments.

    Returns:
        0 on success, 1 on any handled or unexpected error.
    """
    args = parse_args(argv)
    logger = logging.getLogger("run")
    try:
        config = PipelineConfig.from_yaml(args.config, root_dir=PROJECT_ROOT)
        _configure_logging(config.pipeline_log, config.log_level)
        logger.info(
            "Starting stage=%s | from_raw=%s | skip_db=%s",
            args.stage,
            args.from_raw,
            args.skip_db,
        )

        scrapers = build_scrapers(config)
        cleaner = PriceCleaner(
            required_columns=config.required_columns,
            min_valid_price=config.min_valid_price_vnd,
        )
        need_db = (not args.skip_db) and args.stage in ("load", "all")
        loader = PostgresLoader() if need_db else None
        analyzer = PricingAnalyzer(
            budget_max_vnd=config.budget_max_vnd,
            midrange_max_vnd=config.midrange_max_vnd,
        )
        visualizer = PricingVisualizer(charts_dir=config.charts_dir, dpi=150)

        pipeline = PricingPipeline(
            config=config,
            scrapers=scrapers,
            cleaner=cleaner,
            loader=loader,
            analyzer=analyzer,
            visualizer=visualizer,
        )
        result = pipeline.run(
            stage=args.stage, from_raw=args.from_raw, skip_db=args.skip_db
        )
        for completed_stage in result.get("stages", []):
            _safe_write(sys.stdout, f"[done] {completed_stage}\n")
        logger.info("Completed stage=%s successfully.", args.stage)
        return 0
    except PricingTrackerError as exc:
        logger.error("Pipeline error: %s", exc)
        _safe_write(sys.stderr, f"[error] {exc}\n")
        return 1
    except Exception as exc:
        logger.exception("Unhandled pipeline error: %s", exc)
        _safe_write(sys.stderr, f"[error] {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

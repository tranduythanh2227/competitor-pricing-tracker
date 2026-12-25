"""YAML configuration loader and validator for the pricing tracker pipeline."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .base import ConfigError

_REQUIRED_SECTIONS: tuple[str, ...] = (
    "paths",
    "http",
    "retailers",
    "data_quality",
    "analytics",
)
_REQUIRED_PATHS: tuple[str, ...] = (
    "raw_dir",
    "processed_dir",
    "sku_mapping_file",
    "schema_sql",
    "analytics_views_sql",
    "outputs_dir",
    "charts_dir",
    "summary_json",
    "pipeline_log",
)
_REQUIRED_HTTP: tuple[str, ...] = ("timeout_sec", "max_retries", "user_agent")


class PipelineConfig:
    """Validated configuration object backed by config.yaml."""

    def __init__(
        self, data: dict[str, Any], config_path: Path, root_dir: Path
    ) -> None:
        """Store validated configuration dictionary and path roots.

        Args:
            data: Validated YAML dictionary.
            config_path: Resolved path to the source YAML file.
            root_dir: Repository root used to resolve relative paths.
        """
        self._data = data
        self._config_path = config_path
        self._root_dir = root_dir

    @classmethod
    def from_yaml(
        cls, path: Path | str, root_dir: Path | None = None
    ) -> PipelineConfig:
        """Load and validate pipeline configuration from a YAML file.

        Args:
            path: Path to config.yaml.
            root_dir: Optional repository root directory; defaults to path parent.

        Returns:
            Validated PipelineConfig instance.

        Raises:
            ConfigError: If the file is missing, invalid YAML, or fails schema checks.
        """
        config_path = Path(path).resolve()
        if not config_path.is_file():
            raise ConfigError(f"Config file not found: {config_path}")

        try:
            raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            raise ConfigError(f"Failed to parse config file {config_path}: {exc}") from exc

        if not isinstance(raw, dict):
            raise ConfigError(f"Config file must contain a YAML mapping: {config_path}")

        cls._validate_schema(raw, config_path)
        resolved_root = Path(root_dir).resolve() if root_dir else config_path.parent
        return cls(data=raw, config_path=config_path, root_dir=resolved_root)

    @staticmethod
    def _validate_schema(raw: dict[str, Any], config_path: Path) -> None:
        """Validate required sections, keys, and numeric bounds."""
        for section in _REQUIRED_SECTIONS:
            if section not in raw or not isinstance(raw[section], dict):
                raise ConfigError(
                    f"Missing or invalid section '{section}' in {config_path}"
                )

        paths_cfg = raw["paths"]
        for key in _REQUIRED_PATHS:
            if not isinstance(paths_cfg.get(key), str) or not paths_cfg[key].strip():
                raise ConfigError(
                    f"Missing or empty key 'paths.{key}' in {config_path}"
                )

        http_cfg = raw["http"]
        for key in _REQUIRED_HTTP:
            if key not in http_cfg or http_cfg[key] in (None, ""):
                raise ConfigError(f"Missing key 'http.{key}' in {config_path}")

        if not raw["retailers"]:
            raise ConfigError(f"Section 'retailers' must not be empty in {config_path}")

        dq_cfg = raw["data_quality"]
        req_cols = dq_cfg.get("required_columns")
        if not isinstance(req_cols, list) or not req_cols:
            raise ConfigError(
                f"Key 'data_quality.required_columns' must be a non-empty list in {config_path}"
            )

        min_price = PipelineConfig._require_number(
            dq_cfg, "min_valid_price_vnd", "data_quality", config_path
        )
        if min_price < 0:
            raise ConfigError(
                f"Key 'data_quality.min_valid_price_vnd' must be >= 0 in {config_path}"
            )

        min_cov = PipelineConfig._require_number(
            dq_cfg, "min_coverage_pct", "data_quality", config_path
        )
        if not (0 < min_cov <= 100):
            raise ConfigError(
                f"Key 'data_quality.min_coverage_pct' must be in (0, 100] in {config_path}"
            )

        tiers_cfg = raw["analytics"].get("price_tiers")
        if not isinstance(tiers_cfg, dict):
            raise ConfigError(
                f"Missing section 'analytics.price_tiers' in {config_path}"
            )

        budget_max = PipelineConfig._require_number(
            tiers_cfg, "budget_max_vnd", "analytics.price_tiers", config_path
        )
        midrange_max = PipelineConfig._require_number(
            tiers_cfg, "midrange_max_vnd", "analytics.price_tiers", config_path
        )
        if not (0 < budget_max < midrange_max):
            raise ConfigError(
                "Keys 'analytics.price_tiers' must satisfy "
                f"0 < budget_max_vnd < midrange_max_vnd in {config_path}"
            )

    @staticmethod
    def _require_number(
        section_dict: dict[str, Any], key: str, section_name: str, config_path: Path
    ) -> float:
        """Extract a numeric configuration value or raise ConfigError."""
        value = section_dict.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(
                f"Key '{section_name}.{key}' must be a number in {config_path}"
            )
        return float(value)

    def _resolve_path(self, key: str) -> Path:
        """Resolve a configured relative path against root_dir."""
        return self._root_dir / self._data["paths"][key]

    @property
    def config_path(self) -> Path:
        """Return resolved config YAML path."""
        return self._config_path

    @property
    def root_dir(self) -> Path:
        """Return repository root directory."""
        return self._root_dir

    @property
    def raw_dir(self) -> Path:
        """Return immutable raw snapshots directory path."""
        return self._resolve_path("raw_dir")

    @property
    def processed_dir(self) -> Path:
        """Return cleaned CSV outputs directory path."""
        return self._resolve_path("processed_dir")

    @property
    def sku_mapping_file(self) -> Path:
        """Return canonical SKU mapping CSV path."""
        return self._resolve_path("sku_mapping_file")

    @property
    def schema_sql(self) -> Path:
        """Return PostgreSQL schema DDL SQL path."""
        return self._resolve_path("schema_sql")

    @property
    def analytics_views_sql(self) -> Path:
        """Return PostgreSQL analytical views SQL path."""
        return self._resolve_path("analytics_views_sql")

    @property
    def outputs_dir(self) -> Path:
        """Return analytical outputs root directory path."""
        return self._resolve_path("outputs_dir")

    @property
    def charts_dir(self) -> Path:
        """Return exported static charts directory path."""
        return self._resolve_path("charts_dir")

    @property
    def summary_json(self) -> Path:
        """Return market summary JSON output path."""
        return self._resolve_path("summary_json")

    @property
    def pipeline_log(self) -> Path:
        """Return pipeline execution log file path."""
        return self._resolve_path("pipeline_log")

    @property
    def min_valid_price_vnd(self) -> float:
        """Return minimum valid sale price threshold in VND."""
        return float(self._data["data_quality"]["min_valid_price_vnd"])

    @property
    def min_coverage_pct(self) -> float:
        """Return minimum expected retailer coverage percentage."""
        return float(self._data["data_quality"]["min_coverage_pct"])

    @property
    def required_columns(self) -> tuple[str, ...]:
        """Return tuple of required raw DataFrame column names."""
        return tuple(self._data["data_quality"]["required_columns"])

    @property
    def budget_max_vnd(self) -> float:
        """Return upper price threshold (exclusive) for Budget tier in VND."""
        return float(self._data["analytics"]["price_tiers"]["budget_max_vnd"])

    @property
    def midrange_max_vnd(self) -> float:
        """Return upper price threshold (exclusive) for Mid-range tier in VND."""
        return float(self._data["analytics"]["price_tiers"]["midrange_max_vnd"])

    @property
    def http_config(self) -> dict[str, Any]:
        """Return copy of shared HTTP settings dictionary."""
        return dict(self._data["http"])

    @property
    def retailers_config(self) -> dict[str, dict[str, Any]]:
        """Return copy of retailer configuration mapping."""
        return {k: dict(v) for k, v in self._data["retailers"].items()}

    @property
    def log_level(self) -> str:
        """Return configured logging level string."""
        return str(self._data.get("logging", {}).get("level", "INFO")).upper()

    @property
    def raw_dict(self) -> dict[str, Any]:
        """Return underlying validated configuration dictionary copy."""
        return dict(self._data)

    def __repr__(self) -> str:
        """Return readable summary of PipelineConfig."""
        return (
            f"PipelineConfig(config_path={self._config_path.name!r}, "
            f"retailers={list(self._data['retailers'].keys())}, "
            f"min_coverage_pct={self.min_coverage_pct})"
        )

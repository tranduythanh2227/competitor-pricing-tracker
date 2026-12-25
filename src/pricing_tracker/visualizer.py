"""Static chart exporter for competitive pricing insights (no plt.show())."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from .base import DataValidationError

logger = logging.getLogger(__name__)

_TIER_ORDER: tuple[str, ...] = ("Budget", "Mid-range", "Flagship")
_PALETTE: tuple[str, ...] = ("#1F4E79", "#2E8B57", "#D97706", "#6B7280")


class PricingVisualizer:
    """Exports publication-ready static PNG charts to outputs/charts/."""

    def __init__(self, charts_dir: Path | str, dpi: int = 150) -> None:
        """Initialize visualizer output folder and resolution.

        Args:
            charts_dir: Directory where PNG charts will be saved.
            dpi: Image resolution in dots per inch (minimum 150 recommended).
        """
        self.charts_dir = Path(charts_dir)
        self.dpi = int(dpi)

    def generate_charts(
        self, enriched_df: pd.DataFrame, summary: dict[str, Any] | None = None
    ) -> list[Path]:
        """Generate static analytical charts from enriched pricing data.

        Args:
            enriched_df: DataFrame produced by PricingAnalyzer.enrich_metrics().
            summary: Optional summary dictionary produced by PricingAnalyzer.summarize().

        Returns:
            List of generated PNG file paths.

        Raises:
            DataValidationError: If enriched_df is empty.
        """
        if enriched_df.empty:
            raise DataValidationError(
                "Cannot generate charts from an empty enriched DataFrame."
            )

        self.charts_dir.mkdir(parents=True, exist_ok=True)
        chart_paths = [
            self._plot_retailer_price_index(enriched_df, summary),
            self._plot_price_tier_discount(enriched_df),
        ]
        logger.info("Generated %d chart(s) in %s", len(chart_paths), self.charts_dir)
        return chart_paths

    def _plot_retailer_price_index(
        self, enriched_df: pd.DataFrame, summary: dict[str, Any] | None
    ) -> Path:
        """Export side-by-side Price Index and Lowest-Price Win Rate chart."""
        if summary and summary.get("by_retailer"):
            stats_df = pd.DataFrame(summary["by_retailer"])
        else:
            in_stock = enriched_df.loc[enriched_df["is_in_stock"].astype(bool)]
            source = in_stock if not in_stock.empty else enriched_df
            stats_df = (
                source.groupby("retailer_id", as_index=False)
                .agg(
                    avg_price_index=("price_index", "mean"),
                    lowest_price_win_rate_pct=("is_lowest_price", "mean"),
                )
                .assign(
                    lowest_price_win_rate_pct=lambda d: (
                        d["lowest_price_win_rate_pct"] * 100.0
                    )
                )
            )
        stats_df = stats_df.sort_values("avg_price_index").reset_index(drop=True)

        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11, 4.8), dpi=self.dpi)
        retailers = stats_df["retailer_id"].str.upper().tolist()
        x_pos = np.arange(len(retailers))

        bars1 = ax1.bar(
            x_pos,
            stats_df["avg_price_index"],
            color=_PALETTE[0],
            width=0.58,
            label="Avg Price Index",
        )
        ax1.axhline(100.0, color="#DC2626", linestyle="--", linewidth=1.2, label="Market Avg (100)")
        ax1.set_xticks(x_pos)
        ax1.set_xticklabels(retailers)
        ax1.set_ylabel("Price Index (Market Avg = 100)")
        ax1.set_xlabel("Retailer")
        ax1.set_title("Average Price Index by Retailer (In-Stock)")
        ax1.set_ylim(
            min(90.0, float(stats_df["avg_price_index"].min()) - 4.0),
            max(110.0, float(stats_df["avg_price_index"].max()) + 4.0),
        )
        ax1.legend(loc="upper left", fontsize=8)
        ax1.grid(axis="y", linestyle=":", alpha=0.5)
        for bar in bars1:
            val = bar.get_height()
            ax1.text(
                bar.get_x() + bar.get_width() / 2,
                val + 0.3,
                f"{val:.2f}",
                ha="center",
                va="bottom",
                fontsize=8,
            )

        bars2 = ax2.bar(
            x_pos,
            stats_df["lowest_price_win_rate_pct"],
            color=_PALETTE[1],
            width=0.58,
            label="Lowest-Price Win Rate (%)",
        )
        ax2.set_xticks(x_pos)
        ax2.set_xticklabels(retailers)
        ax2.set_ylabel("Win Rate (%)")
        ax2.set_xlabel("Retailer")
        ax2.set_title("Lowest-Price Win Rate by Retailer (%)")
        ax2.set_ylim(0, min(115.0, float(stats_df["lowest_price_win_rate_pct"].max()) + 15.0))
        ax2.legend(loc="upper right", fontsize=8)
        ax2.grid(axis="y", linestyle=":", alpha=0.5)
        for bar in bars2:
            val = bar.get_height()
            ax2.text(
                bar.get_x() + bar.get_width() / 2,
                val + 1.0,
                f"{val:.1f}%",
                ha="center",
                va="bottom",
                fontsize=8,
            )

        fig.suptitle("Competitor Pricing Position Overview", fontsize=12, fontweight="bold")
        fig.tight_layout(rect=(0, 0, 1, 0.94))
        output_path = self.charts_dir / "retailer_price_index.png"
        fig.savefig(output_path, dpi=self.dpi)
        plt.close(fig)
        return output_path

    def _plot_price_tier_discount(self, enriched_df: pd.DataFrame) -> Path:
        """Export grouped bar chart of average discount depth by price tier and retailer."""
        pivot = (
            enriched_df.groupby(["price_tier", "retailer_id"])["discount_pct"]
            .mean()
            .unstack(fill_value=0.0)
        )
        ordered_tiers = [t for t in _TIER_ORDER if t in pivot.index]
        extra_tiers = [t for t in pivot.index if t not in ordered_tiers]
        pivot = pivot.reindex(ordered_tiers + extra_tiers)

        fig, ax = plt.subplots(figsize=(9.5, 5.0), dpi=self.dpi)
        x_pos = np.arange(len(pivot.index))
        retailers = list(pivot.columns)
        width = 0.72 / max(len(retailers), 1)

        for idx, retailer in enumerate(retailers):
            offset = (idx - (len(retailers) - 1) / 2.0) * width
            bars = ax.bar(
                x_pos + offset,
                pivot[retailer].values,
                width=width,
                color=_PALETTE[idx % len(_PALETTE)],
                label=retailer.upper(),
            )
            for bar in bars:
                val = bar.get_height()
                ax.text(
                    bar.get_x() + bar.get_width() / 2,
                    val + 0.25,
                    f"{val:.1f}%",
                    ha="center",
                    va="bottom",
                    fontsize=7.5,
                )

        ax.set_xticks(x_pos)
        ax.set_xticklabels(list(pivot.index))
        ax.set_xlabel("Price Tier (VND)")
        ax.set_ylabel("Average Discount Depth (%)")
        ax.set_title("Average Discount Depth (%) by Price Tier and Retailer")
        max_val = float(pivot.values.max()) if pivot.size else 10.0
        ax.set_ylim(0, max(10.0, max_val + 4.0))
        ax.legend(title="Retailer", fontsize=8)
        ax.grid(axis="y", linestyle=":", alpha=0.5)

        fig.tight_layout()
        output_path = self.charts_dir / "price_tier_discount.png"
        fig.savefig(output_path, dpi=self.dpi)
        plt.close(fig)
        return output_path

    def __repr__(self) -> str:
        """Return readable representation of PricingVisualizer."""
        return f"PricingVisualizer(charts_dir={str(self.charts_dir)!r}, dpi={self.dpi})"

"""
Self-improvement engine.

After every OPTIMIZATION_INTERVAL_DAYS trading days, this module:
  1. Pulls all closed trades from the database
  2. Calculates each signal's correlation with trade P&L
  3. Adjusts signal weights proportionally (gradient-ascent style)
  4. Saves the new weights back to the database

This makes the bot progressively better at knowing *which* signals to trust
for the specific stocks in the universe.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from loguru import logger

from config.settings import DEFAULT_SIGNAL_WEIGHTS, OPTIMIZATION_INTERVAL_DAYS, TIMEZONE

_NY = ZoneInfo(TIMEZONE)

# Learning rate — how aggressively to shift weights each cycle
LEARNING_RATE = 0.25
# Minimum weight any signal can drop to (prevent total exclusion)
MIN_WEIGHT = 0.05
# Maximum weight any signal can grow to
MAX_WEIGHT = 0.40


class StrategyOptimizer:
    """
    Analyses closed trade history and adjusts signal weights.
    Must be passed a reference to the StorageManager at runtime to avoid
    circular imports.
    """

    def __init__(self, storage) -> None:
        self._storage = storage

    # ── Public API ────────────────────────────────────────────────────────────

    def should_optimize(self) -> bool:
        """True if enough days have elapsed since the last optimization."""
        last = self._storage.get_last_optimization_date()
        if last is None:
            return True
        days_since = (datetime.now(_NY).date() - last).days
        return days_since >= OPTIMIZATION_INTERVAL_DAYS

    def run(self) -> dict[str, float]:
        """
        Run a full optimization cycle.
        Returns the new (normalised) weights dict.
        """
        logger.info("🔧 Running strategy optimizer…")

        trades_df = self._storage.get_closed_trades_df()

        if trades_df.empty or len(trades_df) < 5:
            logger.info("Not enough trade history for optimization — keeping defaults.")
            return dict(DEFAULT_SIGNAL_WEIGHTS)

        new_weights = self._compute_new_weights(trades_df)
        self._storage.save_signal_weights(new_weights)
        self._storage.record_optimization(
            date=datetime.now(_NY).date(),
            old_weights=self._storage.get_signal_weights(),
            new_weights=new_weights,
            trade_count=len(trades_df),
            sharpe=self._sharpe(trades_df["pnl_pct"]),
        )

        logger.info(f"Optimization complete. New weights: {new_weights}")
        return new_weights

    # ── Private helpers ───────────────────────────────────────────────────────

    def _compute_new_weights(self, trades_df: pd.DataFrame) -> dict[str, float]:
        """
        Core weight-adjustment logic.

        For each signal, compute Pearson correlation between that signal's
        score at entry and the resulting trade P&L %.  Signals with stronger
        positive correlation get a higher weight.
        """
        current_weights = self._storage.get_signal_weights() or dict(DEFAULT_SIGNAL_WEIGHTS)
        new_weights     = dict(current_weights)

        signal_names = list(DEFAULT_SIGNAL_WEIGHTS.keys())

        # Parse signal scores stored as JSON in the trades table
        def extract_score(row, signal: str) -> float:
            try:
                scores = json.loads(row.get("signal_scores_json", "{}"))
                return float(scores.get(signal, 0.5))
            except Exception:
                return 0.5

        pnl = trades_df["pnl_pct"].values

        for sig in signal_names:
            scores = np.array([extract_score(row, sig) for _, row in trades_df.iterrows()])
            if scores.std() < 1e-6:
                continue   # constant signal — no information

            corr = np.corrcoef(scores, pnl)[0, 1]
            if np.isnan(corr):
                continue

            # Gradient update: shift weight in direction of correlation
            delta = LEARNING_RATE * corr * current_weights.get(sig, MIN_WEIGHT)
            new_weights[sig] = float(
                np.clip(current_weights.get(sig, MIN_WEIGHT) + delta, MIN_WEIGHT, MAX_WEIGHT)
            )

        # Re-normalise so weights sum to 1
        total = sum(new_weights.values())
        return {k: round(v / total, 4) for k, v in new_weights.items()}

    @staticmethod
    def _sharpe(pnl_series: pd.Series, risk_free: float = 0.0) -> float:
        """Annualised Sharpe ratio from a series of per-trade P&L percentages."""
        if len(pnl_series) < 2:
            return 0.0
        excess = pnl_series - risk_free
        std    = excess.std()
        if std == 0:
            return 0.0
        # Annualise assuming ~252 trading days, roughly 1 trade per 3 days
        trades_per_year = 252 / 3
        return float((excess.mean() / std) * np.sqrt(trades_per_year))

    def generate_performance_report(self) -> dict:
        """
        Summary statistics for the dashboard / logging.
        """
        trades_df = self._storage.get_closed_trades_df()
        if trades_df.empty:
            return {"message": "No closed trades yet."}

        winners = trades_df[trades_df["pnl_pct"] > 0]
        losers  = trades_df[trades_df["pnl_pct"] <= 0]
        total_pnl = trades_df["pnl_usd"].sum()
        win_rate  = len(winners) / len(trades_df) if len(trades_df) > 0 else 0

        return {
            "total_trades":        len(trades_df),
            "win_rate":            round(win_rate * 100, 1),
            "total_pnl_usd":       round(total_pnl, 2),
            "avg_win_pct":         round(winners["pnl_pct"].mean() * 100, 2) if not winners.empty else 0,
            "avg_loss_pct":        round(losers["pnl_pct"].mean() * 100, 2) if not losers.empty else 0,
            "best_trade":          trades_df.loc[trades_df["pnl_usd"].idxmax(), "symbol"] if not trades_df.empty else "—",
            "worst_trade":         trades_df.loc[trades_df["pnl_usd"].idxmin(), "symbol"] if not trades_df.empty else "—",
            "sharpe_ratio":        round(self._sharpe(trades_df["pnl_pct"]), 2),
            "current_weights":     self._storage.get_signal_weights() or DEFAULT_SIGNAL_WEIGHTS,
        }

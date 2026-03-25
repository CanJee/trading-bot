"""
Composite signal scorer.

Combines technical signals + news sentiment into a single score per symbol.
Weights are loaded from the database (tuned by the optimizer) with a fallback
to the defaults in settings.py.

Score interpretation:
  >= MIN_BUY_SCORE  → candidate for a long entry
  <= MIN_SELL_SCORE → candidate for exit / avoid
  in between        → hold / neutral
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import pandas as pd
from loguru import logger

from config.settings import DEFAULT_SIGNAL_WEIGHTS, MIN_BUY_SCORE, MIN_SELL_SCORE
from config.universe import get_universe
from data.market_data import get_market_client
from data.news_data import get_news_client
from strategy.signals import compute_all_signals


@dataclass
class SignalResult:
    symbol:           str
    composite_score:  float
    signal_scores:    dict[str, float]
    weights_used:     dict[str, float]
    is_buy_candidate: bool
    is_sell_signal:   bool
    price:            Optional[float] = None
    bars_df:          Optional[pd.DataFrame] = field(default=None, repr=False)


class CompositeScorer:
    """Scores every symbol in the universe and ranks them."""

    def __init__(self, weights: Optional[dict[str, float]] = None) -> None:
        self._weights = weights or dict(DEFAULT_SIGNAL_WEIGHTS)

    def update_weights(self, weights: dict[str, float]) -> None:
        """Called by the optimizer to apply tuned weights."""
        total = sum(weights.values())
        if total == 0:
            return
        self._weights = {k: v / total for k, v in weights.items()}
        logger.info(f"Signal weights updated: {self._weights}")

    def score_universe(
        self,
        symbols: Optional[list[str]] = None,
        lookback_days: int = 60,
    ) -> list[SignalResult]:
        """
        Score all symbols; return a list sorted by composite score (descending).
        """
        if symbols is None:
            symbols = get_universe()

        market = get_market_client()
        news   = get_news_client()

        logger.info(f"Scoring {len(symbols)} symbols…")

        # Fetch data in bulk (one API call each)
        bars_by_sym  = market.get_daily_bars(symbols, lookback_days=lookback_days)
        prices       = market.get_latest_prices(symbols)
        sentiments   = news.get_sentiment_scores(symbols, lookback_hours=24)

        results: list[SignalResult] = []

        for sym in symbols:
            try:
                df   = bars_by_sym.get(sym)
                tech = compute_all_signals(df) if df is not None and not df.empty else {}

                # Normalise sentiment from [-1,+1] to [0,1]
                raw_sent = sentiments.get(sym, 0.0)
                norm_sent = (raw_sent + 1.0) / 2.0

                signal_scores = {**tech, "news_sentiment": norm_sent}

                # Weighted sum — only include keys present in weights
                composite = 0.0
                weight_sum = 0.0
                for sig, w in self._weights.items():
                    if sig in signal_scores:
                        composite  += signal_scores[sig] * w
                        weight_sum += w

                composite = composite / weight_sum if weight_sum > 0 else 0.5

                results.append(SignalResult(
                    symbol=sym,
                    composite_score=round(composite, 4),
                    signal_scores=signal_scores,
                    weights_used=dict(self._weights),
                    is_buy_candidate=composite >= MIN_BUY_SCORE,
                    is_sell_signal=composite <= MIN_SELL_SCORE,
                    price=prices.get(sym),
                    bars_df=df,
                ))

            except Exception as exc:
                logger.warning(f"Scoring failed for {sym}: {exc}")

        results.sort(key=lambda r: r.composite_score, reverse=True)
        logger.info(
            f"Top 3 candidates: "
            + ", ".join(f"{r.symbol}({r.composite_score:.2f})" for r in results[:3])
        )
        return results

    def score_symbol(self, symbol: str, lookback_days: int = 60) -> SignalResult:
        """Score a single symbol (used for position monitoring)."""
        results = self.score_universe([symbol], lookback_days=lookback_days)
        return results[0] if results else SignalResult(
            symbol=symbol,
            composite_score=0.5,
            signal_scores={},
            weights_used=self._weights,
            is_buy_candidate=False,
            is_sell_signal=False,
        )


# Module-level singleton
_scorer: CompositeScorer | None = None


def get_scorer(weights: Optional[dict[str, float]] = None) -> CompositeScorer:
    global _scorer
    if _scorer is None:
        _scorer = CompositeScorer(weights)
    elif weights:
        _scorer.update_weights(weights)
    return _scorer

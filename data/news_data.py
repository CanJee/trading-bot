"""
News fetching and sentiment scoring — no API key required.

Sources:
  1. yfinance  — pulls Yahoo Finance news headlines per ticker (free)
  2. VADER sentiment — finance-tuned lexicon NLP, runs fully offline

The output is a per-symbol sentiment score in [-1, +1]:
  +1 = very positive  |  0 = neutral  |  -1 = very negative
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

import nltk
import yfinance as yf
from loguru import logger
from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

# Download VADER lexicon on first run (silent if already present)
try:
    nltk.data.find("sentiment/vader_lexicon.zip")
except LookupError:
    nltk.download("vader_lexicon", quiet=True)

# yfinance ticker mapping (dots → dashes)
_TICKER_MAP = {"BRK.B": "BRK-B"}


def _yf_ticker(symbol: str) -> str:
    return _TICKER_MAP.get(symbol, symbol)


class NewsSentimentClient:
    """Fetches Yahoo Finance news headlines and scores them with VADER."""

    # Finance-specific word adjustments on top of VADER defaults
    _FINANCE_ADJUSTMENTS: dict[str, float] = {
        "beat":           2.0,
        "beats":          2.0,
        "miss":          -2.0,
        "misses":        -2.0,
        "downgrade":     -2.5,
        "upgrade":        2.5,
        "upgrades":       2.5,
        "layoffs":       -1.5,
        "recall":        -2.0,
        "investigation": -1.5,
        "lawsuit":       -1.5,
        "record":         1.0,
        "rally":          1.5,
        "surge":          1.5,
        "plunge":        -2.5,
        "crash":         -3.0,
        "bankrupt":      -3.0,
        "acquisition":    1.0,
        "merger":         1.0,
        "dividend":       1.0,
        "buyback":        1.5,
        "guidance":       0.5,
        "profit":         1.5,
        "loss":          -1.5,
        "revenue":        0.5,
        "guidance":       0.5,
        "outlook":        0.3,
    }

    def __init__(self) -> None:
        self._vader = SentimentIntensityAnalyzer()
        self._vader.lexicon.update(self._FINANCE_ADJUSTMENTS)

    # ── Public interface ──────────────────────────────────────────────────────

    def get_sentiment_scores(
        self,
        symbols: list[str],
        lookback_hours: int = 24,
    ) -> dict[str, float]:
        """
        Return {symbol: sentiment_score} where score ∈ [-1, +1].
        Scores are averaged over all headlines in the lookback window.
        Symbols with no news return 0.0 (neutral).
        """
        scores: dict[str, float] = {}

        for sym in symbols:
            details = self.get_sentiment_details(sym, lookback_hours=lookback_hours)
            if details:
                avg = sum(d["score"] for d in details) / len(details)
                scores[sym] = round(avg, 4)
            else:
                scores[sym] = 0.0

        return scores

    def get_sentiment_details(
        self,
        symbol: str,
        lookback_hours: int = 48,
    ) -> list[dict]:
        """
        Return a list of {headline, url, published_at, score, source} for
        a single symbol — used by the dashboard.
        """
        yf_sym  = _yf_ticker(symbol)
        details: list[dict] = []
        cutoff_ts = datetime.now(timezone.utc).timestamp() - lookback_hours * 3600

        try:
            ticker    = yf.Ticker(yf_sym)
            news_list = ticker.news or []

            for item in news_list:
                # Yahoo nested the actual data inside a "content" dictionary
                content = item.get("content", item)
                
                # Extract and parse the new "pubDate" ISO string to a Unix timestamp
                pub_date_str = content.get("pubDate", "")
                pub_ts = 0
                if pub_date_str:
                    try:
                        dt = datetime.fromisoformat(pub_date_str.replace("Z", "+00:00"))
                        pub_ts = dt.timestamp()
                    except ValueError:
                        pass
                else:
                    # Fallback to the old format just in case
                    pub_ts = content.get("providerPublishTime", 0)

                if pub_ts < cutoff_ts:
                    continue

                headline = content.get("title", "")
                if not headline:
                    continue

                score = self._score_text(headline)
                
                # Safely extract URL and source from the nested dictionaries
                url = content.get("clickThroughUrl", {}).get("url", content.get("link", ""))
                source = content.get("provider", {}).get("displayName", content.get("publisher", "Yahoo Finance"))

                details.append({
                    "headline":     headline,
                    "url":          url,
                    "published_at": datetime.fromtimestamp(pub_ts, tz=timezone.utc),
                    "score":        round(score, 3),
                    "source":       source,
                })

        except Exception as exc:
            logger.warning(f"News fetch failed for {symbol}: {exc}")

        return details

    # ── Private helpers ───────────────────────────────────────────────────────

    def _score_text(self, text: str) -> float:
        """Return compound VADER score in [-1, +1]."""
        if not text.strip():
            return 0.0
        return self._vader.polarity_scores(text)["compound"]


# Module-level singleton
_news_client: NewsSentimentClient | None = None


def get_news_client() -> NewsSentimentClient:
    global _news_client
    if _news_client is None:
        _news_client = NewsSentimentClient()
    return _news_client

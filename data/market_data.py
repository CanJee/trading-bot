"""
Market data fetching via yfinance (free, no API key required).

Provides OHLCV bars and latest prices used by the strategy engine.
yfinance pulls data from Yahoo Finance — suitable for daily bars and
end-of-day analysis.  For intraday, it provides up to 60 days of hourly data.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf
from loguru import logger
from tenacity import retry, stop_after_attempt, wait_exponential

from config.settings import TIMEZONE

_NY = ZoneInfo(TIMEZONE)

# yfinance uses "BRK-B" not "BRK.B" — map any dot-notation tickers
_TICKER_MAP = {"BRK.B": "BRK-B"}


def _yf_ticker(symbol: str) -> str:
    return _TICKER_MAP.get(symbol, symbol)


class MarketDataClient:
    """Wraps yfinance for OHLCV data and live price quotes."""

    # ── OHLCV bars ────────────────────────────────────────────────────────────

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=10))
    def get_daily_bars(
        self,
        symbols: list[str],
        lookback_days: int = 60,
    ) -> dict[str, pd.DataFrame]:
        """
        Return daily OHLCV bars for each symbol as a dict of DataFrames.
        Columns: open, high, low, close, volume (lowercase).
        60-day default is enough history for all indicators.
        """
        yf_symbols = [_yf_ticker(s) for s in symbols]
        period     = f"{lookback_days + 10}d"   # buffer for weekends / holidays

        try:
            raw = yf.download(
                tickers=yf_symbols,
                period=period,
                interval="1d",
                auto_adjust=True,
                progress=False,
                threads=True,
            )
        except Exception as exc:
            logger.error(f"yfinance daily download failed: {exc}")
            return {}

        result: dict[str, pd.DataFrame] = {}

        # yfinance returns MultiIndex columns when multiple tickers are requested
        if isinstance(raw.columns, pd.MultiIndex):
            for sym, yf_sym in zip(symbols, yf_symbols):
                try:
                    df = raw.xs(yf_sym, axis=1, level=1).copy()
                    df.columns = [c.lower() for c in df.columns]
                    df = df.dropna(subset=["close"]).tail(lookback_days)
                    if not df.empty:
                        result[sym] = df
                except KeyError:
                    logger.warning(f"No daily bars for {sym}")
        else:
            # Single ticker path
            sym = symbols[0]
            df  = raw.copy()
            df.columns = [c.lower() for c in df.columns]
            df = df.dropna(subset=["close"]).tail(lookback_days)
            if not df.empty:
                result[sym] = df

        logger.debug(f"Daily bars fetched for {len(result)}/{len(symbols)} symbols.")
        return result

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=10))
    def get_intraday_bars(
        self,
        symbols: list[str],
        lookback_days: int = 5,
        interval: str = "1h",
    ) -> dict[str, pd.DataFrame]:
        """Hourly bars for intraday momentum checks (max 60-day lookback)."""
        yf_symbols = [_yf_ticker(s) for s in symbols]
        period     = f"{min(lookback_days, 59)}d"

        try:
            raw = yf.download(
                tickers=yf_symbols,
                period=period,
                interval=interval,
                auto_adjust=True,
                progress=False,
                threads=True,
            )
        except Exception as exc:
            logger.error(f"yfinance intraday download failed: {exc}")
            return {}

        result: dict[str, pd.DataFrame] = {}

        if isinstance(raw.columns, pd.MultiIndex):
            for sym, yf_sym in zip(symbols, yf_symbols):
                try:
                    df = raw.xs(yf_sym, axis=1, level=1).copy()
                    df.columns = [c.lower() for c in df.columns]
                    result[sym] = df.dropna(subset=["close"])
                except KeyError:
                    pass
        elif not raw.empty:
            sym = symbols[0]
            df  = raw.copy()
            df.columns = [c.lower() for c in df.columns]
            result[sym] = df.dropna(subset=["close"])

        return result

    # ── Latest prices ─────────────────────────────────────────────────────────

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=10))
    def get_latest_prices(self, symbols: list[str]) -> dict[str, float]:
        """
        Return the latest market price for each symbol.
        Uses a 1-day bar download so it works outside market hours too.
        """
        prices: dict[str, float] = {}

        try:
            yf_symbols = [_yf_ticker(s) for s in symbols]
            tickers    = yf.Tickers(" ".join(yf_symbols))

            for sym, yf_sym in zip(symbols, yf_symbols):
                try:
                    info  = tickers.tickers[yf_sym].fast_info
                    price = float(info.last_price or info.previous_close or 0)
                    if price > 0:
                        prices[sym] = price
                except Exception:
                    # Fallback: 1-day bar
                    hist = yf.download(yf_sym, period="2d", interval="1d",
                                       auto_adjust=True, progress=False)
                    if not hist.empty:
                        prices[sym] = float(hist["Close"].iloc[-1])

        except Exception as exc:
            logger.error(f"get_latest_prices failed: {exc}")

        logger.debug(f"Prices fetched for {len(prices)}/{len(symbols)} symbols.")
        return prices

    # ── Market status ─────────────────────────────────────────────────────────

    def is_market_open(self) -> bool:
        """Quick check: are US equity markets currently open?"""
        now = datetime.now(_NY)
        if now.weekday() >= 5:           # Saturday / Sunday
            return False
        market_open  = now.replace(hour=9,  minute=30, second=0, microsecond=0)
        market_close = now.replace(hour=16, minute=0,  second=0, microsecond=0)
        return market_open <= now <= market_close


# Module-level singleton
_market_client: MarketDataClient | None = None


def get_market_client() -> MarketDataClient:
    global _market_client
    if _market_client is None:
        _market_client = MarketDataClient()
    return _market_client

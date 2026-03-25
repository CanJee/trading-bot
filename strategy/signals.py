"""
Technical indicator signals.

Each function receives a OHLCV DataFrame (daily bars) and returns a
normalised score in [0, 1] where:
  1.0 = strong BUY signal
  0.5 = neutral
  0.0 = strong SELL signal

Uses the `ta` library (Technical Analysis Library in Python).
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import ta
from loguru import logger


# ── Helper ────────────────────────────────────────────────────────────────────

def _clamp(val: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, val))


def _safe_last(series: pd.Series, default: float = 0.5) -> float:
    if series.empty or pd.isna(series.iloc[-1]):
        return default
    return float(series.iloc[-1])


# ── Individual signal functions ───────────────────────────────────────────────

def rsi_signal(df: pd.DataFrame, window: int = 14) -> float:
    """
    RSI-based momentum signal.
    RSI < 30  → oversold  → buy  (score near 1.0)
    RSI > 70  → overbought → sell (score near 0.0)
    RSI 30-70 → linear interpolation
    """
    if len(df) < window + 1:
        return 0.5
    try:
        rsi = ta.momentum.RSIIndicator(df["close"], window=window).rsi()
        val = _safe_last(rsi)
        # Invert and normalise: low RSI → high buy score
        score = 1.0 - (val / 100.0)
        # Boost signal strength outside 30-70 band
        if val < 30:
            score = _clamp(score + 0.15)
        elif val > 70:
            score = _clamp(score - 0.15)
        return _clamp(score)
    except Exception as e:
        logger.debug(f"RSI signal error: {e}")
        return 0.5


def macd_signal(
    df: pd.DataFrame,
    fast: int = 12,
    slow: int = 26,
    signal_window: int = 9,
) -> float:
    """
    MACD crossover signal.
    Positive MACD histogram (MACD > Signal) → bullish → score > 0.5
    Negative histogram → bearish → score < 0.5
    Normalised by the 20-day rolling std of the histogram for scale-invariance.
    """
    if len(df) < slow + signal_window:
        return 0.5
    try:
        macd_ind  = ta.trend.MACD(df["close"], window_fast=fast, window_slow=slow,
                                   window_sign=signal_window)
        histogram = macd_ind.macd_diff()
        val       = _safe_last(histogram, 0.0)
        std       = histogram.rolling(20).std().iloc[-1]
        if pd.isna(std) or std == 0:
            return 0.5
        z = val / std                   # standardise
        score = 0.5 + 0.5 * np.tanh(z) # smooth sigmoid mapping
        return _clamp(float(score))
    except Exception as e:
        logger.debug(f"MACD signal error: {e}")
        return 0.5


def bollinger_signal(df: pd.DataFrame, window: int = 20, std: float = 2.0) -> float:
    """
    Bollinger Bands mean-reversion signal.
    Price near lower band → likely to bounce up → buy signal
    Price near upper band → likely to retreat → sell signal
    Returns %B normalised to [0, 1] then inverted for buy/sell intuition.
    """
    if len(df) < window:
        return 0.5
    try:
        bb    = ta.volatility.BollingerBands(df["close"], window=window, window_dev=std)
        pct_b = bb.bollinger_pband()            # 0 = lower band, 1 = upper band
        val   = _safe_last(pct_b, 0.5)
        # Invert: 0% → buy score 1.0; 100% → buy score 0.0
        score = 1.0 - _clamp(val)
        # Amplify near extremes
        if val < 0.1:
            score = _clamp(score + 0.10)
        elif val > 0.9:
            score = _clamp(score - 0.10)
        return score
    except Exception as e:
        logger.debug(f"Bollinger signal error: {e}")
        return 0.5


def volume_surge_signal(df: pd.DataFrame, window: int = 20) -> float:
    """
    Volume-surge signal.
    Above-average volume on an up day → confirmation of bullish momentum.
    Above-average volume on a down day → confirmation of selling pressure.
    Returns [0,1] where 1 = strong bullish volume confirmation.
    """
    if len(df) < window + 1:
        return 0.5
    try:
        avg_vol  = df["volume"].rolling(window).mean()
        vol_ratio = df["volume"].iloc[-1] / avg_vol.iloc[-1]
        price_chg = (df["close"].iloc[-1] - df["close"].iloc[-2]) / df["close"].iloc[-2]
        # Surge factor: ratio of today's volume to average
        surge = _clamp((vol_ratio - 1.0) / 2.0 + 0.5)   # vol_ratio=1 → 0.5
        # Align direction with price change
        if price_chg > 0:
            return _clamp(surge + abs(price_chg) * 2)
        else:
            return _clamp(surge - abs(price_chg) * 2)
    except Exception as e:
        logger.debug(f"Volume surge signal error: {e}")
        return 0.5


def trend_ema_signal(
    df: pd.DataFrame,
    fast_window: int = 10,
    slow_window: int = 50,
) -> float:
    """
    EMA trend-following signal.
    Fast EMA > Slow EMA → uptrend → score > 0.5
    Distance between EMAs (normalised) → signal strength.
    """
    if len(df) < slow_window:
        return 0.5
    try:
        fast_ema = ta.trend.EMAIndicator(df["close"], window=fast_window).ema_indicator()
        slow_ema = ta.trend.EMAIndicator(df["close"], window=slow_window).ema_indicator()
        fast_val = _safe_last(fast_ema)
        slow_val = _safe_last(slow_ema)
        if slow_val == 0:
            return 0.5
        spread = (fast_val - slow_val) / slow_val     # relative distance
        score  = 0.5 + 0.5 * np.tanh(spread * 20)    # sigmoid, 20 = sensitivity
        return _clamp(float(score))
    except Exception as e:
        logger.debug(f"Trend EMA signal error: {e}")
        return 0.5


# ── Public API ────────────────────────────────────────────────────────────────

def compute_all_signals(df: pd.DataFrame) -> dict[str, float]:
    """
    Compute all technical signals for a single symbol's OHLCV DataFrame.
    Returns a dict of {signal_name: score_in_[0,1]}.
    """
    if df is None or df.empty:
        return {k: 0.5 for k in ("rsi", "macd", "bollinger", "volume_surge", "trend_ema")}

    return {
        "rsi":          rsi_signal(df),
        "macd":         macd_signal(df),
        "bollinger":    bollinger_signal(df),
        "volume_surge": volume_surge_signal(df),
        "trend_ema":    trend_ema_signal(df),
    }

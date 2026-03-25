"""
Central configuration — reads from .env and exposes typed constants.
"""
import os
from pathlib import Path
from dotenv import load_dotenv

# Load .env from project root
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# ── Interactive Brokers Connection ────────────────────────────────────────────
IB_HOST      = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT      = int(os.getenv("IB_PORT", 7497))   # 7497 = TWS paper, 4002 = Gateway paper
IB_CLIENT_ID = int(os.getenv("IB_CLIENT_ID", 1))
TRADING_MODE = os.getenv("TRADING_MODE", "paper").lower()  # "paper" | "live"

# ── Capital & Risk ────────────────────────────────────────────────────────────
INITIAL_CAPITAL      = float(os.getenv("INITIAL_CAPITAL", 1000.0))
ACCOUNT_CURRENCY     = os.getenv("ACCOUNT_CURRENCY", "USD")
MAX_POSITION_RISK    = float(os.getenv("MAX_POSITION_RISK", 0.02))   # 2% per trade
MAX_DRAWDOWN_HALT    = float(os.getenv("MAX_DRAWDOWN_HALT", 0.15))   # halt at -15%
MAX_POSITION_SIZE    = float(os.getenv("MAX_POSITION_SIZE", 0.10))   # 10% max per stock

# Pattern Day Trader guard — max 3 day-trades per 5-session rolling window
# (Only relevant if account equity < $25,000 USD)
PDT_MAX_DAY_TRADES   = 3
PDT_ROLLING_SESSIONS = 5

# ── Strategy ─────────────────────────────────────────────────────────────────
# Minimum composite signal score to open a long position (0–1 scale)
MIN_BUY_SCORE  = 0.60
# Score threshold to trigger an exit
MIN_SELL_SCORE = 0.40

# Default signal weights (optimizer will tune these over time)
DEFAULT_SIGNAL_WEIGHTS = {
    "rsi":             0.20,
    "macd":            0.20,
    "bollinger":       0.15,
    "volume_surge":    0.15,
    "trend_ema":       0.15,
    "news_sentiment":  0.15,
}

# Swing-trade hold range (days) to stay clear of PDT rule
MIN_HOLD_DAYS = 2
MAX_HOLD_DAYS = 7

# Stop-loss and take-profit as fraction of entry price
STOP_LOSS_PCT   = 0.02   # -2%
TAKE_PROFIT_PCT = 0.08   # +8%  (4:1 reward-to-risk ratio)

# ── Self-Improvement ─────────────────────────────────────────────────────────
OPTIMIZATION_INTERVAL_DAYS = int(os.getenv("OPTIMIZATION_INTERVAL_DAYS", 7))

# ── Paths ─────────────────────────────────────────────────────────────────────
DB_PATH = BASE_DIR / "db" / "trading_bot.db"
LOG_DIR = BASE_DIR / "logs"

# ── Misc ──────────────────────────────────────────────────────────────────────
TIMEZONE  = os.getenv("TIMEZONE", "America/New_York")
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

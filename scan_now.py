"""
Manual trigger — runs the pre-market scan immediately.

Uses clientId=2 so it can run alongside the main bot (clientId=1)
without any conflicts. No need to stop/start the trading-bot service.

Usage (from the trading-bot directory):
    source .venv/bin/activate
    python scan_now.py
"""
import os

# Override client ID BEFORE any other imports so settings.py picks it up
os.environ["IB_CLIENT_ID"] = "2"

import sys
from loguru import logger
from config.settings import LOG_DIR, LOG_LEVEL

# ── Logging ───────────────────────────────────────────────────────────────────
LOG_DIR.mkdir(parents=True, exist_ok=True)
logger.remove()
logger.add(sys.stdout, level=LOG_LEVEL, colorize=True,
           format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | {message}")
logger.add(LOG_DIR / "bot_{time:YYYY-MM-DD}.log", level="DEBUG",
           rotation="1 day", retention="30 days", encoding="utf-8")

# ── Run scan ──────────────────────────────────────────────────────────────────
from main import TradingOrchestrator

logger.info("🔍 Manual scan triggered via scan_now.py (clientId=2)")
orchestrator = TradingOrchestrator()
orchestrator.pre_market_scan()
logger.info("✅ Scan complete. Check the dashboard for any new positions.")

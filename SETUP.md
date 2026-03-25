# Trading Bot — Setup Guide

## Overview

This bot trades a curated universe of large-cap S&P 500 and tech stocks on US markets using Interactive Brokers (IBKR). It uses technical signals (RSI, MACD, Bollinger Bands, EMA trend, volume) plus news sentiment to score stocks daily, then places bracket buy orders with automatic stop-loss and take-profit. Every 7 trading days it analyses its own trade history and self-adjusts signal weights.

---

## Step 1 — Create an Interactive Brokers Account

1. Go to **[interactivebrokers.ca](https://www.interactivebrokers.ca)** and click **Open Account**.
2. Choose **Individual** account type.
3. During the application, select **Paper Trading** access — this is free and lets you test with simulated money before going live.
4. Once approved (typically 1–3 business days), log into [Client Portal](https://clientportal.ibkr.com) and fund your live account if/when you're ready to trade real money.

> **Recommendation:** Run the bot in paper trading mode for at least 2–4 weeks before switching to live.

---

## Step 2 — Install TWS or IB Gateway

The bot connects to IBKR through their **Trader Workstation (TWS)** or **IB Gateway** application, which must be running on your computer whenever the bot is active.

- **TWS** (recommended for beginners): Full GUI, easier to monitor manually.
  Download: [https://www.interactivebrokers.com/en/trading/tws.php](https://www.interactivebrokers.com/en/trading/tws.php)

- **IB Gateway** (recommended for automation): Lightweight, headless-friendly.
  Download: [https://www.interactivebrokers.com/en/trading/ibgateway-stable.php](https://www.interactivebrokers.com/en/trading/ibgateway-stable.php)

### Enable the API in TWS

1. Open TWS and log in to your **paper trading** account.
2. Go to **Edit → Global Configuration → API → Settings**.
3. Check ✅ **Enable ActiveX and Socket Clients**.
4. Set **Socket port** to `7497` (paper TWS default).
5. Check ✅ **Allow connections from localhost only** (for security).
6. Uncheck **Read-Only API** (the bot needs to place orders).
7. Click **Apply** and **OK**.
8. Restart TWS.

---

## Step 3 — Set Up the Bot

### 3a. Install Python dependencies

Requires **Python 3.11+**. From the `trading-bot` folder:

```bash
pip install -r requirements.txt
```

### 3b. Configure environment variables

```bash
cp .env.example .env
```

Open `.env` and fill in:

```dotenv
IB_HOST=127.0.0.1
IB_PORT=7497           # 7497 for TWS paper, 4002 for IB Gateway paper
IB_CLIENT_ID=1
TRADING_MODE=paper

INITIAL_CAPITAL=1000.0
ACCOUNT_CURRENCY=USD
```

Leave all other values at their defaults to start.

---

## Step 4 — Run the Bot

**Make sure TWS is open and logged in first.**

### Start the trading bot

```bash
python main.py
```

The bot will:
- Connect to TWS
- Start the scheduler
- Run a pre-market scan every weekday at 9:00 AM ET
- Place orders when the market opens at 9:30 AM ET
- Save an end-of-day snapshot at 4:15 PM ET
- Self-optimize every 7 trading days

### Start the dashboard (in a separate terminal)

```bash
streamlit run dashboard/app.py
```

Then open **[http://localhost:8501](http://localhost:8501)** in your browser.

---

## Step 5 — Switching to Live Trading

When you're confident in the bot's performance after paper trading:

1. Open TWS **live** account (not paper).
2. In TWS: **Edit → Global Configuration → API → Settings** → set port to `7496`.
3. Update `.env`:
   ```dotenv
   IB_PORT=7496
   TRADING_MODE=live
   INITIAL_CAPITAL=<your actual deposit amount>
   ```
4. Restart the bot.

> ⚠️ **Warning:** Live trading uses real money. Ensure you are comfortable with the risks before switching.

---

## Daily Routine

| Time (ET)     | What Happens |
|---------------|--------------|
| Before 9:00 AM | Start TWS, log in to paper account |
| 9:00 AM       | Bot scans universe, prepares orders |
| 9:30 AM       | Market opens, bracket orders submitted |
| 9:30–4:00 PM  | IB manages stop-loss / take-profit server-side |
| 4:15 PM       | Bot saves snapshot, runs optimizer if due |
| After 4:00 PM | Check dashboard for daily summary |

---

## Risk Controls (built-in)

| Control | Value | Description |
|---------|-------|-------------|
| Stop-loss | 3% | Each position auto-exits if price drops 3% from entry |
| Take-profit | 6% | Each position auto-exits if price rises 6% (2:1 ratio) |
| Max drawdown halt | 15% | Bot stops all trading if portfolio drops 15% from start |
| Max position size | 10% | No single stock exceeds 10% of portfolio |
| Max risk per trade | 2% | Position sized so a stop-loss costs max 2% of portfolio |
| PDT protection | 3 trades/5 days | Enforced if account is under $25k USD |
| Sector concentration | 35% | No single sector exceeds 35% of portfolio |
| Max concurrent positions | 5 | Keeps the portfolio focused and manageable |

---

## Project Structure

```
trading-bot/
├── config/
│   ├── settings.py       # All configuration constants
│   └── universe.py       # Stock universe (S&P 500 + tech)
├── data/
│   ├── market_data.py    # yfinance OHLCV data
│   └── news_data.py      # Yahoo Finance news + VADER sentiment
├── strategy/
│   ├── signals.py        # RSI, MACD, Bollinger, EMA, Volume signals
│   ├── composite.py      # Weighted signal scorer
│   └── optimizer.py      # Self-improvement engine
├── execution/
│   ├── broker.py         # IBKR order execution (ib_insync)
│   └── risk.py           # Risk management & position sizing
├── storage/
│   └── database.py       # SQLite trade history & snapshots
├── dashboard/
│   └── app.py            # Streamlit daily dashboard
├── db/                   # SQLite database (auto-created)
├── logs/                 # Daily log files (auto-created)
├── main.py               # Main orchestrator + scheduler
├── requirements.txt
├── .env.example
└── SETUP.md              # This file
```

---

## Troubleshooting

**"Could not connect to IB TWS/Gateway"**
- Make sure TWS is open and you are logged in.
- Check that API connections are enabled (Step 2).
- Verify the port in `.env` matches TWS settings.

**"No daily bars for SYMBOL"**
- yfinance occasionally has gaps. The bot will skip that symbol for the day.

**Bot runs but places no trades**
- Check `logs/` for the reason — usually the composite score didn't reach the 0.60 threshold, or all entry checks were blocked by risk rules.
- This is intentional: the bot is selective. It won't force trades.

**Dashboard shows no data**
- The bot must run for at least one full trading day before the dashboard has data to display.

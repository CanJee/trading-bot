"""
Trading Bot — Main Orchestrator

This is the brain of the bot. It runs the daily trading loop:

  PRE-MARKET (9:00 AM ET)
    1. Score the entire universe with composite signals
    2. Identify top buy candidates
    3. Check exit conditions on open positions

  MARKET OPEN (9:30 AM – 3:45 PM ET)
    4. Submit bracket buy orders for top candidates
    5. Monitor open positions (SL/TP handled server-side by IB)

  MARKET CLOSE (4:00 PM ET)
    6. Save daily portfolio snapshot
    7. Run optimizer if interval has elapsed
    8. Log performance summary

Run this script once and it will manage itself via APScheduler.
Keep it running (e.g., in a terminal or as a background process).
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from loguru import logger

# ── Logging setup ─────────────────────────────────────────────────────────────
from config.settings import LOG_DIR, LOG_LEVEL, TIMEZONE, TRADING_MODE

LOG_DIR.mkdir(parents=True, exist_ok=True)
logger.remove()
logger.add(sys.stdout,         level=LOG_LEVEL, colorize=True,
           format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | {message}")
logger.add(LOG_DIR / "bot_{time:YYYY-MM-DD}.log", level="DEBUG",
           rotation="1 day", retention="30 days", encoding="utf-8")

_NY = ZoneInfo(TIMEZONE)

# ── Imports (after logging is set up) ────────────────────────────────────────
from config.settings import INITIAL_CAPITAL, MAX_POSITION_SIZE
from config.universe import get_universe
from data.market_data import get_market_client
from execution.broker import get_broker
from execution.risk import RiskManager
from storage.database import get_storage
from strategy.composite import get_scorer
from strategy.optimizer import StrategyOptimizer


class TradingOrchestrator:
    """
    Coordinates all modules to execute the daily trading strategy.
    """

    # Max number of concurrent positions (diversification + PDT buffer)
    MAX_OPEN_POSITIONS = 5

    def __init__(self) -> None:
        self._storage   = get_storage()
        self._risk      = RiskManager()
        self._optimizer = StrategyOptimizer(self._storage)

        # Load tuned weights from DB (falls back to defaults on first run)
        saved_weights = self._storage.get_signal_weights()
        self._scorer  = get_scorer(saved_weights)

        logger.info(
            f"🤖 Trading Bot initialised | mode={TRADING_MODE.upper()} | "
            f"capital=${INITIAL_CAPITAL:,.0f}"
        )

    # ── Scheduled entry points ────────────────────────────────────────────────

    def pre_market_scan(self) -> None:
        """
        9:00 AM ET — Score universe, queue buy/sell decisions.
        Called ~30 min before open so orders are ready at 9:30.
        """
        logger.info("═" * 60)
        logger.info("📡 PRE-MARKET SCAN")

        try:
            # Sync broker state → risk manager
            broker  = get_broker()
            account = broker.get_account()
            broker_positions = broker.get_positions()
            self._sync_risk_state(account, broker_positions)

            if self._risk.is_halted:
                logger.warning("⛔ Bot is halted due to drawdown limit. No new trades.")
                return

            # Score full universe
            results = self._scorer.score_universe(get_universe())

            # ── Exits: check open positions ───────────────────────────────────
            open_trades = self._storage.get_open_trades()
            for trade in open_trades:
                sym           = trade["symbol"]
                current_price = broker_positions.get(sym, {}).get("current_price", 0)
                if current_price <= 0:
                    continue

                # Find this symbol's current score
                score_result = next((r for r in results if r.symbol == sym), None)
                sell_signal  = score_result.is_sell_signal if score_result else False

                decision = self._risk.evaluate_exit(sym, current_price, sell_signal)
                if decision.approved:
                    logger.info(f"🔔 Exit queued for {sym}: {decision.reason}")
                    self._execute_exit(trade, current_price, decision.reason, broker)

            # ── Entries: find top buy candidates ──────────────────────────────
            open_count = len(self._storage.get_open_trades())
            slots_available = self.MAX_OPEN_POSITIONS - open_count

            if slots_available <= 0:
                logger.info(f"No entry slots available ({open_count}/{self.MAX_OPEN_POSITIONS} positions open).")
                return

            candidates = [r for r in results if r.is_buy_candidate]
            held_symbols = {t["symbol"] for t in self._storage.get_open_trades()}
            candidates = [c for c in candidates if c.symbol not in held_symbols]

            logger.info(
                f"Buy candidates: {len(candidates)} | "
                f"Slots available: {slots_available}"
            )

            for candidate in candidates[:slots_available]:
                if candidate.price and candidate.price > 0:
                    self._execute_entry(candidate, broker, account)

        except Exception as exc:
            logger.exception(f"Pre-market scan error: {exc}")

    def market_close_routine(self) -> None:
        """
        4:15 PM ET — Save snapshot, maybe run optimizer, log summary.
        """
        logger.info("═" * 60)
        logger.info("🔔 MARKET CLOSE ROUTINE")

        try:
            broker  = get_broker()
            account = broker.get_account()
            positions = broker.get_positions()

            portfolio_value = account["portfolio_value"]
            cash            = account["cash"]
            open_count      = len(positions)

            # Save daily snapshot
            self._storage.save_daily_snapshot(
                portfolio_value=portfolio_value,
                cash=cash,
                open_positions=open_count,
                notes=f"EOD snapshot | {open_count} positions open",
            )

            ret_pct = (portfolio_value - INITIAL_CAPITAL) / INITIAL_CAPITAL * 100
            logger.info(
                f"📊 EOD Snapshot | Portfolio: ${portfolio_value:,.2f} | "
                f"Return: {ret_pct:+.2f}% | Open: {open_count}"
            )

            # Run optimizer if due
            if self._optimizer.should_optimize():
                new_weights = self._optimizer.run()
                self._scorer.update_weights(new_weights)
                logger.info("🔧 Optimizer ran — weights updated.")

            # Performance report
            report = self._optimizer.generate_performance_report()
            if "total_trades" in report:
                logger.info(
                    f"📈 Performance | Trades: {report['total_trades']} | "
                    f"Win rate: {report['win_rate']}% | "
                    f"Total P&L: ${report['total_pnl_usd']:+,.2f} | "
                    f"Sharpe: {report['sharpe_ratio']}"
                )

        except Exception as exc:
            logger.exception(f"Market close routine error: {exc}")

    def heartbeat(self) -> None:
        """
        Every 30 minutes during market hours — quick position health check.
        Mainly a safety net; bracket orders handle SL/TP server-side.
        """
        market = get_market_client()
        if not market.is_market_open():
            return

        try:
            broker    = get_broker()
            positions = broker.get_positions()
            account   = broker.get_account()
            self._sync_risk_state(account, positions)

            if self._risk.is_halted:
                logger.warning("⛔ Drawdown halt confirmed during heartbeat — liquidating all.")
                broker.liquidate_all()
                return

            logger.debug(
                f"💓 Heartbeat | Portfolio: ${account['portfolio_value']:,.2f} | "
                f"Open positions: {len(positions)}"
            )

        except Exception as exc:
            logger.exception(f"Heartbeat error: {exc}")

    # ── Execution helpers ─────────────────────────────────────────────────────

    def _execute_entry(self, candidate, broker, account: dict) -> None:
        """Submit a bracket buy order and record it in the DB."""
        sym   = candidate.symbol
        price = candidate.price

        decision = self._risk.evaluate_entry(
            symbol=sym,
            price=price,
            composite_score=candidate.composite_score,
        )

        if not decision.approved:
            logger.info(f"⛔ Entry blocked for {sym}: {decision.reason}")
            return

        order_id = broker.submit_bracket_buy(
            symbol=sym,
            qty=decision.max_shares,
            stop_loss=decision.stop_loss,
            take_profit=decision.take_profit,
        )

        if order_id:
            trade_id = self._storage.open_trade(
                symbol=sym,
                qty=decision.max_shares,
                entry_price=price,
                stop_loss=decision.stop_loss,
                take_profit=decision.take_profit,
                order_id=order_id,
                composite_score=candidate.composite_score,
                signal_scores=candidate.signal_scores,
            )
            logger.info(
                f"✅ Position opened: {sym} × {decision.max_shares} "
                f"@ ${price:.2f} | trade_id={trade_id}"
            )

    def _execute_exit(self, trade: dict, current_price: float,
                      reason: str, broker) -> None:
        """Close a position and record the result."""
        sym      = trade["symbol"]
        order_id = broker.close_position(sym)

        if order_id:
            self._storage.close_trade(
                trade_id=trade["id"],
                exit_price=current_price,
                order_id=order_id,
                exit_reason=reason,
            )

    def _sync_risk_state(self, account: dict, positions: dict) -> None:
        """Push latest broker state into the risk manager."""
        # Build position dict in the format RiskManager expects
        risk_positions = {}
        for sym, pos in positions.items():
            risk_positions[sym] = {
                "qty":        pos["qty"],
                "avg_price":  pos["avg_price"],
                "entry_date": None,   # IB doesn't return entry date; DB has it
            }

        # Backfill entry dates from DB
        for trade in self._storage.get_open_trades():
            sym = trade["symbol"]
            if sym in risk_positions:
                risk_positions[sym]["entry_date"] = trade.get("entry_date")

        self._risk.update_state(
            portfolio_value=account["portfolio_value"],
            cash=account["cash"],
            positions=risk_positions,
        )


# ── Scheduler setup ───────────────────────────────────────────────────────────

def build_scheduler(orchestrator: TradingOrchestrator):
    from apscheduler.schedulers.blocking import BlockingScheduler
    from apscheduler.triggers.cron import CronTrigger

    scheduler = BlockingScheduler(timezone=TIMEZONE)

    # Pre-market scan: 9:00 AM ET, Mon-Fri
    scheduler.add_job(
        orchestrator.pre_market_scan,
        CronTrigger(day_of_week="mon-fri", hour=9, minute=0, timezone=TIMEZONE),
        id="pre_market_scan",
        name="Pre-market scan",
        misfire_grace_time=300,
    )

    # Market-close routine: 4:15 PM ET, Mon-Fri
    scheduler.add_job(
        orchestrator.market_close_routine,
        CronTrigger(day_of_week="mon-fri", hour=16, minute=15, timezone=TIMEZONE),
        id="market_close",
        name="Market close routine",
        misfire_grace_time=300,
    )

    # Heartbeat every 30 min during market hours
    scheduler.add_job(
        orchestrator.heartbeat,
        CronTrigger(
            day_of_week="mon-fri",
            hour="9-15",
            minute="0,30",
            timezone=TIMEZONE,
        ),
        id="heartbeat",
        name="Heartbeat",
        misfire_grace_time=60,
    )

    return scheduler


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    logger.info("🚀 Starting Trading Bot…")
    logger.info(f"   Mode:    {TRADING_MODE.upper()}")
    logger.info(f"   Capital: ${INITIAL_CAPITAL:,.2f}")
    logger.info(f"   Timezone: {TIMEZONE}")

    orchestrator = TradingOrchestrator()
    scheduler    = build_scheduler(orchestrator)

    logger.info("⏰ Scheduler started. Press Ctrl+C to stop.")
    logger.info("   Next jobs:")
    for job in scheduler.get_jobs():
        next_run = getattr(job, "next_run_time", "scheduled")
        logger.info(f"   · {job.name}: {next_run}")

    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("🛑 Bot stopped by user.")
    finally:
        try:
            get_broker().disconnect()
        except Exception:
            pass

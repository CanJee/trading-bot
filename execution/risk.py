"""
Risk management layer.

Enforces hard rules BEFORE any order is submitted:
  - Max drawdown halt           (portfolio-level)
  - Max position size           (per-stock)
  - Stop-loss / take-profit     (per-position)
  - PDT (Pattern Day Trader)    (regulatory)
  - Sector concentration limit  (diversification)
  - Buying-power check          (don't over-leverage)

All checks return a RiskDecision with an approved flag + reason string so the
main orchestrator can log exactly why a trade was blocked.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from loguru import logger

from config.settings import (
    INITIAL_CAPITAL,
    MAX_DRAWDOWN_HALT,
    MAX_POSITION_RISK,
    MAX_POSITION_SIZE,
    PDT_MAX_DAY_TRADES,
    PDT_ROLLING_SESSIONS,
    STOP_LOSS_PCT,
    TAKE_PROFIT_PCT,
    TIMEZONE,
)
from config.universe import get_sector

_NY = ZoneInfo(TIMEZONE)

# Max % of portfolio in a single sector
MAX_SECTOR_EXPOSURE = 0.35


@dataclass
class RiskDecision:
    approved:  bool
    reason:    str
    stop_loss:       Optional[float] = None
    take_profit:     Optional[float] = None
    max_shares:      Optional[int]   = None


class RiskManager:
    """
    Stateful risk manager.  Must be updated via update_state() before each
    decision so it has the latest portfolio picture.
    """

    def __init__(self) -> None:
        self._portfolio_value:   float = INITIAL_CAPITAL
        self._cash:              float = INITIAL_CAPITAL
        self._positions:         dict[str, dict] = {}   # sym → {qty, avg_price, entry_date}
        self._day_trades:        list[date] = []        # dates of intraday round-trips
        self._halted:            bool = False

    # ── State synchronisation ─────────────────────────────────────────────────

    def update_state(
        self,
        portfolio_value: float,
        cash: float,
        positions: dict[str, dict],
    ) -> None:
        """Call this before evaluate_entry / evaluate_exit."""
        self._portfolio_value = portfolio_value
        self._cash            = cash
        self._positions       = positions

        # Check global drawdown halt
        drawdown = (INITIAL_CAPITAL - portfolio_value) / INITIAL_CAPITAL
        if drawdown >= MAX_DRAWDOWN_HALT:
            if not self._halted:
                logger.warning(
                    f"🚨 DRAWDOWN HALT triggered: portfolio at ${portfolio_value:.2f} "
                    f"({drawdown*100:.1f}% below start). All trading suspended."
                )
            self._halted = True
        else:
            self._halted = False

    def record_day_trade(self) -> None:
        """Call when a position is opened and closed on the same day."""
        self._day_trades.append(datetime.now(_NY).date())

    # ── Entry checks ─────────────────────────────────────────────────────────

    def evaluate_entry(
        self,
        symbol: str,
        price: float,
        composite_score: float,
    ) -> RiskDecision:
        """
        Returns a RiskDecision for a proposed new long entry.
        Includes calculated stop-loss, take-profit, and max share count.
        """
        if self._halted:
            return RiskDecision(False, "Portfolio drawdown halt active — all trading suspended.")

        if price <= 0:
            return RiskDecision(False, f"Invalid price {price} for {symbol}.")

        # ── PDT check ────────────────────────────────────────────────────────
        recent_dt = self._count_recent_day_trades()
        if recent_dt >= PDT_MAX_DAY_TRADES and self._portfolio_value < 25_000:
            return RiskDecision(
                False,
                f"PDT limit: {recent_dt} day-trades in rolling {PDT_ROLLING_SESSIONS} sessions. "
                f"Must hold position overnight."
            )

        # ── Already holding ──────────────────────────────────────────────────
        if symbol in self._positions:
            return RiskDecision(False, f"Already holding {symbol}.")

        # ── Position size ────────────────────────────────────────────────────
        max_dollar   = self._portfolio_value * MAX_POSITION_SIZE
        risk_dollar  = self._portfolio_value * MAX_POSITION_RISK     # risk per trade
        stop_price   = round(price * (1 - STOP_LOSS_PCT), 4)
        risk_per_sh  = price - stop_price
        if risk_per_sh <= 0:
            return RiskDecision(False, "Risk per share is zero — refusing entry.")

        shares_by_risk = int(risk_dollar / risk_per_sh)
        shares_by_size = int(max_dollar / price)
        max_shares     = min(shares_by_risk, shares_by_size)

        if max_shares < 1:
            return RiskDecision(False, f"Position too small (${max_dollar:.2f} at ${price:.2f}/share).")

        # ── Buying power ─────────────────────────────────────────────────────
        required_cash = max_shares * price
        if required_cash > self._cash:
            max_shares = int(self._cash / price)
            if max_shares < 1:
                return RiskDecision(False, f"Insufficient cash (${self._cash:.2f}) to buy {symbol}.")

        # ── Sector concentration ──────────────────────────────────────────────
        sector = get_sector(symbol)
        sector_exposure = self._sector_exposure(sector)
        new_exposure    = sector_exposure + (max_shares * price / self._portfolio_value)
        if new_exposure > MAX_SECTOR_EXPOSURE:
            # Reduce position to fit within sector limit
            sector_budget = (MAX_SECTOR_EXPOSURE - sector_exposure) * self._portfolio_value
            max_shares    = max(0, int(sector_budget / price))
            if max_shares < 1:
                return RiskDecision(
                    False,
                    f"Sector concentration limit: {sector} already at "
                    f"{sector_exposure*100:.1f}% (max {MAX_SECTOR_EXPOSURE*100:.0f}%)."
                )

        take_profit = round(price * (1 + TAKE_PROFIT_PCT), 4)

        logger.info(
            f"✅ Entry approved: {symbol} × {max_shares} @ ~${price:.2f} | "
            f"SL=${stop_price:.2f} TP=${take_profit:.2f}"
        )
        return RiskDecision(
            approved=True,
            reason="All checks passed.",
            stop_loss=stop_price,
            take_profit=take_profit,
            max_shares=max_shares,
        )

    # ── Exit checks ───────────────────────────────────────────────────────────

    def evaluate_exit(
        self,
        symbol: str,
        current_price: float,
        sell_signal: bool = False,
    ) -> RiskDecision:
        """
        Decides whether to exit an existing position.
        Triggers: stop-loss hit, take-profit hit, sell signal, max hold exceeded.
        """
        pos = self._positions.get(symbol)
        if pos is None:
            return RiskDecision(False, f"No open position in {symbol}.")

        entry_price = pos["avg_price"]
        entry_date  = pos.get("entry_date")
        pnl_pct     = (current_price - entry_price) / entry_price

        # Stop-loss
        if pnl_pct <= -STOP_LOSS_PCT:
            return RiskDecision(True, f"Stop-loss triggered at {pnl_pct*100:.2f}%")

        # Take-profit
        if pnl_pct >= TAKE_PROFIT_PCT:
            return RiskDecision(True, f"Take-profit triggered at {pnl_pct*100:.2f}%")

        # Sell signal from strategy
        if sell_signal:
            return RiskDecision(True, f"Sell signal: composite score below threshold.")

        # Max hold days exceeded
        if entry_date:
            hold_days = (datetime.now(_NY).date() - entry_date).days
            from config.settings import MAX_HOLD_DAYS
            if hold_days >= MAX_HOLD_DAYS:
                return RiskDecision(True, f"Max hold period ({MAX_HOLD_DAYS} days) reached.")

        return RiskDecision(False, "No exit condition met — continue holding.")

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _count_recent_day_trades(self) -> int:
        cutoff = datetime.now(_NY).date() - timedelta(days=PDT_ROLLING_SESSIONS)
        return sum(1 for d in self._day_trades if d >= cutoff)

    def _sector_exposure(self, sector: str) -> float:
        total = 0.0
        for sym, pos in self._positions.items():
            if get_sector(sym) == sector:
                total += (pos["qty"] * pos["avg_price"]) / self._portfolio_value
        return total

    @property
    def is_halted(self) -> bool:
        return self._halted

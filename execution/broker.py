"""
Interactive Brokers execution layer via ib_insync.

ib_insync wraps IB's TWS API in a clean, synchronous-friendly interface.
TWS or IB Gateway MUST be running and have API connections enabled before
this module is used.

Paper trading:  connect to port 7497 (TWS) or 4002 (IB Gateway)
Live trading:   connect to port 7496 (TWS) or 4001 (IB Gateway)

Key design decisions:
  - We use bracket orders (parent market buy + TP limit + SL stop) so that
    stop-loss and take-profit are managed server-side by IB.
  - Connection is kept alive with ib.sleep() heartbeats.
  - All order amounts are in USD.  Fractional shares are NOT used (IB requires
    whole shares for bracket orders on most accounts).
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

from ib_insync import IB, Contract, LimitOrder, MarketOrder, Order, Stock, StopOrder, util
from loguru import logger
from tenacity import retry, stop_after_attempt, wait_exponential

from config.settings import (
    IB_CLIENT_ID,
    IB_HOST,
    IB_PORT,
    TRADING_MODE,
    TIMEZONE,
    ACCOUNT_CURRENCY,
)

_NY = ZoneInfo(TIMEZONE)

# Suppress ib_insync's verbose event loop logging
util.logToConsole(level=40)   # ERROR level only


class BrokerClient:
    """
    Fault-tolerant wrapper around ib_insync's IB client.
    All dollar amounts are USD floats.  Share quantities are integers.
    """

    def __init__(self) -> None:
        self._ib = IB()
        self._connect()

    # ── Connection management ─────────────────────────────────────────────────

    def _connect(self) -> None:
        """Connect to TWS / IB Gateway. Retries up to 3 times."""
        for attempt in range(1, 4):
            try:
                self._ib.connect(
                    host=IB_HOST,
                    port=IB_PORT,
                    clientId=IB_CLIENT_ID,
                    readonly=False,
                    timeout=20,
                )
                mode = TRADING_MODE.upper()
                logger.info(
                    f"✅ Connected to IB ({mode}) at {IB_HOST}:{IB_PORT} "
                    f"(clientId={IB_CLIENT_ID})"
                )
                return
            except Exception as exc:
                logger.warning(f"IB connection attempt {attempt}/3 failed: {exc}")
                if attempt < 3:
                    time.sleep(5)

        raise ConnectionError(
            f"Could not connect to IB TWS/Gateway at {IB_HOST}:{IB_PORT}. "
            "Make sure TWS or IB Gateway is running with API connections enabled."
        )

    def ensure_connected(self) -> None:
        """Re-connect if the session has dropped."""
        if not self._ib.isConnected():
            logger.warning("IB connection lost — reconnecting…")
            self._connect()

    def disconnect(self) -> None:
        if self._ib.isConnected():
            self._ib.disconnect()
            logger.info("Disconnected from IB.")

    # ── Account ───────────────────────────────────────────────────────────────

    def get_account(self) -> dict:
        """Return key account metrics as a plain dict."""
        self.ensure_connected()
        self._ib.sleep(1)
        vals = {v.tag: v.value for v in self._ib.accountValues()
                if v.currency in (ACCOUNT_CURRENCY, "")}

        def _f(tag: str, default: float = 0.0) -> float:
            try:
                return float(vals.get(tag, default))
            except (ValueError, TypeError):
                return default

        return {
            "portfolio_value": _f("NetLiquidation"),
            "cash":            _f("CashBalance"),
            "buying_power":    _f("BuyingPower"),
            "equity":          _f("EquityWithLoanValue"),
            "daytrade_count":  int(_f("DayTradesRemaining", 3)),
            "trading_blocked": False,
            "status":          "ACTIVE",
        }

    # ── Positions ─────────────────────────────────────────────────────────────

    def get_positions(self) -> dict[str, dict]:
        """
        Returns {symbol: {qty, avg_price, current_price, unrealized_pnl}}.
        """
        self.ensure_connected()
        result: dict[str, dict] = {}

        for pos in self._ib.positions():
            sym = pos.contract.symbol
            # Get current market price from portfolio
            mkt_price = 0.0
            for item in self._ib.portfolio():
                if item.contract.symbol == sym:
                    mkt_price = float(item.marketPrice)
                    break

            avg_price = float(pos.avgCost)
            qty       = int(pos.position)
            unreal_pnl = (mkt_price - avg_price) * qty if mkt_price > 0 else 0.0
            unreal_pct = (mkt_price - avg_price) / avg_price if avg_price > 0 else 0.0

            result[sym] = {
                "qty":            qty,
                "avg_price":      avg_price,
                "current_price":  mkt_price,
                "market_value":   mkt_price * qty,
                "unrealized_pnl": unreal_pnl,
                "unrealized_pct": unreal_pct,
                "side":           "long" if qty > 0 else "short",
            }

        return result

    # ── Orders ────────────────────────────────────────────────────────────────

    def submit_bracket_buy(
        self,
        symbol:      str,
        qty:         int,
        stop_loss:   float,
        take_profit: float,
    ) -> Optional[str]:
        """
        Submit a market buy with a server-side bracket:
          - Parent:      MARKET BUY
          - Take-profit: LIMIT SELL at take_profit
          - Stop-loss:   STOP SELL at stop_loss

        Returns a composite order ID string ("parent_id:tp_id:sl_id"),
        or None on failure.
        """
        if qty < 1:
            logger.warning(f"Skipping {symbol}: qty={qty} < 1")
            return None

        self.ensure_connected()

        try:
            contract = self._stock_contract(symbol)
            self._ib.qualifyContracts(contract)

            # Parent market order
            parent = MarketOrder(
                action="BUY",
                totalQuantity=qty,
                transmit=False,         # hold until children are attached
            )
            parent_trade = self._ib.placeOrder(contract, parent)
            parent_id    = parent_trade.order.orderId

            # Take-profit leg
            tp_order = LimitOrder(
                action="SELL",
                totalQuantity=qty,
                lmtPrice=round(take_profit, 2),
                parentId=parent_id,
                transmit=False,
            )
            self._ib.placeOrder(contract, tp_order)

            # Stop-loss leg (transmit=True releases all three orders together)
            sl_order = StopOrder(
                action="SELL",
                totalQuantity=qty,
                stopPrice=round(stop_loss, 2),
                parentId=parent_id,
                transmit=True,          # transmit the whole bracket now
            )
            sl_trade = self._ib.placeOrder(contract, sl_order)

            composite_id = (
                f"{parent_id}:{tp_order.orderId}:{sl_order.orderId}"
            )

            logger.info(
                f"📈 BUY bracket submitted: {symbol} × {qty} | "
                f"SL={stop_loss:.2f} TP={take_profit:.2f} | ids={composite_id}"
            )
            return composite_id

        except Exception as exc:
            logger.error(f"Bracket order failed for {symbol}: {exc}")
            return None

    def submit_market_sell(self, symbol: str, qty: int) -> Optional[str]:
        """Sell shares — used to manually close a position."""
        if qty < 1:
            return None
        self.ensure_connected()

        try:
            contract = self._stock_contract(symbol)
            self._ib.qualifyContracts(contract)
            order    = MarketOrder(action="SELL", totalQuantity=qty, transmit=True)
            trade    = self._ib.placeOrder(contract, order)
            order_id = str(trade.order.orderId)
            logger.info(f"📉 SELL submitted: {symbol} × {qty} | id={order_id}")
            return order_id
        except Exception as exc:
            logger.error(f"Sell order failed for {symbol}: {exc}")
            return None

    def close_position(self, symbol: str) -> Optional[str]:
        """Close the entire open position in one call."""
        self.ensure_connected()
        positions = self.get_positions()
        pos = positions.get(symbol)
        if not pos or pos["qty"] <= 0:
            logger.warning(f"No open position to close for {symbol}.")
            return None

        # Cancel any open child orders (SL/TP legs) first
        self._cancel_orders_for_symbol(symbol)
        return self.submit_market_sell(symbol, pos["qty"])

    def cancel_all_orders(self) -> None:
        """Cancel every open order — used in emergency halt."""
        self.ensure_connected()
        try:
            open_orders = self._ib.openOrders()
            for order in open_orders:
                self._ib.cancelOrder(order)
            logger.warning(f"Cancelled {len(open_orders)} open orders.")
        except Exception as exc:
            logger.error(f"cancel_all_orders failed: {exc}")

    def liquidate_all(self) -> None:
        """Emergency: cancel all orders then flatten all positions."""
        logger.warning("🚨 Liquidating ALL positions.")
        self.cancel_all_orders()
        for sym in list(self.get_positions().keys()):
            self.close_position(sym)

    # ── Order status ──────────────────────────────────────────────────────────

    def get_fills(self) -> list[dict]:
        """Return a list of today's fill records."""
        self.ensure_connected()
        fills = []
        for fill in self._ib.fills():
            fills.append({
                "symbol":       fill.contract.symbol,
                "side":         fill.execution.side,
                "qty":          int(fill.execution.shares),
                "price":        float(fill.execution.price),
                "time":         fill.execution.time,
                "order_id":     str(fill.execution.orderId),
                "exec_id":      fill.execution.execId,
            })
        return fills

    def wait_for_fill(
        self,
        order_id_str: str,
        timeout: int = 30,
    ) -> bool:
        """
        Poll until the parent order (first id in a composite id string) fills.
        Returns True if filled within timeout.
        """
        parent_id = int(order_id_str.split(":")[0])
        deadline  = time.time() + timeout

        while time.time() < deadline:
            self._ib.sleep(2)
            for trade in self._ib.trades():
                if trade.order.orderId == parent_id:
                    if trade.orderStatus.status in ("Filled", "PartiallyFilled"):
                        return True
                    if trade.orderStatus.status in ("Cancelled", "Inactive"):
                        logger.warning(f"Order {parent_id} ended: {trade.orderStatus.status}")
                        return False
        logger.warning(f"Order {parent_id} did not fill within {timeout}s.")
        return False

    # ── Private helpers ───────────────────────────────────────────────────────

    @staticmethod
    def _stock_contract(symbol: str) -> Stock:
        """Build a US equity contract for SMART routing."""
        # Map BRK.B → BRK B for IB
        ib_symbol = symbol.replace(".", " ")
        return Stock(ib_symbol, "SMART", "USD")

    def _cancel_orders_for_symbol(self, symbol: str) -> None:
        """Cancel all open orders associated with a symbol."""
        ib_symbol = symbol.replace(".", " ")
        try:
            for trade in self._ib.openTrades():
                if trade.contract.symbol == ib_symbol:
                    self._ib.cancelOrder(trade.order)
        except Exception as exc:
            logger.warning(f"Could not cancel orders for {symbol}: {exc}")

    @property
    def ib(self) -> IB:
        """Expose the raw IB instance for advanced use."""
        return self._ib


# Module-level singleton
_broker: BrokerClient | None = None


def get_broker() -> BrokerClient:
    global _broker
    if _broker is None:
        _broker = BrokerClient()
    return _broker

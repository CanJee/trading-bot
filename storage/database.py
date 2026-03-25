"""
SQLite storage layer via SQLAlchemy Core.

Tables:
  trades           — every open/closed trade with full context
  daily_snapshots  — end-of-day portfolio value snapshots
  signal_weights   — current and historical optimizer weights
  optimization_log — record of each self-improvement run
"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import pandas as pd
from loguru import logger
from sqlalchemy import (
    Column,
    Date,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    create_engine,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Session

from config.settings import DB_PATH, INITIAL_CAPITAL, TIMEZONE

_NY = ZoneInfo(TIMEZONE)


# ── ORM Models ────────────────────────────────────────────────────────────────

class Base(DeclarativeBase):
    pass


class Trade(Base):
    __tablename__ = "trades"

    id                  = Column(Integer, primary_key=True, autoincrement=True)
    symbol              = Column(String(10), nullable=False, index=True)
    side                = Column(String(4), nullable=False, default="long")
    status              = Column(String(10), nullable=False, default="open")  # open | closed
    qty                 = Column(Integer, nullable=False)
    entry_price         = Column(Float, nullable=False)
    exit_price          = Column(Float, nullable=True)
    stop_loss           = Column(Float, nullable=True)
    take_profit         = Column(Float, nullable=True)
    entry_order_id      = Column(String(64), nullable=True)
    exit_order_id       = Column(String(64), nullable=True)
    entry_time          = Column(DateTime, nullable=False)
    exit_time           = Column(DateTime, nullable=True)
    entry_date          = Column(Date, nullable=False)
    exit_date           = Column(Date, nullable=True)
    hold_days           = Column(Integer, nullable=True)
    pnl_usd             = Column(Float, nullable=True)
    pnl_pct             = Column(Float, nullable=True)
    composite_score     = Column(Float, nullable=True)
    signal_scores_json  = Column(Text, nullable=True)    # JSON string
    exit_reason         = Column(String(128), nullable=True)


class DailySnapshot(Base):
    __tablename__ = "daily_snapshots"

    id              = Column(Integer, primary_key=True, autoincrement=True)
    snapshot_date   = Column(Date, nullable=False, unique=True, index=True)
    portfolio_value = Column(Float, nullable=False)
    cash            = Column(Float, nullable=False)
    open_positions  = Column(Integer, nullable=False, default=0)
    daily_pnl       = Column(Float, nullable=True)
    total_return_pct = Column(Float, nullable=True)
    notes           = Column(Text, nullable=True)


class SignalWeights(Base):
    __tablename__ = "signal_weights"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    weights_json = Column(Text, nullable=False)
    updated_at  = Column(DateTime, nullable=False)


class OptimizationLog(Base):
    __tablename__ = "optimization_log"

    id              = Column(Integer, primary_key=True, autoincrement=True)
    run_date        = Column(Date, nullable=False)
    old_weights_json = Column(Text, nullable=True)
    new_weights_json = Column(Text, nullable=False)
    trade_count     = Column(Integer, nullable=False)
    sharpe_ratio    = Column(Float, nullable=True)
    notes           = Column(Text, nullable=True)


# ── Storage Manager ───────────────────────────────────────────────────────────

class StorageManager:
    """Single access point for all database operations."""

    def __init__(self) -> None:
        Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
        self._engine = create_engine(f"sqlite:///{DB_PATH}", echo=False)
        Base.metadata.create_all(self._engine)
        logger.info(f"Database ready at {DB_PATH}")

    # ── Trades ────────────────────────────────────────────────────────────────

    def open_trade(
        self,
        symbol:          str,
        qty:             int,
        entry_price:     float,
        stop_loss:       float,
        take_profit:     float,
        order_id:        str,
        composite_score: float,
        signal_scores:   dict,
    ) -> int:
        now = datetime.now(_NY)
        trade = Trade(
            symbol=symbol,
            status="open",
            qty=qty,
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            entry_order_id=order_id,
            entry_time=now,
            entry_date=now.date(),
            composite_score=composite_score,
            signal_scores_json=json.dumps(signal_scores),
        )
        with Session(self._engine) as sess:
            sess.add(trade)
            sess.commit()
            logger.info(f"Trade opened: {symbol} × {qty} @ {entry_price} (id={trade.id})")
            return trade.id

    def close_trade(
        self,
        trade_id:    int,
        exit_price:  float,
        order_id:    str,
        exit_reason: str,
    ) -> Optional[Trade]:
        now = datetime.now(_NY)
        with Session(self._engine) as sess:
            trade = sess.get(Trade, trade_id)
            if not trade:
                logger.warning(f"Trade id={trade_id} not found.")
                return None

            trade.status      = "closed"
            trade.exit_price  = exit_price
            trade.exit_order_id = order_id
            trade.exit_time   = now
            trade.exit_date   = now.date()
            trade.exit_reason = exit_reason
            trade.hold_days   = (now.date() - trade.entry_date).days
            trade.pnl_usd     = (exit_price - trade.entry_price) * trade.qty
            trade.pnl_pct     = (exit_price - trade.entry_price) / trade.entry_price
            sess.commit()
            logger.info(
                f"Trade closed: {trade.symbol} | PnL ${trade.pnl_usd:.2f} "
                f"({trade.pnl_pct*100:.2f}%) | reason: {exit_reason}"
            )
            return trade

    def get_open_trades(self) -> list[dict]:
        with Session(self._engine) as sess:
            rows = sess.query(Trade).filter_by(status="open").all()
            return [self._trade_to_dict(r) for r in rows]

    def get_closed_trades_df(self) -> pd.DataFrame:
        with Session(self._engine) as sess:
            rows = sess.query(Trade).filter_by(status="closed").all()
            if not rows:
                return pd.DataFrame()
            return pd.DataFrame([self._trade_to_dict(r) for r in rows])

    def get_trade_by_symbol(self, symbol: str) -> Optional[dict]:
        with Session(self._engine) as sess:
            trade = (
                sess.query(Trade)
                .filter_by(symbol=symbol, status="open")
                .order_by(Trade.entry_time.desc())
                .first()
            )
            return self._trade_to_dict(trade) if trade else None

    # ── Daily snapshots ───────────────────────────────────────────────────────

    def save_daily_snapshot(
        self,
        portfolio_value: float,
        cash:            float,
        open_positions:  int,
        notes:           str = "",
    ) -> None:
        today = datetime.now(_NY).date()
        prev  = self._get_prev_snapshot()
        prev_val = prev["portfolio_value"] if prev else INITIAL_CAPITAL

        daily_pnl        = portfolio_value - prev_val
        total_return_pct = (portfolio_value - INITIAL_CAPITAL) / INITIAL_CAPITAL

        snap = DailySnapshot(
            snapshot_date=today,
            portfolio_value=portfolio_value,
            cash=cash,
            open_positions=open_positions,
            daily_pnl=daily_pnl,
            total_return_pct=total_return_pct,
            notes=notes,
        )
        with Session(self._engine) as sess:
            # Upsert by date
            existing = sess.query(DailySnapshot).filter_by(snapshot_date=today).first()
            if existing:
                existing.portfolio_value  = portfolio_value
                existing.cash             = cash
                existing.open_positions   = open_positions
                existing.daily_pnl        = daily_pnl
                existing.total_return_pct = total_return_pct
                existing.notes            = notes
            else:
                sess.add(snap)
            sess.commit()

    def get_daily_snapshots_df(self) -> pd.DataFrame:
        with Session(self._engine) as sess:
            rows = sess.query(DailySnapshot).order_by(DailySnapshot.snapshot_date).all()
            if not rows:
                return pd.DataFrame()
            return pd.DataFrame([{
                "date":            r.snapshot_date,
                "portfolio_value": r.portfolio_value,
                "cash":            r.cash,
                "open_positions":  r.open_positions,
                "daily_pnl":       r.daily_pnl,
                "total_return_pct": r.total_return_pct,
                "notes":           r.notes,
            } for r in rows])

    # ── Signal weights ────────────────────────────────────────────────────────

    def get_signal_weights(self) -> Optional[dict]:
        with Session(self._engine) as sess:
            row = sess.query(SignalWeights).order_by(SignalWeights.id.desc()).first()
            if row:
                return json.loads(row.weights_json)
            return None

    def save_signal_weights(self, weights: dict) -> None:
        with Session(self._engine) as sess:
            row = SignalWeights(
                weights_json=json.dumps(weights),
                updated_at=datetime.now(_NY),
            )
            sess.add(row)
            sess.commit()

    # ── Optimization log ──────────────────────────────────────────────────────

    def get_last_optimization_date(self) -> Optional[date]:
        with Session(self._engine) as sess:
            row = sess.query(OptimizationLog).order_by(OptimizationLog.id.desc()).first()
            return row.run_date if row else None

    def record_optimization(
        self,
        run_date:    date,
        old_weights: Optional[dict],
        new_weights: dict,
        trade_count: int,
        sharpe:      float,
        notes:       str = "",
    ) -> None:
        with Session(self._engine) as sess:
            log = OptimizationLog(
                run_date=run_date,
                old_weights_json=json.dumps(old_weights) if old_weights else None,
                new_weights_json=json.dumps(new_weights),
                trade_count=trade_count,
                sharpe_ratio=sharpe,
                notes=notes,
            )
            sess.add(log)
            sess.commit()

    def get_optimization_history_df(self) -> pd.DataFrame:
        with Session(self._engine) as sess:
            rows = sess.query(OptimizationLog).order_by(OptimizationLog.run_date).all()
            if not rows:
                return pd.DataFrame()
            records = []
            for r in rows:
                nw = json.loads(r.new_weights_json)
                records.append({"date": r.run_date, "sharpe": r.sharpe_ratio,
                                 "trades": r.trade_count, **nw})
            return pd.DataFrame(records)

    # ── Private helpers ───────────────────────────────────────────────────────

    def _get_prev_snapshot(self) -> Optional[dict]:
        with Session(self._engine) as sess:
            row = (
                sess.query(DailySnapshot)
                .order_by(DailySnapshot.snapshot_date.desc())
                .first()
            )
            if row:
                return {"portfolio_value": row.portfolio_value}
            return None

    @staticmethod
    def _trade_to_dict(t: Trade) -> dict:
        return {
            "id":               t.id,
            "symbol":           t.symbol,
            "status":           t.status,
            "qty":              t.qty,
            "entry_price":      t.entry_price,
            "exit_price":       t.exit_price,
            "stop_loss":        t.stop_loss,
            "take_profit":      t.take_profit,
            "entry_order_id":   t.entry_order_id,
            "exit_order_id":    t.exit_order_id,
            "entry_time":       t.entry_time,
            "exit_time":        t.exit_time,
            "entry_date":       t.entry_date,
            "exit_date":        t.exit_date,
            "hold_days":        t.hold_days,
            "pnl_usd":          t.pnl_usd,
            "pnl_pct":          t.pnl_pct,
            "composite_score":  t.composite_score,
            "signal_scores_json": t.signal_scores_json,
            "exit_reason":      t.exit_reason,
        }


# Module-level singleton
_storage: StorageManager | None = None


def get_storage() -> StorageManager:
    global _storage
    if _storage is None:
        _storage = StorageManager()
    return _storage

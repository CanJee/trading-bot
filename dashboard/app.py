"""
Trading Bot — Streamlit Dashboard

Run with:
    streamlit run dashboard/app.py

Shows:
  - Live portfolio value & P&L
  - Equity curve (portfolio value over time)
  - Open positions with unrealized P&L
  - Trade history with per-trade stats
  - Signal weights (current & evolution)
  - News sentiment for held stocks
  - Optimizer history
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

# Allow imports from project root
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from config.settings import INITIAL_CAPITAL, TRADING_MODE
from data.news_data import get_news_client
from storage.database import get_storage

# ── Page config ───────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="Trading Bot Dashboard",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Custom CSS ────────────────────────────────────────────────────────────────
st.markdown("""
<style>
    .metric-card {
        background: #1e2130;
        border-radius: 10px;
        padding: 16px 20px;
        margin-bottom: 8px;
    }
    .positive { color: #00cc88; font-weight: 600; }
    .negative { color: #ff4d6d; font-weight: 600; }
    .neutral  { color: #aaaacc; }
    div[data-testid="stMetricValue"] { font-size: 1.6rem; }
</style>
""", unsafe_allow_html=True)

# ── Sidebar ───────────────────────────────────────────────────────────────────
with st.sidebar:
    st.title("⚙️ Trading Bot")
    mode_color = "🟢" if TRADING_MODE == "paper" else "🔴"
    st.markdown(f"**Mode:** {mode_color} `{TRADING_MODE.upper()}`")
    st.markdown(f"**Starting capital:** ${INITIAL_CAPITAL:,.2f}")
    st.divider()

    auto_refresh = st.toggle("Auto-refresh (60s)", value=False)
    if auto_refresh:
        st.cache_data.clear()

    if st.button("🔄 Refresh Now"):
        st.cache_data.clear()
        st.rerun()

    st.divider()
    page = st.radio(
        "Navigate",
        ["📊 Overview", "📋 Positions", "📜 Trade History",
         "🧠 Strategy", "📰 News Sentiment", "⚙️ Optimizer"],
    )

# ── Data loading (cached 60s) ─────────────────────────────────────────────────

@st.cache_data(ttl=60)
def load_snapshots() -> pd.DataFrame:
    return get_storage().get_daily_snapshots_df()

@st.cache_data(ttl=60)
def load_open_trades() -> list[dict]:
    return get_storage().get_open_trades()

@st.cache_data(ttl=60)
def load_closed_trades() -> pd.DataFrame:
    return get_storage().get_closed_trades_df()

@st.cache_data(ttl=60)
def load_signal_weights() -> dict:
    from config.settings import DEFAULT_SIGNAL_WEIGHTS
    return get_storage().get_signal_weights() or DEFAULT_SIGNAL_WEIGHTS

@st.cache_data(ttl=60)
def load_opt_history() -> pd.DataFrame:
    return get_storage().get_optimization_history_df()

@st.cache_data(ttl=120)
def load_news(symbol: str) -> list[dict]:
    return get_news_client().get_sentiment_details(symbol, lookback_hours=48)


def _pnl_color(val: float) -> str:
    return "positive" if val >= 0 else "negative"

def _fmt_pct(val: float) -> str:
    sign = "+" if val >= 0 else ""
    return f"{sign}{val*100:.2f}%"

# ── Pages ─────────────────────────────────────────────────────────────────────

# ══════════════════════════════════════════════════════════════════════════════
if page == "📊 Overview":
    st.title("📊 Portfolio Overview")

    snapshots   = load_snapshots()
    open_trades = load_open_trades()
    closed_df   = load_closed_trades()

    # ── Top KPI row ───────────────────────────────────────────────────────────
    latest_val  = snapshots["portfolio_value"].iloc[-1] if not snapshots.empty else INITIAL_CAPITAL
    total_ret   = (latest_val - INITIAL_CAPITAL) / INITIAL_CAPITAL
    daily_pnl   = snapshots["daily_pnl"].iloc[-1] if not snapshots.empty else 0.0
    open_count  = len(open_trades)
    closed_count = len(closed_df) if not closed_df.empty else 0
    win_rate = (
        len(closed_df[closed_df["pnl_pct"] > 0]) / len(closed_df) * 100
        if not closed_df.empty and len(closed_df) > 0 else 0.0
    )

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Portfolio Value",  f"${latest_val:,.2f}")
    c2.metric("Total Return",     _fmt_pct(total_ret),
              delta=f"${latest_val - INITIAL_CAPITAL:+,.2f}")
    c3.metric("Today's P&L",      f"${daily_pnl:+,.2f}")
    c4.metric("Open Positions",   open_count)
    c5.metric("Win Rate",         f"{win_rate:.1f}%",
              delta=f"{closed_count} trades closed")

    st.divider()

    # ── Equity curve ──────────────────────────────────────────────────────────
    st.subheader("Equity Curve")

    if snapshots.empty:
        st.info("No data yet — the bot will record a snapshot at market close each day.")
    else:
        df_plot = snapshots.copy()
        df_plot["baseline"] = INITIAL_CAPITAL

        fig = go.Figure()
        fig.add_trace(go.Scatter(
            x=df_plot["date"], y=df_plot["portfolio_value"],
            name="Portfolio", line=dict(color="#00cc88", width=2.5),
            fill="tozeroy", fillcolor="rgba(0,204,136,0.08)",
        ))
        fig.add_trace(go.Scatter(
            x=df_plot["date"], y=df_plot["baseline"],
            name="Starting Capital", line=dict(color="#555577", width=1.5, dash="dash"),
        ))
        fig.update_layout(
            height=350, margin=dict(l=0, r=0, t=10, b=0),
            legend=dict(orientation="h", yanchor="bottom", y=1.02),
            xaxis_title=None, yaxis_title="USD",
            plot_bgcolor="#0e1117", paper_bgcolor="#0e1117",
            font=dict(color="#cccccc"),
        )
        st.plotly_chart(fig, use_container_width=True)

    # ── Daily P&L bar chart ───────────────────────────────────────────────────
    if not snapshots.empty and len(snapshots) > 1:
        st.subheader("Daily P&L")
        df_bar = snapshots[["date", "daily_pnl"]].dropna()
        df_bar["color"] = df_bar["daily_pnl"].apply(
            lambda x: "#00cc88" if x >= 0 else "#ff4d6d"
        )
        fig2 = go.Figure(go.Bar(
            x=df_bar["date"], y=df_bar["daily_pnl"],
            marker_color=df_bar["color"],
        ))
        fig2.update_layout(
            height=220, margin=dict(l=0, r=0, t=10, b=0),
            xaxis_title=None, yaxis_title="USD",
            plot_bgcolor="#0e1117", paper_bgcolor="#0e1117",
            font=dict(color="#cccccc"),
        )
        st.plotly_chart(fig2, use_container_width=True)


# ══════════════════════════════════════════════════════════════════════════════
elif page == "📋 Positions":
    st.title("📋 Open Positions")

    open_trades = load_open_trades()
    if not open_trades:
        st.info("No open positions right now.")
    else:
        for t in open_trades:
            entry  = t["entry_price"] or 0
            sl     = t["stop_loss"] or 0
            tp     = t["take_profit"] or 0
            col1, col2, col3, col4, col5 = st.columns([2, 2, 2, 2, 2])
            col1.metric(t["symbol"], f"× {t['qty']} shares")
            col2.metric("Entry",  f"${entry:.2f}")
            col3.metric("Stop Loss", f"${sl:.2f}",
                        delta=f"{(sl-entry)/entry*100:.1f}%" if entry else None,
                        delta_color="inverse")
            col4.metric("Take Profit", f"${tp:.2f}",
                        delta=f"{(tp-entry)/entry*100:.1f}%" if entry else None)
            col5.metric("Signal Score",
                        f"{t.get('composite_score', 0):.2f}" if t.get('composite_score') else "—")
            st.divider()


# ══════════════════════════════════════════════════════════════════════════════
elif page == "📜 Trade History":
    st.title("📜 Trade History")

    closed_df = load_closed_trades()
    if closed_df.empty:
        st.info("No closed trades yet.")
    else:
        # Summary stats
        winners = closed_df[closed_df["pnl_pct"] > 0]
        losers  = closed_df[closed_df["pnl_pct"] <= 0]
        total_pnl = closed_df["pnl_usd"].sum()
        win_rate  = len(winners) / len(closed_df) * 100

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Total Trades",  len(closed_df))
        c2.metric("Win Rate",      f"{win_rate:.1f}%")
        c3.metric("Total P&L",     f"${total_pnl:+,.2f}")
        c4.metric("Avg Hold",
                  f"{closed_df['hold_days'].mean():.1f}d" if "hold_days" in closed_df else "—")

        st.divider()

        # Per-trade table
        display_cols = ["symbol", "qty", "entry_price", "exit_price",
                        "pnl_usd", "pnl_pct", "hold_days", "exit_reason"]
        show = closed_df[[c for c in display_cols if c in closed_df.columns]].copy()
        show["pnl_pct"] = show["pnl_pct"].apply(lambda x: f"{x*100:+.2f}%" if pd.notna(x) else "")
        show["pnl_usd"] = show["pnl_usd"].apply(lambda x: f"${x:+.2f}" if pd.notna(x) else "")
        show["entry_price"] = show["entry_price"].apply(lambda x: f"${x:.2f}" if pd.notna(x) else "")
        show["exit_price"]  = show["exit_price"].apply(lambda x: f"${x:.2f}" if pd.notna(x) else "")

        st.dataframe(show, use_container_width=True, height=400)

        # P&L scatter
        st.subheader("P&L per Trade")
        fig = px.bar(
            closed_df.reset_index(),
            x="symbol", y="pnl_usd",
            color="pnl_usd",
            color_continuous_scale=["#ff4d6d", "#333355", "#00cc88"],
            labels={"pnl_usd": "P&L (USD)"},
        )
        fig.update_layout(
            height=280, coloraxis_showscale=False,
            plot_bgcolor="#0e1117", paper_bgcolor="#0e1117",
            font=dict(color="#cccccc"), margin=dict(l=0, r=0, t=10, b=0),
        )
        st.plotly_chart(fig, use_container_width=True)


# ══════════════════════════════════════════════════════════════════════════════
elif page == "🧠 Strategy":
    st.title("🧠 Strategy & Signal Weights")

    weights = load_signal_weights()

    st.subheader("Current Signal Weights")
    st.caption("These are adjusted automatically after each optimization cycle.")

    w_df = pd.DataFrame(
        [{"Signal": k.replace("_", " ").title(), "Weight": v, "Pct": f"{v*100:.1f}%"}
         for k, v in weights.items()]
    ).sort_values("Weight", ascending=False)

    fig = px.bar(
        w_df, x="Signal", y="Weight",
        color="Weight",
        color_continuous_scale=["#334466", "#00cc88"],
        text="Pct",
    )
    fig.update_layout(
        height=320, coloraxis_showscale=False,
        plot_bgcolor="#0e1117", paper_bgcolor="#0e1117",
        font=dict(color="#cccccc"), margin=dict(l=0, r=0, t=10, b=0),
    )
    fig.update_traces(textposition="outside")
    st.plotly_chart(fig, use_container_width=True)

    # Signal description reference
    st.divider()
    st.subheader("Signal Reference")

    signal_info = {
        "RSI":            "Relative Strength Index — flags oversold (<30) / overbought (>70) conditions.",
        "MACD":           "Moving Average Convergence/Divergence — measures trend momentum via EMA crossovers.",
        "Bollinger":      "Bollinger Bands %B — flags when price is near the lower (buy) or upper (sell) band.",
        "Volume Surge":   "Detects above-average volume confirming a price move direction.",
        "Trend EMA":      "10-day vs 50-day EMA spread — rewards stocks in a confirmed uptrend.",
        "News Sentiment": "VADER NLP score of Yahoo Finance headlines — captures market narrative momentum.",
    }
    for sig, desc in signal_info.items():
        with st.expander(sig):
            st.write(desc)


# ══════════════════════════════════════════════════════════════════════════════
elif page == "📰 News Sentiment":
    st.title("📰 News Sentiment")

    open_trades = load_open_trades()
    held_symbols = [t["symbol"] for t in open_trades]

    if not held_symbols:
        st.info("No open positions — news sentiment is shown for currently held stocks.")
        from config.universe import UNIVERSE
        held_symbols = UNIVERSE[:6]
        st.caption("Showing sample from universe (no open positions).")

    selected = st.selectbox("Select symbol", held_symbols)

    if selected:
        news_items = load_news(selected)
        if not news_items:
            st.warning(f"No recent news found for {selected}.")
        else:
            avg_score = sum(n["score"] for n in news_items) / len(news_items)
            sentiment_label = (
                "🟢 Positive" if avg_score > 0.1
                else "🔴 Negative" if avg_score < -0.1
                else "🟡 Neutral"
            )
            c1, c2 = st.columns(2)
            c1.metric("Avg Sentiment Score", f"{avg_score:.3f}")
            c2.metric("Sentiment",            sentiment_label)

            st.divider()
            for item in news_items:
                score_color = "positive" if item["score"] > 0.05 else \
                              "negative" if item["score"] < -0.05 else "neutral"
                score_str = f"{item['score']:+.3f}"
                pub_str   = item["published_at"].strftime("%b %d, %H:%M UTC") \
                            if hasattr(item["published_at"], "strftime") else str(item["published_at"])
                st.markdown(
                    f'<span class="{score_color}">●</span> '
                    f'**[{item["headline"]}]({item["url"]})** '
                    f'<span class="neutral">— {item["source"]} · {pub_str} · score: {score_str}</span>',
                    unsafe_allow_html=True,
                )
                st.write("")


# ══════════════════════════════════════════════════════════════════════════════
elif page == "⚙️ Optimizer":
    st.title("⚙️ Self-Improvement Optimizer")

    st.markdown(
        "Every **7 trading days**, the optimizer analyses which signals correlated "
        "most with profitable trades and reweights them accordingly. "
        "This page shows the history of those runs."
    )

    opt_df = load_opt_history()
    if opt_df.empty:
        st.info("No optimization runs yet — the first will happen after 7 trading days.")
    else:
        st.subheader("Sharpe Ratio Over Time")
        fig = px.line(opt_df, x="date", y="sharpe",
                      markers=True, line_shape="spline",
                      labels={"sharpe": "Annualised Sharpe Ratio"})
        fig.add_hline(y=1.0, line_dash="dash", line_color="#aaaacc",
                      annotation_text="Sharpe = 1.0 (good)")
        fig.update_layout(
            height=280, plot_bgcolor="#0e1117", paper_bgcolor="#0e1117",
            font=dict(color="#cccccc"), margin=dict(l=0, r=0, t=10, b=0),
        )
        st.plotly_chart(fig, use_container_width=True)

        st.subheader("Weight Evolution")
        signal_cols = [c for c in opt_df.columns if c not in ("date", "sharpe", "trades")]
        if signal_cols:
            fig2 = px.line(
                opt_df, x="date", y=signal_cols,
                labels={"value": "Weight", "variable": "Signal"},
                line_shape="spline",
            )
            fig2.update_layout(
                height=300, plot_bgcolor="#0e1117", paper_bgcolor="#0e1117",
                font=dict(color="#cccccc"), margin=dict(l=0, r=0, t=10, b=0),
                legend=dict(orientation="h", yanchor="bottom", y=1.02),
            )
            st.plotly_chart(fig2, use_container_width=True)

        st.divider()
        st.subheader("Run Log")
        st.dataframe(opt_df[["date", "trades", "sharpe"] + signal_cols],
                     use_container_width=True)

# ── Auto-refresh via meta tag ─────────────────────────────────────────────────
if auto_refresh:
    st.markdown(
        '<meta http-equiv="refresh" content="60">',
        unsafe_allow_html=True,
    )

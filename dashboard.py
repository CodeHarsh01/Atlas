"""
ATLAS V2 - Streamlit Trading Dashboard
Interactive, real-time web interface for paper trading analytics,
open positions, scanner signals, equity curve visualization, and system audit logs.
"""

import streamlit as st
import pandas as pd
import numpy as np
import plotly.express as px
import plotly.graph_objects as go
from datetime import datetime

from config.settings import CONFIG
from modules.database import DatabaseManager
from modules.data_collector import MarketDataCollector
from modules.reporting import PerformanceReporter

# Streamlit Page Setup
st.set_page_config(
    page_title="ATLAS V2 - Paper Trading Terminal",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="expanded"
)

# Custom Styling
st.markdown("""
<style>
    .reportview-container {
        background: #0e1117;
    }
    .metric-card {
        background-color: #1e222d;
        border-radius: 8px;
        padding: 15px;
        border: 1px solid #2e3546;
        margin-bottom: 10px;
    }
    .badge-paper {
        background-color: #e3a008;
        color: #000;
        padding: 4px 10px;
        border-radius: 4px;
        font-weight: bold;
        font-size: 13px;
    }
    .badge-live {
        background-color: #0e9f6e;
        color: #fff;
        padding: 4px 10px;
        border-radius: 4px;
        font-weight: bold;
        font-size: 13px;
    }
</style>
""", unsafe_allow_html=True)


@st.cache_resource
def get_db():
    return DatabaseManager()


db = get_db()
collector = MarketDataCollector(db)

# Sidebar
st.sidebar.title("🛡️ ATLAS V2")
st.sidebar.markdown('<span class="badge-paper">SIMULATED PAPER TRADING</span>', unsafe_allow_html=True)
st.sidebar.markdown("---")
st.sidebar.markdown(f"**Market:** NSE India (Nifty 50)")
st.sidebar.markdown(f"**Strategy:** Trend + 20D Breakout")
st.sidebar.markdown(f"**Max Positions:** {CONFIG.max_open_positions}")
st.sidebar.markdown(f"**Risk per Trade:** {CONFIG.risk_per_trade_pct * 100:.1f}%")
st.sidebar.markdown(f"**Timezone:** {CONFIG.timezone}")
st.sidebar.markdown("---")

# Refresh button
if st.sidebar.button("🔄 Refresh Terminal"):
    st.rerun()

# Header
col_t1, col_t2 = st.columns([3, 1])
with col_t1:
    st.title("ATLAS V2: Nifty 50 Swing Paper Trading System")
    st.caption("Quantitative Execution Engine • Capital Preservation • Purely Virtual Simulation")
with col_t2:
    latest_update = db.get_latest_market_date()
    st.info(f"📅 **Latest Data Date:** {latest_update or 'No Data'}\n\n**DB:** SQLite Active")

# 1. Top Metrics Bar
portfolio = db.get_portfolio_state()
completed = db.get_completed_trades()
open_pos = portfolio["open_positions"]

# Compute live unrealized P&L
unrealized_pnl = 0.0
for p in open_pos:
    df_m = db.get_market_data(p["symbol"])
    if not df_m.empty:
        last_px = float(df_m.iloc[-1]["Close"])
        unrealized_pnl += (last_px - p["entry_price"]) * p["quantity"]

total_equity = portfolio["starting_capital"] + portfolio["realized_pnl"] + unrealized_pnl
net_pnl = portfolio["realized_pnl"] + unrealized_pnl
ret_pct = (net_pnl / portfolio["starting_capital"]) * 100.0

pnls = [t["net_pnl"] for t in completed]
wins = [p for p in pnls if p > 0]
losses = [p for p in pnls if p < 0]
win_rate = (len(wins) / len(completed) * 100.0) if completed else 0.0
profit_factor = (sum(wins) / abs(sum(losses))) if losses and sum(losses) != 0 else (99.0 if wins else 0.0)

# Max Drawdown from Snapshots
eq_curve = db.get_equity_curve()
max_dd = 0.0
if not eq_curve.empty and "drawdown" in eq_curve.columns:
    max_dd = eq_curve["drawdown"].max()

m1, m2, m3, m4, m5, m6 = st.columns(6)
m1.metric("Virtual Capital", f"₹{total_equity:,.2f}", delta=f"{ret_pct:+.2f}%")
m2.metric("Available Cash", f"₹{portfolio['available_cash']:,.2f}")
m3.metric("Net P&L", f"₹{net_pnl:+,.2f}", delta=f"Realized: ₹{portfolio['realized_pnl']:+,.2f}")
m4.metric("Win Rate", f"{win_rate:.1f}%", f"{len(wins)}W / {len(losses)}L")
m5.metric("Profit Factor", f"{profit_factor:.2f}")
m6.metric("Max Drawdown", f"{max_dd:.1f}%")

st.markdown("---")

# 2. Main Tabs
tab_pos, tab_curve, tab_scanner, tab_coverage, tab_logs = st.tabs([
    "📊 Positions & Trades",
    "📈 Equity Curve",
    "🎯 Scanner & Signals",
    "🌐 Market Data Coverage",
    "📜 System Audit Logs"
])

# TAB 1: Positions & Trades
with tab_pos:
    st.subheader("Active Open Positions")
    if open_pos:
        pos_display = []
        for p in open_pos:
            df_m = db.get_market_data(p["symbol"])
            curr_px = float(df_m.iloc[-1]["Close"]) if not df_m.empty else p["entry_price"]
            unreal = (curr_px - p["entry_price"]) * p["quantity"]
            unreal_pct = (unreal / (p["entry_price"] * p["quantity"])) * 100.0 if (p["entry_price"] * p["quantity"]) > 0 else 0.0
            pos_display.append({
                "Trade ID": p["trade_id"],
                "Symbol": p["symbol"],
                "Company": p.get("company", p["symbol"]),
                "Entry Date": p["entry_date"],
                "Entry Price (₹)": p["entry_price"],
                "Current Price (₹)": round(curr_px, 2),
                "Quantity": p["quantity"],
                "Stop Loss (₹)": p["stop_loss"],
                "Target (₹)": p["target"],
                "Unrealized P&L (₹)": round(unreal, 2),
                "Return (%)": round(unreal_pct, 2),
                "Holding Days": p.get("holding_days", 0)
            })
        st.dataframe(pd.DataFrame(pos_display), use_container_width=True)
    else:
        st.info("No active open positions. Portfolio is 100% in cash.")

    st.subheader("Historical Completed Trades")
    if completed:
        trades_df = pd.DataFrame(completed)

        # Filters
        c_f1, c_f2 = st.columns(2)
        with c_f1:
            sym_filter = st.multiselect("Filter by Symbol", options=trades_df["symbol"].unique())
        with c_f2:
            status_filter = st.selectbox("Filter by Outcome", ["All", "Winners", "Losers"])

        filtered_trades = trades_df.copy()
        if sym_filter:
            filtered_trades = filtered_trades[filtered_trades["symbol"].isin(sym_filter)]
        if status_filter == "Winners":
            filtered_trades = filtered_trades[filtered_trades["net_pnl"] > 0]
        elif status_filter == "Losers":
            filtered_trades = filtered_trades[filtered_trades["net_pnl"] < 0]

        st.dataframe(
            filtered_trades[[
                "trade_id", "symbol", "company", "entry_date", "exit_date",
                "entry_price", "exit_price", "quantity", "gross_pnl", "charges",
                "net_pnl", "return_pct", "holding_days", "exit_reason"
            ]],
            use_container_width=True
        )
    else:
        st.info("No completed trades recorded yet.")

# TAB 2: Equity Curve
with tab_curve:
    st.subheader("Equity Curve & Drawdown Tracking")
    if not eq_curve.empty:
        fig = go.Figure()
        fig.add_trace(go.Scatter(
            x=eq_curve["date"],
            y=eq_curve["total_equity"],
            mode="lines+markers",
            name="Portfolio Equity (₹)",
            line=dict(color="#00D26A", width=2)
        ))
        fig.add_hline(
            y=portfolio["starting_capital"],
            line_dash="dash",
            line_color="gray",
            annotation_text="Starting Capital"
        )
        fig.update_layout(
            title="Portfolio Equity Curve Over Time",
            xaxis_title="Date",
            yaxis_title="Total Equity (₹)",
            template="plotly_dark",
            height=450
        )
        st.plotly_chart(fig, use_container_width=True)

        # Drawdown Chart
        if "drawdown" in eq_curve.columns:
            fig_dd = px.area(
                eq_curve,
                x="date",
                y="drawdown",
                title="Historical Drawdown (%)",
                color_discrete_sequence=["#F87171"]
            )
            fig_dd.update_layout(template="plotly_dark", height=250, yaxis_title="Drawdown %")
            st.plotly_chart(fig_dd, use_container_width=True)
    else:
        st.info("Equity curve snapshots will populate automatically as paper trading progresses.")

# TAB 3: Scanner & Signals
with tab_scanner:
    st.subheader("Nifty 50 Constituent Signals")
    signals_df = db.get_latest_signals()
    if not signals_df.empty:
        signal_date = signals_df["date"].iloc[0]
        st.write(f"Showing signals for session: **{signal_date}**")

        sig_type = st.radio("Signal Filter", ["All", "BUY Signals Only", "NO TRADE"], horizontal=True)
        if sig_type == "BUY Signals Only":
            display_sig = signals_df[signals_df["signal"] == "BUY"]
        elif sig_type == "NO TRADE":
            display_sig = signals_df[signals_df["signal"] == "NO TRADE"]
        else:
            display_sig = signals_df

        st.dataframe(
            display_sig[[
                "symbol", "company", "close", "ema50", "ema200", "rsi", "atr",
                "volume", "avg_volume", "breakout_level", "market_filter", "signal",
                "ranking_score", "signal_reason"
            ]],
            use_container_width=True
        )
    else:
        st.info("No scanner signals currently in database. Run `python main.py --mode scan` to generate signals.")

# TAB 4: Market Data Coverage
with tab_coverage:
    st.subheader("Local Data Integrity & Coverage")
    cov_df = collector.get_data_coverage_stats()
    healthy_cnt = (cov_df["Status"] == "HEALTHY").sum()
    st.metric("Healthy Data Feeds", f"{healthy_cnt}/{len(cov_df)} Constituents")
    st.dataframe(cov_df, use_container_width=True)

# TAB 5: System Audit Logs
with tab_logs:
    st.subheader("System Execution & Audit Logs")
    logs_df = db.get_recent_logs(limit=150)
    if not logs_df.empty:
        st.dataframe(logs_df, use_container_width=True)
    else:
        st.info("No logs found.")

"""Brent crude oil dashboard in Streamlit: the front-month Brent future in USD,
GBP or EUR per barrel.

- Header (for both tabs): the currency switch (USD, GBP, EUR), the latest price
  date, quick periods (2 years by default), a date picker and a CSV download.

Prices tab:
- KPI cards (latest price, period average, period range, 30-day volatility)
  and an "In brief" summary written from the same figures.
- Two charts side by side: the price with its 30-day average and period high
  and low, and next to it
  - in USD: the 30-day volatility on every day;
  - in GBP or EUR: the currency impact against USD: the actual price against
    the price at the period's first exchange rate, with the gap shaded (what
    the currency added or saved) and the move split per barrel.
- Period summary of the three currencies, with the currency effect.

Hedge strategy tab: a buyer hedges the currency (FX forwards), the oil price (Brent
swaps) or both, with a declining (75/50/25) or same-share policy (see hedge.py).
- Past months: KPI cards, an "In brief" summary, the cost per barrel with and
  without the hedge, the result per month and the four choices compared.
- Next 12 months: the share already hedged with its fixed prices and rates, and
  the cost per barrel in scenarios around today's levels.

How hedging works tab: the two risks, the two tools, the two policies and how to
read the Hedge strategy tab.

Run from the repository root:

    streamlit run brent-crude-prices/app/streamlit_app.py

Data comes from the brent_prices and fx_rates tables in Neon PostgreSQL when
DATABASE_URL is available (Streamlit secrets, environment, or the root .env).
Otherwise the app reads the CSV backups in brent-crude-prices/data/ and
daily-fx-rates/data/.
"""

import html
import os
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from brent_metrics import (
    CURRENCIES,
    MOVING_AVERAGE_DAYS,
    PERIOD_PRESETS,
    SYMBOLS,
    VOLATILITY_DAYS,
    currency_impact,
    filter_period,
    impact_breakdown,
    moving_average,
    period_csv,
    period_summary,
    preset_start,
    range_position,
    rolling_volatility,
    spans_years,
    to_prices,
)
from hedge import (
    CASE_LABELS,
    DEFAULT_HORIZON,
    DEFAULT_POLICY,
    DEFAULT_RATIO,
    HEDGE_HORIZONS,
    HEDGE_RATIOS,
    MONTHS_AHEAD,
    POLICIES,
    POLICY_LABELS,
    cases_for,
    compare_cases,
    cost_at,
    cover_by_months_ahead,
    hedge_programme,
    hedge_summary,
    market_moves,
    monthly_costs,
    months_in_period,
    open_hedges,
    policy_layers,
    scenario_table,
)
from story import (
    BUYERS,
    CURRENCY_NAMES,
    comparison_line,
    currency_line,
    day,
    hedge_story,
    impact_story,
    money,
    month,
    open_story,
    period_story,
    policy_text,
)

APP_DIR = Path(__file__).resolve().parent
REPO_ROOT = APP_DIR.parents[1]
BRENT_CSV = APP_DIR.parent / "data" / "brent_prices.csv"
FX_CSV = REPO_ROOT / "daily-fx-rates" / "data" / "fx_rates.csv"

# One colour per currency, the same on every chart and card: the first three slots
# of the validated reference palette (they pass the colour-blind checks as a set on
# both themes). GBP blue and EUR orange as in the FX rates app.
COLORS = {"USD": "#00b894", "GBP": "#257de0", "EUR": "#f47230"}
DARK_COLORS = {"USD": "#00a888", "GBP": "#338ced", "EUR": "#e76624"}
REFERENCE_GREY = "#9AA0A6"
CHART_HEIGHT = 360
CHART_CONFIG = {"displayModeBar": False, "responsive": True}
# Cards and the summary table keep a fixed width; only the charts stretch with the screen.
KPI_CARD_WIDTH = 330
KPI_GAP = 16
SUMMARY_WIDTH = 960
DATE_PICKER_WIDTH = 260
# Price up / down (pills), and the currency impact: saved (green) or added cost (red).
TREND_COLORS = {"light": ("#1E8E3E", "#D93025"), "dark": ("#5BC97A", "#F28B82")}
IMPACT_FILLS = {
    "light": {"saved": "rgba(30,142,62,.22)", "added": "rgba(217,48,37,.20)"},
    "dark": {"saved": "rgba(91,201,122,.42)", "added": "rgba(242,139,130,.45)"},
}
DEFAULT_PRESET = "2Y"
DEFAULT_CURRENCY = "USD"
CURRENCY_LABELS = {"USD": "$ USD", "GBP": "£ GBP", "EUR": "€ EUR"}

# Data is reloaded once a day at this time. The pipeline stores the previous
# market day's price early in the morning UTC (scheduled 05:17 UTC).
REFRESH_TZ = ZoneInfo("Europe/London")
REFRESH_HOUR = 8
# Normally the latest price is the last market day: 3 days old on a Monday, 4 after a
# holiday weekend. Older than this means the pipeline missed runs.
STALE_AFTER_DAYS = 4

ROLL_NOTE = (
    "Prices are the Brent front-month future (Yahoo Finance BZ=F, daily close). When a "
    "contract expires, around the end of each month, the series moves to the next one "
    "without any adjustment, so the change on that day includes the price gap between "
    "the two contracts."
)
HEDGE_NOTE = (
    "Simplified on purpose, with no extra data: swaps are priced at the front-month Brent price and forwards "
    "at the spot rate of the day each slice is fixed (no forward curve, no interest-rate points), and the "
    "volume and dollar amount are known in advance."
)
EXPLAINER_WIDTH = 1100


# ---------------------------------------------------------
# Data
# ---------------------------------------------------------
def _database_url():
    try:
        url = st.secrets.get("DATABASE_URL")
    except Exception:  # no secrets.toml
        url = None
    if not url:
        try:
            from dotenv import load_dotenv

            load_dotenv(REPO_ROOT / ".env")
        except ImportError:
            pass
        url = os.getenv("DATABASE_URL")
    return url


def refresh_key():
    """Date of the latest daily refresh. It changes once a day at REFRESH_HOUR UK time."""
    now = datetime.now(REFRESH_TZ)
    refresh_day = now.date() if now.hour >= REFRESH_HOUR else now.date() - timedelta(days=1)
    return refresh_day.isoformat()


def _read_csvs():
    return pd.read_csv(BRENT_CSV), pd.read_csv(FX_CSV)


# The cache is keyed on refresh_key(): when it changes at 08:00 the next visit
# reloads the data, and max_entries=1 drops the previous day's copy.
@st.cache_data(max_entries=1, show_spinner="Loading Brent prices...")
def load_data(refresh_day):
    """Return (brent rows, fx rows, source label, loaded at). Falls back to the CSVs if the database fails."""
    loaded_at = datetime.now(REFRESH_TZ)
    url = _database_url()
    if url:
        try:
            from sqlalchemy import create_engine, text

            engine = create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 10})
            with engine.connect() as conn:
                brent = pd.read_sql(text("SELECT date, price_usd FROM brent_prices ORDER BY date"), conn)
                fx = pd.read_sql(
                    text(
                        "SELECT date, currency, fx_to_usd FROM fx_rates "
                        "WHERE currency IN ('GBP', 'EUR') ORDER BY date"
                    ),
                    conn,
                )
            return brent, fx, "Neon PostgreSQL (brent_prices, fx_rates)", loaded_at
        except Exception as exc:
            return *_read_csvs(), f"CSV backups (database not available: {type(exc).__name__})", loaded_at
    return *_read_csvs(), "CSV backups (brent_prices.csv, fx_rates.csv)", loaded_at


# ---------------------------------------------------------
# Formatting
# ---------------------------------------------------------
def fmt_pct(value):
    return "–" if pd.isna(value) else f"{value:+.2%}"


def info(text):
    """An ⓘ icon that shows ``text`` straight away on hover (a CSS tooltip: the
    browser's own title tooltip is slow and often doesn't show in Streamlit)."""
    return (
        '<span class="br-tip"><span class="br-tip-icon">ⓘ</span>'
        f'<span class="br-tip-text">{html.escape(text)}</span></span>'
    )


def section_title(text, note=None):
    """A card title; ``note`` adds an info icon that shows it on hover."""
    icon = " " + info(note) if note else ""
    st.markdown(f'<div class="br-section">{text}{icon}</div>', unsafe_allow_html=True)


def pill(value, inline=False):
    tone = "neutral" if pd.isna(value) or round(value, 4) == 0 else ("up" if value > 0 else "down")
    extra = " br-inline" if inline else ""
    return f'<span class="br-pill br-{tone}{extra}">{fmt_pct(value)}</span>'


def _cost_tone(value, digits):
    return "neutral" if pd.isna(value) or round(value, digits) == 0 else ("added" if value > 0 else "saved")


def cost_pill(amount, cur):
    """A per-barrel currency impact: red when the currency added cost, green when it saved."""
    return f'<span class="br-pill br-{_cost_tone(amount, 2)} br-inline">{money(amount, cur, sign=True)}</span>'


def cost_pct_pill(value):
    """A currency effect in %: red when it added cost (positive), green when it saved."""
    return f'<span class="br-pill br-{_cost_tone(value, 4)} br-inline">{fmt_pct(value)}</span>'


# ---------------------------------------------------------
# Styles
# ---------------------------------------------------------
def chart_height_css(keys, variable, height):
    """CSS that sizes the charts with these keys to ``height``.

    Streamlit sizes the wrapper with flex-basis, so it is overridden together with height.
    (No '*' selectors: st.markdown would read them as Markdown emphasis.)
    """
    wrappers = ", ".join(f".st-key-{key}" for key in keys)
    inner = ", ".join(
        f".st-key-{key} {part}"
        for key in keys
        for part in ('[data-testid="stFullScreenFrame"]', ".stPlotlyChart", ".js-plotly-plot")
    )
    return (
        f":root {{ {variable}: {height}; }}\n"
        f"{wrappers} {{ height: var({variable}) !important; flex-basis: var({variable}) !important; }}\n"
        f"{inner} {{ height: 100% !important; }}\n"
    )


CSS = (
    "<style>\n"
    ".block-container { padding: 2.5rem 2.5rem 1rem; max-width: none; }\n"
    "@media (max-width: 640px) { .block-container { padding: 2.5rem 1rem 1rem; } }\n"
    # The two charts side by side take the screen height left after the header and
    # KPI cards (about 560px). The currency impact chart shares its card with a
    # headline and a per-barrel line, so its plot is shorter by their height.
    + chart_height_css(["br-chart-price", "br-chart-side", "br-chart-hedge-cost", "br-chart-hedge-result", "br-chart-hedge-cover"], "--br-chart-height", "clamp(360px, calc(100vh - 560px), 620px)")
    + chart_height_css(["br-chart-impact"], "--br-impact-height", "calc(var(--br-chart-height) - 52px)")
    + """@media (max-width: 640px) { :root { --br-chart-height: 360px; } }
.br-subtitle { opacity: .75; margin-top: -.6rem; }
.br-updated { text-align: right; opacity: .75; font-size: .9rem; margin-bottom: .25rem; }
.br-label { font-size: 1.1rem; display: flex; align-items: center; gap: .45rem; }
.br-label-text { opacity: .7; }
.br-dot { width: .7rem; height: .7rem; border-radius: 50%; display: inline-block; }
.br-value { font-size: 2.4rem; font-weight: 500; line-height: 1.15; margin: .1rem 0 .5rem; font-variant-numeric: tabular-nums; white-space: nowrap; }
.br-value-small { font-size: 1.9rem; }
.br-changes { display: flex; flex-wrap: wrap; gap: .4rem 1rem; font-size: .9rem; padding-bottom: .9rem; }
.br-changes > span { opacity: .9; white-space: nowrap; }
.br-section { font-size: 1.15rem; font-weight: 600; margin: .2rem 0 -.4rem; }
.br-impact-title { font-size: .95rem; line-height: 1.5; margin: .35rem 0 0; }
.br-impact-line { font-size: .9rem; line-height: 1.5; opacity: .9; margin-bottom: .2rem; }
.br-pill { padding: .15rem .45rem; border-radius: 4px; margin-right: .35rem; font-variant-numeric: tabular-nums; }
.br-up, .br-saved { background: rgba(30,142,62,.14); color: var(--br-up); }
.br-down, .br-added { background: rgba(217,48,37,.12); color: var(--br-down); }
.br-neutral { background: rgba(128,128,128,.15); }
.br-inline { margin-right: 0; padding: .05rem .35rem; white-space: nowrap; }
.br-note { font-size: .85rem; line-height: 1.55; opacity: .8; border-top: 1px solid rgba(128,128,128,.3); padding-top: .75rem; }
/* Info tooltips: shown on hover, straight away. */
.br-tip { position: relative; display: inline-block; cursor: help; }
.br-tip-icon { font-weight: 400; opacity: .55; }
.br-tip:hover .br-tip-icon { opacity: 1; }
.br-tip-text { visibility: hidden; opacity: 0; position: absolute; left: -.5rem; top: 1.6em; z-index: 1000;
  width: max-content; max-width: 340px; padding: .55rem .75rem; border-radius: 6px;
  background: var(--br-tip-bg); color: var(--br-tip-fg); box-shadow: 0 4px 14px rgba(0,0,0,.2);
  font-size: .8rem; font-weight: 400; line-height: 1.45; letter-spacing: normal; text-transform: none;
  white-space: normal; transition: opacity .1s; }
.br-tip:hover .br-tip-text { visibility: visible; opacity: 1; }
/* Let the tooltips out of the cards that hold them. */
[data-testid="stVerticalBlockBorderWrapper"], [data-testid="stVerticalBlock"], .stMarkdown,
[data-testid="stMarkdownContainer"], [data-testid="stElementContainer"] { overflow: visible !important; }
[data-testid="stElementContainer"]:has(.br-tip:hover) { z-index: 1000; }
/* "In brief" fills the row beside the KPI cards, or takes its own row when there is no room. */
.st-key-br-kpi-row, .st-key-br-hedge-kpi-row { align-items: stretch !important; }
[data-testid="stLayoutWrapper"]:has(> .st-key-br-story), [data-testid="stLayoutWrapper"]:has(> .st-key-br-hedge-story) {
  flex: 1 1 420px !important; min-width: min(420px, 100%) !important; }
.br-part { font-size: 1.3rem; font-weight: 600; margin: 1.1rem 0 .1rem; }
.br-hedge-intro { font-size: .95rem; line-height: 1.55; opacity: .85; margin: .1rem 0 .3rem; max-width: 980px; }
.br-story-label { font-size: .75rem; font-weight: 600; letter-spacing: .06em; text-transform: uppercase; opacity: .6; }
.br-story-headline { font-size: 1.15rem; font-weight: 600; line-height: 1.3; margin: .15rem 0 .4rem; }
.br-story-text { font-size: .92rem; line-height: 1.6; margin: 0 0 .5rem; opacity: .9; }
</style>
"""
)


# ---------------------------------------------------------
# Charts
# ---------------------------------------------------------
def _base_layout(fig, dates, with_year):
    fig.update_layout(
        autosize=True,
        margin=dict(l=10, r=10, t=10, b=10),
        hovermode="x unified",
        showlegend=False,
    )
    # (No rangebreaks to skip weekends: Plotly drops whole stretches of the line with them.)
    fig.update_xaxes(
        showgrid=False,
        tickformat="%b %Y" if with_year else "%-d %b",
        hoverformat="%a %-d %b %Y",
        range=[dates[0], dates[-1]],
    )
    fig.update_yaxes(gridcolor="rgba(128,128,128,.2)", zeroline=False)
    return fig


def price_chart(period, average, cur, with_year):
    """The price in ``cur`` with its 30-day average and the period high and low (with their dates)."""
    series = period[cur]
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=series.index,
            y=series,
            name=f"Brent ({cur})",
            mode="lines",
            line=dict(color=COLORS[cur], width=2),
            hovertemplate=f"{SYMBOLS[cur]}%{{y:,.2f}}<extra>Brent ({cur})</extra>",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=average.index,
            y=average,
            name=f"{MOVING_AVERAGE_DAYS}-day average",
            mode="lines",
            line=dict(color=REFERENCE_GREY, width=1.5, dash="dash"),
            hovertemplate=f"{SYMBOLS[cur]}%{{y:,.2f}}<extra>{MOVING_AVERAGE_DAYS}-day average</extra>",
        )
    )
    for label, when in (("High", series.idxmax()), ("Low", series.idxmin())):
        fig.add_hline(
            y=series[when],
            line=dict(color=REFERENCE_GREY, width=1, dash="dot"),
            annotation_text=f"{label} {money(series[when], cur)} on {day(when, year=True)}",
            annotation_position="top left" if label == "High" else "bottom left",
            annotation_font_size=11,
            annotation_bgcolor="rgba(128,128,128,.18)",
        )
    fig.update_yaxes(tickprefix=SYMBOLS[cur])
    return _base_layout(fig, series.index, with_year)


def volatility_chart(vol, cur, with_year):
    """30-day volatility each day, with the period average, the peak and the latest value."""
    peak, latest = vol.idxmax(), vol.index[-1]
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=vol.index, y=vol, mode="lines", line=dict(color=COLORS[cur], width=2),
            hovertemplate="%{y:.1%}<extra>30-day volatility</extra>",
        )
    )
    # End marker in the line colour; its label stays in the text colour.
    fig.add_trace(
        go.Scatter(x=[latest], y=[vol[latest]], mode="markers", marker=dict(color=COLORS[cur], size=8),
                   cliponaxis=False, hoverinfo="skip")
    )
    fig.add_annotation(x=latest, y=vol[latest], text=f"{vol[latest]:.0%}", showarrow=False, xanchor="left",
                       xshift=8, font=dict(size=12))
    fig.add_hline(
        y=vol.mean(),
        line=dict(color=REFERENCE_GREY, width=1, dash="dash"),
        annotation_text=f"Period average {vol.mean():.0%}",
        annotation_position="top left",
        annotation_font_size=11,
        annotation_bgcolor="rgba(128,128,128,.18)",
    )
    fig.add_annotation(
        x=peak, y=vol[peak], text=f"Peak {vol[peak]:.0%} on {day(peak, year=True)}", showarrow=False,
        yshift=12, font=dict(size=11), bgcolor="rgba(128,128,128,.18)",
    )
    _base_layout(fig, vol.index, with_year)
    fig.update_layout(margin=dict(r=50))  # room for the latest value
    fig.update_yaxes(tickformat=".0%", range=[0, vol.max() * 1.15])
    return fig


def impact_chart(period, cur, start_text, with_year):
    """Brent in ``cur`` at the actual exchange rate and at the period's first rate.

    The gap is shaded green where the currency saved money (actual below the
    dashed line) and red where it added cost (actual above).
    """
    impact = currency_impact(period, cur)
    actual, constant = impact["actual"], impact["constant"]
    fills = IMPACT_FILLS["dark" if DARK else "light"]
    fig = go.Figure()
    # Each fill runs from the dashed line to the actual price, on the days it is on that side.
    for name, side, color in (
        ("Currency added cost", np.maximum(actual, constant), fills["added"]),
        ("Currency saved", np.minimum(actual, constant), fills["saved"]),
    ):
        fig.add_trace(go.Scatter(x=constant.index, y=constant, mode="lines", line=dict(width=0),
                                 showlegend=False, hoverinfo="skip"))
        fig.add_trace(go.Scatter(x=side.index, y=side, mode="lines", line=dict(width=0), fill="tonexty",
                                 fillcolor=color, name=name, hoverinfo="skip"))
    fig.add_trace(
        go.Scatter(
            x=constant.index,
            y=constant,
            name=f"At the {start_text} rate",
            mode="lines",
            line=dict(color=REFERENCE_GREY, width=1.5, dash="dash"),
            hovertemplate=f"{SYMBOLS[cur]}%{{y:,.2f}}<extra>At the {start_text} rate</extra>",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=actual.index,
            y=actual,
            name="Actual",
            mode="lines",
            line=dict(color=COLORS[cur], width=2),
            customdata=impact["impact"],
            hovertemplate=(
                f"{SYMBOLS[cur]}%{{y:,.2f}} (currency {SYMBOLS[cur]}%{{customdata:+,.2f}})<extra>Actual price</extra>"
            ),
        )
    )
    _base_layout(fig, actual.index, with_year)
    fig.update_layout(
        showlegend=True,
        legend=dict(orientation="h", yanchor="bottom", y=1.0, xanchor="left", x=0, font=dict(size=11)),
        margin=dict(l=10, r=10, t=34, b=10),
    )
    fig.update_yaxes(tickprefix=SYMBOLS[cur])
    return fig


def _month_layout(fig):
    """Layout for the monthly charts of the Hedge strategy tab."""
    fig.update_layout(autosize=True, margin=dict(l=10, r=10, t=10, b=10), hovermode="x unified", showlegend=False)
    # Each month's label sits in the middle of its month, under its bar or point.
    fig.update_xaxes(showgrid=False, tickformat="%b %Y", hoverformat="%b %Y", ticklabelmode="period")
    fig.update_yaxes(gridcolor="rgba(128,128,128,.2)", zeroline=False)
    return fig


def _top_legend(fig):
    fig.update_layout(
        showlegend=True,
        legend=dict(orientation="h", yanchor="bottom", y=1.0, xanchor="left", x=0, font=dict(size=11)),
        margin=dict(l=10, r=10, t=34, b=10),
    )
    return fig


def hedge_cost_chart(months, case, cur):
    """Cost per barrel each month, without a hedge and with the chosen one."""
    x = months.index.to_timestamp()
    symbol = SYMBOLS[cur]
    fig = go.Figure()
    hedged_share = [f" ({c:.0%} hedged)" for c in months["cover"]]
    for name, column, line, extra in (
        ("Without a hedge", "cost_none", dict(color=REFERENCE_GREY, width=1.5, dash="dash"), [""] * len(months)),
        ("With the hedge", f"cost_{case}", dict(color=COLORS[cur], width=2), hedged_share),
    ):
        fig.add_trace(
            go.Scatter(
                x=x, y=months[column], name=name, mode="lines+markers", xperiod="M1", xperiodalignment="middle",
                line=line, marker=dict(size=8, color=line["color"]), customdata=extra,
                hovertemplate=f"{symbol}%{{y:,.2f}}%{{customdata}}<extra>{name}</extra>",
            )
        )
    _top_legend(_month_layout(fig))
    fig.update_yaxes(tickprefix=symbol)
    return fig


def hedge_result_chart(months, case, cur):
    """The hedge result per barrel each month: red when it added cost, green when it saved."""
    x = months.index.to_timestamp()
    hedged, unhedged = months[f"cost_{case}"], months["cost_none"]
    result = hedged - unhedged
    texts = [
        [money(value, cur, sign=True), money(with_hedge, cur), money(without, cur)]
        for value, with_hedge, without in zip(result, hedged, unhedged)
    ]
    fig = go.Figure(
        go.Bar(
            x=x, y=result, xperiod="M1", xperiodalignment="middle",
            marker=dict(color=[DOWN if value > 0 else UP for value in result], cornerradius=4),
            customdata=texts,
            hovertemplate="%{customdata[0]} a barrel<br>with the hedge %{customdata[1]}, "
            "without %{customdata[2]}<extra></extra>",
        )
    )
    _month_layout(fig)
    fig.update_layout(hovermode="closest", bargap=0.3)
    # The currency is in the chart title: a tick prefix would come before the minus sign (£−0.2).
    fig.update_yaxes(tickformat=",.2f", zeroline=True, zerolinecolor=REFERENCE_GREY, zerolinewidth=1)
    return fig


def _cover_bars(x, cover, hover, color, monthly=True):
    """Share hedged per month (coloured) over a light 100% bar for what is still open."""
    period = dict(xperiod="M1", xperiodalignment="middle") if monthly else {}
    fig = go.Figure()
    fig.add_trace(
        go.Bar(x=x, y=[1] * len(cover), name="Still open", marker=dict(color="rgba(128,128,128,.14)", cornerradius=4),
               hoverinfo="skip", **period)
    )
    fig.add_trace(
        go.Bar(
            x=x, y=cover, name="Hedged", marker=dict(color=color, cornerradius=4), customdata=hover,
            hovertemplate="%{customdata}<extra></extra>", texttemplate="%{y:.0%}", textposition="outside",
            cliponaxis=False, **period,
        )
    )
    fig.update_layout(barmode="overlay", bargap=0.3, hovermode="closest")
    fig.update_yaxes(range=[0, 1.12], tickformat=".0%", gridcolor="rgba(128,128,128,.2)", zeroline=False)
    fig.update_xaxes(showgrid=False)
    return _top_legend(fig)


def cover_chart(ahead, case, cur):
    """Share of each month ahead already hedged, with the price and rate fixed (on hover)."""
    hover = []
    for when, row in ahead.iterrows():
        parts = [f"{month(when)}: {row.cover:.0%} hedged"]
        if row.cover > 0 and case in ("oil", "both"):
            parts.append(f"Brent fixed at {money(row.fixed_price, 'USD')}")
        if row.cover > 0 and case in ("fx", "both") and cur != "USD":
            parts.append(f"rate fixed at ${1 / row.fixed_rate:.4f} per {SYMBOLS[cur]}")
        hover.append("<br>".join(parts))
    fig = _cover_bars(ahead.index.to_timestamp(), ahead["cover"], hover, COLORS[cur])
    fig.update_layout(margin=dict(l=10, r=10, t=34, b=10))
    fig.update_xaxes(tickformat="%b %Y", ticklabelmode="period")
    return fig


def policy_cover_chart(layers, cur):
    """How much of each month ahead a policy has hedged at any month-end."""
    cover = cover_by_months_ahead(layers)
    x = [str(a) for a in range(1, len(cover) + 1)]
    hover = [f"{a} month{'s' if a != '1' else ''} ahead: {c:.0%} hedged" for a, c in zip(x, cover)]
    fig = _cover_bars(x, cover, hover, COLORS[cur], monthly=False)
    fig.update_xaxes(title=dict(text="Months ahead", font=dict(size=12)), type="category")
    return fig


def kpi_row(cards, key, story_title, sentences, dot_color=None):
    """KPI cards (label, value, changes, tooltip) and an "In brief" card filling the row."""
    row = st.container(horizontal=True, gap=KPI_GAP, key=key)
    for i, (label, value, changes, tooltip) in enumerate(cards):
        dot = f'<span class="br-dot" style="background:{dot_color}"></span>' if i == 0 and dot_color else ""
        with row.container(border=True, width=KPI_CARD_WIDTH):
            st.markdown(
                f"""
                <div class="br-label"><span class="br-label-text">{label}</span>{dot}{info(tooltip) if tooltip else ""}</div>
                <div class="br-value">{value}</div>
                <div class="br-changes">{changes}</div>
                """,
                unsafe_allow_html=True,
            )
    with row.container(border=True, key=key.replace("kpi-row", "story")):
        st.markdown(
            f"""
            <div class="br-story-label">In brief</div>
            <div class="br-story-headline">{story_title}</div>
            <p class="br-story-text">{" ".join(sentences)}</p>
            """,
            unsafe_allow_html=True,
        )


def part_title(text, note=None):
    """A heading for one part of a tab."""
    icon = " " + info(note) if note else ""
    st.markdown(f'<div class="br-part">{text}{icon}</div>', unsafe_allow_html=True)


def money_table(frame, cost_columns=(), pct_columns=(), bold_row=None):
    """A styled table: cost columns coloured red (added) or green (saved), one row in bold."""
    styled = frame.style
    for column in cost_columns:
        colors = [f"color: {DOWN}" if v > 0.004 else f"color: {UP}" if v < -0.004 else "" for v in frame[column]]
        styled = styled.apply(lambda col, c=colors: c, subset=[column])
    for column in pct_columns:
        colors = [f"color: {DOWN}" if v > 0.00004 else f"color: {UP}" if v < -0.00004 else "" for v in frame[column]]
        styled = styled.apply(lambda col, c=colors: c, subset=[column])
    if bold_row is not None:
        styled = styled.apply(
            lambda r: ["font-weight: 700" if r.name == bold_row else ""] * len(r), axis=1
        )
    return styled


TOOLS = {"fx": "FX forwards", "oil": "Brent swaps", "both": "Brent swaps and FX forwards"}


def _hedge_controls(cur):
    """The hedge choice and the policy. In USD only the oil price can be hedged."""
    with st.container(horizontal=True, vertical_alignment="bottom", gap="medium"):
        if cur == "USD":
            case = "oil"
        else:
            case = st.segmented_control(
                "Hedge", ["fx", "oil", "both"], default="both", required=True, format_func=CASE_LABELS.get,
                key="hedge_case",
            )
        policy = st.segmented_control(
            "Policy", POLICIES, default=DEFAULT_POLICY, required=True, format_func=POLICY_LABELS.get, key="hedge_policy"
        )
        ratio = horizon = None
        if policy == "same":
            ratio = st.segmented_control(
                "Share hedged", HEDGE_RATIOS, default=DEFAULT_RATIO, required=True,
                format_func=lambda share: f"{share:.0%}", key="hedge_ratio",
            )
            horizon = st.segmented_control(
                "Fixed over", HEDGE_HORIZONS, default=DEFAULT_HORIZON, required=True,
                format_func=lambda count: f"{count} month" + ("s" if count > 1 else ""), key="hedge_horizon",
            )
    return case, policy, ratio, horizon


def _hedge_intro(cur, case, policy, ratio, horizon):
    buyer = "A buyer paying in US dollars" if cur == "USD" else BUYERS[cur][0].upper() + BUYERS[cur][1:]
    if policy == "declining":
        rule = (
            f"each month's purchases are hedged with {TOOLS[case]} in three slices of 25%: twelve months before, "
            "six months before and three months before; the last 25% is paid at the market"
        )
    else:
        when = (
            "at the end of the month before"
            if horizon == 1
            else f"in equal slices at the end of each of the {horizon} months before"
        )
        rule = f"{ratio:.0%} of each month's purchases is hedged with {TOOLS[case]}, {when}; the rest is paid at the market"
    usd_note = " In USD only the oil price can be hedged." if cur == "USD" else ""
    return f"{buyer} buys Brent every market day. With this policy, {rule}.{usd_note} How hedging works explains both."


def hedge_tab(history, start, end, cur):
    """The Hedge strategy tab: what the hedges did in the past months of the period,
    and the hedges already in place for the next 12 months."""
    case, policy, ratio, horizon = _hedge_controls(cur)
    layers = policy_layers(policy, ratio or DEFAULT_RATIO, horizon or DEFAULT_HORIZON)
    plan = policy_text(policy, ratio, horizon)
    symbol = SYMBOLS[cur]
    intro = _hedge_intro(cur, case, policy, ratio, horizon)

    programme = hedge_programme(history, cur, layers)
    months = months_in_period(programme, start, end)
    full = sum(w for _, w in layers)
    building = months[months["cover"] < full - 1e-9]
    if len(building):
        complete = programme[programme["cover"] >= full - 1e-9]
        data_start = monthly_costs(history, cur).dropna(subset=["unhedged"]).index[0]
        intro += (
            f" The hedging starts with the data in {month(data_start)}, so the cover builds up: "
            f"{month(building.index[0])} is {building['cover'].iloc[0]:.0%} hedged"
            + (f", and from {month(complete.index[0])} every month has all its slices ({full:.0%})." if len(complete) else ".")
        )
    st.markdown(f'<p class="br-hedge-intro">{intro} {info(HEDGE_NOTE)}</p>', unsafe_allow_html=True)

    # Past months
    part_title(
        "Past months: what the hedges did",
        "Each complete month of the selected period, with the slices fixed in the months before it. In the "
        "first months of the data the cover is still building up: the slices not placed yet are paid at the market.",
    )
    if len(months) < 2:
        first = f" With this policy the first one is {month(programme.index[0])}." if len(programme) else ""
        st.info(
            "Pick a longer period: the hedge works month by month and needs at least two complete months "
            f"with a hedge.{first}"
        )
    else:
        summary = hedge_summary(months, case)
        cards = [
            (
                "Cost per barrel with the hedge",
                money(summary["hedged"], cur),
                f"<span>{money(summary['unhedged'], cur)} without it</span>",
                "The average of the monthly cost per barrel, with and without the hedge.",
            ),
            (
                "Hedge result",
                money(summary["result"], cur, sign=True),
                f"<span>{cost_pct_pill(summary['result_pct'])} a barrel, vs no hedge</span>",
                "Cost with the hedge minus cost without it, per barrel, on average over the months. "
                "Green when the hedge saved money, red when it added cost.",
            ),
            (
                "Monthly cost range",
                f'<span class="br-value-small">{money(summary["low"], cur)} – {money(summary["high"], cur)}</span>',
                f"<span>without: {money(summary['plain_low'], cur)} – {money(summary['plain_high'], cur)}</span>",
                "The lowest and highest monthly cost per barrel, with the hedge and without it. "
                "A narrower range means a steadier cost: that is what a hedge is for.",
            ),
        ]
        title, sentences = hedge_story(
            summary, cur, case, plan, fmt_money=lambda amount: cost_pill(amount, cur), fmt_pct=cost_pct_pill
        )
        if case in ("fx", "both"):
            sentences.append(currency_line(market_moves(history, cur, months, layers, case), cur, case))
        kpi_row(cards, "br-hedge-kpi-row", title, sentences)

        left, right = st.columns(2)
        with left.container(border=True):
            section_title(
                f"Cost per barrel each month ({symbol})",
                "The month's cost per barrel without a hedge (the average price) and with the hedge "
                "(the hedged slices at their fixed price and rate, the rest at the market).",
            )
            st.plotly_chart(hedge_cost_chart(months, case, cur), width="stretch", height=CHART_HEIGHT,
                            config=CHART_CONFIG, key="br-chart-hedge-cost")
        with right.container(border=True):
            section_title(
                f"Hedge result per barrel, each month ({symbol})",
                "Cost with the hedge minus cost without it. Green when the hedge saved money (the market moved "
                "against the buyer after the slices were fixed), red when it added cost (the market moved in "
                "the buyer's favour).",
            )
            st.plotly_chart(hedge_result_chart(months, case, cur), width="stretch", height=CHART_HEIGHT,
                            config=CHART_CONFIG, key="br-chart-hedge-result")

        with st.container(border=True, width=SUMMARY_WIDTH):
            section_title(
                f"With and without the hedge, {month(months.index[0])} to {month(months.index[-1])}",
                "Each row uses the policy chosen above. Average cost a barrel over the months, its change against "
                "no hedge, and the lowest and highest monthly cost. The range (highest minus lowest) shows how "
                "steady the cost was: the narrower, the steadier.",
            )
            compared = compare_cases(months, cases_for(cur))
            table = pd.DataFrame(
                {
                    "Hedge": [CASE_LABELS[c] for c in compared.index],
                    "Average cost a barrel": [money(v, cur) for v in compared["average"]],
                    "vs no hedge": ["–" if c == "none" else fmt_pct(v) for c, v in compared["vs_none"].items()],
                    "Lowest month": [money(v, cur) for v in compared["low"]],
                    "Highest month": [money(v, cur) for v in compared["high"]],
                    "Range (highest − lowest)": [money(v, cur) for v in compared["range"]],
                },
                index=compared.index,
            )
            styled = money_table(table, bold_row=case)
            colors = [f"color: {DOWN}" if v > 0.00004 else f"color: {UP}" if v < -0.00004 else "" for v in compared["vs_none"]]
            styled = styled.apply(lambda col: colors, subset=["vs no hedge"])
            st.dataframe(styled, hide_index=True, width="stretch")
            st.markdown(f'<div class="br-impact-line">{comparison_line(compared, case, cur)}</div>',
                        unsafe_allow_html=True)

        with st.expander("Month by month"):
            past = pd.DataFrame(
                {
                    "Month": [month(p) for p in months.index],
                    "Hedged": [f"{v:.0%}" for v in months["cover"]],
                    "Brent (USD)": [money(v, "USD") for v in months["usd"]],
                    **({f"Rate (USD per {symbol})": [f"${1 / v:.4f}" for v in months["market_rate"]]} if cur != "USD" else {}),
                    "Without a hedge": [money(v, cur) for v in months["cost_none"]],
                    "With the hedge": [money(v, cur) for v in months[f"cost_{case}"]],
                    "Hedge result": [money(v, cur, sign=True) for v in months[f"cost_{case}"] - months["cost_none"]],
                }
            )
            result_colors = [
                f"color: {DOWN}" if v > 0.004 else f"color: {UP}" if v < -0.004 else ""
                for v in months[f"cost_{case}"] - months["cost_none"]
            ]
            st.dataframe(past.style.apply(lambda col: result_colors, subset=["Hedge result"]), hide_index=True,
                         width=SUMMARY_WIDTH, height=35 * (len(past) + 1) + 3)

    # Next 12 months
    ahead = open_hedges(history, cur, layers)
    price_now = history["USD"].iloc[-1]
    rate_now = history[cur].iloc[-1] / price_now
    scenarios = scenario_table(ahead, case, price_now, rate_now, cur, CURRENCY_NAMES.get(cur))
    today_levels = f"Brent {money(price_now, 'USD')}" + (
        f", ${1 / rate_now:.4f} per {symbol}" if cur != "USD" else ""
    )
    part_title(
        f"Next {MONTHS_AHEAD} months: the hedges in place",
        f"Slices already fixed for the months ahead, valued at the latest prices ({day(history.index[-1], year=True)}: "
        f"{today_levels}). Fixed slices never change; the values move with the daily prices, and new slices are "
        "added at each month-end.",
    )
    st.markdown(f'<p class="br-hedge-intro">{open_story(ahead, scenarios.iloc[0], cur)}</p>', unsafe_allow_html=True)
    left, right = st.columns(2)
    with left.container(border=True):
        section_title(
            "Share of each month already hedged",
            "Hover a month for the price and rate its slices fixed. The rest of each month is still open and "
            "will be hedged at later month-ends or paid at the market.",
        )
        st.plotly_chart(cover_chart(ahead, case, cur), width="stretch", height=CHART_HEIGHT,
                        config=CHART_CONFIG, key="br-chart-hedge-cover")
    with right.container(border=True):
        section_title(
            f"What a barrel would cost: average of the next {MONTHS_AHEAD} months ({symbol})",
            "Not a forecast: each row assumes Brent and the exchange rate move to that level and stay there. "
            "Without a hedge every barrel pays it; with the hedges in place only the open share does.",
        )
        shown = pd.DataFrame(
            {
                "Scenario": scenarios["scenario"],
                "Brent (USD)": [money(v, "USD") for v in scenarios["price"]],
                **({f"Rate (USD per {symbol})": [f"${v:.4f}" for v in scenarios["quote"]]} if cur != "USD" else {}),
                "Without a hedge": [money(v, cur) for v in scenarios["without"]],
                "With the hedges": [money(v, cur) for v in scenarios["with"]],
                "Difference": [money(v, cur, sign=True) for v in scenarios["difference"]],
            }
        )
        diff_colors = [
            f"color: {DOWN}" if v > 0.004 else f"color: {UP}" if v < -0.004 else "" for v in scenarios["difference"]
        ]
        st.dataframe(shown.style.apply(lambda col: diff_colors, subset=["Difference"]), hide_index=True,
                     width="stretch", column_config={"Scenario": st.column_config.TextColumn(width="medium")})
        st.markdown(
            '<div class="br-impact-line">The hedges narrow the spread between the scenarios: they protect against '
            "the bad ones and give up part of the good ones.</div>",
            unsafe_allow_html=True,
        )

    with st.expander("Month by month ahead"):
        at_today = cost_at(ahead, case, price_now, rate_now)
        columns = {
            "Month": [month(p) for p in ahead.index],
            "Hedged": [f"{v:.0%}" for v in ahead["cover"]],
        }
        if case in ("oil", "both"):
            columns["Brent fixed (USD)"] = ["–" if pd.isna(v) else money(v, "USD") for v in ahead["fixed_price"]]
        if case in ("fx", "both") and cur != "USD":
            columns[f"Rate fixed (USD per {symbol})"] = ["–" if pd.isna(v) else f"${1 / v:.4f}" for v in ahead["fixed_rate"]]
        columns["At today's levels, without"] = [money(price_now * rate_now, cur)] * len(ahead)
        columns["With the hedges"] = [money(v, cur) for v in at_today]
        table = pd.DataFrame(columns)
        st.dataframe(table, hide_index=True, width=SUMMARY_WIDTH, height=35 * (len(table) + 1) + 3)

    st.markdown(f'<div class="br-note">{HEDGE_NOTE} {ROLL_NOTE}</div>', unsafe_allow_html=True)


def explainer_tab(cur):
    """How hedging works: the two risks, the two tools, the two policies and how to read the tab."""
    name = CURRENCY_NAMES.get(cur, "pound")
    with st.container(width=EXPLAINER_WIDTH):
        st.markdown(
            """
### Why hedge

Brent is priced in US dollars. A buyer who pays in pounds or euros carries two risks: the oil price and the
exchange rate. A hedge fixes part of a future cost today, so the budget is known in advance. The aim is a
steadier, predictable cost, not beating the market: when the market later moves in the buyer's favour, the
hedged part misses out.
"""
        )
        left, right = st.columns(2)
        with left.container(border=True):
            st.markdown(
                """
**Brent swap: fixes the oil price**

A fixed price per barrel for a future month, settled against that month's average Brent price. The buyer
still buys its oil in the market as usual.

Example: a swap fixed at $78. If the month averages $85, the bank pays the buyer $7 a barrel; if it averages
$70, the buyer pays the bank $8. Either way the oil costs $78.
"""
            )
        with right.container(border=True):
            st.markdown(
                """
**FX forward: fixes the exchange rate**

An agreement to buy dollars on a future date at a rate fixed today.

Example: in January the buyer agrees to buy $1,000,000 in July at 1.30 dollars per pound. In July it pays
£769,231, whatever the rate is then. If the pound has weakened to 1.25 that saves £30,769; if it has
strengthened to 1.35 it costs £28,490 more than the market.
"""
            )
        st.markdown(
            """
With both, a slice of oil has a fixed price and a fixed rate, so its cost in pounds or euros is known in
advance. A buyer paying in dollars only needs the swap.

### The two policies

A policy says how much to hedge and when. Both policies here build each month's hedge in slices fixed at
different times, and both roll: at every month-end new slices are added, and the hedges for the current month
settle as the oil is paid for.
"""
        )
        left, right = st.columns(2)
        with left.container(border=True):
            section_title("Declining (75/50/25)")
            st.markdown(
                "Each month is hedged in three slices of 25%: twelve months before, six months before and three "
                "months before. The last 25% is paid at the market. Seen from any month-end, the next three months "
                "are 75% hedged, months 4 to 6 are 50% and months 7 to 12 are 25%: the months known best carry "
                "the most cover."
            )
            st.plotly_chart(policy_cover_chart(policy_layers("declining"), cur), width="stretch", height=300,
                            config=CHART_CONFIG, key="br-chart-policy-declining")
        with right.container(border=True):
            section_title("Same share every month (here 50% over 6 months)")
            st.markdown(
                "A set share of each month, fixed in equal slices at the end of each of the months before. With "
                "50% over 6 months, 1/12 of the month (8.3%) is fixed at each of the 6 month-ends before it. Next "
                "month already has all its slices; months further away have fewer so far."
            )
            st.plotly_chart(policy_cover_chart(policy_layers("same", 0.5, 6), cur), width="stretch", height=300,
                            config=CHART_CONFIG, key="br-chart-policy-same")
        st.markdown(
            f"""
**The monthly top-up (declining policy).** At the end of January, three new slices of 25% are added:

- April moves from 4 to 3 months ahead, so it goes from 50% to 75%;
- July moves from 7 to 6 months ahead, so it goes from 25% to 50%;
- January next year comes in at 12 months ahead with its first 25%.

Meanwhile January's own hedges settle: 75% of its oil at the prices and rates fixed earlier, 25% at the market.

### Reading the Hedge strategy tab

- **Past months:** what the hedges actually did in each complete month of the selected period. The cost per
  barrel with and without them, the result (green saved money, red added cost), and a comparison of no hedge,
  currency only, oil only, and both.
- **Next {MONTHS_AHEAD} months:** the hedges already in place, with the prices and rates they fixed, and scenarios
  for what a barrel would cost if Brent or the {name} moved from today's levels. These are not forecasts.
- **Every day:** fixed slices never change, the values move with the new prices, new slices are added at each
  month-end, and a month that ends moves to the past results.

A result in red is not a failure. It means the market moved in the buyer's favour after the slices were fixed,
while the buyer still paid the cost it had planned for.

### What is simplified

- Swaps are priced at the front-month Brent price and forwards at the spot rate of the day each slice is fixed.
  Real swaps use the forward curve, and real forwards add interest-rate points.
- The volume and the dollar amount are known in advance. Real forecasts change, one reason policies hedge
  less far ahead.
- Slices are fixed on the last market day of each month, with no bank costs.
- The front-month series jumps when a contract expires (the roll gap), which also moves the month-end prices
  the swaps are fixed at.
"""
        )


# ---------------------------------------------------------
# App
# ---------------------------------------------------------
st.set_page_config(page_title="Brent crude oil", page_icon="🛢️", layout="wide")
# Up/down colours and the series colours have their own steps on the dark theme.
DARK = st.context.theme.type == "dark"
UP, DOWN = TREND_COLORS["dark" if DARK else "light"]
if DARK:
    COLORS.update(DARK_COLORS)
TIP_BG, TIP_FG = ("#F1F3F4", "#111418") if DARK else ("#1F2933", "#FFFFFF")
st.markdown(
    CSS + f"<style>:root {{ --br-up: {UP}; --br-down: {DOWN}; --br-tip-bg: {TIP_BG}; --br-tip-fg: {TIP_FG}; }}</style>",
    unsafe_allow_html=True,
)

brent_rows, fx_rows, source, loaded_at = load_data(refresh_key())
history = to_prices(brent_rows, fx_rows)
if len(history) < 2:
    st.error("No Brent prices found.")
    st.stop()

first_day, last_day = history.index.min().date(), history.index.max().date()

# Quick periods: while one is selected it sets the date picker (and follows new
# data); picking dates by hand clears it.
if "preset" not in st.session_state:
    st.session_state.preset = DEFAULT_PRESET
if st.session_state.preset:
    st.session_state.period = (preset_start(st.session_state.preset, first_day, last_day), last_day)


def _clear_preset():
    st.session_state.preset = None


# The currency lives in `currency`: clicking the selected option of a segmented
# control clears it, and the dashboard always needs one.
if "currency" not in st.session_state:
    st.session_state.currency = DEFAULT_CURRENCY
st.session_state.currency_picker = st.session_state.currency


def _keep_currency():
    if st.session_state.currency_picker is None:
        st.session_state.currency_picker = st.session_state.currency
    else:
        st.session_state.currency = st.session_state.currency_picker


header, controls = st.columns(2, vertical_alignment="bottom")
with header:
    st.title("Brent crude oil")
    st.markdown(
        '<p class="br-subtitle">The Brent front-month future per barrel, in US dollars or converted '
        "to pounds or euros with the daily FX rates.</p>",
        unsafe_allow_html=True,
    )
    st.segmented_control(
        "Currency",
        CURRENCIES,
        format_func=CURRENCY_LABELS.get,
        key="currency_picker",
        on_change=_keep_currency,
        label_visibility="collapsed",
    )
with controls.container(horizontal_alignment="right"):
    st.markdown(
        f'<div class="br-updated">Latest price: <b>{day(last_day, year=True)}</b></div>',
        unsafe_allow_html=True,
    )
    with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center", gap="small"):
        st.segmented_control("Quick period", PERIOD_PRESETS, key="preset", label_visibility="collapsed")
        selected = st.date_input(
            "Period",
            min_value=first_day,
            max_value=last_day,
            format="DD/MM/YYYY",
            label_visibility="collapsed",
            width=DATE_PICKER_WIDTH,
            key="period",
            on_change=_clear_preset,
        )
        download_slot = st.empty()  # filled below, once the period is known

age_days = (datetime.now(REFRESH_TZ).date() - last_day).days
if age_days > STALE_AFTER_DAYS:
    st.warning(
        f"The latest price is from {day(last_day, year=True)} ({age_days} days ago). "
        "The daily update may have failed, so these figures may be out of date.",
        icon="⚠️",
    )

# While the user is picking, the date input holds only the start date.
start, end = (selected if len(selected) == 2 else (selected[0], last_day))
period = filter_period(history, start, end)
if len(period) < 2:
    st.warning("Pick a period with at least two market days.")
    st.stop()

cur = st.session_state.currency
# Over more than one calendar year, every date shows its year.
with_year = spans_years(period.index)
start_label = day(period.index[0], year=with_year)
summary = period_summary(period, history)
row = summary.loc[cur]
# The 30-day average looks back before the period, so it is worked out on the full history.
average = moving_average(history[cur]).loc[period.index[0] : period.index[-1]]

first, last = period.index[0], period.index[-1]
download_slot.download_button(
    "CSV",
    data=period_csv(period),
    file_name=f"brent_{first:%Y-%m-%d}_{last:%Y-%m-%d}.csv",
    mime="text/csv",
    icon=":material/download:",
    help="Download Brent in USD, GBP and EUR for the selected period",
    on_click="ignore",
)

prices_tab, hedge_tab_container, explainer_container = st.tabs(["Prices", "Hedge strategy", "How hedging works"])

with prices_tab:
    # KPI cards
    cards = [
        (
            f"Brent ({cur})",
            money(row.latest, cur),
            f"<span>{pill(row.vs_previous_day)}vs previous day</span><span>{pill(row.since_start)}since {start_label}</span>",
            None,
        ),
        (
            "Period average",
            money(row.average, cur),
            f"<span>{pill(row.latest / row.average - 1)}latest vs average</span>",
            None,
        ),
        (
            "Period low – high",
            f'<span class="br-value-small">{money(row.low, cur)} – {money(row.high, cur)}</span>',
            f"<span>Latest at {range_position(row):.0%} of the range</span>",
            f"Low on {day(row.low_date, year=True)}, high on {day(row.high_date, year=True)}. "
            "0% of the range is the low, 100% the high.",
        ),
        (
            f"{VOLATILITY_DAYS}-day volatility",
            "–" if pd.isna(row.volatility) else f"{row.volatility:.1%}",
            f"<span>annualised, in {cur}</span>",
            f"How much the price moves: the standard deviation of daily returns over the last "
            f"{VOLATILITY_DAYS} market days, annualised. In GBP and EUR it includes the exchange rate. "
            "A contract roll day adds the gap between two contracts.",
        ),
    ]
    # In brief: a written summary of the period, rebuilt from the same figures on every run.
    story_title, sentences = period_story(
        period, history, summary, cur, fmt=lambda change: pill(change, inline=True), year=with_year,
        fmt_effect=cost_pct_pill,
    )
    kpi_row(cards, "br-kpi-row", story_title, sentences, dot_color=COLORS[cur])

    # Charts: the price, and beside it the base-100 chart (USD) or the currency impact (GBP, EUR)
    left, right = st.columns(2)
    with left.container(border=True):
        section_title(f"Brent in {cur} per barrel with {MOVING_AVERAGE_DAYS}-day average", ROLL_NOTE)
        st.plotly_chart(price_chart(period, average, cur, with_year), width="stretch", height=CHART_HEIGHT,
                        config=CHART_CONFIG, key="br-chart-price")

    with right.container(border=True):
        if cur == "USD":
            section_title(
                f"How much Brent was moving: {VOLATILITY_DAYS}-day volatility (annualised)",
                f"The standard deviation of daily returns over the previous {VOLATILITY_DAYS} market days, "
                "annualised: the same measure as the volatility card, on every day. Higher means bigger daily "
                "swings and a less predictable cost, which is why buyers hedge. A contract roll day includes the "
                f"gap between two contracts, so it can lift the line for {VOLATILITY_DAYS} days.",
            )
            vol = rolling_volatility(history["USD"]).loc[period.index[0] : period.index[-1]].dropna()
            st.plotly_chart(volatility_chart(vol, cur, with_year), width="stretch", height=CHART_HEIGHT,
                            config=CHART_CONFIG, key="br-chart-side")
        else:
            breakdown = impact_breakdown(period, cur)
            title, line = impact_story(
                breakdown, cur, period.index[0],
                fmt=lambda change: pill(change, inline=True),
                fmt_money=lambda amount: cost_pill(amount, cur),
                year=with_year,
            )
            section_title(
                f"Currency impact: {cur} vs USD",
                f"Brent is priced in dollars, so paying in {cur} also carries the exchange rate. When {cur} gains "
                "on the dollar, a fall in oil is even better and a rise hurts less; when it loses ground, it works "
                f"the other way. The dashed line is what Brent would have cost at the {start_label} exchange rate "
                "(only the oil price moving). The shaded gap is what the currency saved (green) or added (red) per "
                "barrel. Below the chart, oil price + currency = the total change.",
            )
            st.markdown(f'<div class="br-impact-title">{title}</div>', unsafe_allow_html=True)
            st.plotly_chart(impact_chart(period, cur, start_label, with_year), width="stretch",
                            height=CHART_HEIGHT, config=CHART_CONFIG, key="br-chart-impact")
            st.markdown(f'<div class="br-impact-line">{line}</div>', unsafe_allow_html=True)

    # Period summary
    with st.container(border=True, width=SUMMARY_WIDTH):
        section_title(
            "Period summary",
            "Currency effect: the part of the move in GBP or EUR that came from the exchange rate. "
            "Positive when the currency weakened against the dollar, so oil cost more in it.",
        )
        since_column = f"Since {start_label}"
        table = summary[["latest", "average", "high", "high_date", "low", "low_date", "since_start", "currency_effect"]]
        table = table.rename(
            columns={
                "latest": "Latest",
                "average": "Average",
                "high": "High",
                "high_date": "High on",
                "low": "Low",
                "low_date": "Low on",
                "since_start": since_column,
                "currency_effect": "Currency effect",
            }
        )
        # As text: Streamlit shows a missing value (USD has no currency effect) as "None".
        # Coloured by cost: red when the currency added cost, green when it saved.
        effect_colors = [
            f"color: {DOWN}" if v > 0 else f"color: {UP}" if v < 0 else "" for v in table["Currency effect"].fillna(0)
        ]
        table["Currency effect"] = table["Currency effect"].map(fmt_pct)
        styled = table.style.apply(lambda col: effect_colors, subset=["Currency effect"])
        for currency in CURRENCIES:
            styled = styled.format(
                lambda v, c=currency: money(v, c), subset=pd.IndexSlice[[currency], ["Latest", "Average", "High", "Low"]]
            )
        styled = (
            styled.format(lambda v: day(v, year=True), subset=["High on", "Low on"])
            .format(fmt_pct, subset=[since_column])
            .map(lambda v: f"color: {UP if v > 0 else DOWN if v < 0 else 'inherit'}", subset=[since_column])
        )
        st.dataframe(styled, width="stretch")
        st.markdown(
            f'<div class="br-note">{ROLL_NOTE} GBP and EUR prices use the same day\'s ECB reference rate '
            "from the Daily FX Rates pipeline.</div>",
            unsafe_allow_html=True,
        )

with hedge_tab_container:
    hedge_tab(history, period.index[0], period.index[-1], cur)

with explainer_container:
    explainer_tab(cur)

st.caption(
    f"Brent prices from Yahoo Finance, FX rates from the Frankfurter API, both stored daily by the "
    f"GitHub Actions pipelines. Source: {source}. "
    f"Loaded {loaded_at:%d %b %Y %H:%M} UK time (refreshes daily at {REFRESH_HOUR:02d}:00)."
)

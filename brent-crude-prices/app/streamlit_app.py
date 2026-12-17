"""Brent crude oil dashboard in Streamlit: the front-month Brent future in USD,
GBP or EUR per barrel.

- Header (for both tabs): the currency switch (USD, GBP, EUR), the latest price
  date, quick periods (2 years by default), a date picker and a CSV download.

Prices tab:
- KPI cards (latest price, period average, period range, 30-day volatility)
  and an "In brief" summary written from the same figures.
- Two charts side by side: the price with its 30-day average and period high
  and low, and next to it
  - in USD: Brent in USD rebased to 100;
  - in GBP or EUR: the currency impact against USD: the actual price against
    the price at the period's first exchange rate, with the gap shaded (what
    the currency added or saved) and the move split per barrel.
- Period summary of the three currencies, with the currency effect.

FX hedge strategy tab (GBP or EUR): a buyer hedges a share of its monthly dollars
with FX forwards bought ahead in monthly layers (see hedge.py). KPI cards, an
"In brief" summary, the rate paid against the market rate, the hedge result per
month and a month-by-month table.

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
    label_positions,
    moving_average,
    period_csv,
    period_summary,
    preset_start,
    range_position,
    rebased,
    spans_years,
    to_prices,
)
from hedge import (
    DEFAULT_HORIZON,
    DEFAULT_RATIO,
    HEDGE_HORIZONS,
    HEDGE_RATIOS,
    hedge_programme,
    hedge_summary,
    monthly_costs,
    months_in_period,
)
from story import BUYERS, CURRENCY_NAMES, day, hedge_story, impact_story, money, month, period_story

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
    "Simplified on purpose, with no extra data: each forward is priced at the market rate of the day it "
    "is bought (the interest-rate points between the two currencies are left out), the dollar amount is "
    "known in advance, and only the currency is hedged, so the oil price still moves."
)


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
    + chart_height_css(["br-chart-price", "br-chart-side", "br-chart-hedge-rate", "br-chart-hedge-result"], "--br-chart-height", "clamp(360px, calc(100vh - 560px), 620px)")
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


def rebased_chart(period, with_year, columns=("USD",)):
    """Brent in ``columns`` (USD by default), each 100 on the first day, labelled at its end."""
    indexed = rebased(period, columns)
    fig = go.Figure()
    for cur in columns:
        color = COLORS[cur]
        fig.add_trace(
            go.Scatter(
                x=indexed.index,
                y=indexed[cur],
                name=cur,
                mode="lines",
                line=dict(color=color, width=2),
                customdata=period[cur],
                hovertemplate=f"%{{y:.1f}} ({SYMBOLS[cur]}%{{customdata:,.2f}})<extra>{cur}</extra>",
            )
        )
        # End marker in the line colour; the label beside it stays in the text colour.
        fig.add_trace(
            go.Scatter(
                x=indexed.index[-1:],
                y=indexed[cur].iloc[-1:],
                mode="markers",
                marker=dict(color=color, size=8),
                cliponaxis=False,
                showlegend=False,
                hoverinfo="skip",
            )
        )

    # Label each line at its last point, pushed apart when the ends are close.
    ends = indexed.iloc[-1].sort_values(ascending=False)
    span = max(indexed.max().max() - indexed.min().min(), 1)
    for (cur, value), y in zip(ends.items(), label_positions(ends.tolist(), min_gap=span * 0.06)):
        fig.add_annotation(
            x=indexed.index[-1], y=y, text=f"{cur} {value:.1f}" if len(columns) > 1 else f"{value:.1f}", showarrow=False,
            xanchor="left", xshift=8, font=dict(size=12),
        )

    fig.add_hline(y=100, line=dict(color=REFERENCE_GREY, width=1))
    _base_layout(fig, indexed.index, with_year)
    fig.update_layout(margin=dict(r=80 if len(columns) > 1 else 50))  # room for the end labels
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
    """Layout for the monthly charts of the FX hedge strategy tab."""
    fig.update_layout(autosize=True, margin=dict(l=10, r=10, t=10, b=10), hovermode="x unified", showlegend=False)
    fig.update_xaxes(showgrid=False, tickformat="%b %Y", hoverformat="%b %Y")
    fig.update_yaxes(gridcolor="rgba(128,128,128,.2)", zeroline=False)
    return fig


def hedge_rate_chart(months, cur):
    """The rate paid each month with the hedge against the market rate, in USD per 1 ``cur``."""
    x = months.index.to_timestamp()
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=x, y=months["market_quote"], name="Market rate", mode="lines+markers", xperiod="M1", xperiodalignment="middle",
            line=dict(color=REFERENCE_GREY, width=1.5, dash="dash"), marker=dict(size=8, color=REFERENCE_GREY),
            hovertemplate="$%{y:.4f}<extra>Market rate</extra>",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=x, y=months["paid_quote"], name="Rate paid with the hedge", mode="lines+markers", xperiod="M1",
            xperiodalignment="middle",
            line=dict(color=COLORS[cur], width=2), marker=dict(size=8, color=COLORS[cur]),
            hovertemplate="$%{y:.4f}<extra>With the hedge</extra>",
        )
    )
    _month_layout(fig)
    fig.update_layout(
        showlegend=True,
        legend=dict(orientation="h", yanchor="bottom", y=1.0, xanchor="left", x=0, font=dict(size=11)),
        margin=dict(l=10, r=10, t=34, b=10),
    )
    fig.update_yaxes(tickprefix="$", tickformat=".2f")
    return fig


def hedge_result_chart(months, cur):
    """The hedge result per barrel each month: red when it added cost, green when it saved."""
    x = months.index.to_timestamp()
    texts = [
        [money(result, cur, sign=True), money(hedged, cur), money(unhedged, cur)]
        for result, hedged, unhedged in zip(months["result"], months["hedged"], months["unhedged"])
    ]
    fig = go.Figure(
        go.Bar(
            x=x, y=months["result"], xperiod="M1", xperiodalignment="middle",
            marker=dict(color=[DOWN if value > 0 else UP for value in months["result"]], cornerradius=4),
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


def hedge_tab(history, start, end, cur):
    """The FX hedge strategy tab for a buyer paying in ``cur`` (GBP or EUR)."""
    if cur == "USD":
        st.info(
            "An FX hedge is for a buyer who pays for Brent in pounds or euros: pick £ GBP or € EUR above.",
            icon=":material/currency_exchange:",
        )
        return
    name = CURRENCY_NAMES[cur]
    with st.container(horizontal=True, vertical_alignment="bottom", gap="medium"):
        ratio = st.segmented_control(
            "Share of the dollars hedged", HEDGE_RATIOS, default=DEFAULT_RATIO, required=True,
            format_func=lambda share: f"{share:.0%}", key="hedge_ratio",
        )
        horizon = st.segmented_control(
            "Bought ahead over", HEDGE_HORIZONS, default=DEFAULT_HORIZON, required=True,
            format_func=lambda count: f"{count} month" + ("s" if count > 1 else ""), key="hedge_horizon",
        )
    layers = (
        "at the end of the month before"
        if horizon == 1
        else f"in equal parts at the end of each of the {horizon} months before"
    )
    buyer = BUYERS[cur][0].upper() + BUYERS[cur][1:]
    intro = (
        f"{buyer} pays for its oil in dollars every market day. With this hedge, {ratio:.0%} of each month's "
        f"dollars are bought ahead with FX forwards, {layers}; the rest is bought at the market rate. "
        "A hedge is there to make the cost steadier and known in advance, not to beat the market."
    )

    programme = hedge_programme(history, cur, ratio, horizon)
    months = months_in_period(programme, start, end)
    if len(months) < 2:
        first = f" With a {horizon}-month horizon the first one is {month(programme.index[0])}." if len(programme) else ""
        st.markdown(f'<p class="br-hedge-intro">{intro}</p>', unsafe_allow_html=True)
        st.info(
            "Pick a longer period: the hedge works month by month and needs at least two complete months "
            f"with their hedge in place.{first}"
        )
        return
    # Months in the period that come too early to have all their layers (the FX history starts in Jan 2025).
    skipped = months_in_period(monthly_costs(history, cur).dropna(), start, end)
    skipped = skipped[skipped.index < months.index[0]]
    if len(skipped):
        intro += (
            f" The FX history starts in {month(monthly_costs(history, cur).index[0])}, so with this horizon "
            f"the first month with its full hedge is {month(months.index[0])}."
        )
    st.markdown(f'<p class="br-hedge-intro">{intro} {info(HEDGE_NOTE)}</p>', unsafe_allow_html=True)

    summary = hedge_summary(months)
    symbol = SYMBOLS[cur]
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
            f"Rate paid (USD per {symbol})",
            f"${summary['paid_quote']:.4f}",
            f"<span>${summary['market_quote']:.4f} at the market</span>",
            f"Dollars bought per {name} over all the months. Higher is better for the buyer.",
        ),
        (
            "Monthly rate range",
            f'<span class="br-value-small">${summary["paid_low"]:.4f} – ${summary["paid_high"]:.4f}</span>',
            f"<span>market ${summary['market_low']:.4f} – ${summary['market_high']:.4f}</span>",
            "The lowest and highest rate paid in any month, with the hedge and at the market. "
            "A narrower range means a steadier cost.",
        ),
    ]
    title, sentences = hedge_story(
        summary, cur, ratio, horizon, fmt_money=lambda amount: cost_pill(amount, cur), fmt_pct=cost_pct_pill
    )
    kpi_row(cards, "br-hedge-kpi-row", title, sentences)

    left, right = st.columns(2)
    with left.container(border=True):
        section_title(
            f"Rate paid with the hedge vs the market (USD per {symbol})",
            f"Each month: the dollars bought per {name}, with the hedge (the hedged share at the rates locked in "
            "earlier, the rest at the market) and without it (the month's average market rate). Higher is better "
            "for the buyer. The layered hedge follows the market with a delay and fewer swings.",
        )
        st.plotly_chart(hedge_rate_chart(months, cur), width="stretch", height=CHART_HEIGHT,
                        config=CHART_CONFIG, key="br-chart-hedge-rate")
    with right.container(border=True):
        section_title(
            f"Hedge result per barrel, each month ({symbol})",
            "Cost per barrel with the hedge minus cost without it. Green when the hedge saved money (the rates "
            f"locked in earlier beat the market), red when it added cost (the {name} gained on the dollar after "
            "the hedge was bought).",
        )
        st.plotly_chart(hedge_result_chart(months, cur), width="stretch", height=CHART_HEIGHT,
                        config=CHART_CONFIG, key="br-chart-hedge-result")

    with st.container(border=True, width=SUMMARY_WIDTH):
        section_title(
            "Month by month",
            f"Rates in USD per 1 {cur}. Hedged rate: the average of the rates the forwards were bought at "
            "(100% hedged). Rate paid: the hedged share at that rate and the rest at the market.",
        )
        table = pd.DataFrame(
            {
                "Month": [month(period) for period in months.index],
                "Brent (USD)": [money(value, "USD") for value in months["usd"]],
                "Market rate": [f"${value:.4f}" for value in months["market_quote"]],
                "Hedged rate": [f"${value:.4f}" for value in months["hedge_quote"]],
                "Rate paid": [f"${value:.4f}" for value in months["paid_quote"]],
                "Cost without hedge": [money(value, cur) for value in months["unhedged"]],
                "Cost with hedge": [money(value, cur) for value in months["hedged"]],
                "Hedge result": [money(value, cur, sign=True) for value in months["result"]],
            }
        )
        result_colors = [
            f"color: {DOWN}" if value > 0 else f"color: {UP}" if value < 0 else "" for value in months["result"].round(2)
        ]
        st.dataframe(
            table.style.apply(lambda col: result_colors, subset=["Hedge result"]), hide_index=True, width="stretch",
            height=35 * (len(table) + 1) + 3,  # every month, no scrolling inside the table
        )
        st.markdown(f'<div class="br-note">{HEDGE_NOTE} {ROLL_NOTE}</div>', unsafe_allow_html=True)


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

prices_tab, hedge_tab_container = st.tabs(["Prices", "FX hedge strategy"])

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
                f"Brent in USD (rebased, {start_label} = 100)",
                "The USD price as an index: 100 on the first day of the period, so 112 means 12% higher than then. "
                "Pick GBP or EUR above to see what the exchange rate did for a buyer in those currencies.",
            )
            st.plotly_chart(rebased_chart(period, with_year), width="stretch", height=CHART_HEIGHT,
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

st.caption(
    f"Brent prices from Yahoo Finance, FX rates from the Frankfurter API, both stored daily by the "
    f"GitHub Actions pipelines. Source: {source}. "
    f"Loaded {loaded_at:%d %b %Y %H:%M} UK time (refreshes daily at {REFRESH_HOUR:02d}:00)."
)

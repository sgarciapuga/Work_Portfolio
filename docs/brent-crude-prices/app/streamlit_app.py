"""Brent crude oil dashboard in Streamlit: the front-month Brent future in USD,
GBP or EUR per barrel.

One page:
- Header: the currency switch (USD, GBP, EUR), the latest price date, quick
  periods, a date picker and a CSV download.
- KPI cards (latest price, period average, period range, 30-day volatility)
  and an "In brief" summary written from the same figures.
- Charts: the price with its 30-day average and period high and low; the price
  in USD, GBP and EUR rebased to 100 (the currency effect); the monthly average.
- Period summary of the three currencies, with the currency effect.

Run from the repository root:

    streamlit run brent-crude-prices/app/streamlit_app.py

Data comes from the brent_prices and fx_rates tables in Neon PostgreSQL when
DATABASE_URL is available (Streamlit secrets, environment, or the root .env).
Otherwise the app reads the CSV backups in brent-crude-prices/data/ and
daily-fx-rates/data/.
"""

import os
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from brent_metrics import (
    CURRENCIES,
    MOVING_AVERAGE_DAYS,
    PERIOD_PRESETS,
    SYMBOLS,
    VOLATILITY_DAYS,
    filter_period,
    label_positions,
    monthly_average,
    moving_average,
    period_csv,
    period_summary,
    preset_start,
    range_position,
    rebased,
    to_prices,
)
from story import period_story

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
SUMMARY_WIDTH = 760
DATE_PICKER_WIDTH = 260
TREND_COLORS = {"light": ("#1E8E3E", "#D93025"), "dark": ("#5BC97A", "#F28B82")}
DEFAULT_PRESET = "YTD"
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
    day = now.date() if now.hour >= REFRESH_HOUR else now.date() - timedelta(days=1)
    return day.isoformat()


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
def fmt_day(value, year=False):
    """'1 Jan' or '1 Jan 2026' (strftime has no portable day without zero padding)."""
    value = pd.Timestamp(value)
    return f"{value.day} {value:%b}" + (f" {value.year}" if year else "")


def fmt_pct(value):
    return "–" if pd.isna(value) else f"{value:+.2%}"


def money(value, cur):
    return f"{SYMBOLS[cur]}{value:,.2f}"


def section_title(text, note=None):
    """A card title; ``note`` adds an info icon that shows it on hover."""
    icon = f' <span class="br-info" title="{note}">ⓘ</span>' if note else ""
    st.markdown(f'<div class="br-section">{text}{icon}</div>', unsafe_allow_html=True)


def pill(value, inline=False):
    tone = "neutral" if pd.isna(value) or round(value, 4) == 0 else ("up" if value > 0 else "down")
    extra = " br-inline" if inline else ""
    return f'<span class="br-pill br-{tone}{extra}">{fmt_pct(value)}</span>'


# ---------------------------------------------------------
# Styles
# ---------------------------------------------------------
# Each chart's wrapper gets the class st-key-<key>, which is how the CSS below
# resizes only the charts.
TOP_CHARTS = ["br-chart-price", "br-chart-rebased"]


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
    # The top charts take the screen height left after the header and KPI cards
    # (about 560px); the monthly chart below keeps CHART_HEIGHT.
    + chart_height_css(TOP_CHARTS, "--br-chart-height", "clamp(360px, calc(100vh - 560px), 800px)")
    + """@media (max-width: 640px) { :root { --br-chart-height: 360px; } }
.br-subtitle { opacity: .75; margin-top: -.6rem; }
.br-updated { text-align: right; opacity: .75; font-size: .9rem; margin-bottom: .25rem; }
.br-label { font-size: 1.1rem; opacity: .7; display: flex; align-items: center; gap: .45rem; }
.br-dot { width: .7rem; height: .7rem; border-radius: 50%; display: inline-block; }
.br-value { font-size: 2.4rem; font-weight: 500; line-height: 1.15; margin: .1rem 0 .5rem; font-variant-numeric: tabular-nums; white-space: nowrap; }
.br-value-small { font-size: 1.9rem; }
.br-changes { display: flex; flex-wrap: wrap; gap: .4rem 1rem; font-size: .9rem; padding-bottom: .9rem; }
.br-changes > span { opacity: .9; white-space: nowrap; }
.br-section { font-size: 1.15rem; font-weight: 600; margin: .2rem 0 -.4rem; }
.br-info { font-weight: 400; opacity: .55; cursor: help; }
.br-pill { padding: .15rem .45rem; border-radius: 4px; margin-right: .35rem; font-variant-numeric: tabular-nums; }
.br-up { background: rgba(30,142,62,.14); color: var(--br-up); }
.br-down { background: rgba(217,48,37,.12); color: var(--br-down); }
.br-neutral { background: rgba(128,128,128,.15); }
.br-inline { margin-right: 0; padding: .05rem .35rem; white-space: nowrap; }
.br-note { font-size: .85rem; line-height: 1.55; opacity: .8; border-top: 1px solid rgba(128,128,128,.3); padding-top: .75rem; }
/* "In brief" fills the row beside the KPI cards, or takes its own row when there is no room. */
.st-key-br-kpi-row { align-items: stretch !important; }
[data-testid="stLayoutWrapper"]:has(> .st-key-br-story) { flex: 1 1 420px !important; min-width: min(420px, 100%) !important; }
.br-story-label { font-size: .75rem; font-weight: 600; letter-spacing: .06em; text-transform: uppercase; opacity: .6; }
.br-story-headline { font-size: 1.15rem; font-weight: 600; line-height: 1.3; margin: .15rem 0 .4rem; }
.br-story-text { font-size: .92rem; line-height: 1.6; margin: 0 0 .5rem; opacity: .9; }
</style>
"""
)


# ---------------------------------------------------------
# Charts
# ---------------------------------------------------------
def _base_layout(fig, dates, tickformat="%-d %b"):
    fig.update_layout(
        autosize=True,
        margin=dict(l=10, r=10, t=10, b=10),
        hovermode="x unified",
        # No legends: lines are labelled at their end, and the price chart names the
        # currency in its title (the dashed line is the 30-day average).
        showlegend=False,
    )
    # (No rangebreaks to skip weekends: Plotly drops whole stretches of the line with them.)
    fig.update_xaxes(showgrid=False, tickformat=tickformat, hoverformat="%a %-d %b %Y", range=[dates[0], dates[-1]])
    fig.update_yaxes(gridcolor="rgba(128,128,128,.2)", zeroline=False)
    return fig


def price_chart(period, average, cur):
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
    for label, day in (("High", series.idxmax()), ("Low", series.idxmin())):
        fig.add_hline(
            y=series[day],
            line=dict(color=REFERENCE_GREY, width=1, dash="dot"),
            annotation_text=f"{label} {money(series[day], cur)} on {fmt_day(day)}",
            annotation_position="top left" if label == "High" else "bottom left",
            annotation_font_size=11,
            annotation_bgcolor="rgba(128,128,128,.18)",
        )
    fig.update_yaxes(tickprefix=SYMBOLS[cur])
    return _base_layout(fig, series.index)


def rebased_chart(period, selected):
    """Brent in USD, GBP and EUR, each 100 on the first day, labelled at its end.

    The gap between the USD line and another line is the currency effect. The
    selected currency is drawn last, so it sits on top.
    """
    indexed = rebased(period)
    order = [cur for cur in CURRENCIES if cur != selected] + [selected]
    fig = go.Figure()
    for cur in order:
        color = COLORS[cur]
        fig.add_trace(
            go.Scatter(
                x=indexed.index,
                y=indexed[cur],
                name=cur,
                mode="lines",
                line=dict(color=color, width=2.5 if cur == selected else 2),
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
            x=indexed.index[-1], y=y, text=f"{cur} {value:.1f}", showarrow=False,
            xanchor="left", xshift=8, font=dict(size=12),
        )

    fig.add_hline(y=100, line=dict(color=REFERENCE_GREY, width=1))
    _base_layout(fig, indexed.index)
    fig.update_layout(margin=dict(r=80))  # room for the end labels
    return fig


def monthly_chart(period, cur, last_day):
    """Average price per month in ``cur``. A month still in progress says so on hover."""
    months = monthly_average(period[cur])
    labels = [month.strftime("%b %Y") for month in months.index]
    current = pd.Period(last_day, freq="M")
    notes = [
        f"{days} market days" + (" so far" if month == current else "")
        for month, days in zip(months.index, months["days"])
    ]
    fig = go.Figure(
        go.Bar(
            x=labels,
            y=months["average"],
            marker=dict(color=COLORS[cur]),
            customdata=notes,
            hovertemplate=f"{SYMBOLS[cur]}%{{y:,.2f}}<br>%{{customdata}}<extra>%{{x}}</extra>",
        )
    )
    fig.update_layout(
        autosize=True,
        margin=dict(l=10, r=10, t=10, b=10),
        showlegend=False,
        bargap=0.25,
        barcornerradius=4,
        hovermode="closest",
    )
    fig.update_xaxes(showgrid=False, type="category", tickangle=0, nticks=12)
    fig.update_yaxes(gridcolor="rgba(128,128,128,.2)", zeroline=False, tickprefix=SYMBOLS[cur], rangemode="tozero")
    return fig


def chart_card(column, title, fig, key, note=None):
    with column.container(border=True):
        section_title(title, note)
        st.plotly_chart(fig, width="stretch", height=CHART_HEIGHT, config=CHART_CONFIG, key=key)


# ---------------------------------------------------------
# App
# ---------------------------------------------------------
st.set_page_config(page_title="Brent crude oil", page_icon="🛢️", layout="wide")
# Up/down colours and the series colours have their own steps on the dark theme.
DARK = st.context.theme.type == "dark"
UP, DOWN = TREND_COLORS["dark" if DARK else "light"]
if DARK:
    COLORS.update(DARK_COLORS)
st.markdown(CSS + f"<style>:root {{ --br-up: {UP}; --br-down: {DOWN}; }}</style>", unsafe_allow_html=True)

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
        f'<div class="br-updated">Latest price: <b>{fmt_day(last_day, year=True)}</b></div>',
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
        f"The latest price is from {fmt_day(last_day, year=True)} ({age_days} days ago). "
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
start_label = fmt_day(period.index[0])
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

# KPI cards
volatility_note = (
    f"How much the price moves: the standard deviation of daily returns over the last "
    f"{VOLATILITY_DAYS} market days, annualised. In GBP and EUR it includes the exchange rate. "
    "A contract roll day adds the gap between two contracts."
)
cards = [
    (
        f"Brent ({cur})",
        money(row.latest, cur),
        f"<span>{pill(row.vs_previous_day)}vs previous day</span><span>{pill(row.since_start)}since {start_label}</span>",
        "",
    ),
    (
        "Period average",
        money(row.average, cur),
        f"<span>{pill(row.latest / row.average - 1)}latest vs average</span>",
        "",
    ),
    (
        "Period low – high",
        f'<span class="br-value-small">{money(row.low, cur)} – {money(row.high, cur)}</span>',
        f"<span>Latest at {range_position(row):.0%} of the range</span>",
        f"Low on {fmt_day(row.low_date, year=True)}, high on {fmt_day(row.high_date, year=True)}",
    ),
    (
        f"{VOLATILITY_DAYS}-day volatility",
        "–" if pd.isna(row.volatility) else f"{row.volatility:.1%}",
        f"<span>annualised, in {cur}</span>",
        volatility_note,
    ),
]
kpi_row = st.container(horizontal=True, gap=KPI_GAP, key="br-kpi-row")
for i, (label, value, changes, tooltip) in enumerate(cards):
    dot = f'<span class="br-dot" style="background:{COLORS[cur]}"></span>' if i == 0 else ""
    info = f' <span class="br-info">ⓘ</span>' if tooltip else ""
    title_attr = f' title="{tooltip}"' if tooltip else ""
    with kpi_row.container(border=True, width=KPI_CARD_WIDTH):
        st.markdown(
            f"""
            <div class="br-label"{title_attr}>{label}{dot}{info}</div>
            <div class="br-value">{value}</div>
            <div class="br-changes">{changes}</div>
            """,
            unsafe_allow_html=True,
        )

# In brief: a written summary of the period, rebuilt from the same figures on every run.
story_title, sentences = period_story(period, history, summary, cur, fmt=lambda change: pill(change, inline=True))
with kpi_row.container(border=True, key="br-story"):
    st.markdown(
        f"""
        <div class="br-story-label">In brief</div>
        <div class="br-story-headline">{story_title}</div>
        <p class="br-story-text">{" ".join(sentences)}</p>
        """,
        unsafe_allow_html=True,
    )

# Charts
left, right = st.columns(2)
chart_card(left, f"Brent in {cur} per barrel with {MOVING_AVERAGE_DAYS}-day average",
           price_chart(period, average, cur), "br-chart-price", note=ROLL_NOTE)
chart_card(right, f"Brent in USD, GBP and EUR (rebased, {start_label} = 100)",
           rebased_chart(period, cur), "br-chart-rebased",
           note="The gap between the USD line and the GBP or EUR line is the currency effect: "
                "how much the exchange rate added to or took from the move for a UK or euro-area buyer.")

bottom_left, bottom_right = st.columns(2)
chart_card(bottom_left, f"Monthly average in {cur} per barrel", monthly_chart(period, cur, last_day), "br-chart-monthly")

with bottom_right.container(border=True, width=SUMMARY_WIDTH):
    section_title(
        "Period summary",
        note="Currency effect: the part of the move in GBP or EUR that came from the exchange rate. "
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
    table["Currency effect"] = table["Currency effect"].map(fmt_pct)
    styled = table.style
    for currency in CURRENCIES:
        styled = styled.format(
            lambda v, c=currency: money(v, c), subset=pd.IndexSlice[[currency], ["Latest", "Average", "High", "Low"]]
        )
    styled = (
        styled.format(fmt_day, subset=["High on", "Low on"])
        .format(fmt_pct, subset=[since_column])
        .map(lambda v: f"color: {UP if v > 0 else DOWN if v < 0 else 'inherit'}", subset=[since_column])
    )
    st.dataframe(styled, width="stretch")
    st.markdown(
        f'<div class="br-note">{ROLL_NOTE} GBP and EUR prices use the same day\'s ECB reference rate '
        "from the Daily FX Rates pipeline.</div>",
        unsafe_allow_html=True,
    )

st.caption(
    f"Brent prices from Yahoo Finance, FX rates from the Frankfurter API, both stored daily by the "
    f"GitHub Actions pipelines. Source: {source}. "
    f"Loaded {loaded_at:%d %b %Y %H:%M} UK time (refreshes daily at {REFRESH_HOUR:02d}:00)."
)

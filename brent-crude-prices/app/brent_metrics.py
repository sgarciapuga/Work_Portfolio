"""Calculations behind the Brent crude oil Streamlit dashboard.

Brent is stored in USD per barrel, one row per market day (``brent_prices``).
GBP and EUR prices use the FX table of the Daily FX Rates project
(``fx_rates``: units of each currency per 1 USD, a rate for every calendar day):

    Brent in GBP = Brent in USD x GBP per USD on the same day

Definitions:
- "vs previous day" compares the last two market days.
- High, low and average use the market days in the period.
- "since" compares the last market day with the first one of the period.
- The currency effect is the part of the move in GBP or EUR that came from the
  exchange rate: (1 + change in GBP) / (1 + change in USD) - 1. Positive when
  the currency weakened against the dollar (oil cost more in that currency).
- The currency impact compares the actual price in GBP or EUR with the price at
  the exchange rate of the period's first day (only the oil price moving). The
  gap, per barrel, is what the currency added (positive) or saved (negative).
"""

import numpy as np
import pandas as pd

CURRENCIES = ["USD", "GBP", "EUR"]
CONVERTED = ["GBP", "EUR"]
SYMBOLS = {"USD": "$", "GBP": "£", "EUR": "€"}
MOVING_AVERAGE_DAYS = 30
VOLATILITY_DAYS = 30
TRADING_DAYS_PER_YEAR = 252
PERIOD_PRESETS = ["1M", "3M", "YTD", "1Y", "2Y", "All"]


def to_prices(brent, fx):
    """One row per Brent market day: the price in USD, GBP and EUR.

    ``brent`` has date and price_usd; ``fx`` the fx_rates rows (date, currency,
    fx_to_usd). Each day takes that day's rate, or the last earlier one if the
    rate is not stored yet. Days before the first rate are left out.
    """
    prices = brent.copy()
    prices.columns = [str(col).strip().lower() for col in prices.columns]
    prices["date"] = pd.to_datetime(prices["date"])
    prices = prices.dropna(subset=["price_usd"]).drop_duplicates("date", keep="last").sort_values("date")

    rates = fx.copy()
    rates.columns = [str(col).strip().lower() for col in rates.columns]
    rates["date"] = pd.to_datetime(rates["date"])
    rates["currency"] = rates["currency"].astype(str).str.upper().str.strip()
    wide = (
        rates[rates["currency"].isin(CONVERTED)]
        .drop_duplicates(["date", "currency"], keep="last")
        .pivot(index="date", columns="currency", values="fx_to_usd")
        .reindex(columns=CONVERTED)
        .dropna()
        .sort_index()
    )

    merged = pd.merge_asof(prices, wide.reset_index(), on="date", direction="backward")
    out = pd.DataFrame(index=pd.DatetimeIndex(merged["date"], name="date"))
    out["USD"] = merged["price_usd"].to_numpy()
    for cur in CONVERTED:
        out[cur] = (merged["price_usd"] * merged[cur]).to_numpy()
    return out.dropna()


def preset_start(preset, first_day, last_day):
    """First day of a quick period that ends on last_day, never before the data starts."""
    last = pd.Timestamp(last_day)
    starts = {
        "1M": last - pd.DateOffset(months=1),
        "3M": last - pd.DateOffset(months=3),
        "YTD": pd.Timestamp(last.year, 1, 1),
        "1Y": last - pd.DateOffset(years=1),
        "2Y": last - pd.DateOffset(years=2),
        "All": pd.Timestamp(first_day),
    }
    return max(starts[preset].date(), first_day)


def filter_period(prices, start, end):
    """Rows between start and end, both included."""
    return prices.loc[pd.Timestamp(start) : pd.Timestamp(end)]


def moving_average(series, days=MOVING_AVERAGE_DAYS):
    """Trailing average over the last ``days`` market days (shorter at the very start).

    Pass the full history and then cut the period, so the average on the first
    day of a period already looks back ``days`` market days.
    """
    return series.rolling(days, min_periods=1).mean()


def volatility(series, days=VOLATILITY_DAYS):
    """Annualised volatility of daily returns over the last ``days`` market days.

    The standard deviation of daily log returns x sqrt(252). NaN with fewer
    than 10 returns. On a contract roll day the return includes the gap
    between the two contracts.
    """
    returns = np.log(series / series.shift(1)).dropna().tail(days)
    if len(returns) < 10:
        return float("nan")
    return float(returns.std() * np.sqrt(TRADING_DAYS_PER_YEAR))


def rolling_volatility(series, days=VOLATILITY_DAYS):
    """``volatility`` on every day: annualised, over the ``days`` market days up to it.

    Pass the full history and then cut the period, so the first days of a period
    already look back ``days`` market days. NaN until there are 10 returns.
    """
    returns = np.log(series / series.shift(1))
    return returns.rolling(days, min_periods=10).std() * np.sqrt(TRADING_DAYS_PER_YEAR)


def period_summary(prices, history=None):
    """One row per currency: latest, change vs previous day and since start, high,
    low (and their dates), average, 30-day volatility and the currency effect.

    ``history`` (the rows up to the end of the period, before it is cut) lets
    "vs previous day" and the volatility look before the start of a short period.
    """
    history = prices if history is None else history.loc[: prices.index[-1]]
    usd_change = prices["USD"].iloc[-1] / prices["USD"].iloc[0] - 1
    rows = {}
    for cur in CURRENCIES:
        series = prices[cur]
        since_start = series.iloc[-1] / series.iloc[0] - 1
        past = history[cur]
        rows[cur] = {
            "latest": series.iloc[-1],
            "vs_previous_day": past.iloc[-1] / past.iloc[-2] - 1 if len(past) >= 2 else float("nan"),
            "since_start": since_start,
            "high": series.max(),
            "high_date": series.idxmax(),
            "low": series.min(),
            "low_date": series.idxmin(),
            "average": series.mean(),
            "volatility": volatility(past),
            "currency_effect": float("nan") if cur == "USD" else (1 + since_start) / (1 + usd_change) - 1,
        }
    return pd.DataFrame.from_dict(rows, orient="index")


def range_position(row):
    """Where the latest price sits in the period's range: 0 at the low, 1 at the high."""
    span = row["high"] - row["low"]
    return (row["latest"] - row["low"]) / span if span else 0.5


def rebased(prices, columns=CURRENCIES):
    """Prices indexed to 100 on the first day of the period."""
    selected = prices[list(columns)]
    return selected / selected.iloc[0] * 100


def label_positions(values, min_gap):
    """Label heights for end labels: as close to ``values`` (sorted high to low) as
    possible, at least ``min_gap`` apart, with clusters centred on their points."""
    groups = []  # each group: [values in it, top position]
    for value in values:
        groups.append([[value], value])
        # Merge with the group above while they overlap, then re-centre the merged group.
        while len(groups) > 1:
            (upper, upper_top), (lower, lower_top) = groups[-2], groups[-1]
            upper_bottom = upper_top - (len(upper) - 1) * min_gap
            if upper_bottom - lower_top >= min_gap:
                break
            members = upper + lower
            centre = sum(members) / len(members)
            groups[-2:] = [[members, centre + (len(members) - 1) * min_gap / 2]]
    return [top - i * min_gap for members, top in groups for i in range(len(members))]


def currency_impact(prices, cur):
    """Brent in ``cur`` (GBP or EUR) day by day, at the actual exchange rate and at
    the rate of the period's first day.

    Columns: ``actual``, ``constant`` (only the oil price moving) and ``impact``
    (actual - constant: what the currency added per barrel, negative when it saved).
    """
    rate = prices[cur] / prices["USD"]  # units of cur per USD
    constant = prices["USD"] * rate.iloc[0]
    return pd.DataFrame({"actual": prices[cur], "constant": constant, "impact": prices[cur] - constant})


def impact_breakdown(prices, cur):
    """The change per barrel in ``cur`` over the period, split into the oil price
    and the currency, plus how the currency moved against the dollar.

    oil + currency = total exactly: the oil move is priced at the first day's rate,
    the currency move at the last day's oil price.
    """
    impact = currency_impact(prices, cur)
    start, end = impact["actual"].iloc[0], impact["actual"].iloc[-1]
    rate = prices[cur] / prices["USD"]
    return {
        "start": start,
        "end": end,
        "total": end - start,
        "oil": impact["constant"].iloc[-1] - start,
        "currency": impact["impact"].iloc[-1],
        # How the currency did against the dollar: positive when it gained (USD/cur fell).
        "vs_usd": rate.iloc[0] / rate.iloc[-1] - 1,
    }


def period_csv(prices):
    """The period's prices as CSV: one row per market day, in USD, GBP and EUR."""
    out = prices[CURRENCIES].round(4)
    out.columns = [f"brent_{cur.lower()}" for cur in CURRENCIES]
    out.insert(0, "date", prices.index.strftime("%Y-%m-%d"))
    return out.to_csv(index=False)


def spans_years(index):
    """True when the dates run over more than one calendar year (then dates show the year)."""
    return index[0].year != index[-1].year

"""Written summary ("In brief") of the selected period, in the selected currency.

Built from the same figures as the KPI cards and charts, so it updates with the
daily data, the period picker and the currency switch. The wording is
rule-based. ``fmt`` decides how a change is shown: plain text by default,
coloured pills in the app.
"""

import pandas as pd

from brent_metrics import SYMBOLS, moving_average, range_position

FLAT = 0.001  # a change under 0.1% reads as "level" / "held steady"
NEAR = 0.1  # in the top or bottom 10% of the period's range reads as "close to" the high or low
CURRENCY_NAMES = {"GBP": "pound", "EUR": "euro"}
BUYERS = {"GBP": "a UK buyer", "EUR": "a euro-area buyer"}


def plain_change(change):
    return f"{change:+.2%}"


def money(value, cur):
    return f"{SYMBOLS[cur]}{value:,.2f}"


def _day(ts, weekday=False):
    ts = pd.Timestamp(ts)
    return (f"{ts:%a} " if weekday else "") + f"{ts.day} {ts:%b}"


def _verb(change):
    if abs(change) < FLAT:
        return "held steady at"
    return "rose" if change > 0 else "fell"


def headline(summary, cur, start):
    change = summary.loc[cur, "since_start"]
    if abs(change) < FLAT:
        return f"Brent is level in {cur} since {_day(start)}"
    return f"Brent is {'up' if change > 0 else 'down'} {abs(change):.1%} in {cur} since {_day(start)}"


def latest_close(prices, summary, cur, fmt=plain_change):
    row = summary.loc[cur]
    sentence = f"It closed at {money(row.latest, cur)} a barrel on {_day(prices.index[-1], weekday=True)}"
    if pd.isna(row.vs_previous_day):
        return sentence + "."
    return sentence + f", {fmt(row.vs_previous_day)} on the previous market day."


def currency_effect(summary, cur, fmt=plain_change):
    """How much of the move came from the exchange rate (GBP and EUR), or how the
    move looked in GBP and EUR (USD)."""
    usd = summary.loc["USD", "since_start"]
    if cur == "USD":
        gbp, eur = summary.loc["GBP", "since_start"], summary.loc["EUR", "since_start"]
        return f"For buyers paying in other currencies the move was {fmt(gbp)} in GBP and {fmt(eur)} in EUR."

    effect = summary.loc[cur, "currency_effect"]
    sentence = f"In USD the price {_verb(usd)} {fmt(usd)}. "
    if abs(effect) < FLAT:
        return sentence + f"The exchange rate made little difference for {BUYERS[cur]}."
    name = CURRENCY_NAMES[cur]
    if effect > 0:
        return sentence + (
            f"The {name} lost ground against the dollar, so oil cost {BUYERS[cur]} more than the "
            f"dollar price alone shows: currency effect {fmt(effect)}."
        )
    return sentence + (
        f"The {name} gained on the dollar, so oil cost {BUYERS[cur]} less than the "
        f"dollar price alone shows: currency effect {fmt(effect)}."
    )


def position(history, summary, cur):
    """Where the price sits in the period's range and against its 30-day average.

    ``history`` holds the rows up to the end of the period, so the average looks
    back 30 market days whatever the period.
    """
    row = summary.loc[cur]
    where = range_position(row)
    if where >= 1 - NEAR:
        sentence = f"The price is close to its period high of {money(row.high, cur)} on {_day(row.high_date)}"
    elif where <= NEAR:
        sentence = f"The price is close to its period low of {money(row.low, cur)} on {_day(row.low_date)}"
    else:
        sentence = (
            f"The price is between its period low of {money(row.low, cur)} ({_day(row.low_date)}) "
            f"and high of {money(row.high, cur)} ({_day(row.high_date)})"
        )
    average = moving_average(history[cur]).iloc[-1]
    if abs(row.latest / average - 1) < FLAT:
        return sentence + ", in line with its 30-day average."
    side = "above" if row.latest > average else "below"
    return sentence + f", and {side} its 30-day average of {money(average, cur)}."


def period_story(prices, history, summary, cur, fmt=plain_change):
    """(headline, sentences) for the period in ``prices``, in currency ``cur``."""
    sentences = [
        latest_close(prices, summary, cur, fmt),
        currency_effect(summary, cur, fmt),
        position(history.loc[: prices.index[-1]], summary, cur),
    ]
    return headline(summary, cur, prices.index[0]), sentences

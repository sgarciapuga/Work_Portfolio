"""Written summary ("In brief") of the selected period for the Overview page:
``period_story`` for the currencies' view, ``dollar_story`` for the dollar's view.

Built from the same figures as the KPI cards and charts, so it updates with the
daily data and the period picker. The wording is rule-based. ``fmt`` decides how
a change is shown: plain text by default, coloured pills in the app.
"""

import pandas as pd

from fx_metrics import USD_INDEX, moving_average

FLAT = 0.001  # a change under 0.1% reads as "level" / "held steady"
NEAR = 0.1  # in the top or bottom 10% of the period's range reads as "close to" the high or low


def plain_change(change):
    return f"{change:+.2%}"


def _day(ts, weekday=False):
    ts = pd.Timestamp(ts)
    return (f"{ts:%a} " if weekday else "") + f"{ts.day} {ts:%b}"


def _verb(change):
    if abs(change) < FLAT:
        return "held steady at"
    return "rose" if change > 0 else "fell"


def headline(summary, start):
    change = summary.loc["GBP/EUR", "since_start"]
    if abs(change) < FLAT:
        return f"The pound and the euro are level since {_day(start)}"
    winner, loser = ("pound", "euro") if change > 0 else ("euro", "pound")
    return f"The {winner} has gained on the {loser} since {_day(start)}"


def against_dollar(summary, fmt=plain_change):
    gbp, eur = summary.loc["GBP/USD", "since_start"], summary.loc["EUR/USD", "since_start"]
    if gbp <= -FLAT and eur <= -FLAT:
        return f"Both lost ground against the dollar: the pound {fmt(gbp)} and the euro {fmt(eur)}."
    if gbp >= FLAT and eur >= FLAT:
        return f"Both gained against the dollar: the pound {fmt(gbp)} and the euro {fmt(eur)}."
    return f"Against the dollar, the pound {_verb(gbp)} {fmt(gbp)} while the euro {_verb(eur)} {fmt(eur)}."


def range_position(pairs, summary, pair, lead, decimals=4):
    """``lead`` (e.g. "GBP/EUR is +1% at 1.1500") followed by where ``pair`` sits in
    the period's range and against its 30-day average."""
    row = summary.loc[pair]
    sentence = lead + ", "
    span = row.high - row.low
    position = (row.latest - row.low) / span if span else 0.5  # 0 = at the low, 1 = at the high
    if position >= 1 - NEAR:
        sentence += f"close to its period high of {row.high:.{decimals}f} on {_day(row.high_date)}"
    elif position <= NEAR:
        sentence += f"close to its period low of {row.low:.{decimals}f} on {_day(row.low_date)}"
    else:
        sentence += (
            f"between its low of {row.low:.{decimals}f} ({_day(row.low_date)}) "
            f"and high of {row.high:.{decimals}f} ({_day(row.high_date)})"
        )
    average = moving_average(pairs[pair]).iloc[-1]
    if abs(row.latest / average - 1) < FLAT:
        return sentence + ", in line with its 30-day average."
    side = "above" if row.latest > average else "below"
    return sentence + f", and {side} its 30-day average of {average:.{decimals}f}."


def gbp_eur_position(pairs, summary, fmt=plain_change):
    row = summary.loc["GBP/EUR"]
    return range_position(pairs, summary, "GBP/EUR", f"GBP/EUR is {fmt(row.since_start)} at {row.latest:.4f}")


def last_market_day(pairs, summary, fmt=plain_change):
    market_days = pairs.index[pairs["is_raw"]]
    if len(market_days) < 2 or summary["vs_previous_day"].isna().any():
        return ""
    moves = ", ".join(f"{pair} {fmt(summary.loc[pair, 'vs_previous_day'])}" for pair in summary.index[:-1])
    last = summary.index[-1]
    return (
        f"On {_day(market_days[-1], weekday=True)}, the last market day, "
        f"{moves} and {last} {fmt(summary.loc[last, 'vs_previous_day'])}."
    )


def period_story(pairs, summary, fmt=plain_change):
    """(headline, sentences) for the period in ``pairs``."""
    sentences = [
        against_dollar(summary, fmt),
        gbp_eur_position(pairs, summary, fmt),
        last_market_day(pairs, summary, fmt),
    ]
    return headline(summary, pairs.index[0]), [s for s in sentences if s]


# ---------------------------------------------------------
# The dollar's view (USD against GBP, EUR and CHF, and the USD Simulated Index)
# ---------------------------------------------------------
CURRENCY_NAMES = {"USD/EUR": "the euro", "USD/GBP": "the pound", "USD/CHF": "the franc"}


def _join(items):
    """'a', 'a and b', 'a, b and c'."""
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def dollar_headline(summary, start):
    change = summary.loc[USD_INDEX, "since_start"]
    if abs(change) < FLAT:
        return f"The dollar is level since {_day(start)}"
    return f"The dollar has {'strengthened' if change > 0 else 'weakened'} since {_day(start)}"


def dollar_against_each(summary, fmt=plain_change):
    index_change = summary.loc[USD_INDEX, "since_start"]
    moves = {name: summary.loc[pair, "since_start"] for pair, name in CURRENCY_NAMES.items()}
    gained = [f"{name} {fmt(c)}" for name, c in moves.items() if c >= FLAT]
    lost = [f"{name} {fmt(c)}" for name, c in moves.items() if c <= -FLAT]
    steady = [f"{name} {fmt(c)}" for name, c in moves.items() if abs(c) < FLAT]
    clauses = [
        f"{verb} {_join(items)}"
        for verb, items in (("gained on", gained), ("lost ground on", lost), ("held steady against", steady))
        if items
    ]
    if gained and lost and not steady:
        moves_text = f"{clauses[0]}, but {clauses[1]}"
    else:
        moves_text = _join(clauses)
    return f"The {USD_INDEX} {_verb(index_change)} {fmt(index_change)}: the dollar {moves_text}."


def dollar_last_month(pairs, fmt=plain_change):
    """The index's move over the last month, when the period is longer than that."""
    index = pairs[USD_INDEX]
    month_ago = index.index[-1] - pd.DateOffset(months=1)
    if index.index[0] >= month_ago:
        return ""
    change = index.iloc[-1] / index.asof(month_ago) - 1
    return f"Over the last month alone it {_verb(change)} {fmt(change)}."


def dollar_story(pairs, summary, fmt=plain_change):
    """(headline, sentences) for the dollar's view of the period in ``pairs``.

    ``pairs`` needs the USD_PAIRS columns and ``summary`` one row per USD pair.
    """
    latest = summary.loc[USD_INDEX, "latest"]
    sentences = [
        dollar_against_each(summary, fmt),
        dollar_last_month(pairs, fmt),
        range_position(pairs, summary, USD_INDEX, f"The index is at {latest:.2f}", decimals=2),
        last_market_day(pairs, summary, fmt),
    ]
    return dollar_headline(summary, pairs.index[0]), [s for s in sentences if s]

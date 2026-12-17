"""Written summaries of the selected period, in the selected currency:
- ``period_story``: the "In brief" card (a headline and two or three sentences:
  in USD only the USD figures, in GBP or EUR also what the exchange rate did).
- ``impact_story``: the line under each currency impact chart.
- ``hedge_story``: the "In brief" card of the FX hedge strategy tab.

Built from the same figures as the KPI cards and charts, so they update with the
daily data, the period picker and the currency switch. The wording is
rule-based. ``fmt`` decides how a change is shown: plain text by default,
coloured pills in the app. ``year`` adds the year to dates (for periods that
run over more than one calendar year).
"""

import pandas as pd

from brent_metrics import SYMBOLS, moving_average, range_position

FLAT = 0.001  # a change under 0.1% reads as "level" / "held steady"
NEAR = 0.1  # in the top or bottom 10% of the period's range reads as "close to" the high or low
CURRENCY_NAMES = {"GBP": "pound", "EUR": "euro"}
BUYERS = {"GBP": "a UK buyer", "EUR": "a euro-area buyer"}


def plain_change(change):
    return f"{change:+.2%}"


def money(value, cur, sign=False):
    """'£67.54', or with ``sign`` '+£3.36' / '−£2.10'."""
    text = f"{SYMBOLS[cur]}{abs(value):,.2f}"
    if not sign:
        return text if value >= 0 else f"−{text}"
    return ("+" if value >= 0 else "−") + text


def day(ts, weekday=False, year=False):
    """'2 Jan', 'Fri 2 Jan' or '2 Jan 2025'."""
    ts = pd.Timestamp(ts)
    return (f"{ts:%a} " if weekday else "") + f"{ts.day} {ts:%b}" + (f" {ts.year}" if year else "")


def headline(summary, cur, start, year=False):
    change = summary.loc[cur, "since_start"]
    if abs(change) < FLAT:
        return f"Brent is level in {cur} since {day(start, year=year)}"
    return f"Brent is {'up' if change > 0 else 'down'} {abs(change):.1%} in {cur} since {day(start, year=year)}"


def latest_close(prices, summary, cur, fmt=plain_change, year=False):
    row = summary.loc[cur]
    sentence = f"It closed at {money(row.latest, cur)} a barrel on {day(prices.index[-1], weekday=True, year=year)}"
    if pd.isna(row.vs_previous_day):
        return sentence + "."
    return sentence + f", {fmt(row.vs_previous_day)} on the previous market day."


def _currency_role(oil_change, currency_gained, name):
    """What the currency did to the move in the oil price (in USD), for someone paying in it."""
    strength = f"the stronger {name}" if currency_gained else f"the weaker {name}"
    if abs(oil_change) < FLAT:
        return f"{strength} made oil {'cheaper' if currency_gained else 'dearer'}"
    if oil_change < 0:
        role = "made the fall in the oil price even better" if currency_gained else "took away part of the fall in the oil price"
    else:
        role = "softened the rise in the oil price" if currency_gained else "made the rise in the oil price worse"
    return f"{strength} {role}"


def currency_effect(summary, cur, fmt=plain_change, fmt_effect=None):
    """How the exchange rate changed the move for a buyer in GBP or EUR (``cur``).

    ``fmt_effect`` shows the currency effect itself (the app colours it by cost:
    red when positive, as the currency made oil dearer).
    """
    fmt_effect = fmt_effect or fmt
    usd = summary.loc["USD", "since_start"]
    effect = summary.loc[cur, "currency_effect"]
    if abs(effect) < FLAT:
        return f"The exchange rate made little difference for {BUYERS[cur]}."
    name = CURRENCY_NAMES[cur]
    vs_usd = 1 / (1 + effect) - 1  # the currency against the dollar: positive when it gained
    gained = vs_usd > 0
    move = "gained on" if gained else "lost ground against"
    return (
        f"The {name} {move} the dollar ({fmt(vs_usd)}), so for {BUYERS[cur]} "
        f"{_currency_role(usd, gained, name)}: currency effect {fmt_effect(effect)}."
    )


def position(history, summary, cur, year=False):
    """Where the price sits in the period's range and against its 30-day average.

    ``history`` holds the rows up to the end of the period, so the average looks
    back 30 market days whatever the period.
    """
    row = summary.loc[cur]
    where = range_position(row)
    if where >= 1 - NEAR:
        sentence = f"The price is close to its period high of {money(row.high, cur)} on {day(row.high_date, year=year)}"
    elif where <= NEAR:
        sentence = f"The price is close to its period low of {money(row.low, cur)} on {day(row.low_date, year=year)}"
    else:
        sentence = (
            f"The price is between its period low of {money(row.low, cur)} ({day(row.low_date, year=year)}) "
            f"and high of {money(row.high, cur)} ({day(row.high_date, year=year)})"
        )
    average = moving_average(history[cur]).iloc[-1]
    if abs(row.latest / average - 1) < FLAT:
        return sentence + ", in line with its 30-day average."
    side = "above" if row.latest > average else "below"
    return sentence + f", and {side} its 30-day average of {money(average, cur)}."


def period_story(prices, history, summary, cur, fmt=plain_change, year=False, fmt_effect=None):
    """(headline, sentences) for the period in ``prices``, in currency ``cur``.

    In USD the story stays in USD; in GBP or EUR it adds what the exchange rate did.
    """
    sentences = [latest_close(prices, summary, cur, fmt, year)]
    if cur != "USD":
        sentences.append(currency_effect(summary, cur, fmt, fmt_effect))
    sentences.append(position(history.loc[: prices.index[-1]], summary, cur, year))
    return headline(summary, cur, prices.index[0], year), sentences


def impact_story(breakdown, cur, start, fmt=plain_change, fmt_money=None, year=False):
    """(headline, breakdown line) under a currency impact chart.

    ``breakdown`` comes from brent_metrics.impact_breakdown. ``fmt_money`` shows the
    currency's amount per barrel (the app colours it: red when it added cost).
    """
    fmt_money = fmt_money or (lambda value: money(value, cur, sign=True))
    name = CURRENCY_NAMES[cur]
    since = day(start, year=year)
    vs_usd = breakdown["vs_usd"]
    if abs(vs_usd) < FLAT:
        title = f"The {name} held steady against the dollar since {since}"
    else:
        move = "gained on" if vs_usd > 0 else "lost ground against"
        title = f"The {name} {move} the dollar since {since}: {fmt(vs_usd)}"
    currency = breakdown["currency"]
    effect = "added" if currency > 0 else "saved"
    line = (
        f"Per barrel: oil price {money(breakdown['oil'], cur, sign=True)}, "
        f"currency {fmt_money(currency)} ({effect}), "
        f"total {money(breakdown['total'], cur, sign=True)} "
        f"({money(breakdown['start'], cur)} → {money(breakdown['end'], cur)})."
    )
    return title, line


def month(period):
    """'Nov 2026' for a monthly Period."""
    return period.strftime("%b %Y")


def usd_rate(quote, cur):
    """'$1.3105 per £'."""
    return f"${quote:.4f} per {SYMBOLS[cur]}"


def _plural(count, word):
    return f"{count} {word}" + ("" if count == 1 else "s")


def hedge_story(summary, cur, ratio, horizon, fmt_money=None, fmt_pct=plain_change):
    """(headline, sentences) for the FX hedge strategy tab.

    ``summary`` comes from hedge.hedge_summary. ``fmt_money`` and ``fmt_pct`` show the
    hedge result (the app colours them by cost: red when the hedge added cost).
    """
    fmt_money = fmt_money or (lambda value: money(value, cur, sign=True))
    name = CURRENCY_NAMES[cur]
    plan = f"Hedging {ratio:.0%} of the dollars {_plural(horizon, 'month')} ahead"
    result = summary["result"]
    if abs(summary["result_pct"]) < FLAT:
        title = f"{plan} made little difference to the cost"
    else:
        title = f"{plan} {'saved' if result < 0 else 'added'} {money(abs(result), cur)} a barrel"

    count = summary["months"]
    sentences = [
        f"From {month(summary['first'])} to {month(summary['last'])} ({_plural(count, 'month')}) oil cost "
        f"{money(summary['hedged'], cur)} a barrel on average with the hedge, against "
        f"{money(summary['unhedged'], cur)} without it: {fmt_money(result)} a barrel ({fmt_pct(summary['result_pct'])}).",
        f"The rate paid was {usd_rate(summary['paid_quote'], cur)}, against {usd_rate(summary['market_quote'], cur)} "
        f"at the market, and the hedge saved money in {summary['months_saved']} of the {_plural(count, 'month')}.",
    ]
    # Why, when the trend explains the result: dollars bought ahead are dearer when the
    # currency then gains, and cheaper when it then loses ground.
    gained = summary["currency_move"] > 0
    if gained and result > 0:
        sentences.append(
            f"The {name} gained on the dollar over these months, so the rates locked in earlier were worse than the market."
        )
    elif not gained and result < 0:
        sentences.append(
            f"The {name} lost ground against the dollar over these months, so the rates locked in earlier beat the market."
        )
    paid_range = summary["paid_high"] - summary["paid_low"]
    market_range = summary["market_high"] - summary["market_low"]
    steadier = "It made the cost steadier: the" if paid_range < market_range else "The"
    sentences.append(
        f"{steadier} rate paid each month stayed between ${summary['paid_low']:.4f} and ${summary['paid_high']:.4f}, "
        f"against ${summary['market_low']:.4f} and ${summary['market_high']:.4f} at the market."
    )
    return title, sentences

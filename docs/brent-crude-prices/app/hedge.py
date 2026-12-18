"""Hedge strategy for a buyer of Brent (the "Hedge strategy" and "How hedging works"
tabs of the dashboard).

The buyer buys the same amount of oil every market day and pays for it in dollars.
Per barrel, each calendar month costs the month's average Brent price: in USD, or in
GBP or EUR at each day's exchange rate (the month's average price in that currency,
as on the Prices tab).

Two things can be hedged, each with its usual instrument:
- the currency, with FX forwards: dollars bought ahead at a fixed rate;
- the oil price, with Brent monthly average swaps: a fixed price per barrel for a
  month, settled against that month's average price.
With both, each hedged slice has a fixed price and a fixed rate, so its cost in
GBP or EUR is known in advance. In USD only the oil price can be hedged.

A policy says when slices are fixed, as (months ahead, share) layers. Slices are
fixed on the last market day of a month, at that day's Brent price and exchange rate:
- same share every month: ``ratio`` in equal slices at the end of each of the
  ``horizon`` months before (50% over 6 months: 1/12 at each of the 6 month-ends);
- declining (75/50/25): 25% at 12, 6 and 3 months before; the last 25% stays open.

Per barrel, for a month with layers (k, w) fixed at price P_k and rate R_k, and
``rest`` = (1 - total share) x the cost without a hedge:

    currency only = sum(w x USD x R_k)                 + rest
    oil only      = sum(w x P_k)  x the month's rate    + rest
    both          = sum(w x P_k x R_k)                  + rest

Simplifications, so no extra data is needed:
- A forward is priced at the spot rate and a swap at the front-month Brent price of
  the day it is fixed (no interest-rate points, no forward curve).
- The dollar amount and the volume are known in advance (the forecast is right).

Rates are stored as units of GBP or EUR per USD (as in fx_rates). The app shows
them the usual market way, USD per 1 GBP or EUR.
"""

import pandas as pd

POLICIES = ["declining", "same"]
POLICY_LABELS = {"declining": "Declining (75/50/25)", "same": "Same share every month"}
DECLINING_LAYERS = [(12, 0.25), (6, 0.25), (3, 0.25)]
HEDGE_RATIOS = [0.25, 0.5, 0.75, 1.0]
HEDGE_HORIZONS = [1, 3, 6, 12]
DEFAULT_RATIO = 0.5
DEFAULT_HORIZON = 6
DEFAULT_POLICY = "declining"

CASES = ["none", "fx", "oil", "both"]
CASE_LABELS = {"none": "No hedge", "fx": "Currency only", "oil": "Oil only", "both": "Oil and currency"}
MONTHS_AHEAD = 12
# Scenarios for the months ahead: (label, Brent price factor, move of the currency against the dollar).
SCENARIOS = [
    ("Today's levels", 1.0, 0.0),
    ("Brent +20%", 1.2, 0.0),
    ("Brent −20%", 0.8, 0.0),
    ("{name} 5% weaker", 1.0, -0.05),
    ("{name} 5% stronger", 1.0, 0.05),
]


def cases_for(cur):
    """The hedge choices for a buyer paying in ``cur``: in USD only the oil price."""
    return ["none", "oil"] if cur == "USD" else CASES


def policy_layers(policy, ratio=DEFAULT_RATIO, horizon=DEFAULT_HORIZON):
    """(months ahead, share) for each slice of a month's hedge."""
    if policy == "declining":
        return list(DECLINING_LAYERS)
    return [(k, ratio / horizon) for k in range(1, horizon + 1)]


def cover_by_months_ahead(layers, ahead=MONTHS_AHEAD):
    """Share already hedged today for the month 1, 2, ... ``ahead`` months ahead:
    the slices fixed at least that many months before it."""
    return [sum(w for k, w in layers if k >= a) for a in range(1, ahead + 1)]


def monthly_costs(prices, cur):
    """One row per complete calendar month (PeriodIndex), every month present:

    - usd: average Brent price in USD (the dollars needed per barrel);
    - unhedged: average Brent price in ``cur`` (the cost per barrel without a hedge);
    - market_rate: ``cur`` per USD over the month (unhedged / usd);
    - month_end_price, month_end_rate: Brent in USD and ``cur`` per USD on the
      month's last market day (where slices are fixed).

    The month of the latest price is left out until its last business day is in.
    """
    frame = pd.DataFrame(
        {"usd": prices["USD"], "unhedged": prices[cur], "month_end_rate": prices[cur] / prices["USD"]}
    )
    grouped = frame.groupby(prices.index.to_period("M"))
    out = pd.DataFrame(
        {
            "usd": grouped["usd"].mean(),
            "unhedged": grouped["unhedged"].mean(),
            "month_end_price": grouped["usd"].last(),
            "month_end_rate": grouped["month_end_rate"].last(),
        }
    )
    last = prices.index[-1]
    if last < last + pd.offsets.BMonthEnd(0):  # the latest month is not over yet
        out = out.iloc[:-1]
    if out.empty:
        return out
    out["market_rate"] = out["unhedged"] / out["usd"]
    # Every calendar month, so a missing month can never shift the layers.
    return out.reindex(pd.period_range(out.index.min(), out.index.max(), freq="M"))


def hedge_programme(prices, cur, layers):
    """``monthly_costs`` plus the cost per barrel of each case (cost_none, cost_fx,
    cost_oil, cost_both) and the share hedged (cover), from the first month with a
    slice fixed.

    The programme starts with the data: a slice whose fixing month-end is before the
    first month of data was never placed, and that share is paid at the market. So
    the cover builds up over the first months (with 75/50/25, 25% from the fourth
    month, 50% from the seventh, all 75% from the thirteenth).
    """
    months = monthly_costs(prices, cur).dropna(subset=["unhedged"])
    if months.empty:
        return months
    months = months.reindex(pd.period_range(months.index[0], months.index[-1], freq="M"))
    cover = fx = oil = both = 0.0
    for k, w in layers:
        price, rate = months["month_end_price"].shift(k), months["month_end_rate"].shift(k)
        placed = price.notna() & rate.notna()
        price, rate = price.fillna(0.0), rate.fillna(0.0)
        cover = cover + w * placed
        fx = fx + w * months["usd"] * rate
        oil = oil + w * price * months["market_rate"]
        both = both + w * price * rate
    rest = (1 - cover) * months["unhedged"]
    months["cost_none"] = months["unhedged"]
    months["cost_fx"] = fx + rest
    months["cost_oil"] = oil + rest
    months["cost_both"] = both + rest
    months["cover"] = cover
    return months.dropna(subset=["unhedged"])[lambda m: m["cover"] > 0]


def months_in_period(months, start, end):
    """The months that end inside the period (both ends included)."""
    if months.empty:
        return months
    ends = months.index.to_timestamp(how="end").normalize()
    return months[(ends >= pd.Timestamp(start)) & (ends <= pd.Timestamp(end))]


def hedge_summary(months, case):
    """Averages per barrel with the hedge ``case`` and without, the hedge result, and
    the range of the monthly cost with and without it."""
    hedged, unhedged = months[f"cost_{case}"], months["cost_none"]
    result = hedged - unhedged
    return {
        "months": len(months),
        "first": months.index[0],
        "last": months.index[-1],
        "hedged": hedged.mean(),
        "unhedged": unhedged.mean(),
        "result": result.mean(),
        "result_pct": hedged.sum() / unhedged.sum() - 1,
        "low": hedged.min(),
        "high": hedged.max(),
        "plain_low": unhedged.min(),
        "plain_high": unhedged.max(),
        "months_saved": int((result.round(4) < 0).sum()),
    }


def market_moves(prices, cur, months, layers, case):
    """How far the exchange rate and Brent moved from the first slice fixed for
    ``months`` to their last month, and the largest effect of the currency hedge in
    any one of ``months``.

    The rate is the month-end rate quoted the market way (USD per ``cur``, as GBPUSD);
    Brent is the monthly average in USD. The currency effect is cost_fx minus
    cost_none for ``case`` fx, and cost_both minus cost_oil for ``case`` both (the
    currency part of a hedge on both). Moves are high / low - 1.
    """
    since = months.index[0] - max(k for k, _ in layers)
    window = monthly_costs(prices, cur).loc[since: months.index[-1]]
    quote = 1 / window["month_end_rate"]
    brent = window["usd"]
    without = months["cost_none"] if case == "fx" else months["cost_oil"]
    effect = months[f"cost_{case}"] - without
    return {
        "since": window.index[0],
        "rate_low": quote.min(),
        "rate_high": quote.max(),
        "rate_move": quote.max() / quote.min() - 1,
        "brent_low": brent.min(),
        "brent_high": brent.max(),
        "brent_move": brent.max() / brent.min() - 1,
        "largest_effect": effect.abs().max(),
        "mean_effect": effect.abs().mean(),
        "mean_oil_effect": (months["cost_oil"] - months["cost_none"]).abs().mean(),
    }


def compare_cases(months, cases):
    """One row per case: average cost per barrel, change against no hedge, and the
    lowest and highest month (the range shows how steady the cost was)."""
    rows = {}
    for case in cases:
        cost = months[f"cost_{case}"]
        rows[case] = {
            "average": cost.mean(),
            "vs_none": cost.sum() / months["cost_none"].sum() - 1,
            "low": cost.min(),
            "high": cost.max(),
            "range": cost.max() - cost.min(),
        }
    return pd.DataFrame.from_dict(rows, orient="index")


def open_hedges(prices, cur, layers, ahead=MONTHS_AHEAD):
    """The slices already fixed for the next ``ahead`` months (the month after the last
    complete one onwards): share hedged, and the fixed price and rate.

    Columns: cover, w_price (sum of share x price), w_rate (sum of share x rate),
    w_both (sum of share x price x rate), fixed_price (USD), fixed_rate (``cur`` per USD).
    """
    months = monthly_costs(prices, cur)
    last = months.index[-1]
    future = pd.period_range(last + 1, last + ahead, freq="M")
    every = pd.period_range(months.index[0], future[-1], freq="M")
    price_end = months["month_end_price"].reindex(every)
    rate_end = months["month_end_rate"].reindex(every)
    out = pd.DataFrame(0.0, index=future, columns=["cover", "w_price", "w_rate", "w_both"])
    for k, w in layers:
        price = price_end.shift(k).reindex(future)
        rate = rate_end.shift(k).reindex(future)
        placed = price.notna() & rate.notna()  # fixed on a month-end that has happened
        out["cover"] += w * placed
        out["w_price"] += (w * price).where(placed, 0.0)
        out["w_rate"] += (w * rate).where(placed, 0.0)
        out["w_both"] += (w * price * rate).where(placed, 0.0)
    hedged = out["cover"].where(out["cover"] > 0)
    out["fixed_price"] = out["w_price"] / hedged
    out["fixed_rate"] = out["w_rate"] / hedged
    return out


def cost_at(open_months, case, price, rate):
    """Cost per barrel of each month ahead with the hedges in place, if Brent stays at
    ``price`` (USD) and the exchange rate at ``rate`` (``cur`` per USD)."""
    market = price * rate
    rest = (1 - open_months["cover"]) * market
    if case == "fx":
        return price * open_months["w_rate"] + rest
    if case == "oil":
        return open_months["w_price"] * rate + rest
    if case == "both":
        return open_months["w_both"] + rest
    return pd.Series(market, index=open_months.index)


def scenario_table(open_months, case, price, rate, cur, name=None):
    """One row per scenario: the Brent price and exchange rate it assumes, and the
    average cost per barrel over the months ahead without and with the hedges in place."""
    rows = []
    for label, price_factor, move in SCENARIOS:
        if cur == "USD" and move:
            continue
        scenario_price = price * price_factor
        scenario_rate = rate / (1 + move)  # the currency gains: fewer units of it per dollar
        without = scenario_price * scenario_rate
        with_hedge = cost_at(open_months, case, scenario_price, scenario_rate).mean()
        rows.append(
            {
                "scenario": label.format(name=(name or "").capitalize()),
                "price": scenario_price,
                "quote": 1 / scenario_rate,
                "without": without,
                "with": with_hedge,
                "difference": with_hedge - without,
            }
        )
    return pd.DataFrame(rows)

"""FX hedge strategy for a buyer paying for Brent in GBP or EUR (the "FX hedge
strategy" tab of the dashboard).

The buyer buys the same amount of oil every market day and pays for it in dollars.
Per barrel, each calendar month it needs the month's average Brent price in USD.

- Without a hedge it buys those dollars at each day's market rate: per barrel, the
  month's average Brent price in GBP or EUR (as on the Prices tab).
- With the hedge it buys a share of the dollars ahead with FX forwards, in equal
  monthly layers: with a 6-month horizon, one sixth of the hedge is bought on the
  last market day of each of the 6 months before the month it covers. The hedged
  rate for a month is the average of those 6 month-end rates.

    cost with the hedge = share x USD x hedged rate + (1 - share) x cost without it
    hedge result        = cost with the hedge - cost without it (negative: it saved)

Simplifications, so no extra data is needed:
- A forward is priced at the market rate of the day it is bought (the interest-rate
  points between the two currencies are left out).
- The dollar amount is known in advance (the buyer's forecast is right).
- Only the currency is hedged: the oil price still moves.

Rates are stored as units of GBP or EUR per USD (as in fx_rates) and shown the
usual market way, USD per 1 GBP or EUR ("quote" columns): higher is better for the buyer.
"""

import pandas as pd

HEDGE_RATIOS = [0.25, 0.5, 0.75, 1.0]
HEDGE_HORIZONS = [1, 3, 6, 12]
DEFAULT_RATIO = 0.5
DEFAULT_HORIZON = 6


def monthly_costs(prices, cur):
    """One row per complete calendar month (PeriodIndex), every month present:

    - usd: average Brent price in USD (the dollars needed per barrel);
    - unhedged: average Brent price in ``cur`` (the cost per barrel without a hedge);
    - month_end_rate: ``cur`` per USD on the month's last market day.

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
            "month_end_rate": grouped["month_end_rate"].last(),
        }
    )
    last = prices.index[-1]
    if last < last + pd.offsets.BMonthEnd(0):  # the latest month is not over yet
        out = out.iloc[:-1]
    if out.empty:
        return out
    # Every calendar month, so a missing month can never shift the layers.
    return out.reindex(pd.period_range(out.index.min(), out.index.max(), freq="M"))


def hedge_programme(prices, cur, ratio, horizon):
    """``monthly_costs`` plus the hedge, for the months with all their layers in the data.

    Extra columns: hedge_rate (average of the month-end rates of the ``horizon`` months
    before), hedged (cost per barrel with the hedge), result (hedged - unhedged), and the
    rates as USD per 1 ``cur``: market_quote, hedge_quote, paid_quote.
    """
    months = monthly_costs(prices, cur)
    if months.empty:
        return months
    months["hedge_rate"] = months["month_end_rate"].shift(1).rolling(horizon, min_periods=horizon).mean()
    months["hedged"] = ratio * months["usd"] * months["hedge_rate"] + (1 - ratio) * months["unhedged"]
    months["result"] = months["hedged"] - months["unhedged"]
    months["market_quote"] = months["usd"] / months["unhedged"]
    months["hedge_quote"] = 1 / months["hedge_rate"]
    months["paid_quote"] = months["usd"] / months["hedged"]
    return months.dropna()


def months_in_period(months, start, end):
    """The months that end inside the period (both ends included)."""
    if months.empty:
        return months
    ends = months.index.to_timestamp(how="end").normalize()
    return months[(ends >= pd.Timestamp(start)) & (ends <= pd.Timestamp(end))]


def hedge_summary(months):
    """Averages per barrel over the months, the rates over the whole run, and the range
    of the monthly rates with and without the hedge."""
    usd, hedged, unhedged = months["usd"].sum(), months["hedged"].sum(), months["unhedged"].sum()
    return {
        "months": len(months),
        "first": months.index[0],
        "last": months.index[-1],
        "hedged": months["hedged"].mean(),
        "unhedged": months["unhedged"].mean(),
        "result": months["result"].mean(),
        "result_pct": hedged / unhedged - 1,
        "paid_quote": usd / hedged,
        "market_quote": usd / unhedged,
        "paid_low": months["paid_quote"].min(),
        "paid_high": months["paid_quote"].max(),
        "market_low": months["market_quote"].min(),
        "market_high": months["market_quote"].max(),
        "months_saved": int((months["result"] < 0).sum()),
        # The currency over the run: positive when it gained on the dollar.
        "currency_move": months["market_quote"].iloc[-1] / months["market_quote"].iloc[0] - 1,
    }

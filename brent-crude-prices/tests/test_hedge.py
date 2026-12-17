import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from hedge import hedge_programme, hedge_summary, monthly_costs, months_in_period  # noqa: E402
from story import hedge_story  # noqa: E402


def _prices(month_rates, usd=80.0, start="2025-01-01", end=None):
    """Market days from ``start``: Brent at ``usd`` (a number), GBP per USD set per month.

    ``month_rates`` maps 'YYYY-MM' to the rate for every day of that month.
    """
    months = sorted(month_rates)
    end = end or pd.Period(months[-1], freq="M").to_timestamp(how="end")
    days = pd.bdate_range(start, end)
    rate = pd.Series([month_rates[f"{d:%Y-%m}"] for d in days], index=days)
    return pd.DataFrame({"USD": usd, "GBP": usd * rate, "EUR": usd * 0.85}, index=days)


def test_monthly_costs_average_the_month_and_keep_the_month_end_rate():
    days = pd.bdate_range("2025-01-01", "2025-02-28")
    usd = pd.Series(range(len(days)), index=days, dtype=float) + 70
    rate = pd.Series(0.80, index=days)
    rate.loc["2025-01-31"] = 0.82
    prices = pd.DataFrame({"USD": usd, "GBP": usd * rate, "EUR": usd * 0.9})
    months = monthly_costs(prices, "GBP")
    jan = prices.loc["2025-01"]
    assert months.loc[pd.Period("2025-01"), "usd"] == pytest.approx(jan["USD"].mean())
    assert months.loc[pd.Period("2025-01"), "unhedged"] == pytest.approx(jan["GBP"].mean())
    assert months.loc[pd.Period("2025-01"), "month_end_rate"] == pytest.approx(0.82)


def test_monthly_costs_leave_out_a_month_that_is_not_over():
    prices = _prices({"2025-01": 0.8, "2025-02": 0.8}, end="2025-02-14")
    assert list(monthly_costs(prices, "GBP").index.astype(str)) == ["2025-01"]


def test_hedge_layers_average_the_month_end_rates_before():
    prices = _prices({"2025-01": 0.80, "2025-02": 0.70, "2025-03": 0.75, "2025-04": 0.60})
    months = hedge_programme(prices, "GBP", ratio=0.5, horizon=2)
    # The first months do not have two month-ends before them yet.
    assert list(months.index.astype(str)) == ["2025-03", "2025-04"]
    april = months.loc[pd.Period("2025-04")]
    assert april["hedge_rate"] == pytest.approx((0.70 + 0.75) / 2)
    # Half the dollars at the hedged rate, half at the market rate of April.
    assert april["hedged"] == pytest.approx(0.5 * 80 * 0.725 + 0.5 * 80 * 0.60)
    assert april["result"] == pytest.approx(0.5 * 80 * (0.725 - 0.60))  # the pound gained: the hedge cost money
    assert april["paid_quote"] == pytest.approx(80 / april["hedged"])


def test_a_flat_rate_gives_a_zero_hedge_result():
    prices = _prices({f"2025-{m:02d}": 0.8 for m in range(1, 7)})
    months = hedge_programme(prices, "GBP", ratio=1.0, horizon=3)
    assert months["result"].abs().max() == pytest.approx(0)


def test_months_in_period_keeps_the_months_that_end_inside_it():
    prices = _prices({f"2025-{m:02d}": 0.8 for m in range(1, 7)})
    months = hedge_programme(prices, "GBP", ratio=0.5, horizon=1)
    kept = months_in_period(months, "2025-03-15", "2025-05-31")
    assert list(kept.index.astype(str)) == ["2025-03", "2025-04", "2025-05"]
    assert list(months_in_period(months, "2025-03-01", "2025-05-30").index.astype(str)) == ["2025-03", "2025-04"]


def test_hedge_summary_and_story_when_the_pound_weakens():
    # The pound loses ground every month (more pounds per dollar): rates locked earlier save money.
    rates = {"2025-01": 0.70, "2025-02": 0.72, "2025-03": 0.74, "2025-04": 0.76, "2025-05": 0.78}
    months = hedge_programme(_prices(rates), "GBP", ratio=1.0, horizon=1)
    summary = hedge_summary(months)
    assert summary["months"] == 4
    assert summary["result"] == pytest.approx(80 * -0.02)
    assert summary["months_saved"] == 4

    title, sentences = hedge_story(summary, "GBP", ratio=1.0, horizon=1)
    assert title == "Hedging 100% of the dollars 1 month ahead saved £1.60 a barrel"
    assert sentences[0].startswith("From Feb 2025 to May 2025 (4 months) oil cost")
    assert "saved money in 4 of the 4 months" in sentences[1]
    assert "The pound lost ground against the dollar" in sentences[2]
    # A steady trend with a 1-month lag only shifts the rate: the range is not narrower.
    assert sentences[3].startswith("The rate paid each month stayed between")


def test_hedge_story_says_the_cost_was_steadier_when_the_range_narrows():
    # The rate swings up and down; a 3-month layered hedge averages the swings out.
    rates = {f"2025-{m:02d}": r for m, r in enumerate([0.80, 0.70, 0.80, 0.70, 0.80, 0.70, 0.80, 0.70], start=1)}
    summary = hedge_summary(hedge_programme(_prices(rates), "GBP", ratio=1.0, horizon=3))
    assert summary["paid_high"] - summary["paid_low"] < summary["market_high"] - summary["market_low"]
    assert hedge_story(summary, "GBP", ratio=1.0, horizon=3)[1][-1].startswith("It made the cost steadier")


def test_hedge_story_says_when_the_hedge_added_cost():
    rates = {"2025-01": 0.80, "2025-02": 0.78, "2025-03": 0.76, "2025-04": 0.74}
    summary = hedge_summary(hedge_programme(_prices(rates), "GBP", ratio=0.5, horizon=2))
    title, sentences = hedge_story(summary, "GBP", ratio=0.5, horizon=2)
    assert title.startswith("Hedging 50% of the dollars 2 months ahead added £")
    assert "The pound gained on the dollar over these months" in sentences[2]

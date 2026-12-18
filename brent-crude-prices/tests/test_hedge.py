import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from hedge import (  # noqa: E402
    compare_cases,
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
from story import comparison_line, currency_line, hedge_story, open_story, policy_text  # noqa: E402


def _prices(rates, usd=80.0, start="2025-01-01", end=None):
    """Market days from ``start``, every day of a month at that month's values.

    ``rates`` maps 'YYYY-MM' to GBP per USD; ``usd`` is a number or maps 'YYYY-MM' to Brent in USD.
    """
    months = sorted(rates)
    end = end or pd.Period(months[-1], freq="M").to_timestamp(how="end")
    days = pd.bdate_range(start, end)
    rate = pd.Series([rates[f"{d:%Y-%m}"] for d in days], index=days)
    brent = pd.Series([usd[f"{d:%Y-%m}"] if isinstance(usd, dict) else usd for d in days], index=days)
    return pd.DataFrame({"USD": brent, "GBP": brent * rate, "EUR": brent * 0.85})


def _months(n, start="2025-01"):
    return [str(p) for p in pd.period_range(start, periods=n, freq="M")]


def test_policy_layers():
    assert policy_layers("declining") == [(12, 0.25), (6, 0.25), (3, 0.25)]
    same = policy_layers("same", ratio=0.5, horizon=6)
    assert [k for k, _ in same] == [1, 2, 3, 4, 5, 6]
    assert sum(w for _, w in same) == pytest.approx(0.5)


def test_cover_today_is_a_staircase():
    assert cover_by_months_ahead(policy_layers("declining")) == pytest.approx([0.75] * 3 + [0.5] * 3 + [0.25] * 6)
    same = cover_by_months_ahead(policy_layers("same", ratio=0.5, horizon=6))
    assert same[0] == pytest.approx(0.5)  # next month: all six slices fixed
    assert same[5] == pytest.approx(0.5 / 6)  # six months ahead: only the first slice
    assert same[6:] == [0] * 6


def test_monthly_costs_average_the_month_and_keep_the_month_end():
    days = pd.bdate_range("2025-01-01", "2025-02-28")
    usd = pd.Series(range(len(days)), index=days, dtype=float) + 70
    rate = pd.Series(0.80, index=days)
    rate.loc["2025-01-31"] = 0.82
    prices = pd.DataFrame({"USD": usd, "GBP": usd * rate, "EUR": usd * 0.9})
    january = monthly_costs(prices, "GBP").loc[pd.Period("2025-01")]
    assert january["usd"] == pytest.approx(prices.loc["2025-01", "USD"].mean())
    assert january["unhedged"] == pytest.approx(prices.loc["2025-01", "GBP"].mean())
    assert january["month_end_rate"] == pytest.approx(0.82)
    assert january["month_end_price"] == pytest.approx(prices.loc["2025-01-31", "USD"])


def test_monthly_costs_leave_out_a_month_that_is_not_over():
    prices = _prices({"2025-01": 0.8, "2025-02": 0.8}, end="2025-02-14")
    assert list(monthly_costs(prices, "GBP").index.astype(str)) == ["2025-01"]


def test_currency_hedge_uses_the_rates_fixed_before():
    prices = _prices({"2025-01": 0.80, "2025-02": 0.70, "2025-03": 0.75, "2025-04": 0.60})
    months = hedge_programme(prices, "GBP", policy_layers("same", ratio=0.5, horizon=2))
    # Jan has no slice (nothing fixed before the data); Feb has only the one fixed at the end of Jan.
    assert list(months.index.astype(str)) == ["2025-02", "2025-03", "2025-04"]
    assert list(months["cover"]) == pytest.approx([0.25, 0.5, 0.5])
    assert months.loc[pd.Period("2025-02"), "cost_fx"] == pytest.approx(0.25 * 80 * 0.80 + 0.75 * 80 * 0.70)
    april = months.loc[pd.Period("2025-04")]
    # A quarter at March's month-end rate, a quarter at February's, half at April's market rate.
    assert april["cost_fx"] == pytest.approx(0.25 * 80 * 0.75 + 0.25 * 80 * 0.70 + 0.5 * 80 * 0.60)
    assert april["cost_oil"] == pytest.approx(april["cost_none"])  # oil price flat: nothing to fix


def test_oil_hedge_fixes_the_price_and_both_fixes_the_cost():
    usd = {"2025-01": 70.0, "2025-02": 80.0, "2025-03": 90.0}
    rates = {"2025-01": 0.80, "2025-02": 0.75, "2025-03": 0.70}
    march = hedge_programme(_prices(rates, usd=usd), "GBP", policy_layers("same", ratio=1.0, horizon=1)).loc[
        pd.Period("2025-03")
    ]
    assert march["cost_none"] == pytest.approx(90 * 0.70)
    assert march["cost_oil"] == pytest.approx(80 * 0.70)  # February's price, March's rate
    assert march["cost_fx"] == pytest.approx(90 * 0.75)  # March's price, February's rate
    assert march["cost_both"] == pytest.approx(80 * 0.75)  # both fixed at February's month-end


def test_flat_prices_and_rates_give_no_hedge_result():
    prices = _prices({month: 0.8 for month in _months(14)})
    months = hedge_programme(prices, "GBP", policy_layers("declining"))
    for case in ("fx", "oil", "both"):
        assert (months[f"cost_{case}"] - months["cost_none"]).abs().max() == pytest.approx(0)


def test_in_usd_only_the_oil_price_moves_the_cost():
    usd = {"2025-01": 70.0, "2025-02": 80.0, "2025-03": 90.0}
    months = hedge_programme(_prices({m: 0.8 for m in usd}, usd=usd), "USD", policy_layers("same", 1.0, 1))
    assert months.loc[pd.Period("2025-03"), "cost_oil"] == pytest.approx(80)
    assert months.loc[pd.Period("2025-03"), "cost_fx"] == pytest.approx(90)


def test_months_in_period_keeps_the_months_that_end_inside_it():
    prices = _prices({month: 0.8 for month in _months(6)})
    months = hedge_programme(prices, "GBP", policy_layers("same", 0.5, 1))
    assert list(months_in_period(months, "2025-03-15", "2025-05-31").index.astype(str)) == ["2025-03", "2025-04", "2025-05"]
    assert list(months_in_period(months, "2025-03-01", "2025-05-30").index.astype(str)) == ["2025-03", "2025-04"]


def test_summary_comparison_and_story_when_oil_rises():
    # Brent climbs every month: prices fixed earlier save money.
    usd = {month: 70.0 + 2 * i for i, month in enumerate(_months(6))}
    prices = _prices({month: 0.8 for month in usd}, usd=usd)
    months = hedge_programme(prices, "GBP", policy_layers("same", ratio=1.0, horizon=1))
    summary = hedge_summary(months, "oil")
    assert summary["months"] == 5
    assert summary["result"] == pytest.approx(-2 * 0.8)
    assert summary["months_saved"] == 5

    table = compare_cases(months, ["none", "fx", "oil", "both"])
    assert table.loc["none", "vs_none"] == pytest.approx(0)
    assert table.loc["oil", "average"] < table.loc["none", "average"]

    line = comparison_line(table, "oil", "GBP")
    # A steady climb with a 1-month lag shifts every month down by the same amount: same range.
    assert line == (
        "The hedge lowered the average cost by £1.60 a barrel and kept the range at £6.40: "
        "the highest month went from £64.00 to £62.40, the lowest from £57.60 to £56.00."
    )

    title, sentences = hedge_story(summary, "GBP", "oil", policy_text("same", 1.0, 1))
    assert title == "Hedging the oil price (100% over 1 month) saved £1.60 a barrel"
    assert sentences[0].startswith("From Feb 2025 to Jun 2025 (5 months) oil cost")
    assert "saved money in 5 of the 5 months" in sentences[0]


def test_open_hedges_follow_the_staircase_and_fix_the_month_end_values():
    months = _months(24)  # Jan 2025 to Dec 2026, all complete
    usd = {month: 60.0 + i for i, month in enumerate(months)}
    prices = _prices({month: 0.8 for month in months}, usd=usd)
    ahead = open_hedges(prices, "GBP", policy_layers("declining"))
    assert str(ahead.index[0]) == "2027-01"
    assert ahead["cover"].tolist() == pytest.approx([0.75] * 3 + [0.5] * 3 + [0.25] * 6)
    # January 2027: slices fixed at the end of Jan 2026 (12 ahead), Jul 2026 (6) and Oct 2026 (3).
    assert ahead.iloc[0]["fixed_price"] == pytest.approx((usd["2026-01"] + usd["2026-07"] + usd["2026-10"]) / 3)


def test_scenarios_move_less_with_the_hedges_in_place():
    prices = _prices({month: 0.8 for month in _months(24)})
    ahead = open_hedges(prices, "GBP", policy_layers("declining"))
    table = scenario_table(ahead, "both", price=80.0, rate=0.8, cur="GBP", name="pound").set_index("scenario")
    assert table.loc["Today's levels", "difference"] == pytest.approx(0)
    # Brent +20%: without a hedge 96 x 0.8; with it 43.75% of the barrels stay at 80 x 0.8.
    assert table.loc["Brent +20%", "without"] == pytest.approx(76.8)
    assert table.loc["Brent +20%", "with"] == pytest.approx(0.4375 * 64 + 0.5625 * 76.8)
    assert "Pound 5% weaker" in table.index
    usd_rows = scenario_table(ahead, "oil", price=80.0, rate=1.0, cur="USD")["scenario"].tolist()
    assert usd_rows == ["Today's levels", "Brent +20%", "Brent −20%"]

    sentence = open_story(ahead, table.loc["Brent +20%"], "GBP")
    assert sentence.startswith("75% of Jan 2027 is already hedged, falling to 25% of Dec 2027.")
    assert "save £5.60 a barrel" in sentence  # 76.80 - 71.20


def test_currency_line_compares_the_rate_with_brent():
    names = _months(14)
    # GBP per USD 0.80 then 0.75 (GBPUSD 1.25 to 1.33); Brent $60 then $90.
    rates = {m: (0.80 if i < 7 else 0.75) for i, m in enumerate(names)}
    usd = {m: (60.0 if i < 7 else 90.0) for i, m in enumerate(names)}
    layers = policy_layers("declining")
    months = hedge_programme(_prices(rates, usd), "GBP", layers).loc["2026-01":]
    assert list(months.index.astype(str)) == ["2026-01", "2026-02"]

    moves = market_moves(_prices(rates, usd), "GBP", months, layers, "fx")
    assert str(moves["since"]) == "2025-01"
    assert moves["rate_low"] == pytest.approx(1.25) and moves["rate_high"] == pytest.approx(1 / 0.75)
    assert moves["brent_move"] == pytest.approx(0.5)
    # Jan 2026: slices fixed in Jan and Jul 2025 at 0.80 and Oct 2025 at 0.75, on $90.
    assert moves["largest_effect"] == pytest.approx(0.5 * 90 * 0.05)
    assert currency_line(moves, "GBP", "fx") == (
        "Since the first slice in Jan 2025, GBPUSD moved 7% (1.25 to 1.33) and Brent 50%, so the currency "
        "hedge changed the cost by at most £2.25 a barrel in a month."
    )
    both = market_moves(_prices(rates, usd), "GBP", months, layers, "both")
    assert currency_line(both, "GBP", "both").endswith(": most of the effect came from the oil hedge.")


def test_cover_builds_up_from_the_start_of_the_data():
    names = _months(14)
    usd = {m: 60.0 + 2 * i for i, m in enumerate(names)}  # $60 in Jan 2025, +$2 a month
    months = hedge_programme(_prices({m: 0.8 for m in names}, usd), "USD", policy_layers("declining"))
    cover = months["cover"]
    # 75/50/25: the 3-month slice from Apr 2025, the 6-month one from Jul, the 12-month one from Jan 2026.
    assert str(months.index[0]) == "2025-04"
    assert cover["2025-04"] == pytest.approx(0.25) and cover["2025-06"] == pytest.approx(0.25)
    assert cover["2025-07"] == pytest.approx(0.5) and cover["2025-12"] == pytest.approx(0.5)
    assert cover["2026-01"] == pytest.approx(0.75)
    # Apr 2025: a quarter fixed at Jan's $60, the rest at April's $66.
    assert months.loc[pd.Period("2025-04"), "cost_oil"] == pytest.approx(0.25 * 60 + 0.75 * 66)

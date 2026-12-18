import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from brent_metrics import (  # noqa: E402
    PERIOD_PRESETS,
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
    rolling_volatility,
    spans_years,
    to_prices,
    volatility,
)
from story import (  # noqa: E402
    currency_effect,
    day,
    headline,
    impact_story,
    money,
    period_story,
    plain_change,
)


def _brent(rows):
    return pd.DataFrame(rows, columns=["date", "price_usd"])


def _fx(rows):
    """rows: (date, gbp_per_usd, eur_per_usd) -> fx_rates rows, USD included."""
    records = []
    for day, gbp, eur in rows:
        records += [
            {"date": day, "currency": "GBP", "fx_to_usd": gbp},
            {"date": day, "currency": "EUR", "fx_to_usd": eur},
            {"date": day, "currency": "USD", "fx_to_usd": 1.0},
        ]
    return pd.DataFrame(records)


def test_to_prices_converts_with_the_same_days_rate():
    prices = to_prices(
        _brent([("2026-12-15", 80.0), ("2026-12-16", 90.0)]),
        _fx([("2026-12-15", 0.75, 0.85), ("2026-12-16", 0.80, 0.90)]),
    )
    assert list(prices.columns) == ["USD", "GBP", "EUR"]
    assert prices.loc["2026-12-15"].tolist() == pytest.approx([80.0, 60.0, 68.0])
    assert prices.loc["2026-12-16"].tolist() == pytest.approx([90.0, 72.0, 81.0])


def test_to_prices_uses_the_last_rate_when_the_days_rate_is_not_stored_yet():
    prices = to_prices(
        _brent([("2026-12-15", 80.0), ("2026-12-16", 90.0)]),
        _fx([("2026-12-15", 0.75, 0.85)]),
    )
    assert prices.loc["2026-12-16", "GBP"] == pytest.approx(90.0 * 0.75)


def test_to_prices_drops_days_before_the_first_rate():
    prices = to_prices(
        _brent([("2024-12-31", 74.0), ("2025-01-02", 76.0)]),
        _fx([("2025-01-01", 0.80, 0.96), ("2025-01-02", 0.80, 0.97)]),
    )
    assert [d.date() for d in prices.index] == [date(2025, 1, 2)]


def _prices(usd, gbp_rate=0.75, eur_rate=0.85, start="2026-11-02"):
    """Market-day prices: ``usd`` a list, rates a number or a list."""
    days = pd.bdate_range(start, periods=len(usd))
    gbp = np.broadcast_to(gbp_rate, len(usd))
    eur = np.broadcast_to(eur_rate, len(usd))
    return pd.DataFrame({"USD": usd, "GBP": np.array(usd) * gbp, "EUR": np.array(usd) * eur}, index=days)


def test_period_summary_changes_high_low_and_average():
    prices = _prices([80.0, 84.0, 78.0, 88.0])
    row = period_summary(prices).loc["USD"]
    assert row.latest == 88.0
    assert row.vs_previous_day == pytest.approx(88 / 78 - 1)
    assert row.since_start == pytest.approx(0.10)
    assert (row.high, row.low, row.average) == (88.0, 78.0, 82.5)
    assert row.low_date == prices.index[2]


def test_currency_effect_is_zero_when_the_rate_does_not_move():
    summary = period_summary(_prices([80.0, 88.0]))
    assert summary.loc["GBP", "since_start"] == pytest.approx(0.10)
    assert summary.loc["GBP", "currency_effect"] == pytest.approx(0.0)
    assert np.isnan(summary.loc["USD", "currency_effect"])


def test_currency_effect_is_positive_when_the_currency_weakens():
    # The dollar buys 10% more pounds at the end: oil in GBP rises 10% more than in USD.
    summary = period_summary(_prices([80.0, 80.0], gbp_rate=[0.75, 0.825]))
    assert summary.loc["USD", "since_start"] == pytest.approx(0.0)
    assert summary.loc["GBP", "since_start"] == pytest.approx(0.10)
    assert summary.loc["GBP", "currency_effect"] == pytest.approx(0.10)


def test_vs_previous_day_looks_before_a_short_period():
    history = _prices([80.0, 84.0, 88.0])
    period = history.iloc[2:]
    row = period_summary(history.iloc[1:], history).loc["USD"]
    assert row.vs_previous_day == pytest.approx(88 / 84 - 1)
    assert period_summary(period, history).loc["USD", "vs_previous_day"] == pytest.approx(88 / 84 - 1)


def test_volatility_is_annualised_and_needs_ten_returns():
    assert np.isnan(volatility(pd.Series([80.0, 81.0, 82.0])))
    flat = pd.Series([80.0] * 40)
    assert volatility(flat) == 0.0
    alternating = pd.Series([80.0, 88.0] * 20)
    expected = np.log(pd.Series([88 / 80, 80 / 88] * 15)).std() * np.sqrt(252)
    assert volatility(alternating) == pytest.approx(expected)


def test_range_position():
    assert range_position(pd.Series({"latest": 90.0, "low": 80.0, "high": 100.0})) == 0.5
    assert range_position(pd.Series({"latest": 80.0, "low": 80.0, "high": 80.0})) == 0.5


def test_moving_average_is_shorter_at_the_start():
    assert moving_average(pd.Series([1.0, 3.0, 5.0]), days=2).tolist() == [1.0, 2.0, 4.0]


def test_preset_start_never_goes_before_the_data():
    assert preset_start("1Y", date(2025, 1, 2), date(2025, 6, 30)) == date(2025, 1, 2)
    assert preset_start("YTD", date(2025, 1, 2), date(2026, 12, 16)) == date(2026, 1, 1)
    assert preset_start("1M", date(2025, 1, 2), date(2026, 12, 16)) == date(2026, 11, 16)


def test_filter_period_includes_both_ends():
    prices = _prices([80.0, 81.0, 82.0])
    assert len(filter_period(prices, prices.index[0], prices.index[-1])) == 3


def test_period_csv_has_one_column_per_currency():
    csv = period_csv(_prices([80.0, 88.0]))
    assert csv.splitlines()[0] == "date,brent_usd,brent_gbp,brent_eur"
    assert csv.splitlines()[1] == "2026-11-02,80.0,60.0,68.0"


def test_headline_names_the_currency_and_direction():
    summary = period_summary(_prices([80.0, 72.0]))
    assert headline(summary, "GBP", pd.Timestamp("2026-01-01")) == "Brent is down 10.0% in GBP since 1 Jan"


def test_currency_effect_sentence_for_a_weaker_pound():
    summary = period_summary(_prices([80.0, 80.0], gbp_rate=[0.75, 0.825]))
    text = currency_effect(summary, "GBP")
    assert text.startswith("The pound lost ground against the dollar")
    assert "In USD" not in text
    assert "made oil more expensive" in text
    assert "currency effect +10.00%" in text


def test_usd_story_stays_in_usd():
    history = _prices([80.0 + i for i in range(40)])
    summary = period_summary(history)
    title, sentences = period_story(history, history, summary, "USD")
    assert len(sentences) == 2
    assert not any("GBP" in s or "EUR" in s or "pound" in s or "euro" in s for s in sentences)


def test_period_story_has_a_headline_and_three_sentences():
    history = _prices([80.0 + i for i in range(40)])
    period = history.iloc[10:]
    summary = period_summary(period, history)
    title, sentences = period_story(period, history, summary, "EUR", fmt=plain_change)
    assert title.startswith("Brent is up")
    assert len(sentences) == 3
    assert sentences[0].startswith("It closed at €")
    assert "close to its period high" in sentences[2]


def test_two_year_preset_is_offered_and_never_goes_before_the_data():
    assert "2Y" in PERIOD_PRESETS
    assert preset_start("2Y", date(2025, 1, 2), date(2026, 12, 16)) == date(2025, 1, 2)
    assert preset_start("2Y", date(2020, 1, 2), date(2026, 12, 16)) == date(2024, 12, 16)


def test_spans_years():
    assert spans_years(pd.DatetimeIndex(["2025-12-30", "2026-01-02"]))
    assert not spans_years(pd.DatetimeIndex(["2026-01-02", "2026-12-16"]))


def test_dates_show_the_year_when_asked():
    assert day("2025-03-30") == "30 Mar"
    assert day("2025-03-30", year=True) == "30 Mar 2025"
    assert day("2026-12-16", weekday=True, year=True) == "Wed 16 Dec 2026"


def test_money_with_and_without_sign():
    assert money(67.5, "GBP") == "£67.50"
    assert money(3.36, "GBP", sign=True) == "+£3.36"
    assert money(-2.1, "EUR", sign=True) == "−€2.10"


def test_currency_impact_compares_with_the_first_days_rate():
    # Oil flat at $80; the pound weakens from 0.75 to 0.825 per dollar.
    impact = currency_impact(_prices([80.0, 80.0], gbp_rate=[0.75, 0.825]), "GBP")
    assert impact["constant"].tolist() == pytest.approx([60.0, 60.0])
    assert impact["actual"].tolist() == pytest.approx([60.0, 66.0])
    assert impact["impact"].tolist() == pytest.approx([0.0, 6.0])


def test_impact_breakdown_adds_up_exactly():
    # Oil rises $80 -> $100 while the pound strengthens from 0.80 to 0.75 per dollar.
    breakdown = impact_breakdown(_prices([80.0, 100.0], gbp_rate=[0.80, 0.75]), "GBP")
    assert breakdown["start"] == pytest.approx(64.0)
    assert breakdown["end"] == pytest.approx(75.0)
    assert breakdown["oil"] == pytest.approx(16.0)  # +$20 at 0.80
    assert breakdown["currency"] == pytest.approx(-5.0)  # $100 x (0.75 - 0.80): the stronger pound saved £5
    assert breakdown["oil"] + breakdown["currency"] == pytest.approx(breakdown["total"])
    assert breakdown["vs_usd"] == pytest.approx(0.80 / 0.75 - 1)  # the pound gained


@pytest.mark.parametrize(
    "usd,gbp_rate,phrase",
    [
        ([80.0, 72.0], [0.80, 0.75], "the stronger pound made the fall in the oil price even better"),
        ([80.0, 72.0], [0.75, 0.80], "the weaker pound took away part of the fall in the oil price"),
        ([80.0, 88.0], [0.80, 0.75], "the stronger pound softened the rise in the oil price"),
        ([80.0, 88.0], [0.75, 0.80], "the weaker pound made the rise in the oil price worse"),
    ],
)
def test_currency_effect_explains_what_the_currency_did_to_the_move(usd, gbp_rate, phrase):
    assert phrase in currency_effect(period_summary(_prices(usd, gbp_rate=gbp_rate)), "GBP")


def test_impact_story_for_a_stronger_pound():
    breakdown = impact_breakdown(_prices([80.0, 100.0], gbp_rate=[0.80, 0.75]), "GBP")
    title, line = impact_story(breakdown, "GBP", pd.Timestamp("2025-01-02"), year=True)
    assert title == "The pound gained on the dollar since 2 Jan 2025: +6.67%"
    assert line == "Per barrel: oil price +£16.00, currency −£5.00 (saved), total +£11.00 (£64.00 → £75.00)."


def test_period_story_dates_carry_the_year_when_asked():
    history = _prices([80.0 + i for i in range(40)], start="2025-12-01")
    summary = period_summary(history)
    title, sentences = period_story(history, history, summary, "USD", year=True)
    assert title.endswith("since 1 Dec 2025")
    assert "2026" in sentences[0]


def test_rolling_volatility_matches_the_latest_volatility():
    rng = np.random.default_rng(1)
    prices = pd.Series(80 * np.exp(np.cumsum(rng.normal(0, 0.02, 60))), index=pd.bdate_range("2026-01-01", periods=60))
    rolling = rolling_volatility(prices)
    assert rolling.iloc[-1] == pytest.approx(volatility(prices))
    assert rolling.iloc[:10].isna().all()  # fewer than 10 returns
    assert rolling.iloc[10:].notna().all()


def test_rebased_starts_at_100():
    out = rebased(_prices([80.0, 88.0]))
    assert out.iloc[0].tolist() == [100.0, 100.0, 100.0]
    assert out.iloc[1, 0] == pytest.approx(110.0)


def test_label_positions_push_close_labels_apart():
    assert label_positions([110.0, 50.0], min_gap=5) == [110.0, 50.0]
    assert label_positions([101.0, 100.0], min_gap=5) == pytest.approx([103.0, 98.0])

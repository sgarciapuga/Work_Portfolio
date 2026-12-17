import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd
import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import brent_prices as bp  # noqa: E402

NY_OFFSET = -18000  # New York in winter (EST), as Yahoo reports it in meta.gmtoffset


def _stamp(day):
    """Yahoo dates a daily bar at midnight New York time."""
    return int(datetime.fromisoformat(f"{day}T05:00:00+00:00").timestamp())


def _payload(bars, symbol="BZ=F", currency="USD"):
    """bars: (day, close) -> Yahoo chart answer."""
    return {
        "chart": {
            "result": [
                {
                    "meta": {"symbol": symbol, "currency": currency, "gmtoffset": NY_OFFSET},
                    "timestamp": [_stamp(day) for day, _ in bars],
                    "indicators": {"quote": [{"close": [close for _, close in bars]}]},
                }
            ],
            "error": None,
        }
    }


# Thursday 17 December 2026, 06:00 UTC = 01:00 in New York: Wednesday's session is finished.
MORNING_UTC = datetime(2026, 12, 17, 6, 0, tzinfo=timezone.utc)


def test_history_starts_on_1_jan_2025_like_the_fx_table():
    assert bp.HISTORY_START_DATE == date(2025, 1, 1)


def test_rows_from_yahoo_dates_bars_in_new_york_and_rounds_to_cents():
    payload = _payload([("2026-12-15", 83.16999816894531), ("2026-12-16", 86.18000030517578)])
    rows = bp.rows_from_yahoo(payload, now_utc=MORNING_UTC)
    assert list(rows["date"]) == [date(2026, 12, 15), date(2026, 12, 16)]
    assert list(rows["price_usd"]) == [83.17, 86.18]


def test_rows_from_yahoo_leaves_out_todays_unfinished_session():
    payload = _payload([("2026-12-16", 86.18), ("2026-12-17", 87.39)])
    rows = bp.rows_from_yahoo(payload, now_utc=MORNING_UTC)
    assert list(rows["date"]) == [date(2026, 12, 16)]


def test_rows_from_yahoo_skips_missing_closes():
    payload = _payload([("2026-12-14", 84.78), ("2026-12-15", None), ("2026-12-16", 86.18)])
    rows = bp.rows_from_yahoo(payload, now_utc=MORNING_UTC)
    assert list(rows["date"]) == [date(2026, 12, 14), date(2026, 12, 16)]


@pytest.mark.parametrize("symbol,currency", [("CL=F", "USD"), ("BZ=F", "GBP")])
def test_rows_from_yahoo_refuses_another_series(symbol, currency):
    with pytest.raises(RuntimeError, match="expected BZ=F in USD"):
        bp.rows_from_yahoo(_payload([("2026-12-16", 86.18)], symbol, currency), now_utc=MORNING_UTC)


def test_rows_from_yahoo_raises_on_an_error_answer():
    payload = {"chart": {"result": None, "error": {"code": "Not Found"}}}
    with pytest.raises(RuntimeError, match="returned an error"):
        bp.rows_from_yahoo(payload, now_utc=MORNING_UTC)


def _prices(rows):
    return bp.normalize_prices(pd.DataFrame(rows, columns=bp.COLUMNS))


def test_check_prices_accepts_a_normal_series():
    bp.check_prices(_prices([("2026-12-15", 83.17), ("2026-12-16", 86.18)]), date(2026, 12, 17))


def test_check_prices_stops_on_a_price_out_of_range():
    with pytest.raises(RuntimeError, match="outside"):
        bp.check_prices(_prices([("2026-12-15", 0.0), ("2026-12-16", 86.18)]), date(2026, 12, 17))


def test_check_prices_stops_when_the_series_is_stale():
    with pytest.raises(RuntimeError, match="stopped updating"):
        bp.check_prices(_prices([("2026-12-01", 86.18)]), date(2026, 12, 17))


def test_check_prices_stops_on_an_empty_answer():
    with pytest.raises(RuntimeError, match="no Brent prices"):
        bp.check_prices(bp._empty_frame(), date(2026, 12, 17))


def test_merge_keeps_stored_history_and_takes_fetched_corrections():
    stored = _prices([("2026-12-14", 84.70), ("2026-12-15", 83.17)])
    fetched = _prices([("2026-12-14", 84.78), ("2026-12-16", 86.18)])
    merged = bp.merge_prices(stored, fetched)
    assert list(merged["date"]) == [date(2026, 12, 14), date(2026, 12, 15), date(2026, 12, 16)]
    assert list(merged["price_usd"]) == [84.78, 83.17, 86.18]


def test_merge_is_idempotent():
    prices = _prices([("2026-12-15", 83.17), ("2026-12-16", 86.18)])
    once = bp.merge_prices(prices, prices)
    twice = bp.merge_prices(once, prices)
    pd.testing.assert_frame_equal(once, twice)
    assert len(twice) == 2


def test_normalize_reads_the_csv_backup_format():
    csv = pd.DataFrame({"Date": ["2026-12-16", "2026-12-16", "bad"], "PRICE_USD": ["86.1", "86.18", "1"]})
    out = bp.normalize_prices(csv)
    assert list(out["date"]) == [date(2026, 12, 16)]
    assert list(out["price_usd"]) == [86.18]


class _Response:
    def __init__(self, status_code, body=None):
        self.status_code = status_code
        self._body = body
        self.text = "" if body is None else str(body)

    def json(self):
        if self._body is None:
            raise ValueError("no JSON")
        return self._body


def _fake_get(monkeypatch, responses):
    calls = []

    def fake_get(url, params, headers, timeout):
        calls.append(params)
        answer = responses.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(bp.requests, "get", fake_get)
    monkeypatch.setattr(bp.time, "sleep", lambda seconds: None)
    return calls


def test_fetch_retries_rate_limits_and_server_errors(monkeypatch):
    body = _payload([("2026-12-16", 86.18)])
    calls = _fake_get(monkeypatch, [_Response(429), _Response(502), _Response(200, body)])
    assert bp.fetch_yahoo(date(2025, 1, 1), date(2026, 12, 17)) == body
    assert len(calls) == 3


def test_fetch_retries_a_dropped_connection(monkeypatch):
    body = _payload([("2026-12-16", 86.18)])
    _fake_get(monkeypatch, [requests.ConnectionError("reset"), _Response(200, body)])
    assert bp.fetch_yahoo(date(2025, 1, 1), date(2026, 12, 17)) == body


def test_fetch_stops_at_once_on_a_client_error(monkeypatch):
    calls = _fake_get(monkeypatch, [_Response(404), _Response(200, {})])
    with pytest.raises(RuntimeError, match="404"):
        bp.fetch_yahoo(date(2025, 1, 1), date(2026, 12, 17))
    assert len(calls) == 1


def test_fetch_gives_up_after_three_attempts(monkeypatch):
    _fake_get(monkeypatch, [_Response(503), _Response(503), _Response(200, None)])
    with pytest.raises(RuntimeError, match="not with JSON"):
        bp.fetch_yahoo(date(2025, 1, 1), date(2026, 12, 17))


def test_fetch_asks_for_the_whole_period_including_the_end_date(monkeypatch):
    calls = _fake_get(monkeypatch, [_Response(200, {})])
    bp.fetch_yahoo(date(2025, 1, 1), date(2026, 12, 17))
    params = calls[0]
    assert datetime.fromtimestamp(params["period1"], timezone.utc).date() == date(2025, 1, 1)
    assert datetime.fromtimestamp(params["period2"], timezone.utc).date() == date(2026, 12, 18)
    assert params["interval"] == "1d"

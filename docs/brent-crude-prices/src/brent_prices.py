"""Daily Brent crude oil prices (front-month future) from Yahoo Finance.

Each run fetches the whole history since HISTORY_START_DATE (about 500 rows,
one request), merges it with the CSV backup, writes the CSV and upserts every
row into the brent_prices table in Neon PostgreSQL. Fetching everything each
time is cheap and means any late correction on Yahoo's side is picked up.

Prices are Yahoo's daily close of BZ=F, the Brent front-month future in USD,
used as published: no adjustment when the series moves to the next contract.
"""

import os
import time
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import requests
from dotenv import load_dotenv
from sqlalchemy import Date, create_engine, text

# Load environment variables from local .env file
load_dotenv()

SYMBOL = "BZ=F"
# Matches the FX history (daily-fx-rates), which the dashboard uses to convert prices.
HISTORY_START_DATE = date(2025, 1, 1)
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/BZ%3DF"
# Yahoo refuses requests without a browser-like User-Agent.
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
# Seconds to wait before the 2nd and 3rd attempts when Yahoo fails for a moment.
API_RETRY_WAITS = (10, 30)
# The latest price should be the last market day. Older than this (a long weekend
# with a holiday is 4 days) means Yahoo stopped updating the series.
STALE_AFTER_DAYS = 6
# A price outside this range is a broken answer, not a market move.
PRICE_RANGE_USD = (5.0, 500.0)
COLUMNS = ["date", "price_usd"]


def _empty_frame():
    return pd.DataFrame(columns=COLUMNS)


def normalize_prices(df):
    """One row per date with a valid price, sorted by date."""
    if df is None or df.empty:
        return _empty_frame()

    working = df.copy()
    working.columns = [str(col).strip().lower() for col in working.columns]
    for col in COLUMNS:
        if col not in working.columns:
            working[col] = pd.NA

    working = working[COLUMNS]
    working["date"] = pd.to_datetime(working["date"], errors="coerce").dt.date
    working["price_usd"] = pd.to_numeric(working["price_usd"], errors="coerce").round(2)
    working = working.dropna(subset=["date", "price_usd"])
    working = working.drop_duplicates(subset=["date"], keep="last")
    return working.sort_values("date").reset_index(drop=True)


def rows_from_yahoo(payload, now_utc=None):
    """Turn Yahoo's chart answer into (date, price_usd) rows.

    Each daily bar is dated in the exchange's time zone (New York). The bar for
    today's date there is left out: the session is not finished, so its close
    is not final yet. The next run stores it.
    """
    chart = payload.get("chart") or {}
    if chart.get("error"):
        raise RuntimeError(f"Yahoo Finance returned an error: {chart['error']}")
    results = chart.get("result") or []
    if not results:
        raise RuntimeError("Yahoo Finance returned no data for Brent.")

    result = results[0]
    meta = result.get("meta", {})
    if meta.get("symbol") != SYMBOL or meta.get("currency") != "USD":
        raise RuntimeError(
            f"Yahoo Finance returned {meta.get('symbol')} in {meta.get('currency')}, expected {SYMBOL} in USD."
        )

    offset = timedelta(seconds=meta.get("gmtoffset", 0))
    now_utc = now_utc or datetime.now(timezone.utc)
    exchange_today = (now_utc + offset).date()

    timestamps = result.get("timestamp") or []
    closes = (result.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
    rows = []
    for stamp, close in zip(timestamps, closes):
        day = (datetime.fromtimestamp(stamp, timezone.utc) + offset).date()
        if close is None or day >= exchange_today:
            continue
        rows.append({"date": day, "price_usd": close})
    return normalize_prices(pd.DataFrame(rows, columns=COLUMNS))


def check_prices(df, today):
    """Stop the run when the fetched prices look wrong, before anything is written."""
    if df.empty:
        raise RuntimeError("Yahoo Finance returned no Brent prices.")
    low, high = PRICE_RANGE_USD
    outside = df[(df["price_usd"] < low) | (df["price_usd"] > high)]
    if not outside.empty:
        first = outside.iloc[0]
        raise RuntimeError(
            f"{len(outside)} Brent price(s) outside {low}-{high} USD, e.g. {first['price_usd']} on {first['date']}."
        )
    latest = max(df["date"])
    if (today - latest).days > STALE_AFTER_DAYS:
        raise RuntimeError(
            f"The latest Brent price from Yahoo Finance is from {latest}, "
            f"more than {STALE_AFTER_DAYS} days ago. The series may have stopped updating."
        )


def merge_prices(df_stored, df_fetched):
    """Stored rows plus fetched rows; a fetched price replaces the stored one for its date."""
    return normalize_prices(pd.concat([df_stored, df_fetched], ignore_index=True))


def fetch_yahoo(start_date, end_date):
    """GET the daily Brent bars from start_date to end_date, retrying temporary failures.

    Temporary: rate limits (429), server errors (5xx), timeouts, dropped
    connections, and a 200 answer whose body is not JSON. Any other failure
    stops the run at once, so the workflow turns red and the Slack alert is
    sent. Nothing is written in that case.
    """
    params = {
        "period1": int(datetime.combine(start_date, datetime.min.time(), timezone.utc).timestamp()),
        "period2": int(datetime.combine(end_date + timedelta(days=1), datetime.min.time(), timezone.utc).timestamp()),
        "interval": "1d",
    }
    for wait in (*API_RETRY_WAITS, None):
        try:
            response = requests.get(YAHOO_URL, params=params, headers=HEADERS, timeout=30)
            if response.status_code == 200:
                try:
                    return response.json()
                except ValueError:
                    error = RuntimeError(
                        f"Yahoo Finance answered 200 but not with JSON: {response.text[:80]!r}"
                    )
            else:
                error = RuntimeError(f"Yahoo Finance request failed with status code {response.status_code}")
                if response.status_code < 500 and response.status_code != 429:
                    raise error
        except (requests.ConnectionError, requests.Timeout) as exc:
            error = exc
        if wait is None:
            raise error
        print(f"{type(error).__name__} from Yahoo Finance; retrying in {wait}s")
        time.sleep(wait)


def upsert_prices(engine, df):
    """Idempotent upsert into brent_prices (unique key on date)."""
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS brent_prices (
                    date DATE NOT NULL,
                    price_usd DOUBLE PRECISION NOT NULL
                )
                """
            )
        )

        # Clean up any legacy duplicates so the unique key can be enforced.
        conn.execute(
            text(
                """
                DELETE FROM brent_prices a
                USING brent_prices b
                WHERE a.ctid < b.ctid
                  AND a.date = b.date
                """
            )
        )

        conn.execute(
            text("CREATE UNIQUE INDEX IF NOT EXISTS brent_prices_date_uidx ON brent_prices (date)")
        )

        conn.execute(
            text(
                """
                CREATE TEMP TABLE brent_prices_staging (
                    date DATE NOT NULL,
                    price_usd DOUBLE PRECISION NOT NULL
                ) ON COMMIT DROP
                """
            )
        )

        df.to_sql("brent_prices_staging", conn, if_exists="append", index=False, dtype={"date": Date()})

        conn.execute(
            text(
                """
                INSERT INTO brent_prices (date, price_usd)
                SELECT date, price_usd
                FROM brent_prices_staging
                ON CONFLICT (date)
                DO UPDATE SET price_usd = EXCLUDED.price_usd
                """
            )
        )


def update_brent_history():
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        raise ValueError("DATABASE_URL missing from environment variables.")
    engine = create_engine(db_url)

    script_dir = os.path.dirname(os.path.abspath(__file__))
    csv_path = os.path.join(script_dir, "..", "data", "brent_prices.csv")
    os.makedirs(os.path.dirname(csv_path), exist_ok=True)

    today = datetime.now(timezone.utc).date()
    print(f"Fetching {SYMBOL} from {HISTORY_START_DATE} to {today}...")
    df_fetched = rows_from_yahoo(fetch_yahoo(HISTORY_START_DATE, today))
    check_prices(df_fetched, today)
    print(f"Yahoo Finance returned {len(df_fetched)} prices, latest {max(df_fetched['date'])}.")

    df_csv = normalize_prices(pd.read_csv(csv_path)) if os.path.exists(csv_path) else _empty_frame()
    df_final = merge_prices(df_csv, df_fetched)
    df_final = df_final[df_final["date"] >= HISTORY_START_DATE]

    df_final.to_csv(csv_path, index=False)
    upsert_prices(engine, df_final)

    print(f"Brent history updated. Sent {len(df_final)} rows to Neon DB and the CSV backup.")
    print(df_final.tail())


if __name__ == "__main__":
    update_brent_history()

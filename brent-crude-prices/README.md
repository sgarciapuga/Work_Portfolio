# Brent Crude Prices

This mini-project stores the daily Brent crude oil price and shows it in a Streamlit dashboard, in USD or converted to GBP or EUR with the rates from the [Daily FX Rates](../daily-fx-rates/README.md) project. The dashboard also models a hedge strategy: what a buyer would have paid with Brent swaps and FX forwards, and what is already hedged for the next 12 months.

## Report

- [View the rendered report](../docs/brent-crude-prices/report.html)
- [Report source](report.qmd)
- [Live dashboard (Streamlit)](https://brent-crude-sergio.streamlit.app)
- Streamlit dashboard: source in [app/streamlit_app.py](app/streamlit_app.py) (see [Streamlit dashboard](#streamlit-dashboard))

The loader lives in [src/brent_prices.py](src/brent_prices.py).

## Purpose

The script gets the Brent front-month future (`BZ=F`) from Yahoo Finance and stores the daily close in both:

- a local CSV backup file
- a Neon PostgreSQL table in the portfolio database

The dashboard joins it with the `fx_rates` table, so Brent can be shown in USD, GBP or EUR without a second price source.

## What it does

Every run fetches the whole history from 1 January 2025 (the same start as the FX table), about 500 rows in one request. It then:

1. Leaves out today's session in New York, as it is not finished and its close is not final. The next run stores it.
2. Checks the prices before writing anything: it stops if Yahoo returns no prices, a price outside 5 to 500 USD, or a latest price more than 6 days old.
3. Merges the prices with the CSV backup (a fetched price replaces the stored one for its date), writes the CSV and upserts every row into the database.

Fetching the full history each time is cheap and means any correction on Yahoo's side is picked up. Re-running the script does not add rows: the table has a unique key on `date`.

If Yahoo fails for a moment (rate limit, server error, timeout), the script retries twice, after 10 and 30 seconds. Any other failure stops the run without writing anything.

## About the prices

- **Source:** Yahoo Finance `BZ=F`, "Brent Crude Oil Last Day Financial Futures" (NYMEX), in USD per barrel. Yahoo's API is free and needs no key, but it is unofficial and could change without notice. The Slack alert on failure covers this.
- **No adjustment:** the prices are used as Yahoo publishes them. When a contract expires, around the end of each month, the series moves to the next contract. On that day the daily change includes the price gap between the two contracts (several percent in 2026). The dashboard and the report explain this in a note. A jump-free (back-adjusted) series would need the prices of expired contracts, which Yahoo does not keep.
- **Market days only:** Brent has no price on weekends and exchange holidays. The FX table has a rate for every day, so every Brent day has a GBP and EUR price.

## Entry point

```bash
pip install -r brent-crude-prices/requirements.txt
python brent-crude-prices/src/brent_prices.py
```

It needs `DATABASE_URL` in the root `.env` (or the environment).

## Outputs

- `brent-crude-prices/data/brent_prices.csv` (columns: `date`, `price_usd`)
- Neon PostgreSQL table `brent_prices` (`date DATE`, `price_usd DOUBLE PRECISION`, unique key on `date`)

## Automation

[.github/workflows/brent_prices_5am.yml](../.github/workflows/brent_prices_5am.yml) runs every day at 05:17 UTC (or by hand). It installs [requirements.txt](requirements.txt), runs the tests, runs the script with the `DATABASE_URL` secret, commits the CSV back to GitHub, uploads it as an artifact, and sends a Slack message if anything fails.

## Streamlit dashboard

Live at [brent-crude-sergio.streamlit.app](https://brent-crude-sergio.streamlit.app) (Streamlit Community Cloud).

[app/streamlit_app.py](app/streamlit_app.py) reads the `brent_prices` and `fx_rates` tables and reloads the data every morning at 08:00 UK time. Without a database it reads the two CSV backups.

Across all tabs:

- **Currency switch:** USD, GBP or EUR. Every card, chart and sentence follows it. The USD view stays in dollars only.
- **Period controls:** quick periods (1M, 3M, YTD, 1Y, 2Y, All; 2 years by default), a date picker and a CSV download.
- **Info icons (ⓘ):** explain a card or chart on hover.

### Prices tab

- **KPI cards:** latest price (vs previous day and since the start of the period), period average, period low and high, and 30-day volatility (annualised).
- **In brief:** a short summary written from the same figures, including the currency effect in GBP or EUR.
- **Two charts side by side:** the price with its 30-day average and period high and low (dates show the year when the period runs over more than one year), and next to it:
  - **in USD:** the 30-day volatility (annualised), with the period average and the peak;
  - **in GBP or EUR: Currency impact vs USD:** the actual price against the price at the exchange rate of the period's first day. The gap is shaded green where the currency saved money and red where it added cost, and the change per barrel is split into oil price and currency.
- **Period summary:** latest, average, high and low for the three currencies, the change since the start and the currency effect.

### Hedge strategy tab

A buyer buys Brent every market day and hedges each month in advance. The model is in [app/hedge.py](app/hedge.py).

- **Hedge:** currency only (FX forwards), oil only (Brent swaps) or oil and currency. In USD only the oil hedge applies.
- **Policy:**
  - **Declining (75/50/25), the default:** three slices of 25% fixed twelve, six and three months before each month; the last 25% is paid at the market.
  - **Same share every month:** 25% to 100%, in equal slices fixed over the 1, 3, 6 or 12 months before.
- **Cost per barrel:** without a hedge, the month's average price. With a hedge, each slice is fixed at the Brent price and the rate of its month-end, and the rest is paid at the month's average.
- **Start of the data:** the hedging starts with the data in January 2025, so the cover builds up (75/50/25: 25% from April 2025, 50% from July 2025, 75% from January 2026). A slice that could not be fixed yet is paid at the market.
- **Past months:** KPI cards (cost with and without the hedge, hedge result, monthly cost range), an "In brief" summary, the cost per barrel each month, the hedge result each month (green saved, red added cost), and a comparison of the hedges with the lowest and highest month and the range.
- **Next 12 months:** the share of each month already hedged, the price and rate fixed by its slices, and what a barrel would cost on average in five scenarios (today's levels, Brent ±20%, the currency 5% weaker or stronger).
- **Simplifications, on purpose:** swaps priced at the front-month Brent price and forwards at the spot rate of the fixing day (no forward curve, no interest-rate points); the volume and dollar amount are known in advance; no costs, credit lines or collateral.

### How hedging works tab

A plain explanation for someone who has never hedged: the two risks (oil price and currency), the two tools (Brent swaps and FX forwards), the two policies with their cover today, the monthly top-up, and how to read the Hedge strategy tab.

The **currency effect** is the part of the move in GBP or EUR that came from the exchange rate: `(1 + change in GBP) / (1 + change in USD) - 1`. It is positive when the pound or euro weakened against the dollar, so oil cost more in that currency.

Run it locally from the repository root:

```bash
pip install -r brent-crude-prices/app/requirements.txt
streamlit run brent-crude-prices/app/streamlit_app.py
```

It is published on Streamlit Community Cloud as a new app from this repository, branch `main`, main file `brent-crude-prices/app/streamlit_app.py`, with `DATABASE_URL` in the app's Secrets. After a push that changes one of the app's modules (`hedge.py`, `story.py`, `brent_metrics.py`), reboot the app (Manage app → ⋮ → Reboot app) so it loads the new code.

## Tests

```bash
python -m pytest -q brent-crude-prices/tests
```

- [tests/test_brent_prices.py](tests/test_brent_prices.py): reading Yahoo's answer (dates in New York time, today's session left out), the price checks, the merge with the CSV and the retries.
- [tests/test_brent_metrics.py](tests/test_brent_metrics.py): the currency conversion, KPIs, currency effect and currency impact, volatility, and the wording of "In brief" and the currency impact.
- [tests/test_hedge.py](tests/test_hedge.py): the two policies and the cover they give, the monthly costs, the three hedges, the cover building up from the start of the data, the comparison, the hedges in place and the scenarios, and the wording of the hedge summaries.

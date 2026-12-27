# S&P 500 Factor Lens

A dashboard of six value, quality and momentum metrics for every S&P 500 stock, with the full calculation behind each number.

**Live site: https://godsfavour1.github.io/sp500-dashboard/**

![S&P 500 Factor Lens showing Apple's metrics](docs/screenshot.png)

Pick a stock and click a metric to see its definition, formula and worked calculation, including the reporting period used. The **12-mo trend** button next to the closing price shows the stock's monthly average price over the last 12 months. A single stock can be linked directly, e.g. [`…/sp500-dashboard/#NVDA`](https://godsfavour1.github.io/sp500-dashboard/#NVDA).

## Metric definitions

| Metric | Formula |
|---|---|
| Earnings yield | net income ÷ market cap |
| FCF yield | (operating cash flow − capital expenditure) ÷ market cap |
| Book-to-market | shareholders' equity ÷ market cap |
| ROE | net income ÷ average shareholders' equity (latest and about a year earlier) |
| Debt-to-equity | total debt ÷ shareholders' equity |
| Momentum (12-1) | price 21 trading days ago ÷ price 252 trading days ago − 1 |

- **Market cap** is the latest official close × shares outstanding.
- **Reporting period:** net income, operating cash flow and capital expenditure always cover the same period. That is the newest four consecutive quarters available for all three, otherwise the latest fiscal year they share. A fiscal year ending more than 380 days before the newest reported net income is not used; the metric is n/a instead. Missing quarters are never filled in or estimated.
- **FCF yield is n/a** for banks, investment banks and brokers, asset managers and custody banks, consumer and mortgage lenders, and insurers (by GICS sub-industry), and for companies with no usable cash flow or capital expenditure figures. These stocks are left out of the FCF ranking, and missing cash flow data doesn't affect the net income period. Payment networks, exchanges, data providers and insurance brokers keep FCF yield.
- **Average equity** uses the balance sheet closest to 365 days before the latest one, within 45 days. If there is none, ROE uses the latest equity only, and the stock's page says so.
- **Negative equity:** book-to-market, ROE and debt-to-equity are n/a when the latest equity is negative. ROE is also n/a when average equity is negative.
- **Prices:** momentum uses prices adjusted for splits and dividends. The price shown, market cap and the monthly chart use actual closing prices.
- **Percentiles** rank each stock against every S&P 500 stock that has the metric.

## Known limitations

- **Unofficial data.** Prices and statements come from Yahoo Finance through `yfinance`, a free, unofficial wrapper. Figures can be missing, late or wrong, and are not checked against company filings.
- **Current index members only.** The list is today's S&P 500 from Wikipedia, so companies that have left the index are not included.
- **Today's figures, not a backtest.** The site shows a snapshot. It doesn't test whether these metrics predict returns.
- **No FCF yield for some financial firms**, as described above. Their debt-to-equity is also hard to compare with other companies.
- **Periods can differ between stocks.** When Yahoo is missing a quarter, a stock's income can be older than its balance sheet, so its earnings yield and ROE combine different dates. The page shows the dates used.
- **Missing debt counts as zero.** If Yahoo has no total debt figure, debt-to-equity shows 0.

## How it works

- `scripts/fetch_data.py` collects constituents (Wikipedia), prices and financial statements (Yahoo Finance via `yfinance`), computes the metrics and writes `docs/data/metrics.json`.
- `docs/` is the website (plain HTML/CSS/JS), served by GitHub Pages.
- `.github/workflows/refresh.yml` runs the tests and then the script every weekday at 22:30 UTC (after the US close), and commits fresh data.

Financial statements are cached in `data/fundamentals.json`. Each stock's statements are refetched every 5–9 days (staggered), and prices are refetched on every run. This keeps the daily job well under Yahoo's rate limits. The cache has a version number: raising `DATA_VERSION` in `scripts/rules.py` forces one full refetch, so figures calculated the old way are never reused. To switch to a paid data source, only `fetch_data.py` needs changing.

## Run locally

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt   # macOS/Linux: .venv/bin/python
.venv/Scripts/python scripts/fetch_data.py                # full run, ~5–15 min
.venv/Scripts/python scripts/fetch_data.py 20             # quick test on 20 stocks
.venv/Scripts/python -m pip install -r requirements-dev.txt    # only needed for the tests
.venv/Scripts/python -m pytest                            # tests, no network needed
python -m http.server 8000 -d docs                        # open http://localhost:8000
```

## Scripts

| Script | What it does |
|---|---|
| `scripts/fetch_data.py` | Collects data and writes `docs/data/metrics.json`. Add a number to test on fewer stocks: `fetch_data.py 20`. |
| `scripts/fetch_with_retry.sh` | Runs `fetch_data.py`, retrying every 10 minutes if Yahoo is rate-limiting (`bash scripts/fetch_with_retry.sh`). |
| `scripts/check_data.py` | Summarises the data file: missing values, negative-equity stocks, spot checks (`check_data.py AAPL MCD`). Counts mismatched periods, prior equity outside the 45-day window and FCF shown for excluded firms; all three should be 0. |
| `scripts/rebuild_cache.py` | Refills `data/fundamentals.json` from `metrics.json` if the cache is lost. Keeps existing entries, and ignores files written by an older calculation. |
| `scripts/rules.py` | Rules shared by the scripts: excluded sub-industries, date windows and the data version. |
| `scripts/serve.sh` | Serves the dashboard at http://localhost:8000 (`bash scripts/serve.sh`). |
| `scripts/screenshot.sh` | Saves desktop and phone screenshots to `screenshots/` and checks the phone layout (server must be running). |

If a stock's price can't be downloaded on a given day, `fetch_data.py` keeps that stock's previous figures and shows a note on its page instead of dropping it.

## Publish on GitHub Pages

1. Create an empty public repo on GitHub called `sp500-dashboard`.
2. From this folder:
   ```bash
   git init -b main
   git add .
   git commit -m "Initial dashboard"
   git remote add origin https://github.com/godsfavour1/sp500-dashboard.git
   git push -u origin main
   ```
3. Repo **Settings → Pages**: Source = *Deploy from a branch*, Branch = `main`, folder = `/docs`. Save.
4. Repo **Settings → Actions → General → Workflow permissions**: choose *Read and write permissions*.
5. **Actions** tab → *Refresh S&P 500 data* → *Run workflow* once to test it.

Your link will be `https://godsfavour1.github.io/sp500-dashboard/`.

# HANDOFF.md

Last updated: 2026-12-26. All work is on `main`.

## Options, crypto, forex and futures (branch `multi-asset-research`, based on `ux-redesign-intelligence`)

Each asset class now records eight levels in `config/capabilities.yaml` (entries `asset_*`), shown on Markets, Asset classes. Live trading is never built. No broker order is sent for any of the four new asset classes.

### PR #3 review fixes, 2026-11-28

| Review item | What changed | Tested by |
| --- | --- | --- |
| 1. Crypto book freshness | A book with no time, an unreadable time, an age over 15 seconds or a time over 2 seconds in the future is refused. New safeguards `assets.crypto.risk.max_book_age_seconds` and `max_clock_skew_seconds` | `tests/test_crypto.py`, and live: the real Alpaca book passed the check through the app's routes |
| 2. Crypto practice persistence | `markets/crypto_ledger.py`: append-only SQLite ledger, one insert per order with the account state after it. Each row names the row before it uniquely, so two writers cannot fork the balance. A repeated client order ID returns the first result. A reused ID for a different order is refused. Fee tier volume counts only the last 30 days | Restart recovery, duplicate, reuse, two-writer and stale-writer tests |
| 3. Options audit | Early assignment: new safeguard `require_cash_for_early_assignment` needs the cash an early assignment would take, and every strategy with a short leg carries a disclosure that dividend dates are not recorded. Dividends: the model is Black-Scholes-Merton with a dividend yield and says it is European. Multi-leg: a net limit is required and all legs fill together or none. Separation: simulated fills record `executable=False`, and the order builder refuses any leg without an executable quote | `tests/test_options.py` |
| 4. Futures data | CFTC rows validated before storage (market code, futures only, Tuesday date, fields present). Settlement uploads need a source and a license confirmation, positive prices, past dates, no conflicting duplicates. Each contract term records a CME check date. Contract sizes cross-checked against the CFTC record (all five match). The simulator trades only confirmed sizes. Calendar and rolls labeled estimates | `tests/test_futures.py` on real CFTC reports, live CFTC check |
| 5. CI | `.github/workflows/ci.yml`: Python tests, frontend type check and build, Playwright on fresh demo data through `scripts/ci_playwright.sh`. Playwright 1.63.0 added as an exact dev dependency. Free tools only | The same steps ran locally: clean `npm ci`, type check, build, 125 browser checks passed |
| 6. Live checks | Six live checks passed on 2026-11-28. Every run prints how many passed tests used live calls, real recorded responses, documented shapes with invented values, or offline logic | See `TEST_RESULTS.md` |

Still not verified against a live service: Alpaca options, Alpaca stocks, OANDA (need your credentials), CME (site did not answer), Kraken (license unconfirmed).

### Stale feed after make live, 2026-12-10

Aditi started `make live` after five days off and saw "Feed STALE" and "Price data job missed its schedule". The catch-up logic itself works (reproduced offline: data through 2026-12-04, three missing sessions, all recorded and the feed OK). What went wrong was around it (D-179, D-180):

| Problem | Fix |
| --- | --- |
| The startup refresh ran FX, macro and global factors before prices | Prices run first |
| The scheduler log printed nothing until every data job had finished | Each job is logged as it starts and ends, with its time |
| The website said "missed its schedule" while the catch-up was running | The feed shows UPDATING with the minutes since it started. STALE says whether make live may not be running, or that a collection stopped part way |
| No job read the news feeds on live data, so Market developments was always empty | New `news` data job at 17:00 UTC and after the US recording |
| Home said "The next decision runs after the close" under make live, which never runs decisions | Home says decisions run only with make trade when the scheduler collects data only |
| Home showed NO DATA while a data job held the price database | Home keeps the last known state and shows CHECKING when it has none |
| FRED answered HTTP 400 on Aditi's first live run and the log gave no reason. One refused series stopped all six | FRED's own message is shown with the key removed, and the other series are still stored. The message then showed the cause: DGS10 has 5,167 vintage dates and FRED allows 2,000 per request. Long histories are now read in windows and joined (D-184), and a window FRED still refuses is split in half (D-185, FRED counted 2,001 in a window of 2,000 listed dates). The key works: the other five series loaded |
| News arrived only twice a day, and a feed's first read showed old items (published 2026-11-18) as new on 2026-12-09 | Feeds are read every 5 minutes all day. Stories are dated and selected by publication time. Models still see a story only from when it was first seen |
| The ownership job held the price database while downloading from SEC, issuer after issuer, so the website read it as busy for minutes | Downloads run with the database closed, writes take milliseconds, and the website waits up to 2 seconds before calling it busy |
| STALE at 16:43 New York on 2026-12-10. The start-up collection ran before the scheduler's clock started, so the 16:20 recording slot passed unseen | The clock starts first and the start-up collection runs as a job. A price check every 15 minutes collects any missing session, so a skipped slot repairs itself (D-188) |

The server secrets template in `deploy/install.sh` now lists the OANDA keys.

Also on 2026-12-10, at Aditi's request: `execution.mode` is `auto_simulation` (D-186), so orders go to the internal simulators without approval, still through the risk service. Crypto stays on with smaller limits (D-187): 0.5% per coin target, at most 1% in one coin, 2% in all crypto, no trade above a 25 basis point spread.

### make status on 2026-12-26, 11:57 New York

| Seen | Cause | Fix (D-199) |
| --- | --- | --- |
| Decisions on Dec 15, 16 and 17 scored 0 stocks | The price history never finished, so no stock had a year of prices | The three fixes below |
| On Dec 14 the history read "long enough", on Dec 26 "too short" | The check said "long enough" whenever another job held the database, which is most of the time while the history download writes. The missed decision check trusted the same answer | A busy database is reported as "not checked". The history job waits for the next check, and Home keeps its last answer |
| History download never completed | One request that Alpaca refuses (HTTP 400, 404 or 422) stopped the whole run, at the same place every 6 hours | The refused batch is split until the one refused symbol is found. Only that symbol is skipped and named in the job's last result. Server and network errors still stop the run, which resumes later |
| Download started over after the Mac was off | Saved chunks are keyed by their dates, and the needed start moved one day each day | The scheduler starts from the first of that month, so chunks saved earlier still count |

Not verified on live Alpaca from here: there are no Alpaca keys in the build environment, and Aditi's data stays on her Mac. Her Mac was off from about Dec 18 to Dec 26, and the D-198 fixes reached it only on Dec 26.

### make status on 2026-12-14, 15:03 New York

| Seen | Cause | Fix (D-198) |
| --- | --- | --- |
| Five crypto trades in 12 hours | Buy above last week's price, sell below it, with no gap. Prices sat at last week's level | Buy above +1%, sell below -1%, keep the holding in between |
| -0.000004 BTC held | A sale walked the bids to slightly more coin than was held | A sale sells at most what is held |
| Next decision shown as Tuesday 16:30 | Taken from the next order window's day | Computed on its own: Monday 16:30 |
| No stock decision recorded, no reason shown | The 15-minute missed decision check overwrote the decision job's record | Each job keeps its last real result, shown by make status, failures included |

### Currencies, company news and the crypto signal, 2026-12-14

| What | Change |
| --- | --- |
| Currency paper trading (D-196) | Six major pairs, checked hourly Sunday 17:00 to Friday 17:00 New York time, in a separate forex practice account priced from OANDA practice. No order goes to OANDA. Waits for two things from Aditi: a free OANDA practice token and account ID (`make keys`), and her decision on the OANDA license (sections 3.1 and 3.2 quoted in `config/licenses.yaml`). Home says which is missing |
| Company news (D-197) | SEC's live 8-K feed: every listed company's earnings, deals and distress filings, minutes after filing |
| Crypto signal | Shown as the past 7-day return in percent. It was a small fraction rounded to 0.00 |

### One account and an activity list, 2026-12-14

Home's account value is now both paper accounts together: the stock simulator and the crypto practice account, 100,000 USD each at the start (D-195). Under it Home lists every trade and every reason for no trade in the last 24 hours: stock fills, crypto fills, blocked or expired orders with the risk reason, each daily stock decision with how many stocks it scored, and each hourly crypto check per pair (for example "past 7 days -2.00%, hold nothing: 0 USD now, 0 USD target. Already there, no trade"). `make status` shows the same from the terminal.

### No stock trades after the first decisions, 2026-12-12

Aditi's Home on Saturday 2026-12-12 showed two crypto buys, one decision run and no stock trades.

| Cause | Fix |
| --- | --- |
| The stock rule scores each stock on its last 253 trading days. The record on her Mac started in late November because the history backfill was a manual command nobody ran, so every decision scored zero stocks | The scheduler fills the last 400 calendar days by itself, a few minutes after start (D-192). A decision that scored nothing reruns once after that, before the next order window. Home says when the record is too short |
| With a one-session record the Composite measurement raised an error and stopped the decision job | Composite failures are reported and no longer stop the decision. Gaps are left out (D-193) |
| Crypto quantities showed 18 decimals | Six decimals |

### No trades on the first auto simulation night, 2026-12-11

Aditi's Home at 23:54 New York on 2026-12-10 showed no decisions and no trades.

| Part | What happened | Fix |
| --- | --- | --- |
| Daily stocks | The 16:30 decision never ran, and nothing made it up until 16:30 the next day | A check every 15 minutes runs a missed decision, as of its own 16:30 data, before the next 09:35 order window (D-189). Orders from it fill at 09:35 |
| Crypto | Working as designed. The rule holds a coin only after a week of rising prices. BTC fell from 52,754 (Dec 3) to about 46,700, ETH from 1,611 to about 1,450. Spreads were 3 to 4 bps, well inside the 25 bps limit | None needed. With prices where they were, both turn positive once the 7-day comparison reaches Dec 4 |
| Home | Crypto holdings live in a separate practice account that Home did not list | Home lists them under Positions (D-190) |
| SPY intraday | Trades only 15:30 to 15:57 New York on trading days | None needed |

### Market state, 2026-12-10

Research only (D-176 to D-178). No signal, limit, weight or order reads it.

| Part | What it does | Tested by |
| --- | --- | --- |
| Model (`analytics/regimes.py`) | Two-state Gaussian hidden Markov model on daily returns, fitted by Baum-Welch on 2,000 days, refit every 63 days with a warm start. Only the forward filter is used, so a day's probability never uses a later day. A fit that does not give two distinct states (5% of days each, 5 days on average, 1.5 times the volatility) is refused and the screen says NOT AVAILABLE | `tests/test_regimes.py`: recovery of two known states, forward filter equal to brute force over every path, no lookahead, valid probabilities, refusal on returns with no regimes, a near-permanent state, short and bad histories |
| Out of sample | Share of days turbulent, number of switches, the next day's return and volatility after each state, and the mixture variance forecast against the 21-day baseline (QLIKE, Diebold-Mariano) | Beats the baseline on simulated regime data, labels about 85% of days correctly |
| Website | Research, Market state: ticker box (SPY by default), today's state, the chance of turbulent today and tomorrow, the two states, a chart of the turbulent probability, and the next-day checks. `GET /api/regimes/{symbol}` | API test, Playwright |

On US market returns since 2010 (Kenneth French daily data, 4,200 days) the model found a calm state (12% annual volatility, about 66 days per spell) and a turbulent one (34%, about 21 days). The day after a turbulent day had 27% volatility against 12% after a calm day. The variance forecast showed no clear difference from the 21-day baseline (t = 0.29). The study needs 752 closes (500 to fit, 250 to score), so on `var/live` it works for tickers with the backfill from 2016. The first fits use fewer than 2,000 days until enough history exists.

### Treasury yield curve and data terms, 2026-12-09

| Part | What it does | Tested by |
| --- | --- | --- |
| Treasury source (`sources/treasury.py`) | Daily par yields for 14 maturities from home.treasury.gov, one CSV per year, back to 1990 on the first run, then the current year in the overnight review. A value is usable from 20:00 New York on its date, two hours after Treasury's usual posting. A changed value is a new vintage usable only from when it was seen | `tests/test_treasury.py` on the real 2025 and 2026 files (recorded), and a live download check that passed |
| Nelson-Siegel fit (`analytics/yield_curve.py`) | Level, slope and curvature each day with lambda 0.0609 (Diebold and Li 2006), the fitted curve, and the 10y minus 3m and 10y minus 2y spreads with days inverted in the past year | Exact recovery of a known curve, fit error under 0.25 points on real curves |
| Website | Research, Yield curve: curve plot, spreads, the three parts now, a month ago and a year ago, and a chart of long minus short. `GET /api/yield-curve`. The demo carries the real 2025 and 2026 files | API test, Playwright |

Data terms read on 2026-12-09 (D-172 to D-174):
- FRED: the terms bar storing FRED content in a database and using it to develop or train software or machine learning, without the St. Louis Fed's written consent. Aditi chose to keep the six stored series as they are. No new FRED series are added.
- Cboe: VIX history may be viewed and downloaded once for personal use, and not stored electronically without Cboe's written consent. VIX is not collected, so the volatility risk premium (implied minus realized volatility) stays NOT AVAILABLE.
- Treasury: no copyright, license or reuse limit stated. Used for the yield curve.

### Volatility forecasts and targeting, group B, 2026-12-09

Aditi approved group B (D-169 to D-171). Research only. The research portfolio still sizes signals with its 63-day trailing estimate, and no order, limit or weight reads any of this.

| Part | What it does | Tested by |
| --- | --- | --- |
| Estimators (`analytics/volatility.py`) | Plain trailing baseline, EWMA (RiskMetrics), GARCH(1,1) by maximum likelihood, HAR on daily range variance, Parkinson, Garman-Klass, Rogers-Satchell and Yang-Zhang. GARCH and HAR refit monthly on the four years before each fit date | `tests/test_volatility.py`: GARCH recovers known parameters, range estimators on simulated intraday paths, overnight gaps, invalid bars kept missing, and no forecast changes when later days change |
| Forecast comparison | Each one-day-ahead forecast scored against the next squared return with QLIKE and squared error (Patton 2011). Diebold-Mariano test against the baseline with Newey-West errors. Spec rule: a level B model must beat level A out of sample | GARCH beats the baseline on GARCH data. Short histories say NOT AVAILABLE |
| Targeting study | The same asset held at 10% volatility with each estimator, against buy and hold. Weight set at each close, capped at 1.0, traded only outside a 0.10 band, after spread and any financing. Cash earns zero | Weight timing, the cap, the band, costs, financing, volatility near target on GARCH data |
| Website | Research, Volatility: ticker box (SPY by default), which forecast works best, scores in advanced mode, and the sizing table. `GET /api/volatility/{symbol}` | API test, Playwright |

The study needs 502 recorded closes (one year to fit, one year to score). The backfill from 2016 gives SPY about 2,700 on `var/live`. The demo history is too short and says so.

### Measurement tools, group A of the QuantGuild review, 2026-12-08

Aditi asked for the measurement group first (D-165 to D-168). Everything here describes results that already happened. No weight, signal or order reads any of it.

| Part | What it does | Tested by |
| --- | --- | --- |
| Performance report (`analytics/performance.py`) | Yearly growth rate (CAGR), loss from swings (volatility drag), largest fall with its dates, longest time below a high, Sortino ratio, one-day historical value at risk and expected shortfall at 95%, skew and kurtosis, and results on calm, normal and turbulent days split by the benchmark's volatility over the 21 days before each day | `tests/test_analytics.py` |
| Deflated Sharpe ratio (`research/overfitting.py`) | Bailey and Lopez de Prado (2012, 2014). The chance a Sharpe ratio beats the best result expected by luck from every trial in the experiment registry. Needs 5 trials that stored `sharpe_annual`, and academic reproductions now store it | Best of 200 noise strategies fails, a real edge passes, formula checks |
| Probability of backtest overfitting | CSCV with 16 blocks (12,870 splits). Shows NOT AVAILABLE until a parameter search stores the daily returns of each variant | Noise gives about 0.5, a real edge gives a low value |
| Alpha and beta (`analytics/attribution.py`) | Regression of the paper record on SPY with Newey-West errors. Home shows market exposure, and More measures shows alpha with its t-statistic | Recovers a known beta, API test |
| Factor attribution | Fama-French five factors and momentum from the Kenneth French library (`sources/french.py`), refreshed weekly by the overnight review. Reporting only, kept out of the point-in-time store | Fixture in the documented shape, one live download check |
| Website | Home, Performance: five measure tiles and a More measures section. Backtests: a Risk and luck checks table per signal | API tests, Playwright |

The French library data currently runs to 2026-09-30, about two months behind. Factor attribution works on backtests now and on the paper record once it is older than the lag.

### Continuous trading, 2026-12-06

Aditi chose continuous trading during market hours and after (SPEC Amendment 3, D-158 to D-163). `candleisgreen/intraday/` runs a tick every minute under `make trade`:

| Part | What it does | Tested by |
| --- | --- | --- |
| Sessions (`sessions.py`) | Pre-market from 04:00, regular, after-hours until 4 hours after the close, closed. Early closes included | `tests/test_continuous.py` |
| Intraday momentum (`strategies.py`) | SPY, long only, 4% of the account. Signal: previous close to 10:00. Entry 30 minutes before the close, exit 3 minutes before. Signal prices from consolidated minute bars 15 minutes late, orders on IEX quotes | Rule tests, and a full offline day through the real risk service and simulator |
| Crypto trend | BTC/USD and ETH/USD, 1.5% of the crypto practice account each while the past week is up, checked hourly all week, never short, sales sized at the bid so nothing is oversold | Documented-shape tests with invented books |
| Approvals | Manual mode: every entry and rebalance waits on Orders, Continuous trading, and expires after 15 minutes. Approving an entry approves its exit the same day. Auto mode approves at once | Manual, expiry and audit-actor tests |
| Safety | Stock orders through the risk service, crypto through the practice checks. Daily and intraday jobs never run each other's proposals. Pattern day trader rule before each entry. Tier 0, so simulator only | Same file |
| History test (`backtest.py`) | `python -m candleisgreen.intraday backtest --workdir var/live` tests the momentum rule on free minute bars since 2016 after 2 bps per round trip. Result on Orders | Exact-number test and an offline run. Not yet run on real data (needs your keys) |
| Website | Orders shows the session phase, both strategies with their rule and source, the approval queue, recent orders and checks, and the history test. Home flags waiting proposals | API test, Playwright |

Not built yet: US extended-hours stock trading (next), forex (needs an OANDA practice token). The server install still runs data jobs only.

### Trading jobs to the data-job standard, 2026-12-05

| Change | Test |
| --- | --- |
| Execution and the pre-open check copy what they read (`data/snapshot.py`: instrument, issuer, cluster and completeness tables, plus close and volume for held and proposed names) into memory in one short read, then close the file. The price database stays free during quotes, the risk service, the broker and SEC checks. Superseded rows are left out of the copy | `tests/test_trading_jobs.py`: another process can write while execution fetches quotes. The copy reads the same as the file |
| The decision first runs catch-up, so a session missing from the record is recorded before deciding. It fetches the risk limits before opening the database and holds it only for computing, waiting for a busy file like every other job | Same file |
| One mode. `execution.mode` in `config/default.yaml` is the only setting, now `manual_simulation` (every order needs your approval). The website's `--mode` flag is gone from the code, Makefile, scripts and service file. The scheduler records its mode at start and in every job heartbeat. The website shows "Scheduler mode differs" when they disagree, and says when the settings changed after the scheduler started | Same file |
| The US recording runs at 16:20 New York time (`sources.recorder.run_time_local`) all year. Before, it was fixed at 21:20 UTC, which is 17:20 New York time in summer, after the 16:30 decision | Same file, a July and a December day |
| Read-only paper account check: `python -m candleisgreen.broker.paper_check --workdir var/live`. It reads the account, positions, open orders and clock on the paper host and nothing else. The wrapper it uses has only GET and only those four paths. It flags an account number that does not start with PA, a blocked account, and positions that differ from the journal | Documented-shape tests here, plus `test_alpaca_paper_account_read_only` in `tests/test_live_sources.py`, which needs your paper keys |

Not yet run: the paper account check against your real account, because the keys are only on your computer. Run it with the commands under "Commands" below.

### History backfill from 2016, 2026-12-05

`jobs backfill --workdir var/live` fills daily bars and corporate actions from 2016-01-04 (`sources.alpaca.history_start`, the start of Alpaca's free history) up to the day before the first forward-recorded session. It is labeled SURVIVORSHIP-BIASED: it is built from today's asset list, so many companies that failed are missing. Backfilled days get completeness records with no asset-list snapshot, and Composite results on them cannot pass an evidence gate. The run goes in chunks of `backfill_symbols_per_chunk` (200) symbols per calendar year, fetches with the database closed, writes each chunk in one short open and records it, so an interrupted run resumes. Only exchanges in the consolidated feed are requested. `jobs coverage` shows the backfilled and forward ranges separately.

Tested: `tests/test_backfill.py` (4): range and labels, resume after interruption ends with identical data, never earlier than the free history, request pacing. Not yet run on the real market: it takes several hours at the plan's 200 requests per minute.

### Always-on deployment, 2026-12-05

`deploy/` runs the system without the Mac: `deploy/install.sh` (Ubuntu 24.04) installs the risk service, the API with the website (127.0.0.1 only, reached by SSH tunnel), the data-only scheduler and a daily backup as systemd services that start on boot and restart on failure. Secrets go in `/etc/candleisgreen/candleisgreen.env` (root only). `deploy/README.md` compares hosts: a small computer at home (recommended), the Google Cloud e2-micro free tier (works, small, check the first bill for an external IPv4 charge), and Oracle Always Free (not recommended: it reclaims machines idle under 20% CPU, network and memory for 7 days). `jobs backup` makes consistent copies while the system runs and keeps the newest 7.

Tested: `tests/test_deploy.py` (7): backups are complete, restorable, rotate, wait for a running writer and never count a partial copy. The rendered services pass `systemd-analyze verify`, run only data jobs, keep the website on 127.0.0.1 and read secrets from outside the repository. Not tested: a real install on a fresh machine, which needs one.

### Database lock while make live runs, 2026-12-05

`jobs coverage` failed on Aditi's computer with "Could not set lock on file pit.duckdb ... PID 12975". DuckDB lets one process write a database file, and while it writes no other process can open it, not even to read. Jobs opened the database at the start and held it through minutes of network fetching, so the coverage command, the website's reads, and even a scheduled write could fail if they met.

| Change | Test |
| --- | --- |
| Recording fetches a whole session with the database closed (`recorder.fetch_session`), then opens it only to write (`write_session`). Repair, FRED, trials and SEC work the same way. SEC and insider filings open the database once per company | `tests/test_db_locking.py`: another process can write during the fetch (it could not before) |
| Every job and command waits up to `sources.recorder.db_lock_wait_seconds` (300, provisional) for a busy database, then stops with a message naming the holding process | Same file, with a real second process holding the lock |
| `jobs coverage` opens read-only, prints a plain table, and when the database stays busy prints "Not run." with the reason and exits with code 2, never a traceback | Same file |
| Insider filings are checked for at most `sources.sec.max_issuers_per_run` issuers per run, least recently checked first. Before, the job would have walked every issuer the SEC job added | `tests/test_phase6.py` week run |
| A session that fails to fetch writes nothing. Sessions before it stay recorded and a rerun completes the rest | `tests/test_stock_collection.py` |

### Four data blockers from the 2026-12-01 review

| Blocker | What changed | Tests |
| --- | --- | --- |
| Early-close timestamps | Bars, the collectable-session check and the free-data delay use the calendar's early close (13:00 ET on 2026-11-27, 2026-12-24, 2027-11-26). Rows already stored at 16:00 on an early-close day get a corrected copy and a supersede record: the wrong row stays for audit, every read skips it, and the corrected row keeps its recorded usable-from time. Runs automatically before every recording job, or alone with `jobs fix-early-closes` | `tests/test_early_close.py` (6) |
| Missing bars | Each missing symbol gets a reason: outside the consolidated feed (for example OTC), not tradable, new listing, no trading in the last 10 sessions, or unexplained. Sessions are complete, reconciled or incomplete. Recording jobs re-request only unexplained symbols for the 10 latest incomplete sessions, at most 3 times. Bars found late count from the repair time. `jobs coverage` reports, `jobs repair` repairs now, `/api/coverage` and Home's system health show it | `tests/test_coverage.py` (5) |
| Live startup and freshness | `make live` starts the risk service, the API and a data-only scheduler on `var/live`, runs the data jobs once at start, refuses busy ports, names missing keys, and stops all on Ctrl+C. The data-only scheduler never runs the decide, execute or expire jobs. The top bar names the data directory. Feed freshness is judged on recorded sessions (since `e3799a1`) | `tests/test_data_refresh.py` (12), and the script was run here against a scratch directory |
| SEC and FRED | `data/validation.py` checks publication times. A new `sec_fundamentals` data job fetches company financials for recorded US-listed issuers, 100 per run, never-fetched first, and validates what it stored. FRED vintages are validated the same way | `tests/test_validation.py` (3), and live: SEC passed here for AAPL, MSFT and NVDA with zero problems. FRED needs your key |

Still to do, as the review recommends, once these run cleanly on your computer: historical backfill with survivorship labels (backfilled ranges are already stored as `backfill` and backtests on them are labeled), then prospective paper evaluation.

On your computer, after `git pull`:

```
make live
.venv/bin/python -m candleisgreen.jobs coverage --workdir var/live
```

### Empty Global page on a real workdir, 2026-12-01

On Aditi's computer every Global section was empty because none of the data jobs had run. They run only on schedule under `scheduler serve`, which was never started, and there was no way to run one on demand. Two display faults made it look worse: the "Daily price recording" row ignored `jobs catch-up`, which writes a different heartbeat file, and "Feed" went STALE 26 hours after the last run, weekends included.

| Change | Test |
| --- | --- |
| `python -m candleisgreen.scheduler refresh --workdir var/live [--jobs fx,macro,...]` runs the read-only data jobs now: fx, macro, global_factors, record, trials, ownership. It refuses decide, execute and expire | `tests/test_data_refresh.py` |
| A job that cannot run (no FRED key, no JKP files) is recorded as `not_available` with its reason, never as ok. The Global schedule shows the reason | Same file |
| The price recording row reads the newer of the scheduler heartbeat and the `catch-up` heartbeat | Same file |
| Feed status is OK when the latest session the free data allows is recorded, STALE otherwise with the reason. A weekend no longer turns it STALE. If the database is busy the heartbeat age decides, as before | Same file |

What fills each Global section, on your computer:

| Section | Needs | Command |
| --- | --- | --- |
| Exchange rates | Nothing. FRED's public files. Checked from the build environment: rates through 2026-11-23 | `refresh --jobs fx` |
| Economic data | A free FRED API key in `FRED_API_KEY` (fred.stlouisfed.org, My Account, API Keys) | `refresh --jobs macro` |
| Momentum in other countries | JKP Global Factor Data files you download yourself into `var/live/jkp/`. Research only, non-commercial license | `refresh --jobs global_factors` |
| Daily price recording | Your Alpaca keys | `refresh --jobs record`, or `jobs catch-up` |
| The whole schedule, every day | Leave `.venv/bin/python -m candleisgreen.scheduler serve --workdir var/live` running | |

### First real stock collection: HTTP 414 fix, 2026-11-28

Aditi's first `jobs catch-up` with real Alpaca keys failed with HTTP 414. `corporate_actions()` put every symbol of the universe into one URL (the old code builds a 54,200-character URL for 6,000 symbols). Daily bars were batched, corporate actions were not.

| Item | Fix | Test |
| --- | --- | --- |
| URL length | `symbol_batches()` in `sources/alpaca.py` splits symbols by the real URL-encoded length (new provisional settings `sources.alpaca.max_url_length` 4000 and `page_token_reserve` 512) and by `symbols_per_request`. Used by both daily bars and corporate actions. Each batch is paged to its end. A symbol that cannot fit alone raises instead of being dropped. `HttpTransport` refuses any URL over the limit before sending | `tests/test_stock_collection.py`: 6,000 random symbols including long and dotted ones, three pages per batch, a 300-character page token |
| Duplicates | Actions are kept once per kind and Alpaca ID, or per identical record when there is no ID, so a merger returned by two batches is stored once | Same file: overlapping mergers and name changes |
| Weekend and holiday session | `last_collectable_session()` walks back to the latest trading day whose close plus delay has passed. Saturday, Sunday and Monday before the close give Friday. Thanksgiving gives the day before | Nine calendar cases, and `record` run on a Saturday collects Friday |
| Safe rerun | Already true and now tested: bars and actions ignore repeats, and a session is marked complete only after bars and actions both succeed. A failed run writes a `failed` heartbeat with the error and keeps what it stored | A run that fails on corporate actions, then a rerun that completes it with no duplicate bars |
| Live check | `test_alpaca_stock_collection_path_end_to_end` runs one real session (asset snapshot, bars and corporate actions for the whole universe), measures every URL, checks the completeness record, and reruns to confirm nothing is added | Needs your keys. Not run in the build environment |

To finish the collection that failed on your computer, pull this branch and run the same command again. `var/live/pit.duckdb` keeps what the failed run stored. Nothing is deleted:

```
git pull
.venv/bin/python -m candleisgreen.jobs catch-up --workdir var/live
CANDLE_LIVE=1 .venv/bin/python -m pytest tests/test_live_sources.py -rA
```

### PR #3 review, second round, 2026-11-28

| Finding | Fix | Regression tests (fail on the old code, pass now) |
| --- | --- | --- |
| A retried crypto order fetched a fresh order book before checking its client order ID, so a retry during a data outage returned HTTP 503 instead of the recorded result | `CryptoPractice.lookup` answers from the ledger with no market data. The API route calls it first. An identical retry returns the first result. A reused ID with different parameters is still refused (409) | `test_a_retry_returns_the_recorded_result_while_market_data_is_down` |
| When a holding had no fresh price the ledger valued the account at cash alone, and exposure counted that holding as zero | No fallback. A purchase is refused when any holding lacks a fresh price or the account value is unknown. Exposure sums only priced holdings and is never used with a missing one. A sale needs only its own fresh book, since it lowers exposure. Rounding residue below 1e-12 is removed from holdings after a sale | `test_a_purchase_fails_closed_when_a_holding_has_no_fresh_price`, `test_unpriced_holdings_are_never_counted_as_zero_exposure`, `test_the_ledger_no_longer_falls_back_to_cash_when_a_holding_is_unpriced`. Guard against over-blocking: `test_a_sale_of_a_priced_holding_still_works_while_another_is_unpriced` |

Executed after these fixes: full suite 417 passed and 8 skipped (live checks). Live checks at 2026-11-28 19:29 UTC: 6 passed, 2 skipped for credentials. Browser checks: 125 passed through `scripts/ci_playwright.sh`. GitHub Actions runs on the push.

### Where each asset class stands

| Level | Options | Crypto | Forex | Futures |
| --- | --- | --- | --- | --- |
| Free source exists | Yes, Alpaca indicative feed | Yes, Alpaca. Kraken as comparison | Yes, OANDA practice, FRED | Partly. CFTC positioning yes, CME terms unread |
| Adapter built | Yes | Yes. Kraken blocked by license | Yes, read only, no order methods | Partly. CFTC yes, CME no |
| History checked live | Waiting for Alpaca keys | Yes, 2026-11-28, BTC/USD from 2021-01-01 | Waiting for OANDA token | Partly. CFTC checked 2026-11-28. No prices |
| Current prices checked live | Waiting for Alpaca keys | Yes, 2026-11-28, order book | Waiting for OANDA token | No free source |
| Research | Partly. Payoff calculator and model work, chain needs keys | Yes | Partly. FRED rates now, spreads need OANDA | Partly. Positioning, contract calendar, rolls, continuous series on uploads |
| Simulation | Yes | Yes | Waiting. Built, runs on OANDA prices | Partly. Daily simulator on uploads, margins entered by hand |
| Broker paper trading | Waiting. Order builder done, nothing sends it | No. Needs keys and a read-only check first | No | No. Alpaca lists futures as coming soon |
| Live trading | No | No | No | No |

### Completed and tested

- Options (`candleisgreen/markets/options.py`, `options_sim.py`, `sources/alpaca_options.py`): OCC symbols, exact payoff profiles with break-evens, labeled Black-Scholes values, expiry exercise and assignment on Alpaca's rule, risk checks, a simulator labeled indicative, a read-only client that refuses OPRA, an order builder in Alpaca's documented shape. `tests/test_options.py` (12).
- Crypto (`markets/crypto.py`, `sources/alpaca_crypto.py`, `sources/kraken.py`): fees from Alpaca's published tiers, order book spread and depth, risk checks with no shorts and no margin, a simulator that walks the book. `tests/test_crypto.py` (10).
- Forex (`markets/forex.py`, `sources/oanda.py`): practice host only, daily candles ending 17:00 New York across daylight saving, spreads from bid and ask, size and leverage checks, a simulator. `tests/test_forex.py` (7).
- Futures (`markets/futures.py`, `sources/cftc.py`, `config/futures_contracts.yaml`): last trading and first notice rules, rolls, three continuous series methods, a daily simulator with margin calls, CFTC positioning with conservative usable times. `tests/test_futures.py` (9), on real CFTC reports.
- Shared: `markets/store.py` (point-in-time store, separate from stocks), `sources/public_http.py` (read-only, host allowlist), `markets/service.py` (recording jobs), `api/assets.py` (routes), registry and API tests in `tests/test_asset_levels.py` (6).
- Live checks in `tests/test_live_sources.py`, skipped unless `CANDLE_LIVE=1`. Crypto and CFTC passed on 2026-11-28. Options and OANDA wait for credentials.

`make ci`: 470 passed, 11 skipped (the live checks). Playwright: 125 checks passed, including Focus-mode guards on every asset class view.

### Waiting on you

1. Alpaca paper keys (`APCA_API_KEY_ID`, `APCA_API_SECRET_KEY`): turns on the options chain and the options and stock live checks. Then run `CANDLE_LIVE=1 .venv/bin/python -m pytest tests/test_live_sources.py -v`.
2. OANDA: open a free fxTrade Practice account, create a token, set `OANDA_PRACTICE_TOKEN` and `OANDA_PRACTICE_ACCOUNT_ID`. Read the API license shown when you create the token. If it allows personal research, set `oanda_practice` research to `permitted` in `config/licenses.yaml`.
3. Kraken (optional): read sections 8 and 9 of kraken.com/legal/global-terms. Only if they allow this use, set `kraken_public` research to `permitted`.
4. CME: open the five contract specification pages linked in `config/futures_contracts.yaml`, compare each term, and put the date in that term's `checked_against_cme` entry. Calendar results stop being labeled estimates once months and both date rules are checked.
5. GitHub Actions: the workflow runs on free minutes. If the repository is private and the free minutes run out, runs pause until the next month. Nothing is charged unless you add a payment method.

### Commands

```
.venv/bin/python -m candleisgreen.markets.service crypto --workdir var/live
.venv/bin/python -m candleisgreen.markets.service cot --workdir var/live
```

Both need only an internet connection. The app's Record latest and Read latest reports buttons do the same.

Price history from 2016 (several hours, safe to stop and rerun):

```
.venv/bin/python -m candleisgreen.jobs backfill --workdir var/live
```

Continuous trading (data jobs plus the trading jobs, every minute while it runs):

```
make trade
```

What the paper accounts hold, the last stock decisions, trades waiting for the order window, crypto practice trades and the next window, in plain words. Reads only, safe while make trade runs:

```
make status
```

Stop every CandleIsGreen process, including a copy left running after a Terminal window was closed. `make trade` and `make live` also do this by themselves before they start (D-191):

```
make stop
```

History test of the intraday momentum rule (needs the paper keys, a few minutes):

```
.venv/bin/python -m candleisgreen.intraday backtest --workdir var/live
```

Save your keys once, outside the repository, so updates never remove them. It asks for each key with hidden typing, writes `~/.config/candleisgreen/keys.env` readable only by you, and offers to load it in every new terminal. `make live` loads it by itself:

```
scripts/keys.sh
```

To see which keys are saved and which are loaded in the current terminal (prints SET or NOT SET, never the values, works the same in zsh and bash):

```
scripts/keys.sh --check
```

Read-only paper account check (needs the paper keys in the environment, sends no order):

```
.venv/bin/python -m candleisgreen.broker.paper_check --workdir var/live
CANDLE_LIVE=1 .venv/bin/python -m pytest tests/test_live_sources.py -rA -k paper_account
```

### Known flaws

- Forex and options simulators have no screen for placing practice orders yet. Their code is tested directly.
- The holiday list covers 2026 and 2027 only, so futures dates after 2027 are refused.
- Exchange holidays use the NYSE list. CME holidays mostly match it but are not checked.

### Next steps

1. With keys: run the live checks, then build Alpaca paper crypto orders through the independent risk service, with the crypto checks added there.
2. With an OANDA token: record candles, fit the spread model, run the forex simulator on real bid and ask.
3. Keep options broker orders off until Aditi decides how indicative quotes relate to the execution-grade quote rule.

## UX redesign and financial intelligence upgrade (branch `ux-redesign-intelligence`)

### Completed and tested

| Priority | What is built | Tested by |
| --- | --- | --- |
| 1. Information architecture | Six destinations (Home, Discover, Markets, Intelligence, Portfolio, Learn), Research workspace and Settings below a divider, contextual tabs, Focus (default) and Advanced modes, back and forward through the URL hash. Every earlier screen and command still works | Playwright: navigation through every destination and tab, command bar |
| 2. Themes | Light and Dark from one token set (type, surfaces, borders, text, accent, gain and loss, warning, charts, hover). Light has no gradients or translucency. Charts redraw on a switch. Choice saved in the browser | Playwright: light background value, charts drawn in both themes, 14 principal screenshots in both themes |
| 3. Market intelligence | Story cards with source summary or an explicit "excerpt only repeats the headline", source and timestamps per item, companies and industries, why it may matter, labeled hypotheses, measured price reaction, portfolio relevance. Documented relevance score, MATERIAL or ROUTINE, relevance or recency sort, headline search, category, industry, watchlist and saved filters, read and save marks. Templated headlines about different events no longer merge | `tests/test_news_insight.py` (9), Playwright news checks |
| 4. Home | Demo or live data banner, account value, profit and loss, invested capital, account and market status, performance chart with ranges and an empty state, Needs Attention, material developments, top opportunities, watchlist, positions, folded System Health. Kill switch in the top bar | `/api/home` in tests, Playwright Home checks |
| 5. Opportunities | Compact table with signal strength, one month and one year change, and in Advanced volatility, trading volume and tier. Ticker or row opens an evidence drawer: conclusion, horizon, model reasoning, supporting and opposing signals, risk checks and uncertainty, news and catalysts, provenance, links to Reasoning, Research and the company page. Keyboard: focus in, Tab trapped, Escape closes, focus returns | Playwright drawer checks by keyboard |
| 6. Company pages | Markets, Company tab. SEC profile, financials from XBRL with filing links, period and age in days, price to earnings only with sourced inputs, measured risks, recorded catalysts, news, candles with volume, trade or abstain reason | `tests/test_company.py` (3), Playwright company checks |
| 7. Asset classes | Markets, Asset classes tab. Stocks and ETFs, options, futures, forex, crypto from `config/asset_classes.yaml` and the capability registry | `tests/test_asset_classes.py` (2), Playwright |
| 8. Ownership intelligence | Form 4 insider transactions (transaction and disclosure dates apart, 10b5-1 flag, codes explained), 13F holdings (summed per security, quarter end and filing apart, limits stated), Schedule 13D and 13G filing dates. Research only. Overnight refresh when `SEC_USER_AGENT` is set. Intelligence, Insiders and institutions tab | `tests/test_ownership.py` (3) on real SEC filings, Playwright |

Also: candlestick charts with volume and ranges everywhere prices are shown (`/api/bars`), the Home crash on blocked orders fixed earlier, and demo candles that open at the prior close.

Plain language pass (D-127 to D-129): every screen, the Research workspace tabs and the evidence drawer show plain names instead of code names (for example "Momentum, 12-month winners against losers" for `xs_momentum_12_1`, "Largest position, share of account" for `max_position_pct_equity`). Reasons from the backend are rewritten in `ui/src/labels.ts`. IDs, hashes, versions and config paths moved into Advanced mode's "Technical details". The API is unchanged.

`make ci`: 357 passed. Frontend production build passes. Playwright: 114 checks passed, including a guard that Focus mode shows no code names, config paths, record IDs or hashes.

### Unavailable, with the reason shown in the app

| Capability | Why |
| --- | --- |
| Options, futures, crypto and forex trading | Options: only an indicative free feed, which fails the execution-grade quote rule. Futures: not offered by Alpaca, other sources charge. Crypto: free data exists, not built. Forex: Alpaca offers no currency trading |
| Option Greeks, futures quotes | No data source. Nothing is computed |
| Congressional disclosures | Not built. Disclosure up to 45 days late, many scanned reports, source terms unchecked |
| Government procurement, regulatory actions beyond News | Not built. USAspending.gov and the Federal Register need their terms and formats checked |
| Political sector exposure | Not built. Needs classified companies and a pre-registered event study |
| Revenue model, 10-K business description and risk factors | Not parsed. The page uses the SEC industry code description and says so |
| Price to book, price to sales | Shares outstanding are not collected |
| Earnings calendar | No free source |
| CUSIP to ticker mapping for 13F holdings | No free CUSIP map |
| Holder and stake inside 13D and 13G filings | Not parsed yet |

### Next steps

1. Run against live data once keys exist (Alpaca paper keys, `SEC_USER_AGENT`, `FRED_API_KEY`) and compare response shapes.
2. Collect shares outstanding (XBRL `dei:EntityCommonStockSharesOutstanding`) so price to book and price to sales can be shown.
3. Pre-register a test of open-market insider purchases (code P, not 10b5-1) before anything is built on them.

## Timeline note

The overnight run stopped at about 01:35 ET when the usage limit was reached, so no checkpoint was written at 02:40 ET. Everything up to Phase 0 had been committed and pushed by then. Work resumed at 09:21 ET and the Composite was finished and committed after that.

## Done

1. **Review pass.** `REVIEW.md`: errors (E1 to E30), outdated facts, disagreements, open questions, each with a verification status.
2. **Spec v3.1.** `SPEC.md` has every technical fix from the review applied, with a change log at the end. Hard risk limits were not changed. Decisions that need Aditi are in `QUESTIONS.md`, each with the default now in use.
3. **Documents.** `ARCHITECTURE.md`, `DATA_DICTIONARY.md`, `RISK_POLICY.md`, `MODEL_REGISTRY.md`, `DECISIONS.md`, `TEST_RESULTS.md`, `README.md`.
4. **Phase 0.** Both acceptance tests pass: one offline event flows end to end with immutable IDs, and a planted lookahead leak is caught.
5. **Composite module.** `candleisgreen/composite/` covers all of spec section C: research portfolios and the cost model (C.3), standardization (C.2), edge estimation (C.4), eligibility with the Tier 3 and Tier 4 gates (C.5), weights (C.6), score, α and calibration (C.7), factor model and optimizer (C.8), and the daily run record (C.10). `risk.engine.evaluate_portfolio` gives the independent book check. Every C.12 test passes on synthetic inputs.

6. **Spec v3.2.** Aditi's decisions on Q1 to Q15 are consolidated into `SPEC.md`, each in the decisions register with assumptions, implementation, validation test and failure behavior. Every config value is classified by basis in `config/parameters.yaml`. The code for the decisions that touch existing modules is built: limit orders, execution-grade quotes, the execution window, pending orders, license tags, record types, the UNKNOWN sector bucket, deterioration monitoring, the promotion check and academic evidence with an implementation gap.

7. **Phase 1, US paper vertical slice.** Acceptance test passed. Survivorship-aware recorder against an offline synthetic Alpaca market, split and dividend adjustment, decision-time universe, the Level A trend baseline (Tier 1, simulator only), an audited journal, the risk service as its own process owning the kill switch, the decision and next-session executor with limit orders, scheduled jobs with heartbeat and fallback, the workstation API, and the Overview and Execution screens in React. Screens verified with Playwright.

8. **Phase 2, broker paper and filings.** Acceptance test passed. Alpaca paper adapter with duplicate safety and reconciliation that fails closed, SEC filings and XBRL facts timestamped at acceptance with restatements as vintages, Fama-French 12 classifications with mapping version and date, the earnings scorecard with no beat or miss, slippage by window, and the Earnings screen.

9. **Phase 3, research engine and the first Composite.** Acceptance test passed. Experiment registry with frozen pre-registered plans, trial counts and a failure archive, claim cards and an evidence graph, reproduction and replication on real Open Source Asset Pricing returns (momentum passes, betting against beta fails as expected), cross-sectional momentum and short-term reversal baselines, Composite v0 through every step with each signal's evidence chain, and the Research and Composite screens.

10. **Phase 4, news and teaching.** Acceptance test passed. Lawful RSS from official feeds with safe parsing and story clustering, the News, Reasoning and Learn screens, predict-first with Brier scoring and calibration, and an as-known-then replay that cannot see later news, prices or corrections.

11. **Phase 5, Hypothesis Factory and model levels B and C.** Acceptance test passed. Daily factory with duplicate, novelty and data checks and a digest, decision rules by study type, re-evaluation cases, Aditi-only promotion above Tier 4, drift monitoring, practitioner scoring, and ridge and boosted-tree models compared out of sample.
12. **Phase 6, global research.** Acceptance test passed. Instrument taxonomy with a risk check that blocks non-US instruments, a market rule table from official sources, the NYSE calendar, FRED FX with the local and FX split, JKP momentum evidence by market, follow-the-sun scheduling on APScheduler, and the Global screen.

13. **Safety extras.** Hard-limit changes through the risk service (tighten now, loosen after 24 hours with Aditi's confirmation) and a pre-open check that only cancels risky buys.
14. **All fifteen screens.** Opportunities, Markets, Experts, Backtests, Audit and Rules, and Settings join the earlier nine. Command bar with coded commands and plain phrases, Guide mode with plain labels and hover definitions, Explain this screen, and a first-run tour.
15. **Correlation clusters.** Monthly residual-return clustering with a stability test, sector fallback when unstable, and the executor counting exposure per cluster.
16. **Research Capture Inbox.** On the Research screen. Stores a hash, the time and a short summary, extracts testable claims and forecasts into claim cards for the nightly research loop, and asks for the passage when a link or file cannot be read.
17. **Macro vintages.** FRED API `series/observations` over the full real-time period, every revision stored as a vintage, usable from 17:00 New York time on its release date, shown on the Global screen. NOT AVAILABLE without a key.
18. **Clinical trials.** Forward snapshots from the ClinicalTrials.gov API v2 for names with biotech SIC codes, linked only on an exact lead-sponsor match to the SEC entity name. Changes between snapshots become trial events. Shown on Markets. Trial data is research only by license.
19. **Teaching tools.** Market autopsy for each simulated fill, a counterfactual that runs the real trend model and risk limit and is labeled HYPOTHETICAL, spaced review with wrong predictions first and replay outcomes kept hidden, and a crisis library that stays NOT AVAILABLE until stored data covers each episode. The glossary now lives in `config/glossary.json`, shared by Guide mode and the review deck.
20. **Scheduled trading day and Tier 5 shadow tracking.** The scheduler now runs the decision at 16:30, execution at 09:35 and expiry at 10:30, all in New York time, with execution through the risk service process. The daily Composite run follows the decision, and any Tier 4 signal gets a prospective shadow book whose `promotion_check` pass opens a proposal only Aditi can decide. Execution quotes come from Alpaca's free IEX latest quotes and the paper clock.
21. **Concept map and daily lesson.** Glossary terms carry prerequisites, the Learn screen lists them in learning order, and one lesson a day uses the largest recorded move on the latest session, with its source and the time it became known.
22. **Experiment lab.** A plain-words idea becomes a null hypothesis, a data plan with free substitutes for missing data, and a holdout test rule, then is pre-registered through the same factory as a paper. The server redesigns the idea on submit, so the stored plan is exactly what the rules produce.
23. **Interface redesign.** Light theme, grouped sidebar, a calmer front page (key numbers, next session plan, top stories, holdings), opportunity rows that open their evidence, Learn and Research in tabs, and a stock panel for any ticker. News cards give the source summary, why that kind of news can matter, the companies named, and what their prices did next, with market-relevant stories first.
24. **Short selling, on.** Built through the decision, risk service, executor, pre-open check and screens. Aditi set 3% per stock and 30% in total on 2026-11-27 and waived the 24-hour wait once. The Short selling card on Audit and Rules turns it off at once, and turning it back on waits 24 hours. Options, crypto and futures stay off, with reasons in the capability map.

Full suite: 346 passed. Playwright: 84 checks. Details in `TEST_RESULTS.md`. Phase 7 (live trading) is not started and needs a separate written decision from Aditi.

## Half done

- **Live FRED macro.** Built against the documented response shape with a constructed fixture. The first run with a key in `FRED_API_KEY` must compare shapes and check how missing values appear.
- **Live Alpaca quotes and clock.** `sources/alpaca_quotes.py` follows the documented latest-quotes and clock responses and runs offline against the fake market. The first run with paper keys must compare shapes.
- **Live Alpaca data.** The client is written from Alpaca's documentation and tested offline. The first run with paper keys must compare response shapes (DECISIONS D-033), and check whether bars for delisted symbols are served (spec decision Q1).
- **The Composite does not trade yet.** No signal holds Tier 4, so the Composite allocates nothing and the trading loop still runs the single Level A baseline. The Composite now runs daily after the decision and any Tier 4 signal starts a shadow book at once. Promotion to Tier 5 then needs `promotion_check` and Aditi.

## Not started

- Phase 7 (live trading). Needs a separate written decision from Aditi.
- FDA advisory committee calendar. NOT AVAILABLE: the FDA page fills its table with JavaScript and has no documented feed. Meeting notices can be pasted into the Research Capture Inbox. FDA action dates must come from press releases and 8-K filings.
- Read the ClinicalTrials.gov terms by hand. The page renders with JavaScript and could not be read automatically.
- Teaching: a fuller decision reconstruction than the Reasoning screen gives.
- Tier 5 shadow tracking process for a Composite signal that reaches Tier 4.

## Commands

```bash
make setup
```

```bash
make ci
```

```bash
make demo
```

```bash
make screens
```

## Known flaws

- The daily loss stop blocks buys and allows sells that reduce risk (DECISIONS D-009). Aditi should confirm.
- The optimizer has only been run on books of 40 to 60 names. Speed at about 3,000 names is unknown.
- The Composite's volatility bisection stops within 1% under the target, and HRP uses single linkage. Neither is in config yet.
- The watchlist lives in browser storage only.
- Tests ran on Python 3.13 only.
- Some review facts are still unverified. They are listed in `REVIEW.md` section 5.

## Exact next step

Run the scheduler for a week against real Alpaca paper data and the free IEX quotes once keys exist, and compare response shapes (quotes, clock, bars).

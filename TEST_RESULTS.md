# TEST_RESULTS.md

Latest full run: 2026-12-14, **604 passed, 14 skipped, 0 failed** on Python 3.13. The 14 skipped are live source checks, which run only with `CANDLE_LIVE=1`.

Only results that actually ran are listed. Command: `make ci` (which runs `.venv/bin/python -m pytest`).

## Options, crypto, forex and futures, PR #3 review, 2026-11-28, Python 3.13

Every run ends with a line counting passed tests by what they rest on. Labels are pytest markers:
`live` calls a real API, `recorded` uses a real response saved from the source, `documented_shape`
uses invented values in a source's documented format and is not evidence the live API matches.

### Full suite, 2026-11-28

`.venv/bin/python -m pytest`: **412 passed, 8 skipped, 0 failed**.
Evidence line: live API calls 0 passed and 8 skipped, real recorded responses 4, documented shape with invented values 10, offline logic 398.

### Stale feed fixes, 2026-12-10

Tenth round, 2026-12-14: **604 passed, 14 skipped, 0 failed**. Playwright: 131 passed, with new checks that Reasoning opens empty, names an unknown ticker and explains BTC/USD with the crypto rule. `scripts/ci_playwright.sh` now rebuilds the website first: a stale build had hidden a crash on the crypto answer.

Ninth round, 2026-12-12: **602 passed, 14 skipped, 0 failed** (offline logic 569). New: a one-session record is filled back 400 days by the history job, after which the decision scores stocks and proposes trades (fake market), a decision that scored nothing reruns once after the history fills, an older decision with proposals counts as done, and Home says when the record is too short. Playwright: 128 passed.

Eighth round, 2026-12-11: **596 passed, 14 skipped, 0 failed**. New: `scripts/stop.sh` ends a leftover CandleIsGreen process and leaves other programs running. Run here: with a leftover scheduler process present, `TRADING=1 scripts/live.sh` stopped it, started, served the website (HTTP 200) and stopped all three processes on Ctrl+C.

Seventh round, 2026-12-11: **595 passed, 14 skipped, 0 failed** (offline logic 562). New: a missed decision is made up as of its own decision time and only while its orders can still go out, the check is scheduled only under make trade, and Home lists crypto practice holdings. Playwright: 128 passed, after the futures check stopped expecting a fixed contract and the company checks wait for the financials table.

Sixth round: **591 passed, 14 skipped, 0 failed** (offline logic 558). New: other scheduled jobs run while the start-up collection is still going, the price check collects only when prices are behind, the default mode is auto simulation and the configured crypto limits stay at or below the cautious values.

Fifth round: **588 passed, 14 skipped, 0 failed**. New: a simulated FRED that counts one more vintage date than it lists, as seen live (2,001 for 2,000), still gives the same rows as one unlimited request.

Fourth round: **587 passed, 14 skipped, 0 failed** (offline logic 554). New in `tests/test_macro.py`: a simulated FRED with its vintage-date limit, where reading in windows gives exactly the same rows and observations as one unlimited request, and other FRED errors are not retried. Live on Aditi's Mac 2026-12-10: five of six FRED series loaded with her key, DGS10 refused for the vintage limit (before this fix).

Third round: **585 passed, 14 skipped, 0 failed** (offline logic 552). New: a feed's old items stay out of the 72-hour view on its first read, stories carry their publication time, and the ownership job has no database connection while downloading. Playwright: 128 passed after the save check was made to wait for the Newest list to reload.

Second round: **583 passed, 14 skipped, 0 failed** (offline logic 550). New: FRED error text with the key removed (JSON and XML bodies), one refused FRED series does not stop the others, and Home keeps its last price state while the database is busy. Playwright: 128 passed.

Full suite **580 passed, 14 skipped, 0 failed**. Evidence line: live API calls 0 passed and 14 skipped, real recorded responses 8, documented shape with invented values 25, offline logic 547.
New in `tests/test_data_refresh.py`: prices run first, each job is reported as it starts and ends, the feed shows UPDATING during a catch-up and STALE once it stopped, a catch-up marks itself running before it fetches, and the news job stores feed items, sends a generic name to non-SEC feeds, skips SEC feeds without the SEC contact and keeps going when one feed fails. `tests/test_api.py::test_home_says_decisions_are_off_when_the_scheduler_collects_data_only`. Reproduced offline: data through 2026-12-04, startup refresh at 22:15 New York on 2026-12-09, sessions 12-07 to 12-09 recorded and the feed OK. Playwright: 128 browser checks passed.

### Market state (hidden Markov model), 2026-12-10

Full suite **575 passed, 14 skipped, 0 failed**. Evidence line: live API calls 0 passed and 14 skipped, real recorded responses 8, documented shape with invented values 25, offline logic 542.
New: `tests/test_regimes.py`, 11 tests: Baum-Welch recovers two known states, the forward filter equals brute force over every path, no probability changes when later days change, probabilities sum to one, the study on simulated regime data beats the baseline and labels about 85% of days correctly, the result serializes to JSON, returns with no regimes give NOT AVAILABLE, a near-permanent state has no typical length, too little history, refused bad closes, and a check that only the API imports the model.
`tests/test_api.py::test_regimes_report_no_distinct_states_on_a_steady_random_walk`. Frontend type check and build passed. Playwright: 128 browser checks passed, including the Market state tab.
Run by hand on Kenneth French daily US market returns since 2010: two distinct states, 60 refits, none refused, 16 seconds.

### Treasury yield curve, 2026-12-09

Full suite **563 passed, 14 skipped, 0 failed**. Evidence line: live API calls 0 passed and 14 skipped, real recorded responses 8, documented shape with invented values 25, offline logic 530.
New: `tests/test_treasury.py`, 13 tests: the real 2025 and 2026 Treasury files (recorded), refused unknown columns and other files, the host allowlist, usable time 20:00 New York, a changed value as a new vintage that a past view does not see, which years to fetch, collection stored once, one failed year keeping the others, the curvature loading peak, exact recovery of a known curve, the fit on real curves with the spreads, too few maturities, and a check that no model or order module reads yields.
`tests/test_live_sources.py::test_treasury_par_yield_curve_download_and_parse` passed live on 2026-12-09 with `CANDLE_LIVE=1`.
`tests/test_api.py::test_yield_curve_fits_recorded_treasury_yields`. Frontend type check and build passed. Playwright: 127 browser checks passed, including the Yield curve tab, checked by screenshot in both themes.

### Volatility forecasts and targeting (group B), 2026-12-09

Full suite **549 passed, 13 skipped, 0 failed**. Evidence line: live API calls 0 passed and 13 skipped, real recorded responses 6, documented shape with invented values 25, offline logic 518.
New: `tests/test_volatility.py`, 16 tests: the baseline and EWMA definitions, the GARCH filter against a plain loop, GARCH parameter recovery on 4,000 simulated days, range estimators on simulated intraday paths, overnight gaps missed by trading-hours estimators and kept by Yang-Zhang, invalid bars kept missing, no forecast moving when later days change, refused bad closes, GARCH beating the baseline on GARCH data, too few scored days, target weight cap and band, weight timing, costs and financing, volatility near target, a short history, and a check that only the API imports the module.
`tests/test_api.py::test_volatility_compares_forecasts_and_runs_the_targeting_study` on recorded synthetic bars.
Frontend type check and build passed. Playwright: 126 browser checks passed, including the new Volatility tab.

### Measurement tools (group A), 2026-12-08

Full suite **532 passed, 13 skipped, 0 failed**. Evidence line: live API calls 0 passed and 13 skipped, real recorded responses 6, documented shape with invented values 25, offline logic 501.
New: `tests/test_analytics.py`, 24 tests: CAGR and volatility drag, drawdown dates and length, Sortino, VaR and expected shortfall, regimes using only past benchmark returns, refused bad input, the probabilistic Sharpe formula, the expected maximum Sharpe against simulation, the best of 200 noise strategies failing the deflated Sharpe test, a real edge passing, too few trials, trial Sharpe ratios read from the registry, reproductions storing `sharpe_annual`, PBO near 0.5 on noise and low with a real edge, CAPM recovery of a known beta, wider Newey-West errors on autocorrelated data, factor loadings on the fixture (documented shape), benchmark alignment, the French parser and cache (documented shape), the host allowlist, and a check that no model or order module imports the factor source.
`tests/test_live_sources.py::test_kenneth_french_daily_factors_download_and_parse` passed live on 2026-12-08 with `CANDLE_LIVE=1`.
`tests/test_phase3.py`: a research run measures each signal and leaves the weights unchanged. `tests/test_api.py`: the paper record against the benchmark, and the empty record.
Frontend type check and build passed. Playwright browser checks passed. A 200-day sample record was checked by screenshot on Home.

### Continuous trading and saved keys, 2026-12-06

Full suite **505 passed, 12 skipped, 0 failed**. Evidence line: live API calls 0 passed and 12 skipped, real recorded responses 6, documented shape with invented values 23, offline logic 475.
New: `tests/test_continuous.py`, 16 tests: US sessions with an early close, both strategy rules, a full offline day in auto simulation through the real risk service, manual approval with the exit approved by the entry (checked in the audit log), expiry, the pattern day trader rule, nothing outside the regular session or in research mode, daily jobs ignoring intraday proposals, crypto around the clock in auto and manual modes (documented shapes with invented values), the trading scheduler only, targets inside the hard limits, the history test's arithmetic and an offline run, and the Orders and Home views.
`tests/test_keys.py`, 2 tests: keys saved with owner-only permissions, kept on rerun, never printed, loaded by make live.
`tests/test_capabilities.py`: intraday trading is now limited to the simulator, per Amendment 3.
Frontend type check and build passed. Playwright browser checks passed.

### Trading jobs and backfill, 2026-12-05

Full suite **486 passed, 12 skipped, 0 failed**. Evidence line: live API calls 0 passed and 12 skipped, real recorded responses 6, documented shape with invented values 21, offline logic 459.
New: `tests/test_trading_jobs.py`, 12 tests: execution leaves the database writable by another process while it fetches quotes, the memory copy matches the file and leaves out superseded rows, the decision records a missing session first, one mode with no `--mode` flag anywhere, the website reports a scheduler mode mismatch, order-job heartbeats carry the mode, the US recording at 20:20 UTC in July and 21:20 UTC in December, the paper check only reads (documented shapes with invented values), flags a non-paper account, refuses other paths and the live host, and says "Not run." without keys.
`tests/test_backfill.py`, 4 tests. `tests/test_live_sources.py` gained `test_alpaca_paper_account_read_only`, skipped here because the paper keys are on Aditi's computer only.
Frontend type check and build passed. Playwright browser checks passed.

### Deployment, 2026-12-05

Full suite **470 passed, 11 skipped, 0 failed**. New: `tests/test_deploy.py`, 7 tests, including `systemd-analyze verify` on the rendered services. `deploy/install.sh` itself was only checked with `bash -n` and its dry-run mode: a real install needs a fresh Ubuntu 24.04 machine.

### Database locking, 2026-12-05

Full suite **463 passed, 11 skipped, 0 failed**. New: `tests/test_db_locking.py`, 4 tests with a real second process holding the database. `test_recording_does_not_hold_the_database_while_fetching` fails on the previous job code and passes now. `tests/test_stock_collection.py` rerun test rewritten for fetch-then-write.
Live checks: **7 passed, 4 skipped**, including the SEC ingestion after its signature change.

### Four data blockers, 2026-12-01

New tests: `tests/test_early_close.py` 6, `tests/test_coverage.py` 5 (documented shape), `tests/test_validation.py` 3 (2 recorded on real Apple EDGAR responses, 1 documented shape), and 4 more in `tests/test_data_refresh.py`. `tests/test_phase6.py` now counts 13 jobs a day.
Live checks at 2026-12-01 19:13 UTC in the build environment: **7 passed, 4 skipped**. New and passed: `test_sec_fundamentals_ingest_and_pass_publication_time_validation` (real EDGAR facts for AAPL, MSFT, NVDA, zero validation problems, run with the generic research user agent). Skipped: two Alpaca stock checks and the FRED check for lack of keys, OANDA for lack of a token.
`scripts/live.sh` was started against a scratch directory: the API named the directory, the data-only scheduler listed only the four data slots, and each data job reported ok, not available or failed with its reason.
Browser checks: **125 passed**.

### Data refresh and feed status, 2026-12-01

Full suite **441 passed, 9 skipped, 0 failed**. `tests/test_data_refresh.py`: 8 tests, all passing, offline. Browser checks: **125 passed**.
Run for real from the build environment: `scheduler refresh --jobs fx,macro,global_factors` downloaded FRED exchange rates through 2026-11-23, and reported macro (no FRED key) and global factors (no JKP files) as not available.

### Stock collection fix (HTTP 414), 2026-11-28

Full suite **433 passed, 9 skipped, 0 failed**. Evidence line: live 0 passed and 9 skipped, recorded 4, documented shape 13, offline logic 416.

`tests/test_stock_collection.py`, 16 tests, all passing. Against the code before the fix the file cannot import (the batching function did not exist). A direct run of the old code showed the faults: one corporate-actions request with a 54,200-character URL for 6,000 symbols, and Saturday and Sunday returned as the session to collect.

Live checks in the build environment (no Alpaca or OANDA credentials): 6 passed, 3 skipped. The new `test_alpaca_stock_collection_path_end_to_end` was not run here.

Reported by Aditi from her own computer on 2026-11-28, before this fix: `tests/test_live_sources.py` gave 7 passed and 1 skipped (OANDA). With her Alpaca keys this includes `test_alpaca_options_contracts_and_indicative_chain`, the first check of the options adapter against the live API. Only the end of that output was shared.

### Second review round, 2026-11-28 19:30 UTC

Full suite **417 passed, 8 skipped, 0 failed**. Evidence line: live 0 passed and 8 skipped, recorded 4, documented shape 10, offline logic 403.
Live checks rerun at 19:29 UTC: **6 passed, 2 skipped** (same tests as below, same credential skips).
Browser checks: **125 passed** through `scripts/ci_playwright.sh` after type check and build.

Five new tests in `tests/test_crypto.py` (now 19). Four fail on the code before the fix and pass after it, which was checked by running them against the previous code:
`test_a_retry_returns_the_recorded_result_while_market_data_is_down` (through the real API route with the data provider forced to fail),
`test_a_purchase_fails_closed_when_a_holding_has_no_fresh_price`, `test_unpriced_holdings_are_never_counted_as_zero_exposure`,
`test_the_ledger_no_longer_falls_back_to_cash_when_a_holding_is_unpriced`. The fifth, `test_a_sale_of_a_priced_holding_still_works_while_another_is_unpriced`, passes on both and guards against blocking sales.

### Live source checks, run 2026-11-28 05:20 UTC

`CANDLE_LIVE=1 .venv/bin/python -m pytest tests/test_live_sources.py -rA`: **6 passed, 2 skipped**.

| Test | Result | What it checked against the real service |
| --- | --- | --- |
| `test_alpaca_crypto_history_and_current_book` | PASSED | Alpaca crypto daily bars start 2021-01-01, every bar complete, order book under an hour old with a positive spread |
| `test_alpaca_crypto_response_fields_match_what_the_parsers_and_fixtures_assume` | PASSED | Real field names of bars, order books, quotes and trades match the invented-value fixtures |
| `test_live_crypto_practice_order_end_to_end` | PASSED | Through the app's own routes: the live book passed the 15-second freshness check, a 100 USD practice order ran, the same client order ID returned the first result |
| `test_cftc_recording_validates_every_product_and_confirms_contract_sizes` | PASSED | Six weeks of CFTC reports for ES, NQ, CL, GC and ZN, none rejected by validation, every contract size matching the CFTC record |
| `test_cftc_cot_latest_report_parses` | PASSED | The latest S&P 500 report parses into trader groups |
| `test_kraken_is_not_called_while_its_license_is_unconfirmed` | PASSED | Makes no network call. Confirms the license gate refuses Kraken |
| `test_alpaca_options_contracts_and_indicative_chain` | SKIPPED | Needs Alpaca paper keys |
| `test_oanda_practice_candles_and_prices` | SKIPPED | Needs an OANDA practice token |

Not run anywhere: any Alpaca options or stock endpoint, any OANDA endpoint, any CME page (the site did not answer), any Kraken endpoint (license unconfirmed).

### Browser checks, 2026-11-28

`scripts/ci_playwright.sh` after a clean `npm ci`, `npm run typecheck` and `npm run build`: **125 checks passed, 0 failed**, on synthetic demo data with no live source.

### New and changed tests

| File | Tests | Evidence |
| --- | --- | --- |
| `tests/test_crypto.py` | 19 | 4 documented shape, 15 offline. Covers stale, missing, unreadable and future book times, restart recovery, duplicate and reused client order IDs, two writers, a stale writer refused and retried |
| `tests/test_options.py` | 16 | 3 documented shape, 13 offline. Covers early assignment cash and disclosure, dividend yield in the model, package fills within a net limit, early assignment events, indicative quotes refused by the order builder |
| `tests/test_futures.py` | 11 | 4 recorded (real CFTC reports for all five products), 7 offline. Covers contract sizes against the CFTC record, row validation, licensed uploads |
| `tests/test_forex.py` | 7 | 3 documented shape, 4 offline |
| `tests/test_asset_levels.py` | 6 | Offline. Upload refusals without a source or license confirmation, bad prices, future dates, conflicting duplicates |
| `tests/test_live_sources.py` | 8 | Live, skipped unless `CANDLE_LIVE=1` |

## Phase 0, 2026-11-17, Python 3.13.18

Result: **69 passed, 0 failed** in about 2 seconds.

### Acceptance test 1: one offline event flows end to end with immutable IDs. PASSED

`tests/test_phase0_end_to_end.py`

| Test | What it shows |
| --- | --- |
| `test_event_flows_end_to_end` | Fixture bars, store, as-of read, forecast, order intent, risk approval, simulator fill. 11 audit records in order, each step pointing at the one before it, chain intact |
| `test_ids_are_identical_across_independent_runs` | Two runs in separate directories give identical IDs and the same audit head hash |
| `test_forecast_used_only_data_known_at_decision_time` | The Nov 16 close is in the store and is not used for the Nov 13 decision |
| `test_stale_quote_blocks_and_nothing_fills` | A 30 second old quote gives a blocked decision, no broker call and no fill |
| `test_kill_switch_blocks` | Kill switch on gives no fill |
| `test_falling_prices_give_no_order` | Long-only: a negative signal creates no order |
| `test_fixture_model_cannot_be_routed_to_a_paper_broker` | The stub model is simulator-only |

Command to see it: `make phase0`. Output on this run: verdict approved, 48 shares of `inst_TEST` filled in SIMULATION, audit chain intact.

### Acceptance test 2: a planted lookahead leak is caught. PASSED

`tests/test_pit_and_lookahead.py`

| Test | What it shows |
| --- | --- |
| `test_planted_lookahead_leak_is_caught` | A model fed rows read around the as-of view raises `LookaheadError` |
| `test_revised_value_is_invisible_before_its_revision` | Failure fixture "lookahead from a revised filing": the original value is seen before the revision date and the revised one after |
| `test_as_of_view_hides_values_not_yet_usable`, `test_boundary_is_strict` | A value usable exactly at decision time is not visible |
| `test_guard_passes_clean_inputs_and_names_the_offender` | The error names the offending observation |
| `test_duplicates_are_ignored_and_rows_are_append_only`, `test_parquet_export_round_trips` | Store behavior |

### Contracts, audit, risk and broker. PASSED

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_contracts.py` | 16 | Naive datetimes rejected, daylight-saving boundary (failure fixture), ID stability, immutability, forecast rules, config unknown keys rejected, live trading cannot be enabled, hard limits equal the spec defaults |
| `tests/test_audit.py` | 5 | Chain links, UPDATE and DELETE refused, edits and removals behind the triggers detected |
| `tests/test_risk_and_broker.py` | 44 | 20 blocking cases including stale quote (failure fixture), halted market (failure fixture) and each hard limit, the 15 second boundary, a raising check, a property test that any missing input blocks, unapproved and duplicate submissions, attempted live order (failure fixture), non-paper endpoints refused |

### Required failure fixtures from the spec

| Fixture | Status |
| --- | --- |
| Lookahead from a revised filing | Tested |
| Stale quote | Tested |
| Halted market | Tested |
| Daylight-saving boundary | Tested |
| Attempted live order | Tested |
| Duplicate submission (Phase 2 acceptance, covered early on the simulator) | Tested |
| Split or dividend error, ticker change, survivorship-biased universe, multiple testing without correction, duplicate news story, partial fill, broker timeout, stop gapped through, missing FX rate, calibration collapse, missing consensus estimate, new paper contradicting an active signal | Not built yet. Each belongs to a later phase |

### Not tested

- The risk service as a separate process. It is in-process in Phase 0.
- Any broker paper account. No network call exists in the code.
- Python 3.12 and 3.14. Only 3.13 was available here.

## Composite (spec section C), 2026-11-17, Python 3.13.18

Result: **42 passed** (`tests/test_composite_steps.py` 24, `tests/test_composite_c12.py` 18). All inputs are synthetic.

### C.12 required tests

| Requirement | Test | Status |
| --- | --- | --- |
| Synthetic signals with known edges are recovered within their stated intervals at the stated rate | `test_intervals_cover_true_edges_at_the_stated_rate`: 90% intervals cover the true edge in 88% to 92% of 4000 draws | Passed |
| Pure-noise signals are excluded in at least 95% of runs | `test_pure_noise_is_excluded_by_the_joint_gate`: 600 zero-edge signals through Tier 3, Tier 4 and P_s | Passed |
| Same, Tier 4 alone | `test_tier4_alone_admits_noise_at_its_nominal_rate`: about 5% admitted, which gives no margin (REVIEW E30) | Passed, property pinned |
| Two identical copies get the same total weight as one | `test_identical_copies_share_one_budget`, within 2 points before caps | Passed |
| An input usable after decision time fails the build | `test_input_usable_after_decision_time_fails` raises `LookaheadError` | Passed |
| A failed calibration blocks new positions | `test_failed_calibration_blocks_new_positions`: reduce-only, no new names, no increases | Passed |
| The optimizer never breaks a hard limit | `test_optimizer_respects_every_hard_limit`, 6 random books with concentrated alpha and a binding order-size limit | Passed |
| The risk check rejects a deliberately injected book | `test_risk_check_rejects_an_injected_book` | Passed |
| Frozen-weight and champion-challenger benchmarks run every day | `test_benchmarks_run_beside_the_live_composite` | Passed |
| Three signals leave 40% unallocated (added in v3.1) | `test_caps_with_three_signals_leave_forty_percent_unallocated` | Passed |

### Step tests

| Step | What is checked |
| --- | --- |
| C.11 worked example | Edge 3.04%, standard deviation 1.44%, probability 0.98. Noise example 0.40% and 0.57 |
| C.4 | δ cancels for paper-only evidence (REVIEW E3), cold-start prior and τ floor, δ replacement needs 20 signals |
| C.5 | Tier, P_s, history length, events, feed health, SURVIVORSHIP-BIASED label |
| C.2 | Winsorized z-scores, sector-neutral z-scores, time-series scores use only the past, EMA half-life, event signals stay inside their window, practitioner decay |
| C.6 | Caps and redistribution, change limit with floor, entry cap and immediate removal, non-negative within-family weights, HRP ordering |
| C.7 | Score scaling, volatility scale g_s, α shrinkage and clip, calibration on the unshrunk forecast (REVIEW E12), Newey-West IC t-statistic under overlap (REVIEW E13) |
| C.8 | Volatility target treated as an upper bound |
| C.10 | Output record fields, Tier 4 is shadow only, the run ID is reproducible |

### Not tested

- Any real data. No signal has a real out-of-sample record.
- Optimizer speed at full universe size (about 3,000 names). The tested books have 40 to 60 names and solve in under a second.

## Research portfolios and cost model (spec C.3), 2026-11-17

Result: **8 passed** (`tests/test_research_portfolio.py`). All inputs are synthetic.

| Test | What it shows |
| --- | --- |
| `test_weights_use_no_future_returns` | Changing returns after day 150 leaves every weight up to day 150 unchanged |
| `test_cross_sectional_is_dollar_neutral_and_hits_the_vol_target` | Weights sum to zero and realized volatility is within 1.5 points of 10% |
| `test_planted_edge_is_recovered` | A planted edge is recovered within 3 standard errors, and pure noise comes back near zero |
| `test_costs_are_charged_and_grow_with_the_spread` | Net equals gross minus cost, and a 10x wider spread costs more than 5x as much |
| `test_borrow_is_charged_only_on_short_legs` | With no spread or impact, cost equals borrow on the short leg plus SEC fees on sells, to the cent |
| `test_long_only_series_and_vol_scale` | The top third beats the universe before costs. With daily full turnover, costs exceed that edge |
| `test_no_weights_before_enough_history` | No position until 21 days of history exist |
| `test_builder_output_feeds_the_daily_composite_run` | Builder output for two real signals and one noise signal goes through the economic test into `run.daily`. Both real signals are eligible and get capital weight. Noise does not |

## Capability map, 2026-11-17

Result: **9 passed** (`tests/test_capabilities.py`). Every limited or unavailable capability states its reason. Options data, real-time consolidated quotes, intraday trading, analyst estimates, licensed news and non-US execution each raise `CapabilityNotAvailableError` when code asks for them. A capability entry without a reason is rejected at load time.

## Spec v3.2 decisions, 2026-11-22

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_parameters.py` | 6 | Every config value is classified, hard limits are safeguards, research thresholds are provisional, empirical values cite sources, experiments cannot vary safeguards or external facts, each basis requires its own record |
| `tests/test_decisions_v32.py` | 17 | Q9 retrospective and prospective records, Q3 license refusal for JKP-derived orders, Q4 execution window and delayed-quote blocks end to end, Q10 unknown sectors pooled and capped in the optimizer and the book check, Q12 module boundaries |
| `tests/test_monitoring_promotion.py` | 9 | Q6 infrastructure pause and deterioration test with sample uncertainty, Q8 promotion requirements and per-strategy policy, Q14 academic evidence with an implementation gap and no capital without a prospective tier |
| `tests/test_risk_and_broker.py` | 44 | Adds the execution window, quote feed, zero quote size, limit distance from mid, pending orders, resting non-marketable limits and slippage against arrival mid |

Not tested yet, because the code belongs to later phases: the forward recorder and its completeness flags (Phase 1), the execution window comparison and SIC classifications (Phase 2), the clustering stability test and the experiment registry's development history (Phase 3), and the Oracle fallback and heartbeat (Phase 1). Python 3.12 has not been run.

## Phase 1, US paper vertical slice, 2026-11-24

Acceptance test: **passed**. Approval, rejection, fill, stale-feed block and kill switch are verified end to end, with the risk engine running in its own process.

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_phase1_acceptance.py` | 11 | Decision proposes buys for uptrends only, approval then fill, rejection means no order, auto simulation stays inside the limits, stale quote blocks, delayed consolidated quote blocks, kill switch blocks and only Aditi can release it, risk service down blocks everything, outside the window blocks, a Tier 1 model cannot reach a paper account, rerunning execution does not repeat orders |
| `tests/test_recorder.py` | 10 | Delisted name kept with its history, ticker change keeps one instrument ID, split and dividend stored with raw bars, backfill flagged without a snapshot, live session recorded once, live values usable only after collection, closed day recorded, free-plan delay respected, security type inferred, live transport needs paper keys |
| `tests/test_ts_momentum.py` | 5 | Split and dividend adjustment only once effective, score sign and clip, skipped month ignored, universe excludes the delisted name, a split does not look like a crash |
| `tests/test_jobs.py` | 5 | Record twice stores the same result, catch-up fills missed weekdays, fallback runs only on a stale heartbeat, missing heartbeat counts as stale, no session before the free data is ready |
| `tests/test_api.py` | 2 | Approve, reject, execute and kill switch through the API, and an unreachable risk service reported |

### Interface check

`make screens` drives the real interface with Playwright against the demo. Last run, 2026-11-24 00:40 ET, all 11 checks passed: SIMULATION label visible, positions table and equity curve drawn, approval queue present, approve and reject both work, kill switch shown as ON after engaging, no em dashes, semicolons or middle dots in visible text, modes in plain words, no page errors. Screenshots are in `docs/screens/`.

### Not tested in Phase 1

- Any live Alpaca call. No paper keys exist in the build environment, so the client ran only against the offline synthetic market (DECISIONS D-033).
- The Oracle Cloud schedule itself. The heartbeat and fallback logic are tested locally.

## Phase 2, broker paper and filings, 2026-11-24

Acceptance test: **passed**. A duplicate submission is not repeated, every financial figure traces to an SEC filing, and there is no beat or miss without a consensus estimate.

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_phase2_broker.py` | 10 | Limit order with the client ID fills, duplicate submission not repeated, lost response queried not resubmitted, failure before acceptance retried once, two uncertain failures leave the state unknown, resting and partial fills, paper adapter refuses simulation and unapproved orders, reconciliation, paper execution through the executor fills and reconciles without repeats, a reconciliation mismatch blocks every order |
| `tests/test_phase2_filings.py` | 17 | Every SEC figure has an accession number and filing URL, figures usable only from the acceptance time, a restatement becomes a new vintage, the 17:30 ET fallback, scorecard has no beat or miss and labels consensus NOT AVAILABLE, scorecard shows only what was filed by then, SIC to Fama-French 12 with version and date, eight SIC mapping cases, live SEC transport needs a User-Agent, slippage by window |

SEC fixtures are trimmed real EDGAR responses for Apple, fetched 2026-11-24 (`tests/fixtures/sec/`).

Interface check, 2026-11-24 00:51 ET: all 14 Playwright checks passed, now including the Earnings screen (industry shown, every row links to its filing, no beat or miss).

Not tested: a live Alpaca paper account (no keys) and a live SEC pull with a real User-Agent.

## Phase 3, research engine and the first Composite, 2026-11-24

Acceptance test: **passed**. The full evidence chain is shown in the interface, a negative result is stored and visible, and the Composite output traces to each signal's weight and evidence.

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_phase3.py` | 6 | Momentum (Jegadeesh and Titman 1993) reproduces at 1.28% a month against the paper's 1.31% and replicates after 1993 (t 1.97). Betting against beta fails reproduction and stays in the failure archive with its selection note. Academic evidence stops at Tier 3. The evidence chain links claim, experiments and results. Registry rules: no conclusion without a recorded variant, no varying a safeguard, no plan change after registration, no variants after completion. Composite v0 traces every signal's weight to its evidence, labels synthetic and retrospective results, and allocates nothing |
| `tests/test_research_portfolio.py` | 9 | Adds the gross leverage cap |

Academic data: trimmed real Open Source Asset Pricing files, release 2026.10, CC BY 4.0 (`tests/fixtures/osap/`).

Interface check, 2026-11-24 01:12 ET: all 21 Playwright checks passed, now including the Composite screen (every signal listed, RETROSPECTIVE and SYNTHETIC labels, PROVISIONAL and SAFEGUARD tags on exclusion reasons) and the Research screen (evidence chain opened from the Composite screen, failure archive, negative result visible).

## Phase 4, news and teaching, 2026-11-24

Acceptance test: **passed**. A replay cannot see later news or prices at earlier timestamps (`test_replay_cannot_see_later_prices_news_or_corrections`). A September close corrected in late October shows its original value until the replay clock passes the correction time, then the corrected vintage.

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_phase4.py` | 7 | Real SEC and Federal Reserve feeds parse with hashes and short summaries, never usable before first seen, ingesting twice adds nothing, duplicate stories cluster, hostile XML is refused, tickers linked from exchange mentions, the replay acceptance test, predict-first with Brier score and a calibration table that never counts an unrevealed outcome |
| `tests/test_api.py` | 3 | Adds replay refusing a future clock, a replay prediction hidden until the clock passes its horizon, and Why not for a down-trending ticker |

RSS fixtures are real feeds fetched 2026-11-24 (`tests/fixtures/rss/`).

Interface check, 2026-11-24 01:13 ET: all 29 Playwright checks passed, now including News (clustered official stories), Reasoning (model and version, agreeing and opposing signals, Why not), and Learn (no later price at the replay clock, outcome hidden until the horizon passes, calibration not counting it, outcome revealed after advancing).

## Phase 5, Hypothesis Factory and model levels B and C, 2026-11-24

Acceptance test: **passed**. A model update never changes risk limits or permissions (`test_model_updates_never_change_risk_limits_or_permissions` fingerprints every config and registry file and the risk service's limits before and after a full research day). A contradicting paper opens a re-evaluation case (`test_contradicting_paper_opens_a_reevaluation_case`).

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_phase5.py` | 9 | Both acceptance tests, factory duplicates, NEEDS_DATA with a free substitute and near-duplicate links, a built-in study recording a negative result, promotion above Tier 4 only through Aditi, drift alert demotes and opens a case, practitioner scoring with Wilson intervals, purged walk-forward, Levels B and C compared with Clark-West and Diebold-Mariano and never switching on synthetic data |
| `tests/test_phase5_criteria.py` | 6 | Benjamini-Yekutieli, FDR on noise, the new-factor rule, Clark-West when nested, subperiod stability, clustered event studies |

## Phase 6, global research, 2026-11-24

Acceptance test: **passed**. Every non-US instrument is research only and cannot receive orders, and a week of follow-the-sun jobs (7 days, 4 slots) runs with no manual step and changes nothing when rerun.

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_phase6.py` | 12 | FX split adds up, real FRED rates with yen inversion, missing FX rate never filled (spec failure fixture), only direct and proxy instruments receive orders, taxonomy tags, NYSE calendar from the rule table, every non-US exchange research only, JKP momentum evidence by market tagged noncommercial and refused for trading, the follow-the-sun week |

Interface check, 2026-11-24 01:26 ET: all 39 Playwright checks passed across nine screens, now including the research digest, re-evaluation cases, model comparisons, Aditi-only promotion decisions, and the Global screen.

## Safety extras and the remaining screens, 2026-11-24

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_safety_extras.py` | 6 | Tightening a hard limit applies at once, loosening waits 24 hours and needs Aditi's confirmation, only Aditi can act and values are checked, the risk service enforces changed limits, the pre-open check cancels risky buys and never adds, a shared store survives 2,000 concurrent reads |
| `tests/test_api.py` | 4 | Adds Opportunities, Markets (no price after the clock), Backtests, Experts, Audit and Rules with the limit workflow through the risk service and its refusal reason, and Settings (credential status only, monthly cost 0) |

Interface check, 2026-11-24 01:44 ET: all 59 Playwright checks passed across fifteen screens on fresh demo data, with no server errors. New checks cover the first-run tour, Opportunities with its evidence pane, Markets with a chart and watchlist, Backtests with trial counts beside every Sharpe, Experts, hard-limit changes on Audit and Rules, Settings, the command bar (`UPCO NEWS`, `RULES`, a plain "why didn't we buy" phrase) and Guide mode (plain labels, Explain this screen, venue label and kill switch still shown).

A first run found a real bug: two simultaneous requests shared one SQLite connection without a lock and one returned an error. Shared connections now go through `candleisgreen/core/sqlite_shared.py`, which runs and fetches each statement under a lock.

## Pre-open job and correlation clusters, 2026-11-24

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_safety_extras.py` | 8 | Adds the scheduled pre-open check cancelling a halted buy, cancelling every buy when asset status cannot be read, and its slot following New York daylight saving |
| `tests/test_clusters.py` | 6 | Planted groups recovered, market-only correlation not merged into one cluster, stability score, monthly runs stored and reused, sector fallback when unstable, a name outside a stable clustering blocked at execution while a covered name fills |
| `tests/test_phase6.py` | updated | The follow-the-sun week now has six jobs a day, including the pre-open check and a clustering computed once and reused |

## Research Capture Inbox, 2026-11-24

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_inbox.py` | 7 | Hash, time, short summary and claims kept, duplicates detected, full text never stored, links ask for input instead of fetching, HTML read and PDF asks for input, commentary not turned into claims, the nightly review takes claims once, the API |

Interface check: 61 Playwright checks passed, now including an inbox capture from pasted text and a link that asks for input.

## Macro vintages, 2026-11-24

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_macro.py` | 5 | Every vintage stored once, reads as known then (first release, then revision, nothing before release, 17:00 New York cutoff), non-numeric values missing and never filled, paging, NOT AVAILABLE without a key, the Global view |

The fixture is constructed in the documented shape with invented values. Interface check: 62 Playwright checks passed.

## Clinical trials, 2026-11-24

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_trials.py` | 5 | Name normalization, only exact lead-sponsor matches linked with paging followed, unchanged content not stored twice, non-biotech names not queried, changes become events, reads as known then, a revert recorded, trial data refused for paper trading |

The follow-the-sun week now runs eight jobs a day. Interface check: 62 Playwright checks passed.

## Teaching tools, 2026-11-24

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_teaching_lab.py` | 5 | Autopsy with no close after the fill shows NOT AVAILABLE, then splits P&L once a later close exists, counterfactual changes through the real model and limit and always labeled HYPOTHETICAL, review puts wrong predictions first and hides unrevealed replay outcomes, Leitner box moves, crisis library NOT AVAILABLE without data, the endpoints |

Interface check: 66 Playwright checks passed. The check exposed a fill that paid 5.007 bps against a 5.0 bps model, shown as 5.0 and FAILED. Spread paid is now shown to two decimals.

## Scheduled trading day and shadow tracking, 2026-11-24

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_operations.py` | 5 | Auto simulation day with no manual step through a real risk service process, nothing sent twice, manual mode waits then expires, unreachable risk service blocks every order, research mode makes no proposals, weekends and holidays do nothing |
| `tests/test_shadow.py` | 4 | A clean prospective record passes and opens one proposal that only Aditi can decide, a short record fails on the 63-day minimum, one late target makes the record retrospective, unregistered strategies cannot record |
| `tests/test_phase6.py` | updated | The week now runs eleven jobs a day, including decision, execution and expiry |

Interface check: 66 Playwright checks passed.

## Concept map and daily lesson, 2026-11-24

`tests/test_teaching_lab.py` adds 2 tests: concept order respects every prerequisite and rejects a cycle, and the daily lesson uses a recorded event from the latest session (never a delisted name) and reaches every concept. `tests/test_clusters.py` adds the book-label test. Interface check: 67 Playwright checks passed.

## Experiment lab, 2026-11-24

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_experiment_lab.py` | 3 | Null hypothesis, available and missing data, and the holdout rule, a vague idea asks for input, submit pre-registers through the factory and a repeat is linked as a duplicate, the API redesigns on submit |

Interface check: 68 Playwright checks passed.

## Interface redesign and readable news, 2026-11-27

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_news_insight.py` | 5 | Categories by words then feed, company links need the full capitalized name, price moves only from closes known by then, the bulk read matches the as-of rule, news and stock endpoints |

Interface check: 79 Playwright checks passed, now including the light theme, story cards with their three parts, the AXP link, category filters, market-relevant news first, expandable opportunity rows, and the stock panel from a ticker click and from the search box. The first run found the news endpoint took 4.3 seconds with ten instruments because it reread every price series per story. It now reads all closes once and takes about 0.03 seconds.

## Short selling, 2026-11-27

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_short_selling.py` | 15 | Off by default, a short within every limit approved, each short rule blocks (borrow refused, borrow unknown, per-stock, pending shorts, total short, gross exposure, missing data), no long-to-short flip, covering always allowed even after the loss stop, gross counting in the book check, turning on waits 24 hours and needs Aditi, a downtrend shorted end to end through the risk service process within the 3% limit, and no short proposed while the limits are 0 |

Interface check: 84 Playwright checks passed. The Short selling card shows ON at 3% and 30%, turning off applies at once, and turning back on waits for the delay and a confirmation. The demo now holds a real DNCO short. The run also found a latent bug: Overview failed whenever an order was blocked, because proposals never loaded their update time. Fixed.

## UX redesign, priorities 1 to 5, 2026-11-27 (branch `ux-redesign-intelligence`)

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_news_insight.py` | 8 | Adds the ranking components and MATERIAL or ROUTINE split, relevance and recency sorting through the API, excerpt quality, item-level sources and timestamps, labeled hypotheses, and templated headlines about different events kept apart |

Interface check: 99 Playwright checks passed, including the six destinations and Research workspace, the demo data banner, the Home empty state for performance, Needs Attention, news search, category filter, recency sort and save, the material and routine split, the opportunity drawer opened by keyboard with every evidence section, focus moving into it and Escape closing it, the light theme background, and price charts drawn after switching to each theme. Fourteen screenshots of the principal screens in both themes are in `docs/screens/principal-*.png`. Frontend production build passes.

## Company pages, priority 6, 2026-11-27

`tests/test_company.py` (3 tests): an SEC-only company has sourced financials with period and age, an honest NOT AVAILABLE for valuation without a price, unparsed revenue model and risk factors labeled, a priced demo company without filings shows price risks and the trend view, and price to earnings needs every input with a source. Interface check: 104 Playwright checks passed, including the company chart, SEC filing links, the age column and the labeled gaps.

## Asset classes and ownership intelligence, priorities 7 and 8, 2026-11-27

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_asset_classes.py` | 2 | Every asset class facet names a real capability, and only stocks and ETFs can be paper traded |
| `tests/test_ownership.py` | 3 | A real Form 4 parses with transaction and disclosure dates apart and the 10b5-1 flag, ingestion is safe to rerun and point in time, a purchase is recognized, a real 13F sums rows per security and stays invisible until its disclosure |

Interface check: 111 Playwright checks passed.

## One account and activity list, 2026-12-14 (D-195)

605 Python tests passed (572 offline logic, 8 real recorded responses, 25 documented shapes, 14 live checks skipped without keys). New: `tests/test_api.py` checks that Home adds both accounts, values crypto at the latest check price, lists a crypto fill, a no trade reason and a decision with no stocks scored, newest first, and leaves out anything older than the window. `tests/test_continuous.py` checks that each hourly crypto check saves why each pair did not trade, and the prices it used. Interface check: 133 Playwright checks passed, including the stock and crypto split under the account value and the activity list.

## Currencies, company news and the crypto signal, 2026-12-14 (D-196, D-197)

All Python tests passed (578 offline logic, 8 real recorded responses, 27 documented shapes, 14 live checks skipped without keys). New: `tests/test_fx_trading.py` (the trading week edges, the rule long, short, flat and without shorts, trades and saved reasons in the practice account, one closed note per weekend, a wide or stale price blocks, the ledger survives a restart and refuses a reused order ID, forex stays off without a token or a confirmed license, the OANDA client has no order methods), a Home test for the forex account, and an 8-K Atom test in `tests/test_news_insight.py` with the documented feed shape and invented values. Not checked against the live OANDA or EDGAR services from here: no OANDA token, and the SEC contact is Aditi's. Interface check: 133 Playwright checks passed.

## Crypto churn, negative holding and make status, 2026-12-14 (D-198)

All Python tests passed (581 offline logic, 8 real recorded responses, 27 documented shapes, 14 live checks skipped). New: the crypto rule holds inside its 1% band, a sale that walks the book past the holding sells only the holding (fails without the fix), the forex band, and make status showing the next decision on the same afternoon and the decision job's last result after later empty checks.

## Stock history that never finished, 2026-12-26 (D-199)

All Python tests passed (585 offline logic, 8 real recorded responses, 27 documented shapes, 14 live checks skipped). New: a history run where Alpaca refuses every request naming one symbol completes and names that symbol (fails without the fix with HTTP Error 400), a server error still stops the run, a busy database is never reported as long enough by make status or Home, and a run interrupted on one day resumes on the next (fails without the fix). On the synthetic market a filled history gives a decision with 6 forecasts and 6 proposals.

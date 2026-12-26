"""Workstation API: approvals, rejections and the kill switch go through it end to end."""
from fastapi.testclient import TestClient

from candleisgreen.api.app import create_app
from candleisgreen.trading import execute_session, run_decision
from tests.phase1_env import (DECIDE_NOW, DECISION_DATE, EXEC_NOW, SESSION_DATE, build_env, quotes_for,
                              risk_service, simulator)


def test_overview_and_execution_through_the_api(tmp_path):
    env = build_env(tmp_path, "manual_simulation")
    run_decision(DECISION_DATE, SESSION_DATE, env.store, env.master, env.journal, env.cfg, DECIDE_NOW)
    with risk_service(tmp_path / "risk") as (risk, _):
        api = TestClient(create_app(tmp_path, risk.base_url, env.cfg, clock=lambda: EXEC_NOW))
        status = api.get("/api/status").json()
        assert status["venue"] == "SIMULATION" and status["risk_service"]["status"] == "OK"
        queue = api.get("/api/execution").json()["approval_queue"]
        assert queue
        first, second = queue[0], queue[1]
        assert api.post(f"/api/proposals/{first['proposal_id']}/approve").json()["status"] == "approved"
        assert api.post(f"/api/proposals/{second['proposal_id']}/reject").json()["status"] == "rejected"
        assert api.post(f"/api/proposals/{second['proposal_id']}/approve").status_code == 409
        execute_session(SESSION_DATE, EXEC_NOW, env.journal, quotes_for(env, EXEC_NOW), risk, simulator(env),
                        env.store, env.master, env.cfg)
        ex = api.get("/api/execution").json()
        statuses = {o["proposal_id"]: o["status"] for o in ex["orders"]}
        assert statuses[first["proposal_id"]] == "filled" and statuses[second["proposal_id"]] == "rejected"
        assert ex["fills"] and ex["reconciliation"]["status"] == "MATCHED"
        assert ex["execution_quality"] and ex["execution_quality"][0]["fills"] >= 1
        ov = api.get("/api/overview").json()
        assert ov["positions"] and 0 < ov["risk_in_use"]["invested_pct"] < 0.2
        assert api.post("/api/kill-switch", json={"engaged": True}).json()["kill_switch"] is True
        assert api.get("/api/execution").json()["kill_switch"] is True


def test_api_reports_an_unreachable_risk_service(tmp_path):
    env = build_env(tmp_path, "manual_simulation")
    api = TestClient(create_app(tmp_path, "http://127.0.0.1:9", env.cfg, clock=lambda: EXEC_NOW))
    assert api.get("/api/status").json()["risk_service"]["status"] == "UNREACHABLE"
    assert api.post("/api/kill-switch", json={"engaged": True}).status_code == 503


def test_replay_and_predictions_through_the_api(tmp_path):
    from candleisgreen.trading import run_decision

    env = build_env(tmp_path, "manual_simulation")
    run_decision(DECISION_DATE, SESSION_DATE, env.store, env.master, env.journal, env.cfg, DECIDE_NOW)
    env.store.close()
    api = TestClient(create_app(tmp_path, "http://127.0.0.1:9", env.cfg, clock=lambda: EXEC_NOW))
    assert api.get("/api/replay", params={"symbol": "UPCO", "cursor": "2027-01-01T00:00:00+00:00"}).status_code == 400
    view = api.get("/api/replay", params={"symbol": "UPCO", "cursor": "2026-10-01T21:30:00+00:00"}).json()
    assert max(p["date"] for p in view["prices"]) <= "2026-10-01"
    pid = api.post("/api/predictions", json={"symbol": "UPCO", "direction": "up", "horizon_days": 5, "probability": 0.7,
                                             "replay_cursor": "2026-10-01T21:30:00+00:00"}).json()["prediction_id"]
    early = api.get("/api/predictions", params={"cursor": "2026-10-02T21:30:00+00:00"}).json()
    assert early["predictions"][0]["status"] == "NOT YET REVEALED" and early["calibration"]["resolved"] == 0
    later = api.get("/api/predictions", params={"cursor": "2026-10-08T21:30:00+00:00"}).json()
    assert later["predictions"][0]["outcome"] in (0, 1) and later["calibration"]["resolved"] == 1
    why = api.get("/api/reasoning", params={"symbol": "DNCO"}).json()
    assert why["proposal"]["side"] == "sell_short"  # a downtrend is a short candidate now that shorting is on


def test_workstation_screens_through_the_api(tmp_path):
    env = build_env(tmp_path, "manual_simulation")
    run_decision(DECISION_DATE, SESSION_DATE, env.store, env.master, env.journal, env.cfg, DECIDE_NOW)
    env.store.close()
    with risk_service(tmp_path / "risk") as (risk, _):
        api = TestClient(create_app(tmp_path, risk.base_url, env.cfg, clock=lambda: EXEC_NOW))
        opp = api.get("/api/opportunities").json()
        assert opp["session_date"] == SESSION_DATE.isoformat() and opp["rows"]
        assert all(r["expected_return"].startswith("NOT AVAILABLE") for r in opp["rows"])
        mk = api.get("/api/markets", params={"symbol": "UPCO"}).json()
        assert mk["selected"]["symbol"] == "UPCO" and mk["history"]
        assert max(h["date"] for h in mk["history"]) <= EXEC_NOW.date().isoformat()
        assert api.get("/api/backtests").json()["rows"] == []
        ex = api.get("/api/experts").json()
        assert ex["sources"] and ex["practitioner_note"].startswith("NOT AVAILABLE")
        au = api.get("/api/audit").json()
        assert au["chain_ok"] and au["records"] and au["parameters"]
        assert au["limits"]["effective"]
        key = "max_position_pct_equity"
        assert key in au["limits"]["editable"]
        current = au["limits"]["effective"][key]
        changed = api.post("/api/limits/request", json={"key": key, "value": current * 0.5}).json()
        assert changed["status"] == "APPLIED"
        waiting = api.post("/api/limits/request", json={"key": key, "value": current}).json()
        assert waiting["status"] == "WAITING"
        early = api.post("/api/limits/confirm", json={"key": key})
        assert early.status_code == 400 and "waits until" in early.json()["detail"]
        st = api.get("/api/settings").json()
        assert st["monthly_cost_usd"] == 0 and {c["name"] for c in st["credentials"]} >= {"APCA_API_KEY_ID"}
        assert all(c["status"] in ("SET", "NOT SET") for c in st["credentials"])


def test_performance_measures_the_paper_record_against_the_benchmark(tmp_path):
    """Group A on the paper record: account returns line up with the benchmark over the same dates."""
    from datetime import datetime, time, timezone

    import numpy as np

    from candleisgreen.sources import french

    env = build_env(tmp_path, "manual_simulation")
    cfg = env.cfg.model_copy(update={"analytics": env.cfg.analytics.model_copy(update={"benchmark_symbol": "BIGX"})})
    iid = env.master.instrument_for_symbol("BIGX")
    closes = env.store.as_of(DECIDE_NOW).series(iid, "close")[-121:]
    rng = np.random.default_rng(3)
    value = 100_000.0
    env.journal.record_equity(datetime.combine(closes[0].event_time.date(), time(21, 20), timezone.utc), value)
    for prev, cur in zip(closes, closes[1:]):
        value *= 1 + 0.6 * (cur.value / prev.value - 1) + rng.normal(0.0002, 0.001)
        env.journal.record_equity(datetime.combine(cur.event_time.date(), time(21, 20), timezone.utc), value)
    env.store.close()
    french.refresh(tmp_path, DECIDE_NOW, cfg, fake=True)
    with risk_service(tmp_path / "risk") as (risk, _):
        api = TestClient(create_app(tmp_path, risk.base_url, cfg, clock=lambda: EXEC_NOW))
        p = api.get("/api/performance").json()
    assert p["decision_days"] == 121 and p["record_type"] == "prospective"
    assert p["report"]["status"] == "OK" and p["report"]["days"] == 120 and p["report"]["regimes"]["status"] == "OK"
    assert p["capm"]["status"] == "OK" and abs(p["capm"]["beta"] - 0.6) < 0.05
    assert p["factors"]["status"] in ("OK", "NOT AVAILABLE") and p["factors"]["factor_data_through"]


def test_performance_is_not_available_with_no_record(tmp_path):
    env = build_env(tmp_path, "manual_simulation")
    env.store.close()
    with risk_service(tmp_path / "risk") as (risk, _):
        api = TestClient(create_app(tmp_path, risk.base_url, env.cfg, clock=lambda: EXEC_NOW))
        p = api.get("/api/performance").json()
        b = api.get("/api/backtests").json()
    assert p["decision_days"] == 0 and p["report"]["status"] == "NOT AVAILABLE"
    assert p["capm"]["status"] == "NOT AVAILABLE" and p["factors"]["status"] == "NOT AVAILABLE"
    assert b["overfitting"]["status"] == "NOT AVAILABLE"


def test_volatility_compares_forecasts_and_runs_the_targeting_study(tmp_path):
    """Group B on recorded bars. Windows shortened so the synthetic history is long enough."""
    env = build_env(tmp_path, "manual_simulation")
    n = len(env.store.as_of(EXEC_NOW).series(env.master.instrument_for_symbol("BIGX"), "close"))
    env.store.close()
    v = env.cfg.analytics.volatility.model_copy(update={"fit_days": 100, "min_fit_days": 60, "refit_days": 10,
                                                         "min_eval_days": 40})
    cfg = env.cfg.model_copy(update={"analytics": env.cfg.analytics.model_copy(update={"volatility": v})})
    with risk_service(tmp_path / "risk") as (risk, _):
        api = TestClient(create_app(tmp_path, risk.base_url, cfg, clock=lambda: EXEC_NOW))
        out = api.get("/api/volatility/bigx").json()
        again = api.get("/api/volatility/BIGX").json()
        short = TestClient(create_app(tmp_path, risk.base_url, env.cfg, clock=lambda: EXEC_NOW)).get("/api/volatility/BIGX").json()
        missing = api.get("/api/volatility/NOPE").json()
    assert out["status"] == "OK" and out["symbol"] == "BIGX" and out["days"] == n and out["synthetic"]
    rows = {r["estimator"]: r for r in out["comparison"]["rows"]}
    assert set(rows) == {"baseline", "ewma", "garch", "har", "parkinson", "garman_klass", "rogers_satchell", "yang_zhang"}
    assert rows["baseline"]["status"] == "OK" and rows["ewma"]["forecast_annual"] > 0
    assert out["targeting"]["status"] == "OK" and out["targeting"]["rows"][0]["strategy"] == "buy_and_hold"
    assert again == out
    assert short["status"] == "NOT AVAILABLE" and "needs" in short["reason"]
    assert missing["status"] == "NOT AVAILABLE"


def test_yield_curve_fits_recorded_treasury_yields(tmp_path):
    from candleisgreen.sources import treasury

    env = build_env(tmp_path, "manual_simulation")
    env.store.close()
    with risk_service(tmp_path / "risk") as (risk, _):
        api = TestClient(create_app(tmp_path, risk.base_url, env.cfg, clock=lambda: EXEC_NOW))
        empty = api.get("/api/yield-curve").json()
        treasury.refresh(tmp_path, EXEC_NOW, env.cfg, fake=True)
        out = api.get("/api/yield-curve").json()
    assert empty["status"] == "NOT AVAILABLE" and "overnight" in empty["reason"]
    assert out["status"] == "OK" and out["date"] == "2026-11-19"  # the clock is 09:40 New York on the 20th
    assert len(out["observed"]) == 14 and out["factors"]["now"]["rmse"] < 0.25
    assert out["spreads"]["10y_minus_3m"] is not None and out["history"][-1]["date"] == "2026-11-19"


def test_regimes_report_no_distinct_states_on_a_steady_random_walk(tmp_path):
    """BIGX is a random walk with one volatility, so the honest answer is that no regimes are found."""
    env = build_env(tmp_path, "manual_simulation")
    env.store.close()
    rc = env.cfg.analytics.regimes.model_copy(update={"fit_days": 150, "min_fit_days": 120, "refit_days": 30, "min_eval_days": 60})
    cfg = env.cfg.model_copy(update={"analytics": env.cfg.analytics.model_copy(update={"regimes": rc})})
    with risk_service(tmp_path / "risk") as (risk, _):
        api = TestClient(create_app(tmp_path, risk.base_url, cfg, clock=lambda: EXEC_NOW))
        out = api.get("/api/regimes/bigx").json()
        short = TestClient(create_app(tmp_path, risk.base_url, env.cfg, clock=lambda: EXEC_NOW)).get("/api/regimes/BIGX").json()
        missing = api.get("/api/regimes/NOPE").json()
    assert out["status"] == "NOT AVAILABLE" and out["symbol"] == "BIGX" and "distinct states" in out["reason"]
    assert short["status"] == "NOT AVAILABLE" and "needs" in short["reason"]
    assert missing["status"] == "NOT AVAILABLE"


def test_home_says_decisions_are_off_when_the_scheduler_collects_data_only(tmp_path):
    from candleisgreen import scheduler
    env = build_env(tmp_path, "manual_simulation")
    env.store.close()
    with risk_service(tmp_path / "risk") as (risk, _):
        api = TestClient(create_app(tmp_path, risk.base_url, env.cfg, clock=lambda: EXEC_NOW))
        assert api.get("/api/home").json()["decisions_off"] is False  # no scheduler has started
        scheduler.started(tmp_path, env.cfg, True, EXEC_NOW)
        assert api.get("/api/home").json()["decisions_off"] is True
        scheduler.started(tmp_path, env.cfg, False, EXEC_NOW)
        assert api.get("/api/home").json()["decisions_off"] is False


def test_home_never_reads_a_busy_price_database_as_no_data(tmp_path, monkeypatch):
    from candleisgreen.api import app as app_module
    env = build_env(tmp_path, "manual_simulation")
    env.store.close()
    with risk_service(tmp_path / "risk") as (risk, _):
        api = TestClient(create_app(tmp_path, risk.base_url, env.cfg, clock=lambda: EXEC_NOW))
        first = api.get("/api/home").json()["data"]["kind"]
        assert first in ("SYNTHETIC", "LIVE")

        class Busy:
            def __init__(self, *a, **k):
                raise RuntimeError("database is locked by another process")

        monkeypatch.setattr(app_module, "PointInTimeStore", Busy)
        assert api.get("/api/home").json()["data"]["kind"] == first  # the last answer is kept
        fresh = TestClient(create_app(tmp_path, risk.base_url, env.cfg, clock=lambda: EXEC_NOW))
        d = fresh.get("/api/home").json()["data"]
        assert d["kind"] == "BUSY" and "writing prices" in d["note"]


def test_home_lists_crypto_practice_holdings_with_the_stock_positions(tmp_path):
    from candleisgreen.markets.crypto_ledger import CryptoPractice
    from tests.test_crypto import BOOK, BOOK_NOW
    env = build_env(tmp_path, "auto_simulation")
    env.store.close()
    api = TestClient(create_app(tmp_path, "http://127.0.0.1:9", env.cfg, clock=lambda: EXEC_NOW))
    assert api.get("/api/home").json()["crypto_positions"] == []            # no practice account yet
    practice = CryptoPractice(tmp_path / "crypto_practice.sqlite", env.cfg.assets.crypto, env.cfg.execution.simulator_starting_equity_usd)
    assert practice.order("t-1", "buy", "BTC/USD", 500, BOOK, BOOK_NOW, {"BTC/USD": 60005})["status"] == "filled"
    [row] = api.get("/api/home").json()["crypto_positions"]
    assert row["symbol"] == "BTC/USD" and row["quantity"] > 0 and row["value"] == row["quantity"] * row["price"]


def test_home_adds_both_paper_accounts_and_lists_every_trade_and_no_trade_reason(tmp_path):
    from datetime import timedelta
    from candleisgreen.intraday.engine import Log
    from candleisgreen.markets.crypto_ledger import CryptoPractice
    from tests.test_crypto import BOOK, BOOK_NOW
    env = build_env(tmp_path, "auto_simulation")
    env.store.close()
    now = BOOK_NOW + timedelta(hours=1)
    api = TestClient(create_app(tmp_path, "http://127.0.0.1:9", env.cfg, clock=lambda: now))
    start = env.cfg.execution.simulator_starting_equity_usd
    home = api.get("/api/home").json()
    assert home["total"]["value"] == home["account"]["value"] + start and home["total"]["starting_value"] == 2 * start
    assert [p["name"] for p in home["total"]["parts"]] == ["Stocks", "Crypto"]
    practice = CryptoPractice(tmp_path / "crypto_practice.sqlite", env.cfg.assets.crypto, start)
    out = practice.order("t-1", "buy", "BTC/USD", 500, BOOK, BOOK_NOW, {"BTC/USD": 60005})
    qty = out["holdings"]["BTC/USD"]
    log = Log(tmp_path / "intraday.sqlite")
    log.add(BOOK_NOW + timedelta(minutes=30), "crypto_trend", "BTC/USD,ETH/USD", "check", {"account_value": 1, "prices": {"BTC/USD": 70000.0}})
    log.add(BOOK_NOW + timedelta(minutes=30), "crypto_trend", "ETH/USD", "no trade", {"reason": "past 7 days -2.00%, hold nothing"})
    log.add(BOOK_NOW - timedelta(days=3), "crypto_trend", "ETH/USD", "no trade", {"reason": "too old to show"})
    log.close()
    env.journal.record_decision_run(BOOK_NOW, 0, 0, BOOK_NOW)
    home = api.get("/api/home").json()
    [row] = home["crypto_positions"]
    assert row["price"] == 70000.0 and row["price_basis"] == "latest hourly check"
    crypto = home["total"]["parts"][1]["value"]
    assert abs(crypto - (out["cash"] + qty * 70000.0)) < 1e-6
    assert abs(home["total"]["value"] - (home["account"]["value"] + crypto)) < 1e-6
    assert not home["fx_positions"] and any("OANDA practice token" in n["text"] for n in home["needs_attention"])
    texts = [(a["account"], a["kind"], a["text"]) for a in home["activity"]]
    assert texts[0] == ("Crypto", "no trade", "ETH/USD: past 7 days -2.00%, hold nothing")       # newest first
    assert any(k == "trade" and t.startswith("Bought 500.00 USD of BTC/USD") for _, k, t in texts)
    assert any(a == "Stocks" and "scored no stocks" in t for a, _, t in texts)
    assert not any("too old" in t for _, _, t in texts)


def test_home_adds_the_forex_practice_account_once_it_has_traded(tmp_path):
    from datetime import timedelta
    from candleisgreen.markets.fx_ledger import FxPractice
    from tests.test_fx_trading import MIDS, TUESDAY
    env = build_env(tmp_path, "auto_simulation")
    env.store.close()
    start = env.cfg.execution.simulator_starting_equity_usd
    fx = FxPractice(tmp_path / "fx_practice.sqlite", env.cfg.assets.forex, start)
    assert fx.order("f-1", "USD_JPY", -2000, 149.99, 150.01, TUESDAY, MIDS)["status"] == "filled"
    fx.close()
    api = TestClient(create_app(tmp_path, "http://127.0.0.1:9", env.cfg, clock=lambda: TUESDAY + timedelta(minutes=5)))
    home = api.get("/api/home").json()
    assert [p["name"] for p in home["total"]["parts"]] == ["Stocks", "Crypto", "Forex"] and home["total"]["starting_value"] == 3 * start
    [row] = home["fx_positions"]
    assert row["symbol"] == "USD_JPY" and row["quantity"] == -2000 and row["value"] == -2000
    assert ("Forex", "trade", "Sold 2,000 USD against JPY at 149.99") in [(a["account"], a["kind"], a["text"]) for a in home["activity"]]


def test_home_says_when_the_price_record_is_too_short_for_stock_decisions(tmp_path, monkeypatch):
    from datetime import date
    from candleisgreen import jobs
    env = build_env(tmp_path, "auto_simulation")
    env.store.close()
    api = TestClient(create_app(tmp_path, "http://127.0.0.1:9", env.cfg, clock=lambda: EXEC_NOW))
    texts = [a["text"] for a in api.get("/api/home").json()["needs_attention"]]
    assert not any("year of prices" in t for t in texts)                  # the test record reaches back far enough
    monkeypatch.setattr(jobs, "history_state", lambda *a: ("short", date(2025, 10, 16)))
    api = TestClient(create_app(tmp_path, "http://127.0.0.1:9", env.cfg, clock=lambda: EXEC_NOW))
    texts = [a["text"] for a in api.get("/api/home").json()["needs_attention"]]
    assert any("year of prices" in t and "2025-10-16" in t for t in texts)
    # A busy database is not an answer: no claim either way until the record can be read (D-199).
    monkeypatch.setattr(jobs, "history_state", lambda *a: ("busy", date(2025, 10, 16)))
    api = TestClient(create_app(tmp_path, "http://127.0.0.1:9", env.cfg, clock=lambda: EXEC_NOW))
    texts = [a["text"] for a in api.get("/api/home").json()["needs_attention"]]
    assert not any("year of prices" in t for t in texts)


def test_reasoning_names_unknown_tickers_and_explains_crypto_with_its_rule(tmp_path):
    env = build_env(tmp_path, "auto_simulation")
    env.store.close()
    api = TestClient(create_app(tmp_path, "http://127.0.0.1:9", env.cfg, clock=lambda: EXEC_NOW))
    unknown = api.get("/api/reasoning", params={"symbol": "zzzz"}).json()
    assert unknown["status"] == "NOT AVAILABLE" and "ZZZZ is not in the price record" in unknown["reason"]
    btc = api.get("/api/reasoning", params={"symbol": "btc/usd"}).json()
    assert btc["status"] == "OK" and btc["kind"] == "crypto" and "never short" in btc["rule"].lower()
    other = api.get("/api/reasoning", params={"symbol": "DOGE/USD"}).json()
    assert other["status"] == "NOT AVAILABLE" and "is not traded" in other["reason"]
    assert api.get("/api/reasoning", params={"symbol": " "}).json()["reason"] == "Type a ticker"

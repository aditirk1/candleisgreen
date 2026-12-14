"""Continuous trading: US sessions, the two strategy rules, the engine end to end on the offline market
through the real risk service, approvals, expiry, the pattern day trader rule, crypto around the clock,
and that daily and intraday orders never run in each other's jobs."""
from datetime import date, datetime, timedelta, timezone

import pytest

from candleisgreen import scheduler
from candleisgreen.core.config import load_config
from candleisgreen.intraday import CRYPTO_TREND, MOMENTUM, engine
from candleisgreen.intraday.sessions import us_day, us_phase
from candleisgreen.intraday.strategies import Skip, Want, crypto_rebalance, momentum_entry, momentum_exit
from candleisgreen.operations import _journal
from tests.phase1_env import build_env, risk_service

UTC = timezone.utc
CFG = load_config()
M = CFG.intraday.momentum
FRI = date(2026, 11, 20)
ENTRY = datetime(2026, 11, 20, 20, 31, tzinfo=UTC)      # 15:31 New York time
EXIT = datetime(2026, 11, 20, 20, 58, tzinfo=UTC)       # 15:58


def ny(day, hh, mm):
    from candleisgreen.core.timeutil import local_to_utc
    return local_to_utc(day, f"{hh:02d}:{mm:02d}", "America/New_York")


def test_us_sessions_follow_new_york_time_and_early_closes():
    assert us_phase(ny(FRI, 5, 0), CFG) == "pre-market" and us_phase(ny(FRI, 3, 59), CFG) == "closed"
    assert us_phase(ny(FRI, 9, 30), CFG) == "regular" and us_phase(ny(FRI, 16, 0), CFG) == "after-hours"
    assert us_phase(ny(FRI, 20, 0), CFG) == "closed" and us_phase(ny(date(2026, 11, 21), 12, 0), CFG) == "closed"
    early = date(2026, 11, 27)                                                         # day after Thanksgiving, 13:00 close
    assert us_phase(ny(early, 13, 30), CFG) == "after-hours" and us_phase(ny(early, 17, 0), CFG) == "closed"


def test_momentum_enters_in_its_window_and_exits_before_the_close():
    d = us_day(FRI, CFG)
    assert momentum_entry(d, ny(FRI, 15, 29), M, 0.01, 100_000, 500.0, False, None) is None          # before the window
    w = momentum_entry(d, ny(FRI, 15, 30), M, 0.01, 100_000, 500.0, False, None)
    assert isinstance(w, Want) and w.side == "buy" and w.quantity == 8 and w.kind == "entry"           # 4% of 100,000 at 500
    assert momentum_entry(d, ny(FRI, 15, 30), M, 0.01, 100_000, 500.0, True, None) is None            # once a day
    neg = momentum_entry(d, ny(FRI, 15, 30), M, -0.01, 100_000, 500.0, False, None)
    assert isinstance(neg, Skip) and "Short entries are off" in neg.reason
    short = momentum_entry(d, ny(FRI, 15, 30), M.model_copy(update={"allow_short": True}), -0.01, 100_000, 500.0, False, None)
    assert short.side == "sell_short"
    assert momentum_exit(d, ny(FRI, 15, 50), M, 8, True) is None
    assert momentum_exit(d, ny(FRI, 15, 57), M, 8, True).side == "sell"
    assert momentum_exit(d, ny(FRI, 9, 31), M, -8, False).side == "buy_to_cover"                    # carried overnight
    early = us_day(date(2026, 11, 27), CFG)                                                          # windows follow the early close
    assert momentum_entry(early, ny(date(2026, 11, 27), 12, 30), M, 0.01, 100_000, 500.0, False, None).side == "buy"


def test_crypto_trend_holds_its_target_only_while_the_week_is_up():
    c = CFG.intraday.crypto_trend
    now = datetime(2026, 11, 28, 2, 30, tzinfo=UTC)
    target = c.target_weight * 100_000 / 60_000                                                       # coins at the target
    buy = crypto_rebalance("BTC/USD", now, c, 60_000.0, 55_000.0, 0.0, 100_000.0)
    assert buy.side == "buy" and buy.quantity == pytest.approx(target)
    assert crypto_rebalance("BTC/USD", now, c, 60_000.0, 55_000.0, target * 0.96, 100_000.0) is None  # inside the band
    sell = crypto_rebalance("BTC/USD", now, c, 60_000.0, 65_000.0, target, 100_000.0)
    assert sell.side == "sell" and sell.quantity == target                                          # all of it, never short
    assert crypto_rebalance("BTC/USD", now, c, 60_000.0, 65_000.0, 0.0, 100_000.0) is None
    assert isinstance(crypto_rebalance("BTC/USD", now, c, None, 55_000.0, 0.0, 100_000.0), Skip)


@pytest.fixture
def market(tmp_path):
    env = build_env(tmp_path, "auto_simulation")
    env.store.close()
    env.journal.close()
    return env


def with_cfg(env, risk_url, mode="auto_simulation", **momentum):
    m = env.cfg.intraday.momentum.model_copy(update={"symbol": "BIGX", "allow_short": True, "target_weight": 0.02, **momentum})
    return env.cfg.model_copy(update={"execution": env.cfg.execution.model_copy(update={"risk_service_url": risk_url, "mode": mode}),
                                      "intraday": env.cfg.intraday.model_copy(update={"momentum": m})})


def momentum_rows(tmp_path, cfg):
    j = _journal(tmp_path, cfg)
    try:
        return [p for p in j.proposals() if p.model_id == MOMENTUM], j.positions(), j.fills()
    finally:
        j.close()


def test_a_full_day_in_auto_simulation_goes_through_the_risk_service(tmp_path, market):
    with risk_service(tmp_path / "risk") as (risk, _):
        cfg = with_cfg(market, risk.base_url)
        first = engine.tick(ENTRY, tmp_path, cfg, fake=True)
        assert first["executed"][MOMENTUM]["submitted"] == 1 and first["executed"][MOMENTUM]["venue"] == "SIMULATION"
        assert engine.tick(ENTRY + timedelta(minutes=1), tmp_path, cfg, fake=True)["proposed"] == []      # one entry a day
        assert engine.tick(EXIT, tmp_path, cfg, fake=True)["executed"][MOMENTUM]["submitted"] == 1
    rows, positions, fills = momentum_rows(tmp_path, cfg)
    assert [p.status for p in rows] == ["filled", "filled"] and positions == {}
    assert len(fills) == 2 and {f["venue"] for f in fills} == {"SIMULATION"}


def test_manual_mode_waits_for_approval_then_the_exit_follows_the_approved_entry(tmp_path, market):
    with risk_service(tmp_path / "risk") as (risk, _):
        cfg = with_cfg(market, risk.base_url, mode="manual_simulation")
        out = engine.tick(ENTRY, tmp_path, cfg, fake=True)
        assert out["proposed"] and MOMENTUM not in out["executed"]
        pid = out["proposed"][0]["proposal_id"]
        j = _journal(tmp_path, cfg)
        j.approve(pid, "user:aditi", ENTRY + timedelta(minutes=2))
        j.close()
        assert engine.tick(ENTRY + timedelta(minutes=3), tmp_path, cfg, fake=True)["executed"][MOMENTUM]["submitted"] == 1
        engine.tick(EXIT, tmp_path, cfg, fake=True)
    rows, positions, _ = momentum_rows(tmp_path, cfg)
    assert positions == {} and rows[-1].status == "filled"
    j = _journal(tmp_path, cfg)
    actors = [r["actor"] for r in j.audit.records() if r["event_type"] == "proposal_approved"]
    j.close()
    assert actors == ["user:aditi", "system:approved_with_entry"]


def test_an_unapproved_intraday_proposal_expires(tmp_path, market):
    with risk_service(tmp_path / "risk") as (risk, _):
        cfg = with_cfg(market, risk.base_url, mode="manual_simulation")
        engine.tick(ENTRY, tmp_path, cfg, fake=True)
        out = engine.tick(ENTRY + timedelta(minutes=cfg.intraday.proposal_ttl_minutes), tmp_path, cfg, fake=True)
    assert out["expired"] == 1
    rows, positions, _ = momentum_rows(tmp_path, cfg)
    assert rows[0].status == "expired" and positions == {}


def test_the_pattern_day_trader_rule_stops_a_fourth_day_trade(tmp_path, market):
    with risk_service(tmp_path / "risk") as (risk, _):
        cfg = with_cfg(market, risk.base_url)
        cfg = cfg.model_copy(update={"intraday": cfg.intraday.model_copy(update={"pdt_min_equity_usd": 10_000_000})})
        for day in (date(2026, 11, 17), date(2026, 11, 18), date(2026, 11, 19)):
            j = _journal(tmp_path, cfg)
            from candleisgreen.core.schemas import Fill, Side, Venue
            for side in (Side.BUY, Side.SELL):
                j.record_fill(Fill(client_order_id=f"x-{day}-{side.value}", asset_id="iid-x", side=side, quantity=1, price=10.0,
                                   venue=Venue.SIMULATION, filled_at=ny(day, 11, 0), fill_seq=0, arrival_mid=10.0))
            j.close()
        out = engine.tick(ENTRY, tmp_path, cfg, fake=True)
    assert out["proposed"] == [] and "pattern day trader" in out["skipped"][0]["reason"]


def test_the_engine_does_nothing_outside_the_regular_session_for_stocks_and_in_research_mode(tmp_path, market):
    cfg = with_cfg(market, "http://127.0.0.1:9")
    for t in (ny(FRI, 5, 0), ny(FRI, 17, 0), ny(date(2026, 11, 21), 12, 0)):
        out = engine.tick(t, tmp_path, cfg, fake=True)
        assert out["proposed"] == [] and out["us_phase"] != "regular"
    research = cfg.model_copy(update={"execution": cfg.execution.model_copy(update={"mode": "research"})})
    assert engine.tick(ENTRY, tmp_path, research, fake=True)["ran"] is False


def test_daily_jobs_leave_intraday_proposals_alone(tmp_path, market):
    from candleisgreen.trading import expire_unapproved
    cfg = with_cfg(market, "http://127.0.0.1:9", mode="manual_simulation")
    engine.tick(ENTRY, tmp_path, cfg, fake=True)
    j = _journal(tmp_path, cfg)
    try:
        assert expire_unapproved(j, FRI, ENTRY + timedelta(minutes=1)) == 0
        assert [p.status for p in j.proposals() if p.model_id == MOMENTUM] == ["proposed"]
    finally:
        j.close()


class CryptoStub:
    """Alpaca's documented crypto shapes with invented values: a book stamped at the tick, closes a week ago."""
    def __init__(self, now, mids, past):
        self.now, self.mids, self.past = now, mids, past

    def latest_orderbooks(self, symbols):
        t = self.now.strftime("%Y-%m-%dT%H:%M:%SZ")
        return {s: {"t": t, "b": [{"p": m * 0.9999, "s": 100}], "a": [{"p": m * 1.0001, "s": 100}]}
                for s, m in self.mids.items() if s in symbols}

    def daily_bars(self, symbols, start, end):
        return {s: [{"t": f"{end}T00:00:00Z", "c": c}] for s, c in self.past.items()}


@pytest.mark.documented_shape
def test_crypto_trades_around_the_clock_in_the_practice_account(tmp_path):
    from candleisgreen.markets.crypto_ledger import CryptoPractice
    cfg = CFG.model_copy(update={"execution": CFG.execution.model_copy(update={"mode": "auto_simulation"}),
                                 "intraday": CFG.intraday.model_copy(update={"momentum": CFG.intraday.momentum.model_copy(update={"enabled": False})})})
    practice = CryptoPractice(tmp_path / "crypto_practice.sqlite", cfg.assets.crypto, 100_000)
    sunday = datetime(2026, 11, 22, 3, 0, tzinfo=UTC)                                  # markets for stocks are closed
    up = CryptoStub(sunday, {"BTC/USD": 60_000.0, "ETH/USD": 3_000.0}, {"BTC/USD": 55_000.0, "ETH/USD": 3_100.0})
    out = engine.tick(sunday, tmp_path, cfg, fake=False, deps=engine.Deps(crypto=up, practice=practice))
    assert [(p["symbol"], p["side"]) for p in out["proposed"]] == [("BTC/USD", "buy")]          # ETH's week is down, no position
    assert list(out["executed"][CRYPTO_TREND].values()) == ["filled"]
    cash, holdings = practice.state()
    assert holdings["BTC/USD"] * 60_000 == pytest.approx(cfg.intraday.crypto_trend.target_weight * 100_000, rel=0.01)
    later = sunday + timedelta(minutes=30)
    assert engine.tick(later, tmp_path, cfg, fake=False, deps=engine.Deps(crypto=CryptoStub(later, up.mids, up.past), practice=practice))["proposed"] == []
    turn = sunday + timedelta(hours=1)
    down = CryptoStub(turn, {"BTC/USD": 50_000.0, "ETH/USD": 3_000.0}, {"BTC/USD": 55_000.0, "ETH/USD": 3_100.0})
    out = engine.tick(turn, tmp_path, cfg, fake=False, deps=engine.Deps(crypto=down, practice=practice))
    assert [(p["symbol"], p["side"]) for p in out["proposed"]] == [("BTC/USD", "sell")]
    left = practice.state()[1].get("BTC/USD", 0.0)
    assert 0.0 <= left and left * 50_000 < 0.01                                        # never short, under a cent left
    log = engine.Log(tmp_path / "intraday.sqlite")
    events = [(e["symbol"], e["event"], e.get("reason", "")) for e in log.since(sunday)]
    assert log.latest(CRYPTO_TREND, "check")["prices"]["BTC/USD"] == pytest.approx(50_000.0)
    log.close()
    # Every check saves why each pair did not trade, for the Home activity list.
    eth = [r for s, e, r in events if s == "ETH/USD" and e == "no trade"]
    assert len(eth) == 2 and all("hold nothing" in r and "Already there, no trade" in r for r in eth)


@pytest.mark.documented_shape
def test_crypto_in_manual_mode_waits_for_approval(tmp_path):
    from candleisgreen.markets.crypto_ledger import CryptoPractice
    cfg = CFG.model_copy(update={"intraday": CFG.intraday.model_copy(update={"momentum": CFG.intraday.momentum.model_copy(update={"enabled": False})}),
                                 "execution": CFG.execution.model_copy(update={"mode": "manual_simulation"})})
    practice = CryptoPractice(tmp_path / "crypto_practice.sqlite", cfg.assets.crypto, 100_000)
    now = datetime(2026, 11, 22, 3, 0, tzinfo=UTC)
    stub = CryptoStub(now, {"BTC/USD": 60_000.0}, {"BTC/USD": 55_000.0})
    out = engine.tick(now, tmp_path, cfg, fake=False, deps=engine.Deps(crypto=stub, practice=practice))
    assert out["proposed"] and CRYPTO_TREND not in out["executed"] and practice.state()[1] == {}
    j = _journal(tmp_path, cfg)
    j.approve(out["proposed"][0]["proposal_id"], "user:aditi", now + timedelta(minutes=1))
    j.close()
    later = now + timedelta(minutes=2)
    out = engine.tick(later, tmp_path, cfg, fake=False, deps=engine.Deps(crypto=CryptoStub(later, stub.mids, stub.past), practice=practice))
    assert list(out["executed"][CRYPTO_TREND].values()) == ["filled"] and practice.state()[1]["BTC/USD"] > 0


def test_continuous_trading_runs_only_in_the_trading_scheduler():
    assert scheduler.continuous_jobs(CFG, data_only=True) == []
    assert scheduler.continuous_jobs(CFG, data_only=False) == [("intraday", CFG.intraday.tick_seconds)]


def test_targets_stay_inside_the_hard_limits():
    from pydantic import ValidationError
    raw = CFG.model_dump()
    raw["intraday"]["momentum"]["target_weight"] = CFG.risk.hard_limits.max_position_pct_equity + 0.01
    with pytest.raises(ValidationError):
        type(CFG).model_validate(raw)


def test_the_history_test_charges_costs_and_follows_the_rule():
    from candleisgreen.intraday.backtest import evaluate
    cfg = CFG.model_copy(update={"intraday": CFG.intraday.model_copy(update={"momentum": M.model_copy(update={"backtest_cost_bps_round_trip": 2.0})})})

    def session(d, path):
        """Minute bars: `path` maps minutes after the open to a price, held until the next point."""
        start = ny(d, 9, 30)
        n = int((us_day(d, CFG).close - start).total_seconds() // 60)
        out, price = [], None
        for k in range(n):
            price = path[k] if k in path else price
            out.append({"t": (start + timedelta(minutes=k)).strftime("%Y-%m-%dT%H:%M:%SZ"), "c": price})
        return out
    up = session(date(2026, 11, 16), {0: 101.0, 330: 102.0, 380: 103.02})             # +1% at 10:00, +1% in the last half hour
    down = session(date(2026, 11, 17), {0: 99.0, 330: 99.0, 380: 98.0})                # negative signal: no trade, long only
    out = evaluate([(date(2026, 11, 16), 100.0, up), (date(2026, 11, 17), 100.0, down)], cfg)
    assert out["trades"] == 1 and out["by_year"]["2026"]["trades"] == 1
    one = evaluate([(date(2026, 11, 16), 100.0, up)] * 2, cfg)
    assert one["mean_bps"] == pytest.approx(100 - 2, abs=1e-6)                           # 1% less 2 bps
    assert "Research only" in out["label"]


def test_the_history_test_runs_on_the_offline_market(tmp_path):
    from candleisgreen.intraday.backtest import run
    from candleisgreen.sources.alpaca_fake import FakeAlpacaTransport
    cfg = CFG.model_copy(update={"intraday": CFG.intraday.model_copy(update={"momentum": M.model_copy(update={"symbol": "BIGX", "allow_short": True})})})
    now = datetime(2026, 11, 21, tzinfo=UTC)
    out = run(tmp_path, cfg, FakeAlpacaTransport(now=now), date(2026, 10, 1), date(2026, 11, 20), now, progress=lambda s: None)
    assert out["sessions"] >= 30 and out["trades"] >= 30 and (tmp_path / "intraday" / "momentum_backtest.json").exists()


def test_the_orders_screen_shows_continuous_trading_and_home_flags_waiting_proposals(tmp_path, market):
    from fastapi.testclient import TestClient
    from candleisgreen.api.app import create_app
    cfg = with_cfg(market, "http://127.0.0.1:9", mode="manual_simulation")
    engine.tick(ENTRY, tmp_path, cfg, fake=True)
    api = TestClient(create_app(tmp_path, "http://127.0.0.1:9", cfg, clock=lambda: ENTRY + timedelta(minutes=1)))
    ex = api.get("/api/execution").json()
    c = ex["continuous"]
    assert c["us_phase"] == "regular" and len(c["approval_queue"]) == 1 and c["approval_queue"][0]["symbol"] == "BIGX"
    assert {s["model"] for s in c["strategies"]} == {MOMENTUM, CRYPTO_TREND, "fx_trend"} and "Gao" in c["strategies"][0]["source"]
    assert all(r["model"].split()[0] != MOMENTUM for r in ex["approval_queue"])                  # kept out of the daily queue
    texts = [a["text"] for a in api.get("/api/home").json()["needs_attention"]]
    assert any("continuous trading proposals wait" in t for t in texts)
    assert api.post(f"/api/proposals/{c['approval_queue'][0]['proposal_id']}/approve").status_code == 200


def test_crypto_keeps_its_holding_while_the_price_sits_near_last_weeks():
    """On 2026-12-14 a zero band bought and sold five times in 12 hours (D-198)."""
    from candleisgreen.intraday.strategies import crypto_rebalance
    c = CFG.intraday.crypto_trend
    now = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)
    assert crypto_rebalance("BTC/USD", now, c, 100.5, 100.0, 0.0, 100_000) is None          # +0.5%: no buy
    assert crypto_rebalance("BTC/USD", now, c, 99.5, 100.0, 5.0, 100_000) is None           # -0.5%: no sale
    assert crypto_rebalance("BTC/USD", now, c, 102.0, 100.0, 0.0, 100_000).side == "buy"
    assert crypto_rebalance("BTC/USD", now, c, 98.0, 100.0, 5.0, 100_000).side == "sell"


def test_a_crypto_sale_never_sells_more_coin_than_is_held():
    from candleisgreen.markets.crypto import CryptoSimulator
    from tests.test_crypto import BOOK, BOOK_NOW
    # 0.1 coin priced at the top bid is 6,000 USD, but the top bid holds only 0.05, so walking the book
    # to 6,000 USD comes to 0.100008 coin. Only the 0.1 held is sold.
    sim = CryptoSimulator(CFG.assets.crypto, cash=0.0, holdings={"BTC/USD": 0.1})
    status, _, fill = sim.order("sell", "BTC/USD", 6000.0, BOOK, BOOK_NOW, 6000.0, {"BTC/USD": 60005.0})
    assert status == "filled" and fill.quantity == 0.1 and "BTC/USD" not in sim.holdings

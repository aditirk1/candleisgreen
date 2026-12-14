"""Forex practice trading: currency trend in a simulated account priced from OANDA practice (D-196).
The OANDA client here is a stand-in with invented prices. No order method exists on the real client."""
from datetime import datetime, timedelta, timezone

import pytest

from candleisgreen.core.config import load_config
from candleisgreen.intraday import FX_TREND, engine
from candleisgreen.intraday.sessions import fx_open
from candleisgreen.intraday.strategies import Skip, Want, fx_rebalance
from candleisgreen.markets.fx_ledger import FxPractice
from candleisgreen.sources import oanda

UTC = timezone.utc
CFG = load_config()
F = CFG.intraday.fx_trend
AUTO = CFG.model_copy(update={"execution": CFG.execution.model_copy(update={"mode": "auto_simulation"}),
                              "intraday": CFG.intraday.model_copy(update={
                                  "momentum": CFG.intraday.momentum.model_copy(update={"enabled": False}),
                                  "crypto_trend": CFG.intraday.crypto_trend.model_copy(update={"enabled": False})})})
TUESDAY = datetime(2026, 12, 15, 15, 0, tzinfo=UTC)            # 10:00 New York


class OandaStub:
    """Answers like OANDA practice: tradeable bid and ask now, and the close a year ago."""
    def __init__(self, now, mids, past, spread=0.0001, tradeable=True):
        self.now, self.mids, self.past, self.spread, self.tradeable = now, mids, past, spread, tradeable

    def pricing(self):
        t = self.now.strftime("%Y-%m-%dT%H:%M:%S.000000000Z")
        return {i: {"bid": m - self.spread / 2 * (100 if i.endswith("JPY") else 1), "ask": m + self.spread / 2 * (100 if i.endswith("JPY") else 1),
                    "time": t, "tradeable": self.tradeable} for i, m in self.mids.items()}

    def daily_mid_closes(self, instrument, start, end):
        return [(end - timedelta(hours=3), self.past[instrument])] if instrument in self.past else []


MIDS = {"EUR_USD": 1.10, "GBP_USD": 1.30, "USD_JPY": 150.0, "AUD_USD": 0.66, "USD_CAD": 1.36, "USD_CHF": 0.88}


def test_the_currency_week_runs_sunday_evening_to_friday_evening_new_york_time():
    assert fx_open(TUESDAY, CFG)
    assert not fx_open(datetime(2026, 12, 19, 15, 0, tzinfo=UTC), CFG)             # Saturday
    assert not fx_open(datetime(2026, 12, 20, 21, 59, tzinfo=UTC), CFG)            # Sunday 16:59 New York
    assert fx_open(datetime(2026, 12, 20, 22, 0, tzinfo=UTC), CFG)                 # Sunday 17:00
    assert fx_open(datetime(2026, 12, 18, 21, 59, tzinfo=UTC), CFG)                # Friday 16:59
    assert not fx_open(datetime(2026, 12, 18, 22, 0, tzinfo=UTC), CFG)             # Friday 17:00


def test_the_rule_goes_long_after_a_rising_year_short_after_a_falling_one_and_explains_no_trade():
    out, why = fx_rebalance("EUR_USD", TUESDAY, F, 1.10, 1.00, 0, 100_000, 1.10)
    assert isinstance(out, Want) and out.side == "buy" and out.quantity == round(2000 / 1.10) and "+10.00%" in why
    out, why = fx_rebalance("EUR_USD", TUESDAY, F, 0.90, 1.00, 0, 100_000, 0.90)
    assert isinstance(out, Want) and out.side == "sell" and "hold it short" in why
    out, why = fx_rebalance("EUR_USD", TUESDAY, F, 1.10, 1.00, 1818, 100_000, 1.10)
    assert out is None and why.endswith("Already there, no trade")
    no_short = F.model_copy(update={"allow_short": False})
    out, why = fx_rebalance("EUR_USD", TUESDAY, no_short, 0.90, 1.00, 0, 100_000, 0.90)
    assert out is None and "hold nothing" in why
    out, why = fx_rebalance("EUR_USD", TUESDAY, F, 1.004, 1.00, 1818, 100_000, 1.004)
    assert out is None and "keep what is held" in why                          # inside the band nothing flips
    out, why = fx_rebalance("EUR_USD", TUESDAY, F, 1.10, None, 0, 100_000, 1.10)
    assert isinstance(out, Skip) and "a year ago" in why


@pytest.mark.documented_shape
def test_forex_trades_in_the_practice_account_and_saves_every_reason(tmp_path):
    practice = FxPractice(tmp_path / "fx_practice.sqlite", CFG.assets.forex, 100_000)
    past = {**MIDS, "EUR_USD": 1.00, "USD_JPY": 160.0}                 # EUR rose, yen strengthened, the rest flat
    stub = OandaStub(TUESDAY, MIDS, past)
    out = engine.tick(TUESDAY, tmp_path, AUTO, fake=False, deps=engine.Deps(fx=stub, fx_practice=practice))
    assert sorted((p["symbol"], p["side"]) for p in out["proposed"]) == [("EUR_USD", "buy"), ("USD_JPY", "sell")]
    assert set(out["executed"][FX_TREND].values()) == {"filled"}
    cash, positions = practice.state()
    assert positions["EUR_USD"][0] * 1.10 == pytest.approx(2000, rel=0.01)
    assert positions["USD_JPY"][0] == pytest.approx(-2000, rel=0.01)          # short dollars against yen, 2% of the account
    log = engine.Log(tmp_path / "intraday.sqlite")
    flat = [e for e in log.since(TUESDAY) if e["event"] == "no trade" and e["symbol"] == "GBP_USD"]
    assert flat and "+0.00%, within 1.00% of a year ago, so keep what is held" in flat[0]["reason"]
    log.close()
    # Within the hour nothing new is checked. On the weekend nothing trades and the closure is noted once.
    later = TUESDAY + timedelta(minutes=30)
    assert engine.tick(later, tmp_path, AUTO, fake=False, deps=engine.Deps(fx=OandaStub(later, MIDS, past), fx_practice=practice))["proposed"] == []
    sat = datetime(2026, 12, 19, 15, 0, tzinfo=UTC)
    for k in range(3):
        when = sat + timedelta(hours=k)
        assert engine.tick(when, tmp_path, AUTO, fake=False, deps=engine.Deps(fx=OandaStub(when, MIDS, past), fx_practice=practice))["proposed"] == []
    log = engine.Log(tmp_path / "intraday.sqlite")
    assert [e["event"] for e in log.since(sat)] == ["closed"]
    log.close()


@pytest.mark.documented_shape
def test_a_wide_or_stale_price_blocks_the_trade(tmp_path):
    practice = FxPractice(tmp_path / "fx_practice.sqlite", CFG.assets.forex, 100_000)
    past = {**MIDS, "EUR_USD": 1.00}
    wide = OandaStub(TUESDAY, MIDS, past, spread=0.0010)                     # 10 pips, over the 3 pip limit
    out = engine.tick(TUESDAY, tmp_path, AUTO, fake=False, deps=engine.Deps(fx=wide, fx_practice=practice))
    assert list(out["executed"][FX_TREND].values()) == ["blocked"] and practice.state()[1] == {}
    stale = OandaStub(TUESDAY - timedelta(minutes=5), MIDS, past)
    later = TUESDAY + timedelta(hours=1)
    out = engine.tick(later, tmp_path, AUTO, fake=False, deps=engine.Deps(fx=stale, fx_practice=practice))
    assert out["proposed"] == [] and practice.state()[1] == {}


def test_the_practice_ledger_survives_a_restart_and_refuses_a_reused_order_id(tmp_path):
    from candleisgreen.markets.crypto_ledger import OrderIdReusedError
    a = FxPractice(tmp_path / "fx.sqlite", CFG.assets.forex, 100_000)
    first = a.order("o-1", "EUR_USD", 1000, 1.0999, 1.1001, TUESDAY, MIDS)
    assert first["status"] == "filled" and a.order("o-1", "EUR_USD", 1000, 1.0999, 1.1001, TUESDAY, MIDS)["duplicate"]
    with pytest.raises(OrderIdReusedError):
        a.order("o-1", "EUR_USD", 2000, 1.0999, 1.1001, TUESDAY, MIDS)
    a.close()
    b = FxPractice(tmp_path / "fx.sqlite", CFG.assets.forex, 100_000)
    assert b.state()[1]["EUR_USD"] == (1000, 1.1001)
    closed = b.order("o-2", "EUR_USD", -1000, 1.1099, 1.1101, TUESDAY, MIDS)
    assert closed["status"] == "filled" and b.state()[0] == pytest.approx(100_000 + 1000 * (1.1099 - 1.1001))


def test_forex_stays_off_without_a_token_or_a_confirmed_license(tmp_path, monkeypatch):
    monkeypatch.delenv("OANDA_PRACTICE_TOKEN", raising=False)
    out = engine.tick(TUESDAY, tmp_path, AUTO, fake=False, deps=engine.Deps())
    assert any("OANDA practice not set up" in s["reason"] for s in out["skipped"])
    monkeypatch.setenv("OANDA_PRACTICE_TOKEN", "x")
    monkeypatch.setenv("OANDA_PRACTICE_ACCOUNT_ID", "y")
    out = engine.tick(TUESDAY, tmp_path, AUTO, fake=False, deps=engine.Deps())
    assert any("oanda_practice" in s["reason"] for s in out["skipped"])            # the license is still unverified


def test_the_oanda_client_has_no_order_methods():
    names = {n for n in dir(oanda.OandaPractice) if not n.startswith("_")}
    assert names == {"instruments", "candles", "daily_mid_closes", "pricing"}
    assert not any(w in n.lower() for n in names for w in ("order", "trade", "position", "close_"))

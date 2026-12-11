"""Missing daily bars: each gets a reason, sessions get a state, and repair is bounded.

A stub market in Alpaca's documented shape with invented values. One symbol per case:
AAA trades every day. OTCX is on OTC. NTR is not tradable. THIN never trades. NEWL is listed on day 2.
FLK misses its first request on day 2 and is found by the repair. GONE stops trading on day 2.
"""
from datetime import date, datetime, timezone

import pytest

from candleisgreen import jobs
from candleisgreen.core.config import load_config
from candleisgreen.data import coverage
from candleisgreen.data.instruments import InstrumentMaster
from candleisgreen.data.pit_store import PointInTimeStore
from candleisgreen.sources import recorder
from candleisgreen.sources.alpaca import ASSETS_PATH, BARS_PATH, AlpacaData

pytestmark = pytest.mark.documented_shape
UTC = timezone.utc
CFG = load_config()
D1, D2 = date(2026, 11, 19), date(2026, 11, 20)


def asset(sym, exch="NYSE", tradable=True):
    return {"id": f"id-{sym}", "symbol": sym, "exchange": exch, "status": "active", "tradable": tradable, "name": f"{sym} Inc"}


class Market:
    synthetic = False

    def __init__(self):
        self.day = D1
        self.flk_requests = 0

    def get(self, base, path, params):
        if path == ASSETS_PATH:
            if params["status"] == "inactive":
                return []
            out = [asset("AAA"), asset("OTCX", "OTC"), asset("NTR", tradable=False), asset("THIN"), asset("FLK", "NASDAQ"), asset("GONE")]
            return out + ([asset("NEWL", "NASDAQ")] if self.day == D2 else [])
        if path == BARS_PATH:
            syms = params["symbols"].split(",")
            day = params["start"]
            trades = {"AAA", "FLK", "GONE"} if day == D1.isoformat() else {"AAA"}
            if day == D2.isoformat() and "FLK" in syms:
                self.flk_requests += 1
                if self.flk_requests > 1:
                    trades = trades | {"FLK"}
            return {"bars": {s: [{"t": f"{day}T05:00:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 10}] for s in syms if s in trades},
                    "next_page_token": None}
        return {"corporate_actions": {}, "next_page_token": None}


def setup(tmp_path):
    store = PointInTimeStore(tmp_path / "pit.duckdb")
    master = InstrumentMaster(store.connection)
    m = Market()
    data = AlpacaData(m, CFG.sources.alpaca, CFG.sources.recorder.close_time_local)
    recorder.record_session(D1, data, store, master, datetime(2026, 11, 19, 22, tzinfo=UTC), CFG)
    m.day = D2
    recorder.record_session(D2, data, store, master, datetime(2026, 11, 20, 22, tzinfo=UTC), CFG)
    return store, master, data, m


def test_each_missing_symbol_gets_a_reason(tmp_path):
    store, master, _, _ = setup(tmp_path)
    first = coverage.classify(store, master, CFG, D1)
    assert first == {"OTCX": "outside_feed", "NTR": "not_tradable", "THIN": "unexplained"}  # no history yet to judge THIN
    second = coverage.classify(store, master, CFG, D2)
    assert second == {"OTCX": "outside_feed", "NTR": "not_tradable", "THIN": "no_recent_trading",
                      "NEWL": "new_listing", "FLK": "unexplained", "GONE": "unexplained"}
    store.close()


def test_repair_is_bounded_finds_late_bars_and_reconciles(tmp_path):
    store, master, data, m = setup(tmp_path)
    assert coverage.session(store, master, CFG, D2).state == "incomplete"
    now = datetime(2026, 11, 21, 15, tzinfo=UTC)
    out = coverage.repair(data, store, master, CFG, now)
    d2 = next(r for r in out if r["session"] == "2026-11-20")
    assert d2["requested"] == 2 and d2["found"] == 1                                   # FLK found, GONE still missing
    flk = master.instrument_for_symbol("FLK")
    bar = [o for o in store.unsafe_all(flk, "close") if o.event_time.date() == D2][0]
    assert bar.first_usable_at == now                                                   # a late bar is never usable earlier
    cov = coverage.session(store, master, CFG, D2)
    assert cov.unexplained == ["GONE"] and cov.attempts == 1 and cov.state == "incomplete"
    for _ in range(CFG.sources.recorder.repair_max_attempts):
        coverage.repair(data, store, master, CFG, now)
    cov = coverage.session(store, master, CFG, D2)
    assert cov.state == "reconciled" and cov.attempts == CFG.sources.recorder.repair_max_attempts
    assert all(r["session"] != "2026-11-20" for r in coverage.repair(data, store, master, CFG, now))  # no further requests
    assert [r["collection_mode"] for r in master.completeness(D2)] == ["live", "repair-1", "repair-2", "repair-3"]
    store.close()


def test_a_session_with_only_explained_gaps_is_reconciled_without_requests(tmp_path):
    store, master, data, m = setup(tmp_path)
    before = m.flk_requests
    cov = coverage.report(store, master, CFG)
    assert [c.session_date for c in cov] == [D1, D2]
    assert cov[0].reasons == {"outside_feed": 1, "not_tradable": 1, "unexplained": 1}
    assert m.flk_requests == before
    store.close()


def test_the_coverage_command_reports_without_touching_the_source(tmp_path):
    store, master, _, _ = setup(tmp_path)
    store.close()
    out = jobs.run("coverage", tmp_path, fake=True, now=datetime(2026, 11, 21, tzinfo=UTC))
    states = {s["session_date"]: s["state"] for s in out["sessions"]}
    assert states == {"2026-11-19": "incomplete", "2026-11-20": "incomplete"}


def test_the_api_and_home_health_report_coverage(tmp_path):
    from fastapi.testclient import TestClient
    from candleisgreen.api.app import create_app
    store, _, _, _ = setup(tmp_path)
    store.close()
    api = TestClient(create_app(tmp_path, "http://127.0.0.1:9", CFG, clock=lambda: datetime(2026, 11, 21, 15, tzinfo=UTC)))
    out = api.get("/api/coverage").json()
    d2 = out["sessions"][-1]
    assert d2["session_date"] == "2026-11-20" and d2["state"] == "incomplete" and d2["unexplained"] == ["FLK", "GONE"]
    assert d2["reasons"] == {"outside_feed": 1, "not_tradable": 1, "no_recent_trading": 1, "new_listing": 1, "unexplained": 2}
    health = {h["part"]: h for h in api.get("/api/home").json()["system_health"]}
    assert health["Price coverage"]["status"] == "INCOMPLETE" and "1 of 7 symbols have a bar" in health["Price coverage"]["detail"]

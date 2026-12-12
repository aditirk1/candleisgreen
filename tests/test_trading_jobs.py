"""Trading jobs to the data-job standard: execution and the pre-open check copy what they read and leave
the price database free during network calls, the decision records the session first, the website and
scheduler share one mode, the US recording follows New York time, and the paper account check only reads."""
import subprocess
import sys
from datetime import date, datetime, timezone

import pytest

from candleisgreen import operations, scheduler
from candleisgreen.broker.paper_check import ReadOnly, check
from candleisgreen.core.config import load_config
from candleisgreen.data.snapshot import memory_copy
from tests.phase1_env import ROOT, build_env, risk_service

UTC = timezone.utc
CFG = load_config()
DECIDE_AT = datetime(2026, 11, 19, 21, 31, tzinfo=UTC)
EXECUTE_AT = datetime(2026, 11, 20, 14, 36, tzinfo=UTC)


def can_write_from_another_process(path) -> bool:
    r = subprocess.run([sys.executable, "-c", f"import duckdb; duckdb.connect({str(path)!r}).close()"], capture_output=True)
    return r.returncode == 0


def env_for(tmp_path, mode):
    env = build_env(tmp_path, mode)
    env.store.close()
    env.journal.close()
    return env


def test_execution_leaves_the_database_free_while_it_fetches_quotes(tmp_path):
    from candleisgreen.sources.alpaca_fake import FakeAlpacaTransport
    from candleisgreen.sources.alpaca_quotes import AlpacaQuotes
    env = env_for(tmp_path, "auto_simulation")
    checks = []

    class Probe:
        def __init__(self, inner):
            self.inner = inner

        def snapshot(self, symbol, instrument_id, now):
            if not checks:
                checks.append(can_write_from_another_process(tmp_path / "pit.duckdb"))
            return self.inner.snapshot(symbol, instrument_id, now)
    with risk_service(tmp_path / "risk") as (risk, _):
        cfg = env.cfg.model_copy(update={"execution": env.cfg.execution.model_copy(update={"risk_service_url": risk.base_url})})
        operations.decide(DECIDE_AT, tmp_path, cfg, fake=True)
        quotes = Probe(AlpacaQuotes(FakeAlpacaTransport(now=EXECUTE_AT), cfg.sources.alpaca))
        e = operations.execute(EXECUTE_AT, tmp_path, cfg, fake=True, quotes=quotes)
    assert e["submitted"] >= 1 and checks == [True]


def test_the_memory_copy_reads_like_the_file_and_leaves_out_superseded_rows(tmp_path):
    from candleisgreen.data.db import open_db
    env = env_for(tmp_path, "auto_simulation")
    with open_db(tmp_path, env.cfg) as (store, master):
        iid = master.instruments()[0]["instrument_id"]
        last = store.unsafe_all(iid, "close")[-1]
        store.connection.execute("INSERT INTO superseded VALUES (?, 'replacement-not-stored', 'test', 0)", [last.observation_id]).fetchall()
        want = [(o.event_time, o.value) for o in store.as_of(DECIDE_AT).series(iid, "close")]
        sym = master.symbols(iid)
    mem, mmaster = memory_copy(tmp_path, env.cfg, [iid])
    try:
        got = mem.as_of(DECIDE_AT).series(iid, "close")
        assert [(o.event_time, o.value) for o in got] == want
        assert last.observation_id not in {o.observation_id for o in mem.unsafe_all(iid, "close")}
        assert mmaster.symbols(iid) == sym and mmaster.instrument_for_symbol(sym[-1]) == iid
        assert mem.as_of(DECIDE_AT).series(iid, "volume")
    finally:
        mem.close()
    assert can_write_from_another_process(tmp_path / "pit.duckdb")


def test_the_decision_records_a_missing_session_first(tmp_path):
    env = env_for(tmp_path, "manual_simulation")
    d = operations.decide(datetime(2026, 11, 20, 21, 31, tzinfo=UTC), tmp_path, env.cfg, fake=True)   # 11-20 not yet recorded
    assert d["ran"] and d["catch_up"]["status"] == "ok" and "2026-11-20" in d["catch_up"]["sessions"]


def test_one_mode_from_the_settings_file():
    assert CFG.execution.mode == "auto_simulation"         # Aditi's choice (D-186): simulator only, through the risk service
    entry = (ROOT / "candleisgreen" / "api" / "__main__.py").read_text()
    assert "--mode" not in entry
    for f in ("Makefile", "scripts/live.sh", "scripts/ci_playwright.sh", "deploy/systemd/candleisgreen-api.service"):
        assert "--mode" not in (ROOT / f).read_text(), f


def test_the_website_shows_when_the_scheduler_runs_another_mode(tmp_path):
    from fastapi.testclient import TestClient
    from candleisgreen.api.app import create_app
    now = datetime(2026, 11, 20, 22, tzinfo=UTC)
    api = TestClient(create_app(tmp_path, "http://127.0.0.1:9", CFG, clock=lambda: now))
    assert api.get("/api/status").json()["scheduler"]["status"] == "NOT RUN"
    scheduler.started(tmp_path, CFG, data_only=True, now=now)
    s = api.get("/api/status").json()["scheduler"]
    assert s["matches"] and s["status"] == "OK" and s["data_only"]
    other = CFG.model_copy(update={"execution": CFG.execution.model_copy(update={"mode": "manual_simulation"})})
    scheduler.started(tmp_path, other, data_only=False, now=now)
    s = api.get("/api/status").json()["scheduler"]
    assert not s["matches"] and s["status"] == "MODE MISMATCH" and "manual_simulation" in s["detail"]


def test_order_job_heartbeats_carry_the_mode(tmp_path):
    scheduler.run_slot_jobs([("expire", lambda now, wd, cfg, fake: {"ran": False})], "us_expiry", DECIDE_AT, tmp_path, CFG, True)
    from candleisgreen.jobs import read_heartbeat
    assert read_heartbeat(tmp_path / "heartbeats" / "expire")["mode"] == CFG.execution.mode


@pytest.mark.parametrize("day,utc", [(date(2026, 7, 1), "20:20"), (date(2026, 12, 1), "21:20")])
def test_the_us_recording_follows_new_york_time(day, utc):
    times = {slot: t for t, slot in scheduler.slot_times(day, CFG)}
    assert times["us"].strftime("%H:%M") == utc
    assert times["us"] < times["us_decision"]                                           # always before the decision
    us = [s for s in scheduler.scheduled_slots(CFG, data_only=True) if s[0] == "us"][0]
    assert us[1:4] == (16, 20, CFG.time.market_timezone)


class Recorded:
    """Alpaca's documented paper account shapes with invented values. Records every call."""
    def __init__(self, number="PA3XYZ123456"):
        self.calls, self.number = [], number

    def get(self, base, path, params):
        self.calls.append(("GET", base, path))
        return {"/v2/account": {"account_number": self.number, "status": "ACTIVE", "currency": "USD", "cash": "100000",
                                "equity": "100250.5", "buying_power": "200000", "pattern_day_trader": False,
                                "shorting_enabled": True, "multiplier": "2", "trading_blocked": False, "account_blocked": False},
                "/v2/positions": [{"symbol": "AAPL", "qty": "10"}],
                "/v2/orders": [{"symbol": "MSFT", "side": "buy", "qty": "5", "type": "limit", "client_order_id": "c1"}],
                "/v2/clock": {"is_open": False, "next_open": "2026-12-07T14:30:00Z", "next_close": "2026-12-07T21:00:00Z"}}[path]

    def post(self, *a, **k):
        raise AssertionError("the paper check must never post")


@pytest.mark.documented_shape
def test_the_paper_check_only_reads_and_reconciles_by_symbol():
    t = Recorded()
    out = check(t, CFG, local_positions={"AAPL": 10.0, "NVDA": 3.0})
    assert out["status"] == "OK" and out["orders_sent"] == 0
    assert {c[0] for c in t.calls} == {"GET"} and {c[2] for c in t.calls} == {"/v2/account", "/v2/positions", "/v2/orders", "/v2/clock"}
    assert all(c[1].startswith("https://paper-api.") for c in t.calls)
    assert out["account"]["number"] == "PA******3456" and out["positions"] == {"AAPL": 10.0}
    assert out["reconciliation"]["differences"] == {"NVDA": {"broker": 0.0, "journal": 3.0}}


@pytest.mark.documented_shape
def test_the_paper_check_flags_an_account_that_is_not_paper():
    out = check(Recorded(number="123456789"), CFG)
    assert out["status"] == "PROBLEM" and "paper" in out["problems"][0]


def test_the_read_only_wrapper_refuses_other_paths_and_live_hosts():
    from candleisgreen.broker.base import LiveTradingDisabledError
    ro = ReadOnly(Recorded(), CFG.sources.alpaca.trading_base_url)
    with pytest.raises(ValueError):
        ro.get("/v2/orders/abc")
    assert not hasattr(ro, "post") and not hasattr(ro, "delete")
    with pytest.raises(LiveTradingDisabledError):
        ReadOnly(Recorded(), "https://api.alpaca.markets")


def test_the_paper_check_without_keys_says_so(monkeypatch, capsys):
    from candleisgreen.broker import paper_check
    monkeypatch.delenv("APCA_API_KEY_ID", raising=False)
    monkeypatch.delenv("APCA_API_SECRET_KEY", raising=False)
    assert paper_check.main([]) == 2
    assert capsys.readouterr().err.startswith("Not run.")


def test_a_missed_decision_is_made_up_as_of_its_own_decision_time(tmp_path):
    env = env_for(tmp_path, "auto_simulation")
    late = datetime(2026, 11, 20, 4, 54, tzinfo=UTC)          # 23:54 New York on 11-19, the 16:30 decision never ran
    assert operations.missed_decision(late, tmp_path, env.cfg) == date(2026, 11, 19)
    out = scheduler._decision_check(late, tmp_path, env.cfg, True)
    assert out["ran"] and out["made_up"] == "2026-11-19"
    assert (out["decision_date"], out["session_date"]) == ("2026-11-19", "2026-11-20")
    from candleisgreen.journal import Journal
    from candleisgreen.core.audit import AuditLog
    j = Journal(tmp_path / "journal.sqlite", AuditLog(tmp_path / "audit.sqlite"), env.cfg.execution.simulator_starting_equity_usd, "test")
    try:
        assert [a for a, _ in j.equity_history()][-1].startswith("2026-11-19T21:30")   # recorded at 16:30 New York, not at 23:54
    finally:
        j.close()
    assert operations.missed_decision(late, tmp_path, env.cfg) is None
    assert scheduler._decision_check(late, tmp_path, env.cfg, True) == {"ran": False, "reason": "no missed decision"}


def test_a_decision_is_made_up_only_while_its_orders_can_still_go_out(tmp_path):
    env = env_for(tmp_path, "auto_simulation")
    assert operations.missed_decision(datetime(2026, 11, 20, 14, 36, tzinfo=UTC), tmp_path, env.cfg) is None   # 09:36, window open
    assert operations.missed_decision(datetime(2026, 11, 19, 20, 0, tzinfo=UTC), tmp_path, env.cfg) is None    # 15:00, not due yet
    assert operations.missed_decision(datetime(2026, 11, 21, 17, 0, tzinfo=UTC), tmp_path, env.cfg) == date(2026, 11, 20)  # Saturday


def test_the_missed_decision_check_runs_only_when_orders_are_scheduled(tmp_path):
    from apscheduler.schedulers.background import BackgroundScheduler
    for data_only, expected in ((False, True), (True, False)):
        sched = BackgroundScheduler(timezone="UTC")
        scheduler.add_jobs(sched, tmp_path, CFG, fake=True, data_only=data_only, refresh_now=False)
        assert ("decision_check" in {j.id for j in sched.get_jobs()}) is expected


def test_a_decision_from_before_the_run_record_counts_as_done_when_it_proposed(tmp_path):
    import sqlite3
    env = env_for(tmp_path, "auto_simulation")
    late = datetime(2026, 11, 20, 4, 54, tzinfo=UTC)
    operations.decide(datetime(2026, 11, 19, 21, 31, tzinfo=UTC), tmp_path, env.cfg, fake=True)
    with sqlite3.connect(tmp_path / "journal.sqlite") as c:                 # as written by the earlier version
        c.execute("DELETE FROM decision_runs")
    assert operations.missed_decision(late, tmp_path, env.cfg) is None

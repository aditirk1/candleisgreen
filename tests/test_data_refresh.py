"""Running the data jobs on demand, honest job status, and a feed status judged on recorded data.

Uses the offline synthetic market and fixtures. No live source is called.
"""
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from candleisgreen import jobs, scheduler
from candleisgreen.core.config import load_config

UTC = timezone.utc
CFG = load_config()


def test_refresh_runs_only_data_jobs_and_records_each_result(tmp_path):
    now = datetime(2026, 11, 20, 22, 0, tzinfo=UTC)
    out = scheduler.refresh(tmp_path, CFG, fake=True, now=now)
    assert [r["job"] for r in out] == list(scheduler.DATA_JOBS)
    assert set(scheduler.DATA_JOBS) == {"fx", "macro", "global_factors", "record", "news", "trials", "ownership", "sec_fundamentals", "factors", "treasury"}
    assert out[0]["job"] == "record"  # prices first, so a catch-up never waits behind slower sources
    for r in out:
        beat = jobs.read_heartbeat(tmp_path / "heartbeats" / r["job"])
        assert beat and beat["status"] in ("ok", "not_available", "failed"), r
    assert (tmp_path / "fx").exists() and (tmp_path / "global" / "momentum_by_market.json").exists()
    with pytest.raises(ValueError, match="not a data job"):
        scheduler.refresh(tmp_path, CFG, names=["execute"], fake=True, now=now)
    with pytest.raises(ValueError, match="not a data job"):
        scheduler.refresh(tmp_path, CFG, names=["decide"], fake=True, now=now)


def test_a_job_that_cannot_run_is_recorded_as_not_available_never_ok(tmp_path, monkeypatch):
    monkeypatch.delenv(CFG.sources.fred.api_key_env, raising=False)
    now = datetime(2026, 11, 20, 22, 0, tzinfo=UTC)
    out = scheduler.refresh(tmp_path, CFG, names=["macro", "global_factors"], fake=False, now=now)
    assert all(r["detail"]["status"] == "NOT AVAILABLE" for r in out)
    for name in ("macro", "global_factors"):
        beat = jobs.read_heartbeat(tmp_path / "heartbeats" / name)
        assert beat["status"] == "not_available" and beat["reason"]


@pytest.mark.parametrize("now, recorded, status", [
    ("2026-11-20T22:00", "2026-11-20", "OK"),      # Friday evening, Friday recorded
    ("2026-11-22T18:00", "2026-11-20", "OK"),      # Sunday: nothing newer to collect, so not stale
    ("2026-11-23T22:00", "2026-11-20", "STALE"),   # Monday evening, Monday not recorded
    ("2026-11-20T22:00", None, "STALE"),           # nothing recorded
])
def test_the_feed_is_judged_on_recorded_sessions(tmp_path, now, recorded, status):
    when = datetime.fromisoformat(now).replace(tzinfo=UTC)
    out = jobs.feed_status(tmp_path, when, CFG, date.fromisoformat(recorded) if recorded else None)
    assert out["status"] == status and out["reason"]


def test_a_stale_feed_names_the_last_failure(tmp_path):
    jobs.write_heartbeat(tmp_path, "catch-up", "failed", datetime(2026, 11, 23, 22, tzinfo=UTC), {"error": "HTTPError: HTTP Error 414"})
    out = jobs.feed_status(tmp_path, datetime(2026, 11, 23, 22, 30, tzinfo=UTC), CFG, date(2026, 11, 20))
    assert out["status"] == "STALE" and "414" in out["reason"] and out["expected_session"] == "2026-11-23"


def test_the_global_schedule_shows_catch_up_runs_and_reasons(tmp_path):
    from fastapi.testclient import TestClient
    from candleisgreen.api.app import create_app
    now = datetime(2026, 11, 20, 22, 0, tzinfo=UTC)
    jobs.run("catch-up", tmp_path, fake=True, now=now)                                  # writes the top-level heartbeat
    jobs.write_heartbeat(tmp_path / "heartbeats" / "global_factors", "global_factors", "not_available", now, {"reason": "no JKP files downloaded yet"})
    api = TestClient(create_app(tmp_path, "http://127.0.0.1:9", CFG, clock=lambda: now))
    rows = {r["job"]: r for r in api.get("/api/global").json()["sessions"]}
    assert rows["record"]["status"] == "ok" and rows["record"]["last_run"]
    assert rows["global_factors"]["status"] == "not_available" and "JKP" in rows["global_factors"]["detail"]
    feed = api.get("/api/status").json()["feed"]
    assert feed["status"] == "OK" and feed["last_recorded"] == "2026-11-20"


def test_the_live_scheduler_never_schedules_an_order_job():
    data_only = [s[0] for s in scheduler.scheduled_slots(CFG, data_only=True)]
    assert data_only == [*CFG.markets.sessions_utc, "us"] and not set(data_only) & set(scheduler.ORDER_SLOTS)
    assert set(scheduler.ORDER_SLOTS) <= {s[0] for s in scheduler.scheduled_slots(CFG, data_only=False)}
    for slot in data_only:
        assert {name for name, _ in scheduler.JOBS[slot]} <= {"fx", "macro", "global_factors", "record", "review", "clusters", "trials",
                                                              "ownership", "sec_fundamentals", "factors", "treasury", "news"}


def test_make_live_starts_the_data_only_scheduler_on_var_live():
    import subprocess
    from tests.phase1_env import ROOT
    script = (ROOT / "scripts" / "live.sh").read_text()
    assert subprocess.run(["bash", "-n", str(ROOT / "scripts" / "live.sh")]).returncode == 0
    assert "--data-only" in script and 'WORK="${WORK:-var/live}"' in script and "--mode" not in script
    assert "live:\n\tscripts/live.sh" in (ROOT / "Makefile").read_text()


def test_status_names_the_data_directory(tmp_path):
    from fastapi.testclient import TestClient
    from candleisgreen.api.app import create_app
    for name, kind in (("live", "live"), ("demo", "demo"), ("other", "other")):
        wd = tmp_path / name
        wd.mkdir()
        api = TestClient(create_app(wd, "http://127.0.0.1:9", CFG, clock=lambda: datetime(2026, 11, 20, 22, tzinfo=UTC)))
        got = api.get("/api/status").json()["data_dir"]
        assert got["kind"] == kind and got["path"].endswith(name)


def test_job_results_are_described_honestly():
    assert scheduler.describe({"ok": True, "detail": {"status": "NOT AVAILABLE", "reason": "set FRED_API_KEY"}}) == "not available: set FRED_API_KEY"
    assert scheduler.describe({"ok": False, "error": "HTTPError: 414"}) == "failed: HTTPError: 414"
    assert scheduler.describe({"ok": True, "detail": {"series": 4}}) == "ok"


def test_refresh_reports_each_job_as_it_starts_and_ends(tmp_path):
    lines = []
    scheduler.refresh(tmp_path, CFG, names=["record", "fx"], fake=True, now=datetime(2026, 11, 20, 22, 0, tzinfo=UTC),
                      progress=lines.append)
    assert [l.split()[0] for l in lines] == ["record", "record", "fx", "fx"]
    assert "running" in lines[0] and lines[1].split()[1] == "ok" and lines[1].endswith("s)")


def test_feed_shows_updating_while_a_catch_up_runs_and_stale_once_it_stopped(tmp_path):

    now = datetime(2026, 12, 10, 3, 15, tzinfo=UTC)
    jobs.write_heartbeat(tmp_path, "catch-up", "running", now - timedelta(minutes=4), {"started_at": "x"})
    f = jobs.feed_status(tmp_path, now, CFG, date(2026, 12, 4))
    assert f["status"] == "UPDATING" and "started 4 minutes ago" in f["reason"]
    jobs.write_heartbeat(tmp_path, "catch-up", "running", now - timedelta(minutes=CFG.sources.recorder.running_max_minutes + 1), {})
    f = jobs.feed_status(tmp_path, now, CFG, date(2026, 12, 4))
    assert f["status"] == "STALE" and "did not finish" in f["reason"]
    assert jobs.feed_status(tmp_path, now, CFG, date(2026, 12, 9))["status"] == "OK"


def test_catch_up_marks_itself_running_before_it_fetches(tmp_path, monkeypatch):
    seen = []
    real = jobs._record_days

    def spy(workdir, data, days, now, cfg):
        seen.append(jobs.read_heartbeat(workdir)["status"])
        return real(workdir, data, days, now, cfg)

    monkeypatch.setattr(jobs, "_record_days", spy)
    jobs.run("catch-up", tmp_path, fake=True, now=datetime(2026, 11, 20, 22, 0, tzinfo=UTC))
    assert seen == ["running"] and jobs.read_heartbeat(tmp_path)["status"] == "ok"


def test_news_job_stores_feed_items_and_needs_the_sec_contact_for_sec_feeds(tmp_path, monkeypatch):
    from pathlib import Path
    from candleisgreen.sources import rss
    fixtures = Path(__file__).parent / "fixtures" / "rss"
    files = {"sec_press": "sec_press.xml", "sec_litigation": "sec_lit.xml", "fed_press": "fed_press.xml"}
    agents = {}

    def fetcher(feed, agent):
        agents[feed.name] = agent
        if feed.name == "sec_litigation":
            raise OSError("timed out")
        return (fixtures / files[feed.name]).read_bytes()

    now = datetime(2026, 12, 10, 3, 0, tzinfo=UTC)
    monkeypatch.delenv(CFG.sources.sec.user_agent_env, raising=False)
    out = rss.refresh(tmp_path, now, CFG, fetcher=fetcher)
    assert set(agents) == {"fed_press"} and agents["fed_press"] == rss.GENERIC_AGENT  # no personal detail sent
    assert out["added"]["fed_press"] > 0 and "sec_press" in out["skipped"]
    monkeypatch.setenv(CFG.sources.sec.user_agent_env, "Research test@example.com")
    out = rss.refresh(tmp_path, now, CFG, fetcher=fetcher)
    assert agents["sec_press"] == "Research test@example.com" and out["added"]["sec_press"] > 0
    assert "OSError" in out["failed"]["sec_litigation"] and out["added"]["fed_press"] == 0  # already stored
    store = rss.NewsStore(tmp_path / "news.sqlite")
    try:
        assert store.as_of(now + timedelta(seconds=1))
    finally:
        store.close()
    assert rss.refresh(tmp_path, now, CFG, fake=True)["status"] == "NOT AVAILABLE"


def test_fred_errors_carry_freds_message_without_the_key():
    from candleisgreen.sources import macro
    key = "abcdef0123456789abcdef0123456789"
    body = ('{"error_code":400,"error_message":"Bad Request.  The value for variable api_key '
            + key + ' is not registered."}').encode()
    msg = macro.fred_message(body, key)
    assert "not registered" in msg and key not in msg and "[key]" in msg
    assert macro.fred_message(b'<error code="400" message="Bad Request.  Variable api_key has not been set."/>', key) \
        == "Bad Request. Variable api_key has not been set."


def test_one_refused_fred_series_does_not_stop_the_others(tmp_path, monkeypatch):
    from candleisgreen import global_research
    from candleisgreen.sources import macro
    fixture = macro.FixtureFredTransport(global_research.FRED_API_FIXTURES)

    class Partly:
        def __init__(self, cfg):
            pass

        def get(self, path, params):
            if params["series_id"] != "UNRATE":
                raise macro.FredError(400, "Bad Request. Example refusal")
            return fixture.get(path, params)

    monkeypatch.setattr(macro, "HttpFredTransport", Partly)
    out = global_research.refresh_macro(tmp_path, datetime(2026, 12, 10, 3, 0, tzinfo=UTC), CFG, fake=False)
    assert out["added"]["UNRATE"] > 0 and "Example refusal" in out["failed"]["DGS10"]
    line = scheduler.describe({"ok": True, "detail": out})
    assert line.startswith("ok, except ") and "DGS10: FRED HTTP 400" in line

    class Never(Partly):
        def get(self, path, params):
            raise macro.FredError(400, "Bad Request. The value for variable api_key is not registered.")

    monkeypatch.setattr(macro, "HttpFredTransport", Never)
    with pytest.raises(RuntimeError, match="every FRED series failed. FRED HTTP 400: Bad Request. The value"):
        global_research.refresh_macro(tmp_path, datetime(2026, 12, 10, 3, 0, tzinfo=UTC), CFG, fake=False)


def test_a_feed_read_for_the_first_time_does_not_show_its_old_items_as_new(tmp_path):
    from pathlib import Path
    from candleisgreen.sources import rss
    feed = next(f for f in CFG.news.feeds if f.name == "fed_press")
    xml = (Path(__file__).parent / "fixtures" / "rss" / "fed_press.xml").read_bytes()
    store = rss.NewsStore(tmp_path / "news.sqlite")
    try:
        seen = datetime(2026, 12, 9, 22, 41, tzinfo=UTC)  # first read of the feed, weeks after most items
        assert rss.ingest(feed, xml, store, seen, CFG) > 0
        now = seen + timedelta(minutes=5)
        recent = store.clusters(now, since=now - timedelta(hours=72))
        everything = store.clusters(now)
        assert len(everything) > len(recent)
        assert all(datetime.fromisoformat(c["story_time"]) >= now - timedelta(hours=72) for c in recent)
        assert all(c["story_time"] <= c["first_usable_at"] for c in everything)  # published before it was seen
    finally:
        store.close()


def test_the_ownership_job_never_holds_the_database_while_downloading():
    from candleisgreen.sources import ownership
    src = Path(scheduler.__file__).read_text()
    body = src[src.index("def _ownership"):src.index("def _sec_fundamentals")]
    assert "ingest_insiders" not in body and "ingest_13f" not in body
    assert "fetch_insiders" in body and "fetch_13f" in body
    assert "conn" not in ownership.fetch_insiders.__code__.co_varnames and "conn" not in ownership.fetch_13f.__code__.co_varnames


def test_the_start_up_collection_is_a_job_so_scheduled_slots_keep_their_times(tmp_path, monkeypatch):
    import threading
    import time
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.date import DateTrigger
    release, other_ran = threading.Event(), threading.Event()
    monkeypatch.setattr(scheduler, "refresh", lambda *a, **k: release.wait(10))   # a start-up that takes a while
    sched = BackgroundScheduler(timezone="UTC")
    scheduler.add_jobs(sched, tmp_path, CFG, fake=True, data_only=False, refresh_now=True)
    ids = {j.id for j in sched.get_jobs()}
    assert {"startup_refresh", "price_check", "news_poll", "intraday"} <= ids
    assert {s for s, *_ in scheduler.scheduled_slots(CFG, data_only=False)} <= ids
    assert isinstance(sched.get_job("startup_refresh").trigger, DateTrigger)
    sched.add_job(other_ran.set, "interval", seconds=0.2, id="probe")
    sched.start()
    try:
        assert other_ran.wait(5)          # the clock runs while the start-up collection is still going
    finally:
        release.set()
        sched.shutdown(wait=False)


def test_the_price_check_collects_only_when_prices_are_behind(tmp_path):
    now = datetime(2026, 12, 10, 21, 43, tzinfo=UTC)          # 16:43 New York, after the close plus the delay
    assert jobs.prices_behind(tmp_path, now, CFG)             # nothing recorded yet
    out = scheduler._price_check(now, tmp_path, CFG, True)
    assert out["ran"] and "2026-12-10" in out["sessions"]
    assert not jobs.prices_behind(tmp_path, now, CFG)
    assert scheduler._price_check(now, tmp_path, CFG, True) == {"ran": False, "reason": "prices are current"}


def test_a_short_price_record_is_filled_back_far_enough_for_decisions(tmp_path):
    now = datetime(2026, 12, 12, 22, 27, tzinfo=UTC)                     # Saturday, last session Friday 12-11
    start = jobs.history_start_needed(tmp_path, now, CFG)
    assert start == date(2026, 12, 11) - timedelta(days=CFG.sources.recorder.history_days)
    scheduler._record(now, tmp_path, CFG, True)                          # forward record only: one session
    assert jobs.history_start_needed(tmp_path, now, CFG) == start         # still too short for the stock rule
    out = scheduler._history(now, tmp_path, CFG, True)
    assert out["status"] == "complete" and out["start"] == start.replace(day=1).isoformat()   # from the first of the month (D-199)
    assert jobs.history_start_needed(tmp_path, now, CFG) is None
    assert scheduler._history(now, tmp_path, CFG, True) == {"ran": False, "reason": "the price record is long enough"}


def test_the_history_check_is_scheduled_for_live_and_trade(tmp_path):
    from apscheduler.schedulers.background import BackgroundScheduler
    for data_only in (True, False):
        sched = BackgroundScheduler(timezone="UTC")
        scheduler.add_jobs(sched, tmp_path, CFG, fake=True, data_only=data_only, refresh_now=False)
        assert "history" in {j.id for j in sched.get_jobs()}


def test_after_the_history_fills_the_decision_scores_stocks_and_proposes_trades(tmp_path):
    from candleisgreen import operations
    cfg = CFG.model_copy(update={"execution": CFG.execution.model_copy(update={"mode": "auto_simulation"})})
    friday = datetime(2026, 11, 20, 21, 31, tzinfo=UTC)                 # 16:31 New York, inside the fake market
    short, full = (tmp_path / n for n in ("short", "full"))
    for d in (short, full):
        d.mkdir()
    before = operations.decide(friday, short, cfg, fake=True)           # forward record only, one session
    assert before["ran"] and before["forecasts"] == 0 and before["proposals"] == 0
    scheduler._history(datetime(2026, 11, 20, 14, 0, tzinfo=UTC), full, cfg, True)    # history in place that morning
    after = operations.decide(friday, full, cfg, fake=True)
    assert after["forecasts"] > 0 and after["proposals"] > 0


def test_a_decision_that_scored_nothing_runs_once_more_after_the_history_fills(tmp_path):
    from candleisgreen import operations
    cfg = CFG.model_copy(update={"execution": CFG.execution.model_copy(update={"mode": "auto_simulation"})})
    friday = datetime(2026, 11, 20, 21, 31, tzinfo=UTC)
    saturday = datetime(2026, 11, 21, 15, 0, tzinfo=UTC)
    assert operations.decide(friday, tmp_path, cfg, fake=True)["forecasts"] == 0    # short record
    assert operations.missed_decision(saturday, tmp_path, cfg) is None              # history still short: nothing to gain
    scheduler._history(saturday, tmp_path, cfg, True)
    assert operations.missed_decision(saturday, tmp_path, cfg) == date(2026, 11, 20)
    out = scheduler._decision_check(saturday, tmp_path, cfg, True)
    assert out["made_up"] == "2026-11-20" and out["forecasts"] > 0 and out["proposals"] > 0
    assert operations.missed_decision(saturday, tmp_path, cfg) is None

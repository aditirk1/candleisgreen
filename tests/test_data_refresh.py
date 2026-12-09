"""Running the data jobs on demand, honest job status, and a feed status judged on recorded data.

Uses the offline synthetic market and fixtures. No live source is called.
"""
import json
from datetime import date, datetime, timezone

import pytest

from candleisgreen import jobs, scheduler
from candleisgreen.core.config import load_config

UTC = timezone.utc
CFG = load_config()


def test_refresh_runs_only_data_jobs_and_records_each_result(tmp_path):
    now = datetime(2026, 11, 20, 22, 0, tzinfo=UTC)
    out = scheduler.refresh(tmp_path, CFG, fake=True, now=now)
    assert [r["job"] for r in out] == list(scheduler.DATA_JOBS)
    assert set(scheduler.DATA_JOBS) == {"fx", "macro", "global_factors", "record", "trials", "ownership", "sec_fundamentals", "factors", "treasury"}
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
                                                              "ownership", "sec_fundamentals", "factors", "treasury"}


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

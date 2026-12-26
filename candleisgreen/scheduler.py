"""Follow-the-sun scheduling (spec Global markets and decision Q13).

Four research slots a day in UTC (Asia-Pacific, Europe, US, overnight review), plus four US trading
slots in New York time so they move with daylight saving: pre-open check, execution at the window
start, expiry at the window end, and the decision after the close. Each job is safe to rerun and
writes a heartbeat. `run_week` drives the same table through seven simulated days. `serve` runs it
on APScheduler 3.x. Execution sends paper or simulator orders only, each through the separate risk
service, and only approved proposals unless the mode is an auto mode.
"""
from __future__ import annotations

import argparse
import json
import traceback
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from .core.config import AppConfig, load_config
from .jobs import write_heartbeat

UTC = timezone.utc
Job = Callable[[datetime, Path, AppConfig, bool], dict]


_PRICE_LOCK = __import__("threading").Lock()  # one price collection at a time within the scheduler


def _record(now, workdir, cfg, fake):
    from . import jobs

    with _PRICE_LOCK:
        return jobs.run("catch-up", workdir, fake, now, cfg)


def _price_check(now, workdir, cfg, fake):
    """Collect the missing sessions only when prices are behind. Otherwise does nothing."""
    from . import jobs

    if not jobs.prices_behind(workdir, now, cfg):
        return {"ran": False, "reason": "prices are current"}
    return _record(now, workdir, cfg, fake)


def _history(now, workdir, cfg, fake):
    """Collect the earlier daily prices the stock decision needs when the record is too short (D-192).
    Resumable: chunks already stored are skipped. Labeled survivorship-biased like every backfill."""
    from . import jobs
    from .data import backfill

    with _PRICE_LOCK:
        state, start = jobs.history_state(workdir, now, cfg)
        if state == "ok":
            return {"ran": False, "reason": "the price record is long enough"}
        if state == "busy":
            return {"ran": False, "reason": "another job holds the price database. Tried again at the next check"}
        # From the first of the month: the needed start moves a day each day, and saved chunks are keyed by their
        # dates, so an exact start would make yesterday's interrupted run start over today (D-199).
        return backfill.run(jobs._data(cfg, fake, now), lambda: jobs._Db(Path(workdir), cfg), cfg, now, start=start.replace(day=1),
                            last_collectable=jobs.last_collectable_session(now, cfg))


def _fx(now, workdir, cfg, fake):
    from .global_research import refresh_fx

    return refresh_fx(workdir, now, fake)


def _macro(now, workdir, cfg, fake):
    from .global_research import refresh_macro

    return refresh_macro(workdir, now, cfg, fake)


def _ownership(now, workdir, cfg, fake):
    """Form 4 and large-holder filings for tracked SEC issuers, and 13F filings for listed managers. Research only.
    At most `sources.sec.max_issuers_per_run` issuers per run, least recently checked first, and the database is
    opened per issuer so a long run never locks other processes out."""
    if fake:
        return {"ran": False, "reason": "the synthetic market has no SEC issuers"}
    from .core.timeutil import to_micros
    from .data.db import open_db
    from .sources import ownership, sec
    try:
        client = sec.SecClient(sec.HttpSecTransport(cfg.sources.sec), cfg.sources.sec)
    except sec.MissingUserAgentError as exc:
        return {"ran": False, "status": "NOT AVAILABLE", "reason": str(exc)}
    log_ddl = "CREATE TABLE IF NOT EXISTS ownership_log (cik VARCHAR NOT NULL, checked_at BIGINT NOT NULL)"
    with open_db(workdir, cfg) as (store, _):
        store.connection.execute(log_ddl).fetchall()
        ciks = [r[0] for r in store.connection.execute(
            "SELECT i.cik FROM issuers i LEFT JOIN (SELECT cik, max(checked_at) AS t FROM ownership_log GROUP BY cik) l "
            "ON i.cik = l.cik ORDER BY l.t NULLS FIRST, i.cik LIMIT ?", [cfg.sources.sec.max_issuers_per_run]).fetchall()]
    insiders, failed = 0, []
    for c in ciks:
        try:
            with open_db(workdir, cfg) as (store, _):                       # short read
                known = ownership.known_form4(store.connection, c)
            fetched = ownership.fetch_insiders(client, c, known, limit=10)  # database closed while downloading
            with open_db(workdir, cfg) as (store, _):                       # short write
                insiders += ownership.write_insiders(store.connection, fetched)
                store.connection.execute("INSERT INTO ownership_log VALUES (?, ?)", [c, to_micros(now)]).fetchall()
        except Exception as exc:  # noqa: BLE001
            failed.append(f"{c}: {type(exc).__name__}")
    managers = []
    for m in cfg.sources.sec.managers_13f:
        fetched = ownership.fetch_13f(client, m)                            # database closed while downloading
        with open_db(workdir, cfg) as (store, _):
            managers.append(ownership.write_13f(store.connection, fetched))
    return {"ran": True, "issuers": len(ciks), "insider_transactions_added": insiders, "failed": failed[:10], "managers": len(managers)}


def _sec_fundamentals(now, workdir, cfg, fake):
    """Company financials from SEC XBRL for recorded US-listed issuers, a bounded number per run."""
    if fake:
        return {"ran": False, "status": "NOT AVAILABLE", "reason": "the synthetic market has no SEC issuers"}
    from .data.db import open_db
    from .sources import sec
    try:
        client = sec.SecClient(sec.HttpSecTransport(cfg.sources.sec), cfg.sources.sec)
    except sec.MissingUserAgentError as exc:
        return {"ran": False, "status": "NOT AVAILABLE", "reason": str(exc)}
    return sec.ingest_universe(client, lambda: open_db(workdir, cfg), now, cfg)


def _trials(now, workdir, cfg, fake):
    from .global_research import refresh_trials

    return refresh_trials(workdir, now, cfg, fake)


def _global_factors(now, workdir, cfg, fake):
    from .global_research import refresh_global_factors

    return refresh_global_factors(workdir, now, cfg, fake)


def _review(now, workdir, cfg, fake):
    from .core.audit import AuditLog
    from .research import factory
    from .research.registry import ResearchRegistry

    from .research.inbox import Inbox

    reg = ResearchRegistry(workdir / "research.sqlite", AuditLog(workdir / "audit.sqlite"))
    inbox = Inbox(workdir / "inbox.sqlite", cfg.research.inbox)
    try:
        cards = inbox.take_for_factory()
        digest = factory.run_daily(cards, reg, factory.Library({}, {}), set(), cfg, now)
        return {"digest_date": digest["date"], "open_cases": len(reg.reevaluations("OPEN")), "captured_claims": len(cards)}
    finally:
        reg.close()
        inbox.close()


def _clusters(now, workdir, cfg, fake):
    from . import clusters
    from .data.instruments import InstrumentMaster
    from .data.pit_store import PointInTimeStore

    store = PointInTimeStore(workdir / "pit.duckdb")
    try:
        r = clusters.run(now, store, InstrumentMaster(store.connection), cfg)
        return {"run_id": r.run_id, "status": r.status, "names": len(r.labels), "stability": r.stability}
    finally:
        store.close()


def _factors(now, workdir, cfg, fake):
    from .sources import french

    return french.refresh(workdir, now, cfg, fake)


def _treasury(now, workdir, cfg, fake):
    from .sources import treasury

    return treasury.refresh(workdir, now, cfg, fake)


def _news(now, workdir, cfg, fake):
    from .sources import rss

    return rss.refresh(workdir, now, cfg, fake)


_DECISION_LOCK = __import__("threading").Lock()


def _decide(now, workdir, cfg, fake):
    from . import operations

    with _DECISION_LOCK:
        return operations.decide(now, workdir, cfg, fake)


def _decision_check(now, workdir, cfg, fake):
    """Runs a daily decision that did not run on time, as of its own decision time (D-189)."""
    from . import operations

    with _DECISION_LOCK:
        day = operations.missed_decision(now, workdir, cfg)
        if day is None:
            return {"ran": False, "reason": "no missed decision"}
        out = operations.decide(now, workdir, cfg, fake, day=day)
        return {**out, "made_up": day.isoformat()}


def _execute(now, workdir, cfg, fake):
    from . import operations

    return operations.execute(now, workdir, cfg, fake)


def _expire(now, workdir, cfg, fake):
    from . import operations

    return operations.expire(now, workdir, cfg, fake)


def _intraday(now, workdir, cfg, fake):
    from .intraday.engine import tick

    return tick(now, workdir, cfg, fake)


def continuous_jobs(cfg: AppConfig, data_only: bool) -> list[tuple[str, int]]:
    """Jobs that run every few seconds all week. Continuous trading is an order job, so data-only has none."""
    return [] if data_only else [("intraday", cfg.intraday.tick_seconds)]


def _preopen(now, workdir, cfg, fake):
    from . import preopen

    return preopen.scheduled(now, workdir, cfg, fake)


JOBS: dict[str, list[tuple[str, Job]]] = {
    "us_preopen": [("preopen", _preopen)],
    "us_execution": [("execute", _execute)],
    "us_expiry": [("expire", _expire)],
    "us_decision": [("decide", _decide)],
    "asia_pacific": [("global_factors", _global_factors)],
    "europe": [("fx", _fx), ("macro", _macro), ("news", _news)],
    "us": [("record", _record), ("news", _news)],
    "overnight_review": [("review", _review), ("clusters", _clusters), ("trials", _trials), ("ownership", _ownership),
                         ("sec_fundamentals", _sec_fundamentals), ("factors", _factors),
                         ("treasury", _treasury)],
}


@dataclass
class WeekReport:
    runs: list = field(default_factory=list)
    failures: list = field(default_factory=list)
    manual_steps: int = 0

    @property
    def ok(self) -> bool:
        return not self.failures and self.manual_steps == 0


def data_slots(cfg: AppConfig) -> list[tuple[str, str, Optional[str]]]:
    """(slot, HH:MM, time zone or None for UTC). The US recording follows New York time, so it stays after
    the close plus the free-data delay and before the decision all year, through daylight saving."""
    out = [(s, t, None) for s, t in cfg.markets.sessions_utc.items()]
    out.append(("us", cfg.sources.recorder.run_time_local, cfg.time.market_timezone))
    return out


def slot_times(day: date, cfg: AppConfig) -> list[tuple[datetime, str]]:
    from .core.timeutil import local_to_utc

    out = []
    for slot, hhmm, tz_ in data_slots(cfg):
        if tz_:
            out.append((local_to_utc(day, hhmm, tz_), slot))
        else:
            h, m = (int(x) for x in hhmm.split(":"))
            out.append((datetime.combine(day, time(h, m), tzinfo=UTC), slot))
    # The order jobs follow New York local time, so they move with daylight saving.
    tz = cfg.time.market_timezone
    out.append((local_to_utc(day, cfg.time.preopen_check_local, tz), "us_preopen"))
    out.append((local_to_utc(day, cfg.time.execution_window_start_local, tz), "us_execution"))
    out.append((local_to_utc(day, cfg.time.execution_window_end_local, tz), "us_expiry"))
    out.append((local_to_utc(day, cfg.time.decision_time_local, tz), "us_decision"))
    return sorted(out)


def run_slot(slot: str, now: datetime, workdir: Path, cfg: AppConfig, fake: bool, report: Optional[WeekReport] = None) -> list[dict]:
    return run_slot_jobs(JOBS[slot], slot, now, workdir, cfg, fake, report)


def run_slot_jobs(jobs_: list, slot: str, now: datetime, workdir: Path, cfg: AppConfig, fake: bool,
                  report: Optional[WeekReport] = None) -> list[dict]:
    results = []
    keep = ("decision_date", "session_date", "forecasts", "proposals", "made_up", "submitted", "blocked", "reason", "status", "error",
            "start", "end", "chunks_run", "chunks_total", "skipped_symbols")
    for name, job in jobs_:
        try:
            out = job(now, workdir, cfg, fake)
            if not (isinstance(out, dict) and out.get("ran") is False):
                # The last time the job did something, kept apart from its frequent "nothing to do" runs (D-198).
                summary = {k: str(out[k])[:300] for k in keep if isinstance(out, dict) and k in out}
                write_heartbeat(workdir / "heartbeats" / f"{name}.last_run", name, "ok", now, {"slot": slot, "result": summary})
            if isinstance(out, dict) and out.get("status") == "NOT AVAILABLE":
                # Nothing could run (no key, no files). Recorded as such, never as a success.
                write_heartbeat(workdir / "heartbeats" / name, name, "not_available", now,
                                {"slot": slot, "mode": cfg.execution.mode, "reason": out.get("reason")})
            else:
                write_heartbeat(workdir / "heartbeats" / name, name, "ok", now, {"slot": slot, "mode": cfg.execution.mode})
            results.append({"slot": slot, "job": name, "at": now.isoformat(), "ok": True, "detail": out})
        except Exception as exc:
            write_heartbeat(workdir / "heartbeats" / name, name, "failed", now,
                            {"mode": cfg.execution.mode, "error": f"{type(exc).__name__}: {exc}"})
            write_heartbeat(workdir / "heartbeats" / f"{name}.last_run", name, "failed", now,
                            {"slot": slot, "error": f"{type(exc).__name__}: {exc}"[:500]})
            results.append({"slot": slot, "job": name, "at": now.isoformat(), "ok": False,
                            "error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc(limit=3)})
    if report is not None:
        report.runs += results
        report.failures += [r for r in results if not r["ok"]]
    return results


# Jobs that only read sources and write data. None of them decides, sends or cancels an order.
# Prices come first, so a catch-up at start never waits behind the slower research sources.
DATA_JOBS: dict[str, Job] = {"record": _record, "news": _news, "fx": _fx, "macro": _macro, "global_factors": _global_factors,
                             "trials": _trials, "ownership": _ownership, "sec_fundamentals": _sec_fundamentals,
                             "factors": _factors, "treasury": _treasury}


def refresh(workdir: Path, cfg: Optional[AppConfig] = None, names: Optional[list[str]] = None, fake: bool = False,
            now: Optional[datetime] = None, progress: Optional[Callable[[str], None]] = None) -> list[dict]:
    """Run data jobs now instead of waiting for their slot. Each failure is recorded and the rest still run.
    `progress` receives a line as each job starts and ends, so a long catch-up shows in the log as it runs."""
    cfg = cfg or load_config()
    names = names or list(DATA_JOBS)
    unknown = [n for n in names if n not in DATA_JOBS]
    if unknown:
        raise ValueError(f"not a data job: {', '.join(unknown)}. Choose from {', '.join(DATA_JOBS)}")
    out = []
    for n in names:
        if progress:
            progress(f"{n:<16} running")
        started_at = datetime.now(UTC)
        res = run_slot_jobs([(n, DATA_JOBS[n])], "refresh", now or started_at, workdir, cfg, fake)
        if progress:
            for r in res:
                progress(f"{n:<16} {describe(r)} ({(datetime.now(UTC) - started_at).total_seconds():.0f} s)")
        out += res
    return out


def run_week(start: date, workdir: Path, cfg: Optional[AppConfig] = None, fake: bool = True) -> WeekReport:
    cfg = cfg or load_config()
    report = WeekReport()
    for offset in range(7):
        for when, slot in slot_times(start + timedelta(days=offset), cfg):
            run_slot(slot, when, workdir, cfg, fake, report)
    return report


def describe(r: dict) -> str:
    """One line per job result: ok, not available with the reason, or failed with the error."""
    d = r.get("detail") or {}
    if not r["ok"]:
        return "failed: " + r["error"]
    if isinstance(d, dict) and d.get("status") == "NOT AVAILABLE":
        return "not available: " + str(d.get("reason"))
    if isinstance(d, dict) and isinstance(d.get("failed"), dict) and d["failed"]:
        return "ok, except " + ". ".join(f"{k}: {v}" for k, v in d["failed"].items())
    return "ok"


ORDER_SLOTS = ("us_preopen", "us_execution", "us_expiry", "us_decision")


def scheduled_slots(cfg: AppConfig, data_only: bool) -> list[tuple[str, int, int, Optional[str], int]]:
    """(slot, hour, minute, time zone or None for UTC, misfire grace seconds). Data-only leaves out every
    slot that decides, sends or cancels an order."""
    out = []
    for slot, hhmm, tz in data_slots(cfg):
        h, m = (int(x) for x in hhmm.split(":"))
        out.append((slot, h, m, tz, 3600))
    if not data_only:
        for slot, hhmm, grace in (("us_preopen", cfg.time.preopen_check_local, 1200),
                                  ("us_execution", cfg.time.execution_window_start_local, 1200),
                                  ("us_expiry", cfg.time.execution_window_end_local, 3600),
                                  ("us_decision", cfg.time.decision_time_local, 3600)):
            h, m = (int(x) for x in hhmm.split(":"))
            out.append((slot, h, m, cfg.time.market_timezone, grace))
    return out


def started(workdir: Path, cfg: AppConfig, data_only: bool, now: datetime) -> None:
    """Record the mode and settings version the scheduler runs with, so the website can show a mismatch."""
    write_heartbeat(workdir / "heartbeats" / "scheduler", "scheduler", "running", now,
                    {"mode": cfg.execution.mode, "data_only": data_only, "config_hash": cfg.config_hash})


def add_jobs(sched, workdir: Path, cfg: AppConfig, fake: bool, data_only: bool, refresh_now: bool) -> None:
    """Every scheduled job. The start-up collection is a job too, so the clock runs from the first second and
    a slot that falls during a long start-up still fires."""
    now = datetime.now(UTC)
    if refresh_now:
        def startup():
            print("Collecting data now, prices first. Each job is listed as it starts and ends.", flush=True)
            refresh(workdir, cfg, fake=fake, progress=lambda line: print(line, flush=True))
        sched.add_job(startup, "date", run_date=now, id="startup_refresh", misfire_grace_time=None)
    # Missing price sessions are collected within catch_up_check_minutes, whatever slot was missed.
    sched.add_job(lambda: run_slot_jobs([("price_check", _price_check)], "price_check", datetime.now(UTC), workdir, cfg, fake),
                  "interval", minutes=cfg.sources.recorder.catch_up_check_minutes, id="price_check", coalesce=True,
                  max_instances=1, misfire_grace_time=int(cfg.sources.recorder.catch_up_check_minutes * 60))
    # A record shorter than the stock decision needs is filled in the background, starting soon after start.
    hours = cfg.sources.recorder.history_check_hours
    sched.add_job(lambda: run_slot_jobs([("history", _history)], "history", datetime.now(UTC), workdir, cfg, fake),
                  "interval", hours=hours, id="history", coalesce=True, max_instances=1,
                  misfire_grace_time=int(hours * 3600), next_run_time=now + timedelta(minutes=2))
    for slot, h, m, tz, grace in scheduled_slots(cfg, data_only):
        sched.add_job(lambda s=slot: run_slot(s, datetime.now(UTC), workdir, cfg, fake), "cron", hour=h, minute=m,
                      timezone=tz or "UTC", id=slot, coalesce=True, misfire_grace_time=grace)
    # News all day: every feed is read every news.poll_minutes, so a new story shows within minutes.
    sched.add_job(lambda: run_slot_jobs([("news", _news)], "news", datetime.now(UTC), workdir, cfg, fake),
                  "interval", minutes=cfg.news.poll_minutes, id="news_poll", coalesce=True, max_instances=1,
                  misfire_grace_time=int(cfg.news.poll_minutes * 60))
    if not data_only:
        # A decision missed while the computer was off or busy runs before the next order window.
        every = cfg.execution.missed_decision_check_minutes
        sched.add_job(lambda: run_slot_jobs([("decision_check", _decision_check)], "decision_check", datetime.now(UTC), workdir, cfg, fake),
                      "interval", minutes=every, id="decision_check", coalesce=True, max_instances=1,
                      misfire_grace_time=int(every * 60), next_run_time=now + timedelta(minutes=1))
    for name, seconds in continuous_jobs(cfg, data_only):
        sched.add_job(lambda: run_slot_jobs([("intraday", _intraday)], "continuous", datetime.now(UTC), workdir, cfg, fake),
                      "interval", seconds=seconds, id=name, coalesce=True, max_instances=1, misfire_grace_time=seconds)


def serve(workdir: Path, fake: bool, data_only: bool = False, refresh_now: bool = False) -> None:  # pragma: no cover - long-running process
    from apscheduler.schedulers.blocking import BlockingScheduler

    cfg = load_config()
    started(workdir, cfg, data_only, datetime.now(UTC))
    sched = BlockingScheduler(timezone="UTC")
    add_jobs(sched, workdir, cfg, fake, data_only, refresh_now)
    print(f"Scheduler running for {workdir}{', data jobs only' if data_only else ''}. Slots: "
          + ", ".join(f"{s} {h:02d}:{m:02d} {tz or 'UTC'}" for s, h, m, tz, _ in scheduled_slots(cfg, data_only))
          + f". News every {cfg.news.poll_minutes:g} minutes. Price check every {cfg.sources.recorder.catch_up_check_minutes:g} minutes"
          + ("" if data_only else f". Missed decision check every {cfg.execution.missed_decision_check_minutes:g} minutes")
          + f". Price history check every {cfg.sources.recorder.history_check_hours:g} hours"
          + "".join(f". Continuous trading every {sec} seconds" for _, sec in continuous_jobs(cfg, data_only)), flush=True)
    sched.start()


if __name__ == "__main__":  # pragma: no cover
    parser = argparse.ArgumentParser(description="Follow-the-sun jobs. Paper only. No orders.")
    parser.add_argument("command", choices=["serve", "week", "refresh"],
                        help="serve: run on schedule. week: simulate seven days. refresh: run the data jobs now")
    parser.add_argument("--workdir", default="var/live")
    parser.add_argument("--fake", action="store_true")
    parser.add_argument("--start", default=None)
    parser.add_argument("--jobs", default=None, help=f"refresh only these, comma separated: {', '.join(DATA_JOBS)}")
    parser.add_argument("--data-only", action="store_true", help="serve: schedule data jobs only, never order jobs")
    parser.add_argument("--refresh-now", action="store_true", help="serve: run the data jobs once at start")
    args = parser.parse_args()
    if args.command == "refresh":
        for r in refresh(Path(args.workdir), names=args.jobs.split(",") if args.jobs else None, fake=args.fake):
            print(f"{r['job']:<15} {describe(r)}")
    elif args.command == "serve":
        serve(Path(args.workdir), args.fake, data_only=args.data_only, refresh_now=args.refresh_now)
    else:
        rep = run_week(date.fromisoformat(args.start) if args.start else date.today(), Path(args.workdir), fake=args.fake)
        print(json.dumps({"ok": rep.ok, "runs": len(rep.runs), "failures": rep.failures}, default=str, indent=2))

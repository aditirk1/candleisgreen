"""Scheduled jobs (spec decision Q13). Every job is safe to rerun and catches up after a gap.

Oracle Cloud Always Free runs these on a schedule. The same commands run on Aditi's
computer as the fallback: `fallback` checks the heartbeat and runs `catch-up` when the
cloud run is missing. No artificial load is generated to avoid Oracle's idle rule.

    python -m candleisgreen.jobs record   --workdir var/live [--fake]
    python -m candleisgreen.jobs catch-up --workdir var/live [--fake]
    python -m candleisgreen.jobs fallback --workdir var/live [--fake]
    python -m candleisgreen.jobs heartbeat --workdir var/live
    python -m candleisgreen.jobs fix-early-closes --workdir var/live
    python -m candleisgreen.jobs coverage --workdir var/live   # why symbols have no bar, per session
    python -m candleisgreen.jobs repair --workdir var/live     # re-request unexplained gaps now
    python -m candleisgreen.jobs backup --workdir var/live --to /var/backups/candleisgreen
    python -m candleisgreen.jobs backfill --workdir var/live   # history from 2016, survivorship-biased, resumable
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from .core.config import AppConfig, load_config
from .core.timeutil import ensure_utc, local_to_utc, utc_now
from .data.instruments import InstrumentMaster
from .data.pit_store import PointInTimeStore
from .sources import recorder
from .calendars import close_local, is_trading_day
from .sources.alpaca import AlpacaData, HttpTransport, TooEarlyError

HEARTBEAT = "heartbeat.json"


def write_heartbeat(workdir: Path, job: str, status: str, now: datetime, detail: dict) -> None:
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / HEARTBEAT).write_text(json.dumps(
        {"job": job, "status": status, "finished_at": ensure_utc(now).isoformat(), **detail}, default=str))


def read_heartbeat(workdir: Path) -> Optional[dict]:
    path = workdir / HEARTBEAT
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except Exception:
        return None


def heartbeat_stale(workdir: Path, now: datetime, max_age_hours: float) -> bool:
    beat = read_heartbeat(workdir)
    if beat is None or beat.get("status") != "ok":
        return True
    age = ensure_utc(now) - datetime.fromisoformat(beat["finished_at"])
    return age > timedelta(hours=max_age_hours)


def feed_status(workdir: Path, now: datetime, cfg: AppConfig, last_recorded: Optional[date], known: bool = True) -> dict:
    """OK when the latest session the free data allows is recorded and complete, STALE otherwise.
    Judged on the data, not on the clock, so a weekend without new sessions stays OK. When the
    database could not be read (`known` False) the heartbeat age decides instead."""
    beat = read_heartbeat(workdir) or {}
    expected = last_collectable_session(now, cfg)
    if not known:
        stale = heartbeat_stale(workdir, now, cfg.sources.recorder.heartbeat_max_age_hours)
        return {"status": "STALE" if stale else "OK", "expected_session": expected.isoformat(), "last_recorded": None,
                "reason": "Price database busy, judged by the last run time", "last_run": beat.get("finished_at"), "job": beat.get("job")}
    ok = last_recorded is not None and last_recorded >= expected
    reason = (f"Recorded through {last_recorded}" if ok else
              f"Latest recorded session {last_recorded or 'none'}, the free data allows {expected}")
    status = "OK" if ok else "STALE"
    if not ok and beat.get("status") == "failed":
        reason += f". Last run failed: {beat.get('error', 'no detail')}"
    if not ok and beat.get("status") == "running":
        age = ensure_utc(now) - datetime.fromisoformat(beat["finished_at"])
        if age <= timedelta(minutes=cfg.sources.recorder.running_max_minutes):
            status = "UPDATING"
            reason += f". Collecting the missing sessions now, started {int(age.total_seconds() // 60)} minutes ago"
        else:
            reason += ". A collection started but did not finish. The scheduler was probably stopped or the computer slept"
    return {"status": status, "expected_session": expected.isoformat(),
            "last_recorded": last_recorded.isoformat() if last_recorded else None, "reason": reason,
            "last_run": beat.get("finished_at"), "job": beat.get("job")}


def prices_behind(workdir: Path, now: datetime, cfg: AppConfig) -> bool:
    """True when the latest session the free data allows is not recorded yet. A busy database counts as
    not behind, so the check never waits on a job that is writing."""
    if not (Path(workdir) / "pit.duckdb").exists():
        return True
    from .data.instruments import InstrumentMaster
    from .data.pit_store import PointInTimeStore
    try:
        store = PointInTimeStore(Path(workdir) / "pit.duckdb", read_only=True, lock_wait_seconds=cfg.sources.recorder.website_db_wait_seconds)
    except Exception:  # noqa: BLE001
        return False
    try:
        recorded = InstrumentMaster.reader(store.connection).recorded_dates()
    finally:
        store.close()
    return not recorded or max(recorded) < last_collectable_session(now, cfg)


def history_state(workdir: Path, now: datetime, cfg: AppConfig) -> tuple[str, date]:
    """Whether the price record reaches back far enough for stock decisions (D-192): "ok", "short", or
    "busy" when a data job holds the database and nobody can tell (D-199). Also the date it must reach,
    never earlier than the free history start."""
    want = max(last_collectable_session(now, cfg) - timedelta(days=cfg.sources.recorder.history_days),
               cfg.sources.alpaca.history_start)
    if not (Path(workdir) / "pit.duckdb").exists():
        return "short", want
    try:
        store = PointInTimeStore(Path(workdir) / "pit.duckdb", read_only=True, lock_wait_seconds=cfg.sources.recorder.website_db_wait_seconds)
    except Exception:  # noqa: BLE001
        return "busy", want
    try:
        recorded = InstrumentMaster.reader(store.connection).recorded_dates()
    finally:
        store.close()
    # Ten days of slack: the first session on record can fall after a weekend or holiday.
    return ("short" if not recorded or min(recorded) > want + timedelta(days=10) else "ok"), want


def history_start_needed(workdir: Path, now: datetime, cfg: AppConfig) -> Optional[date]:
    """The date the record must reach back to while it is short, else None. A busy database counts as short,
    so nothing is taken as finished that was never checked (D-199)."""
    state, want = history_state(workdir, now, cfg)
    return None if state == "ok" else want


def last_collectable_session(now: datetime, cfg: AppConfig) -> date:
    """Most recent trading session whose close plus the free-plan delay has passed. Weekends and
    market holidays are skipped, so Saturday, Sunday and Monday before the close all give Friday."""
    tz = cfg.time.market_timezone
    day = ensure_utc(now).astimezone(ZoneInfo(tz)).date()
    for _ in range(15):
        close = close_local(day, cfg.sources.recorder.close_time_local)
        ready = local_to_utc(day, close, tz) + timedelta(minutes=cfg.sources.alpaca.sip_delay_minutes)
        if is_trading_day(day) and ensure_utc(now) >= ready:
            return day
        day -= timedelta(days=1)
    raise RuntimeError("no trading session found in the last 15 days. Check the holiday list")


def _Db(workdir: Path, cfg: AppConfig, read_only: bool = False):
    from .data.db import open_db
    return open_db(workdir, cfg, read_only)


def _sessions_to_record(recorded: set, now: datetime, cfg: AppConfig) -> list[date]:
    end = last_collectable_session(now, cfg)
    day = (max(recorded) + timedelta(days=1)) if recorded else end
    out = []
    while day <= end:
        if is_trading_day(day) and day not in recorded:
            out.append(day)
        day += timedelta(days=1)
    return out


def _record_days(workdir: Path, data: AlpacaData, days: list[date], now: datetime, cfg: AppConfig) -> tuple[list[date], int]:
    """Fetch each session with the database closed, then write it in a short open. A session that fails
    to fetch writes nothing, and the sessions before it stay recorded."""
    done, added = [], 0
    for day in days:
        try:
            fetched = recorder.fetch_session(day, data, now)
        except TooEarlyError:
            break
        with _Db(workdir, cfg) as (store, master):
            added += recorder.write_session(fetched, store, master, now, cfg).observations_added
        done.append(day)
    return done, added


def _repair(workdir: Path, data: AlpacaData, now: datetime, cfg: AppConfig) -> list[dict]:
    from .data import coverage
    with _Db(workdir, cfg) as (store, master):
        plan = coverage.plan_repair(store, master, cfg)
    out = []
    for day, symbols, attempts in plan:
        rows = data.daily_bars(symbols, day, day, now)
        with _Db(workdir, cfg) as (store, master):
            out.append(coverage.apply_repair(store, master, cfg, day, symbols, attempts, rows, now, data.synthetic))
    return out


def _data(cfg: AppConfig, fake: bool, now: datetime) -> AlpacaData:
    if fake:
        from .sources.alpaca_fake import FakeAlpacaTransport

        return AlpacaData(FakeAlpacaTransport(now=now), cfg.sources.alpaca, cfg.sources.recorder.close_time_local)
    return AlpacaData(HttpTransport(cfg.sources.alpaca), cfg.sources.alpaca, cfg.sources.recorder.close_time_local)


def run(job: str, workdir: Path, fake: bool, now: Optional[datetime] = None, cfg: Optional[AppConfig] = None) -> dict:
    cfg = cfg or load_config()
    now = ensure_utc(now or utc_now())
    if job == "heartbeat":
        return {"stale": heartbeat_stale(workdir, now, cfg.sources.recorder.heartbeat_max_age_hours),
                "heartbeat": read_heartbeat(workdir)}
    if job == "fallback" and not heartbeat_stale(workdir, now, cfg.sources.recorder.heartbeat_max_age_hours):
        return {"ran": False, "reason": "heartbeat is fresh"}
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        from .data import coverage
        from .data.corrections import fix_early_closes
        # Correct earlier recording errors first. Idempotent, and it never deletes a row.
        with _Db(workdir, cfg, read_only=(job == "coverage") and (workdir / "pit.duckdb").exists()) as (store, master):
            corrected = {} if job == "coverage" else fix_early_closes(store, cfg, now)
            if job == "coverage":
                from .data.backfill import history_summary
                forward = [c for c in coverage.report(store, master, cfg)
                           if any(r["asset_list_snapshot_taken"] for r in master.completeness(c.session_date))]
                return {"ran": True, "history": history_summary(store.connection),
                        "sessions": [c.__dict__ | {"session_date": c.session_date.isoformat()} for c in forward]}
            recorded = master.recorded_dates()
        if job == "fix-early-closes":
            write_heartbeat(workdir / "heartbeats" / "corrections", job, "ok", now, {"corrected": corrected})
            return {"ran": True, "corrected": corrected}
        data = _data(cfg, fake, now)
        if job in ("record", "catch-up", "fallback"):
            # Shown as UPDATING while it runs, so a catch-up is never mistaken for a missed run.
            write_heartbeat(workdir, job, "running", now, {"started_at": now.isoformat(), "previous": read_heartbeat(workdir)})
        if job == "repair":
            repaired = _repair(workdir, data, now, cfg)
            write_heartbeat(workdir / "heartbeats" / "repair", job, "ok", now, {"repaired": repaired})
            return {"ran": True, "repaired": repaired}
        if job == "record":
            day = last_collectable_session(now, cfg)
            days, added = _record_days(workdir, data, [day], now, cfg)
            detail = {"sessions": [d.isoformat() for d in days], "observations_added": added, "corrected": corrected}
        elif job in ("catch-up", "fallback"):
            days, _ = _record_days(workdir, data, _sessions_to_record(recorded, now, cfg), now, cfg)
            detail = {"sessions": [d.isoformat() for d in days], "corrected": corrected}
        else:
            raise ValueError(f"unknown job {job}")
        # Bounded repair of recent sessions with unexplained gaps. A failure here is reported, and the
        # sessions stay marked incomplete in the coverage report. It never undoes what was recorded.
        try:
            detail["repaired"] = _repair(workdir, data, now, cfg)
        except Exception as exc:  # noqa: BLE001
            detail["repair_error"] = f"{type(exc).__name__}: {exc}"
        write_heartbeat(workdir, job, "ok", now, detail)
        return {"ran": True, **detail}
    except Exception as exc:
        if job != "coverage":
            write_heartbeat(workdir, job, "failed", now, {"error": f"{type(exc).__name__}: {exc}"})
        raise


def coverage_text(sessions: list[dict]) -> str:
    """The coverage report as a plain table."""
    if not sessions:
        return "No recorded sessions yet."
    names = {"outside_feed": "outside the consolidated feed", "not_tradable": "not tradable", "new_listing": "new listing",
             "no_recent_trading": "no recent trading", "unexplained": "unexplained"}
    lines = []
    for c in sessions:
        lines.append(f"{c['session_date']}  {c['state']:<11} {c['received']:>6} of {c['expected']:>6} have a bar, "
                     f"{c['missing']} missing, {c['attempts']} repair attempts")
        for k, v in sorted(c["reasons"].items(), key=lambda kv: -kv[1]):
            lines.append(f"    {v:>6}  {names.get(k, k)}")
        if c["unexplained"]:
            lines.append(f"    unexplained, first {min(10, len(c['unexplained']))}: {', '.join(c['unexplained'][:10])}")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="CandleIsGreen scheduled jobs. Paper only.")
    parser.add_argument("job", choices=["record", "catch-up", "fallback", "heartbeat", "fix-early-closes", "coverage", "repair", "backup", "backfill"])
    parser.add_argument("--start", default=None, help="backfill: first date, no earlier than the free history start (2016-01-04)")
    parser.add_argument("--to", default=None, help="backup: the folder that receives dated backups")
    parser.add_argument("--workdir", default="var/live")
    parser.add_argument("--fake", action="store_true", help="use the offline synthetic market")
    args = parser.parse_args(argv)
    from .data.pit_store import DatabaseBusyError
    if args.job == "backfill":
        from .data import backfill
        cfg = load_config()
        now = utc_now()
        try:
            out = backfill.run(_data(cfg, args.fake, now), lambda: _Db(Path(args.workdir), cfg), cfg, now,
                               start=date.fromisoformat(args.start) if args.start else None,
                               last_collectable=last_collectable_session(now, cfg), progress=lambda m: print(m, flush=True))
        except DatabaseBusyError as exc:
            print(f"Not run. {exc}.", file=sys.stderr)
            return 2
        print(json.dumps(out))
        return 0
    if args.job == "backup":
        from .backup import backup
        if not args.to:
            print("Not run. Give a destination with --to", file=sys.stderr)
            return 2
        try:
            print(json.dumps(backup(Path(args.workdir), Path(args.to), load_config(), utc_now())))
        except DatabaseBusyError as exc:
            print(f"Not run. {exc}.", file=sys.stderr)
            return 2
        return 0
    try:
        out = run(args.job, Path(args.workdir), args.fake)
    except DatabaseBusyError as exc:
        print(f"Not run. {exc}.", file=sys.stderr)
        return 2
    if args.job == "coverage":
        h = out.get("history") or {}
        if h.get("backfilled_from"):
            print(f"History {h['backfilled_from']} to {h['backfilled_to']}: backfilled, {h['backfill_label']}, research only.")
        if h.get("forward_from"):
            print(f"Forward record from {h['forward_from']}: recorded each session with an asset-list snapshot.\n")
        print(coverage_text(out["sessions"]))
        return 0
    print(json.dumps(out, default=str))
    return 1 if args.job == "heartbeat" and out["stale"] else 0


if __name__ == "__main__":
    sys.exit(main())

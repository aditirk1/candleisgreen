"""Daily bar coverage: why a symbol has no bar, what each session's state is, and a bounded repair.

Policy (settings in sources.recorder):
- Each missing symbol gets a reason, checked in this order:
  outside_feed       its exchange is not one the consolidated feed covers (for example OTC)
  not_tradable       the asset list marked it not tradable at the snapshot
  new_listing        first seen after the earliest recorded session and never had a bar
  no_recent_trading  no bar in the last `coverage_lookback_sessions` recorded sessions
  unexplained        none of the above: a request failure or a gap at the source
  With no earlier session recorded, only the first two can be judged, so the rest stay unexplained.
- A session is
  complete     no symbol missing
  reconciled   every missing symbol explained, or still unexplained after `repair_max_attempts` re-requests
  incomplete   unexplained symbols remain and a re-request is still due
- A repair re-requests only unexplained symbols of recent incomplete sessions. Bars it finds count as
  usable from the repair time, never earlier. Each repair adds a completeness record named repair-N, so
  every attempt is kept and counted, even two at the same moment.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional

from ..core.config import AppConfig
from ..core.schemas import CollectionMode
from ..core.timeutil import ensure_utc, from_micros, local_to_utc, to_micros
from .instruments import CompletenessRecord, InstrumentMaster
from .pit_store import PointInTimeStore

REASONS = ("outside_feed", "not_tradable", "new_listing", "no_recent_trading", "unexplained")
MARKET_TZ = "America/New_York"


@dataclass
class SessionCoverage:
    session_date: date
    state: str
    expected: int
    received: int
    missing: int
    attempts: int
    reasons: dict[str, int]
    unexplained: list[str] = field(default_factory=list)


def _latest(master: InstrumentMaster, day: date) -> Optional[dict]:
    recs = master.completeness(day)
    return recs[-1] if recs else None


def _first_ts(rows):
    return rows[0][0] if rows else None


def classify(store: PointInTimeStore, master: InstrumentMaster, cfg: AppConfig, day: date) -> dict[str, str]:
    rec = _latest(master, day)
    if rec is None:
        return {}
    missing = [s for s in (rec["missing_symbols"] or "").split(",") if s]
    conn = store.connection
    earlier = sorted(d for d in master.recorded_dates() if d < day)
    window = earlier[-cfg.sources.recorder.coverage_lookback_sessions:]
    snapshot = rec["snapshot_taken_at"] or rec["collected_at"]
    first_session_us = None
    if earlier:
        first = master.completeness(earlier[0])
        first_session_us = first[0]["collected_at"] if first else None
    covered = set(cfg.markets.us_exchanges)
    out: dict[str, str] = {}
    for sym in missing:
        iid = master.instrument_for_symbol(sym)
        exch = _first_ts(conn.execute("SELECT exchange FROM symbol_history WHERE symbol = ? ORDER BY last_seen_at DESC LIMIT 1", [sym]).fetchall())
        if exch is not None and exch not in covered:
            out[sym] = "outside_feed"
            continue
        trad = _first_ts(conn.execute("SELECT tradable FROM status_history WHERE instrument_id = ? AND observed_at <= ? "
                                      "ORDER BY observed_at DESC LIMIT 1", [iid, snapshot]).fetchall()) if iid else None
        if trad is False:
            out[sym] = "not_tradable"
            continue
        if not window or iid is None:
            out[sym] = "unexplained"
            continue
        day_close = local_to_utc(day, "00:00", MARKET_TZ)
        ever = _first_ts(conn.execute("SELECT count(*) FROM observations WHERE instrument_id = ? AND field = 'close' AND event_time < ?",
                                      [iid, to_micros(day_close)]).fetchall())
        seen = _first_ts(conn.execute("SELECT first_seen_at FROM instruments WHERE instrument_id = ?", [iid]).fetchall())
        if not ever and first_session_us is not None and seen is not None and seen > first_session_us:
            out[sym] = "new_listing"
            continue
        start = local_to_utc(window[0], "00:00", MARKET_TZ)
        recent = _first_ts(conn.execute("SELECT count(*) FROM observations WHERE instrument_id = ? AND field = 'close' "
                                        "AND event_time >= ? AND event_time < ?",
                                        [iid, to_micros(start), to_micros(day_close)]).fetchall())
        out[sym] = "no_recent_trading" if not recent else "unexplained"
    return out


def session(store: PointInTimeStore, master: InstrumentMaster, cfg: AppConfig, day: date) -> Optional[SessionCoverage]:
    recs = master.completeness(day)
    if not recs:
        return None
    rec = recs[-1]
    reasons = classify(store, master, cfg, day)
    attempts = sum(1 for r in recs if r["collection_mode"].startswith("repair"))
    unexplained = sorted(s for s, r in reasons.items() if r == "unexplained")
    if not reasons:
        state = "complete"
    elif not unexplained or attempts >= cfg.sources.recorder.repair_max_attempts:
        state = "reconciled"
    else:
        state = "incomplete"
    return SessionCoverage(day, state, rec["symbols_expected"], rec["bars_received"], len(reasons), attempts,
                           dict(Counter(reasons.values())), unexplained)


def report(store: PointInTimeStore, master: InstrumentMaster, cfg: AppConfig, sessions: Optional[int] = None) -> list[SessionCoverage]:
    days = sorted(d for d in master.recorded_dates() if any(r["session_open"] for r in master.completeness(d)))
    if sessions:
        days = days[-sessions:]
    return [c for d in days if (c := session(store, master, cfg, d)) is not None]


def plan_repair(store: PointInTimeStore, master: InstrumentMaster, cfg: AppConfig) -> list[tuple[date, list[str], int]]:
    """(session, unexplained symbols, attempts so far) for each recent incomplete session. Reads only."""
    return [(c.session_date, c.unexplained, c.attempts) for c in report(store, master, cfg, cfg.sources.recorder.repair_window_sessions)
            if c.state == "incomplete"]


def apply_repair(store: PointInTimeStore, master: InstrumentMaster, cfg: AppConfig, day: date, requested: list[str], attempts: int,
                 rows: dict, now: datetime, synthetic: bool) -> dict:
    """Write what a re-request found and record the attempt. Late bars count from `now`."""
    from ..sources.recorder import SOURCE, bars_to_observations
    found = sorted(s for s, r in rows.items() if r and s in requested)
    obs = []
    for sym in found:
        iid = master.instrument_for_symbol(sym)
        if iid is None:
            continue
        exch = _first_ts(store.connection.execute("SELECT exchange FROM symbol_history WHERE symbol = ? ORDER BY last_seen_at DESC LIMIT 1", [sym]).fetchall()) or ""
        obs += bars_to_observations(sym, iid, exch, rows[sym], now, CollectionMode.BACKFILL, cfg, synthetic, usable_not_before=now)
    added = store.add(obs)
    last = _latest(master, day)
    still = tuple(sorted(set(s for s in (last["missing_symbols"] or "").split(",") if s) - set(found)))
    master.add_completeness(CompletenessRecord(
        session_date=day, source=SOURCE, session_open=True, asset_list_snapshot_taken=last["asset_list_snapshot_taken"],
        snapshot_taken_at=from_micros(last["snapshot_taken_at"]) if last["snapshot_taken_at"] else None,
        symbols_expected=last["symbols_expected"], bars_received=last["bars_received"] + len(found),
        missing_symbols=still, collection_mode=f"repair-{attempts + 1}", collected_at=ensure_utc(now)))
    return {"session": day.isoformat(), "requested": len(requested), "found": len(found), "observations_added": added}


def repair(data, store: PointInTimeStore, master: InstrumentMaster, cfg: AppConfig, now: datetime) -> list[dict]:
    """Re-request unexplained missing symbols for recent incomplete sessions, once per call, with the store
    held throughout. Jobs use plan_repair and apply_repair so the store is closed while fetching."""
    return [apply_repair(store, master, cfg, day, syms, attempts, data.daily_bars(syms, day, day, now), now, data.synthetic)
            for day, syms, attempts in plan_repair(store, master, cfg)]

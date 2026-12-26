"""History backfill: daily bars and corporate actions from 2016 up to the first forward-recorded session.

This history is SURVIVORSHIP-BIASED research data, and it is labeled so wherever it is used:
- It is built from today's asset list. Alpaca's inactive list keeps some delisted companies, but not
  every company that existed on a past date, so failed companies are under-represented and past returns
  look better than they were.
- No asset-list snapshot was taken on those days, so their completeness records say so
  (asset_list_snapshot_taken false, collection mode backfill).
- Observations are stored with collection mode backfill and count as known from the close plus the
  free-data delay on their own day, as Alpaca would have served them then.
The Composite labels every result on this history SURVIVORSHIP-BIASED, and such a result cannot pass
an evidence gate (composite/eligibility.py). Only the forward record, kept from the first live session
on, is survivorship-aware.

Mechanics: one asset-list snapshot, then chunks of up to `backfill_symbols_per_chunk` symbols for one
calendar year each. A chunk is fetched with the database closed and written in one short open. Each
finished chunk is recorded, so an interrupted run resumes where it stopped. Only exchanges the
consolidated feed covers are requested.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable, Optional

from ..calendars import is_trading_day
from ..core.config import AppConfig
from ..core.schemas import CollectionMode
from ..core.timeutil import ensure_utc, from_micros, to_micros
from .instruments import CompletenessRecord

LABEL = "SURVIVORSHIP-BIASED"
_DDL = """
CREATE TABLE IF NOT EXISTS backfill_chunks (
    chunk_id VARCHAR PRIMARY KEY, year INTEGER NOT NULL, symbols INTEGER NOT NULL, bars INTEGER NOT NULL,
    observations INTEGER NOT NULL, actions INTEGER NOT NULL, done_at BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS backfill_runs (
    started_at BIGINT NOT NULL, start_date DATE NOT NULL, end_date DATE NOT NULL, symbols INTEGER NOT NULL,
    label VARCHAR NOT NULL, finished_at BIGINT
);
"""


@dataclass(frozen=True)
class Chunk:
    year: int
    start: date
    end: date
    symbols: tuple[str, ...]

    @property
    def chunk_id(self) -> str:
        h = hashlib.sha256(",".join(self.symbols).encode()).hexdigest()[:16]
        return f"{self.year}:{self.start}:{self.end}:{h}"


def _ensure(conn) -> None:
    for stmt in _DDL.strip().split(";"):
        if stmt.strip():
            conn.execute(stmt).fetchall()


def end_date(master, last_collectable: date) -> date:
    """The day before the first forward-recorded session, or the last collectable session if none."""
    rows = master.conn.execute("SELECT min(session_date) FROM completeness WHERE asset_list_snapshot_taken AND collection_mode IN ('live', 'backfill')").fetchall()
    first_forward = rows[0][0] if rows and rows[0][0] else None
    return (first_forward - timedelta(days=1)) if first_forward else last_collectable


def plan(symbols: list[str], start: date, end: date, per_chunk: int) -> list[Chunk]:
    out = []
    for year in range(start.year, end.year + 1):
        ys, ye = max(start, date(year, 1, 1)), min(end, date(year, 12, 31))
        if ys > ye:
            continue
        for i in range(0, len(symbols), per_chunk):
            out.append(Chunk(year, ys, ye, tuple(symbols[i:i + per_chunk])))
    return out


REJECTED = (400, 404, 422)       # HTTP answers that refuse the request itself, so retrying the same request never helps


def _fetch(data, symbols: list[str], start: date, end: date, now: datetime, skipped: list[str]) -> tuple[dict, dict]:
    """Bars and corporate actions for `symbols`. When the provider refuses the request, the batch is split in
    half until the refused symbol is found, and only that symbol is skipped (D-199). Network errors and
    server errors still stop the run, which resumes at this chunk next time."""
    import urllib.error
    try:
        return data.daily_bars(symbols, start, end, now), data.corporate_actions(symbols, start, end)
    except urllib.error.HTTPError as exc:
        if exc.code not in REJECTED:
            raise
        if len(symbols) == 1:
            skipped.append(symbols[0])
            return {}, {}
        mid = len(symbols) // 2
        bars, actions = _fetch(data, symbols[:mid], start, end, now, skipped)
        more_bars, more_actions = _fetch(data, symbols[mid:], start, end, now, skipped)
        bars.update(more_bars)
        for kind, rows in more_actions.items():
            actions.setdefault(kind, []).extend(rows)
        return bars, actions


def run(data, db: Callable, cfg: AppConfig, now: datetime, start: Optional[date] = None, last_collectable: Optional[date] = None,
        progress: Callable[[str], None] = lambda s: None, max_chunks: Optional[int] = None) -> dict:
    """`db()` gives a context manager yielding (store, master), opened only to read or write."""
    from ..sources.recorder import SOURCE, bars_to_observations
    now = ensure_utc(now)
    start = max(start or cfg.sources.alpaca.history_start, cfg.sources.alpaca.history_start)
    covered = set(cfg.markets.us_exchanges)
    assets = data.assets("active") + data.assets("inactive")                 # one snapshot, taken now
    with db() as (store, master):
        _ensure(store.connection)
        mapping = master.apply_snapshot(assets, now)
        end = end_date(master, last_collectable or now.date())
        done = {r[0] for r in store.connection.execute("SELECT chunk_id FROM backfill_chunks").fetchall()}
    exchanges = {a["symbol"]: a.get("exchange", "") for a in assets}
    symbols = sorted(s for s in mapping if exchanges.get(s) in covered)
    if start > end:
        return {"status": "nothing to do", "start": start.isoformat(), "end": end.isoformat()}
    chunks = plan(symbols, start, end, cfg.sources.alpaca.backfill_symbols_per_chunk)
    todo = [c for c in chunks if c.chunk_id not in done]
    with db() as (store, _):
        store.connection.execute("INSERT INTO backfill_runs VALUES (?,?,?,?,?,NULL)",
                                 [to_micros(now), start, end, len(symbols), LABEL]).fetchall()
    progress(f"History {start} to {end}, {len(symbols)} symbols, {len(chunks)} chunks, {len(chunks) - len(todo)} already done")
    totals = {"bars": 0, "observations": 0, "actions": 0, "chunks": 0}
    skipped: list[str] = []
    for n, c in enumerate(todo):
        if max_chunks is not None and n >= max_chunks:
            break
        bars, actions = _fetch(data, list(c.symbols), c.start, c.end, now, skipped)     # database closed while fetching
        with db() as (store, master):
            obs = []
            for sym, rows in bars.items():
                iid = mapping.get(sym) or master.instrument_for_symbol(sym)
                if iid is not None and rows:
                    obs += bars_to_observations(sym, iid, exchanges.get(sym, ""), rows, now, CollectionMode.BACKFILL, cfg, data.synthetic)
            added = store.add(obs)
            acts = master.add_actions(actions, now)
            nbars = sum(len(r) for r in bars.values())
            store.connection.execute("INSERT INTO backfill_chunks VALUES (?,?,?,?,?,?,?)",
                                     [c.chunk_id, c.year, len(c.symbols), nbars, added, acts, to_micros(now)]).fetchall()
        totals["bars"] += nbars
        totals["observations"] += added
        totals["actions"] += acts
        totals["chunks"] += 1
        progress(f"{c.year} chunk {n + 1} of {len(todo)}: {nbars} bars, {acts} corporate actions")
    finished = len(todo) <= totals["chunks"]
    if finished:
        with db() as (store, master):
            _write_completeness(store, master, start, end, len(symbols), now, SOURCE)
            store.connection.execute("UPDATE backfill_runs SET finished_at = ? WHERE started_at = ?", [to_micros(now), to_micros(now)]).fetchall()
    return {"status": "complete" if finished else "partial", "label": LABEL, "start": start.isoformat(), "end": end.isoformat(),
            "symbols": len(symbols), "chunks_total": len(chunks), "chunks_run": totals["chunks"],
            "skipped_symbols": ", ".join(sorted(set(skipped))[:50]) + (f" and {len(set(skipped)) - 50} more" if len(set(skipped)) > 50 else ""),
            **{k: totals[k] for k in ("bars", "observations", "actions")}}


def _write_completeness(store, master, start: date, end: date, n_symbols: int, now: datetime, source: str) -> None:
    """One backfill completeness record per trading day: how many symbols have a close. No snapshot was taken."""
    from zoneinfo import ZoneInfo
    rows = store.connection.execute(
        "SELECT event_time, count(DISTINCT instrument_id) FROM observations WHERE field = 'close' AND collection_mode = 'backfill' "
        "AND vendor IN ('alpaca', 'alpaca_synthetic') GROUP BY event_time").fetchall()
    have: dict[date, int] = {}
    for et, n in rows:                                   # one close time per session, so this is one row per day
        d = from_micros(et).astimezone(ZoneInfo("America/New_York")).date()
        have[d] = max(have.get(d, 0), n)
    recorded = master.recorded_dates()
    d = start
    while d <= end:
        if is_trading_day(d) and d in have and d not in recorded:
            master.add_completeness(CompletenessRecord(
                session_date=d, source=source, session_open=True, asset_list_snapshot_taken=False, snapshot_taken_at=None,
                symbols_expected=n_symbols, bars_received=have[d], missing_symbols=(), collection_mode="backfill",
                collected_at=ensure_utc(now)))
        d += timedelta(days=1)


def history_summary(conn) -> dict:
    """What the stored history is and how far it reaches, for the screens."""
    try:
        r = conn.execute("SELECT min(session_date), max(session_date) FROM completeness WHERE NOT asset_list_snapshot_taken AND collection_mode = 'backfill'").fetchall()[0]
        f = conn.execute("SELECT min(session_date), max(session_date) FROM completeness WHERE asset_list_snapshot_taken").fetchall()[0]
    except Exception:  # noqa: BLE001
        return {}
    return {"backfilled_from": r[0].isoformat() if r[0] else None, "backfilled_to": r[1].isoformat() if r[1] else None,
            "forward_from": f[0].isoformat() if f[0] else None, "forward_to": f[1].isoformat() if f[1] else None,
            "backfill_label": LABEL,
            "note": "History before the forward record was rebuilt from today's asset list, which leaves out many companies "
                    "that failed. Results on it are research only and cannot pass an evidence gate"}

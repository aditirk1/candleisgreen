"""Point-in-time store on DuckDB, exportable to Parquet.

Rules:
1. Rows are append-only. A revised value is a new row with a higher vintage.
2. Models read through `as_of(decision_time)`, which returns only rows whose
   `first_usable_at` is strictly before the decision time, latest usable vintage per key.
3. `assert_no_lookahead` is the build-failing guard. Any consumer that received
   observations by another route must pass them through it before producing output.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional, Sequence

import duckdb
import pyarrow as pa

from ..core.ids import make_id
from ..core.schemas import CollectionMode, Observation
from ..core.timeutil import ensure_utc, from_micros, to_micros



def _first(rows: list):
    """First row or None. Results are always fetched in full, as DuckDB 2.0 requires."""
    return rows[0] if rows else None

class LookaheadError(RuntimeError):
    """An input was not usable at the decision time. This must fail the build."""


_TIME_COLS = ("event_time", "published_at", "vendor_available_at", "ingested_at", "first_usable_at")
_COLUMNS = (
    "observation_id", "instrument_id", "vendor", "raw_symbol", "exchange", "field", "value",
    *_TIME_COLS, "timezone", "currency", "adjustment_method", "vintage", "missing_flag",
    "license", "collection_mode", "source_ref",
)

_ARROW_SCHEMA = pa.schema([
    ("observation_id", pa.string()), ("instrument_id", pa.string()), ("vendor", pa.string()),
    ("raw_symbol", pa.string()), ("exchange", pa.string()), ("field", pa.string()), ("value", pa.float64()),
    *[(name, pa.int64()) for name in _TIME_COLS],
    ("timezone", pa.string()), ("currency", pa.string()), ("adjustment_method", pa.string()),
    ("vintage", pa.int32()), ("missing_flag", pa.bool_()), ("license", pa.string()), ("collection_mode", pa.string()),
    ("source_ref", pa.string()),
])

_DDL = """
CREATE TABLE IF NOT EXISTS observations (
    observation_id VARCHAR PRIMARY KEY,
    instrument_id VARCHAR NOT NULL, vendor VARCHAR NOT NULL, raw_symbol VARCHAR NOT NULL,
    exchange VARCHAR NOT NULL, field VARCHAR NOT NULL, value DOUBLE,
    event_time BIGINT NOT NULL, published_at BIGINT NOT NULL, vendor_available_at BIGINT NOT NULL,
    ingested_at BIGINT NOT NULL, first_usable_at BIGINT NOT NULL,
    timezone VARCHAR NOT NULL, currency VARCHAR NOT NULL, adjustment_method VARCHAR NOT NULL,
    vintage INTEGER NOT NULL, missing_flag BOOLEAN NOT NULL, license VARCHAR NOT NULL,
    collection_mode VARCHAR NOT NULL, source_ref VARCHAR
)
"""


# A recording error is corrected by a new row and a supersede record. The wrong row stays in the
# table for audit and every read skips it. Vendor revisions do not use this: they are new vintages.
_SUPERSEDED_DDL = """
CREATE TABLE IF NOT EXISTS superseded (
    observation_id VARCHAR PRIMARY KEY, replaced_by VARCHAR NOT NULL, reason VARCHAR NOT NULL, recorded_at BIGINT NOT NULL
)
"""
_LIVE = "observation_id NOT IN (SELECT observation_id FROM superseded)"


def assert_no_lookahead(observations: Iterable[Observation], decision_time: datetime) -> None:
    cutoff = ensure_utc(decision_time)
    late = [o for o in observations if o.first_usable_at >= cutoff]
    if late:
        worst = max(late, key=lambda o: o.first_usable_at)
        raise LookaheadError(
            f"{len(late)} input(s) not usable before {cutoff.isoformat()}. "
            f"Example {worst.observation_id} {worst.instrument_id} {worst.field} "
            f"first_usable_at {worst.first_usable_at.isoformat()}"
        )


def snapshot_id(observations: Sequence[Observation]) -> str:
    return make_id("snap", sorted(o.observation_id for o in observations))


def _to_row(obs: Observation) -> tuple:
    data = obs.model_dump()
    out = [obs.observation_id]
    for col in _COLUMNS[1:]:
        value = data[col]
        if col in _TIME_COLS:
            value = to_micros(value)
        elif col == "collection_mode":
            value = value.value
        out.append(value)
    return tuple(out)


def _from_row(row: tuple) -> Observation:
    data = dict(zip(_COLUMNS, row))
    data.pop("observation_id")
    for col in _TIME_COLS:
        data[col] = from_micros(data[col])
    data["collection_mode"] = CollectionMode(data["collection_mode"])
    return Observation(**data)


class AsOfView:
    """A read-only view of what was known strictly before one decision time."""

    def __init__(self, store: "PointInTimeStore", decision_time: datetime):
        self.decision_time = ensure_utc(decision_time)
        self._store = store

    def series(self, instrument_id: str, field: str) -> list[Observation]:
        """Latest usable vintage per event_time, ordered by event_time."""
        rows = self._store._conn.execute(
            f"""
            SELECT {", ".join(_COLUMNS)} FROM (
                SELECT *, row_number() OVER (PARTITION BY instrument_id, vendor, field, event_time
                                             ORDER BY vintage DESC) AS rn
                FROM observations
                WHERE instrument_id = ? AND field = ? AND first_usable_at < ? AND {_LIVE}
            ) WHERE rn = 1 ORDER BY event_time
            """,
            [instrument_id, field, to_micros(self.decision_time)],
        ).fetchall()
        out = [_from_row(r) for r in rows]
        assert_no_lookahead(out, self.decision_time)
        return out

    def values_between(self, field: str, start: datetime, end: datetime) -> dict[str, list[tuple[datetime, float]]]:
        """Every instrument's latest usable value per event time in [start, end], in one query.
        The same availability rule as `series`: only rows usable strictly before the view time."""
        rows = self._store._conn.execute(
            f"""
            SELECT instrument_id, event_time, value, first_usable_at FROM (
                SELECT *, row_number() OVER (PARTITION BY instrument_id, vendor, field, event_time
                                             ORDER BY vintage DESC) AS rn
                FROM observations
                WHERE field = ? AND first_usable_at < ? AND event_time >= ? AND event_time <= ? AND {_LIVE}
            ) WHERE rn = 1 AND value IS NOT NULL ORDER BY instrument_id, event_time
            """,
            [field, to_micros(self.decision_time), to_micros(ensure_utc(start)), to_micros(ensure_utc(end))],
        ).fetchall()
        out: dict[str, list[tuple[datetime, float]]] = {}
        for iid, et, value, usable in rows:
            if usable >= to_micros(self.decision_time):
                raise LookaheadError(f"{iid} value usable at {usable} read at {self.decision_time}")
            out.setdefault(iid, []).append((from_micros(et), value))
        return out


class DatabaseBusyError(RuntimeError):
    """Another process holds the database file. DuckDB lets one process write, and nobody else open the
    file while it does. The message names the process when DuckDB reports it."""

    def __init__(self, path: str, holder: Optional[str], waited: float):
        self.holder = holder
        who = f"process {holder}" if holder else "another process"
        super().__init__(f"{path} is in use by {who}. Usually a CandleIsGreen job is writing (make live collects data on "
                         f"schedule). Waited {waited:.0f} seconds. Try again when that job finishes")


def _connect(path: str, read_only: bool, wait_seconds: float) -> duckdb.DuckDBPyConnection:
    """Open with retries while another process holds the lock, for at most `wait_seconds`."""
    import re
    import time
    start, delay = time.monotonic(), 0.25
    while True:
        try:
            return duckdb.connect(path, read_only=read_only)
        except duckdb.IOException as exc:
            text = str(exc)
            if "lock" not in text.lower():
                raise
            waited = time.monotonic() - start
            if waited >= wait_seconds:
                m = re.search(r"\(PID (\d+)\)", text)
                raise DatabaseBusyError(path, m.group(1) if m else None, waited) from exc
            time.sleep(min(delay, max(0.0, wait_seconds - waited)))
            delay = min(delay * 2, 5.0)


class PointInTimeStore:
    def __init__(self, path: str | Path = ":memory:", read_only: bool = False, lock_wait_seconds: float = 0.0):
        """`lock_wait_seconds` is how long to keep trying while another process holds the file."""
        self._conn = _connect(str(path), read_only, lock_wait_seconds)
        if not read_only:
            self._conn.execute(_DDL).fetchall()
            self._conn.execute(_SUPERSEDED_DDL).fetchall()

    def close(self) -> None:
        self._conn.close()

    @property
    def connection(self) -> duckdb.DuckDBPyConnection:
        """Shared with the instrument master so both live in one database file."""
        return self._conn

    def add(self, observations: Iterable[Observation]) -> int:
        """Append observations in one bulk insert. Returns the count of new rows. Duplicates are ignored."""
        rows: dict[str, tuple] = {}
        for obs in observations:
            row = _to_row(obs)
            rows.setdefault(row[0], row)
        if not rows:
            return 0
        columns = list(zip(*rows.values()))
        table = pa.table({name: list(values) for name, values in zip(_COLUMNS, columns)},
                         schema=_ARROW_SCHEMA)
        before = self.count()
        self._conn.register("_incoming", table)
        try:
            self._conn.execute(
                f"INSERT INTO observations SELECT {', '.join(_COLUMNS)} FROM _incoming ON CONFLICT DO NOTHING"
            ).fetchall()
        finally:
            self._conn.unregister("_incoming")
        return self.count() - before

    def count(self) -> int:
        return _first(self._conn.execute("SELECT count(*) FROM observations").fetchall())[0]

    def supersede(self, old_id: str, new: Observation, reason: str, at: datetime) -> bool:
        """Correct a recording error: store the corrected row, then mark the old one superseded.
        Returns False when the old row was already superseded."""
        if _first(self._conn.execute("SELECT 1 FROM superseded WHERE observation_id = ?", [old_id]).fetchall()):
            return False
        self.add([new])
        self._conn.execute("INSERT INTO superseded VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
                           [old_id, new.observation_id, reason, to_micros(ensure_utc(at))]).fetchall()
        return True

    def superseded_count(self) -> int:
        try:
            return _first(self._conn.execute("SELECT count(*) FROM superseded").fetchall())[0]
        except duckdb.CatalogException:
            return 0

    def as_of(self, decision_time: datetime) -> AsOfView:
        return AsOfView(self, decision_time)

    def unsafe_all(self, instrument_id: str, field: str) -> list[Observation]:
        """Every row regardless of availability. For audits and leak fixtures only."""
        rows = self._conn.execute(
            f"SELECT {', '.join(_COLUMNS)} FROM observations WHERE instrument_id = ? AND field = ? "
            "ORDER BY event_time, vintage",
            [instrument_id, field],
        ).fetchall()
        return [_from_row(r) for r in rows]

    def export_parquet(self, path: str | Path) -> None:
        self._conn.execute(f"COPY observations TO '{Path(path).as_posix()}' (FORMAT PARQUET)").fetchall()

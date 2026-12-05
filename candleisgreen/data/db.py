"""Short, waited opens of the price database.

DuckDB lets one process write a database file, and while it writes no other process can open it, not
even to read. So every job opens the file only for the moment it reads or writes, never while it waits
on the network, and waits up to `sources.recorder.db_lock_wait_seconds` when another process holds it.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from ..core.config import AppConfig
from .instruments import InstrumentMaster
from .pit_store import PointInTimeStore


@contextmanager
def open_db(workdir: Path, cfg: AppConfig, read_only: bool = False) -> Iterator[tuple[PointInTimeStore, InstrumentMaster]]:
    store = PointInTimeStore(Path(workdir) / "pit.duckdb", read_only=read_only, lock_wait_seconds=cfg.sources.recorder.db_lock_wait_seconds)
    try:
        yield store, (InstrumentMaster.reader(store.connection) if read_only else InstrumentMaster(store.connection))
    finally:
        store.close()

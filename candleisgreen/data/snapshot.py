"""An in-memory copy of what a trading job needs, taken in one short read.

The trading jobs (pre-open check, execution) spend most of their time on the network: quotes, the
risk service, the broker and SEC filings. Holding the price database open through that would lock
every writer out for up to an hour. Instead they take this copy in a few seconds, close the file, and
run unchanged against the copy. The copy keeps the read rules: superseded rows are left out, and
reads still go through the point-in-time view.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

from ..core.config import AppConfig
from .instruments import InstrumentMaster
from .pit_store import _COLUMNS, PointInTimeStore

# Instrument master, issuer, classification and cluster tables. Small next to the observations.
SMALL_TABLES = ("instruments", "symbol_history", "status_history", "corporate_actions", "issuers", "classifications",
                "entity_names", "entity_profiles", "cluster_runs", "cluster_members", "completeness")


def memory_copy(workdir: Path, cfg: AppConfig, instrument_ids: Iterable[str], fields: Iterable[str] = ("close", "volume")
                ) -> tuple[PointInTimeStore, InstrumentMaster]:
    ids, flds = sorted(set(instrument_ids)), sorted(set(fields))
    src = PointInTimeStore(Path(workdir) / "pit.duckdb", read_only=True, lock_wait_seconds=cfg.sources.recorder.db_lock_wait_seconds)
    try:
        sc = src.connection
        have = {r[0] for r in sc.execute("SELECT table_name FROM information_schema.tables").fetchall()}
        tables = {t: sc.execute(f"SELECT * FROM {t}").to_arrow_table() for t in SMALL_TABLES if t in have}
        live = "AND observation_id NOT IN (SELECT observation_id FROM superseded)" if "superseded" in have else ""
        obs = None
        if ids and flds:
            obs = sc.execute(
                f"SELECT {', '.join(_COLUMNS)} FROM observations WHERE instrument_id IN ({', '.join('?' * len(ids))}) "
                f"AND field IN ({', '.join('?' * len(flds))}) {live}", [*ids, *flds]).to_arrow_table()
    finally:
        src.close()                                                     # the file is free again from here on
    mem = PointInTimeStore(":memory:")
    master = InstrumentMaster(mem.connection)
    mc = mem.connection
    existing = {r[0] for r in mc.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    for name, table in {**tables, **({"observations": obs} if obs is not None else {})}.items():
        mc.register("_copy", table)
        try:
            if name in existing:
                mc.execute(f"INSERT INTO {name} SELECT * FROM _copy").fetchall()
            else:
                mc.execute(f"CREATE TABLE {name} AS SELECT * FROM _copy").fetchall()
        finally:
            mc.unregister("_copy")
    return mem, master

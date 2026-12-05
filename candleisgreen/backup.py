"""Consistent backups of a data directory while the system keeps running.

- The price database (DuckDB) is opened for writing, which waits for any running job and keeps new
  writers out, checkpointed so the main file holds everything, and copied while the lock is held.
- Each SQLite file (journal, audit, research, risk audit and others) is copied with SQLite's online
  backup, which is consistent even while another process uses it.
- Everything else (heartbeats, exchange-rate files, risk limits and kill-switch state) is copied as is.
  Logs are left out.
Each backup is a folder named by its UTC time, written under a temporary name and renamed when complete,
so a half-written backup never looks finished. Only the newest `keep` backups are kept.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from .core.config import AppConfig
from .core.timeutil import ensure_utc
from .data.pit_store import PointInTimeStore

SKIP_DIRS = {"logs"}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def backup(workdir: Path, dest: Path, cfg: AppConfig, now: datetime, keep: int | None = None) -> dict:
    workdir, dest = Path(workdir), Path(dest)
    keep = keep or cfg.sources.recorder.backup_keep
    stamp = ensure_utc(now).strftime("%Y%m%dT%H%M%SZ")
    final = dest / stamp
    tmp = dest / f".{stamp}.partial"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    files: dict[str, dict] = {}
    for src in sorted(workdir.rglob("*")):
        rel = src.relative_to(workdir)
        if src.is_dir() or rel.parts[0] in SKIP_DIRS or src.suffix in (".wal",) or src.name.endswith((".duckdb.wal", "-journal", "-wal", "-shm")):
            continue
        out = tmp / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        if src.suffix == ".duckdb":
            store = PointInTimeStore(src, lock_wait_seconds=cfg.sources.recorder.db_lock_wait_seconds)
            try:
                store.connection.execute("CHECKPOINT").fetchall()
                shutil.copy2(src, out)
            finally:
                store.close()
        elif src.suffix == ".sqlite":
            s, d = sqlite3.connect(f"file:{src}?mode=ro", uri=True), sqlite3.connect(out)
            try:
                s.backup(d)
            finally:
                s.close()
                d.close()
        else:
            shutil.copy2(src, out)
        files[str(rel)] = {"bytes": out.stat().st_size, "sha256": _sha256(out)}
    (tmp / "MANIFEST.json").write_text(json.dumps({"source": str(workdir.resolve()), "taken_at": ensure_utc(now).isoformat(),
                                                   "files": files}, indent=1))
    tmp.rename(final)
    done = sorted(p for p in dest.iterdir() if p.is_dir() and not p.name.startswith("."))
    removed = [p.name for p in done[:-keep]] if len(done) > keep else []
    for name in removed:
        shutil.rmtree(dest / name)
    return {"backup": str(final), "files": len(files), "bytes": sum(f["bytes"] for f in files.values()), "removed": removed}

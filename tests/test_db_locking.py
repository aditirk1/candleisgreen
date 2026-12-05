"""The price database is held only while writing, a busy database waits and then says who holds it, and
the coverage command never ends in a traceback. Other processes are real subprocesses, because DuckDB
connections inside one process share a single instance and never block each other."""
import subprocess
import sys
import time
from datetime import datetime, timezone

import pytest

from candleisgreen import jobs
from candleisgreen.core.config import load_config
from candleisgreen.data.pit_store import DatabaseBusyError, PointInTimeStore

UTC = timezone.utc
CFG = load_config()
QUICK = CFG.model_copy(update={"sources": CFG.sources.model_copy(update={
    "recorder": CFG.sources.recorder.model_copy(update={"db_lock_wait_seconds": 1})})})


def hold(path, seconds):
    """Another process that opens the database for writing and keeps it for `seconds`."""
    p = subprocess.Popen([sys.executable, "-c", f"import duckdb, time; c = duckdb.connect({str(path)!r}); print('held', flush=True); time.sleep({seconds})"],
                         stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "held"
    return p


def can_write_from_another_process(path) -> bool:
    r = subprocess.run([sys.executable, "-c", f"import duckdb; duckdb.connect({str(path)!r}).close()"], capture_output=True)
    return r.returncode == 0


def test_a_busy_database_waits_then_names_the_holder(tmp_path):
    path = tmp_path / "pit.duckdb"
    PointInTimeStore(path).close()
    p = hold(path, 4)
    try:
        t = time.monotonic()
        with pytest.raises(DatabaseBusyError) as err:
            PointInTimeStore(path, lock_wait_seconds=1)
        assert time.monotonic() - t >= 1
        assert err.value.holder == str(p.pid) and f"process {p.pid}" in str(err.value)
        with pytest.raises(DatabaseBusyError):
            PointInTimeStore(path, read_only=True, lock_wait_seconds=0)        # reading is blocked too while a writer holds it
    finally:
        p.wait()


def test_a_wait_succeeds_when_the_other_process_finishes(tmp_path):
    path = tmp_path / "pit.duckdb"
    PointInTimeStore(path).close()
    p = hold(path, 1.5)
    store = PointInTimeStore(path, lock_wait_seconds=20)
    store.close()
    p.wait()


def test_the_coverage_command_reports_a_busy_database_plainly(tmp_path, monkeypatch, capsys):
    jobs.run("record", tmp_path, fake=True, now=datetime(2026, 11, 20, 22, tzinfo=UTC))
    p = hold(tmp_path / "pit.duckdb", 4)
    try:
        monkeypatch.setattr(jobs, "load_config", lambda: QUICK)
        code = jobs.main(["coverage", "--workdir", str(tmp_path)])
        err = capsys.readouterr().err
        assert code == 2 and err.startswith("Not run.") and f"process {p.pid}" in err and "Traceback" not in err
    finally:
        p.wait()
    assert jobs.main(["coverage", "--workdir", str(tmp_path)]) == 0
    assert "have a bar" in capsys.readouterr().out


def test_recording_does_not_hold_the_database_while_fetching(tmp_path, monkeypatch):
    from candleisgreen.sources.alpaca import BARS_PATH, AlpacaData
    from candleisgreen.sources.alpaca_fake import FakeAlpacaTransport
    path = tmp_path / "pit.duckdb"
    jobs.run("record", tmp_path, fake=True, now=datetime(2026, 11, 18, 22, tzinfo=UTC))   # the database exists
    checks = []

    class Probe:
        synthetic = True

        def __init__(self, inner):
            self.inner = inner

        def get(self, base, path_, params):
            if path_ == BARS_PATH and not checks:
                checks.append(can_write_from_another_process(path))             # during the network fetch
            return self.inner.get(base, path_, params)
    now = datetime(2026, 11, 19, 22, tzinfo=UTC)
    monkeypatch.setattr(jobs, "_data", lambda cfg, fake, now: AlpacaData(Probe(FakeAlpacaTransport(now=now)), cfg.sources.alpaca,
                                                                         cfg.sources.recorder.close_time_local))
    out = jobs.run("catch-up", tmp_path, fake=True, now=now)
    assert out["sessions"] == ["2026-11-19"] and checks == [True]

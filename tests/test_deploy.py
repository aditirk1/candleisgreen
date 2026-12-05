"""Always-on deployment: consistent backups while running, and service files that can only run data jobs,
keep the website on 127.0.0.1, read secrets from a root-only file and restart on failure."""
import json
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

from candleisgreen import jobs
from candleisgreen.backup import backup
from candleisgreen.core.config import load_config
from candleisgreen.data.pit_store import PointInTimeStore
from tests.phase1_env import ROOT

UTC = timezone.utc
CFG = load_config()
NOW = datetime(2026, 11, 20, 22, tzinfo=UTC)


def workdir(tmp_path):
    wd = tmp_path / "live"
    jobs.run("record", wd, fake=True, now=NOW)
    c = sqlite3.connect(wd / "journal.sqlite")
    c.execute("CREATE TABLE t (a INTEGER)")
    c.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(50)])
    c.commit()
    c.close()
    (wd / "logs").mkdir()
    (wd / "logs" / "api.log").write_text("noise")
    return wd


def test_a_backup_is_complete_consistent_and_restorable(tmp_path):
    wd = workdir(tmp_path)
    out = backup(wd, tmp_path / "bk", CFG, NOW)
    b = tmp_path / "bk" / "20261120T220000Z"
    assert out["backup"] == str(b) and not (b / "logs").exists()
    manifest = json.loads((b / "MANIFEST.json").read_text())
    assert {"pit.duckdb", "journal.sqlite", "heartbeat.json"} <= set(manifest["files"])
    src, copy = PointInTimeStore(wd / "pit.duckdb", read_only=True), PointInTimeStore(b / "pit.duckdb", read_only=True)
    assert copy.count() == src.count() > 0
    src.close()
    copy.close()
    assert sqlite3.connect(b / "journal.sqlite").execute("SELECT count(*) FROM t").fetchone()[0] == 50


def test_backups_rotate_and_a_partial_one_never_counts(tmp_path):
    wd = workdir(tmp_path)
    for i in range(4):
        backup(wd, tmp_path / "bk", CFG, NOW + timedelta(days=i), keep=2)
    names = sorted(p.name for p in (tmp_path / "bk").iterdir())
    assert names == ["20261122T220000Z", "20261123T220000Z"]
    (tmp_path / "bk" / ".20261124T220000Z.partial").mkdir()
    backup(wd, tmp_path / "bk", CFG, NOW + timedelta(days=5), keep=2)
    assert sorted(p.name for p in (tmp_path / "bk").iterdir() if not p.name.startswith(".")) == ["20261123T220000Z", "20261125T220000Z"]


def test_a_backup_waits_for_a_running_writer(tmp_path):
    wd = workdir(tmp_path)
    p = subprocess.Popen([sys.executable, "-c", f"import duckdb, time; c = duckdb.connect({str(wd / 'pit.duckdb')!r}); print('held', flush=True); time.sleep(1.5)"],
                         stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "held"
    assert backup(wd, tmp_path / "bk", CFG, NOW)["files"] > 0
    p.wait()


def test_the_backup_command_needs_a_destination(capsys, tmp_path):
    assert jobs.main(["backup", "--workdir", str(tmp_path)]) == 2
    assert "--to" in capsys.readouterr().err


@pytest.fixture
def units(tmp_path):
    out = tmp_path / "units"
    subprocess.run(["bash", str(ROOT / "deploy" / "install.sh"), "--dry-run", str(out)], check=True, capture_output=True)
    return out


def test_services_run_only_data_jobs_on_localhost_with_secrets_outside_the_repo(units):
    texts = {p.name: p.read_text() for p in units.iterdir()}
    assert set(texts) == {"candleisgreen-risk.service", "candleisgreen-api.service", "candleisgreen-scheduler.service",
                          "candleisgreen-backup.service", "candleisgreen-backup.timer"}
    assert "--data-only" in texts["candleisgreen-scheduler.service"]
    assert "--mode manual_simulation" in texts["candleisgreen-api.service"] and "--host" not in texts["candleisgreen-api.service"]
    for name, t in texts.items():
        assert "@" not in t.replace("@.", "")                                       # every placeholder filled
        if name.endswith(".service"):
            assert "EnvironmentFile=/etc/candleisgreen/candleisgreen.env" in t and "NoNewPrivileges=yes" in t
    for name in ("candleisgreen-risk.service", "candleisgreen-api.service", "candleisgreen-scheduler.service"):
        assert "Restart=always" in texts[name]
    assert 'host="127.0.0.1"' in (ROOT / "candleisgreen" / "api" / "__main__.py").read_text()


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="systemd-analyze is not installed")
def test_systemd_accepts_the_service_files(units, tmp_path):
    env = tmp_path / "env"
    env.write_text("")
    for p in units.iterdir():
        p.write_text(p.read_text().replace("/etc/candleisgreen/candleisgreen.env", str(env)).replace("User=", "#User="))
    r = subprocess.run(["systemd-analyze", "verify", *map(str, units.iterdir())], capture_output=True, text=True,
                       env={"SYSTEMD_LOG_LEVEL": "warning", "PATH": "/usr/bin:/bin"})
    assert r.returncode == 0, r.stderr


def test_the_install_script_parses_and_keeps_secrets_out_of_the_repo():
    assert subprocess.run(["bash", "-n", str(ROOT / "deploy" / "install.sh")]).returncode == 0
    script = (ROOT / "deploy" / "install.sh").read_text()
    assert "chmod 600" in script and "APCA_API_KEY_ID=\n" in script                 # an empty template, never a key

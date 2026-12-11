"""scripts/stop.sh stops CandleIsGreen copies left running, and only those."""
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(subprocess.run(["which", "pgrep"], capture_output=True).returncode != 0, reason="pgrep not installed")
def test_stop_ends_a_leftover_scheduler_and_leaves_other_programs_alone():
    ours = subprocess.Popen(["bash", "-c", 'exec -a "python -m candleisgreen.scheduler serve --workdir var/live" sleep 300'])
    other = subprocess.Popen(["bash", "-c", 'exec -a "python -m someotherapp.api" sleep 300'])
    try:
        time.sleep(0.3)
        out = subprocess.run(["bash", str(ROOT / "scripts/stop.sh")], capture_output=True, text=True, timeout=30)
        assert "Stopped." in out.stdout
        assert ours.wait(timeout=5) is not None
        assert other.poll() is None
        again = subprocess.run(["bash", str(ROOT / "scripts/stop.sh")], capture_output=True, text=True, timeout=30)
        assert "not running" in again.stdout
    finally:
        for p in (ours, other):
            p.kill()

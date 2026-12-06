"""Keys saved once outside the repository: private file, values kept on rerun, never printed, loaded by make live."""
import os
import stat
import subprocess

from tests.phase1_env import ROOT


def run_keys(home, answers):
    env = {"HOME": str(home), "PATH": os.environ["PATH"], "SHELL": "/bin/zsh"}
    return subprocess.run(["bash", str(ROOT / "scripts" / "keys.sh")], input=answers, text=True, capture_output=True, env=env, check=True)


def test_keys_are_saved_privately_outside_the_repo_and_kept_on_rerun(tmp_path):
    out = run_keys(tmp_path, "KID\nSECRET123\n\nCandleIsGreen research a@example.com\n\n\ny\n")
    f = tmp_path / ".config" / "candleisgreen" / "keys.env"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert "APCA_API_KEY_ID=KID\n" in f.read_text() and "APCA_API_SECRET_KEY=SECRET123\n" in f.read_text()
    assert "SECRET123" not in out.stdout + out.stderr                                  # never printed
    assert "# CandleIsGreen keys" in (tmp_path / ".zshrc").read_text()
    run_keys(tmp_path, "\n\nFREDKEY\n\n\n\n")                                         # Enter keeps saved values
    text = f.read_text()
    assert "APCA_API_SECRET_KEY=SECRET123\n" in text and "FRED_API_KEY=FREDKEY\n" in text
    assert (tmp_path / ".zshrc").read_text().count("# CandleIsGreen keys") == 1


def test_make_live_loads_the_saved_keys():
    script = (ROOT / "scripts" / "live.sh").read_text()
    assert ".config/candleisgreen/keys.env" in script and "set -a" in script

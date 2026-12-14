"""make status reads the accounts and says in plain words what was decided and what happens next."""
from datetime import datetime, timezone

from candleisgreen import operations, scheduler, status
from candleisgreen.core.config import load_config

UTC = timezone.utc
CFG = load_config()


def test_status_names_the_decision_the_waiting_trades_and_the_next_window(tmp_path):
    cfg = CFG.model_copy(update={"execution": CFG.execution.model_copy(update={"mode": "auto_simulation"})})
    assert any("Run make trade" in line for line in status.report(tmp_path, cfg, datetime(2026, 11, 21, 5, 0, tzinfo=UTC)))
    scheduler.started(tmp_path, cfg, False, datetime(2026, 11, 20, 13, 0, tzinfo=UTC))
    scheduler._history(datetime(2026, 11, 20, 14, 0, tzinfo=UTC), tmp_path, cfg, True)
    operations.decide(datetime(2026, 11, 20, 21, 31, tzinfo=UTC), tmp_path, cfg, True)
    text = "\n".join(status.report(tmp_path, cfg, datetime(2026, 11, 21, 5, 0, tzinfo=UTC)))
    assert "with trading (make trade)" in text and "long enough for stock decisions" in text
    assert "Fri 2026-11-20 16:30: scored" in text and "waiting for the 09:35 order window" in text
    assert "Next stock order window: Mon 2026-11-23 09:35" in text
    assert "Stock account: 100,000.00 USD" in text
    assert "—" not in text and ";" not in text

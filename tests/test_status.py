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
    scheduler.run_slot_jobs([("decide", scheduler._decide)], "us_decision", datetime(2026, 11, 20, 21, 31, tzinfo=UTC), tmp_path, cfg, True)
    scheduler.run_slot_jobs([("decision_check", scheduler._decision_check)], "decision_check", datetime(2026, 11, 20, 21, 46, tzinfo=UTC), tmp_path, cfg, True)
    text = "\n".join(status.report(tmp_path, cfg, datetime(2026, 11, 21, 5, 0, tzinfo=UTC)))
    assert "with trading (make trade)" in text and "long enough for stock decisions" in text
    assert "Fri 2026-11-20 16:30: scored" in text and "waiting for the 09:35 order window" in text
    assert "Next decision: Mon 2026-11-23 16:30. Next stock order window: Mon 2026-11-23 09:35" in text
    # The decision job's own result stays visible after later checks that had nothing to do (D-198).
    assert "16:30 decision job: last did something Fri 2026-11-20 16:31, decision date 2026-11-20" in text
    # On a trading day before 16:30, the next decision is that afternoon, not the next day's.
    noon = "\n".join(status.report(tmp_path, cfg, datetime(2026, 11, 23, 17, 0, tzinfo=UTC)))
    assert "Next decision: Mon 2026-11-23 16:30. Next stock order window: Tue 2026-11-24 09:35" in noon
    assert "Stock account: 100,000.00 USD" in text
    assert "—" not in text and ";" not in text


def test_a_busy_price_database_is_never_reported_as_a_long_enough_history(tmp_path, monkeypatch):
    """On 2026-12-14 make status said "long enough" while the history job held the database, and the missed
    decision check reran on the same mistake (D-199)."""
    from candleisgreen import jobs
    cfg = CFG.model_copy(update={"execution": CFG.execution.model_copy(update={"mode": "auto_simulation"})})
    now = datetime(2026, 11, 21, 5, 0, tzinfo=UTC)
    scheduler._history(datetime(2026, 11, 20, 14, 0, tzinfo=UTC), tmp_path, cfg, True)
    assert jobs.history_state(tmp_path, now, cfg)[0] == "ok"

    def busy(*a, **k):
        raise RuntimeError("Could not set lock on file")
    monkeypatch.setattr(jobs, "PointInTimeStore", busy)
    assert jobs.history_state(tmp_path, now, cfg)[0] == "busy" and jobs.history_start_needed(tmp_path, now, cfg) is not None
    text = "\n".join(status.report(tmp_path, cfg, now))
    assert "not checked, because a data job is writing" in text and "long enough" not in text
    assert scheduler._history(now, tmp_path, cfg, True)["ran"] is False

"""History backfill on the offline synthetic market: range, chunks, resume, labels and pacing."""
import time
from datetime import date, datetime, timezone

from candleisgreen import jobs
from candleisgreen.core.config import load_config
from candleisgreen.data import backfill
from candleisgreen.data.db import open_db
from candleisgreen.data.pit_store import PointInTimeStore
from candleisgreen.sources.alpaca import ASSETS_PATH, BARS_PATH, AlpacaData
from candleisgreen.sources.alpaca_fake import FakeAlpacaTransport

UTC = timezone.utc
CFG = load_config()
SMALL = CFG.model_copy(update={"sources": CFG.sources.model_copy(update={
    "alpaca": CFG.sources.alpaca.model_copy(update={"backfill_symbols_per_chunk": 3})})})
NOW = datetime(2026, 11, 20, 22, tzinfo=UTC)


class WithOtc:
    """The offline market plus one OTC listing, recording which symbols bars were asked for."""
    synthetic = True

    def __init__(self):
        self.inner, self.bar_symbols = FakeAlpacaTransport(now=NOW), set()

    def get(self, base, path, params):
        out = self.inner.get(base, path, params)
        if path == ASSETS_PATH and params["status"] == "active":
            out = out + [{"id": "a-otc", "class": "us_equity", "exchange": "OTC", "symbol": "OTCQ", "name": "Pink Sheet Co",
                          "status": "active", "tradable": True}]
        if path == BARS_PATH:
            self.bar_symbols |= set(params["symbols"].split(","))
        return out


def setup(tmp_path):
    jobs.run("record", tmp_path, fake=True, now=datetime(2026, 11, 19, 22, tzinfo=UTC))   # the forward record starts 11-19
    t = WithOtc()
    return t, AlpacaData(t, CFG.sources.alpaca, CFG.sources.recorder.close_time_local)


def db(tmp_path, cfg=SMALL):
    return lambda: open_db(tmp_path, cfg)


def test_backfill_fills_history_up_to_the_forward_record_and_labels_it(tmp_path):
    t, data = setup(tmp_path)
    out = backfill.run(data, db(tmp_path), SMALL, NOW, start=date(2025, 6, 2), last_collectable=date(2026, 11, 20))
    assert out["status"] == "complete" and out["label"] == "SURVIVORSHIP-BIASED"
    assert out["start"] == "2025-06-02" and out["end"] == "2026-11-18"                   # stops before the forward record
    assert out["chunks_total"] == 2 * 3 and out["observations"] > 0                       # 7 symbols in chunks of 3, two years
    assert "OTCQ" not in t.bar_symbols                                                    # outside the consolidated feed
    with open_db(tmp_path, SMALL) as (store, master):
        rec = master.completeness(date(2026, 3, 2))[0]
        assert rec["collection_mode"] == "backfill" and not rec["asset_list_snapshot_taken"] and rec["bars_received"] >= 5
        forward = master.completeness(date(2026, 11, 19))
        assert len(forward) == 1 and forward[0]["asset_list_snapshot_taken"]             # the forward record is untouched
        summary = backfill.history_summary(store.connection)
    assert summary["backfilled_from"] == "2025-06-02" and summary["backfilled_to"] == "2026-11-18"
    assert summary["forward_from"] == "2026-11-19" and summary["backfill_label"] == "SURVIVORSHIP-BIASED"


def test_an_interrupted_backfill_resumes_and_ends_with_the_same_data(tmp_path):
    full = tmp_path / "full"
    t, data = setup(full)
    backfill.run(data, db(full), SMALL, NOW, start=date(2025, 6, 2), last_collectable=date(2026, 11, 20))
    part = tmp_path / "part"
    _, data2 = setup(part)
    first = backfill.run(data2, db(part), SMALL, NOW, start=date(2025, 6, 2), last_collectable=date(2026, 11, 20), max_chunks=2)
    assert first["status"] == "partial" and first["chunks_run"] == 2
    with open_db(part, SMALL) as (_, master):
        assert not [d for d in master.recorded_dates() if d < date(2026, 11, 19)]          # no history marked recorded yet
    second = backfill.run(data2, db(part), SMALL, NOW, start=date(2025, 6, 2), last_collectable=date(2026, 11, 20))
    assert second["status"] == "complete" and second["chunks_run"] == 4
    again = backfill.run(data2, db(part), SMALL, NOW, start=date(2025, 6, 2), last_collectable=date(2026, 11, 20))
    assert again["chunks_run"] == 0 and again["observations"] == 0
    a, b = PointInTimeStore(full / "pit.duckdb", read_only=True), PointInTimeStore(part / "pit.duckdb", read_only=True)
    assert a.count() == b.count()
    a.close()
    b.close()


def test_the_backfill_never_starts_before_the_free_history(tmp_path):
    t, data = setup(tmp_path)
    out = backfill.run(data, db(tmp_path), SMALL, NOW, start=date(2010, 1, 1), last_collectable=date(2026, 11, 20), max_chunks=0)
    assert out["start"] == CFG.sources.alpaca.history_start.isoformat()


def test_requests_are_paced_under_the_plan_limit(monkeypatch):
    from candleisgreen.sources.alpaca import HttpTransport
    monkeypatch.setenv("APCA_API_KEY_ID", "k")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "s")
    cfg = CFG.sources.alpaca.model_copy(update={"max_requests_per_minute": 600})          # at most one each 0.1 seconds

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"{}"
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: Resp())
    t = HttpTransport(cfg)
    start = time.monotonic()
    for _ in range(4):
        t.get(cfg.data_base_url, "/v2/stocks/bars", {"symbols": "A"})
    assert time.monotonic() - start >= 0.3


class Refuses(WithOtc):
    """Alpaca answering HTTP 400 to any bars request that names DLST, as it does for a symbol it rejects."""
    def __init__(self):
        super().__init__()
        self.refused = 0

    def get(self, base, path, params):
        import urllib.error
        if path == BARS_PATH and "DLST" in params["symbols"].split(","):
            self.refused += 1
            raise urllib.error.HTTPError(base + path, 400, "invalid symbol: DLST", {}, None)
        return super().get(base, path, params)


def test_one_refused_symbol_is_skipped_and_the_history_still_completes(tmp_path):
    """Before D-199 one refused request stopped the whole history run, and it stopped at the same place every
    6 hours, so the record never grew long enough and every stock decision scored nothing."""
    jobs.run("record", tmp_path, fake=True, now=datetime(2026, 11, 19, 22, tzinfo=UTC))
    t = Refuses()
    data = AlpacaData(t, CFG.sources.alpaca, CFG.sources.recorder.close_time_local)
    out = backfill.run(data, db(tmp_path), SMALL, NOW, start=date(2025, 6, 2), last_collectable=date(2026, 11, 20))
    assert out["status"] == "complete" and out["skipped_symbols"] == "DLST" and t.refused > 0
    assert out["chunks_run"] == out["chunks_total"] and out["observations"] > 0
    with open_db(tmp_path, SMALL) as (_, master):
        assert master.completeness(date(2026, 3, 2))[0]["bars_received"] >= 5           # the other symbols are recorded


def test_a_server_error_still_stops_the_run_so_it_resumes_later(tmp_path):
    import urllib.error

    import pytest

    class Down(WithOtc):
        def get(self, base, path, params):
            if path == BARS_PATH:
                raise urllib.error.HTTPError(base + path, 503, "unavailable", {}, None)
            return super().get(base, path, params)
    jobs.run("record", tmp_path, fake=True, now=datetime(2026, 11, 19, 22, tzinfo=UTC))
    data = AlpacaData(Down(), CFG.sources.alpaca, CFG.sources.recorder.close_time_local)
    with pytest.raises(urllib.error.HTTPError):
        backfill.run(data, db(tmp_path), SMALL, NOW, start=date(2025, 6, 2), last_collectable=date(2026, 11, 20))


def test_an_interrupted_history_run_resumes_on_a_later_day(tmp_path, monkeypatch):
    """The needed start moves a day each day. The scheduler starts from the first of that month, so chunks saved
    yesterday still count today (D-199)."""
    from candleisgreen import scheduler
    cfg = SMALL.model_copy(update={"execution": SMALL.execution.model_copy(update={"mode": "auto_simulation"})})
    real = backfill.run
    monkeypatch.setattr(backfill, "run", lambda *a, **k: real(*a, **{**k, "max_chunks": 1}))
    first = scheduler._history(datetime(2026, 11, 20, 14, tzinfo=UTC), tmp_path, cfg, True)
    assert first["status"] == "partial" and first["chunks_run"] == 1
    monkeypatch.setattr(backfill, "run", real)
    second = scheduler._history(datetime(2026, 11, 21, 14, tzinfo=UTC), tmp_path, cfg, True)
    assert second["status"] == "complete" and second["chunks_run"] == second["chunks_total"] - 1

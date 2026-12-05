"""Stock collection at full-universe scale: URL-bounded batches, paging, de-duplication, the session
calendar and safe reruns after a failure. Regression for HTTP 414 on 2026-11-28, when every symbol
went into one corporate-actions URL.

Responses here are invented values in Alpaca's documented shape (documented_shape) or come from
the offline synthetic market. The live check of this path is in tests/test_live_sources.py.
"""
import random
from datetime import date, datetime, timezone

import pytest

from candleisgreen import jobs
from candleisgreen.core.config import load_config
from candleisgreen.sources.alpaca import (ACTION_TYPES, ACTIONS_PATH, BARS_PATH, AlpacaData, UrlTooLongError, build_url,
                                          symbol_batches)

UTC = timezone.utc
CFG = load_config()
A = CFG.sources.alpaca
NOW = datetime(2026, 11, 20, 22, 0, tzinfo=UTC)


def universe(n=6000, seed=7):
    rng = random.Random(seed)
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    syms = set()
    while len(syms) < n:
        k = rng.choice([1, 2, 3, 4, 4, 5, 5, 8, 11])
        s = "".join(rng.choice(letters) for _ in range(k))
        syms.add(s + rng.choice(["", "", "", ".B", ".WS", ".U", "/PR"]))
    return sorted(syms)


@pytest.mark.documented_shape
def test_batches_cover_every_symbol_once_and_fit_the_url_limit():
    syms = universe() + ["VERYLONGSYMBOLNAME.WARRANTS"]
    params = {"types": "forward_split,reverse_split,cash_dividend", "start": "2026-11-20", "end": "2026-11-20", "limit": 1000}
    batches = symbol_batches(A.data_base_url, ACTIONS_PATH, params, syms, A.symbols_per_request, A.max_url_length, A.page_token_reserve)
    assert [s for b in batches for s in b] == syms                    # order kept, nothing lost, nothing repeated
    for b in batches:
        assert len(b) <= A.symbols_per_request
        assert len(build_url(A.data_base_url, ACTIONS_PATH, {**params, "symbols": ",".join(b)})) <= A.max_url_length - A.page_token_reserve
    tight = symbol_batches(A.data_base_url, ACTIONS_PATH, params, syms, 10_000, 1200, 200)  # length, not count, decides
    assert [s for b in tight for s in b] == syms and max(len(b) for b in tight) < 200


def test_a_symbol_that_cannot_fit_raises_instead_of_being_dropped():
    with pytest.raises(UrlTooLongError):
        symbol_batches(A.data_base_url, ACTIONS_PATH, {}, ["A", "X" * 5000], 200, A.max_url_length, A.page_token_reserve)


class RecordingTransport:
    """Builds the real encoded URL for every request, records its length, and serves several pages per
    batch. Some actions come back from two batches (mergers name two symbols) and must be kept once."""

    def __init__(self, symbols):
        self.urls, self.symbols = [], symbols
        self.expected: dict[str, set] = {}

    def get(self, base, path, params):
        url = build_url(base, path, params)
        self.urls.append(url)
        batch = params["symbols"].split(",")
        page = int((params.get("page_token") or "p0")[1])
        if path == ACTIONS_PATH:
            if page == 0:
                rows = {"cash_dividends": [{"id": f"div-{s}", "symbol": s, "ex_date": "2026-11-20", "rate": 0.1} for s in batch[:3]]}
                # The same merger appears in every batch: one record, two symbols.
                rows["mergers"] = [{"id": "merger-1", "acquirer_symbol": self.symbols[0], "target_symbol": self.symbols[-1]}]
                # An action without an ID, repeated across batches, is still kept once.
                rows["name_changes"] = [{"old_symbol": "OLD", "new_symbol": "NEW", "process_date": "2026-11-20"}]
                return {"corporate_actions": rows, "next_page_token": "p1" + "x" * 300}
            if page == 1:
                return {"corporate_actions": {"forward_splits": [{"id": f"split-{batch[-1]}", "symbol": batch[-1], "new_rate": 2, "old_rate": 1}]},
                        "next_page_token": "p2"}
            return {"corporate_actions": {}, "next_page_token": None}
        if path == BARS_PATH:
            if page == 0:
                return {"bars": {s: [{"t": "2026-11-20T05:00:00Z", "c": 1.0}] for s in batch[: len(batch) // 2]}, "next_page_token": "p1"}
            return {"bars": {s: [{"t": "2026-11-20T05:00:00Z", "c": 1.0}] for s in batch[len(batch) // 2:]}, "next_page_token": None}
        raise AssertionError(path)


@pytest.mark.documented_shape
def test_corporate_actions_page_every_batch_and_keep_each_action_once():
    syms = universe()
    t = RecordingTransport(syms)
    out = AlpacaData(t, A).corporate_actions(syms, date(2026, 11, 20), date(2026, 11, 20))
    n_batches = len(symbol_batches(A.data_base_url, ACTIONS_PATH, {"types": ",".join(ACTION_TYPES), "start": "2026-11-20", "end": "2026-11-20",
                                   "limit": 1000}, syms, A.symbols_per_request, A.max_url_length, A.page_token_reserve))
    assert n_batches > 20 and len(t.urls) == 3 * n_batches            # three pages for every batch
    assert max(len(u) for u in t.urls) <= A.max_url_length            # even with a 300-character page token
    assert len(out["cash_dividends"]) == 3 * n_batches and len({r["id"] for r in out["cash_dividends"]}) == 3 * n_batches
    assert len(out["forward_splits"]) == n_batches
    assert out["mergers"] == [{"id": "merger-1", "acquirer_symbol": syms[0], "target_symbol": syms[-1]}]
    assert len(out["name_changes"]) == 1


@pytest.mark.documented_shape
def test_daily_bars_page_every_batch_and_return_every_symbol():
    syms = universe(3000)
    t = RecordingTransport(syms)
    out = AlpacaData(t, A).daily_bars(syms, date(2026, 11, 20), date(2026, 11, 20), NOW)
    assert sorted(out) == syms and all(len(v) == 1 for v in out.values())
    assert max(len(u) for u in t.urls) <= A.max_url_length


def test_the_http_transport_refuses_an_overlong_url_before_sending(monkeypatch):
    from candleisgreen.sources.alpaca import HttpTransport
    monkeypatch.setenv("APCA_API_KEY_ID", "k")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "s")
    sent = []
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: sent.append(a))
    with pytest.raises(UrlTooLongError):
        HttpTransport(A).get(A.data_base_url, ACTIONS_PATH, {"symbols": ",".join(universe(2000))})
    assert sent == []


@pytest.mark.parametrize("now, expected", [
    ("2026-11-20T22:00", "2026-11-20"),   # Friday after the close and delay
    ("2026-11-20T21:10", "2026-11-19"),   # Friday before the data is ready
    ("2026-11-21T15:00", "2026-11-20"),   # Saturday morning
    ("2026-11-21T23:00", "2026-11-20"),   # Saturday after a normal close time
    ("2026-11-22T23:00", "2026-11-20"),   # Sunday evening
    ("2026-11-23T14:00", "2026-11-20"),   # Monday before the close
    ("2026-11-26T22:00", "2026-11-25"),   # Thanksgiving, market closed
    ("2026-11-27T22:00", "2026-11-27"),   # Day after Thanksgiving, open
    ("2027-01-01T22:00", "2026-12-31"),   # New Year's Day
])
def test_the_session_to_collect_skips_weekends_and_holidays(now, expected):
    got = jobs.last_collectable_session(datetime.fromisoformat(now).replace(tzinfo=UTC), CFG)
    assert got == date.fromisoformat(expected)


def test_record_on_a_weekend_collects_friday_not_a_closed_day(tmp_path):
    out = jobs.run("record", tmp_path, fake=True, now=datetime(2026, 11, 21, 23, 0, tzinfo=UTC))
    assert out["sessions"] == ["2026-11-20"] and out["observations_added"] > 0


class FailOnActions:
    """Wraps the offline market. The n-th corporate-actions request fails, like the 414 did."""

    def __init__(self, inner, n=1):
        self.inner, self.n, self.calls, self.synthetic = inner, n, 0, True

    def get(self, base, path, params):
        if path == ACTIONS_PATH:
            self.calls += 1
            if self.calls == self.n:
                import urllib.error
                raise urllib.error.HTTPError(base + path, 414, "Request-URI Too Large", {}, None)
        return self.inner.get(base, path, params)


def test_a_failed_collection_writes_nothing_for_that_session_and_a_rerun_completes_it(tmp_path, monkeypatch):
    """Fetching happens before writing, so a session that fails to fetch leaves the database as it was.
    Sessions recorded before the failure stay recorded. A rerun completes the rest without duplicates."""
    from candleisgreen.data.instruments import InstrumentMaster
    from candleisgreen.data.pit_store import PointInTimeStore
    from candleisgreen.sources.alpaca_fake import FakeAlpacaTransport
    jobs.run("record", tmp_path, fake=True, now=datetime(2026, 11, 18, 22, 0, tzinfo=UTC))
    now = datetime(2026, 11, 20, 22, 0, tzinfo=UTC)
    wrapper = FailOnActions(FakeAlpacaTransport(now=now), n=2)                # 11-19 fetches, 11-20 fails
    monkeypatch.setattr(jobs, "_data", lambda cfg, fake, now: AlpacaData(wrapper, cfg.sources.alpaca, cfg.sources.recorder.close_time_local))

    with pytest.raises(Exception, match="414"):
        jobs.run("catch-up", tmp_path, fake=True, now=now)
    beat = jobs.read_heartbeat(tmp_path)
    assert beat["status"] == "failed" and "414" in beat["error"]       # never marked successful
    store = PointInTimeStore(tmp_path / "pit.duckdb")
    master = InstrumentMaster(store.connection)
    assert date(2026, 11, 19) in master.recorded_dates()               # the session before the failure stays
    assert date(2026, 11, 20) not in master.recorded_dates()           # the failed session wrote nothing
    kept = store.count()
    store.close()

    out = jobs.run("catch-up", tmp_path, fake=True, now=now)
    assert out["sessions"] == ["2026-11-20"] and jobs.read_heartbeat(tmp_path)["status"] == "ok"
    store = PointInTimeStore(tmp_path / "pit.duckdb")
    after = store.count()
    assert after > kept and date(2026, 11, 20) in InstrumentMaster(store.connection).recorded_dates()
    store.close()
    assert jobs.run("catch-up", tmp_path, fake=True, now=now)["sessions"] == []
    store = PointInTimeStore(tmp_path / "pit.duckdb")
    assert store.count() == after                                      # nothing duplicated
    store.close()

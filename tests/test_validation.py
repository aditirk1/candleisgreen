"""Publication-time validation for SEC and FRED data, and the SEC universe job.

SEC fixtures are trimmed real EDGAR responses for Apple fetched 2026-11-24 (recorded). FRED fixtures
are constructed in FRED's documented shape (documented_shape).
"""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone

import pytest

from candleisgreen.core.config import load_config
from candleisgreen.data.instruments import InstrumentMaster
from candleisgreen.data.pit_store import PointInTimeStore
from candleisgreen.data.validation import validate_macro, validate_sec
from candleisgreen.sources import macro, sec
from tests.phase1_env import ROOT

UTC = timezone.utc
CFG = load_config()
NOW = datetime(2026, 11, 25, tzinfo=UTC)
SEC_FIX = ROOT / "tests" / "fixtures" / "sec"


def sec_store(tmp_path):
    store = PointInTimeStore(tmp_path / "pit.duckdb")
    master = InstrumentMaster(store.connection)
    master.apply_snapshot([{"id": "a-aapl", "symbol": "AAPL", "exchange": "NASDAQ", "status": "active", "tradable": True, "name": "Apple Inc."},
                           {"id": "a-otc", "symbol": "OTCQ", "exchange": "OTC", "status": "active", "tradable": True, "name": "Otc Co"}], NOW)
    return store, master, sec.SecClient(sec.FixtureSecTransport(SEC_FIX), CFG.sources.sec)


@pytest.mark.recorded
def test_sec_universe_ingests_us_listed_issuers_and_every_fact_passes_validation(tmp_path):
    store, master, client = sec_store(tmp_path)
    out = sec.ingest_universe(client, lambda: nullcontext((store, master)), NOW, CFG)
    assert out["issuers_mapped"] == 1 and out["fetched"] == 1 and out["failed"] == []   # OTC listing left out
    assert out["observations_added"] > 0 and out["validation_problems"] == 0
    again = sec.ingest_universe(client, lambda: nullcontext((store, master)), NOW + timedelta(days=1), CFG)
    assert again["observations_added"] == 0 and again["validation_problems"] == 0
    log = store.connection.execute("SELECT ticker, status FROM sec_ingest_log ORDER BY ingested_at").fetchall()
    assert log == [("AAPL", "ok"), ("AAPL", "ok")]
    store.close()


@pytest.mark.recorded
def test_sec_validation_catches_a_fact_usable_before_its_filing_was_accepted(tmp_path):
    store, master, client = sec_store(tmp_path)
    sec.ingest_universe(client, lambda: nullcontext((store, master)), NOW, CFG)
    filings = {sec.cik10("320193"): sec.filing_index(client.submissions("320193"))}
    assert validate_sec(store, filings) == []
    rows = store.connection.execute("SELECT observation_id, source_ref FROM observations WHERE vendor = 'sec'").fetchall()
    covered = [oid for oid, ref in rows if ref.split(" ")[0] in filings[sec.cik10("320193")]]
    assert len(covered) >= 70                                                      # most facts are checked against acceptance
    row = covered[0]
    store.connection.execute("UPDATE observations SET first_usable_at = first_usable_at - 3600000000, published_at = published_at - 3600000000, "
                             "vendor_available_at = vendor_available_at - 3600000000 WHERE observation_id = ?", [row]).fetchall()
    problems = validate_sec(store, filings)
    assert len(problems) == 1 and "acceptance time" in problems[0]
    store.connection.execute("UPDATE observations SET published_at = ingested_at + 1 WHERE observation_id = ?", [row]).fetchall()
    assert any("after it was ingested" in p for p in validate_sec(store))
    store.close()


@pytest.mark.documented_shape
def test_fred_vintages_pass_validation_and_a_bad_order_is_caught(tmp_path):
    store = PointInTimeStore(tmp_path / "pit.duckdb")
    t = macro.FixtureFredTransport(ROOT / "tests" / "fixtures" / "fred_api")
    fc = CFG.sources.fred.model_copy(update={"series": tuple(s for s in CFG.sources.fred.series if s.id == "UNRATE")})
    assert macro.refresh(store, t, fc, NOW)["UNRATE"] > 0
    assert validate_macro(store) == []
    ev = store.connection.execute("SELECT event_time FROM observations WHERE vendor = 'fred' GROUP BY event_time HAVING count(*) > 1 LIMIT 1").fetchall()
    if ev:
        store.connection.execute("UPDATE observations SET first_usable_at = first_usable_at - 400 * 86400000000 "
                                 "WHERE vendor = 'fred' AND event_time = ? AND vintage = (SELECT max(vintage) FROM observations WHERE vendor = 'fred' AND event_time = ?)",
                                 [ev[0][0], ev[0][0]]).fetchall()
        assert any("before the vintage before it" in p or "before its" in p for p in validate_macro(store))
    store.close()

"""Early-close sessions: bars are stamped at the real close, and rows recorded at 16:00 before the fix
are corrected without deleting anything. 2026-11-27 closed at 13:00 ET (config/markets.yaml)."""
from datetime import date, datetime, timedelta, timezone

from candleisgreen import jobs
from candleisgreen.calendars import close_local
from candleisgreen.core.config import load_config
from candleisgreen.core.schemas import CollectionMode
from candleisgreen.data.corrections import fix_early_closes
from candleisgreen.data.pit_store import PointInTimeStore
from candleisgreen.sources.recorder import bars_to_observations

UTC = timezone.utc
CFG = load_config()
DAY = date(2026, 11, 27)
CLOSE_13 = datetime(2026, 11, 27, 18, 0, tzinfo=UTC)    # 13:00 ET
CLOSE_16 = datetime(2026, 11, 27, 21, 0, tzinfo=UTC)    # 16:00 ET, the wrong stamp
BAR = {"t": "2026-11-27T05:00:00Z", "o": 10, "h": 11, "l": 9, "c": 10.5, "v": 1000}


def test_the_calendar_knows_early_closes():
    assert close_local(DAY, "16:00") == "13:00" and close_local(date(2026, 12, 24), "16:00") == "13:00"
    assert close_local(date(2026, 11, 25), "16:00") == "16:00"


def test_new_bars_on_an_early_close_day_are_stamped_at_13_00():
    obs = bars_to_observations("UPCO", "inst_UPCO", "NYSE", [BAR], datetime(2026, 11, 28, tzinfo=UTC), CollectionMode.BACKFILL, CFG)
    assert {o.event_time for o in obs} == {CLOSE_13}
    assert {o.vendor_available_at for o in obs} == {CLOSE_13 + timedelta(minutes=15)}


def test_the_session_is_collectable_after_the_early_close():
    assert jobs.last_collectable_session(datetime(2026, 11, 27, 18, 20, tzinfo=UTC), CFG) == DAY   # 13:20 ET
    assert jobs.last_collectable_session(datetime(2026, 11, 27, 18, 10, tzinfo=UTC), CFG) == date(2026, 11, 25)


def _old_rows(now):
    """Rows as the recorder wrote them before the fix: stamped 16:00 on an early-close day."""
    obs = bars_to_observations("UPCO", "inst_UPCO", "NYSE", [BAR], now, CollectionMode.LIVE, CFG)
    return [o.model_copy(update={"event_time": CLOSE_16, "published_at": CLOSE_16,
                                 "vendor_available_at": CLOSE_16 + timedelta(minutes=15),
                                 "first_usable_at": max(o.first_usable_at, CLOSE_16 + timedelta(minutes=15))}) for o in obs]


def test_old_rows_are_corrected_once_and_kept_for_audit(tmp_path):
    ingested = datetime(2026, 11, 28, 15, 0, tzinfo=UTC)
    store = PointInTimeStore(tmp_path / "pit.duckdb")
    old = _old_rows(ingested)
    store.add(old)
    later = datetime(2026, 12, 1, tzinfo=UTC)
    assert store.as_of(later).series("inst_UPCO", "close")[0].event_time == CLOSE_16

    out = fix_early_closes(store, CFG, later)
    assert out == {"2026-11-27": len(old)}
    series = store.as_of(later).series("inst_UPCO", "close")
    assert len(series) == 1 and series[0].event_time == CLOSE_13 and series[0].value == 10.5
    assert series[0].first_usable_at == old[0].first_usable_at                    # never earlier than recorded
    assert len(store.unsafe_all("inst_UPCO", "close")) == 2                         # the wrong row is kept
    assert store.superseded_count() == len(old)
    assert fix_early_closes(store, CFG, later) == {}                                # idempotent
    # A decision before the platform had the bar still sees nothing.
    assert store.as_of(old[0].first_usable_at - timedelta(seconds=1)).series("inst_UPCO", "close") == []
    vb = store.as_of(later).values_between("close", CLOSE_13 - timedelta(days=1), CLOSE_16 + timedelta(days=1))
    assert vb == {"inst_UPCO": [(CLOSE_13, 10.5)]}
    store.close()


def test_rows_on_normal_days_are_untouched(tmp_path):
    store = PointInTimeStore(tmp_path / "pit.duckdb")
    normal = bars_to_observations("UPCO", "inst_UPCO", "NYSE", [{**BAR, "t": "2026-11-25T05:00:00Z"}],
                                  datetime(2026, 11, 26, tzinfo=UTC), CollectionMode.BACKFILL, CFG)
    store.add(normal)
    assert fix_early_closes(store, CFG, datetime(2026, 12, 1, tzinfo=UTC)) == {}
    assert store.superseded_count() == 0
    store.close()


def test_every_recording_job_applies_the_correction_first(tmp_path):
    store = PointInTimeStore(tmp_path / "pit.duckdb")
    store.add(_old_rows(datetime(2026, 11, 28, 15, 0, tzinfo=UTC)))
    store.close()
    out = jobs.run("fix-early-closes", tmp_path, fake=True, now=datetime(2026, 12, 1, tzinfo=UTC))
    assert out["corrected"] == {"2026-11-27": 5}
    assert jobs.run("fix-early-closes", tmp_path, fake=True, now=datetime(2026, 12, 1, tzinfo=UTC))["corrected"] == {}

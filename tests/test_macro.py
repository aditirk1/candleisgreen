"""Macro vintages from the FRED API: what was known then, never a later revision."""
from datetime import datetime, timezone

import pytest

from candleisgreen.core.config import load_config
from candleisgreen.data.pit_store import PointInTimeStore
from candleisgreen.global_research import FRED_API_FIXTURES, macro_view, refresh_macro
from candleisgreen.sources import macro

UTC = timezone.utc
NOW = datetime(2026, 11, 24, 12, tzinfo=UTC)
CFG = load_config()


def _fred(cfg):
    fc = cfg.sources.fred
    return fc.model_copy(update={"series": tuple(s for s in fc.series if s.id == "UNRATE")})


def test_every_vintage_is_stored_and_reads_are_as_known_then(tmp_path):
    cfg = load_config()
    store = PointInTimeStore(tmp_path / "pit.duckdb")
    added = macro.refresh(store, macro.FixtureFredTransport(FRED_API_FIXTURES), _fred(cfg), NOW)
    assert added == {"UNRATE": 5}
    assert macro.refresh(store, macro.FixtureFredTransport(FRED_API_FIXTURES), _fred(cfg), NOW) == {"UNRATE": 0}

    def july(when):
        return [o for o in store.as_of(when).series("macro:UNRATE", "value") if o.event_time.month == 7]

    assert july(datetime(2026, 8, 3, 12, tzinfo=UTC))[0].value == 4.2  # first release
    assert july(datetime(2026, 9, 10, 12, tzinfo=UTC))[0].value == 4.3  # revision, vintage 1
    assert july(datetime(2026, 7, 31, 12, tzinfo=UTC)) == []  # not yet released
    # Released on 2026-11-06, usable only from 17:00 New York time that day.
    early = store.as_of(datetime(2026, 11, 6, 21, 59, tzinfo=UTC)).series("macro:UNRATE", "value")[-1]
    late = store.as_of(datetime(2026, 11, 6, 22, 1, tzinfo=UTC)).series("macro:UNRATE", "value")[-1]
    assert early.event_time.month == 9 and late.event_time.month == 10
    store.close()


def test_non_numeric_value_is_missing_never_filled(tmp_path):
    cfg = load_config()
    store = PointInTimeStore(tmp_path / "pit.duckdb")
    macro.refresh(store, macro.FixtureFredTransport(FRED_API_FIXTURES), _fred(cfg), NOW)
    sept = [o for o in store.as_of(NOW).series("macro:UNRATE", "value") if o.event_time.month == 9][0]
    assert sept.value is None and sept.missing_flag
    store.close()


def test_paging_reads_every_row():
    class Paged(macro.FixtureFredTransport):
        calls = 0

        def get(self, path, params):
            Paged.calls += 1
            return super().get(path, params)

    rows = macro.all_vintages(Paged(FRED_API_FIXTURES), "UNRATE", page=2)
    assert len(rows) == 5 and Paged.calls == 3


def test_no_key_means_not_available(tmp_path, monkeypatch):
    cfg = load_config()
    monkeypatch.delenv(cfg.sources.fred.api_key_env, raising=False)
    out = refresh_macro(tmp_path, NOW, cfg, fake=False)
    assert out["status"] == "NOT AVAILABLE" and "FRED_API_KEY" in out["reason"]
    assert not (tmp_path / "pit.duckdb").exists()


def test_view_shows_latest_known_value_with_its_vintage(tmp_path):
    cfg = load_config()
    refresh_macro(tmp_path, NOW, cfg, fake=True)
    store = PointInTimeStore(tmp_path / "pit.duckdb", read_only=True)
    rows = {r["series"]: r for r in macro_view(store, cfg, NOW)}
    store.close()
    assert rows["UNRATE"]["period"] == "2026-10-01" and rows["UNRATE"]["value"] == 4.4
    assert rows["UNRATE"]["license"] == "fred_terms"
    assert rows["CPIAUCSL"]["status"] == "NOT AVAILABLE"


class _VintageLimitedFred:
    """FRED's real-time semantics for one daily series, with its limit on vintage dates per request.
    History: a value for each day first published the next day, and every fifth day revised 3 days later."""

    def __init__(self, limit):
        from datetime import date as _d, timedelta as _td
        self.limit, self.calls = limit, []
        self.periods = []   # (date, value, realtime_start, realtime_end)
        day = _d(2020, 1, 1)
        for k in range(60):
            d = day + _td(days=k)
            first, value = d + _td(days=1), f"{1 + k / 100:.2f}"
            if k % 5 == 0:
                rev = d + _td(days=4)
                self.periods += [(d, value, first, rev - _td(days=1)), (d, f"{2 + k / 100:.2f}", rev, None)]
            else:
                self.periods.append((d, value, first, None))
        self.vintages = sorted({p[2] for p in self.periods})

    def get(self, path, params):
        from datetime import date as _d
        from candleisgreen.sources import macro
        self.calls.append((path, params.get("realtime_start"), params.get("realtime_end")))
        lo, hi = _d.fromisoformat(params["realtime_start"]), _d.fromisoformat(params["realtime_end"])
        if path == "series/vintagedates":
            return {"vintage_dates": [v.isoformat() for v in self.vintages if lo <= v <= hi]}
        inside = [v for v in self.vintages if lo <= v <= hi]
        if len(inside) > self.limit:
            raise macro.FredError(400, f"Bad Request. There are {len(inside)} vintage dates in the specified real-time period. "
                                       f"This exceeds the maximum number of vintage dates allowed for this file type ({self.limit}).")
        rows = []
        for d, value, start, end in self.periods:
            s, e = max(start, lo), min(end or _d(9999, 12, 31), hi)
            if s <= e:
                rows.append({"date": d.isoformat(), "value": value, "realtime_start": s.isoformat(), "realtime_end": e.isoformat()})
        return {"observations": rows}


def test_a_series_with_too_many_vintage_dates_is_read_in_windows_and_joined_again():
    unlimited = macro.all_vintages(_VintageLimitedFred(10_000), "DGS10")
    limited = _VintageLimitedFred(7)
    windowed = macro.all_vintages(limited, "DGS10", max_vintages=7)
    key = lambda r: (r["date"], r["realtime_start"])
    assert sorted(windowed, key=key) == sorted(unlimited, key=key)
    assert len(unlimited) == 72 and sum(1 for c in limited.calls if c[0] == "series/observations") > 9
    assert macro.to_observations("DGS10", windowed, CFG.sources.fred, "fred_terms", NOW) == \
        macro.to_observations("DGS10", unlimited, CFG.sources.fred, "fred_terms", NOW)


def test_other_fred_errors_are_not_retried_in_windows():
    class Refuses:
        def get(self, path, params):
            raise macro.FredError(400, "Bad Request. The value for variable api_key is not registered.")
    with pytest.raises(macro.FredError, match="not registered"):
        macro.all_vintages(Refuses(), "DGS10")


def test_a_window_fred_still_refuses_is_split_until_it_fits():
    """Aditi's live run: FRED counted 2,001 vintage dates in a window of 2,000 listed dates."""
    class CountsOneMore(_VintageLimitedFred):
        def get(self, path, params):
            if path == "series/observations":
                from datetime import date as _d
                lo, hi = _d.fromisoformat(params["realtime_start"]), _d.fromisoformat(params["realtime_end"])
                inside = [v for v in self.vintages if lo <= v <= hi]
                if len(inside) + 1 > self.limit:
                    raise macro.FredError(400, f"Bad Request. There are {len(inside) + 1} vintage dates in the specified "
                                               f"real-time period. This exceeds the maximum number of vintage dates allowed")
            return super().get(path, params)

    unlimited = macro.all_vintages(_VintageLimitedFred(10_000), "DGS10")
    windowed = macro.all_vintages(CountsOneMore(7), "DGS10", max_vintages=7)
    key = lambda r: (r["date"], r["realtime_start"])
    assert sorted(windowed, key=key) == sorted(unlimited, key=key)

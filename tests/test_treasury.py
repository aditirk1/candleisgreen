"""US Treasury par yields: parsing, publication time, revisions, collection, and the Nelson-Siegel fit."""
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

from candleisgreen.analytics import yield_curve as yc
from candleisgreen.data.db import open_db
from candleisgreen.sources import treasury as T

FIX = Path(__file__).parent / "fixtures" / "treasury"
NOW = datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)


def tc(cfg, **kw):
    return cfg.sources.treasury.model_copy(update=kw)


# ---------- parsing ----------

@pytest.mark.recorded
def test_parse_recorded_files():
    rows = T.parse((FIX / "daily_treasury_yield_curve_2025.csv").read_text())
    assert rows[0][0] == date(2025, 1, 2) and rows == sorted(rows, key=lambda r: r[0])
    first = dict(rows[0][1])
    assert first[120] == 4.57 and 1.5 not in first  # the 1.5-month bill was not quoted before February 18, 2025
    assert all(1.5 in v for d, v in rows if d >= date(2025, 2, 18))
    rows26 = T.parse((FIX / "daily_treasury_yield_curve_2026.csv").read_text())
    assert rows26[-1][0] == date(2026, 12, 8) and len(rows26[-1][1]) == 14


def test_unknown_columns_and_other_files_are_refused():
    with pytest.raises(ValueError, match="unknown maturity"):
        T.parse('Date,"1 Mo","15 Yr"\n12/08/2026,4.29,5.0\n')
    with pytest.raises(ValueError):
        T.parse("<html>maintenance</html>")


def test_only_the_treasury_host_is_allowed():
    with pytest.raises(ValueError, match="home.treasury.gov"):
        T._download("https://example.com/daily-treasury-rates.csv")


# ---------- point in time ----------

def test_a_yield_is_usable_only_after_the_posting_time(cfg):
    c = cfg.sources.treasury
    obs = T.to_observations([(date(2026, 12, 8), {120: 5.01})], c, NOW, {}, "test")
    o = obs[0]
    assert o.instrument_id == "rates:UST_PAR_120M" and o.vintage == 0 and o.license == "us_treasury"
    # 20:00 New York in December is 01:00 UTC the next day, two hours after Treasury's usual 18:00 posting.
    assert o.first_usable_at == datetime(2026, 12, 9, 1, 0, tzinfo=timezone.utc)
    assert o.collection_mode.value == "backfill"


def test_a_changed_value_is_a_new_vintage_seen_only_from_now(cfg, tmp_path):
    c = cfg.sources.treasury
    event = datetime(2026, 12, 8, tzinfo=timezone.utc)
    first = T.to_observations([(date(2026, 12, 8), {120: 5.01, 24: 4.83})], c, NOW, {}, "test")
    later = NOW + timedelta(days=3)
    stored = {("rates:UST_PAR_120M", event): (0, 5.01), ("rates:UST_PAR_24M", event): (0, 4.83)}
    revised = T.to_observations([(date(2026, 12, 8), {120: 5.03, 24: 4.83})], c, later, stored, "test")
    assert len(revised) == 1 and revised[0].vintage == 1 and revised[0].first_usable_at == later
    with open_db(tmp_path, cfg) as (store, _):
        store.add(first + revised)
        before = store.as_of(later - timedelta(minutes=1)).series("rates:UST_PAR_120M", T.FIELD)
        after = store.as_of(later + timedelta(minutes=1)).series("rates:UST_PAR_120M", T.FIELD)
    assert before[-1].value == 5.01 and after[-1].value == 5.03


def test_years_to_fetch(cfg):
    c = cfg.sources.treasury
    assert T.years_to_fetch(None, NOW, c) == list(range(1990, 2027))
    assert T.years_to_fetch(date(2026, 12, 8), NOW, c) == [2026]
    assert T.years_to_fetch(date(2026, 12, 31), datetime(2027, 1, 5, 15, tzinfo=timezone.utc), c) == [2026, 2027]
    assert T.years_to_fetch(date(2025, 6, 1), NOW, c) == [2025, 2026]  # a gap is filled from the last stored year


# ---------- collection ----------

def test_refresh_stores_recorded_years_once(cfg, tmp_path):
    out = T.refresh(tmp_path, NOW, cfg, fake=True)
    assert out["status"] == "OK" and out["added"] > 6000 and out["revised"] == 0
    again = T.refresh(tmp_path, NOW, cfg, fake=True)
    assert again["years"] == [2026] and again["added"] == 0
    with open_db(tmp_path, cfg, read_only=True) as (store, _):
        ten = store.as_of(NOW).series("rates:UST_PAR_120M", T.FIELD)
        evening = store.as_of(datetime(2026, 12, 9, 0, 30, tzinfo=timezone.utc)).series("rates:UST_PAR_120M", T.FIELD)
    assert ten[-1].event_time.date() == date(2026, 12, 8)
    assert evening[-1].event_time.date() == date(2026, 12, 7)  # at 19:30 New York the 8th is not usable yet
    assert ten[0].event_time.date() == date(2025, 1, 2)


def test_one_failed_year_keeps_the_others(cfg, tmp_path):
    c = cfg.model_copy(update={"sources": cfg.sources.model_copy(update={"treasury": tc(cfg, history_start_year=2025)})})
    body = (FIX / "daily_treasury_yield_curve_2026.csv").read_bytes()

    def get(url):
        if "/2025/" in url:
            raise TimeoutError("timed out")
        assert url.startswith("https://home.treasury.gov/")
        return body

    out = T.refresh(tmp_path, NOW, c, fake=False, get=get, pause=lambda s: None)
    assert out["status"] == "PARTIAL" and out["failed"][0]["year"] == 2025 and out["added"] > 3000


# ---------- Nelson-Siegel ----------

def test_curvature_loading_peaks_near_30_months_with_diebold_li_lambda():
    tau = np.arange(1, 121)
    assert int(tau[np.argmax(yc.loadings(tau, 0.0609)[:, 2])]) in (29, 30, 31)


def test_fit_recovers_a_known_curve():
    tau = [1, 3, 6, 12, 24, 36, 60, 84, 120, 240, 360]
    beta = {"level": 5.0, "slope": -1.2, "curvature": 0.8}
    y = yc.curve(beta, tau, 0.0609)
    f = yc.fit(tau, y, 0.0609)
    assert f["level"] == pytest.approx(5.0) and f["slope"] == pytest.approx(-1.2) and f["curvature"] == pytest.approx(0.8)
    assert f["rmse"] == pytest.approx(0.0, abs=1e-10)
    y_missing = np.array(y)
    y_missing[[2, 5]] = np.nan
    assert yc.fit(tau, y_missing, 0.0609)["points"] == 9


@pytest.mark.recorded
def test_summary_on_recorded_curves(cfg):
    rows = []
    for y in (2025, 2026):
        rows += T.parse((FIX / f"daily_treasury_yield_curve_{y}.csv").read_text())
    taus = sorted({m for _, v in rows for m in v})
    m = np.array([[v.get(t, np.nan) for t in taus] for _, v in rows])
    s = yc.summary([d for d, _ in rows], taus, m, cfg.analytics.yield_curve.lambda_per_month, cfg.analytics.yield_curve.min_maturities)
    assert s["status"] == "OK" and s["date"] == "2026-12-08" and s["days_fitted"] == len(rows)
    assert s["factors"]["now"]["rmse"] < 0.25
    last = dict(rows[-1][1])
    assert s["spreads"]["10y_minus_3m"]["now"] == pytest.approx(last[120] - last[3])
    assert s["spreads"]["10y_minus_2y"]["now"] == pytest.approx(last[120] - last[24])
    assert s["factors"]["year_ago"] is not None and len(s["history"]) == len(rows)


def test_summary_needs_enough_maturities():
    s = yc.summary([date(2026, 1, 2)], [3, 120], np.array([[4.0, 4.5]]), 0.0609, 6)
    assert s["status"] == "NOT AVAILABLE"


def test_no_model_or_order_module_reads_yields():
    root = Path(T.__file__).resolve().parents[1]
    pattern = re.compile(r"(analytics\.yield_curve|analytics import .*\byield_curve\b|sources\.treasury|sources import .*\btreasury\b)")
    own = {"sources/treasury.py", "analytics/yield_curve.py"}
    users = sorted(str(p.relative_to(root)) for p in root.rglob("*.py")
                   if str(p.relative_to(root)) not in own and pattern.search(p.read_text()))
    assert users == ["api/app.py", "demo.py", "scheduler.py"]

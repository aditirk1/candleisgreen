"""Group B: volatility estimators, their out-of-sample comparison and the volatility targeting study."""
import math
import re

import numpy as np
import pytest

from candleisgreen.analytics import performance, volatility as V

PPY = 252


def garch_path(n, omega=2e-6, alpha=0.08, beta=0.90, seed=1):
    rng = np.random.default_rng(seed)
    h = omega / (1 - alpha - beta)
    r = np.zeros(n)
    for i in range(n):
        r[i] = math.sqrt(h) * rng.standard_normal()
        h = omega + alpha * r[i] ** 2 + beta * h
    return r


def bars_from_paths(daily_sigma, overnight_sigma=0.0, steps=390, seed=2):
    """Open, high, low and close from a simulated intraday random walk for each day."""
    rng = np.random.default_rng(seed)
    n = len(daily_sigma)
    o, h, l, c = (np.zeros(n) for _ in range(4))
    prev = 100.0
    for i, s in enumerate(daily_sigma):
        op = prev * math.exp(overnight_sigma * rng.standard_normal())
        path = op * np.exp(np.concatenate([[0.0], np.cumsum(s / math.sqrt(steps) * rng.standard_normal(steps))]))
        o[i], h[i], l[i], c[i] = op, path.max(), path.min(), path[-1]
        prev = c[i]
    return o, h, l, c


def closes_from(r):
    return 100 * np.exp(np.cumsum(r))


# ---------- estimators ----------

def test_baseline_and_ewma_follow_their_definitions(cfg):
    v = cfg.analytics.volatility
    r = np.concatenate([[np.nan], np.random.default_rng(3).normal(0, 0.01, 300)])
    base = V.baseline(r, v.window_days)
    i = 100
    assert base[i] == pytest.approx(np.var(r[i - v.window_days + 1: i + 1], ddof=1))
    assert np.isnan(base[v.window_days - 1])  # the first window includes the missing first return
    ew = V.ewma(r, v.ewma_lambda, v.window_days)
    assert ew[v.window_days] == pytest.approx(np.var(r[1: v.window_days + 1], ddof=1))
    assert ew[i] == pytest.approx(v.ewma_lambda * ew[i - 1] + (1 - v.ewma_lambda) * r[i] ** 2)


def test_garch_filter_matches_the_recursion():
    x = np.random.default_rng(4).normal(0, 1, 200) ** 2
    w, a, b = 0.05, 0.1, 0.85
    h = V._garch_filter(x, w, a, b)
    ref = [w / (1 - a - b)]
    for v in x:
        ref.append(w + a * v + b * ref[-1])
    assert h == pytest.approx(np.array(ref))


def test_garch_fit_recovers_known_parameters():
    w, a, b = V.garch_fit(garch_path(4000))
    assert a == pytest.approx(0.08, abs=0.03)
    assert b == pytest.approx(0.90, abs=0.04)
    assert a + b < 1 and w > 0


def test_range_estimators_measure_trading_hours_variance():
    sigma = 0.012
    o, h, l, c = bars_from_paths(np.full(3000, sigma))
    parts = V.range_parts(o, h, l, c)
    est = V.range_estimators(parts, 21)
    # A high and low seen at 390 points per day sit inside the true range, so ranges read about
    # 5 to 10% low. Real bars built from trades have the same bias.
    for name in ("parkinson", "garman_klass", "rogers_satchell", "yang_zhang"):
        assert np.nanmean(est[name]) == pytest.approx(sigma ** 2 * 0.93, rel=0.07), name
    # Ranges use more of each day's path, so their 21-day estimates vary less than close to close.
    cc = V.baseline(V.log_returns(c), 21)
    assert np.nanstd(est["garman_klass"]) < 0.6 * np.nanstd(cc)


def test_overnight_gaps_are_missed_by_trading_hours_estimators_and_kept_by_yang_zhang():
    o, h, l, c = bars_from_paths(np.full(3000, 0.01), overnight_sigma=0.01)
    est = V.range_estimators(V.range_parts(o, h, l, c), 21)
    total = 0.01 ** 2 * 2
    assert np.nanmean(est["parkinson"]) == pytest.approx(total / 2, rel=0.1)
    assert np.nanmean(est["yang_zhang"]) == pytest.approx(total, rel=0.1)


def test_missing_or_inconsistent_bars_stay_missing():
    o, h, l, c = bars_from_paths(np.full(60, 0.01))
    h[10] = np.nan
    h[20] = c[20] * 0.99  # a high below the close is not a valid bar
    parts = V.range_parts(o, h, l, c)
    assert not parts["valid"][10] and not parts["valid"][20]
    est = V.range_estimators(parts, 21)
    assert np.isnan(est["parkinson"][25]) and np.isfinite(est["parkinson"][45])


def test_no_forecast_uses_a_later_day(cfg):
    v = cfg.analytics.volatility
    sig = np.sqrt(np.maximum(1e-6, closes_from(garch_path(700)) * 0 + 1.4e-4))
    o, h, l, c = bars_from_paths(sig * np.exp(0.3 * np.sin(np.arange(700) / 40)))
    base = V.forecasts(o, h, l, c, v)
    k = 500
    o2, h2, l2, c2 = (x.copy() for x in (o, h, l, c))
    for x in (o2, h2, l2, c2):
        x[k + 1:] *= 1.3  # a jump after day k
    h2[k + 5:] *= 1.05
    moved = V.forecasts(o2, h2, l2, c2, v)
    for name in V.ESTIMATORS:
        a, b = base["f"][name][: k + 1], moved["f"][name][: k + 1]
        assert np.array_equal(np.isnan(a), np.isnan(b)) and np.allclose(a[np.isfinite(a)], b[np.isfinite(b)]), name
        assert not np.allclose(np.nan_to_num(base["f"][name][k + 2:]), np.nan_to_num(moved["f"][name][k + 2:])), name


def test_bad_closes_are_refused(cfg):
    with pytest.raises(ValueError):
        V.forecasts(np.ones(5), np.ones(5), np.ones(5), np.array([1, 2, np.nan, 3, 4.0]), cfg.analytics.volatility)


# ---------- comparison ----------

def test_garch_beats_the_trailing_baseline_on_garch_data(cfg):
    r = garch_path(2500, seed=5)
    c = closes_from(r)
    fc = V.forecasts(c, c, c, c, cfg.analytics.volatility)  # flat bars: range estimators have nothing to use
    out = V.compare(fc, cfg.analytics.volatility, PPY, cfg.analytics.hac_lag_days)
    rows = {x["estimator"]: x for x in out["rows"]}
    assert rows["garch"]["status"] == "OK" and rows["garch"]["dm_t"] < 0
    assert rows["garch"]["verdict"] == "Beats the baseline"
    assert rows["baseline"]["verdict"] == "Baseline" and rows["baseline"]["dm_t"] is None
    assert rows["parkinson"]["status"] == "NOT AVAILABLE"  # zero ranges give no forecast, never a fake one


def test_comparison_needs_enough_scored_days(cfg):
    c = closes_from(garch_path(200))
    fc = V.forecasts(c, c, c, c, cfg.analytics.volatility)
    out = V.compare(fc, cfg.analytics.volatility, PPY, cfg.analytics.hac_lag_days)
    assert out["status"] == "NOT AVAILABLE"
    assert all(x["status"] == "NOT AVAILABLE" for x in out["rows"])


# ---------- targeting ----------

def test_target_weights_respect_the_cap_and_the_band(cfg):
    v = cfg.analytics.volatility
    f = np.array([np.nan, (0.20 ** 2) / PPY, (0.19 ** 2) / PPY, (0.05 ** 2) / PPY, np.nan, (0.40 ** 2) / PPY])
    w = V.target_weights(f, v, PPY)
    assert np.isnan(w[0])
    assert w[1] == pytest.approx(0.5)
    assert w[2] == pytest.approx(0.5)  # 0.526 is inside the 0.10 band, so no trade
    assert w[3] == pytest.approx(v.targeting.max_leverage)  # 2.0 capped
    assert w[4] == w[3]  # a missing forecast keeps the weight
    assert w[5] == pytest.approx(0.25)


def test_managed_return_uses_the_weight_set_the_day_before(cfg):
    v = cfg.analytics.volatility
    simple = np.array([np.nan, 0.0, 0.10, -0.10])
    w = np.array([0.5, 1.0, 0.2, 0.2])
    m = V.managed_returns(simple, w, v, half_spread=0.0, days_per_year=PPY)
    assert m["returns"] == pytest.approx([0.0, 0.10, -0.02])  # weight 1.0 set on day 1 earns day 2


def test_costs_and_financing_are_charged(cfg):
    v = cfg.analytics.volatility.model_copy(update={"targeting": cfg.analytics.volatility.targeting.model_copy(
        update={"max_leverage": 2.0, "financing_rate_annual": 0.0504})})
    simple = np.array([np.nan, 0.0, 0.0])
    m = V.managed_returns(simple, np.array([1.5, 1.5, 1.5]), v, half_spread=0.001, days_per_year=PPY)
    assert m["returns"][0] == pytest.approx(-1.5 * 0.001 - 0.5 * 0.0504 / PPY)
    assert m["returns"][1] == pytest.approx(-0.5 * 0.0504 / PPY)


def test_targeting_brings_volatility_near_the_target(cfg):
    r = garch_path(2500, omega=4e-6, seed=6)
    c = closes_from(r)
    o, h, l = np.concatenate([[100], c[:-1]]), c * 1.0, c * 1.0
    h, l = np.fmax(o, c), np.fmin(o, c)
    out = V.study(o, h, l, c, list(range(len(c))), cfg.analytics, 0.0005, PPY, performance.report)
    assert out["status"] == "OK"
    rows = {x["strategy"]: x for x in out["targeting"]["rows"]}
    assert rows["buy_and_hold"]["average_weight"] == 1.0
    assert rows["buy_and_hold"]["volatility_annual"] > 0.15
    assert rows["garch"]["volatility_annual"] == pytest.approx(0.10, abs=0.02)
    assert rows["garch"]["average_weight"] <= cfg.analytics.volatility.targeting.max_leverage
    assert "flattered" in out["targeting"]["note"]


def test_study_is_not_available_on_a_short_history(cfg):
    c = closes_from(garch_path(300))
    out = V.study(c, c, c, c, list(range(300)), cfg.analytics, 0.0005, PPY, performance.report)
    assert out["status"] == "NOT AVAILABLE" and "needs" in out["reason"]


def test_live_sizing_never_reads_the_study():
    import pathlib
    root = pathlib.Path(V.__file__).resolve().parents[1]
    pattern = re.compile(r"^\s*from \.+analytics(\.volatility import| import .*\bvolatility\b)", re.M)
    users = sorted(str(p.relative_to(root)) for p in root.rglob("*.py") if pattern.search(p.read_text()))
    assert users == ["api/app.py"]

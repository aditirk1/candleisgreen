"""Group A measurement: performance report, deflated Sharpe ratio, overfitting, alpha, beta and factors."""
import math
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest
from scipy.stats import norm

from candleisgreen.analytics import attribution, performance
from candleisgreen.research import overfitting

PPY = 252


def days(n, start=date(2026, 1, 2)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


# ---------- performance report ----------

def test_cagr_and_volatility_drag_follow_from_compounding(cfg):
    r = np.array([0.01, -0.01] * 126)
    rep = performance.report(r, cfg.analytics, PPY)
    assert rep["status"] == "OK" and rep["days"] == 252
    assert rep["mean_annual"] == pytest.approx(0.0, abs=1e-12)
    assert rep["cagr"] == pytest.approx((1.01 * 0.99) ** 126 - 1, rel=1e-9)  # a zero average still loses money
    assert rep["cagr"] < 0
    assert rep["volatility_drag_annual"] == pytest.approx(-math.log(1.01 * 0.99) * 126, rel=1e-9)
    assert rep["volatility_drag_annual"] == pytest.approx(rep["volatility_drag_from_variance"], rel=0.02)


def test_drawdown_depth_length_dates_and_recovery(cfg):
    values = [100, 110, 99, 105, 121]
    r = performance.returns_from_values(values)
    rep = performance.report(r, cfg.analytics, PPY, days(4))
    assert rep["max_drawdown"] == pytest.approx(1 - 99 / 110)
    assert rep["longest_drawdown_periods"] == 2 and rep["recovered"] and rep["current_drawdown"] == 0.0
    assert rep["max_drawdown_peak"] == days(4)[0].isoformat() and rep["max_drawdown_trough"] == days(4)[1].isoformat()
    assert rep["status"] == "NOT AVAILABLE" and "need" in rep["reason"]  # four returns are too few for ratios


def test_sortino_counts_only_losses(cfg):
    rng = np.random.default_rng(1)
    r = rng.normal(0.0005, 0.01, 500)
    rep = performance.report(r, cfg.analytics, PPY)
    downside = math.sqrt(np.mean(np.minimum(r, 0) ** 2))
    assert rep["sortino_annual"] == pytest.approx(r.mean() / downside * math.sqrt(PPY))
    assert rep["sharpe_annual"] == pytest.approx(r.mean() / r.std(ddof=1) * math.sqrt(PPY))
    assert rep["ratio_basis"].startswith("Against zero")


def test_historical_var_and_expected_shortfall(cfg):
    r = np.linspace(-0.05, 0.049, 100)
    tail = performance.tail_loss(r, 0.95)
    cut = np.quantile(r, 0.05)
    assert tail["value_at_risk"] == pytest.approx(-cut)
    assert tail["expected_shortfall"] == pytest.approx(-r[r <= cut].mean())
    assert tail["expected_shortfall"] >= tail["value_at_risk"] and tail["tail_days"] == 5


def test_regimes_use_only_benchmark_returns_known_before_the_day(cfg):
    rng = np.random.default_rng(2)
    b = np.concatenate([rng.normal(0, 0.005, 150), rng.normal(0, 0.03, 150)])
    r = 0.5 * b + rng.normal(0, 0.002, 300)
    rep = performance.report(r, cfg.analytics, PPY, benchmark=b)["regimes"]
    assert rep["status"] == "OK" and [x["regime"] for x in rep["rows"]] == ["calm", "normal", "turbulent"]
    assert rep["rows"][2]["volatility_annual"] > rep["rows"][0]["volatility_annual"]
    vol = performance.trailing_vol(b, cfg.analytics.regime_vol_window_days)
    changed = b.copy()
    changed[200] = 0.5
    assert performance.trailing_vol(changed, cfg.analytics.regime_vol_window_days)[200] == vol[200]  # same-day shock unseen
    short = performance.report(r[:40], cfg.analytics, PPY, benchmark=b[:40])["regimes"]
    assert short["status"] == "NOT AVAILABLE"


def test_impossible_returns_are_refused(cfg):
    with pytest.raises(ValueError):
        performance.report([0.01, -1.0], cfg.analytics, PPY)
    with pytest.raises(ValueError):
        performance.report([0.01, float("nan")], cfg.analytics, PPY)


# ---------- probabilistic and deflated Sharpe ratio ----------

def test_probabilistic_sharpe_matches_the_normal_case_formula():
    sr, n = 0.1, 250
    expected = norm.cdf(sr * math.sqrt(n - 1) / math.sqrt(1 + sr ** 2 / 2))
    assert overfitting.probabilistic_sharpe(sr, n, 0.0, 3.0) == pytest.approx(expected)
    # Negative skew and fat tails make the same Sharpe ratio less convincing.
    assert overfitting.probabilistic_sharpe(sr, n, -1.0, 8.0) < expected


def test_expected_max_sharpe_matches_simulation():
    rng = np.random.default_rng(3)
    simulated = rng.standard_normal((20000, 100)).max(axis=1).mean()
    assert overfitting.expected_max_sharpe(100, 1.0) == pytest.approx(simulated, abs=0.05)
    assert overfitting.expected_max_sharpe(1, 1.0) == 0.0


def test_the_best_of_many_noise_strategies_fails_the_deflated_test(cfg):
    rng = np.random.default_rng(4)
    trials = rng.normal(0, 0.01, (500, 200))
    sharpes = [overfitting.annual_sharpe(trials[:, j], PPY) for j in range(200)]
    best = trials[:, int(np.argmax(sharpes))]
    res = overfitting.deflated_sharpe(best, PPY, sharpes, 200, cfg.analytics.overfitting)
    assert res["status"] == "OK"
    assert res["probabilistic_sharpe"] > 0.95  # looks significant on its own
    assert res["deflated_sharpe"] < 0.95  # fails the same bar once picking the best of 200 is counted


def test_a_real_edge_survives_deflation(cfg):
    rng = np.random.default_rng(5)
    noise = [overfitting.annual_sharpe(rng.normal(0, 0.01, 1000), PPY) for _ in range(50)]
    edge = rng.normal(0.002, 0.01, 1000)  # about 3.2 a year
    res = overfitting.deflated_sharpe(edge, PPY, noise, 51, cfg.analytics.overfitting)
    assert res["deflated_sharpe"] > 0.99


def test_deflated_sharpe_needs_enough_trials_with_a_sharpe_ratio(cfg):
    res = overfitting.deflated_sharpe(np.random.default_rng(6).normal(0, 0.01, 100), PPY, [0.1], 7,
                                      cfg.analytics.overfitting)
    assert res["status"] == "NOT AVAILABLE" and "1 of 7" in res["reason"]


def test_trial_sharpes_read_every_trial_in_the_registry(tmp_path):
    from candleisgreen.core.audit import AuditLog
    from candleisgreen.research.registry import ResearchRegistry

    now = datetime(2026, 12, 8, tzinfo=timezone.utc)
    reg = ResearchRegistry(tmp_path / "r.sqlite", AuditLog(tmp_path / "a.sqlite"))
    cid = reg.add_claim({"title": "t"}, now)
    eid = reg.preregister(cid, "reproduction", {"rule": "x"}, now)
    reg.record_variant(eid, {"v": 1}, {"sharpe_annual": 0.4}, now)
    reg.record_variant(eid, {"v": 2}, {"loss": 1.0}, now)
    reg.record_variant(eid, {"v": 3}, {"sharpe_annual": None}, now)
    values, total = overfitting.trial_sharpes(reg.conn)
    assert values == [0.4] and total == 3


def test_reproduction_trials_record_their_sharpe_ratio(cfg):
    from candleisgreen.research.academic import PublishedClaim, reproduce

    claim = PublishedClaim(signal="X", authors="a", year=2000, journal="j", sample_start=1990, sample_end=1999,
                           monthly_return_pct=1.0, t_stat=3.0, sign=1, replication_quality="1_good", description="x")
    idx = pd.date_range("1990-01-31", periods=120, freq="ME")
    series = pd.Series(np.random.default_rng(7).normal(1.0, 3.0, 120), index=idx)
    res = reproduce(series, claim, cfg)
    assert res["sharpe_annual"] == pytest.approx(series.mean() / series.std() * math.sqrt(12), rel=1e-3)


# ---------- probability of backtest overfitting ----------

def test_pbo_is_near_one_half_for_pure_noise():
    m = np.random.default_rng(8).normal(0, 0.01, (800, 20))
    res = overfitting.pbo_cscv(m, 8)
    assert res["splits"] == 70 and 0.2 < res["pbo"] < 0.8


def test_pbo_is_low_when_one_variant_has_a_real_edge():
    m = np.random.default_rng(9).normal(0, 0.01, (800, 20))
    m[:, 3] += 0.003
    res = overfitting.pbo_cscv(m, 16)
    assert res["splits"] == 12870 and res["pbo"] < 0.05


def test_pbo_refuses_bad_input(cfg):
    with pytest.raises(ValueError):
        overfitting.pbo_cscv(np.zeros((100, 1)), 8)
    with pytest.raises(ValueError):
        overfitting.pbo_cscv(np.zeros((10, 3)), 8)
    assert overfitting.pbo_or_reason(None, cfg.analytics.overfitting)["status"] == "NOT AVAILABLE"


# ---------- alpha, beta and factors ----------

def test_capm_recovers_alpha_and_beta(cfg):
    rng = np.random.default_rng(10)
    b = rng.normal(0.0004, 0.01, 1000)
    r = 0.0002 + 1.3 * b + rng.normal(0, 0.003, 1000)
    res = attribution.capm(r, b, cfg.analytics, PPY, "SPY")
    assert res["status"] == "OK" and abs(res["beta"] - 1.3) < 3 * res["beta_se"]
    assert res["alpha_annual"] == pytest.approx(0.0002 * PPY, abs=0.03) and res["alpha_t"] > 2
    assert attribution.capm(r[:10], b[:10], cfg.analytics, PPY, "SPY")["status"] == "NOT AVAILABLE"


def test_newey_west_errors_widen_with_autocorrelated_residuals():
    rng = np.random.default_rng(11)
    x = rng.normal(0, 1, 2000)
    e = np.convolve(rng.normal(0, 1, 2010), np.ones(10) / 10, mode="valid")[:2000]
    plain = attribution.ols_hac(x * 0 + e, x, 0)
    hac = attribution.ols_hac(x * 0 + e, x, 10)
    assert hac["se"][0] > 2 * plain["se"][0]


@pytest.mark.documented_shape
def test_factor_regression_recovers_loadings_on_fixture_factors(cfg):
    from candleisgreen.sources import french

    table, vintages = french.fetch(cfg, fake=True)
    rng = np.random.default_rng(12)
    r = table["RF"] + 0.8 * table["Mkt-RF"] + 0.5 * table["Mom"] + rng.normal(0, 0.0005, len(table))
    res = attribution.factor_regression(r, table, cfg.analytics, PPY, "2026-09-11")
    load = {x["factor"]: x["loading"] for x in res["loadings"]}
    assert res["status"] == "OK" and vintages == ["202606", "202606"]
    assert load["Market"] == pytest.approx(0.8, abs=0.02) and load["Momentum"] == pytest.approx(0.5, abs=0.02)
    assert abs(load["Value"]) < 0.03 and abs(res["alpha_t"]) < 3
    late = r.copy()
    late.index = [d + timedelta(days=400) for d in r.index]
    gap = attribution.factor_regression(late, table, cfg.analytics, PPY, "2026-09-11")
    assert gap["status"] == "NOT AVAILABLE" and "runs to 2026-09-11" in gap["reason"]


def test_align_benchmark_pairs_returns_over_the_same_dates():
    d = days(5)
    closes = {d[0]: 100.0, d[1]: 101.0, d[3]: 99.0, d[4]: 100.0}
    points = [(d[0], 1000.0), (d[1], 1010.0), (d[2], 1005.0), (d[4], 1015.0)]
    dates, acct, bench = attribution.align_benchmark(points, closes)
    assert dates == [d[1], d[2], d[4]]
    assert acct[0] == pytest.approx(0.01) and bench[0] == pytest.approx(0.01)
    assert bench[1] == 0.0  # no close on d[2], so the last known close (d[1]) is used
    assert bench[2] == pytest.approx(100 / 101 - 1)


# ---------- factor data source ----------

def test_parser_reads_the_daily_table_and_stops_before_other_tables():
    from candleisgreen.sources import french

    text = ("This file was created by using the 202609 CRSP database.\n\n,Mkt-RF,SMB,RF\n"
            "20260929,  -0.21,  -99.99,  0.01\n20260930,  0.50,  0.10,  0.01\n\n Annual Factors\n,Mkt-RF,SMB,RF\n"
            "2025,  20.00,  1.00,  4.00\n")
    df, vintage = french.parse(text)
    assert vintage == "202609" and list(df.index) == [date(2026, 9, 29), date(2026, 9, 30)]
    assert df.loc[date(2026, 9, 30), "Mkt-RF"] == pytest.approx(0.005) and math.isnan(df.loc[date(2026, 9, 29), "SMB"])


@pytest.mark.documented_shape
def test_refresh_caches_and_waits_a_week(tmp_path, cfg):
    from candleisgreen.sources import french

    now = datetime(2026, 12, 8, tzinfo=timezone.utc)
    calls = []

    def get(url):
        calls.append(url)
        import io
        import zipfile
        name = url.rsplit("/", 1)[1].replace(".zip", ".csv")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(name, (french.FIXTURES / name).read_text(encoding="latin-1"))
        return buf.getvalue()

    first = french.refresh(tmp_path, now, cfg, False, get)
    assert first["ran"] and len(calls) == 2 and all(c.startswith(cfg.analytics.factors.base_url) for c in calls)
    assert french.refresh(tmp_path, now + timedelta(days=2), cfg, False, get)["ran"] is False and len(calls) == 2
    assert french.refresh(tmp_path, now + timedelta(days=8), cfg, False, get)["ran"] and len(calls) == 4
    table, meta = french.load(tmp_path)
    assert meta["use"].startswith("Factor attribution") and meta["license"] == "french_library"
    assert {"Mkt-RF", "Mom", "RF"} <= set(table.columns)


def test_downloads_only_from_the_library_host():
    from candleisgreen.sources import french

    with pytest.raises(ValueError):
        french._download("https://example.com/F-F_Momentum_Factor_daily_CSV.zip")


def test_no_model_or_order_path_reads_factor_data():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "candleisgreen"
    readers = sorted(str(p.relative_to(root)) for p in root.rglob("*.py")
                     if "sources.french" in p.read_text() or "from ..sources import french" in p.read_text()
                     or "from .sources import french" in p.read_text())
    assert readers == ["api/app.py", "operations.py", "scheduler.py"]
    assert "french" not in (root / "composite" / "v0.py").read_text().split("def build")[1].split("for sid")[0]

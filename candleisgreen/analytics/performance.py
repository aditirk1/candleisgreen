"""Performance report for a daily simple-return series (spec, Metrics by output type: portfolio).

Reports compound growth (CAGR), the gap between the average return and the compound return
(volatility drag), drawdowns and how long they lasted, the Sortino ratio, one-day historical
value at risk and expected shortfall, and results split by the benchmark's volatility regime.
Pure numpy. Measurement only.
"""
from __future__ import annotations

import math
from datetime import date
from typing import Optional, Sequence

import numpy as np

from ..core.config import AnalyticsConfig

NOT_AVAILABLE = "NOT AVAILABLE"


def _clean(returns: Sequence[float]) -> np.ndarray:
    r = np.asarray(returns, dtype=float)
    if r.size and (not np.all(np.isfinite(r)) or np.any(r <= -1.0)):
        raise ValueError("returns must be finite simple returns above -100%")
    return r


def _days(n: int) -> str:
    return f"{n} daily return{'' if n == 1 else 's'}"


def returns_from_values(values: Sequence[float]) -> np.ndarray:
    """Simple returns between consecutive account values."""
    v = np.asarray(values, dtype=float)
    if v.size < 2:
        return np.zeros(0)
    if np.any(v <= 0):
        raise ValueError("account values must be positive")
    return v[1:] / v[:-1] - 1.0


def drawdowns(returns: np.ndarray, dates: Optional[Sequence[date]] = None) -> dict:
    """Largest peak-to-trough fall of the compounded series, the longest time below a previous
    peak (in return periods), and the current distance from the peak."""
    wealth = np.concatenate([[1.0], np.cumprod(1.0 + returns)])
    peak = np.maximum.accumulate(wealth)
    dd = wealth / peak - 1.0
    trough = int(np.argmin(dd))
    start = int(np.argmax(wealth[: trough + 1])) if trough else 0
    longest = run = 0
    for below in dd[1:] < 0:
        run = run + 1 if below else 0
        longest = max(longest, run)
    out = {"max_drawdown": float(-dd.min()), "longest_drawdown_periods": int(longest),
           "current_drawdown": float(-dd[-1]), "recovered": bool(dd[-1] >= 0)}
    if dates is not None and len(dates) == returns.size and dd.min() < 0:
        # wealth[i] is the value after return i - 1, so index i maps to dates[i - 1].
        out["max_drawdown_peak"] = dates[start - 1].isoformat() if start else "start"
        out["max_drawdown_trough"] = dates[trough - 1].isoformat()
    return out


def tail_loss(returns: np.ndarray, level: float) -> dict:
    """One-day historical value at risk and expected shortfall, as positive loss fractions."""
    cut = float(np.quantile(returns, 1.0 - level))
    tail = returns[returns <= cut]
    return {"level": level, "value_at_risk": max(0.0, -cut), "expected_shortfall": max(0.0, -float(tail.mean())),
            "tail_days": int(tail.size)}


def moments(returns: np.ndarray) -> dict:
    """Sample skewness and kurtosis (raw, so a normal distribution gives 3)."""
    d = returns - returns.mean()
    s = math.sqrt(float(np.mean(d ** 2)))
    if s == 0:
        return {"skewness": 0.0, "kurtosis": 3.0}
    return {"skewness": float(np.mean(d ** 3)) / s ** 3, "kurtosis": float(np.mean(d ** 4)) / s ** 4}


def trailing_vol(benchmark: np.ndarray, window: int) -> np.ndarray:
    """Benchmark volatility over the `window` returns before each day, NaN until enough history.
    Day t uses returns up to t - 1 only, so the regime is known before the day starts."""
    out = np.full(benchmark.size, np.nan)
    for t in range(window, benchmark.size):
        out[t] = float(np.std(benchmark[t - window:t], ddof=1))
    return out


def regimes(returns: np.ndarray, benchmark: np.ndarray, cfg: AnalyticsConfig, days_per_year: int) -> dict:
    """Results in calm, normal and turbulent days, split at the thirds of the benchmark's trailing
    volatility. Descriptive: the split points use the whole period, so this is never a signal."""
    vol = trailing_vol(benchmark, cfg.regime_vol_window_days)
    ok = np.isfinite(vol)
    if ok.sum() < cfg.min_days_for_regimes:
        return {"status": NOT_AVAILABLE,
                "reason": f"{int(ok.sum())} days with a known benchmark regime. The split needs {cfg.min_days_for_regimes}"}
    lo, hi = np.quantile(vol[ok], [1 / 3, 2 / 3])
    groups = {"calm": ok & (vol <= lo), "normal": ok & (vol > lo) & (vol <= hi), "turbulent": ok & (vol > hi)}
    rows = []
    for name, mask in groups.items():
        r = returns[mask]
        rows.append({"regime": name, "days": int(r.size),
                     "mean_annual": float(r.mean()) * days_per_year if r.size else None,
                     "volatility_annual": float(r.std(ddof=1)) * math.sqrt(days_per_year) if r.size > 1 else None,
                     "total_return": float(np.prod(1.0 + r) - 1.0) if r.size else None})
    return {"status": "OK", "rows": rows, "benchmark_volatility_cutoffs_annual":
            [float(lo) * math.sqrt(days_per_year), float(hi) * math.sqrt(days_per_year)],
            "note": "Descriptive. The cutoffs use the whole period"}


def report(returns: Sequence[float], cfg: AnalyticsConfig, days_per_year: int,
           dates: Optional[Sequence[date]] = None, benchmark: Optional[Sequence[float]] = None) -> dict:
    """Full report. Ratios are against zero, not against cash, and say so."""
    r = _clean(returns)
    n = int(r.size)
    out: dict = {"days": n, "total_return": float(np.prod(1.0 + r) - 1.0) if n else 0.0}
    if n:
        out.update(drawdowns(r, dates))
    if n < cfg.min_days_for_ratios:
        out.update({"status": NOT_AVAILABLE,
                    "reason": f"{_days(n)} recorded. Ratios and tail loss need {cfg.min_days_for_ratios}"})
        return out
    mean = float(r.mean())
    vol = float(r.std(ddof=1))
    log_growth = float(np.mean(np.log1p(r))) * days_per_year
    downside = math.sqrt(float(np.mean(np.minimum(r, 0.0) ** 2)))
    out.update({
        "status": "OK",
        "cagr": math.expm1(log_growth),
        "mean_annual": mean * days_per_year,
        "volatility_annual": vol * math.sqrt(days_per_year),
        # The average daily return compounds to less than its annual sum. The gap is close to half the variance.
        "volatility_drag_annual": mean * days_per_year - log_growth,
        "volatility_drag_from_variance": 0.5 * vol ** 2 * days_per_year,
        "sharpe_annual": mean / vol * math.sqrt(days_per_year) if vol > 0 else None,
        "sortino_annual": mean / downside * math.sqrt(days_per_year) if downside > 0 else None,
        "ratio_basis": "Against zero return, not against cash",
        "tail": tail_loss(r, cfg.tail_level),
        **moments(r),
    })
    if benchmark is not None:
        b = _clean(benchmark)
        if b.size != n:
            raise ValueError("benchmark returns must line up with the returns")
        out["regimes"] = regimes(r, b, cfg, days_per_year)
    return out

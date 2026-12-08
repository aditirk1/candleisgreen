"""Alpha and beta against a benchmark, and Fama-French factor attribution.

- CAPM regression of daily returns on the benchmark's daily returns: how much of the result is
  market exposure (beta) and what is left (alpha).
- Factor regression of excess returns on the Fama-French five factors and momentum (Fama and French
  2015, Carhart 1997): what is left after size, value, profitability, investment and momentum.

Standard errors are Newey-West, because daily returns are autocorrelated and heteroskedastic.
Measurement only. Factor data is reporting input and never a trading input.
"""
from __future__ import annotations

from typing import Optional, Sequence

import numpy as np
import pandas as pd

from ..core.config import AnalyticsConfig

NOT_AVAILABLE = "NOT AVAILABLE"
FACTOR_COLUMNS = ("Mkt-RF", "SMB", "HML", "RMW", "CMA", "Mom")
FACTOR_LABELS = {"Mkt-RF": "Market", "SMB": "Size", "HML": "Value", "RMW": "Profitability",
                 "CMA": "Investment", "Mom": "Momentum"}


def ols_hac(y: np.ndarray, x: np.ndarray, lag: int) -> dict:
    """OLS of y on [1, x] with Newey-West (Bartlett) standard errors."""
    y = np.asarray(y, dtype=float)
    x = np.asarray(x, dtype=float)
    if x.ndim == 1:
        x = x[:, None]
    X = np.column_stack([np.ones(y.size), x])
    n, k = X.shape
    if n <= k:
        raise ValueError("more coefficients than observations")
    xtx_inv = np.linalg.pinv(X.T @ X)
    beta = xtx_inv @ X.T @ y
    e = y - X @ beta
    u = X * e[:, None]
    s = u.T @ u
    for j in range(1, min(lag, n - 1) + 1):
        w = 1.0 - j / (lag + 1.0)
        g = u[j:].T @ u[:-j]
        s += w * (g + g.T)
    cov = xtx_inv @ s @ xtx_inv * n / (n - k)
    se = np.sqrt(np.maximum(np.diag(cov), 0.0))
    tot = float(((y - y.mean()) ** 2).sum())
    return {"coef": beta, "se": se, "t": np.divide(beta, se, out=np.zeros_like(beta), where=se > 0),
            "r2": 1.0 - float(e @ e) / tot if tot > 0 else 0.0, "n": int(n)}


def capm(returns: Sequence[float], benchmark: Sequence[float], cfg: AnalyticsConfig, days_per_year: int,
         benchmark_name: str) -> dict:
    """Alpha (annualized intercept) and beta of daily returns against the benchmark."""
    r = np.asarray(returns, dtype=float)
    b = np.asarray(benchmark, dtype=float)
    if r.size != b.size:
        raise ValueError("returns and benchmark must line up")
    if r.size < cfg.min_days_for_regression:
        return {"status": NOT_AVAILABLE, "days": int(r.size), "benchmark": benchmark_name,
                "reason": f"Days that line up with {benchmark_name}: {r.size}. Alpha and beta need {cfg.min_days_for_regression}"}
    fit = ols_hac(r, b, cfg.hac_lag_days)
    return {"status": "OK", "days": fit["n"], "benchmark": benchmark_name,
            "alpha_annual": float(fit["coef"][0]) * days_per_year, "alpha_t": float(fit["t"][0]),
            "beta": float(fit["coef"][1]), "beta_se": float(fit["se"][1]), "r2": fit["r2"],
            "correlation": float(np.corrcoef(r, b)[0, 1]) if r.std() > 0 and b.std() > 0 else None,
            "basis": "Daily simple returns against zero, Newey-West standard errors"}


def factor_regression(returns: pd.Series, factors: pd.DataFrame, cfg: AnalyticsConfig, days_per_year: int,
                      data_through: Optional[str] = None) -> dict:
    """Regress daily excess returns (over the one-month T-bill) on the factors.
    `returns` is indexed by date. `factors` holds decimal returns with an RF column."""
    cols = [c for c in FACTOR_COLUMNS if c in factors.columns]
    joined = pd.concat([returns.rename("r"), factors[cols + ["RF"]]], axis=1, join="inner").dropna()
    base = {"factors": [FACTOR_LABELS[c] for c in cols], "factor_data_through": data_through,
            "days": int(len(joined))}
    if len(joined) < cfg.min_days_for_regression:
        return {"status": NOT_AVAILABLE, **base,
                "reason": f"{len(joined)} days overlap with the factor data"
                          f"{f', which runs to {data_through}' if data_through else ''}. "
                          f"The regression needs {cfg.min_days_for_regression}"}
    y = (joined["r"] - joined["RF"]).to_numpy()
    fit = ols_hac(y, joined[cols].to_numpy(), cfg.hac_lag_days)
    loadings = [{"factor": FACTOR_LABELS[c], "loading": float(fit["coef"][i + 1]), "t": float(fit["t"][i + 1])}
                for i, c in enumerate(cols)]
    return {"status": "OK", **base, "first": joined.index[0].isoformat(), "last": joined.index[-1].isoformat(),
            "alpha_annual": float(fit["coef"][0]) * days_per_year, "alpha_t": float(fit["t"][0]),
            "loadings": loadings, "r2": fit["r2"],
            "basis": "Daily returns over the one-month T-bill, Newey-West standard errors"}


def align_benchmark(points: Sequence[tuple], closes: dict) -> tuple[list, list, list]:
    """Pair each account return between two decision dates with the benchmark's return over the same
    dates, using the last close on or before each date. Returns (dates, account returns, benchmark returns)."""
    days = sorted(closes)
    dates, acct, bench = [], [], []

    def close_on(d):
        i = int(np.searchsorted(np.asarray(days, dtype="datetime64[D]"), np.datetime64(d, "D"), side="right")) - 1
        return closes[days[i]] if i >= 0 else None

    for (d0, v0), (d1, v1) in zip(points, points[1:]):
        c0, c1 = close_on(d0), close_on(d1)
        if d1 == d0 or c0 is None or c1 is None or c0 <= 0 or v0 <= 0:
            continue
        dates.append(d1)
        acct.append(v1 / v0 - 1.0)
        bench.append(c1 / c0 - 1.0)
    return dates, acct, bench


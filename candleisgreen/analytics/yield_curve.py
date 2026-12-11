"""Nelson-Siegel fit of the Treasury par yield curve, one day at a time (Nelson and Siegel 1987,
in the dynamic form of Diebold and Li 2006).

y(tau) = level + slope x (1 - e^(-lambda tau)) / (lambda tau)
               + curvature x ((1 - e^(-lambda tau)) / (lambda tau) - e^(-lambda tau))

tau is the maturity in months. With lambda fixed, each day is an ordinary least squares fit of
three numbers. Diebold and Li fix lambda at 0.0609, where the curvature loading peaks at 30 months.
`slope` here follows their sign: a negative value means long yields above short ones.

Descriptive research only. No model, signal or order reads it.
"""
from __future__ import annotations

import math
from typing import Sequence

import numpy as np

NOT_AVAILABLE = "NOT AVAILABLE"


def loadings(tau: np.ndarray, lam: float) -> np.ndarray:
    """N x 3 matrix of the level, slope and curvature loadings."""
    x = lam * np.asarray(tau, dtype=float)
    a = (1.0 - np.exp(-x)) / x
    return np.column_stack([np.ones_like(x), a, a - np.exp(-x)])


def fit(tau: Sequence[float], y: Sequence[float], lam: float) -> dict:
    t, v = np.asarray(tau, dtype=float), np.asarray(y, dtype=float)
    ok = np.isfinite(v)
    X = loadings(t[ok], lam)
    beta, *_ = np.linalg.lstsq(X, v[ok], rcond=None)
    resid = v[ok] - X @ beta
    return {"level": float(beta[0]), "slope": float(beta[1]), "curvature": float(beta[2]),
            "rmse": float(math.sqrt(np.mean(resid ** 2))), "points": int(ok.sum())}


def curve(beta: dict, tau: Sequence[float], lam: float) -> np.ndarray:
    return loadings(np.asarray(tau, dtype=float), lam) @ np.array([beta["level"], beta["slope"], beta["curvature"]])


def history(dates: Sequence, tau: Sequence[float], matrix: np.ndarray, lam: float, min_points: int) -> list[dict]:
    """One fit per day with at least `min_points` maturities. Days with fewer are skipped and counted."""
    out = []
    for d, row in zip(dates, np.asarray(matrix, dtype=float)):
        if np.isfinite(row).sum() >= min_points:
            out.append({"date": str(d), **fit(tau, row, lam)})
    return out


def summary(dates: Sequence, tau: Sequence[float], matrix: np.ndarray, lam: float, min_points: int) -> dict:
    """Latest observed and fitted curve, the three factors now and earlier, and the simple spreads."""
    dates = list(dates)
    m = np.asarray(matrix, dtype=float)
    hist = history(dates, tau, m, lam, min_points)
    if not hist:
        return {"status": NOT_AVAILABLE, "reason": f"No day has {min_points} or more maturities recorded"}
    last = hist[-1]
    i = dates.index(next(d for d in dates if str(d) == last["date"]))
    grid = [1, 3, 6, 12, 24, 36, 60, 84, 120, 180, 240, 300, 360]
    fitted = curve(last, grid, lam)
    taus = list(tau)

    def col(months):
        return m[:, taus.index(months)] if months in taus else np.full(len(dates), np.nan)

    def spread(long, short):
        s = col(long) - col(short)
        ok = np.isfinite(s)
        if not ok.any():
            return None
        recent = s[ok][-252:]
        return {"now": float(s[ok][-1]), "days": int(recent.size), "days_inverted_past_year": int((recent < 0).sum())}

    def ago(n):
        return hist[-1 - n] if len(hist) > n else None

    return {"status": "OK", "date": last["date"], "lambda_per_month": lam, "days_fitted": len(hist),
            "days_skipped": len(dates) - len(hist),
            "observed": [{"months": t, "yield_pct": float(v)} for t, v in zip(taus, m[i]) if np.isfinite(v)],
            "fitted": [{"months": g, "yield_pct": float(v)} for g, v in zip(grid, fitted)],
            "factors": {"now": last, "month_ago": ago(21), "year_ago": ago(252)},
            "spreads": {"10y_minus_3m": spread(120, 3), "10y_minus_2y": spread(120, 24)},
            "history": [{"date": h["date"], "level": h["level"], "slope": h["slope"], "curvature": h["curvature"]}
                        for h in hist]}

"""Market regimes from a Gaussian hidden Markov model of daily returns (Hamilton 1989).

Each day the market is in one of K hidden states, each with its own mean and volatility, and moves
between states with fixed probabilities. States are ordered by volatility, so state 0 is the
calmest and state K - 1 the most turbulent.

Timing. The model is fitted by expectation maximization (Baum-Welch) every `refit_days` on the
`fit_days` before the fit date. Fitting uses the forward and backward passes, but only inside that
past window. The probability shown for day i comes from the forward pass alone: it uses returns up
to day i and never a later one. Smoothed probabilities, which use the future, are never shown.

Measurement only. No order, limit or weight reads it.
"""
from __future__ import annotations

import math
from typing import Sequence

import numpy as np
from scipy.stats import norm

from ..core.config import RegimesConfig

NOT_AVAILABLE = "NOT AVAILABLE"
NAMES = {2: ["Calm", "Turbulent"], 3: ["Calm", "Normal", "Turbulent"], 4: ["Calm", "Normal", "Unsettled", "Turbulent"]}


def _densities(r: np.ndarray, mu: np.ndarray, var: np.ndarray) -> np.ndarray:
    return np.exp(-0.5 * (r[:, None] - mu) ** 2 / var) / np.sqrt(2 * math.pi * var)


def forward(r: np.ndarray, pi: np.ndarray, A: np.ndarray, mu: np.ndarray, var: np.ndarray) -> tuple[np.ndarray, float]:
    """Filtered probabilities P(state at i | returns up to i), and the log-likelihood. Scaled each step."""
    dens = np.maximum(_densities(r, mu, var), 1e-300)
    alpha = np.zeros((r.size, mu.size))
    ll = 0.0
    p = pi
    for i in range(r.size):
        a = p * dens[i]
        c = a.sum()
        alpha[i] = a / c
        ll += math.log(c)
        p = alpha[i] @ A
    return alpha, ll


def fit(r: np.ndarray, states: int, max_iterations: int, tolerance: float, start: dict | None = None,
        floor_ratio: float = 0.25) -> dict:
    """Baum-Welch on one window. The first fit starts from volatility quantiles. A refit starts from
    the previous fit, which only ever used earlier data, so it settles in a few steps."""
    r = np.asarray(r, dtype=float)
    r = r[np.isfinite(r)]
    if start is None:
        q = np.quantile(np.abs(r - r.mean()), np.linspace(0.2, 0.9, states))
        var = np.maximum(q, 1e-6) ** 2 * 2.0
        mu = np.full(states, r.mean())
        A = np.full((states, states), 0.03 / (states - 1))
        np.fill_diagonal(A, 0.97)
        pi = np.full(states, 1.0 / states)
    else:
        var, mu, A, pi = start["var"].copy(), start["mu"].copy(), start["A"].copy(), np.full(states, 1.0 / states)
    floor = floor_ratio ** 2 * r.var()  # no state quieter than this, so none collapses onto a few quiet days
    prev = -np.inf
    for it in range(max_iterations):
        dens = np.maximum(_densities(r, mu, var), 1e-300)
        n = r.size
        alpha, c = np.zeros((n, states)), np.zeros(n)
        p = pi
        for i in range(n):
            a = p * dens[i]
            c[i] = a.sum()
            alpha[i] = a / c[i]
            p = alpha[i] @ A
        beta = np.ones((n, states))
        for i in range(n - 2, -1, -1):
            beta[i] = (A @ (dens[i + 1] * beta[i + 1])) / c[i + 1]
        gamma = alpha * beta
        gamma /= gamma.sum(axis=1, keepdims=True)
        xi = (alpha[:-1, :, None] * A[None] * (dens[1:] * beta[1:])[:, None, :]) / c[1:, None, None]
        ll = float(np.log(c).sum())
        pi = gamma[0]
        A = xi.sum(axis=0) / gamma[:-1].sum(axis=0)[:, None]
        A /= A.sum(axis=1, keepdims=True)
        w = gamma.sum(axis=0)
        mu = (gamma * r[:, None]).sum(axis=0) / w
        var = np.maximum((gamma * (r[:, None] - mu) ** 2).sum(axis=0) / w, floor)
        if ll - prev < tolerance:
            break
        prev = ll
    order = np.argsort(var)
    return {"pi": pi[order], "A": A[np.ix_(order, order)], "mu": mu[order], "var": var[order],
            "share": gamma.mean(axis=0)[order], "log_likelihood": ll, "iterations": it + 1}


def distinct(f: dict, cfg: RegimesConfig) -> bool:
    """True when every state holds enough days, lasts long enough once entered, and the states
    differ enough in volatility. A short-lived state is a fat tail of one distribution, not a regime."""
    return bool(np.min(f["share"]) >= cfg.min_state_share
                and np.min(np.diag(f["A"])) >= 1 - 1 / cfg.min_expected_days
                and math.sqrt(f["var"][-1] / f["var"][0]) >= cfg.min_volatility_ratio)


def filtered(r: np.ndarray, cfg: RegimesConfig) -> dict:
    """Filtered state probabilities and the next-day predicted probabilities, both aligned with r.
    prob[i] uses returns up to i. pred[i] = prob[i] x A is the forecast for day i + 1."""
    n, K = r.size, cfg.states
    prob, pred = np.full((n, K), np.nan), np.full((n, K), np.nan)
    fits = []
    starts = list(range(cfg.min_fit_days, n, cfg.refit_days))
    for k, s in enumerate(starts):
        lo = max(1, s - cfg.fit_days + 1)
        window = r[lo: s + 1]
        f = fit(window, K, cfg.max_iterations, cfg.tolerance, fits[-1] if fits else None, cfg.min_state_volatility_ratio)
        if fits and not distinct(f, cfg):  # a warm start can carry a poor fit forward, so retry from the fixed start
            cold = fit(window, K, cfg.max_iterations, cfg.tolerance, None, cfg.min_state_volatility_ratio)
            f = cold if cold["log_likelihood"] > f["log_likelihood"] else f
        f["distinct"] = distinct(f, cfg)
        fits.append({"fit_index": s, **f})
        end = starts[k + 1] if k + 1 < len(starts) else n
        alpha, _ = forward(np.nan_to_num(r[lo:end]), f["pi"], f["A"], f["mu"], f["var"])
        prob[s:end] = alpha[s - lo:]
        pred[s:end] = alpha[s - lo:] @ f["A"]
    return {"prob": prob, "pred": pred, "fits": fits}


def variance_forecast(pred: np.ndarray, fits: list[dict], starts_from: int, refit_days: int) -> np.ndarray:
    """Mixture variance of the next day's return from the predicted state probabilities."""
    out = np.full(pred.shape[0], np.nan)
    for k, f in enumerate(fits):
        s = f["fit_index"]
        end = fits[k + 1]["fit_index"] if k + 1 < len(fits) else pred.shape[0]
        p = pred[s:end]
        m = p @ f["mu"]
        out[s:end] = p @ (f["var"] + f["mu"] ** 2) - m ** 2
    return out


def study(close: Sequence[float], dates: Sequence, cfg, days_per_year: int) -> dict:
    """Current regime, the states the latest fit found, the out-of-sample history of the turbulent
    probability, and two out-of-sample checks. `cfg` is the AnalyticsConfig."""
    from .volatility import baseline, hac_mean, log_returns

    rc = cfg.regimes
    c = np.asarray(close, dtype=float)
    need = rc.min_fit_days + rc.min_eval_days + 2
    if c.size < need:
        return {"status": NOT_AVAILABLE, "days": int(c.size), "reason": f"{c.size} daily closes recorded. The study needs {need}"}
    if not np.all(np.isfinite(c)) or np.any(c <= 0):
        raise ValueError("closes must be positive and complete")
    r = log_returns(c)
    out = filtered(r, rc)
    prob, pred, fits = out["prob"], out["pred"], out["fits"]
    last = fits[-1]
    if not last["distinct"]:
        return {"status": NOT_AVAILABLE, "days": int(c.size),
                "reason": (f"The returns over the last {min(rc.fit_days, c.size - 1)} days do not split into distinct states. "
                           f"Each state needs {rc.min_state_share * 100:.0f}% of days and spells of {rc.min_expected_days:g} days "
                           f"or more, and the turbulent one {rc.min_volatility_ratio:g} times the calm one's volatility")}
    names = NAMES[rc.states]
    turb = rc.states - 1
    ok = np.isfinite(pred[:, 0])
    ok[-1] = False  # the last day has no next day to score
    idx = np.flatnonzero(ok)
    nxt = r[idx + 1]
    hot = pred[idx, turb] > rc.turbulent_probability

    def stats(x):
        return {"days": int(x.size), "mean_annual": float(x.mean()) * days_per_year if x.size else None,
                "volatility_annual": float(x.std(ddof=1)) * math.sqrt(days_per_year) if x.size > 1 else None}

    # Next-day variance forecast against the plain 21-day trailing estimate, scored with QLIKE.
    hv = variance_forecast(pred, fits, rc.min_fit_days, rc.refit_days)
    base = baseline(r, cfg.volatility.window_days)
    both = ok & np.isfinite(base) & np.isfinite(hv) & (hv > 0) & (base > 0)
    j = np.flatnonzero(both)
    y = r[j + 1] ** 2
    d = (np.log(hv[j]) + y / hv[j]) - (np.log(base[j]) + y / base[j])
    mean_d, se = hac_mean(d, cfg.hac_lag_days)
    t = mean_d / se if se > 0 else 0.0
    pval = 2 * (1 - norm.cdf(abs(t)))
    lvl = cfg.volatility.test_level
    verdict = ("Beats the baseline" if t < 0 and pval < lvl else "Worse than the baseline" if t > 0 and pval < lvl
               else "No clear difference")
    p_now = prob[np.isfinite(prob[:, 0])][-1]
    stay = np.diag(last["A"])
    switches = int(np.sum(np.diff(prob[idx, turb] > rc.turbulent_probability) != 0))
    return {
        "status": "OK", "days": int(c.size), "first": str(dates[0]), "last": str(dates[-1]),
        "states": [{"name": names[k], "mean_annual": float(last["mu"][k]) * days_per_year,
                    "volatility_annual": math.sqrt(float(last["var"][k]) * days_per_year),
                    "stay_probability": float(stay[k]), "share_of_days": float(last["share"][k]),
                    "expected_days": (float(1 / (1 - stay[k])) if stay[k] < 1 - 1 / rc.fit_days else None),
                    "probability_now": float(p_now[k])} for k in range(rc.states)],
        "now": {"date": str(dates[-1]), "state": names[int(np.argmax(p_now))],
                "turbulent_probability": float(p_now[turb]),
                "turbulent_probability_tomorrow": float(pred[np.isfinite(pred[:, 0])][-1][turb])},
        "history": [{"date": str(dates[i]), "turbulent_probability": float(prob[i, turb])}
                    for i in np.flatnonzero(np.isfinite(prob[:, 0]))],
        "out_of_sample": {
            "days": int(idx.size), "first": str(dates[idx[0]]) if idx.size else None,
            "share_turbulent": float(hot.mean()) if idx.size else None, "switches": switches,
            "after_turbulent": stats(nxt[hot]), "after_calm": stats(nxt[~hot]),
            "variance_forecast": {"days": int(j.size), "qlike_vs_baseline": mean_d, "dm_t": t, "p_value": pval,
                                  "verdict": verdict if j.size >= rc.min_eval_days else "Too few days to score"},
        },
        "fit": {"refits": len(fits), "log_likelihood": last["log_likelihood"], "iterations": last["iterations"],
                "window_days": rc.fit_days, "refits_without_distinct_states": sum(1 for f in fits if not f["distinct"])},
        "note": ("Each day's probability uses returns up to that day only. Next-day results are split by the "
                 "probability known the evening before. Descriptive research, no order reads it"),
    }

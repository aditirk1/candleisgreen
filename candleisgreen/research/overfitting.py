"""Selection-aware Sharpe ratio tests (spec, Validation protocol).

- Probabilistic Sharpe ratio: Bailey and Lopez de Prado (2012), "The Sharpe Ratio Efficient Frontier",
  Journal of Risk 15(2). The probability that the true Sharpe ratio is above a benchmark, given the
  sample length, skewness and kurtosis.
- Deflated Sharpe ratio: Bailey and Lopez de Prado (2014), "The Deflated Sharpe Ratio",
  https://papers.ssrn.com/abstract=2460551. The benchmark is the Sharpe ratio the best of N trials
  would reach by luck. The spec allows it only with the complete trial registry as input, so N is
  every recorded trial, and the spread of Sharpe ratios comes from the trials that recorded one.
- Probability of backtest overfitting: Bailey, Borwein, Lopez de Prado and Zhu (2014),
  https://papers.ssrn.com/abstract=2326253, by combinatorially symmetric cross-validation.

Pure numpy and scipy. Measurement only.
"""
from __future__ import annotations

import itertools
import json
import math
from typing import Optional, Sequence

import numpy as np
from scipy.stats import norm

from ..core.config import OverfittingConfig

EULER_GAMMA = 0.5772156649015329
NOT_AVAILABLE = "NOT AVAILABLE"


def sharpe_stats(returns: Sequence[float]) -> dict:
    """Per-period Sharpe ratio (against zero), sample size, skewness and raw kurtosis."""
    r = np.asarray(returns, dtype=float)
    n = int(r.size)
    if n < 2:
        raise ValueError("a Sharpe ratio needs at least two returns")
    sd = float(r.std(ddof=1))
    d = r - r.mean()
    m2 = float(np.mean(d ** 2))
    skew = float(np.mean(d ** 3)) / m2 ** 1.5 if m2 > 0 else 0.0
    kurt = float(np.mean(d ** 4)) / m2 ** 2 if m2 > 0 else 3.0
    return {"sharpe": float(r.mean()) / sd if sd > 0 else 0.0, "n": n, "skewness": skew, "kurtosis": kurt}


def annual_sharpe(returns: Sequence[float], periods_per_year: int) -> float:
    """Annualized Sharpe ratio, the form a trial records in the registry as `sharpe_annual`."""
    return sharpe_stats(returns)["sharpe"] * math.sqrt(periods_per_year)


def probabilistic_sharpe(sharpe: float, n: int, skewness: float, kurtosis: float, benchmark: float = 0.0) -> float:
    """P(true Sharpe > benchmark). Sharpe ratios per period, kurtosis raw (3 for a normal)."""
    if n < 2:
        raise ValueError("needs at least two returns")
    var = 1.0 - skewness * sharpe + (kurtosis - 1.0) / 4.0 * sharpe ** 2
    if var <= 0:
        raise ValueError("skewness and kurtosis give a non-positive variance for the Sharpe ratio")
    return float(norm.cdf((sharpe - benchmark) * math.sqrt(n - 1) / math.sqrt(var)))


def expected_max_sharpe(n_trials: int, sharpe_variance: float) -> float:
    """Expected best Sharpe ratio among n_trials with true Sharpe zero, in the units of the variance."""
    if n_trials < 2 or sharpe_variance <= 0:
        return 0.0
    z1 = norm.ppf(1.0 - 1.0 / n_trials)
    z2 = norm.ppf(1.0 - 1.0 / (n_trials * math.e))
    return math.sqrt(sharpe_variance) * ((1.0 - EULER_GAMMA) * z1 + EULER_GAMMA * z2)


def trial_sharpes(conn) -> tuple[list[float], int]:
    """(annual Sharpe ratios recorded by trials, count of every trial) from the research registry."""
    rows = conn.execute("SELECT metrics_json FROM variants").fetchall()
    values = []
    for (raw,) in rows:
        try:
            v = json.loads(raw).get("sharpe_annual")
        except (ValueError, AttributeError):
            v = None
        if isinstance(v, (int, float)) and math.isfinite(v):
            values.append(float(v))
    return values, len(rows)


def deflated_sharpe(returns: Sequence[float], periods_per_year: int, trial_sharpes_annual: Sequence[float],
                    n_trials: int, cfg: OverfittingConfig) -> dict:
    """Probabilistic Sharpe ratio against zero and against the best-of-N luck benchmark."""
    st = sharpe_stats(returns)
    out = {"sharpe_annual": st["sharpe"] * math.sqrt(periods_per_year), "days": st["n"],
           "skewness": st["skewness"], "kurtosis": st["kurtosis"],
           "probabilistic_sharpe": probabilistic_sharpe(st["sharpe"], st["n"], st["skewness"], st["kurtosis"]),
           "trials": n_trials, "trials_with_sharpe": len(trial_sharpes_annual)}
    if len(trial_sharpes_annual) < cfg.min_trials_with_sharpe:
        out.update({"status": NOT_AVAILABLE,
                    "reason": f"{len(trial_sharpes_annual)} of {n_trials} recorded trials have a Sharpe ratio. "
                              f"The deflated ratio needs {cfg.min_trials_with_sharpe}"})
        return out
    sr0_annual = expected_max_sharpe(max(n_trials, len(trial_sharpes_annual)),
                                     float(np.var(trial_sharpes_annual, ddof=1)))
    sr0 = sr0_annual / math.sqrt(periods_per_year)
    out.update({"status": "OK", "expected_max_sharpe_annual": sr0_annual,
                "deflated_sharpe": probabilistic_sharpe(st["sharpe"], st["n"], st["skewness"], st["kurtosis"], sr0)})
    return out


def pbo_cscv(returns: np.ndarray, blocks: int) -> dict:
    """Probability of backtest overfitting from a (periods x variants) matrix of returns.

    For every way to pick half the blocks as in-sample, the best in-sample variant is ranked out of
    sample. The logit of that rank is at or below zero when the chosen variant does no better than
    the median out of sample. The probability is the share of splits where that happens."""
    m = np.asarray(returns, dtype=float)
    if m.ndim != 2 or m.shape[1] < 2:
        raise ValueError("needs a matrix with at least two variants")
    if blocks % 2 or blocks < 2:
        raise ValueError("blocks must be even")
    t = m.shape[0] - m.shape[0] % blocks
    if t < 2 * blocks:
        raise ValueError("too few periods for the number of blocks")
    m = m[m.shape[0] - t:]
    parts = m.reshape(blocks, t // blocks, m.shape[1])
    s1, s2, cnt = parts.sum(axis=1), (parts ** 2).sum(axis=1), t // blocks

    def sharpe(idx):
        n = cnt * len(idx)
        mean = s1[list(idx)].sum(axis=0) / n
        var = (s2[list(idx)].sum(axis=0) - n * mean ** 2) / (n - 1)
        return mean / np.sqrt(np.maximum(var, 1e-300))

    logits = []
    every = set(range(blocks))
    for ins in itertools.combinations(range(blocks), blocks // 2):
        best = int(np.argmax(sharpe(ins)))
        oos = sharpe(tuple(every - set(ins)))
        rank = float((oos < oos[best]).sum() + 1 + 0.5 * ((oos == oos[best]).sum() - 1))
        w = rank / (m.shape[1] + 1)
        logits.append(math.log(w / (1 - w)))
    lam = np.asarray(logits)
    return {"pbo": float((lam <= 0).mean()), "splits": int(lam.size), "median_logit": float(np.median(lam)),
            "variants": int(m.shape[1]), "periods": int(t)}


def pbo_or_reason(variant_returns: Optional[np.ndarray], cfg: OverfittingConfig) -> dict:
    if variant_returns is None:
        return {"status": NOT_AVAILABLE,
                "reason": "No experiment has stored the daily returns of each variant yet. The test runs when a parameter search does"}
    try:
        return {"status": "OK", **pbo_cscv(variant_returns, cfg.cscv_blocks)}
    except ValueError as exc:
        return {"status": NOT_AVAILABLE, "reason": str(exc)}

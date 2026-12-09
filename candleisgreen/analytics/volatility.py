"""Daily volatility forecasts and their out-of-sample comparison (spec, Model laboratory, level B).

Timing. Arrays are indexed by trading day i. r[i] = ln(C[i] / C[i - 1]). The forecast f[i] is the
variance of r[i + 1], made at the close of day i from data up to day i only. Fitted models (GARCH,
HAR) are refit every `refit_days` on the `fit_days` before the fit date and used until the next fit.

Estimators:
- baseline: sample variance of the last `window_days` returns (level A, naive volatility).
- ewma: RiskMetrics (1996), f[i] = lambda f[i - 1] + (1 - lambda) r[i]^2.
- garch: GARCH(1,1), Bollerslev (1986), fitted by maximum likelihood with a normal density.
- har: Corsi (2009) on a daily range variance (overnight gap plus Garman-Klass), because no
  intraday data is recorded. Daily, weekly and monthly averages.
- parkinson (1980), garman_klass (1980), rogers_satchell (1991): trading hours only. They miss
  the overnight gap, so they understate close-to-close variance and say so.
- yang_zhang (2000): overnight, open-to-close and Rogers-Satchell parts combined.

Comparison. Each forecast is scored against the next day's squared close-to-close return with
QLIKE (ln f + r^2 / f) and squared error. Both rank forecasts correctly with a noisy but unbiased
proxy (Patton 2011). Each estimator is compared with the baseline by a Diebold-Mariano test with
Newey-West errors. Spec rule: a level B model earns a place only if it beats level A out of sample.
Measurement only.
"""
from __future__ import annotations

import math
from typing import Optional, Sequence

import numpy as np
from scipy.optimize import minimize
from scipy.signal import lfilter
from scipy.stats import norm

from ..core.config import VolatilityConfig

NOT_AVAILABLE = "NOT AVAILABLE"
LN2 = math.log(2.0)

ESTIMATORS = ("baseline", "ewma", "garch", "har", "parkinson", "garman_klass", "rogers_satchell", "yang_zhang")
LABELS = {"baseline": "Plain trailing (baseline)", "ewma": "EWMA", "garch": "GARCH(1,1)", "har": "HAR",
          "parkinson": "Parkinson range", "garman_klass": "Garman-Klass range",
          "rogers_satchell": "Rogers-Satchell range", "yang_zhang": "Yang-Zhang range"}
COVERS = {"baseline": "Close to close", "ewma": "Close to close", "garch": "Close to close",
          "har": "Close to close, from daily ranges", "parkinson": "Trading hours only",
          "garman_klass": "Trading hours only", "rogers_satchell": "Trading hours only",
          "yang_zhang": "Close to close, from daily ranges"}


def _rolling_mean(x: np.ndarray, n: int) -> np.ndarray:
    """Mean of x[i - n + 1 .. i], NaN when the window is short or holds a NaN."""
    out = np.full(x.size, np.nan)
    if x.size < n:
        return out
    c = np.cumsum(np.concatenate([[0.0], np.nan_to_num(x)]))
    bad = np.cumsum(np.concatenate([[0], ~np.isfinite(x)]))
    s = (c[n:] - c[:-n]) / n
    s[(bad[n:] - bad[:-n]) > 0] = np.nan
    out[n - 1:] = s
    return out


def log_returns(close: np.ndarray) -> np.ndarray:
    r = np.full(close.size, np.nan)
    r[1:] = np.log(close[1:] / close[:-1])
    return r


def range_parts(o: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray) -> dict:
    """Per-day log ranges. A day with a missing or inconsistent bar is NaN, never filled."""
    with np.errstate(divide="ignore", invalid="ignore"):
        ok = np.isfinite(o) & np.isfinite(h) & np.isfinite(l) & np.isfinite(c) & (l > 0) & (h >= l) \
            & (h >= np.fmax(o, c)) & (l <= np.fmin(o, c))
        prev = np.concatenate([[np.nan], c[:-1]])
        overnight = np.where(ok, np.log(o / prev), np.nan)
        oc = np.where(ok, np.log(c / o), np.nan)
        hl = np.where(ok, np.log(h / l), np.nan)
        u = np.where(ok, np.log(h / o), np.nan)
        d = np.where(ok, np.log(l / o), np.nan)
    return {"overnight": overnight, "oc": oc, "hl": hl, "rs": u * (u - oc) + d * (d - oc), "valid": ok}


def baseline(r: np.ndarray, n: int) -> np.ndarray:
    m = _rolling_mean(r, n)
    m2 = _rolling_mean(r * r, n)
    return (m2 - m * m) * n / (n - 1)


def ewma(r: np.ndarray, lam: float, n: int) -> np.ndarray:
    """Starts from the sample variance of the first n returns, so the first forecast is on day n."""
    out = np.full(r.size, np.nan)
    if r.size <= n:
        return out
    v = float(np.var(r[1:n + 1], ddof=1))
    out[n] = v
    for i in range(n + 1, r.size):
        x = r[i] if np.isfinite(r[i]) else 0.0
        v = lam * v + (1.0 - lam) * x * x
        out[i] = v
    return out


def _garch_filter(x2: np.ndarray, omega: float, alpha: float, beta: float) -> np.ndarray:
    """h[j] = variance of x[j] given x[0 .. j - 1], for j = 0 .. len(x2). h[0] is the unconditional
    variance and the last value is the forecast for the next day. Linear recursion, so lfilter runs it."""
    h0 = omega / max(1e-12, 1.0 - alpha - beta)
    rest, _ = lfilter([1.0], [1.0, -beta], omega + alpha * x2, zi=[beta * h0])
    return np.concatenate([[h0], rest])


def garch_fit(r: np.ndarray) -> tuple[float, float, float]:
    """Maximum likelihood GARCH(1,1) with zero mean, on returns in percent for stable numbers.
    Constraints by transform: omega > 0, alpha >= 0, beta >= 0, alpha + beta < 1."""
    x = r[np.isfinite(r)] * 100.0
    r2 = x * x
    var = float(r2.mean())

    def unpack(p):
        persist = 1.0 / (1.0 + math.exp(-p[1]))
        share = 1.0 / (1.0 + math.exp(-p[2]))
        return math.exp(p[0]), persist * share, persist * (1.0 - share)

    def nll(p):
        w, a, b = unpack(p)
        h = _garch_filter(r2[:-1], w, a, b)
        h = np.maximum(h, 1e-10)
        return 0.5 * float(np.sum(np.log(h) + r2 / h))

    start = np.array([math.log(var * 0.02), math.log(0.98 / 0.02), math.log(0.08 / 0.90)])
    res = minimize(nll, start, method="Nelder-Mead", options={"xatol": 1e-6, "fatol": 1e-6, "maxiter": 4000})
    w, a, b = unpack(res.x)
    return w / 1e4, a, b


def garch(r: np.ndarray, cfg: VolatilityConfig) -> tuple[np.ndarray, list[dict]]:
    out = np.full(r.size, np.nan)
    r2 = np.nan_to_num(r * r)
    fits = []
    starts = list(range(cfg.min_fit_days, r.size, cfg.refit_days))
    for k, s in enumerate(starts):
        window = r[max(1, s - cfg.fit_days + 1): s + 1]
        w, a, b = garch_fit(window)
        fits.append({"fit_date_index": s, "omega": w, "alpha": a, "beta": b, "persistence": a + b})
        h = _garch_filter(r2[1:], w, a, b)  # h[j] is the variance of r[j + 1] given data to day j
        end = starts[k + 1] if k + 1 < len(starts) else r.size
        out[s:end] = h[s:end]
    return out, fits


def daily_range_variance(parts: dict, r: np.ndarray) -> np.ndarray:
    """Overnight gap squared plus Garman-Klass. Falls back to the squared return on a day with no valid range."""
    gk = 0.5 * parts["hl"] ** 2 - (2 * LN2 - 1) * parts["oc"] ** 2
    v = parts["overnight"] ** 2 + gk
    return np.where(np.isfinite(v), v, r * r)


def har(rv: np.ndarray, cfg: VolatilityConfig) -> tuple[np.ndarray, list[dict]]:
    """OLS of rv[i + 1] on rv[i], the 5-day and the 22-day means of rv ending at i."""
    out = np.full(rv.size, np.nan)
    x = np.column_stack([rv, _rolling_mean(rv, 5), _rolling_mean(rv, 22)])
    fits = []
    starts = list(range(cfg.min_fit_days, rv.size, cfg.refit_days))
    for k, s in enumerate(starts):
        idx = np.arange(max(0, s - cfg.fit_days), s)  # target rv[i + 1] with i + 1 <= s
        X, y = x[idx], rv[idx + 1]
        ok = np.isfinite(X).all(axis=1) & np.isfinite(y)
        if ok.sum() < 50:
            continue
        A = np.column_stack([np.ones(ok.sum()), X[ok]])
        coef, *_ = np.linalg.lstsq(A, y[ok], rcond=None)
        floor = 0.05 * float(np.mean(y[ok]))
        fits.append({"fit_date_index": s, "coef": [float(c) for c in coef]})
        end = starts[k + 1] if k + 1 < len(starts) else rv.size
        f = coef[0] + x[s:end] @ coef[1:]
        out[s:end] = np.maximum(f, floor)
    return out, fits


def range_estimators(parts: dict, n: int) -> dict:
    park = _rolling_mean(parts["hl"] ** 2 / (4 * LN2), n)
    gk = _rolling_mean(0.5 * parts["hl"] ** 2 - (2 * LN2 - 1) * parts["oc"] ** 2, n)
    rs = _rolling_mean(parts["rs"], n)
    k = 0.34 / (1.34 + (n + 1) / (n - 1))
    def var(x):
        m, m2 = _rolling_mean(x, n), _rolling_mean(x * x, n)
        return (m2 - m * m) * n / (n - 1)
    yz = var(parts["overnight"]) + k * var(parts["oc"]) + (1 - k) * rs
    return {"parkinson": park, "garman_klass": gk, "rogers_satchell": rs, "yang_zhang": yz}


def forecasts(o: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray, cfg: VolatilityConfig) -> dict:
    """Every estimator's one-day-ahead variance forecast, aligned with the input days."""
    o, h, l, c = (np.asarray(a, dtype=float) for a in (o, h, l, c))
    if not np.all(np.isfinite(c)) or np.any(c <= 0):
        raise ValueError("closes must be positive and complete")
    r = log_returns(c)
    parts = range_parts(o, h, l, c)
    out = {"baseline": baseline(r, cfg.window_days), "ewma": ewma(r, cfg.ewma_lambda, cfg.window_days)}
    out["garch"], gfits = garch(r, cfg)
    out["har"], hfits = har(daily_range_variance(parts, r), cfg)
    out.update(range_estimators(parts, cfg.window_days))
    for f in out.values():
        f[~np.isfinite(f) | (f <= 0)] = np.nan
    return {"r": r, "f": out, "garch_fits": gfits, "har_fits": hfits, "valid_ranges": int(parts["valid"].sum())}


def _hac_mean(d: np.ndarray, lag: int) -> tuple[float, float]:
    """Mean and its Newey-West standard error."""
    n = d.size
    e = d - d.mean()
    s = float(e @ e) / n
    for j in range(1, min(lag, n - 1) + 1):
        s += 2 * (1 - j / (lag + 1)) * float(e[j:] @ e[:-j]) / n
    return float(d.mean()), math.sqrt(max(s, 0.0) / n)


def compare(fc: dict, cfg: VolatilityConfig, days_per_year: int, hac_lag: int) -> dict:
    """Score each forecast f[i] against r[i + 1]^2 and test it against the baseline."""
    r = fc["r"]
    target = np.concatenate([r[1:] ** 2, [np.nan]])  # target[i] = r[i + 1]^2
    base = fc["f"]["baseline"]
    rows = []
    for name in ESTIMATORS:
        f = fc["f"][name]
        ok = np.isfinite(f) & np.isfinite(base) & np.isfinite(target)
        n = int(ok.sum())
        last = f[np.isfinite(f)]
        row = {"estimator": name, "label": LABELS[name], "covers": COVERS[name], "days": n,
               "forecast_annual": math.sqrt(last[-1] * days_per_year) if last.size else None}
        if n < cfg.min_eval_days:
            row.update({"status": NOT_AVAILABLE, "reason": f"{n} days with a forecast to score. The comparison needs {cfg.min_eval_days}"})
            rows.append(row)
            continue
        y, fe, fb = target[ok], f[ok], base[ok]
        q_e, q_b = np.log(fe) + y / fe, np.log(fb) + y / fb
        m_e, m_b = (y - fe) ** 2, (y - fb) ** 2
        mean_d, se = _hac_mean(q_e - q_b, hac_lag)
        t = mean_d / se if se > 0 else 0.0
        p = 2 * (1 - norm.cdf(abs(t)))
        realized = math.sqrt(float(y.mean()) * days_per_year)
        row.update({"status": "OK", "qlike": float(q_e.mean()), "qlike_vs_baseline": mean_d,
                    "dm_t": t if name != "baseline" else None, "p_value": p if name != "baseline" else None,
                    "mse_ratio": float(m_e.mean() / m_b.mean()) if m_b.mean() > 0 else None,
                    "average_forecast_annual": math.sqrt(float(fe.mean()) * days_per_year),
                    "realized_annual": realized,
                    "verdict": "Baseline" if name == "baseline" else
                               ("Beats the baseline" if t < 0 and p < cfg.test_level else
                                "Worse than the baseline" if t > 0 and p < cfg.test_level else "No clear difference")})
        rows.append(row)
    scored = [x for x in rows if x["status"] == "OK"]
    return {"status": "OK" if len(scored) > 1 else NOT_AVAILABLE, "rows": rows,
            "loss": "QLIKE, ln(forecast) + next squared return / forecast. Lower is better",
            "test": f"Diebold-Mariano against the baseline, Newey-West errors, two-sided level {cfg.test_level}",
            **({} if len(scored) > 1 else {"reason": "Too few days to score the forecasts"})}


def target_weights(f: np.ndarray, cfg: VolatilityConfig, days_per_year: int) -> np.ndarray:
    """Weight held from the close of day i to the close of day i + 1. A missing forecast keeps the
    previous weight, and the weight moves only when the target leaves the rebalance band."""
    t = cfg.targeting
    w = np.full(f.size, np.nan)
    cur = np.nan
    for i, v in enumerate(f):
        if np.isfinite(v) and v > 0:
            goal = min(t.target_annual / math.sqrt(v * days_per_year), t.max_leverage)
            if not np.isfinite(cur) or abs(goal - cur) > t.rebalance_band:
                cur = goal
        w[i] = cur
    return w


def managed_returns(simple: np.ndarray, w: np.ndarray, cfg: VolatilityConfig, half_spread: float,
                    days_per_year: int) -> dict:
    """Return on day i + 1 from the weight set at the close of day i, after trading and financing
    costs. Cash earns zero, the same basis as the other ratios."""
    t = cfg.targeting
    held = w[:-1]
    nxt = simple[1:]
    trade = np.abs(np.diff(np.concatenate([[0.0], np.nan_to_num(held)])))
    cost = trade * half_spread
    finance = np.clip(held - 1.0, 0.0, None) * t.financing_rate_annual / days_per_year
    return {"returns": held * nxt - cost - finance, "turnover": trade, "cost": cost, "weights": held}


def targeting_study(close: np.ndarray, fc: dict, cfg: VolatilityConfig, analytics_cfg, half_spread: float,
                    days_per_year: int, report) -> dict:
    """Buy and hold against the same asset held at a volatility target with each estimator. Every
    row uses the same days, from the first day all usable estimators have a forecast. An estimator
    that starts too late to leave `min_eval_days` is left out and says why."""
    c = np.asarray(close, dtype=float)
    simple = np.concatenate([[np.nan], c[1:] / c[:-1] - 1.0])
    weights = {k: target_weights(fc["f"][k], cfg, days_per_year) for k in ESTIMATORS}
    last = c.size - 1 - cfg.min_eval_days
    starts = {k: int(np.argmax(np.isfinite(w))) for k, w in weights.items() if np.isfinite(w).any()}
    usable = [k for k in ESTIMATORS if k in starts and starts[k] <= last]
    if "baseline" not in usable:
        days = max(c.size - 1 - starts.get("baseline", c.size), 0)
        return {"status": NOT_AVAILABLE, "days": days,
                "reason": f"{days} days with a forecast. The study needs {cfg.min_eval_days}"}
    first = max(starts[k] for k in usable)
    days = c.size - 1 - first
    rows = []

    def summarize(name, label, ret, turnover, cost, held):
        rep = report(ret, analytics_cfg, days_per_year)
        rows.append({"strategy": name, "label": label, "status": "OK", "cagr": rep.get("cagr"),
                     "volatility_annual": rep.get("volatility_annual"), "sharpe_annual": rep.get("sharpe_annual"),
                     "max_drawdown": rep.get("max_drawdown"),
                     "expected_shortfall": (rep.get("tail") or {}).get("expected_shortfall"),
                     "average_weight": float(np.mean(held)),
                     "turnover_annual": float(np.sum(turnover)) * days_per_year / len(ret),
                     "cost_annual": float(np.sum(cost)) * days_per_year / len(ret)})

    bh = simple[first + 1:]
    summarize("buy_and_hold", "Buy and hold", bh, np.zeros(bh.size), np.zeros(bh.size), np.ones(bh.size))
    for k in ESTIMATORS:
        if k not in usable:
            rows.append({"strategy": k, "label": LABELS[k], "status": NOT_AVAILABLE,
                         "reason": "Too few days with a forecast from this estimator"})
            continue
        m = managed_returns(simple[first:], weights[k][first:], cfg, half_spread, days_per_year)
        summarize(k, LABELS[k], m["returns"], m["turnover"], m["cost"], m["weights"])
    tested = sum(1 for r in rows if r["status"] == "OK") - 1
    return {"status": "OK", "days": days, "rows": rows, "target_annual": cfg.targeting.target_annual,
            "max_leverage": cfg.targeting.max_leverage,
            "note": (f"{tested} ways of sizing tested on the same history, so the best row is likely flattered. "
                     "Cash earns zero. Research only, no order or limit reads this")}


def study(o: Sequence[float], h: Sequence[float], l: Sequence[float], c: Sequence[float], dates: Sequence,
          cfg, half_spread: float, days_per_year: int, report) -> dict:
    """Forecast comparison and targeting study for one asset. `cfg` is the AnalyticsConfig."""
    v = cfg.volatility
    need = v.min_fit_days + v.min_eval_days + 2
    if len(c) < need:
        return {"status": NOT_AVAILABLE, "days": len(c),
                "reason": f"{len(c)} daily closes recorded. The comparison needs {need}"}
    fc = forecasts(np.asarray(o, float), np.asarray(h, float), np.asarray(l, float), np.asarray(c, float), v)
    g = fc["garch_fits"][-1] if fc["garch_fits"] else None
    return {"status": "OK", "first": str(dates[0]), "last": str(dates[-1]), "days": len(c),
            "days_with_valid_range": fc["valid_ranges"],
            "comparison": compare(fc, v, days_per_year, cfg.hac_lag_days),
            "targeting": targeting_study(np.asarray(c, float), fc, v, cfg, half_spread, days_per_year, report),
            "garch_latest": None if g is None else {k: g[k] for k in ("alpha", "beta", "persistence")},
            "basis": "Daily bars adjusted for splits and dividends. Forecasts use data up to each day only"}

"""Market regimes: hidden Markov model fit, forward filter without lookahead, and the study."""
import math
import re
from pathlib import Path

import numpy as np
import pytest

from candleisgreen.analytics import regimes as R

PPY = 252


def regime_path(n, seed=7, stay=(0.99, 0.97), sig=(0.006, 0.02), mu=(0.0006, -0.001)):
    rng = np.random.default_rng(seed)
    A = np.array([[stay[0], 1 - stay[0]], [1 - stay[1], stay[1]]])
    s, r, states = 0, np.zeros(n), np.zeros(n, dtype=int)
    for i in range(n):
        s = rng.choice(2, p=A[s])
        states[i] = s
        r[i] = mu[s] + sig[s] * rng.standard_normal()
    return r, states


def small(cfg, **kw):
    rc = cfg.analytics.regimes.model_copy(update={"fit_days": 600, "min_fit_days": 400, "refit_days": 100,
                                                  "min_eval_days": 200, **kw})
    return cfg.analytics.model_copy(update={"regimes": rc})


def test_fit_recovers_two_known_states():
    r, _ = regime_path(3000)
    f = R.fit(r, 2, 200, 1e-6)
    assert np.sqrt(f["var"]) == pytest.approx([0.006, 0.02], rel=0.12)
    assert np.diag(f["A"]) == pytest.approx([0.99, 0.97], abs=0.015)
    assert f["var"][0] < f["var"][1]  # state 0 is always the calmest
    assert np.allclose(f["A"].sum(axis=1), 1.0)


def test_forward_filter_matches_enumerating_every_path():
    rng = np.random.default_rng(1)
    r = rng.normal(0, 0.01, 6)
    pi, A = np.array([0.6, 0.4]), np.array([[0.9, 0.1], [0.2, 0.8]])
    mu, var = np.array([0.0, 0.0]), np.array([0.005 ** 2, 0.02 ** 2])
    alpha, ll = R.forward(r, pi, A, mu, var)
    dens = R._densities(r, mu, var)
    from itertools import product
    for t in range(len(r)):
        joint = np.zeros(2)
        for path in product([0, 1], repeat=t + 1):
            p = pi[path[0]] * dens[0, path[0]]
            for i in range(1, t + 1):
                p *= A[path[i - 1], path[i]] * dens[i, path[i]]
            joint[path[-1]] += p
        assert alpha[t] == pytest.approx(joint / joint.sum())
    total = sum(np.prod([pi[p[0]] * dens[0, p[0]]] + [A[p[i - 1], p[i]] * dens[i, p[i]] for i in range(1, 6)])
                for p in product([0, 1], repeat=6))
    assert ll == pytest.approx(math.log(total))


def test_no_probability_uses_a_later_day(cfg):
    rc = small(cfg).regimes
    r, _ = regime_path(900, seed=3)
    r = np.concatenate([[np.nan], r])
    base = R.filtered(r, rc)
    k = 650
    moved = r.copy()
    moved[k + 1:] *= 3.0  # a storm after day k
    after = R.filtered(moved, rc)
    known = np.isfinite(base["prob"][: k + 1, 0])
    assert np.allclose(base["prob"][: k + 1][known], after["prob"][: k + 1][known])
    assert np.allclose(base["pred"][: k + 1][known], after["pred"][: k + 1][known])
    assert not np.allclose(base["prob"][k + 2:], after["prob"][k + 2:])


def test_probabilities_are_valid_and_start_after_the_first_fit(cfg):
    rc = small(cfg).regimes
    r, _ = regime_path(900, seed=4)
    out = R.filtered(np.concatenate([[np.nan], r]), rc)
    p = out["prob"]
    assert np.all(np.isnan(p[: rc.min_fit_days]))
    ok = p[rc.min_fit_days:]
    assert np.all((ok >= 0) & (ok <= 1)) and np.allclose(ok.sum(axis=1), 1.0)
    assert np.allclose(out["pred"][rc.min_fit_days:].sum(axis=1), 1.0)


def test_study_on_regime_data(cfg):
    r, states = regime_path(1500, seed=5)
    close = 100 * np.exp(np.cumsum(np.concatenate([[0.0], r])))
    out = R.study(close, list(range(close.size)), small(cfg), PPY)
    assert out["status"] == "OK"
    calm, turb = out["states"]
    assert calm["name"] == "Calm" and turb["name"] == "Turbulent"
    assert calm["volatility_annual"] < turb["volatility_annual"]
    oos = out["out_of_sample"]
    assert oos["after_turbulent"]["volatility_annual"] > 1.5 * oos["after_calm"]["volatility_annual"]
    assert oos["variance_forecast"]["verdict"] == "Beats the baseline"
    assert 0 <= out["now"]["turbulent_probability"] <= 1 and out["history"]
    # The labels follow the true hidden states most of the time, out of sample.
    probs = np.array([h["turbulent_probability"] for h in out["history"]])
    truth = states[-probs.size:]
    assert np.mean((probs > 0.5) == (truth == 1)) > 0.85


def test_study_result_serializes_to_json(cfg):
    import json

    from fastapi.encoders import jsonable_encoder
    r, _ = regime_path(1500, seed=5)
    close = 100 * np.exp(np.cumsum(np.concatenate([[0.0], r])))
    out = R.study(close, [f"d{i}" for i in range(close.size)], small(cfg), PPY)
    back = json.loads(json.dumps(jsonable_encoder(out)))
    assert back["status"] == "OK" and back["states"][1]["name"] == "Turbulent"


def test_returns_without_regimes_are_reported_as_such(cfg):
    rng = np.random.default_rng(11)
    close = 100 * np.exp(np.cumsum(np.concatenate([[0.0], rng.normal(0.0003, 0.01, 1500)])))
    out = R.study(close, list(range(close.size)), small(cfg), PPY)
    assert out["status"] == "NOT AVAILABLE" and "do not split into distinct states" in out["reason"]


def test_a_near_permanent_state_has_no_typical_length(cfg):
    r, _ = regime_path(1500, seed=5, stay=(0.9999, 0.97))
    close = 100 * np.exp(np.cumsum(np.concatenate([[0.0], r])))
    out = R.study(close, list(range(close.size)), small(cfg), PPY)
    if out["status"] == "OK":
        assert all(s["expected_days"] is None or s["expected_days"] < 600 for s in out["states"])


def test_study_needs_enough_history(cfg):
    out = R.study(100 * np.exp(np.cumsum(np.full(300, 0.001))), list(range(300)), cfg.analytics, PPY)
    assert out["status"] == "NOT AVAILABLE" and "needs" in out["reason"]


def test_bad_closes_are_refused(cfg):
    c = np.full(800, 100.0)
    c[10] = np.nan
    with pytest.raises(ValueError):
        R.study(c, list(range(800)), small(cfg), PPY)


def test_no_model_or_order_module_reads_regimes():
    root = Path(R.__file__).resolve().parents[1]
    pattern = re.compile(r"^\s*from \S*analytics(\.regimes import| import .*\bregimes\b)", re.M)
    users = sorted(str(p.relative_to(root)) for p in root.rglob("*.py")
                   if str(p.relative_to(root)) != "analytics/regimes.py" and pattern.search(p.read_text()))
    assert users == ["api/app.py"]

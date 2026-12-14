"""The two continuous strategies, as pure rules: given prices and holdings, which order to propose now.

Neither has an evidence tier in this system yet. Each follows one published result, named here, and
trades in the simulator only until its own record earns a tier.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from ..core.config import CryptoTrendConfig, FxTrendConfig, MomentumConfig
from . import CRYPTO_TREND, FX_TREND, MOMENTUM
from .sessions import UsDay

MOMENTUM_SOURCE = "Gao, Han, Li and Zhou (2018), Market intraday momentum, Journal of Financial Economics 129(2)"
CRYPTO_SOURCE = "Liu and Tsyvinski (2021), Risks and Returns of Cryptocurrency, Review of Financial Studies 34(6)"
FX_SOURCE = "Moskowitz, Ooi and Pedersen (2012), Time series momentum, Journal of Financial Economics 104(2)"


@dataclass(frozen=True)
class Want:
    model_id: str
    symbol: str
    side: str            # buy, sell, sell_short or buy_to_cover
    quantity: float
    signal: Optional[float]
    kind: str            # entry, exit or rebalance
    key: str             # unique per decision, so a rerun of the same tick proposes nothing new
    reason: str


@dataclass(frozen=True)
class Skip:
    model_id: str
    symbol: str
    reason: str


def momentum_times(day: UsDay, cfg: MomentumConfig) -> tuple[datetime, datetime, datetime]:
    """Signal end, entry and exit times for one session. Measured from the real close, so early closes work."""
    return (day.open + timedelta(minutes=cfg.signal_minutes_after_open),
            day.close - timedelta(minutes=cfg.entry_minutes_before_close),
            day.close - timedelta(minutes=cfg.exit_minutes_before_close))


def momentum_signal(prev_close: Optional[float], price_at_signal: Optional[float]) -> Optional[float]:
    """Return from the previous close to the signal time. None when either price is missing."""
    if not prev_close or not price_at_signal or prev_close <= 0:
        return None
    return price_at_signal / prev_close - 1.0


def momentum_exit(day: UsDay, now: datetime, cfg: MomentumConfig, held: float, held_since_today: bool) -> Optional[Want]:
    """Close the position at the exit time, or at once when it was carried from an earlier session."""
    if abs(held) < 1e-9:
        return None
    _, _, exit_at = momentum_times(day, cfg)
    if held_since_today and now < exit_at:
        return None
    side = "sell" if held > 0 else "buy_to_cover"
    why = "exit before the close" if held_since_today else "position carried from an earlier session, closed at the first chance"
    return Want(MOMENTUM, cfg.symbol, side, abs(held), None, "exit", f"{MOMENTUM}:{day.day}:exit:{now:%H%M}", why)


def momentum_entry(day: UsDay, now: datetime, cfg: MomentumConfig, signal: Optional[float], equity: float, ask: Optional[float],
                   entered_today: bool, pdt_blocked: Optional[str]) -> Want | Skip | None:
    _, entry_at, exit_at = momentum_times(day, cfg)
    if entered_today or not (entry_at <= now < exit_at):
        return None
    if pdt_blocked:
        return Skip(MOMENTUM, cfg.symbol, pdt_blocked)
    if signal is None:
        return Skip(MOMENTUM, cfg.symbol, "the previous close or the price 30 minutes after the open is not available")
    if signal < 0 and not cfg.allow_short:
        return Skip(MOMENTUM, cfg.symbol, f"first half hour {signal:+.2%}. Short entries are off, so no trade today")
    if signal == 0:
        return Skip(MOMENTUM, cfg.symbol, "first half hour flat, no trade today")
    if not ask or ask <= 0 or equity <= 0:
        return Skip(MOMENTUM, cfg.symbol, "no execution quote or no account value")
    qty = math.floor(cfg.target_weight * equity / ask)
    if qty < 1:
        return Skip(MOMENTUM, cfg.symbol, "the target is less than one share")
    side = "buy" if signal > 0 else "sell_short"
    return Want(MOMENTUM, cfg.symbol, side, float(qty), signal, "entry", f"{MOMENTUM}:{day.day}:entry",
                f"first half hour {signal:+.2%}, so {'long' if signal > 0 else 'short'} for the last half hour")


def crypto_rebalance(symbol: str, now: datetime, cfg: CryptoTrendConfig, mid: Optional[float], past_close: Optional[float],
                     holding: float, account_value: Optional[float]) -> Want | Skip | None:
    """Hold `target_weight` of the practice account while the past week's return is positive, nothing otherwise.
    Crypto is never sold short."""
    if not mid or not past_close or account_value is None or account_value <= 0:
        return Skip(CRYPTO_TREND, symbol, "no fresh price, no past close or no account value")
    signal = mid / past_close - 1.0
    if abs(signal) <= cfg.signal_band:
        return None                                       # too close to last week's price to change course (D-198)
    target = cfg.target_weight * account_value if signal > 0 else 0.0
    current = holding * mid
    delta = target - current
    if abs(delta) < cfg.rebalance_band * cfg.target_weight * account_value:
        return None
    side = "buy" if delta > 0 else "sell"
    qty = abs(delta) / mid if side == "buy" else min(holding, abs(delta) / mid)
    if target == 0:
        qty = holding                                                      # close the whole holding
    why = (f"past {cfg.lookback_days} days {signal:+.2%}, "
           + ("hold the target" if signal > 0 else "hold nothing") + f": {current:,.0f} USD now, {target:,.0f} USD target")
    return Want(CRYPTO_TREND, symbol, side, qty, signal, "rebalance", f"{CRYPTO_TREND}:{symbol}:{now:%Y%m%dT%H%M}", why)


def fx_rebalance(instrument: str, now: datetime, cfg: FxTrendConfig, mid: Optional[float], past_close: Optional[float],
                 units: float, account_value: Optional[float], usd_per_unit: Optional[float]) -> tuple[Want | Skip | None, str]:
    """Hold `target_weight` of the forex practice account in a pair, long after a rising past year and short after a
    falling one (or nothing, if shorts are off). Returns the decision and a plain reason, also when nothing trades.
    `usd_per_unit` is the US dollar value of one unit of the pair's first currency."""
    if not mid or not past_close or not usd_per_unit or account_value is None or account_value <= 0:
        why = "no fresh price, no close from a year ago or no account value"
        return Skip(FX_TREND, instrument, why), why
    signal = mid / past_close - 1.0
    held_usd = units * usd_per_unit
    if abs(signal) <= cfg.signal_band:
        return None, (f"past {cfg.lookback_days} days {signal:+.2%}, within {cfg.signal_band:.2%} of a year ago, "
                      f"so keep what is held: {held_usd:+,.0f} USD. No trade")
    direction = 1 if signal > 0 else (-1 if signal < 0 and cfg.allow_short else 0)
    target_usd = direction * cfg.target_weight * account_value
    target_units = round(target_usd / usd_per_unit)
    delta = target_units - units
    hold = {1: "hold it long", -1: "hold it short", 0: "hold nothing"}[direction]
    why = (f"past {cfg.lookback_days} days {signal:+.2%}, {hold}: {held_usd:+,.0f} USD now, {target_usd:+,.0f} USD target")
    if direction == 0 and units:
        delta = -units
    elif abs(delta) * usd_per_unit < cfg.rebalance_band * cfg.target_weight * account_value:
        return None, why + (". Already there, no trade" if abs(delta) * usd_per_unit < 1 else ". Close enough to the target, no trade")
    if delta == 0:
        return None, why + ". Already there, no trade"
    side = "buy" if delta > 0 else "sell"
    return Want(FX_TREND, instrument, side, float(abs(delta)), signal, "rebalance", f"{FX_TREND}:{instrument}:{now:%Y%m%dT%H%M}", why), why

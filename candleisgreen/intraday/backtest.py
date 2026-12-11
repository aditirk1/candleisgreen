"""History test of the intraday momentum rule on free consolidated minute bars, after costs.

For each session: the signal is the return from the previous close to `signal_minutes_after_open`;
the trade enters at the close of the minute bar before the entry time and leaves at the close of the
bar before the exit time. Long only unless `allow_short`. Each trade pays
`backtest_cost_bps_round_trip`.

This is research only. Bar closes are not quotes, so fills here are better than limit orders would get.
SPY has no survivorship problem. The result never passes an evidence gate on its own.
"""
from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import mean, stdev
from typing import Optional

from ..calendars import is_trading_day
from ..core.config import AppConfig
from ..core.timeutil import ensure_utc
from .data import _paged, bar_time
from .sessions import us_day
from .strategies import MOMENTUM_SOURCE, momentum_signal, momentum_times


def _price_before(bars: list[dict], when: datetime) -> Optional[float]:
    """Close of the last bar that ends at or before `when`."""
    best = None
    for b in bars:
        if bar_time(b) + timedelta(minutes=1) <= when:
            best = float(b["c"])
        else:
            break
    return best


def evaluate(days: list[tuple[date, float, list[dict]]], cfg: AppConfig) -> dict:
    """`days` holds (session, previous close, that session's minute bars in time order)."""
    m = cfg.intraday.momentum
    cost = m.backtest_cost_bps_round_trip / 10_000
    trades, by_year = [], {}
    for d, prev, bars in days:
        day = us_day(d, cfg)
        if day is None or not bars:
            continue
        sig_at, entry_at, exit_at = momentum_times(day, m)
        signal = momentum_signal(prev, _price_before(bars, sig_at))
        entry, exit_ = _price_before(bars, entry_at), _price_before(bars, exit_at)
        if signal is None or not entry or not exit_ or signal == 0 or (signal < 0 and not m.allow_short):
            continue
        r = (exit_ / entry - 1) * (1 if signal > 0 else -1) - cost
        trades.append(r)
        by_year.setdefault(d.year, []).append(r)

    def stats(rs: list[float]) -> dict:
        if len(rs) < 2:
            return {"trades": len(rs)}
        mu, sd = mean(rs), stdev(rs)
        return {"trades": len(rs), "mean_bps": mu * 1e4, "t_stat": mu / (sd / math.sqrt(len(rs))) if sd else None,
                "hit_rate": sum(r > 0 for r in rs) / len(rs), "total_pct": (math.prod(1 + r for r in rs) - 1) * 100}
    return {"strategy": "intraday_momentum", "source": MOMENTUM_SOURCE, "symbol": m.symbol, "cost_bps_round_trip": m.backtest_cost_bps_round_trip,
            "allow_short": m.allow_short, "sessions": len(days), **stats(trades),
            "by_year": {str(y): stats(rs) for y, rs in sorted(by_year.items())},
            "label": "Research only. Fills at minute bar closes, not quotes, so better than real limit orders"}


def fetch(transport, cfg: AppConfig, start: date, end: date, now: datetime, progress=lambda s: None) -> list[tuple[date, float, list[dict]]]:
    """Minute and daily bars month by month, all from the free consolidated history."""
    from zoneinfo import ZoneInfo

    from ..core.timeutil import iso_utc, local_to_utc
    sym, zone = cfg.intraday.momentum.symbol, cfg.time.market_timezone
    tz = ZoneInfo(zone)
    latest = ensure_utc(now) - timedelta(minutes=cfg.sources.alpaca.sip_delay_minutes)

    def midnight(d: date) -> datetime:
        return local_to_utc(d, "00:00", zone)
    daily = _paged(transport, cfg, {"symbols": sym, "timeframe": "1Day", "start": (start - timedelta(days=10)).isoformat(),
                                    "end": iso_utc(min(midnight(end + timedelta(days=1)), latest)),
                                    "feed": "sip", "adjustment": "all", "limit": 10000})
    closes = {bar_time(b).astimezone(tz).date(): float(b["c"]) for b in daily}
    out, cur = [], date(start.year, start.month, 1)
    while cur <= end:
        nxt = date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1)
        rows = _paged(transport, cfg, {"symbols": sym, "timeframe": "1Min", "start": iso_utc(midnight(cur)),
                                       "end": iso_utc(min(midnight(nxt), latest)), "feed": "sip", "adjustment": "all", "limit": 10000})
        per_day: dict[date, list[dict]] = {}
        for b in rows:
            per_day.setdefault(bar_time(b).astimezone(tz).date(), []).append(b)
        for d in sorted(per_day):
            if start <= d <= end and is_trading_day(d):
                prev = max((x for x in closes if x < d), default=None)
                if prev is not None:
                    out.append((d, closes[prev], sorted(per_day[d], key=bar_time)))
        progress(f"{cur:%Y-%m}: {len(per_day)} sessions")
        cur = nxt
    return out


def run(workdir: Path, cfg: AppConfig, transport, start: date, end: date, now: datetime, progress=print) -> dict:
    out = evaluate(fetch(transport, cfg, start, end, now, progress), cfg) | {"start": start.isoformat(), "end": end.isoformat(),
                                                                            "run_at": ensure_utc(now).isoformat()}
    path = Path(workdir) / "intraday" / "momentum_backtest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2))
    return out

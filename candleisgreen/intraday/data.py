"""Market data for the intraday strategies, all free.

- Signal prices: consolidated (SIP) minute bars, which the free plan serves 15 minutes late. A bar
  counts as known only once it is older than that delay.
- The previous close: the consolidated daily bar, adjusted for splits and dividends, so an ex-dividend
  morning does not look like a fall.
- Execution quotes: the free IEX real-time feed, through the same quote source as daily execution.
- Crypto: Alpaca's crypto daily bars and live order books, which need no key.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Optional

from ..core.config import AppConfig
from ..core.timeutil import ensure_utc, iso_utc
from ..sources.alpaca import BARS_PATH


def _paged(transport, cfg: AppConfig, params: dict) -> list[dict]:
    out, token = [], None
    while True:
        page = transport.get(cfg.sources.alpaca.data_base_url, BARS_PATH, {**params, "page_token": token})
        for rows in (page.get("bars") or {}).values():
            out.extend(rows)
        token = page.get("next_page_token")
        if not token:
            return out


def bar_time(bar: dict) -> datetime:
    return ensure_utc(datetime.fromisoformat(bar["t"].replace("Z", "+00:00")))


class StockData:
    def __init__(self, transport: Any, cfg: AppConfig):
        self.t, self.cfg = transport, cfg

    def minute_bars(self, symbol: str, start: datetime, end: datetime, now: datetime) -> list[dict]:
        """One-minute consolidated bars starting in [start, end). Only bars already past the free-data delay."""
        known_until = ensure_utc(now) - timedelta(minutes=self.cfg.sources.alpaca.sip_delay_minutes)
        end = min(ensure_utc(end), known_until)
        if end <= ensure_utc(start):
            return []
        rows = _paged(self.t, self.cfg, {"symbols": symbol, "timeframe": "1Min", "start": iso_utc(start), "end": iso_utc(end),
                                         "feed": "sip", "adjustment": "all", "limit": 10000})
        # A bar starting at t closes at t + 1 minute, and only then is its close known.
        return sorted((b for b in rows if bar_time(b) + timedelta(minutes=1) <= end), key=bar_time)

    def daily_close(self, symbol: str, day: date, now: datetime) -> Optional[float]:
        from ..calendars import close_local
        from ..core.timeutil import local_to_utc
        end = local_to_utc(day, close_local(day, self.cfg.sources.recorder.close_time_local), self.cfg.time.market_timezone)
        if end + timedelta(minutes=self.cfg.sources.alpaca.sip_delay_minutes) > ensure_utc(now):
            return None
        rows = _paged(self.t, self.cfg, {"symbols": symbol, "timeframe": "1Day", "start": day.isoformat(), "end": iso_utc(end),
                                         "feed": "sip", "adjustment": "all", "limit": 10})
        return float(rows[-1]["c"]) if rows else None

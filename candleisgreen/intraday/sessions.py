"""US equity sessions in New York time: pre-market, regular, after-hours, closed. Early closes included."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from ..calendars import close_local, is_trading_day
from ..core.config import AppConfig
from ..core.timeutil import ensure_utc, local_to_utc


@dataclass(frozen=True)
class UsDay:
    day: date
    premarket_start: datetime
    open: datetime
    close: datetime
    afterhours_end: datetime

    def phase(self, now: datetime) -> str:
        now = ensure_utc(now)
        if self.premarket_start <= now < self.open:
            return "pre-market"
        if self.open <= now < self.close:
            return "regular"
        if self.close <= now < self.afterhours_end:
            return "after-hours"
        return "closed"


def us_day(day: date, cfg: AppConfig) -> Optional[UsDay]:
    if not is_trading_day(day):
        return None
    tz = cfg.time.market_timezone
    close = local_to_utc(day, close_local(day, cfg.sources.recorder.close_time_local), tz)
    return UsDay(day, local_to_utc(day, cfg.intraday.premarket_start_local, tz), local_to_utc(day, "09:30", tz), close,
                 close + timedelta(minutes=cfg.intraday.afterhours_minutes_after_close))


def local_day(now: datetime, cfg: AppConfig) -> date:
    return ensure_utc(now).astimezone(ZoneInfo(cfg.time.market_timezone)).date()


def us_phase(now: datetime, cfg: AppConfig) -> str:
    d = us_day(local_day(now, cfg), cfg)
    return d.phase(now) if d else "closed"


def previous_session(day: date) -> date:
    d = day - timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _week_minute(spec: str) -> int:
    """'Sun 17:00' as minutes after Monday 00:00."""
    day, hm = spec.split()
    h, m = hm.split(":")
    return _DAYS.index(day) * 1440 + int(h) * 60 + int(m)


def fx_open(now: datetime, cfg: AppConfig) -> bool:
    """Whether the currency market is in its trading week, Sunday evening to Friday evening New York time.
    Holidays inside the week show up as prices OANDA marks not tradeable."""
    f = cfg.intraday.fx_trend
    local = ensure_utc(now).astimezone(ZoneInfo(cfg.assets.forex.alignment_timezone))
    minute = local.weekday() * 1440 + local.hour * 60 + local.minute
    opens, closes = _week_minute(f.week_opens_local), _week_minute(f.week_closes_local)
    return minute >= opens or minute < closes if opens > closes else opens <= minute < closes

"""Corrections of recording errors in the point-in-time store. Each is idempotent and keeps the
wrong rows for audit (see PointInTimeStore.supersede).

fix_early_closes: before 2026-12-01 the recorder stamped every session's bars at 16:00 ET, early
closes included (2026-11-27 closed at 13:00). Each such row gets a corrected copy at the early
close. Its usable-from time is kept as recorded, which is later than the true availability, so
the correction can never let a backtest see a bar earlier than the platform did.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from ..calendars import is_early_close, rules
from ..core.config import AppConfig
from ..core.timeutil import ensure_utc, from_micros, local_to_utc, to_micros
from .pit_store import _COLUMNS, PointInTimeStore, _from_row

MARKET_TZ = "America/New_York"
PRICE_VENDORS = ("alpaca", "alpaca_synthetic")


def fix_early_closes(store: PointInTimeStore, cfg: AppConfig, now: datetime, mic: str = "XNYS") -> dict[str, int]:
    rule = rules()[mic]
    early = rule.get("early_close_local")
    out: dict[str, int] = {}
    if not early:
        return out
    delay = timedelta(minutes=cfg.sources.alpaca.sip_delay_minutes)
    for raw in rule.get("early_closes", []):
        day = raw if not isinstance(raw, str) else datetime.fromisoformat(raw).date()
        if not is_early_close(day, mic) or local_to_utc(day, early, MARKET_TZ) > ensure_utc(now):
            continue
        wrong = local_to_utc(day, cfg.sources.recorder.close_time_local, MARKET_TZ)
        right = local_to_utc(day, early, MARKET_TZ)
        rows = store.connection.execute(
            f"SELECT {', '.join(_COLUMNS)} FROM observations WHERE vendor IN ({', '.join('?' * len(PRICE_VENDORS))}) "
            "AND event_time = ? AND observation_id NOT IN (SELECT observation_id FROM superseded)",
            [*PRICE_VENDORS, to_micros(wrong)]).fetchall()
        n = 0
        for row in rows:
            old = _from_row(row)
            fixed = old.model_copy(update={
                "event_time": right, "published_at": right, "vendor_available_at": right + delay,
                "first_usable_at": max(old.first_usable_at, right + delay)})
            n += store.supersede(row[0], fixed, f"early close: {day} closed at {early} ET, recorded at "
                                 f"{cfg.sources.recorder.close_time_local}", now)
        if n:
            out[day.isoformat()] = n
    return out

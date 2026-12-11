"""US Treasury daily par yield curve rates (home.treasury.gov), one CSV file per year.

Treasury: the rates come from bid prices on the most recently auctioned securities near 3:30 PM and
are usually posted by 6:00 PM Eastern each trading day. A value counts as known from
`sources.treasury.usable_time_local` New York time on its date, which is later than that.

Treasury can change a published value. A changed value is stored as a new vintage, usable only
from the time it was seen, so a past decision never reads a correction it could not have known.
No key. US government data (config/licenses.yaml, us_treasury). Research input only so far: no
model, signal or order reads it.
"""
from __future__ import annotations

import csv
import io
import time as _time
import urllib.request
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from ..core.config import TreasurySourceConfig
from ..core.schemas import CollectionMode, Observation
from ..core.timeutil import ensure_utc

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "treasury"
HOST = "home.treasury.gov"
VENDOR = "us_treasury"
FIELD = "par_yield_pct"
NY = ZoneInfo("America/New_York")

# Column label in the CSV to maturity in months. An unknown label stops the parse, so a format
# change is noticed instead of being stored under the wrong maturity.
MATURITIES = {"1 Mo": 1, "1.5 Month": 1.5, "2 Mo": 2, "3 Mo": 3, "4 Mo": 4, "6 Mo": 6, "1 Yr": 12, "2 Yr": 24,
              "3 Yr": 36, "5 Yr": 60, "7 Yr": 84, "10 Yr": 120, "20 Yr": 240, "30 Yr": 360}


def instrument_id(months: float) -> str:
    return f"rates:UST_PAR_{months:g}M"


def parse(text: str) -> list[tuple[date, dict[float, float]]]:
    """Rows as (date, {months: percent}), oldest first. Empty cells are left out, never filled."""
    reader = csv.reader(io.StringIO(text.lstrip("﻿")))
    header = next(reader, None)
    if not header or header[0].strip() != "Date":
        raise ValueError("not a Treasury yield curve file")
    unknown = [h for h in header[1:] if h.strip() not in MATURITIES]
    if unknown:
        raise ValueError(f"unknown maturity columns: {unknown}")
    cols = [MATURITIES[h.strip()] for h in header[1:]]
    out = []
    for row in reader:
        if not row or not row[0].strip():
            continue
        d = datetime.strptime(row[0].strip(), "%m/%d/%Y").date()
        values = {}
        for m, cell in zip(cols, row[1:]):
            cell = cell.strip()
            if cell and cell.upper() != "N/A":
                values[m] = float(cell)
        out.append((d, values))
    return sorted(out, key=lambda x: x[0])


def _download(url: str, timeout: float = 60) -> bytes:
    if f"//{HOST}/" not in url:
        raise ValueError(f"only {HOST} is allowed for Treasury files")
    req = urllib.request.Request(url, headers={"User-Agent": "CandleIsGreen research client"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def usable_from(d: date, cfg: TreasurySourceConfig) -> datetime:
    hh, mm = (int(x) for x in cfg.usable_time_local.split(":"))
    return datetime.combine(d, time(hh, mm), tzinfo=NY).astimezone(timezone.utc)


def to_observations(rows: list[tuple[date, dict[float, float]]], cfg: TreasurySourceConfig, now: datetime,
                    stored: dict[tuple[str, datetime], tuple[int, Optional[float]]], source: str) -> list[Observation]:
    """New values, and changed values as a new vintage usable from `now`. `stored` maps
    (instrument, event time) to the latest stored (vintage, value)."""
    now = ensure_utc(now)
    out = []
    for d, values in rows:
        event = datetime.combine(d, time(0), tzinfo=timezone.utc)
        published = usable_from(d, cfg)
        for m, v in values.items():
            iid = instrument_id(m)
            prior = stored.get((iid, event))
            if prior is not None and prior[1] is not None and abs(prior[1] - v) < 1e-9:
                continue
            vintage = 0 if prior is None else prior[0] + 1
            known = published if prior is None else max(published, now)
            mode = CollectionMode.BACKFILL if known < now else CollectionMode.LIVE
            out.append(Observation(
                instrument_id=iid, vendor=VENDOR, raw_symbol=f"UST par {m:g} month", exchange="NONE", field=FIELD,
                value=v, event_time=event, published_at=known, vendor_available_at=known,
                ingested_at=min(now, known) if mode is CollectionMode.LIVE else now, first_usable_at=known,
                timezone="America/New_York", currency="USD", adjustment_method="none", vintage=vintage,
                missing_flag=False, license=cfg.license, collection_mode=mode, source_ref=source))
    return out


def years_to_fetch(last_stored: Optional[date], now: datetime, cfg: TreasurySourceConfig) -> list[int]:
    """Every year from the configured start on the first run. Later runs fetch the current year,
    and the previous one in January so the last days of December are complete."""
    year = ensure_utc(now).astimezone(NY).year
    if last_stored is None:
        return list(range(cfg.history_start_year, year + 1))
    first = min(last_stored.year, year - 1 if ensure_utc(now).astimezone(NY).month == 1 else year)
    return list(range(first, year + 1))


def fetch_year(year: int, cfg: TreasurySourceConfig, fake: bool,
               get: Callable[[str], bytes] = _download) -> tuple[list, str]:
    if fake:
        path = FIXTURES / f"daily_treasury_yield_curve_{year}.csv"
        if not path.exists():
            return [], f"fixture {path.name} absent"
        return parse(path.read_text(encoding="utf-8")), f"recorded file {path.name}"
    url = cfg.csv_url.format(year=year)
    return parse(get(url).decode("utf-8")), f"Treasury daily par yield curve CSV {year}"


def stored_latest(store) -> tuple[dict, Optional[date]]:
    """Latest stored (vintage, value) per instrument and date, and the last stored date."""
    rows = store.connection.execute(
        "SELECT instrument_id, event_time, max(vintage) FROM observations WHERE vendor = ? AND field = ? "
        "GROUP BY instrument_id, event_time", [VENDOR, FIELD]).fetchall()
    out, last = {}, None
    for iid in sorted({r[0] for r in rows}):
        for o in store.unsafe_all(iid, FIELD):
            out[(iid, o.event_time)] = (o.vintage, o.value)
            last = o.event_time.date() if last is None or o.event_time.date() > last else last
    return out, last


def refresh(workdir: Path, now: datetime, cfg, fake: bool, get: Callable[[str], bytes] = _download,
            pause: Callable[[float], None] = _time.sleep) -> dict:
    """Read what is stored, download with the database closed, then open it only to write."""
    from ..data.db import open_db

    tc = cfg.sources.treasury
    with open_db(workdir, cfg) as (store, _):
        stored, last = stored_latest(store)
    years = years_to_fetch(last, now, tc)
    batches, failed = [], []
    for i, y in enumerate(years):
        if i and not fake:
            pause(tc.request_pause_seconds)
        try:
            rows, source = fetch_year(y, tc, fake, get)
        except Exception as exc:  # one bad year must not lose the others
            failed.append({"year": y, "reason": f"{type(exc).__name__}: {exc}"})
            continue
        batches.append(to_observations(rows, tc, now, stored, source))
    added = 0
    with open_db(workdir, cfg) as (store, _):
        for obs in batches:
            added += store.add(obs)
    return {"status": "OK" if not failed else "PARTIAL", "years": years, "added": added, "failed": failed,
            "revised": sum(1 for b in batches for o in b if o.vintage > 0), "synthetic": False}

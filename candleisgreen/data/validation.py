"""Source and publication-time checks on stored observations. Each returns a list of problems, empty
when the data passes. Used after ingestion and by the live checks.

SEC company facts
- the usable-from time equals the publication time, which is the EDGAR acceptance time (or 17:30 ET on
  the filing date when acceptance is unknown), and is never before the period end
- it was published no later than it was ingested (nothing can be published after it was fetched)
- the source names an accession number and the EDGAR filing index
- with the issuer's filing list at hand, the usable-from time equals that filing's acceptance time

FRED and ALFRED vintages
- every vintage is usable no earlier than its period date and its realtime start date
- later vintages of one period become usable later, never earlier
- a missing value is flagged as missing
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

from ..core.timeutil import ensure_utc, from_micros, to_micros
from .pit_store import PointInTimeStore

ACCN = re.compile(r"^\d{10}-\d{2}-\d{6} ")


def validate_sec(store: PointInTimeStore, filings_by_cik: Optional[dict[str, dict[str, dict]]] = None) -> list[str]:
    rows = store.connection.execute(
        "SELECT observation_id, raw_symbol, field, event_time, published_at, vendor_available_at, first_usable_at, ingested_at, source_ref "
        "FROM observations WHERE vendor = 'sec'").fetchall()
    problems = []
    for oid, raw, field, ev, pub, avail, usable, ing, ref in rows:
        if not (usable == pub == avail):
            problems.append(f"{oid}: usable-from {from_micros(usable)} differs from publication {from_micros(pub)}")
        if pub < ev:
            problems.append(f"{oid}: published {from_micros(pub)} before its period end {from_micros(ev)}")
        if pub > ing:
            problems.append(f"{oid}: published {from_micros(pub)} after it was ingested {from_micros(ing)}")
        if not ref or not ACCN.match(ref) or "sec.gov/Archives/edgar/data" not in ref:
            problems.append(f"{oid}: source does not name an accession and its EDGAR index ({ref!r})")
            continue
        if filings_by_cik:
            cik = raw.removeprefix("CIK")
            filing = (filings_by_cik.get(cik) or {}).get(ref.split(" ")[0])
            if filing and filing.get("acceptance"):
                acc = ensure_utc(datetime.fromisoformat(filing["acceptance"].replace("Z", "+00:00")))
                if usable != to_micros(max(acc, from_micros(ev))):
                    problems.append(f"{oid}: usable-from {from_micros(usable)} is not the acceptance time {acc}")
    return problems


def validate_macro(store: PointInTimeStore) -> list[str]:
    rows = store.connection.execute(
        "SELECT observation_id, instrument_id, event_time, vintage, first_usable_at, value, missing_flag, source_ref "
        "FROM observations WHERE vendor = 'fred' ORDER BY instrument_id, event_time, vintage").fetchall()
    problems = []
    last: dict[tuple, int] = {}
    for oid, iid, ev, vintage, usable, value, missing, ref in rows:
        if usable < ev:
            problems.append(f"{oid}: usable {from_micros(usable)} before its period {from_micros(ev)}")
        m = re.search(r"realtime (\d{4}-\d{2}-\d{2})", ref or "")
        if not m:
            problems.append(f"{oid}: source does not name its realtime start ({ref!r})")
        elif from_micros(usable).date() < datetime.fromisoformat(m.group(1)).date():
            problems.append(f"{oid}: usable {from_micros(usable)} before its realtime start {m.group(1)}")
        if (value is None) != bool(missing):
            problems.append(f"{oid}: missing flag does not match the value")
        key = (iid, ev)
        if key in last and usable < last[key]:
            problems.append(f"{oid}: vintage {vintage} usable before the vintage before it")
        last[key] = usable
    return problems

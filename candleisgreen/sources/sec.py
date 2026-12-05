"""SEC EDGAR: filing timestamps, XBRL facts and SIC classifications (spec Phase 2, decision Q10).

Every fact becomes an observation whose `first_usable_at` is the filing's acceptance time,
and whose `source_ref` names the filing, so every financial figure traces to an SEC
filing. A value first reported later or restated becomes a new vintage, never an edit.
The User-Agent with contact details comes from an environment variable only.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Optional

import yaml

from ..core.config import AppConfig, SecSourceConfig
from ..core.schemas import CollectionMode, Observation
from ..core.timeutil import ensure_utc, local_to_utc
from ..data.instruments import InstrumentMaster

VENDOR = "sec"
LICENSE = "us_government_public"
MARKET_TZ = "America/New_York"
FF12_PATH = Path(__file__).resolve().parents[2] / "config" / "ff12_sic.yaml"


class MissingUserAgentError(RuntimeError):
    pass


class HttpSecTransport:
    """Throttled to the fair-access limit. Reads the User-Agent from the environment."""

    def __init__(self, cfg: SecSourceConfig):
        self.ua = os.environ.get(cfg.user_agent_env)
        if not self.ua:
            raise MissingUserAgentError(f"set {cfg.user_agent_env} to a name and contact email, as SEC requires")
        self.min_gap = 1.0 / cfg.max_requests_per_second
        self.last = 0.0
        self.lock = threading.Lock()

    def get_bytes(self, url: str) -> bytes:
        with self.lock:
            wait = self.min_gap - (time.monotonic() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.monotonic()
        req = urllib.request.Request(url, headers={"User-Agent": self.ua})
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read()

    def get_json(self, url: str) -> Any:
        return json.loads(self.get_bytes(url).decode("utf-8"))


class FixtureSecTransport:
    """Recorded SEC responses on disk, keyed by URL path. No network."""

    def __init__(self, directory: Path):
        self.dir = Path(directory)

    def get_bytes(self, url: str) -> bytes:
        return (self.dir / url.split("://", 1)[1].replace("/", "__")).read_bytes()

    def get_json(self, url: str) -> Any:
        return json.loads(self.get_bytes(url).decode("utf-8"))


def cik10(cik: str | int) -> str:
    return str(int(cik)).zfill(10)


class SecClient:
    def __init__(self, transport: Any, cfg: SecSourceConfig):
        self.t = transport
        self.cfg = cfg

    def submissions(self, cik: str) -> dict:
        return self.t.get_json(f"{self.cfg.data_base_url}/submissions/CIK{cik10(cik)}.json")

    def companyfacts(self, cik: str) -> dict:
        return self.t.get_json(f"{self.cfg.data_base_url}/api/xbrl/companyfacts/CIK{cik10(cik)}.json")

    def document(self, cik: str, accession: str, filename: str) -> bytes:
        """A filing document from the EDGAR archive, by accession number and file name."""
        return self.t.get_bytes(f"{self.cfg.archives_base_url}/{int(cik)}/{accession.replace('-', '')}/{filename}")

    def tickers(self) -> dict[str, str]:
        raw = self.t.get_json(self.cfg.tickers_url)
        return {row["ticker"]: cik10(row["cik_str"]) for row in raw.values()}


def filing_index(submissions: dict) -> dict[str, dict]:
    """Accession number to form, filing date and acceptance time, from the recent filings list."""
    r = submissions["filings"]["recent"]
    out = {}
    for i, accn in enumerate(r["accessionNumber"]):
        out[accn] = {"form": r["form"][i], "filing_date": r["filingDate"][i],
                     "acceptance": r["acceptanceDateTime"][i] or None, "report_date": r["reportDate"][i] or None,
                     "primary_document": r["primaryDocument"][i] if "primaryDocument" in r else None}
    return out


def filing_url(cfg: SecSourceConfig, cik: str, accn: str) -> str:
    return f"{cfg.archives_base_url}/{int(cik)}/{accn.replace('-', '')}/{accn}-index.htm"


def published_time(row: dict, filing: Optional[dict], cfg: SecSourceConfig) -> datetime:
    """Acceptance time in UTC when known. Otherwise the 17:30 ET cutoff on the filing date."""
    if filing and filing.get("acceptance"):
        return ensure_utc(datetime.fromisoformat(filing["acceptance"].replace("Z", "+00:00")))
    return local_to_utc(date.fromisoformat(row["filed"]), cfg.filed_date_fallback_time_local, MARKET_TZ)


def facts_to_observations(cik: str, instrument_id: str, facts: dict, filings: dict[str, dict], now: datetime,
                          cfg: AppConfig) -> list[Observation]:
    sec = cfg.sources.sec
    out: list[Observation] = []
    for qualified in sec.concepts:
        taxonomy, concept = qualified.split(":", 1)
        node = facts.get("facts", {}).get(taxonomy, {}).get(concept)
        if not node:
            continue
        for unit, rows in node["units"].items():
            groups: dict[tuple, list[dict]] = {}
            for row in rows:
                groups.setdefault((row.get("start"), row["end"]), []).append(row)
            for (start, end), reported in groups.items():
                field = f"{taxonomy}:{concept}:{unit}:{start or 'instant'}"
                event = local_to_utc(date.fromisoformat(end), "00:00", MARKET_TZ)
                ordered = sorted(reported, key=lambda r: published_time(r, filings.get(r["accn"]), sec))
                vintage, last_val = -1, None
                for row in ordered:
                    if row["val"] == last_val:
                        continue  # a repeat of a known value is not new information
                    vintage += 1
                    last_val = row["val"]
                    pub = max(published_time(row, filings.get(row["accn"]), sec), event)
                    out.append(Observation(
                        instrument_id=instrument_id, vendor=VENDOR, raw_symbol=f"CIK{cik10(cik)}", exchange="",
                        field=field, value=float(row["val"]), event_time=event, published_at=pub,
                        vendor_available_at=pub, ingested_at=ensure_utc(now), first_usable_at=pub, timezone=MARKET_TZ,
                        currency="USD" if unit.startswith("USD") else unit, adjustment_method="as_reported",
                        vintage=vintage, missing_flag=False, license=LICENSE, collection_mode=CollectionMode.BACKFILL,
                        source_ref=f"{row['accn']} {row.get('form', '')} {filing_url(sec, cik, row['accn'])}"))
    return out


def load_ff12(path: Path = FF12_PATH) -> tuple[str, list[dict]]:
    raw = yaml.safe_load(path.read_text())
    return raw["mapping_version"], raw["industries"]


def ff12_for(sic: Any, industries: list[dict]) -> tuple[str, str]:
    """Returns (industry code, status). Missing or invalid SIC is UNKNOWN."""
    try:
        code = int(str(sic).strip())
    except (TypeError, ValueError):
        return "UNKNOWN", "unknown"
    if code <= 0 or code > 9999:
        return "UNKNOWN", "unknown"
    hits = [g["code"] for g in industries if any(a <= code <= b for a, b in g["ranges"])]
    if len(hits) > 1:
        return "UNKNOWN", "ambiguous"
    return (hits[0] if hits else "Other"), "known"


def fetch_issuer(client: SecClient, cik: str) -> tuple[dict, dict]:
    """Network only: the issuer's filing list and company facts."""
    return client.submissions(cik), client.companyfacts(cik)


def ingest_issuer(client: SecClient, cik: str, ticker: Optional[str], store, master: InstrumentMaster, now: datetime,
                  cfg: AppConfig) -> dict:
    subs, facts = fetch_issuer(client, cik)
    return write_issuer(cik, ticker, subs, facts, store, master, now, cfg)


def write_issuer(cik: str, ticker: Optional[str], subs: dict, facts: dict, store, master: InstrumentMaster, now: datetime,
                 cfg: AppConfig) -> dict:
    """Database only: facts, name, profile and industry for one issuer."""
    filings = filing_index(subs)
    iid = master.map_issuer(cik10(cik), ticker or (subs.get("tickers") or [None])[0], now)
    added = store.add(facts_to_observations(cik, iid, facts, filings, now, cfg))
    master.add_entity_name(iid, subs.get("name") or "", "sec_submissions", now)
    master.add_profile(iid, {k: subs.get(k) for k in ("name", "sic", "sicDescription", "stateOfIncorporation", "fiscalYearEnd",
                                                     "exchanges", "tickers", "category", "entityType")},
                       f"SEC submissions file for CIK {cik10(cik)}", now)
    version, industries = load_ff12()
    industry, status = ff12_for(subs.get("sic"), industries)
    latest = next(iter(filings), None)
    master.add_classification(iid, cik10(cik), int(subs["sic"]) if str(subs.get("sic", "")).isdigit() else None,
                              industry, status, now, latest, version)
    return {"instrument_id": iid, "observations_added": added, "industry": industry, "filings": len(filings)}


_LOG_DDL = """
CREATE TABLE IF NOT EXISTS sec_ingest_log (
    cik VARCHAR NOT NULL, ticker VARCHAR, ingested_at BIGINT NOT NULL, observations_added INTEGER NOT NULL,
    status VARCHAR NOT NULL, error VARCHAR
)
"""


def ingest_universe(client: "SecClient", db, now: datetime, cfg: AppConfig, limit: Optional[int] = None) -> dict:
    """Company financials for recorded US-listed tickers that SEC maps to a CIK. Issuers never fetched come
    first, then the least recently fetched, at most `limit` per run. One issuer's failure is logged and the
    rest continue. Every stored fact is then checked by data.validation.validate_sec.
    `db()` returns a context manager giving (store, master). It is opened only to read the candidates and
    to write each issuer, never while fetching, so other processes are not locked out for the whole run."""
    from ..core.timeutil import to_micros
    from ..data.validation import validate_sec
    limit = limit or cfg.sources.sec.max_issuers_per_run
    us = set(cfg.markets.us_exchanges)
    ciks = client.tickers()
    with db() as (store, _):
        conn = store.connection
        conn.execute(_LOG_DDL).fetchall()
        symbols = sorted({s for s, e in conn.execute("SELECT DISTINCT symbol, exchange FROM symbol_history").fetchall() if e in us})
        last = dict(conn.execute("SELECT cik, max(ingested_at) FROM sec_ingest_log WHERE status = 'ok' GROUP BY cik").fetchall())
    candidates = [(s, ciks[s]) for s in symbols if s in ciks]
    candidates.sort(key=lambda sc: (last.get(sc[1]) is not None, last.get(sc[1]) or 0, sc[0]))
    done, failed, added = [], [], 0
    filings_by_cik: dict[str, dict] = {}
    for sym, cik in candidates[:limit]:
        try:
            subs, facts = fetch_issuer(client, cik)                      # database closed while fetching
            filings_by_cik[cik10(cik)] = filing_index(subs)
            with db() as (store, master):
                out = write_issuer(cik, sym, subs, facts, store, master, now, cfg)
                store.connection.execute("INSERT INTO sec_ingest_log VALUES (?,?,?,?,?,?)",
                                         [cik10(cik), sym, to_micros(now), out["observations_added"], "ok", None]).fetchall()
            added += out["observations_added"]
            done.append(sym)
        except Exception as exc:  # noqa: BLE001
            with db() as (store, _):
                store.connection.execute("INSERT INTO sec_ingest_log VALUES (?,?,?,?,?,?)",
                                         [cik10(cik), sym, to_micros(now), 0, "failed", f"{type(exc).__name__}: {exc}"[:300]]).fetchall()
            failed.append(f"{sym}: {type(exc).__name__}")
    with db() as (store, _):
        problems = validate_sec(store, filings_by_cik)
    return {"issuers_mapped": len(candidates), "fetched": len(done), "failed": failed[:10], "observations_added": added,
            "validation_problems": len(problems), "examples": problems[:5]}

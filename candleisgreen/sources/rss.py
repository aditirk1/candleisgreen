"""Lawful RSS ingestion (spec Phase 4). Official feeds only, parsed with defusedxml.

Each item keeps a content hash, its publication time, the time the platform first saw it,
and `first_usable_at`, which is never earlier than the time it was first seen. Only a short
summary is stored. Near-duplicate stories are clustered by title similarity.
"""
from __future__ import annotations

import hashlib
import html
import re
import sqlite3
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Iterable, Optional

from defusedxml import ElementTree as SafeET

from ..core.sqlite_shared import connect as sqlite_connect
from ..core.config import AppConfig, FeedConfig
from ..core.ids import make_id
from ..core.timeutil import ensure_utc, from_micros, to_micros

_TICKER = re.compile(r"\((?:NYSE|NASDAQ|Nasdaq|NYSEARCA|NYSE American|AMEX)\s*:\s*([A-Z][A-Z.]{0,5})\)")
_WORD = re.compile(r"[a-z0-9]+")
_TAG = re.compile(r"<[^>]+>")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS news_items (
    item_id TEXT PRIMARY KEY, feed TEXT NOT NULL, title TEXT NOT NULL, link TEXT NOT NULL, summary TEXT NOT NULL,
    content_hash TEXT NOT NULL, published_at INTEGER, first_seen_at INTEGER NOT NULL, first_usable_at INTEGER NOT NULL,
    tickers TEXT NOT NULL, cluster_id TEXT NOT NULL, license TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS news_usable ON news_items(first_usable_at);
"""


@dataclass(frozen=True)
class NewsItem:
    item_id: str
    feed: str
    title: str
    link: str
    summary: str
    content_hash: str
    published_at: Optional[datetime]
    first_seen_at: datetime
    first_usable_at: datetime
    tickers: tuple[str, ...]
    cluster_id: str
    license: str


def _text(node, tag: str) -> str:
    el = node.find(tag)
    return (el.text or "").strip() if el is not None and el.text else ""


def _clean(text: str, limit: int) -> str:
    plain = html.unescape(_TAG.sub(" ", text))
    plain = re.sub(r"\s+", " ", plain).strip()
    return plain[:limit]


_ATOM = "{http://www.w3.org/2005/Atom}"
_FORM = re.compile(r"^(8-K(?:/A)?)\s+-\s+(.+?)\s+\((\d{10})\)\s+\((?:Filer|Subject)\)$")
_ITEM = re.compile(r"Item (\d\.\d\d):\s*([^<]+?)(?=\s*(?:<br|Item \d|$))")


def _atom(root, max_summary: int) -> list[dict]:
    """Atom entries, as SEC EDGAR's current filings feed sends them. An 8-K headline becomes the company and
    what it reported, for example "APPLE INC: Results of Operations and Financial Condition (8-K)"."""
    out = []
    for e in root.iter(f"{_ATOM}entry"):
        title = _clean(_text(e, f"{_ATOM}title"), 300)
        link_el = e.find(f"{_ATOM}link")
        link = link_el.get("href", "") if link_el is not None else ""
        raw = _text(e, f"{_ATOM}summary")
        m = _FORM.match(title)
        if m:
            items = [t.strip() for _, t in _ITEM.findall(html.unescape(raw))]
            title = f"{m.group(2)}: {', '.join(items) if items else 'current report'} ({m.group(1)})"
        upd = _text(e, f"{_ATOM}updated")
        try:
            published = ensure_utc(datetime.fromisoformat(upd)) if upd else None
        except ValueError:
            published = None
        summary = _clean(raw, max_summary)
        out.append({"guid": _text(e, f"{_ATOM}id") or link or title, "title": title, "link": link, "summary": summary,
                    "published_at": published, "tickers": tuple(sorted(set(_TICKER.findall(f"{title} {summary}"))))})
    return out


def parse_feed(xml_bytes: bytes, feed: FeedConfig, seen_at: datetime, max_summary: int) -> list[dict]:
    """RSS 2.0 items or Atom entries. Malformed or hostile XML raises and the feed is skipped."""
    root = SafeET.fromstring(xml_bytes)
    if root.tag == f"{_ATOM}feed":
        return _atom(root, max_summary)
    out = []
    for item in root.iter("item"):
        title = _clean(_text(item, "title"), 300)
        link = _text(item, "link")
        guid = _text(item, "guid") or link or title
        summary = _clean(_text(item, "description"), max_summary)
        pub = _text(item, "pubDate")
        try:
            published = ensure_utc(parsedate_to_datetime(pub)) if pub else None
        except (TypeError, ValueError):
            published = None
        out.append({"guid": guid, "title": title, "link": link, "summary": summary, "published_at": published,
                    "tickers": tuple(sorted(set(_TICKER.findall(f"{title} {summary}"))))})
    return out


def _words(title: str) -> set[str]:
    return {w for w in _WORD.findall(title.lower()) if len(w) > 2}


def similarity(a: str, b: str) -> float:
    wa, wb = _words(a), _words(b)
    return len(wa & wb) / len(wa | wb) if wa and wb else 0.0


_ENTITY = re.compile(r"\b(?:\d[\d,./-]*|[A-Z][A-Za-z&.'-]+)")
_COMMON = {"Federal", "Reserve", "Board", "Bank", "SEC", "The", "Announces", "Issues", "Releases", "Charges", "Minutes",
           "Committee", "Open", "Market", "Securities", "Exchange", "Commission", "Corporation", "Company", "Inc", "LLC"}


def distinguishing(title: str) -> set[str]:
    """Names and numbers that tell two templated headlines apart, such as the bank named or the meeting dates."""
    return {t.rstrip(".,") for t in _ENTITY.findall(title) if t.rstrip(".,") not in _COMMON}


def same_story(a: str, b: str, threshold: float) -> bool:
    """Similar wording is not enough. Templated headlines about different firms or dates stay separate."""
    if similarity(a, b) < threshold:
        return False
    la, lb = set(_WORD.findall(a.lower())), set(_WORD.findall(b.lower()))
    da = {w for t in distinguishing(a) for w in _WORD.findall(t.lower())}
    db = {w for t in distinguishing(b) for w in _WORD.findall(t.lower())}
    return da <= lb and db <= la  # every name and number in one headline appears in the other


class NewsStore:
    def __init__(self, path: str | Path, shared_across_threads: bool = False):
        self.conn = sqlite_connect(path, shared_across_threads)
        self.conn.executescript(_SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def _cluster_for(self, title: str, when: datetime, cfg: AppConfig) -> str:
        lo = to_micros(when - timedelta(hours=cfg.news.cluster_window_hours))
        hi = to_micros(when + timedelta(hours=cfg.news.cluster_window_hours))
        best, best_sim = None, 0.0
        for cid, other in self.conn.execute(
                "SELECT cluster_id, title FROM news_items WHERE first_usable_at BETWEEN ? AND ?", (lo, hi)).fetchall():
            if not same_story(title, other, cfg.news.cluster_similarity):
                continue
            sim = similarity(title, other)
            if sim > best_sim:
                best, best_sim = cid, sim
        return best if best else make_id("story", {"title": title, "at": when})

    def add(self, feed: FeedConfig, items: Iterable[dict], seen_at: datetime, cfg: AppConfig) -> int:
        seen_at = ensure_utc(seen_at)
        added = 0
        for it in items:
            iid = make_id("news", {"feed": feed.name, "guid": it["guid"]})
            if self.conn.execute("SELECT 1 FROM news_items WHERE item_id = ?", (iid,)).fetchone():
                continue
            usable = max(seen_at, it["published_at"] or seen_at)  # never usable before the platform saw it
            digest = hashlib.sha256(f"{it['title']}\n{it['summary']}\n{it['link']}".encode()).hexdigest()
            cluster = self._cluster_for(it["title"], usable, cfg)
            self.conn.execute("INSERT INTO news_items VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                iid, feed.name, it["title"], it["link"], it["summary"], digest,
                to_micros(it["published_at"]) if it["published_at"] else None, to_micros(seen_at), to_micros(usable),
                ",".join(it["tickers"]), cluster, feed.license))
            added += 1
        return added

    def as_of(self, when: datetime, ticker: Optional[str] = None, limit: int = 200,
              since: Optional[datetime] = None) -> list[NewsItem]:
        """Only items usable strictly before `when`. This is the only read path for models and replay."""
        sql = "SELECT * FROM news_items WHERE first_usable_at < ?"
        args: list = [to_micros(ensure_utc(when))]
        if since is not None:
            sql += " AND first_usable_at >= ?"
            args.append(to_micros(ensure_utc(since)))
        if ticker:
            sql += " AND (',' || tickers || ',') LIKE ?"
            args.append(f"%,{ticker},%")
        rows = self.conn.execute(sql + " ORDER BY first_usable_at DESC LIMIT ?", args + [limit]).fetchall()
        return [NewsItem(r[0], r[1], r[2], r[3], r[4], r[5], from_micros(r[6]) if r[6] is not None else None,
                         from_micros(r[7]), from_micros(r[8]), tuple(t for t in r[9].split(",") if t), r[10], r[11])
                for r in rows]

    def clusters(self, when: datetime, since: Optional[datetime] = None) -> list[dict]:
        """Stories known before `when`. `since` keeps stories that happened since then: a story's time is
        its publication time, or the time it was seen when the source gives none. A feed read for the
        first time returns its older items too, and those must not show as new."""
        items = self.as_of(when, since=since, limit=1000)
        groups: dict[str, list[NewsItem]] = {}
        for it in items:
            groups.setdefault(it.cluster_id, []).append(it)
        if since is not None:
            cut = ensure_utc(since)
            groups = {cid: g for cid, g in groups.items() if _story_time(g) >= cut}
        return [{"cluster_id": cid, "story_time": _story_time(g).isoformat(), "headline": g[-1].title, "items": len(g), "feeds": sorted({x.feed for x in g}),
                 "first_usable_at": min(x.first_usable_at for x in g).isoformat(), "tickers": sorted({t for x in g for t in x.tickers}),
                 "links": [x.link for x in g], "summary": max((x.summary for x in g), key=len),
                 "published_at": min((x.published_at for x in g if x.published_at), default=None),
                 "items_detail": [{"feed": x.feed, "title": x.title, "link": x.link, "license": x.license,
                                   "published_at": x.published_at.isoformat() if x.published_at else None,
                                   "first_seen_at": x.first_seen_at.isoformat(),
                                   "first_usable_at": x.first_usable_at.isoformat()} for x in g]}
                for cid, g in groups.items()]


def _story_time(group: list[NewsItem]) -> datetime:
    """When the story happened: the earliest publication time, else the earliest time it was seen."""
    published = [x.published_at for x in group if x.published_at]
    return min(published) if published else min(x.first_seen_at for x in group)


def fetch(feed: FeedConfig, user_agent: str, timeout: float = 30) -> bytes:
    req = urllib.request.Request(feed.url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def ingest(feed: FeedConfig, xml_bytes: bytes, store: NewsStore, seen_at: datetime, cfg: AppConfig) -> int:
    return store.add(feed, parse_feed(xml_bytes, feed, seen_at, cfg.news.max_summary_chars), seen_at, cfg)


GENERIC_AGENT = "CandleIsGreen research"


def refresh(workdir: Path, now: datetime, cfg: AppConfig, fake: bool = False, fetcher=None) -> dict:
    """The scheduled news job: read each configured feed and store new items in news.sqlite.
    SEC feeds need the SEC contact (SEC_USER_AGENT), so they are skipped without it. Other feeds get a
    generic name with no personal detail. One failed feed is reported and the others still run."""
    import os

    if fake:
        return {"ran": False, "status": "NOT AVAILABLE", "reason": "the synthetic market reads the recorded feeds in the demo"}
    fetcher = fetcher or fetch
    sec_agent = os.environ.get(cfg.sources.sec.user_agent_env)
    store = NewsStore(Path(workdir) / "news.sqlite")
    added, skipped, failed = {}, {}, {}
    try:
        for feed in cfg.news.feeds:
            agent = GENERIC_AGENT
            if "sec.gov" in feed.url:
                if not sec_agent:
                    skipped[feed.name] = f"set {cfg.sources.sec.user_agent_env}, as SEC requires"
                    continue
                agent = sec_agent
            try:
                added[feed.name] = ingest(feed, fetcher(feed, agent), store, now, cfg)
            except Exception as exc:  # noqa: BLE001 - one feed must not stop the others
                failed[feed.name] = f"{type(exc).__name__}: {exc}"
    finally:
        store.close()
    out = {"ran": True, "added": added, "skipped": skipped, "failed": failed}
    if not added:
        out.update(status="NOT AVAILABLE", reason=". ".join(f"{k}: {v}" for k, v in {**skipped, **failed}.items()) or "no feeds")
    return out

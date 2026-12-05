"""Alpaca client for daily US equity data and the asset list. Free plan, paper host only.

Response shapes follow Alpaca's published API documentation. They have not yet been
checked against a live response, because no paper keys exist in the build environment.
`AlpacaData` works with any transport: `HttpTransport` for the real API (keys from the
environment only) or `FakeAlpacaTransport` for offline tests and demos.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Optional, Protocol

from ..broker.base import assert_paper_endpoint
from ..core.config import AlpacaSourceConfig
from ..core.timeutil import ensure_utc, iso_utc, local_to_utc

MARKET_TZ = "America/New_York"
ASSETS_PATH = "/v2/assets"
BARS_PATH = "/v2/stocks/bars"
ACTIONS_PATH = "/v1/corporate-actions"
ACTION_TYPES = ("forward_split", "reverse_split", "cash_dividend", "stock_dividend", "name_change", "worthless_removal")


class MissingCredentialsError(RuntimeError):
    pass


class UncertainResponseError(RuntimeError):
    """A write may or may not have reached the broker. Query before any retry."""


class DuplicateClientOrderError(RuntimeError):
    """The broker already has an order with this client order ID."""


class BrokerRejectedError(RuntimeError):
    pass


class TooEarlyError(RuntimeError):
    """The free plan only serves consolidated history that ended at least the SIP delay ago."""


class UrlTooLongError(ValueError):
    """A request would exceed the configured URL length. Raised before anything is sent."""


def build_url(base_url: str, path: str, params: dict[str, Any]) -> str:
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    return f"{base_url}{path}?{query}" if query else f"{base_url}{path}"


def symbol_batches(base_url: str, path: str, params: dict[str, Any], symbols: Iterable[str], max_symbols: int,
                   max_url_length: int, reserve: int) -> list[list[str]]:
    """Split symbols into batches whose full URL, with `reserve` characters kept for a page token,
    fits `max_url_length`. Lengths are measured on the URL-encoded request, so commas and dots count
    as encoded. Order is kept, every symbol lands in exactly one batch, and a symbol that cannot fit
    on its own raises instead of being dropped."""
    limit = max_url_length - reserve
    base = len(build_url(base_url, path, {**params, "symbols": ""}))
    sep = len(urllib.parse.quote_plus(","))
    out: list[list[str]] = []
    cur: list[str] = []
    length = base
    for sym in symbols:
        add = len(urllib.parse.quote_plus(sym))
        if base + add > limit:
            raise UrlTooLongError(f"symbol {sym!r} alone makes the request longer than {limit} characters")
        step = add + (sep if cur else 0)
        if cur and (len(cur) >= max_symbols or length + step > limit):
            out.append(cur)
            cur, length, step = [], base, add
        cur.append(sym)
        length += step
    if cur:
        out.append(cur)
    for b in out:  # the running count must agree with the real encoded URL
        assert len(build_url(base_url, path, {**params, "symbols": ",".join(b)})) <= limit
    return out


def _action_key(kind: str, row: dict) -> str:
    return f"{kind}:{row['id']}" if row.get("id") else f"{kind}:{json.dumps(row, sort_keys=True, default=str)}"


class Transport(Protocol):
    def get(self, base_url: str, path: str, params: dict[str, Any]) -> Any: ...


class HttpTransport:
    """Real HTTP calls. Keys come from APCA_API_KEY_ID and APCA_API_SECRET_KEY only."""

    def __init__(self, cfg: AlpacaSourceConfig):
        self.cfg = cfg
        assert_paper_endpoint(cfg.trading_base_url + "/")
        self.key_id = os.environ.get("APCA_API_KEY_ID")
        self.secret = os.environ.get("APCA_API_SECRET_KEY")
        if not self.key_id or not self.secret:
            raise MissingCredentialsError("set APCA_API_KEY_ID and APCA_API_SECRET_KEY (paper keys) in the environment")
        self.min_gap = 60.0 / cfg.max_requests_per_minute
        self.last = 0.0

    def _pace(self) -> None:
        """Keep requests under the plan's per-minute limit, so long jobs never run into it."""
        wait = self.min_gap - (time.monotonic() - self.last)
        if wait > 0:
            time.sleep(wait)
        self.last = time.monotonic()

    def get(self, base_url: str, path: str, params: dict[str, Any]) -> Any:
        url = build_url(base_url, path, params)
        if len(url) > self.cfg.max_url_length:
            raise UrlTooLongError(f"request URL is {len(url)} characters, over the {self.cfg.max_url_length} limit")
        headers = {"APCA-API-KEY-ID": self.key_id, "APCA-API-SECRET-KEY": self.secret, "Accept": "application/json"}
        delay = 1.0
        for attempt in range(self.cfg.max_retries + 1):
            self._pace()
            request = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=self.cfg.request_timeout_seconds) as response:
                    return json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code in (429, 500, 502, 503, 504) and attempt < self.cfg.max_retries:
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise
            except urllib.error.URLError:
                if attempt < self.cfg.max_retries:
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise
        raise RuntimeError("unreachable")

    def send(self, method: str, base_url: str, path: str, body: Optional[dict] = None) -> Any:
        """A write. Never retried here: an uncertain result must be queried first."""
        assert_paper_endpoint(base_url + "/")
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"APCA-API-KEY-ID": self.key_id, "APCA-API-SECRET-KEY": self.secret,
                   "Accept": "application/json", "Content-Type": "application/json"}
        request = urllib.request.Request(f"{base_url}{path}", data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self.cfg.request_timeout_seconds) as response:
                raw = response.read().decode("utf-8")
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            text = exc.read().decode("utf-8", "replace")
            if exc.code == 422 and "client_order_id" in text:
                raise DuplicateClientOrderError(text) from exc
            if exc.code >= 500:
                raise UncertainResponseError(f"HTTP {exc.code}") from exc
            raise BrokerRejectedError(f"HTTP {exc.code}: {text[:200]}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise UncertainResponseError(type(exc).__name__) from exc


def session_close_utc(day: date, close_hhmm: str) -> datetime:
    return local_to_utc(day, close_hhmm, MARKET_TZ)


class AlpacaData:
    def __init__(self, transport: Transport, cfg: AlpacaSourceConfig, close_hhmm: str = "16:00"):
        self.t = transport
        self.cfg = cfg
        self.close_hhmm = close_hhmm
        self.synthetic = bool(getattr(transport, "synthetic", False))

    def assets(self, status: str) -> list[dict]:
        if status not in ("active", "inactive"):
            raise ValueError("status must be active or inactive")
        return list(self.t.get(self.cfg.trading_base_url, ASSETS_PATH, {"status": status, "asset_class": "us_equity"}))

    def latest_allowed_end(self, now: datetime) -> datetime:
        return ensure_utc(now) - timedelta(minutes=self.cfg.sip_delay_minutes)

    def daily_bars(self, symbols: Iterable[str], start: date, end: date, now: datetime) -> dict[str, list[dict]]:
        """Daily bars, unadjusted, for every symbol between two session dates inclusive."""
        from ..calendars import close_local
        end_ts = session_close_utc(end, close_local(end, self.close_hhmm))
        if self.cfg.bars_feed == "sip" and end_ts > self.latest_allowed_end(now):
            raise TooEarlyError(f"bars for {end} are not free until {self.cfg.sip_delay_minutes} minutes after the close")
        base_params = {
            "timeframe": "1Day", "start": start.isoformat(), "end": iso_utc(end_ts), "feed": self.cfg.bars_feed,
            "adjustment": self.cfg.adjustment, "limit": 10000,
        }
        out: dict[str, list[dict]] = {}
        for batch in symbol_batches(self.cfg.data_base_url, BARS_PATH, base_params, sorted(set(symbols)),
                                    self.cfg.symbols_per_request, self.cfg.max_url_length, self.cfg.page_token_reserve):
            token: Optional[str] = None
            while True:
                page = self.t.get(self.cfg.data_base_url, BARS_PATH, {**base_params, "symbols": ",".join(batch), "page_token": token})
                for symbol, bars in (page.get("bars") or {}).items():
                    out.setdefault(symbol, []).extend(bars)
                token = page.get("next_page_token")
                if not token:
                    break
        return out

    def corporate_actions(self, symbols: Iterable[str], start: date, end: date) -> dict[str, list[dict]]:
        """Corporate actions for every symbol, in URL-bounded batches. Each batch is paged to its end.
        An action returned by more than one batch (a merger names two symbols) is kept once."""
        base_params = {"types": ",".join(ACTION_TYPES), "start": start.isoformat(), "end": end.isoformat(), "limit": 1000}
        out: dict[str, list[dict]] = {}
        seen: set[str] = set()
        for batch in symbol_batches(self.cfg.data_base_url, ACTIONS_PATH, base_params, sorted(set(symbols)),
                                    self.cfg.symbols_per_request, self.cfg.max_url_length, self.cfg.page_token_reserve):
            token: Optional[str] = None
            while True:
                page = self.t.get(self.cfg.data_base_url, ACTIONS_PATH, {**base_params, "symbols": ",".join(batch), "page_token": token})
                for kind, rows in (page.get("corporate_actions") or {}).items():
                    for row in rows:
                        key = _action_key(kind, row)
                        if key not in seen:
                            seen.add(key)
                            out.setdefault(kind, []).append(row)
                token = page.get("next_page_token")
                if not token:
                    break
        return out

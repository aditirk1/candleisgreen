"""One tick of continuous trading. The scheduler runs it every `intraday.tick_seconds`, every day.

Each tick, safe to rerun:
1. Intraday proposals not approved within `intraday.proposal_ttl_minutes` expire.
2. During the US regular session: the intraday momentum strategy may propose an entry in its window,
   closes its position before the close, and closes a position carried from an earlier day at once.
3. Around the clock: the crypto trend strategy checks its pairs every `check_every_minutes`. While the currency
   market is open, Sunday to Friday, the forex trend strategy does the same for its pairs.
4. Approved proposals run: stocks through the separate risk service to the internal simulator, the
   same path as daily orders, and crypto through the practice account's own checks.

In a manual mode every entry and every crypto rebalance waits for your approval. Approving an intraday
entry also approves its exit the same day, so an approved position is never left open by accident.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from ..core.config import AppConfig
from ..core.timeutil import ensure_utc, iso_utc
from . import CRYPTO_TREND, FX_TREND, INTRADAY_MODELS, MOMENTUM
from .sessions import fx_open, local_day, previous_session, us_day
from .strategies import Skip, Want, crypto_rebalance, fx_rebalance, momentum_entry, momentum_exit, momentum_signal, momentum_times

AUTO_MODES = ("auto_simulation", "broker_paper_auto")
NO_ORDER_MODES = ("research", "teaching")
ACTIVE = ("proposed", "approved")
_LOG = """CREATE TABLE IF NOT EXISTS intraday_log (
    at TEXT NOT NULL, model_id TEXT NOT NULL, symbol TEXT NOT NULL, event TEXT NOT NULL, detail TEXT NOT NULL)"""


@dataclass
class Deps:
    """Network-facing parts, replaceable in tests. None means build the real or offline one."""
    stock_data: Any = None
    quotes: Any = None
    crypto: Any = None
    risk: Any = None
    broker: Any = None
    practice: Any = None
    fx: Any = None
    fx_practice: Any = None


@dataclass
class TickResult:
    phase: str
    proposed: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    expired: int = 0
    executed: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"ran": True, "us_phase": self.phase, "proposed": self.proposed, "skipped": self.skipped,
                "expired": self.expired, "executed": self.executed}


class Log:
    def __init__(self, path: Path):
        self.conn = sqlite3.connect(path, isolation_level=None)
        self.conn.execute(_LOG)

    def add(self, now: datetime, model_id: str, symbol: str, event: str, detail: dict) -> None:
        self.conn.execute("INSERT INTO intraday_log VALUES (?,?,?,?,?)", (iso_utc(now), model_id, symbol, event, json.dumps(detail, default=str)))

    def last(self, model_id: str, event: str) -> Optional[datetime]:
        row = self.conn.execute("SELECT max(at) FROM intraday_log WHERE model_id = ? AND event = ?", (model_id, event)).fetchone()
        return ensure_utc(datetime.fromisoformat(row[0])) if row and row[0] else None

    def recent(self, limit: int = 30) -> list[dict]:
        rows = self.conn.execute("SELECT at, model_id, symbol, event, detail FROM intraday_log ORDER BY at DESC, rowid DESC LIMIT ?", (limit,)).fetchall()
        return [{"at": r[0], "model": r[1], "symbol": r[2], "event": r[3], **json.loads(r[4])} for r in rows]

    def latest(self, model_id: str, event: str) -> Optional[dict]:
        row = self.conn.execute("SELECT at, detail FROM intraday_log WHERE model_id = ? AND event = ? ORDER BY at DESC, rowid DESC LIMIT 1",
                                (model_id, event)).fetchone()
        return None if row is None else {"at": row[0], **json.loads(row[1])}

    def since(self, at: datetime) -> list[dict]:
        rows = self.conn.execute("SELECT at, model_id, symbol, event, detail FROM intraday_log WHERE at >= ? ORDER BY at, rowid",
                                 (iso_utc(at),)).fetchall()
        return [{"at": r[0], "model": r[1], "symbol": r[2], "event": r[3], **json.loads(r[4])} for r in rows]

    def close(self) -> None:
        self.conn.close()


def strategy_position(journal, model_id: str) -> tuple[float, Optional[str]]:
    """Signed quantity this strategy holds through its own fills, and the date of its latest entry."""
    rows = journal.conn.execute(
        "SELECT f.side, f.quantity, p.session_date, p.forecast_id FROM fills f JOIN proposals p ON p.client_order_id = f.client_order_id "
        "WHERE p.model_id = ? ORDER BY f.filled_at", (model_id,)).fetchall()
    qty, since = 0.0, None
    for side, q, session, forecast in rows:
        qty += q if side == "buy" else -q
        if forecast.endswith(":entry"):
            since = session
    return (0.0 if abs(qty) < 1e-9 else qty), since


def day_trades_5d(journal, today, cfg: AppConfig) -> int:
    """Day trades in the last five sessions: an instrument bought and sold on the same New York date."""
    from zoneinfo import ZoneInfo
    days, d = set(), today
    while len(days) < 5:
        days.add(d)
        d = previous_session(d)
    tz = ZoneInfo(cfg.time.market_timezone)
    sides: dict[tuple, set] = {}
    for iid, side, at in journal.conn.execute("SELECT instrument_id, side, filled_at FROM fills").fetchall():
        dd = ensure_utc(datetime.fromisoformat(at)).astimezone(tz).date()
        if dd in days:
            sides.setdefault((iid, dd), set()).add(side)
    return sum(1 for s in sides.values() if {"buy", "sell"} <= s)


def _equity(journal, mids: dict[str, float]) -> float:
    marks = journal.marks()
    return journal.cash() + sum(q * mids.get(i, (marks.get(i) or {}).get("price", 0.0)) for i, q in journal.positions().items())


def expire_stale(journal, now: datetime, cfg: AppConfig) -> int:
    n, limit = 0, ensure_utc(now) - timedelta(minutes=cfg.intraday.proposal_ttl_minutes)
    for p in journal.proposals(status="proposed"):
        if p.model_id in INTRADAY_MODELS and p.created_at and ensure_utc(datetime.fromisoformat(p.created_at)) <= limit:
            journal.set_status(p.proposal_id, "expired", "system:intraday", now,
                               f"not approved within {cfg.intraday.proposal_ttl_minutes} minutes")
            n += 1
    return n


def _propose(journal, w: Want, instrument_id: str, day, now: datetime, cfg: AppConfig, approve_as: Optional[str]) -> str:
    from ..models.registry import load_models
    entry = load_models().get(w.model_id)
    pid = journal.add_proposal(decision_date=day, session_date=day, instrument_id=instrument_id, symbol=w.symbol, side=w.side,
                               quantity=w.quantity, forecast_id=w.key, model_id=w.model_id, model_version=entry.version,
                               signal_strength=w.signal, now=now)
    p = journal.proposal(pid)
    if approve_as and p.status == "proposed":
        journal.approve(pid, approve_as, now)
    return pid


def tick(now: datetime, workdir: Path, cfg: AppConfig, fake: bool, deps: Optional[Deps] = None) -> dict:
    from ..operations import _journal
    now, workdir, deps = ensure_utc(now), Path(workdir), deps or Deps()
    if cfg.execution.mode in NO_ORDER_MODES:
        return {"ran": False, "reason": f"mode {cfg.execution.mode} places no orders"}
    auto = cfg.execution.mode in AUTO_MODES
    today = local_day(now, cfg)
    us = us_day(today, cfg)
    res = TickResult(us.phase(now) if us else "closed")
    journal = _journal(workdir, cfg)
    log = Log(workdir / "intraday.sqlite")
    try:
        res.expired = expire_stale(journal, now, cfg)
        if cfg.intraday.momentum.enabled and res.phase == "regular":
            _momentum(now, workdir, cfg, fake, deps, journal, log, us, auto, res)
        if cfg.intraday.crypto_trend.enabled:
            _crypto(now, workdir, cfg, fake, deps, journal, log, today, auto, res)
        if cfg.intraday.fx_trend.enabled:
            _forex(now, workdir, cfg, fake, deps, journal, log, today, auto, res)
    finally:
        journal.close()
        log.close()
    if cfg.intraday.momentum.enabled and res.phase == "regular" and any(
            p.model_id == MOMENTUM and p.status == "approved" for p in _approved_today(workdir, cfg, today)):
        from ..operations import execute
        out = execute(now, workdir, cfg, fake, risk=deps.risk, broker=deps.broker, quotes=deps.quotes,
                      only_models={MOMENTUM}, window_open=True)
        res.executed[MOMENTUM] = {k: out.get(k) for k in ("submitted", "blocked", "venue")}
    return res.as_dict()


def _approved_today(workdir: Path, cfg: AppConfig, today) -> list:
    from ..operations import _journal
    j = _journal(workdir, cfg)
    try:
        return j.proposals(today, "approved")
    finally:
        j.close()


def _stock_data(cfg: AppConfig, fake: bool, now: datetime):
    from .data import StockData
    if fake:
        from ..sources.alpaca_fake import FakeAlpacaTransport
        return StockData(FakeAlpacaTransport(now=now), cfg)
    from ..sources.alpaca import HttpTransport
    return StockData(HttpTransport(cfg.sources.alpaca), cfg)


def _quotes(cfg: AppConfig, fake: bool, now: datetime):
    from ..sources.alpaca_quotes import AlpacaQuotes
    if fake:
        from ..sources.alpaca_fake import FakeAlpacaTransport
        return AlpacaQuotes(FakeAlpacaTransport(now=now), cfg.sources.alpaca)
    from ..sources.alpaca import HttpTransport
    return AlpacaQuotes(HttpTransport(cfg.sources.alpaca), cfg.sources.alpaca)


def _momentum(now, workdir, cfg, fake, deps, journal, log, us, auto, res: TickResult) -> None:
    m = cfg.intraday.momentum
    from ..data.snapshot import memory_copy
    store, master = memory_copy(workdir, cfg, [], fields=())
    try:
        iid = master.instrument_for_symbol(m.symbol)
    finally:
        store.close()
    if iid is None:
        res.skipped.append({"model": MOMENTUM, "symbol": m.symbol, "reason": f"{m.symbol} is not in the instrument list yet"})
        return
    held, since = strategy_position(journal, MOMENTUM)
    active = [p for p in journal.proposals(us.day) if p.model_id == MOMENTUM and p.status in ACTIVE]
    want = momentum_exit(us, now, m, held, since == us.day.isoformat())
    if want is not None:
        if not active:
            # An exit of a position you approved needs no second approval.
            pid = _propose(journal, want, iid, us.day, now, cfg, "system:auto_simulation" if auto else "system:approved_with_entry")
            res.proposed.append({"model": MOMENTUM, "symbol": m.symbol, "side": want.side, "quantity": want.quantity, "proposal_id": pid})
            log.add(now, MOMENTUM, m.symbol, "exit", {"reason": want.reason, "quantity": want.quantity})
        return
    decided = log.last(MOMENTUM, "no trade")
    entered = any(p.model_id == MOMENTUM and p.forecast_id.endswith(":entry") for p in journal.proposals(us.day)) or \
        bool(decided and local_day(decided, cfg) == us.day)
    _, entry_at, exit_at = momentum_times(us, m)
    if entered or not (entry_at <= now < exit_at) or held:
        return
    data = deps.stock_data or _stock_data(cfg, fake, now)
    signal_end, _, _ = momentum_times(us, m)
    try:
        prev = data.daily_close(m.symbol, previous_session(us.day), now)
        bars = data.minute_bars(m.symbol, us.open, signal_end, now)
        signal = momentum_signal(prev, float(bars[-1]["c"]) if bars else None)
        snap = (deps.quotes or _quotes(cfg, fake, now)).snapshot(m.symbol, iid, now)
    except Exception as exc:  # noqa: BLE001
        res.skipped.append({"model": MOMENTUM, "symbol": m.symbol, "reason": f"market data not available ({type(exc).__name__})"})
        log.add(now, MOMENTUM, m.symbol, "skip", {"reason": f"market data not available ({type(exc).__name__})"})
        return
    ask = snap.quote.ask if snap.quote else None
    equity = _equity(journal, {iid: snap.quote.mid} if snap.quote else {})
    pdt = None
    if equity < cfg.intraday.pdt_min_equity_usd and day_trades_5d(journal, us.day, cfg) >= cfg.intraday.pdt_max_day_trades_5d:
        pdt = (f"pattern day trader rule: {cfg.intraday.pdt_max_day_trades_5d} day trades in 5 sessions already, "
               f"and the account is under {cfg.intraday.pdt_min_equity_usd:,.0f} USD")
    out = momentum_entry(us, now, m, signal, equity, ask, entered, pdt)
    if isinstance(out, Skip):
        res.skipped.append({"model": MOMENTUM, "symbol": m.symbol, "reason": out.reason})
        # With a signal the decision is final for the day. Without one, the next tick tries again.
        log.add(now, MOMENTUM, m.symbol, "no trade" if signal is not None else "skip", {"reason": out.reason, "signal": signal})
    elif isinstance(out, Want):
        pid = _propose(journal, out, iid, us.day, now, cfg, "system:auto_simulation" if auto else None)
        res.proposed.append({"model": MOMENTUM, "symbol": m.symbol, "side": out.side, "quantity": out.quantity, "proposal_id": pid})
        log.add(now, MOMENTUM, m.symbol, "entry", {"reason": out.reason, "signal": signal, "quantity": out.quantity})


def _crypto_api(cfg: AppConfig):
    from ..sources.alpaca_crypto import AlpacaCrypto, transport_from_env
    return AlpacaCrypto(transport_from_env(cfg.sources.alpaca), cfg.sources.alpaca, cfg.assets.crypto)


def _practice(workdir: Path, cfg: AppConfig):
    from ..markets.crypto_ledger import CryptoPractice
    return CryptoPractice(workdir / "crypto_practice.sqlite", cfg.assets.crypto, cfg.execution.simulator_starting_equity_usd)


def _crypto(now, workdir, cfg, fake, deps, journal, log, today, auto, res: TickResult) -> None:
    from ..markets import crypto as cr
    c = cfg.intraday.crypto_trend
    if fake and deps.crypto is None:
        res.skipped.append({"model": CRYPTO_TREND, "symbol": "", "reason": "no offline crypto market"})
        return
    pending = [p for p in journal.proposals(status="approved") if p.model_id == CRYPTO_TREND]
    last = log.last(CRYPTO_TREND, "check")
    due = last is None or now - last >= timedelta(minutes=c.check_every_minutes)
    if not due and not pending:
        return
    api = deps.crypto or _crypto_api(cfg)
    practice = deps.practice or _practice(workdir, cfg)
    cash, holdings = practice.state()
    try:
        books = api.latest_orderbooks(sorted(set(c.symbols) | set(holdings)))
    except Exception as exc:  # noqa: BLE001
        _crypto_unavailable(log, now, c, res, f"crypto prices not available ({type(exc).__name__})")
        return
    mids = {s: q.mid for s, b in books.items() if (q := cr.book_quality(b, cfg.assets.crypto)) and cr.check_freshness(q, now, cfg.assets.crypto).passed}
    _crypto_execute(pending, journal, practice, books, mids, now, res)       # approved rebalances first, at the current book
    cash, holdings = practice.state()
    if not due:
        return
    start = today - timedelta(days=c.lookback_days + 5)
    try:
        bars = api.daily_bars(list(c.symbols), start, today - timedelta(days=c.lookback_days))
    except Exception as exc:  # noqa: BLE001
        _crypto_unavailable(log, now, c, res, f"crypto history not available ({type(exc).__name__})")
        return
    value = None if any(abs(q) > cr.DUST and s not in mids for s, q in holdings.items()) else \
        cash + sum(q * mids[s] for s, q in holdings.items() if abs(q) > cr.DUST)
    active = {p.symbol for p in journal.proposals(status="proposed") if p.model_id == CRYPTO_TREND}
    for sym in c.symbols:
        rows = bars.get(sym) or []
        past = float(rows[-1]["c"]) if rows else None
        out = crypto_rebalance(sym, now, c, mids.get(sym), past, holdings.get(sym, 0.0), value)
        if isinstance(out, Skip):
            res.skipped.append({"model": CRYPTO_TREND, "symbol": sym, "reason": out.reason})
            log.add(now, CRYPTO_TREND, sym, "no trade", {"reason": out.reason})
        elif out is None:
            # Within the rebalance band. Saved with its numbers so the activity list can say why nothing traded.
            signal = mids[sym] / past - 1.0
            held = holdings.get(sym, 0.0) * mids[sym]
            target = c.target_weight * value if signal > 0 else 0.0
            if abs(signal) <= c.signal_band:
                why = (f"past {c.lookback_days} days {signal:+.2%}, within {c.signal_band:.2%} of last week's price, "
                       f"so keep what is held: {held:,.0f} USD. No trade")
            else:
                why = (f"past {c.lookback_days} days {signal:+.2%}, " + ("hold the target" if signal > 0 else "hold nothing")
                       + f": {held:,.0f} USD now, {target:,.0f} USD target. "
                       + ("Already there, no trade" if abs(held - target) < 1 else "Close enough to the target, no trade"))
            log.add(now, CRYPTO_TREND, sym, "no trade", {"signal": signal, "reason": why})
        elif isinstance(out, Want) and sym in active:
            log.add(now, CRYPTO_TREND, sym, "no trade", {"reason": "an order for this pair already waits"})
        elif isinstance(out, Want):
            pid = _propose(journal, out, f"crypto:{sym}", today, now, cfg, "system:auto_simulation" if auto else None)
            res.proposed.append({"model": CRYPTO_TREND, "symbol": sym, "side": out.side, "quantity": out.quantity, "proposal_id": pid})
            log.add(now, CRYPTO_TREND, sym, "rebalance", {"reason": out.reason, "signal": out.signal})
    log.add(now, CRYPTO_TREND, ",".join(c.symbols), "check", {"account_value": value, "prices": mids})
    if auto:                                                                      # run what was just approved
        _crypto_execute([p for p in journal.proposals(status="approved") if p.model_id == CRYPTO_TREND],
                        journal, practice, books, mids, now, res)


def _crypto_unavailable(log, now, c, res: TickResult, reason: str) -> None:
    _unavailable(log, now, CRYPTO_TREND, c.symbols, c.check_every_minutes, res, reason)


def _unavailable(log, now, model: str, symbols, every_minutes: int, res: TickResult, reason: str) -> None:
    """Missing market data is retried every tick but saved at most once per check interval."""
    res.skipped.append({"model": model, "symbol": "", "reason": reason})
    last = log.last(model, "no data")
    if last is None or now - last >= timedelta(minutes=every_minutes):
        log.add(now, model, ",".join(symbols), "no data", {"reason": reason})


def _crypto_execute(pending, journal, practice, books, mids, now, res: TickResult) -> None:
    for p in pending:
        mid = mids.get(p.symbol)
        if not mid:
            journal.set_status(p.proposal_id, "blocked", "system:intraday", now, "no fresh order book")
            res.executed.setdefault(CRYPTO_TREND, {})[p.proposal_id] = "blocked"
            continue
        notional = round(p.quantity * mid, 2)
        if p.side == "sell":
            # A sale is priced at the bid and rounded down, so it never sells more than is held.
            import math
            held = practice.state()[1].get(p.symbol, 0.0)
            bids = (books.get(p.symbol) or {}).get("b") or []
            bid = float(bids[0]["p"]) if bids else mid
            notional = math.floor(min(p.quantity, held) * bid * 100) / 100
        out = practice.order(p.proposal_id, p.side, p.symbol, notional, books.get(p.symbol) or {}, now, mids)
        if out["status"] == "filled":
            journal.set_status(p.proposal_id, "filled", "practice:crypto", now,
                               f"filled in the crypto practice account, {notional:,.2f} USD", p.proposal_id)
        else:
            failed = "; ".join(ch["reason"] for ch in out["checks"] if not ch["passed"])[:1000]
            journal.set_status(p.proposal_id, "blocked", "practice:crypto", now, failed or out["status"], p.proposal_id)
        res.executed.setdefault(CRYPTO_TREND, {})[p.proposal_id] = out["status"]


def _fx_api(cfg: AppConfig):
    """The read-only OANDA practice client. Raises when the token is missing or the license is not yet confirmed."""
    from ..core.licenses import load_licenses
    from ..sources.oanda import LICENSE, OandaPractice, transport_from_env
    transport, account = transport_from_env(cfg.assets.forex)
    load_licenses().assert_use([LICENSE], "paper_trading")
    return OandaPractice(transport, account, cfg.assets.forex)


def _fx_practice(workdir: Path, cfg: AppConfig):
    from ..markets.fx_ledger import FxPractice
    return FxPractice(workdir / "fx_practice.sqlite", cfg.assets.forex, cfg.execution.simulator_starting_equity_usd)


def fx_quotes(pricing: dict, now: datetime, cfg: AppConfig) -> dict[str, dict]:
    """Prices OANDA marks tradeable and that are no older than `assets.forex.risk.max_price_age_seconds`."""
    from ..core.timeutil import parse_rfc3339
    out = {}
    for inst, p in pricing.items():
        try:
            age = (ensure_utc(now) - parse_rfc3339(p["time"])).total_seconds() if p.get("time") else None
        except (TypeError, ValueError):
            age = None
        if p.get("tradeable") and age is not None and -2 <= age <= cfg.assets.forex.risk.max_price_age_seconds:
            out[inst] = {**p, "mid": (p["bid"] + p["ask"]) / 2}
    return out


def _forex(now, workdir, cfg, fake, deps, journal, log, today, auto, res: TickResult) -> None:
    """Currency trend in the forex practice account. Prices from OANDA practice, fills simulated here."""
    from ..markets import fx_ledger
    from ..markets.forex import ConversionError, usd_per_quote
    f = cfg.intraday.fx_trend
    if fake and deps.fx is None:
        res.skipped.append({"model": FX_TREND, "symbol": "", "reason": "no offline currency market"})
        return
    pending = [p for p in journal.proposals(status="approved") if p.model_id == FX_TREND]
    last = log.last(FX_TREND, "check")
    due = last is None or now - last >= timedelta(minutes=f.check_every_minutes)
    if not due and not pending:
        return
    if not fx_open(now, cfg):
        closed = log.last(FX_TREND, "closed")
        if closed is None or (last is not None and closed < last):          # once per closed period
            log.add(now, FX_TREND, ",".join(f.instruments), "closed",
                    {"reason": f"the currency market is closed until {f.week_opens_local} New York time"})
        res.skipped.append({"model": FX_TREND, "symbol": "", "reason": "currency market closed"})
        return
    try:
        api = deps.fx or _fx_api(cfg)
    except Exception as exc:  # noqa: BLE001  missing token or unconfirmed license: shown on Home, not logged each hour
        res.skipped.append({"model": FX_TREND, "symbol": "", "reason": f"OANDA practice not set up ({exc})"})
        return
    practice = deps.fx_practice or _fx_practice(workdir, cfg)
    try:
        quotes = fx_quotes(api.pricing(), now, cfg)
    except Exception as exc:  # noqa: BLE001
        _unavailable(log, now, FX_TREND, f.instruments, f.check_every_minutes, res, f"currency prices not available ({type(exc).__name__})")
        return
    mids = {i: q["mid"] for i, q in quotes.items()}
    _fx_execute(pending, journal, practice, quotes, mids, now, res)
    if not due:
        return
    sim = practice.simulator()
    acct = fx_ledger.value(practice, mids)
    active = {p.symbol for p in journal.proposals(status="proposed") if p.model_id == FX_TREND}
    for inst in f.instruments:
        units = sim.positions.get(inst, (0.0, 0.0))[0]
        q = quotes.get(inst)
        if q is None:
            log.add(now, FX_TREND, inst, "no trade", {"reason": "no tradeable price from OANDA right now"})
            continue
        try:
            closes = api.daily_mid_closes(inst, now - timedelta(days=f.lookback_days + 7), now - timedelta(days=f.lookback_days))
            past = closes[-1][1] if closes else None
        except Exception as exc:  # noqa: BLE001
            log.add(now, FX_TREND, inst, "no trade", {"reason": f"the close a year ago is not available ({type(exc).__name__})"})
            continue
        try:
            per_unit = q["mid"] * usd_per_quote(inst, q["mid"], mids)
        except ConversionError:
            per_unit = None
        out, why = fx_rebalance(inst, now, f, q["mid"], past, units, acct, per_unit)
        if isinstance(out, Want) and inst in active:
            log.add(now, FX_TREND, inst, "no trade", {"reason": why + ". An order for this pair already waits"})
        elif isinstance(out, Want):
            pid = _propose(journal, out, f"fx:{inst}", today, now, cfg, "system:auto_simulation" if auto else None)
            res.proposed.append({"model": FX_TREND, "symbol": inst, "side": out.side, "quantity": out.quantity, "proposal_id": pid})
            log.add(now, FX_TREND, inst, "rebalance", {"reason": why, "signal": out.signal})
        else:
            if isinstance(out, Skip):
                res.skipped.append({"model": FX_TREND, "symbol": inst, "reason": why})
            log.add(now, FX_TREND, inst, "no trade", {"reason": why})
    log.add(now, FX_TREND, ",".join(f.instruments), "check", {"account_value": acct, "prices": mids})
    if auto:
        _fx_execute([p for p in journal.proposals(status="approved") if p.model_id == FX_TREND],
                    journal, practice, quotes, mids, now, res)


def _fx_execute(pending, journal, practice, quotes, mids, now, res: TickResult) -> None:
    for p in pending:
        q = quotes.get(p.symbol)
        if q is None:
            journal.set_status(p.proposal_id, "blocked", "system:intraday", now, "no tradeable OANDA price")
            res.executed.setdefault(FX_TREND, {})[p.proposal_id] = "blocked"
            continue
        units = p.quantity if p.side == "buy" else -p.quantity
        out = practice.order(p.proposal_id, p.symbol, units, q["bid"], q["ask"], now, mids)
        if out["status"] == "filled":
            journal.set_status(p.proposal_id, "filled", "practice:forex", now,
                               f"filled in the forex practice account at {out['fill']['price']}", p.proposal_id)
        else:
            failed = "; ".join(c["reason"] for c in out["checks"] if not c["passed"])[:1000]
            journal.set_status(p.proposal_id, "blocked", "practice:forex", now, failed or out["status"], p.proposal_id)
        res.executed.setdefault(FX_TREND, {})[p.proposal_id] = out["status"]

"""make status: what CandleIsGreen holds, what it decided, what it traded and what happens next, in plain words.

Reads only. Safe to run while make trade is running.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .core.config import AppConfig, load_config
from .core.timeutil import ensure_utc, local_to_utc, utc_now


def _ny(t, tz: str) -> str:
    return ensure_utc(datetime.fromisoformat(t) if isinstance(t, str) else t).astimezone(ZoneInfo(tz)).strftime("%a %Y-%m-%d %H:%M")


def report(workdir: Path, cfg: AppConfig, now: datetime) -> list[str]:
    from . import jobs, operations
    from .calendars import is_trading_day
    tz = cfg.time.market_timezone
    out = [f"CandleIsGreen status, {_ny(now, tz)} New York. Mode: {cfg.execution.mode.replace('_', ' ')}. Data folder: {workdir}"]

    beat = jobs.read_heartbeat(workdir / "heartbeats" / "scheduler") or {}
    if not beat:
        out.append("Scheduler: no record of it starting. Run make trade.")
    else:
        kind = "data only (make live), so no decisions or trades" if beat.get("data_only") else "with trading (make trade)"
        out.append(f"Scheduler: last started {_ny(beat['finished_at'], tz)}, {kind}.")

    out.append("")
    behind = jobs.prices_behind(workdir, now, cfg)
    state, need = jobs.history_state(workdir, now, cfg)
    out.append("Prices: " + ("behind the latest session. They are collected within 15 minutes while make trade runs." if behind else "current."))
    out.append("Price history: " + {
        "short": f"too short for stock decisions. It must reach back to {need}. It is collected in the background while make trade runs.",
        "busy": "not checked, because a data job is writing to the price database right now. Run make status again in a few minutes.",
        "ok": "long enough for stock decisions."}[state])

    journal = operations._journal(workdir, cfg)
    try:
        runs = journal.conn.execute("SELECT decision_time, forecasts, proposals, attempts FROM decision_runs ORDER BY decision_time DESC LIMIT 3").fetchall()
        props = journal.proposals()
        positions = {k: v for k, v in journal.positions().items() if abs(v) > 1e-9}
        cash, marks = journal.cash(), journal.marks()
        fills = journal.fills()[-10:]
    finally:
        journal.close()
    out.append("")
    if runs:
        out.append("Last stock decisions:")
        for t, f, p, a in runs:
            out.append(f"  {_ny(t, tz)}: scored {f} stocks, proposed {p} trades" + (f", run {a} times" if a > 1 else ""))
    else:
        out.append("Stock decisions: none recorded yet.")
    for name, label in (("decide", "16:30 decision job"), ("decision_check", "Missed decision check"), ("history", "Price history job")):
        last = jobs.read_heartbeat(workdir / "heartbeats" / f"{name}.last_run")
        if last:
            res = last.get("result") or {}
            what = last.get("error") or ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in res.items()) or "finished"
            out.append(f"  {label}: last did something {_ny(last['finished_at'], tz)}, {'FAILED: ' if last.get('status') == 'failed' else ''}{what}")
    from .intraday import INTRADAY_MODELS
    stock_props = [p for p in props if p.model_id not in INTRADAY_MODELS]
    open_props = [p for p in stock_props if p.status in ("proposed", "approved")]
    if open_props:
        out.append(f"Stock trades waiting for the {cfg.time.execution_window_start_local} order window:")
        for p in open_props[:15]:
            out.append(f"  {p.side.replace('_', ' ')} {p.quantity:g} {p.symbol} on {p.session_date} ({p.status})")
        if len(open_props) > 15:
            out.append(f"  and {len(open_props) - 15} more")

    out.append("")
    value = cash + sum(q * (marks.get(i) or {}).get("price", 0.0) for i, q in positions.items())
    out.append(f"Stock account: {value:,.2f} USD, of which cash {cash:,.2f}.")
    for iid, q in sorted(positions.items(), key=lambda kv: (marks.get(kv[0]) or {}).get("symbol", "")):
        m = marks.get(iid) or {}
        out.append(f"  {m.get('symbol', iid)}: {q:g} shares" + (f", about {q * m['price']:,.2f} USD" if m.get("price") else ""))
    if fills:
        out.append("Last stock fills:")
        for f in fills:
            out.append(f"  {_ny(f['filled_at'], tz)} {f['side']} {f['quantity']:g} at {f['price']:,.2f} ({f.get('instrument_id')})")

    path = workdir / "crypto_practice.sqlite"
    if path.exists():
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            last = c.execute("SELECT cash_after, holdings_after FROM crypto_practice ORDER BY seq DESC LIMIT 1").fetchone()
            rows = c.execute("SELECT created_us, side, symbol, notional, status FROM crypto_practice ORDER BY seq DESC LIMIT 5").fetchall()
        finally:
            c.close()
        out.append("")
        if last:
            held = {k: v for k, v in json.loads(last[1]).items() if abs(v) > 1e-12}
            out.append(f"Crypto practice account: cash {last[0]:,.2f} USD" + (", holding " + ", ".join(f"{v:.6f} {k}" for k, v in held.items()) if held else ", no coins"))
            for us, side, sym, notional, status in rows:
                out.append(f"  {_ny(datetime.fromtimestamp(us / 1e6).astimezone(), tz)} {side} {notional:,.2f} USD of {sym}: {status}")

    out.append("")
    day = ensure_utc(now).astimezone(ZoneInfo(tz)).date()
    def upcoming(at_local: str):
        return next((local_to_utc(d, at_local, tz) for d in (day + timedelta(days=i) for i in range(8))
                     if is_trading_day(d) and local_to_utc(d, at_local, tz) > now), None)
    window, decision = upcoming(cfg.time.execution_window_start_local), upcoming(cfg.time.decision_time_local)
    if window and decision:
        out.append(f"Next decision: {_ny(decision, tz)}. Next stock order window: {_ny(window, tz)}.")
    out.append("Crypto is checked every hour, all week.")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Plain status of the paper accounts. Reads only.")
    ap.add_argument("--workdir", default="var/live")
    args = ap.parse_args(argv)
    print("\n".join(report(Path(args.workdir), load_config(), utc_now())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

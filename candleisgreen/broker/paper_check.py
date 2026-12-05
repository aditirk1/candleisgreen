"""Read-only check of the Alpaca paper account. It never sends, changes or cancels an order.

It reads four endpoints: the account, positions, open orders and the market clock. Every read goes
through `ReadOnly`, which has a `get` method and nothing else, so no call in this module can write.
The host must be Alpaca's paper host, as for every broker call in this system.

Run:  APCA_API_KEY_ID=... APCA_API_SECRET_KEY=... .venv/bin/python -m candleisgreen.broker.paper_check --workdir var/live
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Optional

from ..core.config import AppConfig, load_config
from .base import assert_paper_endpoint

PATHS = ("/v2/account", "/v2/positions", "/v2/orders", "/v2/clock")


class ReadOnly:
    """Exposes only GET, and only for the four paths above."""

    def __init__(self, transport: Any, base_url: str):
        assert_paper_endpoint(base_url + "/")
        self._t, self._base = transport, base_url

    def get(self, path: str, params: Optional[dict] = None) -> Any:
        if path not in PATHS:
            raise ValueError(f"{path} is not one of the read-only paths this check uses")
        return self._t.get(self._base, path, params or {})


def _mask(number: str) -> str:
    return (number[:2] + "*" * max(len(number) - 6, 0) + number[-4:]) if number else ""


def check(transport: Any, cfg: AppConfig, local_positions: Optional[dict[str, float]] = None) -> dict:
    """What the paper account holds and whether the system could trade on it. `local_positions` are the
    journal's positions by symbol, compared with the broker's when given."""
    api = ReadOnly(transport, cfg.sources.alpaca.trading_base_url)
    acct = api.get("/v2/account")
    positions = api.get("/v2/positions")
    orders = api.get("/v2/orders", {"status": "open", "limit": 500})
    clock = api.get("/v2/clock")
    number = str(acct.get("account_number", ""))
    problems = []
    if not number.startswith("PA"):
        problems.append("the account number does not look like a paper account")
    if acct.get("status") != "ACTIVE":
        problems.append(f"account status is {acct.get('status')}")
    for flag in ("trading_blocked", "account_blocked", "transfers_blocked"):
        if acct.get(flag):
            problems.append(flag.replace("_", " "))
    broker_pos = {p["symbol"]: float(p["qty"]) for p in positions}
    out = {
        "status": "OK" if not problems else "PROBLEM",
        "problems": problems,
        "host": cfg.sources.alpaca.trading_base_url,
        "account": {"number": _mask(number), "status": acct.get("status"), "currency": acct.get("currency"),
                    "cash": float(acct.get("cash", 0)), "equity": float(acct.get("equity", 0)),
                    "buying_power": float(acct.get("buying_power", 0)),
                    "pattern_day_trader": bool(acct.get("pattern_day_trader")), "shorting_enabled": bool(acct.get("shorting_enabled")),
                    "multiplier": acct.get("multiplier")},
        "positions": broker_pos,
        "open_orders": [{"symbol": o.get("symbol"), "side": o.get("side"), "qty": o.get("qty"), "type": o.get("type"),
                         "client_order_id": o.get("client_order_id")} for o in orders],
        "market": {"is_open": clock.get("is_open"), "next_open": clock.get("next_open"), "next_close": clock.get("next_close")},
        "mode": cfg.execution.mode,
        "orders_sent": 0,
    }
    if local_positions is not None:
        names = set(broker_pos) | set(local_positions)
        diff = {s: {"broker": broker_pos.get(s, 0.0), "journal": local_positions.get(s, 0.0)} for s in sorted(names)
                if abs(broker_pos.get(s, 0.0) - local_positions.get(s, 0.0)) > 1e-9}
        out["reconciliation"] = {"matches": not diff, "differences": diff,
                                 "note": "The journal is compared by symbol. In a simulation mode the journal holds simulated "
                                         "positions, so differences are expected until a broker paper mode is used"}
    return out


def _journal_positions(workdir: Path, cfg: AppConfig) -> Optional[dict[str, float]]:
    if not (workdir / "journal.sqlite").exists() or not (workdir / "pit.duckdb").exists():
        return None
    from ..data.snapshot import memory_copy
    from ..operations import _journal
    j = _journal(workdir, cfg)
    try:
        pos = j.positions()
        store, master = memory_copy(workdir, cfg, [], fields=())
        try:
            return {((master.symbols(iid) or [iid])[-1]): q for iid, q in pos.items() if q}
        finally:
            store.close()
    finally:
        j.close()


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only check of the Alpaca paper account. Sends no order.")
    ap.add_argument("--workdir", default=None, help="compare with this data directory's journal, for example var/live")
    args = ap.parse_args(argv)
    cfg = load_config()
    from ..sources.alpaca import HttpTransport, MissingCredentialsError
    try:
        transport = HttpTransport(cfg.sources.alpaca)
    except MissingCredentialsError as e:
        print(f"Not run. {e}", file=sys.stderr)
        return 2
    local = _journal_positions(Path(args.workdir), cfg) if args.workdir else None
    out = check(transport, cfg, local)
    print(json.dumps(out, indent=2, default=str))
    return 0 if out["status"] == "OK" else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

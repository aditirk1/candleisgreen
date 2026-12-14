"""Forex practice account that survives restarts. Simulation only: prices come from the OANDA practice
account, and no order is ever sent to OANDA (D-133, D-196).

The ledger works like the crypto practice account: one INSERT per order holds the order, its checks,
its fill and the account state after it. Each row names the row before it, uniquely, so two writers
cannot fork the balance. A repeated client order ID returns the first result. Overnight financing is
not charged, and every fill says so.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Optional

from ..core.config import ForexConfig
from ..core.sqlite_shared import connect
from ..core.timeutil import ensure_utc, from_micros, to_micros
from .crypto_ledger import GENESIS, ConcurrentWriteError, OrderIdReusedError
from .forex import ForexSimulator

_DDL = """
CREATE TABLE IF NOT EXISTS fx_practice (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  client_order_id TEXT NOT NULL UNIQUE,
  prev_order_id TEXT UNIQUE,
  created_us INTEGER NOT NULL,
  instrument TEXT NOT NULL, units REAL NOT NULL,
  status TEXT NOT NULL, checks TEXT NOT NULL, fill TEXT,
  cash_after REAL NOT NULL, positions_after TEXT NOT NULL
);
"""


def pip_location(instrument: str) -> int:
    """OANDA's pipLocation: -2 for pairs quoted in yen, -4 for the other majors."""
    return -2 if instrument.endswith("_JPY") else -4


class FxPractice:
    def __init__(self, path: str | Path, cfg: ForexConfig, starting_cash: float):
        self.cfg, self.starting_cash = cfg, starting_cash
        self.conn = connect(path, shared_across_threads=True)
        self.conn.executescript(_DDL)
        self._lock = threading.RLock()

    def close(self) -> None:
        self.conn.close()

    def _last(self):
        return self.conn.execute("SELECT client_order_id, cash_after, positions_after FROM fx_practice ORDER BY seq DESC LIMIT 1").fetchone()

    def state(self) -> tuple[float, dict[str, tuple[float, float]]]:
        """Cash in USD after realized profit and loss, and units with average price per pair."""
        row = self._last()
        if row is None:
            return self.starting_cash, {}
        return row[1], {k: (v[0], v[1]) for k, v in json.loads(row[2]).items()}

    def simulator(self) -> ForexSimulator:
        cash, positions = self.state()
        return ForexSimulator(self.cfg, cash, dict(positions))

    def orders(self, limit: int = 200) -> list[dict]:
        rows = self.conn.execute("SELECT client_order_id, created_us, instrument, units, status, checks, fill FROM fx_practice "
                                 "ORDER BY seq DESC LIMIT ?", (limit,)).fetchall()
        return [{"client_order_id": r[0], "time": from_micros(r[1]).isoformat(), "instrument": r[2], "units": r[3], "status": r[4],
                 "checks": json.loads(r[5]), "fill": json.loads(r[6]) if r[6] else None} for r in rows]

    def order(self, client_order_id: str, instrument: str, units: float, bid: float, ask: float, now: datetime,
              mids: dict[str, float]) -> dict:
        """`units` is signed: positive buys the first currency of the pair, negative sells it."""
        if not client_order_id or len(client_order_id) > 64:
            raise ValueError("a client order ID of 1 to 64 characters is required")
        with self._lock:
            prior = self.conn.execute("SELECT instrument, units, status, checks, fill, cash_after, positions_after FROM fx_practice "
                                      "WHERE client_order_id = ?", (client_order_id,)).fetchone()
            if prior is not None:
                if (prior[0], round(prior[1], 6)) != (instrument, round(units, 6)):
                    raise OrderIdReusedError(f"client order ID {client_order_id} was already used for a different order")
                return {"status": prior[2], "checks": json.loads(prior[3]), "fill": json.loads(prior[4]) if prior[4] else None,
                        "cash": prior[5], "positions": json.loads(prior[6]), "duplicate": True}
            for _ in range(3):
                last = self._last()
                sim = self.simulator()
                status, checks, fill = sim.order(instrument, units, bid, ask, 10.0 ** pip_location(instrument), now, mids)
                fill_json = None if fill is None else json.dumps({k: v for k, v in asdict(fill).items() if k != "time"})
                positions = {k: list(v) for k, v in sim.positions.items()}
                try:
                    self.conn.execute(
                        "INSERT INTO fx_practice (client_order_id, prev_order_id, created_us, instrument, units, status, checks, fill, "
                        "cash_after, positions_after) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (client_order_id, last[0] if last else GENESIS, to_micros(ensure_utc(now)), instrument, units, status,
                         json.dumps([asdict(c) for c in checks]), fill_json, sim.cash_usd, json.dumps(positions)))
                except sqlite3.IntegrityError:
                    continue  # another writer moved the account. Start again from its new state
                return {"status": status, "checks": [asdict(c) for c in checks], "fill": json.loads(fill_json) if fill_json else None,
                        "cash": sim.cash_usd, "positions": positions, "duplicate": False}
            raise ConcurrentWriteError("the forex practice account kept changing during the order. Try again")


def value(practice: FxPractice, mids: dict[str, float]) -> Optional[float]:
    """Account value in USD at these mids, or None when a held pair has no price."""
    sim = practice.simulator()
    if any(i not in mids for i in sim.positions):
        return None
    return sim.equity(mids)

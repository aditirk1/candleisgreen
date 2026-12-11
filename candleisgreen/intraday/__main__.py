"""python -m candleisgreen.intraday tick|backtest --workdir var/live

tick: one continuous trading check now (the scheduler does this every minute under make trade).
backtest: the intraday momentum rule on the free minute history, after costs. Research only.
"""
import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from ..core.config import load_config


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Continuous trading. Simulator and practice accounts only.")
    ap.add_argument("command", choices=["tick", "backtest"])
    ap.add_argument("--workdir", default="var/live")
    ap.add_argument("--fake", action="store_true")
    ap.add_argument("--start", default=None, help="backtest: first session, default the start of the free history")
    args = ap.parse_args(argv)
    cfg = load_config()
    now = datetime.now(timezone.utc)
    if args.command == "tick":
        from .engine import tick
        print(json.dumps(tick(now, Path(args.workdir), cfg, args.fake), indent=2, default=str))
        return 0
    from ..sources.alpaca import HttpTransport, MissingCredentialsError
    try:
        transport = HttpTransport(cfg.sources.alpaca)
    except MissingCredentialsError as e:
        print(f"Not run. {e}", file=sys.stderr)
        return 2
    from .backtest import run
    start = date.fromisoformat(args.start) if args.start else cfg.sources.alpaca.history_start
    out = run(Path(args.workdir), cfg, transport, start, (now - timedelta(days=1)).date(), now)
    print(json.dumps({k: v for k, v in out.items() if k != "by_year"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

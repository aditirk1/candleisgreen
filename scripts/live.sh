#!/usr/bin/env bash
# Starts CandleIsGreen on real data: the risk service, the API and a data-only scheduler, all on
# var/live. The scheduler runs the data jobs once at start and then on schedule. It never runs the
# jobs that decide, send or cancel orders. Ctrl+C stops everything. Paper and simulation only.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PY:-.venv/bin/python}"
WORK="${WORK:-var/live}"
PORT="${PORT:-8000}"
RISK_PORT="${RISK_PORT:-8765}"

# Keys saved once by scripts/keys.sh, outside the repository, so updates never remove them.
KEYS="${CANDLE_KEYS_FILE:-$HOME/.config/candleisgreen/keys.env}"
if [ -f "$KEYS" ]; then
  set -a; . "$KEYS"; set +a
  echo "Keys loaded from $KEYS"
fi

for p in "$PORT" "$RISK_PORT"; do
  if curl -s -o /dev/null "http://127.0.0.1:$p/" 2>/dev/null; then
    echo "Port $p is already in use (perhaps make demo is running). Stop it first." >&2
    exit 1
  fi
done
[ -n "${APCA_API_KEY_ID:-}" ] && [ -n "${APCA_API_SECRET_KEY:-}" ] || echo "Note: Alpaca keys are not set, so stock prices will not be recorded. Run scripts/keys.sh once to save them."
[ -n "${FRED_API_KEY:-}" ] || echo "Note: FRED_API_KEY is not set, so economic data stays NOT AVAILABLE."
[ -n "${SEC_USER_AGENT:-}" ] || echo "Note: SEC_USER_AGENT is not set, so SEC filings are not fetched."

mkdir -p "$WORK" "$WORK/logs"
if [ -d ui/node_modules ]; then (cd ui && npm run --silent build > /dev/null); fi

"$PY" -m candleisgreen.risk.service --port "$RISK_PORT" --state-dir "$WORK/risk" > "$WORK/logs/risk.log" 2>&1 &
RISK=$!
"$PY" -m candleisgreen.api --workdir "$WORK" --risk-url "http://127.0.0.1:$RISK_PORT" --port "$PORT" > "$WORK/logs/api.log" 2>&1 &
API=$!
"$PY" -m candleisgreen.scheduler serve --workdir "$WORK" --data-only --refresh-now > "$WORK/logs/scheduler.log" 2>&1 &
SCHED=$!
trap 'kill $RISK $API $SCHED 2>/dev/null || true; echo; echo "Stopped."' EXIT INT TERM

for _ in $(seq 1 60); do curl -sf "http://127.0.0.1:$PORT/api/status" > /dev/null && break; sleep 1; done
echo
echo "CandleIsGreen is running on live data from $WORK"
echo "  Open http://127.0.0.1:$PORT"
echo "  Logs: $WORK/logs (the scheduler log shows each data job as it runs)"
echo "  Press Ctrl+C to stop."
wait

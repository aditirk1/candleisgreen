#!/usr/bin/env bash
# Stops every CandleIsGreen process on this computer: the website, the risk service and the scheduler.
# Useful when a Terminal window was closed without Ctrl+C and the programs kept running.
set -uo pipefail
PATTERN='candleisgreen\.(api|risk\.service|scheduler)'
pids=$(pgrep -f "$PATTERN" || true)
if [ -z "$pids" ]; then
  echo "CandleIsGreen is not running."
  exit 0
fi
echo "Stopping CandleIsGreen (process $(echo $pids | tr ' ' ','))."
kill $pids 2>/dev/null || true
for _ in $(seq 1 10); do
  pgrep -f "$PATTERN" > /dev/null || { echo "Stopped."; exit 0; }
  sleep 1
done
kill -9 $(pgrep -f "$PATTERN") 2>/dev/null || true
echo "Stopped."

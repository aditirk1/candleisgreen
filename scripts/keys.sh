#!/usr/bin/env bash
# Saves your API keys once, outside the repository, so updates never touch them.
#   File: ~/.config/candleisgreen/keys.env (only your user can read it)
# Run again any time to change a key. Press Enter at a prompt to keep the saved value.
# scripts/keys.sh --check shows which keys are saved and loaded, without showing values.
# Typed keys are hidden and never printed. Nothing here is sent anywhere.
set -euo pipefail
FILE="${CANDLE_KEYS_FILE:-$HOME/.config/candleisgreen/keys.env}"
NAMES="APCA_API_KEY_ID APCA_API_SECRET_KEY FRED_API_KEY SEC_USER_AGENT OANDA_PRACTICE_TOKEN OANDA_PRACTICE_ACCOUNT_ID"

# Values are saved in single quotes, so a value with spaces (the SEC contact) loads as one value.
current() {
  local v
  v="$(grep -E "^$1=" "$FILE" 2>/dev/null | tail -1 | cut -d= -f2- || true)"
  if [ "${v#\'}" != "$v" ] && [ "${v%\'}" != "$v" ]; then v="${v#\'}"; v="${v%\'}"; v="${v//\'\\\'\'/\'}"; fi
  printf '%s' "$v"
}
quote() { printf "'%s'" "${1//\'/\'\\\'\'}"; }

# scripts/keys.sh --check: which keys are saved in the file, and which this terminal has loaded.
# Prints SET or NOT SET only, never a value. Works the same from zsh or bash.
if [ "${1:-}" = "--check" ]; then
  [ -f "$FILE" ] && echo "Saved file: $FILE" || echo "Saved file: none yet at $FILE. Run scripts/keys.sh"
  printf '%-28s %-10s %s\n' "Key" "In file" "In this terminal"
  for k in $NAMES; do
    saved="NOT SET"
    [ -n "$(current "$k")" ] && saved="SET"
    loaded="NOT SET"
    [ -n "$(printenv "$k" || true)" ] && loaded="SET"
    printf '%-28s %-10s %s\n' "$k" "$saved" "$loaded"
  done
  echo "Saved but not in this terminal: open a new terminal, or run: source ~/.zshrc"
  exit 0
fi
mkdir -p "$(dirname "$FILE")"
chmod 700 "$(dirname "$FILE")"
touch "$FILE"
chmod 600 "$FILE"


ask() {  # name, description, hidden(1/0)
  local name="$1" desc="$2" hidden="$3" old new
  old="$(current "$name")"
  if [ -n "$old" ]; then printf '%s (%s) [saved, Enter keeps it]: ' "$desc" "$name"; else printf '%s (%s) [Enter skips]: ' "$desc" "$name"; fi
  if [ "$hidden" = 1 ]; then read -rs new; echo; else read -r new; fi
  [ -n "$new" ] || new="$old"
  printf '%s=%s\n' "$name" "$(quote "$new")" >> "$FILE.new"
}

: > "$FILE.new"
chmod 600 "$FILE.new"
echo "# CandleIsGreen keys. Written by scripts/keys.sh. Never commit or share this file." >> "$FILE.new"
ask APCA_API_KEY_ID "Alpaca paper key ID" 0
ask APCA_API_SECRET_KEY "Alpaca paper secret key" 1
ask FRED_API_KEY "FRED API key" 1
ask SEC_USER_AGENT "SEC contact, for example: CandleIsGreen research you@example.com" 0
ask OANDA_PRACTICE_TOKEN "OANDA practice token" 1
ask OANDA_PRACTICE_ACCOUNT_ID "OANDA practice account ID" 0
mv "$FILE.new" "$FILE"
echo "Saved to $FILE"

# Load the file in every new terminal, so one-off commands see the keys too.
RC="$HOME/.zshrc"
[ "${SHELL##*/}" = "bash" ] && RC="$HOME/.bashrc"
LINE="[ -f \"$FILE\" ] && set -a && . \"$FILE\" && set +a   # CandleIsGreen keys"
if grep -qF "# CandleIsGreen keys" "$RC" 2>/dev/null; then
  echo "$RC already loads it."
else
  printf 'Load these keys in every new terminal by adding one line to %s? [y/N] ' "$RC"
  read -r yn
  if [ "$yn" = y ] || [ "$yn" = Y ]; then
    printf '\n%s\n' "$LINE" >> "$RC"
    echo "Added. Open a new terminal, or run: source $RC"
  else
    echo "Not added. make live still loads the file by itself."
  fi
fi

#!/usr/bin/env bash
# Saves your API keys once, outside the repository, so updates never touch them.
#   File: ~/.config/candleisgreen/keys.env (only your user can read it)
# Run again any time to change a key. Press Enter at a prompt to keep the saved value.
# Typed keys are hidden and never printed. Nothing here is sent anywhere.
set -euo pipefail
FILE="${CANDLE_KEYS_FILE:-$HOME/.config/candleisgreen/keys.env}"
mkdir -p "$(dirname "$FILE")"
chmod 700 "$(dirname "$FILE")"
touch "$FILE"
chmod 600 "$FILE"

current() { grep -E "^$1=" "$FILE" 2>/dev/null | tail -1 | cut -d= -f2- || true; }

ask() {  # name, description, hidden(1/0)
  local name="$1" desc="$2" hidden="$3" old new
  old="$(current "$name")"
  if [ -n "$old" ]; then printf '%s (%s) [saved, Enter keeps it]: ' "$desc" "$name"; else printf '%s (%s) [Enter skips]: ' "$desc" "$name"; fi
  if [ "$hidden" = 1 ]; then read -rs new; echo; else read -r new; fi
  [ -n "$new" ] || new="$old"
  printf '%s=%s\n' "$name" "$new" >> "$FILE.new"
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

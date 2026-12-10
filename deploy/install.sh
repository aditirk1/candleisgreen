#!/usr/bin/env bash
# Installs CandleIsGreen as always-on services on Ubuntu 24.04 (a cloud VM, or a small computer at home).
# Run from the repository folder:  sudo deploy/install.sh
# Safe to run again after `git pull`: it updates the code and restarts the services.
# Dry run, changing nothing outside the given folder:  deploy/install.sh --dry-run /some/folder
#
# What it sets up: the risk service, the API with the website (on 127.0.0.1 only, reached through an
# SSH tunnel, never open to the internet), the data-only scheduler (never the order jobs), and a daily
# backup. Secrets live in /etc/candleisgreen/candleisgreen.env, readable by root only. Paper and
# simulation only: nothing here can place a live order.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
UNITS="candleisgreen-risk.service candleisgreen-api.service candleisgreen-scheduler.service candleisgreen-backup.service candleisgreen-backup.timer"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/candleisgreen}"
ENV_FILE=/etc/candleisgreen/candleisgreen.env

render() {  # render <out-dir> <user>
  mkdir -p "$1"
  for u in $UNITS; do
    sed -e "s#@USER@#$2#g" -e "s#@DIR@#$REPO#g" -e "s#@BACKUP@#$BACKUP_DIR#g" "$REPO/deploy/systemd/$u" > "$1/$u"
  done
}

if [ "${1:-}" = "--dry-run" ]; then
  render "${2:?give an output folder}" "${SUDO_USER:-$(id -un)}"
  echo "Rendered $UNITS into $2"
  exit 0
fi

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo: sudo deploy/install.sh" >&2; exit 1; }
RUN_AS="${SUDO_USER:?run with sudo from your own account, not as root directly}"
. /etc/os-release
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' || {
  echo "Python 3.12 or newer is needed. Ubuntu 24.04 has it. This system has $(python3 --version)." >&2; exit 1; }

echo "1/6 System packages"
apt-get update -qq
apt-get install -y -qq python3-venv python3-pip git curl ca-certificates xz-utils > /dev/null

echo "2/6 Node.js 22 for building the website"
if ! command -v node > /dev/null || [ "$(node -p 'process.versions.node.split(".")[0]')" -lt 20 ]; then
  case "$(uname -m)" in x86_64) ARCH=x64 ;; aarch64) ARCH=arm64 ;; *) echo "Unsupported CPU $(uname -m)" >&2; exit 1 ;; esac
  BASE=https://nodejs.org/dist/latest-v22.x
  FILE="$(curl -fsSL "$BASE/SHASUMS256.txt" | awk -v a="linux-$ARCH.tar.xz" '$2 ~ a"$" {print $2}')"
  curl -fsSL -o "/tmp/$FILE" "$BASE/$FILE"
  (cd /tmp && curl -fsSL "$BASE/SHASUMS256.txt" | grep " $FILE\$" | sha256sum -c -)
  rm -rf /opt/node22 && mkdir -p /opt/node22 && tar -xJf "/tmp/$FILE" -C /opt/node22 --strip-components=1
  ln -sf /opt/node22/bin/node /usr/local/bin/node && ln -sf /opt/node22/bin/npm /usr/local/bin/npm && ln -sf /opt/node22/bin/npx /usr/local/bin/npx
fi

echo "3/6 Python environment and the website"
sudo -u "$RUN_AS" bash -c "cd '$REPO' && python3 -m venv .venv && .venv/bin/pip install -q --upgrade pip && .venv/bin/pip install -q -e ."
sudo -u "$RUN_AS" bash -c "cd '$REPO/ui' && npm ci --silent && npm run --silent build > /dev/null"
sudo -u "$RUN_AS" mkdir -p "$REPO/var/live"

echo "4/6 Secrets file"
mkdir -p /etc/candleisgreen && chmod 700 /etc/candleisgreen
if [ ! -f "$ENV_FILE" ]; then
  cat > "$ENV_FILE" <<'ENV'
# CandleIsGreen secrets. Read by the services at start. Never commit this file.
# After editing: sudo systemctl restart candleisgreen-risk candleisgreen-api candleisgreen-scheduler
APCA_API_KEY_ID=
APCA_API_SECRET_KEY=
FRED_API_KEY=
SEC_USER_AGENT=CandleIsGreen research your_email@example.com
OANDA_PRACTICE_TOKEN=
OANDA_PRACTICE_ACCOUNT_ID=
ENV
fi
chmod 600 "$ENV_FILE"

echo "5/6 Swap for small machines"
if [ "$(awk '/MemTotal/ {print $2}' /proc/meminfo)" -lt 2000000 ] && ! swapon --show | grep -q .; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap -q /swapfile && swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo "6/6 Services"
mkdir -p "$BACKUP_DIR" && chown "$RUN_AS" "$BACKUP_DIR"
render /etc/systemd/system "$RUN_AS"
systemctl daemon-reload
systemctl enable -q candleisgreen-risk candleisgreen-api candleisgreen-scheduler candleisgreen-backup.timer
systemctl restart candleisgreen-risk candleisgreen-api candleisgreen-scheduler
systemctl start candleisgreen-backup.timer

echo
echo "Installed. Status:"
systemctl --no-pager --lines=0 status candleisgreen-risk candleisgreen-api candleisgreen-scheduler | grep -E '●|Active:'
echo
grep -q '^APCA_API_KEY_ID=$' "$ENV_FILE" && echo "Next: put your keys in $ENV_FILE (sudo nano $ENV_FILE), then restart the services."
echo "Website: from your Mac run  ssh -L 8000:127.0.0.1:8000 $RUN_AS@<this machine>  and open http://127.0.0.1:8000"
echo "Logs:    journalctl -u candleisgreen-scheduler -f"

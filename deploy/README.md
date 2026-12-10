# Running CandleIsGreen without your Mac

The system needs one machine that is always on. Everything here is free of monthly fees.
It runs the data collection, the website and daily backups. It does not run the jobs that decide,
send or cancel orders (the scheduler runs with `--data-only`). Continuous trading runs with `make trade`
on whichever computer runs it, and only while that computer is awake. Paper and simulation only.

## Where to run it

| Option | Cost | Fit |
| --- | --- | --- |
| A small computer at home that stays on (a Raspberry Pi 5 with 8 GB, or any old PC), running Ubuntu Server 24.04 | One-time purchase, no monthly fee | Most reliable. Nothing can reclaim it, and it has more memory than the free cloud machines |
| Google Cloud free tier: one e2-micro in us-west1, us-central1 or us-east1, 30 GB standard disk | Free within the limits. A billing account is required | Works, but small: 1 GB of memory (the installer adds 2 GB of swap) and 30 GB of disk. Set a budget alert of 1 USD. Check the first week's bill: an external IPv4 address may be charged, and Google's free tier page does not say it is free |
| Oracle Cloud Always Free (Ampere A1, 2 OCPUs and 12 GB) | Free | Not recommended. Oracle reclaims an Always Free machine when CPU, network and memory all stay under 20% for 7 days, which describes this system most of the day. The project does not generate fake load to avoid that rule |

Sources, read 2026-12-05: Oracle Always Free resources (docs.oracle.com, "Always Free Resources"),
Google Cloud Free Tier (docs.cloud.google.com/free/docs/free-cloud-features).

## Install

On the machine, logged in as your own user (Ubuntu 24.04):

```
git clone https://github.com/aditirk1/candleisgreen.git
cd candleisgreen
git checkout multi-asset-research    # until the pull requests are merged
sudo deploy/install.sh
sudo nano /etc/candleisgreen/candleisgreen.env      # paste your keys
sudo systemctl restart candleisgreen-risk candleisgreen-api candleisgreen-scheduler
```

If you already saved your keys on the Mac with `scripts/keys.sh`, copy that file instead of typing them.
From the Mac: `scp ~/.config/candleisgreen/keys.env you@server:keys.env`. Then on the server:
`sudo install -m 600 -o root -g root keys.env /etc/candleisgreen/candleisgreen.env && rm keys.env`,
and restart the three services.

The repository is private, so `git clone` needs access. The simplest is a read-only deploy key:
`ssh-keygen -t ed25519 -f ~/.ssh/candleisgreen`, add the `.pub` file under the repository's
Settings, Deploy keys, then clone with `git clone git@github.com:aditirk1/candleisgreen.git`.

## Move your existing data from the Mac

Stop `make live` on the Mac first (Ctrl+C), then from the Mac:

```
ssh you@server 'sudo systemctl stop candleisgreen-scheduler candleisgreen-api candleisgreen-risk'
rsync -a var/live/ you@server:candleisgreen/var/live/
ssh you@server 'sudo systemctl start candleisgreen-risk candleisgreen-api candleisgreen-scheduler'
```

Run only one collector at a time. Do not keep `make live` running on the Mac as well.

## Open the website

The website listens on 127.0.0.1 only and has no login, so it is never opened to the internet.
Reach it through an SSH tunnel from the Mac:

```
ssh -L 8000:127.0.0.1:8000 you@server
```

Then open http://127.0.0.1:8000. The top bar shows "Live data: var/live".

## Day to day

| Task | Command on the server |
| --- | --- |
| Status | `systemctl status candleisgreen-api candleisgreen-scheduler candleisgreen-risk` |
| Scheduler log, live | `journalctl -u candleisgreen-scheduler -f` |
| Coverage | `.venv/bin/python -m candleisgreen.jobs coverage --workdir var/live` |
| Update after `git pull` | `sudo deploy/install.sh` |
| Restart after editing keys | `sudo systemctl restart candleisgreen-risk candleisgreen-api candleisgreen-scheduler` |
| Restart after changing the mode | Same command. The mode is `execution.mode` in `config/default.yaml`, and the website warns when the scheduler runs a different one |
| Price history from 2016, once | `sudo -u $USER bash -c 'set -a; . /etc/candleisgreen/candleisgreen.env; .venv/bin/python -m candleisgreen.jobs backfill --workdir var/live'` |
| Read-only paper account check | `sudo -u $USER bash -c 'set -a; . /etc/candleisgreen/candleisgreen.env; .venv/bin/python -m candleisgreen.broker.paper_check --workdir var/live'` |

## Backups

Every day at 03:30 UTC a consistent copy of `var/live` goes to `/var/backups/candleisgreen`, and the
newest 7 are kept. A backup on the same machine does not survive losing the machine, so copy them off
it now and then, for example from the Mac:

```
rsync -a you@server:/var/backups/candleisgreen/ ~/candleisgreen-backups/
```

To restore: stop the three services, copy one backup folder's contents into `var/live`, start them.

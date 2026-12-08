"""Kenneth French data library: daily Fama-French five factors and momentum.

Reporting input only, for factor attribution of returns that already happened. No model, signal
or order reads it, so it never enters the point-in-time store. The files carry a copyright notice
and no license text (config/licenses.yaml, french_library). The library rebuilds each file from a
new CRSP vintage about monthly, and earlier values can change, so the cache keeps the vintage line.
"""
from __future__ import annotations

import io
import json
import re
import urllib.request
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

import pandas as pd

from ..core.config import AppConfig
from ..core.timeutil import ensure_utc, iso_utc

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "french"
HOST = "mba.tuck.dartmouth.edu"
CACHE = "factors"
_ROW = re.compile(r"^\s*(\d{8})\s*,")
_VINTAGE = re.compile(r"created by using the (\d{6}) CRSP database", re.I)


def parse(text: str) -> tuple[pd.DataFrame, Optional[str]]:
    """The daily table at the top of a library CSV, in decimals, indexed by date. Stops at the first
    blank line after the rows, where annual or other tables would start. Returns (table, CRSP vintage)."""
    header, rows = None, []
    for line in text.splitlines():
        if _ROW.match(line):
            rows.append([c.strip() for c in line.split(",")])
        elif rows:
            break
        elif line.startswith(",") and header is None:
            header = [c.strip() for c in line.split(",")[1:]]
    if header is None or not rows:
        raise ValueError("no daily table found")
    df = pd.DataFrame([r[1:] for r in rows], columns=header, index=pd.to_datetime([r[0] for r in rows], format="%Y%m%d"))
    df = df.apply(pd.to_numeric, errors="coerce")
    df = df.mask(df <= -99.99) / 100.0  # the library writes -99.99 for missing values
    df.index = df.index.date
    df.columns = ["Mom" if c.strip().lower() in ("mom", "umd") else c for c in df.columns]
    m = _VINTAGE.search(text)
    return df, m.group(1) if m else None


def _download(url: str, timeout: float = 60) -> bytes:
    if f"//{HOST}/" not in url:
        raise ValueError(f"only {HOST} is allowed for factor files")
    req = urllib.request.Request(url, headers={"User-Agent": "CandleIsGreen research client"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _csv_from_zip(blob: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(".csv"))
        return z.read(name).decode("latin-1")


def fetch(cfg: AppConfig, fake: bool, get: Callable[[str], bytes] = _download) -> tuple[pd.DataFrame, list[str]]:
    """Join the configured files on date. Fake mode reads the fixtures (documented shape, invented values)."""
    frames, vintages = [], []
    for name in cfg.analytics.factors.files:
        if fake:
            text = (FIXTURES / name.replace(".zip", ".csv")).read_text(encoding="latin-1")
        else:
            text = _csv_from_zip(get(f"{cfg.analytics.factors.base_url}/{name}"))
        df, vintage = parse(text)
        frames.append(df)
        vintages.append(vintage or "unknown")
    joined = pd.concat(frames, axis=1, join="inner")
    return joined.loc[:, ~joined.columns.duplicated()], vintages


def load(workdir: Path) -> Optional[tuple[pd.DataFrame, dict]]:
    """The cached table and its metadata, or None when nothing was downloaded yet."""
    d = workdir / CACHE
    if not (d / "ff_daily.csv").exists():
        return None
    df = pd.read_csv(d / "ff_daily.csv", index_col=0, parse_dates=True)
    df.index = df.index.date
    return df, json.loads((d / "meta.json").read_text())


def refresh(workdir: Path, now: datetime, cfg: AppConfig, fake: bool,
            get: Callable[[str], bytes] = _download) -> dict:
    """Download again when the cache is older than `analytics.factors.refresh_after_days`."""
    now = ensure_utc(now)
    cached = load(workdir)
    if cached and not fake:
        fetched = datetime.fromisoformat(cached[1]["fetched_at"])
        if now - fetched < timedelta(days=cfg.analytics.factors.refresh_after_days):
            return {"ran": False, "reason": "factor data is recent", "data_through": cached[1]["data_through"]}
    df, vintages = fetch(cfg, fake, get)
    d = workdir / CACHE
    d.mkdir(parents=True, exist_ok=True)
    df.to_csv(d / "ff_daily.csv")
    meta = {"fetched_at": iso_utc(now), "files": list(cfg.analytics.factors.files), "crsp_vintages": vintages,
            "data_through": max(df.index).isoformat(), "first": min(df.index).isoformat(),
            "license": cfg.analytics.factors.license, "fake": fake,
            "use": "Factor attribution of past returns. Never a trading input"}
    (d / "meta.json").write_text(json.dumps(meta, indent=1))
    return {"ran": True, "rows": int(len(df)), "data_through": meta["data_through"], "crsp_vintages": vintages}

"""Run the workstation API on localhost: python -m candleisgreen.api --workdir var/demo --risk-url http://127.0.0.1:8765"""
import argparse
from pathlib import Path

import uvicorn

from ..core.config import load_config
from .app import create_app

parser = argparse.ArgumentParser()
parser.add_argument("--workdir", default="var/demo")
parser.add_argument("--risk-url", default="http://127.0.0.1:8765")
parser.add_argument("--port", type=int, default=8000)
args = parser.parse_args()
cfg = load_config()                 # the mode is execution.mode in config/default.yaml, the same file the scheduler reads
uvicorn.run(create_app(Path(args.workdir), args.risk_url, cfg), host="127.0.0.1", port=args.port, log_level="warning")

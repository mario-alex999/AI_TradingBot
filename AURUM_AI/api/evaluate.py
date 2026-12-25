"""Vercel entry point for the one slow call: POST /api/v1/orchestration/worker/strategy-evaluation.

The same FastAPI app as api/index.py, deployed as a second function so this path may run 300 seconds (vercel.json)
while every other request keeps the 60-second limit. A Module 05 backtest replays the decision engine hour by hour
over stored history, which does not fit inside the 60-second worker tick. vercel.json rewrites only that path here.
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from index import app  # noqa: E402,F401 - Vercel serves the module-level ``app``

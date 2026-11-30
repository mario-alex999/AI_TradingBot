"""Server-sent event streams that fit serverless hosting.

On a resident server a stream can stay open for hours. A serverless function (Vercel) is stopped after its time limit
(60 s on the Hobby plan), which logs a timeout error and bills the whole minute for every open dashboard tab. So each
stream ends itself after ``SSE_MAX_SECONDS`` and tells the browser how long to wait before it reconnects (``retry:``).
``EventSource`` reconnects on its own and sends ``Last-Event-ID``, which the streams honour, so no event is missed.

``SSE_MAX_SECONDS``: unset means 25 s on Vercel (where ``VERCEL`` is set) and no limit elsewhere; ``0`` means no limit.
The page also polls, so a gap between two connections only delays an update, never loses it.
"""
from __future__ import annotations

import os
import time
from typing import Any

SERVERLESS_DEFAULT_SECONDS = 25.0
RETRY_MS = 3000             # reconnect delay after a dropped connection on a resident server
SERVERLESS_RETRY_MS = 20000  # reconnect delay after a stream ended itself (keeps function time low)


def max_seconds() -> float:
    raw = os.environ.get("SSE_MAX_SECONDS")
    if raw is not None and raw.strip():
        try:
            return max(0.0, float(raw))
        except ValueError:
            return 0.0
    return SERVERLESS_DEFAULT_SECONDS if os.environ.get("VERCEL") else 0.0


class Window:
    """How long the current stream may stay open."""

    def __init__(self, limit: float | None = None, clock: Any = time.monotonic) -> None:
        self.limit = max_seconds() if limit is None else limit
        self._clock = clock
        self._start = clock()

    @property
    def retry_line(self) -> str:
        return f"retry: {SERVERLESS_RETRY_MS if self.limit else RETRY_MS}\n\n"

    def expired(self) -> bool:
        return bool(self.limit) and self._clock() - self._start >= self.limit


def resume_after(request: Any, after: int | None) -> int | None:
    """``?after=`` when given, otherwise the ``Last-Event-ID`` header the browser sends when it reconnects."""
    if after is not None:
        return after
    raw = (request.headers.get("last-event-id") or "").strip()
    return int(raw) if raw.isdigit() else None

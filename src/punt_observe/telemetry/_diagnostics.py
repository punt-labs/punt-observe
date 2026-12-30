"""Rate-limit fixed, metadata-only failure diagnostics outside telemetry."""

from __future__ import annotations

import logging
import threading
import time
from contextlib import suppress
from typing import Self, final

logger = logging.getLogger(__name__)


@final
class _DiagnosticLimiter:
    """Own the process's one bounded-rate diagnostic channel."""

    _lock: threading.RLock
    _last: float

    def __new__(cls) -> Self:
        self = super().__new__(cls)
        self.reset_after_fork()
        return self

    def reset_after_fork(self) -> None:
        """Replace inherited diagnostic synchronization and reset rate limiting."""
        self._lock = threading.RLock()
        self._last = float("-inf")

    def warn(self, reason: str) -> None:
        """Emit a bounded-rate reason code, never failed payloads or exceptions."""
        now = time.monotonic()
        with self._lock:
            if now - self._last < 60:
                return
            self._last = now
        with suppress(Exception):
            logger.warning("Telemetry dropped: %s", reason)


_limiter = _DiagnosticLimiter()
reset_after_fork = _limiter.reset_after_fork
warn = _limiter.warn

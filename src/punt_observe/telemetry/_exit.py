"""Bound process-exit flushing through one registry and prestarted daemons."""

from __future__ import annotations

import atexit
import threading
import time
from collections.abc import Callable
from typing import Self, final

from punt_observe.telemetry._diagnostics import warn

_TIMEOUT_S = 2.0


class ExitFlush:
    """Retain pending providers and prepare cleanup before Python stops threads."""

    _shutdown: Callable[[float], None]
    _ready: threading.Event
    _done: threading.Event
    _cancelled: bool
    _deadline: float
    _thread: threading.Thread
    _registry: _ExitRegistry

    def __new__(cls, shutdown: Callable[[float], None]) -> Self:
        self = super().__new__(cls)
        self._shutdown = shutdown
        self._registry = _registry
        self._ready = threading.Event()
        self._done = threading.Event()
        self._cancelled = False
        self._deadline = 0.0
        self._thread = threading.Thread(
            target=self._run, name="punt-observe-exit", daemon=True
        )
        if not self._registry.admit(self):
            self._cancelled = True
            self._done.set()
            return self
        try:
            self._thread.start()
        except BaseException:
            self.cancel()
            self._done.set()
            raise
        return self

    def _run(self) -> None:
        self._ready.wait()
        try:
            if not self._cancelled:
                self._shutdown(max(0.0, self._deadline - time.monotonic()))
        except BaseException:
            warn("exit_flush_failed")
        finally:
            self._done.set()

    def cancel(self) -> None:
        """Forget explicit shutdown and release its unused exit worker."""
        self._registry.discard(self)
        self._cancelled = True
        self._ready.set()

    def request(self, deadline: float) -> None:
        """Wake an already-started daemon without creating a thread at atexit."""
        self._deadline = deadline
        self._ready.set()

    def wait(self, deadline: float) -> None:
        """Wait only for the remainder of the shared process-exit budget."""
        self._done.wait(max(0.0, deadline - time.monotonic()))


@final
class _ExitRegistry:
    """Own the flushes pending at process exit."""

    _lock: threading.Lock
    _pending: set[ExitFlush]
    _exiting: bool

    def __new__(cls) -> Self:
        self = super().__new__(cls)
        self.reset_after_fork()
        return self

    def reset_after_fork(self) -> None:
        """Discard parent-only work without touching inherited synchronization."""
        self._lock = threading.Lock()
        self._pending = set()
        self._exiting = False

    def admit(self, task: ExitFlush) -> bool:
        """Retain a pending flush, unless the process is already exiting."""
        with self._lock:
            if self._exiting:
                return False
            self._pending.add(task)
            return True

    def discard(self, task: ExitFlush) -> None:
        """Forget a flush that no longer needs to run at exit."""
        with self._lock:
            self._pending.discard(task)

    def shutdown_at_exit(self) -> None:
        """Run every pending flush within one shared time budget."""
        deadline = time.monotonic() + _TIMEOUT_S
        if not self._lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
            return
        try:
            self._exiting = True
            pending = tuple(self._pending)
            self._pending.clear()
        finally:
            self._lock.release()
        for task in pending:
            task.request(deadline)
        for task in pending:
            task.wait(deadline)


_registry = _ExitRegistry()
reset_after_fork = _registry.reset_after_fork
atexit.register(_registry.shutdown_at_exit)

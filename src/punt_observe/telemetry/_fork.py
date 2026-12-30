"""Reset live private telemetry through one process-wide child hook."""

from __future__ import annotations

import os
import threading
from typing import TYPE_CHECKING, Self, final
from weakref import WeakSet

from punt_observe.telemetry._diagnostics import reset_after_fork as reset_diagnostics
from punt_observe.telemetry._diagnostics import warn
from punt_observe.telemetry._exit import reset_after_fork as reset_exit

if TYPE_CHECKING:
    from punt_observe.telemetry._ports import ForkAware


@final
class _ForkRegistry:
    """Own the live instances to reset in a forked child."""

    _instances: WeakSet[ForkAware]
    _lock: threading.Lock

    def __new__(cls) -> Self:
        self = super().__new__(cls)
        self._instances = WeakSet()
        self._lock = threading.Lock()
        return self

    def register(self, instance: ForkAware) -> None:
        """Weakly track a live instance without adding another process-wide hook."""
        with self._lock:
            self._instances.add(instance)

    def unregister(self, instance: ForkAware) -> None:
        """Stop resetting an instance that no longer needs it after a fork."""
        with self._lock:
            self._instances.discard(instance)

    def after_fork(self) -> None:
        """Reset shared synchronization, then every live instance."""
        self._lock = threading.Lock()
        reset_diagnostics()
        reset_exit()
        for instance in tuple(self._instances):
            try:
                instance.reset_after_fork()
            except Exception:
                warn("fork_reset_failed")


_registry = _ForkRegistry()
register = _registry.register
unregister = _registry.unregister
os.register_at_fork(after_in_child=_registry.after_fork)

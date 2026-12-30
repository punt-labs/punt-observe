"""State what instrumentation needs from the machine it runs on."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from opentelemetry.metrics import Meter
    from opentelemetry.trace import Tracer

    from punt_observe.telemetry.config import ExporterFactory, TelemetryConfig
    from punt_observe.telemetry.schema import IdentifierHash


class ForkAware(Protocol):
    """An object a forked child must reset."""

    def reset_after_fork(self) -> None:
        """Replace state inherited from the parent."""
        ...


class Pipeline(Protocol):
    """Private providers that receive validated signals."""

    @property
    def tracer(self) -> Tracer:
        """Start validated spans."""
        ...

    @property
    def meter(self) -> Meter:
        """Create validated instruments."""
        ...

    def activate(self) -> None:
        """Retain emitted data until shutdown."""
        ...

    def shutdown(self, timeout_s: float = 2.0) -> None:
        """Flush and stop within the deadline."""
        ...


class Host(Protocol):
    """The process and machine around one instrumented tool."""

    def resolve(self, tool: str, config: TelemetryConfig) -> TelemetryConfig:
        """Apply the controls of this process; raise to prevent capture."""
        ...

    def capture(
        self,
        tool: str,
        config: TelemetryConfig,
        exporter_factory: ExporterFactory | None,
    ) -> Pipeline:
        """Open the private pipeline for enabled capture."""
        ...

    def register(self, owner: ForkAware) -> None:
        """Reset the owner in a forked child."""
        ...

    def unregister(self, owner: ForkAware) -> None:
        """Stop resetting the owner after fork."""
        ...

    def warn(self, reason: str) -> None:
        """Report a fixed failure reason, rate limited."""
        ...

    def hash_identifier(self, value: str) -> IdentifierHash:
        """Derive a salted identifier."""
        ...

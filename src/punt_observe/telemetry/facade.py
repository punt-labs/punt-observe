"""Expose failure-isolated instrumentation connected to this process."""

from __future__ import annotations

from collections.abc import Sequence

from punt_observe.telemetry._local_host import LocalHost
from punt_observe.telemetry.api import Observer
from punt_observe.telemetry.config import ExporterFactory, TelemetryConfig
from punt_observe.telemetry.schema import SignalSchema

_DEFAULT_CONFIG = TelemetryConfig()


class Telemetry(Observer):
    """Observe closed-schema signals without changing the caller's result."""

    _host = LocalHost()


class NoopTelemetry(Telemetry):
    """Provide the facade without creating stores, providers or workers."""


def open_telemetry(
    tool: str,
    schemas: Sequence[SignalSchema] = (),
    config: TelemetryConfig = _DEFAULT_CONFIG,
    *,
    exporter_factory: ExporterFactory | None = None,
) -> Telemetry:
    """Open failure-isolated capture, or a resource-free disabled facade."""
    try:
        effective = config.under(tool, LocalHost().environment())
    except Exception:
        effective = TelemetryConfig(enabled=False)
    cls = Telemetry if effective.enabled else NoopTelemetry
    return cls(tool, schemas, effective, exporter_factory=exporter_factory)

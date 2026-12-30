"""Resolve capture controls without making network export implicit."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Literal

from punt_observe._tool_name import require_tool_name

if TYPE_CHECKING:
    from opentelemetry.sdk.metrics.export import MetricExporter
    from opentelemetry.sdk.trace.export import SpanExporter

type ExporterFactory = Callable[[str], tuple[SpanExporter, MetricExporter]]

_OFF = frozenset({"off", "0", "false", "no"})


@dataclass(frozen=True, slots=True)
class TelemetryConfig:
    """Configure bounded retention and explicit network-export consent.

    Raises:
        ValueError: Retention is unlimited, out of bounds or exporter unknown.
    """

    enabled: bool = True
    retention_days: int = 90
    exporter: Literal["sqlite", "otlp"] = "sqlite"
    otlp_endpoint: str | None = None
    otlp_consent: bool = False
    exporter_factory: ExporterFactory | None = field(
        default=None, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if type(self.retention_days) is not int or not 1 <= self.retention_days <= 3650:
            raise ValueError("retention must be 1..3650 days")
        if self.exporter not in ("sqlite", "otlp"):
            raise ValueError("unknown exporter")

    def under(self, tool: str, environment: Mapping[str, str]) -> TelemetryConfig:
        """Apply any-off-wins controls and require config-only network consent.

        Raises:
            ValueError: The tool name is not a bounded lowercase slug.
        """
        prefix = require_tool_name(tool).upper().replace("-", "_")
        enabled = self.enabled and not any(
            environment.get(key, "").strip().lower() in _OFF
            for key in ("PUNT_TELEMETRY", f"{prefix}_TELEMETRY")
        )
        endpoint = environment.get("PUNT_TELEMETRY_OTLP_ENDPOINT", self.otlp_endpoint)
        selected = environment.get("PUNT_TELEMETRY_EXPORTER", self.exporter)
        exporter: Literal["sqlite", "otlp"] = (
            "otlp"
            if selected == "otlp" and self.otlp_consent and endpoint
            else "sqlite"
        )
        return replace(self, enabled=enabled, exporter=exporter, otlp_endpoint=endpoint)

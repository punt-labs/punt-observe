"""Connect instrumentation to this process: environment, providers and salt."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, final

from punt_observe.telemetry._diagnostics import warn
from punt_observe.telemetry._fork import register, unregister
from punt_observe.telemetry.providers import Providers
from punt_observe.telemetry.salt import hash_identifier

if TYPE_CHECKING:
    from punt_observe.telemetry._ports import ForkAware
    from punt_observe.telemetry.config import ExporterFactory, TelemetryConfig
    from punt_observe.telemetry.schema import IdentifierHash


@final
class LocalHost:
    """Serve one process from its environment and private files."""

    __slots__ = ()

    def resolve(self, tool: str, config: TelemetryConfig) -> TelemetryConfig:
        """Apply the environment switches to a process that has a home.

        Raises:
            RuntimeError: There is no home directory, so nothing may be captured.
            ValueError: The tool name is unsafe.
        """
        Path.home()
        return config.under(tool, os.environ)

    def capture(
        self,
        tool: str,
        config: TelemetryConfig,
        exporter_factory: ExporterFactory | None,
    ) -> Providers:
        """Open private providers for enabled capture."""
        return Providers(tool, config, exporter_factory)

    def register(self, owner: ForkAware) -> None:
        """Reset the owner in a forked child."""
        register(owner)

    def unregister(self, owner: ForkAware) -> None:
        """Stop resetting the owner after fork."""
        unregister(owner)

    def warn(self, reason: str) -> None:
        """Report a fixed failure reason, rate limited."""
        warn(reason)

    def hash_identifier(self, value: str) -> IdentifierHash:
        """Derive a salted identifier."""
        return hash_identifier(value)

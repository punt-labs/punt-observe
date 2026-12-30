"""The telemetry decisions run against a host that is not this machine."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, cast, get_type_hints
from unittest.mock import Mock

import pytest

from punt_observe.telemetry import Telemetry, open_telemetry
from punt_observe.telemetry.api import Observer
from punt_observe.telemetry.config import TelemetryConfig

if TYPE_CHECKING:
    from punt_observe.telemetry._ports import Host


class _Host:
    def __init__(self, environment: Mapping[str, str]) -> None:
        self._environment = environment
        self.captures: list[str] = []
        self.warnings: list[str] = []

    def resolve(self, tool: str, config: TelemetryConfig) -> TelemetryConfig:
        return config.under(tool, self._environment)

    def capture(self, tool: str, config: object, exporter_factory: object) -> object:
        self.captures.append(tool)
        return object()

    def register(self, owner: object) -> None:
        pass

    def warn(self, reason: str) -> None:
        self.warnings.append(reason)


def _observer(host: _Host) -> Observer:
    class _Observed(Observer):
        _host = cast("Host", host)

    return _Observed("my-tool", [], TelemetryConfig())


@pytest.mark.parametrize("key", ["PUNT_TELEMETRY", "MY_TOOL_TELEMETRY"])
def test_an_off_switch_in_the_hosts_environment_prevents_capture(
    key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(key, raising=False)
    host = _Host({key: " OFF "})

    _observer(host)

    assert host.captures == []
    assert host.warnings == []


def test_capture_and_diagnostics_go_through_the_host() -> None:
    host = _Host({})
    observer = _observer(host)

    observer.event("my-tool.unknown", 1)

    assert host.captures == ["my-tool"]
    assert host.warnings == ["unknown_schema_or_kind"]


@pytest.mark.parametrize(
    ("environment", "consent", "exporter"),
    [
        ({"PUNT_TELEMETRY_EXPORTER": "otlp"}, False, "sqlite"),
        ({"PUNT_TELEMETRY_EXPORTER": "otlp"}, True, "otlp"),
        ({}, True, "sqlite"),
    ],
)
def test_network_export_needs_consent_from_config(
    environment: dict[str, str], consent: bool, exporter: str
) -> None:
    config = TelemetryConfig(otlp_endpoint="http://unused", otlp_consent=consent)

    assert config.under("my-tool", environment).exporter == exporter


def test_an_unsafe_tool_name_is_rejected() -> None:
    with pytest.raises(ValueError, match="invalid tool name"):
        TelemetryConfig().under("../escape", {})


@pytest.mark.parametrize("direct", [False, True])
def test_no_home_directory_means_no_capture(
    direct: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_home() -> Path:
        raise RuntimeError("no home")

    monkeypatch.setattr(Path, "home", no_home)
    factory = Mock()
    config = TelemetryConfig(
        exporter="otlp", otlp_endpoint="http://unused", otlp_consent=True
    )
    build = Telemetry if direct else open_telemetry

    build("my-tool", [], config, exporter_factory=factory)

    factory.assert_not_called()


def test_public_signatures_resolve_their_type_hints() -> None:
    assert "exporter_factory" in get_type_hints(Telemetry.__init__)
    assert get_type_hints(Telemetry)

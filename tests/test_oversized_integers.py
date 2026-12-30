"""One integer beyond signed 64 bits must not cost any other signal."""

from __future__ import annotations

# pyright: reportPrivateUsage=false
import json
import logging
import sqlite3
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)

from punt_observe.telemetry import (
    BoolAttr,
    CountAttr,
    DurationAttr,
    EnumAttr,
    HashAttr,
    IntAttr,
    LengthAttr,
    SchemaRegistry,
    SignalSchema,
    SizeAttr,
    TelemetryConfig,
    _diagnostics,
    open_telemetry,
)

_HIGHEST = 2**63 - 1
_LOWEST = -(2**63)


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    for key in (
        "PUNT_TELEMETRY",
        "TEST_TELEMETRY",
        "PUNT_TELEMETRY_EXPORTER",
        "PUNT_TELEMETRY_OTLP_ENDPOINT",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(_diagnostics._limiter, "_last", float("-inf"))


class Collector:
    """Receive real OTLP/HTTP requests and keep the decoded values."""

    def __init__(self) -> None:
        self.metrics: dict[str, float] = {}
        self.spans: list[int] = []
        self.span_keys: list[set[str]] = []
        self.counted: list[tuple[set[str], int]] = []
        self.counts: list[int] = []
        collector = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path == "/v1/metrics":
                    collector.take_metrics(body)
                else:
                    collector.take_spans(body)
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)

    def take_metrics(self, body: bytes) -> None:
        for resource in ExportMetricsServiceRequest.FromString(body).resource_metrics:
            for scope in resource.scope_metrics:
                for metric in scope.metrics:
                    for point in metric.sum.data_points:
                        self.metrics[metric.name] = getattr(
                            point, point.WhichOneof("value") or "as_int"
                        )
                        self.counted.append(
                            ({a.key for a in point.attributes}, point.as_int)
                        )
                    for bucketed in metric.histogram.data_points:
                        self.metrics[metric.name] = bucketed.sum
                        self.counts.append(bucketed.count)

    def take_spans(self, body: bytes) -> None:
        for resource in ExportTraceServiceRequest.FromString(body).resource_spans:
            for scope in resource.scope_spans:
                for span in scope.spans:
                    self.span_keys.append({a.key for a in span.attributes})
                    self.spans.extend(
                        a.value.int_value for a in span.attributes if a.key == "big"
                    )


@pytest.fixture
def collector() -> Iterator[Collector]:
    running = Collector()
    worker = threading.Thread(target=running.server.serve_forever, daemon=True)
    worker.start()
    try:
        yield running
    finally:
        running.server.shutdown()
        running.server.server_close()
        worker.join(5)


SCHEMAS = [
    SignalSchema("test.cli.run", 1, "span", {"big": IntAttr()}),
    SignalSchema("test.cli.calls", 1, "counter"),
    SignalSchema("test.cli.other", 1, "counter"),
    SignalSchema("test.cli.duration", 1, "histogram", unit="ms"),
]

_MOST = int(sys.float_info.max)

_MEASUREMENTS = [
    pytest.param("count", (2**70,), float(2**70), id="one-count"),
    pytest.param("count", (2**62,) * 3, float(3 * 2**62), id="count-sum"),
    pytest.param("count", (_MOST,) * 2, float("inf"), id="past-float"),
    pytest.param("record", (2**70,), float(2**70), id="one-record"),
    pytest.param("record", (2**62,) * 3, float(3 * 2**62), id="record-sum"),
]


def _measure(kind: str, values: tuple[int, ...], config: TelemetryConfig) -> None:
    telemetry = open_telemetry("test", SCHEMAS, config)
    telemetry.count("test.cli.other", 1)
    for value in values:
        if kind == "count":
            telemetry.count("test.cli.calls", 1, n=value)
        else:
            telemetry.record("test.cli.duration", 1, value)
    telemetry.shutdown(5)


def _name(kind: str) -> str:
    return "test.cli.calls" if kind == "count" else "test.cli.duration"


def _otlp(collector: Collector) -> TelemetryConfig:
    return TelemetryConfig(
        exporter="otlp",
        otlp_endpoint=f"http://127.0.0.1:{collector.server.server_port}",
        otlp_consent=True,
    )


@pytest.mark.parametrize(("kind", "values", "total"), _MEASUREMENTS)
def test_sqlite_keeps_the_batch_holding_a_huge_total(
    kind: str,
    values: tuple[int, ...],
    total: float,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    _measure(kind, values, TelemetryConfig())
    database = sqlite3.connect(tmp_path / ".punt-labs/test/telemetry.db")
    try:
        rows = database.execute(
            "SELECT name, COALESCE(value, sum) FROM metric_points"
        ).fetchall()
    finally:
        database.close()
    assert dict(rows) == {"test.cli.other": 1.0, _name(kind): total}
    assert caplog.messages == []


@pytest.mark.parametrize(("kind", "values", "total"), _MEASUREMENTS)
def test_otlp_keeps_the_batch_holding_a_huge_total(
    kind: str,
    values: tuple[int, ...],
    total: float,
    collector: Collector,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    _measure(kind, values, _otlp(collector))
    assert collector.metrics == {"test.cli.other": 1, _name(kind): total}
    assert caplog.messages == []


def _spans(values: tuple[int, ...], config: TelemetryConfig) -> None:
    telemetry = open_telemetry("test", SCHEMAS, config)
    for value in values:
        with telemetry.span("test.cli.run", 1, big=value):
            pass
    telemetry.shutdown(5)


@pytest.mark.parametrize(
    "huge",
    [_HIGHEST + 1, _LOWEST - 1, 10**5000],
    ids=["above", "below", "unprintable"],
)
def test_sqlite_drops_only_the_span_with_an_attribute_past_64_bits(
    huge: int, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    _spans((_HIGHEST, huge, _LOWEST), TelemetryConfig())
    database = sqlite3.connect(tmp_path / ".punt-labs/test/telemetry.db")
    try:
        rows = database.execute("SELECT attributes FROM spans").fetchall()
    finally:
        database.close()
    assert [json.loads(row[0])["big"] for row in rows] == [_HIGHEST, _LOWEST]
    assert caplog.messages == ["Telemetry dropped: wrong_type_or_range"]


def test_otlp_never_logs_an_attribute_past_64_bits(
    collector: Collector, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    _spans((_HIGHEST, _HIGHEST + 1, _LOWEST), _otlp(collector))
    assert collector.spans == [_HIGHEST, _LOWEST]
    assert caplog.messages == ["Telemetry dropped: wrong_type_or_range"]


@pytest.mark.parametrize("spec", [IntAttr, CountAttr, SizeAttr, LengthAttr])
def test_every_integer_attribute_stops_at_64_bits(spec: type[IntAttr]) -> None:
    assert spec().admit(_HIGHEST) == _HIGHEST
    assert spec().admit(_HIGHEST + 1) is None


def test_schema_version_past_64_bits_is_refused() -> None:
    assert SignalSchema("test.cli.run", _HIGHEST, "span").version == _HIGHEST
    with pytest.raises(ValueError, match="invalid signal schema"):
        SignalSchema("test.cli.run", _HIGHEST + 1, "span")


_DURATIONS = [
    SignalSchema("test.cli.run", 1, "span", {"took": DurationAttr()}),
    SignalSchema("test.cli.calls", 1, "counter", {"took": DurationAttr()}),
]


def test_otlp_refuses_a_span_duration_past_64_bits_without_logging_it(
    collector: Collector, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    telemetry = open_telemetry("test", _DURATIONS, _otlp(collector))
    for took in (_HIGHEST, _HIGHEST + 1, 1e300):
        with telemetry.span("test.cli.run", 1, took=took):
            pass
    telemetry.shutdown(5)
    assert collector.span_keys == [{"took", "punt.schema_version"}] * 2
    assert caplog.messages == ["Telemetry dropped: wrong_type_or_range"]


def test_otlp_never_counts_a_refused_duration_under_other_attributes(
    collector: Collector, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    telemetry = open_telemetry("test", _DURATIONS, _otlp(collector))
    telemetry.count("test.cli.calls", 1, took=5)
    telemetry.count("test.cli.calls", 1, took=_HIGHEST + 1)
    telemetry.shutdown(5)
    assert collector.counted == [({"took", "punt.schema_version"}, 1)]
    assert caplog.messages == ["Telemetry dropped: wrong_type_or_range"]


def test_duration_integers_stop_at_64_bits_and_floats_do_not() -> None:
    assert DurationAttr().admit(_HIGHEST) == _HIGHEST
    assert DurationAttr().admit(_HIGHEST + 1) is None
    assert DurationAttr().admit(1e300) == 1e300


_MIXED = [
    pytest.param((2**70, 1.5), float(2**70) + 1.5, id="wide-then-float"),
    pytest.param((_MOST, _MOST, 1.5), float("inf"), id="past-float-then-float"),
]


@pytest.mark.parametrize(("values", "total"), _MIXED)
def test_sqlite_keeps_a_float_recorded_after_a_huge_integer(
    values: tuple[float, ...],
    total: float,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    telemetry = open_telemetry("test", SCHEMAS)
    for value in values:
        telemetry.record("test.cli.duration", 1, value)
    telemetry.shutdown(5)
    database = sqlite3.connect(tmp_path / ".punt-labs/test/telemetry.db")
    try:
        rows = database.execute("SELECT count, sum FROM metric_points").fetchall()
    finally:
        database.close()
    assert rows == [(len(values), total)]
    assert caplog.messages == []


@pytest.mark.parametrize(("values", "total"), _MIXED)
def test_otlp_keeps_a_float_recorded_after_a_huge_integer(
    values: tuple[float, ...],
    total: float,
    collector: Collector,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    telemetry = open_telemetry("test", SCHEMAS, _otlp(collector))
    for value in values:
        telemetry.record("test.cli.duration", 1, value)
    telemetry.shutdown(5)
    assert collector.counts == [len(values)]
    assert collector.metrics == {"test.cli.duration": total}
    assert caplog.messages == []


@pytest.mark.parametrize(
    "spec",
    [
        IntAttr(min=_HIGHEST + 1),
        IntAttr(max=_LOWEST - 1),
        CountAttr(min=_HIGHEST + 1),
    ],
    ids=["min-above", "max-below", "count-min-above"],
)
def test_bounds_that_admit_nothing_are_refused_when_declared(spec: IntAttr) -> None:
    with pytest.raises(ValueError, match="invalid integer specification"):
        SignalSchema("test.cli.run", 1, "span", {"big": spec})


def test_bounds_touching_the_64_bit_edges_are_accepted() -> None:
    SignalSchema(
        "test.cli.run",
        1,
        "span",
        {"low": IntAttr(max=_LOWEST), "high": IntAttr(min=_HIGHEST)},
    )


class _Unbounded(IntAttr):
    def admit(self, value: object) -> int | None:
        return value if isinstance(value, int) else None


class _Wide(int):
    pass


class _LyingInt(int):
    def __int__(self) -> int:
        return 0


@pytest.mark.parametrize(
    "huge",
    [2**70, _Wide(2**70), _LyingInt(2**70)],
    ids=["int", "int-subclass", "lying-int"],
)
def test_a_consumer_attribute_cannot_admit_an_integer_past_64_bits(huge: int) -> None:
    registry = SchemaRegistry(
        [SignalSchema("test.cli.run", 1, "span", {"big": _Unbounded()})]
    )
    assert registry.validate("test.cli.run", 1, {"big": _HIGHEST}) == {"big": _HIGHEST}
    refused = registry.validate("test.cli.run", 1, {"big": huge})
    assert refused == "wrong_type_or_range"


def test_otlp_never_sees_a_wide_integer_from_a_consumer_attribute(
    collector: Collector, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    schema = SignalSchema("test.cli.run", 1, "span", {"big": _Unbounded()})
    telemetry = open_telemetry("test", [schema], _otlp(collector))
    for value in (_HIGHEST, 2**70):
        with telemetry.span("test.cli.run", 1, big=value):
            pass
    telemetry.shutdown(5)
    assert collector.spans == [_HIGHEST]
    assert caplog.messages == ["Telemetry dropped: wrong_type_or_range"]


def _overriding(kind: type, result: object, **declared: object) -> Any:
    def admit(self: object, value: object) -> object:
        return result

    return type("Overriding", (kind,), {"admit": admit})(**declared)


_TEXT = "caller text"
_REFUSED = "wrong_type_or_range"


@pytest.mark.parametrize(
    ("spec", "value", "expected"),
    [
        (_overriding(IntAttr, _TEXT), 5, {"a": 5}),
        (_overriding(IntAttr, _TEXT), _TEXT, _REFUSED),
        (_overriding(IntAttr, _TEXT), 1.5, _REFUSED),
        (_overriding(IntAttr, _TEXT), _Wide(5), _REFUSED),
        (_overriding(IntAttr, 10**6, max=5), "not an int", _REFUSED),
        (_overriding(IntAttr, 10**6, max=5), 3, {"a": 3}),
        (_overriding(IntAttr, 10**6, max=5), 9, _REFUSED),
        (_overriding(CountAttr, _TEXT), -1, _REFUSED),
        (_overriding(BoolAttr, _TEXT), True, {"a": True}),
        (_overriding(BoolAttr, _TEXT), _TEXT, _REFUSED),
        (_overriding(EnumAttr, _TEXT, values=("ok",)), "ok", {"a": "ok"}),
        (_overriding(EnumAttr, _TEXT, values=("ok",)), "no", _REFUSED),
        (_overriding(DurationAttr, _TEXT), 5, {"a": 5}),
        (_overriding(DurationAttr, _TEXT), -1, _REFUSED),
        (_overriding(HashAttr, _TEXT), "raw id", "wrong_hash"),
    ],
)
def test_a_consumer_override_of_admit_is_ignored(
    spec: Any, value: object, expected: object
) -> None:
    registry = SchemaRegistry([SignalSchema("test.cli.run", 1, "span", {"a": spec})])
    assert registry.validate("test.cli.run", 1, {"a": value}) == expected

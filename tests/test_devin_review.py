"""Reproduce privacy and lifecycle findings through public entry points."""

from __future__ import annotations

import asyncio
import importlib
import logging
import multiprocessing
import os
import sqlite3
import time
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest
from opentelemetry.sdk.metrics.export import MetricExportResult
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags, use_span

from punt_observe._private_fs import PrivatePaths
from punt_observe.logging import configure_logging
from punt_observe.logging.home_redactor import LogRedactor
from punt_observe.telemetry import Telemetry, TelemetryConfig, open_telemetry, otlp
from punt_observe.telemetry.sqlite_exporter import SQLiteStore
from tests.test_telemetry import SCHEMAS, CapturingMetricExporter


@pytest.mark.parametrize(
    "text", ["https://h/o'brien/SECRET", "'https://h/o%27brien/SECRET'"]
)
def test_apostrophe_does_not_end_url_path_redaction(text: str) -> None:
    shown = LogRedactor.settle(text)
    assert shown is not None
    assert "SECRET" not in shown
    assert "brien" not in shown
    assert "segments=2" in shown


@pytest.mark.parametrize("path", ["/api/x", "api/x"])
def test_request_query_cannot_be_consumed_as_userinfo(path: str) -> None:
    shown = LogRedactor.settle(path + "?token=abc:def@host/SECRET")
    assert shown == path + "?[query]"


def test_slash_prefixed_credentials_cannot_expose_password_prefix() -> None:
    shown = LogRedactor.settle("/USER_SECRET:PASS_SECRET?ss@host/x")
    assert shown is not None
    assert "USER_SECRET" not in shown
    assert "PASS_SECRET" not in shown


def test_single_quoted_url_conservatively_masks_an_adjacent_field() -> None:
    assert LogRedactor.settle("'https://h/p'next=1") == "'https://h/…(segments=1)"


@pytest.mark.parametrize(
    "text",
    [
        "'https://h/o'brien?token=x'",
        "'https://h/p?token=o'brien'",
        "'https://h/p#o'brien'",
    ],
)
def test_quoted_url_apostrophes_cannot_expose_a_sensitive_suffix(text: str) -> None:
    shown = LogRedactor.settle(text)
    assert shown is not None
    assert "brien" not in shown
    assert "token=" not in shown


def _open_fifo(path: Path, connection: Connection) -> None:
    try:
        fd = PrivatePaths(path).open_private(os.O_RDONLY)
    except OSError:
        connection.send("rejected")
    else:
        os.close(fd)
        connection.send("opened")
    finally:
        connection.close()


def test_fifo_is_rejected_without_blocking(tmp_path: Path) -> None:
    path = tmp_path / "fifo"
    os.mkfifo(path, 0o600)
    parent, child = multiprocessing.Pipe()
    process = multiprocessing.get_context("fork").Process(
        target=_open_fifo, args=(path, child)
    )
    process.start()
    process.join(1)
    blocked = process.is_alive()
    if blocked:
        process.terminate()
        process.join(5)
    try:
        assert not blocked, "open_private blocked opening a FIFO"
        assert parent.poll(1)
        assert parent.recv() == "rejected"
    finally:
        parent.close()
        child.close()


def test_configure_logging_tolerates_peer_rotation_between_secure_opens(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / ".punt-labs/test/logs/test.log"
    path.parent.mkdir(parents=True)
    path.write_text("old\n")
    backup = path.with_name(path.name + ".1")
    original = PrivatePaths.open_private
    raced = False

    def rotate(self: PrivatePaths, flags: int) -> int:
        nonlocal raced
        try:
            return original(self, flags)
        except FileExistsError:
            if not raced:
                path.rename(backup)
                raced = True
            raise

    root = logging.getLogger()
    handlers, level, fallback = root.handlers[:], root.level, logging.lastResort
    try:
        with patch.object(PrivatePaths, "open_private", rotate):
            assert configure_logging("test", "cli") == path
        assert raced
        assert backup.read_text() == "old\n"
    finally:
        for handler in root.handlers:
            if handler not in handlers:
                handler.close()
        root.handlers, logging.lastResort = handlers, fallback
        root.setLevel(level)


def test_incremental_vacuum_reclaims_entire_freelist(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "vacuum.db", 90, {})
    conn = sqlite3.connect(cast(Any, store)._path)
    try:
        conn.execute("CREATE TABLE scratch (data BLOB)")
        conn.execute("INSERT INTO scratch VALUES (zeroblob(2000000))")
        conn.execute("DROP TABLE scratch")
        conn.commit()
        assert conn.execute("PRAGMA freelist_count").fetchone()[0] > 100
        store.prune()
        assert conn.execute("PRAGMA freelist_count").fetchone()[0] == 0
    finally:
        conn.close()
        store.close()


def test_deferred_task_event_outlives_its_inherited_span() -> None:
    spans = InMemorySpanExporter()
    telemetry = open_telemetry(
        "test",
        SCHEMAS,
        TelemetryConfig(
            exporter="otlp",
            otlp_consent=True,
            otlp_endpoint="http://unused",
            exporter_factory=lambda _: (spans, CapturingMetricExporter()),
        ),
    )

    async def scenario() -> None:
        ready = asyncio.Event()

        async def deferred() -> None:
            await ready.wait()
            telemetry.event("test.cli.used", 1)

        with telemetry.span("test.cli.run", 1):
            task = asyncio.create_task(deferred())
        ready.set()
        await task

    try:
        asyncio.run(scenario())
    finally:
        telemetry.shutdown(5)
    exported = spans.get_finished_spans()
    assert [span.name for span in exported] == ["test.cli.run", "test.cli.used"]
    assert exported[1].parent is None
    assert exported[1].start_time == exported[1].end_time


def test_metric_exemplars_never_inherit_host_context() -> None:
    spans = InMemorySpanExporter()
    metrics = CapturingMetricExporter()
    telemetry = open_telemetry(
        "test",
        SCHEMAS,
        TelemetryConfig(
            exporter="otlp",
            otlp_consent=True,
            otlp_endpoint="http://unused",
            exporter_factory=lambda _: (spans, metrics),
        ),
    )
    host = NonRecordingSpan(
        SpanContext(123, 456, False, TraceFlags(TraceFlags.SAMPLED))
    )
    try:
        with use_span(host):
            telemetry.count("test.cli.calls", 1)
            telemetry.record("test.cli.duration", 1, 1.0)
    finally:
        telemetry.shutdown(5)
    points = [
        point
        for batch in metrics.batches
        for resource in batch.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        for point in metric.data.data_points
    ]
    assert len(points) == 2
    assert all(not point.exemplars for point in points)


def _fork_resources(
    telemetry: Telemetry,
    spans: InMemorySpanExporter,
    metrics: CapturingMetricExporter,
    output: Connection,
) -> None:
    with telemetry.span("test.cli.run", 1):
        pass
    telemetry.count("test.cli.calls", 1)
    telemetry.shutdown(5)
    output.send(
        [
            *[dict(span.resource.attributes) for span in spans.get_finished_spans()],
            *[
                dict(resource.resource.attributes)
                for batch in metrics.batches
                for resource in batch.resource_metrics
            ],
        ]
    )
    output.close()


def test_forked_exports_keep_only_private_resource_allowlist() -> None:
    spans = InMemorySpanExporter()
    metrics = CapturingMetricExporter()
    telemetry = open_telemetry(
        "test",
        SCHEMAS,
        TelemetryConfig(
            exporter="otlp",
            otlp_consent=True,
            otlp_endpoint="http://unused",
            exporter_factory=lambda _: (spans, metrics),
        ),
    )
    parent, child = multiprocessing.Pipe()
    process = multiprocessing.get_context("fork").Process(
        target=_fork_resources, args=(telemetry, spans, metrics, child)
    )
    try:
        process.start()
        process.join(10)
        if process.is_alive():
            process.terminate()
            process.join(5)
            pytest.fail("forked telemetry shutdown blocked")
        assert process.exitcode == 0
        assert parent.poll(1)
        assert parent.recv() == [{"service.name": "test", "punt.schema": 1}] * 2
    finally:
        telemetry.shutdown(5)
        parent.close()
        child.close()


def test_otlp_export_does_not_inherit_host_exporter_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("opentelemetry.exporter.otlp.proto.http.trace_exporter")
    requests = importlib.import_module("requests")
    sent: list[dict[str, Any]] = []

    def request(session: Any, method: str, url: str, **kwargs: Any) -> Any:
        sent.append(
            {
                "url": url,
                "headers": kwargs.get("headers", session.headers),
                "verify": kwargs.get("verify", session.verify),
                "cert": kwargs.get("cert", session.cert),
                "data": kwargs.get("data"),
            }
        )
        response = requests.Response()
        response.status_code, response._content = 200, b""
        return response

    for prefix in (
        "OTEL_EXPORTER_OTLP",
        "OTEL_EXPORTER_OTLP_TRACES",
        "OTEL_EXPORTER_OTLP_METRICS",
    ):
        for suffix, value in {
            "HEADERS": "Authorization=HOST_SECRET,x-profile=HOST_SECRET",
            "CERTIFICATE": "/host/ca",
            "CLIENT_CERTIFICATE": "/host/cert",
            "CLIENT_KEY": "/host/key",
            "COMPRESSION": "gzip",
            "ENDPOINT": "https://host.invalid",
            "TIMEOUT": "99",
        }.items():
            monkeypatch.setenv(prefix + "_" + suffix, value)
    with patch.object(requests.Session, "request", request):
        telemetry = open_telemetry(
            "test",
            SCHEMAS,
            TelemetryConfig(
                exporter="otlp",
                otlp_consent=True,
                otlp_endpoint="https://collector.invalid",
            ),
        )
        with telemetry.span("test.cli.run", 1):
            pass
        telemetry.count("test.cli.calls", 1)
        telemetry.shutdown(5)
    assert {item["url"] for item in sent} == {
        "https://collector.invalid/v1/traces",
        "https://collector.invalid/v1/metrics",
    }
    for item in sent:
        assert "HOST_SECRET" not in str(item["headers"])
        assert item["verify"] is True
        assert item["cert"] is None
        assert not item["data"].startswith(b"\x1f\x8b")


@pytest.mark.parametrize("status", [307, 308])
def test_otlp_redirects_are_failures_not_silent_success(status: int) -> None:
    pytest.importorskip("opentelemetry.exporter.otlp.proto.http.trace_exporter")
    requests = importlib.import_module("requests")
    calls: list[str] = []

    def redirect(session: Any, method: str, url: str, **kwargs: Any) -> Any:
        assert kwargs["allow_redirects"] is False
        calls.append(url)
        response = requests.Response()
        response.status_code, response._content = status, b""
        response.headers["Location"] = "https://other.invalid"
        return response

    spans = InMemorySpanExporter()
    metrics = CapturingMetricExporter()
    telemetry = open_telemetry(
        "test",
        SCHEMAS,
        TelemetryConfig(
            exporter="otlp",
            otlp_consent=True,
            otlp_endpoint="http://unused",
            exporter_factory=lambda _: (spans, metrics),
        ),
    )
    with telemetry.span("test.cli.run", 1):
        pass
    telemetry.count("test.cli.calls", 1)
    telemetry.shutdown(5)
    with patch.object(requests.Session, "request", redirect):
        traces, metric_exporter = otlp.exporters("https://collector.invalid")
        try:
            assert traces.export(spans.get_finished_spans()) == SpanExportResult.FAILURE
            assert (
                cast(Any, metric_exporter).export(metrics.batches[0])
                == MetricExportResult.FAILURE
            )
        finally:
            traces.shutdown()
            cast(Any, metric_exporter).shutdown()
    assert len(calls) == 2


def test_otlp_retry_preserves_remaining_export_timeout() -> None:
    pytest.importorskip("opentelemetry.exporter.otlp.proto.http.trace_exporter")
    requests = importlib.import_module("requests")
    timeouts: list[float] = []

    def retry(session: Any, method: str, url: str, **kwargs: Any) -> Any:
        timeouts.append(kwargs["timeout"])
        response = requests.Response()
        response.status_code = 503 if len(timeouts) == 1 else 200
        response._content = b""
        return response

    now = time.time_ns()
    span = ReadableSpan(
        name="test.cli.run",
        context=SpanContext(1, 2, False),
        start_time=now,
        end_time=now,
    )
    with patch.object(requests.Session, "request", retry):
        traces, metrics = otlp.exporters("https://collector.invalid")
        try:
            assert traces.export([span]) == SpanExportResult.SUCCESS
        finally:
            traces.shutdown()
            cast(Any, metrics).shutdown()
    assert len(timeouts) == 2
    assert 0 < timeouts[1] < timeouts[0] <= 2

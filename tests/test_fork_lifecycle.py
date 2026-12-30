"""Keep metric pipelines and exporters sound in forked processes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

# Runs in its own interpreter with an injected OTLP exporter. argv: scenario.
_SCRIPT = """
import json, os, signal, sys, threading, time
from pathlib import Path

from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricExporter, MetricExportResult
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

import punt_observe.telemetry.providers as providers
from punt_observe.telemetry import SignalSchema, TelemetryConfig, open_telemetry

LOG = Path.home() / "log.jsonl"
ROOT = os.getpid()


def note(*row):
    role = "parent" if os.getpid() == ROOT else "child"
    with LOG.open("a") as out:
        out.write(json.dumps([role, *row]) + "\\n")


class Metrics(MetricExporter):
    down = False

    def export(self, data, timeout_millis=10_000, **kwargs):
        if self.down:
            return MetricExportResult.FAILURE
        for resource in data.resource_metrics:
            for scope in resource.scope_metrics:
                for metric in scope.metrics:
                    for point in metric.data.data_points:
                        note("point", point.value)
        return MetricExportResult.SUCCESS

    def force_flush(self, timeout_millis=10_000):
        return True

    def shutdown(self, timeout_millis=30_000, **kwargs):
        self.down = True
        note("exporter.shutdown")


class Spans(SpanExporter):
    def export(self, spans):
        return SpanExportResult.SUCCESS


def capture():
    return open_telemetry(
        "test",
        [SignalSchema("test.tool.calls", 1, "counter", {})],
        TelemetryConfig(
            exporter="otlp", otlp_endpoint="http://127.0.0.1:1", otlp_consent=True
        ),
        exporter_factory=lambda _: (Spans(), Metrics()),
    )


telemetry = capture()


def count(value):
    telemetry.count("test.tool.calls", 1, value)


def reader_threads():
    name = "OtelPeriodicExportingMetricReader"
    return sum(thread.name == name for thread in threading.enumerate())


def fork(body, limit=8):
    pid = os.fork()
    if pid == 0:
        body()
        os._exit(0)
    end = time.monotonic() + limit
    while time.monotonic() < end:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            if status:
                note("failed", status)
            return
        time.sleep(0.01)
    os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)
    note("hung")


def slow_build(building, built):
    real = providers.MeterProvider

    def build(*args, **kwargs):
        built.append(1)
        building.set()
        time.sleep(0.3)
        return real(*args, **kwargs)

    providers.MeterProvider = build


def build_fails_once():
    real = providers.MeterProvider

    def once(*args, **kwargs):
        providers.MeterProvider = real
        raise RuntimeError("can't start new thread")

    providers.MeterProvider = once
    count(10)
    count(100)
    telemetry.shutdown()


def shutdown_during_build():
    building, built = threading.Event(), []
    slow_build(building, built)
    worker = threading.Thread(target=count, args=(10,))
    worker.start()
    building.wait()
    telemetry.shutdown()
    worker.join()
    time.sleep(0.2)
    note("reader-threads", reader_threads())


def two_callers():
    building, built = threading.Event(), []
    slow_build(building, built)
    workers = [
        threading.Thread(target=lambda: telemetry._providers.meter) for _ in range(2)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    note("builds", len(built))


def generation(depth):
    count(10**depth)
    time.sleep(0.2)
    note("reader-threads", reader_threads())
    if depth < 4:
        fork(lambda: generation(depth + 1), 12 - 2 * depth)
    telemetry.shutdown()


def fork_during_shutdown():
    reader = telemetry._providers.reader
    inside, release = threading.Event(), threading.Event()
    flush = reader.force_flush

    def gated(*args, **kwargs):
        inside.set()
        release.wait()
        return flush(*args, **kwargs)

    reader.force_flush = gated
    worker = threading.Thread(target=telemetry.shutdown, args=(10,))
    worker.start()
    inside.wait()
    # The collect is what the inherited reader's 60 second timer does.
    fork(reader.collect)
    release.set()
    worker.join()


def fork_with_class_lock_held(body):
    # What another thread constructing a MeterProvider holds at the fork.
    held, release = threading.Event(), threading.Event()

    def hold():
        with MeterProvider._all_metric_readers_lock:
            held.set()
            release.wait()

    holder = threading.Thread(target=hold)
    holder.start()
    held.wait()
    fork(body, 4)
    release.set()
    holder.join()


def count_and_shut_down():
    count(10)
    telemetry.shutdown()


def open_and_count():
    opened = capture()
    opened.count("test.tool.calls", 1, 100)
    opened.shutdown()


scenario = sys.argv[1]
if scenario == "grandchild":
    fork(lambda: fork(lambda: None, 4))
    telemetry.shutdown()
    sys.exit(0)
count(1)
if scenario == "class-lock-held":
    fork_with_class_lock_held(count_and_shut_down)
    telemetry.shutdown()
    sys.exit(0)
if scenario == "class-lock-held-nothing-open":
    telemetry.shutdown()
    fork_with_class_lock_held(open_and_count)
    sys.exit(0)
if scenario == "fork-during-shutdown":
    fork_during_shutdown()
    sys.exit(0)
fork(
    {
        "build-fails-once": build_fails_once,
        "shutdown-during-build": shutdown_during_build,
        "two-callers": two_callers,
        "generations": lambda: generation(1),
        "idle-shutdown": telemetry.shutdown,
    }[scenario],
    20,
)
telemetry.shutdown()
"""


def _run(home: Path, scenario: str) -> list[list[Any]]:
    subprocess.run(
        [sys.executable, "-c", _SCRIPT, scenario],
        env={"HOME": str(home), "PATH": os.environ["PATH"]},
        cwd=home,
        check=True,
        timeout=40,
    )
    log = home / "log.jsonl"
    rows = [json.loads(line) for line in log.read_text().splitlines()]
    assert not [row for row in rows if row[1] in ("hung", "failed")]
    return rows


def _values(rows: list[list[Any]], role: str, kind: str) -> list[Any]:
    return [row[2] for row in rows if row[:2] == [role, kind]]


def test_child_that_fails_to_build_once_keeps_its_exporter(tmp_path: Path) -> None:
    rows = _run(tmp_path, "build-fails-once")
    assert _values(rows, "child", "point") == [100]


def test_fork_during_shutdown_counts_pending_points_once(tmp_path: Path) -> None:
    rows = _run(tmp_path, "fork-during-shutdown")
    assert [row for row in rows if row[1] == "point"] == [["parent", "point", 1]]


def test_shutdown_during_a_build_leaves_no_reader_running(tmp_path: Path) -> None:
    rows = _run(tmp_path, "shutdown-during-build")
    assert _values(rows, "child", "reader-threads") == [0]


def test_concurrent_first_uses_build_one_pipeline(tmp_path: Path) -> None:
    rows = _run(tmp_path, "two-callers")
    assert _values(rows, "child", "builds") == [1]


def test_nested_forks_keep_one_reader_thread_per_process(tmp_path: Path) -> None:
    rows = _run(tmp_path, "generations")
    assert _values(rows, "child", "reader-threads") == [1, 1, 1, 1]
    assert sum(_values(rows, "child", "point")) == 11110


@pytest.mark.parametrize("attempt", range(3))
def test_grandchild_fork_returns(tmp_path: Path, attempt: int) -> None:
    _run(tmp_path, "grandchild")


@pytest.mark.parametrize(
    ("scenario", "value"),
    [("class-lock-held", 10), ("class-lock-held-nothing-open", 100)],
)
def test_child_builds_metrics_when_the_sdk_class_lock_was_held_at_fork(
    tmp_path: Path, scenario: str, value: int
) -> None:
    rows = _run(tmp_path, scenario)
    assert _values(rows, "child", "point") == [value]


def test_sdk_still_guards_reader_registration_with_the_lock_reset_at_fork(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail if the SDK renames the class lock that a forked child replaces."""
    lock = MagicMock()
    assert hasattr(MeterProvider, "_all_metric_readers_lock")
    monkeypatch.setattr(MeterProvider, "_all_metric_readers_lock", lock)
    MeterProvider(metric_readers=[InMemoryMetricReader()]).shutdown()
    lock.__enter__.assert_called()


def test_child_that_records_nothing_still_shuts_its_exporter_down(
    tmp_path: Path,
) -> None:
    rows = _run(tmp_path, "idle-shutdown")
    assert [row[0] for row in rows if row[1] == "exporter.shutdown"] == [
        "child",
        "parent",
    ]

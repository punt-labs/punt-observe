"""Count each measurement once when a process forks with metrics still pending."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

# Runs in its own interpreter: one counter add and one histogram record are
# pending in the parent when it forks. argv: exporter kind, child behaviour.
_SCRIPT = """
import json, os, sys
from pathlib import Path

from opentelemetry.sdk.metrics.export import MetricExporter, MetricExportResult
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from punt_observe.telemetry import SignalSchema, TelemetryConfig, open_telemetry

kind, behaviour = sys.argv[1:]
sent = Path.home() / "sent.jsonl"


class Metrics(MetricExporter):
    def export(self, metrics_data, timeout_millis=10_000, **kwargs):
        with sent.open("a") as out:
            for resource in metrics_data.resource_metrics:
                for scope in resource.scope_metrics:
                    for metric in scope.metrics:
                        for point in metric.data.data_points:
                            row = [
                                metric.name,
                                getattr(point, "value", None),
                                getattr(point, "count", None),
                                getattr(point, "sum", None),
                            ]
                            out.write(json.dumps(row) + "\\n")
        return MetricExportResult.SUCCESS

    def force_flush(self, timeout_millis=10_000):
        return True

    def shutdown(self, timeout_millis=30_000, **kwargs):
        pass


class Spans(SpanExporter):
    def export(self, spans):
        return SpanExportResult.SUCCESS


config = TelemetryConfig()
if kind == "otlp":
    config = TelemetryConfig(
        exporter="otlp", otlp_endpoint="http://127.0.0.1:1", otlp_consent=True
    )
schemas = [
    SignalSchema("test.tool.calls", 1, "counter", {}),
    SignalSchema("test.tool.ms", 1, "histogram", {}, unit="ms"),
]
telemetry = open_telemetry(
    "test", schemas, config, exporter_factory=lambda _: (Spans(), Metrics())
)


def emit(value):
    telemetry.count("test.tool.calls", 1)
    telemetry.record("test.tool.ms", 1, value)


emit(5.0)
inherited_reader = telemetry._providers._own_metrics().reader
pid = os.fork()
if pid == 0:
    if behaviour == "emits":
        emit(7.0)
    elif behaviour == "shuts-down":
        telemetry.shutdown()
    elif behaviour == "inherited-reader-ticks":
        # What the SDK's restarted 60 second timer does in a long-lived child.
        inherited_reader.collect()
    sys.exit(0)
_, status = os.waitpid(pid, 0)
assert status == 0, status
telemetry.shutdown()
"""


def _run(home: Path, kind: str, behaviour: str) -> list[tuple[str, float, float]]:
    """Return (name, count, sum) totals of everything exported by both processes."""
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    subprocess.run(
        [sys.executable, "-c", _SCRIPT, kind, behaviour],
        env=env,
        cwd=home,
        check=True,
        timeout=30,
    )
    rows: list[tuple[str, float | None, int | None, float | None]]
    if kind == "sqlite":
        database = home / ".punt-labs" / "test" / "telemetry.db"
        with closing(sqlite3.connect(database)) as connection:
            rows = connection.execute(
                "SELECT name, value, count, sum FROM metric_points"
            ).fetchall()
    else:
        lines = (home / "sent.jsonl").read_text().splitlines()
        rows = [tuple(json.loads(line)) for line in lines]
    totals: dict[str, tuple[float, float]] = {}
    for name, value, count, total in rows:
        previous = totals.get(name, (0, 0))
        totals[name] = (
            previous[0] + ((value or 0) if count is None else count),
            previous[1] + (total or 0),
        )
    return sorted((name, *pair) for name, pair in totals.items())


@pytest.mark.parametrize("kind", ["sqlite", "otlp"])
def test_child_that_records_exports_only_its_own_points(
    tmp_path: Path, kind: str
) -> None:
    assert _run(tmp_path, kind, "emits") == [
        ("test.tool.calls", 2, 0),
        ("test.tool.ms", 2, 12.0),
    ]


@pytest.mark.parametrize("kind", ["sqlite", "otlp"])
@pytest.mark.parametrize("behaviour", ["idle", "shuts-down", "inherited-reader-ticks"])
def test_child_that_records_nothing_leaves_parent_totals_alone(
    tmp_path: Path, kind: str, behaviour: str
) -> None:
    assert _run(tmp_path, kind, behaviour) == [
        ("test.tool.calls", 1, 0),
        ("test.tool.ms", 1, 5.0),
    ]

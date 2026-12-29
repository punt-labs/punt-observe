"""Capture real OTLP protobuf HTTP exports on loopback, not a network collector."""

from __future__ import annotations

import json
import os
import socketserver
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

from cli import SCHEMAS, emit
from google.protobuf.json_format import MessageToDict
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from otlp_receiver import capture_handler

from punt_observe.telemetry import TelemetryConfig, open_telemetry

requests: list[dict[str, object]] = []
refused: list[str] = []


def record(path: str, body: bytes, headers: dict[str, str]) -> None:
    proto = (
        ExportTraceServiceRequest()
        if path == "/v1/traces"
        else ExportMetricsServiceRequest()
    )
    proto.ParseFromString(body)
    requests.append(
        {
            "path": path,
            "size": len(body),
            "headers": headers,
            "decoded": MessageToDict(proto),
        }
    )


class _LoopbackHTTPServer(ThreadingHTTPServer):
    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


server = _LoopbackHTTPServer(
    ("127.0.0.1", 0),
    capture_handler(Path(os.environ["SMOKE_OUTPUT"]), record, refused),
)
worker = threading.Thread(target=server.serve_forever, daemon=True)
worker.start()
os.environ.update(
    OTEL_EXPORTER_OTLP_HEADERS="X-Smoke-Secret=ambient-fake-header",
    OTEL_EXPORTER_OTLP_TRACES_HEADERS="X-Smoke-Secret=trace-fake-header",
    OTEL_EXPORTER_OTLP_METRICS_HEADERS="X-Smoke-Secret=metric-fake-header",
    OTEL_EXPORTER_OTLP_ENDPOINT="http://127.0.0.1:1/ignored",
    OTEL_EXPORTER_OTLP_COMPRESSION="gzip",
)
telemetry = open_telemetry(
    "smoketool",
    SCHEMAS,
    TelemetryConfig(
        exporter="otlp",
        otlp_consent=True,
        otlp_endpoint=f"http://127.0.0.1:{server.server_port}",
    ),
)
emit(telemetry)
telemetry.shutdown(timeout_s=2)
server.shutdown()
server.server_close()
sys.stdout.write(
    json.dumps(
        {
            "requests": requests,
            "refused": refused,
            "db_exists": (Path.home() / ".punt-labs/smoketool/telemetry.db").exists(),
        }
    )
    + "\n"
)

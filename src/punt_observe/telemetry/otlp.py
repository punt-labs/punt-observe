"""Lazily construct consented OTLP/HTTP exporters, never auto-detect settings."""

from __future__ import annotations

import importlib
from typing import Any, Self, cast

from opentelemetry.sdk.metrics import Counter, Histogram
from opentelemetry.sdk.metrics.export import AggregationTemporality, MetricExporter
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation
from opentelemetry.sdk.trace.export import SpanExporter

from punt_observe.telemetry._sdk import private_meter_options


class _PrivateSession:
    _session: Any
    _connection_error: type[Exception]
    _headers: dict[str, str]

    def __new__(cls) -> Self:
        self = super().__new__(cls)
        requests = importlib.import_module("requests")
        self._session = requests.Session()
        self._connection_error = requests.exceptions.ConnectionError
        self._session.trust_env = False
        self._headers = {}
        return self

    @property
    def headers(self) -> dict[str, str]:
        """Take the headers some SDK versions add; none of them is ever sent."""
        return self._headers

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        """Pin wire settings even when SDK versions merge ambient configuration."""
        timeout = kwargs.get("timeout")
        kwargs.update(
            headers={"Content-Type": "application/x-protobuf"},
            verify=True,
            cert=None,
            allow_redirects=False,
            timeout=2 if timeout is None else min(timeout, 2),
        )
        try:
            response = self._session.request(method, url, **kwargs)
        except self._connection_error:
            raise self._connection_error(
                "Cannot connect to the telemetry collector"
            ) from None
        except Exception:
            raise RuntimeError("Telemetry collector request failed") from None
        if 300 <= response.status_code < 400:
            response.status_code = 400
        if response.status_code >= 400:
            response.reason = "Telemetry collector rejected the export"
            response._content = b""
        return response

    def post(self, url: str, **kwargs: Any) -> Any:
        """Support SDK versions that send directly through Session.post."""
        return self.request("POST", url, **kwargs)

    def close(self) -> None:
        """Close only this exporter's isolated connection pool."""
        self._session.close()


def exporters(endpoint: str) -> tuple[SpanExporter, MetricExporter]:
    """Create bounded HTTP exporters from the optional otlp extra.

    Raises:
        ImportError: The optional exporter dependency is unavailable.
    """
    traces = importlib.import_module(
        "opentelemetry.exporter.otlp.proto.http.trace_exporter"
    )
    metrics = importlib.import_module(
        "opentelemetry.exporter.otlp.proto.http.metric_exporter"
    )
    compression = importlib.import_module("opentelemetry.exporter.otlp.proto.http")
    options: dict[str, Any] = {
        "timeout": 2,
        "headers": {},
        "compression": compression.Compression.NoCompression,
    }
    return (
        cast(
            SpanExporter,
            traces.OTLPSpanExporter(
                endpoint=endpoint.rstrip("/") + "/v1/traces",
                session=_PrivateSession(),
                **private_meter_options(traces.OTLPSpanExporter),
                **options,
            ),
        ),
        cast(
            MetricExporter,
            metrics.OTLPMetricExporter(
                endpoint=endpoint.rstrip("/") + "/v1/metrics",
                session=_PrivateSession(),
                **private_meter_options(metrics.OTLPMetricExporter),
                **options,
                preferred_temporality={
                    Counter: AggregationTemporality.DELTA,
                    Histogram: AggregationTemporality.DELTA,
                },
                preferred_aggregation={Histogram: ExplicitBucketHistogramAggregation()},
            ),
        ),
    )

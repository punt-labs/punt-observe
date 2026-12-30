"""Own explicit private OTel providers without changing application globals."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from typing import Any, Self, cast

from opentelemetry.context import Context
from opentelemetry.metrics import Meter
from opentelemetry.sdk.metrics import (
    AlwaysOffExemplarFilter,
    Counter,
    Histogram,
    MeterProvider,
)
from opentelemetry.sdk.metrics.export import (
    AggregationTemporality,
    MetricExporter,
    MetricExportResult,
    MetricsData,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.metrics.view import DropAggregation, View
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.trace import Span, Tracer

import punt_observe.telemetry.otlp as otlp
from punt_observe._private_fs import PrivatePaths
from punt_observe.telemetry._diagnostics import warn
from punt_observe.telemetry._exit import ExitFlush
from punt_observe.telemetry._fork import register, unregister
from punt_observe.telemetry._pruning import PeriodicPruner
from punt_observe.telemetry._sdk import fit_totals, private_meter_options
from punt_observe.telemetry.config import ExporterFactory, TelemetryConfig
from punt_observe.telemetry.schema import Value
from punt_observe.telemetry.sqlite_exporter import (
    SQLiteMetricExporter,
    SQLiteSpanExporter,
    SQLiteStore,
)

_PRUNE_INTERVAL_S = 3600.0


def _cleanup_failed_setup(shutdown: Callable[[], None]) -> None:
    try:
        shutdown()
    except BaseException:
        warn("setup_cleanup_failed")


class _PrivateResource(Resource):
    def merge(self, other: Resource) -> Resource:
        """Keep the fixed allowlist intact across SDK post-fork refreshes."""
        return self


class _GuardedSpanExporter(SpanExporter):
    """Report network exporter failures without exposing payloads or exceptions."""

    _exporter: SpanExporter

    def __new__(cls, exporter: SpanExporter) -> Self:
        self = super().__new__(cls)
        self._exporter = exporter
        return self

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Export a batch or report its failure outside the telemetry pipeline."""
        try:
            if self._exporter.export(spans) is SpanExportResult.SUCCESS:
                return SpanExportResult.SUCCESS
        except Exception:
            pass
        warn("span_export_failed")
        return SpanExportResult.FAILURE

    def shutdown(self) -> None:
        """Stop the wrapped exporter."""
        self._exporter.shutdown()


class _DeltaMetricExporter(MetricExporter):
    """Request deltas consistently for local, network and injected exporters."""

    _exporter: MetricExporter

    @classmethod
    def wrapping(cls, exporter: MetricExporter) -> Self:
        """Wrap a selected exporter; the SDK base keeps its own constructor."""
        self = cls(
            preferred_temporality={
                Counter: AggregationTemporality.DELTA,
                Histogram: AggregationTemporality.DELTA,
            }
        )
        self._exporter = exporter
        return self

    def export(
        self,
        metrics_data: MetricsData,
        timeout_millis: float = 10_000,
        **kwargs: Any,
    ) -> MetricExportResult:
        """Forward delta batches with the reader's export deadline."""
        try:
            if (
                cast(Any, self._exporter).export(
                    fit_totals(metrics_data),
                    timeout_millis=timeout_millis,
                    **kwargs,
                )
                is MetricExportResult.SUCCESS
            ):
                return MetricExportResult.SUCCESS
        except Exception:
            pass
        warn("metric_export_failed")
        return MetricExportResult.FAILURE

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        """Flush the selected exporter within the provided deadline."""
        return self._exporter.force_flush(timeout_millis=timeout_millis)

    def shutdown(self, timeout_millis: float = 30_000, **kwargs: Any) -> None:
        """Stop the selected exporter without changing its lifecycle ownership."""
        cast(Any, self._exporter).shutdown(timeout_millis=timeout_millis, **kwargs)


class Providers:
    """Own private resource, exporters, workers and their shared storage."""

    _store: SQLiteStore | None
    _pruner: PeriodicPruner | None
    _pruning_stopped: bool
    _exit_lock: threading.Lock
    _exit_flush: ExitFlush | None
    _shutdown_started: bool
    _traces: TracerProvider
    _processor: BatchSpanProcessor
    _reader: PeriodicExportingMetricReader
    _metrics: MeterProvider
    _tracer: Tracer
    _meter: Meter

    def __new__(
        cls,
        tool: str,
        config: TelemetryConfig,
        exporter_factory: ExporterFactory | None = None,
    ) -> Self:
        """Open the pipeline, undoing every step already taken if one fails."""
        self = super().__new__(cls)
        self._store = None
        self._pruner = None
        self._pruning_stopped = False
        self._exit_lock = threading.Lock()
        self._exit_flush = None
        self._shutdown_started = False
        with ExitStack() as cleanup:
            resource_attrs: dict[str, str | int] = {
                "service.name": tool,
                "punt.schema": 1,
            }
            resource = _PrivateResource(resource_attrs)
            selected: tuple[SpanExporter, MetricExporter] | None = None
            if config.exporter == "otlp" and config.otlp_endpoint:
                try:
                    selected = (
                        exporter_factory or config.exporter_factory or otlp.exporters
                    )(config.otlp_endpoint)
                except ImportError:
                    warn("otlp_extra_missing")
            if selected is not None:
                selected = (_GuardedSpanExporter(selected[0]), selected[1])
            else:
                self._store = SQLiteStore(
                    PrivatePaths.root(tool) / "telemetry.db",
                    config.retention_days,
                    resource_attrs,
                )
                cleanup.callback(_cleanup_failed_setup, self._store.close)
                selected = (
                    SQLiteSpanExporter(self._store),
                    SQLiteMetricExporter(self._store),
                )
            span_cleanup = cleanup.enter_context(ExitStack())
            span_cleanup.callback(_cleanup_failed_setup, selected[0].shutdown)
            metric_cleanup = cleanup.enter_context(ExitStack())
            metric_cleanup.callback(
                _cleanup_failed_setup, cast(Any, selected[1]).shutdown
            )
            self._traces = TracerProvider(
                resource=resource,
                shutdown_on_exit=False,
                **cast(dict[str, Any], private_meter_options(TracerProvider)),
            )
            self._processor = BatchSpanProcessor(
                selected[0],
                max_queue_size=2048,
                max_export_batch_size=512,
                schedule_delay_millis=1000,
                export_timeout_millis=2000,
                **cast(dict[str, Any], private_meter_options(BatchSpanProcessor)),
            )
            span_cleanup.pop_all()
            span_cleanup.callback(_cleanup_failed_setup, self._processor.shutdown)
            self._traces.add_span_processor(self._processor)
            span_cleanup.pop_all()
            span_cleanup.callback(_cleanup_failed_setup, self._traces.shutdown)
            self._reader = PeriodicExportingMetricReader(
                _DeltaMetricExporter.wrapping(selected[1]),
                export_interval_millis=60_000,
                export_timeout_millis=2000,
            )
            metric_cleanup.pop_all()
            metric_cleanup.callback(
                _cleanup_failed_setup, cast(Any, self._reader).shutdown
            )
            self._metrics = MeterProvider(
                resource=resource,
                metric_readers=[self._reader],
                views=(
                    View(instrument_name="*", aggregation=DropAggregation()),
                    View(instrument_name="*", meter_name="punt_observe"),
                ),
                shutdown_on_exit=False,
                exemplar_filter=AlwaysOffExemplarFilter(),
            )
            metric_cleanup.pop_all()
            metric_cleanup.callback(_cleanup_failed_setup, self._metrics.shutdown)
            self._tracer = self._traces.get_tracer("punt_observe", "1")
            self._meter = self._metrics.get_meter("punt_observe", "1")
            if self._store is not None:
                self._pruner = PeriodicPruner(self._store, _PRUNE_INTERVAL_S)
                cleanup.callback(_cleanup_failed_setup, self._pruner.join)
                cleanup.callback(self.stop_pruning)
            cleanup.callback(unregister, self)
            register(self)
            cleanup.pop_all()
        return self

    def start_span(
        self,
        name: str,
        context: Context,
        attributes: Mapping[str, Value],
        start_time: int | None = None,
    ) -> Span:
        """Start one validated span on the private tracer."""
        return self._tracer.start_span(
            name, context=context, attributes=attributes, start_time=start_time
        )

    def create_instrument(self, name: str, kind: str, unit: str) -> object:
        """Create the private counter or histogram for one signal."""
        create = (
            self._meter.create_counter
            if kind == "counter"
            else self._meter.create_histogram
        )
        return create(name, unit=unit)

    def activate(self) -> None:
        """Retain emitted data until explicit shutdown or bounded process exit."""
        with self._exit_lock:
            if self._exit_flush is None and not self._pruning_stopped:
                self._exit_flush = ExitFlush(self.shutdown)

    def reset_after_fork(self) -> None:
        """Reset local storage and restart maintenance in the child process."""
        self._pruner = None
        self._exit_lock = threading.Lock()
        self._exit_flush = None
        self._shutdown_started = False
        if self._store is not None and not self._pruning_stopped:
            try:
                self._store.reset_after_fork()
                self._pruner = PeriodicPruner(self._store, _PRUNE_INTERVAL_S)
            except Exception:
                warn("sqlite_prune_failed")

    def stop_pruning(self) -> None:
        """Cancel scheduled retention without blocking provider shutdown."""
        self._pruning_stopped = True
        unregister(self)
        with self._exit_lock:
            if self._exit_flush is not None:
                self._exit_flush.cancel()
                self._exit_flush = None
        if self._pruner is not None:
            self._pruner.stop()

    def shutdown(self, timeout_s: float = 2.0) -> None:
        """Flush and stop providers, closing storage even if an exporter fails."""
        with self._exit_lock:
            if self._shutdown_started:
                return
            self._shutdown_started = True
        deadline = time.monotonic() + max(0.0, min(timeout_s, 30.0))
        self.stop_pruning()
        for flush in (self._reader.force_flush, self._traces.force_flush):
            remaining_ms = int(max(0.0, deadline - time.monotonic()) * 1000)
            if remaining_ms <= 0:
                break
            try:
                if not flush(timeout_millis=remaining_ms):
                    warn("flush_failed")
            except Exception:
                warn("flush_failed")
        try:
            self._traces.shutdown()
        finally:
            try:
                self._metrics.shutdown(
                    timeout_millis=max(0.0, deadline - time.monotonic()) * 1000
                )
            finally:
                if self._pruner is not None:
                    self._pruner.join()
                if self._store is not None:
                    self._store.close()

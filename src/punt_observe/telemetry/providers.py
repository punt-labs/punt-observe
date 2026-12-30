"""Own explicit private OTel providers without changing application globals."""

from __future__ import annotations

import importlib
import logging
import os
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from functools import cache, partial
from typing import Any, Self, cast, final, override

import opentelemetry.sdk.resources as sdk_resources
import opentelemetry.sdk.version as sdk_version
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

# The SDK's fork hook imports this lazily, registering another fork hook while
# hooks run; a grandchild then deadlocks in os.fork(). Import it before any fork.
importlib.import_module("concurrent.futures.thread")

_PRUNE_INTERVAL_S = 3600.0
_SDK_VERSION = tuple(int(part) for part in sdk_version.__version__.split(".")[:2])


def _cleanup_failed_setup(shutdown: Callable[[], None]) -> None:
    try:
        shutdown()
    except BaseException:
        warn("setup_cleanup_failed")


@final
@dataclass(frozen=True)
class _SdkLock:
    """A private SDK lock that a fork may copy held, replaced in every child."""

    owner: object
    name: str
    since: tuple[int, int]

    def report_if_missing(self) -> None:
        """Name a lock this SDK version should have, outside the drop limiter."""
        if not hasattr(self.owner, self.name) and self.since <= _SDK_VERSION:
            with suppress(Exception):
                logging.getLogger(__name__).warning(
                    "Telemetry cannot free an SDK lock after fork: %s is missing",
                    self.name,
                )

    def reset_after_fork(self) -> None:
        """Give the child a lock no parent thread can be holding."""
        if hasattr(self.owner, self.name):
            setattr(self.owner, self.name, threading.Lock())


# Registered for the life of the process: a child needs these even when no
# telemetry was open at the fork. The SDK never replaces the service instance id
# lock, and only newer SDKs replace the class lock, from a live provider's hook.
_sdk_locks = (
    _SdkLock(MeterProvider, "_all_metric_readers_lock", (1, 39)),
    _SdkLock(sdk_resources, "_service_instance_id_lock", (1, 43)),
)
for _sdk_lock in _sdk_locks:
    register(_sdk_lock)


@cache
def _report_missing_sdk_locks() -> None:
    """Report once, when the application's logging is likely to be configured."""
    for lock in _sdk_locks:
        lock.report_if_missing()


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
    _owner: int | None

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
        self._owner = os.getpid()
        return self

    def owned(self) -> bool:
        """Tell whether this process still sends through this wrapper."""
        return os.getpid() == self._owner

    def release(self) -> None:
        """Detach the wrapped exporter, leaving it open for another pipeline."""
        self._owner = None

    def export(
        self,
        metrics_data: MetricsData,
        timeout_millis: float = 10_000,
        **kwargs: Any,
    ) -> MetricExportResult:
        """Forward delta batches with the reader's export deadline."""
        if not self.owned():
            return MetricExportResult.SUCCESS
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
        if self.owned():
            cast(Any, self._exporter).shutdown(timeout_millis=timeout_millis, **kwargs)


class _OwnedReader(PeriodicExportingMetricReader):
    """Keep the export timer in the process that built the reader.

    The SDK restarts the timer in every forked descendant. There it returns at
    once, without touching a lock inherited across the fork.
    """

    @override
    def _ticker(self) -> None:
        if cast(_DeltaMetricExporter, self._exporter).owned():
            super()._ticker()


@dataclass(frozen=True, slots=True)
class _MetricPipeline:
    """Collect metrics whose pending points belong to the building process."""

    reader: PeriodicExportingMetricReader
    provider: MeterProvider
    meter: Meter

    @classmethod
    def build(cls, resource: Resource, exporter: MetricExporter) -> _MetricPipeline:
        """Build a reader and provider around an exporter owned by the caller.

        A failure stops whatever was built and leaves the exporter open.
        """
        delta = _DeltaMetricExporter.wrapping(exporter)
        reader = _OwnedReader(
            delta, export_interval_millis=60_000, export_timeout_millis=2000
        )
        try:
            provider = MeterProvider(
                resource=resource,
                metric_readers=[reader],
                views=(
                    View(instrument_name="*", aggregation=DropAggregation()),
                    View(instrument_name="*", meter_name="punt_observe"),
                ),
                shutdown_on_exit=False,
                exemplar_filter=AlwaysOffExemplarFilter(),
            )
            meter = provider.get_meter("punt_observe", "1")
        except BaseException:
            delta.release()
            _cleanup_failed_setup(cast(Any, reader).shutdown)
            raise
        return cls(reader, provider, meter)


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
    _tracer: Tracer
    _metric_exporter: MetricExporter
    _new_metrics: Callable[[], _MetricPipeline]
    _pipeline: _MetricPipeline | None
    _metrics_lock: threading.Lock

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
        self._metrics_lock = threading.Lock()
        _report_missing_sdk_locks()  # Not in the fork hook: a log handler may block.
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
            self._metric_exporter = selected[1]
            self._new_metrics = partial(_MetricPipeline.build, resource, selected[1])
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
            self._pipeline = self._new_metrics()
            metric_cleanup.pop_all()
            metric_cleanup.callback(
                _cleanup_failed_setup, self._pipeline.provider.shutdown
            )
            self._tracer = self._traces.get_tracer("punt_observe", "1")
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

    @property
    def _reader(self) -> PeriodicExportingMetricReader:
        """Collect this process's pending points."""
        return self._own_metrics().reader

    @property
    def _metrics(self) -> MeterProvider:
        """Provide this process's private meters."""
        return self._own_metrics().provider

    @property
    def _meter(self) -> Meter:
        """Create validated instruments."""
        return self._own_metrics().meter

    def _own_metrics(self) -> _MetricPipeline:
        """Return this process's pipeline, building a forked child's on first use."""
        with self._metrics_lock:
            if self._pipeline is None:
                if self._shutdown_started:
                    raise RuntimeError("telemetry is shutting down")
                self._pipeline = self._new_metrics()
            return self._pipeline

    def activate(self) -> None:
        """Retain emitted data until explicit shutdown or bounded process exit."""
        with self._exit_lock:
            if self._exit_flush is None and not self._pruning_stopped:
                self._exit_flush = ExitFlush(self.shutdown)

    def reset_after_fork(self) -> None:
        """Reset storage, maintenance and pending metrics in the child process."""
        self._pipeline = None
        self._metrics_lock = threading.Lock()
        self._pruner = None
        self._exit_lock = threading.Lock()
        self._exit_flush = None
        self._shutdown_started = False
        if self._store is not None:
            try:
                self._store.reset_after_fork()
                if not self._pruning_stopped:
                    self._pruner = PeriodicPruner(self._store, _PRUNE_INTERVAL_S)
            except Exception:
                warn("sqlite_prune_failed")

    def stop_pruning(self) -> None:
        """Cancel scheduled retention without blocking provider shutdown."""
        self._pruning_stopped = True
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
        with self._metrics_lock:
            metrics = self._pipeline
        flushes = [self._traces.force_flush]
        if metrics is not None:
            flushes.insert(0, metrics.reader.force_flush)
        for flush in flushes:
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
                left_ms = max(0.0, deadline - time.monotonic()) * 1000
                if metrics is not None:
                    metrics.provider.shutdown(timeout_millis=left_ms)
                else:  # A forked child that recorded no metric built no reader.
                    cast(Any, self._metric_exporter).shutdown(timeout_millis=left_ms)
            finally:
                # A fork before this point must still reset the child's copy.
                unregister(self)
                if self._pruner is not None:
                    self._pruner.join()
                if self._store is not None:
                    self._store.close()

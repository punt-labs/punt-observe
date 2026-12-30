"""Decide which signals reach private OTel calls, isolating every failure."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import TYPE_CHECKING, Any, ClassVar, cast

from opentelemetry.context import Context
from opentelemetry.trace import Span, Status, StatusCode, set_span_in_context

from punt_observe.telemetry._ports import Host
from punt_observe.telemetry.config import ExporterFactory, TelemetryConfig
from punt_observe.telemetry.schema import (
    IdentifierHash,
    SchemaRegistry,
    SignalSchema,
    Value,
)

_DEFAULT_CONFIG = TelemetryConfig()

if TYPE_CHECKING:
    from punt_observe.telemetry._ports import Pipeline


class Observer:
    """Observe closed-schema signals without changing the caller's result."""

    _host: ClassVar[Host]  # bound by the subclass that knows the process

    def __init__(
        self,
        tool: str,
        schemas: Sequence[SignalSchema],
        config: TelemetryConfig = _DEFAULT_CONFIG,
        *,
        exporter_factory: ExporterFactory | None = None,
    ) -> None:
        self._providers: Pipeline | None = None
        self._registry = SchemaRegistry([])
        self._tool = tool
        self._current: ContextVar[Span | None] = ContextVar("punt_span", default=None)
        self._instruments: dict[tuple[str, int], Any] = {}
        self._lock = threading.Lock()
        self._stopped = False
        try:
            self._registry = SchemaRegistry(list(schemas))
            effective = self._host.resolve(tool, config)
            if effective.enabled:
                self._providers = self._host.capture(tool, effective, exporter_factory)
                self._host.register(self)
        except Exception:
            self._host.warn("initialization_failed")

    def reset_after_fork(self) -> None:
        """Drop the lock and instruments inherited from the parent process."""
        self._lock = threading.Lock()
        self._instruments = {}

    def _validate(
        self, name: str, version: int, attrs: Mapping[str, object], kind: str
    ) -> dict[str, Value] | None:
        if self._providers is None or self._stopped:
            return None
        try:
            schema = self._registry.get(name, version)
            if (
                schema is None
                or schema.kind != kind
                or not name.startswith(self._tool + ".")
            ):
                self._host.warn("unknown_schema_or_kind")
                return None
            validated = self._registry.validate(name, version, attrs)
            if isinstance(validated, str):
                self._host.warn(validated)
                return None
            validated["punt.schema_version"] = version
            self._providers.activate()
            return validated
        except Exception:
            self._host.warn("validation_failed")
            return None

    @contextmanager
    def span(self, name: str, version: int, **attrs: object) -> Generator[None]:
        """Observe a span without capturing exception text or suppressing errors.

        Exceptions from the caller's context propagate unchanged; instrumentation
        failures never do. An optional declared outcome enum receives ok/error.
        """
        started = self._start_span(name, version, attrs)
        failed = False
        try:
            yield
        except BaseException:
            failed = True
            raise
        finally:
            if started is not None:
                self._end_span(started[0], name, version, failed=failed)
                self._current.reset(started[1])

    def _start_span(
        self, name: str, version: int, attrs: Mapping[str, object]
    ) -> tuple[Span, Token[Span | None]] | None:
        try:
            validated = self._validate(name, version, attrs, "span")
            if validated is None or self._providers is None:
                return None
            parent = self._current.get()
            context = set_span_in_context(parent, Context()) if parent else Context()
            active = self._providers.tracer.start_span(
                name, context=context, attributes=validated
            )
            return active, self._current.set(active)
        except Exception:
            self._host.warn("span_start_failed")
            return None

    def _end_span(self, active: Span, name: str, version: int, *, failed: bool) -> None:
        try:
            outcome = "error" if failed else "ok"
            check = self._registry.validate(name, version, {"outcome": outcome})
            if isinstance(check, dict):
                active.set_attribute("outcome", outcome)
            active.set_status(Status(StatusCode.ERROR if failed else StatusCode.OK))
            active.end()
        except Exception:
            self._host.warn("span_end_failed")

    def event(self, name: str, version: int, **attrs: object) -> None:
        """Observe a validated event on the private current span or its own span."""
        try:
            validated = self._validate(name, version, attrs, "event")
            if validated is None or self._providers is None:
                return
            current = self._current.get()
            if current is not None and current.is_recording():
                current.add_event(name, validated)
            else:
                validated["punt.signal"] = "event"
                now = time.time_ns()
                span = self._providers.tracer.start_span(
                    name, context=Context(), attributes=validated, start_time=now
                )
                span.end(end_time=now)
        except Exception:
            self._host.warn("event_failed")

    def _metric(
        self,
        name: str,
        version: int,
        value: float,
        attrs: Mapping[str, object],
        kind: str,
    ) -> None:
        try:
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                self._host.warn("invalid_measurement")
                return
            validated = self._validate(name, version, attrs, kind)
            if validated is None or self._providers is None:
                return
            schema = self._registry.get(name, version)
            if schema is None:
                return
            instrument = self._instrument(name, version, kind, schema.unit)
            if kind == "counter":
                cast(Any, instrument).add(value, validated, context=Context())
            else:
                cast(Any, instrument).record(value, validated, context=Context())
        except Exception:
            self._host.warn("metric_failed")

    def _instrument(self, name: str, version: int, kind: str, unit: str) -> object:
        """Return the one instrument for a signal, creating it on first use."""
        key = (name, version)
        with self._lock:
            instrument = self._instruments.get(key)
            if instrument is None and self._providers is not None:
                meter = self._providers.meter
                create = (
                    meter.create_counter
                    if kind == "counter"
                    else meter.create_histogram
                )
                instrument = create(name, unit=unit)
                self._instruments[key] = instrument
            return instrument

    def count(self, name: str, version: int, n: int = 1, **attrs: object) -> None:
        """Add a nonnegative count after validating its declared attributes."""
        if type(n) is not int:
            self._host.warn("invalid_count")
            return
        self._metric(name, version, n, attrs, "counter")

    def record(self, name: str, version: int, value: float, **attrs: object) -> None:
        """Record a finite nonnegative histogram value in schema-declared units."""
        self._metric(name, version, value, attrs, "histogram")

    def hash_id(self, value: str) -> IdentifierHash:
        """Derive a salted identifier, returning an invalid sentinel on failure."""
        if self._providers is None or self._stopped:
            return IdentifierHash("")
        try:
            return self._host.hash_identifier(value)
        except Exception:
            self._host.warn("identifier_failed")
            return IdentifierHash("")

    @staticmethod
    def length(text: str) -> int:
        """Return content length without retaining or exporting the content."""
        try:
            return len(text)
        except Exception:
            return 0

    def shutdown(self, timeout_s: float = 2.0) -> None:
        """Stop capture and bound waiting for private-provider flushing."""
        if self._stopped:
            return
        self._stopped = True
        if self._providers is None:
            return
        providers = self._providers

        def finish() -> None:
            try:
                self._host.unregister(self)
                providers.shutdown(timeout_s=timeout_s)
            except Exception:
                self._host.warn("shutdown_failed")

        try:
            worker = threading.Thread(
                target=finish, name="punt-observe-shutdown", daemon=True
            )
            worker.start()
            worker.join(timeout=max(0, min(timeout_s, 30)))
        except Exception:
            self._host.warn("shutdown_failed")

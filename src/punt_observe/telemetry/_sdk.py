"""Adapt the OpenTelemetry SDK where its defaults do not suit private providers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from inspect import signature
from typing import Any, cast

from opentelemetry.metrics import NoOpMeterProvider
from opentelemetry.sdk.metrics.export import (
    Metric,
    MetricsData,
    ResourceMetrics,
    ScopeMetrics,
)

from punt_observe.telemetry._int64 import INT64

_NOOP_METER_PROVIDER = NoOpMeterProvider()


def private_meter_options(
    factory: Callable[..., object],
) -> dict[str, NoOpMeterProvider]:
    """Disable SDK self-metrics where the installed version supports them."""
    if "meter_provider" in signature(factory).parameters:
        return {"meter_provider": _NOOP_METER_PROVIDER}
    return {}


def fit_totals(data: MetricsData) -> MetricsData:
    """Return the batch with every integer inside the exporters' range.

    Admitted values can add up past 64 bits, which would make an exporter lose
    the whole batch, so totals are checked after aggregation. A wide total is
    sent as floating point, and one past the float range as infinity.
    """
    return replace(data, resource_metrics=[_resource(r) for r in data.resource_metrics])


def _resource(resource: ResourceMetrics) -> ResourceMetrics:
    return replace(resource, scope_metrics=[_scope(s) for s in resource.scope_metrics])


def _scope(scope: ScopeMetrics) -> ScopeMetrics:
    return replace(scope, metrics=[_metric(m) for m in scope.metrics])


def _metric(metric: Metric) -> Metric:
    data = cast(Any, metric.data)
    points = [_point(point) for point in data.data_points]
    return replace(metric, data=replace(data, data_points=points))


def _point(point: Any) -> Any:
    wide = {
        name: _floating(total)
        for name in ("value", "sum", "min", "max")
        if type(total := getattr(point, name, None)) is int and total not in INT64
    }
    return replace(point, **wide) if wide else point


def _floating(total: int) -> float:
    try:
        return float(total)
    except OverflowError:
        return float("inf") if total > 0 else float("-inf")

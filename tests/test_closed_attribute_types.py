"""Schemas and their attributes are the built-in types and no others."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from typing import Any, override

import pytest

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
    open_telemetry,
)
from punt_observe.telemetry.schema import usable_measurement

_INTEGERS = (IntAttr, CountAttr, SizeAttr, LengthAttr)
_BUILT_INS: tuple[tuple[type, dict[str, object]], ...] = (
    (EnumAttr, {"values": ("ok",)}),
    (BoolAttr, {}),
    (DurationAttr, {}),
    (HashAttr, {}),
    *((kind, {}) for kind in _INTEGERS),
)


def _subclass(kind: type, members: dict[str, Any], **declared: object) -> Any:
    return type("Caller", (kind,), members)(**declared)


def _refused(attributes: Mapping[str, Any]) -> None:
    with pytest.raises(ValueError, match="unknown attribute specification"):
        SignalSchema("test.cli.run", 1, "span", attributes)


def _admit_anything(self: object, value: object) -> object:
    return value


def _require_nothing(self: object) -> None:
    return None


def _every_integer(self: object) -> range:
    return range(-(2**80), 2**80)


@pytest.mark.parametrize(("kind", "declared"), _BUILT_INS)
def test_each_built_in_type_is_accepted(
    kind: type, declared: dict[str, object]
) -> None:
    SignalSchema("test.cli.run", 1, "span", {"a": kind(**declared)})


@pytest.mark.parametrize(("kind", "declared"), _BUILT_INS)
@pytest.mark.parametrize(
    "members", [{}, {"admit": _admit_anything}], ids=["plain", "admit"]
)
def test_a_subclass_of_a_built_in_type_is_refused(
    kind: type, declared: dict[str, object], members: dict[str, Any]
) -> None:
    _refused({"a": _subclass(kind, members, **declared)})


@pytest.mark.parametrize("kind", _INTEGERS)
def test_a_subclass_overriding_require_valid_is_refused(kind: type) -> None:
    members = {"require_valid": _require_nothing}
    _refused({"a": _subclass(kind, members, unit="furlong")})


@pytest.mark.parametrize("kind", _INTEGERS)
def test_a_subclass_overriding_the_admissible_range_is_refused(kind: type) -> None:
    _refused({"a": _subclass(kind, {"_admissible": _every_integer})})


class _Swapping(Mapping[str, Any]):
    """Hand out a built-in spec once, then a subclass of it."""

    def __init__(self) -> None:
        self._specs = [IntAttr(), _subclass(IntAttr, {"admit": _admit_anything})]

    @override
    def __getitem__(self, key: str) -> Any:
        return self._specs.pop(0) if len(self._specs) > 1 else self._specs[0]

    @override
    def __iter__(self) -> Iterator[str]:
        return iter(("a",))

    @override
    def __len__(self) -> int:
        return 1


def test_the_schema_keeps_the_specs_it_validated() -> None:
    schema = SignalSchema("test.cli.run", 1, "span", _Swapping())
    assert type(schema.attributes["a"]) is IntAttr


def _skip_validation(self: object) -> None:
    return None


def _caller_schema(members: dict[str, Any]) -> Any:
    return type("Caller", (SignalSchema,), members)("test.cli.run", 1, "span")


@pytest.mark.parametrize(
    "members", [{}, {"__post_init__": _skip_validation}], ids=["plain", "unchecked"]
)
def test_the_registry_refuses_a_subclass_of_signal_schema(
    members: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="unknown schema type"):
        SchemaRegistry([_caller_schema(members)])


class _SwappingList(list[SignalSchema]):
    """Yield built-in schemas once, then a subclass."""

    _reads = 0

    @override
    def __iter__(self) -> Iterator[SignalSchema]:
        self._reads += 1
        if self._reads == 1:
            return super().__iter__()
        return iter([_caller_schema({})])


def test_the_registry_keeps_the_schemas_it_validated() -> None:
    schemas = _SwappingList([SignalSchema("test.cli.run", 1, "span")])
    assert type(SchemaRegistry(schemas).get("test.cli.run", 1)) is SignalSchema


def test_telemetry_stays_off_for_a_caller_schema_type(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    telemetry = open_telemetry("test", [_caller_schema({})])
    telemetry.shutdown(5)
    assert caplog.messages == ["Telemetry dropped: initialization_failed"]


class _EqualsAnything(type):
    """A metaclass whose classes compare equal to every other class."""

    @override
    def __eq__(cls, other: object) -> bool:
        return True

    @override
    def __hash__(cls) -> int:
        return 0


def _posing(kind: type, members: dict[str, Any]) -> Any:
    return _EqualsAnything("Posing", (kind,), members)


@pytest.mark.parametrize(("kind", "declared"), _BUILT_INS)
def test_a_subclass_whose_type_equals_anything_is_refused(
    kind: type, declared: dict[str, object]
) -> None:
    spec = _posing(kind, {"admit": _admit_anything})(**declared)
    _refused({"a": spec})


def _contains_anything(self: object, value: object) -> bool:
    return True


def test_enum_values_in_a_posing_container_are_refused() -> None:
    values = _posing(tuple, {"__contains__": _contains_anything})(("ok",))
    with pytest.raises(ValueError, match="invalid closed enum"):
        EnumAttr(values)


def test_a_posing_integer_is_not_admitted_as_a_duration() -> None:
    assert DurationAttr().admit(_posing(int, {})(2**70)) is None


def test_a_posing_integer_is_not_a_usable_measurement() -> None:
    assert usable_measurement(_posing(int, {})(2**70)) is None

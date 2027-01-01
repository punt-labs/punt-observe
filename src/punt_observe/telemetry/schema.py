"""Validate versioned, closed attribute schemas before reaching OpenTelemetry."""

from __future__ import annotations

import re
import sys
from collections.abc import Mapping
from dataclasses import InitVar, dataclass, field
from types import MappingProxyType
from typing import ClassVar, Literal, Self, cast, final

from punt_observe.telemetry._hash_provenance import HASH_TOKEN
from punt_observe.telemetry._int64 import INT64

_UNITS = ("1", "ms", "s", "By")


def _is_exactly(value: object, *kinds: type) -> bool:
    """Match the exact type by identity; `in` would consult a metaclass's __eq__."""
    return any(type(value) is kind for kind in kinds)


@dataclass(frozen=True, slots=True)
class IdentifierHash:
    """Carry a shared-API-derived opaque identifier digest."""

    value: str
    _proof: InitVar[object | None] = field(default=None, kw_only=True)
    _attestation: tuple[object, str] | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self, _proof: object | None) -> None:
        if _proof is HASH_TOKEN:
            object.__setattr__(self, "_attestation", (HASH_TOKEN, self.value))

    def is_derived(self) -> bool:
        """Return whether the internal identifier hasher attested this value."""
        return (
            self._attestation is not None
            and self._attestation[0] is HASH_TOKEN
            and self._attestation[1] == self.value
        )


@final
@dataclass(frozen=True, slots=True)
class EnumAttr:
    """Allow only explicitly declared string constants."""

    values: tuple[str, ...] | frozenset[str]

    def __post_init__(self) -> None:
        if (
            not _is_exactly(self.values, tuple, frozenset)
            or not self.values
            or any(
                type(value) is not str or not re.fullmatch(r"[a-z][a-z0-9_-]*", value)
                for value in self.values
            )
        ):
            raise ValueError("invalid closed enum")

    def admit(self, value: object) -> Value | None:
        """Return the value to export, or None to reject it."""
        return value if type(value) is str and value in self.values else None


@final
@dataclass(frozen=True, slots=True)
class BoolAttr:
    """Allow only a boolean value."""

    def admit(self, value: object) -> Value | None:
        """Return the value to export, or None to reject it."""
        return value if type(value) is bool else None


@dataclass(frozen=True, slots=True)
class IntAttr:
    """Allow a signed 64-bit integer within inclusive bounds and declared units.

    Only CountAttr, SizeAttr and LengthAttr build on it. SignalSchema refuses any
    other subclass.
    """

    unit: str = "1"
    min: int | None = None
    max: int | None = None
    _nonnegative: ClassVar[bool] = False

    def require_valid(self) -> None:
        """Refuse a definition whose unit or bounds are unusable.

        Raises:
            ValueError: The unit or the bounds are invalid.
        """
        if self.unit not in _UNITS or not self._has_usable_bounds():
            raise ValueError("invalid integer specification")
        if self._nonnegative and (type(self.min) is not int or self.min < 0):
            raise ValueError("nonnegative attribute requires a nonnegative minimum")

    def _has_usable_bounds(self) -> bool:
        if self.min is not None and type(self.min) is not int:
            return False
        if self.max is not None and type(self.max) is not int:
            return False
        return bool(self._admissible())

    def _admissible(self) -> range:
        """Return the integers inside both the declared bounds and 64 bits."""
        low = INT64[0] if self.min is None else max(self.min, INT64[0])
        high = INT64[-1] if self.max is None else min(self.max, INT64[-1])
        return range(low, high + 1)

    def admit(self, value: object) -> Value | None:
        """Return the value to export, or None to reject it."""
        if type(value) is not int:
            return None
        return value if value in self._admissible() else None


@final
@dataclass(frozen=True, slots=True)
class DurationAttr:
    """Allow a finite nonnegative duration in milliseconds.

    Integer durations stop at signed 64 bits; float durations do not.
    """

    unit: Literal["ms"] = "ms"

    def __post_init__(self) -> None:
        if self.unit not in ("ms",):
            raise ValueError("duration unit must be ms")

    def admit(self, value: object) -> Value | None:
        """Return the value to export, or None to reject it."""
        if not _is_exactly(value, int, float) or not isinstance(value, int | float):
            return None
        high = INT64[-1] if type(value) is int else sys.float_info.max
        return value if 0 <= value <= high else None


@final
@dataclass(frozen=True, slots=True)
class CountAttr(IntAttr):
    """Allow a nonnegative integer count."""

    min: int = 0
    _nonnegative: ClassVar[bool] = True


@final
@dataclass(frozen=True, slots=True)
class SizeAttr(IntAttr):
    """Allow a nonnegative byte size."""

    unit: str = "By"
    min: int = 0
    _nonnegative: ClassVar[bool] = True


@final
@dataclass(frozen=True, slots=True)
class LengthAttr(IntAttr):
    """Allow a nonnegative derived content length."""

    min: int = 0
    _nonnegative: ClassVar[bool] = True


@final
@dataclass(frozen=True, slots=True)
class HashAttr:
    """Allow only an IdentifierHash, never an arbitrary string."""

    def admit(self, value: object) -> Value | None:
        """Return the digest to export, or None to reject the value."""
        if type(value) is not IdentifierHash or not value.is_derived():
            return None
        return value.value if re.fullmatch(r"[0-9a-f]{32}", value.value) else None


def usable_measurement(value: object) -> float | None:
    """Return what a counter or histogram may be given, or None to reject it.

    An integer past 64 bits is returned as a float, because the SDK's integer
    sum of such values could not take a later float. Summing in floating point
    can round away small later increments.
    """
    if not _is_exactly(value, int, float) or not isinstance(value, int | float):
        return None
    if not 0 <= value <= sys.float_info.max:
        return None
    return float(value) if type(value) is int and value not in INT64 else value


type AttributeSpec = EnumAttr | BoolAttr | IntAttr | DurationAttr | HashAttr
type Value = str | bool | int | float
type Kind = Literal["span", "event", "counter", "histogram"]

# The closed set, matched by exact type: a subclass could admit what OTel must not see.
_ATTRIBUTE_TYPES = (
    EnumAttr,
    BoolAttr,
    IntAttr,
    CountAttr,
    SizeAttr,
    LengthAttr,
    DurationAttr,
    HashAttr,
)


@final
@dataclass(frozen=True, slots=True)
class SignalSchema:
    """Declare a versioned signal and its attribute allowlist.

    Each attribute spec is an instance of EnumAttr, BoolAttr, IntAttr, CountAttr,
    SizeAttr, LengthAttr, DurationAttr or HashAttr. Caller-defined attribute
    types, subclasses of these included, are refused.

    Raises:
        ValueError: The name, version, kind or attribute definition is invalid.
    """

    name: str
    version: int
    kind: Kind
    attributes: Mapping[str, AttributeSpec] = field(
        default_factory=dict[str, AttributeSpec]
    )
    unit: str = "1"

    def __post_init__(self) -> None:
        self._require_identity()
        attributes = dict(self.attributes)  # keep exactly what was validated
        for key, spec in attributes.items():
            self._require_attribute(key, spec)
        object.__setattr__(self, "attributes", MappingProxyType(attributes))

    def _require_identity(self) -> None:
        if (
            not re.fullmatch(r"[a-z][a-z0-9-]{0,63}\.[a-z_]+\.[a-z_]+", self.name)
            or type(self.version) is not int
            or self.version not in range(1, INT64.stop)
            or self.kind not in ("span", "event", "counter", "histogram")
        ):
            raise ValueError("invalid signal schema")
        if self.unit not in _UNITS:
            raise ValueError("invalid unit")

    def _require_attribute(self, key: str, spec: AttributeSpec) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", key):
            raise ValueError("invalid attribute name")
        if not _is_exactly(spec, *_ATTRIBUTE_TYPES):
            raise ValueError("unknown attribute specification")
        if isinstance(spec, IntAttr):
            spec.require_valid()


class SchemaRegistry:
    """Resolve registered versions and reject all undeclared attributes.

    Raises:
        ValueError: A schema is not exactly a SignalSchema, or is declared twice.
    """

    _schemas: dict[tuple[str, int], SignalSchema]

    def __getnewargs__(self) -> tuple[tuple[SignalSchema, ...]]:
        """Let ``copy`` and ``pickle`` rebuild through ``__new__``."""
        return (tuple(self._schemas.values()),)

    def __new__(cls, schemas: tuple[SignalSchema, ...] | list[SignalSchema]) -> Self:
        """Index the schemas by name and version."""
        self = super().__new__(cls)
        schemas = tuple(schemas)  # keep exactly what was validated
        if any(type(cast(object, s)) is not SignalSchema for s in schemas):
            raise ValueError("unknown schema type")
        self._schemas = {(s.name, s.version): s for s in schemas}
        if len(self._schemas) != len(schemas):
            raise ValueError("duplicate schema")
        return self

    def get(self, name: str, version: int) -> SignalSchema | None:
        """Return a declared schema, or None for an unknown name/version."""
        if type(version) is not int:
            return None
        return self._schemas.get((name, version))

    def validate(
        self, name: str, version: int, attrs: Mapping[str, object]
    ) -> dict[str, Value] | str:
        """Return typed attributes, or a content-free rejection reason code."""
        schema = self.get(name, version)
        if schema is None:
            return "unknown_schema"
        result: dict[str, Value] = {}
        for key, value in attrs.items():
            spec = schema.attributes.get(key)
            if spec is None:
                return "unknown_attribute"
            admitted = spec.admit(value)
            if admitted is None:
                return (
                    "wrong_hash"
                    if isinstance(spec, HashAttr)
                    else "wrong_type_or_range"
                )
            result[key] = admitted
        return result

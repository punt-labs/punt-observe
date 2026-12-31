"""Objects built in ``__new__`` can still be copied."""

from __future__ import annotations

import copy

from punt_observe.logging import LogRedactor
from punt_observe.telemetry import SchemaRegistry


def test_a_schema_registry_can_be_copied() -> None:
    registry = SchemaRegistry(())

    assert isinstance(copy.deepcopy(registry), SchemaRegistry)


def test_the_redactor_can_be_copied() -> None:
    assert copy.copy(LogRedactor).settle("bearer abc123") == "bearer [bearer]"

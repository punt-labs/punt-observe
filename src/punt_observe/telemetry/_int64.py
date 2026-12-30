"""Name the integer range that OTLP and SQLite can carry."""

from __future__ import annotations

from typing import Final

INT64: Final = range(-(2**63), 2**63)

"""Provide private diagnostics and schema-validated telemetry for Punt Labs."""

from __future__ import annotations

from importlib.metadata import version

__version__ = version("punt-observe")
__all__ = ["__version__"]

"""Redact log lines on this machine, whose home paths must not be written."""

from __future__ import annotations

from typing import Final

from punt_observe.logging.home_paths import mask_home_paths
from punt_observe.logging.redactor import Redaction

LogRedactor: Final = Redaction(mask_home_paths)
"""The redaction rules applied with the current user's home directories."""

"""Redact log lines on this machine, whose home paths must not be written."""

from __future__ import annotations

from typing import final, override

from punt_observe.logging.home_paths import mask_home_paths
from punt_observe.logging.redactor import Redaction


@final
class LogRedactor(Redaction):
    """Apply the redaction rules with the current user's home directories."""

    __slots__ = ()

    @classmethod
    @override
    def _mask_home(cls, text: str) -> str:
        return mask_home_paths(text)

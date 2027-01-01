"""Write formatted private diagnostics through the atomic append sink."""

from __future__ import annotations

import logging
import sys
from contextlib import suppress
from dataclasses import dataclass
from typing import TextIO, override

from punt_observe.logging.append_log import AtomicAppendLog
from punt_observe.logging.formatter import RedactingFormatter, bounded, withheld
from punt_observe.logging.home_redactor import LogRedactor


def _report_failure() -> None:
    with suppress(Exception):
        if sys.__stderr__ is not None:
            sys.__stderr__.write("punt-observe: record withheld: logging failure\n")


def _redacted_format(
    record: logging.LogRecord, formatter: logging.Formatter | None
) -> str:
    try:
        selected = formatter if formatter is not None else RedactingFormatter()
        settled = LogRedactor.settle(selected.format(record))
        if settled is not None:
            return bounded(settled)
    except Exception:
        pass
    return withheld(record)


class _RedactedHandler(logging.Handler):
    """Redact final output independently of the selected formatter."""

    def format(self, record: logging.LogRecord) -> str:
        """Return the redacted line for *record*."""
        return _redacted_format(record, self.formatter)


class RedactingStreamHandler(_RedactedHandler, logging.StreamHandler[TextIO]):
    """Keep raw records out of Python's default stream failure report."""

    @override
    def handleError(self, record: logging.LogRecord) -> None:
        """Report fixed metadata only, never original arguments or exceptions."""
        _report_failure()


@dataclass(eq=False, repr=False)
class PrivateFileHandler(_RedactedHandler):
    """Append redacted records without recursive logging on sink errors."""

    _sink: AtomicAppendLog

    def __post_init__(self) -> None:
        super().__init__()

    def emit(self, record: logging.LogRecord) -> None:
        """Write one escaped physical line, including a bounded terminal newline."""
        try:
            self._sink.append_redacted(self.format(record))
        except Exception:
            _report_failure()

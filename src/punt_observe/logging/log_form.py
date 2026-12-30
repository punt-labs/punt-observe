"""Port the quarry log_form.py reference (MIT, Punt Labs).

The one shape a URL takes in a log: host and port, never any of the path.
"""

from __future__ import annotations

import unicodedata

_UNSAFE = frozenset({"Cc", "Cf", "Zl", "Zp"})


def log_form(scheme: str, netloc: str, path: str) -> str:
    """Return the log form ``scheme://host[:port]/…(segments=N)`` of a URL.

    A secret can live in any path segment and no heuristic recognizes every token
    (a JWT, padded base64, a short code), so a log shows how many segments a path
    had and nothing of what they said.
    """
    count = len([part for part in path.split("/") if part])
    return f"{_safe(scheme)}://{_safe(netloc)}/…(segments={count})"


def _safe(text: str) -> str:
    """Escape the control, format and separator characters in *text*.

    ``UrlSyntax`` refuses them, so only the tolerant reading of a refused URL
    can carry one here; they must not reorder or forge a log line.
    """
    return "".join(_escaped(ch) for ch in text)


def _escaped(ch: str) -> str:
    r"""Return *ch*, or its ``\xNN`` / ``\uNNNN`` escape when it is unsafe."""
    if unicodedata.category(ch) not in _UNSAFE:
        return ch
    return f"\\x{ord(ch):02x}" if ord(ch) <= 0xFF else f"\\u{ord(ch):04x}"

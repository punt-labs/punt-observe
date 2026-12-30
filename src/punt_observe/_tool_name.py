"""Name the rule a tool name must meet before it reaches a path or a signal."""

from __future__ import annotations

import re


def require_tool_name(tool: str) -> str:
    """Return the name when it is a bounded lowercase slug.

    Raises:
        ValueError: The name is anything else.
    """
    if re.fullmatch(r"[a-z][a-z0-9-]{0,63}", tool) is None:
        raise ValueError("invalid tool name")
    return tool

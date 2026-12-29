"""Keep reordering characters out of source, where a reviewer cannot see them."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BIDI = re.compile("[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def test_python_sources_spell_bidi_controls_as_escapes() -> None:
    found = [
        f"{path.relative_to(REPO)}:{number}"
        for directory in ("src", "tests", "smoke")
        for path in sorted((REPO / directory).rglob("*.py"))
        for number, line in enumerate(path.read_text("utf-8").splitlines(), 1)
        if BIDI.search(line)
    ]
    assert found == []

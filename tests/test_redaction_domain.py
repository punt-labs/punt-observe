"""The redaction rules run without reading the machine they run on."""

from __future__ import annotations

import pytest

from punt_observe.logging.redactor import Redaction


def _fixed_home(text: str) -> str:
    return text.replace("/srv/someone", "~")


def test_rules_mask_secrets_using_only_the_home_they_are_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", "/srv/other")

    masked = Redaction(_fixed_home).settle("/srv/someone/x /srv/other/y bearer abc123")

    assert masked == "~/x /srv/other/y bearer [bearer]"

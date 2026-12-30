"""The redaction rules run without reading the machine they run on."""

from __future__ import annotations

from typing import override

import pytest

from punt_observe.logging.redaction import Redaction


class _FixedHome(Redaction):
    @classmethod
    @override
    def _mask_home(cls, text: str) -> str:
        return text.replace("/srv/someone", "~")


def test_rules_mask_secrets_using_only_the_home_they_are_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", "/srv/other")

    masked = _FixedHome.settle("/srv/someone/x /srv/other/y bearer abc123")

    assert masked == "~/x /srv/other/y bearer [bearer]"


def test_rules_without_a_home_source_refuse_to_show_the_text() -> None:
    with pytest.raises(NotImplementedError):
        Redaction.settle("/srv/someone/x")

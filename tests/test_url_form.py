"""Clients can write a URL to a log without its path."""

from __future__ import annotations

from urllib.parse import urlsplit

from punt_observe.logging import LogRedactor


def test_a_url_shows_its_host_and_hides_its_path() -> None:
    shown = LogRedactor.url_form(urlsplit("https://example.com:8443/secret/token"))

    assert shown == "https://example.com:8443/…(segments=2)"


def test_a_url_cannot_start_a_new_log_line() -> None:
    assert "\n" not in LogRedactor.url_form(urlsplit("https://evil\u2028host/"))


def test_a_url_never_shows_its_username_or_password() -> None:
    shown = LogRedactor.url_form(urlsplit("https://bob:s3cr@t@example.com/a"))

    assert shown == "https://example.com/…(segments=1)"

"""The smoke OTLP receiver stores the two signal paths and refuses every other."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from smoke.otlp_receiver import capture_handler

type Seen = list[tuple[str, bytes]]


@pytest.fixture
def receiver(tmp_path: Path) -> Iterator[tuple[int, Path, Seen]]:
    output = tmp_path / "output"
    output.mkdir()
    seen: Seen = []
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        capture_handler(output, lambda path, body, _headers: seen.append((path, body))),
    )
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield server.server_address[1], output, seen
    finally:
        server.shutdown()
        server.server_close()
        worker.join(5)


def post(port: int, path: str, body: bytes = b"payload") -> int:
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("POST", path, body=body)
        return connection.getresponse().status
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("path", "name"),
    [("/v1/traces", "traces.pb"), ("/v1/metrics", "metrics.pb")],
)
def test_signal_paths_are_stored_under_fixed_names(
    receiver: tuple[int, Path, Seen], path: str, name: str
) -> None:
    port, output, seen = receiver
    assert post(port, path) == 200
    assert [entry.name for entry in output.iterdir()] == [name]
    assert (output / name).read_bytes() == b"payload"
    assert seen == [(path, b"payload")]


@pytest.mark.parametrize(
    "path",
    [
        "/evil",
        "/v1/logs",
        "/v1/traces/",
        "/v1/traces?x=1",
        "/v1/traces/..",
        "/v1/..",
        "/",
    ],
)
def test_every_other_path_is_refused_and_writes_nothing(
    receiver: tuple[int, Path, Seen], path: str
) -> None:
    port, output, seen = receiver
    assert post(port, path) == 404
    assert list(output.iterdir()) == []
    assert seen == []


def test_the_captured_file_never_leaves_the_output_directory(
    receiver: tuple[int, Path, Seen], tmp_path: Path
) -> None:
    port, output, _seen = receiver
    assert post(port, "/v1/../../escaped") == 404
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["output"]
    assert list(output.iterdir()) == []

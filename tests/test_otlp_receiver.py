"""The smoke OTLP receiver stores the two signal paths and refuses every other."""

from __future__ import annotations

import socket
import threading
from collections.abc import Iterator
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from smoke.otlp_receiver import capture_handler

type Seen = list[tuple[str, bytes]]
type Running = tuple[int, Path, Seen, list[str]]


@pytest.fixture
def receiver(tmp_path: Path) -> Iterator[Running]:
    output = tmp_path / "output"
    output.mkdir()
    seen: Seen = []
    refused: list[str] = []
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        capture_handler(
            output, lambda path, body, _headers: seen.append((path, body)), refused
        ),
    )
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield server.server_address[1], output, seen, refused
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
    receiver: Running, path: str, name: str
) -> None:
    port, output, seen, refused = receiver
    assert post(port, path) == 200
    assert [entry.name for entry in output.iterdir()] == [name]
    assert (output / name).read_bytes() == b"payload"
    assert seen == [(path, b"payload")]
    assert refused == []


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
def test_every_other_path_is_refused_reported_and_writes_nothing(
    receiver: Running, path: str
) -> None:
    port, output, seen, refused = receiver
    assert post(port, path) == 404
    assert list(output.iterdir()) == []
    assert seen == []
    assert refused == [path]


@pytest.mark.parametrize(
    "header",
    ["", "Content-Length: -1\r\n", "Content-Length: many\r\n", "Content-Length: \r\n"],
)
def test_a_signal_without_a_usable_length_is_refused_not_stored_empty(
    receiver: Running, header: str
) -> None:
    port, output, seen, refused = receiver
    with socket.create_connection(("127.0.0.1", port), timeout=5) as connection:
        connection.sendall(
            f"POST /v1/traces HTTP/1.1\r\nHost: receiver\r\n{header}\r\n".encode()
        )
        status = connection.makefile("rb").readline().split()[1]
    assert status == b"411"
    assert list(output.iterdir()) == []
    assert seen == []
    assert refused == ["/v1/traces"]


def test_the_captured_file_never_leaves_the_output_directory(
    receiver: Running, tmp_path: Path
) -> None:
    port, output, _seen, _refused = receiver
    assert post(port, "/v1/../../escaped") == 404
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["output"]
    assert list(output.iterdir()) == []

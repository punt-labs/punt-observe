"""Store OTLP HTTP exports for the two signal paths and refuse every other path."""

from __future__ import annotations

from collections.abc import Callable
from http.server import BaseHTTPRequestHandler
from pathlib import Path

CAPTURES = {"/v1/traces": "traces.pb", "/v1/metrics": "metrics.pb"}

type Record = Callable[[str, bytes, dict[str, str]], None]


def capture_handler(output: Path, record: Record) -> type[BaseHTTPRequestHandler]:
    """Build a handler that writes each signal body under its fixed file name.

    The file name comes from ``CAPTURES``, never from the request, so a request
    cannot choose where its body is written. Any other path gets 404 and its
    body is neither read nor stored.
    """

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            name = CAPTURES.get(self.path)
            if name is None:
                self.send_error(404)
                return
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            (output / name).write_bytes(body)
            record(self.path, body, dict(self.headers))
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    return Receiver

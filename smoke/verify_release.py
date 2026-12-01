"""Download only the registry wheel whose SHA256 matches the build artifact."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from urllib.parse import quote, urlsplit
from urllib.request import urlopen

_INDICES: dict[str, tuple[str, str, str]] = {
    "testpypi": (
        "TestPyPI",
        "https://test.pypi.org",
        "test-files.pythonhosted.org",
    ),
    "pypi": (
        "PyPI",
        "https://pypi.org",
        "files.pythonhosted.org",
    ),
}


def download_release(
    built: Path,
    version: str,
    destination: Path,
    *,
    index: str = "testpypi",
) -> Path:
    if index not in _INDICES:
        raise ValueError(f"Unknown index: {index!r}")
    label, base_url, file_host = _INDICES[index]
    with built.open("rb") as stream:
        expected = hashlib.file_digest(stream, "sha256").hexdigest()
    endpoint = f"{base_url}/pypi/punt-observe/{quote(version, safe='')}/json"
    with urlopen(endpoint, timeout=30) as response:
        metadata = json.load(response)
    matches = [
        file for file in metadata.get("urls", []) if file["filename"] == built.name
    ]
    if len(matches) != 1:
        raise ValueError(f"{label}: expected exactly one file named {built.name}")
    file = matches[0]
    if file.get("digests", {}).get("sha256") != expected:
        raise ValueError(f"{label}: advertised SHA256 differs from build artifact")
    url = file["url"]
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != file_host:
        raise ValueError(f"{label}: wheel URL is not on the {label} file host")
    with urlopen(url, timeout=30) as response:
        body = response.read()
    if hashlib.sha256(body).hexdigest() != expected:
        raise ValueError(f"{label}: downloaded SHA256 differs from build artifact")
    destination.mkdir(parents=True, exist_ok=True)
    path = destination / built.name
    path.write_bytes(body)
    return path


if __name__ == "__main__":
    index_name = sys.argv[4] if len(sys.argv) > 4 else "testpypi"
    wheel = download_release(
        Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), index=index_name
    )
    label = _INDICES[index_name][0]
    sys.stdout.write(f"Verified {label} wheel against build artifact: {wheel}\n")

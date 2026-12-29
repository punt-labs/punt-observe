"""Install an explicit release wheel or one produced by a fresh build."""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

from gates import built_wheel, require

# A path uv cannot read as an option: no leading dash, only ordinary characters.
SAFE_PATH = r"(?!-)[\w\u0300-\u036f./ +=:~@!,()\[\]{}'&#%-]+"


def install(venv: str, wheel: Path | None = None) -> None:
    if wheel is not None:
        require(
            wheel.is_file() and wheel.suffix == ".whl",
            "install: expected an existing wheel file",
        )
        require(
            re.fullmatch(SAFE_PATH, venv),
            f"install: expected a virtual environment path, got {venv!r}",
        )
        source = str(wheel.absolute())
        require(
            re.fullmatch(SAFE_PATH, source),
            f"install: unexpected character in wheel path {source!r}",
        )
        subprocess.run(
            [
                "uv",
                "pip",
                "install",
                "--no-build",
                "--reinstall",
                "--python",
                venv,
                source,
            ],
            check=True,
        )
        return
    with tempfile.TemporaryDirectory(prefix="punt-smoke-build-") as directory:
        destination = Path(directory)
        subprocess.run(["uv", "build", "--out-dir", str(destination)], check=True)
        install(venv, built_wheel(destination))


if __name__ == "__main__":
    install(
        sys.argv[1], Path(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2] else None
    )

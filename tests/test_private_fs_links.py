"""Follow the system's own symlinks on the way to a private file, and no others."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from punt_observe._private_fs import PrivatePaths

# pyright: reportPrivateUsage=false


def _linked(tmp_path: Path) -> Path:
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    return tmp_path / "link" / "logs"


def _trust_me(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand the current user in for root, which a test cannot be."""
    monkeypatch.setattr(PrivatePaths, "_SYSTEM_UID", os.getuid(), raising=False)


def test_a_system_symlink_is_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp_path.chmod(0o700)
    _trust_me(monkeypatch)

    PrivatePaths.ensure_directory(_linked(tmp_path))

    assert (tmp_path / "real" / "logs").is_dir()


def test_a_users_symlink_is_refused(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        PrivatePaths.ensure_directory(_linked(tmp_path))

    assert not (tmp_path / "real" / "logs").exists()


def test_a_link_others_could_swap_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _linked(tmp_path)
    tmp_path.chmod(0o777)
    _trust_me(monkeypatch)

    with pytest.raises(OSError):
        PrivatePaths.ensure_directory(path)

    assert not (tmp_path / "real" / "logs").exists()


@pytest.mark.skipif(not Path("/bin").is_symlink(), reason="/bin is not a symlink")
def test_a_real_root_symlink_is_followed() -> None:
    root = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        child, created = PrivatePaths._enter(root, "bin", create=False)
    finally:
        os.close(root)
    os.close(child)

    assert not created

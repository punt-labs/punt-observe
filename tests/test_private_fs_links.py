"""Refuse symlinks and shared directories on the way to a private file."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from punt_observe._private_fs import PrivatePaths


def _shared(path: Path) -> Path:
    path.mkdir(parents=True)
    path.chmod(0o1777)
    return path


def test_a_symlink_is_refused(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")

    with pytest.raises(OSError):
        PrivatePaths.ensure_directory(tmp_path / "link" / "logs")

    assert not (tmp_path / "real" / "logs").exists()


@pytest.mark.skipif(not Path("/bin").is_symlink(), reason="/bin is not a symlink")
def test_a_symlink_the_system_ships_is_refused_too() -> None:
    with pytest.raises(OSError):
        PrivatePaths.ensure_directory(Path("/bin"))


def test_a_shared_directory_is_refused_and_left_alone(tmp_path: Path) -> None:
    shared = _shared(tmp_path / "shared")

    with pytest.raises(OSError):
        PrivatePaths.ensure_directory(shared)

    assert shared.stat().st_mode & 0o7777 == 0o1777


def test_the_namespace_is_secured_even_when_it_looks_shared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    namespace = _shared(PrivatePaths.root("tool"))

    PrivatePaths.ensure_directory(namespace)

    assert namespace.stat().st_mode & 0o7777 == 0o700


def test_a_group_writable_directory_is_refused_and_left_alone(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    project.chmod(0o775)

    with pytest.raises(OSError):
        PrivatePaths.ensure_directory(project)

    assert project.stat().st_mode & 0o7777 == 0o775


def test_a_shared_temp_directory_itself_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = _shared(tmp_path / "temp")
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(shared))

    with pytest.raises(OSError):
        PrivatePaths(shared / "app.log").secure()

    assert not (shared / "app.log").exists()

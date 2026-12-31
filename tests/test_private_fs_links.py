"""Follow the system's own symlinks on the way to a private file, and no others."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from punt_observe._private_fs import PrivatePaths

# pyright: reportPrivateUsage=false


def _linked(tmp_path: Path) -> Path:
    (tmp_path / "real").mkdir(mode=0o755)
    (tmp_path / "link").symlink_to(tmp_path / "real")
    return tmp_path / "link" / "logs"


def _trust_me(monkeypatch: pytest.MonkeyPatch, top: Path) -> None:
    """Stand this user in for root, and *top* for ``/``; a test cannot be either."""
    monkeypatch.setattr(PrivatePaths, "_SYSTEM_UID", os.getuid(), raising=False)
    monkeypatch.setattr(PrivatePaths, "_SYSTEM_ROOT", top, raising=False)


def test_a_system_symlink_is_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp_path.chmod(0o700)
    _trust_me(monkeypatch, tmp_path)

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
    _trust_me(monkeypatch, tmp_path)

    with pytest.raises(OSError):
        PrivatePaths.ensure_directory(path)

    assert not (tmp_path / "real" / "logs").exists()


@pytest.mark.skipif(not Path("/bin").is_symlink(), reason="/bin is not a symlink")
def test_a_real_root_symlink_is_followed() -> None:
    root = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        child, created, linked = PrivatePaths._enter(root, "bin", create=False)
    finally:
        os.close(root)
    os.close(child)

    assert linked and not created


def test_a_shared_directory_is_never_tightened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o1777)
    _trust_me(monkeypatch, tmp_path)

    PrivatePaths.ensure_directory(shared)

    assert shared.stat().st_mode & 0o7777 == 0o1777


def test_the_target_of_a_system_symlink_is_never_tightened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp_path.chmod(0o700)
    link = _linked(tmp_path).parent
    (tmp_path / "real").chmod(0o755)
    _trust_me(monkeypatch, tmp_path)

    PrivatePaths.ensure_directory(link)

    assert (tmp_path / "real").stat().st_mode & 0o7777 == 0o755


def test_a_root_symlink_below_the_top_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deeper = tmp_path / "home"
    deeper.mkdir(mode=0o700)
    path = _linked(deeper)
    _trust_me(monkeypatch, tmp_path)

    with pytest.raises(OSError):
        PrivatePaths.ensure_directory(path)

    assert not (deeper / "real" / "logs").exists()


def test_a_system_symlink_leading_through_a_users_link_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp_path.chmod(0o700)
    (tmp_path / "real").mkdir(mode=0o700)
    open_to_all = tmp_path / "open"
    open_to_all.mkdir()
    open_to_all.chmod(0o1777)
    (open_to_all / "second").symlink_to(tmp_path / "real")
    (tmp_path / "link").symlink_to(open_to_all / "second")
    _trust_me(monkeypatch, tmp_path)

    with pytest.raises(OSError):
        PrivatePaths.ensure_directory(tmp_path / "link" / "logs")

    assert not (tmp_path / "real" / "logs").exists()


def test_a_users_own_shared_directory_is_tightened(tmp_path: Path) -> None:
    mine = tmp_path / "mine"
    mine.mkdir()
    mine.chmod(0o1777)

    PrivatePaths.ensure_directory(mine)

    assert mine.stat().st_mode & 0o7777 == 0o700


def test_the_namespace_is_secured_even_when_it_looks_shared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    namespace = PrivatePaths.root("tool")
    namespace.mkdir(parents=True)
    namespace.chmod(0o1777)
    _trust_me(monkeypatch, tmp_path)

    PrivatePaths.ensure_directory(namespace)

    assert namespace.stat().st_mode & 0o7777 == 0o700


def test_a_system_symlink_to_a_group_writable_directory_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp_path.chmod(0o700)
    path = _linked(tmp_path)
    (tmp_path / "real").chmod(0o775)
    _trust_me(monkeypatch, tmp_path)

    with pytest.raises(OSError):
        PrivatePaths.ensure_directory(path)

    assert not (tmp_path / "real" / "logs").exists()

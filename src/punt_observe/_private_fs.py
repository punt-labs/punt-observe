"""Secure owner-only regular files before opening diagnostic or telemetry sinks."""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path
from typing import ClassVar, Self

from punt_observe._tool_name import require_tool_name


class PrivatePaths:
    """Prepare private directories and files, refusing symlinks a user could make."""

    # Who owns the symlinks an operating system ships, such as macOS's /tmp,
    # and where it ships them.
    _SYSTEM_UID: ClassVar[int] = 0
    _SYSTEM_ROOT: ClassVar[Path] = Path("/")

    _path: Path

    def __new__(cls, path: Path) -> Self:
        self = super().__new__(cls)
        self._path = path
        return self

    @staticmethod
    def root(tool: str | None = None) -> Path:
        """Resolve the home namespace, rejecting unsafe tool names.

        Raises:
            ValueError: The tool name is not a bounded lowercase slug.
        """
        root = Path.home() / ".punt-labs"
        if tool is None:
            return root
        return root / require_tool_name(tool)

    @classmethod
    def for_append_sink(cls, path: Path) -> PrivatePaths:
        """Bind the private path used by vox's append protocol."""
        return cls(path)

    @staticmethod
    def ensure_directory(path: Path) -> None:
        """Create and tighten private directories, following only system symlinks.

        Raises:
            OSError: The directory cannot be secured.
        """
        fd = PrivatePaths._directory_fd(path, create=True)
        os.close(fd)

    @staticmethod
    def _anchor(path: Path) -> Path:
        """Return the deepest trusted directory above the path."""
        anchors = (Path.home(), Path(tempfile.gettempdir()))
        return max(
            (
                p.absolute()
                for p in anchors
                if path.is_relative_to(p.absolute()) and p.is_dir()
            ),
            key=lambda p: len(p.parts),
            default=Path("/"),
        )

    @classmethod
    def _is_system_link(cls, parent: int, part: str) -> bool:
        """Return whether *part* is a symlink that no ordinary user could replace."""
        top = cls._SYSTEM_ROOT
        if not os.path.samestat(os.fstat(parent), os.stat(top)):
            return False
        link = top / part
        if not link.is_symlink() or link.lstat().st_uid != cls._SYSTEM_UID:
            return False
        target = top / link.readlink()
        return target.is_relative_to(top) and cls._is_system_path(target)

    @classmethod
    def _is_system_path(cls, target: Path) -> bool:
        """Return whether only the system could change where *target* leads."""
        top = cls._SYSTEM_ROOT
        parts = target.relative_to(top).parts
        held = [top.joinpath(*parts[:n]).lstat() for n in range(len(parts) + 1)]
        kinds = {(info.st_uid, stat.S_IFMT(info.st_mode)) for info in held}
        # The last directory may be shared, if it is sticky, as /private/tmp is.
        guarded = held[: len(held) - bool(held[-1].st_mode & stat.S_ISVTX)]
        locked = not any(info.st_mode & 0o022 for info in guarded)
        system = kinds == {(cls._SYSTEM_UID, stat.S_IFDIR)}
        return system and locked and ".." not in parts

    @classmethod
    def _enter(cls, parent: int, part: str, *, create: bool) -> tuple[int, bool, bool]:
        """Open one child; report if it was made and if a system link led to it."""
        created = False
        if create:
            try:
                os.mkdir(part, mode=0o700, dir_fd=parent)
                created = True
            except FileExistsError:
                pass
        flags = os.O_RDONLY | os.O_DIRECTORY
        linked = cls._is_system_link(parent, part)
        if not linked:
            flags |= os.O_NOFOLLOW
        return os.open(part, flags, dir_fd=parent), created, linked

    @classmethod
    def _claim_directory(cls, fd: int, *, ours: bool) -> None:
        """Require ownership and tighten the mode of an open directory.

        The system's shared directory, such as ``/tmp`` (sticky and writable by
        all), is left alone unless it is part of *ours*, the ``~/.punt-labs``
        namespace: tightening it would lock out the rest of the machine.
        """
        info = os.fstat(fd)
        shared = stat.S_ISVTX | stat.S_IWOTH
        found = (info.st_uid, info.st_mode & shared, ours)
        if found == (cls._SYSTEM_UID, shared, False):
            return
        if info.st_uid != os.getuid():
            raise PermissionError("directory is not owned by the current user")
        if stat.S_IMODE(info.st_mode) != 0o700:
            os.fchmod(fd, 0o700)

    @classmethod
    def _directory_fd(cls, path: Path, *, create: bool) -> int:
        path = path.absolute()
        if ".." in path.parts:
            raise OSError("parent traversal is not allowed")
        anchor = cls._anchor(path)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(anchor.resolve(strict=True), flags)
        current = anchor
        root = cls.root().absolute()
        try:
            for part in path.relative_to(anchor).parts:
                current /= part
                child, created, linked = cls._enter(fd, part, create=create)
                os.close(fd)
                fd = child
                private = {path, root} & {current, *current.parents}
                if created or (private and not linked):
                    ours = root in {current, *current.parents}
                    cls._claim_directory(fd, ours=ours)
            return fd
        except BaseException:
            os.close(fd)
            raise

    def ensure_private_tree(self) -> None:
        """Secure every owned namespace level through the immediate parent.

        Raises:
            OSError: The directory cannot be secured.
        """
        self.ensure_directory(self._path.parent)

    def open_private(self, flags: int) -> int:
        """Open a regular file privately and tighten the returned descriptor.

        Raises:
            OSError: Opening or tightening the file failed.
        """
        parent = self._directory_fd(self._path.parent, create=False)
        open_flags = flags | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            try:
                fd = os.open(self._path.name, open_flags, 0o600, dir_fd=parent)
            except FileNotFoundError:
                if not flags & os.O_CREAT or flags & os.O_EXCL:
                    raise
                fd = os.open(self._path.name, open_flags, 0o600, dir_fd=parent)
        finally:
            os.close(parent)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise OSError("not a regular file")
            if info.st_uid != os.getuid():
                raise PermissionError("file is not owned by the current user")
            if not flags & os.O_NONBLOCK:
                os.set_blocking(fd, True)
            if stat.S_IMODE(info.st_mode) != 0o600:
                os.fchmod(fd, 0o600)
        except BaseException:
            os.close(fd)
            raise
        return fd

    def secure(self) -> None:
        """Precreate a private leaf or tighten the existing regular file.

        Raises:
            OSError: The directory or file cannot be secured.
        """
        self.ensure_private_tree()
        try:
            fd = self.open_private(os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        except FileExistsError:
            try:
                fd = self.open_private(os.O_WRONLY)
            except FileNotFoundError:
                return
        os.close(fd)

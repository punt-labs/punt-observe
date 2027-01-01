"""Secure owner-only regular files before opening diagnostic or telemetry sinks."""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path
from typing import Self

from punt_observe._tool_name import require_tool_name


class PrivatePaths:
    """Prepare private directories and files, refusing symlink leaves."""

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
        """Create and tighten private directories without following symlink ancestors.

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

    @staticmethod
    def _enter(parent: int, part: str, *, create: bool) -> tuple[int, bool]:
        """Open one child without following links; report whether it was made."""
        created = False
        if create:
            try:
                os.mkdir(part, mode=0o700, dir_fd=parent)
                created = True
            except FileExistsError:
                pass
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        return os.open(part, flags, dir_fd=parent), created

    @staticmethod
    def _refuse_writable(fd: int) -> None:
        """Reject a directory that users other than its owner can write to."""
        if os.fstat(fd).st_mode & 0o022:
            raise PermissionError("directory is writable by other users")

    @classmethod
    def _claim_directory(cls, fd: int, *, ours: bool) -> None:
        """Require ownership and tighten the mode of an open directory.

        Outside *ours*, the ``~/.punt-labs`` namespace, a directory others can
        write to is refused and left as it is: it may be shared on purpose, and
        tightening it would lock its other users out.
        """
        if not ours:
            cls._refuse_writable(fd)
        info = os.fstat(fd)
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
                child, created = cls._enter(fd, part, create=create)
                os.close(fd)
                fd = child
                private = {path, root} & {current, *current.parents}
                if created or private:
                    cls._claim_directory(fd, ours=root in {current, *current.parents})
            # A trusted starting directory is never changed, but a file may not
            # sit in one that other users can write to.
            if path == anchor:
                cls._refuse_writable(fd)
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

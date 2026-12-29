"""A lock held by another process delays the store; it does not lose signals."""

import sqlite3
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest

from punt_observe.telemetry.sqlite_exporter import SQLiteStore

INSERT = "INSERT INTO spans (end_ns) VALUES (?)"
# Longer than the 2 second busy timeout of one SQLite call.
HELD = 2.6


@contextmanager
def locked(path: Path, seconds: float) -> Generator[None]:
    holder = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    holder.execute("BEGIN EXCLUSIVE")
    release = threading.Timer(seconds, holder.rollback)
    release.start()
    try:
        yield
    finally:
        release.join()
        holder.close()


def count(path: Path) -> int:
    with sqlite3.connect(path) as connection:
        return int(connection.execute("SELECT count(*) FROM spans").fetchone()[0])


def far_future() -> list[tuple[int]]:
    return [(2**62,)]


def test_startup_waits_for_another_process_to_release_the_store(
    tmp_path: Path,
) -> None:
    path = tmp_path / "telemetry.db"
    path.touch(mode=0o600)
    with locked(path, HELD):
        store = SQLiteStore(path, 1, {})
    try:
        assert store.write(INSERT, far_future())
    finally:
        store.close()
    assert count(path) == 1


def test_a_write_waits_for_another_process_to_release_the_store(
    tmp_path: Path,
) -> None:
    path = tmp_path / "telemetry.db"
    store = SQLiteStore(path, 1, {})
    try:
        with locked(path, HELD):
            assert store.write(INSERT, far_future())
    finally:
        store.close()
    assert count(path) == 1


def test_a_lock_that_is_never_released_is_given_up_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "telemetry.db"
    store = SQLiteStore(path, 1, {})
    monkeypatch.setattr(SQLiteStore, "LOCK_DEADLINE", 0.0, raising=False)
    try:
        with locked(path, HELD):
            assert not store.write(INSERT, far_future())
    finally:
        store.close()
    assert count(path) == 0

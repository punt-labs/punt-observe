"""A lock held by another process at startup does not turn telemetry off."""

import sqlite3
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest

from punt_observe.telemetry.sqlite_exporter import SQLiteStore


@contextmanager
def writer_holds(path: Path, seconds: float) -> Generator[None]:
    """Hold the write lock of a store that is not in WAL mode yet.

    SQLite refuses the switch to WAL at once in this state, without waiting
    for the busy timeout.
    """
    with sqlite3.connect(path) as setup:
        setup.execute("PRAGMA user_version=1")
    holder = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    holder.execute("BEGIN IMMEDIATE")
    release = threading.Timer(seconds, holder.rollback)
    release.start()
    try:
        yield
    finally:
        release.join()
        holder.close()


def test_startup_waits_for_another_process_to_release_the_store(
    tmp_path: Path,
) -> None:
    path = tmp_path / "telemetry.db"
    path.touch(mode=0o600)
    with writer_holds(path, 0.5):
        store = SQLiteStore(path, 1, {})
    try:
        assert store.write("INSERT INTO spans (end_ns) VALUES (?)", [(2**62,)])
    finally:
        store.close()


def test_startup_outlasts_a_lock_held_longer_than_one_busy_timeout(
    tmp_path: Path,
) -> None:
    path = tmp_path / "telemetry.db"
    path.touch(mode=0o600)
    with writer_holds(path, 2.6):
        store = SQLiteStore(path, 1, {})
    store.close()


def test_a_slow_startup_leaves_writes_their_full_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "telemetry.db"
    path.touch(mode=0o600)
    monkeypatch.setattr(SQLiteStore, "SETUP_DEADLINE", 1.0)
    with writer_holds(path, 0.6):
        store = SQLiteStore(path, 1, {})
    try:
        holder = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        holder.execute("BEGIN IMMEDIATE")
        release = threading.Timer(1.2, holder.rollback)
        release.start()
        assert store.write("INSERT INTO spans (end_ns) VALUES (?)", [(2**62,)])
        release.join()
        holder.close()
    finally:
        store.close()


def test_only_a_busy_store_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts: list[int] = []

    def broken(_store: SQLiteStore, _resource: dict[str, str | int]) -> None:
        attempts.append(1)
        sqlite3.connect(":memory:").execute("SELECT * FROM missing")

    monkeypatch.setattr(SQLiteStore, "_initialize", broken)
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        SQLiteStore(tmp_path / "telemetry.db", 1, {})
    assert len(attempts) == 1


def test_startup_gives_up_at_its_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "telemetry.db"
    path.touch(mode=0o600)
    monkeypatch.setattr(SQLiteStore, "SETUP_DEADLINE", 0.3)
    with writer_holds(path, 1.5):
        started = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            SQLiteStore(path, 1, {})
        assert time.monotonic() - started < 1.0

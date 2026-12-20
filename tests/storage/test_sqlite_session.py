import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from nextgis_connect.platform.sqlite import (
    SqliteReadOnlySession,
    SqliteReadWriteSession,
)


def test_session_commit_and_rollback(tmp_path: Path) -> None:
    path = tmp_path / "data #1%.sqlite"
    with SqliteReadWriteSession(path) as cursor:
        connection = cursor.connection
        cursor.execute("CREATE TABLE items (id INTEGER)")
        cursor.execute("INSERT INTO items VALUES (1)")

    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")
    with SqliteReadOnlySession(path) as cursor:
        with pytest.raises(sqlite3.OperationalError):
            cursor.execute("INSERT INTO items VALUES (2)")
    failed_connection = None
    with pytest.raises(ValueError), SqliteReadWriteSession(path) as cursor:
        failed_connection = cursor.connection
        cursor.execute("INSERT INTO items VALUES (3)")
        raise ValueError

    assert failed_connection is not None
    with pytest.raises(sqlite3.ProgrammingError):
        failed_connection.execute("SELECT 1")
    with SqliteReadOnlySession(path) as cursor:
        cursor.execute("SELECT id FROM items")
        assert cursor.fetchall() == [(1,)]


def test_read_only_session_does_not_create_database(tmp_path: Path) -> None:
    path = tmp_path / "missing.sqlite"
    with pytest.raises(sqlite3.OperationalError), SqliteReadOnlySession(path):
        pytest.fail("Opened a missing database")
    assert not path.exists()


def test_failed_setup_closes_connection() -> None:
    with patch.object(sqlite3, "connect") as connect:
        connection = connect.return_value
        connection.cursor.side_effect = sqlite3.OperationalError
        with pytest.raises(sqlite3.OperationalError), SqliteReadWriteSession(
            ":memory:"
        ):
            pytest.fail("Session opened despite cursor failure")
        connection.close.assert_called_once_with()


def test_failed_commit_closes_connection() -> None:
    connection = None
    with pytest.raises(sqlite3.IntegrityError), SqliteReadWriteSession(
        ":memory:"
    ) as cursor:
        connection = cursor.connection
        cursor.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
        cursor.execute(
            "CREATE TABLE child (id INTEGER REFERENCES parent(id) "
            "DEFERRABLE INITIALLY DEFERRED)"
        )
        cursor.execute("INSERT INTO child VALUES (1)")
    assert connection is not None
    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")


@pytest.mark.parametrize(
    "stage", ["pragma", "body", "cursor", "commit", "close"]
)
def test_first_failure_survives_cleanup(stage: str) -> None:
    failure = sqlite3.OperationalError(stage)
    with patch.object(sqlite3, "connect") as connect:
        connection = connect.return_value
        cursor = connection.cursor.return_value
        cursor.connection = connection
        if stage == "pragma":
            cursor.execute.side_effect = failure
        if stage == "cursor":
            cursor.close.side_effect = failure
        if stage == "body":
            cursor.close.side_effect = sqlite3.Error("cursor cleanup")
        if stage == "commit":
            connection.commit.side_effect = failure
        connection.rollback.side_effect = sqlite3.Error("rollback")
        connection.close.side_effect = (
            failure if stage == "close" else sqlite3.Error("close")
        )

        with pytest.raises(sqlite3.Error) as caught:
            with SqliteReadWriteSession(":memory:"):
                if stage == "body":
                    raise failure
        assert caught.value is failure
        cursor.close.assert_called_once_with()
        connection.close.assert_called_once_with()
        if stage in ("body", "cursor", "commit"):
            connection.rollback.assert_called_once_with()
        if stage in ("body", "cursor", "pragma"):
            connection.commit.assert_not_called()


def test_reentry_does_not_close_outer_session(tmp_path: Path) -> None:
    session = SqliteReadWriteSession(tmp_path / "reuse.sqlite")
    with pytest.raises(ValueError):
        with session as outer:
            with pytest.raises(RuntimeError), session:
                pytest.fail("Nested session opened")
            outer.execute("CREATE TABLE items (id INTEGER)")
            outer.execute("INSERT INTO items VALUES (1)")
            raise ValueError
    with session as cursor:
        cursor.execute("SELECT * FROM items")
        assert cursor.fetchall() == []


def test_wal_reader_sees_only_committed_data(tmp_path: Path) -> None:
    path = tmp_path / "active.sqlite"
    with SqliteReadWriteSession(path) as writer:
        writer.execute("PRAGMA journal_mode = WAL")
        assert writer.fetchone() == ("wal",)
        writer.execute("CREATE TABLE items (id INTEGER)")
        writer.execute("INSERT INTO items VALUES (1)")
        writer.connection.commit()
        writer.execute("INSERT INTO items VALUES (2)")
        with SqliteReadOnlySession(path) as reader:
            reader.execute("SELECT id FROM items")
            assert reader.fetchall() == [(1,)]
            writer.connection.commit()
            reader.execute("SELECT id FROM items ORDER BY id")
            assert reader.fetchall() == [(1,), (2,)]


def test_writer_recovers_after_external_lock(tmp_path: Path) -> None:
    path = tmp_path / "locked.sqlite"
    script = """
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute('BEGIN EXCLUSIVE')
print('locked', flush=True)
sys.stdin.readline()
db.close()
"""
    session = SqliteReadWriteSession(path)
    with subprocess.Popen(
        [sys.executable, "-c", script, str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        assert process.stdout is not None
        try:
            assert process.stdout.readline().strip() == "locked"
            with pytest.raises(
                sqlite3.OperationalError, match="locked"
            ), session as cursor:
                cursor.execute("PRAGMA busy_timeout = 0")
                cursor.execute("CREATE TABLE items (id INTEGER)")
        finally:
            process.communicate(input="release\n", timeout=5)
    assert process.returncode == 0
    with session as cursor:
        cursor.execute("CREATE TABLE items (id INTEGER)")


def test_corrupt_database_is_preserved(tmp_path: Path) -> None:
    path = tmp_path / "corrupt.sqlite"
    data = b"not a SQLite database" * 100
    path.write_bytes(data)
    with pytest.raises(sqlite3.DatabaseError), SqliteReadOnlySession(
        path
    ) as cursor:
        cursor.execute("SELECT name FROM sqlite_master")
    assert path.read_bytes() == data


@pytest.mark.skipif(
    not Path("/proc/self/fd").is_dir(), reason="Requires procfs"
)
def test_repeated_sessions_release_database_descriptors(
    tmp_path: Path,
) -> None:
    path = tmp_path / "descriptors.sqlite"
    sessions = (SqliteReadWriteSession(path), SqliteReadOnlySession(path))
    connections = []
    for _ in range(100):
        for session in sessions:
            with session as cursor:
                connections.append(cursor.connection)
                cursor.execute("SELECT name FROM sqlite_master")
    for descriptor in Path("/proc/self/fd").iterdir():
        try:
            target = os.readlink(descriptor)
        except FileNotFoundError:
            continue
        assert target != str(path.resolve())

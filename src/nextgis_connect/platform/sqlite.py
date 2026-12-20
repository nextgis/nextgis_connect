import logging
import sqlite3
from abc import ABC, abstractmethod
from pathlib import Path
from types import TracebackType
from typing import Callable, Optional, Type, Union

logger = logging.getLogger(__name__)


def _cleanup_after_failure(operation: Callable[[], None]) -> None:
    """Report secondary cleanup failures without replacing the first error."""
    try:
        operation()
    except Exception:
        logger.exception("SQLite cleanup failed")


class SqliteSession(ABC):
    """Provide a cursor scoped to one SQLite connection.

    Enable foreign keys and close both resources on exit. Roll back pending
    changes if the operation fails. Propagate the first failure and log
    subsequent cleanup errors.

    :param database: Database file path.
    """

    def __init__(self, database: Union[Path, str]) -> None:
        self._database = database
        self._cursor: Optional[sqlite3.Cursor] = None

    @abstractmethod
    def _open(self) -> sqlite3.Connection: ...

    def __enter__(self) -> sqlite3.Cursor:
        if self._cursor is not None:
            raise RuntimeError("SQLite session is already active")
        connection = self._open()
        cursor = None
        try:
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys = ON")
        except BaseException:
            if cursor is not None:
                _cleanup_after_failure(cursor.close)
            _cleanup_after_failure(connection.close)
            raise
        self._cursor = cursor
        return cursor

    def __exit__(
        self,
        error_type: Optional[Type[BaseException]],
        error: Optional[BaseException],
        error_traceback: Optional[TracebackType],
    ) -> None:
        cursor = self._cursor
        assert cursor is not None
        self._cursor = None
        connection = cursor.connection
        if error_type is not None:
            _cleanup_after_failure(cursor.close)
            _cleanup_after_failure(connection.rollback)
            _cleanup_after_failure(connection.close)
            return
        try:
            cursor.close()
            connection.commit()
        except BaseException:
            _cleanup_after_failure(connection.rollback)
            _cleanup_after_failure(connection.close)
            raise
        connection.close()


class SqliteReadOnlySession(SqliteSession):
    """Read an existing database without creating it or allowing writes.

    :param immutable: Skip locking and change detection for a static file.
    """

    def __init__(
        self, database: Union[Path, str], *, immutable: bool = False
    ) -> None:
        super().__init__(database)
        self._immutable = immutable

    def _open(self) -> sqlite3.Connection:
        uri = Path(self._database).absolute().as_uri() + "?mode=ro"
        if self._immutable:
            uri += "&immutable=1"
        return sqlite3.connect(uri, uri=True)


class SqliteReadWriteSession(SqliteSession):
    """Open or create a database and commit pending writes on success."""

    def _open(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self._database))

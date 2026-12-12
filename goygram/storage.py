from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from threading import Lock
from time import monotonic as _clock
from types import TracebackType
from typing import Any, NamedTuple, cast
from weakref import WeakValueDictionary, finalize

from goygram.core.fsm import StateItem, StateKey

__all__ = ["SQLiteStorage"]

_TABLE = """CREATE TABLE IF NOT EXISTS states (
    chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL, state TEXT NOT NULL,
    data TEXT NOT NULL, expiry REAL NOT NULL, PRIMARY KEY (chat_id, user_id)
) WITHOUT ROWID"""
_NAMESPACED_TABLE = """CREATE TABLE IF NOT EXISTS states_namespaced (
    namespace TEXT NOT NULL, chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL, state TEXT NOT NULL,
    data TEXT NOT NULL, expiry REAL NOT NULL, PRIMARY KEY (namespace, chat_id, user_id)
) WITHOUT ROWID"""
_BATCH = 1000
_LEGACY_FIND = "SELECT 1 FROM states WHERE chat_id = ? AND user_id = ? AND state = ? AND expiry > ?"
_LEGACY_COPY = """INSERT INTO states_namespaced (namespace, chat_id, user_id, state, data, expiry)
    SELECT ?, chat_id, user_id, state, data, expiry FROM states
    WHERE chat_id = ? AND user_id = ? AND state = ? AND expiry > ?
    ON CONFLICT(namespace, chat_id, user_id) DO NOTHING"""
_LEGACY_DELETE = "DELETE FROM states WHERE chat_id = ? AND user_id = ? AND state = ?"
_PRUNE_DEFAULT = """DELETE FROM states WHERE (chat_id, user_id) IN (
    SELECT chat_id, user_id FROM states WHERE expiry <= ? ORDER BY expiry LIMIT ?)"""
_PRUNE_NAMED = """DELETE FROM states_namespaced WHERE (namespace, chat_id, user_id) IN (
    SELECT namespace, chat_id, user_id FROM states_namespaced WHERE expiry <= ? ORDER BY expiry LIMIT ?)"""


class _Statements(NamedTuple):
    find: str
    write: str
    update: str
    delete: str
    purge: str


def _statements(*, named: bool) -> _Statements:
    table = "states_namespaced" if named else "states"
    key_fields = "namespace, chat_id, user_id" if named else "chat_id, user_id"
    predicate = ("namespace = ? AND " if named else "") + "chat_id = ? AND user_id = ?"
    placeholders = "?, ?, ?, ?, ?, ?" if named else "?, ?, ?, ?, ?"
    return _Statements(
        f"SELECT state, data, expiry FROM {table} WHERE {predicate} AND expiry > ?",
        f"INSERT INTO {table} ({key_fields}, state, data, expiry) VALUES ({placeholders}) "
        f"ON CONFLICT({key_fields}) DO UPDATE SET state=excluded.state, data=excluded.data, expiry=excluded.expiry",
        f"UPDATE {table} SET data = ? WHERE {predicate}",
        f"DELETE FROM {table} WHERE {predicate}",
        f"DELETE FROM {table} WHERE {'namespace = ? AND ' if named else ''}expiry <= ?",
    )


_DEFAULT = _statements(named=False)
_NAMED = _statements(named=True)


def _encode(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class _Database:
    def __init__(self, path: Path, timeout: float, cleanup_interval: float) -> None:
        self.path = path
        self.timeout = timeout
        self.cleanup_interval = cleanup_interval
        self._connection: sqlite3.Connection | None = None
        self._finalizer: Callable[[], None] | None = None
        self._access = Lock()
        self._gates_lock = Lock()
        self._gates: WeakValueDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakValueDictionary()
        self._next_cleanup = 0.0

    def _gate(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        with self._gates_lock:
            gate = self._gates.get(loop)
            if gate is None:
                gate = self._gates[loop] = asyncio.Lock()
            return gate

    def _connect(self) -> sqlite3.Connection:
        conn = self._connection
        if conn is not None:
            return conn
        fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        conn = sqlite3.connect(self.path, timeout=self.timeout, check_same_thread=False)
        try:
            journal = conn.execute("PRAGMA journal_mode=WAL").fetchone()
            if not journal or journal[0] != "wal":
                raise RuntimeError("SQLite did not enable WAL for FSM storage")
            with conn:
                conn.execute(_TABLE)
                conn.execute(_NAMESPACED_TABLE)
                conn.execute("CREATE INDEX IF NOT EXISTS states_expiry ON states (expiry)")
                conn.execute("CREATE INDEX IF NOT EXISTS states_namespaced_expiry ON states_namespaced (expiry)")
        except BaseException:
            conn.close()
            raise
        self._connection = conn
        self._finalizer = finalize(self, conn.close)
        self._next_cleanup = 0.0
        return conn

    def _maybe_prune(self, conn: sqlite3.Connection) -> None:
        tick = _clock()
        if tick < self._next_cleanup:
            return
        self._next_cleanup = tick + self.cleanup_interval
        cutoff = time.time()
        try:
            with conn:
                default_count = conn.execute(_PRUNE_DEFAULT, (cutoff, _BATCH)).rowcount
                named_count = conn.execute(_PRUNE_NAMED, (cutoff, _BATCH)).rowcount
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", 0) & 255 not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            return
        if max(default_count, named_count) == _BATCH:
            self._next_cleanup = tick + min(self.cleanup_interval, 1.0)

    def _apply[T](self, call: Callable[[sqlite3.Connection], T], prune: bool) -> T:
        with self._access:
            conn = self._connect()
            if prune:
                self._maybe_prune(conn)
            return call(conn)

    async def run[T](self, call: Callable[[sqlite3.Connection], T], *, prune: bool = True) -> T:
        async with self._gate():
            return await asyncio.to_thread(self._apply, call, prune)

    def _close(self) -> None:
        with self._access:
            if self._finalizer is not None:
                self._finalizer()
                self._finalizer = None
                self._connection = None

    async def close(self) -> None:
        async with self._gate():
            await asyncio.to_thread(self._close)


class SQLiteStorage:
    def __init__(self, path: str | os.PathLike[str], *, timeout: float = 5.0, cleanup_interval: float = 300.0) -> None:
        if not 0 < cleanup_interval < float("inf"):
            raise ValueError("cleanup_interval must be finite and positive")
        self.path = Path(path).expanduser().absolute()
        self.timeout = timeout
        self._db = _Database(self.path, timeout, cleanup_interval)
        self._scope: tuple[str, ...] = ()
        self._queries = _DEFAULT
        self._legacy_state: str | None = None

    def namespace(self, name: str, *, legacy_state: str | None = None) -> SQLiteStorage:
        if not name or "\0" in name:
            raise ValueError("SQLite namespace must not be empty or contain a null character")
        view = SQLiteStorage.__new__(SQLiteStorage)
        view.path = self.path
        view.timeout = self.timeout
        view._db = self._db
        view._scope = (name,)
        view._queries = _NAMED
        view._legacy_state = legacy_state
        return view

    async def close(self) -> None:
        if not self._scope:
            await self._db.close()

    async def __aenter__(self) -> SQLiteStorage:
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None,
    ) -> None:
        await self.close()

    def _find(self, conn: sqlite3.Connection, key: StateKey, now: float) -> tuple[str, str, float] | None:
        return cast("tuple[str, str, float] | None", conn.execute(self._queries.find, (*self._scope, *key, now)).fetchone())

    def _migrate(self, conn: sqlite3.Connection, key: StateKey, now: float) -> bool:
        marker = self._legacy_state
        if marker is None or conn.execute(_LEGACY_FIND, (*key, marker, now)).fetchone() is None:
            return False
        with conn:
            inserted = conn.execute(_LEGACY_COPY, (*self._scope, *key, marker, now)).rowcount
            if inserted:
                conn.execute(_LEGACY_DELETE, (*key, marker))
        return True

    def _remove_legacy(self, conn: sqlite3.Connection, key: StateKey) -> None:
        if self._legacy_state is not None:
            conn.execute(_LEGACY_DELETE, (*key, self._legacy_state))

    async def get(self, key: StateKey) -> StateItem | None:
        def query(conn: sqlite3.Connection) -> StateItem | None:
            now = time.time()
            row = self._find(conn, key, now)
            if row is None and self._migrate(conn, key, now):
                row = self._find(conn, key, now)
            if row is None:
                return None
            state, data, expiry = row
            return StateItem(state, cast(dict[str, Any], json.loads(data)), expiry)

        return await self._db.run(query)

    async def set(self, key: StateKey, item: StateItem) -> None:
        state, data, expiry = item.state, item.data.copy(), item.expiry

        def query(conn: sqlite3.Connection) -> None:
            with conn:
                conn.execute(self._queries.write, (*self._scope, *key, state, _encode(data), expiry))
                self._remove_legacy(conn, key)

        await self._db.run(query)

    async def update_data(self, key: StateKey, data: dict[str, Any]) -> dict[str, Any] | None:
        data = data.copy()

        def query(conn: sqlite3.Connection) -> dict[str, Any] | None:
            if self._legacy_state is not None:
                self._migrate(conn, key, time.time())
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                row = self._find(conn, key, time.time())
                if row is None:
                    return None
                merged = {**json.loads(row[1]), **data}
                conn.execute(self._queries.update, (_encode(merged), *self._scope, *key))
                return merged

        return await self._db.run(query)

    async def clear(self, key: StateKey) -> None:
        def query(conn: sqlite3.Connection) -> None:
            with conn:
                conn.execute(self._queries.delete, (*self._scope, *key))
                self._remove_legacy(conn, key)

        await self._db.run(query)

    async def purge_expired(self) -> int:
        def query(conn: sqlite3.Connection) -> int:
            with conn:
                return conn.execute(self._queries.purge, (*self._scope, time.time())).rowcount

        return await self._db.run(query, prune=False)

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import stat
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
_LEGACY_FIND = "SELECT state, data, expiry FROM states WHERE chat_id = ? AND user_id = ? AND state = ? AND expiry > ?"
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


def _make_parents(path: Path) -> None:
    missing: list[Path] = []
    directory = path.parent
    while not directory.exists() and directory != directory.parent:
        missing.append(directory)
        directory = directory.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o700, exist_ok=True)


def _check_file(path: Path, expected: os.stat_result | None = None) -> os.stat_result:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or expected is not None and not os.path.samestat(expected, info):
        raise PermissionError(f"SQLite storage requires a regular file: {path}")
    if info.st_nlink != 1:
        raise PermissionError(f"SQLite storage does not accept hard links: {path}")
    return info


def _set_private_mode(path: Path, expected: os.stat_result) -> None:
    if os.chmod in os.supports_follow_symlinks:
        os.chmod(path, 0o600, follow_symlinks=False)
    elif hasattr(os, "lchmod"):
        os.lchmod(path, 0o600)
    elif getattr(os, "O_PATH", 0) and Path("/proc/self/fd").is_dir():
        fd = os.open(path, os.O_PATH | os.O_NOFOLLOW)
        try:
            if not os.path.samestat(expected, os.fstat(fd)):
                raise PermissionError(f"SQLite storage file changed: {path}")
            os.chmod(f"/proc/self/fd/{fd}", 0o600)
        finally:
            os.close(fd)
    else:
        raise PermissionError(f"Cannot securely set private SQLite permissions: {path}")
    if stat.S_IMODE(_check_file(path, expected).st_mode) != 0o600:
        raise PermissionError(f"SQLite storage requires private permissions: {path}")


def _private_file(path: Path, *, create: bool) -> os.stat_result:
    try:
        info = _check_file(path)
    except FileNotFoundError:
        if not create:
            raise
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        info = _check_file(path)
    if os.name == "posix" and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) != 0o600:
        _set_private_mode(path, info)
    return info


def _secure_sidecars(path: Path) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            _private_file(path.with_name(path.name + suffix), create=False)
        except FileNotFoundError:
            pass


def _same_data(left: str, right: str) -> bool:
    return left == right or json.dumps(json.loads(left), sort_keys=True) == json.dumps(json.loads(right), sort_keys=True)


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
        _make_parents(self.path)
        info = _private_file(self.path, create=True)
        _secure_sidecars(self.path)
        _check_file(self.path, info)
        conn = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=self.timeout, check_same_thread=False)
        try:
            _check_file(self.path, info)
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

    def _current(self, conn: sqlite3.Connection, key: StateKey, now: float) -> tuple[str, str, float] | None:
        row = self._find(conn, key, now)
        marker = self._legacy_state
        if row is None and marker is not None:
            return cast("tuple[str, str, float] | None", conn.execute(_LEGACY_FIND, (*key, marker, now)).fetchone())
        return row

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

    async def merge_state(self, key: StateKey, state: str, data: dict[str, Any], ttl: float) -> None:
        data = data.copy()

        def query(conn: sqlite3.Connection) -> None:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                now = time.time()
                row = self._current(conn, key, now)
                merged = {**json.loads(row[1]), **data} if row is not None else data
                conn.execute(self._queries.write, (*self._scope, *key, state, _encode(merged), now + ttl))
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

    async def compare_and_swap(
        self, key: StateKey, expected: StateItem | None, replacement: StateItem | None,
    ) -> bool:
        before = (expected.state, expected.data.copy(), expected.expiry) if expected is not None else None
        after = (replacement.state, replacement.data.copy(), replacement.expiry) if replacement is not None else None

        def query(conn: sqlite3.Connection) -> bool:
            before_data = _encode(before[1]) if before is not None else ""
            after_data = _encode(after[1]) if after is not None else ""
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                now = time.time()
                row = self._current(conn, key, now)
                if before is None:
                    if row is not None:
                        return False
                elif row is None or row[0] != before[0] or row[2] != before[2] or not _same_data(row[1], before_data):
                    return False
                if after is None:
                    conn.execute(self._queries.delete, (*self._scope, *key))
                else:
                    conn.execute(self._queries.write, (*self._scope, *key, after[0], after_data, after[2]))
                self._remove_legacy(conn, key)
            return True

        return await self._db.run(query)

    async def purge_expired(self) -> int:
        def query(conn: sqlite3.Connection) -> int:
            with conn:
                return conn.execute(self._queries.purge, (*self._scope, time.time())).rowcount

        return await self._db.run(query, prune=False)

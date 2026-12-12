from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from threading import Lock
from typing import Any, cast

from goygram.core.fsm import StateItem, StateKey

__all__ = ["SQLiteStorage"]

_TABLE = """CREATE TABLE IF NOT EXISTS states (
    chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL, state TEXT NOT NULL,
    data TEXT NOT NULL, expiry REAL NOT NULL, PRIMARY KEY (chat_id, user_id)
) WITHOUT ROWID"""
_FIND = "SELECT state, data, expiry FROM states WHERE chat_id = ? AND user_id = ? AND expiry > ?"
_WRITE = """INSERT INTO states (chat_id, user_id, state, data, expiry) VALUES (?, ?, ?, ?, ?)
ON CONFLICT(chat_id, user_id) DO UPDATE SET state=excluded.state, data=excluded.data, expiry=excluded.expiry"""
_UPDATE = "UPDATE states SET data = ? WHERE chat_id = ? AND user_id = ?"
_DELETE = "DELETE FROM states WHERE chat_id = ? AND user_id = ?"


def _encode(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class SQLiteStorage:
    def __init__(self, path: str | os.PathLike[str], *, timeout: float = 5.0) -> None:
        self.path = Path(path).expanduser().absolute()
        self.timeout = timeout
        self._ready = False
        self._init_lock = Lock()

    def _connect(self) -> sqlite3.Connection:
        if not self._ready:
            with self._init_lock:
                if not self._ready:
                    fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
                    os.close(fd)
                    with closing(sqlite3.connect(self.path, timeout=self.timeout)) as conn, conn:
                        journal = conn.execute("PRAGMA journal_mode=WAL").fetchone()
                        if not journal or journal[0] != "wal":
                            raise RuntimeError("SQLite did not enable WAL for FSM storage")
                        conn.execute(_TABLE)
                        conn.execute("CREATE INDEX IF NOT EXISTS states_expiry ON states (expiry)")
                    self._ready = True
        return sqlite3.connect(self.path, timeout=self.timeout)

    async def get(self, key: StateKey) -> StateItem | None:
        return await asyncio.to_thread(self._get, key)

    def _get(self, key: StateKey) -> StateItem | None:
        with closing(self._connect()) as conn:
            row = conn.execute(_FIND, (*key, time.time())).fetchone()
            if row is None:
                return None
            state, data, expiry = row
            return StateItem(state, cast(dict[str, Any], json.loads(data)), expiry)

    async def set(self, key: StateKey, item: StateItem) -> None:
        await asyncio.to_thread(self._set, key, item.state, item.data.copy(), item.expiry)

    def _set(self, key: StateKey, state: str, data: dict[str, Any], expiry: float) -> None:
        encoded = _encode(data)
        with closing(self._connect()) as conn, conn:
            conn.execute(_WRITE, (*key, state, encoded, expiry))

    async def update_data(self, key: StateKey, data: dict[str, Any]) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._update_data, key, data.copy())

    def _update_data(self, key: StateKey, data: dict[str, Any]) -> dict[str, Any] | None:
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(_FIND, (*key, time.time())).fetchone()
            if row is None:
                return None
            merged = {**json.loads(row[1]), **data}
            conn.execute(_UPDATE, (_encode(merged), *key))
            return merged

    async def clear(self, key: StateKey) -> None:
        await asyncio.to_thread(self._clear, key)

    def _clear(self, key: StateKey) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(_DELETE, key)

    async def purge_expired(self) -> int:
        return await asyncio.to_thread(self._purge_expired)

    def _purge_expired(self) -> int:
        with closing(self._connect()) as conn, conn:
            return conn.execute("DELETE FROM states WHERE expiry <= ?", (time.time(),)).rowcount

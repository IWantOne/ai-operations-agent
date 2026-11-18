"""pytest 夹具：给 framework 测试一个空的、已经建好表的库。

表结构只有一份来源：``framework/queue.py`` 的 ``SCHEMA``。这里不写任何建表语句，
也不带业务数据。
"""
from __future__ import annotations

from contextlib import contextmanager
import sqlite3
from typing import Any, Iterator, Sequence

import pytest

from agent_platform.framework.queue import SCHEMA


class MemoryStore:
    """内存 SQLite 上的最小 store：方法名和语义与 database/store.py 的 Store 一致。"""

    def __init__(self) -> None:
        self.connection = sqlite3.connect(":memory:", isolation_level=None,
                                          check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript(SCHEMA)

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        return self.connection.execute(sql, tuple(params)).rowcount

    def one(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        row = self.connection.execute(sql, tuple(params)).fetchone()
        return dict(row) if row is not None else None

    def all(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        return [dict(row) for row in self.connection.execute(sql, tuple(params)).fetchall()]

    def insert(self, table: str, data: dict[str, Any]) -> int:
        columns = ", ".join(data)
        marks = ", ".join("?" for _ in data)
        cursor = self.connection.execute(
            f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(data.values()))
        return int(cursor.lastrowid)

    def update(self, table: str, id: int, **fields: Any) -> int:
        if not fields:
            raise ValueError("update 至少要有一个字段")
        sets = ", ".join(f"{name}=?" for name in fields)
        return self.connection.execute(
            f"UPDATE {table} SET {sets} WHERE id=?", (*fields.values(), int(id))).rowcount

    @contextmanager
    def transaction(self) -> Iterator["MemoryStore"]:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield self
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise
        self.connection.execute("COMMIT")

    def close(self) -> None:
        self.connection.close()


@pytest.fixture
def store() -> Iterator[MemoryStore]:
    """每个用例一个空库：用例之间不共享队列状态。"""
    instance = MemoryStore()
    try:
        yield instance
    finally:
        instance.close()

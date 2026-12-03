"""Реєстр таблиць координатора.

Опис таблиці (ім'я, partition key, sort key) знає лише координатор: він перевіряє
адресу запису перед тим, як кудись її відправити. Шардам схема не потрібна — вони
просто зберігають (table, pk, sk) → value.

Реєстр зберігається в SQLite, щоб пережити перезапуск координатора.
"""
from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class TableDefinition:
    name: str
    partition_key: str
    sort_key: Optional[str] = None

    def to_json(self) -> dict:
        return {"name": self.name, "partition_key": self.partition_key, "sort_key": self.sort_key}


class TableExists(Exception):
    pass


class TableRegistry:
    def __init__(self, path: Path | str):
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._lock = threading.Lock()
        self._cache: dict[str, TableDefinition] = {}
        with self._lock:
            self._db.execute(
                """CREATE TABLE IF NOT EXISTS tables (
                       name          TEXT PRIMARY KEY,
                       partition_key TEXT NOT NULL,
                       sort_key      TEXT
                   )"""
            )
            # Таблиць мало, а читаємо опис на кожен запит — тримаємо копію в пам'яті.
            for name, pk, sk in self._db.execute("SELECT name, partition_key, sort_key FROM tables"):
                self._cache[name] = TableDefinition(name, pk, sk)

    def create(self, table: TableDefinition) -> None:
        with self._lock:
            if table.name in self._cache:
                raise TableExists(table.name)
            self._db.execute(
                "INSERT INTO tables (name, partition_key, sort_key) VALUES (?, ?, ?)",
                (table.name, table.partition_key, table.sort_key),
            )
            self._cache[table.name] = table

    def get(self, name: str) -> Optional[TableDefinition]:
        return self._cache.get(name)

    def all(self) -> list[TableDefinition]:
        return sorted(self._cache.values(), key=lambda t: t.name)

    def close(self) -> None:
        with self._lock:
            self._db.close()

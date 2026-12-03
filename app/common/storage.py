"""Локальне сховище записів на SQLite.

Використовується координатором в одновузловому режимі, а з етапу 4 — кожним шардом.

Схема: одна таблиця `items` з первинним ключем (tbl, pk, sk). SQLite тримає її як
B-дерево, впорядковане саме в цьому порядку, тож записи одного partition key лежать
поруч і відсортовані за sort key. Діапазонний запит `sk_from <= sk < sk_to` — це
один прохід по сусідніх рядках індексу (ADR 0006).

Для таблиць без sort key зберігаємо sk = '' (порожній рядок). Через API порожній
ключ передати неможливо (minLength: 1), тому плутанини не буде.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

NO_SORT_KEY = ""


@dataclass(frozen=True)
class StoredItem:
    table: str
    pk: str
    sk: Optional[str]
    value: dict[str, Any]

    def to_json(self) -> dict[str, Any]:
        return {"table": self.table, "pk": self.pk, "sk": self.sk, "value": self.value}


class ItemStore:
    def __init__(self, path: Path | str):
        # Одне з'єднання на процес + блокування: SQLite не любить, коли одне
        # з'єднання використовують кілька потоків одночасно.
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._lock = threading.Lock()
        with self._lock:
            # WAL: читачі не блокують запис; synchronous=NORMAL — fsync рідше, швидше.
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.execute(
                """CREATE TABLE IF NOT EXISTS items (
                       tbl   TEXT NOT NULL,
                       pk    TEXT NOT NULL,
                       sk    TEXT NOT NULL,
                       value TEXT NOT NULL,
                       PRIMARY KEY (tbl, pk, sk)
                   ) WITHOUT ROWID"""
            )

    @staticmethod
    def _sk(sk: Optional[str]) -> str:
        return NO_SORT_KEY if sk is None else sk

    @staticmethod
    def _item(tbl: str, pk: str, sk: str, value: str) -> StoredItem:
        return StoredItem(tbl, pk, None if sk == NO_SORT_KEY else sk, json.loads(value))

    def exists(self, table: str, pk: str, sk: Optional[str]) -> bool:
        with self._lock:
            row = self._db.execute(
                "SELECT 1 FROM items WHERE tbl=? AND pk=? AND sk=?", (table, pk, self._sk(sk))
            ).fetchone()
        return row is not None

    def get(self, table: str, pk: str, sk: Optional[str]) -> Optional[StoredItem]:
        with self._lock:
            row = self._db.execute(
                "SELECT tbl, pk, sk, value FROM items WHERE tbl=? AND pk=? AND sk=?",
                (table, pk, self._sk(sk)),
            ).fetchone()
        return self._item(*row) if row else None

    def put(self, table: str, pk: str, sk: Optional[str], value: dict[str, Any]) -> bool:
        """Записати значення. Повертає True, якщо запис створено, False — якщо перезаписано."""
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            # Перевірка й запис під одним блокуванням, тож між ними ніхто не вклиниться.
            existed = self._db.execute(
                "SELECT 1 FROM items WHERE tbl=? AND pk=? AND sk=?", (table, pk, self._sk(sk))
            ).fetchone()
            self._db.execute(
                "INSERT INTO items (tbl, pk, sk, value) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (tbl, pk, sk) DO UPDATE SET value = excluded.value",
                (table, pk, self._sk(sk), encoded),
            )
        return existed is None

    def delete(self, table: str, pk: str, sk: Optional[str]) -> bool:
        """Видалити запис. Повертає True, якщо він існував."""
        with self._lock:
            cur = self._db.execute(
                "DELETE FROM items WHERE tbl=? AND pk=? AND sk=?", (table, pk, self._sk(sk))
            )
        return cur.rowcount > 0

    def query(
        self,
        table: str,
        pk: str,
        sk_from: Optional[str] = None,
        sk_to: Optional[str] = None,
        limit: int = 100,
    ) -> tuple[list[StoredItem], Optional[str]]:
        """Записи одного pk у порядку sk. Повертає (сторінка, sk наступної сторінки або None)."""
        sql = "SELECT tbl, pk, sk, value FROM items WHERE tbl=? AND pk=?"
        args: list[Any] = [table, pk]
        if sk_from is not None:
            sql += " AND sk >= ?"
            args.append(sk_from)
        if sk_to is not None:
            sql += " AND sk < ?"
            args.append(sk_to)
        # Беремо на один рядок більше, ніж просили: якщо він є — існує наступна сторінка.
        sql += " ORDER BY sk LIMIT ?"
        args.append(limit + 1)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        items = [self._item(*r) for r in rows[:limit]]
        next_sk = rows[limit][2] if len(rows) > limit else None
        return items, next_sk

    # ---------------------------------------------------------------- міграція

    def export(
        self, after: Optional[tuple[str, str, Optional[str]]] = None, limit: int = 500
    ) -> tuple[list[StoredItem], bool]:
        """Сторінка всіх записів у порядку (tbl, pk, sk), починаючи ПІСЛЯ ключа `after`.

        Повертає (записи, done). Курсор — це ключ, тож видалення вже прочитаних
        записів не зсуває наступні сторінки.
        """
        sql = "SELECT tbl, pk, sk, value FROM items"
        args: list[Any] = []
        if after is not None:
            sql += " WHERE (tbl, pk, sk) > (?, ?, ?)"  # порівняння кортежів (row values)
            args += [after[0], after[1], self._sk(after[2])]
        sql += " ORDER BY tbl, pk, sk LIMIT ?"
        args.append(limit + 1)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [self._item(*r) for r in rows[:limit]], len(rows) <= limit

    def put_many(self, items: list[StoredItem], if_absent: bool = False) -> int:
        """Записати пачку однією транзакцією. if_absent=True не чіпає існуючих записів."""
        conflict = "DO NOTHING" if if_absent else "DO UPDATE SET value = excluded.value"
        rows = [
            (i.table, i.pk, self._sk(i.sk), json.dumps(i.value, ensure_ascii=False, separators=(",", ":")))
            for i in items
        ]
        with self._lock:
            before = self._db.total_changes
            self._db.execute("BEGIN")
            self._db.executemany(
                f"INSERT INTO items (tbl, pk, sk, value) VALUES (?, ?, ?, ?) ON CONFLICT (tbl, pk, sk) {conflict}",
                rows,
            )
            self._db.execute("COMMIT")
            return self._db.total_changes - before

    def delete_many(self, keys: list[tuple[str, str, Optional[str]]]) -> int:
        with self._lock:
            before = self._db.total_changes
            self._db.execute("BEGIN")
            self._db.executemany(
                "DELETE FROM items WHERE tbl=? AND pk=? AND sk=?",
                [(t, pk, self._sk(sk)) for t, pk, sk in keys],
            )
            self._db.execute("COMMIT")
            return self._db.total_changes - before

    def count(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM items").fetchone()[0]

    def close(self) -> None:
        with self._lock:
            self._db.close()

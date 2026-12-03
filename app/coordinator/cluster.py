"""Кластер з погляду координатора: зареєстровані шарди, кільце, маршрутизація і міграція.

Маршрутизація (ADR 0005, 0006):
    owner = ring.owner(partition_hash(table, pk))
Поки жодного шарда немає — працюємо в одновузловому режимі з локальним сховищем.

Міграція при додаванні шарда:
    1. «Обслуговуюче» кільце відразу стає новим, а старе запам'ятовується як `previous`.
    2. Нові записи йдуть до НОВОГО власника. Читання спершу йде до нового власника,
       а якщо там запису ще немає — до старого (fallback).
    3. Фоновий процес проходить кожне джерело (локальне сховище і старі шарди) сторінками,
       копіює записи, власником яких став хтось інший, з прапорцем if_absent
       (щоб не затерти новіший запис клієнта), і видаляє їх із джерела.
    4. Коли все перенесено, `previous` скидається.
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Protocol
from urllib.parse import quote

import httpx

from app.common.keys import partition_hash
from app.common.ring import DEFAULT_VNODES, HashRing
from app.common.storage import ItemStore, StoredItem

log = logging.getLogger("kv.coordinator")

LOCAL = "local"  # ідентифікатор локального сховища координатора як джерела міграції
MIGRATION_PAGE = 500


class ShardUnavailable(Exception):
    def __init__(self, shard_id: str, reason: str):
        super().__init__(f"{shard_id}: {reason}")
        self.shard_id = shard_id


# --------------------------------------------------------------------------- бекенди

class Backend(Protocol):
    """Те, що вміє зберігати записи: локальний SQLite або шард по мережі."""

    backend_id: str

    async def exists(self, table: str, pk: str, sk: Optional[str]) -> bool: ...
    async def get(self, table: str, pk: str, sk: Optional[str]) -> Optional[StoredItem]: ...
    async def put(self, table: str, pk: str, sk: Optional[str], value: dict) -> bool: ...
    async def delete(self, table: str, pk: str, sk: Optional[str]) -> bool: ...
    async def query(self, table: str, pk: str, sk_from: Optional[str], sk_to: Optional[str],
                    limit: int) -> tuple[list[StoredItem], Optional[str]]: ...
    async def export(self, after, limit: int) -> tuple[list[StoredItem], bool]: ...
    async def put_many(self, items: list[StoredItem], if_absent: bool) -> int: ...
    async def delete_many(self, keys: list[tuple[str, str, Optional[str]]]) -> int: ...
    async def count(self) -> int: ...


class LocalBackend:
    backend_id = LOCAL

    def __init__(self, store: ItemStore):
        self.store = store

    async def exists(self, table, pk, sk):
        return self.store.exists(table, pk, sk)

    async def get(self, table, pk, sk):
        return self.store.get(table, pk, sk)

    async def put(self, table, pk, sk, value):
        return self.store.put(table, pk, sk, value)

    async def delete(self, table, pk, sk):
        return self.store.delete(table, pk, sk)

    async def query(self, table, pk, sk_from, sk_to, limit):
        return self.store.query(table, pk, sk_from, sk_to, limit)

    async def export(self, after, limit):
        return self.store.export(after, limit)

    async def put_many(self, items, if_absent):
        return self.store.put_many(items, if_absent)

    async def delete_many(self, keys):
        return self.store.delete_many(keys)

    async def count(self):
        return self.store.count()


def _item(d: dict) -> StoredItem:
    return StoredItem(d["table"], d["pk"], d.get("sk"), d["value"])


class ShardClient:
    """Клієнт внутрішнього API шарда (api/shard-openapi.yaml)."""

    def __init__(self, shard_id: str, base_url: str, http: httpx.AsyncClient):
        self.backend_id = shard_id
        self.base_url = base_url.rstrip("/")
        self.http = http

    def _item_url(self, table: str, pk: str) -> str:
        # safe="" — кодуємо все, навіть '#' і '?', щоб ключ дійшов до шарда без змін.
        return f"{self.base_url}/internal/items/{quote(table, safe='')}/{quote(pk, safe='')}"

    @staticmethod
    def _sk_params(sk: Optional[str]) -> dict:
        return {} if sk is None else {"sk": sk}

    async def _call(self, method: str, url: str, **kw) -> httpx.Response:
        try:
            r = await self.http.request(method, url, **kw)
        except httpx.HTTPError as e:
            raise ShardUnavailable(self.backend_id, type(e).__name__) from e
        if r.status_code >= 500:
            raise ShardUnavailable(self.backend_id, f"HTTP {r.status_code}")
        return r

    async def exists(self, table, pk, sk):
        r = await self._call("HEAD", self._item_url(table, pk), params=self._sk_params(sk))
        return r.status_code == 200

    async def get(self, table, pk, sk):
        r = await self._call("GET", self._item_url(table, pk), params=self._sk_params(sk))
        return _item(r.json()) if r.status_code == 200 else None

    async def put(self, table, pk, sk, value):
        r = await self._call("PUT", self._item_url(table, pk), params=self._sk_params(sk), json=value)
        return bool(r.json()["created"])

    async def delete(self, table, pk, sk):
        r = await self._call("DELETE", self._item_url(table, pk), params=self._sk_params(sk))
        return r.status_code == 204

    async def query(self, table, pk, sk_from, sk_to, limit):
        params = {"limit": limit}
        if sk_from is not None:
            params["sk_from"] = sk_from
        if sk_to is not None:
            params["sk_to"] = sk_to
        url = f"{self.base_url}/internal/partitions/{quote(table, safe='')}/{quote(pk, safe='')}"
        body = (await self._call("GET", url, params=params)).json()
        return [_item(i) for i in body["items"]], body["next_sk_from"]

    async def export(self, after, limit):
        params: dict = {"limit": limit}
        if after is not None:
            params.update(after_table=after[0], after_pk=after[1])
            if after[2] is not None:
                params["after_sk"] = after[2]
        body = (await self._call("GET", f"{self.base_url}/internal/export", params=params)).json()
        return [_item(i) for i in body["items"]], body["done"]

    async def put_many(self, items, if_absent):
        payload = {"items": [i.to_json() for i in items], "if_absent": if_absent}
        return (await self._call("POST", f"{self.base_url}/internal/batch/put", json=payload)).json()["written"]

    async def delete_many(self, keys):
        payload = {"keys": [{"table": t, "pk": pk, "sk": sk} for t, pk, sk in keys]}
        return (await self._call("POST", f"{self.base_url}/internal/batch/delete", json=payload)).json()["deleted"]

    async def count(self):
        return (await self._call("GET", f"{self.base_url}/internal/stats")).json()["items"]


# --------------------------------------------------------------------------- реєстр шардів

@dataclass
class ShardInfo:
    shard_id: str
    url: str
    last_seen: float

    def to_json(self) -> dict:
        seen = datetime.fromtimestamp(self.last_seen, tz=timezone.utc).isoformat()
        return {"shard_id": self.shard_id, "url": self.url, "last_seen": seen}


class ShardRegistry:
    """Список шардів, збережений у SQLite: після рестарту координатор одразу знає кільце
    і не пише нічого «не туди», поки шарди ще не прислали heartbeat."""

    def __init__(self, path: Path):
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._lock = threading.Lock()
        with self._lock:
            self._db.execute("CREATE TABLE IF NOT EXISTS shards (shard_id TEXT PRIMARY KEY, url TEXT NOT NULL)")
            self.shards = {
                sid: ShardInfo(sid, url, 0.0) for sid, url in self._db.execute("SELECT shard_id, url FROM shards")
            }

    def upsert(self, shard_id: str, url: str) -> bool:
        """Повертає True, якщо шард новий."""
        with self._lock:
            is_new = shard_id not in self.shards
            if is_new or self.shards[shard_id].url != url:
                self._db.execute(
                    "INSERT INTO shards (shard_id, url) VALUES (?, ?) "
                    "ON CONFLICT (shard_id) DO UPDATE SET url = excluded.url",
                    (shard_id, url),
                )
            self.shards[shard_id] = ShardInfo(shard_id, url, time.time())
            return is_new

    def close(self) -> None:
        with self._lock:
            self._db.close()


# --------------------------------------------------------------------------- кластер

class Cluster:
    def __init__(self, data_dir: Path, http: httpx.AsyncClient, vnodes: int = DEFAULT_VNODES):
        self.local = LocalBackend(ItemStore(data_dir / "items.sqlite3"))
        self.registry = ShardRegistry(data_dir / "cluster.sqlite3")
        self.http = http
        self.vnodes = vnodes
        self.ring = HashRing(self.registry.shards, vnodes)  # кільце, за яким маршрутизуємо зараз
        self.previous: Optional[HashRing] = None              # старе кільце, поки йде міграція
        self.migration_pending = False
        self.moved_items = 0
        # Event і Lock створюються ліниво, вже всередині циклу подій uvicorn:
        # у Python 3.9 (Amazon Linux 2023) вони інакше прив'язуються до чужого циклу.
        self._wakeup_event: Optional[asyncio.Event] = None
        self._lock_obj: Optional[asyncio.Lock] = None

    @property
    def _wakeup(self) -> asyncio.Event:
        if self._wakeup_event is None:
            self._wakeup_event = asyncio.Event()
        return self._wakeup_event

    @property
    def _lock(self) -> asyncio.Lock:
        if self._lock_obj is None:
            self._lock_obj = asyncio.Lock()
        return self._lock_obj

    # ---------------------------------------------------------------- стан

    @property
    def mode(self) -> str:
        return "sharded" if self.ring else "single-node"

    @property
    def migrating(self) -> bool:
        return self.migration_pending or self.previous is not None

    def state(self) -> dict:
        return {
            "mode": self.mode,
            "vnodes_per_shard": self.vnodes,
            "ring_points": len(self.ring),
            "shards": [s.to_json() for s in sorted(self.registry.shards.values(), key=lambda s: s.shard_id)],
            "migration": {"in_progress": self.migrating, "moved_items": self.moved_items},
        }

    # ---------------------------------------------------------------- маршрутизація

    def backend(self, backend_id: str) -> Backend:
        if backend_id == LOCAL:
            return self.local
        return ShardClient(backend_id, self.registry.shards[backend_id].url, self.http)

    @staticmethod
    def _owner_id(ring: Optional[HashRing], table: str, pk: str) -> Optional[str]:
        if ring is None:
            return None
        return ring.owner(partition_hash(table, pk)) or LOCAL

    def owner(self, table: str, pk: str) -> Backend:
        """Куди писати: власник ключа за поточним кільцем (або локальне сховище)."""
        return self.backend(self._owner_id(self.ring, table, pk))

    def previous_owner(self, table: str, pk: str) -> Optional[Backend]:
        """Попередній власник, якщо йде міграція і він відрізняється від поточного."""
        old = self._owner_id(self.previous, table, pk)
        if old is None or old == self._owner_id(self.ring, table, pk):
            return None
        return self.backend(old)

    def locate(self, table: str, pk: str) -> Optional[str]:
        sid = self._owner_id(self.ring, table, pk)
        return None if sid == LOCAL else sid

    # ---------------------------------------------------------------- операції з fallback

    async def exists(self, table, pk, sk) -> bool:
        if await self.owner(table, pk).exists(table, pk, sk):
            return True
        old = self.previous_owner(table, pk)
        return bool(old and await old.exists(table, pk, sk))

    async def get(self, table, pk, sk) -> Optional[StoredItem]:
        item = await self.owner(table, pk).get(table, pk, sk)
        if item is None and (old := self.previous_owner(table, pk)):
            item = await old.get(table, pk, sk)
        return item

    async def put(self, table, pk, sk, value) -> bool:
        created = await self.owner(table, pk).put(table, pk, sk, value)
        old = self.previous_owner(table, pk)
        if created and old and await old.exists(table, pk, sk):
            created = False  # запис існував, просто ще не встиг переїхати
        return created

    async def delete(self, table, pk, sk) -> bool:
        deleted = await self.owner(table, pk).delete(table, pk, sk)
        if old := self.previous_owner(table, pk):
            # Видаляємо і у старого власника, інакше міграція «воскресила» б запис.
            deleted = await old.delete(table, pk, sk) or deleted
        return deleted

    async def query(self, table, pk, sk_from, sk_to, limit):
        items, next_sk = await self.owner(table, pk).query(table, pk, sk_from, sk_to, limit)
        old = self.previous_owner(table, pk)
        if old is None:
            return items, next_sk
        # Партиція може бути «наполовину перенесена» — зливаємо обидві частини.
        old_items, _ = await old.query(table, pk, sk_from, sk_to, limit)
        merged = {i.sk: i for i in old_items}
        merged.update({i.sk: i for i in items})  # новий власник важливіший
        ordered = [merged[k] for k in sorted(merged, key=lambda s: s or "")]
        return ordered[:limit], (ordered[limit].sk if len(ordered) > limit else next_sk)

    # ---------------------------------------------------------------- реєстрація і міграція

    def register(self, shard_id: str, url: str) -> bool:
        is_new = self.registry.upsert(shard_id, url)
        if is_new:
            log.info("new shard %s at %s: scheduling rebalance", shard_id, url)
            self.migration_pending = True
            self._wakeup.set()
        return is_new

    async def rebalance_worker(self) -> None:
        """Фоновий цикл: прокидається при появі нового шарда і переносить дані."""
        while True:
            await self._wakeup.wait()
            self._wakeup.clear()
            try:
                await self.rebalance()
            except Exception:  # noqa: BLE001 — спробуємо ще раз пізніше
                log.exception("rebalance failed, retrying in 5 s")
                await asyncio.sleep(5)
                self._wakeup.set()

    async def rebalance(self) -> None:
        async with self._lock:
            self.begin_rebalance()
            await self.migrate()
            self.finish_rebalance()

    def begin_rebalance(self) -> None:
        self.migration_pending = False
        target = HashRing(self.registry.shards, self.vnodes)
        if target.shard_ids == self.ring.shard_ids:
            return
        self.previous = self.ring
        self.ring = target
        log.info("ring: %s -> %s", sorted(self.previous.shard_ids), sorted(self.ring.shard_ids))

    async def migrate(self) -> int:
        if self.previous is None:
            return 0
        moved = 0
        # Джерела: локальне сховище (дані з одновузлового режиму) і шарди старого кільця.
        for source_id in [LOCAL, *sorted(self.previous.shard_ids)]:
            source = self.backend(source_id)
            after = None
            while True:
                page, done = await source.export(after, MIGRATION_PAGE)
                by_target: dict[str, list[StoredItem]] = {}
                for item in page:
                    target_id = self._owner_id(self.ring, item.table, item.pk)
                    if target_id != source_id:
                        by_target.setdefault(target_id, []).append(item)
                for target_id, items in by_target.items():
                    await self.backend(target_id).put_many(items, if_absent=True)
                    await source.delete_many([(i.table, i.pk, i.sk) for i in items])
                    moved += len(items)
                    self.moved_items += len(items)
                if done or not page:
                    break
                last = page[-1]
                after = (last.table, last.pk, last.sk)
        log.info("migration finished: %d items moved", moved)
        return moved

    def finish_rebalance(self) -> None:
        self.previous = None

    async def stats(self) -> dict:
        result = {LOCAL: await self.local.count()}
        for shard_id in sorted(self.registry.shards):
            try:
                result[shard_id] = await self.backend(shard_id).count()
            except ShardUnavailable:
                result[shard_id] = None
        return result

    def close(self) -> None:
        self.registry.close()
        self.local.store.close()

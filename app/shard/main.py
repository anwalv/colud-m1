"""Шард: зберігає свою частину записів і реєструється в координаторі.

Внутрішній API описано в api/shard-openapi.yaml. Схем таблиць шард не знає.

Змінні оточення:
  SHARD_ID          стабільний ідентифікатор (від нього залежать позиції на кільці)
  ADVERTISE_URL     адреса, за якою координатор достукається до шарда, напр. http://10.7.10.25:8081
  COORDINATOR_URL   адреса координатора, напр. http://10.7.0.10:8080
  KV_DATA_DIR       каталог для SQLite (за замовчуванням data/<SHARD_ID>)
  HEARTBEAT_SECONDS як часто повторювати реєстрацію (за замовчуванням 10)

Запуск:  uvicorn app.shard.main:create_app --factory --port 8081
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

import httpx
from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse, Response

from app.common.storage import ItemStore, StoredItem

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("kv.shard")
NOT_FOUND = {"error": "item_not_found", "message": "item does not exist"}


async def heartbeat_loop(shard_id: str, advertise_url: str, coordinator_url: str, every: float) -> None:
    """Реєструватися в координаторі при старті й далі кожні `every` секунд.

    Повторна реєстрація ідемпотентна, тож координатор після рестарту швидко
    «згадає» всі живі шарди, а шард після рестарту — оновить свою адресу.
    """
    url = coordinator_url.rstrip("/") + "/cluster/shards"
    body = {"shard_id": shard_id, "url": advertise_url}
    registered = False
    async with httpx.AsyncClient(timeout=5.0) as client:
        while True:
            try:
                r = await client.post(url, json=body)
                r.raise_for_status()
                if not registered:
                    log.info("registered in coordinator %s as %s (%s)", coordinator_url, shard_id, r.status_code)
                registered = True
            except httpx.HTTPError as e:
                # Координатор ще не піднявся або недоступний — пробуємо знову.
                log.warning("registration failed: %s", e)
                registered = False
            await asyncio.sleep(every if registered else 2.0)


def create_app(data_dir: Optional[Path] = None, shard_id: Optional[str] = None) -> FastAPI:
    shard_id = shard_id or os.environ.get("SHARD_ID", "shard-local")
    data_dir = data_dir or Path(os.environ.get("KV_DATA_DIR", f"data/{shard_id}"))
    data_dir.mkdir(parents=True, exist_ok=True)
    store = ItemStore(data_dir / "items.sqlite3")
    coordinator_url = os.environ.get("COORDINATOR_URL")
    advertise_url = os.environ.get("ADVERTISE_URL")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        task = None
        if coordinator_url and advertise_url:
            every = float(os.environ.get("HEARTBEAT_SECONDS", "10"))
            task = asyncio.create_task(heartbeat_loop(shard_id, advertise_url, coordinator_url, every))
        else:
            log.warning("COORDINATOR_URL/ADVERTISE_URL not set: not registering")
        yield
        if task:
            task.cancel()
        store.close()

    app = FastAPI(title=f"KV Store — Shard {shard_id}", lifespan=lifespan)
    app.state.store = store
    app.state.shard_id = shard_id

    @app.head("/internal/items/{table}/{pk}")
    async def exists(table: str, pk: str, sk: Optional[str] = None):
        return Response(status_code=200 if store.exists(table, pk, sk) else 404)

    @app.get("/internal/items/{table}/{pk}")
    async def get(table: str, pk: str, sk: Optional[str] = None):
        item = store.get(table, pk, sk)
        return item.to_json() if item else JSONResponse(NOT_FOUND, 404)

    @app.put("/internal/items/{table}/{pk}")
    async def put(request: Request, table: str, pk: str, sk: Optional[str] = None):
        value = json.loads(await request.body())
        return {"created": store.put(table, pk, sk, value)}

    @app.delete("/internal/items/{table}/{pk}")
    async def delete(table: str, pk: str, sk: Optional[str] = None):
        return Response(status_code=204) if store.delete(table, pk, sk) else JSONResponse(NOT_FOUND, 404)

    @app.get("/internal/partitions/{table}/{pk}")
    async def query(
        table: str,
        pk: str,
        sk_from: Optional[str] = None,
        sk_to: Optional[str] = None,
        limit: int = Query(100, ge=1, le=1000),
    ):
        items, next_sk = store.query(table, pk, sk_from, sk_to, limit)
        return {"items": [i.to_json() for i in items], "next_sk_from": next_sk}

    @app.get("/internal/export")
    async def export(
        after_table: Optional[str] = None,
        after_pk: Optional[str] = None,
        after_sk: Optional[str] = None,
        limit: int = Query(500, ge=1, le=5000),
    ):
        after = (after_table, after_pk, after_sk) if after_table is not None and after_pk is not None else None
        items, done = store.export(after, limit)
        return {"items": [i.to_json() for i in items], "done": done}

    @app.post("/internal/batch/put")
    async def batch_put(request: Request):
        body = await request.json()
        items = [StoredItem(i["table"], i["pk"], i.get("sk"), i["value"]) for i in body["items"]]
        return {"written": store.put_many(items, if_absent=bool(body.get("if_absent", False)))}

    @app.post("/internal/batch/delete")
    async def batch_delete(request: Request):
        body = await request.json()
        return {"deleted": store.delete_many([(k["table"], k["pk"], k.get("sk")) for k in body["keys"]])}

    @app.get("/internal/stats")
    async def stats():
        return {"shard_id": shard_id, "items": store.count()}

    @app.get("/health")
    async def health():
        return {"status": "ok", "shard_id": shard_id}

    return app

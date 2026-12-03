"""Координатор: HTTP API з api/openapi.yaml.

Поки жодного шарда немає, працює в одновузловому режимі з локальним сховищем.
Щойно шард реєструється, координатор будує consistent hashing ring і пересилає
кожен запит власнику ключа (див. app/coordinator/cluster.py).

Змінні оточення:
  KV_DATA_DIR       каталог для SQLite (таблиці, реєстр шардів, локальні записи)
  VNODES_PER_SHARD  кількість віртуальних вузлів на шард (за замовчуванням 128, ADR 0005)

Запуск:  uvicorn app.coordinator.main:create_app --factory --port 8080
Документація API (Swagger UI): http://localhost:8080/docs
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

import httpx
import yaml
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

from app.common.keys import (
    ATTRIBUTE_NAME_RE,
    TABLE_NAME_RE,
    VALUE_MAX_BYTES,
    partition_hash,
    valid_key,
)
from app.common.ring import DEFAULT_VNODES
from app.common.storage import StoredItem
from app.coordinator.cluster import Cluster, ShardUnavailable
from app.coordinator.tables import TableDefinition, TableExists, TableRegistry

SPEC_PATH = Path(__file__).resolve().parents[2] / "api" / "openapi.yaml"
SHARD_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")


class ApiError(Exception):
    """Помилка у форматі контракту: {"error": код, "message": опис}."""

    def __init__(self, status: int, code: str, message: str, **extra: Any):
        self.status, self.code, self.message, self.extra = status, code, message, extra

    def response(self) -> JSONResponse:
        return JSONResponse({"error": self.code, "message": self.message, **self.extra}, self.status)


def create_app(
    data_dir: Optional[Path] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    auto_rebalance: bool = True,
) -> FastAPI:
    """`transport` і `auto_rebalance` потрібні лише тестам (шарди в тому ж процесі)."""
    data_dir = data_dir or Path(os.environ.get("KV_DATA_DIR", "data/coordinator"))
    data_dir.mkdir(parents=True, exist_ok=True)
    vnodes = int(os.environ.get("VNODES_PER_SHARD", DEFAULT_VNODES))

    # Один HTTP-клієнт на весь процес: він тримає пул відкритих з'єднань до шардів
    # (keep-alive), тож на кожен запит не витрачається TCP-рукостискання.
    http = httpx.AsyncClient(
        transport=transport,
        timeout=httpx.Timeout(2.0),
        limits=httpx.Limits(max_connections=200, max_keepalive_connections=100),
    )
    tables = TableRegistry(data_dir / "tables.sqlite3")
    cluster = Cluster(data_dir, http, vnodes)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        worker = asyncio.create_task(cluster.rebalance_worker()) if auto_rebalance else None
        yield
        if worker:
            worker.cancel()
        await http.aclose()

    app = FastAPI(title="KV Store — Coordinator", lifespan=lifespan)
    app.state.cluster = cluster
    app.state.tables = tables

    # Spec-first: /docs показує саме наш контракт з api/openapi.yaml, а не згенерований.
    spec = yaml.safe_load(SPEC_PATH.read_text(encoding="utf-8"))
    app.openapi = lambda: spec  # type: ignore[method-assign]

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError):
        return exc.response()

    @app.exception_handler(ShardUnavailable)
    async def _shard_unavailable(_: Request, exc: ShardUnavailable):
        return ApiError(503, "shard_unavailable", str(exc), shard_id=exc.shard_id).response()

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError):
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first.get("loc", []))
        return JSONResponse({"error": "bad_request", "message": f"{where}: {first.get('msg')}"}, 400)

    async def read_json(request: Request, max_bytes: Optional[int] = None) -> Any:
        raw = await request.body()
        if max_bytes is not None and len(raw) > max_bytes:
            raise ApiError(413, "value_too_large", f"value is {len(raw)} bytes, limit is {max_bytes}")
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ApiError(400, "bad_request", "body must be valid JSON")

    def require_table(name: str) -> TableDefinition:
        definition = tables.get(name)
        if definition is None:
            raise ApiError(404, "table_not_found", f"table '{name}' does not exist")
        return definition

    def resolve(name: str, pk: str, sk: Optional[str]) -> TableDefinition:
        """Перевірити адресу запису: таблиця існує, ключі валідні, sort key є рівно тоді, коли треба."""
        definition = require_table(name)
        if not valid_key(pk) or (sk is not None and not valid_key(sk)):
            raise ApiError(400, "bad_request", "key values must be 1..1024 characters without '/'")
        if definition.sort_key and sk is None:
            raise ApiError(400, "sort_key_required",
                           f"table '{name}' has sort key '{definition.sort_key}'; use /items/{{pk}}/{{sk}}")
        if not definition.sort_key and sk is not None:
            raise ApiError(400, "unexpected_sort_key", f"table '{name}' has no sort key; use /items/{{pk}}")
        return definition

    # ---------------------------------------------------------------- tables

    @app.post("/tables", status_code=201)
    async def create_table(request: Request):
        body = await read_json(request)
        if not isinstance(body, dict):
            raise ApiError(400, "bad_request", "body must be a JSON object")
        unknown = set(body) - {"name", "partition_key", "sort_key"}
        if unknown:
            raise ApiError(400, "bad_request", f"unknown fields: {sorted(unknown)}")
        name, pk_attr, sk_attr = body.get("name"), body.get("partition_key"), body.get("sort_key")
        if not isinstance(name, str) or not TABLE_NAME_RE.match(name):
            raise ApiError(400, "bad_request", "name must match ^[A-Za-z0-9_-]{1,64}$")
        if not isinstance(pk_attr, str) or not ATTRIBUTE_NAME_RE.match(pk_attr):
            raise ApiError(400, "bad_request", "partition_key must be a valid attribute name")
        if sk_attr is not None and (not isinstance(sk_attr, str) or not ATTRIBUTE_NAME_RE.match(sk_attr)):
            raise ApiError(400, "bad_request", "sort_key must be a valid attribute name or null")
        definition = TableDefinition(name, pk_attr, sk_attr)
        try:
            tables.create(definition)
        except TableExists:
            raise ApiError(409, "table_exists", f"table '{name}' already exists")
        return definition.to_json()

    @app.get("/tables")
    async def list_tables():
        return {"tables": [t.to_json() for t in tables.all()]}

    @app.get("/tables/{table}")
    async def get_table(table: str):
        return require_table(table).to_json()

    # ---------------------------------------------------------------- items
    # Однакова логіка для /items/{pk} і /items/{pk}/{sk}; sk=None означає «без sort key».

    async def do_exists(name: str, pk: str, sk: Optional[str]) -> Response:
        try:
            resolve(name, pk, sk)
            found = await cluster.exists(name, pk, sk)
        except ApiError as e:
            return Response(status_code=e.status)  # HEAD не має тіла
        except ShardUnavailable:
            return Response(status_code=503)
        return Response(status_code=200 if found else 404)

    async def do_get(name: str, pk: str, sk: Optional[str]):
        resolve(name, pk, sk)
        item = await cluster.get(name, pk, sk)
        if item is None:
            raise ApiError(404, "item_not_found", "item does not exist")
        return item.to_json()

    async def do_put(request: Request, name: str, pk: str, sk: Optional[str]):
        resolve(name, pk, sk)
        value = await read_json(request, max_bytes=VALUE_MAX_BYTES)
        if not isinstance(value, dict):
            raise ApiError(400, "bad_request", "value must be a JSON object")
        created = await cluster.put(name, pk, sk, value)
        return JSONResponse(StoredItem(name, pk, sk, value).to_json(), status_code=201 if created else 200)

    async def do_delete(name: str, pk: str, sk: Optional[str]) -> Response:
        resolve(name, pk, sk)
        if not await cluster.delete(name, pk, sk):
            raise ApiError(404, "item_not_found", "item does not exist")
        return Response(status_code=204)

    @app.head("/tables/{table}/items/{pk}")
    async def item_exists(table: str, pk: str):
        return await do_exists(table, pk, None)

    @app.get("/tables/{table}/items/{pk}")
    async def get_item(table: str, pk: str):
        return await do_get(table, pk, None)

    @app.put("/tables/{table}/items/{pk}")
    async def put_item(request: Request, table: str, pk: str):
        return await do_put(request, table, pk, None)

    @app.delete("/tables/{table}/items/{pk}")
    async def delete_item(table: str, pk: str):
        return await do_delete(table, pk, None)

    @app.head("/tables/{table}/items/{pk}/{sk}")
    async def item_exists_sk(table: str, pk: str, sk: str):
        return await do_exists(table, pk, sk)

    @app.get("/tables/{table}/items/{pk}/{sk}")
    async def get_item_sk(table: str, pk: str, sk: str):
        return await do_get(table, pk, sk)

    @app.put("/tables/{table}/items/{pk}/{sk}")
    async def put_item_sk(request: Request, table: str, pk: str, sk: str):
        return await do_put(request, table, pk, sk)

    @app.delete("/tables/{table}/items/{pk}/{sk}")
    async def delete_item_sk(table: str, pk: str, sk: str):
        return await do_delete(table, pk, sk)

    @app.get("/tables/{table}/partitions/{pk}")
    async def query_partition(
        table: str,
        pk: str,
        sk_from: Optional[str] = None,
        sk_to: Optional[str] = None,
        limit: int = Query(100, ge=1, le=1000),
    ):
        require_table(table)
        for value in (pk, sk_from, sk_to):
            if value is not None and not valid_key(value):
                raise ApiError(400, "bad_request", "key values must be 1..1024 characters without '/'")
        items, next_sk = await cluster.query(table, pk, sk_from, sk_to, limit)
        return {"items": [i.to_json() for i in items], "next_sk_from": next_sk}

    # ---------------------------------------------------------------- cluster / ops

    @app.post("/cluster/shards")
    async def register_shard(request: Request):
        body = await read_json(request)
        if not isinstance(body, dict) or set(body) != {"shard_id", "url"}:
            raise ApiError(400, "bad_request", "body must be {\"shard_id\": ..., \"url\": ...}")
        shard_id, url = body["shard_id"], body["url"]
        if not isinstance(shard_id, str) or not SHARD_ID_RE.match(shard_id) or shard_id == "local":
            raise ApiError(400, "bad_request", "invalid shard_id")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            raise ApiError(400, "bad_request", "url must start with http:// or https://")
        is_new = cluster.register(shard_id, url)
        return JSONResponse(cluster.registry.shards[shard_id].to_json(), status_code=201 if is_new else 200)

    @app.get("/cluster/shards")
    async def list_shards():
        return cluster.state()

    @app.get("/cluster/stats")
    async def cluster_stats():
        return {"items_per_backend": await cluster.stats()}

    @app.get("/cluster/locate")
    async def locate(table: str, pk: str):
        if not TABLE_NAME_RE.match(table) or not valid_key(pk):
            raise ApiError(400, "bad_request", "invalid table name or key")
        return {
            "table": table,
            "pk": pk,
            "hash": f"{partition_hash(table, pk):016x}",
            "shard_id": cluster.locate(table, pk),
        }

    @app.get("/health")
    async def health():
        return {"status": "ok", "mode": cluster.mode}

    def close() -> None:
        tables.close()
        cluster.close()

    app.state.close = close
    return app

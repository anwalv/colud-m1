"""Координатор: HTTP API з api/openapi.yaml.

Етап 3 — одновузловий режим: усі записи зберігаються локально (ItemStore).
Етап 4 додасть шарди: зміниться лише `Coordinator.backend_for`, який для кожного
ключа вибиратиме, куди йти — у локальне сховище чи на шард за кільцем.

Запуск:  uvicorn app.coordinator.main:create_app --factory --port 8080
Документація API (Swagger UI): http://localhost:8080/docs
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional, Protocol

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
from app.common.storage import ItemStore, StoredItem
from app.coordinator.tables import TableDefinition, TableExists, TableRegistry

SPEC_PATH = Path(__file__).resolve().parents[2] / "api" / "openapi.yaml"


# --------------------------------------------------------------------------- помилки

class ApiError(Exception):
    """Помилка у форматі контракту: {"error": код, "message": опис}."""

    def __init__(self, status: int, code: str, message: str, **extra: Any):
        self.status, self.code, self.message, self.extra = status, code, message, extra

    def response(self) -> JSONResponse:
        return JSONResponse({"error": self.code, "message": self.message, **self.extra}, self.status)


# --------------------------------------------------------------------------- бекенди

class Backend(Protocol):
    """Те, що вміє зберігати записи. Зараз — локальний SQLite, з етапу 4 — ще й шард по мережі."""

    async def exists(self, table: str, pk: str, sk: Optional[str]) -> bool: ...
    async def get(self, table: str, pk: str, sk: Optional[str]) -> Optional[StoredItem]: ...
    async def put(self, table: str, pk: str, sk: Optional[str], value: dict) -> bool: ...
    async def delete(self, table: str, pk: str, sk: Optional[str]) -> bool: ...
    async def query(self, table: str, pk: str, sk_from: Optional[str], sk_to: Optional[str],
                    limit: int) -> tuple[list[StoredItem], Optional[str]]: ...


class LocalBackend:
    """Обгортка над ItemStore з тим самим інтерфейсом, що й майбутній мережевий клієнт шарда."""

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


class Coordinator:
    def __init__(self, data_dir: Path):
        data_dir.mkdir(parents=True, exist_ok=True)
        self.tables = TableRegistry(data_dir / "tables.sqlite3")
        self.local = LocalBackend(ItemStore(data_dir / "items.sqlite3"))

    @property
    def mode(self) -> str:
        return "single-node"

    def backend_for(self, table: str, pk: str) -> Backend:
        # Етап 4: тут буде ring.owner(partition_hash(table, pk)).
        return self.local

    def resolve(self, table: str, pk: str, sk: Optional[str]) -> TableDefinition:
        """Перевірити адресу запису: таблиця існує, ключі валідні, sort key є рівно тоді, коли треба."""
        definition = self.table(table)
        if not valid_key(pk) or (sk is not None and not valid_key(sk)):
            raise ApiError(400, "bad_request", "key values must be 1..1024 characters without '/'")
        if definition.sort_key and sk is None:
            raise ApiError(400, "sort_key_required",
                           f"table '{table}' has sort key '{definition.sort_key}'; use /items/{{pk}}/{{sk}}")
        if not definition.sort_key and sk is not None:
            raise ApiError(400, "unexpected_sort_key", f"table '{table}' has no sort key; use /items/{{pk}}")
        return definition

    def table(self, name: str) -> TableDefinition:
        definition = self.tables.get(name)
        if definition is None:
            raise ApiError(404, "table_not_found", f"table '{name}' does not exist")
        return definition


# --------------------------------------------------------------------------- HTTP

def create_app(data_dir: Optional[Path] = None) -> FastAPI:
    data_dir = data_dir or Path(os.environ.get("KV_DATA_DIR", "data/coordinator"))
    coordinator = Coordinator(data_dir)

    app = FastAPI(title="KV Store — Coordinator")
    app.state.coordinator = coordinator

    # Spec-first: /docs показує саме наш контракт з api/openapi.yaml, а не згенерований.
    spec = yaml.safe_load(SPEC_PATH.read_text(encoding="utf-8"))
    app.openapi = lambda: spec  # type: ignore[method-assign]

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError):
        return exc.response()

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
            coordinator.tables.create(definition)
        except TableExists:
            raise ApiError(409, "table_exists", f"table '{name}' already exists")
        return definition.to_json()

    @app.get("/tables")
    async def list_tables():
        return {"tables": [t.to_json() for t in coordinator.tables.all()]}

    @app.get("/tables/{table}")
    async def get_table(table: str):
        return coordinator.table(table).to_json()

    # ---------------------------------------------------------------- items
    # Однакова логіка для /items/{pk} і /items/{pk}/{sk}; sk=None означає «без sort key».

    async def do_exists(table: str, pk: str, sk: Optional[str]) -> Response:
        try:
            coordinator.resolve(table, pk, sk)
            found = await coordinator.backend_for(table, pk).exists(table, pk, sk)
        except ApiError as e:
            return Response(status_code=e.status)  # HEAD не має тіла
        return Response(status_code=200 if found else 404)

    async def do_get(table: str, pk: str, sk: Optional[str]):
        coordinator.resolve(table, pk, sk)
        item = await coordinator.backend_for(table, pk).get(table, pk, sk)
        if item is None:
            raise ApiError(404, "item_not_found", "item does not exist")
        return item.to_json()

    async def do_put(request: Request, table: str, pk: str, sk: Optional[str]):
        coordinator.resolve(table, pk, sk)
        value = await read_json(request, max_bytes=VALUE_MAX_BYTES)
        if not isinstance(value, dict):
            raise ApiError(400, "bad_request", "value must be a JSON object")
        created = await coordinator.backend_for(table, pk).put(table, pk, sk, value)
        item = StoredItem(table, pk, sk, value)
        return JSONResponse(item.to_json(), status_code=201 if created else 200)

    async def do_delete(table: str, pk: str, sk: Optional[str]) -> Response:
        coordinator.resolve(table, pk, sk)
        if not await coordinator.backend_for(table, pk).delete(table, pk, sk):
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
        coordinator.table(table)
        for value in (pk, sk_from, sk_to):
            if value is not None and not valid_key(value):
                raise ApiError(400, "bad_request", "key values must be 1..1024 characters without '/'")
        items, next_sk = await coordinator.backend_for(table, pk).query(table, pk, sk_from, sk_to, limit)
        return {"items": [i.to_json() for i in items], "next_sk_from": next_sk}

    # ---------------------------------------------------------------- cluster / ops

    @app.get("/cluster/shards")
    async def list_shards():
        return {
            "mode": coordinator.mode,
            "vnodes_per_shard": 128,
            "ring_points": 0,
            "shards": [],
            "migration": {"in_progress": False, "moved_items": 0},
        }

    @app.get("/cluster/locate")
    async def locate(table: str, pk: str):
        if not TABLE_NAME_RE.match(table) or not valid_key(pk):
            raise ApiError(400, "bad_request", "invalid table name or key")
        return {"table": table, "pk": pk, "hash": f"{partition_hash(table, pk):016x}", "shard_id": None}

    @app.get("/health")
    async def health():
        return {"status": "ok", "mode": coordinator.mode}

    return app

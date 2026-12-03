"""Сценарії з openspec/changes/m2-sharding/specs/kv-api/spec.md, одновузловий режим."""
from tests.conftest import SPEC, assert_matches


# ------------------------------------------------------------------ Table Registration

def test_register_table_with_compound_key(client, orders):
    r = client.get("/tables/orders")
    assert r.status_code == 200
    assert r.json() == {"name": "orders", "partition_key": "customer_id", "sort_key": "created_at"}
    assert_matches(r.json(), "TableDefinition")


def test_duplicate_table_is_409(client, orders):
    r = client.post("/tables", json={"name": "orders", "partition_key": "x"})
    assert r.status_code == 409
    assert r.json()["error"] == "table_exists"
    assert_matches(r.json(), "Error")


def test_list_tables(client, orders, users):
    r = client.get("/tables")
    assert [t["name"] for t in r.json()["tables"]] == ["orders", "users"]


def test_invalid_table_definitions_are_400(client):
    for body in (
        {"name": "bad name", "partition_key": "id"},
        {"name": "t"},
        {"name": "t", "partition_key": "id", "extra": 1},
        {"name": "t", "partition_key": "1id"},
        [1, 2],
    ):
        r = client.post("/tables", json=body)
        assert r.status_code == 400, body
        assert_matches(r.json(), "Error")


def test_unknown_table_is_404(client):
    assert client.get("/tables/nope").status_code == 404
    r = client.get("/tables/nope/items/k")
    assert r.status_code == 404 and r.json()["error"] == "table_not_found"


# ------------------------------------------------------------------ Item Operations

def test_create_then_read(client, orders):
    r = client.put("/tables/orders/items/c42/2026-12-03", json={"total": 10})
    assert r.status_code == 201
    r = client.get("/tables/orders/items/c42/2026-12-03")
    assert r.status_code == 200
    assert r.json() == {"table": "orders", "pk": "c42", "sk": "2026-12-03", "value": {"total": 10}}
    assert_matches(r.json(), "Item")


def test_overwrite_is_200(client, orders):
    client.put("/tables/orders/items/c42/2026-12-03", json={"total": 10})
    r = client.put("/tables/orders/items/c42/2026-12-03", json={"total": 99})
    assert r.status_code == 200
    assert client.get("/tables/orders/items/c42/2026-12-03").json()["value"] == {"total": 99}


def test_exists(client, users):
    client.put("/tables/users/items/u1", json={"name": "Anna"})
    r = client.head("/tables/users/items/u1")
    assert r.status_code == 200 and r.content == b""
    r = client.head("/tables/users/items/u2")
    assert r.status_code == 404 and r.content == b""


def test_delete(client, users):
    client.put("/tables/users/items/u1", json={"name": "Anna"})
    assert client.delete("/tables/users/items/u1").status_code == 204
    assert client.get("/tables/users/items/u1").status_code == 404
    r = client.delete("/tables/users/items/u1")
    assert r.status_code == 404 and r.json()["error"] == "item_not_found"


def test_sort_key_required_and_unexpected(client, orders, users):
    r = client.get("/tables/orders/items/c42")
    assert r.status_code == 400 and r.json()["error"] == "sort_key_required"
    r = client.put("/tables/users/items/u1/extra", json={})
    assert r.status_code == 400 and r.json()["error"] == "unexpected_sort_key"
    assert client.head("/tables/orders/items/c42").status_code == 400


def test_value_must_be_object_and_small(client, users):
    assert client.put("/tables/users/items/u1", json=[1, 2]).status_code == 400
    r = client.put("/tables/users/items/u1", content=b"{not json", headers={"content-type": "application/json"})
    assert r.status_code == 400
    big = {"blob": "x" * (64 * 1024)}
    r = client.put("/tables/users/items/u1", json=big)
    assert r.status_code == 413 and r.json()["error"] == "value_too_large"


def test_special_characters_in_keys(client, users):
    # '#' і пробіл кодуються в URL; сервер отримує вихідний рядок.
    r = client.put("/tables/users/items/user%23%201", json={"ok": True})
    assert r.status_code == 201 and r.json()["pk"] == "user# 1"
    assert client.get("/tables/users/items/user%23%201").json()["value"] == {"ok": True}


def test_unicode_values(client, users):
    client.put("/tables/users/items/u1", json={"name": "Олена"})
    assert client.get("/tables/users/items/u1").json()["value"]["name"] == "Олена"


# ------------------------------------------------------------------ Range Read

def test_range_by_date(client, orders):
    for d in ("2026-12-01", "2026-12-02", "2026-12-03"):
        client.put(f"/tables/orders/items/c42/{d}", json={"d": d})
    client.put("/tables/orders/items/c43/2026-12-02", json={})  # інший клієнт — не має потрапити

    r = client.get("/tables/orders/partitions/c42", params={"sk_from": "2026-12-02"})
    assert r.status_code == 200
    assert_matches(r.json(), "ItemPage")
    assert [i["sk"] for i in r.json()["items"]] == ["2026-12-02", "2026-12-03"]

    r = client.get("/tables/orders/partitions/c42", params={"sk_to": "2026-12-03"})
    assert [i["sk"] for i in r.json()["items"]] == ["2026-12-01", "2026-12-02"]


def test_range_pagination(client, orders):
    for n in range(5):
        client.put(f"/tables/orders/items/c1/{n:03d}", json={})
    r = client.get("/tables/orders/partitions/c1", params={"limit": 2}).json()
    assert [i["sk"] for i in r["items"]] == ["000", "001"] and r["next_sk_from"] == "002"
    r = client.get("/tables/orders/partitions/c1", params={"limit": 2, "sk_from": "004"}).json()
    assert [i["sk"] for i in r["items"]] == ["004"] and r["next_sk_from"] is None


def test_range_limit_bounds(client, orders):
    assert client.get("/tables/orders/partitions/c1", params={"limit": 0}).status_code == 400
    assert client.get("/tables/orders/partitions/c1", params={"limit": 1001}).status_code == 400


# ------------------------------------------------------------------ Single-node mode & ops

def test_single_node_mode(client):
    assert client.get("/health").json() == {"status": "ok", "mode": "single-node"}
    state = client.get("/cluster/shards").json()
    assert_matches(state, "ClusterState")
    assert state["mode"] == "single-node" and state["shards"] == []


def test_locate_is_deterministic(client):
    a = client.get("/cluster/locate", params={"table": "users", "pk": "u1"}).json()
    b = client.get("/cluster/locate", params={"table": "users", "pk": "u1"}).json()
    assert_matches(a, "KeyLocation")
    assert a == b and len(a["hash"]) == 16


def test_data_survives_restart(tmp_path):
    """Таблиці й записи в SQLite переживають перезапуск координатора."""
    from fastapi.testclient import TestClient
    from app.coordinator.main import create_app

    app = create_app(tmp_path)
    with TestClient(app) as c:
        c.post("/tables", json={"name": "users", "partition_key": "id"})
        c.put("/tables/users/items/u1", json={"v": 1})
    app.state.coordinator.tables.close()
    app.state.coordinator.local.store.close()

    app = create_app(tmp_path)
    with TestClient(app) as c:
        assert c.get("/tables/users/items/u1").json()["value"] == {"v": 1}
    app.state.coordinator.tables.close()
    app.state.coordinator.local.store.close()


# ------------------------------------------------------------------ Contract

def test_docs_serve_our_spec(client):
    assert client.get("/openapi.json").json()["info"]["title"] == SPEC["info"]["title"]


def test_every_spec_operation_is_implemented(client):
    """Кожна операція з api/openapi.yaml має маршрут у застосунку (і навпаки)."""
    pending = {("POST", "/cluster/shards")}  # реєстрація шардів — етап 4
    spec_ops = {
        (m.upper(), path)
        for path, ops in SPEC["paths"].items()
        for m in ops
        if m in {"get", "put", "post", "delete", "head"}
    }
    app_ops = {
        (m, r.path)
        for r in client.app.routes
        for m in getattr(r, "methods", set())
        if r.path not in {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}
    }
    assert spec_ops - pending == app_ops

"""Сценарії з openspec/changes/m2-sharding/specs/sharding/spec.md.

Шарди запускаються в тому самому процесі: координатор ходить до них по «HTTP»,
але транспорт httpx підмінено — запит на http://shard-a.test потрапляє прямо в
ASGI-застосунок шарда. Так перевіряється весь шлях координатор -> шард без мережі.
"""
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.common.keys import partition_hash
from app.coordinator.main import create_app as create_coordinator
from app.shard.main import create_app as create_shard
from tests.conftest import assert_matches


class FakeNetwork(httpx.AsyncBaseTransport):
    """Маршрутизує запити за host до ASGI-застосунків; host із `down` «недоступний»."""

    def __init__(self):
        self.apps: dict = {}
        self.down: set = set()

    async def handle_async_request(self, request):
        host = request.url.host
        if host in self.down or host not in self.apps:
            raise httpx.ConnectError(f"{host} is down", request=request)
        return await httpx.ASGITransport(self.apps[host]).handle_async_request(request)


class Cluster:
    def __init__(self, tmp_path, auto_rebalance=True):
        self.tmp = tmp_path
        self.net = FakeNetwork()
        self.shards: dict = {}
        self.auto_rebalance = auto_rebalance
        self.start_coordinator()

    def start_coordinator(self):
        self.app = create_coordinator(self.tmp / "coordinator", transport=self.net,
                                      auto_rebalance=self.auto_rebalance)
        self.client = TestClient(self.app).__enter__()

    def stop_coordinator(self):
        self.client.__exit__(None, None, None)
        self.app.state.close()

    def add_shard(self, shard_id: str) -> int:
        app = create_shard(self.tmp / shard_id, shard_id=shard_id)
        self.shards[shard_id] = app
        self.net.apps[f"{shard_id}.test"] = app
        r = self.client.post("/cluster/shards", json={"shard_id": shard_id, "url": f"http://{shard_id}.test"})
        return r.status_code

    def wait_rebalanced(self, timeout=30.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.client.get("/cluster/shards").json()["migration"]["in_progress"]:
                return
            time.sleep(0.05)
        raise AssertionError("migration did not finish")

    def stored_on(self, shard_id: str) -> int:
        return self.shards[shard_id].state.store.count()

    def owner_of(self, table: str, pk: str) -> str:
        return self.client.get("/cluster/locate", params={"table": table, "pk": pk}).json()["shard_id"]

    def close(self):
        self.stop_coordinator()
        for app in self.shards.values():
            app.state.store.close()


@pytest.fixture
def cluster(tmp_path):
    c = Cluster(tmp_path)
    c.client.post("/tables", json={"name": "usertable", "partition_key": "key"})
    c.client.post("/tables", json={"name": "orders", "partition_key": "customer_id", "sort_key": "created_at"})
    yield c
    c.close()


def put_users(c: Cluster, n: int, start: int = 0):
    for i in range(start, start + n):
        assert c.client.put(f"/tables/usertable/items/user{i}", json={"i": i}).status_code in (200, 201)


# ------------------------------------------------------------------ registration

def test_shards_join_on_start(cluster):
    assert cluster.add_shard("shard-a") == 201
    assert cluster.add_shard("shard-b") == 201
    cluster.wait_rebalanced()
    state = cluster.client.get("/cluster/shards").json()
    assert_matches(state, "ClusterState")
    assert state["mode"] == "sharded"
    assert [s["shard_id"] for s in state["shards"]] == ["shard-a", "shard-b"]
    assert state["ring_points"] == 256


def test_heartbeat_is_idempotent(cluster):
    assert cluster.add_shard("shard-a") == 201
    r = cluster.client.post("/cluster/shards", json={"shard_id": "shard-a", "url": "http://shard-a.test"})
    assert r.status_code == 200
    assert cluster.client.get("/cluster/shards").json()["ring_points"] == 128


def test_invalid_registration(cluster):
    for body in ({"shard_id": "x"}, {"shard_id": "local", "url": "http://x"}, {"shard_id": "a b", "url": "http://x"},
                 {"shard_id": "a", "url": "ftp://x"}):
        assert cluster.client.post("/cluster/shards", json=body).status_code == 400, body


# ------------------------------------------------------------------ routing

def test_writes_and_reads_go_to_ring_owner(cluster):
    cluster.add_shard("shard-a")
    cluster.add_shard("shard-b")
    cluster.wait_rebalanced()
    put_users(cluster, 400)

    for i in range(0, 400, 37):
        owner = cluster.owner_of("usertable", f"user{i}")
        store = cluster.shards[owner].state.store
        assert store.get("usertable", f"user{i}", None).value == {"i": i}
        other = "shard-b" if owner == "shard-a" else "shard-a"
        assert cluster.shards[other].state.store.get("usertable", f"user{i}", None) is None
        assert cluster.client.get(f"/tables/usertable/items/user{i}").json()["value"] == {"i": i}
        assert cluster.client.head(f"/tables/usertable/items/user{i}").status_code == 200

    assert cluster.client.get("/cluster/stats").json()["items_per_backend"]["local"] == 0


def test_even_distribution(cluster):
    cluster.add_shard("shard-a")
    cluster.add_shard("shard-b")
    cluster.wait_rebalanced()
    put_users(cluster, 2000)
    stats = cluster.client.get("/cluster/stats").json()["items_per_backend"]
    assert stats["shard-a"] + stats["shard-b"] == 2000
    assert max(stats["shard-a"], stats["shard-b"]) / 2000 < 0.60


def test_partition_stays_on_one_shard(cluster):
    cluster.add_shard("shard-a")
    cluster.add_shard("shard-b")
    cluster.wait_rebalanced()
    for day in range(1, 21):
        cluster.client.put(f"/tables/orders/items/c42/2026-12-{day:02d}", json={"day": day})
    owner = cluster.owner_of("orders", "c42")
    other = "shard-b" if owner == "shard-a" else "shard-a"
    assert cluster.stored_on(owner) == 20 and cluster.stored_on(other) == 0

    r = cluster.client.get("/tables/orders/partitions/c42", params={"sk_from": "2026-12-10", "sk_to": "2026-12-13"})
    assert [i["sk"] for i in r.json()["items"]] == ["2026-12-10", "2026-12-11", "2026-12-12"]


def test_delete_through_shard(cluster):
    cluster.add_shard("shard-a")
    cluster.wait_rebalanced()
    cluster.client.put("/tables/usertable/items/u1", json={})
    assert cluster.client.delete("/tables/usertable/items/u1").status_code == 204
    assert cluster.client.get("/tables/usertable/items/u1").status_code == 404
    assert cluster.client.delete("/tables/usertable/items/u1").status_code == 404


def test_special_characters_reach_shard_unchanged(cluster):
    cluster.add_shard("shard-a")
    cluster.wait_rebalanced()
    cluster.client.put("/tables/usertable/items/a%23b%3Fc%20d", json={"ok": 1})
    assert cluster.shards["shard-a"].state.store.get("usertable", "a#b?c d", None) is not None
    assert cluster.client.get("/tables/usertable/items/a%23b%3Fc%20d").json()["pk"] == "a#b?c d"


# ------------------------------------------------------------------ restart

def test_deterministic_placement_after_coordinator_restart(cluster):
    cluster.add_shard("shard-a")
    cluster.add_shard("shard-b")
    cluster.wait_rebalanced()
    put_users(cluster, 200)

    cluster.stop_coordinator()
    cluster.start_coordinator()
    # Реєстр шардів збережено в SQLite: кільце відновлене ще до будь-якого heartbeat.
    assert cluster.client.get("/health").json()["mode"] == "sharded"
    for i in range(200):
        assert cluster.client.get(f"/tables/usertable/items/user{i}").status_code == 200


# ------------------------------------------------------------------ rebalancing

def test_single_node_data_moves_to_first_shards(cluster):
    put_users(cluster, 300)  # одновузловий режим: усе в локальному сховищі
    assert cluster.client.get("/health").json()["mode"] == "single-node"

    cluster.add_shard("shard-a")
    cluster.add_shard("shard-b")
    cluster.wait_rebalanced()

    stats = cluster.client.get("/cluster/stats").json()["items_per_backend"]
    assert stats["local"] == 0 and stats["shard-a"] + stats["shard-b"] == 300
    for i in range(300):
        assert cluster.client.get(f"/tables/usertable/items/user{i}").json()["value"] == {"i": i}


def test_third_shard_joins(cluster):
    cluster.add_shard("shard-a")
    cluster.add_shard("shard-b")
    cluster.wait_rebalanced()
    put_users(cluster, 2000)
    moved_before = cluster.client.get("/cluster/shards").json()["migration"]["moved_items"]

    cluster.add_shard("shard-c")
    cluster.wait_rebalanced()

    stats = cluster.client.get("/cluster/stats").json()["items_per_backend"]
    assert sum(v for k, v in stats.items()) == 2000
    assert 0.25 <= stats["shard-c"] / 2000 <= 0.42
    moved = cluster.client.get("/cluster/shards").json()["migration"]["moved_items"] - moved_before
    assert moved == stats["shard-c"]  # переїхали рівно ті ключі, що тепер належать shard-c
    for i in range(2000):
        assert cluster.client.get(f"/tables/usertable/items/user{i}").status_code == 200


def test_reads_fall_back_to_previous_owner_during_migration(tmp_path):
    c = Cluster(tmp_path, auto_rebalance=False)
    try:
        c.client.post("/tables", json={"name": "usertable", "partition_key": "key"})
        cluster = c.app.state.cluster
        c.add_shard("shard-a")
        c.add_shard("shard-b")
        c.client.portal.call(cluster.rebalance)
        put_users(c, 500)

        # Додаємо shard-c і перемикаємо кільце, але дані ще НЕ переносимо.
        c.add_shard("shard-c")
        cluster.begin_rebalance()
        on_c = [i for i in range(500) if c.owner_of("usertable", f"user{i}") == "shard-c"]
        assert on_c and c.stored_on("shard-c") == 0

        # Читання знаходять запис у старого власника.
        for i in on_c[:20]:
            assert c.client.get(f"/tables/usertable/items/user{i}").json()["value"] == {"i": i}
            assert c.client.head(f"/tables/usertable/items/user{i}").status_code == 200

        # Запис під час міграції йде новому власнику; перезапис існуючого — 200, не 201.
        assert c.client.put(f"/tables/usertable/items/user{on_c[0]}", json={"new": True}).status_code == 200
        # Видалення прибирає запис і в старого власника — міграція його не «воскресить».
        assert c.client.delete(f"/tables/usertable/items/user{on_c[1]}").status_code == 204

        c.client.portal.call(cluster.migrate)
        cluster.finish_rebalance()

        assert c.stored_on("shard-c") == len(on_c) - 1
        # Мігрована стара копія не затерла новіший запис (if_absent).
        assert c.client.get(f"/tables/usertable/items/user{on_c[0]}").json()["value"] == {"new": True}
        assert c.client.get(f"/tables/usertable/items/user{on_c[1]}").status_code == 404
    finally:
        c.close()


# ------------------------------------------------------------------ failures

def test_unavailable_shard_returns_503(cluster):
    cluster.add_shard("shard-a")
    cluster.add_shard("shard-b")
    cluster.wait_rebalanced()
    key = next(f"k{i}" for i in range(100) if cluster.owner_of("usertable", f"k{i}") == "shard-b")
    healthy = next(f"k{i}" for i in range(100) if cluster.owner_of("usertable", f"k{i}") == "shard-a")
    cluster.net.down.add("shard-b.test")

    r = cluster.client.put(f"/tables/usertable/items/{key}", json={})
    assert r.status_code == 503
    assert_matches(r.json(), "Error")
    assert r.json()["error"] == "shard_unavailable" and r.json()["shard_id"] == "shard-b"
    assert cluster.client.get(f"/tables/usertable/items/{key}").status_code == 503
    assert cluster.client.head(f"/tables/usertable/items/{key}").status_code == 503
    # Дані НЕ записуються на інший шард, а ключі живого шарда працюють далі.
    assert cluster.stored_on("shard-a") == 0
    assert cluster.client.put(f"/tables/usertable/items/{healthy}", json={}).status_code == 201
    assert cluster.client.get("/cluster/stats").json()["items_per_backend"]["shard-b"] is None


def test_locate_matches_hash(cluster):
    cluster.add_shard("shard-a")
    loc = cluster.client.get("/cluster/locate", params={"table": "usertable", "pk": "user1"}).json()
    assert int(loc["hash"], 16) == partition_hash("usertable", "user1")
    assert loc["shard_id"] == "shard-a"

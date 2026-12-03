"""Властивості кільця з ADR 0005: детермінованість, рівномірність, мінімальне переміщення."""
from app.common.keys import partition_hash
from app.common.ring import HashRing

KEYS = [partition_hash("usertable", f"user{i}") for i in range(10_000)]


def counts(ring: HashRing) -> dict:
    result: dict = {}
    for h in KEYS:
        o = ring.owner(h)
        result[o] = result.get(o, 0) + 1
    return result


def test_empty_ring_has_no_owner():
    assert HashRing().owner(123) is None
    assert len(HashRing()) == 0


def test_ring_size_is_shards_times_vnodes():
    assert len(HashRing(["a", "b"])) == 256


def test_deterministic_across_instances():
    """Те саме кільце, побудоване заново (як після рестарту), дає тих самих власників."""
    r1, r2 = HashRing(["shard-a", "shard-b"]), HashRing(["shard-b", "shard-a"])
    assert all(r1.owner(h) == r2.owner(h) for h in KEYS)


def test_even_distribution_two_shards():
    c = counts(HashRing(["shard-a", "shard-b"]))
    assert max(c.values()) / len(KEYS) < 0.60


def test_adding_shard_moves_about_one_third_and_only_to_new_shard():
    old = HashRing(["shard-a", "shard-b"])
    new = old.with_shard("shard-c")
    moved = [(old.owner(h), new.owner(h)) for h in KEYS if old.owner(h) != new.owner(h)]
    assert 0.25 <= len(moved) / len(KEYS) <= 0.42
    # Головна властивість consistent hashing: ключі переїжджають ЛИШЕ на новий шард.
    assert all(dst == "shard-c" for _, dst in moved)


def test_modulo_hashing_would_move_much_more():
    """Для порівняння: hash % N при переході 2 -> 3 переміщує ~2/3 ключів."""
    moved = sum(1 for h in KEYS if h % 2 != h % 3) / len(KEYS)
    assert moved > 0.6


def test_removing_shard_moves_only_its_keys():
    full = HashRing(["shard-a", "shard-b", "shard-c"])
    reduced = full.without_shard("shard-c")
    for h in KEYS:
        if full.owner(h) != "shard-c":
            assert reduced.owner(h) == full.owner(h)


def test_wraps_around_zero():
    ring = HashRing(["only"], vnodes=1)
    assert ring.owner(0) == "only" and ring.owner(2**64 - 1) == "only"

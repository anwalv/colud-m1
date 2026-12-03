"""Consistent hashing ring (ADR 0005).

Як це працює:
  * Простір хешів [0, 2^64) замкнений у коло.
  * Кожен шард ставить на коло VNODES точок: hash64(f"{shard_id}#vn{i}").
  * Ключ належить першій точці, що йде за його хешем за годинниковою стрілкою
    (якщо таких немає — «перескакуємо» через нуль на першу точку кола).

Кільце незмінне (immutable): додавання шарда створює НОВЕ кільце. Тому координатор
може під час міграції тримати і старе, і нове кільце та порівнювати власників ключа.
"""
from __future__ import annotations

import bisect
from typing import Iterable, Optional

from app.common.keys import hash64

DEFAULT_VNODES = 128


class HashRing:
    def __init__(self, shard_ids: Iterable[str] = (), vnodes: int = DEFAULT_VNODES):
        self.vnodes = vnodes
        self.shard_ids: frozenset[str] = frozenset(shard_ids)
        points = sorted(
            (hash64(f"{shard_id}#vn{i}"), shard_id)
            for shard_id in self.shard_ids
            for i in range(vnodes)
        )
        # Два паралельні масиви: позиції точок (для bisect) і власники цих точок.
        self._positions = [p for p, _ in points]
        self._owners = [s for _, s in points]

    def __len__(self) -> int:
        """Кількість точок на кільці (шарди × vnodes)."""
        return len(self._positions)

    def __bool__(self) -> bool:
        return bool(self._positions)

    def owner(self, key_hash: int) -> Optional[str]:
        """Шард, якому належить позиція key_hash; None — якщо кільце порожнє."""
        if not self._positions:
            return None
        # bisect_right: індекс першої точки, строго більшої за key_hash — O(log n).
        i = bisect.bisect_right(self._positions, key_hash)
        return self._owners[i % len(self._owners)]

    def with_shard(self, shard_id: str) -> "HashRing":
        return HashRing(self.shard_ids | {shard_id}, self.vnodes)

    def without_shard(self, shard_id: str) -> "HashRing":
        return HashRing(self.shard_ids - {shard_id}, self.vnodes)

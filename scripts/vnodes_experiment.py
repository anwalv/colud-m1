"""Експеримент для ADR про хеш-функцію і кількість віртуальних вузлів.

Що міряємо:
  * рівномірність: наскільки найбільш завантажений шард перевищує ідеальну частку;
  * переміщення ключів: яка частка ключів змінює шард, коли додається ще один шард
    (ідеал для N -> N+1 шардів дорівнює 1/(N+1)).

Запуск: python scripts/vnodes_experiment.py
"""
import bisect
import hashlib
import statistics
import time
import zlib

KEYS = [f"users\x00user#{i}" for i in range(100_000)]


def h_md5(s: str) -> int:
    return int.from_bytes(hashlib.md5(s.encode()).digest()[:8], "big")


def h_crc32(s: str) -> int:
    return zlib.crc32(s.encode())


def build_ring(shards, vnodes, h):
    ring = sorted((h(f"{s}#vn{i}"), s) for s in shards for i in range(vnodes))
    return [p for p, _ in ring], [s for _, s in ring]


def owner(points, owners, key_hash):
    i = bisect.bisect_right(points, key_hash)
    return owners[i % len(points)]


def assign(shards, vnodes, h):
    points, owners = build_ring(shards, vnodes, h)
    return [owner(points, owners, h(k)) for k in KEYS]


TRIALS = 10  # різні імена шардів = різне розташування точок на кільці; усереднюємо шум


def report(h, name):
    print(f"\n=== {name} (середнє з {TRIALS} прогонів) ===")
    print(f"{'vnodes':>7} | {'2 шарди: max/ідеал':>19} | {'3 шарди: max/ідеал':>19} | {'переїхало 2->3':>14}")
    for v in (1, 8, 32, 64, 128, 256, 512):
        r2, r3, mv = [], [], []
        for t in range(TRIALS):
            names = [f"10.7.{t}.{j}:8080" for j in range(1, 4)]
            a2 = assign(names[:2], v, h)
            a3 = assign(names, v, h)
            r2.append(max(a2.count(s) for s in names[:2]) / (len(KEYS) / 2))
            r3.append(max(a3.count(s) for s in names) / (len(KEYS) / 3))
            mv.append(sum(x != y for x, y in zip(a2, a3)) / len(KEYS))
        print(f"{v:>7} | {statistics.mean(r2):>19.3f} | {statistics.mean(r3):>19.3f} | {statistics.mean(mv) * 100:>13.1f}%")


if __name__ == "__main__":
    report(h_md5, "MD5 (перші 8 байт)")
    report(h_crc32, "CRC32")
    t = time.perf_counter()
    for k in KEYS:
        h_md5(k)
    print(f"\nMD5: {(time.perf_counter() - t) / len(KEYS) * 1e6:.2f} мкс на ключ")
    print("Ідеал переїзду 2->3 шарди: 33.3%")

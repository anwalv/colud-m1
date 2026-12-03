"""Правила для імен і ключів — ті самі, що в api/openapi.yaml (components/schemas)."""
import hashlib
import re

TABLE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ATTRIBUTE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
KEY_MAX_LEN = 1024
VALUE_MAX_BYTES = 64 * 1024


def valid_key(value: str) -> bool:
    """Значення partition/sort key: 1..1024 символів, без '/'."""
    return 0 < len(value) <= KEY_MAX_LEN and "/" not in value


def hash64(data: str) -> int:
    """Позиція на кільці: перші 8 байт MD5 як беззнакове 64-бітне число (ADR 0005)."""
    return int.from_bytes(hashlib.md5(data.encode("utf-8")).digest()[:8], "big")


def partition_hash(table: str, pk: str) -> int:
    """Що саме хешуємо: ім'я таблиці + роздільник + partition key, без sort key (ADR 0006)."""
    return hash64(f"{table}\x00{pk}")

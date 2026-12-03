# Change Proposal: M2 — Sharding the Load

- **Change ID:** `m2-sharding`
- **Status:** Proposed
- **Milestone:** M2 (Horizontal sharding)
- **Related ADRs:**
  - `docs/adr/api-protocol.md` (ADR 0004: REST + JSON, OpenAPI 3.1)
  - `docs/adr/hash-function-vnodes.md` (ADR 0005: MD5-64, 128 vnodes на шард)
  - `docs/adr/partition-key.md` (ADR 0006: хеш від `table + pk`, sort key впорядковує всередині шарда)
  - Залежить від M1: `docs/adr/stack-layout.md` (стек `kv-app`), `docs/adr/cidr.md` (публічні/приватні підмережі, без NAT)

## Why

M1 підготував мережу. Тепер потрібне саме сховище: клієнт працює з однією точкою входу (координатором), а дані розподіляються між кількома шардами. Так ємність і пропускна здатність ростуть горизонтально, додаванням вузлів. Вимірювання YCSB у M2 стає базовою лінією, з якою порівнюватимуться реплікація (M3) і оптимізації (M5).

## What Changes

- **API (`api/openapi.yaml`):** реєстрація таблиць (partition key + опційний sort key), EXISTS/CREATE/READ/DELETE над записами, діапазонне читання за sort key, реєстрація шардів.
- **Координатор (`app/coordinator/`, Python + FastAPI):** спочатку працює в одновузловому режимі зі своїм сховищем, потім маршрутизує запити на шарди через consistent hashing ring.
- **Шард (`app/shard/`):** зберігає записи в SQLite з індексом `(table, pk, sk)`; при старті реєструється в координаторі й надалі шле heartbeat.
- **Кільце (`app/common/ring.py`):** MD5-64, 128 vnodes, бінарний пошук; міграція ключів при додаванні шарда.
- **IaC (`infra/app.yaml`, стек `kv-app`):** EC2 координатор у публічній підмережі, 2 EC2 шарди в приватних, security groups, S3-бакет для артефактів, S3 Gateway VPC Endpoint (безкоштовний; дає приватним вузлам доступ до артефактів і репозиторіїв Amazon Linux без NAT).
- **CI/CD (`.github/workflows/`):** тести → збірка артефакту → завантаження в S3 → `aws cloudformation deploy` для `kv-network` і `kv-app`.
- **Бенчмарк (`bench/`, `docs/evidence/benchmark.md`):** YCSB workloads A і C проти розгорнутого кластера.


## Impact & Risks

- **Тимчасові ключі sandbox.** Ключі AWS Academy діють одну сесію (~4 год). GitHub Secrets треба оновлювати перед запуском пайплайна. IAM-роль для OIDC створити не можна (див. `docs/evidence/labrole-probes.md`).
- **Немає NAT.** Шарди не мають доступу до PyPI, тому артефакт містить усі залежності (wheels під Linux x86_64), а системні пакети встановлюються з репозиторіїв Amazon Linux через S3 Gateway Endpoint.
- **Бюджет.** 3 × `t3.micro` ≈ `$28.54/міс` при роботі 24/7 (`docs/evidence/budget.md`). Після кожної сесії стек `kv-app` видаляється.
- **Координатор — єдина точка відмови і потенційне вузьке місце.** Свідомо приймаємо для M2; YCSB покаже, де межа.

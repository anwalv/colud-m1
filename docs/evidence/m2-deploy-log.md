# M2 Deploy Log: перше розгортання `kv-app` в AWS Academy sandbox

- **Дата:** 2026-12-03
- **Регіон:** `us-east-1`
- **Стеки:** `kv-network` (M1 + S3 Gateway Endpoint), `kv-artifacts` (новий), `kv-app` (новий)
- **Команда:** `python scripts/deploy.py`

## Що розгортається

```
                Internet
                   │ :8080 (лише AllowedCidr)
        ┌──────────▼───────────┐  public subnet 10.7.0.0/24
        │ kv-coordinator (EIP) │
        └───┬──────────────┬───┘
            │ :8081        │ :8081   (ShardSG пускає лише CoordinatorSG)
   ┌────────▼───┐    ┌─────▼──────┐  private subnets 10.7.10.0/24, 10.7.11.0/24
   │  shard-1   │    │  shard-2   │  без інтернету
   └────────────┘    └────────────┘
            │ S3 Gateway Endpoint (безкоштовний)
            ▼
   s3://kv-artifacts-<account>-us-east-1/releases/kv-<version>.zip
```

## Таймінги

| Крок | Тривалість |
| :--- | ---: |
| `kv-network` з нуля (VPC, 6 підмереж, IGW, S3 endpoint) | 1 хв 9 с |
| Збірка артефакту (код + wheels під CPython 3.9 / Linux), 4.3 MiB | ~20 с |
| Заміна 3 інстансів `kv-app` (immutable deploy) | ~2 хв 10 с |
| Від старту інстанса до реєстрації шарда в координаторі | ~20 с |
| Smoke-тест зсередини VPC (1000 PUT + 1000 GET) | ~2.5 хв |

## Що зламалося з першої спроби і як виправлено

### 1. У sandbox немає `LabRole` — чим EC2 читатиме S3?
Шардам треба завантажити реліз із S3, а створювати IAM-ролі заборонено (M1, `labrole-probes.md`).
**Як знайшли:** `aws iam list-instance-profiles` → є `myS3Role` (inline-політика `s3:*`) і `EMR_EC2_DefaultRole`.
`aws iam simulate-principal-policy --action-names iam:PassRole` з `iam:PassedToService=ec2.amazonaws.com`:
`myS3Role` → **allowed**, `EMR_EC2_DefaultRole` → **implicitDeny**.
**Рішення:** параметр `InstanceProfile=myS3Role` у `infra/app.yaml`.

### 2. Немає SSH/SSM — як побачити, чому сервіс не стартує?
Шарди в приватних підмережах; SSM Agent пише `Systems Manager's instance management role is not configured`.
**Рішення:** boot-скрипт через 15 с після старту кладе `python3 --version`, `systemctl status kv`, `journalctl -u kv` і `curl /health` у `s3://<bucket>/diag/<role>-<version>-<час>.txt`.

### 3. Сервіс падав при імпорті: `ModuleNotFoundError: No module named 'exceptiongroup'`
На Amazon Linux 2023 стоїть Python **3.9.25**, тож wheels збираються командою
`pip install --target … --platform manylinux2014_x86_64 --python-version 3.9`.
Але pip оцінює маркери залежностей (`exceptiongroup; python_version < "3.11"` у `anyio`) проти **локального**
інтерпретатора (3.14), тому бекпорт не потрапив у збірку.
**Рішення:** `scripts/deploy.py` після встановлення читає `Requires-Dist` усіх пакетів, оцінює маркери для
Python 3.9 / Linux і доставляє відсутні пакети (знайдено: `exceptiongroup`).
Також `asyncio.Event/Lock` координатора створюються ліниво, всередині циклу подій: у 3.9 вони інакше
прив'язуються до чужого циклу.

### 4. Оновлення user data «на місці» не застосовувалось
Перший варіант оновлював застосунок зміною UserData (CloudFormation зупиняє й запускає інстанс, cloud-init
з `scripts-user, always` мав виконати новий скрипт). Насправді cloud-init виконав **закешований старий** скрипт
(`Failed calling handler ShellScriptPartHandler … part-002`).
**Рішення:** immutable deploy. Інстанси створюються з Launch Template, а нова `AppVersion` дає нову версію
шаблону, тож CloudFormation **замінює** інстанси. Elastic IP прив'язаний окремим `EIPAssociation` і не змінюється.
**Ціна:** дані шардів при деплої не зберігаються (в M2 немає реплікації; у M3 це вирішується репліками).

### 5. З ноутбука неможливо достукатися до публічної IP координатора
`curl` і браузер миттєво отримують `Host unreachable` / `ERR_ADDRESS_UNREACHABLE` для **будь-якої** голої IP
(навіть `1.1.1.1`), тоді як доменні імена й AWS API працюють: обмеження локальної мережі/фільтра на машині розробника.
Додатково публічна IP розробника змінилась під час сесії (`176.111.x.x` → `46.118.x.x`), тож `AllowedCidr`
довелося оновити.
**Рішення:** перевірка кластера **зсередини VPC**. `scripts/deploy.py` запускає одноразовий `t3.micro`
(`scripts/smoke_in_vpc.sh` як user data), той ганяє `curl`-тести проти приватної IP координатора, кладе звіт у
`s3://<bucket>/smoke/` і термінується (`instance-initiated-shutdown-behavior=terminate`). Цей самий крок
працює і з CI-раннера (етап 6), де IP раннера заздалегідь невідома.

## Результат smoke-тесту (зсередини VPC)

```
health: 200 {"status":"ok","mode":"sharded"}
shards: 200 {"mode":"sharded","vnodes_per_shard":128,"ring_points":256,"shards":[shard-1, shard-2], ...}
create table: 201
PUT 1000 keys, ok: 1000
GET 1000 keys, ok: 1000
stats: 200 {"items_per_backend":{"local":0,"shard-1":478,"shard-2":522}}
locate user42: 200 {"hash":"b64528db407cf53b","shard_id":"shard-2"}
HEAD user1: 200
DELETE user1: 204
GET deleted: 404 {"error":"item_not_found",...}
docs: 200
```

Розподіл 478 / 522 (47.8% / 52.2%) узгоджується з експериментом ADR 0005 для 128 vnodes.

## Вартість

3 × `t3.micro` + EIP ≈ `$0.04/год`, як у `budget.md`. Smoke-інстанс живе ~3 хв (< `$0.001`).
Після сесії: `python scripts/deploy.py --destroy` (видаляє `kv-app` і `kv-artifacts`, мережа лишається).

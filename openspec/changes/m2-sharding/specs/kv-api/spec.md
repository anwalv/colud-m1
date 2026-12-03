# Specification: Key-Value API

## ADDED Requirements

### Requirement: Table Registration
Система MUST дозволяти зареєструвати таблицю з унікальним ім'ям (`[A-Za-z0-9_-]{1,64}`), обов'язковим атрибутом partition key та необов'язковим атрибутом sort key. Опис таблиці незмінний після створення.

#### Scenario: Register a table with compound key
- **GIVEN** таблиці `orders` не існує
- **WHEN** клієнт надсилає `POST /tables` з тілом `{"name": "orders", "partition_key": "customer_id", "sort_key": "created_at"}`
- **THEN** відповідь `201`, а `GET /tables/orders` повертає той самий опис.

#### Scenario: Duplicate table
- **GIVEN** таблиця `orders` існує
- **WHEN** клієнт повторно надсилає `POST /tables` з ім'ям `orders`
- **THEN** відповідь `409` з `{"error": "table_exists", ...}`.

---

### Requirement: Item Operations (EXISTS, CREATE, READ, DELETE)
Система MUST підтримувати операції над записом, адресованим `(table, pk)` або `(table, pk, sk)`. Значення запису — довільний JSON-об'єкт до 64 KiB. Значення ключів — рядки до 1024 символів без `/`. Для таблиці із sort key адреса без `sk` для одиничних операцій MUST повертати `400`.

#### Scenario: Create then read
- **GIVEN** таблиця `orders` із sort key
- **WHEN** клієнт виконує `PUT /tables/orders/items/c42/2026-12-03` з тілом `{"total": 10}`
- **THEN** відповідь `201`, а `GET` за тією самою адресою повертає `200` і запис, у якого `value` дорівнює `{"total": 10}`.

#### Scenario: Overwrite is idempotent
- **GIVEN** запис `orders/c42/2026-12-03` існує
- **WHEN** клієнт повторює `PUT` з новим тілом
- **THEN** відповідь `200`, а `GET` повертає нове значення.

#### Scenario: Exists
- **WHEN** клієнт виконує `HEAD` на існуючий і на відсутній запис
- **THEN** відповіді `200` і `404` відповідно, без тіла.

#### Scenario: Delete
- **GIVEN** запис існує
- **WHEN** клієнт виконує `DELETE`
- **THEN** відповідь `204`; наступний `GET` повертає `404`; повторний `DELETE` повертає `404`.

#### Scenario: Unknown table
- **WHEN** клієнт звертається до записів неіснуючої таблиці
- **THEN** відповідь `404` з `{"error": "table_not_found", ...}`.

---

### Requirement: Range Read Within a Partition
Для таблиці із sort key система MUST повертати записи одного `pk`, впорядковані за `sk`, з необов'язковими межами `sk_from` (включно), `sk_to` (виключно) і `limit` (за замовчуванням 100, максимум 1000).

#### Scenario: Range by date
- **GIVEN** записи `c42` із `sk` = `2026-12-01`, `2026-12-02`, `2026-12-03`
- **WHEN** клієнт виконує `GET /tables/orders/partitions/c42?sk_from=2026-12-02`
- **THEN** відповідь містить два записи в порядку `2026-12-02`, `2026-12-03`.

---

### Requirement: Machine-Readable Contract
API MUST бути описано файлом `api/openapi.yaml` (OpenAPI 3.1), який проходить валідацію, а реалізація MUST відповідати йому (перевіряється тестами).

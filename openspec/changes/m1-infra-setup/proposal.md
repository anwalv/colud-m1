# Change Proposal: M1 — Infrastructure Setup & Sandbox Reconnaissance

- **Change ID:** `m1-infra-setup`
- **Status:** Proposed
- **Milestone:** M1 (Infrastructure Setup)
- **Related ADRs:**
  - `docs/adr/0001-iac-tool.md` (AWS CloudFormation)
  - `docs/adr/0002-stack-layout.md` (Три незалежні стеки: `kv-network`, `kv-iam`, `kv-app`)
  - `docs/adr/0003-cidr.md` (VPC `10.7.0.0/16` на 3 AZ, без NAT Gateway)

## Why

Для побудови відмовостійкого розподіленого key-value сховища (M1–M5) необхідна ізольована, відтворювана мережева інфраструктура в AWS Academy sandbox (`us-east-1`). Робота ведеться в середовищі з обмеженими IAM-правами (`voclabs`), тому перед розгортанням обчислювальних вузлів у M2 потрібно:
1. Зафіксувати реальні межі дозволів поточної ролі та сервісні квоти регіону.
2. Розгорнути мережевий фундамент із трьома зонами доступності (AZ) для майбутнього кворуму реплікації `1+1+1` (M3).
3. Описати read-only IAM-політику та роль декларативно в IaC попри обмеження sandbox на створення IAM-сутностей.
4. Підтвердити повну відтворюваність інфраструктури з коду (tear down & recreate).

## What Changes

- **Дослідження середовища (`docs/evidence/`):**
  - Фіксація дозволів та заборон ролі `voclabs` (`labrole-probes.md`).
  - Аналіз сервісних квот `us-east-1` під потреби M2 (`quotas.md`).
  - Розрахунок місячного бюджету для M2 (координатор + 2 шарди) відносно ліміту sandbox (`budget.md`).
  - Протокол перевірки відтворюваності стека `kv-network` (`recreatability-log.md`).
- **Мережева інфраструктура (`infra/network.yaml`, стек `kv-network`):**
  - Створення VPC з CIDR `10.7.0.0/16` та увімкненою підтримкою DNS.
  - Створення 3 публічних підмереж (`10.7.0.0/24`, `10.7.1.0/24`, `10.7.2.0/24`) із маршрутизацією через `InternetGateway`.
  - Створення 3 приватних підмереж (`10.7.10.0/24`, `10.7.11.0/24`, `10.7.12.0/24`) без виходу в інтернет (без NAT Gateway).
  - Експорт ідентифікаторів VPC та підмереж через CloudFormation `Outputs` / `Export` для подальшого використання в `kv-app`.
- **IAM декларація (`infra/iam-view.yaml`, стек `kv-iam`):**
  - Опис Managed Policy із правами виключно на перегляд (`Describe*`, `Get*`, `List*`).
  - Опис IAM Role із прикріпленою view-only політикою та Trust Policy для зовнішнього principal.

## Out of Scope

- Розгортання обчислювальних ресурсів (EC2, ECS, Lambda) — перенесено в M2 (`kv-app`).
- Налаштування NAT Gateway або VPC Endpoints — NAT відхилено за бюджетом (ADR 0003), VPC Endpoints заплановано на M2/M4.
- Створення IAM-користувачів чи груп у sandbox (заборонено правилами середовища).

## Impact & Risks

- **Очікуваний збій стека `kv-iam`:** Через `implicitDeny` на `iam:CreatePolicy` та `iam:CreateRole` у політиці `Pvoclabs` розгортання `kv-iam` завершиться зі статусом `ROLLBACK_COMPLETE`. Це очікувана поведінка; стек ізольовано від `kv-network` згідно з ADR 0002.
- **Ризик перестворення середовища між сесіями:** Службові стеки лабу перестворюються між сесіями, тому критично мати повністю автоматизований деплой `kv-network` з нуля.
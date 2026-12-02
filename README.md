# Distributed Key-Value Store (Capstone Project) — Milestone 1

Полегшена розподілена key-value база даних (аналог DynamoDB) на базі AWS.
**Milestone 1** закладає відтворюваний мережевий фундамент (IaC), декларативну модель IAM-безпеки, аналіз обмежень середовища AWS Academy sandbox та бюджетування для наступних етапів (M2–M5).

---

## Структура репозиторію

```text
├── openspec/
│   └── changes/m1-infra-setup/    # Специфікація зміни (proposal, specs, tasks) — створена до коду
├── docs/
│   ├── adr/
│   │   ├── 0001-iac-tool.md       # Вибір AWS CloudFormation як інструменту IaC
│   │   ├── 0002-stack-layout.md   # Поділ інфраструктури на 3 незалежні стеки
│   │   └── 0003-cidr.md           # Схема адресації 10.7.0.0/16 на 3 AZ без NAT Gateway
│   ├── evidence/
│   │   ├── labrole-probes.md      # Розбір ролі voclabs / LabRole (дозволи, explicit/implicit deny)
│   │   ├── quotas.md              # Перевірка сервісних квот us-east-1 для M2
│   │   ├── budget.md              # Розрахунок місячного бюджету M2 (координатор + 2 шарди)
│   │   └── recreatability-log.md  # Лог тестування відтворюваності стеків (таймінги та фікси)
│   └── ai-review.md               # Транскрипт AI design review та аргументована реакція на зауваження
└── infra/
    ├── network.yaml               # Стек kv-network: VPC, 6 підмереж (3 AZ), IGW, Route Tables, Exports
    └── iam-view.yaml              # Стек kv-iam: декларативна least-privilege read-only політика та роль
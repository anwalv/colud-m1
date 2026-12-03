# Implementation Tasks: `m1-infra-setup`

## 1. Specification & ADRs (Spec Before Code)
- [x] Створити ADR 0001 (`docs/adr/0001-iac-tool.md`) — вибір CloudFormation.
- [x] Створити ADR 0002 (`docs/adr/0002-stack-layout.md`) — поділ на стеки `kv-network`, `kv-iam`, `kv-app`.
- [x] Створити ADR 0003 (`docs/adr/0003-cidr.md`) — CIDR `10.7.0.0/16` на 3 AZ без NAT.
- [ ] Додати специфікацію OpenSpec (`openspec/changes/m1-infra-setup/`) до репозиторію до деплою фінальних шаблонів.

## 2. Sandbox Reconnaissance & Planning (`docs/evidence/`)
- [x] Провести розбір ролі `voclabs` та зафіксувати дозволи/заборони в `docs/evidence/labrole-probes.md`.
- [ ] Перевірити сервісні квоти `us-east-1` (VPC, EC2 vCPU, EIP, CloudFormation) та задокументувати обмежувальні ліміти в `docs/evidence/quotas.md`.
- [ ] Розрахувати місячний бюджет M2 (координатор + 2 шарди + EBS + моніторинг) і порівняти з кредитами sandbox у `docs/evidence/budget.md`.

## 3. Infrastructure as Code (`infra/`)
- [ ] Написати `infra/network.yaml` (VPC `10.7.0.0/16`, 3 public subnets, 3 private subnets, IGW, Route Tables, Outputs/Exports).
- [ ] Написати `infra/iam-view.yaml` (ManagedPolicy з read-only правами + IAM Role із Trust Policy).
- [ ] Перевірити валідність обох шаблонів через `aws cloudformation validate-template`.

## 4. Deployment, Verification & Recreatability
- [ ] Розгорнути стек `kv-network` і перевірити створені ресурси через AWS CLI (`describe-vpcs`, `describe-subnets`, `describe-route-tables`).
- [ ] Спробувати розгорнути стек `kv-iam`, зафіксувати подію відмови в `docs/evidence/labrole-probes.md` та видалити стек у стані `ROLLBACK_COMPLETE`.
- [ ] Перевірити роботу Change Sets (тестова зміна тегу) та Drift Detection (ручна зміна тегу в консолі $\rightarrow$ `DetectStackDrift` $\rightarrow$ повернення до стану з коду).
- [ ] Виконати повний тест відтворюваності: видалити `kv-network`, підняти заново з `infra/network.yaml`, зафіксувати таймінги та помилки в `docs/evidence/recreatability-log.md`.

## 5. Defense Preparation
- [ ] Оновити `README.md` інструкціями з розгортання та верифікації M1.
- [ ] Провести AI design review архітектури M1 та зафіксувати аргументовану відповідь на 2–3 зауваження.

# Specification: Delivery (IaC, CI/CD, Benchmark)

## ADDED Requirements

### Requirement: Application Stack
Стек `kv-app` (`infra/app.yaml`) MUST імпортувати мережу з `kv-network` і створювати: 1 EC2 координатор у публічній підмережі, 2 EC2 шарди в різних приватних підмережах, security groups (клієнт → координатор лише з `AllowedCidr`; координатор ↔ шарди лише всередині VPC), S3 Gateway VPC Endpoint. Версія застосунку MUST бути параметром стека.

#### Scenario: Deploy from scratch
- **GIVEN** розгорнутий `kv-network` і артефакт у S3
- **WHEN** виконується `aws cloudformation deploy` для `kv-app`
- **THEN** стек у стані `CREATE_COMPLETE`, а `GET /cluster/shards` на публічній адресі координатора показує 2 шарди.

---

### Requirement: CI/CD Pipeline
Пайплайн MUST на кожен push запускати тести, а для гілки `main` (і вручну) додатково збирати артефакт, завантажувати його в S3 і оновлювати `kv-network` та `kv-app` через CloudFormation. Невдалий деплой MUST залишати попередню версію стека (rollback).

---

### Requirement: Baseline Benchmark
YCSB workloads A (50% read / 50% update) і C (100% read) MUST бути прогнані проти кластера з 2 шардів; throughput і латентності (avg, p95, p99) MUST бути збережені в `docs/evidence/benchmark.md` разом із параметрами запуску.

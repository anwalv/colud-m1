# Specification: IAM Governance & Read-Only IaC Template (`kv-iam`)

## ADDED Requirements

### Requirement: Declarative Read-Only Policy and Assumable Role
Репозиторій MUST містити окремий CloudFormation-шаблон `infra/iam-view.yaml`, що описує IAM-політику виключно для перегляду ресурсів та IAM-роль із прикріпленою політикою, доступну для `sts:AssumeRole` вказаним principal.

#### Scenario: Read-only policy boundaries
- **GIVEN** шаблон `infra/iam-view.yaml`
- **WHEN** аналізується блок `PolicyDocument` ресурсу `AWS::IAM::ManagedPolicy`
- **THEN** у дозволах (`Effect: Allow`) присутні виключно операції читання (`ec2:Describe*`, `cloudformation:Describe*`, `cloudformation:List*`, `s3:Get*`, `s3:List*`, `cloudwatch:Get*`, `cloudwatch:List*`) і відсутні будь-які мутуючі дії (`Create*`, `Delete*`, `Put*`, `Update*`).

#### Scenario: Expected sandbox rejection on deployment
- **GIVEN** роль виконання `voclabs` у AWS Academy sandbox
- **WHEN** виконується спроба розгорнути стек `kv-iam` із шаблону `infra/iam-view.yaml`
- **THEN** CloudFormation відхиляє створення IAM-ресурсів із помилкою авторизації (`is not authorized to perform: iam:CreatePolicy`), стек переходить у `ROLLBACK_COMPLETE` і не впливає на стан стека `kv-network`.
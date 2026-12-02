# Service Quotas & Sandbox Limits Review (M1 → M2)

- **Регіон:** `us-east-1` (N. Virginia)
- **Роль виконання:** `voclabs` (AWS Academy Sandbox)
- **Мета:** Перевірити квоти AWS та обмеження sandbox-політики (`Pvoclabs`), які можуть заблокувати розгортання M2 (координатор + 2 шарди).

---

## 1. Команди перевірки в CloudShell

Для отримання фактичних квот акаунта використовуються запити до AWS Service Quotas API:

```bash
# EC2: ліміт vCPU для стандартних On-Demand інстансів (A, C, D, H, I, M, R, T, Z)
aws service-quotas get-service-quota \
  --service-code ec2 \
  --quota-code L-1216C47A \
  --query "Quota.[QuotaName,Value]" --output text

Running On-Demand Standard (A, C, D, H, I, M, R, T, Z) instances        256.0

# VPC: максимальна кількість VPC на регіон
aws service-quotas get-service-quota \
  --service-code vpc \
  --quota-code L-F678F1CE \
  --query "Quota.[QuotaName,Value]" --output text

VPCs per Region 5.0

# VPC: максимальна кількість Elastic IP (EIP) на регіон
aws service-quotas get-service-quota \
  --service-code ec2 \
  --quota-code L-0263D0A3 \
  --query "Quota.[QuotaName,Value]" --output text

EC2-VPC Elastic IPs     5.0

# CloudFormation: максимальна кількість стеків на регіон
aws service-quotas get-service-quota \
  --service-code cloudformation \
  --quota-code L-0485CB21 \
  --query "Quota.[QuotaName,Value]" --output text

Stacks  2000.0
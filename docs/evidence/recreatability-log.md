# Recreatability & Verification Log (M1)

- **Акаунт / Регіон:** `<account-id>` / `us-east-1`
- **Роль виконання:** `voclabs`
- **Тестовані стеки:** `kv-network` (`infra/network.yaml`), `kv-iam` (`infra/iam-view.yaml`)

---

## 1. Таймінги розгортання та відтворюваності (`kv-network`)

| Етап тесту | Команда AWS CLI | Результат | Час виконання |
| :--- | :--- | :---: | :---: |
| **Валідація шаблону** | `aws cloudformation validate-template --template-body file://infra/network.yaml` | Успіх | `< 1s` |
| **Перший деплой** | `aws cloudformation deploy --stack-name kv-network --template-file infra/network.yaml` | `CREATE_COMPLETE` | **`1m 06.428s`** |
| **Видалення (Tear down)** | `aws cloudformation delete-stack --stack-name kv-network` + `wait stack-delete-complete` | `DELETE_COMPLETE` | **`~15s`** (ініціація `0.830s`) |
| **Повторний деплой (Recreate)** | `aws cloudformation deploy --stack-name kv-network --template-file infra/network.yaml` | `CREATE_COMPLETE` | **`1m 06.472s`** |

---

## 2. Верифікація топології після перестворення

Після повторного розгортання з коду перевірено розподіл підмереж по зонах доступності та публічні IP-політики (`aws ec2 describe-subnets`):

| Назва підмережі | CIDR-блок | Зона доступності (AZ) | Auto-assign Public IP |
| :--- | :---: | :---: | :---: |
| `kv-network-public-az1` | `10.7.0.0/24` | `us-east-1a` | `True` |
| `kv-network-public-az2` | `10.7.1.0/24` | `us-east-1b` | `True` |
| `kv-network-public-az3` | `10.7.2.0/24` | `us-east-1c` | `True` |
| `kv-network-private-az1` | `10.7.10.0/24` | `us-east-1a` | `False` |
| `kv-network-private-az2` | `10.7.11.0/24` | `us-east-1b` | `False` |
| `kv-network-private-az3` | `10.7.12.0/24` | `us-east-1c` | `False` |

Експорти CloudFormation (`aws cloudformation list-exports`) успішно перестворені з новими ID ресурсів:
- `kv-network-VpcId` (`vpc-0a7fff668a775686e`)
- `kv-network-VpcCidr` (`10.7.0.0/16`)
- `kv-network-PublicSubnets`
- `kv-network-PrivateSubnets`

---

## 3. Що зламалося з першої спроби та як виправлено

1. **Невідповідність робочої директорії при завантаженні в CloudShell:**
   - *Проблема:* Кнопка `Upload file` у CloudShell зберігає файли в корінь `~/` замість `~/infra/`, через що виклик `file://infra/network.yaml` повернув `Errno 2: No such file or directory`.
   - *Виправлення:* Переміщення шаблонів у `mkdir -p infra && mv network.yaml iam-view.yaml infra/` (або робота через `git clone` репозиторію).
2. **Помилка валідації символу переносу рядка в `AWS::IAM::ManagedPolicy` (`kv-iam`):**
   - *Проблема:* При першій спробі деплою `kv-iam` стек впав з помилкою `Value at 'description' failed to satisfy constraint: Member must satisfy regular expression pattern: [\p{L}\p{M}\p{Z}\p{S}\p{N}\p{P}]*`, оскільки багаторядковий блок YAML (`>`) додав символ `\n` у поле `Description` політики, що заборонено IAM API (навіть попри успішний `validate-template`).
   - *Виправлення:* Заміна багаторядкового `Description: >` на однорядковий рядок у лапках, після чого стек дійшов до етапу авторизації та очікувано відхилився sandbox-політикою через відсутність прав на `iam:CreatePolicy`.
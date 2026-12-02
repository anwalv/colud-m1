# Specification: Network Infrastructure (`kv-network`)

## ADDED Requirements

### Requirement: Isolated VPC with Non-Overlapping CIDR
Система MUST розгортати ізольовану Virtual Private Cloud (VPC) у регіоні `us-east-1` з основним CIDR-блоком `10.7.0.0/16`, який не перетинається з default VPC (`172.31.0.0/16`) та стандартними мережами контейнерів.

#### Scenario: VPC creation and DNS resolution
- **GIVEN** CloudFormation-шаблон `infra/network.yaml` розгорнуто як стек `kv-network`
- **WHEN** виконується запит `aws ec2 describe-vpcs` за тегом стека
- **THEN** існує рівно одна VPC зі станом `available`, блоком `10.7.0.0/16`, а параметри `EnableDnsSupport` та `EnableDnsHostnames` мають значення `true`.

---

### Requirement: Multi-AZ Public and Private Subnets
Система MUST створювати 6 підмереж розміру `/24` (по 251 доступній IP-адресі в кожній), рівномірно розподілених по трьох різних зонах доступності (AZ), обраних динамічно через `!GetAZs`.

#### Scenario: Public subnets topology
- **GIVEN** стек `kv-network` у стані `CREATE_COMPLETE`
- **WHEN** перевіряються публічні підмережі (`10.7.0.0/24`, `10.7.1.0/24`, `10.7.2.0/24`)
- **THEN** кожна підмережа розміщена в окремій AZ, має `MapPublicIpOnLaunch: true` та асоційована з таблицею маршрутизації, що містить маршрут `0.0.0.0/0 -> InternetGateway`.

#### Scenario: Private subnets isolation
- **GIVEN** стек `kv-network` у стані `CREATE_COMPLETE`
- **WHEN** перевіряються приватні підмережі (`10.7.10.0/24`, `10.7.11.0/24`, `10.7.12.0/24`)
- **THEN** кожна підмережа розміщена в окремій AZ (відповідно до публічних), має `MapPublicIpOnLaunch: false` та асоційована з таблицею маршрутизації, яка містить виключно локальний маршрут `10.7.0.0/16 -> local` (без IGW та без NAT Gateway).

---

### Requirement: Cross-Stack Exports
Стек `kv-network` MUST експортувати ідентифікатори мережевих ресурсів через CloudFormation `Outputs` для подальшого імпорту стеком застосунку (`kv-app`).

#### Scenario: Availability of exported values
- **GIVEN** стек `kv-network` успішно створений
- **WHEN** викликається `aws cloudformation list-exports`
- **THEN** у списку експортів присутні `kv-network-VpcId`, `kv-network-PublicSubnets` та `kv-network-PrivateSubnets`.
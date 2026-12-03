"""YCSB-бенчмарк кластера в AWS (етап 7 M2).

Запускає одноразовий EC2 у публічній підмережі нашої VPC, який:
  ставить JDK, бере YCSB core 0.17.0 з Maven Central, компілює bench/ycsb (наш binding),
  робить load 100 000 записів і прогони workload A і C з різною кількістю потоків
  (по 60 с кожен), кладе вивід YCSB у s3://<bucket>/bench/<run-id>/ і термінується.
Потім скрипт завантажує результати в docs/evidence/bench-raw/<run-id>/ і друкує таблицю.

    python scripts/benchmark.py                      # потоки 1 16 64, клієнт t3.medium
    python scripts/benchmark.py --threads "1 32" --instance-type t3.small
    python scripts/benchmark.py --summarize docs/evidence/bench-raw/<run-id>
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from deploy import BUILD, ROOT, _keys, aws, outputs, run  # noqa: E402

RAW = ROOT / "docs" / "evidence" / "bench-raw"


def launch(bucket: str, run_id: str, threads: str, instance_type: str) -> str:
    run("aws", "s3", "sync", "--delete", "--exclude", "*.class", str(ROOT / "bench"), f"s3://{bucket}/bench-src/")
    script = (ROOT / "scripts" / "bench_in_vpc.sh").read_text(encoding="utf-8")
    for k, v in {"__COORDINATOR_IP__": outputs("kv-app")["CoordinatorPrivateIp"], "__BUCKET__": bucket,
                 "__RUN_ID__": run_id, "__THREADS__": threads}.items():
        script = script.replace(k, v)
    BUILD.mkdir(exist_ok=True)
    user_data = BUILD / "bench-user-data.sh"
    user_data.write_bytes(script.replace(chr(13) + chr(10), chr(10)).encode())

    exports = {e["Name"]: e["Value"] for e in json.loads(run(
        "aws", "cloudformation", "list-exports", "--query", "Exports", "--output", "json", capture=True))}
    vpc = exports["kv-network-VpcId"]
    subnet = exports["kv-network-PublicSubnets"].split(",")[0]
    sg = aws("ec2", "describe-security-groups", "--filters", f"Name=vpc-id,Values={vpc}",
             "Name=group-name,Values=default", "--query", "SecurityGroups[0].GroupId")
    ami = aws("cloudformation", "describe-stacks", "--stack-name", "kv-app", "--query",
              "Stacks[0].Parameters[?ParameterKey=='ImageId'].ParameterValue")
    return aws("ec2", "run-instances", "--image-id", ami, "--instance-type", instance_type,
               "--subnet-id", subnet, "--security-group-ids", sg,
               "--iam-instance-profile", "Name=myS3Role",
               "--instance-initiated-shutdown-behavior", "terminate",
               "--user-data", f"fileb://{user_data}",
               "--tag-specifications",
               "ResourceType=instance,Tags=[{Key=Name,Value=kv-bench},{Key=Project,Value=kv-store}]",
               "--query", "Instances[0].InstanceId")


def wait(bucket: str, run_id: str, timeout: int) -> Path:
    prefix = f"bench/{run_id}/"
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(30)
        keys = _keys(bucket, prefix)
        if {prefix + "DONE", prefix + "FAILED"} & keys:
            dest = RAW / run_id
            run("aws", "s3", "cp", "--recursive", f"s3://{bucket}/{prefix}", str(dest))
            if prefix + "FAILED" in keys:
                raise SystemExit(f"benchmark failed, see {dest / 'bench.log'}")
            return dest
        print(f"... {len(keys)} files so far", flush=True)
    raise SystemExit(f"no benchmark result after {timeout}s")


def parse(path: Path) -> dict:
    """Вивід YCSB: рядки виду `[READ], 95thPercentileLatency(us), 1234`."""
    m: dict = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) == 3 and parts[0].startswith("["):
            m[(parts[0].strip("[]"), parts[1])] = parts[2]
    return m


def summarize(dest: Path) -> str:
    rows = ["| Прогін | Потоки | Throughput, ops/s | Операція | Avg, мс | p95, мс | p99, мс | OK | Помилки |",
            "|---|---|---|---|---|---|---|---|---|"]
    files = [dest / "load.txt"] + sorted(dest.glob("run-*.txt"), key=lambda p: (
        p.stem.split("-")[1], int(p.stem.split("-t")[-1])))
    for f in files:
        if not f.exists():
            continue
        m = parse(f)
        name = "load" if f.stem == "load" else f"workload {f.stem.split('-')[1].upper()}"
        threads = "32" if f.stem == "load" else f.stem.split("-t")[-1]
        thr = float(m.get(("OVERALL", "Throughput(ops/sec)"), "nan"))
        for op in ("INSERT", "READ", "UPDATE"):
            if (op, "Operations") not in m:
                continue
            ms = lambda k: f"{float(m.get((op, k), 'nan')) / 1000:.2f}"  # noqa: E731
            ok = m.get((op, "Return=OK"), "0")
            errors = sum(int(v) for (o, k), v in m.items() if o == op and k.startswith("Return=") and k != "Return=OK")
            rows.append(f"| {name} | {threads} | {thr:,.0f} | {op} | {ms('AverageLatency(us)')} | "
                        f"{ms('95thPercentileLatency(us)')} | {ms('99thPercentileLatency(us)')} | {ok} | {errors} |")
            name, threads = "", ""
            thr = float("nan")
    return "\n".join(rows).replace("| nan |", "| |")


def cpu_report(run_id: str) -> str:
    """Максимальний CPUUtilization (CloudWatch, 5-хв точки) інстансів kv-app від старту прогону.

    50% на 2-vCPU t3.micro = одне ядро завантажене повністю (один процес Python).
    """
    start = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.strptime(run_id, "%Y%m%dT%H%M%SZ"))
    end = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    rows = json.loads(run("aws", "ec2", "describe-instances", "--filters",
                          "Name=tag:aws:cloudformation:stack-name,Values=kv-app",
                          "Name=instance-state-name,Values=running", "--query",
                          "Reservations[].Instances[].[InstanceId,Tags[?Key=='Name']|[0].Value,InstanceType]",
                          "--output", "json", capture=True))
    lines = [f"CPUUtilization max per 5 min, {start} .. {end} (UTC)"]
    for instance_id, name, itype in sorted(rows, key=lambda r: r[1]):
        points = json.loads(run("aws", "cloudwatch", "get-metric-statistics", "--namespace", "AWS/EC2",
                                "--metric-name", "CPUUtilization", "--dimensions",
                                f"Name=InstanceId,Value={instance_id}", "--start-time", start,
                                "--end-time", end, "--period", "300", "--statistics", "Maximum",
                                "--query", "sort_by(Datapoints,&Timestamp)[].Maximum",
                                "--output", "json", capture=True)) or []
        lines.append(f"{name} ({itype}): " + " ".join(f"{p:.0f}%" for p in points))
    return "\n".join(lines) + "\n"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--threads", default="1 16 64")
    p.add_argument("--instance-type", default="t3.medium")
    p.add_argument("--timeout", type=int, default=1800)
    p.add_argument("--summarize", help="only print the table for a downloaded run directory")
    args = p.parse_args()
    if args.summarize:
        print(summarize(Path(args.summarize)))
        return
    bucket = outputs("kv-artifacts")["BucketName"]
    run_id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    instance = launch(bucket, run_id, args.threads, args.instance_type)
    print("bench instance:", instance, "run:", run_id, flush=True)
    dest = wait(bucket, run_id, args.timeout)
    (dest / "cpu.txt").write_text(cpu_report(run_id), encoding="utf-8")
    print((dest / "env.txt").read_text(encoding="utf-8"))
    print((dest / "cpu.txt").read_text(encoding="utf-8"))
    print(summarize(dest))


if __name__ == "__main__":
    main()

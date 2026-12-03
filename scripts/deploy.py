"""Зібрати реліз і розгорнути все в AWS: kv-network -> kv-artifacts -> (upload) -> kv-app.

Той самий скрипт запускає і розробник, і CI/CD (етап 6).

    python scripts/deploy.py                       # усе, AllowedCidr = ваша поточна IP/32
    python scripts/deploy.py --allowed-cidr 1.2.3.4/32
    python scripts/deploy.py --build-only          # лише зібрати dist/kv-<version>.zip
    python scripts/deploy.py --destroy             # видалити kv-app і kv-artifacts (мережа лишається)

Артефакт самодостатній: код + залежності (wheels під Linux x86_64 / CPython 3.9, бо на
Amazon Linux 2023 стоїть Python 3.9), бо шарди в приватних підмережах не мають інтернету.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
DIST = ROOT / "dist"
TARGET_PYTHON = "3.9"
AMI_NAME = "al2023-ami-2023*-kernel-6.*-x86_64"


def run(*cmd: str, capture: bool = False) -> str:
    print("+", " ".join(cmd), flush=True)
    result = subprocess.run(cmd, check=True, text=True, capture_output=capture, cwd=ROOT)
    return result.stdout.strip() if capture else ""


def aws(*args: str) -> str:
    return run("aws", *args, "--output", "text", capture=True)


def version() -> str:
    sha = run("git", "rev-parse", "--short", "HEAD", capture=True)
    dirty = run("git", "status", "--porcelain", "--", "app", "api", "requirements.txt", capture=True)
    # Незакомічені зміни в коді — окрема версія, щоб EC2 не взяв старий zip із кешу.
    return f"{sha}-dirty{int(time.time())}" if dirty else sha


TARGET_ENV = {
    "python_version": TARGET_PYTHON, "python_full_version": f"{TARGET_PYTHON}.25",
    "implementation_name": "cpython", "platform_python_implementation": "CPython",
    "sys_platform": "linux", "platform_system": "Linux", "os_name": "posix",
    "platform_machine": "x86_64", "extra": "",
}


def missing_for_target(site: Path) -> set[str]:
    """Залежності, потрібні на цільовому Python, але не встановлені.

    pip з `--python-version` перевіряє маркери на кшталт `python_version < "3.11"`
    проти ЛОКАЛЬНОГО інтерпретатора, тож пропускає бекпорти (exceptiongroup тощо).
    Тут маркери оцінюються саме для Python 3.9 / Linux.
    """
    from pip._vendor.packaging.requirements import Requirement
    from pip._vendor.packaging.utils import canonicalize_name

    installed, wanted = set(), set()
    for meta in site.glob("*.dist-info/METADATA"):
        lines = meta.read_text(encoding="utf-8").splitlines()
        installed.update(canonicalize_name(l.split(":", 1)[1].strip()) for l in lines if l.startswith("Name:"))
        for line in lines:
            if line.startswith("Requires-Dist:"):
                req = Requirement(line.split(":", 1)[1].strip())
                if req.marker is None or req.marker.evaluate(TARGET_ENV):
                    wanted.add(canonicalize_name(req.name))
    return wanted - installed


def build(ver: str) -> Path:
    shutil.rmtree(BUILD, ignore_errors=True)
    site = BUILD / "site"
    extra: set[str] = set()
    for _ in range(5):  # кожна ітерація може відкрити нові залежності бекпортів
        shutil.rmtree(site, ignore_errors=True)
        run(sys.executable, "-m", "pip", "install", "--quiet", "--target", str(site),
            "--platform", "manylinux2014_x86_64", "--implementation", "cp",
            "--python-version", TARGET_PYTHON, "--only-binary=:all:", "-r", "requirements.txt", *sorted(extra))
        missing = missing_for_target(site)
        if not missing:
            break
        print("adding dependencies required on Python", TARGET_PYTHON, ":", sorted(missing))
        extra |= missing
    else:
        raise SystemExit(f"could not resolve dependencies for Python {TARGET_PYTHON}: {sorted(missing)}")
    DIST.mkdir(exist_ok=True)
    out = DIST / f"kv-{ver}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for base, prefix in ((ROOT / "app", "app"), (ROOT / "api", "api"), (site, "site")):
            for f in base.rglob("*"):
                if f.is_file() and "__pycache__" not in f.parts:
                    z.write(f, f"{prefix}/{f.relative_to(base).as_posix()}")
        z.writestr("VERSION", ver)
    print(f"built {out} ({out.stat().st_size // 1024} KiB)")
    return out


def deploy_stack(name: str, template: str, params: dict | None = None) -> None:
    cmd = ["aws", "cloudformation", "deploy", "--stack-name", name, "--template-file", template,
           "--no-fail-on-empty-changeset", "--tags", "Project=kv-store"]
    if params:
        cmd += ["--parameter-overrides", *[f"{k}={v}" for k, v in params.items()]]
    run(*cmd)


def outputs(stack: str) -> dict:
    raw = run("aws", "cloudformation", "describe-stacks", "--stack-name", stack,
              "--query", "Stacks[0].Outputs", "--output", "json", capture=True)
    return {o["OutputKey"]: o["OutputValue"] for o in json.loads(raw or "[]")}


def my_cidr() -> str:
    with urllib.request.urlopen("https://checkip.amazonaws.com", timeout=10) as r:
        return r.read().decode().strip() + "/32"


def wait_healthy(url: str, shards: int, timeout: int = 600) -> None:
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/cluster/shards", timeout=5) as r:
                state = json.load(r)
            ids = [s["shard_id"] for s in state["shards"]]
            last = f"mode={state['mode']} shards={ids} migration={state['migration']}"
            if len(ids) >= shards and not state["migration"]["in_progress"]:
                print("cluster ready:", last)
                return
        except Exception as e:  # noqa: BLE001 — інстанси ще завантажуються
            last = repr(e)
        print("waiting:", last, flush=True)
        time.sleep(10)
    raise SystemExit(f"cluster not ready after {timeout}s: {last}")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--version", help="release name (default: git short sha)")
    p.add_argument("--allowed-cidr", help="who may call the API (default: your public IP/32)")
    p.add_argument("--build-only", action="store_true")
    p.add_argument("--skip-network", action="store_true", help="do not update kv-network")
    p.add_argument("--destroy", action="store_true", help="delete kv-app and kv-artifacts")
    args = p.parse_args()

    if args.destroy:
        bucket = outputs("kv-artifacts").get("BucketName") if aws(
            "cloudformation", "list-stacks", "--query",
            "StackSummaries[?StackName=='kv-artifacts' && StackStatus!='DELETE_COMPLETE'].StackName") else None
        run("aws", "cloudformation", "delete-stack", "--stack-name", "kv-app")
        run("aws", "cloudformation", "wait", "stack-delete-complete", "--stack-name", "kv-app")
        if bucket:
            run("aws", "s3", "rm", f"s3://{bucket}", "--recursive")
            run("aws", "cloudformation", "delete-stack", "--stack-name", "kv-artifacts")
            run("aws", "cloudformation", "wait", "stack-delete-complete", "--stack-name", "kv-artifacts")
        print("kv-app and kv-artifacts deleted; kv-network kept")
        return

    ver = args.version or version()
    artifact = build(ver)
    if args.build_only:
        return

    started = time.time()
    if not args.skip_network:
        deploy_stack("kv-network", "infra/network.yaml")
    deploy_stack("kv-artifacts", "infra/artifacts.yaml")
    bucket = outputs("kv-artifacts")["BucketName"]
    run("aws", "s3", "cp", str(artifact), f"s3://{bucket}/releases/{artifact.name}")

    ami = aws("ec2", "describe-images", "--owners", "amazon", "--filters", f"Name=name,Values={AMI_NAME}",
              "--query", "sort_by(Images,&CreationDate)[-1].ImageId")
    deploy_stack("kv-app", "infra/app.yaml", {
        "AppVersion": ver,
        "ImageId": ami,
        "AllowedCidr": args.allowed_cidr or my_cidr(),
    })
    url = outputs("kv-app")["CoordinatorUrl"]
    wait_healthy(url, shards=2)
    print(f"\nDeployed {ver} in {time.time() - started:.0f}s\nCoordinator: {url}\nSwagger UI:  {url}/docs")


if __name__ == "__main__":
    main()

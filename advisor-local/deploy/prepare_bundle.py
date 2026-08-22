"""Build the deployment bundle WITHOUT Docker.

pip-installs the runtime dependencies and copies the agent source into
deploy/build/bundle, which the CDK stack uploads as a managed-runtime
code asset (AgentCoreRuntime.PYTHON_3_12).

    cd deploy
    python prepare_bundle.py
    cdk deploy -c alert_email=you@example.com

Re-run this whenever advisor/ or requirements-container.txt changes.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = HERE.parent
BUNDLE = HERE / "build" / "bundle"

SOURCE = ["agentcore_main.py", "advisor"]


def main() -> None:
    if BUNDLE.exists():
        shutil.rmtree(BUNDLE)
    BUNDLE.mkdir(parents=True)

    print("[bundle] installing dependencies (this takes a minute)...")
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "--quiet", "--upgrade",
         "-r", str(APP / "requirements-container.txt"),
         "--target", str(BUNDLE),
         # AgentCore managed runtime is linux/arm64
         "--platform", "manylinux2014_aarch64",
         "--implementation", "cp", "--python-version", "3.12",
         "--only-binary=:all:", "--no-compile"],
        check=True,
    )

    for item in SOURCE:
        src = APP / item
        dst = BUNDLE / item
        if src.is_dir():
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns(
                "__pycache__", "*.pyc"))
        else:
            shutil.copy2(src, dst)
        print(f"[bundle] added {item}")

    # strip caches that bloat the upload
    for junk in list(BUNDLE.rglob("__pycache__")) + list(BUNDLE.rglob("*.dist-info")):
        shutil.rmtree(junk, ignore_errors=True)

    size_mb = sum(f.stat().st_size for f in BUNDLE.rglob("*") if f.is_file()) / 1e6
    print(f"[bundle] ready: {BUNDLE}  ({size_mb:.1f} MB)")
    print("[bundle] next: cdk deploy -c alert_email=you@example.com")


if __name__ == "__main__":
    main()

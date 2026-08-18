"""Invoke the deployed AgentCore agent (or local server) — Phases 0-3.

Usage:
    # Phase 0 — text review
    python scripts/smoke_test.py "How should I expose an internal API to a partner?"

    # Phase 1 — architecture diagram image
    python scripts/smoke_test.py --image diagram.png "review this design"

    # Phase 2 — GitHub repo
    python scripts/smoke_test.py --repo https://github.com/org/payments-service

    # Phase 3 — generate compliant starter IaC / record in WA Tool
    python scripts/smoke_test.py --generate --lang cdk-python "static website for PDFs"
    python scripts/smoke_test.py --repo https://github.com/org/x --workload payments-service

    # Add --local to hit http://localhost:8080 instead of the deployed agent.
"""
from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import subprocess
import sys
import urllib.request

DEFAULT_PROMPT = (
    "I'm planning a public web app: ALB -> EC2 in a public subnet -> RDS "
    "Postgres, also in the public subnet so I can query it from home. "
    "Static assets in a public S3 bucket. Review this please."
)


def build_payload(args) -> dict:
    payload: dict = {"prompt": args.prompt or DEFAULT_PROMPT}
    if args.image:
        media_type = mimetypes.guess_type(args.image)[0] or "image/png"
        with open(args.image, "rb") as f:
            payload["image_base64"] = base64.b64encode(f.read()).decode()
        payload["image_media_type"] = media_type
    if args.repo:
        payload["repo_url"] = args.repo
    if args.generate:
        payload["generate_code"] = True
        payload["iac_language"] = args.lang
    if args.workload:
        payload["workload_name"] = args.workload
    return payload


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("prompt", nargs="?", default="")
    ap.add_argument("--image", help="path to an architecture diagram (png/jpg)")
    ap.add_argument("--repo", help="GitHub repository URL")
    ap.add_argument("--generate", action="store_true", help="generate starter IaC")
    ap.add_argument("--lang", default="cdk-python", choices=["cdk-python", "terraform"])
    ap.add_argument("--workload", help="WA Tool workload name for write-back")
    ap.add_argument("--local", action="store_true", help="hit localhost:8080")
    args = ap.parse_args()

    payload = build_payload(args)
    if args.local:
        req = urllib.request.Request(
            "http://localhost:8080/invocations",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=900) as resp:
            print(resp.read().decode())
    else:
        subprocess.run(["agentcore", "invoke", json.dumps(payload)], check=True)


if __name__ == "__main__":
    main()

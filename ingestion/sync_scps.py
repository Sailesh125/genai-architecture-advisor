"""Sync SCPs from AWS Organizations into the corpus bucket.

For each SCP: fetch the policy JSON, ask a fast Bedrock model for a
plain-English rendering (raw SCP JSON embeds poorly; the English version
dramatically improves retrieval), and upload BOTH as one markdown doc with a
.metadata.json sidecar carrying doc_type=scp.

Run from the management account or a delegated administrator with
organizations:ListPolicies / DescribePolicy / ListTargetsForPolicy (read-only).

In production, run this on an EventBridge schedule in a Lambda; this script is
the hackathon version of the same logic.

Usage: python ingestion/sync_scps.py
"""
from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402

orgs = boto3.client("organizations", region_name="us-east-1")
s3 = boto3.client("s3", region_name=config.AWS_REGION)
brt = boto3.client("bedrock-runtime", region_name=config.AWS_REGION)

RENDER_PROMPT = """Explain this AWS Service Control Policy in plain English for
application developers. For each statement: what is denied/allowed, on which
services/actions/resources, under which conditions, and what a developer should
do instead if blocked. Be precise; do not soften or omit conditions.

SCP JSON:
"""


def render_english(policy_json: str) -> str:
    resp = brt.converse(
        modelId=config.FAST_MODEL_ID,
        messages=[{"role": "user", "content": [{"text": RENDER_PROMPT + policy_json}]}],
        inferenceConfig={"maxTokens": 1500, "temperature": 0},
    )
    return resp["output"]["message"]["content"][0]["text"]


def main() -> None:
    if not config.CORPUS_BUCKET:
        sys.exit("Set CORPUS_BUCKET first.")
    today = datetime.date.today().isoformat()
    count = 0

    paginator = orgs.get_paginator("list_policies")
    for page in paginator.paginate(Filter="SERVICE_CONTROL_POLICY"):
        for summary in page["Policies"]:
            pid, name = summary["Id"], summary["Name"]
            detail = orgs.describe_policy(PolicyId=pid)["Policy"]
            content = detail["Content"]

            try:
                targets = [
                    t["Name"]
                    for t in orgs.list_targets_for_policy(PolicyId=pid)["Targets"]
                ]
            except Exception:  # noqa: BLE001 — targets are nice-to-have
                targets = []

            english = render_english(content)
            body = (
                f"# SCP: {name}\n\n"
                f"Policy ID: {pid}\n"
                f"Attached to: {', '.join(targets) or 'not listed'}\n\n"
                f"## What this policy means (plain English)\n\n{english}\n\n"
                f"## Raw policy JSON\n\n```json\n{content}\n```\n"
            )
            key = f"scp/{pid}.md"
            metadata = {
                "metadataAttributes": {
                    "doc_type": "scp",
                    "source_name": f"SCP {name} ({pid})",
                    "version": today,
                    "effective_date": today,
                    "owner": "CPE",
                }
            }
            s3.put_object(Bucket=config.CORPUS_BUCKET, Key=key, Body=body.encode())
            s3.put_object(
                Bucket=config.CORPUS_BUCKET,
                Key=key + ".metadata.json",
                Body=json.dumps(metadata).encode(),
            )
            count += 1
            print(f"synced {name} ({pid})")

    print(f"\n{count} SCPs written to s3://{config.CORPUS_BUCKET}/scp/")
    print("Now run: python ingestion/run_ingestion.py")


if __name__ == "__main__":
    main()

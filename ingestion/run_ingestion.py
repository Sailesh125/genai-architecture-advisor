"""Start a Bedrock Knowledge Base ingestion job and wait for it to finish.

Usage: python ingestion/run_ingestion.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402


def main() -> None:
    if not (config.KB_ID and config.KB_DATA_SOURCE_ID):
        sys.exit("Set KB_ID and KB_DATA_SOURCE_ID first.")
    agent = boto3.client("bedrock-agent", region_name=config.AWS_REGION)
    job = agent.start_ingestion_job(
        knowledgeBaseId=config.KB_ID, dataSourceId=config.KB_DATA_SOURCE_ID
    )["ingestionJob"]
    job_id = job["ingestionJobId"]
    print(f"ingestion job {job_id} started...")

    while True:
        time.sleep(10)
        job = agent.get_ingestion_job(
            knowledgeBaseId=config.KB_ID,
            dataSourceId=config.KB_DATA_SOURCE_ID,
            ingestionJobId=job_id,
        )["ingestionJob"]
        status = job["status"]
        stats = job.get("statistics", {})
        print(f"  {status} — indexed: {stats.get('numberOfDocumentsScanned', '?')} scanned, "
              f"{stats.get('numberOfNewDocumentsIndexed', '?')} new, "
              f"{stats.get('numberOfDocumentsFailed', '?')} failed")
        if status in ("COMPLETE", "FAILED", "STOPPED"):
            break

    if status != "COMPLETE":
        sys.exit(f"Ingestion ended with status {status}: {job.get('failureReasons')}")
    print("done — corpus is queryable.")


if __name__ == "__main__":
    main()

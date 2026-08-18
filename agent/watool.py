"""Phase 3 — AWS Well-Architected Tool write-back.

Records a GenAI review against a WA Tool workload so automated reviews and
human reviews live in one place:

1. Find the workload by name (or create it if missing).
2. Write a short review summary into the workload notes.
3. Create a milestone named "GenAI review <date>" freezing this review state.

The execution role needs: wellarchitected:ListWorkloads, GetWorkload,
CreateWorkload, UpdateWorkload, CreateMilestone. Keep it scoped to a
CPE-owned tag/prefix in production.
"""
from __future__ import annotations

import datetime
import sys
from pathlib import Path

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402

NOTES_LIMIT = 2000  # WA Tool notes cap is 2084 chars


def _severity_counts(findings: list[dict]) -> str:
    counts: dict[str, int] = {}
    for f in findings or []:
        sev = (f.get("severity") or "info").lower()
        counts[sev] = counts.get(sev, 0) + 1
    order = ["critical", "high", "medium", "low", "info"]
    return ", ".join(f"{s}: {counts[s]}" for s in order if s in counts) or "none"


def write_back(workload_name: str, findings: list[dict], report_summary: str = "") -> dict:
    """Upsert the workload, update notes, create a milestone. Returns a status dict."""
    wa = boto3.client("wellarchitected", region_name=config.AWS_REGION)
    today = datetime.date.today().isoformat()

    try:
        # 1. find or create the workload
        workload_id = None
        pages = wa.get_paginator("list_workloads").paginate(WorkloadNamePrefix=workload_name)
        for page in pages:
            for w in page.get("WorkloadSummaries", []):
                if w["WorkloadName"] == workload_name:
                    workload_id = w["WorkloadId"]
                    break
        if not workload_id:
            resp = wa.create_workload(
                WorkloadName=workload_name,
                Description=f"Created by CPE GenAI Architecture Advisor on {today}",
                Environment="PREPRODUCTION",
                ReviewOwner="CPE GenAI Advisor",
                Lenses=["wellarchitected"],
                AwsRegions=[config.AWS_REGION],
            )
            workload_id = resp["WorkloadId"]
            created = True
        else:
            created = False

        # 2. notes: severity rollup + summary (truncated to the API limit)
        notes = (
            f"[GenAI review {today}] findings — {_severity_counts(findings)}. "
            + (report_summary or "")
        )[:NOTES_LIMIT]
        wa.update_workload(WorkloadId=workload_id, Notes=notes)

        # 3. milestone freezes the current review state
        ms = wa.create_milestone(
            WorkloadId=workload_id, MilestoneName=f"GenAI review {today}"
        )
        return {
            "ok": True,
            "workload_id": workload_id,
            "workload_created": created,
            "milestone_number": ms.get("MilestoneNumber"),
            "message": f"Recorded in WA Tool workload '{workload_name}' "
            f"(milestone #{ms.get('MilestoneNumber')}).",
        }
    except Exception as e:  # noqa: BLE001 — write-back must never fail the review
        return {"ok": False, "message": f"WA Tool write-back failed: {e}"}

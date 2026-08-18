"""AgentCore Runtime entrypoint — Phases 0-3.

Local dev:   python agent/main.py   → serves POST /invocations on :8080
Deploy:      agentcore configure --entrypoint agent/main.py --name cpe-advisor
             agentcore launch
Invoke:      agentcore invoke '{"prompt": "..."}'

Payload schema (all optional except prompt):
{
  "prompt":           "review this design ...",
  "image_base64":     "<base64 PNG/JPEG of an architecture diagram>",   # Phase 1
  "image_media_type": "image/png",
  "repo_url":         "https://github.com/org/repo",                    # Phase 2
  "generate_code":    true,                                             # Phase 3
  "iac_language":     "cdk-python" | "terraform",
  "workload_name":    "payments-service",   # WA Tool write-back        # Phase 3
  "user_id":          "sailesh@example.com" # for delegated GitHub auth
}
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bedrock_agentcore.runtime import BedrockAgentCoreApp  # noqa: E402

from agent.graph import run  # noqa: E402

app = BedrockAgentCoreApp()


@app.entrypoint
def invoke(payload: dict, context=None) -> dict:
    payload = payload or {}
    prompt = (payload.get("prompt") or "").strip()
    if not prompt and not payload.get("image_base64") and not payload.get("repo_url"):
        return {
            "report": "Provide a `prompt` (and optionally `image_base64` for a "
            "diagram, `repo_url` for a GitHub repo, `generate_code` for starter "
            "IaC, `workload_name` for WA Tool write-back).",
            "category": "error",
        }

    result = run(
        prompt or "Review this input against our standards.",
        image_b64=payload.get("image_base64", ""),
        image_media_type=payload.get("image_media_type", "image/png"),
        repo_url=payload.get("repo_url", ""),
        generate=bool(payload.get("generate_code")),
        iac_language=payload.get("iac_language", "cdk-python"),
        workload_name=payload.get("workload_name", ""),
        user_id=payload.get("user_id", ""),
    )

    gen = result.get("generated") or {}
    return {
        "report": result.get("report", ""),
        "category": result.get("category", "unknown"),
        "num_findings": len(result.get("findings", []) or []),
        "scanner_findings": len(result.get("scanner_findings", []) or []),
        "generated_file": gen.get("filename", ""),
        "code_validated": gen.get("validated"),
        "wa_writeback": (result.get("writeback") or {}).get("message", ""),
        "sources_used": sorted(
            {
                c["source"]
                for c in (result.get("org_chunks", []) or [])
                + (result.get("wa_chunks", []) or [])
            }
        ),
    }


if __name__ == "__main__":
    app.run()

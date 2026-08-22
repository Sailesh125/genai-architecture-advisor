"""AgentCore Runtime entrypoint.

Payload — three input kinds (exactly one, plus optional prompt context):
  {"prompt": "I want a 3-tier architecture for an internal HR app"}
  {"prompt": "review this", "image_base64": "<b64 png/jpg>"}
  {"prompt": "review this", "image_s3_uri": "s3://bucket/diagram.png"}
  {"prompt": "check and fix", "repo_url": "https://github.com/org/service"}

Output: design + diagram + CDK published to GitHub —
  repo_url given  → change PR on that repo
  no repo         → new private repo advisor-<slug> under GITHUB_OWNER
Every response includes a tokenomics block (calls, tokens, est. cost).
"""
from __future__ import annotations

import asyncio

from bedrock_agentcore.runtime import BedrockAgentCoreApp

from advisor import graph as g
from advisor import observability as obs
from advisor import tokenomics
from advisor.cache import CACHE, run_key
from advisor.mcp_client import Toolbox

app = BedrockAgentCoreApp()
_lock = asyncio.Lock()


async def _run(payload: dict, session_id: str = "") -> dict:
    obs.new_ids(session_id=session_id)
    prompt = (payload.get("prompt") or "").strip()
    kind = ("repo" if payload.get("repo_url") else
            "diagram" if (payload.get("image_base64") or payload.get("image_s3_uri"))
            else "text")
    obs.log("run.start", input_kind=kind, has_prompt=bool(prompt),
            dry_run=bool(payload.get("dry_run")))

    cache_key = run_key(prompt + payload.get("repo_url", "")
                        + payload.get("image_s3_uri", ""))
    if not payload.get("dry_run") and not payload.get("image_base64"):
        cached = CACHE.get(cache_key)
        if cached:
            cached["cached"] = True
            obs.metric("RunCacheHits", 1, "Count", input_kind=kind)
            obs.log("run.cache_hit", input_kind=kind)
            return cached

    async with _lock:
        if g.TB is None:
            with obs.span("mcp.toolbox_load"):
                g.TB = await Toolbox().load()

    state = {
        "request": prompt,
        "image_b64": payload.get("image_base64", ""),
        "image_s3_uri": payload.get("image_s3_uri", ""),
        "repo_url": payload.get("repo_url", ""),
        "iac_language": payload.get("iac_language", "cdk-python"),
        "dry_run": bool(payload.get("dry_run")),
    }
    try:
        with obs.span("run", input_kind=kind):
            result = await g.build_graph().ainvoke(state)
    except tokenomics.BudgetExceeded as e:
        obs.record_run(kind, 0, "", tokenomics.METER.summary(),
                       outcome="budget_exceeded")
        return {"error": str(e), "tokenomics": tokenomics.METER.summary(),
                **obs.ids()}
    except Exception as e:  # noqa: BLE001 — never lose the telemetry on failure
        obs.record_run(kind, 0, "", tokenomics.METER.summary(),
                       outcome="error")
        obs.log("run.failed", level="ERROR", error_type=type(e).__name__,
                error=str(e)[:500])
        return {"error": f"{type(e).__name__}: {e}"[:500],
                "tokenomics": tokenomics.METER.summary(), **obs.ids()}

    out = {
        "input_kind": (result.get("analysis") or {}).get("input_kind", "text"),
        "design": result.get("design", {}),
        "pr_url": result.get("pr_url", ""),
        "violations": result.get("violations", []),
        "tokenomics": tokenomics.METER.summary(),
        "cached": False,
        **obs.ids(),
    }
    obs.record_run(out["input_kind"], len(out["violations"]),
                   out["pr_url"], out["tokenomics"])
    if not payload.get("dry_run") and out["pr_url"] and out["pr_url"] != "(dry run)":
        CACHE.put(cache_key, out)
    return out


@app.entrypoint
def invoke(payload: dict, context=None) -> dict:
    payload = payload or {}
    if not any(payload.get(k) for k in
               ("prompt", "image_base64", "image_s3_uri", "repo_url")):
        return {"error": "provide 'prompt' (text), and optionally "
                         "'image_base64'/'image_s3_uri' (diagram) or "
                         "'repo_url' (existing repo)"}
    # AgentCore passes the session id on the context; it also arrives as the
    # X-Amzn-Bedrock-AgentCore-Runtime-Session-Id header.
    session_id = getattr(context, "session_id", "") or payload.get("session_id", "")
    return asyncio.run(_run(payload, session_id=session_id))


@app.ping
def ping() -> str:
    """Health check used by AgentCore Runtime."""
    return "Healthy"


if __name__ == "__main__":
    app.run()

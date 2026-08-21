"""AgentCore Runtime entrypoint (deployed mode).

Deployed by the CDK stack in deploy/. Payload:
    {"prompt": "design request", "dry_run": false}
Returns the pipeline result (design, pr_url, violations) as JSON.

Cost control: whole-run response cache — an identical request on the same
UTC day returns the cached result without a single model call.
"""
from __future__ import annotations

import asyncio

from bedrock_agentcore.runtime import BedrockAgentCoreApp

from advisor import graph as g
from advisor.cache import CACHE, run_key
from advisor.mcp_client import Toolbox

app = BedrockAgentCoreApp()
_loop_lock = asyncio.Lock()


async def _run(prompt: str, dry_run: bool) -> dict:
    key = run_key(prompt)
    if not dry_run:
        cached = CACHE.get(key)
        if cached:
            cached["cached"] = True
            return cached

    async with _loop_lock:  # toolbox is process-global; load once
        if g.TB is None:
            g.TB = await Toolbox().load()

    result = await g.build_graph().ainvoke({"request": prompt, "dry_run": dry_run})
    out = {
        "design": result.get("design", {}),
        "pr_url": result.get("pr_url", ""),
        "violations": result.get("violations", []),
        "cached": False,
    }
    if not dry_run and out["pr_url"]:
        CACHE.put(key, out)
    return out


@app.entrypoint
def invoke(payload: dict, context=None) -> dict:
    payload = payload or {}
    prompt = (payload.get("prompt") or "").strip()
    if not prompt:
        return {"error": "provide a 'prompt'"}
    return asyncio.run(_run(prompt, bool(payload.get("dry_run"))))


if __name__ == "__main__":
    app.run()

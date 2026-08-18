"""Phase 1 — Diagram Analyst.

Reads an architecture diagram image with Claude's multimodal vision on
Bedrock (Converse API) and produces the same normalized architecture
manifest as the text and repo paths.
"""
from __future__ import annotations

import base64
import sys
from pathlib import Path

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
from agent import prompts  # noqa: E402

_FORMATS = {
    "image/png": "png",
    "image/jpeg": "jpeg",
    "image/jpg": "jpeg",
    "image/gif": "gif",
    "image/webp": "webp",
}


def diagram_to_manifest(image_b64: str, media_type: str, user_text: str = "") -> dict:
    """Return the architecture manifest extracted from a diagram image."""
    fmt = _FORMATS.get((media_type or "image/png").lower(), "png")
    image_bytes = base64.b64decode(image_b64)

    brt = boto3.client("bedrock-runtime", region_name=config.AWS_REGION)
    user_content = [
        {"image": {"format": fmt, "source": {"bytes": image_bytes}}},
        {
            "text": (
                "Extract the architecture manifest from this diagram."
                + (f"\nUser context: {user_text}" if user_text else "")
            )
        },
    ]
    kwargs = dict(
        modelId=config.EVAL_MODEL_ID,  # vision needs the Sonnet-class model
        system=[{"text": prompts.DIAGRAM_MANIFEST_PROMPT}],
        messages=[{"role": "user", "content": user_content}],
        inferenceConfig={"maxTokens": 3000, "temperature": 0},
    )
    gr = config.guardrail_config()
    if gr:
        kwargs["guardrailConfig"] = gr
    resp = brt.converse(**kwargs)
    raw = resp["output"]["message"]["content"][0]["text"]

    from agent.util import json_from

    manifest = json_from(raw, {"components": [], "confidence": "low"})
    manifest.setdefault("source", {})
    manifest["source"] = {"type": "image", "confidence": manifest.get("confidence", "low")}
    return manifest

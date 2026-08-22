"""Input kind 2 — architecture diagram image → structured analysis.

Accepts base64 in the payload OR an s3://bucket/key URI (the execution role
needs s3:GetObject on your diagrams bucket for the S3 path). Uses the big
model's vision. Works on both providers (Anthropic API and Bedrock Converse).
"""
from __future__ import annotations

import base64
import json

from advisor import config, prompts, tokenomics
from advisor.model import make_llm, text_of

_MEDIA = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
          "gif": "image/gif", "webp": "image/webp"}


def _image_bytes(image_b64: str, image_s3_uri: str) -> tuple[bytes, str]:
    if image_b64:
        media = "image/png"
        return base64.b64decode(image_b64), media
    if image_s3_uri and image_s3_uri.startswith("s3://"):
        import boto3

        bucket, _, key = image_s3_uri[5:].partition("/")
        obj = boto3.client("s3", region_name=config.AWS_REGION).get_object(
            Bucket=bucket, Key=key
        )
        ext = key.rsplit(".", 1)[-1].lower()
        return obj["Body"].read(), _MEDIA.get(ext, "image/png")
    raise ValueError("no diagram provided (need image_base64 or image_s3_uri)")


def analyze_diagram(image_b64: str, image_s3_uri: str, user_text: str) -> dict:
    data, media_type = _image_bytes(image_b64, image_s3_uri)
    b64 = base64.b64encode(data).decode()

    from langchain_core.messages import HumanMessage, SystemMessage

    # LangChain's standard image content block works for both ChatAnthropic
    # and ChatBedrockConverse.
    human = HumanMessage(content=[
        {"type": "image_url",
         "image_url": {"url": f"data:{media_type};base64,{b64}"}},
        {"type": "text",
         "text": "Extract the architecture from this diagram."
                 + (f"\nUser context: {user_text}" if user_text else "")},
    ])
    tokenomics.METER.precheck()
    resp = make_llm(max_tokens=3000).invoke(
        [SystemMessage(content=prompts.DIAGRAM_MANIFEST_PROMPT), human]
    )
    tokenomics.METER.charge(resp, fast=False)

    from advisor.graph import _json_from  # shared parser (lazy: avoid cycle)

    analysis = _json_from(text_of(resp), {"components": [], "confidence": "low"})
    analysis["input_kind"] = "diagram"
    return analysis

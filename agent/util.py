"""Shared helpers used by multiple agent modules."""
from __future__ import annotations

import json


def text_of(resp) -> str:
    """Extract text from a ChatBedrockConverse response (string or block list)."""
    c = resp.content
    if isinstance(c, str):
        return c
    return "".join(b.get("text", "") for b in c if isinstance(b, dict))


def json_from(raw: str, fallback):
    """Parse JSON out of a model response, tolerating code fences and preambles."""
    s = raw.strip()
    if s.startswith("```"):
        s = s.split("```")[1]
        s = s[4:] if s.startswith("json") else s
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        start = min((i for i in (s.find("{"), s.find("[")) if i >= 0), default=-1)
        if start >= 0:
            try:
                return json.loads(s[start:])
            except json.JSONDecodeError:
                pass
        return fallback


def code_from(raw: str) -> str:
    """Extract the body of the first fenced code block; fall back to raw text."""
    s = raw.strip()
    if "```" not in s:
        return s
    block = s.split("```", 2)[1]
    # drop a language tag on the first line (python / hcl / terraform ...)
    first_nl = block.find("\n")
    if first_nl > -1 and len(block[:first_nl].split()) <= 1:
        block = block[first_nl + 1 :]
    return block.strip()

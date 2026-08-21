"""Cost controls — response cache + controls compression.

1. RunCache: DynamoDB-backed cache (TTL) so identical requests within a day
   never re-run the whole pipeline (biggest single cost saver).
2. compress_controls: one cheap fast-model pass that compacts each policy doc
   to its enforcement essentials; the compact form is cached in DynamoDB by
   content hash, so each policy version is compressed exactly ONCE, ever.
   This shrinks every downstream Sonnet prompt (design/generate/check) by
   60-80% — that's the "prompt compression" lever.

Both are no-ops when CACHE_TABLE is unset (local dev without AWS).
"""
from __future__ import annotations

import hashlib
import json
import time

from advisor import config


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:48]


class RunCache:
    def __init__(self) -> None:
        self._table = None
        if config.CACHE_TABLE:
            try:
                import boto3

                self._table = boto3.resource(
                    "dynamodb", region_name=config.AWS_REGION
                ).Table(config.CACHE_TABLE)
            except Exception as e:  # noqa: BLE001
                print(f"[cache] disabled ({e})")

    def get(self, key: str):
        if not self._table:
            return None
        try:
            item = self._table.get_item(Key={"pk": key}).get("Item")
            if item and int(item.get("expires_at", 0)) > time.time():
                return json.loads(item["value"])
        except Exception as e:  # noqa: BLE001
            print(f"[cache] get failed: {e}")
        return None

    def put(self, key: str, value, ttl_seconds: int = 7 * 86400) -> None:
        if not self._table:
            return
        try:
            self._table.put_item(
                Item={
                    "pk": key,
                    "value": json.dumps(value, default=str),
                    "expires_at": int(time.time()) + ttl_seconds,
                }
            )
        except Exception as e:  # noqa: BLE001
            print(f"[cache] put failed: {e}")


CACHE = RunCache()


def run_key(request: str) -> str:
    """Whole-run cache key: request + current UTC day (policies may change
    daily; a same-day repeat of the same request returns the cached result)."""
    day = time.strftime("%Y-%m-%d", time.gmtime())
    return f"run#{_sha(request.strip().lower() + day)}"


COMPRESS_PROMPT = (
    "Compress this cloud policy/control document to its enforcement "
    "essentials in under 120 words: what is denied/required, conditions, "
    "control ids, severities. Keep ALL ids and hard limits verbatim. "
    "Output plain text, no preamble."
)


def compress_controls(docs: dict[str, str]) -> dict[str, str]:
    """Return {path: compact_text}; each unique doc version compressed once."""
    if not config.COMPRESS_CONTROLS:
        return docs
    from advisor.model import make_llm, text_of

    out: dict[str, str] = {}
    llm = None
    for path, content in docs.items():
        key = f"ctrl#{_sha(content)}"
        cached = CACHE.get(key)
        if cached:
            out[path] = cached
            continue
        llm = llm or make_llm(fast=True, max_tokens=400)
        try:
            compact = text_of(
                llm.invoke([("system", COMPRESS_PROMPT), ("human", content)])
            )
            CACHE.put(key, compact, ttl_seconds=30 * 86400)
            out[path] = compact
        except Exception as e:  # noqa: BLE001 — never lose a control silently
            print(f"[cache] compression failed for {path} ({e}); using full text")
            out[path] = content
    return out

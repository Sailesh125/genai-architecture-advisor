"""Bedrock Knowledge Base retrieval helpers.

Every retrieval is metadata-filtered so a Well-Architected query never pulls
chunks from an HR PDF and vice versa. Metadata is attached at ingestion time
via .metadata.json sidecar files (see ingestion/upload_corpus.py).
"""
from __future__ import annotations

import boto3

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402

_agent_rt = boto3.client("bedrock-agent-runtime", region_name=config.AWS_REGION)

# doc_type values used across the corpus (keep in sync with ingestion/)
DOC_TYPES_ORG_POLICY = ["scp", "security_policy", "org_standard"]
DOC_TYPES_WA = ["wa_lens_custom", "wa_lens_official"]


def _retrieve(query: str, doc_types: list[str], k: int | None = None) -> list[dict]:
    """Retrieve chunks from the KB restricted to the given doc_type values."""
    if not config.KB_ID:
        return []
    if len(doc_types) == 1:
        flt = {"equals": {"key": "doc_type", "value": doc_types[0]}}
    else:
        flt = {"orAll": [{"equals": {"key": "doc_type", "value": d}} for d in doc_types]}

    resp = _agent_rt.retrieve(
        knowledgeBaseId=config.KB_ID,
        retrievalQuery={"text": query[:1000]},
        retrievalConfiguration={
            "vectorSearchConfiguration": {
                "numberOfResults": k or config.NUM_CHUNKS_PER_QUERY,
                "filter": flt,
            }
        },
    )
    out = []
    for r in resp.get("retrievalResults", []):
        meta = r.get("metadata", {})
        out.append(
            {
                "text": r.get("content", {}).get("text", ""),
                "score": r.get("score"),
                "source": meta.get("source_name")
                or r.get("location", {}).get("s3Location", {}).get("uri", "unknown"),
                "doc_type": meta.get("doc_type", "unknown"),
                "version": meta.get("version", ""),
                "effective_date": meta.get("effective_date", ""),
            }
        )
    return out


def retrieve_org_policies(query: str) -> list[dict]:
    return _retrieve(query, DOC_TYPES_ORG_POLICY)


def retrieve_wa_lenses(query: str) -> list[dict]:
    return _retrieve(query, DOC_TYPES_WA)


def format_excerpts(chunks: list[dict], header: str) -> str:
    """Render retrieved chunks into a prompt block with inline source tags."""
    if not chunks:
        return f"## {header}\n(no relevant documents retrieved)\n"
    lines = [f"## {header}"]
    for i, c in enumerate(chunks, 1):
        tag = c["source"]
        if c.get("version"):
            tag += f" v{c['version']}"
        lines.append(f"[{i}] (source: {tag}, type: {c['doc_type']})\n{c['text']}\n")
    return "\n".join(lines)


def corpus_freshness(chunks: list[dict]) -> str:
    """Best-effort 'policies as of' stamp from retrieved metadata."""
    dates = sorted({c["effective_date"] for c in chunks if c.get("effective_date")})
    return dates[-1] if dates else "unknown"

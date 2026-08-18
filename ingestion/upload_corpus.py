"""Upload local corpus documents (with metadata sidecars) to the corpus bucket.

Convention: every document file (e.g. `encryption-standard.md`) is accompanied
by `<name>.metadata.json` in Bedrock KB sidecar format:

    {"metadataAttributes": {"doc_type": "security_policy", "source_name": "...",
                            "version": "3.2", "effective_date": "2026-05-01",
                            "owner": "CPE"}}

doc_type must be one of: scp | security_policy | org_standard |
wa_lens_custom | wa_lens_official | golden_pattern
(the agent's retrieval filters depend on these — see agent/kb.py).

Usage: python ingestion/upload_corpus.py corpus_samples/ [more_dirs...]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402

VALID_DOC_TYPES = {
    "scp",
    "security_policy",
    "org_standard",
    "wa_lens_custom",
    "wa_lens_official",
    "golden_pattern",
}

s3 = boto3.client("s3", region_name=config.AWS_REGION)


def upload_dir(directory: Path) -> int:
    count = 0
    for doc in sorted(directory.rglob("*")):
        if not doc.is_file() or doc.name.endswith(".metadata.json"):
            continue
        sidecar = doc.with_name(doc.name + ".metadata.json")
        if not sidecar.exists():
            print(f"SKIP {doc.name}: missing {sidecar.name}")
            continue
        meta = json.loads(sidecar.read_text())
        doc_type = meta.get("metadataAttributes", {}).get("doc_type")
        if doc_type not in VALID_DOC_TYPES:
            print(f"SKIP {doc.name}: doc_type '{doc_type}' not in {sorted(VALID_DOC_TYPES)}")
            continue
        key = f"{doc_type}/{doc.name}"
        s3.upload_file(str(doc), config.CORPUS_BUCKET, key)
        s3.upload_file(str(sidecar), config.CORPUS_BUCKET, key + ".metadata.json")
        print(f"uploaded {key}")
        count += 1
    return count


def main() -> None:
    if not config.CORPUS_BUCKET:
        sys.exit("Set CORPUS_BUCKET first.")
    dirs = [Path(a) for a in sys.argv[1:]] or [Path("corpus_samples")]
    total = sum(upload_dir(d) for d in dirs if d.exists())
    print(f"\n{total} documents uploaded to s3://{config.CORPUS_BUCKET}/")
    print("Now run: python ingestion/run_ingestion.py")


if __name__ == "__main__":
    main()

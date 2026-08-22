"""Input kind 3 — existing GitHub repository → structured analysis.

Reads the repo entirely through the GitHub MCP server (no cloning, no
sandbox): root listing, key IaC/app files (tokenomics-capped), any existing
docs/architecture.md — then one big-model pass produces the analysis the
design node consumes. The same repo later receives the change PR.
"""
from __future__ import annotations

import json
import re

from advisor import config, prompts, tokenomics
from advisor.mcp_client import Toolbox, gh_read_dir, gh_read_file
from advisor.model import cacheable_system, chat

MAX_FILES = 18
_KEY_PATTERNS = [
    r"\.tf$", r"template.*\.(ya?ml|json)$", r"cdk\.json$", r".*stack.*\.(py|ts)$",
    r"serverless\.ya?ml$", r"^Dockerfile$", r"docker-compose.*", r"^app\.(py|ts)$",
    r"^main\.(py|ts)$", r"^README\.md$", r"requirements\.txt$", r"package\.json$",
    r"^docs/architecture\.md$",
]


def _repo_name(repo_url: str) -> tuple[str, str]:
    m = re.search(r"github\.com[/:]([^/]+)/([^/.]+)", repo_url)
    if not m:
        raise ValueError(f"cannot parse GitHub repo from: {repo_url}")
    return m.group(1), m.group(2)


async def _walk(tb: Toolbox, owner: str, repo: str) -> list[str]:
    """Repo file paths, root + one level of promising dirs (cheap, capped)."""
    paths = await gh_read_dir(tb, repo, "", owner=owner)
    subdirs = [p.rstrip("/") for p in paths if p.endswith("/")][:8]
    for d in list(subdirs):
        if d.split("/")[-1] in (".git", "node_modules", ".venv", "dist", "build"):
            continue
        try:
            paths += await gh_read_dir(tb, repo, d, owner=owner)
        except Exception:  # noqa: BLE001
            pass
    return [p for p in paths if not p.endswith("/")][:400]


def _pick(paths: list[str]) -> list[str]:
    picked: list[str] = []
    for pat in _KEY_PATTERNS:
        rx = re.compile(pat, re.IGNORECASE)
        for p in paths:
            base = p.split("/")[-1]
            if (rx.search(p) or rx.search(base)) and p not in picked:
                picked.append(p)
            if len(picked) >= MAX_FILES:
                return picked
    return picked


async def analyze_repo(tb: Toolbox, repo_url: str, user_text: str) -> dict:
    owner, repo = _repo_name(repo_url)
    tree = await _walk(tb, owner, repo)
    excerpts: dict[str, str] = {}
    for path in _pick(tree):
        try:
            excerpts[path] = tokenomics.clip(
                await gh_read_file(tb, repo, path, owner=owner), "repo_file"
            )
        except Exception as e:  # noqa: BLE001
            excerpts[path] = f"<<unreadable: {e}>>"
    print(f"[repo] {owner}/{repo}: {len(tree)} files listed, "
          f"{len(excerpts)} excerpted")

    payload = json.dumps(
        {"file_tree": tree, "key_files": excerpts, "user_context": user_text},
        indent=1,
    )
    raw = chat(
        [cacheable_system(prompts.REPO_REVIEW_PROMPT), ("human", payload)]
    )
    from advisor.graph import _json_from

    analysis = _json_from(raw, {"components": [], "confidence": "low"})
    analysis["input_kind"] = "repo"
    analysis["repo_owner"], analysis["repo_name"] = owner, repo
    return analysis

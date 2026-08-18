"""Phase 2 — Repo Analyst.

Clones a GitHub repository inside the AgentCore Code Interpreter sandbox,
runs deterministic scanners (checkov, cfn-lint), collects the file tree and
key file excerpts, and asks the model to produce the standard architecture
manifest + a scanner summary.

GitHub auth, in order of preference:
1. AgentCore Identity outbound OAuth (provider named by GITHUB_PROVIDER_NAME)
   — the production path: a user-delegated token, never stored by us.
2. GITHUB_TOKEN env var (hackathon path — a PAT with repo:read).
3. No token — public repositories only.
"""
from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
from agent.sandbox import Sandbox, SandboxUnavailable  # noqa: E402

MAX_FILE_EXCERPTS = 25
EXCERPT_CHARS = 3000

# Files most likely to define the architecture, in priority order.
KEY_FILE_GLOBS = [
    "**/*.tf", "**/template*.y*ml", "**/template*.json", "**/cdk.json",
    "**/*stack*.py", "**/*stack*.ts", "**/serverless.y*ml",
    "**/Dockerfile", "**/docker-compose*.y*ml",
    "**/app.py", "**/main.py", "**/main.ts", "**/index.ts",
    "README*", "**/requirements.txt", "**/package.json",
]


# --------------------------------------------------------------- identity --
def get_github_token(user_id: str = "") -> str:
    """Return a GitHub access token, or '' for anonymous (public repos)."""
    provider = config.GITHUB_PROVIDER_NAME
    if provider:
        try:
            import asyncio

            from bedrock_agentcore.identity.auth import requires_access_token

            @requires_access_token(
                provider_name=provider,
                scopes=["repo"],
                auth_flow="USER_FEDERATION",
                force_authentication=False,
            )
            async def _fetch(*, access_token: str) -> str:
                return access_token

            return asyncio.run(_fetch())
        except Exception as e:  # noqa: BLE001 — fall through to env var
            print(f"[repo] AgentCore Identity token fetch failed ({e}); "
                  f"falling back to GITHUB_TOKEN env var")
    return os.environ.get("GITHUB_TOKEN", "")


# ---------------------------------------------------------------- scanner --
# This script runs INSIDE the Code Interpreter sandbox. It prints one JSON
# object between sentinel markers so we can parse it out of mixed output.
_SCAN_SCRIPT = r"""
import json, os, subprocess, sys

REPO_DIR = "/tmp/repo"
out = {"tree": [], "checkov": None, "cfn_lint": None, "errors": []}

def run(cmd, timeout=600):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)

# clone
r = run("rm -rf %s && git clone --depth 1 {CLONE_URL} %s 2>&1" % (REPO_DIR, REPO_DIR))
if not os.path.isdir(REPO_DIR):
    out["errors"].append("clone failed: " + (r.stdout or "")[-500:] + (r.stderr or "")[-500:])
    print("===RESULT==="); print(json.dumps(out)); print("===END===")
    sys.exit(0)

# file tree (skip .git, node_modules, virtualenvs)
for root, dirs, files in os.walk(REPO_DIR):
    dirs[:] = [d for d in dirs if d not in (".git", "node_modules", ".venv", "venv", "__pycache__", ".terraform")]
    for f in files:
        p = os.path.relpath(os.path.join(root, f), REPO_DIR)
        out["tree"].append(p)
        if len(out["tree"]) >= 800:
            out["errors"].append("tree truncated at 800 files")
            break
    else:
        continue
    break

# install + run scanners (pinned-ish, quiet)
run("pip install --quiet checkov cfn-lint 2>&1", timeout=420)
r = run(f"checkov -d {REPO_DIR} -o json --quiet --compact 2>/dev/null", timeout=600)
try:
    out["checkov"] = json.loads(r.stdout) if r.stdout.strip() else None
except Exception as e:
    out["errors"].append("checkov parse: %s" % e)
r = run(f"find {REPO_DIR} -name 'template*.yaml' -o -name 'template*.yml' -o -name 'template*.json' | head -20", timeout=60)
templates = [t for t in r.stdout.splitlines() if t.strip()]
if templates:
    r = run("cfn-lint -f json " + " ".join(templates) + " 2>/dev/null", timeout=300)
    try:
        out["cfn_lint"] = json.loads(r.stdout) if r.stdout.strip() else None
    except Exception as e:
        out["errors"].append("cfn-lint parse: %s" % e)

print("===RESULT===")
print(json.dumps(out))
print("===END===")
"""

_EXCERPT_SCRIPT = r"""
import json, os
REPO_DIR = "/tmp/repo"
paths = json.loads(open("/tmp/wanted.json").read())
out = {}
for p in paths:
    fp = os.path.join(REPO_DIR, p)
    try:
        with open(fp, "r", errors="replace") as f:
            out[p] = f.read({EXCERPT_CHARS})
    except Exception as e:
        out[p] = "<<unreadable: %s>>" % e
print("===RESULT===")
print(json.dumps(out))
print("===END===")
"""


def _between_sentinels(raw: str) -> dict:
    if "===RESULT===" in raw and "===END===" in raw:
        body = raw.split("===RESULT===", 1)[1].split("===END===", 1)[0].strip()
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            pass
    return {}


def _pick_key_files(tree: list[str]) -> list[str]:
    import fnmatch

    picked: list[str] = []
    for pattern in KEY_FILE_GLOBS:
        for p in tree:
            if fnmatch.fnmatch(p, pattern) and p not in picked:
                picked.append(p)
            if len(picked) >= MAX_FILE_EXCERPTS:
                return picked
    return picked


def _summarize_checkov(checkov) -> list[dict]:
    """Reduce raw checkov JSON to failed checks only."""
    findings = []
    reports = checkov if isinstance(checkov, list) else [checkov] if checkov else []
    for rep in reports:
        for f in (rep or {}).get("results", {}).get("failed_checks", [])[:80]:
            findings.append(
                {
                    "tool": "checkov",
                    "check_id": f.get("check_id"),
                    "summary": f.get("check_name"),
                    "file": f.get("file_path"),
                    "resource": f.get("resource"),
                    "severity_hint": f.get("severity") or "unknown",
                }
            )
    return findings


# ------------------------------------------------------------------ main ---
def analyze_repo(repo_url: str, user_text: str = "", user_id: str = "") -> dict:
    """Clone + scan the repo in the sandbox; return manifest + scanner findings.

    Returns {"manifest": {...}, "scanner_findings": [...], "error": str|None}
    """
    token = get_github_token(user_id)
    clone_url = repo_url
    if token and repo_url.startswith("https://github.com/"):
        clone_url = repo_url.replace(
            "https://github.com/", f"https://x-access-token:{token}@github.com/"
        )
    if not clone_url.endswith(".git"):
        clone_url += ".git"

    try:
        with Sandbox(session_timeout_seconds=1200) as sb:
            raw = sb.run_code(_SCAN_SCRIPT.replace("{CLONE_URL}", shlex.quote(clone_url)))
            scan = _between_sentinels(raw)
            if not scan:
                return {
                    "manifest": {"components": [], "confidence": "low"},
                    "scanner_findings": [],
                    "error": f"sandbox scan produced no result: {raw[-400:]}",
                }
            if scan.get("errors") and not scan.get("tree"):
                return {
                    "manifest": {"components": [], "confidence": "low"},
                    "scanner_findings": [],
                    "error": "; ".join(scan["errors"]),
                }

            wanted = _pick_key_files(scan.get("tree", []))
            sb.write_file("/tmp/wanted.json", json.dumps(wanted))
            raw = sb.run_code(
                _EXCERPT_SCRIPT.replace("{EXCERPT_CHARS}", str(EXCERPT_CHARS))
            )
            excerpts = _between_sentinels(raw)
    except SandboxUnavailable as e:
        return {
            "manifest": {"components": [], "confidence": "low"},
            "scanner_findings": [],
            "error": f"Code Interpreter unavailable: {e}. Repo analysis needs the "
            f"deployed AgentCore environment (or AWS credentials locally).",
        }

    scanner_findings = _summarize_checkov(scan.get("checkov"))
    for m in ((scan.get("cfn_lint") or [])[:40] if isinstance(scan.get("cfn_lint"), list) else []):
        scanner_findings.append(
            {
                "tool": "cfn-lint",
                "check_id": (m.get("Rule") or {}).get("Id"),
                "summary": m.get("Message"),
                "file": (m.get("Location") or {}).get("Path") or m.get("Filename"),
                "severity_hint": m.get("Level", "unknown"),
            }
        )

    # LLM pass: tree + excerpts + scanner facts -> manifest
    from langchain_aws import ChatBedrockConverse

    from agent import prompts
    from agent.util import json_from, text_of

    context = json.dumps(
        {
            "file_tree": scan.get("tree", [])[:400],
            "key_file_excerpts": excerpts,
            "scanner_findings": scanner_findings,
            "user_context": user_text,
        },
        indent=1,
    )[:120_000]
    llm = ChatBedrockConverse(
        model=config.EVAL_MODEL_ID,
        region_name=config.AWS_REGION,
        max_tokens=4000,
        temperature=0,
    )
    resp = llm.invoke([("system", prompts.REPO_MANIFEST_PROMPT), ("human", context)])
    parsed = json_from(text_of(resp), {})
    manifest = parsed.get("manifest") or {"components": [], "confidence": "low"}
    manifest["source"] = {"type": "repo", "url": repo_url}
    merged = scanner_findings + [
        f for f in parsed.get("scanner_summary", []) if isinstance(f, dict)
    ]
    return {"manifest": manifest, "scanner_findings": merged[:100], "error": None}

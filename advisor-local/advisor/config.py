"""Configuration — everything via env vars (see .env.example).

Designed so the later AgentCore move is config-only:
- swap PROVIDER to "bedrock" (model.py handles it)
- point MCP at AgentCore Gateway instead of the servers directly
"""
from __future__ import annotations

import os

# --- model provider: "anthropic" (local testing) | "bedrock" (later) ---
PROVIDER = os.environ.get("ADVISOR_PROVIDER", "anthropic")

# Any Claude models you have access to. Sonnet-class for design/codegen,
# Haiku-class for cheap classification/query-writing.
MODEL = os.environ.get("ADVISOR_MODEL", "claude-sonnet-4-5")
FAST_MODEL = os.environ.get("ADVISOR_FAST_MODEL", "claude-haiku-4-5")
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")  # bedrock provider only

# --- GitHub ---
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
GITHUB_OWNER = os.environ.get("GITHUB_OWNER", "Sailesh125")
SCP_REPO = os.environ.get("SCP_REPO", "org-scp-policies")
WIZ_REPO = os.environ.get("WIZ_REPO", "org-wiz-policies")
TARGET_REPO = os.environ.get("TARGET_REPO", "advisor-output")  # where PRs land
TARGET_BASE_BRANCH = os.environ.get("TARGET_BASE_BRANCH", "main")

# --- MCP endpoints (later: replace both with your AgentCore Gateway URL) ---
GITHUB_MCP_URL = os.environ.get("GITHUB_MCP_URL", "https://api.githubcopilot.com/mcp/")
AWS_KNOWLEDGE_MCP_URL = os.environ.get(
    "AWS_KNOWLEDGE_MCP_URL", "https://knowledge-mcp.global.api.aws"
)
# Set DISABLE_AWS_MCP=1 to skip Well-Architected lookups (offline testing)
DISABLE_AWS_MCP = os.environ.get("DISABLE_AWS_MCP", "") == "1"

# Local controls mode: read SCP/Wiz policies from this directory (expects
# <dir>/org-scp-policies/policies/ and <dir>/org-wiz-policies/controls/)
# instead of the GitHub MCP server. For offline/sandbox testing only.
LOCAL_POLICY_DIR = os.environ.get("LOCAL_POLICY_DIR", "")

MAX_POLICY_FILES = int(os.environ.get("MAX_POLICY_FILES", "12"))

# --- Bedrock Guardrail (PII masking etc.; created by the CDK stack) ---
GUARDRAIL_ID = os.environ.get("GUARDRAIL_ID", "")
GUARDRAIL_VERSION = os.environ.get("GUARDRAIL_VERSION", "")

# --- Cost controls (all safe to leave off locally) ---
# DynamoDB table for run-result + compressed-controls caching (set by CDK).
CACHE_TABLE = os.environ.get("CACHE_TABLE", "")
# Compress policy docs with the fast model before prompting the big model.
COMPRESS_CONTROLS = os.environ.get("COMPRESS_CONTROLS", "") == "1"
# Bedrock prompt caching: cache-point after the big static system+controls
# block so repeat calls within ~5 min pay ~10% for those tokens.
PROMPT_CACHE = os.environ.get("PROMPT_CACHE", "") == "1"
# Secrets Manager secret holding the GitHub PAT (deployed mode; local uses
# the GITHUB_TOKEN env var directly).
GITHUB_TOKEN_SECRET = os.environ.get("GITHUB_TOKEN_SECRET", "")

if not GITHUB_TOKEN and GITHUB_TOKEN_SECRET:
    try:
        import boto3 as _boto3

        GITHUB_TOKEN = _boto3.client(
            "secretsmanager", region_name=AWS_REGION
        ).get_secret_value(SecretId=GITHUB_TOKEN_SECRET)["SecretString"]
    except Exception as _e:  # noqa: BLE001
        print(f"[config] could not read GitHub token secret: {_e}")

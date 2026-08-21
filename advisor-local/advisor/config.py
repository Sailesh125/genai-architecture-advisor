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

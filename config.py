"""Central configuration for the Phase 0 starter. Everything comes from env vars
so the same code runs locally and on AgentCore Runtime unchanged."""
import os

AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")

# --- Knowledge Base ---
KB_ID = os.environ.get("KB_ID", "")
KB_DATA_SOURCE_ID = os.environ.get("KB_DATA_SOURCE_ID", "")
CORPUS_BUCKET = os.environ.get("CORPUS_BUCKET", "")

# --- Models (cross-region inference profiles; adjust to your region/prefix) ---
# Sonnet-class for evaluation/report, Haiku-class for cheap classification.
EVAL_MODEL_ID = os.environ.get(
    "EVAL_MODEL_ID", "us.anthropic.claude-sonnet-4-20250514-v1:0"
)
FAST_MODEL_ID = os.environ.get(
    "FAST_MODEL_ID", "us.anthropic.claude-3-5-haiku-20241022-v1:0"
)

# --- Guardrails (optional in Phase 0; strongly recommended before wider demo) ---
GUARDRAIL_ID = os.environ.get("GUARDRAIL_ID", "")
GUARDRAIL_VERSION = os.environ.get("GUARDRAIL_VERSION", "")

# --- Phase 2: GitHub access ---
# Production path: an AgentCore Identity OAuth2 credential provider for GitHub.
# Hackathon path: leave unset and export GITHUB_TOKEN (PAT with repo read).
GITHUB_PROVIDER_NAME = os.environ.get("GITHUB_PROVIDER_NAME", "")

# --- Retrieval tuning ---
NUM_CHUNKS_PER_QUERY = int(os.environ.get("NUM_CHUNKS_PER_QUERY", "8"))

def guardrail_config():
    """Return the Converse-API guardrail config dict, or None if not set."""
    if GUARDRAIL_ID and GUARDRAIL_VERSION:
        return {
            "guardrailIdentifier": GUARDRAIL_ID,
            "guardrailVersion": GUARDRAIL_VERSION,
            "trace": "enabled",
        }
    return None

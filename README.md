# GenAI Architecture Advisor — Phases 0-3

Full scaffold for the CPE Architecture & Code Advisor: a **LangGraph agent on
Amazon Bedrock AgentCore Runtime** that reviews **text descriptions,
architecture diagram images, and GitHub repositories** against a **Bedrock
Knowledge Base** (SCPs, security policies, custom Well-Architected lenses),
returns a **cited compliance report**, optionally **generates org-compliant
starter IaC** from golden patterns, and **records reviews in the AWS
Well-Architected Tool**.

```
genai-architecture-advisor/
├── agent/
│   ├── main.py          # AgentCore Runtime entrypoint + payload schema
│   ├── graph.py         # LangGraph supervisor graph (all phases)
│   ├── kb.py            # Knowledge Base retrieval helpers (metadata-filtered)
│   ├── prompts.py       # System prompts for each node
│   ├── util.py          # Shared JSON/code parsing helpers
│   ├── vision.py        # Phase 1: diagram image → manifest (Claude vision)
│   ├── sandbox.py       # Phase 2/3: AgentCore Code Interpreter wrapper
│   ├── repo.py          # Phase 2: GitHub clone + checkov/cfn-lint → manifest
│   ├── codegen.py       # Phase 3: golden-pattern IaC gen + self-validation
│   └── watool.py        # Phase 3: WA Tool workload/milestone write-back
├── ingestion/
│   ├── sync_scps.py     # Pull SCPs from AWS Organizations → plain English → S3
│   ├── upload_corpus.py # Upload local policy docs + metadata sidecars → S3
│   └── run_ingestion.py # Trigger Bedrock KB StartIngestionJob and wait
├── corpus_samples/      # Example policies, custom lens, golden pattern
├── scripts/
│   └── smoke_test.py    # Invoke local/deployed agent for every phase
├── config.py            # All environment configuration in one place
├── requirements.txt
└── docs/                # Solution design + architecture diagram
```

## Prerequisites

Python 3.11+, AWS CLI configured, and model access enabled in the Bedrock
console for Anthropic Claude (a Sonnet-class model for evaluation and a
Haiku-class model for classification) in your chosen region. Check that
AgentCore is available in your region (it is GA — us-east-1, us-west-2,
eu-central-1, ap-southeast-1 and others; see the AgentCore docs for the
current list).

## Setup — 5 steps

### 1. Install

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Create the Knowledge Base (console — fastest for the hackathon)

In the Bedrock console → Knowledge Bases → Create:

1. Data source: an S3 bucket you create for the corpus (e.g. `cpe-advisor-corpus-<acct>`).
2. Embeddings model: Titan Text Embeddings v2 (or Cohere).
3. Vector store: **S3 Vectors** if offered in your region (cheapest, zero-ops)
   otherwise **OpenSearch Serverless quick-create**.
4. Chunking: semantic or hierarchical (policies retrieve poorly with fixed-size).

Note the **Knowledge Base ID** and **Data Source ID**.

### 3. (Optional but recommended) Create a Guardrail

Bedrock console → Guardrails → Create. Enable PII masking and any denied
topics. Note the **Guardrail ID + version**. Leave the env vars unset to run
without one during early hacking.

### 4. Configure and seed the corpus

```bash
export AWS_REGION=us-east-1
export CORPUS_BUCKET=cpe-advisor-corpus-<acct>
export KB_ID=XXXXXXXXXX
export KB_DATA_SOURCE_ID=XXXXXXXXXX
# optional:
export GUARDRAIL_ID=... GUARDRAIL_VERSION=1

# seed with the bundled samples + your own docs, then ingest
python ingestion/upload_corpus.py corpus_samples/
python ingestion/run_ingestion.py

# if you have Organizations read access (management/delegated account):
python ingestion/sync_scps.py        # SCPs → plain English → S3
python ingestion/run_ingestion.py
```

### 5. Run locally, then deploy to AgentCore Runtime

```bash
# local dev loop — serves the same entrypoint on localhost:8080
python agent/main.py
curl -X POST http://localhost:8080/invocations \
  -H "Content-Type: application/json" \
  -d '{"prompt": "I want to expose an RDS Postgres directly to the internet for a partner integration. Thoughts?"}'

# deploy (uses the AgentCore starter toolkit; creates ECR repo + runtime)
agentcore configure --entrypoint agent/main.py --name cpe-advisor \
  --requirements-file requirements.txt
agentcore launch

# invoke the deployed agent
agentcore invoke '{"prompt": "Design a public static website. What do our standards require?"}'
# or: python scripts/smoke_test.py "your question"
```

The execution role that `agentcore configure` creates (or the one you pass
with `--execution-role`) additionally needs: `bedrock:InvokeModel*`,
`bedrock:Retrieve` on your KB, and (if used) `bedrock:ApplyGuardrail`.

## Using each phase

**Phase 0 — text review.** Plain prompt in, cited compliance report out.

```bash
python scripts/smoke_test.py "Expose RDS directly to the internet for a partner?"
```

**Phase 1 — architecture diagram.** Send a PNG/JPG; Claude vision extracts a
manifest (components, connections, trust boundaries, missing elements), then
the same evaluation pipeline runs. Org-policy and WA-lens retrievals execute
as parallel graph branches.

```bash
python scripts/smoke_test.py --image my-design.png "review this diagram"
```

**Phase 2 — GitHub repo.** The agent clones the repo inside the AgentCore
Code Interpreter sandbox, runs `checkov` and `cfn-lint`, reads key IaC/app
files, and merges deterministic scanner facts with LLM analysis.

```bash
python scripts/smoke_test.py --repo https://github.com/org/payments-service
```

GitHub auth: production = an AgentCore **Identity** OAuth2 credential
provider (create one for GitHub in the AgentCore console, then set
`GITHUB_PROVIDER_NAME`); hackathon = `export GITHUB_TOKEN=<PAT with repo
read>`; public repos need neither. Repo analysis requires the sandbox, so run
it against the deployed agent (or locally with AWS credentials that can start
a Code Interpreter session).

**Phase 3 — code generation + WA Tool write-back.**

```bash
# org-compliant starter IaC, grounded in golden_pattern docs from the KB,
# self-validated (python syntax + checkov in the sandbox, one repair loop)
python scripts/smoke_test.py --generate --lang cdk-python "static site for PDFs"

# record the review as a milestone on a Well-Architected Tool workload
python scripts/smoke_test.py --repo https://github.com/org/x --workload payments-service
```

Extra IAM for Phase 2/3 on the execution role:
`bedrock-agentcore:*CodeInterpreter*` (start/invoke/stop sessions), and
`wellarchitected:ListWorkloads/GetWorkload/CreateWorkload/UpdateWorkload/CreateMilestone`
for write-back. Generated code that fails validation is still returned, but
clearly marked with its validation report — it never ships silently as clean.

## Payload reference (POST /invocations or `agentcore invoke`)

```json
{
  "prompt": "review this design ...",
  "image_base64": "<base64 diagram>", "image_media_type": "image/png",
  "repo_url": "https://github.com/org/repo",
  "generate_code": true, "iac_language": "cdk-python",
  "workload_name": "payments-service",
  "user_id": "you@org.com"
}
```

## What's still next (Phase 4)

Ingestion automation on EventBridge, AgentCore Memory for longitudinal
reviews, the AWS Knowledge MCP docs-researcher node via Gateway, Slack
integration, and usage analytics for CPE.

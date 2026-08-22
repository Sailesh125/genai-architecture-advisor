# CPE Architecture Advisor

A LangGraph agent on **Amazon Bedrock AgentCore** that takes an engineer's
input in any of three forms, checks it against organisational controls, and
publishes an updated architecture diagram plus deployable CDK code to GitHub.

Architecture diagram: [`docs/architecture.html`](docs/architecture.html)
(request flow, deployed stack, and the observability path).

## Inputs → Outputs

| # | Input | Payload field | Output |
|---|---|---|---|
| 1 | **Text** — "a 3-tier architecture for an internal HR app" | `prompt` | **New private repo** `advisor-<slug>` with diagram + CDK |
| 2 | **Architecture diagram** | `image_base64` *or* `image_s3_uri` | **New private repo** with the *updated* diagram + CDK |
| 3 | **Existing repo** | `repo_url` | **Change PR** on that repo (`advisor/*` branch) |

Controls checked on every run:

| Control | Source | Access |
|---|---|---|
| AWS Well-Architected | AWS docs | AWS Knowledge MCP server (live) |
| SCP policies | `org-scp-policies` repo | GitHub MCP server |
| Wiz security controls | `org-wiz-policies` repo | GitHub MCP server |

```
advisor-local/
├── agentcore_main.py         # AgentCore entrypoint (@entrypoint + @ping)
├── run.py                    # local CLI
├── advisor/
│   ├── config.py             # all env config
│   ├── model.py              # provider factory · Guardrail · metered chat()
│   ├── tokenomics.py         # budget · routing · caps · cost metering
│   ├── observability.py      # OTEL spans · EMF metrics · JSON logs
│   ├── resilience.py         # transient-only retries, jittered backoff
│   ├── cache.py              # run cache + controls compression (DynamoDB)
│   ├── mcp_client.py         # GitHub + AWS Knowledge MCP wiring
│   ├── diagram.py            # input 2: image → analysis
│   ├── repo_intake.py        # input 3: repo → analysis
│   ├── graph.py              # intake → controls → design → cdk → check → fix → publish
│   └── prompts.py
├── deploy/
│   ├── app.py                # CDK stack
│   ├── prepare_bundle.py     # builds the deploy bundle — NO Docker needed
│   └── policies/
│       ├── execution-role-policy.json   # least-privilege IAM (reference)
│       └── advisor_tools.cedar          # AgentCore Policy (Cedar)
├── docs/architecture.html    # architecture diagram of this solution
└── sample-repos/             # push these two to GitHub as the control repos
```

---

## Deploy with CDK

### Prerequisites

Node 18+ and `npm install -g aws-cdk`; Python 3.11+; AWS credentials with
permission to create the stack; **Bedrock model access enabled** for Claude
Sonnet 4.5 and Haiku 4.5 in your region; AgentCore available in that region.

### Option A — managed runtime, no Docker (default, recommended)

The agent ships as a zip; nothing is built locally beyond a `pip install`.

```bash
export AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... AWS_REGION=us-east-1

cd deploy
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python prepare_bundle.py          # deps + source → build/bundle
cdk bootstrap                     # once per account/region
cdk deploy -c alert_email=you@example.com -c monthly_budget_usd=25
```

Re-run `python prepare_bundle.py` before every deploy after code changes.

### Option B — build the container during deploy (needs Docker)

```bash
cdk deploy -c use_docker=1 -c alert_email=you@example.com
```

Builds `../Dockerfile` as `linux/arm64` and pushes it to the CDK bootstrap
ECR repo. Use when you want the container form and have Docker available.

### Option C — image already in ECR (no Docker on the deploying machine)

```bash
cdk deploy -c image_uri=<account>.dkr.ecr.<region>.amazonaws.com/advisor:v1 \
           -c alert_email=you@example.com
```

Build the image once anywhere (CodeBuild, `agentcore launch`, any CI) and
pass its URI. Good for pipelines where the deploy step has no Docker daemon.

### Context flags

| Flag | Default | Effect |
|---|---|---|
| `alert_email` | — | Email for SNS alarms + budget notifications |
| `monthly_budget_usd` | `25` | AWS Budget cap (alerts at 80% / 100%) |
| `hourly_cost_alarm_usd` | `5` | Spend-velocity alarm threshold |
| `use_docker` | off | Option B |
| `image_uri` | — | Option C |

### After deploy — two one-time steps

```bash
# 1. the GitHub PAT (command is echoed as a stack output)
aws secretsmanager put-secret-value \
  --secret-id advisor/github-token --secret-string ghp_YOURTOKEN

# 2. CloudWatch Transaction Search, so spans are searchable
aws xray update-trace-segment-destination --destination CloudWatchLogs
```

### Invoke

```bash
RT=$(aws cloudformation describe-stacks --stack-name ArchitectureAdvisorStack \
     --query "Stacks[0].Outputs[?OutputKey=='RuntimeArn'].OutputValue" --output text)

# 1. text
aws bedrock-agentcore invoke-agent-runtime --agent-runtime-arn $RT \
  --payload '{"prompt":"3-tier architecture for an internal HR app"}' out.json

# 2. diagram
aws bedrock-agentcore invoke-agent-runtime --agent-runtime-arn $RT \
  --payload "{\"prompt\":\"review\",\"image_base64\":\"$(base64 -i diagram.png)\"}" out.json

# 3. existing repo → change PR
aws bedrock-agentcore invoke-agent-runtime --agent-runtime-arn $RT \
  --payload '{"prompt":"check against our standards","repo_url":"https://github.com/Sailesh125/payments-svc"}' out.json
```

Every response carries `session_id`, `request_id` and a `tokenomics` block
(`model_calls`, `tokens_in`, `tokens_out`, `budget`, `est_cost_usd`).

### Teardown

`cdk destroy` — removes the runtime, guardrail, cache table, secret,
dashboard, alarms and budget.

---

## Observability

Follows [AgentCore Observability](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/observability.html):
the runtime launches under `opentelemetry-instrument` with
`AGENT_OBSERVABILITY_ENABLED=true` and the ADOT distro variables (all set by
the stack), which gives the built-in traces. On top of that, `observability.py`
adds the domain layer:

**Spans** per pipeline stage (`stage.design`, `stage.check`, `intake.repo`, …)
carrying attributes — input kind, control counts, violation counts, whether a
fix pass ran — so the CloudWatch GenAI Observability trace view shows what the
agent actually did, not just that it ran.

**Structured logs**: one JSON line per event, every line keyed by
`session_id` and `request_id`, so a multi-invocation session is one Logs
Insights query.

**Custom metrics** via CloudWatch **EMF** — metrics ride inside log lines, so
there is no `PutMetricData` call, no added latency and no API cost:

| Question | Metrics |
|---|---|
| Is it working? | `Runs`, `RunFailures`, `StageErrors` |
| Is it getting slower? | `StageLatency` (p50/p95), `ToolLatency` |
| What is it costing? | `RunCostUsd`, `ModelCostUsd` by tier, `RunTokens`, `ModelTokensIn/Out` |
| Are the savings working? | `RunCacheHits`, `PromptCacheHits` |
| Is Bedrock throttling us? | `Retries`, `RetriesExhausted` |
| Is the org drifting? | `Violations` by severity, `AutoFixes` |

**Dashboard** `ArchitectureAdvisor` (URL is a stack output) and **four alarms**
to SNS email: error rate > 5% of runs, stage p95 > 120s, hourly model spend
above the cap, and any retry exhaustion. The monthly AWS Budget sits behind
them as the slow backstop.

Useful query:

```
fields @timestamp, event, session_id, duration_ms, tokens_in, tokens_out
| filter event like /stage\./ | sort @timestamp desc
```

## Other production practices

**Resilience** — every model and MCP call goes through `resilience.retry()`:
exponential backoff with full jitter, retrying *only* transient failures
(throttling, 5xx, timeouts). Validation, auth, guardrail and billing errors
fail immediately rather than burning tokens on a retry that cannot succeed.

**Health check** — `@app.ping` returns `Healthy` for the runtime's probe.

**Graceful degradation** — a control repo that cannot be read logs a warning
and the run continues with the controls it has (and says so); the AWS
Knowledge MCP is optional (`DISABLE_AWS_MCP=1`).

**Fail-closed on cost** — `TOKEN_BUDGET` is checked before every model call;
exceeding it ends the run with its usage report instead of running away.

**No silent failures** — an unhandled error still emits `record_run(...)` with
`outcome="error"`, so failures appear in the same metrics as successes.

**Generated code is checked before it ships** — CDK output passes a syntax
gate, then a compliance pass against the controls; critical/high findings
trigger one auto-fix and a re-check. Anything left is disclosed in the PR body.

## Security

**Bedrock Guardrail** on every model call: PII anonymisation (email, phone,
SSN, card numbers, passwords, AWS keys) plus content filters with HIGH
prompt-attack detection on input.

**IAM least privilege** — `deploy/policies/execution-role-policy.json` mirrors
what the stack builds: Bedrock invoke restricted to the two approved model IDs
*with an explicit Deny on every other model*, one secret, one DynamoDB table,
one S3 prefix, scoped logs. Inbound invocation is IAM SigV4 only.

**AgentCore Policy (Cedar)** — `deploy/policies/advisor_tools.cedar` enforces
tool-level authorization at the Gateway boundary (default-deny; pushes only to
`advisor/*` branches; new repos only if named `advisor-*` **and** private;
explicit forbid on delete/merge). Attach once the Gateway exists:

```bash
agentcore add policy-engine --name AdvisorPolicyEngine \
  --attach-to-gateways <gateway> --attach-mode ENFORCE
agentcore add policy --name AdvisorTools --engine AdvisorPolicyEngine \
  --source policies/advisor_tools.cedar
```

## Tokenomics

| Principle | Implementation |
|---|---|
| **Routing** | Haiku for classification, compression, PR bodies; Sonnet only for design / CDK / check. Enforced by IAM. |
| **Budget** | `TOKEN_BUDGET` (default 300k) checked before every call. |
| **Caching** | Bedrock prompt cache on the shared controls prefix; whole-run response cache in DynamoDB with TTL. |
| **Compression** | Each policy doc compacted once by Haiku, cached by content hash — 60-80% smaller prompts on every later run. |
| **Truncation** | Caps on all external text: policy 8k, repo file 3k, WA note 6k, controls block 120k chars. |
| **Metering** | Real usage accumulated per run and priced; returned in every response and emitted as metrics. |

## Local testing

```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...  GITHUB_TOKEN=ghp_...
python run.py --dry-run "3-tier architecture for an internal HR app"
python run.py --image diagram.png "review this"
python run.py --repo https://github.com/Sailesh125/payments-svc "check it"
```

`--dry-run` writes to `./out/` instead of GitHub. Add
`LOCAL_POLICY_DIR=sample-repos DISABLE_AWS_MCP=1` to run fully offline.

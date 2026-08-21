# Deploying the Advisor to AWS (Bedrock AgentCore) with CDK

Deploys from your laptop using plain IAM access keys. What you get: the
advisor running on **AgentCore Runtime** with a least-privilege role, the
GitHub PAT in **Secrets Manager**, a **DynamoDB** cache table, prompt
caching + compression + model routing enabled, and a monthly **budget alert**.

## Prerequisites

Node.js 18+ (`brew install node`), the CDK CLI (`npm install -g aws-cdk`),
Python 3.11+, Docker NOT required (managed Python runtime), and Bedrock
**model access enabled** in the console for Claude Sonnet 4.5 and Haiku 4.5
in your region. Check AgentCore availability in your region.

## Steps

```bash
# 1. credentials (an IAM user/role with admin or PowerUser for the deploy)
export AWS_ACCESS_KEY_ID=AKIA...
export AWS_SECRET_ACCESS_KEY=...
export AWS_REGION=us-east-1

# 2. install + bootstrap (bootstrap once per account/region)
cd deploy
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cdk bootstrap

# 3. deploy (budget alert email + monthly cap in USD)
cdk deploy -c alert_email=sailesharchie@gmail.com -c monthly_budget_usd=25

# 4. put the GitHub PAT into the secret (command is also printed as output)
aws secretsmanager put-secret-value \
  --secret-id advisor/github-token --secret-string ghp_YOURTOKEN

# 5. invoke
aws bedrock-agentcore invoke-agent-runtime \
  --agent-runtime-arn <RuntimeArn output> \
  --payload '{"prompt": "Serverless orders API storing PII"}' out.json
cat out.json
```

## Security design ("AgentCore policy")

The execution role can invoke **only the two approved model IDs** — any
attempt to call a different (pricier) model fails with AccessDenied, so model
routing is enforced at the IAM layer, not just in code. The GitHub PAT is
read at startup from Secrets Manager (`advisor/github-token`) — it never
appears in environment variables, CloudFormation, or code. Inbound
invocation uses IAM SigV4 (nothing public). DynamoDB and Secrets Manager
permissions are scoped to the single table and single secret. OTEL tracing
is on, logs retain for 14 days only.

## Cost design

| Lever | Where | Effect |
|---|---|---|
| Model routing | `ADVISOR_FAST_MODEL` (Haiku) for classification, WA query-writing, compression; Sonnet only for design/codegen/check | ~10x cheaper on the small calls; enforced by IAM |
| Prompt caching | `PROMPT_CACHE=1` — controls block behind a Bedrock cachePoint, shared across the design→generate→check→fix calls | cached input tokens at ~10% price |
| Prompt compression | `COMPRESS_CONTROLS=1` — each policy doc compacted once by Haiku, result cached in DynamoDB by content hash | 60-80% smaller prompts on every run |
| Response cache | DynamoDB, TTL — identical request same day returns instantly | repeat runs cost $0 in tokens |
| Budget guard | AWS Budgets, email at 80% / 100% of the cap | no silent overruns |
| Serverless everywhere | AgentCore Runtime + DynamoDB on-demand | scale-to-zero, no idle cost |

## Notes

If `cdk deploy` reports the `aws_bedrockagentcore` module missing, update
`aws-cdk-lib` (`pip install -U aws-cdk-lib`) — the AgentCore constructs are
recent. If your region lacks AgentCore, deploy to us-east-1 or us-west-2.
Tear down with `cdk destroy` (the secret and cache table are deleted too).

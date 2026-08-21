"""CDK stack — deploys the Architecture Advisor to Bedrock AgentCore.

Deploy from your laptop with plain access keys:
    export AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... AWS_REGION=us-east-1
    cd deploy && pip install -r requirements.txt
    cdk bootstrap            # once per account/region
    cdk deploy -c alert_email=you@example.com -c monthly_budget_usd=25

Security posture ("AgentCore policy"):
- Custom least-privilege execution role: Bedrock invoke is restricted to the
  TWO approved models only (cheap router model + main model) — cost routing
  is enforced by IAM, not just by code.
- GitHub PAT lives in Secrets Manager (never in env vars or code); the role
  can read exactly that one secret.
- Runtime uses IAM (SigV4) inbound auth — nothing is publicly invokable.
- DynamoDB access is scoped to the one cache table.

Cost posture:
- Model routing (env: cheap FAST_MODEL for classification/compression,
  MODEL only for design/codegen) with IAM enforcement.
- Bedrock prompt caching on (PROMPT_CACHE=1): the shared controls block is
  cached across the design/generate/check/fix calls of a run.
- Controls compression on (COMPRESS_CONTROLS=1): policies compacted once by
  the cheap model, cached in DynamoDB.
- Whole-run response cache in DynamoDB (TTL) — repeat requests are free.
- AWS Budget with email alert at 80% and 100% of the monthly cap.
"""
from __future__ import annotations

import aws_cdk as cdk
from aws_cdk import (
    CfnOutput,
    RemovalPolicy,
    Stack,
    aws_bedrockagentcore as agentcore,
    aws_budgets as budgets,
    aws_ecr_assets as ecr_assets,
    aws_dynamodb as ddb,
    aws_iam as iam,
    aws_logs as logs,
    aws_secretsmanager as sm,
)
from constructs import Construct

MODEL_ID = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"
FAST_MODEL_ID = "us.anthropic.claude-haiku-4-5-20251001-v1:0"


class AdvisorStack(Stack):
    def __init__(self, scope: Construct, cid: str, **kwargs) -> None:
        super().__init__(scope, cid, **kwargs)

        alert_email = self.node.try_get_context("alert_email") or ""
        budget_usd = int(self.node.try_get_context("monthly_budget_usd") or 25)

        # ---------------- secrets: GitHub PAT (set the value after deploy) --
        github_secret = sm.Secret(
            self, "GithubToken",
            secret_name="advisor/github-token",
            description="GitHub PAT (repo scope) used by the Architecture "
                        "Advisor via the GitHub MCP server",
        )

        # ---------------- cache table (run results + compressed controls) --
        cache = ddb.Table(
            self, "AdvisorCache",
            partition_key=ddb.Attribute(name="pk", type=ddb.AttributeType.STRING),
            billing_mode=ddb.BillingMode.PAY_PER_REQUEST,   # scales to zero
            time_to_live_attribute="expires_at",
            removal_policy=RemovalPolicy.DESTROY,
        )

        # ---------------- least-privilege execution role -------------------
        role = iam.Role(
            self, "AdvisorExecutionRole",
            assumed_by=iam.ServicePrincipal("bedrock-agentcore.amazonaws.com"),
            description="Least-privilege role for the Architecture Advisor "
                        "AgentCore runtime",
        )
        # Bedrock: ONLY the two approved models (routing enforced by IAM).
        model_arns = []
        for mid in (MODEL_ID, FAST_MODEL_ID):
            base = mid.split(".", 1)[1]  # strip region prefix (us.)
            model_arns += [
                f"arn:aws:bedrock:{self.region}:{self.account}:inference-profile/{mid}",
                f"arn:aws:bedrock:*::foundation-model/{base}",
            ]
        role.add_to_policy(iam.PolicyStatement(
            sid="InvokeApprovedModelsOnly",
            actions=["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
            resources=model_arns,
        ))
        cache.grant_read_write_data(role)
        github_secret.grant_read(role)
        role.add_to_policy(iam.PolicyStatement(
            sid="Logs",
            actions=["logs:CreateLogGroup", "logs:CreateLogStream",
                     "logs:PutLogEvents"],
            resources=[f"arn:aws:logs:{self.region}:{self.account}:log-group:/aws/bedrock-agentcore/*"],
        ))
        role.add_to_policy(iam.PolicyStatement(
            sid="WorkloadIdentity",
            actions=["bedrock-agentcore:GetWorkloadAccessToken"],
            resources=[f"arn:aws:bedrock-agentcore:{self.region}:{self.account}:workload-identity-directory/*"],
        ))

        # ---------------- the AgentCore runtime -----------------------------
        # Docker image asset: built locally at `cdk deploy` time (Docker
        # required on your laptop), pushed to the CDK bootstrap ECR repo.
        artifact = agentcore.AgentRuntimeArtifact.from_asset(
            "..",                                    # app folder w/ Dockerfile
            platform=ecr_assets.Platform.LINUX_ARM64,  # AgentCore requires arm64
            exclude=["deploy", "sample-repos", "out", ".venv", "__pycache__",
                     "*.pyc", ".env*"],
        )
        runtime = agentcore.Runtime(
            self, "AdvisorRuntime",
            runtime_name="cpe_architecture_advisor",
            agent_runtime_artifact=artifact,
            execution_role=role,
            tracing_enabled=True,
            environment_variables={
                "ADVISOR_PROVIDER": "bedrock",
                "ADVISOR_MODEL": MODEL_ID,
                "ADVISOR_FAST_MODEL": FAST_MODEL_ID,   # model routing
                "AWS_REGION": self.region,
                "PROMPT_CACHE": "1",                   # Bedrock prompt caching
                "COMPRESS_CONTROLS": "1",              # prompt compression
                "CACHE_TABLE": cache.table_name,       # response cache
                "GITHUB_TOKEN_SECRET": github_secret.secret_name,
                "GITHUB_OWNER": "Sailesh125",
                "SCP_REPO": "org-scp-policies",
                "WIZ_REPO": "org-wiz-policies",
                "TARGET_REPO": "advisor-output",
            },
            tags={"owner": "cpe", "cost-center": "hackathon",
                  "data-classification": "internal"},
        )

        logs.LogGroup(
            self, "AdvisorLogs",
            log_group_name="/aws/bedrock-agentcore/cpe-architecture-advisor",
            retention=logs.RetentionDays.TWO_WEEKS,     # cost: no infinite logs
            removal_policy=RemovalPolicy.DESTROY,
        )

        # ---------------- monthly budget guard ------------------------------
        if alert_email:
            budgets.CfnBudget(
                self, "AdvisorBudget",
                budget=budgets.CfnBudget.BudgetDataProperty(
                    budget_name="architecture-advisor-monthly",
                    budget_type="COST",
                    time_unit="MONTHLY",
                    budget_limit=budgets.CfnBudget.SpendProperty(
                        amount=budget_usd, unit="USD"),
                ),
                notifications_with_subscribers=[
                    budgets.CfnBudget.NotificationWithSubscribersProperty(
                        notification=budgets.CfnBudget.NotificationProperty(
                            comparison_operator="GREATER_THAN",
                            notification_type="ACTUAL",
                            threshold=pct,
                        ),
                        subscribers=[budgets.CfnBudget.SubscriberProperty(
                            address=alert_email, subscription_type="EMAIL")],
                    )
                    for pct in (80, 100)
                ],
            )

        CfnOutput(self, "RuntimeArn", value=runtime.agent_runtime_arn)
        CfnOutput(self, "CacheTable", value=cache.table_name)
        CfnOutput(self, "GithubSecretName", value=github_secret.secret_name)
        CfnOutput(self, "SetSecretCommand", value=(
            f"aws secretsmanager put-secret-value --secret-id "
            f"{github_secret.secret_name} --secret-string ghp_YOURTOKEN"
        ))


app = cdk.App()
AdvisorStack(app, "ArchitectureAdvisorStack")
app.synth()

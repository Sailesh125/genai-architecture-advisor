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
    aws_bedrock as bedrock,
    aws_bedrockagentcore as agentcore,
    aws_budgets as budgets,
    aws_ecr_assets as ecr_assets,
    aws_cloudwatch as cw,
    aws_cloudwatch_actions as cw_actions,
    aws_dynamodb as ddb,
    aws_iam as iam,
    aws_logs as logs,
    aws_sns as sns,
    aws_sns_subscriptions as subs,
    aws_secretsmanager as sm,
)
from constructs import Construct

MODEL_ID = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"
FAST_MODEL_ID = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
METRIC_NS = "CPEArchitectureAdvisor"   # custom EMF metrics from the agent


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

        # ---------------- Bedrock Guardrail (PII masking + content) --------
        guardrail = bedrock.CfnGuardrail(
            self, "AdvisorGuardrail",
            name="advisor-guardrail",
            blocked_input_messaging="Request blocked by CPE guardrail.",
            blocked_outputs_messaging="Response blocked by CPE guardrail.",
            sensitive_information_policy_config=
            bedrock.CfnGuardrail.SensitiveInformationPolicyConfigProperty(
                pii_entities_config=[
                    bedrock.CfnGuardrail.PiiEntityConfigProperty(
                        type=t, action="ANONYMIZE")
                    for t in ("EMAIL", "PHONE", "US_SOCIAL_SECURITY_NUMBER",
                              "CREDIT_DEBIT_CARD_NUMBER", "PASSWORD",
                              "AWS_SECRET_KEY", "AWS_ACCESS_KEY")
                ],
            ),
            content_policy_config=bedrock.CfnGuardrail.ContentPolicyConfigProperty(
                filters_config=[
                    bedrock.CfnGuardrail.ContentFilterConfigProperty(
                        type=t, input_strength="MEDIUM", output_strength="MEDIUM")
                    for t in ("SEXUAL", "VIOLENCE", "HATE", "INSULTS",
                              "MISCONDUCT")
                ] + [
                    # PROMPT_ATTACK allows input filtering only
                    bedrock.CfnGuardrail.ContentFilterConfigProperty(
                        type="PROMPT_ATTACK", input_strength="HIGH",
                        output_strength="NONE"),
                ],
            ),
        )
        guardrail_version = bedrock.CfnGuardrailVersion(
            self, "AdvisorGuardrailV1",
            guardrail_identifier=guardrail.attr_guardrail_id,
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
        role.add_to_policy(iam.PolicyStatement(
            sid="ApplyGuardrail",
            actions=["bedrock:ApplyGuardrail"],
            resources=[guardrail.attr_guardrail_arn],
        ))
        role.add_to_policy(iam.PolicyStatement(
            sid="ReadDiagramUploads",  # input kind 2 via s3:// URI
            actions=["s3:GetObject"],
            resources=[f"arn:aws:s3:::advisor-diagrams-{self.account}/*"],
        ))

        # OTEL spans/metrics -> X-Ray + CloudWatch. These APIs do not support
        # resource-level scoping, so they are "*" by necessity; custom metrics
        # travel as EMF inside log lines (no PutMetricData call at all).
        role.add_to_policy(iam.PolicyStatement(
            sid="EmitTelemetry",
            actions=["xray:PutTraceSegments", "xray:PutTelemetryRecords",
                     "xray:GetSamplingRules", "xray:GetSamplingTargets"],
            resources=["*"],
        ))

        # Let X-Ray deliver spans into the agent log group (Transaction Search).
        logs.CfnResourcePolicy(
            self, "XRaySpanDelivery",
            policy_name="AdvisorTransactionSearchXRay",
            policy_document=Stack.of(self).to_json_string({
                "Version": "2012-10-17",
                "Statement": [{
                    "Sid": "AllowXRayToDeliverSpans",
                    "Effect": "Allow",
                    "Principal": {"Service": "xray.amazonaws.com"},
                    "Action": "logs:PutLogEvents",
                    "Resource": [
                        f"arn:aws:logs:{self.region}:{self.account}:log-group:aws/spans:*",
                        f"arn:aws:logs:{self.region}:{self.account}:log-group:/aws/application-signals/data:*",
                    ],
                    "Condition": {
                        "StringEquals": {"aws:SourceAccount": self.account}
                    },
                }],
            }),
        )

        # ---------------- the AgentCore runtime -----------------------------
        # Two ways to supply the container image:
        #  (a) default — Docker builds it during `cdk deploy` (needs Docker)
        #  (b) -c image_uri=<ecr-uri> — use an image already in ECR, so the
        #      deploying machine needs NO Docker (build it once with
        #      CodeBuild / `agentcore launch` / any CI, then pass the URI).
        image_uri = self.node.try_get_context("image_uri")
        if image_uri:
            # (b) image already in ECR
            artifact = agentcore.AgentRuntimeArtifact.from_image_uri(image_uri)
        elif self.node.try_get_context("use_docker"):
            # (c) build the container during deploy (needs Docker locally)
            artifact = agentcore.AgentRuntimeArtifact.from_asset(
                "..",
                platform=ecr_assets.Platform.LINUX_ARM64,
                exclude=["deploy", "sample-repos", "out", ".venv",
                         "__pycache__", "*.pyc", ".env*"],
            )
        else:
            # (a) DEFAULT — managed Python runtime, zip upload, NO Docker.
            #     Run `python deploy/prepare_bundle.py` first: it pip-installs
            #     the dependencies and copies the source into build/bundle.
            artifact = agentcore.AgentRuntimeArtifact.from_code_asset(
                path="build/bundle",
                runtime=agentcore.AgentCoreRuntime.PYTHON_3_12,
                entrypoint=["agentcore_main.py"],
                exclude=["__pycache__", "*.pyc"],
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
                "TOKEN_BUDGET": "300000",              # hard per-run ceiling
                # --- AgentCore Observability (OTEL / ADOT) ---
                "AGENT_OBSERVABILITY_ENABLED": "true",
                "OTEL_PYTHON_DISTRO": "aws_distro",
                "OTEL_PYTHON_CONFIGURATOR": "aws_configurator",
                "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
                "OTEL_TRACES_EXPORTER": "otlp",
                "OTEL_SERVICE_NAME": "cpe-architecture-advisor",
                "METRIC_NAMESPACE": METRIC_NS,
                "GUARDRAIL_ID": guardrail.attr_guardrail_id,
                "GUARDRAIL_VERSION": guardrail_version.attr_version,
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


        # ---------------- observability: alarms + dashboard -----------------
        topic = sns.Topic(self, "AdvisorAlerts",
                          display_name="Architecture Advisor alerts")
        if alert_email:
            topic.add_subscription(subs.EmailSubscription(alert_email))

        def m(name: str, stat: str = "Sum", **dims) -> cw.Metric:
            return cw.Metric(namespace=METRIC_NS, metric_name=name,
                             statistic=stat, period=cdk.Duration.minutes(5),
                             dimensions_map=dims or None)

        runs = m("Runs")
        failures = m("RunFailures")
        run_cost = m("RunCostUsd")
        run_tokens = m("RunTokens")
        stage_latency_p95 = m("StageLatency", "p95")
        retries = m("Retries")
        violations = m("Violations")
        tool_latency_p95 = m("ToolLatency", "p95")

        # 1. error rate > 5% of runs (the AWS-recommended agent baseline)
        error_rate = cw.MathExpression(
            expression="IF(runs > 0, 100 * fails / runs, 0)",
            using_metrics={"runs": runs, "fails": failures},
            label="Run error rate %", period=cdk.Duration.minutes(15),
        )
        cw.Alarm(
            self, "ErrorRateAlarm", metric=error_rate, threshold=5,
            evaluation_periods=2, alarm_description="Advisor run error rate > 5%",
            comparison_operator=cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cw_actions.SnsAction(topic))

        # 2. stage latency p95 — agents should not silently get slower
        cw.Alarm(
            self, "LatencyAlarm", metric=stage_latency_p95,
            threshold=120_000, evaluation_periods=3,
            alarm_description="Advisor stage p95 latency > 120s",
            comparison_operator=cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cw_actions.SnsAction(topic))

        # 3. spend velocity — catches a runaway loop long before the monthly budget
        hourly_cost = cw.Metric(
            namespace=METRIC_NS, metric_name="RunCostUsd", statistic="Sum",
            period=cdk.Duration.hours(1), label="Model spend per hour (USD)")
        cw.Alarm(
            self, "SpendVelocityAlarm", metric=hourly_cost,
            threshold=float(self.node.try_get_context("hourly_cost_alarm_usd") or 5),
            evaluation_periods=1,
            alarm_description="Advisor model spend per hour above threshold",
            comparison_operator=cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cw_actions.SnsAction(topic))

        # 4. throttling — retries exhausted means users saw a failure
        cw.Alarm(
            self, "RetriesExhaustedAlarm", metric=m("RetriesExhausted"),
            threshold=1, evaluation_periods=1,
            alarm_description="Advisor exhausted retries (throttling/outage)",
            comparison_operator=cw.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cw_actions.SnsAction(topic))

        dashboard = cw.Dashboard(
            self, "AdvisorDashboard", dashboard_name="ArchitectureAdvisor",
            default_interval=cdk.Duration.days(1),
        )
        dashboard.add_widgets(
            cw.GraphWidget(title="Runs by input kind", width=8,
                           left=[m("Runs", input_kind=k) for k in
                                 ("text", "diagram", "repo")]),
            cw.SingleValueWidget(title="Error rate % (15m)", width=8,
                                 metrics=[error_rate]),
            cw.GraphWidget(title="Cache hits", width=8,
                           left=[m("RunCacheHits"), m("PromptCacheHits")]),
        )
        dashboard.add_widgets(
            cw.GraphWidget(title="Tokens per run", width=8, left=[run_tokens]),
            cw.GraphWidget(title="Model cost (USD)", width=8,
                           left=[run_cost,
                                 m("ModelCostUsd", tier="primary"),
                                 m("ModelCostUsd", tier="fast")]),
            cw.GraphWidget(title="Tokens by model tier", width=8,
                           left=[m("ModelTokensIn", tier="primary"),
                                 m("ModelTokensIn", tier="fast"),
                                 m("ModelTokensOut", tier="primary"),
                                 m("ModelTokensOut", tier="fast")]),
        )
        dashboard.add_widgets(
            cw.GraphWidget(title="Stage latency p50/p95", width=8,
                           left=[m("StageLatency", "p50"), stage_latency_p95]),
            cw.GraphWidget(title="Tool latency p95 / calls", width=8,
                           left=[tool_latency_p95], right=[m("ToolCalls")]),
            cw.GraphWidget(title="Retries & failures", width=8,
                           left=[retries, m("RetriesExhausted"), failures,
                                 m("StageErrors")]),
        )
        dashboard.add_widgets(
            cw.GraphWidget(title="Compliance violations by severity", width=12,
                           left=[m("Violations", severity=s0) for s0 in
                                 ("critical", "high", "medium", "low")]),
            cw.GraphWidget(title="Auto-fixes applied", width=12,
                           left=[m("AutoFixes"), m("CdkSyntaxRetries")]),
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
        CfnOutput(self, "DashboardUrl", value=(
            f"https://{self.region}.console.aws.amazon.com/cloudwatch/home"
            f"?region={self.region}#dashboards/dashboard/ArchitectureAdvisor"))
        CfnOutput(self, "GenAIObservabilityUrl", value=(
            f"https://{self.region}.console.aws.amazon.com/cloudwatch/home"
            f"?region={self.region}#gen-ai-observability"))
        CfnOutput(self, "EnableTransactionSearch", value=(
            "aws xray update-trace-segment-destination --destination CloudWatchLogs"))
        CfnOutput(self, "AlertTopicArn", value=topic.topic_arn)
        CfnOutput(self, "CacheTable", value=cache.table_name)
        CfnOutput(self, "GithubSecretName", value=github_secret.secret_name)
        CfnOutput(self, "SetSecretCommand", value=(
            f"aws secretsmanager put-secret-value --secret-id "
            f"{github_secret.secret_name} --secret-string ghp_YOURTOKEN"
        ))


app = cdk.App()
AdvisorStack(app, "ArchitectureAdvisorStack")
app.synth()

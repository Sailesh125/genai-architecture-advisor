# GenAI Architecture & Code Advisor — Solution Design

**Project:** AI Hackathon — Centralized GenAI solution for architecture and code guidance
**Owner:** Cloud Platform Engineering (CPE) team
**Date:** 17 August 2026
**Status:** Proposed design

---

## 1. Problem statement and requirements

The organisation runs thousands of AWS accounts (plus some Azure subscriptions). Individual developers and architects don't have full visibility into organisational guardrails (SCPs, security policies, customized Well-Architected lenses), so designs and code diverge from standards and reviews are slow. The CPE team, which owns all of these policies, wants a centralized GenAI service that any developer can use.

### Functional requirements

| # | Requirement |
|---|-------------|
| F1 | Accept **free text** describing a proposed architecture or asking a design question |
| F2 | Accept an **architecture diagram image** (PNG/JPG/PDF export from draw.io, Lucid, etc.) and understand the components and data flows in it |
| F3 | Accept a **GitHub repository URL** (app code + IaC: CloudFormation, Terraform, CDK) and analyze it |
| F4 | Evaluate the input against: **SCP policies**, **organisational security policies**, **AWS Well-Architected Framework lenses (official + customized)**, and **public AWS documentation** |
| F5 | Return a structured best-practices report: findings, severity, policy citation, and concrete remediation |
| F6 | Generate **compliant reference architecture and starter code** (CDK/Terraform) that already respects org standards |
| F7 | Cite sources for every recommendation (which policy, which lens question, which AWS doc) |

### Non-functional requirements

Multi-tenant across thousands of accounts with SSO (Okta/Entra/IAM Identity Center); no policy documents may leave the org boundary (inference must stay inside AWS); repo analysis can take minutes, so the system must support long-running, asynchronous agent sessions; answers must be traceable/auditable (who asked what, which sources were used); the knowledge corpus changes weekly (policies get updated), so ingestion must be automated, not manual; and cost should be consumption-based — no idle fleet for a service with bursty internal usage.

### Constraints

Hackathon timeline means an MVP must be demonstrable quickly, with a credible path to production. The org is AWS-centric, so Bedrock is the natural model host. The team is small (CPE platform engineers, not ML specialists).

---

## 2. The core architectural decision: plain Bedrock vs Bedrock Agents vs AgentCore

There are three realistic ways to build this. The distinction that matters (as the AWS ecosystem now frames it): **Bedrock Agents is an opinionated managed agent abstraction; AgentCore is runtime + operations infrastructure for agents you write yourself in any framework; LangGraph/Strands is how you write the agent.**

### Option A — "Plain" Bedrock: direct model calls + Knowledge Bases (custom RAG)

Your own Lambda/ECS service calls `InvokeModel`/`Converse` on Bedrock, retrieves from a Bedrock Knowledge Base, and stitches the workflow together in application code.

*Strengths:* simplest to reason about; total control; cheapest for a single-shot Q&A pattern. *Weaknesses:* everything is on you — tool orchestration, multi-step planning, session memory, retries, identity propagation, sandboxed code execution for repo analysis. The "analyze a GitHub repo" requirement alone (clone → scan IaC → run linters → reason over findings) forces you to build an execution sandbox and an orchestration loop, which is exactly the undifferentiated plumbing you don't want to own.

### Option B — Classic Bedrock Agents (fully managed agent)

Define an agent in the Bedrock console with action groups (Lambda tools) and an attached Knowledge Base; AWS runs the orchestration loop (ReAct-style) for you.

*Strengths:* fastest possible MVP — an agent with a KB and two or three Lambda action groups is a weekend build; managed prompt orchestration; built-in KB retrieval and Guardrails integration. *Weaknesses:* the orchestration is opinionated and hard to customize — multi-agent supervisor patterns, custom state machines (e.g., "diagram extraction → per-pillar parallel evaluation → aggregation"), long-running repo scans, and delegated user identity all fight the abstraction; you're locked to Bedrock-hosted orchestration logic; framework code isn't portable.

### Option C — Bedrock AgentCore + an open agent framework (LangGraph or Strands) — **recommended**

You write the agent yourself in **LangGraph** (or AWS's **Strands Agents** SDK) and deploy it to **AgentCore Runtime** — a serverless, session-isolated microVM environment (GA since October 2025). AgentCore supplies the production services around your code:

| AgentCore service | What it gives this solution |
|---|---|
| **Runtime** | Serverless deployment of the LangGraph/Strands app; per-session isolation; supports long-running sessions (hours, not the 15-min Lambda cap) — needed for repo analysis |
| **Gateway** | Turns your Lambdas/APIs into MCP tools and connects existing MCP servers — this is how the agent reaches the **AWS Knowledge MCP server** (live public AWS docs) and an org **GitHub tool** |
| **Memory** | Short-term session memory + long-term memory (team preferences, past reviews of the same workload) |
| **Identity** | Inbound auth from Okta / Entra ID / Cognito; outbound OAuth to GitHub on behalf of the user — solves delegated access to private repos cleanly |
| **Code Interpreter** | Isolated sandbox where the agent runs `checkov`, `cfn-lint`, `cdk synth`, dependency scans against the cloned repo — no sandbox for you to build or secure |
| **Browser** | (Optional) agent can browse internal wikis/portals if some policies only live there |
| **Observability** | OTEL tracing of every agent step into CloudWatch — satisfies the auditability requirement almost for free |

*Strengths:* custom multi-agent orchestration where you need it, managed infrastructure where you don't; framework-agnostic and model-agnostic (not locked in); consumption-based pricing; the only option that cleanly satisfies long-running repo analysis + delegated GitHub identity + sandboxed execution + audit tracing. *Weaknesses:* more code than Option B for the first demo; AgentCore region coverage should be checked against your primary regions; you own the agent logic quality (prompt/graph design).

### Decision matrix

| Criterion | A: Plain Bedrock | B: Bedrock Agents | C: AgentCore + LangGraph/Strands |
|---|---|---|---|
| Time to hackathon demo | Medium | **Fast** | Medium |
| Custom multi-agent orchestration (diagram → pillars → aggregate) | You build it | Poor fit | **Native (graph)** |
| Long-running repo analysis | You build it (Step Functions) | Constrained | **Runtime supports it** |
| Sandboxed code/IaC scanning | You build it | Via Lambda (15-min cap, you secure it) | **Code Interpreter** |
| Delegated GitHub access per user | You build it | Awkward | **Identity (outbound OAuth)** |
| Live public AWS docs | You build a crawler or ingest docs | KB ingestion of docs (stale) | **AWS Knowledge MCP via Gateway** |
| Audit/tracing | You build it | Partial (traces) | **OTEL out of the box** |
| Lock-in | Low | High (orchestration) | **Low (portable framework code)** |
| Ops burden | High | Low | Low–Medium |

**Recommendation: Option C.** Build the agent in **LangGraph on AgentCore Runtime** (Strands is an equally good choice if the team prefers an AWS-first, code-light SDK — the architecture below is identical either way; several teams report Strands is faster to start and LangGraph gives finer control over complex graphs). Keep **Bedrock Knowledge Bases** as the retrieval layer for org documents — that part of "plain Bedrock" is worth keeping regardless of orchestration choice. If the hackathon demo deadline is extremely tight, a legitimate tactic is to demo Option B (classic Bedrock Agent + the same Knowledge Base) in week one and port the tools to AgentCore for the production build — the Knowledge Base, Guardrails, and Lambda tools all carry over unchanged.

---

## 3. High-level architecture

The system has four planes: **experience**, **agent**, **knowledge**, and **governance**. (See the accompanying architecture diagram.)

### 3.1 Experience plane

A lightweight web UI (Amplify/CloudFront + S3, or an internal portal page) and optionally a Slack/Teams bot. Requests go through **API Gateway** with JWT auth from the org IdP (Okta/Entra via IAM Identity Center federation). API Gateway forwards to **AgentCore Runtime**; AgentCore **Identity** validates the inbound token so every session is attributable to a human. Because repo reviews are long-running, the UI uses an async pattern: submit → session id → stream/poll progress (AgentCore Runtime supports streaming responses).

### 3.2 Agent plane — a supervisor + specialists graph (LangGraph)

A **Supervisor agent** classifies the input (text / image / repo URL / combination) and routes to specialist nodes, then aggregates results into one report. All specialists call Bedrock models (Claude family for reasoning and vision; a smaller model like Haiku/Nova for classification steps to control cost).

**Intake & Diagram Analyst** — for image input, uses Claude's multimodal vision on Bedrock to extract a structured inventory from the diagram: services, connections, data flows, trust boundaries, missing elements (no WAF? public subnet DB?). Output is a normalized JSON "architecture manifest" — the same manifest format the text path and repo path produce, so downstream evaluators are input-agnostic. This normalization is the key design trick: **three input types, one evaluation pipeline.**

**Repo Analyst** — given a GitHub URL, uses AgentCore **Identity** to obtain a user-delegated GitHub token, clones the repo inside AgentCore **Code Interpreter**, detects IaC flavor, and runs deterministic scanners (`checkov`, `cfn-lint`/`cfn-nag`, `tfsec`, `semgrep` for app code). Scanner output + the LLM's own reading of key files produce the same architecture manifest plus a raw findings list. Deterministic tools first, LLM reasoning second — this keeps hallucination out of the compliance-critical path.

**Policy & Security Evaluator** — retrieves from the **org Knowledge Base** (SCPs, security policies, standards) with metadata filtering (`doc_type=scp`, `doc_type=security_policy`, business unit, region) and checks each manifest element against retrieved policy. Example: manifest says "S3 public website bucket" → retrieval surfaces the SCP denying `s3:PutBucketPolicy` with public ACLs → finding with citation.

**Well-Architected Evaluator** — evaluates the manifest per pillar against the official WA lenses and the **customized org lenses**. Custom lens JSON (the same format used by the WA Tool `CreateLens`/`GetLens` APIs) is ingested into the KB, so the evaluator asks the lens's own questions ("SEC-3: How do you manage permissions for people and machines?") against the manifest. Optionally, a tool writes results back to the **AWS Well-Architected Tool** as a milestone on a workload, so GenAI reviews and human reviews live in one place.

**AWS Docs Researcher** — for anything needing current public AWS guidance, calls the **AWS Knowledge MCP Server** (an AWS-managed, fully public MCP endpoint) through AgentCore **Gateway**. This deliberately keeps public AWS documentation *out* of the Knowledge Base: it's huge, changes constantly, and AWS already serves it as an MCP tool with up-to-date content and citations.

**Code Generator** — after evaluation, generates reference architecture and starter CDK/Terraform that conforms to the findings: org-approved patterns retrieved from a `doc_type=golden_pattern` slice of the KB (CPE's blessed module registry), encryption/tagging/network defaults pre-applied. Generated IaC is validated in Code Interpreter (`cdk synth`, `terraform validate`, then `checkov` again) before being returned — the generator must pass its own reviewer.

**Report Composer** — merges everything into a structured report: executive summary, findings table (severity, pillar, policy citation, remediation), generated code links, and a compliance score per pillar.

### 3.3 Knowledge plane

**Bedrock Knowledge Base** backed by OpenSearch Serverless (or S3 Vectors for a cheaper start), fed from an S3 corpus bucket with **metadata sidecar files** per document (doc_type, owner, version, effective_date, scope). Ingestion is automated:

1. **SCPs** — EventBridge-scheduled Lambda calls AWS Organizations APIs (`ListPolicies`, `DescribePolicy`) in the management account, writes normalized JSON + a plain-English rendering of each SCP to S3. (Plain-English rendering matters: raw SCP JSON embeds poorly; a one-time model pass that explains each statement dramatically improves retrieval quality.)
2. **Security policies & standards** — synced from their source of truth (SharePoint/Confluence/Git) on schedule or webhook.
3. **Custom WA lenses** — lens JSON pulled via WA Tool `GetLens` / export, plus the official lens PDFs/whitepapers.
4. **Golden patterns** — CPE's approved CDK/Terraform modules and reference architectures.

Each sync triggers a KB ingestion job (`StartIngestionJob`). Documents carry version metadata so answers can cite "Security Standard v3.2, §4.1".

**AgentCore Memory** stores session context (short-term) and long-term facts ("this team's workloads are in ap-south-1", "previous review of repo X had 4 open criticals") enabling review-over-review progress tracking.

### 3.4 Governance plane

**Bedrock Guardrails** wrap all model interactions: PII masking, denied topics, and — for policy Q&A — **Automated Reasoning checks** (GA since August 2025), which mathematically verify that statements the model makes about encoded policies are consistent with those policies, rather than plausible-sounding hallucinations. Encode your highest-stakes rules (e.g., data residency, public-exposure rules) as an Automated Reasoning policy so the assistant provably can't misstate them. **AgentCore Observability** emits OTEL traces of every agent step, tool call, and retrieval to CloudWatch — this is the audit trail. CloudTrail + KB retrieval logs complete compliance evidence. IAM boundaries: the agent's execution role is read-only against Organizations/WA Tool and scoped to the corpus bucket; Code Interpreter sessions are network-restricted to GitHub and package mirrors.

---

## 4. Data flow (repo review, end-to-end)

1. Developer signs in (Okta → JWT), submits `github.com/org/payments-service` + "review against our standards".
2. API Gateway → AgentCore Runtime; Identity validates the user; session starts; Supervisor classifies input → Repo Analyst.
3. Identity performs outbound OAuth to GitHub as the user; Code Interpreter clones the repo, runs checkov/cfn-lint/semgrep; Repo Analyst emits architecture manifest + raw findings.
4. Supervisor fans out (parallel LangGraph branches): Policy Evaluator (KB, filtered to SCP + security docs), WA Evaluator (KB, filtered to lenses), Docs Researcher (AWS Knowledge MCP) — each returns findings with citations.
5. Code Generator produces fixes/starter IaC from golden patterns; validates them in Code Interpreter.
6. Report Composer assembles the report; Guardrails (incl. Automated Reasoning on policy statements) screen the output; response streams back to the UI; optional milestone written to WA Tool; trace lands in CloudWatch.

The text and diagram paths are identical from step 4 onward — only the manifest producer differs.

---

## 5. Deep-dive design notes

**Model selection.** Claude Sonnet-class on Bedrock for evaluation/generation and vision (diagram reading); Haiku/Nova-class for classification and manifest normalization. Use the Converse API abstraction inside LangChain/LangGraph so models are swappable per node. Enable cross-region inference profiles for throughput.

**Chunking & retrieval.** Policies chunk poorly with naive fixed-size splitting. Use semantic or hierarchical chunking with section headers preserved; keep each SCP statement + its plain-English rendering as one chunk. Retrieval always uses metadata filters set by the evaluator node — never let a WA-lens query pull chunks from HR policy PDFs. Start with 8–12 retrieved chunks and rerank.

**Manifest schema (the contract between all agents).** `components[] {service, config_hints, exposure}`, `connections[] {from, to, protocol, encrypted}`, `data_classes[]`, `regions[]`, `accounts[]`, `source {text|image|repo, confidence}`. Low-confidence extractions (blurry diagram, ambiguous text) are flagged and the report says so — the diagram path is assistive, not authoritative.

**Async & scale.** AgentCore Runtime gives session isolation and scales to zero — right shape for bursty internal traffic. A full repo review is minutes; the UI treats every request as a job with streamed progress. Load estimate for thousands of accounts: even at 500 reviews/day this is trivially within serverless limits; cost is dominated by model tokens, so the biggest lever is using the small model for classification and caching manifest extraction per repo commit SHA.

**Failure handling.** Each specialist is a graph node with retry + timeout; a failed specialist degrades the report ("WA evaluation unavailable") rather than failing the session. Scanner tools are pinned versions in the Code Interpreter image. KB ingestion jobs alarm on failure — stale policy corpus is a silent correctness bug, so surface corpus freshness ("policies as of 2026-08-15") in every report footer.

**Azure note.** The manifest schema is cloud-agnostic; a later Azure evaluator can consume the same manifests with an Azure policy corpus slice. Don't design for it now beyond keeping the manifest generic.

---

## 6. Phased delivery plan

**Phase 0 — Hackathon MVP (1–2 weeks).** Knowledge Base with a starter corpus (5–10 security policies, 1 custom lens, 20 SCPs rendered to English); single LangGraph agent on AgentCore Runtime handling text input + KB retrieval + report output; Guardrails on. Demo: "propose an architecture in text, get a cited compliance report." Fallback if AgentCore setup stalls: same KB behind a classic Bedrock Agent.

**Phase 1 — Diagram input.** Add the Diagram Analyst (Claude vision) and the manifest normalization; parallel evaluator fan-out.

**Phase 2 — Repo analysis.** AgentCore Identity + GitHub OAuth, Code Interpreter scanners, commit-SHA caching.

**Phase 3 — Generation & write-back.** Golden-pattern code generation with self-validation; WA Tool milestone write-back; Automated Reasoning policy for top-10 org rules.

**Phase 4 — Hardening.** Full ingestion automation (Organizations sync, Confluence sync), Memory-driven longitudinal reviews, Slack integration, usage analytics for CPE.

## 7. What I'd revisit as it grows

Whether OpenSearch Serverless costs justify moving from/to S3 Vectors at your corpus size; whether Strands vs LangGraph friction appears at complex-graph scale; whether classic Bedrock Agents' evolving feature set closes the orchestration gap (re-evaluate yearly); and whether diagram extraction accuracy warrants fine-tuning or a structured-diagram (draw.io XML) ingestion path instead of pixels — accepting the `.drawio` XML alongside the image is a cheap, high-accuracy win worth adding early.

---

## Sources

- [Amazon Bedrock AgentCore — Overview (AWS docs)](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/what-is-bedrock-agentcore.html)
- [Amazon Bedrock AgentCore is now generally available (AWS What's New)](https://aws.amazon.com/about-aws/whats-new/2025/10/amazon-bedrock-agentcore-available)
- [Introducing Amazon Bedrock AgentCore Gateway (AWS ML Blog)](https://aws.amazon.com/blogs/machine-learning/introducing-amazon-bedrock-agentcore-gateway-transforming-enterprise-ai-agent-tool-development/)
- [Bedrock Agents vs AgentCore + Strands (Cipher Projects, 2026)](https://www.cipherprojects.com/blog/posts/bedrock-agents-vs-agentcore-strands/)
- [AWS Strands vs LangGraph on Bedrock AgentCore (yopa.page, Feb 2026)](https://www.yopa.page/blog/2026-02-28-strands-vs-langgraph.html)
- [Amazon Bedrock Knowledge Bases (AWS)](https://aws.amazon.com/bedrock/knowledge-bases/)
- [AWS Knowledge MCP Server (awslabs)](https://awslabs.github.io/mcp/servers/aws-knowledge-mcp-server)
- [Automated Reasoning checks in Amazon Bedrock Guardrails (AWS docs)](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-automated-reasoning-checks.html)
- [Automated Reasoning checks GA (AWS What's New, Aug 2025)](https://aws.amazon.com/about-aws/whats-new/2025/08/automated-reasoning-checks-amazon-bedrock-guardrails)
- [AWS Well-Architected Tool API — GetLens / CreateLensVersion](https://docs.aws.amazon.com/wellarchitected/latest/APIReference/API_GetLens.html)
- [Custom Lens WA Hub — lens JSON templates (aws-samples)](https://github.com/aws-samples/custom-lens-wa-hub)

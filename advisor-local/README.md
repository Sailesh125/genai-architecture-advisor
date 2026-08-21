# CPE Architecture Advisor — Local Prototype (LangGraph + Claude + MCP)

Give it a plain-English request; it designs an AWS architecture **compliant
with your org controls**, then opens a **pull request** containing a
GitHub-rendered **Mermaid architecture diagram** and **CDK (Python) code**.

Controls it checks, and where they come from:

| Control | Source | Access |
|---|---|---|
| AWS Well-Architected guidance | AWS docs | AWS Knowledge MCP server (live, no auth) |
| SCP policies | `org-scp-policies` repo | GitHub MCP server |
| Wiz security controls | `org-wiz-policies` repo | GitHub MCP server |

Everything is MCP-based on purpose: when this moves to **Bedrock AgentCore**,
the same LangGraph app deploys unchanged — swap the model provider to Bedrock
and point the MCP client at AgentCore Gateway (see `.env.example`).

```
advisor-local/
├── run.py                 # CLI entry
├── advisor/
│   ├── config.py          # all env config
│   ├── model.py           # Claude factory: Anthropic API now, Bedrock later
│   ├── mcp_client.py      # GitHub + AWS Knowledge MCP wiring (fuzzy tool discovery)
│   ├── graph.py           # gather → design → generate → check → fix → publish
│   └── prompts.py
├── sample-repos/
│   ├── org-scp-policies/  # push this to github.com/<you>/org-scp-policies
│   └── org-wiz-policies/  # push this to github.com/<you>/org-wiz-policies
├── requirements.txt
└── .env.example
```

## Setup

**1. Install** (Python 3.11+)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

**2. Create the three GitHub repos** (as `Sailesh125`)

`org-scp-policies` and `org-wiz-policies` — push the matching folders from
`sample-repos/` (each is repo-root content). `advisor-output` — create empty
with a README (this is where PRs land; any real project repo works too).

```bash
cd sample-repos/org-scp-policies && git init -b main && git add -A \
  && git commit -m "sample SCPs" \
  && git push https://<TOKEN>@github.com/Sailesh125/org-scp-policies.git main
# repeat for org-wiz-policies
```

**3. Configure** — copy `.env.example` values into your shell:

```bash
export ANTHROPIC_API_KEY=sk-ant-...
export GITHUB_TOKEN=ghp_...        # PAT with repo scope
export GITHUB_OWNER=Sailesh125
export TARGET_REPO=advisor-output
```

**4. Run**

```bash
# safe first run: no PR, outputs to ./out/
python run.py --dry-run "Serverless REST API for customer orders storing PII"

# full run: opens a PR in advisor-output with docs/architecture.md + cdk/app.py
python run.py "Serverless REST API for customer orders storing PII"
```

## What a run does

1. **gather_controls** — reads every file in `org-scp-policies/policies/` and
   `org-wiz-policies/controls/` through the GitHub MCP server; asks a fast
   Claude for 2-3 search phrases and queries the AWS Knowledge MCP server for
   Well-Architected guidance.
2. **design** — Claude produces the architecture: decisions each citing the
   SCP / WIZ-id / WA source, plus a Mermaid diagram (renders natively on
   GitHub).
3. **generate_cdk** — single-file CDK v2 Python app; local syntax gate.
4. **check → fix** — a strict reviewer pass lists violations against the
   gathered controls; critical/high findings trigger one auto-repair, then
   re-check. Remaining findings are disclosed in the PR body, never hidden.
5. **publish** — via GitHub MCP: create branch → push
   `docs/architecture.md`, `cdk/app.py`, `cdk/requirements.txt` → open a PR
   whose body carries the compliance table and citations.

## Troubleshooting

`No MCP tool matching (...)`: the server's tool names are listed in the error
— adjust the `find()` keywords in `mcp_client.py` (one line). GitHub MCP 401:
check the PAT. AWS Knowledge MCP blocked by a corporate proxy: run with
`DISABLE_AWS_MCP=1` (WA checks are skipped and noted).

## Path to Bedrock AgentCore (later)

Set `ADVISOR_PROVIDER=bedrock` + a Bedrock model id (uncomment `langchain-aws`
in requirements); register the GitHub + AWS Knowledge MCP servers behind an
AgentCore **Gateway** and point both `*_MCP_URL` vars at it (Gateway then
handles the GitHub credential via AgentCore **Identity** instead of your PAT);
wrap `run.py`'s invoke in a `BedrockAgentCoreApp` entrypoint for **Runtime**.
The graph, prompts, and tools need no changes.

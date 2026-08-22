"""LangGraph pipeline — three input kinds, two publish modes.

  intake ──► analyze_text | analyze_diagram | analyze_repo
                       │
              gather_controls  (SCPs + Wiz via GitHub MCP,
                       │        Well-Architected via AWS Knowledge MCP)
                    design     (create — or UPDATE when diagram/repo given)
                       │
                generate_cdk ─► check ─► (fix once) ─► publish
                                                          │
                     repo given ──► change PR to that repo
                     no repo    ──► NEW private repo, files pushed to main
"""
from __future__ import annotations

import json
import re
from typing import Literal, TypedDict

from langgraph.graph import END, StateGraph

from advisor import config, observability as obs, prompts, tokenomics
from advisor.mcp_client import (
    Toolbox, gh_create_repo, gh_open_pr, gh_push_to_branch,
    gh_read_dir, gh_read_file, wa_search,
)
from advisor.model import cacheable_system, chat

TB: Toolbox | None = None  # set by the entrypoint after Toolbox().load()


# ------------------------------------------------------------- helpers ----
def _json_from(raw: str, fallback):
    s = raw.strip()
    if s.startswith("```"):
        s = s.split("```")[1]
        s = s[4:] if s.startswith("json") else s
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        start = min((i for i in (s.find("{"), s.find("[")) if i >= 0), default=-1)
        if start >= 0:
            try:
                return json.loads(s[start:])
            except json.JSONDecodeError:
                pass
        return fallback


def _code_from(raw: str) -> str:
    if "```" not in raw:
        return raw.strip()
    block = raw.split("```", 2)[1]
    nl = block.find("\n")
    if nl > -1 and len(block[:nl].split()) <= 1:
        block = block[nl + 1:]
    return block.strip()


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "design"


# --------------------------------------------------------------- state ----
class State(TypedDict, total=False):
    request: str
    image_b64: str
    image_s3_uri: str
    repo_url: str
    iac_language: str
    dry_run: bool
    # working
    analysis: dict           # normalized view of the input (any kind)
    scp_docs: dict[str, str]
    wiz_docs: dict[str, str]
    wa_notes: list[str]
    design: dict
    cdk_code: str
    violations: list[dict]
    fixed: bool
    pr_url: str
    out_files: dict[str, str]


# --------------------------------------------------------- intake nodes ---
async def analyze_text(state: State) -> State:
    # Text needs no extraction pass — the request itself feeds design.
    return {"analysis": {"input_kind": "text", "summary": state["request"]}}


async def analyze_diagram_node(state: State) -> State:
    from advisor.diagram import analyze_diagram

    with obs.span("intake.diagram",
                  source="s3" if state.get("image_s3_uri") else "base64"):
        analysis = analyze_diagram(
            state.get("image_b64", ""), state.get("image_s3_uri", ""),
            state.get("request", ""),
        )
    obs.log("intake.diagram.parsed",
            components=len(analysis.get("components", [])),
            confidence=analysis.get("confidence"))
    return {"analysis": analysis}


async def analyze_repo_node(state: State) -> State:
    from advisor.repo_intake import analyze_repo

    with obs.span("intake.repo", repo_url=state["repo_url"]):
        analysis = await analyze_repo(TB, state["repo_url"],
                                      state.get("request", ""))
    obs.log("intake.repo.parsed",
            components=len(analysis.get("components", [])),
            concerns=len(analysis.get("concerns", [])))
    return {"analysis": analysis}


# ------------------------------------------------------------ controls ----
async def gather_controls(state: State) -> State:
  with obs.span("stage.gather_controls"):
    scp_docs: dict[str, str] = {}
    wiz_docs: dict[str, str] = {}

    if config.LOCAL_POLICY_DIR:  # offline/sandbox testing
        import pathlib

        base = pathlib.Path(config.LOCAL_POLICY_DIR)
        for sub, sink in ((f"{config.SCP_REPO}/policies", scp_docs),
                          (f"{config.WIZ_REPO}/controls", wiz_docs)):
            for f in sorted((base / sub).glob("*")):
                if f.is_file():
                    sink[f.name] = tokenomics.clip(f.read_text(), "policy_doc")
        print(f"[controls] LOCAL mode: {len(scp_docs)} SCP, {len(wiz_docs)} Wiz")
        return {"scp_docs": scp_docs, "wiz_docs": wiz_docs, "wa_notes": []}

    for repo, folder, sink in (
        (config.SCP_REPO, "policies", scp_docs),
        (config.WIZ_REPO, "controls", wiz_docs),
    ):
        try:
            paths = [p for p in await gh_read_dir(TB, repo, folder)
                     if not p.endswith("/")][: config.MAX_POLICY_FILES]
            for p in paths:
                sink[p] = tokenomics.clip(await gh_read_file(TB, repo, p),
                                          "policy_doc")
            print(f"[controls] {repo}: {len(sink)} files")
        except Exception as e:  # noqa: BLE001
            print(f"[controls] WARNING: could not read {repo}: {e}")

    wa_notes: list[str] = []
    if not config.DISABLE_AWS_MCP:
        raw = chat([("system", prompts.WA_QUERY_PROMPT),
                    ("human", json.dumps(state.get("analysis", {}))[:2000])],
                   fast=True, max_tokens=300)
        for phrase in _json_from(raw, [])[:3]:
            note = await wa_search(TB, phrase)
            if note:
                wa_notes.append(tokenomics.clip(
                    f"### query: {phrase}\n{note}", "wa_note"))
        print(f"[controls] well-architected: {len(wa_notes)} results")

    obs.log("controls.gathered", scp=len(scp_docs), wiz=len(wiz_docs),
            wa=len(wa_notes))
    obs.metric("ControlsLoaded", len(scp_docs) + len(wiz_docs), "Count")
    return {"scp_docs": scp_docs, "wiz_docs": wiz_docs, "wa_notes": wa_notes}


def _controls_block(state: State) -> str:
    from advisor.cache import compress_controls  # tokenomics: compress once

    scp = compress_controls(state.get("scp_docs", {}))
    wiz = compress_controls(state.get("wiz_docs", {}))
    parts = ["# SCP policies (authoritative)"]
    for p, c in scp.items():
        parts.append(f"--- {p} ---\n{c}")
    parts.append("# Wiz security controls")
    for p, c in wiz.items():
        parts.append(f"--- {p} ---\n{c}")
    if state.get("wa_notes"):
        parts.append("# AWS Well-Architected guidance")
        parts += state["wa_notes"]
    return "\n\n".join(parts)[: tokenomics.CAPS["controls_block"]]


# ------------------------------------------------------- design & code ----
async def design(state: State) -> State:
    human = json.dumps(
        {"request": state.get("request", ""),
         "input_analysis": state.get("analysis", {})}, indent=1)
    with obs.span("stage.design",
                  input_kind=(state.get("analysis") or {}).get("input_kind"),
                  scp_docs=len(state.get("scp_docs", {})),
                  wiz_docs=len(state.get("wiz_docs", {})),
                  wa_notes=len(state.get("wa_notes", []))):
        raw = chat([cacheable_system(prompts.DESIGN_PROMPT,
                                     _controls_block(state)),
                    ("human", human)])
        d = _json_from(raw, {})
    obs.log("design.produced", title=d.get("title"),
            decisions=len(d.get("decisions", [])),
            has_mermaid=bool(d.get("mermaid")))
    print(f"[design] {d.get('title', '?')} — {len(d.get('decisions', []))} decisions")
    return {"design": d}


async def generate_cdk(state: State) -> State:
  with obs.span("stage.generate_cdk"):
    raw = chat([cacheable_system(prompts.CDK_PROMPT, _controls_block(state)),
                ("human", "Design:\n" + json.dumps(state["design"], indent=1))])
    code = _code_from(raw)
    try:
        compile(code, "app.py", "exec")
        print("[cdk] generated, syntax OK")
    except SyntaxError as e:
        print(f"[cdk] syntax error line {e.lineno}: {e.msg} — regenerating")
        raw = chat([cacheable_system(prompts.CDK_PROMPT, _controls_block(state)),
                    ("human", f"Previous attempt had a syntax error (line "
                              f"{e.lineno}: {e.msg}). Regenerate correctly.\n"
                              "Design:\n" + json.dumps(state["design"], indent=1))])
        code = _code_from(raw)
        obs.metric("CdkSyntaxRetries", 1, "Count")
    obs.log("cdk.generated", chars=len(code))
    return {"cdk_code": code}


async def check(state: State) -> State:
  with obs.span("stage.check", after_fix=bool(state.get("fixed"))):
    raw = chat([cacheable_system(prompts.CHECK_PROMPT, _controls_block(state)),
                ("human", "Design:\n" + json.dumps(state["design"], indent=1)
                          + "\n\nCDK code:\n```python\n"
                          + state["cdk_code"] + "\n```")])
    violations = _json_from(raw, [])
    violations = violations if isinstance(violations, list) else []
    by_sev: dict[str, int] = {}
    for v in violations:
        sev = (v.get("severity") or "unknown").lower()
        by_sev[sev] = by_sev.get(sev, 0) + 1
    for sev, n in by_sev.items():
        obs.metric("Violations", n, "Count", severity=sev)
    obs.log("check.complete", total=len(violations), by_severity=by_sev,
            after_fix=bool(state.get("fixed")))
    print(f"[check] {len(violations)} violation(s)")
    return {"violations": violations}


def _needs_fix(state: State) -> str:
    serious = [v for v in state.get("violations", [])
               if v.get("severity") in ("critical", "high")]
    return "fix" if serious and not state.get("fixed") else "publish"


async def fix(state: State) -> State:
  with obs.span("stage.fix", violations=len(state.get("violations", []))):
    obs.metric("AutoFixes", 1, "Count")
    raw = chat([
        cacheable_system(prompts.CDK_PROMPT, _controls_block(state)),
        ("human", "Design:\n" + json.dumps(state["design"], indent=1)),
        ("ai", f"```python\n{state['cdk_code']}\n```"),
        ("human", prompts.FIX_PROMPT + "\n\nViolations:\n"
                  + json.dumps(state["violations"], indent=1)),
    ])
    print("[fix] one repair pass applied, re-checking")
    return {"cdk_code": _code_from(raw), "fixed": True}


# -------------------------------------------------------------- publish ----
def _render_outputs(state: State) -> dict[str, str]:
    d = state["design"]
    arch = (f"# {d.get('title', 'Architecture')}\n\n{d.get('summary', '')}\n\n"
            "```mermaid\n" + d.get("mermaid", "graph TB\n  A[missing]") + "\n```\n\n"
            "## Decisions\n\n"
            + "\n".join(f"- **{x.get('decision')}** — {x.get('rationale')} "
                        f"(controls: {', '.join(x.get('controls', []))})"
                        for x in d.get("decisions", [])))
    if d.get("changes_from_existing"):
        arch += ("\n\n## Changes from the existing architecture\n\n"
                 + "\n".join(f"- {c}" for c in d["changes_from_existing"]))
    return {
        "docs/architecture.md": arch + "\n",
        "cdk/app.py": state["cdk_code"],
        "cdk/requirements.txt": "aws-cdk-lib>=2.150\nconstructs>=10.0\n",
    }


async def publish(state: State) -> State:
  analysis0 = state.get("analysis") or {}
  with obs.span("stage.publish",
                mode="pr" if analysis0.get("input_kind") == "repo" else "new_repo",
                dry_run=bool(state.get("dry_run"))):
    d = state["design"]
    files = _render_outputs(state)
    body = chat([("system", prompts.PR_BODY_PROMPT),
                 ("human", json.dumps({"design": d,
                                       "violations": state.get("violations", []),
                                       "request": state.get("request", "")},
                                      indent=1))],
                fast=True, max_tokens=2000)
    title = f"Advisor: {d.get('title', 'generated architecture')}"

    if state.get("dry_run"):
        import pathlib

        out = pathlib.Path("out")
        for p, c in files.items():
            f = out / p
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(c)
        (out / "PR_BODY.md").write_text(body)
        print(f"[publish] DRY RUN — wrote {len(files) + 1} files to ./out/")
        return {"out_files": files, "pr_url": "(dry run)"}

    analysis = state.get("analysis", {})
    if analysis.get("input_kind") == "repo":
        # Change PR against the repo that was given as input.
        owner = analysis.get("repo_owner", config.GITHUB_OWNER)
        repo = analysis.get("repo_name", "")
        branch = f"advisor/{_slug(d.get('title', 'update'))}"
        await gh_push_to_branch(TB, owner, repo, branch, files, title,
                                from_branch=config.TARGET_BASE_BRANCH)
        pr_url = await gh_open_pr(TB, owner, repo, branch,
                                  config.TARGET_BASE_BRANCH, title, body)
        print(f"[publish] change PR on {owner}/{repo}: {pr_url}")
        return {"out_files": files, "pr_url": pr_url}

    # No repo in the input: create a fresh private repo and push to main.
    name = f"advisor-{_slug(d.get('title', state.get('request', 'design')))}"
    url = await gh_create_repo(TB, name, d.get("summary", "")[:300])
    files["README.md"] = (f"# {d.get('title', name)}\n\n{body}\n\n"
                          "See `docs/architecture.md` for the diagram and "
                          "`cdk/` for the deployable code.\n")
    await gh_push_to_branch(TB, config.GITHUB_OWNER, name,
                            config.TARGET_BASE_BRANCH, files, title)
    print(f"[publish] new repo: {url}")
    return {"out_files": files, "pr_url": url}


# --------------------------------------------------------------- graph ----
def _route_intake(
    state: State,
) -> Literal["analyze_diagram_node", "analyze_repo_node", "analyze_text"]:
    if state.get("image_b64") or state.get("image_s3_uri"):
        return "analyze_diagram_node"
    if state.get("repo_url"):
        return "analyze_repo_node"
    return "analyze_text"


async def intake(state: State) -> State:
    tokenomics.METER.reset()  # fresh budget per run
    return {}


def build_graph():
    g = StateGraph(State)
    g.add_node("intake", intake)
    g.add_node("analyze_text", analyze_text)
    g.add_node("analyze_diagram_node", analyze_diagram_node)
    g.add_node("analyze_repo_node", analyze_repo_node)
    g.add_node("gather_controls", gather_controls)
    g.add_node("design", design)
    g.add_node("generate_cdk", generate_cdk)
    g.add_node("check", check)
    g.add_node("fix", fix)
    g.add_node("publish", publish)

    g.set_entry_point("intake")
    g.add_conditional_edges("intake", _route_intake)
    for n in ("analyze_text", "analyze_diagram_node", "analyze_repo_node"):
        g.add_edge(n, "gather_controls")
    g.add_edge("gather_controls", "design")
    g.add_edge("design", "generate_cdk")
    g.add_edge("generate_cdk", "check")
    g.add_conditional_edges("check", _needs_fix, {"fix": "fix", "publish": "publish"})
    g.add_edge("fix", "check")
    g.add_edge("publish", END)
    return g.compile()

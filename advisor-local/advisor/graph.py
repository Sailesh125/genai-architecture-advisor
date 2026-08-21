"""LangGraph pipeline — local prototype (portable to Bedrock AgentCore as-is).

    gather_controls ─► design ─► generate_cdk ─► check ─► (fix once) ─► publish
        │ SCPs + Wiz via GitHub MCP                                        │
        │ Well-Architected via AWS Knowledge MCP              PR via GitHub MCP
"""
from __future__ import annotations

import json
import re
from typing import TypedDict

from langgraph.graph import END, StateGraph

from advisor import config, prompts
from advisor.mcp_client import Toolbox, gh_publish, gh_read_dir, gh_read_file, wa_search
from advisor.model import cacheable_system, make_llm, text_of

TB: Toolbox | None = None  # set by run.py after Toolbox().load()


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
    dry_run: bool
    scp_docs: dict[str, str]      # path -> content
    wiz_docs: dict[str, str]
    wa_notes: list[str]
    design: dict
    cdk_code: str
    violations: list[dict]
    fixed: bool
    pr_url: str
    out_files: dict[str, str]


# --------------------------------------------------------------- nodes ----
async def gather_controls(state: State) -> State:
    scp_docs: dict[str, str] = {}
    wiz_docs: dict[str, str] = {}

    if config.LOCAL_POLICY_DIR:  # offline/sandbox mode: policies from disk
        import pathlib

        base = pathlib.Path(config.LOCAL_POLICY_DIR)
        for sub, sink in ((f"{config.SCP_REPO}/policies", scp_docs),
                          (f"{config.WIZ_REPO}/controls", wiz_docs)):
            for f in sorted((base / sub).glob("*")):
                if f.is_file():
                    sink[f.name] = f.read_text()[:8000]
        print(f"[controls] LOCAL mode: {len(scp_docs)} SCP files, "
              f"{len(wiz_docs)} Wiz files from {base}")
        return {"scp_docs": scp_docs, "wiz_docs": wiz_docs, "wa_notes": []}

    for repo, folder, sink in (
        (config.SCP_REPO, "policies", scp_docs),
        (config.WIZ_REPO, "controls", wiz_docs),
    ):
        try:
            paths = (await gh_read_dir(TB, repo, folder))[: config.MAX_POLICY_FILES]
            for p in paths:
                sink[p] = (await gh_read_file(TB, repo, p))[:8000]
            print(f"[controls] {repo}: {len(sink)} files")
        except Exception as e:  # noqa: BLE001
            print(f"[controls] WARNING: could not read {repo}: {e}")

    wa_notes: list[str] = []
    if not config.DISABLE_AWS_MCP:
        resp = make_llm(fast=True, max_tokens=300).invoke(
            [("system", prompts.WA_QUERY_PROMPT), ("human", state["request"])]
        )
        for phrase in _json_from(text_of(resp), [])[:3]:
            note = await wa_search(TB, phrase)
            if note:
                wa_notes.append(f"### query: {phrase}\n{note}")
        print(f"[controls] well-architected: {len(wa_notes)} search results")

    return {"scp_docs": scp_docs, "wiz_docs": wiz_docs, "wa_notes": wa_notes}


def _controls_block(state: State) -> str:
    from advisor.cache import compress_controls  # cost: shrink policy text once

    scp = compress_controls(state.get("scp_docs", {}))
    wiz = compress_controls(state.get("wiz_docs", {}))
    parts = ["# SCP policies (authoritative)"]
    for p, c in scp.items():
        parts.append(f"--- {p} ---\n{c}")
    parts.append("# Wiz security controls")
    for p, c in wiz.items():
        parts.append(f"--- {p} ---\n{c}")
    if state.get("wa_notes"):
        parts.append("# AWS Well-Architected guidance (from AWS Knowledge MCP)")
        parts += state["wa_notes"]
    return "\n\n".join(parts)[:150_000]


async def design(state: State) -> State:
    resp = make_llm().invoke(
        [
            cacheable_system(prompts.DESIGN_PROMPT, _controls_block(state)),
            ("human", f"Request: {state['request']}"),
        ]
    )
    d = _json_from(text_of(resp), {})
    print(f"[design] {d.get('title', '?')} — {len(d.get('decisions', []))} decisions")
    return {"design": d}


async def generate_cdk(state: State) -> State:
    resp = make_llm().invoke(
        [
            cacheable_system(prompts.CDK_PROMPT, _controls_block(state)),
            ("human", "Design:\n" + json.dumps(state["design"], indent=1)),
        ]
    )
    code = _code_from(text_of(resp))
    try:  # cheap local syntax gate before any push
        compile(code, "app.py", "exec")
        print("[cdk] generated, syntax OK")
    except SyntaxError as e:
        print(f"[cdk] syntax error line {e.lineno}: {e.msg} — requesting fix")
        resp = make_llm().invoke(
            [("system", prompts.CDK_PROMPT),
             ("human", f"Your previous code had a syntax error (line {e.lineno}: "
                       f"{e.msg}). Regenerate correctly.\n\nDesign:\n"
                       + json.dumps(state["design"], indent=1))]
        )
        code = _code_from(text_of(resp))
    return {"cdk_code": code}


async def check(state: State) -> State:
    resp = make_llm().invoke(
        [
            cacheable_system(prompts.CHECK_PROMPT, _controls_block(state)),
            ("human", "Design:\n" + json.dumps(state["design"], indent=1)
                      + "\n\nCDK code:\n```python\n" + state["cdk_code"] + "\n```"),
        ]
    )
    violations = _json_from(text_of(resp), [])
    violations = violations if isinstance(violations, list) else []
    print(f"[check] {len(violations)} violation(s)")
    return {"violations": violations}


def _needs_fix(state: State) -> str:
    serious = [v for v in state.get("violations", [])
               if v.get("severity") in ("critical", "high")]
    return "fix" if serious and not state.get("fixed") else "publish"


async def fix(state: State) -> State:
    resp = make_llm().invoke(
        [
            cacheable_system(prompts.CDK_PROMPT, _controls_block(state)),
            ("human", "Design:\n" + json.dumps(state["design"], indent=1)),
            ("ai", f"```python\n{state['cdk_code']}\n```"),
            ("human", prompts.FIX_PROMPT + "\n\nViolations:\n"
                      + json.dumps(state["violations"], indent=1)),
        ]
    )
    print("[fix] applied one repair pass, re-checking")
    return {"cdk_code": _code_from(text_of(resp)), "fixed": True}


async def publish(state: State) -> State:
    d = state["design"]
    arch_md = (
        f"# {d.get('title', 'Architecture')}\n\n{d.get('summary', '')}\n\n"
        "```mermaid\n" + d.get("mermaid", "graph TB\n  A[missing]") + "\n```\n\n"
        "## Decisions\n\n"
        + "\n".join(
            f"- **{x.get('decision')}** — {x.get('rationale')} "
            f"(controls: {', '.join(x.get('controls', []))})"
            for x in d.get("decisions", [])
        )
        + "\n"
    )
    files = {
        "docs/architecture.md": arch_md,
        "cdk/app.py": state["cdk_code"],
        "cdk/requirements.txt": "aws-cdk-lib>=2.150\nconstructs>=10.0\n",
    }

    body_resp = make_llm(fast=True, max_tokens=2000).invoke(
        [("system", prompts.PR_BODY_PROMPT),
         ("human", json.dumps({"design": d, "violations": state.get("violations", []),
                               "request": state["request"]}, indent=1))]
    )
    title = f"Advisor: {d.get('title', 'generated architecture')}"

    if state.get("dry_run"):
        import pathlib

        out = pathlib.Path("out")
        for p, c in files.items():
            f = out / p
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(c)
        (out / "PR_BODY.md").write_text(text_of(body_resp))
        print(f"[publish] DRY RUN — wrote {len(files) + 1} files to ./out/")
        return {"out_files": files, "pr_url": "(dry run)"}

    branch = f"advisor/{_slug(d.get('title', state['request']))}"
    pr_url = await gh_publish(TB, branch, files, title, text_of(body_resp))
    print(f"[publish] PR: {pr_url}")
    return {"out_files": files, "pr_url": pr_url}


# --------------------------------------------------------------- graph ----
def build_graph():
    g = StateGraph(State)
    g.add_node("gather_controls", gather_controls)
    g.add_node("design", design)
    g.add_node("generate_cdk", generate_cdk)
    g.add_node("check", check)
    g.add_node("fix", fix)
    g.add_node("publish", publish)

    g.set_entry_point("gather_controls")
    g.add_edge("gather_controls", "design")
    g.add_edge("design", "generate_cdk")
    g.add_edge("generate_cdk", "check")
    g.add_conditional_edges("check", _needs_fix, {"fix": "fix", "publish": "publish"})
    g.add_edge("fix", "check")
    g.add_edge("publish", END)
    return g.compile()

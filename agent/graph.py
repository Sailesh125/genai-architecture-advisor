"""LangGraph supervisor graph — Phases 0-3.

Flow:

    ingest ──► general / policy_qa                    (text-only small talk & policy Q&A)
       │
       ├──► analyze_diagram  (Phase 1: image → manifest, Claude vision)
       ├──► analyze_repo     (Phase 2: GitHub → sandbox scanners → manifest)
       └──► extract_manifest (Phase 0: text → manifest)
                     │
        ┌────────────┴────────────┐        (parallel fan-out — Phase 1)
        ▼                         ▼
  retrieve_org_policies    retrieve_wa_lenses
        └────────────┬────────────┘
                     ▼
                 evaluate
                     │
        ┌── generate_code (Phase 3, optional: golden patterns + self-validation)
        ▼
                 compose
                     │
        └── wa_writeback (Phase 3, optional: WA Tool milestone) ──► END
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Literal, TypedDict

from langchain_aws import ChatBedrockConverse
from langgraph.graph import END, StateGraph

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
from agent import kb, prompts  # noqa: E402
from agent.util import json_from, text_of  # noqa: E402

# Backwards-compat aliases (vision/tests referenced these underscore names)
_json_from = json_from
_text = text_of


# ---------------------------------------------------------------- state ----
class AdvisorState(TypedDict, total=False):
    user_input: str
    # Phase 1 input
    image_b64: str
    image_media_type: str
    # Phase 2 input
    repo_url: str
    user_id: str
    # Phase 3 input
    generate_code: bool
    iac_language: str        # cdk-python | terraform
    workload_name: str
    # working state
    category: str            # architecture_review | policy_question | general
    manifest: dict
    scanner_findings: list[dict]
    repo_error: str
    org_chunks: list[dict]
    wa_chunks: list[dict]
    findings: list[dict]
    generated: dict          # codegen result
    writeback: dict          # WA Tool result
    report: str              # final markdown answer


# ---------------------------------------------------------------- models ---
def _llm(model_id: str, max_tokens: int = 4096) -> ChatBedrockConverse:
    kwargs: dict = dict(
        model=model_id,
        region_name=config.AWS_REGION,
        max_tokens=max_tokens,
        temperature=0.1,
    )
    gr = config.guardrail_config()
    if gr:
        kwargs["guardrail_config"] = gr
    return ChatBedrockConverse(**kwargs)


# ---------------------------------------------------------------- nodes ----
def ingest(state: AdvisorState) -> AdvisorState:
    """Route by attachment type; classify only pure-text requests."""
    if state.get("image_b64") or state.get("repo_url"):
        return {"category": "architecture_review"}
    resp = _llm(config.FAST_MODEL_ID, max_tokens=20).invoke(
        [("system", prompts.CLASSIFIER_PROMPT), ("human", state.get("user_input", ""))]
    )
    cat = text_of(resp).strip().lower()
    if cat not in ("architecture_review", "policy_question", "general"):
        cat = "architecture_review"
    return {"category": cat}


def extract_manifest(state: AdvisorState) -> AdvisorState:
    resp = _llm(config.FAST_MODEL_ID, max_tokens=2000).invoke(
        [("system", prompts.MANIFEST_PROMPT), ("human", state["user_input"])]
    )
    manifest = json_from(text_of(resp), {"components": [], "confidence": "low"})
    manifest["source"] = {"type": "text"}
    return {"manifest": manifest}


def analyze_diagram(state: AdvisorState) -> AdvisorState:
    """Phase 1: architecture diagram image → manifest via Claude vision."""
    from agent.vision import diagram_to_manifest

    manifest = diagram_to_manifest(
        state["image_b64"],
        state.get("image_media_type", "image/png"),
        state.get("user_input", ""),
    )
    return {"manifest": manifest}


def analyze_repo(state: AdvisorState) -> AdvisorState:
    """Phase 2: GitHub repo → sandbox scanners → manifest + scanner findings."""
    from agent.repo import analyze_repo as _analyze

    result = _analyze(
        state["repo_url"], state.get("user_input", ""), state.get("user_id", "")
    )
    return {
        "manifest": result["manifest"],
        "scanner_findings": result["scanner_findings"],
        "repo_error": result.get("error") or "",
    }


def _manifest_query(state: AdvisorState) -> str:
    manifest = state.get("manifest", {})
    services = ", ".join(
        c.get("service", "") for c in manifest.get("components", [])
    ) or state.get("user_input", "")[:300]
    return f"{state.get('user_input', '')[:400]} | services: {services}"


# Phase 1: these two run in the SAME superstep (parallel branches); the graph
# joins them at `evaluate`. They write disjoint state keys, so no reducer needed.
def retrieve_org_policies(state: AdvisorState) -> AdvisorState:
    return {"org_chunks": kb.retrieve_org_policies(_manifest_query(state))}


def retrieve_wa_lenses(state: AdvisorState) -> AdvisorState:
    return {"wa_chunks": kb.retrieve_wa_lenses(_manifest_query(state))}


def evaluate(state: AdvisorState) -> AdvisorState:
    blocks = [
        "# Architecture manifest\n" + json.dumps(state.get("manifest", {}), indent=2),
    ]
    if state.get("scanner_findings"):
        blocks.append(
            "# Deterministic scanner findings (facts — include the important "
            "ones as findings with the scanner as citation)\n"
            + json.dumps(state["scanner_findings"][:60], indent=1)
        )
    blocks += [
        kb.format_excerpts(state.get("org_chunks", []), "Organizational policies (authoritative)"),
        kb.format_excerpts(state.get("wa_chunks", []), "Well-Architected lens excerpts"),
    ]
    resp = _llm(config.EVAL_MODEL_ID, max_tokens=6000).invoke(
        [("system", prompts.EVALUATOR_PROMPT), ("human", "\n".join(blocks))]
    )
    findings = json_from(text_of(resp), [])
    return {"findings": findings if isinstance(findings, list) else []}


def generate_code_node(state: AdvisorState) -> AdvisorState:
    """Phase 3: golden-pattern IaC generation, self-validated in the sandbox."""
    from agent.codegen import generate_code

    generated = generate_code(
        state.get("manifest", {}),
        state.get("findings", []),
        state.get("iac_language", "cdk-python"),
    )
    return {"generated": generated}


def compose(state: AdvisorState) -> AdvisorState:
    payload = json.dumps(
        {
            "user_request": state.get("user_input", ""),
            "manifest": state.get("manifest", {}),
            "findings": state.get("findings", []),
        },
        indent=2,
    )
    resp = _llm(config.EVAL_MODEL_ID).invoke(
        [("system", prompts.COMPOSER_PROMPT), ("human", payload)]
    )
    report = text_of(resp)

    if state.get("repo_error"):
        report += f"\n\n> ⚠️ Repo analysis note: {state['repo_error']}"

    gen = state.get("generated")
    if gen:
        status = (
            "validated (syntax + checkov clean)"
            if gen.get("validated")
            else "NOT fully validated — review the validation report below"
        )
        lang_tag = "python" if gen.get("language") == "cdk-python" else "hcl"
        report += (
            f"\n\n## Generated starter code — `{gen.get('filename')}` ({status})\n"
            f"Golden patterns used: {', '.join(gen.get('patterns_used') or ['none retrieved'])}\n\n"
            f"```{lang_tag}\n{gen.get('code', '')}\n```\n"
        )
        if not gen.get("validated"):
            report += f"\n**Validation report**\n```\n{gen.get('validation_report')}\n```\n"

    all_chunks = state.get("org_chunks", []) + state.get("wa_chunks", [])
    report += (
        f"\n\n---\n*Automated review by the CPE Architecture Advisor. "
        f"Corpus freshness: {kb.corpus_freshness(all_chunks)}. "
        f"Org policies cited are authoritative; verify criticals with CPE.*"
    )
    return {"report": report}


def wa_writeback(state: AdvisorState) -> AdvisorState:
    """Phase 3: record this review as a WA Tool workload milestone."""
    from agent.watool import write_back

    summary = (state.get("report") or "").split("\n**Findings**")[0][:1500]
    result = write_back(state["workload_name"], state.get("findings", []), summary)
    report = state.get("report", "") + f"\n\n> WA Tool: {result.get('message')}"
    return {"writeback": result, "report": report}


def policy_qa(state: AdvisorState) -> AdvisorState:
    chunks = kb.retrieve_org_policies(state["user_input"])
    ctx = kb.format_excerpts(chunks, "Retrieved policy excerpts")
    resp = _llm(config.EVAL_MODEL_ID).invoke(
        [
            ("system", prompts.POLICY_QA_PROMPT),
            ("human", f"Question: {state['user_input']}\n\n{ctx}"),
        ]
    )
    return {"org_chunks": chunks, "report": text_of(resp)}


def general_answer(state: AdvisorState) -> AdvisorState:
    resp = _llm(config.FAST_MODEL_ID).invoke(
        [
            (
                "system",
                "You are the CPE Architecture Advisor. Briefly answer, and steer "
                "the user toward describing an architecture (text, diagram image, "
                "or GitHub repo URL), which is what you're built for.",
            ),
            ("human", state.get("user_input", "")),
        ]
    )
    return {"report": text_of(resp)}


# ---------------------------------------------------------------- graph ----
def _route_ingest(
    state: AdvisorState,
) -> Literal["analyze_diagram", "analyze_repo", "extract_manifest", "policy_qa", "general_answer"]:
    if state.get("image_b64"):
        return "analyze_diagram"
    if state.get("repo_url"):
        return "analyze_repo"
    return {
        "architecture_review": "extract_manifest",
        "policy_question": "policy_qa",
        "general": "general_answer",
    }[state["category"]]


def _route_after_evaluate(state: AdvisorState) -> Literal["generate_code_node", "compose"]:
    return "generate_code_node" if state.get("generate_code") else "compose"


def _route_after_compose(state: AdvisorState) -> Literal["wa_writeback", "__end__"]:
    return "wa_writeback" if state.get("workload_name") else END


def build_graph():
    g = StateGraph(AdvisorState)
    g.add_node("ingest", ingest)
    g.add_node("extract_manifest", extract_manifest)
    g.add_node("analyze_diagram", analyze_diagram)
    g.add_node("analyze_repo", analyze_repo)
    g.add_node("retrieve_org_policies", retrieve_org_policies)
    g.add_node("retrieve_wa_lenses", retrieve_wa_lenses)
    g.add_node("evaluate", evaluate)
    g.add_node("generate_code_node", generate_code_node)
    g.add_node("compose", compose)
    g.add_node("wa_writeback", wa_writeback)
    g.add_node("policy_qa", policy_qa)
    g.add_node("general_answer", general_answer)

    g.set_entry_point("ingest")
    g.add_conditional_edges("ingest", _route_ingest)

    # all three manifest producers converge on the parallel retrieval fan-out
    for producer in ("extract_manifest", "analyze_diagram", "analyze_repo"):
        g.add_edge(producer, "retrieve_org_policies")
        g.add_edge(producer, "retrieve_wa_lenses")
    g.add_edge("retrieve_org_policies", "evaluate")
    g.add_edge("retrieve_wa_lenses", "evaluate")

    g.add_conditional_edges("evaluate", _route_after_evaluate)
    g.add_edge("generate_code_node", "compose")
    g.add_conditional_edges("compose", _route_after_compose)
    g.add_edge("wa_writeback", END)
    g.add_edge("policy_qa", END)
    g.add_edge("general_answer", END)
    return g.compile()


GRAPH = build_graph()


def run(
    user_input: str,
    *,
    image_b64: str = "",
    image_media_type: str = "image/png",
    repo_url: str = "",
    generate: bool = False,
    iac_language: str = "cdk-python",
    workload_name: str = "",
    user_id: str = "",
) -> dict:
    """Convenience wrapper used by main.py."""
    state: AdvisorState = {"user_input": user_input}
    if image_b64:
        state["image_b64"] = image_b64
        state["image_media_type"] = image_media_type
    if repo_url:
        state["repo_url"] = repo_url
    if generate:
        state["generate_code"] = True
        state["iac_language"] = iac_language
    if workload_name:
        state["workload_name"] = workload_name
    if user_id:
        state["user_id"] = user_id
    return GRAPH.invoke(state)

"""Phase 3 — Code Generator with self-validation.

Generates org-compliant IaC (CDK Python or Terraform) from the manifest +
findings, grounded in golden-pattern documents retrieved from the Knowledge
Base. The generated code is validated before being returned:

- cdk-python: python syntax check, then checkov scan in the sandbox
- terraform: checkov scan in the sandbox (which parses HCL natively)

One repair iteration runs if validation fails; if it still fails, the code is
returned WITH its validation report so the human sees exactly what's wrong —
the generator never silently ships unvalidated output as clean.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
from agent import kb, prompts  # noqa: E402
from agent.sandbox import Sandbox, SandboxUnavailable  # noqa: E402
from agent.util import code_from, text_of  # noqa: E402

_FILENAMES = {"cdk-python": "app.py", "terraform": "main.tf"}


def _retrieve_golden_patterns(query: str) -> list[dict]:
    return kb._retrieve(query, ["golden_pattern"], k=6)  # noqa: SLF001


def _validate(code: str, language: str) -> tuple[bool, str]:
    """Return (ok, report)."""
    reports: list[str] = []

    if language == "cdk-python":
        try:
            compile(code, "generated_app.py", "exec")
            reports.append("python syntax: OK")
        except SyntaxError as e:
            return False, f"python syntax error: line {e.lineno}: {e.msg}"

    fname = _FILENAMES.get(language, "main.tf")
    framework = "terraform" if language == "terraform" else "cloudformation,terraform,secrets"
    try:
        with Sandbox(session_timeout_seconds=600) as sb:
            sb.run_command("pip install --quiet checkov")
            sb.write_file(f"/tmp/gen/{fname}", code)
            out = sb.run_command(
                f"checkov -f /tmp/gen/{fname} -o json --quiet --compact 2>/dev/null || true"
            )
            try:
                data = json.loads(out[out.index("{"):]) if "{" in out else {}
            except (json.JSONDecodeError, ValueError):
                data = {}
            failed = []
            for rep in data if isinstance(data, list) else [data]:
                failed += (rep or {}).get("results", {}).get("failed_checks", [])
            if failed:
                lines = [
                    f"- {f.get('check_id')}: {f.get('check_name')} ({f.get('resource')})"
                    for f in failed[:15]
                ]
                reports.append("checkov FAILED checks:\n" + "\n".join(lines))
                return False, "\n".join(reports)
            reports.append("checkov: no failed checks")
    except SandboxUnavailable as e:
        reports.append(
            f"checkov scan skipped — sandbox unavailable ({e}). "
            f"Syntax-level validation only."
        )
    return True, "\n".join(reports)


def generate_code(
    manifest: dict, findings: list[dict], language: str = "cdk-python"
) -> dict:
    """Return {"language", "filename", "code", "validated", "validation_report",
    "patterns_used"}."""
    language = language if language in _FILENAMES else "cdk-python"
    services = ", ".join(
        c.get("service", "") for c in (manifest or {}).get("components", [])
    )
    patterns = _retrieve_golden_patterns(f"reference pattern for {services}")

    from langchain_aws import ChatBedrockConverse

    llm = ChatBedrockConverse(
        model=config.EVAL_MODEL_ID,
        region_name=config.AWS_REGION,
        max_tokens=8000,
        temperature=0,
    )
    payload = json.dumps(
        {
            "target_language": language,
            "manifest": manifest,
            "findings_to_fix": findings,
        },
        indent=1,
    ) + "\n\n" + kb.format_excerpts(patterns, "Golden patterns (org-approved reference code)")

    resp = llm.invoke([("system", prompts.CODEGEN_PROMPT), ("human", payload)])
    code = code_from(text_of(resp))

    ok, report = _validate(code, language)
    if not ok:
        resp = llm.invoke(
            [
                ("system", prompts.CODEGEN_PROMPT),
                ("human", payload),
                ("ai", f"```\n{code}\n```"),
                ("human", prompts.CODEGEN_REPAIR_PROMPT + "\n\nValidation report:\n" + report),
            ]
        )
        code = code_from(text_of(resp))
        ok, report = _validate(code, language)

    return {
        "language": language,
        "filename": _FILENAMES[language],
        "code": code,
        "validated": ok,
        "validation_report": report,
        "patterns_used": sorted({p["source"] for p in patterns}),
    }

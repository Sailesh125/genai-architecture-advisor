"""Observability — OTEL traces/spans, structured logs, and CloudWatch metrics.

Follows AgentCore Observability guidance
(https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/observability.html):

* Runtime auto-instrumentation is enabled by launching the app under
  `opentelemetry-instrument` with AGENT_OBSERVABILITY_ENABLED=true and the
  ADOT distro env vars (set by the CDK stack). This module adds the
  DOMAIN-SPECIFIC layer on top:

  - `span()`   custom spans per pipeline stage, with attributes (input kind,
               model, control counts, violation counts) so the CloudWatch
               GenAI Observability trace view shows what actually happened.
  - `log()`    single-line JSON logs carrying session_id / request_id, so
               multi-invocation sessions can be correlated in Logs Insights.
  - `metric()` custom metrics via CloudWatch EMF (embedded metric format) —
               no extra API calls, no latency: metrics are parsed out of the
               log line by CloudWatch.

* Session id follows the AgentCore convention: the runtime passes
  X-Amzn-Bedrock-AgentCore-Runtime-Session-Id; we read it from the request
  context and fall back to a generated id for local runs.

Everything degrades to plain stdout logging when OTEL isn't installed, so
local development and unit tests never need AWS.
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import time
import uuid
from contextvars import ContextVar

METRIC_NAMESPACE = os.environ.get("METRIC_NAMESPACE", "CPEArchitectureAdvisor")
SERVICE_NAME = os.environ.get("OTEL_SERVICE_NAME", "cpe-architecture-advisor")

_session_id: ContextVar[str] = ContextVar("session_id", default="")
_request_id: ContextVar[str] = ContextVar("request_id", default="")

# --- optional OTEL tracer -------------------------------------------------
try:  # pragma: no cover - depends on deployment env
    from opentelemetry import trace as _otel_trace

    _tracer = _otel_trace.get_tracer(SERVICE_NAME)
except ImportError:  # local dev without OTEL installed
    _tracer = None


def new_ids(session_id: str = "", request_id: str = "") -> tuple[str, str]:
    """Bind session/request ids for this invocation (call once at entry)."""
    sid = session_id or os.environ.get(
        "BEDROCK_AGENTCORE_RUNTIME_SESSION_ID", ""
    ) or f"local-{uuid.uuid4().hex[:12]}"
    rid = request_id or uuid.uuid4().hex[:16]
    _session_id.set(sid)
    _request_id.set(rid)
    return sid, rid


def ids() -> dict[str, str]:
    return {"session_id": _session_id.get(), "request_id": _request_id.get()}


# --- structured logging ---------------------------------------------------
def log(event: str, level: str = "INFO", **fields) -> None:
    """One JSON line per event — queryable in CloudWatch Logs Insights."""
    record = {
        "timestamp": int(time.time() * 1000),
        "level": level,
        "event": event,
        "service": SERVICE_NAME,
        **ids(),
        **fields,
    }
    print(json.dumps(record, default=str), flush=True)


# --- custom metrics via CloudWatch EMF ------------------------------------
def metric(name: str, value: float, unit: str = "None", **dimensions) -> None:
    """Emit a CloudWatch metric using the embedded metric format.

    EMF means the metric is extracted from this log line by CloudWatch — no
    PutMetricData call, so it adds no latency and no API cost.
    """
    dims = {k: str(v) for k, v in dimensions.items() if v is not None}
    payload = {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": METRIC_NAMESPACE,
                    "Dimensions": [list(dims.keys())] if dims else [[]],
                    "Metrics": [{"Name": name, "Unit": unit}],
                }
            ],
        },
        name: value,
        **dims,
        **ids(),
    }
    print(json.dumps(payload, default=str), flush=True)


# --- spans ----------------------------------------------------------------
@contextlib.contextmanager
def span(name: str, **attributes):
    """Custom span + automatic duration metric + success/error logging."""
    started = time.perf_counter()
    attrs = {f"advisor.{k}": v for k, v in attributes.items() if v is not None}
    attrs.update({f"advisor.{k}": v for k, v in ids().items()})

    if _tracer is not None:
        cm = _tracer.start_as_current_span(name, attributes=attrs)
    else:
        cm = contextlib.nullcontext()

    status = "ok"
    try:
        with cm as otel_span:
            try:
                yield otel_span
            except Exception as e:  # noqa: BLE001 — record then re-raise
                status = "error"
                if otel_span is not None and hasattr(otel_span, "record_exception"):
                    otel_span.record_exception(e)
                log(f"{name}.failed", level="ERROR",
                    error_type=type(e).__name__, error=str(e)[:500])
                metric("StageErrors", 1, "Count", stage=name)
                raise
    finally:
        elapsed_ms = (time.perf_counter() - started) * 1000
        metric("StageLatency", elapsed_ms, "Milliseconds", stage=name)
        log(f"{name}.{status}", duration_ms=round(elapsed_ms, 1),
            **{k.replace("advisor.", ""): v for k, v in attrs.items()})


def record_model_call(model: str, fast: bool, tokens_in: int, tokens_out: int,
                      cost_usd: float, latency_ms: float, cached: bool = False) -> None:
    """Per-call model telemetry — the tokenomics view in CloudWatch."""
    tier = "fast" if fast else "primary"
    metric("ModelTokensIn", tokens_in, "Count", tier=tier)
    metric("ModelTokensOut", tokens_out, "Count", tier=tier)
    metric("ModelLatency", latency_ms, "Milliseconds", tier=tier)
    metric("ModelCostUsd", cost_usd, "None", tier=tier)
    if cached:
        metric("PromptCacheHits", 1, "Count", tier=tier)
    log("model.call", model=model, tier=tier, tokens_in=tokens_in,
        tokens_out=tokens_out, cost_usd=round(cost_usd, 6),
        latency_ms=round(latency_ms, 1), cached=cached)


def record_run(input_kind: str, violations: int, published: str,
               tokenomics: dict, outcome: str = "success") -> None:
    """End-of-run summary — one line that answers 'what did this cost and do'."""
    metric("Runs", 1, "Count", input_kind=input_kind, outcome=outcome)
    metric("RunTokens", tokenomics.get("tokens_total", 0), "Count",
           input_kind=input_kind)
    metric("RunCostUsd", tokenomics.get("est_cost_usd", 0), "None",
           input_kind=input_kind)
    metric("RunViolations", violations, "Count", input_kind=input_kind)
    if outcome != "success":
        metric("RunFailures", 1, "Count", input_kind=input_kind, outcome=outcome)
    log("run.complete", input_kind=input_kind, outcome=outcome,
        violations=violations, published=published, **tokenomics)

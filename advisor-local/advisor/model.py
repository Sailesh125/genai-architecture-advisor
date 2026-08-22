"""Model layer — the ONLY place that knows the provider, applies Guardrails,
routes between models, and meters tokens (tokenomics).

Local testing:  ADVISOR_PROVIDER=anthropic  (needs ANTHROPIC_API_KEY)
Deployed:       ADVISOR_PROVIDER=bedrock    (Bedrock inference profiles;
                Guardrail applied when GUARDRAIL_ID is set)
"""
from __future__ import annotations

from advisor import config, tokenomics


def make_llm(fast: bool = False, max_tokens: int | None = None):
    model_id = config.FAST_MODEL if fast else config.MODEL
    max_tokens = max_tokens or tokenomics.MAX_OUTPUT_TOKENS
    if config.PROVIDER == "bedrock":
        from langchain_aws import ChatBedrockConverse

        kwargs: dict = dict(
            model=model_id,
            region_name=config.AWS_REGION,
            max_tokens=max_tokens,
            temperature=0,
        )
        if config.GUARDRAIL_ID:
            kwargs["guardrail_config"] = {
                "guardrailIdentifier": config.GUARDRAIL_ID,
                "guardrailVersion": config.GUARDRAIL_VERSION or "DRAFT",
                "trace": "enabled",
            }
        return ChatBedrockConverse(**kwargs)
    from langchain_anthropic import ChatAnthropic

    return ChatAnthropic(model=model_id, max_tokens=max_tokens, temperature=0)


def chat(messages, fast: bool = False, max_tokens: int | None = None) -> str:
    """Budgeted, metered, retried, observed model call.

    Every node goes through here, so tokenomics (budget + accounting),
    resilience (throttling retries) and observability (per-call metrics and
    logs) are applied uniformly and cannot be forgotten at a call site.
    """
    import time

    from advisor import observability as obs
    from advisor.resilience import retry

    tokenomics.METER.precheck()
    model_id = config.FAST_MODEL if fast else config.MODEL
    llm = make_llm(fast=fast, max_tokens=max_tokens)

    started = time.perf_counter()
    resp = retry(lambda: llm.invoke(messages),
                 op=f"bedrock.invoke.{'fast' if fast else 'primary'}")
    latency_ms = (time.perf_counter() - started) * 1000

    before = tokenomics.METER.cost_usd
    tokenomics.METER.charge(resp, fast)
    usage = getattr(resp, "usage_metadata", None) or {}
    details = usage.get("input_token_details") or {}
    obs.record_model_call(
        model=model_id, fast=fast,
        tokens_in=int(usage.get("input_tokens") or 0),
        tokens_out=int(usage.get("output_tokens") or 0),
        cost_usd=tokenomics.METER.cost_usd - before,
        latency_ms=latency_ms,
        cached=bool(details.get("cache_read") or details.get("cache_read_input_tokens")),
    )
    return text_of(resp)


def text_of(resp) -> str:
    c = resp.content
    if isinstance(c, str):
        return c
    return "".join(b.get("text", "") for b in c if isinstance(b, dict))


def cacheable_system(instruction: str, shared_context: str = ""):
    """System message with a Bedrock prompt-caching checkpoint.

    The SHARED context (controls block — identical across the design,
    generate, check, and fix calls of one run) goes FIRST, then a cache
    checkpoint, then the node instruction. On Bedrock with PROMPT_CACHE=1
    the shared prefix is served from cache at ~10% input price on every
    call after the first. Off Bedrock it degrades to a plain message.
    """
    if shared_context and config.PROVIDER == "bedrock" and config.PROMPT_CACHE:
        from langchain_core.messages import SystemMessage

        return SystemMessage(
            content=[
                {"text": shared_context},
                {"cachePoint": {"type": "default"}},
                {"text": instruction},
            ]
        )
    joined = (shared_context + "\n\n" + instruction) if shared_context else instruction
    return ("system", joined)

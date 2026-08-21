"""Model factory — the ONLY place that knows which provider serves Claude.

Local testing:  ADVISOR_PROVIDER=anthropic  (needs ANTHROPIC_API_KEY)
AgentCore/AWS:  ADVISOR_PROVIDER=bedrock    (needs AWS credentials; model ids
                become Bedrock inference profiles, e.g.
                us.anthropic.claude-sonnet-4-5-20250929-v1:0)
"""
from __future__ import annotations

from advisor import config


def make_llm(fast: bool = False, max_tokens: int = 8000):
    model_id = config.FAST_MODEL if fast else config.MODEL
    if config.PROVIDER == "bedrock":
        from langchain_aws import ChatBedrockConverse

        return ChatBedrockConverse(
            model=model_id,
            region_name=config.AWS_REGION,
            max_tokens=max_tokens,
            temperature=0,
        )
    from langchain_anthropic import ChatAnthropic

    return ChatAnthropic(model=model_id, max_tokens=max_tokens, temperature=0)


def text_of(resp) -> str:
    c = resp.content
    if isinstance(c, str):
        return c
    return "".join(b.get("text", "") for b in c if isinstance(b, dict))


def cacheable_system(instruction: str, shared_context: str = ""):
    """System message with a Bedrock prompt-caching checkpoint.

    The SHARED context (the controls block — identical across the design,
    generate, check, and fix nodes of one run) goes FIRST, followed by a
    cache checkpoint, then the node-specific instruction. On Bedrock with
    PROMPT_CACHE=1 the shared prefix is cached server-side, so every node
    after the first reads those tokens at ~10% of normal input price.
    Off Bedrock it degrades to a plain concatenated system message.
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

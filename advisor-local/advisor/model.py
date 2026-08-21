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

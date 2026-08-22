"""Tokenomics — every token is budgeted, routed, measured, and priced.

Principles applied:
1. ROUTING   — cheap FAST model for classification/compression/PR-body;
               big model only for design/codegen/check (see model.chat).
2. BUDGET    — hard per-run token ceiling (TOKEN_BUDGET); the run degrades
               gracefully (stops adding optional context, refuses further
               big-model calls) instead of running away.
3. CACHING   — Bedrock prompt cache (model.cacheable_system), compressed
               controls + whole-run response cache (cache.py).
4. TRUNCATION— all external text (policies, repo files, WA docs) is clipped
               at defined caps before it ever reaches a prompt.
5. METERING  — actual input/output tokens accumulated per run from model
               usage metadata; cost estimated with a price table and
               returned in every response, so cost is visible per request.
"""
from __future__ import annotations

import os

TOKEN_BUDGET = int(os.environ.get("TOKEN_BUDGET", "300000"))  # per run, in+out
MAX_OUTPUT_TOKENS = int(os.environ.get("MAX_OUTPUT_TOKENS", "8000"))

# Truncation caps (chars) for anything external entering a prompt.
CAPS = {
    "policy_doc": 8_000,
    "repo_file": 3_000,
    "wa_note": 6_000,
    "controls_block": 120_000,
}

# USD per 1M tokens (override via env to match current pricing).
PRICE = {
    "big_in": float(os.environ.get("PRICE_BIG_IN", "3.0")),
    "big_out": float(os.environ.get("PRICE_BIG_OUT", "15.0")),
    "fast_in": float(os.environ.get("PRICE_FAST_IN", "0.8")),
    "fast_out": float(os.environ.get("PRICE_FAST_OUT", "4.0")),
}


class BudgetExceeded(RuntimeError):
    pass


class _Meter:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.calls = 0
        self.tokens_in = 0
        self.tokens_out = 0
        self.cost_usd = 0.0

    @property
    def total(self) -> int:
        return self.tokens_in + self.tokens_out

    def precheck(self) -> None:
        if self.total >= TOKEN_BUDGET:
            raise BudgetExceeded(
                f"run token budget exhausted ({self.total}/{TOKEN_BUDGET}); "
                f"raise TOKEN_BUDGET or simplify the request"
            )

    def charge(self, resp, fast: bool) -> None:
        self.calls += 1
        usage = getattr(resp, "usage_metadata", None) or {}
        tin = int(usage.get("input_tokens") or 0)
        tout = int(usage.get("output_tokens") or 0)
        if not tin and not tout:  # metadata missing: rough estimate
            tin = len(str(getattr(resp, "content", ""))) // 4
        self.tokens_in += tin
        self.tokens_out += tout
        k = "fast" if fast else "big"
        self.cost_usd += (tin * PRICE[f"{k}_in"] + tout * PRICE[f"{k}_out"]) / 1e6

    def summary(self) -> dict:
        return {
            "model_calls": self.calls,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "tokens_total": self.total,
            "budget": TOKEN_BUDGET,
            "est_cost_usd": round(self.cost_usd, 4),
        }


METER = _Meter()


def clip(text: str, cap_name: str) -> str:
    cap = CAPS.get(cap_name, 8000)
    if len(text) <= cap:
        return text
    return text[:cap] + f"\n...[truncated at {cap} chars — tokenomics cap '{cap_name}']"

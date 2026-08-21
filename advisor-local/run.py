"""CLI runner for the Architecture Advisor (local prototype).

Examples:
    # end-to-end, opens a PR in $TARGET_REPO
    python run.py "Serverless REST API for customer orders with PII storage"

    # everything except GitHub publish — outputs land in ./out/
    python run.py --dry-run "Static marketing website"

    # skip Well-Architected lookups (offline / restricted network)
    DISABLE_AWS_MCP=1 python run.py --dry-run "..."
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("request", help="what to design, in plain English")
    ap.add_argument("--dry-run", action="store_true",
                    help="write outputs to ./out/ instead of opening a PR")
    args = ap.parse_args()

    if not os.environ.get("GITHUB_TOKEN") and not (
        os.environ.get("LOCAL_POLICY_DIR") and args.dry_run
    ):
        sys.exit("Set GITHUB_TOKEN (PAT with repo scope).")
    if os.environ.get("ADVISOR_PROVIDER", "anthropic") == "anthropic" \
            and not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("Set ANTHROPIC_API_KEY (or ADVISOR_PROVIDER=bedrock).")

    from advisor import config
    from advisor import graph as g

    if config.LOCAL_POLICY_DIR and args.dry_run:
        print("[mcp] skipped — LOCAL_POLICY_DIR set and --dry-run (no MCP needed)")
    else:
        from advisor.mcp_client import Toolbox

        g.TB = await Toolbox().load()
    app = g.build_graph()
    result = await app.ainvoke({"request": args.request, "dry_run": args.dry_run})

    print("\n" + "=" * 60)
    print("Design:", result.get("design", {}).get("title"))
    print("Violations remaining:",
          len(result.get("violations", [])), "(serious ones were auto-fixed once)")
    print("Output:", result.get("pr_url"))


if __name__ == "__main__":
    asyncio.run(main())

"""Local CLI (testing without AgentCore).

    python run.py --dry-run "3-tier architecture for an internal HR app"
    python run.py --image diagram.png "review this design"
    python run.py --repo https://github.com/Sailesh125/some-service "check it"
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import os
import sys


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("request", nargs="?", default="")
    ap.add_argument("--image", help="path to an architecture diagram (png/jpg)")
    ap.add_argument("--repo", help="existing GitHub repository URL")
    ap.add_argument("--dry-run", action="store_true",
                    help="write outputs to ./out/ instead of GitHub")
    args = ap.parse_args()

    if os.environ.get("ADVISOR_PROVIDER", "anthropic") == "anthropic" \
            and not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("Set ANTHROPIC_API_KEY (or ADVISOR_PROVIDER=bedrock).")
    needs_github = not (os.environ.get("LOCAL_POLICY_DIR") and args.dry_run
                        and not args.repo)
    if needs_github and not os.environ.get("GITHUB_TOKEN"):
        sys.exit("Set GITHUB_TOKEN (PAT with repo scope).")

    from advisor import graph as g
    from advisor import tokenomics

    if needs_github:
        from advisor.mcp_client import Toolbox

        g.TB = await Toolbox().load()
    else:
        print("[mcp] skipped — local dry-run needs no MCP")

    state = {"request": args.request or "Design per attached input.",
             "dry_run": args.dry_run}
    if args.image:
        with open(args.image, "rb") as f:
            state["image_b64"] = base64.b64encode(f.read()).decode()
    if args.repo:
        state["repo_url"] = args.repo

    result = await g.build_graph().ainvoke(state)

    print("\n" + "=" * 60)
    print("Design:", result.get("design", {}).get("title"))
    print("Violations remaining:", len(result.get("violations", [])))
    print("Output:", result.get("pr_url"))
    print("Tokenomics:", tokenomics.METER.summary())


if __name__ == "__main__":
    asyncio.run(main())

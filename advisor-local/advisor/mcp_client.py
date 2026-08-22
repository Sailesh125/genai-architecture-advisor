"""MCP wiring — GitHub MCP server + AWS Knowledge MCP server.

Tools are discovered at startup and matched by fuzzy name, so minor tool-name
changes across MCP server versions don't break the app. Later, on AgentCore,
point both URLs at your Gateway and everything else stays the same.
"""
from __future__ import annotations

import json
from typing import Any

from langchain_mcp_adapters.client import MultiServerMCPClient

from advisor import config


class Toolbox:
    """Loads tools from all configured MCP servers and finds them by keyword."""

    def __init__(self) -> None:
        self._tools: list = []

    async def load(self) -> "Toolbox":
        servers: dict[str, dict] = {
            "github": {
                "transport": "streamable_http",
                "url": config.GITHUB_MCP_URL,
                "headers": {"Authorization": f"Bearer {config.GITHUB_TOKEN}"},
            }
        }
        if not config.DISABLE_AWS_MCP:
            servers["aws_knowledge"] = {
                "transport": "streamable_http",
                "url": config.AWS_KNOWLEDGE_MCP_URL,
            }
        client = MultiServerMCPClient(servers)
        try:
            self._tools = await client.get_tools()
        except Exception as e:  # noqa: BLE001
            # AWS server may be blocked on some networks; retry GitHub-only.
            if "aws_knowledge" in servers:
                print(f"[mcp] full load failed ({type(e).__name__}); retrying GitHub only")
                client = MultiServerMCPClient({"github": servers["github"]})
                self._tools = await client.get_tools()
                config.DISABLE_AWS_MCP = True
            else:
                raise
        print(f"[mcp] {len(self._tools)} tools loaded: "
              + ", ".join(sorted(t.name for t in self._tools)[:12]) + " ...")
        return self

    def find(self, *keywords: str):
        """Return the tool whose name contains every keyword (case-insensitive)."""
        for t in self._tools:
            name = t.name.lower()
            if all(k.lower() in name for k in keywords):
                return t
        raise LookupError(f"No MCP tool matching {keywords}. "
                          f"Available: {sorted(t.name for t in self._tools)}")

    @staticmethod
    async def call(tool, args: dict[str, Any]) -> str:
        """Invoke a tool with retries + telemetry; normalize result to string."""
        import time

        from advisor import observability as obs
        from advisor.resilience import aretry

        started = time.perf_counter()
        try:
            result = await aretry(lambda: tool.ainvoke(args),
                                  op=f"mcp.{tool.name}")
        finally:
            obs.metric("ToolLatency", (time.perf_counter() - started) * 1000,
                       "Milliseconds", tool=tool.name)
        obs.metric("ToolCalls", 1, "Count", tool=tool.name)
        if isinstance(result, str):
            return result
        if isinstance(result, list):  # content blocks
            return "\n".join(
                b.get("text", "") if isinstance(b, dict) else str(b) for b in result
            )
        return json.dumps(result, default=str)


# ------------------------------------------------------------ github ops ---
async def gh_read_dir(tb: Toolbox, repo: str, path: str, owner: str = "") -> list[str]:
    """List files in a repo directory; returns paths (dirs end with '/')."""
    tool = tb.find("get_file_contents")
    raw = await tb.call(tool, {"owner": owner or config.GITHUB_OWNER,
                               "repo": repo, "path": (path + "/") if path else "/"})
    names: list[str] = []
    try:
        data = json.loads(raw)
        entries = data if isinstance(data, list) else data.get("entries", [])
        for e in entries:
            if not isinstance(e, dict):
                continue
            p = e.get("path") or e.get("name")
            if not p:
                continue
            full = p if ("/" in p or not path) else f"{path}/{p}"
            if e.get("type") == "dir":
                full = full.rstrip("/") + "/"
            names.append(full)
    except (json.JSONDecodeError, AttributeError):
        for line in raw.splitlines():  # fallback: one path per line
            line = line.strip().strip('",')
            if "." in line and " " not in line:
                names.append(line if ("/" in line or not path) else f"{path}/{line}")
    return names


async def gh_read_file(tb: Toolbox, repo: str, path: str, owner: str = "") -> str:
    tool = tb.find("get_file_contents")
    return await tb.call(tool, {"owner": owner or config.GITHUB_OWNER,
                                "repo": repo, "path": path})


async def gh_create_repo(tb: Toolbox, name: str, description: str) -> str:
    """Create a new private repo under the authenticated user; returns its URL."""
    raw = await tb.call(
        tb.find("create_repository"),
        {"name": name, "description": description, "private": True,
         "autoInit": True},
    )
    try:
        return json.loads(raw).get("html_url", f"https://github.com/{config.GITHUB_OWNER}/{name}")
    except (json.JSONDecodeError, AttributeError):
        return f"https://github.com/{config.GITHUB_OWNER}/{name}"


async def gh_push_to_branch(
    tb: Toolbox, owner: str, repo: str, branch: str,
    files: dict[str, str], message: str, from_branch: str = "",
) -> None:
    """Create branch (if from_branch given) and push files to it."""
    if from_branch:
        await tb.call(
            tb.find("create_branch"),
            {"owner": owner, "repo": repo, "branch": branch,
             "from_branch": from_branch},
        )
    await tb.call(
        tb.find("push_files"),
        {"owner": owner, "repo": repo, "branch": branch,
         "files": [{"path": p, "content": c} for p, c in files.items()],
         "message": message},
    )


async def gh_open_pr(
    tb: Toolbox, owner: str, repo: str, head: str, base: str,
    title: str, body: str,
) -> str:
    pr = await tb.call(
        tb.find("create_pull_request"),
        {"owner": owner, "repo": repo, "title": title, "body": body,
         "head": head, "base": base},
    )
    try:
        return json.loads(pr).get("html_url", pr[:300])
    except (json.JSONDecodeError, AttributeError):
        return pr[:300]


# ----------------------------------------------------- aws knowledge ops ---
def _first_string_arg(tool) -> str:
    """Pick the tool's primary string argument name from its schema."""
    args = tool.args or {}
    for preferred in ("search_phrase", "query", "phrase", "url"):
        if preferred in args:
            return preferred
    for k, v in args.items():
        if isinstance(v, dict) and v.get("type") == "string":
            return k
    return next(iter(args), "query")


async def wa_search(tb: Toolbox, phrase: str, limit_chars: int = 6000) -> str:
    """Search AWS docs (Well-Architected focus) via the AWS Knowledge MCP."""
    if config.DISABLE_AWS_MCP:
        return ""
    try:
        tool = tb.find("search", "documentation")
        raw = await tb.call(tool, {_first_string_arg(tool): phrase})
        return raw[:limit_chars]
    except Exception as e:  # noqa: BLE001
        return f"(AWS docs search unavailable: {e})"

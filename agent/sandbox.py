"""Phase 2/3 — AgentCore Code Interpreter wrapper.

A thin context-manager around the AgentCore Code Interpreter so the rest of
the code can run scripts in an isolated sandbox without knowing the SDK
details. Falls back gracefully when the sandbox is unavailable (e.g. local
dev without AWS credentials): callers get `SandboxUnavailable` and decide
what to degrade.

bedrock_agentcore is imported lazily so local unit tests and the Phase 0
text-only path never require it at import time.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402


class SandboxUnavailable(RuntimeError):
    """Raised when the Code Interpreter can't be started."""


class Sandbox:
    """Usage:

        with Sandbox() as sb:
            out = sb.run_code("print('hi')")
            out = sb.run_command("ls /tmp")
    """

    def __init__(self, session_timeout_seconds: int = 1200):
        self._timeout = session_timeout_seconds
        self._ci = None

    def __enter__(self) -> "Sandbox":
        try:
            from bedrock_agentcore.tools.code_interpreter_client import CodeInterpreter
        except ImportError as e:  # pragma: no cover
            raise SandboxUnavailable(f"bedrock-agentcore SDK not installed: {e}") from e
        try:
            self._ci = CodeInterpreter(config.AWS_REGION)
            self._ci.start(session_timeout_seconds=self._timeout)
        except Exception as e:  # noqa: BLE001
            raise SandboxUnavailable(f"could not start Code Interpreter: {e}") from e
        return self

    def __exit__(self, *exc) -> None:
        try:
            if self._ci:
                self._ci.stop()
        except Exception:  # noqa: BLE001 — never mask the real error on teardown
            pass

    # ------------------------------------------------------------------ api
    def run_code(self, code: str, language: str = "python") -> str:
        return self._collect(
            self._ci.invoke("executeCode", {"code": code, "language": language})
        )

    def run_command(self, command: str) -> str:
        return self._collect(self._ci.invoke("executeCommand", {"command": command}))

    def write_file(self, path: str, content: str) -> str:
        return self._collect(
            self._ci.invoke(
                "writeFiles", {"content": [{"path": path, "text": content}]}
            )
        )

    # ------------------------------------------------------------ internals
    @staticmethod
    def _collect(response) -> str:
        """Flatten the streamed tool result into plain text output."""
        parts: list[str] = []
        try:
            for event in response.get("stream", []):
                result = event.get("result", {})
                for block in result.get("content", []) or []:
                    if block.get("type") == "text" and block.get("text"):
                        parts.append(block["text"])
                sc = result.get("structuredContent") or {}
                for key in ("stdout", "stderr"):
                    if sc.get(key):
                        parts.append(sc[key])
        except Exception as e:  # noqa: BLE001 — defensive against stream shape drift
            parts.append(f"[sandbox output parse error: {e}]")
        return "\n".join(p for p in parts if p).strip()

"""Claude through the `claude` command (Claude Code, headless `-p`). Needs no API key on a machine
where `claude` is logged in, and can search and read the web with its WebSearch/WebFetch tools.
"""

from __future__ import annotations

import datetime as dt
import json
import time
import re
import os
import shutil
import subprocess
import tempfile
from typing import Any

from explainer import config
from explainer.run_state import log
from explainer.llm.base import Provider, ProviderError
from explainer.llm.jsonutil import extract_json


class ClaudeCLI(Provider):
    name = "claude_cli"
    can_search = True
    can_see = True

    def available(self) -> bool:
        return shutil.which(config.CLAUDE_CLI_BIN) is not None

    def _run(self, system: str, user: str, *, tools: str = "", schema: dict | None = None,
             effort: str | None = None, timeout: int | None = None, files: list | None = None) -> dict:
        """One CLI call; if the subscription's usage window is exhausted and resets soon, wait
        for the reset and try again (unattended runs should not die on a quota window)."""
        for attempt in range(3):
            try:
                return self._run_once(system, user, tools=tools, schema=schema, effort=effort, timeout=timeout,
                                      files=files)
            except ProviderError as exc:
                wait = _limit_wait_seconds(str(exc))
                if wait is None or wait > config.CLAUDE_CLI_MAX_LIMIT_WAIT or attempt == 2:
                    raise
                log(f"claude CLI: usage limit reached; waiting {wait / 60:.0f} min for the reset")
                time.sleep(wait)
        raise ProviderError("unreachable")

    def _run_once(self, system: str, user: str, *, tools: str = "", schema: dict | None = None,
                  effort: str | None = None, timeout: int | None = None, files: list | None = None) -> dict:
        cmd = [
            config.CLAUDE_CLI_BIN, "-p",
            "--output-format", "json",
            "--no-session-persistence",
            "--model", config.CLAUDE_CLI_MODEL,
            "--system-prompt", system,
            "--tools", tools,
            # no MCP servers or user plugins: faster start, nothing outside the prompt
            "--strict-mcp-config", "--mcp-config", '{"mcpServers": {}}',
        ]
        if effort or config.CLAUDE_CLI_EFFORT:
            cmd += ["--effort", effort or config.CLAUDE_CLI_EFFORT]
        if tools:
            cmd += ["--allowedTools", *tools.split(",")]
        if schema is not None:
            cmd += ["--json-schema", json.dumps(schema)]
        # Run outside any project so no CLAUDE.md or project settings leak into the prompt.
        with tempfile.TemporaryDirectory(prefix="explainer_cli_") as cwd:
            for f in files or []:
                shutil.copy(str(f), os.path.join(cwd, os.path.basename(str(f))))
            try:
                proc = subprocess.run(
                    cmd, input=user, capture_output=True, text=True, cwd=cwd,
                    timeout=timeout or config.CLAUDE_CLI_TIMEOUT, env=os.environ.copy(),
                )
            except subprocess.TimeoutExpired as exc:
                raise ProviderError(f"claude CLI timed out after {exc.timeout}s") from exc
        out = proc.stdout.strip()
        if not out:
            raise ProviderError(f"claude CLI exit {proc.returncode}: {proc.stderr.strip()[:500]}")
        try:
            data = json.loads(out.splitlines()[-1]) if not out.startswith("{") else json.loads(out)
        except json.JSONDecodeError as exc:
            raise ProviderError(f"claude CLI gave non-JSON output: {out[:300]}") from exc
        if data.get("is_error") or data.get("subtype") not in (None, "success"):
            raise ProviderError(f"claude CLI error: {data.get('subtype')} {str(data.get('result'))[:300]}")
        return data

    def text(self, system: str, user: str, *, max_tokens: int = 32000, effort: str | None = None) -> str:
        return str(self._run(system, user, effort=effort).get("result", "")).strip()

    def json(self, system: str, user: str, schema: dict, *, max_tokens: int = 32000,
             effort: str | None = None) -> Any:
        data = self._run(system, user, schema=schema, effort=effort)
        if data.get("structured_output") is not None:
            return data["structured_output"]
        return extract_json(str(data.get("result", "")))

    def research(self, system: str, user: str, schema: dict, *, max_searches: int = 30,
                 effort: str | None = None) -> Any:
        user = (
            f"{user}\n\nYou may run up to about {max_searches} web searches and read the pages you "
            "need with WebFetch. Finish with the JSON answer only."
        )
        data = self._run(system, user, tools="WebSearch,WebFetch", schema=schema, effort=effort)
        if data.get("structured_output") is not None:
            return data["structured_output"]
        return extract_json(str(data.get("result", "")))


    def vision_json(self, system: str, user: str, images: list, schema: dict, *,
                    effort: str | None = None) -> Any:
        names = [os.path.basename(str(p)) for p in images]
        user = (f"{user}\n\nThe images are in the current directory: {', '.join(names)}. Open each one "
                "with the Read tool and look at it before answering. Finish with the JSON answer only.")
        data = self._run(system, user, tools="Read", schema=schema, effort=effort, files=list(images),
                         timeout=600)
        if data.get("structured_output") is not None:
            return data["structured_output"]
        return extract_json(str(data.get("result", "")))


def _limit_wait_seconds(msg: str) -> float | None:
    """'You've hit your 5-hour limit · resets 12:50pm (UTC)' -> seconds until then (+2 min)."""
    if "limit" not in msg.lower():
        return None
    m = re.search(r"resets\s+(\d{1,2})(?::(\d{2}))?\s*([ap]m)?", msg, re.I)
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    ap = (m.group(3) or "").lower()
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    now = dt.datetime.now(dt.timezone.utc)
    reset = now.replace(hour=h % 24, minute=mi, second=0, microsecond=0)
    if reset <= now:
        if now - reset < dt.timedelta(hours=6):
            return 60.0          # the window has already reset: retry shortly
        reset += dt.timedelta(days=1)
    return (reset - now).total_seconds() + 120

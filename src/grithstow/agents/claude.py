import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

import yaml

from grithstow.worktrees import Worktree

from .environment import child_environment, resolve_program
from .model import AgentError, AgentSpec, RunStatus, Vendor
from .process import Capture
from .runner import FACTORY_ROOT, FORBIDDEN_TRANSCRIPT, Runner, prompt_payload
from .transcript import inspect_output

_SAFE_TOOLS = frozenset({"Read", "Glob", "Grep", "Edit", "Write"})
_READ_TOOLS = frozenset({"Read", "Glob", "Grep"})


def _tools(mode: str) -> str:
    config: object = yaml.safe_load(
        (FACTORY_ROOT / "config" / "factory.yaml").read_text(encoding="utf-8")
    )
    if isinstance(config, dict):
        tools = cast("dict[str, object]", config).get("claude_tools")
        if isinstance(tools, list):
            names = cast("list[object]", tools)
            if names and all(
                isinstance(name, str) and name in _SAFE_TOOLS for name in names
            ):
                selected = [
                    name
                    for name in cast("list[str]", names)
                    if mode == "edit" or name in _READ_TOOLS
                ]
                if selected:
                    return ",".join(selected)
    raise AgentError("Claude's tool list is missing or invalid.")


def _status(
    output: Capture, readable: bool, result: Mapping[str, object]
) -> tuple[RunStatus, str | None]:
    if output.timed_out:
        return RunStatus.TIMEOUT, "The agent timed out."
    if output.overflow or output.io_failed:
        return (
            RunStatus.AGENT_ERROR,
            "The agent output exceeded limits or could not be read.",
        )
    message = result.get("result")
    stderr = output.stderr.decode("utf-8", errors="replace")
    if (output.exit_code or result.get("is_error") is True) and any(
        re.search(r"rate limit|usage limit|session limit|\b429\b", text, re.I)
        for text in (stderr, message)
        if isinstance(text, str)
    ):
        return RunStatus.RATE_LIMITED, "The agent reported a rate limit."
    if output.exit_code or result.get("is_error") is True:
        return RunStatus.AGENT_ERROR, "The agent reported an error."
    if (
        not readable
        or not isinstance(message, str)
        or type(result.get("is_error")) is not bool
    ):
        return RunStatus.AGENT_ERROR, "The agent did not return a readable result."
    return RunStatus.OK, None


class ClaudeRunner(Runner):
    vendor = Vendor.CLAUDE

    def _launch(
        self, agent: AgentSpec, worktree: Worktree, prompt: str
    ) -> tuple[list[str], dict[str, str], bytes]:
        env = child_environment(self.env, worktree.path)
        program = resolve_program(self.program, worktree.path, env)
        argv = [
            str(program),
            "-p",
            "--model",
            agent.model,
            "--tools",
            _tools(agent.mode),
            "--output-format",
            "stream-json",
            "--verbose",
            "--setting-sources",
            "",
            "--strict-mcp-config",
            "--restricted",
            "--no-session-persistence",
        ]
        if agent.mode == "edit":
            argv.extend(("--permission-mode", "acceptEdits"))
        if agent.effort is not None:
            argv.extend(("--effort", agent.effort))
        return argv, env, prompt_payload(agent, prompt)

    def _inspect(
        self, output: Capture, worktree: Path, allowed: Sequence[Path]
    ) -> tuple[bytes, Mapping[str, object], RunStatus, str | None, tuple[str, ...]]:
        data, result, readable, forbidden = inspect_output(
            output.stdout, worktree, self.forbidden_roots, allowed
        )
        status, error = _status(output, readable, result)
        violations = (FORBIDDEN_TRANSCRIPT,) if forbidden else ()
        return data, result, status, error, violations

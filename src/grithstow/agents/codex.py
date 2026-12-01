import os
import re
import sys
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

# Recognize direct commands and commands inside common shell wrappers.
_PROHIBITED_COMMAND = re.compile(
    r"""(?i)(?:^|[;&|(\r\n]|\s-(?:lc|c|command)\s+["'])\s*"""
    r"""["']?(?:[^"'\s;&|]*[/\\])?(?:gh(?:\.exe|\.cmd)?(?=["'\s;&|)]|$)|"""
    r"""git(?:\.exe|\.cmd)?["']?\s+(?:(?:-C|-c|--git-dir|--work-tree|"""
    r"""--namespace|--config-env)\s+(?:"[^"]*"|'[^']*'|\S+)\s+|"""
    r"""--[^\s]+\s+)*+["']?push(?=["'\s;&|)]|$))"""
)
_RATE_LIMIT = re.compile(r"rate limit|usage limit|session limit|\b429\b", re.I)
_EFFORT = re.compile(r"[a-z][a-z0-9_-]{0,31}")


def _object(value: object) -> Mapping[str, object]:
    return cast("dict[str, object]", value) if isinstance(value, dict) else {}


def _effort(agent: AgentSpec) -> str | None:
    effort = agent.effort
    if effort is None and agent.tier == "T4":
        config: object = yaml.safe_load(
            (FACTORY_ROOT / "config" / "routing.yaml").read_text(encoding="utf-8")
        )
        tier = _object(_object(_object(config).get("tiers")).get(agent.tier))
        default = tier.get("codex_reasoning")
        if not isinstance(default, str):
            raise AgentError("The T4 Codex reasoning effort is missing or invalid.")
        effort = default
    if effort is not None and not _EFFORT.fullmatch(effort):
        raise AgentError("Invalid Codex reasoning effort.")
    return effort


def _status(
    output: Capture, turn: str, rate_limited: bool
) -> tuple[RunStatus, str | None]:
    if output.timed_out:
        return RunStatus.TIMEOUT, "The agent timed out."
    if output.overflow or output.io_failed:
        return (
            RunStatus.AGENT_ERROR,
            "The agent output exceeded limits or could not be read.",
        )
    if output.exit_code or turn != "turn.completed":
        stderr = output.stderr.decode("utf-8", errors="replace")
        if rate_limited or (
            (output.exit_code or turn == "turn.failed") and _RATE_LIMIT.search(stderr)
        ):
            return RunStatus.RATE_LIMITED, "The agent reported a rate limit."
    if output.exit_code or turn == "turn.failed":
        return RunStatus.AGENT_ERROR, "The agent reported an error."
    if turn != "turn.completed":
        return RunStatus.AGENT_ERROR, "The agent did not return a readable result."
    return RunStatus.OK, None


class CodexRunner(Runner):
    vendor = Vendor.CODEX
    keep_killed_run_baseline = True

    def _launch(
        self, agent: AgentSpec, worktree: Worktree, prompt: str
    ) -> tuple[list[str], dict[str, str], bytes]:
        env = child_environment(self.env, worktree.path)
        for name in self.env:
            if name.upper() == "CODEX_HOME":
                home = Path(self.env[name])
                if home.is_absolute():
                    resolved = home.resolve()
                    if not resolved.is_relative_to(worktree.path):
                        env["CODEX_HOME"] = str(resolved)
        program = resolve_program(self.program, worktree.path, env)
        if (
            os.name == "nt"
            and program.suffix.lower() in {".cmd", ".bat"}
            and any(char in str(worktree.path) for char in '%!^&|<>()"\r\n')
        ):
            raise AgentError("Unsafe worktree path for a Windows batch file.")
        argv = [
            str(program),
            "exec",
            "--ignore-user-config",
            "--ignore-rules",
            "--ephemeral",
            "--json",
            "--sandbox",
            "workspace-write" if agent.mode == "edit" else "read-only",
            "-C",
            str(worktree.path),
            "-m",
            agent.model,
        ]
        effort = _effort(agent)
        if effort is not None:
            argv.extend(("-c", f"model_reasoning_effort={effort}"))
        if sys.platform == "win32":
            argv.extend(("-c", 'windows.sandbox="elevated"'))
        argv.append("-")
        return argv, env, prompt_payload(agent, prompt)

    def _inspect(
        self, output: Capture, worktree: Path, allowed: Sequence[Path]
    ) -> tuple[bytes, Mapping[str, object], RunStatus, str | None, tuple[str, ...]]:
        turn = ""
        rate_limited = False
        result: dict[str, object] = {}
        prohibited = False

        def event(raw: Mapping[str, object], safe: Mapping[str, object]) -> None:
            nonlocal turn, rate_limited, prohibited
            kind = safe.get("type")
            item = _object(raw.get("item"))
            command = item.get("command")
            if item.get("type") == "command_execution" and isinstance(command, str):
                prohibited = prohibited or bool(_PROHIBITED_COMMAND.search(command))
            if kind in ("error", "turn.failed"):
                details = raw if kind == "error" else _object(raw.get("error"))
                message = details.get("message")
                if isinstance(message, str) and _RATE_LIMIT.search(message):
                    rate_limited = True
            if turn:
                return
            if kind in ("turn.completed", "turn.failed"):
                turn = kind
                if kind == "turn.completed":
                    result["usage"] = safe.get("usage")
            elif kind == "item.completed":
                safe_item = _object(safe.get("item"))
                message = safe_item.get("text")
                if safe_item.get("type") == "agent_message" and isinstance(
                    message, str
                ):
                    result["result"] = message

        data, _, _, forbidden = inspect_output(
            output.stdout, worktree, self.forbidden_roots, allowed, visit=event
        )
        status, error = _status(output, turn, rate_limited)
        violations: list[str] = []
        if forbidden:
            violations.append(FORBIDDEN_TRANSCRIPT)
        if prohibited:
            violations.append("The transcript reports a prohibited Git or gh command.")
        return data, result, status, error, tuple(violations)

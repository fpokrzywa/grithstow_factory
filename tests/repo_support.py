"""Shared paths, constants and helpers for the tests (imported as repo_support).

The fixtures that use them live in conftest.py. This module has a name no folder
conftest shares, so a single pytest run over the whole tree imports the right one.

Nothing in the tests spells a denylisted term or a working secret pattern:
the terms are read from config/denylist.yaml at run time. Every script is
called through Git Bash explicitly (never the WSL bash in System32).
"""

from __future__ import annotations

import functools
import json
import os
import shlex
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import yaml

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
DENYLIST_PATH: Path = REPO_ROOT / "config" / "denylist.yaml"
ROUTING_PATH: Path = REPO_ROOT / "config" / "routing.yaml"
CONTRACT_SCAN_PATH: Path = REPO_ROOT / "docs" / "contracts" / "forbidden-source-scan.md"
RUN_ALL: Path = REPO_ROOT / "tools" / "gates" / "run_all.sh"
PRE_PUSH_HOOK: Path = REPO_ROOT / "tools" / "hooks" / "pre-push"
CODEX_LANE: Path = REPO_ROOT / "tools" / "lanes" / "codex.sh"
SPARK_LANE: Path = REPO_ROOT / "tools" / "lanes" / "spark.sh"
CI_WORKFLOW: Path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
GITATTRIBUTES: Path = REPO_ROOT / ".gitattributes"

# Directive spellings the generated scratch trees need, built from parts so that no file
# here contains a suppression directive literally.
NOQA_E402: str = "# no" + "qa: E402"
TYPE_IGNORE: str = "# type" + ": ignore"

GATE_NAMES: frozenset[str] = frozenset(
    {
        "lint",
        "types",
        "tests",
        "secrets",
        "licenses",
        "forbidden_source",
        "boundary",
        "product_ci",
    }
)
GATE_STATUSES: frozenset[str] = frozenset({"pass", "fail", "error", "not_applicable"})


def load_yaml_mapping(path: Path) -> dict[str, Any]:
    data: object = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{path} must be a YAML mapping"
    return cast(dict[str, Any], data)


FORBIDDEN_TERMS: tuple[str, ...] = tuple(
    str(term) for term in load_yaml_mapping(DENYLIST_PATH)["forbidden_sources"]
)

FORBIDDEN_SOURCE_COUNT: int = len(FORBIDDEN_TERMS) + len(
    cast(
        "list[object]",
        load_yaml_mapping(DENYLIST_PATH).get("forbidden_source_digests") or [],
    )
)
"""How many terms the gate numbers: the plain ones, then the digests."""


@functools.cache
def git_bash() -> str:
    """Return Git for Windows' bash.exe, never the WSL launcher in System32."""
    if os.name != "nt":
        found = shutil.which("bash")
        if found is None:
            raise AssertionError("bash is not on PATH")
        return found
    candidates: list[Path] = []
    git = shutil.which("git")
    if git is not None:
        candidates.append(Path(git).resolve().parents[1] / "bin" / "bash.exe")
    candidates.extend(
        [
            Path(r"C:\Program Files\Git\bin\bash.exe"),
            Path(r"C:\Program Files (x86)\Git\bin\bash.exe"),
        ]
    )
    for candidate in candidates:
        if candidate.is_file() and "system32" not in str(candidate).lower():
            return str(candidate)
    raise AssertionError("Git for Windows bash.exe not found; refusing the WSL bash")


def scrubbed_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """Environment for child processes: no API keys, no inherited git repo pointers."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.endswith("_API_KEY") and not key.startswith("GIT_")
    }
    env.update(extra or {})
    return env


def run_bash(
    script: Path,
    args: Sequence[str],
    *,
    env: Mapping[str, str],
    stdin_text: str = "",
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    assert script.is_file(), (
        f"{script.relative_to(REPO_ROOT).as_posix()} is not built yet"
    )
    return subprocess.run(
        [git_bash(), str(script), *args],
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=dict(env),
        cwd=cwd,
        timeout=300,
        check=False,
    )


def git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "git",
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.eol=lf",
            "-c",
            "user.name=s0-1 fixture",
            "-c",
            "user.email=fixture@example.invalid",
            *args,
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=scrubbed_env(),
        timeout=120,
        check=check,
    )


@dataclass
class Repo:
    """A throwaway git repository under pytest's temp folder."""

    path: Path

    def write(self, rel: str, text: str) -> Path:
        target = self.path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))
        return target

    def commit(self, message: str = "fixture") -> str:
        git(self.path, "add", "-A")
        git(self.path, "commit", "-q", "--allow-empty", "-m", message)
        return self.head()

    def head(self) -> str:
        return git(self.path, "rev-parse", "HEAD").stdout.strip()


@dataclass(frozen=True, slots=True)
class GateRun:
    returncode: int
    stdout: str
    stderr: str
    out_path: Path
    report: dict[str, Any] | None

    @property
    def output(self) -> str:
        return self.stdout + self.stderr


def read_json_object(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    data: object = json.loads(path.read_text(encoding="utf-8"))
    return cast(dict[str, Any], data) if isinstance(data, dict) else None


def gate_result(report: Mapping[str, Any], gate: str) -> dict[str, Any]:
    matches = [item for item in report["results"] if item["gate"] == gate]
    assert len(matches) == 1, f"expected exactly one {gate} result, got {len(matches)}"
    return matches[0]


def gate_findings(report: Mapping[str, Any], gate: str) -> list[dict[str, Any]]:
    return list(gate_result(report, gate)["findings"])


WIDER_SANDBOX_FLAGS: frozenset[str] = frozenset(
    {
        "--dangerously-bypass-approvals-and-sandbox",
        "--full-auto",
        "--yolo",
        "--add-dir",
    }
)


def bash_quoted_dir(path: Path) -> str:
    """A folder as one bash word: forward slashes, quoted when it has spaces."""
    return shlex.quote(path.as_posix())


# A stand-in `codex` for the lane tests: records argv (NUL-separated) and stdin per call.
# __CALLS_DIR__ is replaced with bash_quoted_dir(calls_dir) when the script is written.
FAKE_CODEX_SCRIPT = """#!/usr/bin/env bash
printf '%s\\0' "$@" > __CALLS_DIR__/args.$$
cat > __CALLS_DIR__/stdin.$$
echo "fake codex ran"
"""


@dataclass(frozen=True, slots=True)
class FakeCodex:
    bin_dir: Path
    calls_dir: Path

    def calls(self) -> list[tuple[list[str], str]]:
        found: list[tuple[list[str], str]] = []
        for args_file in sorted(self.calls_dir.glob("args.*")):
            argv = args_file.read_bytes().decode("utf-8").split("\0")[:-1]
            stdin_file = self.calls_dir / args_file.name.replace("args.", "stdin.", 1)
            stdin_text = (
                stdin_file.read_text(encoding="utf-8") if stdin_file.is_file() else ""
            )
            found.append((argv, stdin_text))
        return found


def lane_env(fake: FakeCodex, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """Lane environment: the fake codex first on PATH, no API keys."""
    env = scrubbed_env(extra)
    path_key = next((key for key in env if key.upper() == "PATH"), "PATH")
    env[path_key] = f"{fake.bin_dir}{os.pathsep}{env.get(path_key, '')}"
    return env


def value_after(argv: Sequence[str], flag: str) -> str:
    assert flag in argv, f"{flag} missing from argv {argv}"
    index = argv.index(flag)
    assert index + 1 < len(argv), f"{flag} has no value in argv {argv}"
    return argv[index + 1]


def assert_not_wider(argv: Sequence[str]) -> None:
    for arg in argv:
        assert arg not in WIDER_SANDBOX_FLAGS, f"wider sandbox flag {arg} in argv"
        assert "danger-full-access" not in arg, f"full-access sandbox in {arg}"


def routing_model(tier: str, slot: str) -> str:
    """A model name from config/routing.yaml, read at test time."""
    tiers = load_yaml_mapping(ROUTING_PATH)["tiers"]
    model = tiers[tier][slot]
    assert isinstance(model, str), f"routing {tier}.{slot} is not a model name"
    return model

"""S0-1 B8: the lanes give the child CLI a short, named environment, not the host's.

Both lane scripts remove only *_API_KEY variables today, so host credentials such as
GH_TOKEN and SSH_AUTH_SOCK reach the child CLI. The fake codex here records the NAMES of
the environment it receives, never values. Planted values are harmless.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import pytest
from repo_support import (
    CODEX_LANE,
    SPARK_LANE,
    FakeCodex,
    bash_quoted_dir,
    lane_env,
    routing_model,
    run_bash,
)

PLANTED: dict[str, str] = {
    "GH_TOKEN": "harmless-b8-value",
    "GITHUB_TOKEN": "harmless-b8-value",
    "SSH_AUTH_SOCK": "harmless-b8-value",
}

# Records the names of the variables it was given, then reads the prompt and succeeds.
# __CALLS_DIR__ is replaced with the quoted calls folder when the script is written.
ENV_RECORDING_CODEX = """#!/usr/bin/env bash
env | sed 's/=.*//' > __CALLS_DIR__/env.$$
cat > __CALLS_DIR__/stdin.$$
echo "fake codex ran"
"""


@pytest.fixture
def env_codex(tmp_path: Path) -> FakeCodex:
    bin_dir = tmp_path / "env-bin"
    calls_dir = tmp_path / "env-calls"
    bin_dir.mkdir()
    calls_dir.mkdir()
    script = bin_dir / "codex"
    text = ENV_RECORDING_CODEX.replace("__CALLS_DIR__", bash_quoted_dir(calls_dir))
    script.write_bytes(text.encode("utf-8"))
    os.chmod(script, 0o755)
    return FakeCodex(bin_dir=bin_dir, calls_dir=calls_dir)


def child_env_names(fake: FakeCodex) -> set[str]:
    names: set[str] = set()
    for record in fake.calls_dir.glob("env.*"):
        text = record.read_text(encoding="utf-8")
        names.update(line for line in text.splitlines() if line)
    return names


@pytest.fixture
def ticket(tmp_path: Path) -> Path:
    path = tmp_path / "ticket.md"
    path.write_text("# Ticket S0-1\n\nprompt\n", encoding="utf-8")
    return path


class ModelsHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        listing = {
            "object": "list",
            "data": [{"id": routing_model("T1", "code"), "object": "model"}],
        }
        body = json.dumps(listing).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        return


@pytest.fixture
def spark_url() -> Iterator[str]:
    """A localhost-only stand-in for the Spark endpoint's /v1/models."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), ModelsHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()


def run_codex(
    fake: FakeCodex, worktree: Path, ticket: Path, extra: dict[str, str]
) -> CompletedProcess[str]:
    env = lane_env(fake, {"GRITHSTOW_TIER": "T3", **extra})
    return run_bash(CODEX_LANE, [str(worktree), str(ticket)], env=env)


def run_spark(
    fake: FakeCodex,
    worktree: Path,
    task: Path,
    url: str,
    extra: dict[str, str],
) -> CompletedProcess[str]:
    env = lane_env(fake, {"GRITHSTOW_SPARK_URL": url, **extra})
    return run_bash(SPARK_LANE, [str(worktree), str(task)], env=env)


def test_codex_lane_withholds_host_credentials(
    tmp_path: Path,
    env_codex: FakeCodex,
    ticket: Path,
) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()

    proc = run_codex(env_codex, worktree, ticket, PLANTED)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    leaked = sorted(set(PLANTED) & child_env_names(env_codex))
    assert leaked == [], f"the codex CLI received host variables: {leaked}"


def test_spark_lane_withholds_host_credentials(
    tmp_path: Path,
    env_codex: FakeCodex,
    ticket: Path,
    spark_url: str,
) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()

    proc = run_spark(env_codex, worktree, ticket, spark_url, PLANTED)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    leaked = sorted(set(PLANTED) & child_env_names(env_codex))
    assert leaked == [], f"the spark lane passed host variables: {leaked}"


def test_codex_lane_keeps_what_the_cli_needs_to_run(
    tmp_path: Path,
    env_codex: FakeCodex,
    ticket: Path,
) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()

    proc = run_codex(env_codex, worktree, ticket, {})

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PATH" in child_env_names(env_codex)


def test_spark_lane_passes_its_own_token_variable_through(
    tmp_path: Path,
    env_codex: FakeCodex,
    ticket: Path,
    spark_url: str,
) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    token = {"GRITHSTOW_SPARK_TOKEN": "harmless-b8-value"}

    proc = run_spark(env_codex, worktree, ticket, spark_url, token)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "GRITHSTOW_SPARK_TOKEN" in child_env_names(env_codex)

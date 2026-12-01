"""S0-1 criterion 5 (Spark lane): tools/lanes/spark.sh health check and argv.

The Spark endpoint is an OpenAI-compatible SGLang server. The health check reads
GRITHSTOW_SPARK_URL + /models. Against a closed localhost port the lane must report
"route to T2" and must not run a qwen-coder job; against a localhost stub it runs
qwen-coder through the same fake codex with the same sandbox rules.
"""

from __future__ import annotations

import json
import socket
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from repo_support import (
    SPARK_LANE,
    FakeCodex,
    Repo,
    assert_not_wider,
    lane_env,
    routing_model,
    run_bash,
    value_after,
)

MARKER = "S0-1-SPARK-MARKER-77"


class _ModelsHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = json.dumps(
            {
                "object": "list",
                "data": [{"id": routing_model("T1", "code"), "object": "model"}],
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def spark_stub() -> Iterator[str]:
    """A localhost-only stand-in for the Spark endpoint's /v1/models."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ModelsHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()


def closed_localhost_url() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return f"http://127.0.0.1:{port}/v1"


@pytest.fixture
def task_file(tmp_path: Path) -> Path:
    path = tmp_path / "task.md"
    path.write_text(f"# Task S0-1\n\n{MARKER}\n", encoding="utf-8")
    return path


def run_spark_lane(
    fake: FakeCodex, worktree: Path, task: Path, spark_url: str
) -> CompletedProcess[str]:
    assert SPARK_LANE.is_file(), "tools/lanes/spark.sh is not built yet"
    return run_bash(
        SPARK_LANE,
        [str(worktree), str(task)],
        env=lane_env(fake, {"GRITHSTOW_SPARK_URL": spark_url}),
    )


def test_failed_health_check_reports_route_to_t2(
    new_repo: Callable[[str], Repo],
    fake_codex: FakeCodex,
    task_file: Path,
) -> None:
    worktree = new_repo("spark-down").path

    proc = run_spark_lane(fake_codex, worktree, task_file, closed_localhost_url())

    combined = proc.stdout + proc.stderr
    assert "route to T2" in combined, combined
    qwen_calls = [
        argv for argv, _ in fake_codex.calls() if routing_model("T1", "code") in argv
    ]
    assert qwen_calls == [], "no qwen-coder job may run when the health check fails"


def test_healthy_endpoint_runs_qwen_coder_with_the_same_sandbox_rules(
    new_repo: Callable[[str], Repo],
    fake_codex: FakeCodex,
    task_file: Path,
    spark_stub: str,
) -> None:
    worktree = new_repo("spark-up").path

    proc = run_spark_lane(fake_codex, worktree, task_file, spark_stub)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = fake_codex.calls()
    assert len(calls) == 1, f"expected one codex call, got {len(calls)}"
    argv, stdin_text = calls[0]
    assert value_after(argv, "-m") == routing_model("T1", "code")
    assert value_after(argv, "--sandbox") == "workspace-write"
    assert value_after(argv, "-C") == str(worktree)
    assert_not_wider(argv)
    assert MARKER in stdin_text
    assert not any(MARKER in arg for arg in argv)

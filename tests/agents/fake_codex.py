"""Stand-in for the `codex` executable in the S0-6 adapter tests.

The launcher (codex.cmd on Windows, a shell script elsewhere) runs:
    python -I fake_codex.py <plan.json> <codex arguments...>
The test writes the plan before each run. This script records argv, stdin, the
environment and the working folder as one JSON file in the plan's calls folder, then
acts out the plan's steps in order and exits with the plan's exit code.

It prints codex's JSON event stream (codex exec --json): thread.started, turn.started,
item.completed (agent_message, command_execution, file_change), turn.completed with
usage, and turn.failed. The plan vocabulary is the same as fake_claude.py's (plan keys
calls_dir, steps, exit, pid_file), so one plan can drive either fake.

Steps, one key each:
  {"write": [path, text]}           write a file, relative to the working folder
  {"git": [args...]}                run git in the working folder (must succeed)
  {"sleep": seconds}
  {"spawn": {"marker", "delay"}}    a grandchild that writes marker after delay
  {"say": text}                     one agent_message item
  {"raw": text}                     one raw stdout line, possibly unreadable
  {"result": {...}}                 the final agent_message and turn.completed, or
                                    turn.failed when "error" is true
  {"command": {"text", "output"}}   one command_execution item (the command is NOT run)
  {"change": [paths...]}            one file_change item (informational)
  {"finish": {...}}                 turn.completed with no agent_message
  {"event": {...}}                  one event object, printed as given

Typed for pyright strict. Not a test module.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import time
from typing import cast

GRANDCHILD = (
    "import pathlib, sys, time\n"
    "time.sleep(float(sys.argv[2]))\n"
    "pathlib.Path(sys.argv[1]).write_text('late', encoding='utf-8')\n"
)

_ITEM_COUNTER = [0]


def emit(event: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def next_item_id() -> str:
    _ITEM_COUNTER[0] += 1
    return f"item_{_ITEM_COUNTER[0]}"


def emit_item(kind: str, **fields: object) -> None:
    emit(
        {
            "type": "item.completed",
            "item": {"id": next_item_id(), "type": kind, **fields},
        }
    )


def emit_turn_completed(body: dict[str, object]) -> None:
    event: dict[str, object] = {"type": "turn.completed"}
    if body.get("usage", True):
        event["usage"] = {
            "input_tokens": body.get("input_tokens", 0),
            "cached_input_tokens": 0,
            "output_tokens": body.get("output_tokens", 0),
        }
    emit(event)


def act(step: dict[str, object]) -> None:
    if "write" in step:
        rel, text = cast(list[str], step["write"])
        target = pathlib.Path(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    elif "git" in step:
        subprocess.run(
            ["git", *cast(list[str], step["git"])], check=True, capture_output=True
        )
    elif "sleep" in step:
        time.sleep(float(cast(float, step["sleep"])))
    elif "spawn" in step:
        spec = cast(dict[str, object], step["spawn"])
        subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-c",
                GRANDCHILD,
                str(spec["marker"]),
                str(spec["delay"]),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    elif "say" in step:
        emit_item("agent_message", text=str(step["say"]))
    elif "raw" in step:
        sys.stdout.write(str(step["raw"]) + "\n")
        sys.stdout.flush()
    elif "command" in step:
        spec = cast(dict[str, object], step["command"])
        emit_item(
            "command_execution",
            command=str(spec["text"]),
            aggregated_output=str(spec.get("output", "")),
            exit_code=0,
            status="completed",
        )
    elif "change" in step:
        paths = cast(list[str], step["change"])
        emit_item(
            "file_change",
            changes=[{"path": path, "kind": "update"} for path in paths],
            status="completed",
        )
    elif "finish" in step:
        emit_turn_completed(cast(dict[str, object], step["finish"]))
    elif "event" in step:
        emit(cast(dict[str, object], step["event"]))
    elif "result" in step:
        body = cast(dict[str, object], step["result"])
        if body["error"]:
            emit({"type": "turn.failed", "error": {"message": body["text"]}})
        else:
            emit_item("agent_message", text=str(body["text"]))
            emit_turn_completed(body)


def main() -> int:
    plan_path = pathlib.Path(sys.argv[1])
    plan = cast(dict[str, object], json.loads(plan_path.read_text(encoding="utf-8")))
    stdin_text = sys.stdin.read()
    record: dict[str, object] = {
        "argv": sys.argv[2:],
        "stdin": stdin_text,
        "env": dict(os.environ),
        "cwd": os.getcwd(),
        "pid": os.getpid(),
    }
    calls = pathlib.Path(str(plan["calls_dir"]))
    name = f"call-{time.time_ns()}-{os.getpid()}.json"
    (calls / name).write_text(json.dumps(record), encoding="utf-8")
    if "pid_file" in plan:
        pathlib.Path(str(plan["pid_file"])).write_text(
            str(os.getpid()), encoding="utf-8"
        )
    emit({"type": "thread.started", "thread_id": "fake-thread"})
    emit({"type": "turn.started"})
    for step in cast(list[dict[str, object]], plan.get("steps", [])):
        act(step)
    return int(cast(int, plan.get("exit", 0)))


if __name__ == "__main__":
    sys.exit(main())

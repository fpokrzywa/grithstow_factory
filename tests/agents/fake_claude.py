"""Stand-in for the `claude` executable in the S0-5 adapter tests.

The launcher (claude.cmd on Windows, a shell script elsewhere) runs:
    python -I fake_claude.py <plan.json> <claude arguments...>
The test writes the plan before each run. This script records argv, stdin, the
environment and the working folder as one JSON file in the plan's calls folder,
then acts out the plan's steps in order and exits with the plan's exit code.

Plan keys: calls_dir (str), steps (list), exit (int, default 0), pid_file (str,
optional: this process writes its own pid there).
Steps, one key each:
  {"write": [path, text]}           write a file, relative to the working folder
  {"git": [args...]}                run git in the working folder (must succeed)
  {"chmod": [path, mode]}           set a file's mode bits (mode is an int)
  {"delete": path}                  delete a file (path may be absolute)
  {"sleep": seconds}
  {"spawn": {"marker", "delay"}}    a grandchild that writes marker after delay
  {"say": text}                     one assistant text line (stream-json)
  {"raw": text}                     one raw stdout line, possibly unreadable
  {"result": {...}}                 the final result line: text, error, usage,
                                    input_tokens, output_tokens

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


def emit(line: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(line) + "\n")
    sys.stdout.flush()


def act(step: dict[str, object]) -> None:
    if "write" in step:
        rel, text = cast(list[str], step["write"])
        target = pathlib.Path(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    elif "chmod" in step:
        target_name, bits = cast(list[object], step["chmod"])
        os.chmod(str(target_name), int(cast(int, bits)))
    elif "delete" in step:
        pathlib.Path(str(step["delete"])).unlink()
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
        text = str(step["say"])
        emit(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": text}],
                },
            }
        )
    elif "raw" in step:
        sys.stdout.write(str(step["raw"]) + "\n")
        sys.stdout.flush()
    elif "result" in step:
        body = cast(dict[str, object], step["result"])
        line: dict[str, object] = {
            "type": "result",
            "subtype": "error" if body["error"] else "success",
            "is_error": body["error"],
            "result": body["text"],
            "num_turns": 1,
        }
        if body["usage"]:
            line["usage"] = {
                "input_tokens": body["input_tokens"],
                "output_tokens": body["output_tokens"],
            }
        emit(line)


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
    emit({"type": "system", "subtype": "init", "cwd": os.getcwd()})
    for step in cast(list[dict[str, object]], plan.get("steps", [])):
        act(step)
    return int(cast(int, plan.get("exit", 0)))


if __name__ == "__main__":
    sys.exit(main())

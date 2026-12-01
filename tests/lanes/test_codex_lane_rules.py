"""P1-fix S6-H2: every `codex exec` the lane scripts start also ignores execpolicy rules.

tools/lanes/codex.sh and tools/lanes/spark.sh build the argv of `codex exec` in one place
each. The test reads the script text: each such argv names --ignore-rules next to
--ignore-user-config, and the sandbox flag is still there. No program is started.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

LANES = Path(__file__).resolve().parents[2] / "tools" / "lanes"
SCRIPTS = ["codex.sh", "spark.sh"]
EXEC_ARGV = re.compile(r"^\s*args=\(exec\b.*$", re.MULTILINE)


def exec_lines(name: str) -> list[str]:
    text = (LANES / name).read_text(encoding="utf-8")
    return EXEC_ARGV.findall(text)


@pytest.mark.parametrize("name", SCRIPTS)
def test_the_script_builds_a_codex_exec_argv(name: str) -> None:
    assert exec_lines(name), f"{name} has no codex exec argv"


@pytest.mark.parametrize("name", SCRIPTS)
def test_every_codex_exec_argv_passes_ignore_rules(name: str) -> None:
    lines = exec_lines(name)
    assert lines
    for line in lines:
        assert "--ignore-rules" in line.split(), f"{name}: {line.strip()}"


@pytest.mark.parametrize("name", SCRIPTS)
def test_the_user_config_is_still_ignored(name: str) -> None:
    for line in exec_lines(name):
        assert "--ignore-user-config" in line.split(), f"{name}: {line.strip()}"
        assert "--sandbox" in line.split(), f"{name}: {line.strip()}"

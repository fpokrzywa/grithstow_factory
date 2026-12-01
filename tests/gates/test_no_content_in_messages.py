"""S0-1 R10: no finding, error or log line quotes file content.

Every message the gates produce says which file, table or line and why, never what the
file said: no raw requirement, URL, specifier, marker, name, tool message or test output.
Each case below plants a fake credential, built at run time, at a place some error path
used to quote, and asserts only that the credential is absent from the JSON report and
from the console output. The gate must still be red (fail or error), so the path really
ran. Nothing here spells a working secret.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
from repo_support import NOQA_E402, GateRun, Repo, gate_result
from s01_support import (
    FakeTools,
    commit_files,
    make_fake_tools,
    pyright_report,
)

LOCK_ROOT = (
    "version = 1\n"
    'requires-python = "==3.12.*"\n\n'
    "[[package]]\n"
    'name = "fixture"\n'
    'version = "0.0.1"\n'
    'source = { virtual = "." }\n\n'
    "[package.metadata]\n"
    "requires-dist = []\n"
)
APP_MODULE = "VALUE = 1\n"
COVERED_HEADER = (
    "import sys\n"
    "from pathlib import Path\n\n"
    'sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))\n\n'
    f"import app  {NOQA_E402}\n\n"
)


@dataclass(frozen=True)
class Case:
    gate: str
    files: dict[str, str]
    base_files: dict[str, str] | None = None
    tool: Callable[[FakeTools, str], None] | None = None


def manifest(dependencies: str = "", extra: str = "", name: str = "fixture") -> str:
    return (
        f'[project]\nname = "{name}"\nversion = "0.0.1"\n'
        f"dependencies = [{dependencies}]\n{extra}"
    )


def locked(**files: str) -> dict[str, str]:
    return {"uv.lock": LOCK_ROOT, **files}


def license_case(pyproject: str, lock: str = LOCK_ROOT) -> Case:
    return Case("licenses", {"pyproject.toml": pyproject, "uv.lock": lock})


def named_package_lock(name: str) -> str:
    return (
        "version = 1\n"
        'requires-python = "==3.12.*"\n\n'
        "[[package]]\n"
        'name = "fixture"\n'
        'version = "0.0.1"\n'
        'source = { virtual = "." }\n'
        f'dependencies = [\n    {{ name = "{name}" }},\n]\n\n'
        "[package.metadata]\n"
        f'requires-dist = [{{ name = "{name}", specifier = ">=1" }}]\n\n'
        "[[package]]\n"
        f'name = "{name}"\n'
        'version = "1.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
    )


def denylist(sources: str = "[alpha]", licenses: str = "[]", extra: str = "") -> str:
    return f"forbidden_sources: {sources}\nforbidden_licenses: {licenses}\n{extra}"


def ruff_crash(tools: FakeTools, secret: str) -> None:
    tools.set_spec("ruff", "--version", stdout="ruff 0.12.0\n")
    tools.set_spec("ruff", "check", exit_code=3, stderr=f"fatal: {secret}\n")


def ruff_message(tools: FakeTools, secret: str) -> None:
    tools.set_spec("ruff", "--version", stdout="ruff 0.12.0\n")
    finding = {
        "code": "F821",
        "filename": "src/app.py",
        "location": {"row": 1, "column": 1},
        "message": f"Undefined name `{secret}`",
    }
    tools.set_spec("ruff", "check", exit_code=1, stdout=json.dumps([finding]))
    tools.set_spec("ruff", "format", stdout="")


def pyright_crash(tools: FakeTools, secret: str) -> None:
    tools.set_spec("pyright", "--version", stdout="pyright 1.1.400\n")
    tools.set_spec("pyright", "run", exit_code=3, stdout=f"{secret}\n", stderr=secret)


def pyright_message(tools: FakeTools, secret: str) -> None:
    tools.set_spec("pyright", "--version", stdout="pyright 1.1.400\n")
    diagnostic = {
        "file": "src/app.py",
        "severity": "error",
        "message": f'Type "Literal[\'{secret}\']" is not assignable to declared type "int"',
        "rule": "reportAssignmentType",
        "range": {
            "start": {"line": 0, "character": 0},
            "end": {"line": 0, "character": 1},
        },
    }
    payload = pyright_report([diagnostic], errors=1)
    tools.set_spec("pyright", "run", exit_code=1, stdout=payload)


def failing_tests(secret: str) -> str:
    return (
        f"{COVERED_HEADER}import pytest\n\n"
        f'SECRET = "{secret}"\n\n\n'
        '@pytest.mark.parametrize("token", [SECRET])\n'
        "def test_param(token: str) -> None:\n"
        "    assert app.VALUE == 1\n"
        '    assert token == "other"\n\n\n'
        "def test_message() -> None:\n"
        "    raise AssertionError(SECRET)\n"
    )


CASES: dict[str, Callable[[str], Case]] = {
    "dependency-url": lambda s: license_case(
        manifest(f'"pkg @ https://user:{s}@example.invalid/pkg.whl"')
    ),
    "specifier": lambda s: license_case(manifest(f'"pkg==1.0+{s}"')),
    "marker": lambda s: license_case(manifest(f"\"pkg>=1; platform_node == '{s}'\"")),
    "extras-name": lambda s: license_case(manifest(f'"pkg[{s}]>=1"')),
    "optional-table-name": lambda s: license_case(
        manifest(extra=f'[project.optional-dependencies]\n{s} = ["pkg"]\n')
    ),
    "group-name": lambda s: license_case(
        manifest(extra=f'[dependency-groups]\n{s} = ["pkg"]\n')
    ),
    "unknown-included-group": lambda s: license_case(
        manifest(extra=f'[dependency-groups]\ndev = [{{ include-group = "{s}" }}]\n')
    ),
    "project-name-in-manifest": lambda s: license_case(manifest(name=s)),
    "project-name-in-lock": lambda s: license_case(
        manifest(), LOCK_ROOT.replace('name = "fixture"', f'name = "{s}"')
    ),
    "locked-package-name": lambda s: license_case(
        manifest(f'"{s}>=1"'), named_package_lock(s)
    ),
    "toml-syntax": lambda s: license_case(f"[project\n{s} = \n"),
    "uv-source-with-credentials": lambda s: license_case(
        manifest(
            '"pkg"',
            f'[tool.uv.sources]\npkg = {{ git = "https://u:{s}@x.invalid/p.git" }}\n',
        )
    ),
    "head-denylist-not-yaml": lambda s: Case(
        "forbidden_source",
        {"config/denylist.yaml": f"key: [unclosed\nline two\n{s}: x: y\n"},
        base_files={"config/denylist.yaml": denylist()},
    ),
    "base-denylist-not-yaml": lambda s: Case(
        "forbidden_source",
        {"config/denylist.yaml": denylist()},
        base_files={"config/denylist.yaml": f"key: [unclosed\nline two\n{s}: x: y\n"},
    ),
    "removed-license-pattern": lambda s: Case(
        "forbidden_source",
        {"config/denylist.yaml": denylist()},
        base_files={"config/denylist.yaml": denylist(licenses=f'["{s}"]')},
    ),
    "added-exemption-path": lambda s: Case(
        "forbidden_source",
        {
            "config/denylist.yaml": denylist(
                extra=f'exemptions:\n  - {{path: {s}, sha256: "{"0" * 64}"}}\n'
            )
        },
        base_files={"config/denylist.yaml": denylist(extra="exemptions: []\n")},
    ),
    "ruff-crash": lambda s: Case("lint", {"src/app.py": APP_MODULE}, tool=ruff_crash),
    "ruff-message": lambda s: Case(
        "lint", {"src/app.py": APP_MODULE}, tool=ruff_message
    ),
    "pyright-crash": lambda s: Case(
        "types", {"src/app.py": APP_MODULE}, tool=pyright_crash
    ),
    "pyright-message": lambda s: Case(
        "types", {"src/app.py": APP_MODULE}, tool=pyright_message
    ),
    "pytest-assertion-and-id": lambda s: Case(
        "tests", {"src/app.py": APP_MODULE, "tests/test_leak.py": failing_tests(s)}
    ),
    "pytest-collection-error": lambda s: Case(
        "tests",
        {
            "src/app.py": APP_MODULE,
            "tests/test_leak.py": f"{COVERED_HEADER}import {s}\n\n\ndef test_ok() -> None:\n    assert app.VALUE == 1\n",
        },
    ),
    "pytest-conftest-error": lambda s: Case(
        "tests",
        {
            "src/app.py": APP_MODULE,
            "tests/conftest.py": f'raise RuntimeError("{s}")\n',
            "tests/test_ok.py": f"{COVERED_HEADER}def test_ok() -> None:\n    assert app.VALUE == 1\n",
        },
    ),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_no_credential_planted_in_a_file_reaches_the_report_or_the_log(
    name: str,
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
) -> None:
    credential = "zq" + secrets.token_hex(10)
    case = CASES[name](credential)
    repo = new_repo(f"content-{name}")
    base: str | None = None
    if case.base_files is not None:
        base = commit_files(repo, case.base_files, "base")
    commit_files(repo, case.files, "head")
    extra_env: dict[str, str] = {}
    if case.tool is not None:
        tools = make_fake_tools(tmp_path)
        case.tool(tools, credential)
        extra_env = tools.env()

    result = run_gates(repo.path, only=[case.gate], base=base, extra_env=extra_env)

    assert result.report is not None, "the gate wrote no report"
    status = gate_result(result.report, case.gate)["status"]
    assert status in ("fail", "error"), (
        f"{name}: the planted path did not run: {status}"
    )
    written = result.out_path.read_text(encoding="utf-8")
    assert credential not in written, f"{name}: the report quotes the file"
    assert credential not in result.output, f"{name}: the console quotes the file"

"""Shared helpers for the S0-1 hole tests (review findings B1 to B12).

Fakes are reached the way the gates reach the real tools: through GRITHSTOW_PYTHON
(ruff, pyright and pytest run as `python -m <tool>`) and GRITHSTOW_GITLEAKS. A launcher
is a .cmd file on Windows and a shell script elsewhere. The fakes record only the NAMES
of the environment variables they receive, never values, and write only inside the
test's own temp folder. Nothing here spells a denylisted term or a working secret.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any, cast

from repo_support import (
    DENYLIST_PATH,
    REPO_ROOT,
    RUN_ALL,
    GateRun,
    Repo,
    git,
    git_bash,
    read_json_object,
    routing_model,
    run_bash,
    scrubbed_env,
)

from grithstow.gates.licenses import run_licenses
from grithstow.gates.models import GateResult

FAKE_MARKER = "FAKE-SECRET-B6"

# Written to disk by the fixtures below. Placeholders are replaced with JSON literals.
DISPATCH_SOURCE = '''"""Fake python for the S0-1 tests. Intercepts `-m ruff|pyright|pytest`."""
import json
import os
import subprocess
import sys

REAL = __REAL__
SPEC = __SPEC__
LOG = __LOG__
INTERCEPTED = ("ruff", "pyright", "pytest")


def record(argv):
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"argv": argv[:4], "env": sorted(os.environ)}) + "\\n")


def canned(tool, argv):
    key = "--version" if "--version" in argv else "run"
    if tool == "ruff" and "--version" not in argv:
        key = argv[2] if len(argv) > 2 else ""
    try:
        with open(SPEC, encoding="utf-8") as handle:
            specs = json.load(handle)
    except FileNotFoundError:
        return None
    entry = specs.get(tool, {}).get(key)
    return entry if isinstance(entry, dict) else None


def leave_record():
    """What the gate's plugin would write: one passed test per test file (S0-1c)."""
    folder = os.environ["PYTHONPATH"]
    name = next(item for item in os.listdir(folder) if item.endswith(".json"))
    with open(os.path.join(folder, name), encoding="utf-8") as handle:
        mark = handle.read()
    ran = ["setup:passed", "call:passed", "teardown:passed"]
    files = [
        os.path.relpath(os.path.join(root, item)).replace(os.sep, "/")
        for root, _, items in os.walk(".")
        for item in items
        if item.startswith("test_") and item.endswith(".py")
    ]
    recurse = "*.egg .* _darcs build CVS dist node_modules venv {arch}"
    options = [
        ["python_files", "test_*.py", "*_test.py"],
        ["python_classes", "Test"],
        ["python_functions", "test"],
        ["norecursedirs", *recurse.split()],
        ["testpaths"],
    ]
    record = {
        "tests": [[item, "test_ok", *ran] for item in files],
        "skipped": [],
        "deciding": [],
        "options": options,
        "end": mark,
    }
    with open(os.path.join(folder, name), "w", encoding="utf-8") as handle:
        json.dump(record, handle)


argv = sys.argv[1:]
record(argv)
if len(argv) >= 2 and argv[0] == "-m" and argv[1] in INTERCEPTED:
    entry = canned(argv[1], argv)
    if entry is not None:
        sys.stdout.write(str(entry.get("stdout", "")))
        sys.stderr.write(str(entry.get("stderr", "")))
        sys.stdout.flush()
        sys.stderr.flush()
        coverage = entry.get("coverage")
        if isinstance(coverage, str):
            for arg in argv:
                if arg.startswith("--cov-report=json:"):
                    with open(arg.split(":", 1)[1], "w", encoding="utf-8") as handle:
                        handle.write(coverage)
        if argv[1] == "pytest" and "--version" not in argv:
            leave_record()
        sys.exit(int(entry.get("exit", 0)))
sys.exit(subprocess.call([REAL, *argv]))
'''

GITLEAKS_MODE_NAME = "gitleaks-mode.txt"

GITLEAKS_SOURCE = '''"""Fake gitleaks for the S0-1 tests. The mode file next to this script picks the behaviour."""
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

LOG = __LOG__
MODE_FILE = Path(__file__).resolve().with_name("__MODE_NAME__")
MARKER = b"FAKE-SECRET-B6"
CANNED = {
    "clean": ("[]", 0),
    "clean-empty-report": ("", 0),
    "clean-no-report": (None, 0),
    "finding": ('[{"RuleID": "github-pat", "File": "x.txt", "StartLine": 1}]', 1),
    "finding-empty-report": ("[]", 1),
    "finding-no-report": (None, 1),
    "malformed": ("{not json", 0),
}


def record(argv):
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"argv": argv[:2], "env": sorted(os.environ)}) + "\\n")


def git(target, *args):
    return subprocess.run(
        ["git", "-C", str(target), *args], capture_output=True, check=True
    ).stdout


def items_for(subcommand, target):
    if subcommand == "git":
        listing = git(target, "ls-tree", "-r", "--name-only", "HEAD")
        names = listing.decode("utf-8").splitlines()
        return [(name, git(target, "show", "HEAD:" + name)) for name in names]
    found = []
    for root, dirs, files in os.walk(target):
        dirs[:] = [name for name in dirs if name != ".git"]
        for name in files:
            full = Path(root, name)
            found.append((full.relative_to(target).as_posix(), full.read_bytes()))
    return found


def allow_patterns(config):
    data = tomllib.loads(config.read_text(encoding="utf-8"))
    return [
        re.compile(pattern)
        for block in data.get("allowlists", [])
        for pattern in block.get("paths", [])
    ]


def main():
    argv = sys.argv[1:]
    record(argv)
    if argv[:1] == ["version"]:
        sys.stdout.write("8.30.1\\n")
        return 0
    mode = MODE_FILE.read_text(encoding="utf-8").strip() if MODE_FILE.is_file() else "scan"
    if mode == "tool-error":
        sys.stderr.write("fake gitleaks failed\\n")
        return 2
    subcommand = argv[0]
    report = Path(argv[argv.index("--report-path") + 1])
    config = Path(argv[argv.index("--config") + 1])
    target = next(Path(arg) for arg in argv[1:] if Path(arg).is_dir())
    if mode == "custom":
        # S0-1b T7: the report and exit code the test wrote next to this script.
        custom = MODE_FILE.parent
        report.write_text((custom / "custom-report.json").read_text(encoding="utf-8"), encoding="utf-8")
        return int((custom / "custom-exit.txt").read_text(encoding="utf-8").strip())
    if mode in CANNED:
        text, code = CANNED[mode]
        if text is not None:
            report.write_text(text, encoding="utf-8")
        return code
    allow = allow_patterns(config)
    findings = []
    for rel, blob in items_for(subcommand, target):
        if any(pattern.search(rel) for pattern in allow):
            continue
        index = blob.find(MARKER)
        if index >= 0:
            line = blob[:index].count(b"\\n") + 1
            findings.append({"RuleID": "github-pat", "File": rel, "StartLine": line})
    report.write_text(json.dumps(findings), encoding="utf-8")
    return 1 if findings else 0


sys.exit(main())
'''


def write_launcher(directory: Path, name: str, script: Path) -> Path:
    """A launcher that runs `script` with the test interpreter, as a .cmd on Windows."""
    interpreter = sys.executable
    if os.name == "nt":
        launcher = directory / f"{name}.cmd"
        body = f'@echo off\r\n"{interpreter}" "{script}" %*\r\n'
        launcher.write_bytes(body.encode("utf-8"))
    else:
        launcher = directory / name
        body = f'#!/bin/sh\nexec "{interpreter}" "{script}" "$@"\n'
        launcher.write_bytes(body.encode("utf-8"))
        os.chmod(launcher, 0o755)
    return launcher


@dataclass(frozen=True, slots=True)
class FakeTools:
    """Launchers for the fake python (ruff, pyright, pytest) and the fake gitleaks."""

    root: Path
    python: Path
    gitleaks: Path
    log: Path
    spec: Path

    def set_gitleaks_mode(self, mode: str) -> None:
        """Behaviour for the next fake gitleaks run: clean, finding, tool-error, ..."""
        (self.root / GITLEAKS_MODE_NAME).write_text(mode, encoding="utf-8")

    def set_gitleaks_custom(self, report_text: str, exit_code: int) -> None:
        """The next fake gitleaks run writes exactly `report_text` and exits `exit_code`."""
        (self.root / "custom-report.json").write_text(report_text, encoding="utf-8")
        (self.root / "custom-exit.txt").write_text(str(exit_code), encoding="utf-8")
        self.set_gitleaks_mode("custom")

    def env(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        """Environment entries that route the gates to the fakes."""
        base = {
            "GRITHSTOW_PYTHON": str(self.python),
            "GRITHSTOW_GITLEAKS": str(self.gitleaks),
        }
        return {**base, **(extra or {})}

    def set_spec(
        self,
        tool: str,
        key: str,
        *,
        exit_code: int = 0,
        stdout: str = "",
        stderr: str = "",
        coverage: str | None = None,
    ) -> None:
        """Canned answer for one invocation kind: `--version`, `check`, `format`, `run`.

        `coverage` (pytest `run` only) is written to the file named by the
        `--cov-report=json:<path>` argument, as pytest-cov would; None writes nothing.
        """
        data = self.specs()
        entries = cast(dict[str, Any], data.setdefault(tool, {}))
        entry: dict[str, Any] = {"exit": exit_code, "stdout": stdout, "stderr": stderr}
        if coverage is not None:
            entry["coverage"] = coverage
        entries[key] = entry
        self.spec.write_text(json.dumps(data), encoding="utf-8")

    def specs(self) -> dict[str, Any]:
        if not self.spec.is_file():
            return {}
        return cast(dict[str, Any], json.loads(self.spec.read_text(encoding="utf-8")))

    def invocations(self) -> list[dict[str, Any]]:
        """Every call to the fakes, with argv (first four items) and env NAMES."""
        if not self.log.is_file():
            return []
        lines = self.log.read_text(encoding="utf-8").splitlines()
        return [cast(dict[str, Any], json.loads(line)) for line in lines if line]


def make_fake_tools(tmp_path: Path) -> FakeTools:
    """Write the fake python and the fake gitleaks (with launchers) under tmp_path."""
    root = tmp_path / "fake-tools"
    root.mkdir()
    log = root / "invocations.jsonl"
    spec = root / "specs.json"
    dispatch = root / "fake_python.py"
    dispatch_text = (
        DISPATCH_SOURCE.replace("__REAL__", json.dumps(sys.executable))
        .replace("__SPEC__", json.dumps(str(spec)))
        .replace("__LOG__", json.dumps(str(log)))
    )
    dispatch.write_bytes(dispatch_text.encode("utf-8"))
    gitleaks_script = root / "fake_gitleaks.py"
    gitleaks_text = GITLEAKS_SOURCE.replace("__LOG__", json.dumps(str(log))).replace(
        "__MODE_NAME__", GITLEAKS_MODE_NAME
    )
    gitleaks_script.write_bytes(gitleaks_text.encode("utf-8"))
    return FakeTools(
        root=root,
        python=write_launcher(root, "fake-python", dispatch),
        gitleaks=write_launcher(root, "fake-gitleaks", gitleaks_script),
        log=log,
        spec=spec,
    )


def pytest_invocations(tools: FakeTools) -> list[dict[str, Any]]:
    return [
        call for call in tools.invocations() if call["argv"][:2] == ["-m", "pytest"]
    ]


def names_seen_by(calls: Sequence[dict[str, Any]]) -> set[str]:
    """Union of the environment variable names across the given invocations."""
    seen: set[str] = set()
    for call in calls:
        seen.update(cast(list[str], call["env"]))
    return seen


def commit_files(
    repo: Repo, files: Mapping[str, str | bytes], message: str = "fixture"
) -> str:
    """Write files (text is UTF-8) and commit everything."""
    for rel, content in files.items():
        target = repo.path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        data = content if isinstance(content, bytes) else content.encode("utf-8")
        target.write_bytes(data)
    return repo.commit(message)


def pyproject_text(dependencies: Sequence[str]) -> str:
    listed = ", ".join(json.dumps(item) for item in dependencies)
    return (
        f'[project]\nname = "fixture"\nversion = "0.0.1"\ndependencies = [{listed}]\n'
    )


def other_platform() -> str:
    return "linux" if sys.platform != "linux" else "win32"


def copy_factory(destination: Path) -> Path:
    """A committed copy of this factory: exactly the files the factory's own scan sees.

    The scan set is `git ls-files --cached --others --exclude-standard`, which honours
    .gitignore and .git/info/exclude (local files such as the root-level CSV exports are
    excluded there). The copy is committed with -f only for files in that set.
    """
    listing = git(
        REPO_ROOT, "ls-files", "-z", "--cached", "--others", "--exclude-standard"
    ).stdout
    for rel in listing.split("\0"):
        source = REPO_ROOT / rel
        if not rel or not source.is_file():
            continue
        target = destination / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        # copy2 keeps the mode: on Linux the copy's scripts stay executable as in HEAD.
        shutil.copy2(source, target)
    git(destination, "init", "-q", "-b", "main")
    git(destination, "config", "core.autocrlf", "false")
    git(destination, "add", "-f", "-A")
    git(destination, "commit", "-q", "-m", "factory copy")
    return destination


def run_copy_gates(
    worktree: Path, out: Path, state: Path, only: Sequence[str]
) -> tuple[CompletedProcess[str], dict[str, Any] | None]:
    """Run the copy's own tools/gates/run_all.sh with an explicit report path."""
    env = scrubbed_env(
        {"GRITHSTOW_STATE": str(state), "GRITHSTOW_PYTHON": sys.executable}
    )
    script = worktree / "tools" / "gates" / "run_all.sh"
    args = [str(worktree), "--out", str(out), "--only", ",".join(only)]
    proc = run_bash(script, args, env=env, cwd=worktree)
    if not out.is_file():
        return proc, None
    data: object = json.loads(out.read_text(encoding="utf-8"))
    return proc, cast(dict[str, Any], data) if isinstance(data, dict) else None


def result_status(report: Mapping[str, Any], gate: str) -> str:
    matches = [item for item in report["results"] if item["gate"] == gate]
    assert len(matches) == 1, f"expected one {gate} result"
    return str(matches[0]["status"])


def result_rules(report: Mapping[str, Any], gate: str) -> list[str]:
    matches = [item for item in report["results"] if item["gate"] == gate]
    assert len(matches) == 1, f"expected one {gate} result"
    return [str(finding["rule"]) for finding in matches[0]["findings"]]


# --- helpers added for the second review (R1 to R12) -----------------------------------

INSTALL_SH: Path = REPO_ROOT / "tools" / "hooks" / "install.sh"


def pyright_report(
    diagnostics: Sequence[Mapping[str, Any]] = (),
    *,
    errors: int = 0,
    files: int = 1,
) -> str:
    """pyright --outputjson as it prints it: diagnostics plus a complete summary."""
    summary = {
        "filesAnalyzed": files,
        "errorCount": errors,
        "warningCount": 0,
        "informationCount": 0,
        "timeInSec": 0.1,
    }
    return json.dumps({"generalDiagnostics": list(diagnostics), "summary": summary})


def coverage_json(percent: float | int) -> str:
    """coverage.py's JSON report, reduced to what the gate reads."""
    return json.dumps({"totals": {"percent_covered": percent}})


def set_green_specs(fake_tools: FakeTools, *, percent: float | int = 91.5) -> None:
    """Canned answers for a fully green run: lint, types (with a summary), tests."""
    fake_tools.set_spec("ruff", "--version", stdout="ruff 0.12.0\n")
    fake_tools.set_spec("ruff", "check", stdout="[]")
    fake_tools.set_spec("ruff", "format", stdout="")
    fake_tools.set_spec("pyright", "--version", stdout="pyright 1.1.400\n")
    fake_tools.set_spec("pyright", "run", stdout=pyright_report())
    fake_tools.set_spec("pytest", "--version", stdout="pytest 9.2.0\n")
    fake_tools.set_spec(
        "pytest", "run", stdout="1 passed\n", coverage=coverage_json(percent)
    )


def commit_green_project(repo: Repo) -> str:
    """A project every gate can pass on once the tools are faked (see set_green_specs)."""
    return commit_files(
        repo,
        {
            "pyproject.toml": pyproject_text([]),
            "uv.lock": (
                'version = 1\nrequires-python = "==3.12.*"\n\n'
                '[[package]]\nname = "fixture"\nversion = "0.0.1"\n'
                'source = { virtual = "." }\n\n'
                "[package.metadata]\nrequires-dist = []\n"
            ),
            "src/app.py": "VALUE = 1\n",
            "tests/test_ok.py": "def test_ok() -> None:\n    assert True\n",
        },
    )


def run_gate_cli(
    worktree: Path,
    out: Path,
    state: Path,
    args: Sequence[str],
    *,
    extra_env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> GateRun:
    """run_all.sh with free arguments (--project, --base, ...) and an explicit report."""
    env = scrubbed_env(
        {
            "GRITHSTOW_STATE": str(state),
            "GRITHSTOW_PYTHON": sys.executable,
            **(extra_env or {}),
        }
    )
    proc = run_bash(
        RUN_ALL, [str(worktree), "--out", str(out), *args], env=env, cwd=cwd
    )
    return GateRun(
        returncode=proc.returncode,
        stdout=proc.stdout,
        stderr=proc.stderr,
        out_path=out,
        report=read_json_object(out),
    )


@dataclass(frozen=True, slots=True)
class InstalledHook:
    repo: Path
    hook: Path
    hooks_dir: Path


def install_hook(
    root: Path, name: str, project: str | None, *, linked: bool = False
) -> tuple[InstalledHook, CompletedProcess[str]]:
    """Run tools/hooks/install.sh on a fresh temp repository, never on this repository.

    With `project`, `--project <owner/repo>` is passed. With `linked`, the installer is
    pointed at a linked worktree of the repository instead of the repository itself.
    """
    repo = root / name
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "commit", "-q", "--allow-empty", "-m", "seed")
    target = repo
    if linked:
        target = root / f"{name}-linked"
        git(repo, "worktree", "add", "-q", "-b", "linked", str(target))
    args: list[str] = []
    if project is not None:
        args += ["--project", project]
    args.append(str(target))
    proc = run_bash(INSTALL_SH, args, env=scrubbed_env(), cwd=root)
    hooks_dir = repo / ".git" / "hooks"
    installed = InstalledHook(
        repo=target, hook=hooks_dir / "pre-push", hooks_dir=hooks_dir
    )
    return installed, proc


def project_records(hooks_dir: Path) -> list[Path]:
    """Files next to the installed hook that are neither the hook nor a git sample."""
    if not hooks_dir.is_dir():
        return []
    return sorted(
        item
        for item in hooks_dir.iterdir()
        if item.is_file() and item.name != "pre-push" and item.suffix != ".sample"
    )


def push_lines(*refs: str) -> str:
    """stdin lines as git sends them to a pre-push hook."""
    return "".join(
        f"refs/heads/{ref} {'a' * 40} refs/heads/{ref} {'0' * 40}\n" for ref in refs
    )


def hold_without_sharing(path: Path) -> Callable[[], None]:
    """Make a file or folder unreadable for other processes; return the undo function.

    Windows: an open handle that shares nothing (folders need backup semantics).
    elsewhere: chmod 0 (the gate tests must run as an ordinary user, not root).
    """
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_file = kernel32.CreateFileW
        create_file.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        create_file.restype = wintypes.HANDLE
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL
        generic_read = 0x80000000
        open_existing = 3
        backup_semantics = 0x02000000
        handle = create_file(
            str(path), generic_read, 0, None, open_existing, backup_semantics, None
        )
        if handle is None or handle == ctypes.c_void_p(-1).value:
            raise OSError(ctypes.get_last_error(), f"cannot lock {path.name}")

        def release_handle() -> None:
            close_handle(handle)

        return release_handle
    if getattr(os, "geteuid", lambda: 1)() == 0:
        raise AssertionError(
            "run the gate tests as an ordinary user: root reads a chmod 0 folder"
        )
    original = path.stat().st_mode & 0o7777
    os.chmod(path, 0)

    def restore() -> None:
        os.chmod(path, original)

    return restore


def bash_program(name: str) -> str | None:
    """Where Git Bash finds a program (as a path bash can run), without any checkout."""
    proc = subprocess.run(
        [git_bash(), "-c", f"type -P {name}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=scrubbed_env(),
        timeout=60,
        check=False,
    )
    found = proc.stdout.strip()
    return found if proc.returncode == 0 and found.startswith("/") else None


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


@contextmanager
def spark_models_server() -> Generator[str]:
    """A localhost-only stand-in for the Spark endpoint's /v1/models."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ModelsHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()


# --- helpers added for the third review (V1 to V8) --------------------------------------


def write_dist(site: Path, name: str, version: str, license_text: str = "MIT") -> None:
    """An installed distribution (metadata only) under `site`."""
    dist = site / f"{name}-{version}.dist-info"
    dist.mkdir(parents=True)
    metadata = (
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
        f"License: {license_text}\n"
    )
    (dist / "METADATA").write_text(metadata, encoding="utf-8")


# S0-8 Y3: a reviewed override names the registry and the sha256 digests of the artifacts
# reviewed, equal (as a set) to what the lock record has. The fixtures that review a
# package use these two digests and pin_lock() gives the lock record the same ones.
REVIEWED_REGISTRY = "https://pypi.org/simple"
REVIEWED_DIGESTS: tuple[str, str] = (
    hashlib.sha256(b"s01 reviewed artifact one").hexdigest(),
    hashlib.sha256(b"s01 reviewed artifact two").hexdigest(),
)
_REGISTRY_SOURCE = f'source = {{ registry = "{REVIEWED_REGISTRY}" }}\n'


def reviewed_override(name: str, version: str, spdx: str = "MIT") -> str:
    """One entry of `overrides:` as a YAML line, with registry and digests."""
    digests = ", ".join(f'"{item}"' for item in REVIEWED_DIGESTS)
    return (
        f'  - {{name: {name}, version: "{version}", spdx: {spdx}, '
        f'registry: "{REVIEWED_REGISTRY}", sha256: [{digests}]}}\n'
    )


def pin_lock(text: str) -> str:
    """uv.lock text whose registry records carry the reviewed sdist and wheel digests."""
    first, second = REVIEWED_DIGESTS
    if f"sha256:{first}" in text:
        return text  # already pinned
    url = "https://files.example.invalid/pkg"
    pins = (
        f'sdist = {{ url = "{url}.tar.gz", hash = "sha256:{first}" }}\n'
        "wheels = [\n"
        f'    {{ url = "{url}.whl", hash = "sha256:{second}" }},\n'
        "]\n"
    )
    return text.replace(_REGISTRY_SOURCE, _REGISTRY_SOURCE + pins)


def make_license_factory(root: Path, reviewed: Sequence[tuple[str, str]] = ()) -> Path:
    """A factory root with the real denylist and a licenses.yaml that allows MIT.

    Each (name, version) in `reviewed` gets a reviewed MIT override (with the registry
    and digests that pin_lock() puts in the lock record).
    """
    (root / "config").mkdir(parents=True)
    shutil.copyfile(DENYLIST_PATH, root / "config" / "denylist.yaml")
    overrides = "".join(reviewed_override(name, version) for name, version in reviewed)
    text = f"allowed:\n  - MIT\noverrides:\n{overrides}"
    (root / "config" / "licenses.yaml").write_text(text, encoding="utf-8")
    return root


def license_result(
    workdir: Path,
    files: Mapping[str, str | bytes],
    *,
    installed: Sequence[tuple[str, str]] = (),
    reviewed: Sequence[tuple[str, str]] = (),
) -> GateResult:
    """The license gate on `files`, in process: no git, no checkout, no bash.

    The tree, the installed distributions and the factory root are three separate
    folders under `workdir`, which must be new.
    """
    tree, site = workdir / "tree", workdir / "site"
    tree.mkdir(parents=True)
    site.mkdir()
    for rel, content in files.items():
        target = tree / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        data = content if isinstance(content, bytes) else content.encode("utf-8")
        if reviewed and rel == "uv.lock":
            data = pin_lock(data.decode("utf-8")).encode("utf-8")
        target.write_bytes(data)
    for name, version in installed:
        write_dist(site, name, version)
    factory = make_license_factory(workdir / "factory", reviewed)
    return run_licenses(tree, factory, extra_metadata=str(site))


# Version specifiers shared by the V3 tests. Each is written as it follows a package name.
# INVALID: not a PEP 440 specifier (or has an empty clause), whatever the caller.
INVALID_SPECIFIERS: tuple[tuple[str, str], ...] = (
    ("compatible-one-segment", "~=1"),
    ("local-with-ge", ">=1.0+local"),
    ("local-with-le", "<=1.0+local"),
    ("local-with-gt", ">1.0+local"),
    ("local-with-lt", "<1.0+x"),
    ("local-with-compatible", "~=1.0+x"),
    ("wildcard-with-ge", ">=1.*"),
    ("wildcard-with-lt", "<1.*"),
    ("wildcard-with-compatible", "~=1.0.*"),
    ("space-in-version", "==1 0"),
    ("space-in-dotted-version", "== 1. 0"),
    ("double-operator", ">>1.0"),
    ("reversed-operator", "=>1.0"),
    ("trailing-word", ">=1.0 garbage"),
    ("leading-comma", ",>=1.0"),
    ("trailing-comma", ">=1.0,"),
    ("trailing-comma-and-space", ">=1.0, "),
    ("doubled-comma", ">=1.0,,<2.0"),
    ("comma-only", ","),
    ("operator-only", "=="),
    ("empty-segment", "==1..0"),
    ("trailing-dot", "==1.0."),
    ("second-clause-invalid", ">=1.0,~=1"),
)
# VALID: PEP 440 specifiers a package at version 1.0 satisfies.
VALID_SPECIFIERS: tuple[tuple[str, str], ...] = (
    ("v-prefix", ">=v1.0"),
    ("v-prefix-equal", "==v1.0"),
    ("prefix-wildcard", "==1.*"),
    ("two-segment-wildcard", "==1.0.*"),
    ("arbitrary-equality", "===1.0"),
    ("space-after-operator", "== 1.0"),
    ("range", ">=0.5,<2.0"),
    ("range-with-spaces", ">= 0.5 , < 2.0"),
    ("compatible", "~=1.0"),
    ("zero-padded", "==1.0.0"),
    ("exclusion", "!=2.0"),
    ("pre-release-bound", ">=1.0rc1"),
    ("upper-bound", "<2.0"),
)
# EQUIVALENT: (as the manifest writes it, as uv.lock records it): the same requirement.
EQUIVALENT_SPELLINGS: tuple[tuple[str, str], ...] = (
    (">=1.0 , <2", ">=1.0,<2"),
    ("<2,>=1.0", ">=1.0,<2"),
    (">= 1.0", ">=1.0"),
    ("~= 1.0", "~=1.0"),
    ("== 1.0", "==1.0"),
)

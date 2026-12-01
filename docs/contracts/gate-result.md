# Gate result JSON (S0-1, S0-8)

```python
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal, Protocol

GateName = Literal[
    "lint",
    "types",
    "tests",
    "secrets",
    "licenses",
    "forbidden_source",
    "boundary",
    "product_ci",
]


class GateStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    ERROR = "error"  # tool missing, crashed, timed out or unreadable output; blocks like FAIL
    NOT_APPLICABLE = "not_applicable"  # only where the project profile says so


@dataclass(frozen=True, slots=True, kw_only=True)
class Finding:
    rule: (
        str  # "license.non_commercial", "forbidden_source.word", "secret.<gitleaks id>"
    )
    path: str | None
    line: int | None
    message: str  # a fixed reason, and for a test its name; never other file
    # content, never what a tool printed


@dataclass(frozen=True, slots=True, kw_only=True)
class GateResult:
    gate: GateName
    status: GateStatus
    tool: str
    tool_version: str
    seconds: float
    findings: tuple[Finding, ...] = ()
    detail: str = ""

    @property
    def is_green(self) -> bool: ...  # PASS or NOT_APPLICABLE


@dataclass(frozen=True, slots=True, kw_only=True)
class GateReport:
    schema_version: int
    project: str
    story_id: str
    base_sha: str
    head_sha: str
    ran_at: str
    stage: Literal["local", "ci"]
    results: tuple[GateResult, ...]  # exactly one per gate required at this stage
    coverage_pct: float | None  # whole src folder; None if the tests gate did not run
    # (or ended in ERROR, which a missing or broken coverage report is, or was
    # stopped before every collected test ran)
    passed: (
        bool  # True only for the complete gate set, every gate PASS or an allowed
        # NOT_APPLICABLE; always False for a partial (--only) report
    )
    blocked_reasons: tuple[str, ...]  # one line per red gate, naming the rule


class GateRunner(Protocol):
    def run(
        self,
        worktree: Path,
        *,
        base_sha: str,
        story_id: str,
        stage: Literal["local", "ci"],
    ) -> GateReport: ...
```

- `tools/gates/run_all.sh <worktree>` writes the report to `<state_dir>/gates/<head_sha>.json` (`--out` overrides) and exits 0 only if `passed`. With `--only` the report is partial: `<head_sha>.partial.json`, `passed` false, exit 0 if the requested gates are green. Refused with exit 2: a report path inside the checkout under test, and `<sha>.json` (any commit, any spelling of the path) in the state folder's `gates` folder or any other folder named `gates`, except for a complete run whose `head_sha` it is. CI calls this same script. S0-1 covers the first six gates; S0-8 adds `boundary` (stage `local`), `product_ci` (stage `ci`), the coverage-drop check and PR blocking.
- The report certifies `head_sha`. Lint, types, licenses, secrets and forbidden-source read the blobs of that commit (and, for the last two, untracked files that are not ignored), never files a test can change; tests run last, in a clone with no remote. Before and after the gates every tracked file is read and compared with HEAD (bytes, except that CRLF stands for LF in a file git treats as text at HEAD: the `text` (else `crlf`) and `eol` values of `git check-attr --cached` on an index of HEAD's `.gitattributes` files in the gate's own bare repository, which has the checkout's object format, is written from the blobs already read and opens nothing of the checkout, with no system, global or info attributes and with names matched by the checkout's `core.ignoreCase`, and detection by content for `text=auto` or no statement; any other file must match byte for byte; kind: regular, executable, link; no tracked folder may be a link), and so are HEAD, the index (mode and content of every entry) and the list of untracked files: any difference, an unreadable file or folder, a special file or a submodule makes every gate of the run ERROR with a `checkout.*` finding that names the path. The untracked list is git's, checked against a walk of the checkout: a file git neither tracks, lists nor ignores is an error. A test that changes the bytes, mode, index entry or HEAD of its clone is `tests.modified_tree`. A shallow checkout is an ERROR for secrets and tests, and for forbidden-source of a product repo or with a base: its history is incomplete. Only those need the history; a run without them copies none.
- A git command that fails, or succeeds with a warning, is ERROR. On the checkout only git commands run that start no filter, hook or helper of its config.
- Each tool must leave a complete report of the expected shape, and its exit code must agree with the findings (0 with none, 1 with some); anything else is ERROR. ruff: JSON lists and an empty stderr. pyright: diagnostics and a summary whose `errorCount` equals them and whose `filesAnalyzed` is at least 1. pytest: the summary is its last line, at least one test must pass, the gate's own record of the run is complete (next bullet) and says as many passed tests as the summary, and a missing, empty or malformed coverage report (a number from 0 to 100) is ERROR; a run whose record says that tests did not run is FAIL, also without a summary line or coverage. gitleaks: a JSON list per scan and a log that says nothing but progress (it exits 0 after a git error or a skipped file).
- What the `tests` gate collects is the host's choice: `addopts` is empty, the arguments are the whole tree and then the tree's `testpaths` inside it (so a `conftest.py` there is still loaded at the start), `norecursedirs` and `collect_imported_tests` are pytest's defaults, and `python_files`, `python_classes` and `python_functions` are the defaults plus what the tree adds in the one configuration file pytest reads. Every collected test must run and pass: skipped, xfailed, xpassed, deselected, failed or rerun, or not run to its end (setup, call and teardown; with the class and function it was collected with, and never a generator, or a coroutine in a plain `unittest.TestCase`), is a finding (`tests.skipped`, `tests.xfailed`, `tests.xpassed`, `tests.deselected`, `tests.failed`, `tests.not_run`) that names the file and the test; a tracked file that matches `python_files` (a `conftest.py` aside), or a tracked `test*.txt` with a doctest example or that cannot be read, without a collected test, as pytest's own or an installed plugin's collectors and items find it, and a test class that pytest refuses (a constructor, or a test-named attribute that is no function) or a function or class that the patterns of the start select and pytest does not collect are `tests.not_collected`; code of the tree in a hook that decides unseen which tests a file has or whether a body runs (`pytest_collect_file` for a `.py` file, `pytest_collectstart`, `pytest_make_collect_report`, `pytest_collectreport`, `pytest_pycollect_makemodule`, `pytest_pycollect_makeitem`, `pytest_pyfunc_call`) is `tests.hook`; a changed option or argument, or a pattern that is not in force at some step of the collection, is `tests.options`. Passing takes evidence: each phase is reached and ends without an exception as seen inside every hook of the tree (an exception that such a hook swallows, also of a fixture's setup or one that unittest stores, counts), the test's own code starts and always returns in the call phase and a function it wraps (`functools.wraps`) does so at least once, no class or instance of the tree replaces how unittest runs a test (`run`, `__call__`, `debug`, `subTest`, the cleanups, `_call*`), and every example of a doctest is run (a skipped one is `tests.skipped`). A test for one platform is a platform branch, not a skip. The evidence is a JSON record of the gate's own pytest plugin (`src/grithstow/gates/pytest_record.py`, copied under a random name, loaded with `-p` before any code of the tree): a file the gate makes outside the tests' temp folder, with a mark that the plugin takes out at its start and writes back as the end of the record when the interpreter exits. A record that is missing, unreadable, cut short or without the mark is ERROR. The tests run in the same process, so the record is no barrier against code that sets out to take the plugin apart; the review of the diff is.
- Messages (findings, details, console) give a file, a table or line, a rule and a fixed reason. Package names, versions, requirements, URLs, license texts, test ids, tool output, stderr and exception text are never repeated; a path is, if it is a file of the commit, and the name of a test function (never its parameters) is, if it is a word of a tracked Python file. A rule id from a tool is printed only when it is that tool's own: ruff a code that `ruff rule --all` of the same ruff lists (read once, when there is a finding; a list that cannot be read, or that names anything but one to five capital letters and three or four digits, is ERROR), gitleaks an id of its v8.30.1 release (`src/grithstow/gates/gitleaks_rules.py`; our config adds none), pyright one of its listed rules; anything else is the tool's fixed fallback (`lint.syntax`, `secret.unnamed`, `types.error`). A tool version is its number only.
- Every child process gets an allow-listed environment (`src/grithstow/gates/environment.py`; lanes: `tools/lanes/lane_env.sh`) and starts outside the checkout, except the test run, which starts in its clone. Programs come from absolute PATH entries outside the checkout, whatever way the folder or a link spells it, and the working folder is never importable.
- The scripts (`run_all.sh`, both lanes, `install.sh`) use shell builtins only until the environment and PATH are clean (`tools/gates/clean_env.sh`), so no helper runs before that; programs of the operating system are then called by full path. Each of those scripts is started with privileged Bash (`bash -p <script>`, which the README uses, and CI, whose workflow sets `defaults.run.shell: bash -p -e {0}` so that every run step starts in privileged Bash, or a direct call, whose shebang is `#!/bin/bash -p`), so BASH_ENV, ENV and exported functions are never read before the first guard; a script that is started without `-p` restarts itself that way as its first command. What is not possible: when the caller starts a plain `bash <script>` with BASH_ENV or ENV set, or sources the script, Bash has already run that file as the caller's own shell before any line of the script, and nothing inside the script can undo that. The caller must not let its own shell run a file from a checkout. `run_all.sh` starts python with `-I` and an allow-listed environment. It starts nothing from the worktree or a relative path, with one exception: the running factory's own `.venv`, named by `GRITHSTOW_PYTHON`, when the worktree is the running factory itself (the gates come from that tree anyway). That `.venv` counts only as a real folder at exactly `<factory>/.venv`: not a symbolic link or junction, and its resolved path is itself (`run_all.sh` and `environment.py` both check this). `PYTHONPATH` never reaches python; a partial run may read license metadata of packages that are not installed from its absolute folders outside the checkout, a full run ignores it.
- `--project <owner/repo>` names the repository. Only the running factory's own folder, or `--project fpokrzywa/grithstow_factory` from the caller, is the factory repo; nothing in the tree decides it.
- Policy code and config come from the running factory, never from the worktree under test. (The factory's own CI necessarily runs the PR's copy; the last bullet covers that.) gitleaks runs over `base..HEAD`, over the files, and over every file version in `base..HEAD` and HEAD under neutral names (so a path its built-in rules skip, or content that looks binary, is scanned too), with `--redact`, our config, our empty ignore file, and inline allow comments ignored. The scanned copies hold no config, ignore file or attributes of the tree where gitleaks or git would use them. Local tool state (`.venv`, caches and the like) is left out only where it is untracked. Test skips, deselections and lint, type or scanner suppressions added by the diff are findings.
- Local gates run **before** the first push, so a secret never reaches the remote. If a gate turns red after the PR exists, the PR stays draft with a comment listing `blocked_reasons`.
- Licenses: names and versions from the lockfile, licenses from installed metadata (stdlib `importlib.metadata`; no extra tool). Matching is casefolded with spaces, `-`, `_` and `.` removed, so every spelling of a non-commercial license hits. `OR` needs one allowed, `AND` needs all. Unknown, missing or not installed = FAIL. Overrides in `config/licenses.yaml` pin name, version and SPDX id; one decides for an installed package with missing or wrong metadata (never against a non-commercial one). A package that is not installed passes only if every path to it in `uv.lock` goes through a marker that is certainly false on this platform and a reviewed override allows it; a marker that cannot be evaluated counts as active. `packaging` parses a marker and judges each comparison it reads as uv does: of a Python version, by every PEP 440 operator but `===`, where both versions as written and by their releases alone (uv reads no more) give the same answer, a literal with `.*` after `==` and `!=` being a plain release (digits and dots); of a plain Python version with a space-separated list of plain releases, by `in` and `not in`, where its text, its items and their releases give the same answer; of any other variable by `==`, `!=`, `in` and `not in`. Any other comparison cannot be evaluated (an unknown variable such as an `extra`, a literal with a backslash, a version with an epoch or in another spelling than PEP 440's normal one), nor can anything `packaging` does not parse; `and` and `or` are three-valued. Every package record gets a decision, reached or not. CI installs with `uv sync --frozen`, so that a stale lock reaches the gates, and runs `uv lock --check` after them, always.
- `license.lock_stale`: the dependencies, optional dependencies and dependency groups of `pyproject.toml` differ from what `uv.lock` records for the project, or one of them has no dependency edge from the project (same table and extras, active where the requirement may be) to a package record whose version it allows; also a table uv.lock cannot answer for (poetry, pdm, workspace, overrides, replaced package metadata, build requirements without a record). A build requirement is met only by the installed distribution of that name at the version of a record that is active on this platform (the rule of the license decision), and only when that version satisfies the whole specifier; otherwise `license.unresolved`. Requirements, specifiers and versions are PEP 508 and PEP 440 as the `packaging` library reads them, specifiers are compared as sets of normalized clauses, and a pre-release counts as the version that was resolved. A malformed requirement or specifier anywhere (pyproject.toml, `uv.lock`), an empty clause or pair of parentheses, a wildcard after any operator but `==` and `!=`, or whitespace that PEP 508 does not know included, is ERROR (a build requirement: `license.unresolved`), never repaired; a version that is none meets no requirement. `license.unresolved`: an edge (or an extra it asks for) without a record, a record without a valid version, one that does not come from a package index or whose registry is not a plain https URL (a valid ASCII host name or IP literal, an optional port from 1 to 65535 and a path, whose `%` start two-digit hex escapes; no user, query, fragment or space), or an installed package with a requirement that has no edge, unless its marker is certainly false here for the package and for every extra that is asked for (the marker is the one `packaging` parsed, as written: a `;` in the URL of a direct reference is none; of an unreadable requirement, which never has an edge, it is what follows the first `;`; a folded `Requires-Dist` line is unfolded first). Offline; a direct git, URL or path requirement, dynamic dependencies, an unexpected shape or an unknown lock version is ERROR.
- `boundary` and `product_ci` require an explicit project with a profile in the running factory's `config/gates.yaml`. Missing or unknown projects produce ERROR. Only an all-success result for the exact `head_sha` within the polling window passes `product_ci`. A poll already in progress is subject to the host's own request timeout. No checks, pending past the timeout, skipped or cancelled blocks, unless the project profile says the repo has no CI.
- Tests run with a throwaway profile, temp folder and git config and an empty `GH_CONFIG_DIR`: they execute agent-written code. Coverage of `src` is measured with the gate's own settings, in subprocesses too when a test passes its environment on (`run_all.sh` drops it, so what a test runs through that script is not measured), and reported (`coverage_pct` and `detail`); S0-1 sets no threshold.
- `tests` compares per-file coverage for touched Python source files with their coverage at `base_sha`, following Git-detected renames. New Python source files must reach 80 percent. A file absent from the coverage report counts as zero.
- Added paths are checked across every commit in the range, including merge commits. The story push sends only its branch ref. Added lines of a scanner ignore file are reported with their line numbers.
- A diff that changes `config/denylist.yaml`, `config/licenses.yaml`, `config/gates.yaml`, `src/grithstow/gates/`, `tools/gates/`, `tools/hooks/` or `.github/` forces risk HIGH and is named in the gate summary.

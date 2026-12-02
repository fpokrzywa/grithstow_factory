# Grithstow Factory

Grithstow Factory is Freddie's internal multi-agent build tool. It is never sold or
shipped. Linnake is its first project. The rules are in `AGENTS.md`; the roster, routing
and phases are in `ORCHESTRATOR.md`; the contracts the code follows are in
`docs/contracts/`.

## Layout

| Path | What it holds |
|---|---|
| `src/grithstow/` | The Python package (Python 3.12, `src` layout, typed) |
| `src/grithstow/gates/` | T0 gates: forbidden-source scan, license checker, tool wrappers, JSON report |
| `config/` | `denylist.yaml` (forbidden sources, licenses, exempt lines), `licenses.yaml` (allow-list), `routing.yaml`, `spend.yaml` |
| `tools/gates/run_all.sh` | Runs the gates on a worktree and writes the report; CI calls only this |
| `tools/gates/clean_env.sh` | Cleans the environment and PATH with shell builtins; every script above and below sources it |
| `tools/hooks/` | `pre-push` guard (never push to main) and its installer |
| `tools/lanes/` | `codex.sh` and `spark.sh`, the Codex and Spark worker lanes |
| `tests/` | pytest suites for the above |
| `.github/` | CI workflow and the pull request template |

## Setup

```sh
uv sync --locked        # refuses a pyproject.toml that uv.lock does not reflect
uv run pytest
```

CI installs with `uv sync --frozen` instead, so that the gates run on a stale `uv.lock` and
name the rule, and checks the lock with `uv lock --check` after them.

A product repo should expect `tests.not_collected` for a module named `test_*.py` or
`*_test.py` that holds no test (a helper, abstract bases only, a file emptied of its
tests) or lies in a folder of pytest's default `norecursedirs`.

## Gates

```sh
bash -p tools/gates/run_all.sh <worktree> [--out FILE] [--stage local|ci] \
    [--only lint,types,tests,secrets,licenses,forbidden_source] [--base REF] [--story ID] \
    [--project OWNER/REPO]
```

It writes the JSON report described in `docs/contracts/gate-result.md` (default
`$GRITHSTOW_STATE/gates/<head_sha>.json`) and exits 0 only if every requested gate passed.
A missing tool is a failure, never a skip. The gates certify HEAD: commit first, because a
tracked file that differs from HEAD is an error. A run with `--only` is partial: it writes
`<head_sha>.partial.json` and never has `passed: true`. Only a complete run writes
`<head_sha>.json` in a `gates` folder, and no report goes into the checkout it describes.

`GRITHSTOW_PYTHON` is an absolute path (or a name on PATH) outside the worktree; only the
running factory may be checked with its own `.venv`. The script drops the rest of the
caller's environment, starts python with `-I`, and runs nothing from the worktree. Reports
and logs name the file, the line and the rule; they never quote a file or a tool.

| Gate | Tool |
|---|---|
| lint | ruff (check and format) |
| types | pyright, strict |
| tests | pytest with coverage, in a throwaway clone with an allow-listed environment |
| secrets | gitleaks on files and history, our config, our empty ignore file, inline allow comments ignored |
| licenses | in-house checker on `uv.lock` (which must reflect `pyproject.toml`) and installed metadata (`importlib.metadata`) |
| forbidden_source | in-house word scan, terms from `config/denylist.yaml` only |

Policy code and config come from the running factory, never from the tree under test.

The forbidden-source rule and its fourteen exempt lines are specified in
`docs/contracts/forbidden-source-scan.md`. Nothing but those lines may spell a term from
the denylist; tests build their canaries at run time.

## Push guard

Install it once, from a normal shell, before any agent-made push:

```sh
bash -p tools/hooks/install.sh --project fpokrzywa/grithstow_factory
```

`--project` says which project the repository belongs to (`fpokrzywa/grithstow_factory` or
`fpokrzywa/linnake`); it is recorded next to the hook, and no other GitHub repository is
accepted. `--force` replaces a different hook or record.

It refuses every push that is not a story or phase branch: `main` however it is spelled,
other branches, tags and deletions. The remote URL decides the rest: story and phase
branches to `fpokrzywa/grithstow_factory` or a local path, story branches only to
`fpokrzywa/linnake`, nothing anywhere else.

## Lanes

```sh
GRITHSTOW_TIER=T3 bash -p tools/lanes/codex.sh <worktree> <ticket-file>
GRITHSTOW_SPARK_URL=http://<host>:<port>/v1 bash -p tools/lanes/spark.sh <worktree> <task-file>
```

The prompt goes to the CLI on stdin. The model is always passed explicitly from
`config/routing.yaml`. The sandbox is `workspace-write` or `read-only`, never wider. The
CLI gets the allow-listed environment of `tools/lanes/lane_env.sh`.

## Line endings

`.gitattributes` forces LF for every text file, so shell scripts survive `core.autocrlf`
on Windows.

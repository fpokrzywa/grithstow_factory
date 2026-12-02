# Worktree and run(agent, worktree, prompt) (S0-4, S0-5, S0-6)

```python
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal, Protocol


class Vendor(StrEnum):
    CLAUDE = "claude"
    CODEX = "codex"


@dataclass(frozen=True, slots=True, kw_only=True)
class Worktree:
    project: str
    story_id: str
    path: Path
    branch: str  # story/<id>
    base_ref: str  # phase/p1 for the factory; per project
    base_sha: str
    touches: tuple[str, ...]


class Worktrees(Protocol):
    def start(
        self, project: str, story_id: str, touches: tuple[str, ...]
    ) -> Worktree: ...
    def finish(
        self, wt: Worktree
    ) -> None: ...  # refuses if it would lose uncommitted work
    def commit(
        self, wt: Worktree, message: str, paths: tuple[str, ...]
    ) -> str: ...  # sha
    def push(self, wt: Worktree) -> None: ...  # refs/heads/story/<id> only


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentSpec:
    vendor: Vendor
    role: Literal["test_writer", "builder", "reviewer"]
    tier: Literal["T2", "T3", "T4"]
    model: str  # resolved from config/routing.yaml, always passed explicitly
    effort: str | None
    timeout_s: int
    mode: Literal["edit", "read_only"]
    attempt: int


class RunStatus(StrEnum):
    OK = "ok"
    NO_CHANGE = "no_change"  # edit mode, nothing to commit
    TIMEOUT = "timeout"
    AGENT_ERROR = "agent_error"  # non-zero exit or unreadable output
    RATE_LIMITED = "rate_limited"  # pause the lane
    POLICY_VIOLATION = "policy_violation"  # see violations; nothing is committed


@dataclass(frozen=True, slots=True, kw_only=True)
class RunResult:  # same shape for both vendors
    schema_version: int
    status: RunStatus
    spec: AgentSpec
    story_id: str
    base_sha: str
    head_sha: str  # == base_sha when nothing was committed
    commits: tuple[str, ...]
    changed_paths: tuple[str, ...]
    violations: tuple[str, ...]
    final_message: str
    transcript: Path
    transcript_sha256: str
    exit_code: int | None
    started_at: str
    minutes: float
    tokens_in: int | None  # None = not reported, never 0
    tokens_out: int | None
    error: str | None


class AgentRunner(Protocol):
    def run(self, agent: AgentSpec, worktree: Worktree, prompt: str) -> RunResult: ...
```

`base_sha` in `RunResult` is the branch head when the run started.

**The host commits, the agent edits.** A worktree's gitdir is outside the Codex sandbox, and granting it would also expose hooks, config and other refs. Same path for both vendors; trailers `Story:`, `Built-By: <vendor>/<model>`, `Attempt:`. Staging is by explicit path (never `add -A`): changed files inside `touches`. A change outside is a violation. Tool droppings (`.remember/`, `.claude/`, `.codex/`, `.tmp/`, `.venv/`) are never staged.

Runner rules
- Prompt goes in on stdin, never argv. Order: role brief, AGENTS.md rules, ticket, feedback. It says the agent is a worker, since a worktree's CLAUDE.md describes the orchestrator. Executables are resolved with `shutil.which` (`codex` is a `.cmd` shim).
- The child environment is an allow-list. If any `*_API_KEY` for either vendor is set, the run is refused (rule 6). `TEMP` and `TMP` point at `<worktree>/.tmp`.
- Never a permission-bypass or full-access mode. Codex: `workspace-write` for edit, `read-only` for review. Claude: a fixed, listed tool set from `config/factory.yaml`; no push, no `gh`, no network tools. The adapter never writes `.claude/settings*.json`.
- The child tree dies with the host (Windows Job Object, process group elsewhere) and on timeout.
- Before and after each run compare refs other than the story branch, HEAD's branch, local git config and hooks; any change is a violation.
- The transcript is scanned: an absolute or `..` path into a configured forbidden root (the parent folder of this repo, except this repo and `work_root`) is a violation and the job is BLOCKED (rule 1). This detects; neither sandbox prevents reads.
- Transcripts go to `<state_dir>/transcripts/<story>/<attempt>-<role>.jsonl`, secret-redacted before they are written, never committed.

Worktree rules
- A worktree that was not completely prepared (a failed or killed sync, a crash in `git worktree add`) is prepared again by the next `start`. A checkout without the ready mark was never handed out: if its lock says `initializing`, or it has no index, a stale `index.lock`, a null HEAD, no `.git`, or missing or cut tracked files, the next `start` or `finish` removes the remains through the factory's own removal (or restores every tracked file) and, for `start`, makes it again. Any other lock is refused, and so is a checkout without the mark that holds work (a commit made in it, a staged or tracked edit, or an untracked file that is neither a dropping nor ignored by git). A registration that says `initializing` (or holds only its lock), has no HEAD or a null one and no index, and whose folder is missing, empty or holds only `.git`, holds no work whatever commits the story branch already has. The droppings `.tmp/`, `.claude/`, `.codex/` and `.remember/` are ignored through the repository's `info/exclude`, so they never block `finish` or enter a commit.
- `work_root` comes from `GRITHSTOW_WORK` or `config/factory.yaml`; never under Windows Temp, never inside a checkout. `start` is idempotent. The host creates `.venv` from the shared uv cache (`uv sync --frozen --offline`) before the agent starts; agents call `.venv` tools directly and never sync.
- `finish` removes only a path that is under `work_root` and listed by `git worktree list`. The runner has stopped the story's processes before it calls `finish`. `finish` first moves the whole folder aside, in one rename on the same volume, and retries that for about 3 seconds; on Windows the rename fails while a file or a folder in it is open, but not while a program runs from it or a library of it is loaded, so before anything is deleted every file of the moved folder is checked for that (opening it for writing is refused then). If one is in use the folder is moved back and the attempt is repeated within the same 3 seconds; after that nothing has changed: the folder is whole, at its place, registered, and `WorktreeError` says so. Only a folder moved aside is deleted, by the factory's own code, which never enters a link or junction (it removes the link itself), never lets git delete recursively, and looks at each entry again at the moment it removes it. A link or junction that leaves the worktree is refused before the move, except the POSIX symbolic links of a virtual environment, which are unlinked and not followed. Another worktree inside the folder is refused, and so is another repository, except below `.tmp/`, which is temporary by this contract and may hold anything. A removal that was interrupted can be finished by calling `finish` or `start` again. A file that appears in a folder that is being removed is never deleted: what is left is kept as `.preserved-<id>-<random>` beside the worktrees, and the call that keeps it raises `WorktreeError` once with the full path of the kept folder (the registration is gone, so the next call works). If the old path exists again when a removal ends, or is occupied when one is resumed, `WorktreeError` names both folders. Success is never reported while something was kept. The branch is kept.

Push rules (allow-list, not deny-list)
- `tools/hooks/pre-push` (S0-1), copied into the common git dir's `hooks/`, reads the ref lines git gives it and refuses unless every remote ref is `refs/heads/story/<id>` or `refs/heads/phase/p<n>`, is not a delete, and the remote is this project's: a GitHub URL is accepted only if it is the repository recorded in `grithstow-project` next to the hook, which `install.sh --project <owner/repo>` writes (required; the two known projects only; replacing another record needs `--force`; refused where git uses another hooks folder). An absolute local path is accepted without a record. The hook runs only programs of `/usr/bin` and `/bin`. That covers `HEAD:main`, `+`, `--all`, `--mirror`, tags and `refs/heads/main`. A read-only repo in `config/denylist.yaml` is always refused; a product repo accepts story refs only.
- `push` (S0-4) builds the full refspec itself, checks the same list, and never passes `--no-verify` or force. Agents never push.

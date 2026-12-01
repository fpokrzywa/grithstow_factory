import json
import math
import os
import re
import shutil
import signal
import subprocess
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from typing import cast

from grithstow.gates.environment import (
    FIXED_VARIABLES,
    PROFILE_VARIABLES,
    SYSTEM_VARIABLES,
    is_inside,
    safe_search_path,
)
from grithstow.worktrees import Worktree, process

from .data import LIMIT, array, comment_body, marked, number, parse, record, string
from .model import CiState, PrError, PrState, PullRequest
from .story import SHA

_FIELDS = "number,url,title,headRefName,baseRefName,headRefOid,isDraft,state"
_REPO = r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+"
_URL = re.compile(rf"https://[A-Za-z0-9.-]+/({_REPO})/pull/([1-9][0-9]{{0,17}})")
_PENDING = {"queued", "in_progress", "requested", "waiting", "pending"}
_CONCLUSIONS = {
    "success",
    "failure",
    "cancelled",
    "skipped",
    "action_required",
    "neutral",
    "stale",
    "timed_out",
    "startup_failure",
}
_DRAFT_REFUSAL = (
    b"draft pull requests are not available on this plan",
    b"draft pull requests are not supported in this repository",
    b"draft pull requests are not supported on this repository",
)


class _DraftUnavailableError(PrError):
    pass


def _checkouts(path: Path) -> tuple[Path, ...]:
    return tuple(
        folder for folder in (path, *path.parents) if (folder / ".git").exists()
    )


class GhPrHost:
    def __init__(
        self,
        repo: str,
        *,
        program: str | Path | None = None,
        timeout_s: float = 60,
    ) -> None:
        if not re.fullmatch(_REPO, repo) or repo.rsplit("/", 1)[1] in {".", ".."}:
            raise PrError("Invalid GitHub repository.")
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise PrError("Invalid gh timeout.")
        self._repo = repo
        self._program = Path(program) if program is not None else None
        self._timeout = timeout_s

    def _run(
        self,
        args: list[str],
        *,
        body: str | None = None,
        payload: bytes = b"",
        worktree: Path | None = None,
        draft: bool = False,
    ) -> bytes:
        try:
            current = Path.cwd().resolve()
            factory = Path(__file__).resolve().parents[3]
            blocked = (*_checkouts(current), *_checkouts(factory))
            if worktree is not None:
                blocked += (worktree.resolve(),)
            scratch = Path(gettempdir()).resolve()
            if _checkouts(scratch) or any(is_inside(scratch, root) for root in blocked):
                raise PrError("gh requires a temporary directory outside checkouts.")
            search = [
                entry
                for entry in safe_search_path(os.environ.get("PATH", ""), blocked)
                if not _checkouts(Path(entry).resolve())
            ]
            program = self._program
            if program is None:
                name = "gh.exe" if os.name == "nt" else "gh"
                for entry in search:
                    candidate = Path(entry) / name
                    if shutil.which(str(candidate)) and not _checkouts(
                        candidate.resolve().parent
                    ):
                        program = candidate
                        break
                if program is None:
                    raise PrError("Could not locate gh on an absolute tool path.")
            if (
                not program.is_absolute()
                or not program.is_file()
                or _checkouts(program.resolve().parent)
                or any(is_inside(program, root) for root in blocked)
            ):
                raise PrError("gh must be an absolute program outside checkouts.")
            names = SYSTEM_VARIABLES | PROFILE_VARIABLES
            env = {
                key: value for key, value in os.environ.items() if key.upper() in names
            }
            env.update(FIXED_VARIABLES)
            env.update(
                PATH=os.pathsep.join(search),
                GH_PROMPT_DISABLED="1",
                NO_COLOR="1",
                GH_BROWSER="false",
                BROWSER="false",
                GH_PAGER="",
                PAGER="",
            )
            with TemporaryDirectory(dir=scratch) as folder:
                neutral = Path(folder)
                if body is not None:
                    body_file = neutral / "body"
                    body_file.write_bytes(body.encode())
                    args = [*args, "--body-file", str(body_file)]
                # Windows can interpret batch arguments even without shell=True.
                if (
                    os.name == "nt"
                    and program.resolve().suffix.lower() in {".cmd", ".bat"}
                    and any(
                        re.search(r'["%&|<>^!\r\n()]', arg)
                        for arg in (str(program), *args)
                    )
                ):
                    raise PrError("Unsafe argument for a Windows batch launcher.")
                return self._execute(program, args, neutral, env, payload, draft=draft)
        except PrError:
            raise
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            pass
        raise PrError("Could not complete the gh operation.")

    def _execute(
        self,
        program: Path,
        args: list[str],
        cwd: Path,
        env: dict[str, str],
        payload: bytes,
        *,
        draft: bool,
    ) -> bytes:
        # Files prevent an untrusted response from accumulating in memory.
        with (
            (cwd / "stdin").open("w+b") as source,
            (cwd / "stdout").open("w+b") as out,
            (cwd / "stderr").open("w+b") as err,
        ):
            source.write(payload)
            source.seek(0)
            with subprocess.Popen(
                [str(program), *args],
                cwd=cwd,
                env=env,
                stdin=source,
                stdout=out,
                stderr=err,
                start_new_session=os.name != "nt",
                creationflags=0x00000004 if os.name == "nt" else 0,
            ) as child:
                if os.name == "nt":
                    # Reuse the worktree runner's suspended Windows job setup.
                    communicate_job = cast(
                        "Callable[[subprocess.Popen[bytes], float], tuple[bytes, bytes]]",
                        vars(process)["_communicate_job"],
                    )
                    communicate_job(child, self._timeout)
                else:
                    try:
                        child.wait(timeout=self._timeout)
                    except BaseException:
                        with suppress(ProcessLookupError):
                            os.killpg(child.pid, signal.SIGKILL)
                        raise
            out.seek(0)
            err.seek(0)
            data, diagnostic = out.read(LIMIT + 1), err.read(4097)
            if len(data) > LIMIT or len(diagnostic) > 4096:
                raise PrError("gh output exceeds the size limit.")
            if child.returncode or diagnostic:
                if (
                    draft
                    and child.returncode == 1
                    and not data
                    and any(reason in diagnostic.lower() for reason in _DRAFT_REFUSAL)
                ):
                    raise _DraftUnavailableError(
                        "The host does not support native drafts."
                    )
                raise PrError("gh failed to complete the PR operation.")
            return data

    def _number(self, url: str) -> int:
        match = _URL.fullmatch(url)
        if match is None or match[1].casefold() != self._repo.casefold():
            raise PrError("PR URL does not identify the configured repository.")
        return int(match[2])

    def _pr(self, raw: object) -> PullRequest:
        value = record(raw)
        ref = string(value.get("url"))
        state_raw = string(value.get("state")).lower()
        state: PrState
        if state_raw == "open":
            state = "open"
        elif state_raw == "closed":
            state = "closed"
        elif state_raw == "merged":
            state = "merged"
        else:
            raise PrError("Invalid PR state.")
        draft = value.get("isDraft")
        head = string(value.get("headRefOid"))
        branch = string(value.get("headRefName"))
        base = string(value.get("baseRefName"))
        title = string(value.get("title"))
        if (
            number(value.get("number")) != self._number(ref)
            or not isinstance(draft, bool)
            or not SHA.fullmatch(head)
            or not branch
            or not base
        ):
            raise PrError("Invalid PR fields.")
        return PullRequest(
            ref=ref,
            head_branch=branch,
            base_branch=base,
            head_sha=head,
            draft=draft or title.startswith("[draft] "),
            state=state,
        )

    def find(self, head_branch: str) -> PullRequest | None:
        # The equals spelling is unnecessary for the story refs accepted by publish.
        if not head_branch or head_branch.startswith("-"):
            raise PrError("Invalid PR branch.")
        found = array(
            parse(
                self._run(
                    [
                        "pr",
                        "list",
                        "--repo",
                        self._repo,
                        "--head",
                        head_branch,
                        "--state",
                        "all",
                        "--json",
                        _FIELDS,
                    ]
                )
            )
        )
        if len(found) > 1:
            raise PrError("More than one PR exists for the branch.")
        if not found:
            return None
        pr = self._pr(found[0])
        if pr.head_branch != head_branch:
            raise PrError("PR belongs to another branch.")
        return pr

    def open_draft(self, wt: Worktree, title: str, body: str) -> PullRequest:
        if any(
            not arg or arg.startswith("-") for arg in (title, wt.branch, wt.base_ref)
        ):
            raise PrError("Invalid PR creation arguments.")
        prefix = ["pr", "create", "--repo", self._repo]
        refs = ["--base", wt.base_ref, "--head", wt.branch, "--title"]
        try:
            data = self._run(
                [*prefix, "--draft", *refs, title],
                body=body,
                worktree=wt.path,
                draft=True,
            )
        except _DraftUnavailableError:
            data = self._run(
                [*prefix, *refs, f"[draft] {title}"], body=body, worktree=wt.path
            )
        ref = data.decode("ascii", "replace").rstrip("\r\n")
        created = self._number(ref)
        pr = self._pr(
            parse(
                self._run(
                    ["pr", "view", ref, "--repo", self._repo, "--json", _FIELDS],
                    worktree=wt.path,
                )
            )
        )
        if (
            self._number(pr.ref) != created
            or pr.head_branch != wt.branch
            or pr.base_branch != wt.base_ref
            or pr.state != "open"
            or not pr.draft
        ):
            raise PrError("Created PR does not match the requested draft.")
        return pr

    def update(self, pr: PullRequest, *, body: str) -> None:
        self._number(pr.ref)
        self._run(["pr", "edit", pr.ref, "--repo", self._repo], body=body)

    def _comments_path(self, pr: PullRequest) -> str:
        return f"repos/{self._repo}/issues/{self._number(pr.ref)}/comments"

    def _comments(self, path: str) -> list[tuple[int, str]]:
        rows = array(parse(self._run(["api", f"{path}?per_page=100"])))
        if len(rows) >= 100:
            raise PrError("PR comment listing may be incomplete.")
        comments = [record(row) for row in rows]
        return [(number(row.get("id")), string(row.get("body"))) for row in comments]

    def comment(self, pr: PullRequest, marker: str, body: str) -> None:
        body = comment_body(marker, body)
        path = self._comments_path(pr)
        matches = [
            key for key, existing in self._comments(path) if marked(marker, existing)
        ]
        if len(matches) > 1:
            raise PrError("Duplicate PR comment marker.")
        method = "POST"
        if matches:
            method = "PATCH"
            path = f"repos/{self._repo}/issues/comments/{matches[0]}"
        result = record(
            parse(
                self._run(
                    ["api", "--method", method, path, "--input", "-"],
                    payload=json.dumps({"body": body}).encode(),
                )
            )
        )
        if string(result.get("body")) != body or (
            matches and result.get("id") != matches[0]
        ):
            raise PrError("PR comment response does not match the update.")
        number(result.get("id"))

    def comments(self, pr: PullRequest) -> tuple[str, ...]:
        return tuple(body for _, body in self._comments(self._comments_path(pr)))

    def ci(self, sha: str) -> CiState:
        if not SHA.fullmatch(sha):
            raise PrError("Invalid check-run SHA.")
        value = record(
            parse(
                self._run(
                    [
                        "api",
                        f"repos/{self._repo}/commits/{sha}/check-runs?per_page=100",
                    ]
                )
            )
        )
        runs = array(value.get("check_runs"))
        total = value.get("total_count", len(runs))
        if type(total) is not int or total != len(runs) or len(runs) >= 100:
            raise PrError("Check-run listing may be incomplete.")
        states: set[CiState] = set()
        for raw in runs:
            run = record(raw)
            status = string(run.get("status"))
            conclusion = run.get("conclusion")
            if status in _PENDING and "conclusion" in run and conclusion is None:
                states.add("pending")
            elif status == "completed" and string(conclusion) in _CONCLUSIONS:
                states.add("success" if conclusion == "success" else "failure")
            else:
                raise PrError("Invalid check-run status or conclusion.")
            if "head_sha" in run and run["head_sha"] != sha:
                raise PrError("Check run belongs to another commit.")
        if "failure" in states:
            return "failure"
        if "pending" in states:
            return "pending"
        return "success" if states else "none"

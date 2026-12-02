import json
import os
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from grithstow.worktrees import Worktree

from .data import LIMIT, array, comment_body, marked, parse, record, string
from .model import CiState, PrError, PullRequest
from .story import worktree_head


class LocalPrHost:
    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def _file(self, branch: str) -> Path:
        return self._folder / (sha256(branch.encode()).hexdigest() + ".json")

    def _read(self, branch: str) -> dict[str, object] | None:
        try:
            with self._file(branch).open("rb") as source:
                return record(parse(source.read(LIMIT + 1)))
        except FileNotFoundError:
            return None
        except OSError:
            raise PrError("Could not read the local PR.") from None

    def _write(
        self, branch: str, value: dict[str, object], *, create: bool = False
    ) -> None:
        data = json.dumps(value).encode()
        if len(data) > LIMIT:
            raise PrError("Local PR exceeds the size limit.")
        try:
            with NamedTemporaryFile(dir=self._folder, delete=False) as scratch:
                path = Path(scratch.name)
                try:
                    scratch.write(data)
                    scratch.close()
                    if create:
                        os.link(path, self._file(branch))
                    else:
                        os.replace(path, self._file(branch))
                finally:
                    scratch.close()
                    path.unlink(missing_ok=True)
        except OSError:
            raise PrError("Could not save the local PR.") from None

    def find(self, head_branch: str) -> PullRequest | None:
        value = self._read(head_branch)
        if value is None:
            return None
        return PullRequest(
            ref=self._file(head_branch).stem,
            head_branch=head_branch,
            base_branch=string(value.get("base")),
            head_sha=string(value.get("head")),
            draft=True,
            state="open",
        )

    def open_draft(self, wt: Worktree, title: str, body: str) -> PullRequest:
        head = worktree_head(wt) if (wt.path / ".git").exists() else wt.base_sha
        self._write(
            wt.branch,
            {
                "base": wt.base_ref,
                "head": head,
                "title": title,
                "body": body,
                "comments": [],
            },
            create=True,
        )
        return PullRequest(
            ref=self._file(wt.branch).stem,
            head_branch=wt.branch,
            base_branch=wt.base_ref,
            head_sha=head,
            draft=True,
            state="open",
        )

    def _existing(self, pr: PullRequest) -> dict[str, object]:
        value = self._read(pr.head_branch)
        if value is None or pr.ref != self._file(pr.head_branch).stem:
            raise PrError("Local PR does not exist.")
        return value

    def update(self, pr: PullRequest, *, body: str) -> None:
        value = self._existing(pr)
        value.update(body=body, head=pr.head_sha)
        self._write(pr.head_branch, value)

    def comment(self, pr: PullRequest, marker: str, body: str) -> None:
        body = comment_body(marker, body)
        value = self._existing(pr)
        bodies = [string(item) for item in array(value.get("comments"))]
        matches = [
            index for index, existing in enumerate(bodies) if marked(marker, existing)
        ]
        if len(matches) > 1:
            raise PrError("Duplicate local PR comment marker.")
        if matches:
            bodies[matches[0]] = body
        else:
            bodies.append(body)
        value["comments"] = bodies
        self._write(pr.head_branch, value)

    def comments(self, pr: PullRequest) -> tuple[str, ...]:
        return tuple(string(item) for item in array(self._existing(pr).get("comments")))

    def ci(self, sha: str) -> CiState:
        return "none"

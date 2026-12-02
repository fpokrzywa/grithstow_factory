import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import cast

from grithstow.agents import AgentSpec
from grithstow.agents.transcript import redact
from grithstow.gates.matching import matching_terms
from grithstow.jobs import FileJobStore, JobStore
from grithstow.prs import data, story
from grithstow.prs.story import worktree_head
from grithstow.tickets import Ticket
from grithstow.worktrees import Worktree
from grithstow.worktrees.process import decode as decode_path

from .model import ReviewError, Verdict
from .verdict import decode

COMMENT_LIMIT = 65536
_git = cast("Callable[..., bytes]", vars(story)["_git"])
_job_path = cast("Callable[[FileJobStore, str], Path]", vars(FileJobStore)["_path"])


def snapshot(wt: Worktree, head: str) -> tuple[bytes, dict[str, tuple[int, ...]]]:
    if worktree_head(wt) != head:
        raise ReviewError("The worktree head differs from the PR head.")
    config = _git(wt.path, "config", "--includes", "--null", "--name-only", "--list")
    if any(entry.lower().startswith(b"filter.") for entry in config.split(b"\0")):
        raise ReviewError("Git filters prevent safe worktree inspection.")
    entries = _git(wt.path, "ls-files", "--stage", "-z")
    flags = _git(wt.path, "ls-files", "-v", "-z")
    if any(entry.startswith(b"160000 ") for entry in entries.split(b"\0")) or any(
        entry[:1] == b"S" or entry[:1].islower() for entry in flags.split(b"\0")
    ):
        raise ReviewError("Git status cannot verify all worktree files.")
    if _git(
        wt.path,
        "-c",
        "core.excludesFile=",
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
        "--ignore-submodules=none",
    ):
        raise ReviewError("The review worktree has uncommitted changes.")
    refs = _git(wt.path, "for-each-ref", "--format=%(refname) %(objectname) %(symref)")
    names = _git(
        wt.path,
        "ls-files",
        "-z",
        "--cached",
        "--others",
        "--exclude=/.tmp/",
        "--exclude=/.venv/",
        "--exclude=/.claude/",
        "--exclude=/.codex/",
        "--exclude=/.remember/",
    )
    # Include ignored project files without opening them.
    return refs, {
        decode_path(name): _file_state(wt.path / decode_path(name))
        for name in names.split(b"\0")
        if name
    }


def _file_state(path: Path) -> tuple[int, ...]:
    info = path.lstat()
    return info.st_mode, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def clean_text(
    text: str, terms: tuple[tuple[str, ...], ...], *, digests: tuple[str, ...] = ()
) -> str:
    text = redact(text)
    if matching_terms(text, terms, digests=digests):
        return "[REDACTED]"
    return text


def sanitize(
    verdict: Verdict,
    terms: tuple[tuple[str, ...], ...],
    *,
    digests: tuple[str, ...] = (),
) -> Verdict:
    return replace(
        verdict,
        blocking=tuple(
            replace(
                item,
                file=clean_text(item.file, terms, digests=digests),
                why=clean_text(item.why, terms, digests=digests),
            )
            for item in verdict.blocking
        ),
        criteria=tuple(
            replace(
                check,
                covered_by=tuple(
                    clean_text(text, terms, digests=digests)
                    for text in check.covered_by
                ),
            )
            for check in verdict.criteria
        ),
        notes=tuple(clean_text(text, terms, digests=digests) for text in verdict.notes),
    )


def comment_body(
    verdict: Verdict,
    marker: str,
    terms: tuple[tuple[str, ...], ...],
    *,
    digests: tuple[str, ...] = (),
) -> str:
    checks = tuple(
        replace(check, criterion=clean_text(check.criterion, terms, digests=digests))
        for check in verdict.criteria
    )
    detail = asdict(replace(verdict, criteria=checks))
    del detail["nonce"], detail["verdict"]
    body = clean_text(
        json.dumps(detail, ensure_ascii=False, indent=2), terms, digests=digests
    )
    # A literal angle bracket cannot open an HTML comment or close the code block.
    body = body.replace("<", r"\u003c").replace("`", r"\u0060")
    summary = f"{marker}\n{verdict.verdict}"
    comment = f"{summary}\n\n```json\n{body}\n```"
    return comment if len(comment.encode()) <= COMMENT_LIMIT else summary


def cache_path(
    store: JobStore, ticket: Ticket, head: str, pr_ref: str, order: str
) -> Path | None:
    if not isinstance(store, FileJobStore):
        return None
    job = _job_path(store, ticket.id)
    key = hashlib.sha256(
        json.dumps((head, pr_ref, order, ticket.acceptance_criteria)).encode()
    )
    return job.with_suffix(f".review-{key.hexdigest()}.json")


def load(
    path: Path, ticket: Ticket, head: str, specs: tuple[AgentSpec, ...]
) -> tuple[Verdict, ...] | None:
    try:
        with path.open("rb") as stream:
            payload = stream.read(data.LIMIT + 1)
    except FileNotFoundError:
        return None
    records = data.array(data.parse(payload))
    verdicts: list[Verdict] = []
    for raw, spec in zip(records, specs, strict=True):
        obj = data.record(raw)
        for index, check in enumerate(data.array(obj["criteria"])):
            data.record(check)["criterion"] = ticket.acceptance_criteria[index]
        verdict = decode(
            json.dumps(obj, ensure_ascii=False, separators=(",", ":")),
            story_id=ticket.id,
            head_sha=head,
            nonce=data.string(obj["nonce"]),
            vendor=spec.vendor,
            model=spec.model,
            limit=data.LIMIT,
        )
        if (
            tuple(check.criterion for check in verdict.criteria)
            != ticket.acceptance_criteria
        ):
            raise ValueError("Incomplete saved criteria.")
        verdicts.append(verdict)
    return tuple(verdicts)


def save(path: Path, verdicts: tuple[Verdict, ...]) -> None:
    records: list[dict[str, object]] = []
    for verdict in verdicts:
        record = asdict(
            replace(
                verdict,
                criteria=tuple(
                    replace(check, criterion="") for check in verdict.criteria
                ),
            )
        )
        records.append(record)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(
                json.dumps(records, ensure_ascii=False, separators=(",", ":")).encode()
            )
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            temporary.replace(path)
        finally:
            stream.close()
            temporary.unlink(missing_ok=True)

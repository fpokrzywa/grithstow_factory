"""On-disk comparison state for interrupted Claude runs."""

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import NamedTuple, cast

from .model import AgentError
from .transcript import redact

_MAX_BYTES = 16 * 1024 * 1024
_METADATA = {
    ".git",
    "Git HEAD branch",
    "Git gitdir",
    "Git commondir",
    "Git index entries",
    "Git config",
    "Git worktree config",
}
_HOOKS = {"Git hooks", "Default Git hooks"}


class Baseline(NamedTuple):
    metadata: dict[str, object]
    refs: dict[str, str]
    files: dict[str, str]

    def encode(self) -> bytes:
        data = json.dumps(
            self._asdict(), separators=(",", ":"), sort_keys=True
        ).encode()
        checksum = hashlib.sha256(data).hexdigest().encode()
        if len(checksum) + 1 + len(data) > _MAX_BYTES:
            raise AgentError("The repository snapshot exceeds the size limit.")
        # Only names can contain arbitrary text. Check them before persisting anything.
        if any(redact(key) != key for key in (*self.files, *self.refs, *self.metadata)):
            raise AgentError("Unsafe name in repository snapshot.")
        for key in _HOOKS:
            if any(redact(name) != name for name in _mapping(self.metadata[key])):
                raise AgentError("Unsafe hook name in repository snapshot.")
        return checksum + b"\n" + data


def read_baseline(path: Path) -> bytes | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        return b""
    try:
        if stat.S_ISREG(info.st_mode) and 0 < info.st_size <= _MAX_BYTES:
            with path.open("rb") as stream:
                data = stream.read(info.st_size + 1)
            if len(data) == info.st_size:
                return data
    except OSError:
        pass
    return b""


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _mapping(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError
    return cast("dict[str, object]", value)


def _relative(name: str) -> bool:
    return (
        "\x00" not in name
        and all(part not in {"", ".", ".."} for part in name.split("/"))
        and not Path(name).anchor
        and (os.sep == "/" or "\\" not in name)
    )


def _fingerprint(value: object) -> bool:
    return value is None or (
        isinstance(value, str)
        and re.fullmatch(r"[0-9]+:[0-9a-f]{64}", value) is not None
    )


def decode_baseline(data: bytes, branch: str) -> Baseline:
    checksum, separator, payload = data.partition(b"\n")
    if not separator or hashlib.sha256(payload).hexdigest().encode() != checksum:
        raise ValueError
    state = _mapping(json.loads(payload, object_pairs_hook=_unique))
    if state.keys() != {"metadata", "refs", "files"}:
        raise ValueError
    metadata = _mapping(state["metadata"])
    refs = _mapping(state["refs"])
    files = _mapping(state["files"])
    if (_METADATA | _HOOKS) - metadata.keys() or f"refs/heads/{branch}" not in refs:
        raise ValueError
    for key, value in metadata.items():
        if key in _HOOKS:
            if not all(
                _relative(k) and _fingerprint(v) for k, v in _mapping(value).items()
            ):
                raise ValueError
        elif key == "Git index entries":
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError
        elif not (
            (
                key in _METADATA
                or (
                    key.startswith(".claude/")
                    and key.count("/") == 1
                    and _relative(key)
                    and Path(key).match(".claude/settings*.json")
                )
            )
            and _fingerprint(value)
        ):
            raise ValueError
    if not all(
        key.startswith("refs/")
        and _relative(key)
        and isinstance(value, str)
        and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value)
        for key, value in refs.items()
    ) or not all(
        _relative(key)
        and isinstance(value, str)
        and re.fullmatch(
            r"[0-9]+:[0-9]+:-?[0-9]+:-?[0-9]+:[0-9]+|tracked:(?:deleted|directory|[0-9]+:[0-9a-f]{64})",
            value,
        )
        for key, value in files.items()
    ):
        raise ValueError
    return Baseline(
        metadata, cast("dict[str, str]", refs), cast("dict[str, str]", files)
    )

"""CV-fix B: the Baseline snapshot file, its limits and the strictness of decoding."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import pytest

from grithstow.agents import baseline as baseline_module
from grithstow.agents.baseline import Baseline, decode_baseline, read_baseline
from grithstow.agents.model import AgentError

BRANCH = "story/X-1"
SHA = "a" * 40
NO_MESSAGE = r"^$"  # the decoder raises a bare ValueError
FINGERPRINT = "12:" + "b" * 64
# Shaped like a vendor key, built in parts so no scanner sees one literal.
SECRET_NAME = "sk-" + "ant-api03-" + "Zq9" * 10 + "AA"
HOOK_KEYS = ("Git hooks", "Default Git hooks")
PLAIN_KEYS = (
    ".git",
    "Git HEAD branch",
    "Git gitdir",
    "Git commondir",
    "Git config",
    "Git worktree config",
)

State = dict[str, dict[str, object]]


def valid_state() -> State:
    metadata: dict[str, object] = {}
    for key in PLAIN_KEYS:
        metadata[key] = None
    metadata.update({key: {} for key in HOOK_KEYS})
    metadata["Git index entries"] = "c" * 64
    return {
        "metadata": metadata,
        "refs": {f"refs/heads/{BRANCH}": SHA},
        "files": {"a.txt": "1:2:3:4:5"},
    }


def blob(state: object) -> bytes:
    payload = json.dumps(state).encode()
    return hashlib.sha256(payload).hexdigest().encode() + b"\n" + payload


def snapshot(state: State) -> Baseline:
    return Baseline(
        metadata=state["metadata"],
        refs={key: str(value) for key, value in state["refs"].items()},
        files={key: str(value) for key, value in state["files"].items()},
    )


def test_a_valid_snapshot_survives_encode_and_decode() -> None:
    original = snapshot(valid_state())

    assert decode_baseline(original.encode(), BRANCH) == original


def test_encode_refuses_a_snapshot_over_the_size_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(baseline_module, "_MAX_BYTES", 100)

    with pytest.raises(AgentError, match="exceeds the size limit"):
        snapshot(valid_state()).encode()


def test_encode_refuses_a_secret_shaped_file_name() -> None:
    state = valid_state()
    state["files"] = {SECRET_NAME: "1:2:3:4:5"}

    with pytest.raises(AgentError, match="Unsafe name"):
        snapshot(state).encode()


def test_encode_refuses_a_secret_shaped_hook_name() -> None:
    state = valid_state()
    state["metadata"]["Git hooks"] = {SECRET_NAME: None}

    with pytest.raises(AgentError, match="Unsafe hook name"):
        snapshot(state).encode()


def test_read_baseline_returns_none_for_a_missing_file(tmp_path: Path) -> None:
    assert read_baseline(tmp_path / "absent") is None


def test_read_baseline_returns_the_bytes_of_a_regular_file(tmp_path: Path) -> None:
    path = tmp_path / "base"
    path.write_bytes(b"hello")

    assert read_baseline(path) == b"hello"


def test_read_baseline_returns_empty_for_an_empty_file(tmp_path: Path) -> None:
    path = tmp_path / "base"
    path.write_bytes(b"")

    assert read_baseline(path) == b""


def test_read_baseline_returns_empty_for_a_folder(tmp_path: Path) -> None:
    assert read_baseline(tmp_path) == b""


def test_read_baseline_returns_empty_when_the_file_cannot_be_examined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(self: Path, *, follow_symlinks: bool = False) -> object:
        raise PermissionError

    monkeypatch.setattr(Path, "lstat", refuse)

    assert read_baseline(tmp_path / "base") == b""


def test_read_baseline_returns_empty_when_the_file_cannot_be_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "base"
    path.write_bytes(b"hello")

    def refuse(self: Path, *args: object, **kwargs: object) -> object:
        raise PermissionError

    monkeypatch.setattr(Path, "open", refuse)

    assert read_baseline(path) == b""


def test_read_baseline_returns_empty_when_the_file_changes_size_while_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "base"
    path.write_bytes(b"hello")

    def shorter(self: Path, *args: object, **kwargs: object) -> io.BytesIO:
        return io.BytesIO(b"hi")

    monkeypatch.setattr(Path, "open", shorter)

    assert read_baseline(path) == b""


def test_decode_refuses_data_without_a_separator_or_a_matching_checksum() -> None:
    with pytest.raises(ValueError, match=NO_MESSAGE):
        decode_baseline(b"no newline here", BRANCH)
    with pytest.raises(ValueError, match=NO_MESSAGE):
        decode_baseline(b"0" * 64 + b"\n{}", BRANCH)


def test_decode_refuses_duplicate_keys() -> None:
    payload = b'{"files":{},"files":{},"metadata":{},"refs":{}}'
    data = hashlib.sha256(payload).hexdigest().encode() + b"\n" + payload

    with pytest.raises(ValueError, match=NO_MESSAGE):
        decode_baseline(data, BRANCH)


def test_decode_refuses_a_payload_that_is_not_an_object() -> None:
    with pytest.raises(ValueError, match=NO_MESSAGE):
        decode_baseline(blob([1, 2]), BRANCH)


def test_decode_refuses_unexpected_or_missing_top_level_keys() -> None:
    state: dict[str, object] = dict(valid_state())
    state["extra"] = {}
    with pytest.raises(ValueError, match=NO_MESSAGE):
        decode_baseline(blob(state), BRANCH)
    del state["extra"], state["files"]
    with pytest.raises(ValueError, match=NO_MESSAGE):
        decode_baseline(blob(state), BRANCH)


def test_decode_refuses_missing_metadata_entries() -> None:
    state = valid_state()
    del state["metadata"]["Git config"]

    with pytest.raises(ValueError, match=NO_MESSAGE):
        decode_baseline(blob(state), BRANCH)


def test_decode_refuses_a_snapshot_without_the_story_branch_ref() -> None:
    state = valid_state()
    state["refs"] = {"refs/heads/other": SHA}

    with pytest.raises(ValueError, match=NO_MESSAGE):
        decode_baseline(blob(state), BRANCH)


@pytest.mark.parametrize(
    "hooks",
    [{"../escape": None}, {"hook": "not-a-fingerprint"}, {"/abs": None}],
)
def test_decode_refuses_bad_hook_entries(hooks: dict[str, object]) -> None:
    state = valid_state()
    state["metadata"]["Git hooks"] = hooks

    with pytest.raises(ValueError, match=NO_MESSAGE):
        decode_baseline(blob(state), BRANCH)


def test_decode_accepts_a_good_hook_entry() -> None:
    state = valid_state()
    state["metadata"]["Git hooks"] = {"pre-commit": FINGERPRINT, "post": None}

    assert decode_baseline(blob(state), BRANCH).metadata["Git hooks"] == {
        "pre-commit": FINGERPRINT,
        "post": None,
    }


@pytest.mark.parametrize("entries", ["short", 5, "G" * 64])
def test_decode_refuses_a_bad_index_digest(entries: object) -> None:
    state = valid_state()
    state["metadata"]["Git index entries"] = entries

    with pytest.raises(ValueError, match=NO_MESSAGE):
        decode_baseline(blob(state), BRANCH)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("Git config", "not-a-fingerprint"),
        (".claude/other.txt", None),
        (".claude/sub/settings.json", None),
        ("unknown key", None),
    ],
)
def test_decode_refuses_bad_other_metadata(key: str, value: object) -> None:
    state = valid_state()
    state["metadata"][key] = value

    with pytest.raises(ValueError, match=NO_MESSAGE):
        decode_baseline(blob(state), BRANCH)


def test_decode_accepts_claude_settings_metadata() -> None:
    state = valid_state()
    state["metadata"][".claude/settings.local.json"] = FINGERPRINT

    decoded = decode_baseline(blob(state), BRANCH)

    assert decoded.metadata[".claude/settings.local.json"] == FINGERPRINT


@pytest.mark.parametrize(
    "refs",
    [
        {f"refs/heads/{BRANCH}": "xyz"},
        {f"refs/heads/{BRANCH}": SHA, "heads/loose": SHA},
        {f"refs/heads/{BRANCH}": SHA, "refs/heads/../up": SHA},
        {f"refs/heads/{BRANCH}": 7},
    ],
)
def test_decode_refuses_bad_refs(refs: dict[str, object]) -> None:
    state = valid_state()
    state["refs"] = refs

    with pytest.raises(ValueError, match=NO_MESSAGE):
        decode_baseline(blob(state), BRANCH)


@pytest.mark.parametrize(
    "files",
    [
        {"a.txt": "garbage"},
        {"../up.txt": "1:2:3:4:5"},
        {"a.txt": 9},
    ],
)
def test_decode_refuses_bad_file_entries(files: dict[str, object]) -> None:
    state = valid_state()
    state["files"] = files

    with pytest.raises(ValueError, match=NO_MESSAGE):
        decode_baseline(blob(state), BRANCH)


def test_decode_accepts_tracked_markers_for_files() -> None:
    state = valid_state()
    state["files"] = {
        "gone.txt": "tracked:deleted",
        "dir": "tracked:directory",
        "kept.txt": "tracked:3:" + "d" * 64,
    }

    assert decode_baseline(blob(state), BRANCH).files == state["files"]

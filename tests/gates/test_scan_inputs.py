"""S0-1 B10: an unreadable input is an error, and UTF-16 text is text.

A tracked file that cannot be read is an error, never a silent skip. UTF-16 text (with a
byte order mark) is decoded before the binary check, so a UTF-16 dependency manifest is
scanned. Real binary data with no text encoding stays skipped.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from repo_support import FORBIDDEN_TERMS, GateRun, Repo, gate_findings, gate_result
from s01_support import commit_files

TERM = FORBIDDEN_TERMS[0]


def is_root() -> bool:
    return bool(getattr(os, "geteuid", lambda: 1)() == 0)


def test_utf16_dependency_manifest_is_scanned(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    repo = new_repo("utf16-manifest")
    manifest = f"{TERM}==1.0\n".encode("utf-16")
    commit_files(repo, {"requirements-dev.txt": manifest})

    result = run_gates(repo.path, only=["forbidden_source"])

    assert result.report is not None, result.output
    assert gate_result(result.report, "forbidden_source")["status"] == "fail", (
        result.output
    )
    hits = [
        item
        for item in gate_findings(result.report, "forbidden_source")
        if item["path"] == "requirements-dev.txt"
    ]
    assert hits, result.output


def test_utf16_text_without_a_term_passes(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    repo = new_repo("utf16-clean")
    commit_files(repo, {"notes.txt": "plain words in utf-16\n".encode("utf-16")})

    result = run_gates(repo.path, only=["forbidden_source"])

    assert result.report is not None, result.output
    assert gate_result(result.report, "forbidden_source")["status"] == "pass"


def test_binary_data_containing_a_term_is_still_skipped(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    repo = new_repo("binary-control")
    payload = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00" + TERM.encode("ascii")
    commit_files(repo, {"asset.bin": payload + b"\x00\xff\xfe"})

    result = run_gates(repo.path, only=["forbidden_source"])

    assert result.report is not None, result.output
    assert gate_result(result.report, "forbidden_source")["status"] == "pass"


def _hold_without_sharing(path: Path) -> Callable[[], None]:
    """Open path with no sharing so other openers fail; return the release function."""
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
        share_none = 0
        open_existing = 3
        file_attribute_normal = 0x80
        handle = create_file(
            str(path),
            generic_read,
            share_none,
            None,
            open_existing,
            file_attribute_normal,
            None,
        )
        if handle is None or handle == ctypes.c_void_p(-1).value:
            raise OSError(ctypes.get_last_error(), f"cannot lock {path.name}")

        def release() -> None:
            close_handle(handle)

        return release
    raise RuntimeError("_hold_without_sharing is only used on win32")


def _make_unreadable(path: Path) -> Callable[[], None]:
    """chmod 0 the file (POSIX); return the function that restores it."""
    os.chmod(path, 0)

    def restore() -> None:
        os.chmod(path, 0o644)

    return restore


def test_unreadable_tracked_file_is_an_error(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
) -> None:
    if sys.platform != "win32" and is_root():
        pytest.fail(
            "test_unreadable_tracked_file_is_an_error needs a non-root POSIX user: "
            "root reads a chmod 0 file, so the file is never unreadable. "
            "Run the gate tests as an ordinary user."
        )
    repo = new_repo("unreadable")
    commit_files(repo, {"clean.py": "value = 1\n", "locked.py": "value = 2\n"})
    target = repo.path / "locked.py"
    release = (
        _hold_without_sharing(target)
        if sys.platform == "win32"
        else _make_unreadable(target)
    )
    try:
        result = run_gates(repo.path, only=["forbidden_source"])
    finally:
        release()

    assert result.report is not None, result.output
    gate = gate_result(result.report, "forbidden_source")
    assert gate["status"] == "error", result.output
    # The error must name the unreadable file, so git or another cause cannot pass.
    assert "locked.py" in json.dumps(gate), result.output
    assert result.report["passed"] is False

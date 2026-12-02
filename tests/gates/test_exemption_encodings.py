"""S0-1 R8: an exemption is counted against the decoding of the finding, in any encoding.

One exemption excuses one occurrence of its line at its path, whatever the file's
encoding: UTF-8, or UTF-16 in either byte order with or without a byte order mark. A
second copy of the line in any decoding is still reported, and an unchanged exempt line
is neither reported nor reported stale. The tests re-encode AGENTS.md (the file with an
exempt line) in a committed copy of this factory, which is the running factory for that
run, so its exemption list really applies.
"""

from __future__ import annotations

import codecs
from collections.abc import Callable
from pathlib import Path

import pytest
from repo_support import FORBIDDEN_TERMS, REPO_ROOT, git
from s01_support import copy_factory, run_copy_gates

EXEMPT_LINE_INDEX = 5  # line 6 of AGENTS.md
TERM = FORBIDDEN_TERMS[0]

Encoder = Callable[[str], bytes]
ENCODERS: dict[str, Encoder] = {
    "utf8-mark": lambda text: codecs.BOM_UTF8 + text.encode("utf-8"),
    "utf16le-mark": lambda text: codecs.BOM_UTF16_LE + text.encode("utf-16-le"),
    "utf16le": lambda text: text.encode("utf-16-le"),
    "utf16be-mark": lambda text: codecs.BOM_UTF16_BE + text.encode("utf-16-be"),
    "utf16be": lambda text: text.encode("utf-16-be"),
}
WIDE = ("utf16le-mark", "utf16le", "utf16be-mark", "utf16be")


def original_lines() -> list[str]:
    text = (REPO_ROOT / "AGENTS.md").read_bytes().decode("utf-8")
    lines = text.replace("\r\n", "\n").rstrip("\n").split("\n")
    assert any(term in lines[EXEMPT_LINE_INDEX] for term in FORBIDDEN_TERMS), (
        "AGENTS.md line 6 moved"
    )
    return lines


@pytest.fixture(scope="module")
def factory_copy(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return copy_factory(tmp_path_factory.mktemp("encodings") / "factory")


def scan_agents(
    copy: Path, tmp_path: Path, name: str, data: bytes
) -> list[tuple[str, int | None]]:
    """Commit `data` as AGENTS.md of the copy and return (rule, line) of its findings."""
    (copy / "AGENTS.md").write_bytes(data)
    git(copy, "add", "-f", "-A")
    git(copy, "commit", "-q", "--allow-empty", "-m", f"AGENTS.md as {name}")
    proc, report = run_copy_gates(
        copy, tmp_path / "report.json", tmp_path / "state", ["forbidden_source"]
    )
    assert report is not None, proc.stdout + proc.stderr
    result = next(
        item for item in report["results"] if item["gate"] == "forbidden_source"
    )
    assert result["status"] in ("pass", "fail"), result
    return [(item["rule"], item["line"]) for item in result["findings"]]


@pytest.mark.parametrize("name", sorted(ENCODERS))
def test_an_unchanged_exempt_line_is_excused_in_every_encoding(
    name: str, factory_copy: Path, tmp_path: Path
) -> None:
    text = "\n".join(original_lines()) + "\n"

    found = scan_agents(factory_copy, tmp_path, name, ENCODERS[name](text))

    assert found == [], f"{name}: {found}"


@pytest.mark.parametrize("name", sorted(ENCODERS))
def test_a_second_copy_of_the_exempt_line_is_reported_in_every_encoding(
    name: str, factory_copy: Path, tmp_path: Path
) -> None:
    lines = original_lines()
    second = len(lines) + 1
    text = "\n".join([*lines, lines[EXEMPT_LINE_INDEX]]) + "\n"

    found = scan_agents(factory_copy, tmp_path, name, ENCODERS[name](text))

    assert found == [("forbidden_source.word", second)], f"{name}: {found}"


@pytest.mark.parametrize("name", ["utf16le-mark", "utf16be"])
def test_a_changed_exempt_line_loses_its_exemption_in_utf16(
    name: str, factory_copy: Path, tmp_path: Path
) -> None:
    lines = original_lines()
    lines[EXEMPT_LINE_INDEX] += " changed"
    text = "\n".join(lines) + "\n"

    found = scan_agents(factory_copy, tmp_path, name, ENCODERS[name](text))

    assert sorted(found, key=str) == sorted(
        [
            ("forbidden_source.word", EXEMPT_LINE_INDEX + 1),
            ("forbidden_source.exemption_stale", None),
        ],
        key=str,
    ), f"{name}: {found}"


@pytest.mark.parametrize("name", ["utf16be-mark", "utf16le"])
def test_another_term_line_is_reported_while_the_exempt_line_stays_excused(
    name: str, factory_copy: Path, tmp_path: Path
) -> None:
    lines = original_lines()
    added = len(lines) + 1
    text = "\n".join([*lines, f"import {TERM}"]) + "\n"

    found = scan_agents(factory_copy, tmp_path, name, ENCODERS[name](text))

    assert found == [("forbidden_source.word", added)], f"{name}: {found}"


def test_a_copy_in_another_decoding_of_the_same_file_is_still_a_second_copy(
    factory_copy: Path, tmp_path: Path
) -> None:
    # UTF-8 text with the exempt line, then (after an even number of bytes) a UTF-16
    # copy of it: the file reads as UTF-8 and as UTF-16, once each. One exemption
    # excuses one of the two occurrences, not one per decoding.
    lines = original_lines()
    head = ("\n".join(lines) + "\n").encode("utf-8")
    if len(head) % 2:
        head += b"\n"
    tail = ("\n" + lines[EXEMPT_LINE_INDEX] + "\n").encode("utf-16-le")

    found = scan_agents(factory_copy, tmp_path, "mixed", head + tail)

    words = [item for item in found if item[0] == "forbidden_source.word"]
    assert len(words) == 1, found
    assert not [item for item in found if item[0].endswith("exemption_stale")], found

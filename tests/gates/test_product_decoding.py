"""S0-1b T8: base and HEAD are compared under the same decoding for product scans.

An untouched line must never count as added because another line (or the whole file)
changed its encoding. Two encoding changes are checked: a base file that is ASCII and a
HEAD that is Latin-1 (the base reads the same under Latin-1), and a base file that is
UTF-8 and a HEAD that is UTF-16 with a byte-order mark. A genuinely added line with the
forbidden term is still found, in both encodings, and at its own line only.

The scan runs the real gate in product mode (--project fpokrzywa/linnake with --base).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from repo_support import FORBIDDEN_TERMS, GateRun, Repo, gate_findings, read_json_object
from s01_support import commit_files, run_gate_cli

TERM = FORBIDDEN_TERMS[0]
OLD_LINE = f"import {TERM}\n"
PRODUCT = "fpokrzywa/linnake"
Found = list[tuple[str, str | None, int | None]]


def scan(repo: Repo, tmp_path: Path, base: str) -> tuple[GateRun, Found]:
    result = run_gate_cli(
        repo.path,
        tmp_path / "report.json",
        tmp_path / "state",
        ["--only", "forbidden_source", "--base", base, "--project", PRODUCT],
    )
    report = read_json_object(tmp_path / "report.json")
    assert report is not None, result.output
    found: Found = [
        (item["rule"], item["path"], item["line"])
        for item in gate_findings(report, "forbidden_source")
    ]
    return result, found


def test_ascii_to_latin1_leaves_an_untouched_term_line_alone(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    # Hole today: HEAD is read as Latin-1, but the base (ASCII, so also Latin-1) is not
    # read that way, so the old term line counts as added.
    repo = new_repo("decoding-ascii-latin1")
    base = commit_files(repo, {"legacy.py": f"a = 1\n{OLD_LINE}".encode()}, "base")
    commit_files(
        repo,
        {"legacy.py": f'a = 1\n{OLD_LINE}b = "caf\xe9"\n'.encode("latin-1")},
        "latin-1 line",
    )

    result, found = scan(repo, tmp_path, base)

    assert found == [], (found, result.output)


def test_ascii_to_latin1_still_reports_a_term_line_added_in_latin1(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    # Control: the added line is the only one with the term, and it is reported at its
    # own line whatever the encoding of the rest of the file.
    repo = new_repo("decoding-ascii-latin1-added")
    base = commit_files(repo, {"legacy.py": b"a = 1\n"}, "base")
    commit_files(
        repo,
        {"legacy.py": f"a = 1\nimport {TERM}  # caf\xe9\n".encode("latin-1")},
        "latin-1 term line",
    )

    _, found = scan(repo, tmp_path, base)

    assert found == [("forbidden_source.word", "legacy.py", 2)], found


def test_utf8_to_utf16_leaves_an_untouched_term_line_alone(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    # Hole today: HEAD is UTF-16 (with its byte-order mark), the base is UTF-8 and has no
    # UTF-16 reading, so the unchanged term line counts as added.
    repo = new_repo("decoding-utf8-utf16")
    base = commit_files(repo, {"legacy.py": f"a = 1\n{OLD_LINE}".encode()}, "base")
    commit_files(
        repo,
        {"legacy.py": f"a = 1\n{OLD_LINE}b = 2\n".encode("utf-16")},
        "utf-16 rewrite",
    )

    result, found = scan(repo, tmp_path, base)

    assert found == [], (found, result.output)


def test_utf8_to_utf16_still_reports_a_term_line_added_in_utf16(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    # Control: the term line is new in the UTF-16 file and is reported at its line.
    repo = new_repo("decoding-utf8-utf16-added")
    base = commit_files(repo, {"legacy.py": b"a = 1\n"}, "base")
    commit_files(
        repo,
        {"legacy.py": f"a = 1\n{OLD_LINE}".encode("utf-16")},
        "utf-16 term line",
    )

    _, found = scan(repo, tmp_path, base)

    assert found == [("forbidden_source.word", "legacy.py", 2)], found


# --- S0-1b U9: base and HEAD are read the same way: a byte-order change is no new line ---
# A file that changes between byte orders (UTF-16 or UTF-32, little to big endian and back,
# with or without a byte-order mark) reports only the lines that were added. The untouched
# term line is read the same way in both trees; a genuinely added term line is reported at
# its own line.
BOMS: dict[tuple[str, str], bytes] = {
    ("utf-16", "le"): b"\xff\xfe",
    ("utf-16", "be"): b"\xfe\xff",
    ("utf-32", "le"): b"\xff\xfe\x00\x00",
    ("utf-32", "be"): b"\x00\x00\xfe\xff",
}


def wide_bytes(text: str, codec: str, endian: str, mark: bool) -> bytes:
    data = text.encode(f"{codec}-{endian}")
    return BOMS[(codec, endian)] + data if mark else data


ORDER_CASES: list[tuple[str, str, str, bool]] = [
    (codec, base_endian, head_endian, mark)
    for codec in ("utf-16", "utf-32")
    for base_endian, head_endian in (("le", "be"), ("be", "le"))
    for mark in (True, False)
]
ORDER_IDS = [
    f"{codec}-{base}-to-{head}-{'mark' if mark else 'no-mark'}"
    for codec, base, head, mark in ORDER_CASES
]


@pytest.mark.parametrize(
    ("codec", "base_endian", "head_endian", "mark"), ORDER_CASES, ids=ORDER_IDS
)
def test_an_untouched_term_line_is_not_added_when_the_byte_order_changes(
    new_repo: Callable[[str], Repo],
    tmp_path: Path,
    codec: str,
    base_endian: str,
    head_endian: str,
    mark: bool,
) -> None:
    # Hole today: HEAD's reading in its own byte order is compared with the base's reading
    # in that same order, which is the wrong reading of the base; the line counts as added.
    repo = new_repo(f"order-{codec}-{base_endian}{head_endian}-{mark}")
    base = commit_files(
        repo,
        {"legacy.py": wide_bytes(f"a = 1\n{OLD_LINE}", codec, base_endian, mark)},
        "base",
    )
    commit_files(
        repo,
        {
            "legacy.py": wide_bytes(
                f"a = 1\n{OLD_LINE}b = 2\n", codec, head_endian, mark
            )
        },
        "byte order changed",
    )

    result, found = scan(repo, tmp_path, base)

    assert found == [], (found, result.output)


# --- S0-1b V8: the byte-order test must be able to fail --------------------------------------
# The test above needs no finding at all, and the one it replaces wrote an ASCII base, so a
# scanner that dropped every finding of a file whose byte order changed passed both. These
# write the base in the base encoding, keep one historical matching line, add a distinct
# matching line and assert that line number alone. A scanner that reports nothing for a
# changed byte order fails them; so does one that reports the historical line as well.
NEW_LINE = f"import {TERM}  # added\n"
BASE_TEXT = f"a = 1\n{OLD_LINE}"
HEAD_TEXT = f"a = 1\n{OLD_LINE}b = 2\n{NEW_LINE}"  # the added line is line 4
ADDED_LINE = 4


@pytest.mark.parametrize(
    ("codec", "base_endian", "head_endian", "mark"), ORDER_CASES, ids=ORDER_IDS
)
def test_a_term_line_added_with_a_byte_order_change_is_reported_at_its_line(
    new_repo: Callable[[str], Repo],
    tmp_path: Path,
    codec: str,
    base_endian: str,
    head_endian: str,
    mark: bool,
) -> None:
    # Replaces the weaker positive test (ASCII base, base_endian unused): the base is
    # encoded in base_endian and still holds the historical matching line.
    repo = new_repo(f"order-strict-{codec}-{base_endian}{head_endian}-{mark}")
    base = commit_files(
        repo,
        {"legacy.py": wide_bytes(BASE_TEXT, codec, base_endian, mark)},
        "base",
    )
    commit_files(
        repo,
        {"legacy.py": wide_bytes(HEAD_TEXT, codec, head_endian, mark)},
        "byte order changed and a term line added",
    )

    result, found = scan(repo, tmp_path, base)

    assert found == [("forbidden_source.word", "legacy.py", ADDED_LINE)], (
        found,
        result.output,
    )


# Every pair of encodings of the base and of HEAD: UTF-8 with and without a mark, and
# UTF-16 and UTF-32 in both byte orders with and without a mark (width, endian and mark
# each change, and each stays the same in some pair). One repository, one run.
Encoding = tuple[str, bool]  # (python codec name, with a byte-order mark)
ENCODINGS: tuple[Encoding, ...] = (
    ("utf-8", False),
    ("utf-8", True),
    *(
        (f"{codec}-{endian}", mark)
        for codec in ("utf-16", "utf-32")
        for endian in ("le", "be")
        for mark in (False, True)
    ),
)


def encoding_label(encoding: Encoding) -> str:
    name, mark = encoding
    return name.replace("-", "") + ("bom" if mark else "")


def encode_as(text: str, encoding: Encoding) -> bytes:
    name, mark = encoding
    if name == "utf-8":
        data = text.encode("utf-8")
        return b"\xef\xbb\xbf" + data if mark else data
    codec, endian = name.rsplit("-", 1)
    return wide_bytes(text, codec, endian, mark)


def test_only_the_added_line_is_reported_for_every_pair_of_encodings(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    # One file per (base encoding, HEAD encoding). Each keeps its historical matching
    # line (line 2) and adds one (line 4); the findings must be exactly those line-4 ones.
    # Dropping findings on an encoding change, or reporting the old line, both fail.
    repo = new_repo("order-every-pair")
    pairs = [(old, new) for old in ENCODINGS for new in ENCODINGS]
    paths = {
        pair: f"pairs/{encoding_label(pair[0])}__to__{encoding_label(pair[1])}.py"
        for pair in pairs
    }
    base = commit_files(
        repo, {paths[pair]: encode_as(BASE_TEXT, pair[0]) for pair in pairs}, "base"
    )
    commit_files(
        repo,
        {paths[pair]: encode_as(HEAD_TEXT, pair[1]) for pair in pairs},
        "every encoding changed, a term line added",
    )

    result, found = scan(repo, tmp_path, base)

    expected = sorted(
        ("forbidden_source.word", path, ADDED_LINE) for path in paths.values()
    )
    got = sorted((rule, str(path), line) for rule, path, line in found)
    missing = [item for item in expected if item not in got]
    extra = [item for item in got if item not in expected]
    assert (missing, extra) == ([], []), (
        f"missing {missing[:5]} ({len(missing)}), extra {extra[:5]} ({len(extra)})"
    )
    assert len(got) == len(expected), result.output

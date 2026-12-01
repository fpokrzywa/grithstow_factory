"""S0-1c Y5: the marker of a readable Requires-Dist is the one packaging parsed.

A direct reference (`name @ url`) may hold ';' in its path, query or fragment: that is the
URL, not a marker. Text after such a ';' that would read as a certainly false marker must
not take the requirement's edge away. A real marker after ' ; ' decides. Readable lines
without a URL are judged as before, and text packaging cannot read keeps today's rule: the
text after its first ';' is the marker.

missing_edges(lock, index, requires) counts the requirements of a locked package that no
edge of its record covers and whose marker is not certainly false here.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from grithstow.gates.lockfile import Lock, missing_edges, read_lock

PARENT = "zzparent"
URL = "https://example.invalid/pkg"

LOCK = (
    "version = 1\n"
    'requires-python = "==3.12.*"\n\n'
    "[[package]]\n"
    'name = "fixture"\n'
    'version = "0.0.1"\n'
    'source = { virtual = "." }\n'
    "dependencies = [\n"
    f'    {{ name = "{PARENT}" }},\n'
    "]\n\n"
    "[package.metadata]\n"
    f'requires-dist = [{{ name = "{PARENT}", specifier = "==1.0" }}]\n\n'
    "[[package]]\n"
    f'name = "{PARENT}"\n'
    'version = "1.0"\n'
    'source = { registry = "https://pypi.org/simple" }\n'
)


def parent_lock(tmp_path: Path) -> tuple[Lock, int]:
    """A lock whose package has no edge at all, so every needed requirement is missed."""
    (tmp_path / "uv.lock").write_text(LOCK, encoding="utf-8")
    lock = read_lock(tmp_path)
    index = next(i for i, node in enumerate(lock.nodes) if node.name == PARENT)
    return lock, index


OTHER = (
    f"sys_platform=='{'win32' if sys.platform != 'win32' else 'linux'}'"  # false here
)
HERE = f"sys_platform=='{sys.platform}'"  # true here
UNKNOWN = "platform_release>='5'"  # cannot be told here

# (case, Requires-Dist, how many edges it needs)
DIRECT: tuple[tuple[str, str, int], ...] = (
    # ';' inside the URL, text after it that would read as a certainly false marker
    ("semicolon-in-path", f"zzchild @ {URL};{OTHER}", 1),
    ("semicolon-in-query", f"zzchild @ {URL}?a=1;{OTHER}", 1),
    ("semicolon-in-fragment", f"zzchild @ {URL}#egg=x;{OTHER}", 1),
    ("semicolon-after-fragment-mark", f"zzchild @ {URL}#;{OTHER}", 1),
    ("two-semicolons", f"zzchild @ {URL};a=1;{OTHER}", 1),
    ("semicolon-and-extras", f"zzchild[x] @ {URL};{OTHER}", 1),
    # a real marker after ' ; ' decides, whatever the URL holds
    ("real-false-marker", f"zzchild @ {URL};{HERE} ; {OTHER}", 0),
    ("real-false-marker-url-false-looking", f"zzchild @ {URL};{OTHER} ; {OTHER}", 0),
    ("real-true-marker", f"zzchild @ {URL};{OTHER} ; {HERE}", 1),
    ("real-unknown-marker", f"zzchild @ {URL};{OTHER} ; {UNKNOWN}", 1),
    ("real-false-marker-in-fragment", f"zzchild @ {URL}#x;{HERE} ; {OTHER}", 0),
    ("real-false-marker-in-query", f"zzchild @ {URL}?q;{HERE} ; {OTHER}", 0),
    ("real-marker-no-semicolon-in-url", f"zzchild @ {URL} ; {OTHER}", 0),
    ("real-true-marker-no-semicolon-in-url", f"zzchild @ {URL} ; {HERE}", 1),
)


@pytest.mark.parametrize(
    ("case", "requirement", "needed"), DIRECT, ids=[case for case, _, _ in DIRECT]
)
def test_a_semicolon_in_a_direct_reference_is_no_marker(
    tmp_path: Path, case: str, requirement: str, needed: int
) -> None:
    # Hole today for every case where the text after the first ';' of the line is not
    # what packaging parsed as the marker; the others are controls.
    lock, index = parent_lock(tmp_path)

    assert missing_edges(lock, index, [requirement]) == needed, case


READABLE: tuple[tuple[str, str, int], ...] = (
    ("no-marker", "zzchild>=1", 1),
    ("false-marker", f"zzchild>=1; {OTHER}", 0),
    ("false-marker-no-blanks", f"zzchild>=1;{OTHER}", 0),
    ("false-marker-blank-before", f"zzchild>=1 ;{OTHER}", 0),
    ("true-marker", f"zzchild>=1; {HERE}", 1),
    ("unknown-marker", f"zzchild>=1; {UNKNOWN}", 1),
    ("extra-marker", "zzchild>=1; extra == 'speed'", 0),
    ("false-or-true", f"zzchild>=1; {OTHER} or {HERE}", 1),
    ("false-and-true", f"zzchild>=1; {OTHER} and {HERE}", 0),
    ("with-extras", f"zzchild[x]>=1; {OTHER}", 0),
    ("folded", f"zzchild>=1;\n    {OTHER}", 0),
)


@pytest.mark.parametrize(
    ("case", "requirement", "needed"), READABLE, ids=[case for case, _, _ in READABLE]
)
def test_a_readable_line_without_a_url_is_judged_as_before(
    tmp_path: Path, case: str, requirement: str, needed: int
) -> None:
    # Control: holds today and must keep holding.
    lock, index = parent_lock(tmp_path)

    assert missing_edges(lock, index, [requirement]) == needed, case


UNREADABLE: tuple[tuple[str, str, int], ...] = (
    # packaging cannot read these: the text after the first ';' is the marker, as today
    ("garbage-then-false-marker", f"zzchild>=1 garbage ; {OTHER}", 0),
    ("garbage-then-true-marker", f"zzchild>=1 garbage ; {HERE}", 1),
    ("garbage-then-unknown-marker", f"zzchild>=1 garbage ; {UNKNOWN}", 1),
    ("garbage-no-marker", "zzchild>=1 garbage", 1),
    ("unreadable-marker", "zzchild>=1; sys_platform ==", 1),
    ("bad-url-then-false-marker", f"zzchild @ not a url;{OTHER}", 0),
    ("bad-url-no-semicolon", "zzchild @ not a url", 1),
    ("empty-name", f"@ {URL};{OTHER}", 0),
)


@pytest.mark.parametrize(
    ("case", "requirement", "needed"),
    UNREADABLE,
    ids=[case for case, _, _ in UNREADABLE],
)
def test_unreadable_text_keeps_the_rule_of_its_first_semicolon(
    tmp_path: Path, case: str, requirement: str, needed: int
) -> None:
    # Control: holds today and must keep holding.
    lock, index = parent_lock(tmp_path)

    assert missing_edges(lock, index, [requirement]) == needed, case


def test_several_requirements_are_counted_one_by_one(tmp_path: Path) -> None:
    lock, index = parent_lock(tmp_path)
    lines = [
        f"zzchild @ {URL};{OTHER}",  # URL: needs an edge
        f"zzchild @ {URL};{HERE} ; {OTHER}",  # real marker false: none
        f"zzone>=1; {OTHER}",  # false: none
        f"zztwo>=1; {HERE}",  # true: needs one
    ]

    assert missing_edges(lock, index, lines) == 2

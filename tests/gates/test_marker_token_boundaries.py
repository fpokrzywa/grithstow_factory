"""S0-1c Y4: `and` and `or` need no blank next to a literal or a parenthesis.

PEP 508 allows `os_name=='nt'and(sys_platform=='win32')` and `'nt'==os_name or'x'==os_name`.
evaluate_marker must answer the same for every such spelling as for the spelling with
blanks, which is also what packaging says (every comparison here is certain). End to end,
an inactive record excluded by such a marker never satisfies a build requirement.

A marker is a list of tokens (comparisons, keywords, brackets). A blank between two tokens
may go when one side of the gap is a quote or a bracket; a blank next to a word stays
(`os_nameand` is another name).
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from pathlib import Path

import pytest
from packaging.markers import Marker
from s01_support import license_result, other_platform, pyproject_text

from grithstow.gates.markers import evaluate_marker

ENV = {
    "os_name": "posix",
    "sys_platform": "linux",
    "platform_system": "Linux",
    "platform_machine": "x86_64",
    "platform_python_implementation": "CPython",
    "implementation_name": "cpython",
    "python_version": "3.12",
    "python_full_version": "3.12.4",
}

# Certain comparisons, Q standing for a quote mark.
ATOMS: tuple[str, ...] = (
    "sys_platform==QlinuxQ",  # true here
    "os_name==QntQ",  # false here
    "QlinuxQ==sys_platform",  # true, literal first
    "QntQ==os_name",  # false, literal first
    "python_version>=Q3.9Q",  # true
    "Q3.9Q<=python_version",  # true, literal first
)
SOME_ATOMS = (ATOMS[1], ATOMS[2], ATOMS[3], ATOMS[5])
EDGES = "'\"()"


def joined(tokens: Sequence[str], drop: frozenset[int]) -> str:
    """The tokens with one blank between each two, except at the gaps in `drop`."""
    out = tokens[0]
    for gap, token in enumerate(tokens[1:]):
        out += ("" if gap in drop else " ") + token
    return out


def droppable(tokens: Sequence[str]) -> list[int]:
    """The gaps with a quote or a bracket on one side."""
    return [
        gap
        for gap, (left, right) in enumerate(itertools.pairwise(tokens))
        if left[-1] in EDGES or right[0] in EDGES
    ]


def spellings(tokens: Sequence[str]) -> list[str]:
    """The spelling with blanks first, then each blank dropped alone, then all of them."""
    gaps = droppable(tokens)
    drops = [frozenset[int](), *(frozenset({gap}) for gap in gaps), frozenset(gaps)]
    return list(dict.fromkeys(joined(tokens, drop) for drop in drops))


def shape_tokens(
    shape: str, a: str, b: str, c: str, first: str, second: str
) -> list[str]:
    shapes: dict[str, list[str]] = {
        "plain": [a, first, b],
        "bracketed": ["(", a, ")", first, "(", b, ")"],
        "nested-left": ["(", a, first, b, ")", second, c],
        "nested-right": [a, second, "(", b, first, c, ")"],
        "double-bracket": [
            "(",
            "(",
            a,
            ")",
            first,
            "(",
            b,
            ")",
            ")",
            second,
            "(",
            "(",
            c,
            ")",
            ")",
        ],
    }
    return shapes[shape]


@pytest.mark.parametrize(
    "shape", ["plain", "bracketed", "nested-left", "nested-right", "double-bracket"]
)
@pytest.mark.parametrize("quote", ["'", '"'], ids=["single", "double"])
def test_a_marker_without_blanks_around_and_or_reads_like_one_with_blanks(
    shape: str, quote: str
) -> None:
    # Hole today: `and'nt'==os_name` and the like are not certain, so evaluate_marker
    # answers None where the blank spelling answers True or False.
    atoms = [
        atom.replace("Q", quote)
        for atom in (ATOMS if shape in ("plain", "bracketed") else SOME_ATOMS)
    ]
    count = 2 if shape in ("plain", "bracketed") else 3
    wrong: list[str] = []
    checked = 0
    for chosen in itertools.product(atoms, repeat=count):
        a, b, c = (*chosen, chosen[-1])[:3] if count == 2 else chosen
        for first, second in itertools.product(("and", "or"), repeat=2):
            tokens = shape_tokens(shape, a, b, c, first, second)
            texts = spellings(tokens)
            truth = Marker(texts[0]).evaluate(ENV)
            for text in texts:
                checked += 1
                if evaluate_marker(text, ENV) is not truth:
                    wrong.append(text)

    assert checked > 300, checked  # 324 in the "plain" shape
    assert wrong == [], (
        f"{len(wrong)} of {checked} spellings differ, first: {wrong[:4]}"
    )


EXAMPLES: tuple[tuple[str, bool], ...] = (
    ("sys_platform=='linux'and os_name=='posix'", True),
    ("sys_platform=='nt'or os_name=='posix'", True),
    ("sys_platform=='linux'and'nt'==os_name", False),
    ("'linux'==sys_platform and'posix'==os_name", True),
    ("'nt'==sys_platform or'nt'==os_name", False),
    ("(sys_platform=='nt')or(os_name=='posix')", True),
    ("(sys_platform=='nt')and(os_name=='posix')", False),
    ("sys_platform=='nt'and(os_name=='posix'or python_version<'3')", False),
    ("('linux'==sys_platform)and('posix'==os_name)", True),
    ('sys_platform=="linux"and"posix"==os_name', True),
    ('"nt"==sys_platform or"posix"==os_name', True),
    ("(('nt'==os_name))or(('posix'==os_name)and'linux'==sys_platform)", True),
)


@pytest.mark.parametrize(("text", "want"), EXAMPLES, ids=[t for t, _ in EXAMPLES])
def test_marker_examples_without_blanks(text: str, want: bool) -> None:
    assert Marker(text).evaluate(ENV) is want  # the example itself is right
    assert evaluate_marker(text, ENV) is want, text


def test_an_unknown_comparison_is_judged_alike_without_blanks() -> None:
    # Dropping blanks changes no answer, an unknown one included: an unknown side stays
    # unknown, a certain side still decides `or` and `and` as before (a hole today).
    assert evaluate_marker("platform_release>='5'and'linux'==sys_platform", ENV) is None
    assert evaluate_marker("platform_release>='5'or'linux'==sys_platform", ENV) is True
    assert evaluate_marker("'nt'==sys_platform and'5'<=platform_release", ENV) is False


# --- end to end: a record excluded by such a marker never meets a build requirement ------

PACKAGE = "zzbuilddemo"


def excluded_cases() -> list[tuple[str, list[str]]]:
    """Markers that are certainly false here, as token lists."""
    other = f"'{other_platform()}'"
    ours = "os_name=='posix'"
    return [
        ("and-literal-first", [f"sys_platform=={other}", "and", "'posix'==os_name"]),
        (
            "or-literal-first",
            [f"sys_platform=={other}", "or", f"{other}==sys_platform"],
        ),
        ("brackets-and", ["(", f"sys_platform=={other}", ")", "and", "(", ours, ")"]),
        (
            "brackets-or",
            [
                "(",
                f"{other}==sys_platform",
                ")",
                "or",
                "(",
                f"sys_platform=={other}",
                ")",
            ],
        ),
        (
            "nested",
            [
                f"{other}==sys_platform",
                "and",
                "(",
                "'x'==os_name",
                "or",
                "'y'==os_name",
                ")",
            ],
        ),
    ]


def build_files(marker: str) -> dict[str, str]:
    """The root reaches one record only through `marker`; a build requirement names it."""
    lock = (
        "version = 1\n"
        'requires-python = "==3.12.*"\n\n'
        "[[package]]\n"
        'name = "fixture"\n'
        'version = "0.0.1"\n'
        'source = { virtual = "." }\n'
        "dependencies = [\n"
        f'    {{ name = "{PACKAGE}", version = "1.0", marker = "{marker}" }},\n'
        "]\n\n"
        "[package.metadata]\n"
        f'requires-dist = [{{ name = "{PACKAGE}", specifier = "==1.0", '
        f'marker = "{marker}" }}]\n\n'
        "[[package]]\n"
        f'name = "{PACKAGE}"\n'
        'version = "1.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
    )
    pyproject = (
        pyproject_text([f"{PACKAGE}==1.0; {marker}"])
        + "\n[build-system]\n"
        + f'requires = ["{PACKAGE}>=1.0"]\n'
        + 'build-backend = "setuptools.build_meta"\n'
    )
    return {"pyproject.toml": pyproject, "uv.lock": lock}


@pytest.mark.parametrize("blanks", [True, False], ids=["with-blanks", "without-blanks"])
@pytest.mark.parametrize(
    ("case", "tokens"), excluded_cases(), ids=[case for case, _ in excluded_cases()]
)
def test_an_inactive_record_by_such_a_marker_never_satisfies_a_build_requirement(
    tmp_path: Path, case: str, tokens: list[str], blanks: bool
) -> None:
    # The record is installed (MIT, reviewed) at the version the requirement wants, but
    # its marker excludes it here: the requirement is not met, whatever the spelling.
    # Hole today (without-blanks): the marker is unknown, so the record counts as active;
    # with-blanks is the control.
    marker = joined(tokens, frozenset() if blanks else frozenset(droppable(tokens)))
    assert evaluate_marker(joined(tokens, frozenset())) is False, "the case is excluded"

    result = license_result(
        tmp_path / "case",
        build_files(marker),
        installed=[(PACKAGE, "1.0")],
        reviewed=[(PACKAGE, "1.0")],
    )

    rules = [item.rule for item in result.findings]
    assert "license.unresolved" in rules, f"{case}: rules were {rules}"

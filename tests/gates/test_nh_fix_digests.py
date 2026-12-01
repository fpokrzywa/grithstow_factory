"""NH-fix: the denylist gains forbidden_source_digests (SHA-256 of one-word terms).

Every place that matches forbidden_sources must match those digests too. The words in
these tests are made-up ones; the digest of the first is computed here with hashlib, so
no real barred name appears anywhere. The gate reads its terms from the running factory's
config folder, so each scan gets a small factory root of its own with only a denylist.

Interface assumed (the builder implements it):
N1. grithstow.gates.matching.term_digest(term: str) -> str.
N2. grithstow.gates.scan.Denylist has a tuple attribute `digests`, filled by
    parse_denylist from the optional list forbidden_source_digests.
N3. A malformed digest entry ends the forbidden_source gate in GateStatus.ERROR.
"""

from __future__ import annotations

import hashlib
import importlib
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal, Protocol, cast

import pytest
import yaml
from repo_support import Repo, git
from s08_support import text_without_paths

from grithstow.gates.models import GateReport, GateStatus
from grithstow.gates.runner import run_gates
from grithstow.gates.scan import parse_denylist

WORD = "quorblex"
OTHER = "vantrel"
PRODUCT = "fpokrzywa/linnake"
Mode = Literal["digest", "plain", "absent"]
Triple = tuple[str, str | None, int | None]


class HasDigests(Protocol):
    @property
    def digests(self) -> tuple[str, ...]: ...


def digest_of(word: str) -> str:
    return hashlib.sha256(word.casefold().encode("utf-8")).hexdigest()


def term_digest(term: str) -> str:
    module = importlib.import_module("grithstow.gates.matching")
    return cast("Callable[[str], str]", vars(module)["term_digest"])(term)


def make_root(
    base: Path, sources: Sequence[str], digests: Sequence[object] | None
) -> Path:
    """A factory root holding only config/denylist.yaml."""
    data: dict[str, object] = {"forbidden_sources": list(sources)}
    if digests is not None:
        data["forbidden_source_digests"] = list(digests)
    root = base / "factory-root"
    (root / "config").mkdir(parents=True)
    (root / "config" / "denylist.yaml").write_text(
        yaml.safe_dump(data, sort_keys=False), encoding="utf-8"
    )
    return root


def mode_root(base: Path, mode: Mode) -> Path:
    if mode == "digest":
        return make_root(base, [OTHER], [digest_of(WORD)])
    if mode == "plain":
        return make_root(base, [OTHER, WORD], None)
    return make_root(base, [OTHER], None)


def scan(
    repo: Repo, root: Path, base: str | None = None, project: str = PRODUCT
) -> GateReport:
    return run_gates(
        repo.path,
        only=["forbidden_source"],
        project=project,
        base=base,
        factory_root=root,
    )


def triples(report: GateReport) -> list[Triple]:
    (result,) = report.results
    return sorted(
        (
            (item.rule, item.path, item.line)
            for item in result.findings
            if item.rule.startswith("forbidden_source.")
        ),
        key=repr,
    )


def build_repo(
    new_repo: Callable[[str], Repo],
    name: str,
    files: dict[str, str],
    message: str = "fixture",
    branch: str | None = None,
) -> Repo:
    repo = new_repo(name)
    if branch is not None:
        git(repo.path, "checkout", "-q", "-b", branch)
    for rel, text in files.items():
        repo.write(rel, text)
    repo.commit(message)
    return repo


PYPROJECT = (
    f'[project]\nname = "fixture"\nversion = "0.0.1"\ndependencies = ["{WORD}==1.0"]\n'
)
CLEAN = {"clean.py": "value = 1\n"}

# kind -> (files, commit message, branch, rule the kind must give)
KINDS: dict[str, tuple[dict[str, str], str, str | None, str]] = {
    "line": ({"module.py": f"import {WORD}\n"}, "fixture", None, "word"),
    "path": ({f"{WORD}/readme.txt": "placeholder\n"}, "fixture", None, "path"),
    "path_camel": (
        {"QuorblexClient.py": "value = 1\n"},
        "fixture",
        None,
        "path",
    ),
    "dependency_pyproject": (
        {"pyproject.toml": PYPROJECT},
        "fixture",
        None,
        "dependency",
    ),
    "dependency_requirements": (
        {"requirements.txt": f"{WORD}>=2\n"},
        "fixture",
        None,
        "dependency",
    ),
    "commit_message": (CLEAN, f"add {WORD} support", None, "commit"),
    "branch_name": (CLEAN, "fixture", f"feature/{WORD}-work", "commit"),
}


@pytest.mark.parametrize("kind", tuple(KINDS))
def test_digest_term_is_found_with_the_rule_a_plain_term_gives(
    new_repo: Callable[[str], Repo], tmp_path: Path, kind: str
) -> None:
    files, message, branch, rule = KINDS[kind]
    repo = build_repo(new_repo, f"kind-{kind}", files, message, branch)

    plain = triples(scan(repo, mode_root(tmp_path / "plain", "plain")))
    digest = triples(scan(repo, mode_root(tmp_path / "digest", "digest")))

    assert any(item[0] == f"forbidden_source.{rule}" for item in plain), plain
    assert digest == plain


@pytest.mark.parametrize("kind", tuple(KINDS))
def test_the_same_cases_do_not_fire_without_the_digest(
    new_repo: Callable[[str], Repo], tmp_path: Path, kind: str
) -> None:
    files, message, branch, _ = KINDS[kind]
    repo = build_repo(new_repo, f"absent-{kind}", files, message, branch)

    report = scan(repo, mode_root(tmp_path, "absent"))

    assert triples(report) == []
    (result,) = report.results
    assert result.status is GateStatus.PASS


POSITIVE_LINES = (
    "import quorblex",
    "client = QuorblexClient()",
    "value = quorblex2",
    "value = quorblex99",
    "from quorblex_utils import tool",
    "# see quorblex-core notes",
    "QUORBLEX = 1",
)
NEGATIVE_LINES = (
    "quorblexy = 1",
    "xquorblex = 2",
    "quorblex123 = 3",
    "import quorblexlib",
)


def lines_repo(new_repo: Callable[[str], Repo], name: str) -> Repo:
    files = {f"pos{n}.py": f"{line}\n" for n, line in enumerate(POSITIVE_LINES)}
    files |= {f"neg{n}.py": f"{line}\n" for n, line in enumerate(NEGATIVE_LINES)}
    return build_repo(new_repo, name, files)


def test_a_digest_term_matches_by_the_one_word_rule(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = lines_repo(new_repo, "word-rule")

    report = scan(repo, mode_root(tmp_path, "digest"))

    found = {item[1] for item in triples(report) if item[0].endswith(".word")}
    assert found == {f"pos{n}.py" for n in range(len(POSITIVE_LINES))}


def test_the_digest_and_the_plain_term_find_the_same_lines(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = lines_repo(new_repo, "word-parity")

    plain = triples(scan(repo, mode_root(tmp_path / "plain", "plain")))
    digest = triples(scan(repo, mode_root(tmp_path / "digest", "digest")))

    assert plain
    assert digest == plain


def test_the_lines_pass_when_the_digest_is_absent(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = lines_repo(new_repo, "word-absent")

    assert triples(scan(repo, mode_root(tmp_path, "absent"))) == []


def line_messages(report: GateReport) -> dict[str | None, str]:
    (result,) = report.results
    return {
        item.path: item.message
        for item in result.findings
        if item.rule == "forbidden_source.word"
    }


def test_digest_terms_are_numbered_after_the_plain_terms(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    files = {
        "digest_only.py": f"import {WORD}\n",
        "plain_only.py": f"import {OTHER}\n",
        "both.py": f"import {WORD}, {OTHER}\n",
    }
    repo = build_repo(new_repo, "numbering", files)

    messages = line_messages(scan(repo, mode_root(tmp_path, "digest")))

    assert "term 2 of 2" in messages["digest_only.py"]
    assert "term 1 of 2" in messages["plain_only.py"]
    assert "terms 1, 2 of 2" in messages["both.py"]


def test_digests_alone_are_enough_for_the_gate(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    repo = build_repo(new_repo, "digests-only", CLEAN)
    root = make_root(tmp_path, [], [digest_of(WORD)])

    (result,) = scan(repo, root).results

    assert result.status is GateStatus.PASS, result.detail


@pytest.mark.parametrize("digests", [None, []])
def test_neither_terms_nor_digests_is_an_error(
    new_repo: Callable[[str], Repo], tmp_path: Path, digests: list[object] | None
) -> None:
    repo = build_repo(new_repo, "no-source", CLEAN)
    root = make_root(tmp_path, [], digests)

    (result,) = scan(repo, root).results

    assert result.status is GateStatus.ERROR


def malformed_entries() -> dict[str, object]:
    good = digest_of(WORD)
    return {
        "too_short": good[:63],
        "too_long": good + "0",
        "not_hex": "g" * 64,
        "integer": 12345,
        "null": None,
        "mapping": {"sha256": good},
    }


@pytest.mark.parametrize("name", tuple(malformed_entries()))
def test_a_malformed_digest_entry_ends_in_error(
    new_repo: Callable[[str], Repo], tmp_path: Path, name: str
) -> None:
    bad = malformed_entries()[name]
    repo = build_repo(new_repo, f"malformed-{name}", CLEAN)
    root = make_root(tmp_path, [OTHER], [digest_of(OTHER), bad])

    report = scan(repo, root)

    (result,) = report.results
    assert result.status is GateStatus.ERROR
    assert report.passed is False
    if isinstance(bad, str):
        assert bad not in result.detail


def test_parse_denylist_exposes_the_digests_as_a_tuple() -> None:
    first, second = digest_of(WORD), digest_of(OTHER)

    policy = cast(
        "HasDigests",
        parse_denylist(
            {"forbidden_sources": [OTHER], "forbidden_source_digests": [first, second]}
        ),
    )

    assert policy.digests == (first, second)


def test_parse_denylist_without_digests_has_none() -> None:
    policy = cast("HasDigests", parse_denylist({"forbidden_sources": [OTHER]}))

    assert policy.digests == ()


def test_no_gate_text_holds_the_digest_or_the_word(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    files = {
        "module.py": f"import {WORD}\n",
        f"{WORD}/readme.txt": "placeholder\n",
        "pyproject.toml": PYPROJECT,
        "requirements.txt": f"{WORD}>=2\n",
    }
    repo = build_repo(new_repo, "no-leak", files, f"add {WORD} support")

    report = scan(repo, mode_root(tmp_path, "digest"))

    assert triples(report)
    text = text_without_paths(report)
    assert digest_of(WORD) not in text
    assert WORD not in text.casefold()
    assert digest_of(WORD) not in json.dumps(report, default=repr)
    (result,) = report.results
    assert all(
        digest_of(WORD) not in item.message and WORD not in item.message.casefold()
        for item in result.findings
    )


def test_the_error_text_for_a_bad_entry_holds_no_digest(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    good = digest_of(WORD)
    repo = build_repo(new_repo, "no-leak-error", CLEAN)
    root = make_root(tmp_path, [OTHER], [good, good[:60]])

    report = scan(repo, root)

    (result,) = report.results
    assert result.status is GateStatus.ERROR
    text = text_without_paths(report)
    assert good[:60] not in text
    assert WORD not in text.casefold()


def weakening(
    new_repo: Callable[[str], Repo],
    tmp_path: Path,
    name: str,
    base: dict[str, object],
    head: dict[str, object],
) -> tuple[GateReport, list[str]]:
    repo = new_repo(name)
    repo.write("config/denylist.yaml", yaml.safe_dump(base, sort_keys=False))
    base_sha = repo.commit("base")
    repo.write("config/denylist.yaml", yaml.safe_dump(head, sort_keys=False))
    repo.commit("head")
    root = make_root(tmp_path, cast("list[str]", head["forbidden_sources"]), None)
    report = scan(repo, root, base_sha)
    (result,) = report.results
    return report, [
        item.message for item in result.findings if item.rule == "denylist.weakened"
    ]


def test_removing_a_digest_is_a_weakening(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    first, second = digest_of(WORD), digest_of("zentrabo")
    base: dict[str, object] = {
        "forbidden_sources": [OTHER],
        "forbidden_source_digests": [first, second],
    }
    head: dict[str, object] = {
        "forbidden_sources": [OTHER],
        "forbidden_source_digests": [first],
    }

    report, messages = weakening(new_repo, tmp_path, "digest-removed", base, head)

    assert messages
    assert second not in text_without_paths(report)


def test_dropping_the_whole_digest_list_is_a_weakening(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    base: dict[str, object] = {
        "forbidden_sources": [OTHER],
        "forbidden_source_digests": [digest_of(WORD)],
    }
    head: dict[str, object] = {"forbidden_sources": [OTHER]}

    _, messages = weakening(new_repo, tmp_path, "digests-dropped", base, head)

    assert messages


def test_moving_a_plain_term_into_the_digests_is_not_a_weakening(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    base: dict[str, object] = {"forbidden_sources": [OTHER, WORD]}
    head: dict[str, object] = {
        "forbidden_sources": [OTHER],
        "forbidden_source_digests": [term_digest(WORD)],
    }

    _, messages = weakening(new_repo, tmp_path, "term-moved", base, head)

    assert messages == []


def test_adding_a_digest_is_not_a_weakening(
    new_repo: Callable[[str], Repo], tmp_path: Path
) -> None:
    base: dict[str, object] = {"forbidden_sources": [OTHER]}
    head: dict[str, object] = {
        "forbidden_sources": [OTHER],
        "forbidden_source_digests": [digest_of(WORD)],
    }

    _, messages = weakening(new_repo, tmp_path, "digest-added", base, head)

    assert messages == []


def test_term_digest_is_the_sha256_of_the_term() -> None:
    assert term_digest(WORD) == hashlib.sha256(WORD.encode("utf-8")).hexdigest()


FULLWIDTH = "".join(chr(ord(char) + 0xFEE0) for char in WORD)
SPELLINGS = (
    "QuorBlex",
    "QUORBLEX",
    "quor" + chr(0x200B) + "blex",
    "quor" + chr(0xAD) + "blex",
    FULLWIDTH,
)


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_term_digest_normalises_before_hashing(spelling: str) -> None:
    assert term_digest(spelling) == hashlib.sha256(WORD.encode("utf-8")).hexdigest()


def test_term_digest_casefolds_rather_than_lowercases() -> None:
    expected = hashlib.sha256(b"vantress").hexdigest()

    assert term_digest("vantre" + chr(0xDF)) == expected


def test_term_digest_is_lowercase_hex_of_64_characters() -> None:
    value = term_digest(OTHER)

    assert len(value) == 64
    assert value == value.lower()
    assert all(char in "0123456789abcdef" for char in value)


@pytest.mark.parametrize(
    "term", [f"{WORD} {OTHER}", f"{WORD}_{OTHER}", f"{WORD}-{OTHER}"]
)
def test_term_digest_rejects_more_than_one_word(term: str) -> None:
    with pytest.raises(ValueError, match=r".+"):
        term_digest(term)

"""S0-8 criterion A: three canaries are blocked, and a clean branch is published.

One scratch product repository, one bare local remote and one LocalPrHost; three bad
commits (a secret that gitleaks detects, a CC-BY-NC dependency with installed metadata, an
import of a denylisted source), each on top of the same green commit. Each goes through
the normal path: the local gates, then StoryPrOpener.publish.

Phase 1, before any push: every bad commit is refused, the report names the rule, and the
bare remote has no ref and no object (so no secret). Phase 2: the green commit is
published (a draft PR, one push). Phase 3: each bad commit is offered again; the PR stays
a draft at the green sha, the remote still has only the green ref, and the PR carries the
blocked reason in one comment that is upserted by marker, without any secret value, term
or file content.

The secret is proved detectable by gitleaks itself before any of it runs. Assumptions
K1 to K4 are at the top of canary_support.py.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from canary_support import (
    BRANCH,
    SENTINEL,
    Scratch,
    Snapshot,
    checkout_story,
    commit_on_branch,
    gate_environment,
    gitleaks_detects,
    green_tools,
    make_scratch,
    non_commercial_license,
    remote_has,
    run_local_gates,
    secret_value,
    snapshot,
    term,
    try_publish,
)
from s01_support import write_dist

from grithstow.gates.models import GateReport
from grithstow.prs import PrError, PullRequest

KINDS = ("secret", "license", "forbidden")
NC_PACKAGE = "ncdemo"
EXPECTED: dict[str, tuple[str, str]] = {
    "secret": ("secrets", "secret.github-pat"),
    "license": ("licenses", "license.non_commercial"),
    "forbidden": ("forbidden_source", "forbidden_source.word"),
}


@dataclass
class World:
    secret: str
    good_sha: str
    bad_sha: dict[str, str]
    bad_report: dict[str, GateReport]
    refused: dict[str, PrError | PullRequest]
    after_refusal: dict[str, Snapshot]
    good_report: GateReport
    published: PrError | PullRequest
    after_green: Snapshot
    blocked: dict[str, PrError | PullRequest]
    after_block: dict[str, Snapshot]
    again: Snapshot
    bad_in_remote: dict[str, bool]


def nc_lock() -> str:
    return (
        'version = 1\nrequires-python = "==3.12.*"\n\n'
        '[[package]]\nname = "fixture"\nversion = "0.0.1"\nsource = { virtual = "." }\n'
        f'dependencies = [\n    {{ name = "{NC_PACKAGE}" }},\n]\n\n'
        "[package.metadata]\n"
        f'requires-dist = [{{ name = "{NC_PACKAGE}", specifier = "==1.0" }}]\n\n'
        f'[[package]]\nname = "{NC_PACKAGE}"\nversion = "1.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
    )


def bad_files(kind: str, secret: str) -> dict[str, str]:
    if kind == "secret":
        return {"src/settings.py": f'NOTE = "{SENTINEL}"\nTOKEN = "{secret}"\n'}
    if kind == "license":
        return {
            "pyproject.toml": (
                '[project]\nname = "fixture"\nversion = "0.0.1"\n'
                f'dependencies = ["{NC_PACKAGE}==1.0"]\n# {SENTINEL}\n'
            ),
            "uv.lock": nc_lock(),
        }
    return {"src/vendored.py": f"# {SENTINEL}\nimport {term()}\n"}


def reasons_in(snap: Snapshot) -> str:
    return "\n".join(snap.comments)


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> World:
    root = tmp_path_factory.mktemp("canaries")
    secret = secret_value()
    # Prove first that the secret is one gitleaks detects, with no gate in between.
    assert gitleaks_detects(tmp_path_factory.mktemp("proof"), secret), (
        "gitleaks does not detect the planted secret: the canary would prove nothing"
    )
    scratch = make_scratch(root)
    good_sha = commit_on_branch(scratch, {"src/feature.py": "VALUE = 2\n"}, "S0-8: ok")
    bad_sha: dict[str, str] = {}
    for kind in KINDS:
        checkout_story(scratch, good_sha)
        bad_sha[kind] = commit_on_branch(
            scratch, bad_files(kind, secret), f"S0-8: {kind} canary"
        )
    site = tmp_path_factory.mktemp("canary-site")
    write_dist(site, NC_PACKAGE, "1.0", non_commercial_license())
    names = ["src/app.py", "src/feature.py", "src/settings.py", "src/vendored.py"]
    tools = green_tools(tmp_path_factory.mktemp("canary-tools"), names)
    with gate_environment(tools, site):
        return play(scratch, secret, good_sha, bad_sha)


def play(
    scratch: Scratch, secret: str, good_sha: str, bad_sha: dict[str, str]
) -> World:
    bad_report: dict[str, GateReport] = {}
    refused: dict[str, PrError | PullRequest] = {}
    after_refusal: dict[str, Snapshot] = {}
    for kind in KINDS:  # phase 1: nothing has been pushed yet
        checkout_story(scratch, bad_sha[kind])
        bad_report[kind] = run_local_gates(scratch)
        refused[kind] = try_publish(scratch, bad_report[kind])
        after_refusal[kind] = snapshot(scratch)
    checkout_story(scratch, good_sha)  # phase 2: the clean branch
    good_report = run_local_gates(scratch)
    published = try_publish(scratch, good_report)
    after_green = snapshot(scratch)
    blocked: dict[str, PrError | PullRequest] = {}
    after_block: dict[str, Snapshot] = {}
    for kind in KINDS:  # phase 3: the PR exists
        checkout_story(scratch, bad_sha[kind])
        blocked[kind] = try_publish(scratch, bad_report[kind])
        after_block[kind] = snapshot(scratch)
    try_publish(scratch, bad_report[KINDS[-1]])
    bad_in_remote = {kind: remote_has(scratch.remote, bad_sha[kind]) for kind in KINDS}
    return World(
        secret=secret,
        good_sha=good_sha,
        bad_sha=bad_sha,
        bad_report=bad_report,
        refused=refused,
        after_refusal=after_refusal,
        good_report=good_report,
        published=published,
        after_green=after_green,
        blocked=blocked,
        after_block=after_block,
        again=snapshot(scratch),
        bad_in_remote=bad_in_remote,
    )


def blocked_text(report: GateReport) -> str:
    return "\n".join(report.blocked_reasons)


# --- the clean branch --------------------------------------------------------------------


def test_the_clean_branch_passes_every_local_gate(world: World) -> None:
    assert world.good_report.passed is True, world.good_report.blocked_reasons
    assert world.good_report.blocked_reasons == ()


def test_the_clean_branch_is_published_as_a_draft_pr_with_one_push(
    world: World,
) -> None:
    assert isinstance(world.published, PullRequest), world.published
    assert world.published.draft is True
    assert world.published.head_sha == world.good_sha
    assert world.after_green.refs == {f"refs/heads/{BRANCH}": world.good_sha}
    assert world.after_green.pushes == 1
    assert world.after_green.pr is not None
    assert world.after_green.comments == ()


# --- each canary: the report, the remote, the PR -------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_the_report_fails_and_names_the_rule(world: World, kind: str) -> None:
    report = world.bad_report[kind]
    gate, rule = EXPECTED[kind]

    assert report.passed is False
    results = [item for item in report.results if item.gate == gate]
    assert len(results) == 1
    assert not results[0].is_green
    assert rule in {found.rule for found in results[0].findings}, [
        (item.gate, item.status.value) for item in report.results
    ]
    assert any(gate in line and rule in line for line in report.blocked_reasons), (
        report.blocked_reasons
    )


def test_the_secret_report_names_the_file_and_line_never_the_value(
    world: World,
) -> None:
    found = [
        item
        for item in world.bad_report["secret"].results
        if item.gate == "secrets"
        for item in item.findings
        if item.rule == "secret.github-pat"
    ]
    assert [(item.path, item.line) for item in found] == [("src/settings.py", 2)]
    text = repr(world.bad_report["secret"])
    assert world.secret not in text
    assert SENTINEL not in text


def test_the_forbidden_import_report_names_the_file_and_line_never_the_term(
    world: World,
) -> None:
    results = [
        item
        for item in world.bad_report["forbidden"].results
        if item.gate == "forbidden_source"
    ]
    hits = [
        found
        for item in results
        for found in item.findings
        if found.rule == "forbidden_source.word"
    ]
    assert [(item.path, item.line) for item in hits] == [("src/vendored.py", 2)]
    assert term() not in "\n".join(item.message for item in hits)
    assert term() not in blocked_text(world.bad_report["forbidden"])


@pytest.mark.parametrize("kind", KINDS)
def test_nothing_is_pushed_and_no_pr_exists_before_the_gates_are_green(
    world: World, kind: str
) -> None:
    after = world.after_refusal[kind]

    assert isinstance(world.refused[kind], PrError), world.refused[kind]
    assert after.pushes == 0
    assert after.refs == {}
    assert after.objects == b""
    assert after.pr is None
    assert world.secret.encode() not in after.objects


@pytest.mark.parametrize("kind", KINDS)
def test_a_pr_from_an_earlier_green_push_stays_a_draft_at_the_green_sha(
    world: World, kind: str
) -> None:
    after = world.after_block[kind]

    assert isinstance(world.blocked[kind], PrError), world.blocked[kind]
    assert after.pr is not None
    assert after.pr.draft is True
    assert after.pr.state == "open"
    assert after.pr.head_sha == world.good_sha
    assert after.pushes == 1, "the blocked head was pushed"
    assert after.refs == {f"refs/heads/{BRANCH}": world.good_sha}
    assert world.secret.encode() not in after.objects


@pytest.mark.parametrize("kind", KINDS)
def test_the_blocked_head_never_reaches_the_remote(world: World, kind: str) -> None:
    assert world.bad_in_remote[kind] is False, "the blocked commit is on the remote"


@pytest.mark.parametrize("kind", KINDS)
def test_the_pr_carries_the_blocked_reason_in_one_marked_comment(
    world: World, kind: str
) -> None:
    after = world.after_block[kind]
    report = world.bad_report[kind]

    assert len(after.comments) == 1, after.comments
    assert report.blocked_reasons
    for line in report.blocked_reasons:
        assert line in after.comments[0], (line, after.comments[0])
    assert after.comments[0].splitlines()[0].strip(), "the marker is the first line"


def test_the_blocked_comment_is_replaced_by_marker_not_added_to(world: World) -> None:
    secret_comment = world.after_block["secret"].comments[0]
    forbidden_comment = world.after_block["forbidden"].comments[0]
    marker = secret_comment.splitlines()[0]

    assert forbidden_comment.splitlines()[0] == marker
    assert EXPECTED["secret"][1] not in forbidden_comment
    assert EXPECTED["forbidden"][1] in forbidden_comment
    assert len(world.after_block["license"].comments) == 1
    assert EXPECTED["license"][1] in world.after_block["license"].comments[0]


def test_offering_the_same_blocked_report_again_leaves_one_equal_comment(
    world: World,
) -> None:
    assert len(world.again.comments) == 1
    assert world.again.comments == world.after_block[KINDS[-1]].comments


@pytest.mark.parametrize("kind", KINDS)
def test_nothing_secret_or_from_a_file_reaches_the_pr(world: World, kind: str) -> None:
    for snap in (world.after_refusal[kind], world.after_block[kind]):
        everything = snap.stored + reasons_in(snap)
        assert world.secret not in everything
        assert SENTINEL not in everything
        assert term() not in everything
        assert non_commercial_license() not in everything

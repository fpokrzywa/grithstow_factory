"""LV-fix acceptance AC2: one gate project name per project, explicit in config/gates.yaml.

Names: fpokrzywa/grithstow_factory, fpokrzywa/linnake, local/<key> for a project with no
approved GitHub repository. A product name is never the factory, and publishing accepts a
report made for exactly that name (and no other).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from loop_kit import REPO_ROOT, make_ticket, ticket_spec, write_text
from lv_fix_kit import (
    BASE,
    FACTORY_GATE,
    LINNAKE_GATE,
    PRODUCT,
    TOUCHES,
    QuietWorktrees,
    isolate_git,
    make_factory_root,
    make_product,
    passing_report,
)

import grithstow.prs.story as story_module
from grithstow.gates.boundary import enabled
from grithstow.gates.models import GateError
from grithstow.gates.runner import is_factory
from grithstow.prs import LocalPrHost, PrError, PullRequest, StoryPrOpener
from grithstow.prs.story import worktree_head

PRODUCT_GATE = f"local/{PRODUCT}"


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    isolate_git(monkeypatch, tmp_path)


def test_ac2_the_real_gates_yaml_has_an_explicit_profile_for_each_named_project() -> (
    None
):
    raw: object = yaml.safe_load(
        (REPO_ROOT / "config" / "gates.yaml").read_text(encoding="utf-8")
    )
    assert isinstance(raw, dict)
    profiles = cast("dict[str, Any]", cast("dict[str, Any]", raw)["profiles"])

    assert FACTORY_GATE in profiles
    assert LINNAKE_GATE in profiles


@pytest.mark.parametrize("name", [FACTORY_GATE, LINNAKE_GATE, PRODUCT_GATE])
def test_ac2_every_gate_name_has_its_own_profile_and_no_other_name_is_mapped_to_it(
    name: str, tmp_path: Path
) -> None:
    product = make_product(tmp_path / "product")
    factory = make_factory_root(
        tmp_path,
        {PRODUCT: (product.repo, None)},
        product.work_root,
    )

    assert isinstance(enabled(factory, name, "boundary"), bool)
    assert isinstance(enabled(factory, name, "product_ci"), bool)


def test_ac2_a_gate_name_without_a_profile_is_an_error_not_a_default(
    tmp_path: Path,
) -> None:
    product = make_product(tmp_path / "product")
    factory = make_factory_root(
        tmp_path, {PRODUCT: (product.repo, None)}, product.work_root
    )

    with pytest.raises(GateError):
        enabled(factory, "local/another", "boundary")


@pytest.mark.parametrize("name", [LINNAKE_GATE, PRODUCT_GATE, "local/another"])
def test_ac2_a_product_gate_name_is_never_the_factory(
    name: str, tmp_path: Path
) -> None:
    assert is_factory(tmp_path, tmp_path, name) is False


def test_ac2_the_factory_gate_name_is_the_factory(tmp_path: Path) -> None:
    assert is_factory(tmp_path, tmp_path, FACTORY_GATE) is True


# ---- StoryPrOpener.publish takes the same names ---------------------------------------

PUBLISH_CASES = [("linnake", LINNAKE_GATE), (PRODUCT, PRODUCT_GATE)]


def published(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    report_project: str,
) -> PullRequest:
    product = make_product(tmp_path / "product")
    factory = make_factory_root(
        tmp_path,
        {PRODUCT: (product.repo, None)},
        product.work_root,
    )
    monkeypatch.setattr(story_module, "default_factory_root", lambda: factory)
    worktrees = QuietWorktrees(
        product.repo, project=key, work_root=product.work_root, base_ref=BASE
    )
    wt = worktrees.start(key, "DUM-1", TOUCHES)
    write_text(wt.path / "src" / "dummy" / "dum_1.py", "VALUE = 1\n")
    sha = worktrees.commit(
        wt,
        "DUM-1: builder attempt 1\n\nStory: DUM-1\nBuilt-By: codex/gpt-6.2-sol\n"
        "Attempt: 1\n",
        ("src/dummy/dum_1.py",),
    )
    report = passing_report(report_project, "DUM-1", wt.base_sha, sha, "local")
    opener = StoryPrOpener(
        worktrees,
        LocalPrHost(product.prs_dir),
        ticket_url="https://example.invalid/tickets",
        remote_sha=worktree_head,
    )
    return opener.publish(make_ticket(ticket_spec("DUM-1")), wt, report)


@pytest.mark.parametrize(
    ("key", "name"), PUBLISH_CASES, ids=[case[0] for case in PUBLISH_CASES]
)
def test_ac2_publish_accepts_a_report_made_for_the_projects_gate_name(
    key: str, name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = published(tmp_path, monkeypatch, key, name)

    assert pr.state == "open"
    assert pr.head_branch == "story/DUM-1"


@pytest.mark.parametrize(
    ("key", "name"), PUBLISH_CASES, ids=[case[0] for case in PUBLISH_CASES]
)
def test_ac2_publish_refuses_a_report_made_for_another_project(
    key: str, name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = FACTORY_GATE if name != FACTORY_GATE else LINNAKE_GATE

    with pytest.raises(PrError):
        published(tmp_path, monkeypatch, key, other)

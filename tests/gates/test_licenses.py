"""S0-1 criterion 1 (licenses): hand-made installed metadata with CC-BY-NC spellings.

The licenses gate reads names and versions from uv.lock and licenses from installed
metadata (importlib.metadata). The fixture puts a hand-made dist-info on PYTHONPATH.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from repo_support import GateRun, Repo, gate_findings

CC_BY_NC_SPELLINGS: tuple[str, ...] = (
    "CC-BY-NC-4.0",
    "CC BY-NC 4.0",
    "cc_by_nc_sa_4.0",
    "CC-BY-NC-ND-3.0",
    "cc.by.nc.2.0",
    "Creative Commons Attribution-NonCommercial 4.0",
)


def make_installed_dist(site: Path, name: str, license_text: str) -> None:
    dist = site / f"{name}-1.0.dist-info"
    dist.mkdir(parents=True)
    metadata = (
        f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\nLicense: {license_text}\n"
    )
    (dist / "METADATA").write_text(metadata, encoding="utf-8")


def write_lock(repo: Repo, name: str) -> None:
    # S0-1b T2: a locked package needs a valid registry source, so the fixture has one.
    repo.write(
        "uv.lock",
        f'version = 1\n\n[[package]]\nname = "{name}"\nversion = "1.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n',
    )


@pytest.mark.parametrize("index", range(len(CC_BY_NC_SPELLINGS)))
def test_non_commercial_license_spelling_fails_with_rule_named(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
    index: int,
) -> None:
    name = f"ccdemo{index}"
    site = tmp_path / f"site-{index}"
    make_installed_dist(site, name, CC_BY_NC_SPELLINGS[index])
    repo = new_repo(f"license-{index}")
    write_lock(repo, name)
    repo.commit()

    result = run_gates(
        repo.path, only=["licenses"], extra_env={"PYTHONPATH": str(site)}
    )

    assert result.returncode != 0, result.output
    assert result.report is not None, "run_all.sh wrote no JSON report"
    assert result.report["passed"] is False
    rules = [f["rule"] for f in gate_findings(result.report, "licenses")]
    assert "license.non_commercial" in rules, f"rules were {rules}"
    assert any("license" in reason for reason in result.report["blocked_reasons"])


def test_allowed_license_passes(
    new_repo: Callable[[str], Repo],
    run_gates: Callable[..., GateRun],
    tmp_path: Path,
) -> None:
    site = tmp_path / "site-mit"
    make_installed_dist(site, "mitdemo", "MIT")
    repo = new_repo("license-mit")
    write_lock(repo, "mitdemo")
    repo.commit()

    result = run_gates(
        repo.path, only=["licenses"], extra_env={"PYTHONPATH": str(site)}
    )

    # Changed for S0-1 B12: a --only run is partial, so it never reports passed=true.
    assert result.returncode == 0, result.output
    assert result.report is not None
    assert result.report["passed"] is False
    assert json.dumps(gate_findings(result.report, "licenses")) == "[]"

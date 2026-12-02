import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import yaml

from .model import WorktreeError

PROJECT_REMOTES = {
    "grithstow_factory": "fpokrzywa/grithstow_factory",
    "linnake": "fpokrzywa/linnake",
}


def gate_project_name(project: str) -> str:
    return PROJECT_REMOTES.get(project, f"local/{project}")


@dataclass(frozen=True, slots=True)
class ProjectConfig:
    repo: Path
    base_ref: str
    github_repo: str | None


@dataclass(frozen=True, slots=True)
class FactoryConfig:
    work_root: Path
    projects: Mapping[str, ProjectConfig]


def _mapping(value: object, field: str) -> Mapping[object, object]:
    if not isinstance(value, dict):
        raise WorktreeError(f"{field} must be a mapping.")
    return cast(Mapping[object, object], value)


def _string(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise WorktreeError(f"{field} must be a non-empty string.")
    return value


def load_config(path: Path) -> FactoryConfig:
    try:
        data: object = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise WorktreeError("Could not read the factory configuration.") from exc

    record = _mapping(data, "Factory configuration")
    configured_root = _string(record.get("work_root"), "work_root")
    work_root = Path(os.environ.get("GRITHSTOW_WORK", configured_root))
    projects: dict[str, ProjectConfig] = {}
    for key, value in _mapping(record.get("projects"), "projects").items():
        name = _string(key, "Project name")
        fields = _mapping(value, name)
        repo = Path(_string(fields.get("repo"), "Project repo"))
        base_ref = _string(fields.get("base_ref"), "Project base_ref")
        github_repo = PROJECT_REMOTES.get(name)
        if "github_repo" in fields and fields["github_repo"] != github_repo:
            raise WorktreeError(
                "The configured GitHub repository must match the project."
            )
        projects[name] = ProjectConfig(work_root / repo, base_ref, github_repo)
    return FactoryConfig(work_root, projects)

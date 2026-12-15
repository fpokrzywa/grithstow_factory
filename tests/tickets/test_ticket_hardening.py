"""Hardening of ticket parsing (issues S2-N3 and S2-N4 in docs/ISSUES.md).

S2-N3: touches must be paths inside the repository; absolute, drive and `..` paths are refused.
S2-N4: CSV points must be plain ASCII digits; int() alone also takes "+3", "3_0" and Unicode digits.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

import pytest
import yaml

from grithstow.tickets import CsvImporter, TicketError, YamlTicketStore


def record(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "id": "S1-1",
        "phase": "P1",
        "epic": "Test epic",
        "story": "As Freddie, I want a thing, so that it works",
        "acceptance_criteria": ["Given a thing, when used, then it works"],
        "size": "S",
        "points": 2,
    }
    fields.update(overrides)
    return fields


def load(tmp_path: Path, data: dict[str, Any]) -> Any:
    path = tmp_path / "S1-1.yaml"
    path.write_text(yaml.safe_dump([data]), encoding="utf-8")
    return YamlTicketStore().load(path)


@pytest.mark.parametrize(
    "touch",
    [
        "/etc/passwd",
        "\\windows\\system32",
        "C:/Users/x",
        "c:\\Users\\x",
        "..",
        "../outside.py",
        "src/../../outside.py",
        "src\\..\\..\\outside.py",
    ],
)
def test_touches_outside_the_repository_are_refused(tmp_path: Path, touch: str) -> None:
    with pytest.raises(TicketError) as excinfo:
        load(tmp_path, record(touches=["src/ok.py", touch]))
    assert "touches" in str(excinfo.value)


@pytest.mark.parametrize(
    "touch",
    ["src/grithstow/tickets", "tests/tickets/test_x.py", "docs/a..b.md", "./x.py"],
)
def test_touches_inside_the_repository_are_accepted(tmp_path: Path, touch: str) -> None:
    tickets = load(tmp_path, record(touches=[touch]))
    assert tickets[0].touches == (touch,)


@pytest.mark.parametrize(
    "points", ["+2", "2_0", "\u0662", "\uff12", "2.0", "-2", "two"]
)
def test_csv_points_must_be_plain_ascii_digits(tmp_path: Path, points: str) -> None:
    path = tmp_path / "backlog.csv"
    columns = [
        "ID",
        "Phase",
        "Epic",
        "Story",
        "Acceptance Criteria",
        "Size",
        "Points",
        "Depends On",
        "Agent",
        "Maturity",
    ]
    row = {
        "ID": "S1-1",
        "Phase": "P1",
        "Epic": "E",
        "Story": "S",
        "Acceptance Criteria": "Given a thing, then it works",
        "Size": "S",
        "Points": points,
        "Depends On": "",
        "Agent": "",
        "Maturity": "L1",
    }
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerow(row)
    report = CsvImporter().import_csv(path, phase_column="Phase")
    assert report.tickets == ()
    assert any(error.row == 1 and "points" in error.message for error in report.errors)

"""S0-2 acceptance tests: ticket format, CSV importer, store, touches and readiness.

Written before the builder starts. They fail until the package grithstow.tickets exists.

Assumptions (the orchestrator logs these in DECISIONS.md):
A1. grithstow.tickets exports Size, POINTS, Risk, Flag, Ticket, RowError, ImportReport,
    TicketError, YamlTicketStore, CsvImporter, touches_overlap and is_ready.
A2. YamlTicketStore().load(path) takes either a backlog.yaml file (a top-level YAML list of
    ticket mappings) or a folder of <id>.yaml files (each a top-level YAML mapping).
A3. save(path, tickets) creates the folder when it is missing and writes exactly one
    <id>.yaml per ticket. A folder has no order of its own, so folder round trips compare
    tickets by id; file round trips compare in order (load(save(x)) == x).
A4. Ticket YAML uses the canonical keys of backlog/tickets/S0-2.yaml. The keys id, phase,
    epic, story, acceptance_criteria, size and points are required; the rest have defaults.
A5. The Linnake CSV has no touches, risk or private column. Every imported ticket therefore
    has touches == (), risk None, private False and the flags MISSING_TOUCHES,
    MISSING_RISK and PRIVATE_DEFAULTED.
A6. When any row fails, ImportReport.tickets is () and nothing is written. A duplicate id is
    reported on its second occurrence (row 2). A dependency cycle is reported on rows of the
    cycle, and a self-dependency on its own row.
A7. Acceptance criteria are not split by one fixed rule in these tests. Each criterion is
    non-empty, and all words of the CSV cell are kept.
A8. "Windows device names are refused": Windows reserves a name whose part before its first
    "." is a device name (CON, PRN, AUX, NUL, COM1-9, LPT1-9, any case), so the ids CON.1-1
    and com1.2-3 are refused although the ID pattern matches them; CON-1 is no device name.
A9. touches_overlap(a, b) is true when any touch of a overlaps any touch of b. A ticket with
    no touches overlaps nothing.
A10. is_ready(ticket, flags, merged_ids) takes the flags tuple from ImportReport.flags and
    a set of merged ticket ids. PRIVATE_DEFAULTED is informational and does not block.
A11. TicketError messages name the file (its file name) and the field, where one is at fault.
A12. Hostile ids for save are limited to relative paths that escape the target folder, so a
    broken implementation can only write inside the pytest temp folder. Absolute and
    drive-relative ids are left out on purpose.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

from grithstow.tickets import (
    POINTS,
    CsvImporter,
    Flag,
    ImportReport,
    Risk,
    RowError,
    Size,
    Ticket,
    TicketError,
    YamlTicketStore,
    is_ready,
    touches_overlap,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CSV_PATH = REPO_ROOT / "docs" / "build" / "Linnake_Backlog.csv"
TICKETS_DIR = REPO_ROOT / "backlog" / "tickets"
S0_2_PATH = TICKETS_DIR / "S0-2.yaml"
PHASE_COLUMN = "Phase"
CSV_COLUMNS: tuple[str, ...] = (
    "ID",
    "Release",
    "Phase",
    "Epic",
    "Story",
    "Acceptance Criteria",
    "Size",
    "Points",
    "Depends On",
    "Agent",
    "QA Agent",
    "Maturity",
)
LINNAKE_ROWS = 123
LINNAKE_XL_ROWS = 14
LINNAKE_DEPENDENCY_CELLS_WITH_COMMAS = 3
TICKET_FILES = 52
FORMS: list[str] = ["file", "folder"]
UTF8_BOM = b"\xef\xbb\xbf"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def read_linnake_rows() -> list[dict[str, str]]:
    with CSV_PATH.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def parse_depends(cell: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in cell.split(",") if part.strip())


def squash(text: str) -> str:
    return re.sub(r"[\s;]+", "", text)


def make_ticket(**overrides: Any) -> Ticket:
    fields: dict[str, Any] = {
        "id": "S1-1",
        "phase": "P1",
        "epic": "Test epic",
        "story": "As Freddie, I want a thing, so that it works",
        "acceptance_criteria": ("Given a thing, when used, then it works",),
        "size": Size.S,
        "points": 2,
    }
    fields.update(overrides)
    return Ticket(**fields)


def csv_row(
    ticket_id: str = "S1-1",
    *,
    phase: str = "P1",
    size: str = "S",
    points: str = "2",
    depends_on: str = "",
    criteria: str = "Given a thing, when used, then it works",
) -> dict[str, str]:
    return {
        "ID": ticket_id,
        "Release": "R1",
        "Phase": phase,
        "Epic": "Test epic",
        "Story": "As Freddie, I want a thing, so that it works",
        "Acceptance Criteria": criteria,
        "Size": size,
        "Points": points,
        "Depends On": depends_on,
        "Agent": "Codex",
        "QA Agent": "Test-writer",
        "Maturity": "L1",
    }


def write_csv(
    path: Path,
    rows: Sequence[dict[str, str]],
    *,
    bom: bool = False,
    eol: str = "\n",
    blank_lines: bool = False,
) -> Path:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(CSV_COLUMNS), lineterminator=eol)
    writer.writeheader()
    writer.writerows(rows)
    text = buffer.getvalue()
    if blank_lines:
        text = "".join(line + eol + eol for line in text.splitlines())
    payload = text.encode("utf-8")
    if bom:
        payload = UTF8_BOM + payload
    path.write_bytes(payload)
    return path


def import_rows(tmp_path: Path, rows: Sequence[dict[str, str]]) -> ImportReport:
    path = write_csv(tmp_path / "backlog.csv", rows)
    return CsvImporter().import_csv(path, phase_column=PHASE_COLUMN)


def assert_refused_at(report: ImportReport, row: int, ticket_id: str) -> None:
    assert report.tickets == ()
    assert report.errors
    assert all(isinstance(error, RowError) for error in report.errors)
    assert all(error.message.strip() for error in report.errors)
    assert any(error.row == row and error.id == ticket_id for error in report.errors), [
        (error.row, error.id) for error in report.errors
    ]


def canonical_record(ticket_id: str = "S1-1", **overrides: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "id": ticket_id,
        "phase": "P1",
        "epic": "Ticket format",
        "story": "As Freddie, I want a thing, so that it works",
        "acceptance_criteria": ["Given a thing, when used, then it works"],
        "size": "S",
        "points": 2,
        "depends_on": [],
        "touches": ["src/grithstow/tickets/"],
        "risk": "LOW",
        "private": False,
        "role_hint": "builder",
        "maturity": "L1",
    }
    record.update(overrides)
    return record


def record_text(form: str, record: Any) -> str:
    """A file form holds a list of tickets; a folder form holds one mapping per file."""
    return yaml.safe_dump([record] if form == "file" else record, sort_keys=False)


def write_store(
    tmp_path: Path, form: str, text: str, file_name: str = "S1-1.yaml"
) -> tuple[Path, str]:
    """Write one store file and return (path to load, file name an error must name)."""
    if form == "file":
        path = tmp_path / "backlog.yaml"
        path.write_text(text, encoding="utf-8")
        return path, "backlog.yaml"
    folder = tmp_path / "tickets"
    folder.mkdir()
    (folder / file_name).write_text(text, encoding="utf-8")
    return folder, file_name


def target_for(tmp_path: Path, form: str) -> Path:
    return tmp_path / "backlog.yaml" if form == "file" else tmp_path / "tickets"


def assert_same_tickets(
    form: str, loaded: Sequence[Ticket], expected: Sequence[Ticket]
) -> None:
    assert len(loaded) == len(expected)
    if form == "file":
        assert tuple(loaded) == tuple(expected)
    else:
        assert sorted(loaded, key=lambda t: t.id) == sorted(
            expected, key=lambda t: t.id
        )


@pytest.fixture(scope="module")
def linnake_rows() -> list[dict[str, str]]:
    return read_linnake_rows()


@pytest.fixture(scope="module")
def linnake_report() -> ImportReport:
    return CsvImporter().import_csv(CSV_PATH, phase_column=PHASE_COLUMN)


# ---------------------------------------------------------------------------
# 1. Linnake_Backlog.csv imports cleanly, counts checked against the CSV itself
# ---------------------------------------------------------------------------


def test_linnake_csv_has_the_documented_row_count(
    linnake_rows: list[dict[str, str]],
) -> None:
    assert len(linnake_rows) == LINNAKE_ROWS


def test_linnake_import_gives_one_valid_ticket_per_row_in_source_order(
    linnake_rows: list[dict[str, str]], linnake_report: ImportReport
) -> None:
    assert linnake_report.errors == ()
    assert len(linnake_report.tickets) == LINNAKE_ROWS == len(linnake_rows)
    assert [t.id for t in linnake_report.tickets] == [r["ID"] for r in linnake_rows]


def test_linnake_ticket_fields_come_from_their_row(
    linnake_rows: list[dict[str, str]], linnake_report: ImportReport
) -> None:
    for row, ticket in zip(linnake_rows, linnake_report.tickets, strict=True):
        assert ticket.phase == row["Phase"].strip()
        assert ticket.epic == row["Epic"].strip()
        assert ticket.story == row["Story"].strip()
        assert ticket.size == Size(row["Size"].strip())
        assert ticket.points == int(row["Points"]) == POINTS[ticket.size]
        assert ticket.agent == row["Agent"].strip()
        assert ticket.maturity == row["Maturity"].strip()


def test_linnake_criteria_keep_every_word_of_the_cell(
    linnake_rows: list[dict[str, str]], linnake_report: ImportReport
) -> None:
    for row, ticket in zip(linnake_rows, linnake_report.tickets, strict=True):
        assert ticket.acceptance_criteria
        assert all(criterion.strip() for criterion in ticket.acceptance_criteria)
        assert squash("".join(ticket.acceptance_criteria)) == squash(
            row["Acceptance Criteria"]
        )


def test_linnake_comma_separated_dependencies_become_tuples(
    linnake_rows: list[dict[str, str]], linnake_report: ImportReport
) -> None:
    comma_cells = [r for r in linnake_rows if "," in r["Depends On"]]
    assert len(comma_cells) == LINNAKE_DEPENDENCY_CELLS_WITH_COMMAS
    by_id = {t.id: t for t in linnake_report.tickets}
    for row in linnake_rows:
        assert isinstance(by_id[row["ID"]].depends_on, tuple)
        assert by_id[row["ID"]].depends_on == parse_depends(row["Depends On"])
    for row in comma_cells:
        assert len(by_id[row["ID"]].depends_on) >= 2


def test_linnake_dotted_id_is_accepted(
    linnake_rows: list[dict[str, str]], linnake_report: ImportReport
) -> None:
    by_id = {t.id: t for t in linnake_report.tickets}
    row = next(r for r in linnake_rows if r["ID"] == "1.0-1")
    assert "1.0-1" in by_id
    assert by_id["1.0-1"].depends_on == parse_depends(row["Depends On"])


def test_linnake_every_ticket_flagged_missing_touches_and_risk(
    linnake_report: ImportReport,
) -> None:
    for ticket in linnake_report.tickets:
        flags = linnake_report.flags[ticket.id]
        assert Flag.MISSING_TOUCHES in flags
        assert Flag.MISSING_RISK in flags
        assert ticket.touches == ()
        assert ticket.risk is None


def test_linnake_exactly_fourteen_xl_rows_flagged_needs_split(
    linnake_rows: list[dict[str, str]], linnake_report: ImportReport
) -> None:
    xl_ids = {r["ID"] for r in linnake_rows if r["Size"] == Size.XL.value}
    assert len(xl_ids) == LINNAKE_XL_ROWS
    flagged = {
        t.id
        for t in linnake_report.tickets
        if Flag.NEEDS_SPLIT in linnake_report.flags[t.id]
    }
    assert flagged == xl_ids
    assert len(flagged) == 14


def test_linnake_private_defaults_with_informational_flag(
    linnake_report: ImportReport,
) -> None:
    for ticket in linnake_report.tickets:
        assert ticket.private is False
        assert Flag.PRIVATE_DEFAULTED in linnake_report.flags[ticket.id]


def test_linnake_flags_cover_every_ticket(linnake_report: ImportReport) -> None:
    assert set(linnake_report.flags) == {t.id for t in linnake_report.tickets}


def test_linnake_no_ticket_is_ready_while_flagged(linnake_report: ImportReport) -> None:
    all_ids = {t.id for t in linnake_report.tickets}
    ready = [
        t.id
        for t in linnake_report.tickets
        if is_ready(t, linnake_report.flags[t.id], all_ids)
    ]
    assert ready == []


# ---------------------------------------------------------------------------
# 2. Round trip, in both forms
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("form", FORMS)
def test_linnake_tickets_round_trip(
    tmp_path: Path, linnake_report: ImportReport, form: str
) -> None:
    store = YamlTicketStore()
    target = target_for(tmp_path, form)
    store.save(target, linnake_report.tickets)
    assert_same_tickets(form, store.load(target), linnake_report.tickets)


@pytest.mark.parametrize("form", FORMS)
def test_every_field_survives_a_round_trip(tmp_path: Path, form: str) -> None:
    first = make_ticket(
        id="S1-1",
        touches=("src/grithstow/tickets/", "tests/tickets/"),
        risk=Risk.HIGH,
        private=True,
        agent="Codex",
        maturity="L2",
        acceptance_criteria=("Given a, then b", "Given c, then d"),
    )
    second = make_ticket(
        id="S1-2",
        size=Size.XL,
        points=8,
        depends_on=("S1-1",),
        touches=("src/a",),
        risk=Risk.LOW,
        role_hint="reviewer",
    )
    expected = (first, second)
    store = YamlTicketStore()
    target = target_for(tmp_path, form)
    store.save(target, expected)
    assert_same_tickets(form, store.load(target), expected)


# ---------------------------------------------------------------------------
# 3. Bad rows are refused as a whole; good CSV edge cases are accepted
# ---------------------------------------------------------------------------


def test_unknown_dependency_is_refused(tmp_path: Path) -> None:
    report = import_rows(
        tmp_path,
        [csv_row("S1-1"), csv_row("S1-2", depends_on="S9-9")],
    )
    assert_refused_at(report, 2, "S1-2")
    assert any("S9-9" in error.message for error in report.errors)


def test_two_row_dependency_cycle_is_refused(tmp_path: Path) -> None:
    report = import_rows(
        tmp_path,
        [csv_row("S1-1", depends_on="S1-2"), csv_row("S1-2", depends_on="S1-1")],
    )
    assert report.tickets == ()
    assert report.errors
    assert {error.row for error in report.errors} <= {1, 2}
    assert {error.id for error in report.errors} <= {"S1-1", "S1-2"}


def test_self_dependency_is_refused_on_its_own_row(tmp_path: Path) -> None:
    report = import_rows(tmp_path, [csv_row("S1-1", depends_on="S1-1")])
    assert_refused_at(report, 1, "S1-1")


def test_duplicate_id_is_refused_on_the_second_occurrence(tmp_path: Path) -> None:
    report = import_rows(tmp_path, [csv_row("S1-1"), csv_row("S1-1", phase="P2")])
    assert_refused_at(report, 2, "S1-1")


@pytest.mark.parametrize("criteria", ["", "   "])
def test_empty_criterion_is_refused(tmp_path: Path, criteria: str) -> None:
    report = import_rows(tmp_path, [csv_row("S1-1", criteria=criteria)])
    assert_refused_at(report, 1, "S1-1")


@pytest.mark.parametrize(
    "bad_id",
    ["../x", "a/b", "a\\b", "a b", "CON.1-1", "con.2-2", "COM1.1-3", "NUL", "S1"],
)
def test_unsafe_id_is_refused(tmp_path: Path, bad_id: str) -> None:
    report = import_rows(tmp_path, [csv_row(bad_id)])
    assert_refused_at(report, 1, bad_id)


def test_an_id_that_only_starts_like_a_device_name_is_accepted(tmp_path: Path) -> None:
    report = import_rows(tmp_path, [csv_row("CON-1"), csv_row("CONS.1-2")])
    assert report.errors == ()
    assert [t.id for t in report.tickets] == ["CON-1", "CONS.1-2"]


@pytest.mark.parametrize(
    ("size", "points"),
    [("M", "5"), ("XS", "2"), ("XL", "3"), ("L", "3"), ("S", "three")],
)
def test_points_that_disagree_with_size_are_refused(
    tmp_path: Path, size: str, points: str
) -> None:
    report = import_rows(tmp_path, [csv_row("S1-1", size=size, points=points)])
    assert_refused_at(report, 1, "S1-1")


def test_unknown_size_is_refused(tmp_path: Path) -> None:
    report = import_rows(tmp_path, [csv_row("S1-1", size="XXL", points="4")])
    assert_refused_at(report, 1, "S1-1")


def test_error_names_the_one_based_data_row(tmp_path: Path) -> None:
    report = import_rows(
        tmp_path,
        [
            csv_row("S1-1"),
            csv_row("S1-2"),
            csv_row("S1-3", size="M", points="5"),
        ],
    )
    assert report.tickets == ()
    assert [(error.row, error.id) for error in report.errors] == [(3, "S1-3")]


def test_refused_import_writes_no_file(tmp_path: Path) -> None:
    csv_path = write_csv(
        tmp_path / "backlog.csv",
        [csv_row("S1-1"), csv_row("S1-2", depends_on="S9-9")],
    )
    before = set(tmp_path.rglob("*"))
    report = CsvImporter().import_csv(csv_path, phase_column=PHASE_COLUMN)
    after = set(tmp_path.rglob("*"))
    assert report.errors
    assert report.tickets == ()
    assert after == before


def test_utf8_bom_is_accepted(tmp_path: Path) -> None:
    path = write_csv(tmp_path / "backlog.csv", [csv_row("S1-1")], bom=True)
    report = CsvImporter().import_csv(path, phase_column=PHASE_COLUMN)
    assert report.errors == ()
    assert [t.id for t in report.tickets] == ["S1-1"]


def test_crlf_line_endings_are_accepted(tmp_path: Path) -> None:
    path = write_csv(
        tmp_path / "backlog.csv",
        [csv_row("S1-1"), csv_row("S1-2")],
        eol="\r\n",
    )
    report = CsvImporter().import_csv(path, phase_column=PHASE_COLUMN)
    assert report.errors == ()
    assert [t.id for t in report.tickets] == ["S1-1", "S1-2"]
    assert all("\r" not in t.story for t in report.tickets)


def test_empty_lines_are_ignored(tmp_path: Path) -> None:
    path = write_csv(
        tmp_path / "backlog.csv",
        [csv_row("S1-1"), csv_row("S1-2")],
        blank_lines=True,
    )
    report = CsvImporter().import_csv(path, phase_column=PHASE_COLUMN)
    assert report.errors == ()
    assert [t.id for t in report.tickets] == ["S1-1", "S1-2"]


def test_comma_separated_dependencies_with_spaces_become_a_tuple(
    tmp_path: Path,
) -> None:
    report = import_rows(
        tmp_path,
        [
            csv_row("S1-1"),
            csv_row("S1-2"),
            csv_row("S1-3", depends_on="S1-1, S1-2"),
        ],
    )
    assert report.errors == ()
    by_id = {t.id: t for t in report.tickets}
    assert by_id["S1-3"].depends_on == ("S1-1", "S1-2")


# ---------------------------------------------------------------------------
# 4. All 52 backlog ticket files load
# ---------------------------------------------------------------------------


def test_all_52_backlog_ticket_files_load() -> None:
    files = sorted(TICKETS_DIR.glob("*.yaml"))
    assert len(files) == TICKET_FILES
    tickets = YamlTicketStore().load(TICKETS_DIR)
    assert len(tickets) == TICKET_FILES
    ids = [t.id for t in tickets]
    assert len(set(ids)) == len(ids)
    assert set(ids) == {f.stem for f in files}
    known = set(ids)
    for ticket in tickets:
        assert set(ticket.depends_on) <= known, ticket.id
        assert ticket.points == POINTS[ticket.size], ticket.id


def test_backlog_files_missing_touches_or_risk_load_as_unplanned() -> None:
    tickets = {t.id: t for t in YamlTicketStore().load(TICKETS_DIR)}
    for path in sorted(TICKETS_DIR.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        ticket = tickets[path.stem]
        if raw.get("touches"):
            assert ticket.touches == tuple(raw["touches"]), path.name
        else:
            assert ticket.touches == (), path.name
        if raw.get("risk") is None:
            assert ticket.risk is None, path.name
        else:
            assert ticket.risk == Risk(raw["risk"]), path.name


def test_s0_2_ticket_file_loads_with_its_own_fields() -> None:
    tickets = {t.id: t for t in YamlTicketStore().load(TICKETS_DIR)}
    ticket = tickets["S0-2"]
    raw = yaml.safe_load(S0_2_PATH.read_text(encoding="utf-8"))
    assert ticket.phase == raw["phase"]
    assert ticket.size == Size.M
    assert ticket.points == 3
    assert ticket.touches == tuple(raw["touches"])
    assert ticket.risk == Risk.LOW
    assert ticket.acceptance_criteria == tuple(raw["acceptance_criteria"])


# ---------------------------------------------------------------------------
# 5. Key aliases on read: criteria and level
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("form", FORMS)
def test_criteria_and_level_aliases_are_read(tmp_path: Path, form: str) -> None:
    record = canonical_record()
    record["maturity"] = "L3"
    record["criteria"] = ["Given a, then b", "Given c, then d"]
    record["level"] = record.pop("maturity")
    del record["acceptance_criteria"]
    path, _ = write_store(tmp_path, form, record_text(form, record))
    (ticket,) = YamlTicketStore().load(path)
    assert ticket.acceptance_criteria == ("Given a, then b", "Given c, then d")
    assert ticket.maturity == "L3"


# ---------------------------------------------------------------------------
# 6. touches_overlap and is_ready
# ---------------------------------------------------------------------------

TOUCH_CASES: list[tuple[tuple[str, ...], tuple[str, ...], bool]] = [
    (("src/a",), ("src/a",), True),
    (("src/a",), ("src/ab",), False),
    (("src/a/",), ("src/ab/",), False),
    (("src/a/",), ("src/a/b.py",), True),
    (("src/a",), ("src/a/b.py",), True),
    (("src/a/",), ("src/a",), True),
    (("src/",), ("src/grithstow/tickets/",), True),
    (("src/grithstow/tickets/",), ("tests/tickets/",), False),
    (("src/grithstow/tickets/",), ("src/grithstow/tickets/format.py",), True),
    ((), ("src/a/",), False),
    (("a/x", "b/"), ("b/c.py",), True),
    (("src/a/b/",), ("src/a/",), True),
]


@pytest.mark.parametrize(("left", "right", "expected"), TOUCH_CASES)
def test_touches_overlap_is_symmetric_and_segment_aware(
    left: tuple[str, ...], right: tuple[str, ...], expected: bool
) -> None:
    a = make_ticket(id="S1-1", touches=left)
    b = make_ticket(id="S1-2", touches=right)
    assert touches_overlap(a, b) == expected
    assert touches_overlap(b, a) == expected


@pytest.mark.parametrize(
    "flag", [Flag.MISSING_TOUCHES, Flag.MISSING_RISK, Flag.NEEDS_SPLIT]
)
def test_a_blocking_flag_makes_a_ticket_not_ready(flag: Flag) -> None:
    assert not is_ready(make_ticket(), (flag,), set())


def test_an_unflagged_ticket_without_dependencies_is_ready() -> None:
    assert is_ready(make_ticket(), (), set())


def test_the_informational_private_flag_does_not_block() -> None:
    assert is_ready(make_ticket(), (Flag.PRIVATE_DEFAULTED,), set())


@pytest.mark.parametrize(
    ("depends_on", "merged", "expected"),
    [
        ((), set[str](), True),
        (("S1-0",), set[str](), False),
        (("S1-0",), {"S1-0"}, True),
        (("S1-0", "S1-9"), {"S1-0"}, False),
        (("S1-0",), {"S1-9"}, False),
        (("S1-0", "S1-9"), {"S1-0", "S1-9"}, True),
    ],
)
def test_every_dependency_must_be_merged(
    depends_on: tuple[str, ...], merged: set[str], expected: bool
) -> None:
    ticket = make_ticket(depends_on=depends_on)
    assert is_ready(ticket, (), merged) == expected


def test_a_flag_blocks_even_when_dependencies_are_merged() -> None:
    ticket = make_ticket(depends_on=("S1-0",))
    assert not is_ready(ticket, (Flag.MISSING_RISK,), {"S1-0"})


# ---------------------------------------------------------------------------
# 7. Malformed ticket files raise TicketError naming the file and the field
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("form", FORMS)
def test_malformed_yaml_raises_ticket_error_naming_the_file(
    tmp_path: Path, form: str
) -> None:
    path, file_name = write_store(tmp_path, form, "id: [unclosed\nstory: : :\n")
    with pytest.raises(TicketError) as excinfo:
        YamlTicketStore().load(path)
    assert file_name in str(excinfo.value)


@pytest.mark.parametrize("form", FORMS)
def test_a_non_mapping_raises_ticket_error_naming_the_file(
    tmp_path: Path, form: str
) -> None:
    path, file_name = write_store(tmp_path, form, record_text(form, ["a", "b"]))
    with pytest.raises(TicketError) as excinfo:
        YamlTicketStore().load(path)
    assert file_name in str(excinfo.value)


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("field", ["id", "phase", "epic", "story", "size", "points"])
def test_a_missing_required_key_raises_ticket_error_naming_the_field(
    tmp_path: Path, form: str, field: str
) -> None:
    record = canonical_record()
    del record[field]
    path, file_name = write_store(tmp_path, form, record_text(form, record))
    with pytest.raises(TicketError) as excinfo:
        YamlTicketStore().load(path)
    message = str(excinfo.value)
    assert file_name in message
    assert field in message


@pytest.mark.parametrize("form", FORMS)
def test_missing_acceptance_criteria_raises_ticket_error(
    tmp_path: Path, form: str
) -> None:
    record = canonical_record()
    del record["acceptance_criteria"]
    path, file_name = write_store(tmp_path, form, record_text(form, record))
    with pytest.raises(TicketError) as excinfo:
        YamlTicketStore().load(path)
    message = str(excinfo.value)
    assert file_name in message
    assert "criteria" in message


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("points", "three"),
        ("size", 3),
        ("acceptance_criteria", "just one string"),
        ("depends_on", "S0-1"),
    ],
)
def test_a_wrong_type_raises_ticket_error_naming_the_field(
    tmp_path: Path, form: str, field: str, value: Any
) -> None:
    record = canonical_record()
    record[field] = value
    path, file_name = write_store(tmp_path, form, record_text(form, record))
    with pytest.raises(TicketError) as excinfo:
        YamlTicketStore().load(path)
    message = str(excinfo.value)
    assert file_name in message
    assert field in message


# ---------------------------------------------------------------------------
# 8. Writing is safe: nothing outside the folder, UTF-8 with LF
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "hostile_id", ["../escape", "..\\escape", "a/../../escape", "a/b"]
)
def test_save_refuses_a_hostile_id_and_writes_nothing_outside_the_folder(
    tmp_path: Path, hostile_id: str
) -> None:
    target = tmp_path / "out"
    with pytest.raises(TicketError):
        YamlTicketStore().save(target, [make_ticket(id=hostile_id)])
    outside = [
        p for p in tmp_path.rglob("*") if p.is_file() and target not in p.parents
    ]
    assert outside == []


@pytest.mark.parametrize("form", FORMS)
def test_saved_files_are_utf8_with_lf_only(tmp_path: Path, form: str) -> None:
    tickets = (
        make_ticket(
            id="S1-1",
            story='Café naïve text, with 日本語 and quotes "like this"',
            acceptance_criteria=("Given ü, then ok", "Given a line, then done"),
        ),
        make_ticket(id="S1-2", depends_on=("S1-1",), story="Second\nline in text"),
    )
    store = YamlTicketStore()
    target = target_for(tmp_path, form)
    store.save(target, tickets)
    files = [target] if form == "file" else sorted(target.iterdir())
    assert files
    for path in files:
        data = path.read_bytes()
        assert b"\r" not in data, path.name
        data.decode("utf-8")
    assert_same_tickets(form, store.load(target), tickets)

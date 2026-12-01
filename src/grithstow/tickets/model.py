from collections.abc import Sequence, Set
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Protocol


class Size(StrEnum):
    XS = "XS"
    S = "S"
    M = "M"
    L = "L"
    XL = "XL"


POINTS = {Size.XS: 1, Size.S: 2, Size.M: 3, Size.L: 5, Size.XL: 8}


class Risk(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class Flag(StrEnum):
    MISSING_TOUCHES = "missing_touches"
    MISSING_RISK = "missing_risk"
    NEEDS_SPLIT = "needs_split"
    PRIVATE_DEFAULTED = "private_defaulted"


@dataclass(frozen=True, slots=True, kw_only=True)
class Ticket:
    id: str
    phase: str
    epic: str
    story: str
    acceptance_criteria: tuple[str, ...]
    size: Size
    points: int
    depends_on: tuple[str, ...] = ()
    touches: tuple[str, ...] = ()
    risk: Risk | None = None
    private: bool = False
    role_hint: str = "builder"
    agent: str | None = None
    maturity: str = "L1"


@dataclass(frozen=True, slots=True, kw_only=True)
class RowError:
    row: int
    id: str | None
    message: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ImportReport:
    tickets: tuple[Ticket, ...]
    flags: dict[str, tuple[Flag, ...]]
    errors: tuple[RowError, ...]


class TicketStore(Protocol):
    def load(self, path: Path) -> Sequence[Ticket]: ...
    def save(self, path: Path, tickets: Sequence[Ticket]) -> None: ...


class Importer(Protocol):
    def import_csv(self, csv_path: Path, *, phase_column: str) -> ImportReport: ...


class TicketError(ValueError):
    def __init__(self, path: Path, field: str, message: str) -> None:
        super().__init__(f"{path.name}: {field}: {message}")


def touches_overlap(a: Ticket, b: Ticket) -> bool:
    left = tuple(PurePosixPath(touch.replace("\\", "/")) for touch in a.touches)
    right = tuple(PurePosixPath(touch.replace("\\", "/")) for touch in b.touches)
    return any(x.is_relative_to(y) or y.is_relative_to(x) for x in left for y in right)


def is_ready(ticket: Ticket, flags: tuple[Flag, ...], merged_ids: Set[str]) -> bool:
    return all(flag == Flag.PRIVATE_DEFAULTED for flag in flags) and all(
        dependency in merged_ids for dependency in ticket.depends_on
    )

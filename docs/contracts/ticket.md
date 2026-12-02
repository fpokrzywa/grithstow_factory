# Ticket (S0-2)
Canonical keys are those of `backlog/tickets/*.yaml`. Aliases accepted on read: `criteria` = `acceptance_criteria`, `level` = `maturity`.

```python
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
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


class Flag(StrEnum):  # the ticket is valid; see "Ready to build"
    MISSING_TOUCHES = "missing_touches"
    MISSING_RISK = "missing_risk"
    NEEDS_SPLIT = "needs_split"  # XL
    PRIVATE_DEFAULTED = "private_defaulted"  # source had no such column; informational


@dataclass(frozen=True, slots=True, kw_only=True)
class Ticket:
    id: str
    phase: str
    epic: str
    story: str
    acceptance_criteria: tuple[str, ...]  # at least one, each non-empty
    size: Size
    points: int  # must equal POINTS[size]
    depends_on: tuple[str, ...] = ()
    touches: tuple[str, ...] = ()  # empty = not planned
    risk: Risk | None = None  # None = not planned
    private: bool = False
    role_hint: str = "builder"
    agent: str | None = None  # vendor hint from the CSV; routing decides
    maturity: str = "L1"


@dataclass(frozen=True, slots=True, kw_only=True)
class RowError:
    row: int  # 1-based data row
    id: str | None
    message: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ImportReport:
    tickets: tuple[Ticket, ...]  # source order
    flags: dict[str, tuple[Flag, ...]]  # by ticket id
    errors: tuple[RowError, ...]  # any error means nothing is written


class TicketStore(Protocol):
    def load(
        self, path: Path
    ) -> Sequence[Ticket]: ...  # backlog.yaml or a tickets/ folder
    def save(self, path: Path, tickets: Sequence[Ticket]) -> None: ...


class Importer(Protocol):
    def import_csv(self, csv_path: Path, *, phase_column: str) -> ImportReport: ...
```

- ID: `[A-Za-z0-9]+(\.[A-Za-z0-9]+)*-[0-9]+` (Linnake has `1.0-1`). IDs become branch and folder names, so `/`, `\`, `..`, spaces and Windows device names are refused.
- `depends_on` CSV cells are comma-separated. Unknown IDs, duplicates and cycles are errors. Missing touches, missing risk and XL are flags, not errors.
- A touch is a path; a trailing `/` means the whole folder; no globs. Two tickets overlap when one touch equals or is a path prefix of the other.
- `points` disagreeing with `size` is an error. CSV is read as `utf-8-sig`. `load(save(x)) == x`.
- Import output goes to a caller-given path, outside git by default: four Linnake rows carry a denylisted term in their epic (a product epic name, not code).
- Ready to build = no `missing_*` or `needs_split` flag and every dependency merged.

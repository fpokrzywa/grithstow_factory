import csv
import re
from pathlib import Path

from .model import Flag, ImportReport, RowError, Size, Ticket, TicketError
from .validation import dependency_errors, read_ticket

_DIGITS = re.compile(r"[0-9]+")


def _cells(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def _read_row(row: dict[str, str], path: Path, phase_column: str) -> Ticket:
    points = row.get("Points", "").strip()
    # int() would also take "+3", "3_0" and non-ASCII digits.
    if not _DIGITS.fullmatch(points):
        raise TicketError(path, "points", "expected integer points")
    points_value = int(points)
    private = row.get("Private", "").lower()
    if private not in ("", "true", "false"):
        raise TicketError(path, "private", "expected true or false")
    return read_ticket(
        {
            "id": row.get("ID"),
            "phase": row.get(phase_column),
            "epic": row.get("Epic"),
            "story": row.get("Story"),
            "acceptance_criteria": [row.get("Acceptance Criteria")],
            "size": row.get("Size"),
            "points": points_value,
            "depends_on": _cells(row.get("Depends On", "")),
            "touches": _cells(row.get("Touches", "")),
            "risk": row.get("Risk") or None,
            "private": private == "true",
            "role_hint": row.get("Role Hint") or "builder",
            "agent": row.get("Agent") or None,
            "maturity": row.get("Maturity") or "L1",
        },
        path,
    )


class CsvImporter:
    def import_csv(self, csv_path: Path, *, phase_column: str) -> ImportReport:
        tickets: dict[str, Ticket] = {}
        rows: dict[str, int] = {}
        flags: dict[str, tuple[Flag, ...]] = {}
        errors: list[RowError] = []
        number = 1
        try:
            with csv_path.open(encoding="utf-8-sig", newline="") as handle:
                reader = csv.reader(handle, strict=True)
                headers = [header.strip() for header in next(reader, ())]
                required = (
                    "ID",
                    phase_column,
                    "Epic",
                    "Story",
                    "Acceptance Criteria",
                    "Size",
                    "Points",
                )
                missing = [field for field in required if field not in headers]
                if missing:
                    raise TicketError(
                        csv_path, "header", f"missing columns: {', '.join(missing)}"
                    )
                if len(set(headers)) != len(headers):
                    raise TicketError(csv_path, "header", "duplicate columns")
                for values in reader:
                    if not values or (len(values) == 1 and not values[0].strip()):
                        continue
                    row = dict(
                        zip(headers, (value.strip() for value in values), strict=False)
                    )
                    ticket_id = row.get("ID") or None
                    try:
                        if len(values) != len(headers):
                            raise TicketError(
                                csv_path, "row", "wrong number of columns"
                            )
                        if ticket_id in rows:
                            raise TicketError(csv_path, "id", "duplicate ticket ID")
                        if ticket_id is not None:
                            rows[ticket_id] = number
                        ticket = _read_row(row, csv_path, phase_column)
                    except TicketError as error:
                        errors.append(
                            RowError(row=number, id=ticket_id, message=str(error))
                        )
                    else:
                        tickets[ticket.id] = ticket
                        ticket_flags: list[Flag] = []
                        if not ticket.touches:
                            ticket_flags.append(Flag.MISSING_TOUCHES)
                        if ticket.risk is None:
                            ticket_flags.append(Flag.MISSING_RISK)
                        if ticket.size is Size.XL:
                            ticket_flags.append(Flag.NEEDS_SPLIT)
                        if "Private" not in headers:
                            ticket_flags.append(Flag.PRIVATE_DEFAULTED)
                        flags[ticket.id] = tuple(ticket_flags)
                    number += 1
        except (OSError, UnicodeError, csv.Error, TicketError) as error:
            message = (
                str(error)
                if isinstance(error, TicketError)
                else f"{csv_path.name}: csv: cannot read input"
            )
            errors.append(RowError(row=number, id=None, message=message))

        for ticket_id, message in dependency_errors(tickets):
            error = TicketError(csv_path, "depends_on", message)
            errors.append(
                RowError(row=rows[ticket_id], id=ticket_id, message=str(error))
            )
        errors.sort(key=lambda error: error.row)
        if errors:
            return ImportReport(tickets=(), flags={}, errors=tuple(errors))
        return ImportReport(tickets=tuple(tickets.values()), flags=flags, errors=())

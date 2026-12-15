import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import cast

from .model import POINTS, Risk, Size, Ticket, TicketError

_ID = re.compile(r"[A-Za-z0-9]+(?:\.[A-Za-z0-9]+)*-[0-9]+")
_DRIVE = re.compile(r"[A-Za-z]:")
_DEVICE = re.compile(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", re.IGNORECASE)


def _is_repo_relative(touch: str) -> bool:
    """True for a path that stays inside the repository: no root, drive or `..`."""
    normal = touch.replace("\\", "/")
    if normal.startswith("/") or _DRIVE.match(normal):
        return False
    return ".." not in normal.split("/")


def check_id(value: str, path: Path, field: str) -> None:
    if not _ID.fullmatch(value) or _DEVICE.fullmatch(value.split(".", 1)[0]):
        raise TicketError(path, field, "invalid ticket ID")


def read_ticket(data: object, path: Path) -> Ticket:
    if not isinstance(data, dict):
        raise TicketError(path, "ticket", "expected a mapping")
    record = cast(Mapping[str, object], data)

    def string(field: str, default: object = None) -> str:
        value = record.get(field, default)
        if not isinstance(value, str) or not value.strip():
            raise TicketError(path, field, "expected a non-empty string")
        return value

    def strings(field: str, default: object) -> tuple[str, ...]:
        value = record.get(field, default)
        if not isinstance(value, list):
            raise TicketError(path, field, "expected a list")
        result: list[str] = []
        for item in cast(list[object], value):
            if not isinstance(item, str) or not item.strip():
                raise TicketError(path, field, "expected non-empty strings")
            result.append(item)
        return tuple(result)

    ticket_id = string("id")
    check_id(ticket_id, path, "id")
    criteria = strings("acceptance_criteria", record.get("criteria"))
    if not criteria:
        raise TicketError(
            path, "acceptance_criteria", "at least one criterion is required"
        )
    size_name = string("size")
    try:
        size = Size(size_name)
    except ValueError:
        raise TicketError(path, "size", "invalid size") from None
    points = record.get("points")
    if type(points) is not int or points != POINTS[size]:
        raise TicketError(path, "points", "expected the integer points for size")
    depends_on = strings("depends_on", [])
    for dependency in depends_on:
        check_id(dependency, path, "depends_on")
    if len(set(depends_on)) != len(depends_on):
        raise TicketError(path, "depends_on", "duplicate dependency")
    touches = strings("touches", [])
    if any(any(char in touch for char in "*?[]\x00") for touch in touches):
        raise TicketError(path, "touches", "expected paths without globs")
    if not all(_is_repo_relative(touch) for touch in touches):
        raise TicketError(
            path, "touches", "expected paths relative to the repository root"
        )
    risk = None
    if record.get("risk") is not None:
        risk_name = string("risk")
        try:
            risk = Risk(risk_name)
        except ValueError:
            raise TicketError(path, "risk", "invalid risk") from None
    private = record.get("private", False)
    if not isinstance(private, bool):
        raise TicketError(path, "private", "expected a boolean")
    agent = None if record.get("agent") is None else string("agent")
    return Ticket(
        id=ticket_id,
        phase=string("phase"),
        epic=string("epic"),
        story=string("story"),
        acceptance_criteria=criteria,
        size=size,
        points=points,
        depends_on=depends_on,
        touches=touches,
        risk=risk,
        private=private,
        role_hint=string("role_hint", "builder"),
        agent=agent,
        maturity=string("maturity", record.get("level", "L1")),
    )


def dependency_errors(tickets: Mapping[str, Ticket]) -> Iterator[tuple[str, str]]:
    for ticket in tickets.values():
        for dependency in ticket.depends_on:
            if dependency not in tickets:
                yield ticket.id, f"unknown dependency {dependency}"

        # A cycle includes this ticket exactly when a dependency reaches it again.
        pending = list(ticket.depends_on)
        visited: set[str] = set()
        while pending:
            dependency = pending.pop()
            if dependency == ticket.id:
                yield ticket.id, "dependency cycle"
                break
            if dependency not in visited and dependency in tickets:
                visited.add(dependency)
                pending.extend(tickets[dependency].depends_on)

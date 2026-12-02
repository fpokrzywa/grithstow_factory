from collections.abc import Sequence
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import cast

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from .model import Ticket, TicketError
from .validation import dependency_errors, read_ticket

_MAX_BYTES = 4 * 1024 * 1024


def _check_nodes(root: Node | None, path: Path) -> None:
    if root is None:
        return
    pending = [root]
    seen: set[int] = set()
    while pending:
        node = pending.pop()
        if id(node) in seen:
            raise TicketError(path, "yaml", "aliases are not supported")
        seen.add(id(node))
        if isinstance(node, MappingNode):
            keys: set[str] = set()
            for key, value in node.value:
                if (
                    not isinstance(key, ScalarNode)
                    or key.tag != "tag:yaml.org,2002:str"
                ):
                    raise TicketError(path, "yaml", "expected string field names")
                if key.value in keys:
                    raise TicketError(path, key.value, "duplicate field")
                keys.add(key.value)
                pending.extend((key, value))
        elif isinstance(node, SequenceNode):
            pending.extend(node.value)


def _read_yaml(path: Path) -> object:
    try:
        with path.open("rb") as handle:
            data = handle.read(_MAX_BYTES + 1)
        if len(data) > _MAX_BYTES:
            raise TicketError(path, "yaml", "file exceeds the size limit")
        source = data.decode("utf-8")
        # Inspect the representation before constructing any Python objects.
        _check_nodes(yaml.SafeLoader(source).get_single_node(), path)
        return yaml.safe_load(source)
    except TicketError:
        raise
    except (
        yaml.YAMLError,
        AssertionError,
        AttributeError,
        LookupError,
        OSError,
        OverflowError,
        RecursionError,
        TypeError,
        ValueError,
    ):
        raise TicketError(path, "yaml", "cannot read ticket YAML") from None


def _record(ticket: Ticket) -> dict[str, object]:
    return {
        "id": ticket.id,
        "phase": ticket.phase,
        "epic": ticket.epic,
        "story": ticket.story,
        "acceptance_criteria": list(ticket.acceptance_criteria),
        "size": str(ticket.size),
        "points": ticket.points,
        "depends_on": list(ticket.depends_on),
        "touches": list(ticket.touches),
        "risk": None if ticket.risk is None else str(ticket.risk),
        "private": ticket.private,
        "role_hint": ticket.role_hint,
        "agent": ticket.agent,
        "maturity": ticket.maturity,
    }


def _write_atomic(path: Path, payload: bytes) -> None:
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(payload)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _encode(path: Path, data: object) -> bytes:
    try:
        payload = yaml.safe_dump(
            data, sort_keys=False, allow_unicode=True, line_break="\n"
        ).encode("utf-8")
    except (yaml.YAMLError, UnicodeError):
        raise TicketError(path, "yaml", "cannot encode ticket YAML") from None
    if len(payload) > _MAX_BYTES:
        raise TicketError(path, "yaml", "file exceeds the size limit")
    return payload


def _add_ticket(
    ticket: Ticket,
    source: Path,
    tickets: dict[str, Ticket],
    sources: dict[str, Path],
) -> None:
    if ticket.id in tickets:
        raise TicketError(source, "id", "duplicate ticket ID")
    tickets[ticket.id] = ticket
    sources[ticket.id] = source


def _check_dependencies(tickets: dict[str, Ticket], sources: dict[str, Path]) -> None:
    for ticket_id, message in dependency_errors(tickets):
        raise TicketError(sources[ticket_id], "depends_on", message)


class YamlTicketStore:
    def load(self, path: Path) -> tuple[Ticket, ...]:
        tickets: dict[str, Ticket] = {}
        sources: dict[str, Path] = {}
        try:
            if path.is_dir():
                for source in sorted(path.glob("*.yaml")):
                    ticket = read_ticket(_read_yaml(source), source)
                    if source.stem != ticket.id:
                        raise TicketError(source, "id", "must match the file name")
                    _add_ticket(ticket, source, tickets, sources)
            else:
                data = _read_yaml(path)
                if not isinstance(data, list):
                    raise TicketError(path, "tickets", "expected a list")
                for record in cast(list[object], data):
                    _add_ticket(read_ticket(record, path), path, tickets, sources)
        except OSError:
            raise TicketError(path, "path", "cannot enumerate tickets") from None
        _check_dependencies(tickets, sources)
        return tuple(tickets.values())

    def save(self, path: Path, tickets: Sequence[Ticket]) -> None:
        target = path
        try:
            folder = path.is_dir() or (not path.exists() and path.suffix != ".yaml")
            validated: dict[str, Ticket] = {}
            sources: dict[str, Path] = {}
            records: list[dict[str, object]] = []
            names: set[str] = set()
            for ticket in tickets:
                record = _record(ticket)
                checked = read_ticket(record, path)
                source = path / f"{checked.id}.yaml" if folder else path
                if folder and source.name.casefold() in names:
                    raise TicketError(source, "id", "ticket file names collide")
                names.add(source.name.casefold())
                _add_ticket(checked, source, validated, sources)
                records.append(record)
            _check_dependencies(validated, sources)
            if folder:
                expected = set(sources.values())
                if any(file not in expected for file in path.glob("*.yaml")):
                    raise TicketError(
                        path, "path", "folder contains tickets outside the save set"
                    )
                outputs = [
                    (source, _encode(source, record))
                    for source, record in zip(sources.values(), records, strict=True)
                ]
                path.mkdir(parents=True, exist_ok=True)
            else:
                outputs = [(path, _encode(path, records))]
            for target, payload in outputs:
                _write_atomic(target, payload)
        except TicketError:
            raise
        except (OSError, AttributeError, TypeError, ValueError):
            raise TicketError(target, "save", "cannot save tickets") from None

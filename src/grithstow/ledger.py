import csv
import io
import os
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

COLUMNS = (
    "timestamp_et",
    "phase",
    "story_id",
    "role",
    "tier",
    "model",
    "attempt",
    "result",
    "minutes",
    "tokens_in",
    "tokens_out",
    "plan_usage_pct_after",
    "est_extra_dollars",
    "escalated_to",
)


class LedgerError(RuntimeError):
    """The spend log cannot be read or appended safely."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LedgerRow:
    story_id: str
    role: str
    tier: str
    model: str
    attempt: int
    result: str
    minutes: float = 0.0
    tokens_in: int | None = None
    tokens_out: int | None = None
    plan_usage_pct_after: float | None = None
    escalated_to: str = ""
    phase: str = "P1"
    timestamp_et: str | None = None


def _timestamp() -> str:
    now = datetime.now(UTC)
    try:
        return now.astimezone(ZoneInfo("America/New_York")).isoformat()
    except ZoneInfoNotFoundError:
        # Windows may lack an IANA database. US Eastern rules since 2007.
        from datetime import timedelta, timezone

        march = datetime(now.year, 3, 8, 7, tzinfo=UTC)
        november = datetime(now.year, 11, 1, 6, tzinfo=UTC)
        start = march + timedelta(days=(6 - march.weekday()) % 7)
        end = november + timedelta(days=(6 - november.weekday()) % 7)
        return now.astimezone(
            timezone(timedelta(hours=-4 if start <= now < end else -5))
        ).isoformat()


class Ledger:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _read(self) -> tuple[int, tuple[dict[str, str], ...]]:
        try:
            payload = self.path.read_bytes()
        except FileNotFoundError:
            return 0, ()
        end = payload.rfind(b"\n") + 1
        if not end:
            return 0, ()
        records = iter(
            csv.reader(
                io.StringIO(payload[:end].decode("utf-8"), newline=""), strict=True
            )
        )
        if tuple(next(records, ())) != COLUMNS:
            raise LedgerError("Invalid spend log header.")
        rows: list[dict[str, str]] = []
        for record in records:
            if len(record) != len(COLUMNS):
                raise LedgerError("Invalid spend log row.")
            rows.append(dict(zip(COLUMNS, record, strict=True)))
        return end, tuple(rows)

    def rows(self) -> tuple[dict[str, str], ...]:
        return self._read()[1]

    def append(self, row: LedgerRow) -> None:
        end, _ = self._read()
        values: dict[str, object] = {
            field.name: getattr(row, field.name) for field in fields(row)
        }
        values["timestamp_et"] = row.timestamp_et or _timestamp()
        values["est_extra_dollars"] = 0
        output = io.StringIO(newline="")
        writer = csv.writer(output, lineterminator="\n")
        if not end:
            writer.writerow(COLUMNS)
        writer.writerow(
            ""
            if (value := values[column]) is None
            else " ".join(str(value).splitlines())
            for column in COLUMNS
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a+b") as stream:
            if stream.tell() != end:
                stream.truncate(end)
            stream.write(output.getvalue().encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())

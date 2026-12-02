import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, cast

from grithstow.gates import Finding, GateReport, GateResult, GateStatus
from grithstow.prs import data


def read_receipt(path: Path) -> dict[str, object] | None:
    try:
        return data.record(data.parse(path.read_bytes()))
    except FileNotFoundError:
        return None


def write_receipt(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(json.dumps(payload, separators=(",", ":")).encode())
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            temporary.replace(path)
        finally:
            stream.close()
            temporary.unlink(missing_ok=True)


def read_report(path: Path) -> GateReport | None:
    raw = read_receipt(path)
    if raw is None or raw == {"unavailable": True}:
        return None
    report = cast("dict[str, Any]", raw)
    results: list[GateResult] = []
    for entry in cast("list[dict[str, Any]]", report.pop("results")):
        entry["status"] = GateStatus(entry["status"])
        entry["findings"] = tuple(
            Finding(**finding)
            for finding in cast("list[dict[str, Any]]", entry["findings"])
        )
        results.append(GateResult(**entry))
    report["blocked_reasons"] = tuple(cast("list[str]", report["blocked_reasons"]))
    return GateReport(results=tuple(results), **report)

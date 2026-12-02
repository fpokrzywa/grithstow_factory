from typing import Literal

from grithstow.agents import RunResult, RunStatus, Vendor
from grithstow.prs import PrError, data

from .model import Blocking, CriterionCheck, ReviewError, Verdict

# The wire limit is distinct from the smaller PR comment limit.
WIRE_LIMIT = 512 * 1024


def fields(value: object, *keys: str) -> dict[str, object]:
    obj = data.record(value)
    if obj.keys() != set(keys):
        raise ReviewError("Unexpected verdict fields.")
    return obj


def strings(value: object) -> tuple[str, ...]:
    return tuple(data.string(item) for item in data.array(value))


def blocking(value: object) -> Blocking:
    item = fields(value, "n", "file", "line", "why")
    line = item["line"]
    return Blocking(
        n=data.number(item["n"]),
        file=data.string(item["file"]),
        line=None if line is None else data.number(line),
        why=data.string(item["why"]),
    )


def criterion(value: object) -> CriterionCheck:
    item = fields(value, "criterion", "covered_by", "ok")
    ok = item["ok"]
    if not isinstance(ok, bool):
        raise ReviewError("Criterion ok must be a boolean.")
    return CriterionCheck(
        criterion=data.string(item["criterion"]),
        covered_by=strings(item["covered_by"]),
        ok=ok,
    )


def decode(
    message: str,
    *,
    story_id: str,
    head_sha: str,
    nonce: str,
    vendor: Vendor,
    model: str,
    limit: int = WIRE_LIMIT,
) -> Verdict:
    try:
        if len(message) > limit or len(encoded := message.encode()) > limit:
            raise ReviewError("Verdict exceeds the size limit.")
        obj = fields(
            data.parse(encoded),
            "schema_version",
            "story_id",
            "head_sha",
            "nonce",
            "reviewer",
            "model",
            "verdict",
            "blocking",
            "criteria",
            "notes",
        )
        if (
            data.number(obj["schema_version"]) != 1
            or obj["story_id"] != story_id
            or obj["head_sha"] != head_sha
            or obj["nonce"] != nonce
            or obj["reviewer"] != vendor.value
            or obj["model"] != model
        ):
            raise ReviewError("Verdict identity does not match the request.")
        outcome: Literal["APPROVE", "CHANGES"]
        if obj["verdict"] == "APPROVE":
            outcome = "APPROVE"
        elif obj["verdict"] == "CHANGES":
            outcome = "CHANGES"
        else:
            raise ReviewError("Unknown verdict outcome.")
        items = tuple(blocking(item) for item in data.array(obj["blocking"]))
        if bool(items) != (outcome == "CHANGES"):
            raise ReviewError("Blocking items do not match the verdict outcome.")
        checks = tuple(criterion(item) for item in data.array(obj["criteria"]))
        if outcome == "APPROVE" and not all(check.ok for check in checks):
            raise ReviewError("Reviewer did not confirm a criterion.")
        if len({check.criterion for check in checks}) != len(checks):
            raise ReviewError("Verdict repeats a criterion.")
        return Verdict(
            schema_version=1,
            story_id=story_id,
            head_sha=head_sha,
            nonce=nonce,
            reviewer=vendor,
            model=model,
            verdict=outcome,
            blocking=items,
            criteria=checks,
            notes=strings(obj["notes"]),
        )
    except (PrError, UnicodeError):
        raise ReviewError("Invalid verdict JSON or field type.") from None


def check_run(result: RunResult) -> None:
    if (
        result.spec.role != "reviewer"
        or result.spec.mode != "read_only"
        or result.status not in (RunStatus.OK, RunStatus.NO_CHANGE)
        or result.commits
        or result.changed_paths
        or result.violations
    ):
        raise ReviewError("Reviewer run failed or reported changes.")


def parse(result: RunResult, *, nonce: str, head_sha: str) -> Verdict:
    check_run(result)
    return decode(
        result.final_message,
        story_id=result.story_id,
        head_sha=head_sha,
        nonce=nonce,
        vendor=result.spec.vendor,
        model=result.spec.model,
    )

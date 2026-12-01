"""Poll the product host for checks on the certified commit."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from grithstow.gates.models import Finding, GateResult, GateStatus

if TYPE_CHECKING:
    from grithstow.prs.model import PrHost


def run_product_ci(
    host: PrHost | None,
    head_sha: str,
    *,
    has_ci: bool,
    timeout_s: float = 300,
    poll_s: float = 10,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> GateResult:
    elapsed = 0.0
    findings: tuple[Finding, ...] = ()
    detail = ""
    status = GateStatus.ERROR
    try:
        if not has_ci:
            status = GateStatus.NOT_APPLICABLE
            detail = "the project profile has no CI"
        elif host is None:
            detail = "the product CI host is missing"
        elif not all(
            math.isfinite(value) and value > 0 for value in (timeout_s, poll_s)
        ):
            detail = "invalid CI polling settings"
        else:
            started = clock()
            while True:
                state = host.ci(head_sha)
                elapsed = clock() - started
                if state == "success" and elapsed <= timeout_s:
                    status = GateStatus.PASS
                    break
                if state not in ("success", "failure", "pending", "none"):
                    detail = "the host returned an unknown CI state"
                    break
                if state != "failure" and elapsed < timeout_s:
                    sleep(min(poll_s, timeout_s - elapsed))
                    elapsed = clock() - started
                    if elapsed < timeout_s:
                        continue
                status = GateStatus.FAIL
                rule = {
                    "failure": "failed",
                    "none": "missing",
                }.get(state, "timeout")
                findings = (
                    Finding(
                        rule=f"product_ci.{rule}",
                        path=None,
                        line=None,
                        message="product checks did not all succeed within the polling window",
                    ),
                )
                break
    except Exception:
        status = GateStatus.ERROR
        detail = "could not read the product checks"
    return GateResult(
        gate="product_ci",
        status=status,
        tool="grithstow",
        tool_version="",
        seconds=elapsed,
        findings=findings,
        detail=detail,
    )

"""S0-10 spend log: the 14 columns, CSV safety, append-only, one row per attempt."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from loop_kit import (
    COLUMNS,
    REAL_LEDGER,
    build_world,
    check_columns,
    ledger_api,
    ledger_keys,
    main_module,
    read_ledger,
    rows_for,
    scenario,
    ticket_spec,
    tier_models,
)


def _row(**kw: Any) -> Any:
    base: dict[str, Any] = {
        "story_id": "D-1",
        "role": "builder",
        "tier": "T3",
        "model": "gpt-6.2-sol",
        "attempt": 1,
        "result": "pass",
        "minutes": 1.5,
        "tokens_in": 1200,
        "tokens_out": 800,
    }
    base.update(kw)
    return ledger_api().LedgerRow(**base)


def test_the_columns_are_the_fourteen_of_the_spend_log() -> None:
    header = REAL_LEDGER.read_text(encoding="utf-8").splitlines()[0].split(",")
    assert tuple(header) == COLUMNS
    assert tuple(ledger_api().COLUMNS) == COLUMNS
    assert len(COLUMNS) == 14


def test_rows_keep_the_columns_use_lf_and_leave_unreported_tokens_empty(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ledger" / "spend-P1.csv"
    ledger = ledger_api().Ledger(path)
    ledger.append(_row())
    ledger.append(
        _row(story_id="D-2", tokens_in=None, tokens_out=None, escalated_to="T4")
    )
    data = path.read_bytes()
    assert b"\r" not in data
    assert data.endswith(b"\n")
    assert data.decode("utf-8").splitlines()[0] == ",".join(COLUMNS)
    rows = read_ledger(path)
    check_columns(rows)
    assert rows[0]["tokens_in"] == "1200"
    assert rows[1]["tokens_in"] == rows[1]["tokens_out"] == ""
    assert rows[1]["escalated_to"] == "T4"
    assert rows[0]["est_extra_dollars"] == "0"
    assert rows[0]["timestamp_et"][:4].isdigit()
    assert "T" in rows[0]["timestamp_et"]
    assert len(ledger.rows()) == 2


def test_cells_with_commas_quotes_and_line_breaks_cannot_break_the_file(
    tmp_path: Path,
) -> None:
    path = tmp_path / "spend.csv"
    ledger_api().Ledger(path).append(
        _row(model='gpt,6"x\r\ny\nz', story_id="D-1,\n9", escalated_to="a,b")
    )
    ledger_api().Ledger(path).append(_row(attempt=2))
    text = path.read_text(encoding="utf-8")
    assert len(text.splitlines()) == 3  # header and two rows, no extra lines
    with path.open("r", encoding="utf-8", newline="") as handle:
        parsed = list(csv.reader(handle))
    assert [len(r) for r in parsed] == [14, 14, 14]


def test_an_existing_ledger_is_only_appended_to_across_restarts(
    tmp_path: Path,
) -> None:
    path = tmp_path / "spend-P1.csv"
    path.write_bytes(REAL_LEDGER.read_bytes())
    before = path.read_bytes()
    first = ledger_api().Ledger(path)
    first.append(_row())
    second = ledger_api().Ledger(path)  # a new process would open it again
    second.append(_row(attempt=2))
    after = path.read_bytes()
    assert after.startswith(before)
    assert after.count(b"timestamp_et") == 1
    assert len(read_ledger(path)) == len(read_ledger(REAL_LEDGER)) + 2
    assert [r["attempt"] for r in read_ledger(path)][-2:] == ["1", "2"]


def test_every_attempt_appends_one_row_with_all_columns(tmp_path: Path) -> None:
    tickets = [ticket_spec("D-1", risk="HIGH"), ticket_spec("D-2")]
    script = {"D-1": {"builder": [{"status": "agent_error"}, {}]}}
    world = build_world(tmp_path, scenario(tickets, script))
    world.run_in_process()
    rows = world.ledger_rows()
    check_columns(rows)
    keys = ledger_keys(rows)
    assert len(keys) == len(set(keys))
    d1 = rows_for(world, "D-1")
    assert [(r["role"], r["attempt"], r["result"]) for r in d1] == [
        ("test_writer", "1", "pass"),
        ("builder", "1", "error"),
        ("builder", "2", "pass"),
        ("gate", "2", "pass"),
        ("reviewer", "2", "pass"),
    ]
    by_role = {r["role"]: r for r in d1}
    assert by_role["gate"]["tier"] == "T0"
    assert by_role["test_writer"]["tier"] == "T2"
    assert by_role["test_writer"]["model"] == tier_models("T2")["claude"]
    assert by_role["test_writer"]["tokens_in"] == ""
    assert by_role["builder"]["tokens_in"] == "1200"
    # HIGH risk is reviewed on T4, other stories on T3
    assert by_role["reviewer"]["tier"] == "T4"
    assert by_role["reviewer"]["model"] == tier_models("T4")["claude"]
    d2 = rows_for(world, "D-2", "reviewer")
    assert [r["tier"] for r in d2] == ["T3"]
    assert {r["story_id"] for r in rows} == {"D-1", "D-2"}


def test_failed_attempts_are_logged_with_their_result(tmp_path: Path) -> None:
    script = {"D-1": {"reviewer": [{"changes": "rename the helper"}, {}]}}
    world = build_world(tmp_path, scenario([ticket_spec("D-1")], script))
    world.run_in_process()
    reviewer = [r["result"] for r in rows_for(world, "D-1", "reviewer")]
    assert reviewer == ["fail-review", "pass"]
    assert [r["attempt"] for r in rows_for(world, "D-1", "builder")] == ["1", "2"]


def test_no_secret_or_free_text_reaches_the_ledger_jobs_or_prs(
    tmp_path: Path,
) -> None:
    token = "ghp_" + "Q7x" * 12
    script = {
        "D-1": {
            "builder": [{"status": "agent_error", "secret": token}, {"secret": token}]
        }
    }
    world = build_world(tmp_path, scenario([ticket_spec("D-1")], script))
    world.run_in_process()
    assert world.state_of("D-1").value == "in_queue"
    assert token not in world.ledger_path.read_text(encoding="utf-8")
    assert token not in world.job_files_text()
    for pr_file in world.pr_files():
        assert token not in pr_file.read_text(encoding="utf-8")
    assert "done" not in world.ledger_path.read_text(encoding="utf-8")


def test_the_module_entry_point_exists_and_prints_usage() -> None:
    import subprocess
    import sys

    from loop_kit import SRC, child_env

    assert main_module() is not None
    proc = subprocess.run(
        [sys.executable, "-m", "grithstow", "--help"],
        capture_output=True,
        text=True,
        env={**child_env(), "PYTHONPATH": str(SRC)},
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip()

"""Fake gh for the S0-7 tests. Never the real gh.

prs_support.make_fake_gh writes a launcher that runs this file as:
    python -I fake_gh_script.py STATE_JSON CALL_LOG ARG...

Every call appends one JSON line to CALL_LOG: argv, the stdin text (or null), the text of
the --body-file (or null), and the names, never the values, of the environment variables
it received. The call is then answered from STATE_JSON, which is read at the start and
rewritten at the end. STATE_JSON keys:
  prs            PR records: number, repo, title, headRefName, baseRefName, isDraft,
                 state, body
  heads          branch -> sha, reported as headRefOid (the current head, as GitHub does)
  comments       "<pr number>" -> [{"id", "body"}]
  next_comment_id  last comment id handed out
  check_runs     sha -> [{"name", "status", "conclusion"}]
  draft_refused  true: `pr create --draft` exits 1 with a draft refusal
  fail           "<first two words>" -> {"code", "stderr"}: that call fails
  raw            "<first two words>" -> text printed instead of the answer
  sleep          seconds to wait before answering
  leak_env       name of a variable whose value is appended to a failure's stderr
  foreign_repo   owner/repo that every PR URL names (a PR of another repository)
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

Reply = tuple[int, str, str]


def option(args: list[str], name: str) -> str:
    return args[args.index(name) + 1]


def pr_number(url: str) -> int:
    return int(url.rstrip("/").rsplit("/", 1)[1])


def find_pr(state: dict[str, Any], number: int) -> dict[str, Any] | None:
    for pr in state["prs"]:
        if pr["number"] == number:
            return pr
    return None


def pr_url(state: dict[str, Any], repo: str, number: int) -> str:
    named = state.get("foreign_repo") or repo
    return f"https://forge.invalid/{named}/pull/{number}"


def pr_answer(state: dict[str, Any], pr: dict[str, Any]) -> dict[str, Any]:
    return {
        "number": pr["number"],
        "url": pr_url(state, pr["repo"], pr["number"]),
        "title": pr["title"],
        "headRefName": pr["headRefName"],
        "baseRefName": pr["baseRefName"],
        "headRefOid": state["heads"].get(pr["headRefName"], ""),
        "isDraft": pr["isDraft"],
        "state": pr["state"],
    }


def handle_pr(state: dict[str, Any], args: list[str], body_file: str | None) -> Reply:
    verb = args[1]
    if verb == "list":
        head = option(args, "--head")
        found = [
            pr_answer(state, pr) for pr in state["prs"] if pr["headRefName"] == head
        ]
        return 0, json.dumps(found), ""
    if verb == "create":
        repo = option(args, "--repo")
        draft = "--draft" in args
        if draft and state.get("draft_refused"):
            return 1, "", "Draft pull requests are not available on this plan."
        number = len(state["prs"]) + 1
        state["prs"].append(
            {
                "number": number,
                "repo": repo,
                "title": option(args, "--title"),
                "headRefName": option(args, "--head"),
                "baseRefName": option(args, "--base"),
                "isDraft": draft,
                "state": "OPEN",
                "body": body_file or "",
            }
        )
        return 0, pr_url(state, repo, number) + "\n", ""
    if verb == "view":
        pr = find_pr(state, pr_number(args[2]))
        if pr is None:
            return 1, "", "no pull request with that number"
        return 0, json.dumps(pr_answer(state, pr)), ""
    if verb == "edit":
        pr = find_pr(state, pr_number(args[2]))
        if pr is None:
            return 1, "", "no pull request with that number"
        pr["body"] = body_file or ""
        return 0, "", ""
    return 2, "", "fake gh: unexpected pr call"


def handle_api(state: dict[str, Any], args: list[str], stdin_text: str | None) -> Reply:
    method = option(args, "--method") if "--method" in args else "GET"
    path = next(arg for arg in args[1:] if arg.startswith("repos/"))
    base = path.partition("?")[0]
    if base.endswith("/check-runs"):
        sha = base.split("/")[-2]
        return 0, json.dumps({"check_runs": state["check_runs"].get(sha, [])}), ""
    if method == "GET" and base.endswith("/comments"):
        number = base.split("/")[-2]
        return 0, json.dumps(state["comments"].get(number, [])), ""
    if method == "POST" and base.endswith("/comments"):
        number = base.split("/")[-2]
        payload = json.loads(stdin_text or "{}")
        state["next_comment_id"] += 1
        comment = {"id": state["next_comment_id"], "body": payload["body"]}
        state["comments"].setdefault(number, []).append(comment)
        return 0, json.dumps(comment), ""
    if method == "PATCH" and "/issues/comments/" in base:
        comment_id = int(base.rsplit("/", 1)[1])
        payload = json.loads(stdin_text or "{}")
        for comments in state["comments"].values():
            for comment in comments:
                if comment["id"] == comment_id:
                    comment["body"] = payload["body"]
                    return 0, json.dumps(comment), ""
        return 1, "", "no such comment"
    return 2, "", "fake gh: unexpected api call"


def main(argv: list[str]) -> int:
    state_path, log_path, args = Path(argv[0]), Path(argv[1]), argv[2:]
    state: dict[str, Any] = json.loads(state_path.read_text(encoding="utf-8"))
    stdin_text = sys.stdin.buffer.read().decode("utf-8") if "--input" in args else None
    body_file: str | None = None
    if "--body-file" in args:
        body_file = Path(option(args, "--body-file")).read_bytes().decode("utf-8")
    record = {
        "argv": args,
        "stdin": stdin_text,
        "body_file": body_file,
        "env": sorted(os.environ),
    }
    with log_path.open("a", encoding="utf-8") as log:
        log.write(json.dumps(record) + "\n")
    if state.get("sleep"):
        time.sleep(float(state["sleep"]))

    key = " ".join(args[:2])
    failure = state.get("fail", {}).get(key)
    reply: Reply
    if failure is not None:
        reply = (int(failure["code"]), "", str(failure["stderr"]))
    elif args[:1] == ["pr"]:
        reply = handle_pr(state, args, body_file)
    elif args[:1] == ["api"]:
        reply = handle_api(state, args, stdin_text)
    else:
        reply = (2, "", "fake gh: unexpected call")

    code, out, err = reply
    if code == 0 and key in state.get("raw", {}):
        out = str(state["raw"][key])
    if code != 0 and state.get("leak_env"):
        err += " " + os.environ.get(str(state["leak_env"]), "")
    state_path.write_text(json.dumps(state), encoding="utf-8")
    sys.stdout.write(out)
    sys.stderr.write(err)
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

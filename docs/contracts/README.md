# Contracts (P1)
Python 3.12 types as documentation. The story named in each file implements them in code with the same names and fields; the code then becomes the source and the file stays as the summary.

| File | Implemented by | Used by |
|---|---|---|
| ticket.md | S0-2 (`grithstow.tickets`) | S0-4 to S0-10 |
| job-state.md | S0-3 (`grithstow.jobs`) | S0-4, S0-10 |
| run.md | S0-4 (`grithstow.worktrees`), S0-5 and S0-6 (`grithstow.agents`) | S0-7, S0-9, S0-10 |
| gate-result.md | S0-1 (`grithstow.gates`), S0-8 | S0-7, S0-9, S0-10 |
| review.md | S0-7 (`grithstow.prs`), S0-9 (`grithstow.review`) | S0-10 |
| forbidden-source-scan.md | S0-1 | S0-8 |

Rules
- Paths are repo-relative POSIX strings unless the type is `Path`. Times are ISO 8601 with offset. JSON is UTF-8 with LF and carries `schema_version`.
- A reader refuses a `schema_version` it does not know. Unknown, missing or unparsable input never counts as a pass.
- A story that needs a contract change stops and returns it to the planner; it does not edit a contract owned by another story.
- Files here must not spell the denylisted terms; refer to `config/denylist.yaml`.

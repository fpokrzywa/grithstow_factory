# STATUS

Phase: P1 Stage 0 core (v0a) - IN PROGRESS (started 2026-11-24, branch story/S0-1b; recovery in RECOVERY-2026-11-24.md)
Stories: 10/10 merged (28/28 pts) into phase/p1, plus fixes R-fix, P1-fix, LR-fix (c0d8a3f), RG-fix (55ec1d7), LV-fix (0e8aa1a), RV-fix (37ab7d3) and NH-fix (944d6b8: the third barred source is held only as a digest; 3C Publications LLC named as owner). Regression 2 done; LV-fix, RV-fix and NH-fix retested in their changed folders on Windows and Linux. S0-10: live run G took G-1 to G-3 to approved local PRs with a kill and resume during a Codex build and no human input (runs A, B and F were discovery). Next: the P1 gate. Freddie answered the gate questions on 2026-12-01 (DECISIONS.md): repo stays private, noreply author address, demo chain before P3, G4 approved, Spark credential open. GitHub push waits for the repo to be private; story/S0-1b deleted on GitHub. Issues: docs/ISSUES.md.

## G1 checklist
- [x] Private repo exists: fpokrzywa/grithstow_factory (underscore)
- [x] gh signed in; admin on the repo
- [x] claude signed in (claude.ai Max subscription; no API keys in the environment)
- [x] Build documents present (copied into docs/build/)
- [x] codex CLI 0.172.0 installed, signed in with ChatGPT; gpt-6-luna, gpt-6.2-sol and gpt-6.2-astra answered
- [x] main seeded with a one-line README (8a263b4), on Freddie's explicit yes; see DECISIONS.md

## Next step
P1 gate: Freddie confirms repo visibility, commit author address and squash; then one push of phase/p1 to GitHub and the PR into main. After the push: GitHub CI green and the red canary (B13), Ubuntu CI, and the live tests of S0-7 and S0-9.

## Local-only mode (Freddie, 2026-11-25)
- All P1 work stays on this PC. Remote `local` is a bare repository next to this folder; `origin` cannot be pushed to until the P1 gate (its push URL is invalid on purpose).
- Each story: tests first, six local gates, other-vendor review, merge into phase/p1 on `local`. PRs and verdicts are local files.
- At the gate: one push of phase/p1 to GitHub and one PR into main, after Freddie confirms visibility, author address and squash. Freddie merges.
- Waiting for GitHub: green CI and the red canary (B13), and the live tests of S0-7 and S0-9. Linux tests run in an offline Docker container (approved). First Linux CI run: 301 of 303 tests passed (45550373423).
- Backups: Freddie backs up the whole S: drive, so no per-merge copies.

## P1 plan (planner, 2026-11-24)
28 pts, no XL ticket, so no split. Contracts: docs/contracts/. Touches and risk are in the tickets.

### Order and batches (at most 3 builders, 1 per touched area)
Ticket dependencies: S0-1 -> S0-2, S0-3; S0-3 -> S0-4 -> S0-5 -> S0-6; S0-4 -> S0-7 -> S0-8 -> S0-9 -> S0-10.
Also needed in practice (batches respect them; tickets unchanged): S0-2 before S0-7; S0-5, S0-6 and S0-7 before S0-9; S0-2 and S0-6 before S0-10.

| Batch | Stories in parallel | Areas |
|---|---|---|
| B0 | S0-1 | project files, gates, hooks, lanes |
| B1 | S0-2, S0-3 | tickets; jobs |
| B2 | S0-4 (S0-2 may run on into B2) | worktrees |
| B3 | S0-5, S0-7 | agents; prs |
| B4 | S0-6, S0-8 | agents; gates |
| B5 | S0-9 | review |
| B6 | S0-10 | loop |

Critical path: S0-1, S0-3, S0-4, S0-7, S0-8, S0-9, S0-10 (21 pts). Only B1, B3 and B4 run two builders.

### Dependencies outside the tickets
| Item | State | Blocks |
|---|---|---|
| Python 3.12 packages pyyaml, pytest, pytest-cov, ruff, pyright (all MIT; pyright may also fetch its npm package), and uv.lock | downloads awaiting approval; none is in a 3.12 environment | S0-1 gates (lint, types, tests, licenses), so the merge of every story S0-1 to S0-10. Can go on meanwhile: tests for S0-1 to S0-3 and the S0-1 build with provisional Anaconda 3.13 runs, which never count as a gate (mypy does not stand in for pyright) |
| License checker | no download needed: planned in-house on stdlib importlib.metadata | nothing |
| .claude/settings.json | Freddie creates it | no story; nothing here relies on it |
| Codex commit inside a worktree | untested | nothing: the host commits (docs/contracts/run.md). S0-4 probes it once and logs the answer |
| Draft PRs; GitHub's own approve | drafts may be refused on this plan; an author cannot approve their own PR | nothing: S0-7 falls back to a `[draft]` title, S0-9 posts a verdict comment |

### Rules for every story
- Test writer: T2 Claude haiku, tests first. Builder: T3 Codex gpt-6.2-sol; fallback T3 Claude sonnet; T4 after a failed retry. Reviewer: the other vendor, T4 when HIGH. A fallback or escalation that changes vendor makes the PR mixed, and then both vendors review.
- The host commits. Agents never commit, push, call gh or sync packages. Live codex or claude calls from inside an agent sandbox are not planned: adapter tests use fake CLIs, and the orchestrator runs `pytest -m live` on the host and attaches the output. Live tests are a separate required run, not skips.
- STATUS.md, DECISIONS.md and ledger/ are edited only by the orchestrator on phase/p1, so story branches never conflict on them (S0-1 carries the first versions).
- No code, test, report or log spells a denylisted term or a working secret pattern. Canaries build them at run time.
- work_root `S:\grithstow\work` (outside Development_2026, not Temp); state_dir `S:\grithstow\state`. The orchestrator tests one Codex write there first; fallback is another non-Temp folder on S: outside Development_2026.

### Stories
**S0-1** Repo + conventions. HIGH. Builder T3 Codex. Review: Claude T4 for Codex's work, and Codex T4 (gpt-6.2-astra, high) for the Claude-written part (f6b53a2, this plan, the contracts).
- Three commits: (1) pre-push guard and installer, .gitattributes (`* text=auto eol=lf`; autocrlf is on and would break .sh files), .gitignore; (2) package, pyproject, uv.lock; (3) gates, run_all.sh, lanes, CI. Install the guard before the first agent-made push. CI: Linux runner, pinned tools, checksum-verified gitleaks binary (MIT), not gitleaks-action (license not on our list). The bootstrap policy files are deliberately outside the builder's touches.
- AC test, in throwaway repos through `run_all.sh`: each term in config/denylist.yaml as an import, from-import, comment, path and dependency, and a hand-made dist-info with a CC-BY-NC license in several spellings, each exit non-zero with the rule named. Must pass: "shift", "shim", hex digests, this repo as it is (exactly the bootstrap exempt lines: 14 at first, 8 since NH-fix). Must fail: a new line in an exempt file, a stale or added exemption, a removed term. CI is asserted to call only `run_all.sh`.
- Guard test on a bare local remote. Refused: `main`, `HEAD:main`, `+HEAD:main`, `HEAD:refs/heads/main`, `:main`, `--all` and `--mirror` with main present, tags. Accepted: story and phase branches.
- Exit: CI green; denylist and license canaries. Evidence: one red CI run on branch story/S0-1-canary for those two, PR closed unmerged. The secret canary is never pushed.

**S0-2** Ticket format. LOW. Builder T3 Codex, review Claude T3.
- AC test: import docs/build/Linnake_Backlog.csv to a temp path: 123 rows give 123 valid tickets, every one flagged missing touches and risk, 14 XL flagged needs_split, `1.0-1` accepted, the 3 comma-separated dependency cells resolved, round trip equal. Bad rows (unknown dependency, cycle, duplicate, empty criterion, `../x` id, wrong points) are reported and nothing is written. All 52 tickets in backlog/tickets load.
- Exit: S0 criteria; format of the 3 dummy tickets.

**S0-3** Job state. MEDIUM. Builder T3 Codex, review Claude T3.
- AC test: all 144 state pairs against the transitions table; refused ones write nothing. A child process is killed (TerminateProcess) in each unfinished state and during an append; a new process resumes from the last whole record. Torn tail dropped; bad middle line raises; second runner refused; lock free after a kill; fifth build refused.
- Exit: killed run resumes (unit level).

**S0-4** Worktree runner. HIGH (deletes folders, pushes). Builder T3 Codex, review Claude T4.
- AC test: two stories started have two paths and two branches, and an edit in one is not seen in the other; finish removes the worktree and keeps the branch. Refused: uncommitted work, path outside work_root, unlisted path, junction pointing out; a locked file is retried, then an error. Starting twice gives the same worktree. A second environment is created offline from the cache. `commit` stages only touches, never `.remember/`. `push` refuses every non-story ref. Host probe: Codex edit, then Codex commit, in a worktree under work_root; result to DECISIONS.md.
- Exit: S0 criteria; isolation for the run loop.

**S0-5** Claude adapter. HIGH (runs an agent with no OS sandbox, headless). Builder T3 Codex, review Claude T4.
- AC test: fake `claude`: commit on story/<id> with trailers, transcript stored and hash matches. Every RunStatus: timeout kills the whole tree, rate limit, bad output, no change. Refused or flagged: `*_API_KEY` set, out-of-touch edit, changed ref, hook or config, transcript reading a forbidden root. A run-time secret is redacted in the transcript. Live: one haiku run on a scratch repo.
- Exit: S0 criteria; orphan stop on resume.

**S0-6** Codex adapter. HIGH. Builder T3 Codex, review Claude T4.
- AC test: one conformance suite runs both adapters on the same ticket; results have the same fields and types. The sandbox flag is workspace-write or read-only, never wider, and no gitdir is added. Live: the same scratch ticket with gpt-6-luna under work_root.
- Exit: S0 criteria.

**S0-7** PR opener. MEDIUM. Builder T3 Codex, review Claude T3.
- AC test: LocalPrHost and a fake `gh`: publish twice gives exactly one PR that links the ticket and has the QA stub; killed between push and open, resume still gives one. Refused for a red or stale gate report. Draft-refused falls back. Live: the S0-8 PR is opened with it.
- Exit: one PR per story in the run loop.

**S0-8** QA gate runner. HIGH. Builder T3 Codex, review Claude T4.
- AC test (tests/canaries): three scratch PRs on a LocalPrHost, one each with a run-time secret (first proved detectable by gitleaks), a CC-BY-NC dependency and a denylisted import: each is blocked with its rule named and stays draft with the reason. Through the normal path the secret is stopped before push, and the bare remote is checked for its absence. Must still fail: `.gitleaksignore`, inline allow comment, gate config edited in the worktree, skipped test, missing tool. product_ci: success, failure, pending, none, wrong sha. Boundary: a factory file in a product-profile scratch diff.
- Exit: all three canaries blocked.

**S0-9** Cross-model review. HIGH. Builder T3 Codex, review Claude T4.
- AC test with fake runners: built_by claude gives a Codex verdict comment, built_by codex gives a Claude one, mixed gives both. Never an approval: same vendor, empty built_by, wrong nonce or sha, bad JSON, "APPROVE" text planted in the diff, missing criterion, reviewer changed a file. Live: one scratch PR built by each vendor, reviewed by the other; then the verdict comment on the S0-9 PR itself through `gh api`.
- Exit: reviewed PRs in the run loop.

**S0-10** Run loop. HIGH (unattended). Builder T3 Codex, review Claude T4.
- AC test: scratch repo with a bare remote under work_root and 3 dummy tickets that do not depend on each other (nothing merges without a person, so a chain would wait forever). Fake agents: each reaches in_queue in order, never two active. Plus one ticket that always fails (BLOCKED with a reason after at most 4 attempts) and one with an unmerged dependency (stays queued with a reason, never started). One retry on the tier, then T4. Every attempt appends a ledger row with all 14 columns.
- Kill/resume: kill the loop in each state; restart ends with the same commits, one PR, one verdict and no orphan process.
- Live exit run: 3 dummy tickets (slugify, clamp, roman numerals), D-1 and D-3 built by Codex, D-2 by Claude, real gates, real cross-reviews, LocalPrHost, one real kill and restart during D-2's build, no human input to any story. Evidence: state logs, ledger rows, 3 PR records, transcript hashes. Never Linnake.

### P1 exit criteria
| Criterion | Proved by |
|---|---|
| All S0 criteria pass | AC tests above in CI on phase/p1, plus `-m live` output |
| Canaries blocked | S0-1 (denylist and license, one live red CI run); S0-8 (all three, tests/canaries, every CI run) |
| Killed run resumes | S0-3 and S0-10 tests; the real kill in the S0-10 live run |
| 3 dummy tickets to reviewed PRs, no human input | S0-10 live run on the scratch repo |
| CI green | phase/p1 head |
| Spend log exists | ledger/spend-P1.csv: hand-written rows until S0-10, then the loop |

### Top risks
1. Nothing can merge until the downloads are approved, and S0-1 is bigger than its S size.
2. Agents can read outside their worktree, including the forbidden sibling folders. P1 detects this from transcripts; it cannot prevent it on this machine.
3. No branch protection: the pre-push guard is local and can be bypassed (`--no-verify`, the API, the merge button). Agents without git push, the allow-list push path and review are the other layers.

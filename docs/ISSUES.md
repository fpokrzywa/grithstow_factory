# Issue list

Kept on Freddie's instruction (2026-11-25): every issue found is listed, with whether it is fixed, whether it was retested and the result. After a fix only that issue is retested. One full regression test runs when everything is built; its result goes into the last column.

Kinds: *fix now* stops its ticket; *before P1 gate*; *P1 gate* is proved at the gate; *later* becomes a ticket. Closed findings of the earlier S0-1 rounds are in docs/reviews/.

| # | Ticket | Issue | Found by | Kind | Fixed | Retested | Result | Full regression |
|---|---|---|---|---|---|---|---|---|
| Y1 | S0-1c | CI stops before the gates when a lock is stale, so the barred source is not named | Codex review | fix now | yes (1238c47) | yes | pass | not run |
| Y4 | S0-1c | A marker with no blank after `and` becomes unknown | Codex review | fix now | yes (1238c47) | yes | pass | not run |
| Y5 | S0-1c | A `;` inside a URL is read as a marker | Codex review | fix now | yes (1238c47) | yes | pass | not run |
| Y6 | S0-1c | Skipped or expected-to-fail tests pass the gate | Codex review | fix now | partly: Z1, Z2 left | yes | failed recheck | not run |
| Y7 | S0-1c | A project can hide tests through its own pytest settings | Codex review | fix now | partly: Z3, Z4 left | yes | failed recheck | not run |
| Z1 | S0-1c | A failure in a test's clean-up can be swallowed by a hook | Codex review | before P1 gate | partly (ec7231a): Z5, Z7 left | yes | tests pass; Codex recheck failed | not run |
| Z2 | S0-1c | A test class can replace how its tests run | Codex review | before P1 gate | partly (ec7231a): Z6 left | yes | tests pass; Codex recheck failed | not run |
| Z3 | S0-1c | An excluded text file of doctests is not noticed | Codex review | before P1 gate | partly (ec7231a): Z8, Z9 left | yes | tests pass; Codex recheck failed | not run |
| Z4 | S0-1c | A project can add a test name pattern and take it away again | Codex review | before P1 gate | partly (ec7231a): Z10 left | yes | tests pass; Codex recheck failed | not run |
| T-1 | S0-1c | Windows tests gate hit its one-hour limit | gate run | fix now | yes (1238c47, three hours) | yes | pass (68 min) | not run |
| Y2 | S0-8 | Extras of a build requirement are not license-checked | Codex review | fix now | yes (72cefa1) | yes | pass; reviewer approved | not run |
| Y3 | S0-8 | A reviewed license override is not bound to registry and artifact | Codex review | fix now | yes (d226f13) | yes | pass | not run |
| B1 | S0-8 | A non-commercial package can hide behind an extra that only the build asks for | Claude review | fix now | yes (72cefa1) | yes | pass; reviewer approved | not run |
| S8-N1 | S0-8 | A factory file or barred import added and removed again stays in the published history | Claude review | later: decide before Linnake | no | no | open | not run |
| S8-N2 | S0-8 | Boundary patterns miss nested or other factory paths | Claude review | later: decide before Linnake | no | no | open | not run |
| S8-N3 | S0-8 | Newer spellings that silence ruff, pyright and coverage are not reported | Claude review | fix with B1 | yes (72cefa1) | yes | pass; more spellings in S8-R4 | not run |
| S8-N4 | S0-8 | Commit messages and branch name of the factory repo are not scanned for barred terms | Claude review | later | no | no | open | not run |
| S8-N5 | S0-8 | product_ci has no list of expected checks | Claude review | later | no | no | open | not run |
| S8-N6 | S0-8 | Nothing posts the reasons of a red CI-stage report | Claude review | later | no | no | open | not run |
| S8-N7 | S0-8 | Author and committer names are not scanned for secrets | Claude review | later | no | no | open | not run |
| S8-N8 | S0-8 | Publishing refuses on this PC because Git for Windows has a global filter | Claude review | fix with B1 | yes (72cefa1) | yes | pass; reviewer approved | not run |
| S8-N9 | S0-8 | The base test run uses head's environment; a red base blocks every change | Claude review | later | no | no | open | not run |
| S8-N10 | S0-8 | A renamed file without coverage keeps 0 as its bar | Claude review | later | no | no | open | not run |
| S8-N11 | S0-8 | No test of a full run without a project; linnake repository hardcoded | Claude review | later | no | no | open | not run |
| S8-N12 | S0-8 | Build extras check over-blocks (safe) | Claude review | later | no | no | open | not run |
| S8-N13 | S0-8 | Commit 84f848f holds builder code and test fixtures together | Claude review | later | no | no | open | not run |
| S8-T1 | S0-8 | Test fixture stopped subprocess from sleeping on Linux (2 failures) | Linux run | fix now | yes (8df6e4e) | yes | pass (18/18) | not run |
| S8-P1 | S0-8 | Coverage check can run the whole suite a second time (slow) | orchestrator | later | no | no | open | not run |
| S4-1 | S0-4 | Worktree stuck after a crash very early in git worktree add | Claude review | fix now | partly (49dfabe): S4-9 left | yes | tests pass; recheck: 43 of 48 timed kills recover | not run |
| S4-2 | S0-4 | Worktree stuck when a failed sync leaves ignored files | Claude review | fix now | yes (49dfabe) | yes | pass | not run |
| S4-3 | S0-4 | Finish refuses when other test repositories lie below .tmp | Claude review | fix now | yes (49dfabe) | yes | pass; S4-8 found beside it | not run |
| S4-4 | S0-4 | Windows: a relative `..` pointer out of .tmp is missed and finish wrongly succeeds | tests | fix now | yes (49dfabe) | yes | pass | not run |
| S4-5 | S0-4 | Ctrl-C between the inventory record and the last rename leaves a stale record | Claude review | later | no | no | open | not run |
| S4-6 | S0-4 | A tracked file filled with zero bytes after a power loss is refused (safe) | Claude review | later | no | no | open | not run |
| S4-7 | S0-4 | A person's lock refuses start of a finished worktree | Claude review | later | no | no | open | not run |
| S4-R2 | S0-4 | A folder in .tmp the host cannot read makes finish refuse (safe) | Claude review | later | no | no | open | not run |
| S4-R3 | S0-4 | Note on the delete probe in cleanup.py (see the review report) | Claude review | later | no | no | open | not run |
| S4-R4 | S0-4 | A file whose ACL denies deletion leaves a .removing folder until fixed | Claude review | later | no | no | open | not run |
| S4-R5 | S0-4 | git worktree prune during the probe leads to a refusal (safe) | Claude review | later | no | no | open | not run |
| S4-R6 | S0-4 | A dirty worktree moved by hand: finish forgets it, files stay | Claude review | later | no | no | open | not run |
| S4-R7 | S0-4 | Concurrent start and finish of one story rely on the single-runner lock | Claude review | later | no | no | open | not run |
| S4-R8 | S0-4 | A kill while forgetting a registration leaves a folder in .git | Claude review | later | no | no | open | not run |
| S4-R9 | S0-4 | A url.insteadOf in the host's git config makes push refuse (safe) | Claude review | later: check the host | no | no | open | not run |
| S4-R10 | S0-4 | https push cannot authenticate; hook and record not required; index replace not retried | Claude review | later: decide before the push | no | no | open | not run |
| S5-1 | S0-5 | `..` paths inside a path reach a forbidden root unnoticed | Claude review | fix now | yes (d28937b) | yes | pass; reviewer approved | not run |
| S5-2 | S0-5 | The repository and work folder count as forbidden roots | Claude review | fix now | yes (d28937b) | yes | pass; reviewer approved | not run |
| S5-3 | S0-5 | Common secrets reach the transcript | Claude review | fix now | yes (c35328e) | yes | pass | not run |
| S5-4 | S0-5 | Files that were there before a run count as its changes | Claude review | fix now | yes (c35328e) | yes | pass | not run |
| S5-5 | S0-5 | A tracked file below a tool folder can be edited unnoticed | Claude review | fix now | yes (c35328e) | yes | pass | not run |
| S5-6 | S0-5 | The before-state is lost when a run dies; tampering is then trusted | Claude review | fix now | yes (d28937b) | yes | pass; reviewer approved | not run |
| S5-7 | S0-5 | The forbidden-path scan is cubic | Claude review | fix now | yes (c35328e) | yes | pass | not run |
| S5-8 | S0-5 | Tests that do not test their criterion | Claude review | fix now | yes (ccc2ce1) | yes, by reading | pass; reviewer approved | not run |
| S5-9 | S0-5 | A killed run without tampering is blocked instead of resumed | tests | fix now | yes (d28937b) | yes | pass; reviewer approved | not run |
| S5-N1 | S0-5 | The index is compared byte for byte; a plain git status by the agent is a violation | Claude review | later: matters for S0-6 | yes (d28937b) | yes | pass | not run |
| S5-N2 | S0-5 | Output over 4 MiB ends a run; a row after the result or a blank line is an error | Claude review | later | no | no | open | not run |
| S5-N3 | S0-5 | Leftover edits of a timed-out run are committed by the next (needs the S0-10 reset) | Claude review | S0-10 | yes (S0-10) | yes | pass: tests/loop/test_loop_retries.py::test_leftovers_of_a_timed_out_run_are_reset_and_never_committed and the killed-run resume tests in tests/agents/test_claude_recheck.py | not run |
| S5-N4 | S0-5 | An ignored file inside touches is dropped silently | Claude review | later | no | no | open | not run |
| S5-N5 | S0-5 | CLI options to consider: --restricted, --no-session-persistence | Claude review | later: before the live run | yes (b592f6b, merged c0d8a3f) | yes | Claude runs with --restricted and --no-session-persistence; a read outside the worktree is denied live; Claude approved | not run |
| S2-N1 | S0-2 | Folder load returns tickets by file name, not in saved order | Claude review | later | no | no | open | not run |
| S2-N2 | S0-2 | A save path ending in .yml becomes a folder | Claude review | later | no | no | open | not run |
| S2-N3 | S0-2 | touches accept absolute or `..` paths | Claude review | later | yes (PR on claude/project-thread-oy50wh) | yes | pass: tests/tickets/test_ticket_hardening.py | not run |
| S2-N4 | S0-2 | int() accepts +3, 3_0 and Unicode digits | Claude review | later | yes (PR on claude/project-thread-oy50wh) | yes | pass: tests/tickets/test_ticket_hardening.py | not run |
| S2-N5 | S0-2 | Only the first error per CSV row is reported | Claude review | later | no | no | open | not run |
| S2-N6 | S0-2 | A folder save is not atomic as a whole | Claude review | later | no | no | open | not run |
| S2-N7 | S0-2 | 15 re-export blocks (cosmetic) | Claude review | later | no | no | open | not run |
| S2-N8 | S0-2 | The importer leaves the output path to the caller | Claude review | later | no | no | open | not run |
| S3-N1 | S0-3 | Stale child_pid is carried forward | Claude review | later | no | no | open | not run |
| S3-N2 | S0-3 | Child stop on resume is not in the store (done in S0-5) | Claude review | later | no | no | open | not run |
| S3-N3 | S0-3 | An unsafe stem raises ValueError in unfinished() | Claude review | later | no | no | open | not run |
| S3-N4 | S0-3 | Names are case-insensitive on Windows | Claude review | later | no | no | open | not run |
| S3-N5 | S0-3 | No directory fsync | Claude review | later | no | no | open | not run |
| S3-N6 | S0-3 | No check of where state_dir lies | Claude review | later | no | no | open | not run |
| S7-N1 | S0-7 | Uses a private helper of S0-4; a rename would hang on Windows | Claude review | later: before S0-10 | no | no | open | not run |
| S7-N2 | S0-7 | Some publish refusals have no test | Claude review | later | no | no | open | not run |
| S7-N3 | S0-7 | The existing-PR guard has no test | Claude review | later | no | no | open | not run |
| S7-N4 | S0-7 | Some text escapes have no test | Claude review | later | no | no | open | not run |
| S7-N5 | S0-7 | Output of gh on stderr with exit 0 is an error, untested | Claude review | later | no | no | open | not run |
| S7-N6 | S0-7 | Real wording of a draft refusal unknown until the live run | Claude review | later | no | no | open | not run |
| S7-N7 | S0-7 | gh create, edit and sign-in need the live run | Claude review | later | no | no | open | not run |
| S7-N8 | S0-7 | 100 or more comments is an error; legacy statuses not read | Claude review | later | no | no | open | not run |
| S7-N9 | S0-7 | Comment markers have no author check | Claude review | later | no | no | open | not run |
| S7-N10 | S0-7 | A fork PR with the same branch name would be found | Claude review | later | no | no | open | not run |
| S7-N11 | S0-7 | Small points: checkbox reset, no lock in LocalPrHost, project match, titles show entities | Claude review | later | no | no | open | not run |
| B13 | S0-1 | Clean CI run and the red canary on GitHub | plan | P1 gate | no | no | open | not run |
| UB | S0-1 | Ubuntu 24.04 CI run | plan | P1 gate | no | no | open | not run |
| Z5 | S0-1c | A failing test elsewhere in the file drops the finding that names a swallowed failure (the report is red anyway) | Codex review | waits for Freddie | no | no | listed on Freddie's word; fix after Linnake's first run | not run |
| Z6 | S0-1c | tearDown patched away in setUp and restored before the check goes unnoticed | Codex review | waits for Freddie | no | no | listed on Freddie's word; fix after Linnake's first run | not run |
| Z7 | S0-1c | False alarm: an autouse fixture that uses addCleanup on a TestCase is reported (regression of attempt 2) | Codex review | waits for Freddie | no | no | listed on Freddie's word; fix after Linnake's first run | not run |
| Z8 | S0-1c | Linux: doctests behind a tracked symbolic link are not inventoried | Codex review | waits for Freddie | no | no | listed on Freddie's word; fix after Linnake's first run | not run |
| Z9 | S0-1c | False alarm: a prose text file in a configured encoding other than UTF-8 | Codex review | waits for Freddie | no | no | listed on Freddie's word; fix after Linnake's first run | not run |
| Z10 | S0-1c | python_functions = check_*: a check_ method of a unittest class is overlooked | Codex review | waits for Freddie | no | no | listed on Freddie's word; fix after Linnake's first run | not run |
| S4-8 | S0-4 | Finish refuses (safe) when a local git clone lies below .tmp, because its files are hard-linked | Claude review | waits for Freddie | no | no | listed on Freddie's word; fix before the factory builds its own tickets | not run |
| S4-9 | S0-4 | Start refuses (safe) after a kill within the first instants that leaves an empty lock or .git file; the empty lock is a step back from attempt 4 | Claude review | waits for Freddie | no | no | listed on Freddie's word | not run |
| S4-10 | S0-4 | Refusal messages for a folder that is not a story worktree are less specific | Claude review | later | no | no | open | not run |
| S5-10 | S0-5 | Files left by a killed run are committed by the next run although nothing scanned what the killed run read | Claude review | fix now | yes (d28937b) | yes | pass; reviewer approved | not run |
| S5-11 | S0-5 | After the reset that job-state.md prescribes, a killed run with an ordinary edit is blocked (index compared byte for byte) | Claude review | fix now | yes (d28937b) | yes | pass; reviewer approved | not run |
| S5-12 | S0-5 | The new path scan misses forbidden paths with blanks, brackets, file:// and other prefixes; the allowed-root exception can be stepped around | Claude review | fix now | yes (d28937b) | yes | 53 of 56 forms caught; 3 left in S5-N13 | not run |
| S5-N6 | S0-5 | Host dying between its commit and clearing the before-state blocks the job (safe) | Claude review | S0-10 | no | no | open | not run |
| S5-N7 | S0-5 | A recovery violation writes an empty transcript over an earlier one of the same attempt and role | Claude review | later | no | no | open | not run |
| S5-N8 | S0-5 | Some secret shapes stay readable (refreshToken, clientSecret, secretAccessKey, password=P@..., const token: string) | Claude review | later: before the live run | yes (b592f6b, merged c0d8a3f) | yes | camelCase, punctuated, quoted, typed and base64-padded shapes hidden; linear on 100 KB; Claude approved after 2 change requests | not run |
| S5-N9 | S0-5 | A very large node_modules may exceed the snapshot limit; a nested repository reports corrupt (safe) | Claude review | later | no | no | open | not run |
| S5-N10 | S0-5 | Before-state deleted or rewritten by an agent that reaches state_dir and kills the host is not noticed | Claude review | later | no | no | open | not run |
| S8-R1 | S0-8 | Publish ignores the host's autocrlf; a repository without eol attributes looks modified and is refused (safe) | Claude review | before Linnake | no | no | open | not run |
| S8-R2 | S0-8 | A build requirement whose marker is false here does not register its extras | Claude review | later | no | no | open | not run |
| S8-R3 | S0-8 | Nested extras are compared by name only (hand-edited lock), a bad licence could hide there | Claude review | before P1 gate (reviewer's advice) | yes (b95a003) | yes | pass; reviewer approved | not run |
| S8-R4 | S0-8 | A few more silencing spellings are not found; two prose comments are | Claude review | later | no | no | open | not run |
| S8-R5 | S0-8 | Test folders clash when named together on one pytest command line | Claude review | later | no | no | open | not run |
| S9-N1 | S0-9 | A CHANGES verdict with a failed criterion blocks the job instead of sending the story back (follows the contract text) | Claude review | before the live run | yes (b95a003) | yes | pass; reviewer approved | not run |
| S9-N2 | S0-9 | built_by is taken from the caller, not the job record; S0-10 must pass the job's | Claude review | S0-10 | yes (S0-10 attempt 1) | yes, by review | pass | not run |
| S9-N3 | S0-9 | The job's gated head is not compared with the PR head; the caller must | Claude review | S0-10 | yes (S0-10 attempt 1) | yes, by review | pass | not run |
| S9-N4 | S0-9 | Verdict cache is a separate file: a torn one blocks for good, it outlives a human reset, a hand-written one is trusted | Claude review | later | no | no | open | not run |
| S9-N5 | S0-9 | An APPROVE comment can stay on the PR while the job is blocked (the job decides) | Claude review | later | no | no | open | not run |
| S9-N6 | S0-9 | Marker comments posted by someone else block or are edited (never approve) | Claude review | later | no | no | open | not run |
| S9-N7 | S0-9 | Standing rules in the reviewer prompt come from the PR head's AGENTS.md; in Linnake that is the product's file | Claude review | before Linnake | no | no | open | not run |
| S9-N8 | S0-9 | The worktree snapshot does not see tool folders or .git internals | Claude review | later | no | no | open | not run |
| S9-N9 | S0-9 | Live models often wrap JSON in a code fence: expect retries | Claude review | before the live run | yes (b95a003) | yes | pass; reviewer approved | not run |
| S9-N10 | S0-9 | Minor: risk None at T3, private helpers through vars(), no directory fsync | Claude review | later | no | no | open | not run |
| S5-T1 | S0-5 | Two test faults: setup commit counted, token alphabet had a dash | retest | fix now | yes (0625008) | yes | pass (9/9) | not run |
| S5-N11 | S0-5 | A killed run's output is never scanned; an ignored file in .tmp survives the reset and a next run could copy it in | Claude review | before Linnake | no | no | open | not run |
| S5-N12 | S0-5 | Resume needs a precise restore: ignored files in touches, clean -fdx, or an earlier failed run's edit block it (safe); S0-10 must reset before every attempt | Claude review | S0-10 | yes (S0-10 resets before every attempt) | yes, by review | pass | not run |
| S5-N13 | S0-5 | Missed: prose path with blanks after an allowed root, vscode:// and foo://bar; prefixes, a trailing ? | Claude review | later | no | no | open | not run |
| S5-N14 | S0-5 | Every run hashes all tracked files twice; measure on a large product repo | Claude review | later | no | no | open | not run |
| S10-1 | S0-10 | After a person unblocks a story the loop re-enters BUILDING without a reason (job store refuses) | tests | fix now | yes (f81b522) | yes | pass on Windows and Linux | not run |
| S10-2 | S0-10 | The killed-build test failed once under load and passes alone (timing) | tests | fix now | yes (f81b522, test fault) | yes | pass on Windows and Linux | not run |
| S10-3 | S0-10 | Linux: a restarted loop leaves the killed build's child running (Windows hid it) | retest | fix now | yes (attempt 3) | yes | pass on Linux (62 tests) | not run |
| S10-4 | S0-10 | A restart after a kill between rate-limited writer receipts can loop forever | Claude review | fix now | yes (4e7113c) | yes | pass; reviewer approved | not run |
| S10-5 | S0-10 | After a person unblocks a story the reset throws away the person's commit and edits | Claude review | fix now | yes (4e7113c) | yes | pass; reviewer approved | not run |
| S10-N1 | S0-10 | The test writer's vendor is left out of built_by; a writer that edits src gets no other-vendor review | Claude review | before Linnake | no | no | open | not run |
| S10-N4 | S0-10 | Plan usage comes only from CLI flags; without them no 80% pause | Claude review | later | no | no | open | not run |
| S10-N5 | S0-10 | CLI: GitHub only, CI none waits forever, needs a LocalPrHost entry for the local live run, --tickets defaults to the whole backlog | Claude review | before the live run | partly (b95a003): local mode fixed; GitHub mode still waits on CI none | yes | pass; reviewer approved | not run |
| S10-N6 | S0-10 | Ledger truncates a last row without a newline instead of refusing | Claude review | later | no | no | open | not run |
| S10-N7 | S0-10 | Kill points miss the test writer, a running review and the gap between receipt and state | Claude review | later | no | no | open | not run |
| S10-N8 | S0-10 | A runner exception other than AgentError blocks with no ledger row | Claude review | later | no | no | open | not run |
| S10-N9 | S0-10 | Unblocking a story blocked in review runs writer and build again (costs an attempt) | Claude review | later | no | no | open | not run |
| S10-N10 | S0-10 | A child that is no group leader is killed alone; its descendants may survive | Claude review | later | no | no | open | not run |
| S10-N12 | S0-10 | A test-writer failure blocks at once with no same-tier retry (stricter, safe) | Claude review | later | no | no | open | not run |
| S6-T1 | S0-6 | Sandbox test matched the pytest-named worktree path (test fault) | retest | fix now | yes (7843af6) | yes | pass | not run |
| S10-R1 | S0-10 | Unblocking needs a hand-cleaned worktree: build caches and the blocked run's leftovers block it (safe) | Claude review | before Linnake | no | no | open | not run |
| S10-R3 | S0-10 | A rate-limit receipt replayed after a kill blocks instead of falling back (safe) | Claude review | later | no | no | open | not run |
| S10-R4 | S0-10 | A person's adopted commits are reviewed only by the other vendor of the recorded builders | Claude review | later | no | no | open | not run |
| S6-B1 | S0-6 | Codex loads user and project execpolicy rules; on this PC they allow curl and web requests outside the sandbox | Claude review | fix now | yes (81bd352) | yes | pass; reviewer approved | not run |
| S6-H1 | P1 harness | The orchestrator's own Codex runs lacked --ignore-rules all day; logs checked: no network command ran | orchestrator | fix now | yes (codex_build.sh) | yes, 1076 commands read | pass | not run |
| S6-H2 | P1 harness | tools/lanes/codex.sh lacks --ignore-rules (outside S0-6's touches) | Claude review | before the live run | yes (b95a003) | yes | pass; reviewer approved | not run |
| S6-N1 | S0-6 | The prohibited-command check is a deny-list with easy misses (defence in depth) | Claude review | later | no | no | open | not run |
| S6-N2 | S0-6 | A usage-limit message only in a top-level error or on stderr is not RATE_LIMITED | Claude review | before the live run | yes (b95a003) | yes | pass; reviewer approved | not run |
| S6-N3 | S0-6 | A stray non-JSON line still ends OK | Claude review | later | no | no | open | not run |
| S6-N4 | S0-6 | Codex still reads the user's AGENTS.md under CODEX_HOME; a factory-only CODEX_HOME would avoid it | Claude review | before Linnake | no | no | open | not run |
| S6-N6 | S0-6 | A fallback to the other vendor in the same attempt overwrites the transcript | Claude review | later | no | no | open | not run |
| RG-1 | P1 regression | In one full run 52 test files fail to load: they import shared helpers as conftest, and three test folders have their own conftest | full regression | fix now | yes (0a468a9) | yes | 3456 collected; Codex approved | not run |
| RG-2 | P1 regression | 13 silencing comments in older test files (noqa, type: ignore) break the standing rule; the S0-8 check now finds them | full regression | fix now | yes (0a468a9) | yes | no directive left; Codex approved | not run |
| RG-3 | P1 regression | The factory's own empty .gitleaksignore is flagged as an added ignore file although it ignores nothing | full regression | fix now | yes (b95a003) | yes | pass; reviewer approved | not run |
| PF-T1 | P1-fix | Nested-extras fixture lacked the Provides-Extra line every real dist has (test fault) | retest | fix now | yes (P1-fix) | yes | pass (5/5 on both) | not run |
| PF-N1 | P1-fix | An extra is proved empty only if the dependency has no requirements at all; real locks can be refused (safe) | orchestrator | later | no | no | open | not run |
| PF-N2 | P1-fix | tests/loop always-failing [red_gates] failed once in a full Linux folder run, passes alone (timing) | retest | full regression | n/a (no fault found) | yes | not reproduced: tests/loop passes in Linux regression 2 and in the quiet Windows folder run (59) | not run |
| PF-N3 | P1-fix | In local mode a project without a GitHub repo falls back to the factory gate profile (only grithstow_factory allowed today) | Claude review | before Linnake | yes (0e8aa1a) | yes | pass: no default profile; run G gated livescratch as local/livescratch with its own profile | not run |
| RG-4 | P1 regression | 14 Windows gate tests failed in the fixer's run of R-fix (snapshot sources, startup files, forbidden-source tree); Linux passed all 2111; run was in an unclean, busy folder | fixer run | confirm in regression 2 | n/a (no fault found) | yes | not reproduced: tests/gates 2123 passed on Windows in a clean, quiet folder (b592f6b) | not run |
| RG-5 | P1 harness | R-fix was merged without its five Windows gates (orchestrator's slip); covered by regression 2 | orchestrator | confirm in regression 2 | n/a (no code) | yes | regression 2 at 15c2c19: lint, types, secrets, licenses, forbidden_source all pass on Windows | not run |
| RG-6 | P1 regression | The Windows tests gate hit its 3-hour cap (10,804 s) on the full factory suite in regression 2 and kept no pytest output, so no test result exists; the run overlapped other Windows work | full regression | rerun per folder; fix after timing data | n/a (process) | yes | no hang: the serial Windows suite takes 4 h 50 min (gates 99 min, agents 79, worktrees 42, loop 30); factory Windows regressions run per folder | not run |
| RG-7 | P1 regression | Windows in-use test copies cmd.exe into the worktree as tool.exe; the antivirus on this PC now kills the renamed copy (exit 255) and deletes it, so the test fails or finish finds nothing in use | full regression | fix now | yes (dcc0b2c) | yes | Windows 7/7 three runs, Linux 7/7; Codex approved | not run |
| RG-8 | P1 regression | On a timeout the tests gate keeps none of pytest's output, so a slow run leaves no result at all | full regression | later: before Linnake | no | no | open | not run |
| LR-N1 | LR-fix | Redaction still misses SECRET_KEY- and privateKey-style names | Claude review | later: before Linnake | no | no | open | not run |
| LR-N2 | LR-fix | A quoted literal default after a code expression on the same line can still be redacted or kept wrongly | Claude review | later: before Linnake | no | no | open | not run |
| LR-N3 | LR-fix | Redaction misses api followed by two spaces then key | Claude review | later: before Linnake | no | no | open | not run |
| LR-N4 | LR-fix | --restricted may refuse headless edits to settings, git or tool-config files; watch for it in the live run | Claude review | watch in the live run | n/a | yes | not seen: no refusal of a headless edit in runs F and G | not run |
| LV-1 | S0-10 live run | In P1 the CLI runs only the factory project, and its GitHub name is pinned in code, so a scratch product is gated as the factory: forbidden_source applies factory-only checks (14 bootstrap denylist rows, exemptions) and fails on any product tree (D-1: tests 28 pass, 100% coverage, boundary pass, forbidden_source fail) | live run | fix now (blocks S0-10) | yes (0e8aa1a) | yes | pass | not run |
| LV-2 | S0-10 live run | A policy block records only 'The agent violated run policy.'; the specific violation (here an unexpected .ruff_cache file) is not saved anywhere | live run | fix now if small, else before Linnake | yes (0e8aa1a) | yes | pass | not run |
| LV-3 | S0-10 live run | After a policy violation the runner blocks the job, then the loop blocks it again; the store raises IllegalTransitionError (blocked to blocked), which the loop does not catch, so the invocation dies and the CLI prints only 'Could not run Grithstow safely.' | live run | fix now | yes (0e8aa1a) | yes | pass | not run |
| LV-4 | S0-10 live run | The change check lists untracked files including git-ignored ones, so a cache a builder's own lint or test run writes (D-3: .ruff_cache at 17:53:29) is an 'unexpected change' and blocks the build: a false positive on routine work | live run | fix now (blocks S0-10) | yes (0e8aa1a) | yes | pass | not run |
| LV-5 | S0-10 live run | Codex builders found no gate tools in the worktree and searched Anaconda, the npm cache and other home folders for pytest and pyright; D-1 used 383k input tokens for a slugify | live run | later: before Linnake | no | no | open | not run |
| LV-6 | S0-10 live run | Evidence for S6-N4: despite --ignore-user-config both Codex builders read a skill file from the user's home (~/.agents/skills) and followed it | live run | later: before Linnake | no | no | open | not run |
| LV-7 | S0-10 live run | Loop ledger rows use tier aliases (haiku, sonnet) instead of model IDs and unrounded minutes; the test writer's commit is titled 'Implement story' | live run | later: before Linnake | no | no | open | not run |
| LV-8 | S0-10 live run | Claude agents start with the user's slash commands and skills listed (init event), like S6-N4 for Codex | live run | later: before Linnake | no | no | open | not run |
| LV-9 | S0-10 live run | Run B: the Claude builder took 31 s, so the kill landed in gating; the restart resumed gating with no second build and no surviving process. A kill during the build itself is still to show in the final run | live run | final live run | n/a | yes | run F: kill 25 s into F-1's Codex build; the Codex child died with the factory's job object; the restart stopped the orphan and ran a clean attempt 2: pass | not run |
| LV-10 | S0-10 live run | D-2 lint gate: the test writer's test uses pytest.raises(ValueError) without match (PT011); a gate finding in a test file blocks rather than going back | live run | check in the final run | n/a | yes | not reproduced: in run F, lint findings in tests (PT011, RUF043) sent F-2 and F-3 back to the builder | not run |
| LV-11 | S0-10 live run | StoryPrOpener.publish expects the gate report's project to equal the worktree's project key (e.g. linnake) for a product, while the CLI gates it as fpokrzywa/linnake: a product story could never publish (found by reading the publish path, would hit P2) | orchestrator | fix now (with LV-1) | yes (0e8aa1a) | yes | pass | not run |
| LV-12 | LV-fix | tests/loop under load (Linux, while a review ran pytest on Windows): test_a_person_moving_a_blocked_story_to_ready_lets_it_go_again and the PF-N2 red_gates case failed once each; both pass in a quiet run of the whole folder | host run | note for the gate summary | n/a | partly | quiet rerun: tests/loop all pass | not run |
| LV-13 | LV-fix review 3 | The worktree's .venv and .tmp are excluded from resets and protected, so their contents are never checked: a builder could leave a .pth or patched module in the worktree .venv that a reviewer using it would run. Clean .tmp and check or recreate .venv before review | Claude review | later: before Linnake | no | no | open | not run |
| LV-14 | S0-10 final run F | The reviewer gets no gate results (the prompt has only the ticket, AGENTS.md and the diff), so a criterion that the lint, pyright strict and coverage gates pass is always 'unverified' and the review asks for changes; the builder then correctly changes nothing (no_change counts as a failed run) and F-1, F-2 and F-3 all blocked at attempt 4 | live run | fix now | yes (37ab7d3) | yes | pass | not run |
| LV-15 | S0-10 final run F | Forbidden-root detection is off for everything under work_root (allowed roots include work_root and are checked first), and the state folder is never forbidden; for a product project S:/Development_2026 is not forbidden either. Run F's Codex builders listed S:/, searched S:/grithstow, read orchestrator-tools scripts and state receipts, and tried the main repo's .venv (denied by the sandbox), none flagged. Factory project roots still flag S:/Development_2026 (synthetic check), so P1 is unaffected | live run | later: before Linnake (blocker) | no | no | open | not run |
| LV-16 | S0-10 final run F | A builder that changes nothing after a review is recorded only as 'Builder run failed.', which hides that the builder found nothing to change | live run | fix now (with LV-14) if one line, else later | yes (37ab7d3) | yes | pass | not run |
| LV-17 | S0-10 final run F | Loop ledger rows for reviewers record 0.0 minutes (the reviews took about a minute each) | live run | later: before Linnake | no | no | open | not run |
| RV-N1 | RV-fix review | An unknown gate name in the report raises KeyError in the review prompt (it fails safe as 'Could not complete the review.'); no test covers it, and a named block reason would be clearer. No test covers a saved verdict with the gate report missing either | Claude review | later: before Linnake | no | no | open | not run |
| RV-N2 | RV-fix review | The reviewer itself accepts a gate report that did not pass (only the loop refuses one), and the review-time check does not compare base_sha or blocked_reasons as publishing does | Claude review | later: before Linnake | no | no | open | not run |
| RV-N3 | RV-fix review | The gate section follows the ticket text with no delimiter, so ticket text could imitate it; wrap it with the nonce | Claude review | later: before Linnake | no | no | open | not run |
| RV-N4 | RV-fix review | The reviewer's verdict cache is keyed on head, PR, vendors and criteria, not on the gate report: a story re-reviewed at the same head reuses an older verdict made without gate results | Claude review | later: before Linnake | no | no | open | not run |
| NH-N1 | NH-fix review | In the reviewer, parse_denylist can raise GateError, and the run loop does not catch it around review(); the gate errors first on the same file, so it fails closed, but the block reason is not named | Claude review | later: before Linnake | no | no | open | not run |
| NH-N2 | NH-fix review | A null forbidden_sources with digests present passes the gate but makes the reviewer raise PrError (the edge was there before NH-fix) | Claude review | later: before Linnake | no | no | open | not run |
| NH-N3 | NH-fix review | No comment_body test puts a barred word in a ticket criterion; the cached-verdict test could also assert the second runner was never called | Claude review | later: before Linnake | no | no | open | not run |
| NH-N4 | NH-fix Windows run | test_only_the_added_line_is_reported_for_every_pair_of_encodings has a 300 s gate limit and took 248 s on a quiet machine; under load it times out at both 0879f20 (411 s) and 0e1c3db (401 s), so it is not caused by NH-fix. Raise the limit or split the 100 files | Orchestrator | later: before Linnake | no | no | open | not run |
| CI-1 | P1 gate CI | The first GitHub CI run of phase/p1 (PR 1) failed the tests gate with tests.skipped: 3723 passed, 2 skipped. The two cases of test_ac9_a_case_variant_of_a_cache_name_is_a_violation were marked to skip off Windows | GitHub CI | fix now | yes (c63c6b8) | yes | Windows 2/2, Linux file 7 passed 0 skipped; Codex approved | not run |
| CI-N1 | CI-fix review | test_lv_fix_cache_hardening.py still skips its link test when the host cannot make a symlink or junction; that skip would block the gate on such a host (not seen on GitHub CI) | Codex review | later | no | no | open | not run |
| CV-1 | P1 gate CI | The second CI run of PR 1 (b2dbc4d) failed the tests gate with tests.coverage_new: 3725 passed, 0 skipped, but against main (a README only) every source file is new and needs 80% on its own; 13 are below on Linux (container run of phase/p1: total 77.13%). Linux-reachable: __main__ 71.9, agents/baseline 75.0, agents/environment 74.5, gates/collected 73.1, gates/decoding 61.3, gates/environment 77.8, gates/tools 73.0, prs/gh 77.9, worktrees/cleanup 56.7. Windows-only or child-process code Linux CI cannot count: agents/windows 21.7, worktrees/process 48.1, gates/pytest_record 0.0 (runs inside the child pytest), gates/__main__ 0.0 (2 lines, run as a child). The per-file rule never completed on a factory story: story gate runs left out the tests gate and the Windows tests-gate runs timed out | GitHub CI | P1 gate | partly (CV-fix, b50021f): nine files lifted; four accepted for this PR on Freddie's word | yes | Linux full suite at 2074237: 4084 passed, 4 failed (the known uv tests), total 82.31%; the nine files 92-100%; still under 80%: agents/windows 21.7, worktrees/process 48.1, gates/pytest_record 0.0, gates/__main__ 0.0 (accepted). Windows: the 14 new files 362 passed; Codex approved after one round | not run |
| CV-2 | CV-fix | Coverage of Windows-only code (agents/windows.py, worktrees/process.py) and of code that runs only in child processes (gates/pytest_record.py, gates/__main__.py) is not counted by Linux CI; accepted for PR 1 only. Count child processes in the tests gate and add a Windows coverage job, combined with Linux | Orchestrator | later: before Linnake | no | no | open | not run |
| CV-N1 | CV-fix review | The os.access writability check in tests/gates/test_cv_fix_environment.py passes for a privileged Linux user whatever the mode; the retry-count and content assertions still test the failure path | Codex review | later | no | no | open | not run |

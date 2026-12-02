GATE P1: Stage 0 core (v0a)
Ask: merge phase/p1 into main? Reply APPROVE P1 or REJECT + one line

What changed:
- Bootstrap file set, sub-agent files, lane scripts and the P1 tickets.
- Core: ticket importer, job state with resume, worktree runner, Claude and Codex adapters, PR opener, gate runner (lint, types, tests, secrets, licenses, forbidden source, boundary), cross-vendor review and a single-lane run loop.
- Live-run fixes: product projects run only with --pr-local and are gated under their own name (local/<key> until a GitHub repo is approved); tool caches are off in agent runs; a policy block names the broken rule (LV-fix).
- The reviewer now gets the factory's own gate results for the exact head it reviews (RV-fix).
- A third barred source is held only as a SHA-256 digest in config/denylist.yaml; the forbidden-source gate, the weakening check and the review redaction match it by digest. AGENTS.md and the build prompts name 3C Publications LLC as the owner of Grithstow Factory and Linnake (NH-fix).

Stories: 10/10 done (28/28 pts), plus fix stories R-fix, P1-fix, LR-fix, RG-fix, LV-fix, RV-fix, NH-fix, CI-fix, CV-fix. Blocked: none.
Tests: Linux full suite at 2074237 (CV-fix head; later commits are records only): 4,084 passed, 0 skipped, 4 failed. The 4 need uv, which the offline container lacks; they pass on Windows (decision 2026-11-25). Windows: regression 2 per folder 3,576 passed (one antivirus test fixed in RG-fix), then LV-fix, RV-fix and NH-fix changed folders all passed (NH-fix: canaries 27, review 80, forbidden source 29, digests 46, redaction 11, and every gates test file run one by one), except NH-N4, a timing test that also times out on the code before NH-fix when the machine is loaded. Coverage: the per-file rule (80% for new files, no drop) never completed on a factory story: story gate runs left out the tests gate and the Windows tests-gate runs timed out. Against main every file is new and must reach 80%. CV-fix added tests: whole suite 77% -> 82% on Linux, nine files now 92-100%. Accepted for this PR on Freddie's word (2026-12-02), so the CI tests gate stays red on exactly these four: agents/windows.py 22% and worktrees/process.py 48% (Windows-only code), gates/pytest_record.py and gates/__main__.py 0% (run only in child processes, not counted); ticket CV-2 fixes the measurement before Linnake.
Gates: lint, types, secrets, licenses, forbidden-source: all green at b9e96ae against main (8a263b4); tests: green as above; GitHub CI, first run on this PR: lint, types, secrets, licenses and forbidden source green, tests 3,723 passed (the uv tests pass there) but 2 skipped, which the gate refuses; CI-fix makes that Windows-only test run on every platform.
Accepted on Freddie's instruction of 2026-11-28: against the NH-fix base (0879f20) the forbidden-source gate reports eight denylist.weakened findings, "exemption 1 of 8 was added" to "exemption 8 of 8 was added". They are the 8 line exemptions re-hashed when the barred name left AGENTS.md, ORCHESTRATOR.md, the build prompts, QA_GATES and the word list (14 exemptions before, 8 now). Against main the gate is green (DECISIONS.md 2026-11-28).
Cross-review: 19 merged stories reviewed by the other vendor. Open findings: 125, see docs/ISSUES.md. None blocks P1, with these to know:
- Partly fixed, remainder deferred on Freddie's word: Y6, Y7, Z1-Z4 (gate-evasion edge cases; rest in Z5-Z10) and S4-1 (rest in S4-8, S4-9). These were accepted before the live runs.
- Open, fails safe: S5-N6 (a host dying between its commit and clearing the before-state blocks the job).
- Seen in test runs: LV-12 (two loop tests failed once each under load; seen again once in RV-fix; they pass in quiet reruns), RG-8 (a timed-out tests gate keeps no pytest output) and NH-N4 (a 100-file encoding test near its 300 s limit times out under load).
- NH-fix reviewer notes NH-N1 to NH-N3 are for before Linnake.
- After the push: B13, UB, and the live tests of S0-7 and S0-9.

Exit criteria:
- All S0 criteria pass: PASS locally (STATUS.md, docs/ISSUES.md); the live tests of S0-7 and S0-9 need GitHub and run after the push.
- Canaries blocked (fake secret, CC-BY-NC dependency, barred-name import): PASS locally (tests/canaries 27/27 on Windows at ba99440, again at 5432290 after NH-fix); the red canary on GitHub is B13, after the push.
- A killed run resumes: PASS, live run G (DECISIONS.md 2026-11-27): factory killed 30 s into a Codex build, the agent died with it, the restart stopped the orphan and rebuilt.
- The run loop takes 3 dummy tickets to reviewed PRs with no human input: PASS, live run G: G-1 to G-3 approved by Claude, nobody touched the run.
- CI green: PENDING on this PR; after CI-fix and CV-fix the only expected red is the tests gate on the four accepted coverage files (see Coverage). This CI runs on Ubuntu 24.04 (UB); B13's red canary needs its own canary PR after this one.
- Spend log exists: PASS, ledger/spend-P1.csv (187 rows).

Routing (first pass, from the spend log):
- Factory stories (17 built): test-writer 17/17, fixer 4/4, builder 7/17 (41%, T3 first), reviewer approved first time 15/19; escalations 9.
- Live-run dummy stories (9, deliberate kills excluded): builder 7/9, test-writer 9/9; their blocks in runs A, B and F came from factory defects (LV-1, LV-4, LV-14), not agent quality. Run G alone: builder 2/3, reviewer 3/3.
Rule triggers on the factory stories: builder up a tier (41% < 70%), test-writer down a tier (100% over 17). Proposal: keep builder at T3 for now, because most first-pass failures were findings the sandboxed builder could not run tools to see (LV-5); fix that first and recheck. Move test-writer to T2 for LOW and MEDIUM risk (the loop already uses T2); keep T3 for HIGH.
Spend: plan usage was not recorded per row; no lane hit a pause. Spark hours 0 (unavailable). Extra dollars 0.

Decisions to know:
1. Local-only until this gate: no GitHub push so far; PRs and verdicts were local files (Freddie, 2026-11-25).
2. Product projects: --pr-local only in P1, gated under their own name with an explicit gates.yaml profile; no fallback profile (LV-fix).
3. NH-fix: the third barred source is held only as a digest, and phase/p1 is squashed into one commit at the push, so the GitHub history never contains its name; the full history stays in the local bare repo (Freddie, 2026-11-28).

Risks:
1. LV-15: the forbidden-root check is off for paths under the work folder, and the state folder is never forbidden; for a product project S:\Development_2026 is not forbidden. The factory project still flags it. Blocker before Linnake.
2. LV-5: sandboxed Codex builders cannot run the project's Python, so they search the disk for tools and miss lint findings. This costs attempts and drives risk 1.
3. GitHub CI has never run this branch; the first run may show CI-only failures (B13, UB).

Freddie's time needed: about 10 minutes. Visibility, author address, squash and G4 are answered (DECISIONS.md 2026-12-01); check CI on this PR and merge. This PR is phase/p1 squashed into one commit on main.

🤖 Generated with [Claude Code](https://claude.com/claude-code)

# AGENTS.md - Grithstow Factory

Grithstow Factory is Freddie's internal multi-agent build tool. It is never sold or shipped. Linnake is its first project. Grithstow Factory and Linnake are products of 3C Publications LLC. Freddie talks only to the orchestrator.

## Standing rules
- Never import, copy, port, or derive code, prompts, data, or designs from SETH, FDE, truss_harness, or the further barred source held as a digest in config/denylist.yaml. If anything looks like it came from them, stop that story, mark it BLOCKED, and log it in DECISIONS.md.
- No CC-BY-NC or other non-commercial licensed code, models, datasets, or packages anywhere. Allowed: MIT, Apache-2.0, BSD, ISC, MPL-2.0, PSF; LGPL only as a separate tool. GPLv3 (for example zazencodes Software Factory v2) is allowed only inside fpokrzywa/grithstow-factory, which is internal and never shipped.
- Factory code never goes into fpokrzywa/linnake. In Linnake, agents only push story branches and open PRs; they never merge there and never add factory files, workflows, or scripts.
- fpokrzywa/modelforge is read-only reference. Never push to it.
- No secrets in any repo, ticket, transcript, log, or PR. Credentials come only from the environment or the OS keychain. gitleaks must pass on every PR.
- Spend ceiling: only Freddie's existing Claude and ChatGPT subscriptions and the DGX Spark. No API keys, pay-per-token usage, paid cloud tasks beyond the plan, cloud GPUs, or new paid services unless config/spend.yaml records Freddie's approval (gate G3). Pause a lane at 80% of any plan limit and route to the others.
- Never push to main. Story branches merge only into phase/pN after every gate passes and a different-vendor reviewer approves. Only Freddie merges phase/pN into main.
- Never ask Freddie questions mid-phase. Choose the safest reasonable option, log it in DECISIONS.md (date, story, decision, why, how to reverse), and keep going.

## Agents
Orchestrator (lead), planner, builder, test writer, lint/docs/small fixes, cross-vendor reviewer, QA/security gate runner, integrator. Routing, fallbacks and escalation: ORCHESTRATOR.md and config/routing.yaml. No model approves its own code; T0 tools decide pass or fail.

## Branches
story/<ID> -> PR into phase/pN -> (Freddie) -> main. Never push to main. Releases are tags on main; the running factory uses the latest approved tag.

## Files you keep current
STATUS.md after every merge; DECISIONS.md for every assumption; ledger/spend-P<n>.csv for every attempt; RECOVERY-<date>.md after any stall.

## Stack
Python 3.12, uv, pytest, ruff, pyright strict, gitleaks, a license allow-list checker, a forbidden-source checker (config/denylist.yaml).

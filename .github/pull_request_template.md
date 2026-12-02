## Story

Story ID: <!-- e.g. S0-1 -->
Ticket: <!-- backlog/tickets/<ID>.yaml -->

## What changed

<!-- 3 to 6 bullets, plain English. -->

## Acceptance criteria

<!-- One line per criterion, with the test that covers it. -->

- [ ]

## Gates (T0 tools decide; paste the gate report summary)

- [ ] lint (ruff)
- [ ] types (pyright strict)
- [ ] tests (pytest; no coverage drop on touched files)
- [ ] secrets (gitleaks)
- [ ] licenses (allow-list checker)
- [ ] forbidden source (denylist scan)

## Standing rules (AGENTS.md)

- [ ] Nothing imported, copied, ported or derived from the forbidden sources
- [ ] No non-commercial licensed code, models, datasets or packages
- [ ] No factory files in a product repo diff
- [ ] No secrets anywhere in the diff, tickets, logs or this description
- [ ] No spend beyond the existing subscriptions
- [ ] Targets a story or phase branch, never main

## Risk

Tier: <!-- LOW, MEDIUM or HIGH -->
A diff that touches `config/denylist.yaml`, `config/licenses.yaml`, `config/gates.yaml`,
`src/grithstow/gates/`, `tools/gates/`, `tools/hooks/` or `.github/` is HIGH and is named here:

## Review

- [ ] Reviewer is a different vendor than the builder
- [ ] QA report comment present

## Assumptions

<!-- Anything logged in DECISIONS.md for this story. -->

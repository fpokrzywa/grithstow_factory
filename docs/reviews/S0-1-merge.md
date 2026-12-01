# PR (local): story/S0-1b into phase/p1

Stories: S0-1, S0-1b, S0-1c attempt 1. Risk HIGH. Merged on Freddie's one-time exception (2026-11-25, "Yes, both", told of Z1-Z4): no approval by the other vendor.

- Gated commit: 1238c47f015ebe09554d0bc5b9d437bd92c88eb6. Six Windows gates passed (1918 tests, coverage 47.81%, run 14:40-15:48). 1918 tests passed on offline Linux.
- After it only DECISIONS.md, STATUS.md, the ledger and docs/reviews changed; the five gates other than tests ran again on the merged head.
- Other-vendor verdict (Codex gpt-6.2-astra): CHANGES (docs/reviews/S0-1c.md). Y1, Y4, Y5 closed. Open: Z1-Z4, being fixed as S0-1c attempt 2, which merges separately with Codex's approval before the P1 gate. Y2, Y3: S0-8.
- Open until the P1 gate: B13 (clean CI run and the red canary), Ubuntu CI.

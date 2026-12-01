# Definition of Done (every story)
- All acceptance criteria pass, each with at least one automated test.
- Tests written by a different model than the code.
- T0 gates green: ruff, pyright strict, pytest (no coverage drop on touched files), gitleaks, license allow-list, forbidden-source scan, product-boundary check.
- Approved by a reviewer from a different vendor than the builder; T1 first-pass review never counts alone.
- QA report comment on the PR.
- Attempts and escalations logged in the spend log; assumptions in DECISIONS.md; STATUS.md updated.

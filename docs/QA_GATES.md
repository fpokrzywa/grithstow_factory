# QA gates (per PR; T0 tools decide)
| Gate | Tool | Blocks on |
|---|---|---|
| Lint and format | ruff | any error |
| Types | pyright strict | any error |
| Tests | pytest + coverage | any failure; coverage drop on touched files |
| Secrets | gitleaks | any finding |
| Licenses | allow-list checker | any non-allow-listed or non-commercial license |
| Forbidden source | denylist scan (imports, paths, comments, dependency names) | SETH, FDE, truss_harness, plus one barred source held as a digest |
| Product boundary | path check on product-repo PRs | any factory file in a product diff |
| Cross-vendor review | reviewer sub-agent or codex review | any blocking finding |
| QA report | qa-reporter | missing report |
Later: ML eval (V1-5), Playwright e2e (V1-6), maturity profiles L0-L3 (V1-7).

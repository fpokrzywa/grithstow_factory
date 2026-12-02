# Forbidden-source scan (S0-1; reused by S0-8)
Terms come from the running factory's `config/denylist.yaml`. Nothing except the exempt lines below spells them; tests build canaries at run time from that file.

## Matching rule (per line, per path, per dependency name)
1. Normalize: NFKC, drop zero-width characters and soft hyphens.
2. Words: maximal runs of letters and digits; everything else (including `_ - . / @`) separates.
3. Compare two word sequences: the words as they are, and the words also split at case changes (`xY` and `XYz`). Case-insensitive. No split between letters and digits.
4. A one-word term matches a word equal to it, or equal to it plus 1 or 2 digits. A term with parts matches its parts in sequence whatever separates them, or joined inside one word.

So a bare module, a dotted or snake_case name, `TermClient`, `term2`, `term-sdk==1.0` and a path or URL part all match. Ordinary words that contain the letters, hex digests and six-digit color codes do not. Glued names (`pyterm`, `termlib`) do not match: that is the limit of a word rule, so the reviewer checks every new dependency by hand. Known false positives (a person's name, a three-letter color code) block; they are never suppressed inline.

## Digest terms

The optional `forbidden_source_digests` list holds 64-character lowercase hexadecimal SHA-256 digests. Hash the UTF-8 bytes of a single word after normalization and casefolding. The gate requires at least one plain term or digest and rejects malformed digest entries without quoting them.

Both word sequences use the same one-word rule for digests. The matcher hashes each word and each candidate formed by removing one or two trailing ASCII digits. Findings number digest entries after the plain terms. Removing a digest weakens the denylist. Replacing a one-word plain term with its digest preserves the rule.

## What is scanned
- Text of every tracked file and every untracked, not ignored file: whole tree in the factory repo, and wherever no base is given. In a product repo with a base: the lines of HEAD's tree that a line diff against the base's tree adds, per encoding; files are matched by path, so a renamed file is new and all its lines are added; untracked files are scanned whole. Imports and comments are covered because every line is. Content comes from the blobs of HEAD. UTF-8, UTF-16 and UTF-32 (with or without a mark) are decoded before anything counts as binary; undecodable text is scanned as Latin-1, not skipped; only data that is not UTF-8, has NUL bytes and is not nearly all plain ASCII is binary, and even that is read as UTF-16 and UTF-32. A file or folder that cannot be read, or a submodule, is an error.
- Every path component, binary files included (product repo with a base: paths the base does not have).
- Dependency names and URLs from `pyproject.toml`, lockfiles, `requirements*.txt` and `package.json` (product repo with a base: of changed files, whole). Hash and integrity values in lockfiles are ignored; nothing else in them is.
- Commit messages in `base..HEAD` and the branch name (S0-8).

Finding: rule `forbidden_source.word` (or `.path`, `.dependency`, `.commit`), the path, the line, and the term by index, for example `term 2 of 4`.

## Exemptions
`config/denylist.yaml` gains `exemptions: [{path, sha256}]`. One entry exempts one occurrence of one line, in whichever encoding the file is read; a copy in another encoding is a second occurrence. SHA-256 of the line's UTF-8 text with trailing whitespace removed, at that exact path. No globs, folders, whole files, extensions or inline markers.
- Only the six paths in the table may have entries; the checker hard-codes that list. No `.py`, `.toml`, lockfile, script or workflow can be exempted.
- An entry that matches no line is an error (stale). A changed line loses its exemption. A second identical line at the same path is a finding. An entry listed twice is an error.
- Exemptions exist only in the factory repo, which is the running factory's own folder or a tree the caller runs with `--project fpokrzywa/grithstow_factory`. Any other tree gets none, whatever files it has.
- Path, dependency and commit findings cannot be exempted. Product repos have no exemptions.
- Against the base branch, removing a term or adding an exemption fails as `denylist.weakened`; only Freddie can accept that, at a phase gate. If the base has no exemption list (S0-1, and phase/p1 into main), the list must equal these 8 rows (recomputed 2026-11-28 in NH-fix, when one barred name moved to a digest):

| Path | Line | sha256 (first 12) |
|---|---|---|
| AGENTS.md | 6 | bc97385fb3af |
| ORCHESTRATOR.md | 71 | ce280c1dcc2a |
| config/denylist.yaml | 2 | e04ee199aa70 |
| docs/QA_GATES.md | 9 | 652e3e07cb1c |
| docs/build/Grithstow_Build_Prompts.md | 149 | ce280c1dcc2a |
| docs/build/Grithstow_Build_Prompts.md | 316 | bc97385fb3af |
| docs/build/Grithstow_Build_Prompts.md | 378 | e04ee199aa70 |
| docs/build/Grithstow_Build_Prompts.md | 406 | 652e3e07cb1c |

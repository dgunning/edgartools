---
description: Check this branch against the pull-request rules in AGENTS.md before opening a PR
argument-hint: "[issue number]"
---

Check the current branch before a pull request is opened. This only reads: do not commit, push, open or
comment on anything as part of it.

1. Run `git fetch origin main`, then `hatch run pre-pr` (add `--issue $ARGUMENTS` if an issue number was
   given). The script is `scripts/pre_pr.py`; its docstring explains each level.
2. For every `FAIL`, fix the cause. Never make one go away by deleting or skipping a test, editing a
   cassette, or editing `CHANGELOG.md`.
3. For every `WARN`, decide with the person you work for whether it is intended. If it is, it needs a
   sentence in the PR body; several of them ("more than one subsystem", "a dependency line was added",
   "a public name was removed") mean AGENTS.md wants the question asked in the issue first.
4. If the branch fixes a bug, run `/verify-fix`.
5. Run `hatch run test-fast` if the report shows it as skipped.

Then report, in this order: what failed and what you changed, each warning and why it stands, and what
was not checked. A clean report means the mechanical rules hold. It does not show the fix is right, and it
does not replace naming the filing and accession number you checked a value against.

---
description: Show that this branch's regression test fails on main and passes with the fix
argument-hint: "[test path] [-k expression]"
---

Show that the tests for this fix fail without it.

This executes the branch's tests, code, fixtures and cassettes. Use it on the branch you are working on. Do
not run it on a branch someone else wrote unless the person you work for has read the diff and asked for it.

1. Run `git fetch origin main`, then `hatch run verify-fix $ARGUMENTS`. With no arguments it uses the test
   files this branch added or changed. The script is `scripts/verify_fix.py`: it runs the same tests against
   the base code in a temporary worktree and against this checkout, and removes the worktree afterwards.
2. Read the table. A test marked `<- guards the fix` failed on the base and passes here.
3. If the result is `NOT VERIFIED` because every test also passes on the base, the tests do not guard the
   bug. Add an assertion that is false without the change, using a value read from a real filing, and run it
   again. Do not weaken the fix or the test to change the result.
4. If a test errored on the base, read the output: an error because the test uses something the branch adds
   is fine, any other error is not evidence.

Report the table's verdict line as it was printed, and paste it into the PR's Verification section.

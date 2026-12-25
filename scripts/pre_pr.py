#!/usr/bin/env python
"""Check a branch against the pull-request rules in AGENTS.md before you open the PR.

Run it from the repo root on the branch you are about to push::

    hatch run pre-pr                 # compare against origin/main
    hatch run pre-pr --issue 2236    # also look for an open PR and a regression test for #2236
    hatch run pre-pr --run-tests     # also run the offline tests (slow)

``--run-tests`` runs the branch's code. If a changed cassette fails the safety
check, or cannot be checked, the tests are not run, because loading that
cassette is how it would do harm.

It reads your branch and, when the GitHub CLI is installed, the list of open
pull requests. It changes nothing: no commit, no push, no comment.

Each line of the report is one rule from AGENTS.md or CONTRIBUTING.md:

    FAIL   CI or review will reject the PR as it stands
    WARN   allowed, but AGENTS.md says to ask in the issue first, or to explain it in the PR
    ok     checked and fine
    skip   could not be checked here (the reason is given)

The exit code is 1 if anything is FAIL. A clean report means the mechanical
rules hold. It says nothing about whether the fix is right, and it is not
evidence to paste into a PR in place of saying what you verified and against
which filing.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO = "dgunning/edgartools"
ROOT = Path(__file__).resolve().parent.parent
GAAP_MAPPINGS = "edgar/xbrl/standardization/gaap_mappings.json"
CASSETTE_WARN_MB = 15   # CONTRIBUTING.md asks for a trimmed fixture above this
CASSETTE_FAIL_MB = 100  # GitHub rejects the push

FAIL, WARN, OK, SKIP = "FAIL", "WARN", "ok", "skip"
CASSETTE_RULE = "cassettes contain only plain data"

# What agent-config-guard.yml holds for a maintainer's approval. Kept loose on purpose:
# this is a heads-up, and the workflow is the authority.
SENSITIVE = re.compile(r"(^|/)\.claude/|(^|/)(CLAUDE|AGENTS|GEMINI)\.md$|^\.github/|^edgar/ai/skills/|^\.cursor|^\.vscode/|^\.mcp\.json$")
SKIP_ADDED = re.compile(r"pytest\.skip\(|pytest\.mark\.skip|pytest\.mark\.xfail|pytest\.importorskip\(|unittest\.skip")
ASSERT = re.compile(r"^\s*assert\b")
ACCESSION = re.compile(r"(?<!\d)\d{10}-?\d{2}-?\d{6}(?!\d)")
STRING = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'')
# A bead ID, or a Jira/Linear-style key. The lookahead drops standards that share the shape (ISO-8601, SHA-256).
TRACKER_ID = re.compile(r"\b(?:edgartools-[a-z0-9]{4,5}(?:\.\d+)?|(?!(?:ISO|SHA|UTF|RFC|PEP|CVE|COVID|AES|RSA|MD|GH|HTTP|TLS|IAS|IFRS|ASC|ASU|SFAS|FAS)-)[A-Z]{2,6}-\d{2,6})\b")
ISSUE_LINK = re.compile(r"\b(?:fix(?:es|ed)?|close[sd]?|resolve[sd]?)\s+#(\d+)", re.I)


@dataclass
class Change:
    """One file's change between the base and the working tree."""
    path: str
    status: str                      # A, M, D or R
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


@dataclass
class Result:
    level: str
    rule: str
    detail: str = ""


def git(*args: str, check: bool = True) -> str:
    done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    if check and done.returncode:
        raise SystemExit(f"git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout


def parse_diff(name_status: str, patch: str) -> list[Change]:
    """Turn `git diff --name-status` and `git diff -U0` output into Change records."""
    changes: dict[str, Change] = {}
    for line in name_status.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            changes[parts[-1]] = Change(path=parts[-1], status=parts[0][0])
    current: Change | None = None
    for line in patch.splitlines():
        if line.startswith("+++ "):
            current = changes.get(line[6:]) if line.startswith("+++ b/") else current
        elif line.startswith("--- a/") and line[6:] in changes and changes[line[6:]].status == "D":
            current = changes[line[6:]]
        elif current is not None and line.startswith("+") and not line.startswith("+++"):
            current.added.append(line[1:])
        elif current is not None and line.startswith("-") and not line.startswith("---"):
            current.removed.append(line[1:])
    return list(changes.values())


def branch_changes(base: str) -> tuple[list[Change], str]:
    """Everything that differs from the merge base, including uncommitted and untracked work."""
    merge_base = git("merge-base", base, "HEAD").strip()
    changes = parse_diff(git("diff", "--name-status", "-M", merge_base), git("diff", "-U0", "-M", merge_base))
    known = {c.path for c in changes}
    for path in git("ls-files", "--others", "--exclude-standard").splitlines():
        if path not in known:
            try:
                lines = (ROOT / path).read_text(encoding="utf-8").splitlines()
            except (UnicodeDecodeError, OSError):
                lines = []
            changes.append(Change(path=path, status="A", added=lines))
    return changes, merge_base


def is_test(path: str) -> bool:
    return path.startswith("tests/") and path.endswith(".py")


def is_cassette(path: str) -> bool:
    return "/cassettes/" in path and path.endswith((".yaml", ".yml"))


# ----------------------------------------------------------------------------
# The rules. Each takes the changes and returns Results; none of them touches the network.
# ----------------------------------------------------------------------------
def check_changelog(changes: list[Change]) -> list[Result]:
    out = []
    if any(c.path == "CHANGELOG.md" for c in changes):
        out.append(Result(FAIL, "CHANGELOG.md is not edited in a PR",
                          "revert it and add changelog.d/<issue-or-slug>.<section>.md instead (changelog.d/README.md)"))
    fragments = [c.path for c in changes if c.path.startswith("changelog.d/") and c.path.endswith(".md")
                 and c.path != "changelog.d/README.md" and c.status != "D"]
    library = [c for c in changes if c.path.startswith("edgar/") and c.path.endswith(".py")]
    if fragments:
        out.append(Result(OK, "changelog fragment present", ", ".join(fragments)))
    elif library:
        out.append(Result(WARN, "library code changed with no changelog fragment",
                          "add changelog.d/<issue-or-slug>.<section>.md unless nothing here reaches a user"))
    return out


def check_tests(changes: list[Change], issue: int | None) -> list[Result]:
    out = []
    deleted = [c.path for c in changes if is_test(c.path) and c.status == "D"]
    if deleted:
        out.append(Result(FAIL, "tests are not deleted to make a change pass", ", ".join(deleted)))
    # Strings are blanked first, so a skip named in a message or a test's own data is not counted.
    skipped = [f"{c.path}: {line.strip()[:80]}" for c in changes if is_test(c.path)
               for line in c.added if SKIP_ADDED.search(STRING.sub('""', line))]
    if skipped:
        under_regression = any(s.startswith("tests/issues/regression/") for s in skipped)
        out.append(Result(FAIL if under_regression else WARN, "a test was given a skip or xfail",
                          "; ".join(skipped[:4]) + (" (CI rejects skips under tests/issues/regression/)" if under_regression else "")))
    weakened = []
    for c in changes:
        if is_test(c.path) and c.status == "M":
            lost = sum(1 for line in c.removed if ASSERT.match(line)) - sum(1 for line in c.added if ASSERT.match(line))
            if lost > 0:
                weakened.append(f"{c.path} (net {lost} fewer assert lines)")
    if weakened:
        out.append(Result(WARN, "an existing test lost assertions", "; ".join(weakened) + "; say why in the PR"))

    library = any(c.path.startswith("edgar/") and c.path.endswith(".py") for c in changes)
    new_regression = [c.path for c in changes if c.path.startswith("tests/issues/regression/test_") and c.status == "A"]
    touched_tests = [c.path for c in changes if is_test(c.path) and c.status != "D"]
    if issue is not None:
        named = [p for p in new_regression + touched_tests if re.search(rf"test_issue_{issue}(?!\d)", p)]
        if named:
            out.append(Result(OK, f"regression test for #{issue}", named[0]))
        elif library:
            out.append(Result(WARN, f"no tests/issues/regression/test_issue_{issue}.py",
                              "a bug fix needs one, with 'GitHub Issue: <url>' in its docstring"))
    elif library and not touched_tests:
        out.append(Result(WARN, "library code changed with no test changed", "a bug fix needs a regression test"))
    elif new_regression:
        out.append(Result(OK, "regression test added", ", ".join(new_regression)))
    uncited = [c.path for c in changes if c.path in new_regression and not any(ACCESSION.search(line) for line in c.added)]
    if uncited:
        out.append(Result(WARN, "a new regression test names no filing",
                          ", ".join(uncited) + "; if the bug shows in filing data, assert a value from a real filing and "
                          "put its accession number in the test (`hatch run ground-truth` looks one up)"))
    return out


def check_cassettes(changes: list[Change]) -> list[Result]:
    out = []
    edited = [c.path for c in changes if is_cassette(c.path) and c.status == "M"]
    if edited:
        out.append(Result(FAIL, "a recorded cassette was modified",
                          ", ".join(edited[:4]) + "; delete it and re-record from live SEC (CONTRIBUTING.md, Test Cassettes)"))
    for c in changes:
        if is_cassette(c.path) and c.status == "A" and (ROOT / c.path).exists():
            mb = (ROOT / c.path).stat().st_size / 1_000_000
            if mb > CASSETTE_FAIL_MB:
                out.append(Result(FAIL, "cassette is too large for GitHub", f"{c.path} is {mb:.0f} MB (limit {CASSETTE_FAIL_MB})"))
            elif mb > CASSETTE_WARN_MB:
                out.append(Result(WARN, "large cassette", f"{c.path} is {mb:.0f} MB; prefer a trimmed fixture with a provenance note"))
    return out


def check_scope(changes: list[Change]) -> list[Result]:
    out = []
    subsystems = sorted({c.path.split("/")[1] for c in changes
                         if c.path.startswith("edgar/") and c.path.count("/") >= 2 and c.path.endswith(".py")})
    if len(subsystems) > 1:
        out.append(Result(WARN, "more than one subsystem changed", ", ".join(subsystems) + "; AGENTS.md says to ask in the issue first"))
    if any(c.path == GAAP_MAPPINGS for c in changes):
        out.append(Result(WARN, "gaap_mappings.json changed",
                          "it is generated outside this repo: keep to the concepts in your issue and add a regression test"))
    deps = [line.strip() for c in changes if c.path == "pyproject.toml" for line in c.added
            if re.match(r'\s*"[A-Za-z0-9_.\-\[\]]+\s*(?:[<>=!~].*)?",?\s*$', line)]
    if deps:
        out.append(Result(WARN, "a dependency line was added in pyproject.toml", ", ".join(deps[:4]) + "; ask in the issue first"))
    removed_api = [f"{c.path}: {m.group(1)}" for c in changes
                   if c.path.startswith("edgar/") and c.path.endswith(".py") and c.status == "M"
                   for line in c.removed if (m := re.match(r"(?:def|class) ([A-Za-z][A-Za-z0-9_]*)", line))
                   and not any(re.match(rf"(?:def|class) {m.group(1)}\b", a) for a in c.added)]
    if removed_api:
        out.append(Result(WARN, "a public name was removed or renamed", "; ".join(removed_api[:4]) + "; ask in the issue first"))
    sensitive = [c.path for c in changes if SENSITIVE.search(c.path)]
    if sensitive:
        out.append(Result(WARN, "agent-config or CI files changed",
                          ", ".join(sensitive[:4]) + "; the Agent config guard holds these for the maintainer's approval"))
    return out


def check_tracker_ids(changes: list[Change], commit_messages: str) -> list[Result]:
    hits = sorted({m.group(0) for m in TRACKER_ID.finditer(commit_messages)})
    hits += sorted({f"{c.path}: {m.group(0)}" for c in changes if c.path.startswith("changelog.d/")
                    for line in c.added for m in TRACKER_ID.finditer(line)})
    if hits:
        return [Result(WARN, "what looks like a private tracker ID", ", ".join(hits[:5]) + "; a reader cannot open it, use the GitHub issue number")]
    return []


# ----------------------------------------------------------------------------
# Checks that run another script or ask GitHub
# ----------------------------------------------------------------------------
def run_script(rule: str, *argv: str) -> Result:
    done = subprocess.run([sys.executable, *argv], cwd=ROOT, capture_output=True, text=True)
    tail = (done.stdout + done.stderr).strip().splitlines()[-3:]
    return Result(OK if done.returncode == 0 else FAIL, rule, "" if done.returncode == 0 else " | ".join(tail))


def check_scripts(changes: list[Change]) -> list[Result]:
    out = []
    if any(c.path.startswith("changelog.d/") for c in changes):
        out.append(run_script("changelog fragments are well formed", "scripts/release/assemble_changelog.py", "--check"))
    if any(c.path.startswith("tests/issues/regression/") for c in changes):
        out.append(run_script("regression tests name their issue", "scripts/check_regression_provenance.py"))
        out.append(run_script("no regression test skips itself", "scripts/check_regression_skips.py"))
    cassettes = [c.path for c in changes if is_cassette(c.path) and c.status != "D"]
    if cassettes:
        try:
            import yaml  # noqa: F401  (check_cassettes.py needs it)
            # "--" so a path that starts with a dash is read as a file and not as an option
            out.append(run_script(CASSETTE_RULE, "scripts/check_cassettes.py", "--", *cassettes))
        except ImportError:
            out.append(Result(SKIP, CASSETTE_RULE, "PyYAML is not installed; run `hatch run check-cassettes`"))
    return out


def tests_blocked_by(results: list[Result]) -> str | None:
    """Why the tests must not run, or None. vcrpy loads a cassette with an unsafe YAML loader, so a test that touches a
    cassette which failed the safety check, or could not be checked, runs whatever that cassette carries."""
    for r in results:
        if r.rule == CASSETTE_RULE and r.level == FAIL:
            return "a changed cassette failed the safety check, and loading it would run what it carries"
        if r.rule == CASSETTE_RULE and r.level == SKIP:
            return "the changed cassettes could not be checked, so loading them is not known to be safe"
    return None


def gh_json(*args: str) -> list | None:
    if not shutil.which("gh"):
        return None
    done = subprocess.run(["gh", *args], cwd=ROOT, capture_output=True, text=True)
    try:
        return json.loads(done.stdout) if done.returncode == 0 else None
    except json.JSONDecodeError:
        return None


def check_github(changes: list[Change], issues: list[int], branch: str) -> list[Result]:
    out = []
    for issue in issues:
        found = gh_json("pr", "list", "--repo", REPO, "--state", "open", "--search", f"{issue} in:body",
                        "--json", "number,headRefName,author")
        if found is None:
            out.append(Result(SKIP, f"nobody else has an open PR for #{issue}", "GitHub CLI not available or not signed in"))
            continue
        others = [f"#{p['number']} by {p['author']['login']}" for p in found if p["headRefName"] != branch]
        out.append(Result(WARN, f"an open PR already mentions #{issue}", ", ".join(others) + "; check it is not the same fix")
                   if others else Result(OK, f"no other open PR mentions #{issue}"))
    if any(c.path == GAAP_MAPPINGS for c in changes):
        found = gh_json("pr", "list", "--repo", REPO, "--state", "open", "--json", "number,headRefName,files")
        if found is None:
            out.append(Result(SKIP, "no other open PR touches gaap_mappings.json", "GitHub CLI not available or not signed in"))
        else:
            others = [f"#{p['number']}" for p in found if p["headRefName"] != branch
                      and any(f["path"] == GAAP_MAPPINGS for f in p.get("files") or [])]
            out.append(Result(WARN, "another open PR touches gaap_mappings.json", ", ".join(others) + "; wait for it to merge")
                       if others else Result(OK, "no other open PR touches gaap_mappings.json"))
    return out


def run_fast_tests() -> Result:
    done = subprocess.run([sys.executable, "-m", "pytest", "-m", "fast", "-q", "-n", "auto"], cwd=ROOT, capture_output=True, text=True)
    last = (done.stdout.strip().splitlines() or ["no output"])[-1]
    return Result(OK if done.returncode == 0 else FAIL, "offline tests pass", last.strip("= "))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", default="origin/main", help="what the PR will merge into (default: origin/main)")
    ap.add_argument("--issue", type=int, action="append", default=[], help="the GitHub issue this branch fixes; repeatable")
    ap.add_argument("--run-tests", action="store_true", help="also run the offline tests (minutes)")
    ap.add_argument("--no-github", action="store_true", help="do not ask GitHub about other open PRs")
    args = ap.parse_args(argv)

    if subprocess.run(["git", "rev-parse", "--verify", "-q", args.base], cwd=ROOT, capture_output=True).returncode:
        print(f"Cannot find {args.base}. Run `git fetch origin main` first, or pass --base.", file=sys.stderr)
        return 2
    branch = git("rev-parse", "--abbrev-ref", "HEAD").strip()
    changes, merge_base = branch_changes(args.base)
    messages = git("log", "--format=%B", f"{merge_base}..HEAD")
    issues = list(dict.fromkeys(args.issue + [int(n) for n in ISSUE_LINK.findall(messages)]))
    behind = int(git("rev-list", "--count", f"HEAD..{args.base}").strip())

    print(f"Branch {branch} against {args.base}: {len(changes)} file(s) changed"
          + (f", fixing #{', #'.join(map(str, issues))}" if issues else "") + "\n")
    if not changes:
        print("Nothing differs from the base, so there is nothing to check.")
        return 0

    results: list[Result] = []
    if behind:
        results.append(Result(WARN, f"{behind} commit(s) behind {args.base}", "merge it in and re-run your tests before opening the PR"))
    results += check_changelog(changes)
    results += check_tests(changes, issues[0] if issues else None)
    results += check_cassettes(changes)
    results += check_scope(changes)
    results += check_tracker_ids(changes, messages)
    results += check_scripts(changes)
    if not args.no_github:
        results += check_github(changes, issues, branch)
    blocked = tests_blocked_by(results)
    if blocked:
        results.append(Result(SKIP, "offline tests pass", f"NOT RUN, and do not run them yourself: {blocked}"))
    elif args.run_tests:
        results.append(run_fast_tests())
    else:
        results.append(Result(SKIP, "offline tests pass", "not run here; run `hatch run test-fast`, or pass --run-tests"))

    order = {FAIL: 0, WARN: 1, SKIP: 2, OK: 3}
    for r in sorted(results, key=lambda r: order[r.level]):
        print(f"  {r.level:<5} {r.rule}" + (f"\n        {r.detail}" if r.detail else ""))
    fails, warns = sum(r.level == FAIL for r in results), sum(r.level == WARN for r in results)
    print(f"\n{fails} to fix, {warns} to explain or ask about.")
    print("Not checked here: that the fix is right, that an assertion uses a value you read from a real filing,\n"
          "and that the regression test fails without the fix (`hatch run verify-fix`).")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())

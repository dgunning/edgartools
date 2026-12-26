#!/usr/bin/env python
"""Show that a branch's tests fail without its fix and pass with it.

A regression test that also passes on ``main`` proves nothing: it would have
passed before the fix, so it does not guard the bug. This runs the same test
files twice, against the base code and against your branch, and reports each
test's outcome on both::

    hatch run verify-fix                                   # the test files this branch added or changed
    hatch run verify-fix tests/issues/regression/test_issue_2236.py
    hatch run verify-fix tests/test_query.py -k as_of

How it works: it checks the base commit out into a temporary git worktree,
copies your branch's changed files under ``tests/`` on top (tests, fixtures and
cassettes, so the test can run), and runs pytest there, where ``import edgar``
resolves to the base code. Then it runs the same tests in your checkout. The
worktree is removed afterwards. Nothing is committed, stashed, switched or
pushed.

A network test with no cassette goes to live SEC twice, once per run.

**Run this only on a branch you trust.** It exists to execute the branch's
tests, and with them the branch's library code, fixtures and cassettes, on your
machine. It is for your own work. To look at someone else's branch, read the
diff and run ``hatch run check-cassettes`` first; a cassette is loaded with an
unsafe YAML loader and can run code when a test touches it.

As a backstop, the branch's changed cassettes are put through the cassette
safety check first, and nothing is run if one fails. That check lives in the
branch too, so it protects you from a mistake and not from a hostile branch.

Exit code 0 means every selected test passes on the branch and at least one
fails on the base.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PASSED, FAILED, ERROR, SKIPPED, ABSENT = "passed", "failed", "error", "skipped", "not run"


def git(*args: str, check: bool = True) -> str:
    done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    if check and done.returncode:
        raise SystemExit(f"git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout


def changed_under_tests(merge_base: str) -> tuple[list[str], list[str]]:
    """(files to copy onto the base, files the branch deleted) under tests/, including uncommitted work."""
    present, deleted = [], []
    for line in git("diff", "--name-status", "--no-renames", merge_base, "--", "tests").splitlines():
        status, path = line.split("\t", 1)
        (deleted if status == "D" else present).append(path)
    present += git("ls-files", "--others", "--exclude-standard", "--", "tests").splitlines()
    return sorted(set(present)), deleted


def cassette_problem(paths: list[str]) -> str | None:
    """Why the branch's changed cassettes must not be loaded, or None. vcrpy reads a cassette with an unsafe YAML loader,
    so one carrying an executable tag runs it when a test touches the file. This must be settled before pytest starts."""
    cassettes = [p for p in paths if p.endswith((".yaml", ".yml")) and (ROOT / p).is_file()]
    if not cassettes:
        return None
    try:
        import yaml  # noqa: F401  (check_cassettes.py needs it)
    except ImportError:
        return (f"{len(cassettes)} changed YAML file(s) under tests/ could not be checked because PyYAML is not installed. "
                "Run this through `hatch run verify-fix`.")
    done = subprocess.run([sys.executable, "scripts/check_cassettes.py", "--", *cassettes], cwd=ROOT, capture_output=True, text=True)
    if done.returncode:
        return "a changed cassette failed the safety check:\n" + "\n".join((done.stdout + done.stderr).strip().splitlines()[:6])
    return None


def is_test_file(path: str) -> bool:
    name = Path(path).name
    return path.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def read_junit(path: Path) -> dict[str, str]:
    """Map test id -> outcome from a pytest junit file. A missing file means pytest never got that far."""
    if not path.exists():
        return {}
    outcomes: dict[str, str] = {}
    for case in ET.parse(path).getroot().iter("testcase"):
        name = f"{case.get('classname', '')}::{case.get('name', '')}"
        kinds = {child.tag for child in case}
        outcomes[name] = (ERROR if "error" in kinds else FAILED if "failure" in kinds
                          else SKIPPED if "skipped" in kinds else PASSED)
    return outcomes


def run_pytest(cwd: Path, targets: list[str], extra: list[str], junit: Path) -> tuple[dict[str, str], str, str]:
    """Run pytest with cwd first on sys.path, so `import edgar` is the copy in cwd. Returns (outcomes, edgar path, tail)."""
    where = subprocess.run([sys.executable, "-c", "import edgar, os; print(os.path.dirname(edgar.__file__))"],
                           cwd=cwd, capture_output=True, text=True).stdout.strip()
    # No retries: a test that fails on the base fails every time, and the suite's retry delay only multiplies the wait.
    done = subprocess.run([sys.executable, "-m", "pytest", *targets, *extra, "-q", "-p", "no:cacheprovider", "-p", "no:pytest-retry",
                           "-o", "addopts=", "--no-cov", f"--junitxml={junit}"], cwd=cwd, capture_output=True, text=True)
    tail = "\n".join((done.stdout + done.stderr).strip().splitlines()[-12:])
    return read_junit(junit), where, tail


def verdict(base: dict[str, str], branch: dict[str, str]) -> tuple[int, str]:
    """Decide from the two outcome maps. Returns (exit code, sentence)."""
    if not branch:
        return 2, "No tests ran on the branch. Check the paths and any -k expression."
    not_passing = sorted(t for t, o in branch.items() if o in (FAILED, ERROR))
    if not_passing:
        return 1, f"{len(not_passing)} test(s) do not pass on the branch, so there is no fix to verify yet."
    ran = [t for t, o in branch.items() if o == PASSED]
    if not ran:
        return 1, "Every selected test was skipped on the branch, so nothing was verified."
    guarding = [t for t in ran if base.get(t, ABSENT) in (FAILED, ERROR, ABSENT)]
    if not guarding:
        return 1, ("Every test also passes on the base, so none of them guards this fix. "
                   "Add an assertion that is false without the change.")
    return 0, f"{len(guarding)} of {len(ran)} passing test(s) fail on the base and pass on the branch."


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("tests", nargs="*", help="test files or node ids (default: test files this branch added or changed)")
    ap.add_argument("--base", default="origin/main", help="what the PR will merge into (default: origin/main)")
    ap.add_argument("-k", dest="keyword", help="pytest -k expression, applied to both runs")
    ap.add_argument("--keep", action="store_true", help="leave the temporary base worktree in place and print its path")
    args = ap.parse_args(argv)

    if subprocess.run(["git", "rev-parse", "--verify", "-q", args.base], cwd=ROOT, capture_output=True).returncode:
        print(f"Cannot find {args.base}. Run `git fetch origin main` first, or pass --base.", file=sys.stderr)
        return 2
    merge_base = git("merge-base", args.base, "HEAD").strip()
    overlay, deleted = changed_under_tests(merge_base)
    targets = args.tests or [p for p in overlay if is_test_file(p)]
    if not targets:
        print("This branch adds or changes no test file under tests/. Name the tests to run.", file=sys.stderr)
        return 2
    problem = cassette_problem(overlay)
    if problem:
        print(f"Not running anything: {problem}", file=sys.stderr)
        return 2
    extra = ["-k", args.keyword] if args.keyword else []
    print("This runs the branch's tests and code on this machine. Use it on your own branch, not one you have not read.\n")
    library = git("diff", "--name-only", merge_base, "--", "edgar").split()
    if not library:
        print("Note: nothing under edgar/ differs from the base, so the two runs use the same library code.\n")

    scratch = Path(tempfile.mkdtemp(prefix="verify-fix-"))
    base_tree = scratch / "base"
    try:
        git("worktree", "add", "--detach", "--quiet", str(base_tree), merge_base)
        for rel in overlay:
            src, dst = ROOT / rel, base_tree / rel
            if src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        for rel in deleted:
            (base_tree / rel).unlink(missing_ok=True)

        print(f"Base   {merge_base[:10]} ({args.base})  +  {len(overlay)} file(s) from this branch's tests/")
        base, base_edgar, base_tail = run_pytest(base_tree, targets, extra, scratch / "base.xml")
        print(f"Branch {git('rev-parse', '--abbrev-ref', 'HEAD').strip()} (working tree)\n")
        branch, branch_edgar, branch_tail = run_pytest(ROOT, targets, extra, scratch / "branch.xml")

        if Path(base_edgar).resolve() != (base_tree / "edgar").resolve() or Path(branch_edgar).resolve() != (ROOT / "edgar").resolve():
            print("Could not point each run at its own copy of the library, so the comparison would be meaningless:\n"
                  f"  base run imported   {base_edgar}\n  branch run imported {branch_edgar}", file=sys.stderr)
            return 2

        width = max((len(t) for t in branch | base), default=10)
        print(f"  {'test':<{width}}  {'base':<8} branch")
        for test in sorted(branch | base):
            b, h = base.get(test, ABSENT), branch.get(test, ABSENT)
            mark = "  <- guards the fix" if h == PASSED and b in (FAILED, ERROR, ABSENT) else ""
            print(f"  {test:<{width}}  {b:<8} {h}{mark}")
        code, sentence = verdict(base, branch)
        print(f"\n{'VERIFIED' if code == 0 else 'NOT VERIFIED'}: {sentence}")
        if any(o == ERROR for o in base.values()) or (branch and not base):
            print("Some tests errored or could not be collected on the base. That is expected when the test uses\n"
                  "something the branch adds; if not, read the base run's output below.\n\n" + base_tail)
        if code == 1 and any(o in (FAILED, ERROR) for o in branch.values()):
            print("\nBranch run:\n" + branch_tail)
        if not branch:
            print("\nBranch run:\n" + branch_tail)
        return code
    finally:
        if args.keep:
            print(f"\nBase worktree kept at {base_tree}; remove it with `git worktree remove --force {base_tree}`.")
        else:
            subprocess.run(["git", "worktree", "remove", "--force", str(base_tree)], cwd=ROOT, capture_output=True)
            shutil.rmtree(scratch, ignore_errors=True)
            subprocess.run(["git", "worktree", "prune"], cwd=ROOT, capture_output=True)


if __name__ == "__main__":
    sys.exit(main())

"""The pre-PR and verify-fix scripts decide what a contributor is told, so their rules are pinned here.

Each case plants one change and asserts the level it is reported at. Nothing here touches git or the network.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pre_pr = _load("pre_pr")
verify_fix = _load("verify_fix")
Change = pre_pr.Change


def levels(results):
    return {r.rule: r.level for r in results}


@pytest.mark.fast
def test_parse_diff_assigns_lines_to_files():
    name_status = "M\tedgar/a.py\nA\ttests/test_a.py\nD\ttests/test_old.py\n"
    patch = (
        "diff --git a/edgar/a.py b/edgar/a.py\n--- a/edgar/a.py\n+++ b/edgar/a.py\n@@ -1 +1 @@\n-old = 1\n+new = 2\n"
        "diff --git a/tests/test_a.py b/tests/test_a.py\n--- /dev/null\n+++ b/tests/test_a.py\n@@ -0,0 +1 @@\n+assert new == 2\n"
        "diff --git a/tests/test_old.py b/tests/test_old.py\n--- a/tests/test_old.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-assert old == 1\n"
    )
    changes = {c.path: c for c in pre_pr.parse_diff(name_status, patch)}
    assert changes["edgar/a.py"].added == ["new = 2"] and changes["edgar/a.py"].removed == ["old = 1"]
    assert changes["tests/test_a.py"].status == "A" and changes["tests/test_a.py"].added == ["assert new == 2"]
    assert changes["tests/test_old.py"].status == "D" and changes["tests/test_old.py"].removed == ["assert old == 1"]


@pytest.mark.fast
def test_editing_the_changelog_fails_and_a_fragment_passes():
    edited = levels(pre_pr.check_changelog([Change("CHANGELOG.md", "M"), Change("edgar/a.py", "M")]))
    assert edited["CHANGELOG.md is not edited in a PR"] == pre_pr.FAIL
    assert edited["library code changed with no changelog fragment"] == pre_pr.WARN
    fragment = levels(pre_pr.check_changelog([Change("changelog.d/2236.fixed.md", "A"), Change("edgar/a.py", "M")]))
    assert fragment == {"changelog fragment present": pre_pr.OK}
    assert pre_pr.check_changelog([Change("docs/guide.md", "M")]) == []


@pytest.mark.fast
def test_deleting_or_skipping_tests_is_reported():
    deleted = levels(pre_pr.check_tests([Change("tests/test_x.py", "D")], None))
    assert deleted["tests are not deleted to make a change pass"] == pre_pr.FAIL
    regression_skip = pre_pr.check_tests([Change("tests/issues/regression/test_issue_9.py", "M", added=["    pytest.skip('no data')"])], None)
    assert levels(regression_skip)["a test was given a skip or xfail"] == pre_pr.FAIL
    other_skip = pre_pr.check_tests([Change("tests/test_x.py", "M", added=["@pytest.mark.xfail"])], None)
    assert levels(other_skip)["a test was given a skip or xfail"] == pre_pr.WARN
    weakened = pre_pr.check_tests([Change("tests/test_x.py", "M", removed=["    assert a == 1", "    assert b == 2"], added=["    assert a"])], None)
    assert levels(weakened)["an existing test lost assertions"] == pre_pr.WARN


@pytest.mark.fast
def test_regression_test_is_matched_to_the_issue_number():
    fix = Change("edgar/a.py", "M")
    cited = ['"""Tyson 10-K 0000100493-20-000132."""']
    found = levels(pre_pr.check_tests([fix, Change("tests/issues/regression/test_issue_2236.py", "A", added=cited)], 2236))
    assert found == {"regression test for #2236": pre_pr.OK}
    # test_issue_22360.py is a different issue
    missing = levels(pre_pr.check_tests([fix, Change("tests/issues/regression/test_issue_22360.py", "A")], 2236))
    assert missing["no tests/issues/regression/test_issue_2236.py"] == pre_pr.WARN
    untested = levels(pre_pr.check_tests([fix], None))
    assert untested["library code changed with no test changed"] == pre_pr.WARN


@pytest.mark.fast
def test_a_modified_cassette_fails_and_a_new_one_does_not():
    edited = levels(pre_pr.check_cassettes([Change("tests/cassettes/test_x.yaml", "M")]))
    assert edited["a recorded cassette was modified"] == pre_pr.FAIL
    assert pre_pr.check_cassettes([Change("tests/cassettes/does_not_exist_on_disk.yaml", "A")]) == []


@pytest.mark.fast
def test_scope_warnings():
    two = levels(pre_pr.check_scope([Change("edgar/xbrl/a.py", "M"), Change("edgar/entity/b.py", "M")]))
    assert two["more than one subsystem changed"] == pre_pr.WARN
    assert pre_pr.check_scope([Change("edgar/xbrl/a.py", "M"), Change("edgar/xbrl/b.py", "M"), Change("edgar/core.py", "M")]) == []
    mappings = levels(pre_pr.check_scope([Change(pre_pr.GAAP_MAPPINGS, "M")]))
    assert mappings["gaap_mappings.json changed"] == pre_pr.WARN
    dependency = levels(pre_pr.check_scope([Change("pyproject.toml", "M", added=['  "leftpad>=1.0",'])]))
    assert dependency["a dependency line was added in pyproject.toml"] == pre_pr.WARN
    assert pre_pr.check_scope([Change("pyproject.toml", "M", added=['pre-pr = "python scripts/pre_pr.py {args}"'])]) == []
    removed = levels(pre_pr.check_scope([Change("edgar/core.py", "M", removed=["def get_thing(x):"], added=["def fetch_thing(x):"])]))
    assert removed["a public name was removed or renamed"] == pre_pr.WARN
    resigned = pre_pr.check_scope([Change("edgar/core.py", "M", removed=["def get_thing(x):"], added=["def get_thing(x, y=None):"])])
    assert resigned == []
    private = pre_pr.check_scope([Change("edgar/core.py", "M", removed=["def _helper(x):"])])
    assert private == []
    config = levels(pre_pr.check_scope([Change(".github/workflows/ci.yml", "M")]))
    assert config["agent-config or CI files changed"] == pre_pr.WARN


@pytest.mark.fast
def test_tracker_ids_are_flagged_but_standards_are_not():
    flagged = pre_pr.check_tracker_ids([], "fix the thing (edgartools-ab12c.3)\n\nalso PROJ-1234")
    assert len(flagged) == 1 and "edgartools-ab12c.3" in flagged[0].detail and "PROJ-1234" in flagged[0].detail
    assert pre_pr.check_tracker_ids([], "accept ISO-8601 dates, hash with SHA-256, see ASC-606 and the 10-K\n\nFixes #2236") == []
    in_fragment = pre_pr.check_tracker_ids([Change("changelog.d/x.fixed.md", "A", added=["- **Fixed** edgartools-zz99z"])], "")
    assert len(in_fragment) == 1


@pytest.mark.fast
@pytest.mark.parametrize("base, branch, code, phrase", [
    ({"t::a": "failed"}, {"t::a": "passed"}, 0, "1 of 1"),
    ({"t::a": "passed", "t::b": "failed"}, {"t::a": "passed", "t::b": "passed"}, 0, "1 of 2"),
    ({}, {"t::a": "passed"}, 0, "1 of 1"),                                   # could not even be collected on the base
    ({"t::a": "error"}, {"t::a": "passed"}, 0, "1 of 1"),
    ({"t::a": "passed"}, {"t::a": "passed"}, 1, "none of them guards"),
    ({"t::a": "failed"}, {"t::a": "failed"}, 1, "do not pass on the branch"),
    ({"t::a": "failed"}, {"t::a": "skipped"}, 1, "skipped on the branch"),
    ({"t::a": "failed"}, {}, 2, "No tests ran"),
])
def test_verify_fix_verdict(base, branch, code, phrase):
    got_code, sentence = verify_fix.verdict(base, branch)
    assert got_code == code and phrase in sentence


@pytest.mark.fast
def test_verify_fix_reads_outcomes_from_junit(tmp_path):
    report = tmp_path / "r.xml"
    report.write_text(
        '<testsuites><testsuite>'
        '<testcase classname="tests.t" name="ok"/>'
        '<testcase classname="tests.t" name="bad"><failure message="x"/></testcase>'
        '<testcase classname="tests.t" name="broke"><error message="x"/></testcase>'
        '<testcase classname="tests.t" name="skip"><skipped message="x"/></testcase>'
        '</testsuite></testsuites>'
    )
    assert verify_fix.read_junit(report) == {"tests.t::ok": "passed", "tests.t::bad": "failed", "tests.t::broke": "error", "tests.t::skip": "skipped"}
    assert verify_fix.read_junit(tmp_path / "missing.xml") == {}


@pytest.mark.fast
def test_a_skip_named_inside_a_string_is_not_a_skip():
    quoted = Change("tests/test_x.py", "M", added=["    message = 'call pytest.skip() here'", '    data = ["@pytest.mark.xfail"]'])
    assert pre_pr.check_tests([quoted], None) == []


@pytest.mark.fast
def test_tests_do_not_run_when_a_changed_cassette_is_unsafe_or_unchecked():
    Result = pre_pr.Result
    unsafe = [Result(pre_pr.OK, "changelog fragment present"), Result(pre_pr.FAIL, pre_pr.CASSETTE_RULE, "disallowed YAML tag")]
    assert "failed the safety check" in pre_pr.tests_blocked_by(unsafe)
    unchecked = [Result(pre_pr.SKIP, pre_pr.CASSETTE_RULE, "PyYAML is not installed")]
    assert "could not be checked" in pre_pr.tests_blocked_by(unchecked)
    assert pre_pr.tests_blocked_by([Result(pre_pr.OK, pre_pr.CASSETTE_RULE)]) is None
    assert pre_pr.tests_blocked_by([Result(pre_pr.FAIL, "CHANGELOG.md is not edited in a PR")]) is None


@pytest.mark.fast
def test_a_new_regression_test_with_no_accession_number_is_flagged():
    fix = Change("edgar/a.py", "M")
    bare = Change("tests/issues/regression/test_issue_2236.py", "A", added=["def test_it():", "    assert total == 34741000000"])
    cited = Change("tests/issues/regression/test_issue_2236.py", "A", added=['"""Tyson 10-K 0000100493-20-000132."""', "    assert total == 34741000000"])
    assert levels(pre_pr.check_tests([fix, bare], 2236))["a new regression test names no filing"] == pre_pr.WARN
    assert "a new regression test names no filing" not in levels(pre_pr.check_tests([fix, cited], 2236))
    # an existing regression test that is only modified is not asked to cite again
    modified = Change("tests/issues/regression/test_issue_2236.py", "M", added=["    assert x == 1"])
    assert "a new regression test names no filing" not in levels(pre_pr.check_tests([fix, modified], 2236))


@pytest.mark.fast
def test_verify_fix_refuses_an_unsafe_cassette(tmp_path):
    bad = tmp_path / "planted.yaml"
    bad.write_text("interactions:\n- request: !!python/object/apply:os.getpid []\n")
    plain = tmp_path / "plain.yaml"
    plain.write_text("interactions: []\nversion: 1\n")
    assert "failed the safety check" in verify_fix.cassette_problem([str(bad)])
    assert verify_fix.cassette_problem([str(plain)]) is None
    assert verify_fix.cassette_problem(["tests/meta/test_pre_pr_checks.py"]) is None
    assert verify_fix.cassette_problem(["tests/does_not_exist.yaml"]) is None

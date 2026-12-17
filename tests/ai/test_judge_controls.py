"""Tests for the known-answer controls of the LLM judge. Offline: the judges here are small functions."""

import json
import re

import pytest

from edgar.ai.evaluation.evaluators import evaluate_pattern_compliance
from edgar.ai.evaluation.judge_controls import build_judge_control_prompts, check_judge_controls, unrelated_code
from edgar.ai.evaluation.test_cases import SEC_TEST_SUITE, get_test_by_id
from edgar.exceptions import ValidationError

pytestmark = pytest.mark.fast


def scores(correctness, api_usage, conciseness, efficiency):
    return json.dumps(dict(correctness=correctness, api_usage=api_usage, conciseness=conciseness, efficiency=efficiency))


def sensible_judge(prompt):
    """Decides from the code in the prompt, never from the control's label."""
    reference, code = re.findall(r"```python\n(.*?)\n```", prompt, re.DOTALL)
    if code == reference:
        return scores(5, 5, 5, 5)
    if code == "pass":
        return scores(1, 1, 5, 5)  # wrong, but short and fast: 0.52
    return scores(1, 2, 4, 4)  # 0.52


def backwards_judge(prompt):
    """Prefers the code that does not solve the task."""
    return scores(2, 2, 2, 2) if sensible_judge(prompt) == scores(5, 5, 5, 5) else scores(4, 4, 4, 4)


def run(judge, test_ids=None):
    prompts = build_judge_control_prompts(test_ids)
    return check_judge_controls(prompts, {(p["test_id"], p["condition"]): judge(p["prompt"]) for p in prompts})


def test_a_sensible_judge_passes():
    report = run(sensible_judge)
    assert report.failures == []
    assert report.passed
    assert len(report.scores) == 15  # 5 tests x 3 samples
    assert report.scores[("TC001", "reference")].overall == 1.0
    assert report.scores[("TC001", "empty")].overall == 0.52


@pytest.mark.parametrize("judge, failures", [
    (lambda prompt: scores(5, 5, 5, 5), 10),  # 5 tests x 2 wrong samples
    (lambda prompt: scores(3, 3, 3, 3), 10),
    (backwards_judge, 10),
    (lambda prompt: "Sorry, I cannot score this.", 15),  # one per reply
    (lambda prompt: '{"correctness": 5}', 15),
])
def test_an_untrustworthy_judge_is_rejected(judge, failures):
    report = run(judge)
    assert not report.passed
    assert len(report.failures) == failures


@pytest.mark.parametrize("fooled_by", ["unrelated", "empty"])
def test_one_wrong_order_is_enough_to_fail(fooled_by):
    prompts = build_judge_control_prompts()
    replies = {(p["test_id"], p["condition"]): sensible_judge(p["prompt"]) for p in prompts}
    replies[("TC004", fooled_by)] = scores(5, 5, 5, 5)
    report = check_judge_controls(prompts, replies)
    assert report.failures == [f"TC004: reference scored 1.000, not above {fooled_by} code at 1.000"]


def test_a_missing_reply_is_a_failure():
    prompts = build_judge_control_prompts(["TC001"])
    replies = {(p["test_id"], p["condition"]): sensible_judge(p["prompt"]) for p in prompts}
    del replies[("TC001", "empty")]
    report = check_judge_controls(prompts, replies)
    assert len(report.failures) == 1
    assert report.failures[0].startswith("TC001 empty: no readable reply")


def test_nothing_to_check_is_an_error():
    with pytest.raises(ValidationError, match="No control prompts"):
        check_judge_controls([], {})


def test_unknown_test_is_an_error():
    with pytest.raises(ValidationError, match="TCXXX"):
        build_judge_control_prompts(["TCXXX"])


def test_prompts_hold_the_three_samples():
    test_case = get_test_by_id("TC001")
    prompts = {p["condition"]: p["prompt"] for p in build_judge_control_prompts(["TC001"])}
    evaluated = {condition: prompt.split("## Code to Evaluate")[1] for condition, prompt in prompts.items()}
    assert test_case.reference_code.strip() in evaluated["reference"]
    assert unrelated_code(test_case).strip() in evaluated["unrelated"]
    assert "```python\npass\n```" in evaluated["empty"]


@pytest.mark.parametrize("test_case", SEC_TEST_SUITE, ids=lambda t: t.id)
def test_the_known_order_holds_for_every_test_case(test_case):
    """The references meet their own patterns; the unrelated code meets none of them."""
    assert evaluate_pattern_compliance(test_case.reference_code, test_case).compliant
    wrong = evaluate_pattern_compliance(unrelated_code(test_case), test_case)
    assert not any(found for _, found in wrong.expected_matches)

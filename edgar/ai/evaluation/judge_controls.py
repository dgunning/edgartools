"""
Known-answer Controls for the LLM Judge.

An A/B result is only worth reading if the judge can tell good code from bad.
These controls ask the judge about code whose order is already known: the
reference solution must score above the solution to an unrelated task, and above
an empty program. Run them with the same judge model before trusting its
A/B comparison.

Passing is the minimum, not a calibration: the gaps here are wide, so a judge
that passes can still miss small differences between two working solutions.

Same two-phase workflow as the judge, with no model calls here:
    1. build_judge_control_prompts() creates prompts for judge subagents
    2. check_judge_controls() checks the collected replies

Example:
    >>> from edgar.ai.evaluation.judge_controls import (
    ...     build_judge_control_prompts, check_judge_controls
    ... )
    >>> prompts = build_judge_control_prompts()
    >>> # ... send each prompt to the LLM judge, collect the reply texts ...
    >>> replies = {(p["test_id"], p["condition"]): ask_judge(p["prompt"]) for p in prompts}
    >>> report = check_judge_controls(prompts, replies)
    >>> print(report.passed, report.failures)
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from edgar.ai.evaluation.evaluators import evaluate_pattern_compliance
from edgar.ai.evaluation.judge import JudgeScore, build_judge_prompt, parse_judge_response
from edgar.ai.evaluation.test_cases import SEC_TEST_SUITE, SECAnalysisTestCase, get_test_by_id
from edgar.exceptions import ValidationError

# One test from each of five categories: 15 prompts
DEFAULT_CONTROL_TESTS = ("TC001", "TC004", "TC006", "TC007", "TC008")

EMPTY_PROGRAM = "pass"


@dataclass
class JudgeControlReport:
    """Whether a judge put the known-answer controls in the right order."""

    scores: Dict[Tuple[str, str], JudgeScore] = field(default_factory=dict)  # (test_id, condition) -> score
    failures: List[str] = field(default_factory=list)  # one line per broken control

    @property
    def passed(self) -> bool:
        return bool(self.scores) and not self.failures


def unrelated_code(test_case: SECAnalysisTestCase) -> str:
    """Return a reference solution from another category that matches none of this test's expected patterns."""
    for other in SEC_TEST_SUITE:
        if other.category != test_case.category and other.reference_code:
            result = evaluate_pattern_compliance(other.reference_code, test_case)
            if not any(found for _, found in result.expected_matches):
                return other.reference_code
    raise ValidationError(f"No unrelated reference code found for test case '{test_case.id}'", parameter="test_case", invalid_value=test_case.id)


def build_judge_control_prompts(test_ids: Optional[Sequence[str]] = None) -> List[dict]:
    """Generate the judge prompts for the controls, three per test.

    Args:
        test_ids: Tests to build controls from (DEFAULT_CONTROL_TESTS if None)

    Returns:
        List of dicts with test_id, condition ("reference", "unrelated" or
        "empty") and prompt keys

    Raises:
        ValidationError: If a test is unknown or has no reference code
    """
    prompts = []
    for test_id in DEFAULT_CONTROL_TESTS if test_ids is None else test_ids:
        test_case = get_test_by_id(test_id)
        if not test_case or not test_case.reference_code:
            raise ValidationError(
                f"Test case '{test_id}' not found or has no reference code",
                parameter="test_ids",
                invalid_value=test_id,
                suggestions=["Use the id of a test in SEC_TEST_SUITE that has reference_code"],
            )

        samples = {
            "reference": test_case.reference_code,
            "unrelated": unrelated_code(test_case),
            "empty": EMPTY_PROGRAM,
        }
        for condition, code in samples.items():
            prompts.append(
                {
                    "test_id": test_id,
                    "condition": condition,
                    "prompt": build_judge_prompt(test_id, code, test_case),
                }
            )
    return prompts


def check_judge_controls(
    prompts: List[dict],
    replies: Dict[Tuple[str, str], str],
) -> JudgeControlReport:
    """Check that the judge scored every reference above both wrong samples.

    Every reply must be present and readable. An equal score is a failure, so a
    judge that gives everything the same score does not pass.

    Args:
        prompts: The list returned by build_judge_control_prompts()
        replies: (test_id, condition) -> raw reply text from the judge

    Returns:
        JudgeControlReport with the scores and one line per failure

    Raises:
        ValidationError: If prompts is empty, since nothing would be checked
    """
    if not prompts:
        raise ValidationError("No control prompts to check", parameter="prompts", suggestions=["Pass the list returned by build_judge_control_prompts()"])

    report = JudgeControlReport()
    for item in prompts:
        key = (item["test_id"], item["condition"])
        score = parse_judge_response(replies.get(key) or "", *key)
        report.scores[key] = score
        if not score.readable:
            report.failures.append(f"{key[0]} {key[1]}: no readable reply. {score.rationale}")

    for test_id in dict.fromkeys(item["test_id"] for item in prompts):
        reference = report.scores[(test_id, "reference")]
        for condition in ("unrelated", "empty"):
            wrong = report.scores[(test_id, condition)]
            if reference.readable and wrong.readable and reference.overall <= wrong.overall:
                report.failures.append(f"{test_id}: reference scored {reference.overall:.3f}, not above {condition} code at {wrong.overall:.3f}")
    return report

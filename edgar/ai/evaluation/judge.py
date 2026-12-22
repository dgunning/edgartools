"""
LLM-as-Judge Evaluator for Skill A/B Testing.

Instead of regex-based pattern matching (which can't distinguish a clean
6-line get_financials() call from a 20-line manual XBRL approach), this
module uses an LLM judge to score generated code on quality dimensions:
correctness, API usage, conciseness, and efficiency.

Two-phase workflow (mirrors code generation):
    1. build_judge_prompt() creates prompts for judge subagents
    2. parse_judge_response() extracts JSON scores from responses
    3. build_judge_comparison() aggregates into an A/B comparison

A reply that cannot be read in full is marked readable=False and its test is
left out of the comparison. See judge_controls for checking the judge itself.

The winner follows the mean overall delta. The comparison also counts the tests
each side won and gives a sign test p-value, so a winner carried by one large
delta, or by too few tests, can be told apart from one most tests agree on.

Example:
    >>> from edgar.ai.evaluation.judge import (
    ...     build_judge_prompt, parse_judge_response, build_judge_comparison
    ... )
    >>> from edgar.ai.evaluation.test_cases import get_test_by_id
    >>>
    >>> test = get_test_by_id("TC001")
    >>> prompt = build_judge_prompt("TC001", "from edgar import Company\\nc = Company('AAPL')", test)
    >>> # ... send to LLM judge, get response ...
    >>> score = parse_judge_response(response_text, "TC001", "with_skills")
    >>> print(score.overall)
"""

import json
from dataclasses import dataclass, field
from math import comb
from typing import Any, Dict, List, Optional

from edgar.ai.evaluation.test_cases import SECAnalysisTestCase
from edgar.exceptions import ValidationError


@dataclass
class JudgeScore:
    """LLM judge scores for a single code sample."""

    test_id: str
    condition: str  # "with_skills" or "without_skills"
    correctness: int  # 1-5
    api_usage: int  # 1-5
    conciseness: int  # 1-5
    efficiency: int  # 1-5
    rationale: str = ""
    readable: bool = True  # False if any score above is a default, not the judge's

    @property
    def overall(self) -> float:
        """Weighted overall score (0.0-1.0).

        api_usage weighted highest -- it's what skills should improve most.
        """
        raw = (
            self.correctness * 0.2
            + self.api_usage * 0.4
            + self.conciseness * 0.2
            + self.efficiency * 0.2
        )
        return round(raw / 5.0, 3)


@dataclass
class JudgeComparison:
    """A/B comparison from LLM judge scores."""

    with_skills: Dict[str, JudgeScore]  # test_id -> score
    without_skills: Dict[str, JudgeScore]  # test_id -> score
    per_test_deltas: Dict[str, Dict[str, float]] = field(default_factory=dict)
    mean_deltas: Dict[str, float] = field(default_factory=dict)
    winner: str = ""  # "with_skills", "without_skills", "tie" or "inconclusive"
    unreadable_tests: List[str] = field(default_factory=list)  # left out of the deltas
    tests_better: int = 0  # compared tests where with_skills scored a higher overall
    tests_worse: int = 0  # compared tests where with_skills scored a lower overall
    tests_same: int = 0  # compared tests with equal overall scores
    p_value: Optional[float] = None  # two-sided sign test; None if no test was compared


# =============================================================================
# Prompt Building
# =============================================================================

_JUDGE_PROMPT_TEMPLATE = """\
You are an expert code reviewer evaluating Python code that uses the \
EdgarTools library for SEC filing analysis.

## Task
{task}

## Reference Code (ideal solution)
```python
{reference_code}
```

## Code to Evaluate
```python
{generated_code}
```

## Scoring Rubric
Score each dimension from 1 to 5:

**correctness** (1-5): Does the code correctly accomplish the task?
  5: Perfectly solves the task
  3: Mostly correct with minor issues
  1: Wrong approach or major errors

**api_usage** (1-5): Does it use the best EdgarTools APIs?
  5: Uses the ideal API methods (matches or improves on reference)
  3: Uses correct but suboptimal APIs
  1: Uses wrong APIs or reinvents existing functionality

**conciseness** (1-5): Is the code minimal and clean?
  5: Minimal code, no unnecessary lines
  3: Some unnecessary code
  1: Very verbose or cluttered

**efficiency** (1-5): Does it avoid wasteful patterns?
  5: No unnecessary loops, API calls, or memory usage
  3: Minor inefficiencies
  1: Unbounded iteration, repeated API calls, etc.

Respond with ONLY a JSON object, no other text:
{{"correctness": N, "api_usage": N, "conciseness": N, "efficiency": N, \
"rationale": "one sentence explanation"}}"""


def build_judge_prompt(
    test_id: str,
    generated_code: str,
    test_case: SECAnalysisTestCase,
) -> str:
    """Create a judge prompt for one code sample.

    Args:
        test_id: Test case ID (for traceability)
        generated_code: The code to evaluate
        test_case: Test case with task description and reference code

    Returns:
        Formatted prompt string for the judge LLM
    """
    reference = test_case.reference_code or "# No reference code provided"
    return _JUDGE_PROMPT_TEMPLATE.format(
        task=test_case.task,
        reference_code=reference.strip(),
        generated_code=generated_code.strip(),
    )


# =============================================================================
# Response Parsing
# =============================================================================

_DIMENSIONS = ("correctness", "api_usage", "conciseness", "efficiency")


def parse_judge_response(
    response_text: str,
    test_id: str,
    condition: str,
) -> JudgeScore:
    """Extract JSON scores from a judge LLM response.

    Handles raw JSON, markdown-wrapped JSON (```json ... ```), and JSON inside
    prose. A dimension that is missing or is not a number from 1 to 5 gets the
    default score 3, and the result is marked readable=False. So is a reply with
    two complete sets of scores that differ; a fragment beside a complete set is
    ignored.

    Args:
        response_text: Raw text from the judge LLM
        test_id: Test case ID
        condition: "with_skills" or "without_skills"

    Returns:
        JudgeScore with extracted or default scores
    """
    found = _find_score_objects(response_text)
    if not found:
        return _default_score(test_id, condition, f"No JSON scores found in response: {response_text[:200]}")

    # A fragment, such as an example of a weaker answer, is not a second opinion
    complete = [data for data in found if all(dim in data for dim in _DIMENSIONS)]
    data = complete[0] if complete else found[0]
    stored = _stored_scores(data)
    if any(_stored_scores(other) != stored for other in complete[1:]):
        return _default_score(test_id, condition, f"Response has more than one set of scores: {response_text[:200]}")

    invalid = [dim for dim in _DIMENSIONS if stored[dim] is None]
    scores = {dim: 3 if val is None else val for dim, val in stored.items()}

    rationale = str(data.get("rationale", ""))
    if invalid:
        rationale = f"[parse error] No valid score for {', '.join(invalid)}. {rationale}".strip()

    return JudgeScore(
        test_id=test_id,
        condition=condition,
        correctness=scores["correctness"],
        api_usage=scores["api_usage"],
        conciseness=scores["conciseness"],
        efficiency=scores["efficiency"],
        rationale=rationale,
        readable=not invalid,
    )


def _stored_scores(data: Dict[str, Any]) -> Dict[str, Optional[int]]:
    """Return each dimension as JudgeScore stores it, None if missing or not from 1 to 5."""
    stored: Dict[str, Optional[int]] = {}
    for dim in _DIMENSIONS:
        val = data.get(dim)
        # bool is an int in Python, and NaN fails the range check
        if isinstance(val, (int, float)) and not isinstance(val, bool) and 1 <= val <= 5:
            stored[dim] = int(val)
        else:
            stored[dim] = None
    return stored


def _find_score_objects(text: str) -> List[Dict[str, Any]]:
    """Return every JSON object in text that has at least one score dimension.

    Decodes from each opening brace, so nested objects and braces inside strings
    are handled by the JSON parser. An object without scores is searched inside,
    and its rationale goes to the scores in it that have none.
    """
    decoder = json.JSONDecoder()
    found = []
    start = text.find("{")
    while start != -1:
        end = start + 1
        try:
            data, end = decoder.raw_decode(text, start)
            found.extend(_score_objects_in(data))
        except ValueError:
            pass
        except RecursionError:
            break  # nested too deep to be a judge reply
        start = text.find("{", end)
    return found


def _score_objects_in(value: Any, rationale: Any = "") -> List[Dict[str, Any]]:
    """Return the score objects in a decoded JSON value, with the rationale around them."""
    if isinstance(value, list):
        return [data for item in value for data in _score_objects_in(item, rationale)]
    if not isinstance(value, dict):
        return []
    rationale = value.get("rationale") or rationale
    if any(dim in value for dim in _DIMENSIONS):
        return [{**value, "rationale": rationale}]
    return [data for item in value.values() for data in _score_objects_in(item, rationale)]


def _default_score(test_id: str, condition: str, error_msg: str) -> JudgeScore:
    """Return a default score (all 3s) when parsing fails."""
    return JudgeScore(
        test_id=test_id,
        condition=condition,
        correctness=3,
        api_usage=3,
        conciseness=3,
        efficiency=3,
        rationale=f"[parse error] {error_msg}",
        readable=False,
    )


# =============================================================================
# Comparison Building
# =============================================================================


def sign_test_p_value(better: int, worse: int) -> float:
    """Two-sided exact sign test for paired results, ties already removed.

    Under no difference between the conditions, each untied test is equally
    likely to go either way, so the count of wins is Binomial(better + worse, 1/2).
    The p-value is twice the probability of a split at least as uneven as the
    one seen, capped at 1. With no untied test there is no evidence, so it is 1.

    Five of five tests in one direction gives 0.0625: fewer than six untied
    tests can never reach p < 0.05.

    Args:
        better: Tests where the first condition scored higher
        worse: Tests where it scored lower

    Returns:
        p-value from 0 to 1

    Raises:
        ValidationError: If a count is not a whole number of zero or more
    """
    for name, count in (("better", better), ("worse", worse)):
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise ValidationError(
                f"{name} must be a count of zero or more tests, got {count!r}",
                parameter=name,
                invalid_value=count,
            )
    n = better + worse
    if n == 0:
        return 1.0
    tail = sum(comb(n, k) for k in range(min(better, worse) + 1))
    return min(1.0, 2 * tail / 2**n)


def build_judge_comparison(
    with_scores: Dict[str, JudgeScore],
    without_scores: Dict[str, JudgeScore],
) -> JudgeComparison:
    """Build an A/B comparison from judge scores.

    A test with an unreadable reply on either side is listed in unreadable_tests
    and left out of the deltas: its default scores are not the judge's opinion.
    If that leaves no test, mean_deltas is empty and the winner is "inconclusive".

    The winner follows the sign of the mean overall delta. tests_better,
    tests_worse and tests_same count the compared tests by the sign of their
    overall delta, and p_value is the sign test on those counts (see
    sign_test_p_value). It is None when no test was compared.

    Args:
        with_scores: test_id -> JudgeScore for with-skills condition
        without_scores: test_id -> JudgeScore for without-skills condition

    Returns:
        JudgeComparison with per-test deltas, mean deltas, and winner
    """
    common_ids = sorted(set(with_scores.keys()) & set(without_scores.keys()))
    unreadable_tests = [
        test_id for test_id in common_ids
        if not (with_scores[test_id].readable and without_scores[test_id].readable)
    ]
    compared_ids = [test_id for test_id in common_ids if test_id not in unreadable_tests]

    if unreadable_tests and not compared_ids:
        return JudgeComparison(
            with_skills=with_scores,
            without_skills=without_scores,
            winner="inconclusive",
            unreadable_tests=unreadable_tests,
        )

    per_test_deltas: Dict[str, Dict[str, float]] = {}
    dim_sums: Dict[str, float] = {dim: 0.0 for dim in _DIMENSIONS}
    overall_sum = 0.0

    for test_id in compared_ids:
        ws = with_scores[test_id]
        wos = without_scores[test_id]
        deltas: Dict[str, float] = {}
        for dim in _DIMENSIONS:
            delta = getattr(ws, dim) - getattr(wos, dim)
            deltas[dim] = delta
            dim_sums[dim] += delta
        deltas["overall"] = ws.overall - wos.overall
        overall_sum += deltas["overall"]
        per_test_deltas[test_id] = deltas

    overall_deltas = [deltas["overall"] for deltas in per_test_deltas.values()]
    tests_better = sum(1 for delta in overall_deltas if delta > 0)
    tests_worse = sum(1 for delta in overall_deltas if delta < 0)

    n = len(compared_ids) if compared_ids else 1
    mean_deltas = {dim: round(dim_sums[dim] / n, 3) for dim in _DIMENSIONS}
    mean_deltas["overall"] = round(overall_sum / n, 3)

    if mean_deltas["overall"] > 0:
        winner = "with_skills"
    elif mean_deltas["overall"] < 0:
        winner = "without_skills"
    else:
        winner = "tie"

    return JudgeComparison(
        with_skills=with_scores,
        without_skills=without_scores,
        per_test_deltas=per_test_deltas,
        mean_deltas=mean_deltas,
        winner=winner,
        unreadable_tests=unreadable_tests,
        tests_better=tests_better,
        tests_worse=tests_worse,
        tests_same=len(overall_deltas) - tests_better - tests_worse,
        p_value=sign_test_p_value(tests_better, tests_worse) if overall_deltas else None,
    )


# =============================================================================
# Report Formatting
# =============================================================================


def format_judge_report(comparison: JudgeComparison) -> str:
    """Pretty-print an A/B comparison from judge scores.

    Args:
        comparison: JudgeComparison to format

    Returns:
        Multi-line formatted report string
    """
    lines = [
        "",
        "LLM JUDGE A/B COMPARISON",
        "=" * 60,
    ]

    common_ids = sorted(set(comparison.with_skills.keys()) & set(comparison.without_skills.keys()))

    for test_id in common_ids:
        ws = comparison.with_skills[test_id]
        wos = comparison.without_skills[test_id]

        lines.append(f"\n{test_id}:")
        if test_id in comparison.unreadable_tests:
            lines.append("  LEFT OUT: unreadable judge reply")
            for score in (wos, ws):
                if not score.readable:
                    lines.append(f"  {score.condition}: {score.rationale}")
            continue

        deltas = comparison.per_test_deltas.get(test_id, {})
        lines.append(f"  {'':20s} {'Without':>10s}  {'With':>10s}  {'Delta':>8s}")
        lines.append(f"  {'':20s} {'-------':>10s}  {'----':>10s}  {'-----':>8s}")

        for dim in _DIMENSIONS:
            wos_val = getattr(wos, dim)
            ws_val = getattr(ws, dim)
            delta = deltas.get(dim, 0)
            sign = "+" if delta > 0 else ""
            lines.append(f"  {dim:20s} {wos_val:>10d}  {ws_val:>10d}  {sign}{delta:>7.0f}")

        # Overall
        delta_overall = deltas.get("overall", 0)
        sign = "+" if delta_overall > 0 else ""
        lines.append(f"  {'overall':20s} {wos.overall:>10.3f}  {ws.overall:>10.3f}  {sign}{delta_overall:>7.3f}")

    if comparison.unreadable_tests:
        compared = len(common_ids) - len(comparison.unreadable_tests)
        lines.append(f"\nCompared {compared} of {len(common_ids)} tests. Left out: {', '.join(comparison.unreadable_tests)}")

    if comparison.winner == "inconclusive":
        lines.append("\nWinner: INCONCLUSIVE (no test has two readable judge replies)")
        lines.append("=" * 60)
        return "\n".join(lines)

    # Mean deltas
    lines.append(f"\n{'Mean Deltas':}")
    lines.append("-" * 40)
    for dim in _DIMENSIONS:
        val = comparison.mean_deltas.get(dim, 0)
        sign = "+" if val > 0 else ""
        lines.append(f"  {dim:20s}  {sign}{val:.3f}")
    overall_mean = comparison.mean_deltas.get("overall", 0)
    sign = "+" if overall_mean > 0 else ""
    lines.append(f"  {'overall':20s}  {sign}{overall_mean:.3f}")

    # Winner
    lines.append("")
    if comparison.winner == "with_skills":
        lines.append(f"Winner: WITH SKILLS ({sign}{overall_mean:.3f} mean delta)")
    elif comparison.winner == "without_skills":
        lines.append(f"Winner: WITHOUT SKILLS ({sign}{overall_mean:.3f} mean delta)")
    else:
        lines.append("Winner: TIE (0.000 mean delta)")
    if comparison.p_value is not None:
        lines.append(
            f"Sign test: with skills better on {comparison.tests_better}, worse on {comparison.tests_worse}, "
            f"same on {comparison.tests_same} (two-sided p = {comparison.p_value:.3f})"
        )
        if comparison.p_value >= 0.05:
            lines.append("Not significant at the 5% level: the tests do not settle which side is better.")
    lines.append("=" * 60)

    return "\n".join(lines)

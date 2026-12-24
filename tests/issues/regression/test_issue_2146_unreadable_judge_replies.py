"""An unreadable judge reply could decide the skill A/B comparison.

GitHub PR: https://github.com/dgunning/edgartools/pull/2146

`parse_judge_response()` fills in 3 for any score it cannot read, and
`build_judge_comparison()` averaged those 3s like real scores. One refusal
turned a +0.08 win for skills into a -0.02 loss.
"""
from edgar.ai.evaluation.judge import build_judge_comparison, parse_judge_response

FAIR = '{"correctness": 4, "api_usage": 3, "conciseness": 4, "efficiency": 4}'  # 0.72
GOOD = '{"correctness": 4, "api_usage": 4, "conciseness": 4, "efficiency": 4}'  # 0.80
REFUSAL = "Sorry, I cannot score this."  # stored as 3, 3, 3, 3: 0.60


def test_a_refusal_does_not_decide_the_comparison():
    with_skills = {"TC001": GOOD, "TC002": REFUSAL}
    without_skills = {"TC001": FAIR, "TC002": FAIR}

    comparison = build_judge_comparison(
        {test_id: parse_judge_response(reply, test_id, "with_skills") for test_id, reply in with_skills.items()},
        {test_id: parse_judge_response(reply, test_id, "without_skills") for test_id, reply in without_skills.items()},
    )

    # TC001 alone: 0.80 - 0.72. With the refusal: (0.08 + 0.60 - 0.72) / 2 = -0.02
    assert comparison.mean_deltas["overall"] == 0.08
    assert comparison.winner == "with_skills"

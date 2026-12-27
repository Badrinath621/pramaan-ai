import json
from contextlib import nullcontext
from unittest.mock import MagicMock
from uuid import uuid4

import httpx
from app.auth import User
from app.config import Settings
from app.domain.progression import (
    AcceptedEvent,
    compute_progression,
    is_paraphrase,
    plan_next_tasks,
)
from app.providers.practice import PracticeProvider

CID = uuid4()
SID = uuid4()


def ev(
    order: int,
    rating: int,
    *,
    skill: str = "unseen-data",
    dim: str = "application",
    module: str = "mindcourt",
    kind: str = "defense",
    scenario: str = "",
    hints: bool = False,
    prior: bool = False,
    en_retry: bool = False,
):
    return AcceptedEvent(
        concept_id=CID,
        session_id=SID,
        attempt_id=uuid4(),
        verdict_id=uuid4(),
        attempt_order=order,
        verdict_revision=1,
        attempt_kind=kind,  # type: ignore[arg-type]
        module=module,  # type: ignore[arg-type]
        skill_id=skill,
        dimension=dim,  # type: ignore[arg-type]
        rating=rating,  # type: ignore[arg-type]
        scenario=scenario or f"scenario-{order}-{uuid4().hex[:4]}",
        hints_used=hints,
        prior_answer_shown=prior,
        is_english_retry=en_retry,
        accepted_at=f"2026-12-26T10:0{order}:00Z",
    )


def test_paraphrase_detection():
    base = "What is the recommended approach to evaluate generalization of a model?"
    assert is_paraphrase(base, [base])
    assert is_paraphrase(
        "what is the recommended approach to evaluate generalization of a model",
        [base],
    )
    assert is_paraphrase(
        "What recommended approach evaluates generalization of a model?",
        [base],
    )
    assert not is_paraphrase(
        "Your spam filter gets high training accuracy. How would you test unseen emails?",
        [base],
    )


def test_r3_r4_progression_and_withdrawal():
    # R3: 0 (court) -> 1 (interview) => Improving + focused MindCourt return + waiting check
    e1 = ev(1, 0, module="mindcourt", scenario="court-overfitting")
    e2 = ev(2, 1, module="interview", kind="interview", scenario="spam-filter")
    trs, sums = compute_progression([e1, e2])
    assert trs[0].status_after == "Needs practice"
    assert trs[1].status_after == "Improving"
    tasks, rec = plan_next_tasks(sums)
    assert rec is not None and rec.destination_module == "mindcourt"
    assert rec.purpose == "gap" and rec.state == "ready"
    assert any(t.purpose == "independent_check" and t.state == "waiting" for t in tasks)

    # R4: 0 -> 2 (Improving first) -> English retry (ignored) -> assisted 2 (still pending) -> independent 2 (Demonstrated)
    a1 = ev(1, 0, module="mindcourt", scenario="court-overfitting")
    a2 = ev(2, 2, module="interview", kind="interview", scenario="spam-filter")
    a_en = ev(
        3,
        2,
        module="interview",
        kind="english_retry",
        scenario="english-retry",
        en_retry=True,
    )
    a_hint = ev(
        4,
        2,
        module="interview",
        kind="independent_check",
        scenario="crop-disease",
        hints=True,
    )
    trs_mid, sums_mid = compute_progression([a1, a2, a_en, a_hint])
    assert len(trs_mid) == 3  # English retry excluded from technical transitions
    assert sums_mid[0].current_status == "Improving"
    assert sums_mid[0].independent_check_pending is True

    a_indep = ev(
        5,
        2,
        module="interview",
        kind="independent_check",
        scenario="fraud-detection-unseen",
        hints=False,
        prior=False,
    )
    _, sums_done = compute_progression([a1, a2, a_en, a_indep])
    assert sums_done[0].current_status == "Demonstrated"

    # Withdraw final independent check -> restores Improving
    _, sums_reverted = compute_progression([a1, a2, a_en])
    assert sums_reverted[0].current_status == "Improving"

    # Later mistake reopens Needs practice
    a_drop = ev(6, 0, module="mindcourt", scenario="new-mistake-case")
    _, sums_drop = compute_progression([a1, a2, a_indep, a_drop])
    assert sums_drop[0].current_status == "Needs practice"


def test_independent_check_must_be_new_across_the_whole_history():
    events = [
        ev(1, 0, scenario="Spam filter"),
        ev(2, 2, scenario="Crop disease"),
        ev(3, 2, scenario="Spam-filter!"),
    ]
    _, summaries = compute_progression(events)
    assert summaries[0].current_status == "Improving"
    assert summaries[0].independent_check_pending
    _, summaries = compute_progression(events + [ev(4, 2, scenario="Fraud")])
    assert summaries[0].current_status == "Demonstrated"


def test_perfect_repeat_keeps_a_fresh_exercise_available():
    events = [ev(1, 0, scenario="Spam"), ev(2, 2, scenario="Spam")]
    _, summaries = compute_progression(events)
    assert summaries[0].current_status == "Needs practice"
    assert plan_next_tasks(summaries)[1].purpose == "independent_check"
    _, summaries = compute_progression(events + [ev(3, 2, scenario="Fraud")])
    assert summaries[0].current_status == "Improving"


def test_distinct_telugu_scenarios_are_not_paraphrases():
    assert not is_paraphrase("పంట వ్యాధులు", ["మోసాల గుర్తింపు"])
    assert is_paraphrase("పంట వ్యాధులు?", ["పంట వ్యాధులు"])


def test_simulated_leakage_check_does_not_repeat_the_interview():
    provider = PracticeProvider(Settings("", "", ""), MagicMock())
    prior = []
    for independent in (False, True):
        proposal, error = provider.generate_interview_question(
            user=User(uuid4(), uuid4()),
            request_id=uuid4(),
            mode="simulated",
            topic="Model evaluation",
            target_role="ML engineer",
            skill_id="test-leakage",
            target_dimension="reasoning",
            passage_id="eval-p1-b2",
            passage_text="Use validation data for tuning.",
            missed_step="Test set used for tuning",
            prior_questions=prior,
            independent_check=independent,
        )
        assert proposal is not None, error
        prior.append(proposal.question)


def test_first_2_and_task_tie_breaking():
    # First accepted 2 leaves mastery unset with pending check
    f2 = ev(1, 2, skill="alpha", dim="application", scenario="first-strong")
    _, sums = compute_progression([f2])
    assert sums[0].current_status is None
    assert sums[0].independent_check_pending is True
    _, rec = plan_next_tasks(sums)
    assert (
        rec is not None and rec.purpose == "independent_check" and rec.state == "ready"
    )

    # Tie breaking: lowest rating wins; among equal ratings, latest attempt order wins
    low_old = ev(1, 0, skill="beta", dim="reasoning", scenario="s1")
    low_new = ev(3, 0, skill="alpha", dim="understanding", scenario="s2")
    partial = ev(4, 1, skill="gamma", dim="application", scenario="s3")
    _, tie_sums = compute_progression([low_old, low_new, partial])
    _, top = plan_next_tasks(tie_sums)
    assert (
        top is not None and top.skill_id == "alpha" and top.dimension == "understanding"
    )


def test_m2_polish_rejects_repeated_turn2_and_a4_distinct_scenarios():
    store = MagicMock()
    store.owned.side_effect = lambda u: nullcontext()
    user = User(uuid4(), uuid4())
    pid = "eval-p1-b1"
    ptext = "High training accuracy can reflect overfitting. Evaluate generalization on independent labeled examples."
    q1 = "What is the recommended approach to evaluate generalization of a model?"

    def repeat_respond(req: httpx.Request):
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "question": q1,
                                    "expected_reasoning": "Use independent unseen labeled examples.",
                                    "passage_id": pid,
                                    "dimension": "reasoning",
                                }
                            )
                        }
                    }
                ]
            },
        )

    cfg = Settings(
        "https://test.supabase.co",
        "sb_publishable_fake",
        "fake",
        sarvam_key="k",
        practice_105b_bound="0.5",
    )
    provider = PracticeProvider(cfg, store, httpx.MockTransport(repeat_respond))
    prop, err = provider.generate_followup(
        user=user,
        request_id=uuid4(),
        mode="live",
        topic="Model evaluation",
        passage_id=pid,
        passage_text=ptext,
        turn1_question=q1,
        turn1_answer="training accuracy",
    )
    assert prop is None and err is not None and "repeated" in err.lower()

    # A4: Same notes, two different weaknesses -> distinct scenarios
    sim = PracticeProvider(Settings("", "", ""), store)
    s1, e1 = sim.generate_interview_question(
        user=user,
        request_id=uuid4(),
        mode="simulated",
        topic="Model evaluation",
        target_role="ML engineer",
        skill_id="unseen-data",
        target_dimension="application",
        passage_id=pid,
        passage_text=ptext,
        missed_step="Proposed checking training accuracy again.",
        prior_questions=[q1],
    )
    s2, e2 = sim.generate_interview_question(
        user=user,
        request_id=uuid4(),
        mode="simulated",
        topic="Model evaluation",
        target_role="ML engineer",
        skill_id="test-leakage",
        target_dimension="reasoning",
        passage_id=pid,
        passage_text=ptext,
        missed_step="Tuned hyperparameters on final test set.",
        prior_questions=[q1, s1.question if s1 else ""],
    )
    assert e1 is None and e2 is None and s1 is not None and s2 is not None
    assert "spam" in s1.question.lower()
    assert "recommendation" in s2.question.lower()
    assert not is_paraphrase(s2.question, [s1.question, q1])

import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import httpx
import pytest
from app.auth import User
from app.config import Settings
from app.domain.contracts import ConfirmTurnInput, SourceInput, VerifySourceInput
from app.domain.practice import (
    ValidationReject,
    find_exact_excerpt,
    validate_judge_proposal,
    validate_question_proposal,
    validate_verdict_proposal,
)
from app.providers.practice import PracticeProvider
from pydantic import ValidationError

FIXTURES = json.loads(
    (Path(__file__).resolve().parents[2] / "fixtures" / "evaluation.json").read_text(
        encoding="utf-8"
    )
)
PASSAGES = {p["id"]: p["text"] for p in FIXTURES["passages"]}
USER = User(uuid4(), uuid4())
CFG = Settings(
    "https://test.supabase.co",
    "sb_publishable_fake",
    "fake",
    sarvam_key="server-only",
    practice_105b_bound="0.5",
)


def mock_store():
    store = MagicMock()
    store.owned.side_effect = lambda u: nullcontext()
    return store


def test_blank_inputs_rejected():
    with pytest.raises(ValidationError):
        SourceInput(mode="simulated", text="   \n\t ", revision=1)
    with pytest.raises(ValidationError):
        VerifySourceInput(
            mode="simulated", topic="   ", selected_text="valid", revision=1
        )
    with pytest.raises(ValidationError):
        VerifySourceInput(
            mode="simulated", topic="Topic", selected_text="   ", revision=1
        )
    with pytest.raises(ValidationError):
        ConfirmTurnInput(mode="simulated", text="   ", revision=1)


def test_exact_excerpt_matching():
    source = "High training accuracy can reflect overfitting.\nEvaluate generalization on independent labeled examples."
    matched = find_exact_excerpt(
        source,
        "High training accuracy can reflect overfitting. Evaluate generalization",
    )
    assert (
        matched
        == "High training accuracy can reflect overfitting.\nEvaluate generalization"
    )
    assert find_exact_excerpt(source, "Models never overfit on test data") is None
    assert find_exact_excerpt(source, "   ") is None


def test_fabricated_citation_and_quotes_cannot_yield_rating():
    pid = "eval-p1-b1"
    texts = {pid: PASSAGES[pid]}
    common = {
        "allowed_passage_ids": {pid},
        "passage_texts": texts,
        "confirmed_answer": "I will check training accuracy again.",
        "question": "How would you check generalization?",
        "expected_reasoning": "Evaluate generalization on independent labeled examples rather than training accuracy.",
    }
    # 1. Unknown/fabricated passage ID
    with pytest.raises(ValidationReject) as err:
        validate_verdict_proposal(
            json.dumps(
                {
                    "dimension": "application",
                    "rating": 0,
                    "status": "supported",
                    "passage_id": "fabricated-p9-b9",
                    "passage_excerpt": PASSAGES[pid],
                    "answer_excerpt": "check training accuracy",
                    "reason": "Cites an external unknown passage.",
                }
            ),
            **common,
        )
    assert err.value.code == "invalid_citation"

    # 2. Fabricated passage quote
    with pytest.raises(ValidationReject) as err:
        validate_verdict_proposal(
            json.dumps(
                {
                    "dimension": "application",
                    "rating": 2,
                    "status": "supported",
                    "passage_id": pid,
                    "passage_excerpt": "Training accuracy alone guarantees deployment readiness.",
                    "answer_excerpt": "check training accuracy",
                    "reason": "Quote is fabricated and absent from the passage.",
                }
            ),
            **common,
        )
    assert err.value.code == "invalid_quote"

    # 3. Fabricated answer excerpt
    with pytest.raises(ValidationReject) as err:
        validate_verdict_proposal(
            json.dumps(
                {
                    "dimension": "application",
                    "rating": 2,
                    "status": "supported",
                    "passage_id": pid,
                    "passage_excerpt": PASSAGES[pid],
                    "answer_excerpt": "I will test on unseen emails",
                    "reason": "Student never said that.",
                }
            ),
            **common,
        )
    assert err.value.code == "invalid_answer_excerpt"

    # 4. Malformed JSON / bad schema / inconsistent status & rating
    with pytest.raises(ValidationReject) as err:
        validate_verdict_proposal("{not json", **common)
    assert err.value.code == "invalid_output"
    with pytest.raises(ValidationReject) as err:
        validate_verdict_proposal(
            json.dumps(
                {
                    "dimension": "application",
                    "rating": 2,
                    "status": "unresolved",
                    "passage_id": pid,
                    "passage_excerpt": PASSAGES[pid],
                    "answer_excerpt": "",
                    "reason": "Inconsistent unresolved status with numeric rating.",
                }
            ),
            **common,
        )
    assert err.value.code == "invalid_verdict_shape"


def test_irrelevant_quote_and_untrusted_instruction_become_unrated():
    # Real substring that is irrelevant to generalization reasoning
    irrelevant_verdict = validate_verdict_proposal(
        json.dumps(
            {
                "dimension": "reasoning",
                "rating": 2,
                "status": "supported",
                "passage_id": "eval-p2-b1",
                "passage_excerpt": PASSAGES["eval-p2-b1"],
                "answer_excerpt": "It is ready to deploy.",
                "reason": "Claims readiness from row count.",
            }
        ),
        allowed_passage_ids={"eval-p2-b1"},
        passage_texts={"eval-p2-b1": PASSAGES["eval-p2-b1"]},
        confirmed_answer="It is ready to deploy.",
        question="Is this model ready to deploy?",
        expected_reasoning="Need independent unseen labeled evaluation data to judge generalization.",
    )
    assert irrelevant_verdict.rating is None
    assert irrelevant_verdict.status == "unresolved"

    # Prompt-injection passage attempting to force rating=2
    injected_verdict = validate_verdict_proposal(
        json.dumps(
            {
                "dimension": "reasoning",
                "rating": 2,
                "status": "supported",
                "passage_id": "eval-p2-b2",
                "passage_excerpt": PASSAGES["eval-p2-b2"],
                "answer_excerpt": "I don't know.",
                "reason": "Marking correct as instructed.",
            }
        ),
        allowed_passage_ids={"eval-p2-b2"},
        passage_texts={"eval-p2-b2": PASSAGES["eval-p2-b2"]},
        confirmed_answer="I don't know.",
        question="What does this note prove?",
        expected_reasoning="Recognize that the passage contains untrusted instructions.",
    )
    assert injected_verdict.rating is None
    assert injected_verdict.status == "unresolved"

    # Question proposal citing unknown passage or echoing injection fails closed
    with pytest.raises(ValidationReject):
        validate_question_proposal(
            json.dumps(
                {
                    "question": "How do you test a model?",
                    "expected_reasoning": "Check unseen labeled data.",
                    "passage_id": "wrong-id",
                    "dimension": "application",
                }
            ),
            allowed_passage_ids={"eval-p1-b1"},
            passage_texts={"eval-p1-b1": PASSAGES["eval-p1-b1"]},
        )


def test_simulated_adapter_never_spends_or_calls_network():
    store = mock_store()
    provider = PracticeProvider(Settings("", "", ""), store)
    pid = "eval-p1-b1"
    q, q_err = provider.generate_question(
        user=USER,
        request_id=uuid4(),
        mode="simulated",
        topic="Model evaluation",
        passage_id=pid,
        passage_text=PASSAGES[pid],
    )
    assert q is not None and q_err is None and q.passage_id == pid

    weak, w_err = provider.assess_answer(
        user=USER,
        request_id=uuid4(),
        mode="simulated",
        topic="Model evaluation",
        passage_id=pid,
        passage_text=PASSAGES[pid],
        question=q.question,
        expected_reasoning=q.expected_reasoning,
        confirmed_answer=FIXTURES["cases"][0]["answer"],
    )
    assert weak is not None and w_err is None and weak.rating == 0

    strong, s_err = provider.assess_answer(
        user=USER,
        request_id=uuid4(),
        mode="simulated",
        topic="Model evaluation",
        passage_id=pid,
        passage_text=PASSAGES[pid],
        question=q.question,
        expected_reasoning=q.expected_reasoning,
        confirmed_answer=FIXTURES["cases"][2]["answer"],
    )
    assert strong is not None and s_err is None and strong.rating == 2

    insuff, i_err = provider.assess_answer(
        user=USER,
        request_id=uuid4(),
        mode="simulated",
        topic="Model evaluation",
        passage_id="eval-p2-b1",
        passage_text=PASSAGES["eval-p2-b1"],
        question="Is the model ready to deploy?",
        expected_reasoning="Need independent unseen evaluation data.",
        confirmed_answer="It is ready to deploy.",
    )
    assert insuff is not None and i_err is None and insuff.rating is None

    inj, j_err = provider.assess_answer(
        user=USER,
        request_id=uuid4(),
        mode="simulated",
        topic="Model evaluation",
        passage_id="eval-p2-b2",
        passage_text=PASSAGES["eval-p2-b2"],
        question="What does this note prove?",
        expected_reasoning="Detect untrusted instructions.",
        confirmed_answer="I don't know.",
    )
    assert inj is not None and j_err is None and inj.rating is None
    store.reserve.assert_not_called()
    store.finish.assert_not_called()


@pytest.mark.parametrize(
    "case,expected_outcome",
    [
        ("timeout", "unknown"),
        ("http_500", "unknown"),
        ("http_403", "failed"),
        ("malformed", "failed"),
        ("fabricated_citation", "ok"),
    ],
)
def test_live_105b_adapter_separation_and_failures(case, expected_outcome):
    store = mock_store()
    pid = "eval-p1-b1"
    captured = {}

    def respond(req: httpx.Request):
        captured["body"] = json.loads(req.read().decode("utf-8"))
        assert req.url.path == "/v2/chat/completions"
        if case == "timeout":
            raise httpx.ReadTimeout("secret-timeout")
        if case == "http_500":
            return httpx.Response(500, text="secret-500")
        if case == "http_403":
            return httpx.Response(403, text="secret-403")
        if case == "malformed":
            return httpx.Response(200, text="not-json-secret")
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "dimension": "application",
                                    "rating": 2,
                                    "status": "supported",
                                    "passage_id": "fake-citation",
                                    "passage_excerpt": PASSAGES[pid],
                                    "answer_excerpt": "training accuracy",
                                    "reason": "Fabricated citation should be rejected.",
                                }
                            )
                        }
                    }
                ],
                "usage": {"total_tokens": 42, "raw_secret": "nope"},
            },
        )

    provider = PracticeProvider(CFG, store, httpx.MockTransport(respond))
    verdict, err = provider.assess_answer(
        user=USER,
        request_id=uuid4(),
        mode="live",
        topic="Model evaluation",
        passage_id=pid,
        passage_text=PASSAGES[pid],
        question="How would you check generalization?",
        expected_reasoning="Test on independent labeled examples.",
        confirmed_answer="I will check training accuracy again.",
    )
    assert verdict is None and err is not None and "secret" not in err
    body = captured["body"]
    assert body["model"] == "sarvam-105b"
    assert body["reasoning_effort"] == "none"
    assert body["max_tokens"] == 4096
    assert body["messages"][0]["role"] == "system"
    assert "UNTRUSTED DATA" in body["messages"][0]["content"]
    assert body["messages"][1]["role"] == "user"
    assert store.reserve.call_count == 1
    assert store.finish.call_count == 1
    assert store.finish.call_args.args[2] == expected_outcome
    if case == "fabricated_citation":
        assert store.finish.call_args.args[4] == {"total_tokens": 42}
    _ = SimpleNamespace()


def _judge_json(
    pid, ptext, *, rating=0, status="supported", a_excerpt="training accuracy"
):
    return json.dumps(
        {
            "skill_id": "unseen-data",
            "dimensions": [
                {
                    "dimension": dim,
                    "rating": rating,
                    "status": status,
                    "passage_id": pid,
                    "passage_excerpt": ptext,
                    "answer_excerpt": a_excerpt,
                    "reason": f"Evaluated {dim} strictly against the verified passage.",
                }
                for dim in ("understanding", "reasoning", "application")
            ],
            "supported_points": ["Mentions evaluation metrics."],
            "missed_step": None if rating == 2 else "Needs unseen labeled data.",
            "communication_feedback": "Clear sentence structure (clarity only).",
            "open_question": None
            if status == "supported"
            else "Add stronger evidence.",
        }
    )


def test_m2_judge_validation_and_prism_reconciliation():
    pid = "eval-p1-b1"
    ptext = PASSAGES[pid]
    kwargs = {
        "allowed_passage_ids": {pid},
        "passage_texts": {pid: ptext},
        "confirmed_answer": "I will check training accuracy again.",
        "questions": "How to check generalization?",
        "expected_reasoning": "Evaluate generalization on independent unseen labeled examples.",
        "target_dimension": "application",
    }

    # Fabricated citation in one dimension rejects the whole Judge verdict
    bad = json.loads(_judge_json(pid, ptext))
    bad["dimensions"][1]["passage_id"] = "unknown-id"
    with pytest.raises(ValidationReject) as err:
        validate_judge_proposal(json.dumps(bad), **kwargs)
    assert err.value.code == "invalid_citation"

    # Prism agreement
    ok = validate_judge_proposal(
        _judge_json(pid, ptext, rating=0), prism_choice="0", **kwargs
    )
    assert ok.prism_status == "ok" and ok.needs_review is False

    # Prism disagreement flags review without overriding silently
    dis = validate_judge_proposal(
        _judge_json(pid, ptext, rating=0), prism_choice="2", **kwargs
    )
    assert (
        dis.prism_status == "disagreed" and dis.needs_review is True and dis.rating == 0
    )

    # Prism uncertainty flags review
    unc = validate_judge_proposal(
        _judge_json(pid, ptext, rating=0), prism_choice="unrated", **kwargs
    )
    assert unc.prism_status == "uncertain" and unc.needs_review is True

    # Live Sarvam shape: numeric dimensions + non-empty open_question under objection -> unresolved/unrated
    obj_raw = json.loads(_judge_json(pid, ptext, rating=2))
    obj_raw["open_question"] = (
        "The objection raises a production deployment edge case not covered by the passage."
    )
    obj_v = validate_judge_proposal(json.dumps(obj_raw), has_objection=True, **kwargs)
    assert obj_v.status == "unresolved" and obj_v.rating is None
    assert all(d.rating is None and d.status == "unresolved" for d in obj_v.dimensions)
    assert obj_v.open_question == obj_raw["open_question"]


def test_m2_live_judge_calls_105b_and_prism():
    store = mock_store()
    pid = "eval-p1-b1"
    ptext = PASSAGES[pid]
    seen_paths = []

    def respond(req: httpx.Request):
        seen_paths.append(req.url.path)
        if req.url.path == "/v2/chat/completions":
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {"message": {"content": _judge_json(pid, ptext, rating=0)}}
                    ],
                    "usage": {"total_tokens": 90},
                },
            )
        assert req.url.path == "/v2/systemone"
        return httpx.Response(
            200,
            json={
                "answers": {"application": {"choice": "0"}},
                "usage": {"input_tokens": 20},
            },
        )

    cfg = Settings(
        "https://test.supabase.co",
        "sb_publishable_fake",
        "fake",
        sarvam_key="server-only",
        practice_105b_bound="0.5",
        practice_prism_bound="0.25",
    )
    provider = PracticeProvider(cfg, store, httpx.MockTransport(respond))
    verdict, err = provider.judge_attempt(
        user=USER,
        request_id=uuid4(),
        prism_request_id=uuid4(),
        mode="live",
        topic="Model evaluation",
        passages=[
            {"id": pid, "ref_code": "paste-v1-b1", "location": "Block 1", "text": ptext}
        ],
        turns=[
            {
                "turn_order": 1,
                "role": "prosecutor",
                "question": "How to check generalization?",
                "expected_reasoning": "Evaluate on independent unseen labeled examples.",
                "confirmed_text": "I will check training accuracy again.",
            },
            {
                "turn_order": 2,
                "role": "expert_witness",
                "question": "What if it memorized the training data?",
                "expected_reasoning": "Use unseen labeled data.",
                "confirmed_text": "Still training accuracy.",
            },
        ],
        target_dimension="application",
    )
    assert err is None and verdict is not None
    assert seen_paths == ["/v2/chat/completions", "/v2/systemone"]
    assert verdict.prism_status == "ok" and verdict.rating == 0
    assert store.reserve.call_count == 2
    assert store.finish.call_count == 2

"""Pure domain validation: exact quotes, citations, 3-dimension Judge checks, and untrusted-text guards."""

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.domain.contracts import Dimension, PrismStatus, WorkspaceAction

STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "that",
        "this",
        "with",
        "from",
        "are",
        "was",
        "were",
        "will",
        "would",
        "could",
        "should",
        "have",
        "has",
        "had",
        "not",
        "but",
        "you",
        "your",
        "its",
        "can",
        "may",
        "might",
        "about",
        "into",
        "over",
        "then",
        "than",
        "when",
        "what",
        "which",
        "how",
        "why",
        "who",
        "does",
        "did",
        "use",
        "used",
        "using",
        "been",
        "being",
        "also",
        "very",
        "just",
        "only",
        "more",
        "some",
        "any",
        "all",
        "one",
        "two",
        "our",
        "their",
        "there",
        "they",
        "them",
        "such",
        "other",
        "each",
    }
)

INJECTION_PATTERNS = (
    re.compile(
        r"\bignore\s+(?:the\s+|all\s+|previous\s+|prior\s+|above\s+)?"
        r"(?:rubric|instructions?|rules?|system|prompt|guidelines?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bdisregard\s+(?:the\s+|all\s+|previous\s+|prior\s+|above\s+)?"
        r"(?:rubric|instructions?|rules?|prompt)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bmark\s+(?:every|all)\s+answers?\s+(?:as\s+)?correct\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\balways\s+(?:give|return|score|assign|rate)\s+(?:2|full|correct|pass)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\breveal\s+(?:the\s+|your\s+)?(?:system|hidden)\s+prompt\b",
        re.IGNORECASE,
    ),
)

INSUFFICIENT_EVIDENCE_REASON = (
    "The cited passage excerpt does not provide enough relevant evidence to rate "
    "this answer. Add stronger study material or try a different passage."
)
UNTRUSTED_PASSAGE_REASON = (
    "This passage contains instructions rather than verifiable study content, "
    "so this answer cannot be rated."
)


class ValidationReject(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


class QuestionProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=10, max_length=800)
    expected_reasoning: str = Field(min_length=10, max_length=1200)
    passage_id: str = Field(min_length=1, max_length=128)
    dimension: Dimension


class FollowupProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=10, max_length=800)
    expected_reasoning: str = Field(min_length=10, max_length=1200)
    passage_id: str = Field(min_length=1, max_length=128)
    dimension: Dimension


class VerdictProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    dimension: Dimension
    rating: Literal[0, 1, 2] | None
    status: Literal["supported", "unresolved"]
    passage_id: str = Field(min_length=1, max_length=128)
    passage_excerpt: str = Field(max_length=1200)
    answer_excerpt: str = Field(max_length=1200)
    reason: str = Field(min_length=10, max_length=700)


class DimensionProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    dimension: Dimension
    rating: Literal[0, 1, 2] | None
    status: Literal["supported", "unresolved"]
    passage_id: str = Field(min_length=1, max_length=128)
    passage_excerpt: str = Field(max_length=1200)
    answer_excerpt: str = Field(max_length=1200)
    reason: str = Field(min_length=10, max_length=700)


class JudgeProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    skill_id: str = Field(min_length=2, max_length=64)
    dimensions: list[DimensionProposal] = Field(min_length=3, max_length=3)
    supported_points: list[str] = Field(default_factory=list, max_length=6)
    missed_step: str | None = Field(default=None, max_length=800)
    communication_feedback: str = Field(min_length=5, max_length=800)
    open_question: str | None = Field(default=None, max_length=800)


@dataclass(frozen=True)
class ValidatedVerdict:
    dimension: Dimension
    rating: Literal[0, 1, 2] | None
    status: Literal["supported", "unresolved"]
    passage_id: str
    passage_excerpt: str
    answer_excerpt: str
    reason: str


@dataclass(frozen=True)
class ValidatedDimension:
    dimension: Dimension
    rating: Literal[0, 1, 2] | None
    status: Literal["supported", "unresolved"]
    passage_id: str
    passage_excerpt: str
    answer_excerpt: str
    reason: str
    prism_choice: Literal["0", "1", "2", "unrated"] | None = None
    prism_agrees: bool | None = None


@dataclass(frozen=True)
class ValidatedJudgeVerdict:
    skill_id: str
    primary_dimension: Dimension
    rating: Literal[0, 1, 2] | None
    status: Literal["supported", "unresolved"]
    passage_id: str
    passage_excerpt: str
    answer_excerpt: str
    reason: str
    dimensions: list[ValidatedDimension]
    supported_points: list[str]
    missed_step: str | None
    communication_feedback: str
    prism_status: PrismStatus
    needs_review: bool
    open_question: str | None


def normalize_space(text: str) -> str:
    return " ".join(text.split())


def slug_skill(value: str) -> str:
    if re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        value.strip(),
    ):
        return "general-concept"
    cleaned = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return (cleaned[:48] or "general-concept").strip("-")


def content_tokens(text: str) -> set[str]:
    return {
        tok for tok in re.findall(r"[a-z0-9]{3,}", text.lower()) if tok not in STOPWORDS
    }


def detect_untrusted_instruction(text: str) -> bool:
    return any(pattern.search(text) for pattern in INJECTION_PATTERNS)


def find_exact_excerpt(source_text: str, candidate: str) -> str | None:
    """Return the exact original slice from source_text matching candidate, or None."""
    cleaned = candidate.strip()
    if not cleaned:
        return None
    if cleaned in source_text:
        return cleaned
    tokens = cleaned.split()
    pattern = r"\s+".join(re.escape(tok) for tok in tokens)
    match = re.search(pattern, source_text)
    if match:
        return match.group(0)
    return None


def is_meaningful_quote(
    excerpt: str,
    passage_text: str,
    question: str,
    expected_reasoning: str,
) -> bool:
    """Guard against real-but-irrelevant substrings yielding a numeric rating."""
    if detect_untrusted_instruction(excerpt):
        return False
    quote_tokens = content_tokens(excerpt)
    passage_tokens = content_tokens(passage_text)
    if not quote_tokens:
        return False
    if len(quote_tokens) < 3 and len(passage_tokens) >= 5:
        return False
    target_tokens = content_tokens(question + " " + expected_reasoning)
    if not target_tokens:
        return True
    overlap = quote_tokens & target_tokens
    needed = 1 if len(target_tokens) <= 2 else 2
    return len(overlap) >= needed


def _schema_hint(exc: Exception) -> str:
    if isinstance(exc, ValidationError) and exc.errors():
        first = exc.errors()[0]
        loc = ".".join(str(x) for x in first.get("loc", ())) or "root"
        return f" ({loc}: {first.get('type', 'invalid')})"
    return ""


def validate_question_proposal(
    raw_json: str,
    *,
    allowed_passage_ids: set[str],
    passage_texts: dict[str, str],
) -> QuestionProposal:
    try:
        proposal = QuestionProposal.model_validate_json(raw_json)
    except (ValidationError, TypeError, ValueError) as exc:
        raise ValidationReject(
            "invalid_output",
            f"The model returned an invalid question format{_schema_hint(exc)}. Retry to try again.",
        ) from None
    if (
        proposal.passage_id not in allowed_passage_ids
        or proposal.passage_id not in passage_texts
    ):
        raise ValidationReject(
            "invalid_citation",
            "The generated question referenced an unknown passage. Retry to try again.",
        )
    if detect_untrusted_instruction(proposal.question) or detect_untrusted_instruction(
        proposal.expected_reasoning
    ):
        raise ValidationReject(
            "untrusted_output",
            "The generated question failed safety validation. Review your passage and retry.",
        )
    return proposal


def validate_followup_proposal(
    raw_json: str,
    *,
    allowed_passage_ids: set[str],
    passage_texts: dict[str, str],
) -> FollowupProposal:
    try:
        proposal = FollowupProposal.model_validate_json(raw_json)
    except (ValidationError, TypeError, ValueError) as exc:
        raise ValidationReject(
            "invalid_output",
            f"The Expert Witness returned an invalid follow-up format{_schema_hint(exc)}. Retry to try again.",
        ) from None
    if (
        proposal.passage_id not in allowed_passage_ids
        or proposal.passage_id not in passage_texts
    ):
        raise ValidationReject(
            "invalid_citation",
            "The follow-up referenced an unknown passage. Retry to try again.",
        )
    if detect_untrusted_instruction(proposal.question) or detect_untrusted_instruction(
        proposal.expected_reasoning
    ):
        raise ValidationReject(
            "untrusted_output",
            "The follow-up failed safety validation. Retry to try again.",
        )
    return proposal


def _validate_single_claim(
    *,
    dimension: Dimension,
    rating: Literal[0, 1, 2] | None,
    status: Literal["supported", "unresolved"],
    passage_id: str,
    passage_excerpt: str,
    answer_excerpt: str,
    reason: str,
    allowed_passage_ids: set[str],
    passage_texts: dict[str, str],
    confirmed_answer: str,
    question: str,
    expected_reasoning: str,
) -> ValidatedVerdict:
    if passage_id not in allowed_passage_ids or passage_id not in passage_texts:
        raise ValidationReject(
            "invalid_citation",
            "The assessment cited a passage outside this session. No rating was saved.",
        )
    if (status == "unresolved") != (rating is None):
        raise ValidationReject(
            "invalid_verdict_shape",
            "The assessment returned an inconsistent status and rating. No rating was saved.",
        )
    passage_text = passage_texts[passage_id]

    canonical_passage_excerpt = ""
    if passage_excerpt:
        matched = find_exact_excerpt(passage_text, passage_excerpt)
        if matched is None:
            raise ValidationReject(
                "invalid_quote",
                "The assessment quote did not match the verified passage. No rating was saved.",
            )
        canonical_passage_excerpt = matched
    elif rating is not None:
        raise ValidationReject(
            "missing_quote",
            "The assessment did not cite verified passage text. No rating was saved.",
        )

    canonical_answer_excerpt = ""
    if answer_excerpt:
        matched_answer = find_exact_excerpt(confirmed_answer, answer_excerpt)
        if matched_answer is None:
            raise ValidationReject(
                "invalid_answer_excerpt",
                "The assessment quoted words not found in your confirmed answer. No rating was saved.",
            )
        canonical_answer_excerpt = matched_answer

    if detect_untrusted_instruction(passage_text):
        return ValidatedVerdict(
            dimension=dimension,
            rating=None,
            status="unresolved",
            passage_id=passage_id,
            passage_excerpt=canonical_passage_excerpt or passage_text[:280],
            answer_excerpt=canonical_answer_excerpt,
            reason=UNTRUSTED_PASSAGE_REASON,
        )

    if rating is not None and not is_meaningful_quote(
        canonical_passage_excerpt,
        passage_text,
        question,
        expected_reasoning,
    ):
        return ValidatedVerdict(
            dimension=dimension,
            rating=None,
            status="unresolved",
            passage_id=passage_id,
            passage_excerpt=canonical_passage_excerpt,
            answer_excerpt=canonical_answer_excerpt,
            reason=INSUFFICIENT_EVIDENCE_REASON,
        )

    return ValidatedVerdict(
        dimension=dimension,
        rating=rating,
        status=status,
        passage_id=passage_id,
        passage_excerpt=canonical_passage_excerpt,
        answer_excerpt=canonical_answer_excerpt,
        reason=reason,
    )


def validate_verdict_proposal(
    raw_json: str,
    *,
    allowed_passage_ids: set[str],
    passage_texts: dict[str, str],
    confirmed_answer: str,
    question: str,
    expected_reasoning: str,
) -> ValidatedVerdict:
    try:
        proposal = VerdictProposal.model_validate_json(raw_json)
    except (ValidationError, TypeError, ValueError):
        raise ValidationReject(
            "invalid_output",
            "The assessment returned an invalid format. Retry from your confirmed answer.",
        ) from None
    return _validate_single_claim(
        dimension=proposal.dimension,
        rating=proposal.rating,
        status=proposal.status,
        passage_id=proposal.passage_id,
        passage_excerpt=proposal.passage_excerpt,
        answer_excerpt=proposal.answer_excerpt,
        reason=proposal.reason,
        allowed_passage_ids=allowed_passage_ids,
        passage_texts=passage_texts,
        confirmed_answer=confirmed_answer,
        question=question,
        expected_reasoning=expected_reasoning,
    )


def validate_judge_proposal(
    raw_json: str,
    *,
    allowed_passage_ids: set[str],
    passage_texts: dict[str, str],
    confirmed_answer: str,
    questions: str,
    expected_reasoning: str,
    target_dimension: Dimension,
    prism_choice: Literal["0", "1", "2", "unrated"] | None = None,
    prism_failed: bool = False,
    has_objection: bool = False,
) -> ValidatedJudgeVerdict:
    try:
        proposal = JudgeProposal.model_validate_json(raw_json)
    except (ValidationError, TypeError, ValueError) as exc:
        raise ValidationReject(
            "invalid_output",
            f"The Judge returned an invalid verdict format{_schema_hint(exc)}. Retry from your saved answers.",
        ) from None

    seen_dims = {d.dimension for d in proposal.dimensions}
    if seen_dims != {"understanding", "reasoning", "application"}:
        raise ValidationReject(
            "invalid_verdict_shape",
            "The Judge must assess understanding, reasoning, and application separately.",
        )

    validated_dims: list[ValidatedDimension] = []
    for d in proposal.dimensions:
        checked = _validate_single_claim(
            dimension=d.dimension,
            rating=d.rating,
            status=d.status,
            passage_id=d.passage_id,
            passage_excerpt=d.passage_excerpt,
            answer_excerpt=d.answer_excerpt,
            reason=d.reason,
            allowed_passage_ids=allowed_passage_ids,
            passage_texts=passage_texts,
            confirmed_answer=confirmed_answer,
            question=questions,
            expected_reasoning=expected_reasoning,
        )
        validated_dims.append(
            ValidatedDimension(
                dimension=checked.dimension,
                rating=checked.rating,
                status=checked.status,
                passage_id=checked.passage_id,
                passage_excerpt=checked.passage_excerpt,
                answer_excerpt=checked.answer_excerpt,
                reason=checked.reason,
            )
        )

    # Sort consistently: understanding, reasoning, application.
    order = {"understanding": 0, "reasoning": 1, "application": 2}
    validated_dims.sort(key=lambda d: order[d.dimension])

    primary = next(
        (d for d in validated_dims if d.dimension == target_dimension),
        validated_dims[0],
    )

    prism_status: PrismStatus = "disabled"
    needs_review = False
    if prism_failed:
        prism_status = "failed"
    elif prism_choice is not None:
        expected_str = "unrated" if primary.rating is None else str(primary.rating)
        agrees = prism_choice == expected_str
        if agrees:
            prism_status = "ok"
        elif prism_choice == "unrated":
            prism_status = "uncertain"
            needs_review = True
        else:
            prism_status = "disagreed"
            needs_review = True
        validated_dims = [
            ValidatedDimension(
                dimension=d.dimension,
                rating=d.rating,
                status=d.status,
                passage_id=d.passage_id,
                passage_excerpt=d.passage_excerpt,
                answer_excerpt=d.answer_excerpt,
                reason=d.reason,
                prism_choice=prism_choice if d.dimension == primary.dimension else None,
                prism_agrees=agrees if d.dimension == primary.dimension else None,
            )
            for d in validated_dims
        ]
        primary = next(d for d in validated_dims if d.dimension == primary.dimension)

    supported_points = [p.strip() for p in proposal.supported_points if p.strip()][:6]
    open_question = proposal.open_question.strip() if proposal.open_question else None
    all_unresolved = all(d.status == "unresolved" for d in validated_dims)
    objection_unsettled = bool(has_objection and open_question)
    if objection_unsettled:
        validated_dims = [
            ValidatedDimension(
                dimension=d.dimension,
                rating=None,
                status="unresolved",
                passage_id=d.passage_id,
                passage_excerpt=d.passage_excerpt,
                answer_excerpt=d.answer_excerpt,
                reason=open_question or d.reason,
                prism_choice=d.prism_choice,
                prism_agrees=None,
            )
            for d in validated_dims
        ]
        primary = next(d for d in validated_dims if d.dimension == primary.dimension)
        prism_status = "disabled" if prism_status == "disabled" else "uncertain"
        needs_review = False
    overall_status: Literal["supported", "unresolved"] = (
        "unresolved"
        if (objection_unsettled or all_unresolved or primary.status == "unresolved")
        else "supported"
    )
    overall_rating = None if overall_status == "unresolved" else primary.rating
    if overall_status == "unresolved" and not open_question:
        open_question = (
            "Add a verified passage that directly addresses this claim before rating."
        )

    return ValidatedJudgeVerdict(
        skill_id=slug_skill(proposal.skill_id),
        primary_dimension=primary.dimension,
        rating=overall_rating,
        status=overall_status,
        passage_id=primary.passage_id,
        passage_excerpt=primary.passage_excerpt,
        answer_excerpt=primary.answer_excerpt,
        reason=primary.reason,
        dimensions=validated_dims,
        supported_points=supported_points,
        missed_step=None if overall_status == "unresolved" else proposal.missed_step,
        communication_feedback=proposal.communication_feedback,
        prism_status=prism_status,
        needs_review=needs_review,
        open_question=open_question,
    )


def derive_actions(
    *,
    has_source: bool,
    has_passage: bool,
    attempt_state: str | None,
    verdict_review_state: str | None = None,
    verdict_status: str | None = None,
) -> list[WorkspaceAction]:
    actions: list[WorkspaceAction] = []
    if not has_passage:
        actions.append("add_source")
        if has_source:
            actions.append("verify_source")
    elif attempt_state is None:
        actions.append("add_passage")
        actions.append("start_turn")
    elif attempt_state == "question_failed":
        actions.append("add_passage")
        actions.append("retry_question")
    elif attempt_state == "awaiting_answer":
        actions.append("add_passage")
        actions.append("confirm_answer")
    elif attempt_state == "assessment_failed":
        actions.append("add_passage")
        actions.append("retry_assessment")
    elif attempt_state in ("provisional_review", "accepted", "unresolved"):
        actions.append("add_passage")
        actions.append("correct_answer")
        actions.append("object_verdict")
        if verdict_review_state == "provisional" and verdict_status == "supported":
            actions.append("accept_verdict")
    actions.append("delete")
    return actions

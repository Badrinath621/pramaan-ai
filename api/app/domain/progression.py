"""Pure progression rules: paraphrase detection, evidence-based mastery transitions, and next-exercise routing."""

import unicodedata
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from app.domain.contracts import Dimension, MasteryStatus
from app.domain.practice import content_tokens, normalize_space


def _stem_tokens(text: str) -> set[str]:
    stemmed: set[str] = set()
    for tok in content_tokens(text):
        if len(tok) >= 6 and tok.endswith("ing"):
            tok = tok[:-3]
        elif len(tok) >= 5 and tok.endswith(("es", "ed")):
            tok = tok[:-2]
        elif len(tok) >= 5 and tok.endswith("s"):
            tok = tok[:-1]
        if len(tok) >= 5 and tok.endswith("e"):
            tok = tok[:-1]
        stemmed.add(tok)
    return stemmed


def _normalized_question(text: str) -> str:
    # Preserve letters and combining marks, including Telugu vowel signs.
    return normalize_space(
        "".join(
            ch if ch.isalnum() or unicodedata.category(ch).startswith("M") else " "
            for ch in unicodedata.normalize("NFC", text.casefold())
        )
    )


def is_paraphrase(
    candidate: str, prior_questions: list[str], *, threshold: float = 0.72
) -> bool:
    """Reject exact repeats or high-overlap paraphrases of prior questions."""
    cand_norm = _normalized_question(candidate)
    cand_tokens = _stem_tokens(candidate)
    for prior in prior_questions:
        if not prior:
            continue
        prior_norm = _normalized_question(prior)
        if cand_norm == prior_norm:
            return True
        prior_tokens = _stem_tokens(prior)
        if len(cand_tokens) >= 4 and len(prior_tokens) >= 4:
            union = cand_tokens | prior_tokens
            if union and (len(cand_tokens & prior_tokens) / len(union)) >= threshold:
                return True
    return False


@dataclass(frozen=True)
class AcceptedEvent:
    concept_id: UUID
    session_id: UUID
    attempt_id: UUID
    verdict_id: UUID
    attempt_order: int
    verdict_revision: int
    attempt_kind: Literal["defense", "interview", "independent_check", "english_retry"]
    module: Literal["mindcourt", "interview"]
    skill_id: str
    dimension: Dimension
    rating: Literal[0, 1, 2]
    scenario: str
    hints_used: bool
    prior_answer_shown: bool
    is_english_retry: bool
    accepted_at: object
    communication_feedback: str | None = None
    reason: str = ""
    missed_step: str | None = None
    answer_excerpt: str = ""
    passage_ref: str = ""
    passage_excerpt: str = ""


@dataclass(frozen=True)
class ProfileTransition:
    event: AcceptedEvent
    status_before: MasteryStatus | None
    status_after: MasteryStatus | None
    evidence_reason: str


@dataclass(frozen=True)
class TargetSummary:
    concept_id: UUID
    skill_id: str
    dimension: Dimension
    latest_event: AcceptedEvent
    latest_rating: Literal[0, 1, 2]
    current_status: MasteryStatus | None
    independent_check_pending: bool
    supporting_verdict_ids: list[UUID]


@dataclass(frozen=True)
class TaskSpec:
    concept_id: UUID
    session_id: UUID
    verdict_id: UUID
    source_attempt_id: UUID
    skill_id: str
    dimension: Dimension
    purpose: Literal["gap", "independent_check"]
    destination_module: Literal["mindcourt", "interview"]
    state: Literal["ready", "waiting"]
    reason: str
    origin_answer_excerpt: str
    origin_passage_ref: str
    origin_passage_text: str


def compute_progression(
    events: list[AcceptedEvent],
) -> tuple[list[ProfileTransition], list[TargetSummary]]:
    """Compute transitions strictly in original attempt order per (concept, skill, dimension)."""
    eligible = [e for e in events if not e.is_english_retry and e.rating in (0, 1, 2)]
    eligible.sort(
        key=lambda e: (e.attempt_order, e.accepted_at or "", e.verdict_revision)
    )

    transitions: list[ProfileTransition] = []
    by_target: dict[tuple[UUID, str, Dimension], list[AcceptedEvent]] = {}
    for e in eligible:
        by_target.setdefault((e.concept_id, e.skill_id, e.dimension), []).append(e)

    summaries: list[TargetSummary] = []
    for (concept_id, skill_id, dimension), group in by_target.items():
        status: MasteryStatus | None = None
        awaiting_confirmation = False
        prev_rating: int | None = None
        scenarios: list[str] = []
        gap_rating: int | None = None
        supporting: list[UUID] = []

        for idx, ev in enumerate(group):
            before = status
            is_new_scenario = bool(
                _normalized_question(ev.scenario)
            ) and not is_paraphrase(ev.scenario, scenarios)
            is_independent = not ev.hints_used and not ev.prior_answer_shown

            if idx == 0:
                if ev.rating < 2:
                    status = "Needs practice"
                    gap_rating = ev.rating
                    awaiting_confirmation = False
                    why = f"First accepted rating {ev.rating}/2 sets Needs practice."
                else:
                    status = None
                    awaiting_confirmation = True
                    why = (
                        "First accepted rating is 2/2. An independent check is pending."
                    )
            elif prev_rating is not None and ev.rating < prev_rating:
                status = "Needs practice"
                gap_rating = ev.rating
                awaiting_confirmation = False
                why = f"Rating declined from {prev_rating}/2 to {ev.rating}/2. Reopened Needs practice."
            elif (
                status == "Needs practice"
                and gap_rating is not None
                and ev.rating > gap_rating
                and is_new_scenario
            ):
                status = "Improving"
                awaiting_confirmation = True
                why = f"Improved from {gap_rating}/2 to {ev.rating}/2 in a new scenario. An independent check is required for Demonstrated."
            elif status == "Needs practice" and ev.rating == 2:
                awaiting_confirmation = True
                why = "A repeated scenario cannot confirm improvement. Try a fresh problem."
            elif (
                (status == "Improving" or (status is None and awaiting_confirmation))
                and ev.rating == 2
                and is_new_scenario
                and is_independent
            ):
                status = "Demonstrated"
                awaiting_confirmation = False
                why = "Independent 2/2 in a fresh scenario without prior answer or hints earns Demonstrated."
            elif not is_independent and ev.rating == 2 and awaiting_confirmation:
                why = "Earned 2/2 with assistance or a prior answer shown. The independent check remains pending."
            else:
                why = f"Kept status {status or 'Pending check'} after {ev.rating}/2."

            transitions.append(
                ProfileTransition(
                    event=ev,
                    status_before=before,
                    status_after=status,
                    evidence_reason=why,
                )
            )
            prev_rating = ev.rating
            scenarios.append(ev.scenario)
            supporting.append(ev.verdict_id)

        summaries.append(
            TargetSummary(
                concept_id=concept_id,
                skill_id=skill_id,
                dimension=dimension,
                latest_event=group[-1],
                latest_rating=group[-1].rating,
                current_status=status,
                independent_check_pending=awaiting_confirmation,
                supporting_verdict_ids=supporting,
            )
        )

    return transitions, summaries


def plan_next_tasks(
    summaries: list[TargetSummary],
) -> tuple[list[TaskSpec], TaskSpec | None]:
    """Select one recommended task using ARCHITECTURE.md's 4-step ranking rules."""
    if not summaries:
        return [], None

    gaps = [s for s in summaries if s.latest_rating < 2]
    # Rank gaps: lowest rating, latest attempt, stable skill_id, stable dimension.
    gaps.sort(
        key=lambda s: (
            s.latest_rating,
            -s.latest_event.attempt_order,
            s.skill_id,
            s.dimension,
        )
    )

    pending_checks = [
        s
        for s in summaries
        if s.independent_check_pending and s.current_status != "Demonstrated"
    ]
    # Oldest pending check first.
    pending_checks.sort(
        key=lambda s: (s.latest_event.attempt_order, s.skill_id, s.dimension)
    )

    tasks: list[TaskSpec] = []
    recommended: TaskSpec | None = None

    for i, gap in enumerate(gaps):
        ev = gap.latest_event
        dest: Literal["mindcourt", "interview"] = (
            "interview" if ev.module == "mindcourt" else "mindcourt"
        )
        reason = (
            ev.missed_step
            or ev.reason
            or f"Apply {gap.skill_id} ({gap.dimension}) in a new scenario."
        )
        spec = TaskSpec(
            concept_id=gap.concept_id,
            session_id=ev.session_id,
            verdict_id=ev.verdict_id,
            source_attempt_id=ev.attempt_id,
            skill_id=gap.skill_id,
            dimension=gap.dimension,
            purpose="gap",
            destination_module=dest,
            state="ready",
            reason=reason,
            origin_answer_excerpt=ev.answer_excerpt,
            origin_passage_ref=ev.passage_ref,
            origin_passage_text=ev.passage_excerpt,
        )
        tasks.append(spec)
        if i == 0:
            recommended = spec

    for chk in pending_checks:
        ev = chk.latest_event
        is_ready = recommended is None
        spec = TaskSpec(
            concept_id=chk.concept_id,
            session_id=ev.session_id,
            verdict_id=ev.verdict_id,
            source_attempt_id=ev.attempt_id,
            skill_id=chk.skill_id,
            dimension=chk.dimension,
            purpose="independent_check",
            destination_module="interview",
            state="ready" if is_ready else "waiting",
            reason=f"Independent fresh check for {chk.skill_id} ({chk.dimension}) with no hints or prior answers shown.",
            origin_answer_excerpt="",
            origin_passage_ref=ev.passage_ref,
            origin_passage_text=ev.passage_excerpt,
        )
        tasks.append(spec)
        if is_ready:
            recommended = spec

    return tasks, recommended

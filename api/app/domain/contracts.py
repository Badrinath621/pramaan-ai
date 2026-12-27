from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

Mode = Literal["live", "simulated"]
Service = Literal["105b", "bulbul", "saaras", "document", "prism"]
SessionStep = Literal[
    "draft",
    "verified",
    "question_failed",
    "answering",
    "assessment_failed",
    "review",
    "accepted",
    "unresolved",
]
Dimension = Literal["understanding", "reasoning", "application"]
MasteryStatus = Literal["Needs practice", "Improving", "Demonstrated"]
AttemptKind = Literal["defense", "interview", "independent_check", "english_retry"]
VerdictReviewState = Literal[
    "provisional",
    "accepted",
    "superseded",
    "challenged",
    "unresolved",
]
PrismStatus = Literal["disabled", "ok", "disagreed", "uncertain", "failed"]
AttemptState = Literal[
    "generating",
    "question_failed",
    "awaiting_answer",
    "assessing",
    "assessment_failed",
    "provisional_review",
    "accepted",
    "unresolved",
]
WorkspaceAction = Literal[
    "add_source",
    "verify_source",
    "add_passage",
    "start_turn",
    "confirm_answer",
    "correct_answer",
    "accept_verdict",
    "object_verdict",
    "retry_question",
    "retry_assessment",
    "start_english_retry",
    "delete",
]


class DraftInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=120)
    mode: Mode


class Draft(DraftInput):
    id: UUID
    revision: int
    updated_at: datetime
    step: SessionStep = "draft"
    topic: str | None = None
    concept_id: UUID | None = None
    target_role: str | None = None
    voice_consent_granted: bool = False
    voice_consent_at: datetime | None = None
    actions: list[Literal["resume", "delete"]] = ["resume", "delete"]


class ConsentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Mode
    granted: bool
    notice_version: Literal["m4-v1"] = "m4-v1"
    revision: int = Field(ge=1)


class ConsentView(BaseModel):
    session_id: UUID
    voice_consent_granted: bool
    voice_consent_at: datetime | None = None
    voice_consent_withdrawn_at: datetime | None = None
    voice_consent_version: str | None = None
    session_revision: int


class SpeechInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Mode
    language_code: Literal["en-IN", "te-IN"] = "en-IN"


class SpeechResult(BaseModel):
    turn_id: UUID
    role: Literal["prosecutor", "expert_witness", "judge", "interviewer"]
    speaker: str
    language_code: Literal["en-IN", "te-IN"]
    audio_base64: str
    mime_type: Literal["audio/wav"] = "audio/wav"
    simulated: bool = False


class TranscribeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Mode
    audio_base64: str = Field(min_length=1, max_length=7_000_000)
    mime_type: str = Field(min_length=1, max_length=64)
    duration_ms: int = Field(gt=0, le=30_000)
    language_code: Literal["en-IN", "te-IN"] = "en-IN"


class TranscribeResult(BaseModel):
    turn_id: UUID
    transcript: str
    language_code: Literal["en-IN", "te-IN"]
    duration_ms: int
    simulated: bool = False


class ProbeResult(BaseModel):
    service: Service
    status: Literal["ok", "unknown", "failed"]
    elapsed_ms: int
    detail: str
    audio: str | None = None


class SourceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    mode: Mode
    source_type: Literal["paste"] = "paste"
    label: str = Field(default="Pasted notes", min_length=1, max_length=120)
    text: str = Field(min_length=1, max_length=8000)
    revision: int = Field(ge=1)


class SourceBlockView(BaseModel):
    ref_code: str
    page_num: int
    block_id: str
    location: str
    text: str


class UploadSourceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    mode: Mode
    source_type: Literal["pdf", "image"]
    label: str = Field(min_length=1, max_length=120)
    filename: str = Field(min_length=1, max_length=160)
    mime_type: str = Field(min_length=1, max_length=64)
    file_base64: str = Field(min_length=1, max_length=11_500_000)
    revision: int = Field(ge=1)


class SourceView(BaseModel):
    id: UUID
    session_id: UUID
    mode: Mode
    source_type: Literal["paste", "pdf", "image"]
    label: str
    raw_text: str
    state: Literal["ready", "pending", "partial", "failed", "verified"]
    blocks: list[SourceBlockView] = []
    page_count: int | None = None
    partial: bool = False
    last_error: str | None = None
    created_at: datetime


class VerifySourceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    mode: Mode
    topic: str = Field(min_length=1, max_length=120)
    selected_text: str = Field(min_length=1, max_length=8000)
    location: str = Field(default="Paste · Block 1", min_length=1, max_length=120)
    block_ref: str | None = Field(default=None, max_length=64)
    revision: int = Field(ge=1)


class AddPassageInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    mode: Mode
    label: str = Field(default="Alternate passage", min_length=1, max_length=120)
    location: str = Field(default="Paste · Alternate", min_length=1, max_length=120)
    text: str = Field(min_length=1, max_length=8000)
    revision: int = Field(ge=1)


class PassageView(BaseModel):
    id: UUID
    source_id: UUID
    concept_id: UUID
    ref_code: str
    source_label: str
    location: str
    version: int
    text: str
    created_at: datetime


class VerifyResult(BaseModel):
    concept_id: UUID
    topic: str
    passage: PassageView
    session_revision: int


class AttemptInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    mode: Mode
    passage_version_id: UUID
    revision: int = Field(ge=1)
    module: Literal["mindcourt", "interview"] = "mindcourt"
    attempt_kind: AttemptKind = "defense"
    target_role: str | None = Field(default=None, max_length=200)
    task_id: UUID | None = None
    skill_id: str | None = Field(default=None, max_length=64)
    target_dimension: Dimension | None = None
    retry_parent_attempt_id: UUID | None = None
    hints_used: bool = False
    prior_answer_shown: bool = False


class ConfirmTurnInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    mode: Mode
    text: str = Field(min_length=1, max_length=4000)
    revision: int = Field(ge=1)


class CorrectTurnInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    mode: Mode
    text: str = Field(min_length=1, max_length=4000)
    revision: int = Field(ge=1)


class RetryAttemptInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Mode
    revision: int = Field(ge=1)


class AcceptVerdictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Mode
    verdict_revision: int = Field(ge=1)
    attempt_revision: int = Field(ge=1)


class ObjectVerdictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    mode: Mode
    verdict_revision: int = Field(ge=1)
    attempt_revision: int = Field(ge=1)
    reason: str = Field(min_length=3, max_length=1000)
    alternate_passage_id: UUID | None = None


class WhyQuestionView(BaseModel):
    source_answer: str | None = None
    source_passage_ref: str
    source_passage_text: str | None = None
    missed_step: str | None = None
    reason: str


class TurnPublicView(BaseModel):
    id: UUID
    turn_order: int
    role: Literal["prosecutor", "expert_witness", "judge", "interviewer"]
    question: str
    confirmed_text: str | None = None
    answer_revision: int
    confirmed_at: datetime | None = None
    generation: int = 1


class DimensionVerdictView(BaseModel):
    dimension: Dimension
    rating: Literal[0, 1, 2] | None = None
    status: Literal["supported", "unresolved"]
    passage_version_id: UUID
    passage_ref: str
    passage_location: str
    passage_excerpt: str
    answer_excerpt: str
    reason: str
    prism_choice: Literal["0", "1", "2", "unrated"] | None = None
    prism_agrees: bool | None = None


class VerdictView(BaseModel):
    id: UUID
    turn_id: UUID
    answer_revision: int
    verdict_revision: int
    rubric_version: str
    dimension: Dimension
    rating: Literal[0, 1, 2] | None = None
    status: Literal["supported", "unresolved"]
    review_state: VerdictReviewState = "provisional"
    learner_words: str
    answer_excerpt: str
    passage_version_id: UUID
    passage_ref: str
    passage_location: str
    passage_excerpt: str
    reason: str
    input_revisions: dict[str, int] = {}
    dimensions: list[DimensionVerdictView] = []
    supported_points: list[str] = []
    missed_step: str | None = None
    communication_feedback: str | None = None
    prism_status: PrismStatus = "disabled"
    needs_review: bool = False
    open_question: str | None = None
    accepted_at: datetime | None = None
    skill_id: str = "general-concept"
    attempt_kind: AttemptKind = "defense"
    is_english_retry: bool = False
    status_after: MasteryStatus | None = None
    evidence_note: str | None = None
    created_at: datetime


class ObjectionView(BaseModel):
    id: UUID
    verdict_id: UUID
    reason: str
    alternate_passage_id: UUID | None = None
    outcome: Literal["pending", "reassessed", "unresolved", "failed"]
    replacement_verdict_id: UUID | None = None
    created_at: datetime


class PracticeTaskView(BaseModel):
    id: UUID
    session_id: UUID
    concept_id: UUID
    verdict_id: UUID
    source_attempt_id: UUID | None = None
    skill_id: str
    dimension: Dimension
    purpose: Literal["gap", "independent_check"] = "gap"
    destination_module: Literal["mindcourt", "interview"]
    reason: str
    origin_answer_excerpt: str | None = None
    origin_passage_ref: str | None = None
    origin_passage_text: str | None = None
    state: Literal["ready", "waiting", "completed", "cancelled"]
    created_at: datetime


class ProfileEntryView(BaseModel):
    id: UUID
    concept_id: UUID
    topic: str
    session_id: UUID
    attempt_id: UUID
    verdict_id: UUID
    attempt_order: int = 1
    attempt_kind: AttemptKind = "defense"
    module: Literal["mindcourt", "interview"] = "mindcourt"
    scenario: str | None = None
    skill_id: str
    dimension: Dimension
    rating: Literal[0, 1, 2]
    status_before: MasteryStatus | None = None
    status: MasteryStatus | None = None
    evidence_reason: str | None = None
    learner_words: str
    passage_ref: str
    passage_excerpt: str
    communication_feedback: str | None = None
    hints_used: bool = False
    prior_answer_shown: bool = False
    accepted_at: datetime


class TargetProgressView(BaseModel):
    concept_id: UUID
    topic: str
    skill_id: str
    dimension: Dimension
    latest_rating: Literal[0, 1, 2]
    current_status: MasteryStatus | None = None
    independent_check_pending: bool = False
    supporting_verdict_ids: list[UUID] = []
    history: list[ProfileEntryView] = []


class EnglishRetryView(BaseModel):
    session_id: UUID
    attempt_id: UUID
    retry_parent_attempt_id: UUID | None = None
    verdict_id: UUID
    skill_id: str
    learner_words: str
    communication_feedback: str
    accepted_at: datetime | None = None


class OpenQuestionView(BaseModel):
    session_id: UUID
    session_title: str
    verdict_id: UUID
    open_question: str
    reason: str
    created_at: datetime


class ProfileSummaryView(BaseModel):
    mode: Mode
    entries: list[ProfileEntryView] = []
    targets: list[TargetProgressView] = []
    tasks: list[PracticeTaskView] = []
    recommended_task: PracticeTaskView | None = None
    english_retries: list[EnglishRetryView] = []
    open_questions: list[OpenQuestionView] = []


class ConceptDetailView(BaseModel):
    mode: Mode
    concept_id: UUID
    topic: str
    targets: list[TargetProgressView] = []
    tasks: list[PracticeTaskView] = []
    recommended_task: PracticeTaskView | None = None
    english_retries: list[EnglishRetryView] = []
    open_questions: list[OpenQuestionView] = []


class AttemptView(BaseModel):
    id: UUID
    session_id: UUID
    mode: Mode
    module: Literal["mindcourt", "interview"]
    attempt_kind: AttemptKind = "defense"
    attempt_order: int = 1
    scenario: str | None = None
    concept_id: UUID
    passage_version_id: UUID
    skill_id: str = "general-concept"
    target_dimension: Dimension = "application"
    origin_verdict_id: UUID | None = None
    origin_task_id: UUID | None = None
    retry_parent_attempt_id: UUID | None = None
    hints_used: bool = False
    prior_answer_shown: bool = False
    why_question: WhyQuestionView | None = None
    state: AttemptState
    last_error: str | None = None
    revision: int
    turn: TurnPublicView | None = None
    turns: list[TurnPublicView] = []
    verdict: VerdictView | None = None
    objections: list[ObjectionView] = []
    updated_at: datetime


class WorkspaceView(BaseModel):
    session: Draft
    source: SourceView | None = None
    passages: list[PassageView] = []
    attempt: AttemptView | None = None
    attempts: list[AttemptView] = []
    tasks: list[PracticeTaskView] = []
    profile_entries: list[ProfileEntryView] = []
    allowed_actions: list[WorkspaceAction] = []


class Problem(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message
        super().__init__(message)

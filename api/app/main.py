from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Header, Query, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from app.auth import Auth, User
from app.config import Settings
from app.domain.contracts import (
    AcceptVerdictInput,
    AddPassageInput,
    AttemptInput,
    AttemptView,
    ConceptDetailView,
    ConfirmTurnInput,
    ConsentInput,
    ConsentView,
    CorrectTurnInput,
    Draft,
    DraftInput,
    Mode,
    ObjectVerdictInput,
    PassageView,
    ProbeResult,
    Problem,
    ProfileSummaryView,
    RetryAttemptInput,
    Service,
    SourceInput,
    SourceView,
    SpeechInput,
    SpeechResult,
    TranscribeInput,
    TranscribeResult,
    UploadSourceInput,
    VerifyResult,
    VerifySourceInput,
    WorkspaceView,
)
from app.providers.document import DocumentProvider, validate_document_upload
from app.providers.practice import PracticeProvider
from app.providers.sarvam import Probes
from app.providers.voice import VoiceProvider, validate_audio_upload
from app.storage.db import Store


class PublicConfig(BaseModel):
    url: str
    key: str


class Access(BaseModel):
    live: bool
    operator: bool
    live_practice: bool = False
    prism_ready: bool = False
    voice_tts_ready: bool = False
    voice_stt_ready: bool = False
    document_ready: bool = False


def create_app(settings: Settings):
    app = FastAPI(title="Pramaan AI", version="0.6.0", docs_url=None, redoc_url=None)
    auth, store = Auth(settings), Store(settings)
    probes = Probes(settings, store)
    practice = PracticeProvider(settings, store)
    voice = VoiceProvider(settings, store)
    document = DocumentProvider(settings, store)
    app.state.auth = auth
    app.state.store = store
    app.state.practice = practice
    app.state.voice = voice
    app.state.document = document

    @app.middleware("http")
    async def private(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(Problem)
    async def problem(request, exc):
        return JSONResponse({"detail": exc.message}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def validation(request, exc):
        return JSONResponse({"detail": "Check your request fields."}, status_code=422)

    def identity(
        credentials: Annotated[
            HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))
        ],
    ):
        if not credentials:
            raise Problem(401, "Sign in to continue.")
        return auth.verify(credentials.credentials)

    Owner = Annotated[User, Depends(identity)]
    Key = Annotated[UUID, Header(alias="Idempotency-Key")]

    def require_live_practice(mode: Mode):
        if mode == "live" and not app.state.practice.live_ready:
            raise Problem(
                503,
                "Live practice requires SARVAM_API_KEY and a verified PRACTICE_MAX_105B bound.",
            )

    def dispatch_claim(user: User, mode: Mode, request_id: UUID, claim: dict):
        if claim["replay"] is not None:
            return claim["replay"]
        kind = claim["kind"]
        if kind == "question":
            try:
                proposal, error = app.state.practice.generate_question(
                    user=user,
                    request_id=request_id,
                    mode=mode,
                    focus=claim["focus"],
                    topic=claim["topic"],
                    passage_id=claim["passage_id"],
                    passage_text=claim["passage_text"],
                )
            except Problem as exc:
                store.finalize_turn(
                    user,
                    attempt_id=claim["attempt_id"],
                    session_id=claim["session_id"],
                    request_id=request_id,
                    turn_order=1,
                    role="prosecutor",
                    error=exc.message,
                )
                raise
            view = store.finalize_turn(
                user,
                attempt_id=claim["attempt_id"],
                session_id=claim["session_id"],
                request_id=request_id,
                turn_order=1,
                role="prosecutor",
                proposal=proposal,
                error=error,
            )
        elif kind == "interview_question":
            try:
                proposal, error = app.state.practice.generate_interview_question(
                    user=user,
                    request_id=request_id,
                    mode=mode,
                    topic=claim["topic"],
                    target_role=claim["target_role"],
                    skill_id=claim["skill_id"],
                    target_dimension=claim["target_dimension"],
                    passage_id=claim["passage_id"],
                    passage_text=claim["passage_text"],
                    missed_step=claim["missed_step"],
                    prior_questions=claim["prior_questions"],
                    independent_check=claim["independent_check"],
                )
            except Problem as exc:
                store.finalize_turn(
                    user,
                    attempt_id=claim["attempt_id"],
                    session_id=claim["session_id"],
                    request_id=request_id,
                    turn_order=1,
                    role="interviewer",
                    error=exc.message,
                )
                raise
            view = store.finalize_turn(
                user,
                attempt_id=claim["attempt_id"],
                session_id=claim["session_id"],
                request_id=request_id,
                turn_order=1,
                role="interviewer",
                proposal=proposal,
                scenario=proposal.scenario if proposal else None,
                error=error,
            )
        elif kind == "followup":
            try:
                proposal, error = app.state.practice.generate_followup(
                    user=user,
                    request_id=request_id,
                    mode=mode,
                    topic=claim["topic"],
                    passage_id=claim["passage_id"],
                    passage_text=claim["passage_text"],
                    turn1_question=claim["turn1_question"],
                    turn1_answer=claim["turn1_answer"],
                )
            except Problem as exc:
                store.finalize_turn(
                    user,
                    attempt_id=claim["attempt_id"],
                    session_id=claim["session_id"],
                    request_id=request_id,
                    turn_order=2,
                    role="expert_witness",
                    error=exc.message,
                )
                raise
            view = store.finalize_turn(
                user,
                attempt_id=claim["attempt_id"],
                session_id=claim["session_id"],
                request_id=request_id,
                turn_order=2,
                role="expert_witness",
                proposal=proposal,
                error=error,
            )
        elif kind == "interview_followup":
            try:
                proposal, error = app.state.practice.generate_interview_followup(
                    user=user,
                    request_id=request_id,
                    mode=mode,
                    topic=claim["topic"],
                    target_role=claim["target_role"],
                    scenario=claim["scenario"],
                    passage_id=claim["passage_id"],
                    passage_text=claim["passage_text"],
                    turn1_question=claim["turn1_question"],
                    turn1_answer=claim["turn1_answer"],
                )
            except Problem as exc:
                store.finalize_turn(
                    user,
                    attempt_id=claim["attempt_id"],
                    session_id=claim["session_id"],
                    request_id=request_id,
                    turn_order=2,
                    role="interviewer",
                    error=exc.message,
                )
                raise
            view = store.finalize_turn(
                user,
                attempt_id=claim["attempt_id"],
                session_id=claim["session_id"],
                request_id=request_id,
                turn_order=2,
                role="interviewer",
                proposal=proposal,
                error=error,
            )
        elif kind == "english_retry":
            try:
                feedback, error = app.state.practice.assess_english_retry(
                    user=user,
                    request_id=request_id,
                    mode=mode,
                    parent_answer=claim["parent_answer"],
                    retry_text=claim["retry_text"],
                    passage_text=claim["passage_text"],
                )
            except Problem as exc:
                store.finalize_english_retry(
                    user,
                    attempt_id=claim["attempt_id"],
                    session_id=claim["session_id"],
                    turn_id=claim["turn_id"],
                    request_id=request_id,
                    answer_revision=claim["answer_revision"],
                    retry_text=claim["retry_text"],
                    passage_version_id=UUID(claim["passage_id"]),
                    passage_ref=claim["passage_ref"],
                    passage_location=claim["passage_location"],
                    error=exc.message,
                )
                raise
            view = store.finalize_english_retry(
                user,
                attempt_id=claim["attempt_id"],
                session_id=claim["session_id"],
                turn_id=claim["turn_id"],
                request_id=request_id,
                answer_revision=claim["answer_revision"],
                retry_text=claim["retry_text"],
                passage_version_id=UUID(claim["passage_id"]),
                passage_ref=claim["passage_ref"],
                passage_location=claim["passage_location"],
                feedback=feedback,
                error=error,
            )
        else:
            prism_req_id = (
                uuid4() if mode == "live" and app.state.practice.prism_ready else None
            )
            try:
                verdict, error = app.state.practice.judge_attempt(
                    user=user,
                    request_id=request_id,
                    prism_request_id=prism_req_id,
                    mode=mode,
                    topic=claim["topic"],
                    passages=claim["passages"],
                    turns=claim["turns"],
                    target_dimension=claim["target_dimension"],
                    objection_reason=claim.get("objection_reason"),
                )
            except Problem as exc:
                store.finalize_judge(
                    user,
                    attempt_id=claim["attempt_id"],
                    session_id=claim["session_id"],
                    turn_id=claim["turn_id"],
                    request_id=request_id,
                    answer_revision=claim["answer_revision"],
                    input_revisions=claim["input_revisions"],
                    combined_answer=claim["combined_answer"],
                    passages_by_id=claim["passages_by_id"],
                    objection_id=claim.get("objection_id"),
                    error=exc.message,
                )
                raise
            view = store.finalize_judge(
                user,
                attempt_id=claim["attempt_id"],
                session_id=claim["session_id"],
                turn_id=claim["turn_id"],
                request_id=request_id,
                answer_revision=claim["answer_revision"],
                input_revisions=claim["input_revisions"],
                combined_answer=claim["combined_answer"],
                passages_by_id=claim["passages_by_id"],
                judge=verdict,
                objection_id=claim.get("objection_id"),
                error=error,
            )
        if view is None:
            raise Problem(404, "Session unavailable.")
        return view

    @app.get("/api/v1/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/v1/config")
    def config() -> PublicConfig:
        if not settings.ready:
            raise Problem(
                503,
                "Google sign-in needs setup. Configure Supabase and PostgreSQL in api/.env, then restart the API.",
            )
        return PublicConfig(url=settings.url, key=settings.public_key)

    @app.get("/api/v1/access")
    def access(user: Owner) -> Access:
        with store.owned(user):
            return Access(
                live=bool(settings.sarvam_key),
                operator=probes.enabled(user),
                live_practice=app.state.practice.live_ready,
                prism_ready=app.state.practice.prism_ready,
                voice_tts_ready=app.state.voice.tts_ready,
                voice_stt_ready=app.state.voice.stt_ready,
                document_ready=app.state.document.ready,
            )

    @app.get("/api/v1/profile")
    def profile(user: Owner, mode: Mode) -> ProfileSummaryView:
        return store.profile_summary(user, mode)

    @app.get("/api/v1/profile/concepts/{concept_id}")
    def concept_profile(user: Owner, concept_id: UUID, mode: Mode) -> ConceptDetailView:
        return store.concept_detail(user, concept_id, mode)

    @app.get("/api/v1/sessions")
    def history(user: Owner, mode: Mode) -> list[Draft]:
        return store.list(user, mode)

    @app.post("/api/v1/sessions")
    def create(user: Owner, data: DraftInput, request_id: Key) -> Draft:
        return store.create(user, data, request_id)

    @app.get("/api/v1/sessions/{session_id}")
    def read(user: Owner, session_id: UUID, mode: Mode) -> Draft:
        return store.get(user, session_id, mode)

    @app.get("/api/v1/sessions/{session_id}/workspace")
    def workspace(user: Owner, session_id: UUID, mode: Mode) -> WorkspaceView:
        return store.workspace(user, session_id, mode)

    @app.delete("/api/v1/sessions/{session_id}", status_code=204)
    def delete(
        user: Owner,
        session_id: UUID,
        mode: Mode,
        revision: Annotated[int, Query(ge=1)],
        request_id: Key,
    ):
        store.delete(user, session_id, mode, revision, request_id)
        return Response(status_code=204)

    @app.post("/api/v1/sessions/{session_id}/sources")
    def create_source(
        user: Owner, session_id: UUID, data: SourceInput, request_id: Key
    ) -> SourceView:
        return store.create_source(user, session_id, data, request_id)

    @app.post("/api/v1/sessions/{session_id}/sources/upload")
    def upload_source(
        user: Owner, session_id: UUID, data: UploadSourceInput, request_id: Key
    ) -> SourceView:
        if data.mode == "live" and not app.state.document.ready:
            raise Problem(
                503,
                "Live PDF/image upload requires SARVAM_API_KEY and PRACTICE_MAX_DOCUMENT. You can paste your notes instead.",
            )
        pdf_bytes, safe_name = validate_document_upload(
            file_base64=data.file_base64,
            filename=data.filename,
            mime_type=data.mime_type,
            source_type=data.source_type,
        )
        try:
            claim = store.claim_upload_source(
                user,
                session_id=session_id,
                mode=data.mode,
                source_type=data.source_type,
                label=data.label,
                filename=safe_name,
                revision=data.revision,
                request_id=request_id,
            )
            if claim["replay"] is not None:
                return claim["replay"]
            source_id = claim["source_id"]
            try:
                job_id = app.state.document.submit_job(
                    user=user,
                    request_id=request_id,
                    mode=data.mode,
                    source_type=data.source_type,
                    pdf_bytes=pdf_bytes,
                    safe_filename=safe_name,
                )
            except Problem as exc:
                store.attach_source_job(
                    user,
                    source_id=source_id,
                    session_id=session_id,
                    request_id=request_id,
                    error=exc.message,
                )
                raise
            view = store.attach_source_job(
                user,
                source_id=source_id,
                session_id=session_id,
                request_id=request_id,
                provider_job_id=job_id,
            )
            if view is None:
                raise Problem(404, "Session unavailable.")
            return view
        finally:
            pdf_bytes = b""

    @app.post("/api/v1/sources/{source_id}/poll")
    def poll_source(user: Owner, source_id: UUID, mode: Mode) -> SourceView:
        info = store.get_source_for_poll(user, source_id, mode)
        if not info["job_id"]:
            return info["source"]
        outcome = app.state.document.poll_job(
            mode=mode,
            source_type=info["source_type"],
            provider_job_id=info["job_id"],
        )
        updated = store.finalize_source_poll(
            user,
            source_id=source_id,
            session_id=info["session_id"],
            mode=mode,
            expected_job_id=info["job_id"],
            outcome=outcome,
        )
        if updated is None:
            raise Problem(404, "Session unavailable.")
        return updated

    @app.get("/api/v1/sources/{source_id}")
    def read_source(user: Owner, source_id: UUID, mode: Mode) -> SourceView:
        return store.get_source(user, source_id, mode)

    @app.post("/api/v1/sources/{source_id}/verify")
    def verify_source(
        user: Owner, source_id: UUID, data: VerifySourceInput, request_id: Key
    ) -> VerifyResult:
        return store.verify_source(user, source_id, data, request_id)

    @app.post("/api/v1/sessions/{session_id}/passages")
    def add_passage(
        user: Owner, session_id: UUID, data: AddPassageInput, request_id: Key
    ) -> PassageView:
        return store.add_passage(user, session_id, data, request_id)

    @app.post("/api/v1/sessions/{session_id}/attempts")
    def start_attempt(
        user: Owner, session_id: UUID, data: AttemptInput, request_id: Key
    ) -> AttemptView:
        if data.attempt_kind != "english_retry":
            require_live_practice(data.mode)
        claim = store.claim_start_attempt(user, session_id, data, request_id)
        return dispatch_claim(user, data.mode, request_id, claim)

    @app.post("/api/v1/sessions/{session_id}/consent")
    def set_consent(
        user: Owner, session_id: UUID, data: ConsentInput, request_id: Key
    ) -> ConsentView:
        return store.set_voice_consent(user, session_id, data, request_id)

    @app.post("/api/v1/turns/{turn_id}/speech")
    def turn_speech(
        user: Owner, turn_id: UUID, data: SpeechInput, request_id: Key
    ) -> SpeechResult:
        if data.mode == "live" and not app.state.voice.tts_ready:
            raise Problem(
                503,
                "Live voice playback requires SARVAM_API_KEY and PRACTICE_MAX_BULBUL.",
            )
        turn = store.authorize_turn_voice(
            user,
            turn_id=turn_id,
            mode=data.mode,
            operation="turn_speech",
            request_id=request_id,
            require_consent=False,
            meta_payload={"language_code": data.language_code},
        )
        return app.state.voice.synthesize(
            user=user,
            request_id=request_id,
            mode=data.mode,
            turn_id=turn["turn_id"],
            role=turn["role"],
            text=turn["question"],
            language_code=data.language_code,
        )

    @app.post("/api/v1/turns/{turn_id}/transcribe")
    def turn_transcribe(
        user: Owner, turn_id: UUID, data: TranscribeInput, request_id: Key
    ) -> TranscribeResult:
        if data.mode == "live" and not app.state.voice.stt_ready:
            raise Problem(
                503,
                "Live transcription requires SARVAM_API_KEY and PRACTICE_MAX_SAARAS. Keep typing your answer.",
            )
        audio_bytes, filename, norm_mime = validate_audio_upload(
            data.audio_base64, data.mime_type, data.duration_ms
        )
        try:
            turn = store.authorize_turn_voice(
                user,
                turn_id=turn_id,
                mode=data.mode,
                operation="turn_transcribe",
                request_id=request_id,
                require_consent=True,
                meta_payload={
                    "mime_type": norm_mime,
                    "duration_ms": data.duration_ms,
                    "language_code": data.language_code,
                },
            )
            return app.state.voice.transcribe(
                user=user,
                request_id=request_id,
                mode=data.mode,
                turn_id=turn["turn_id"],
                audio_bytes=audio_bytes,
                filename=filename,
                mime_type=norm_mime,
                duration_ms=data.duration_ms,
                language_code=data.language_code,
            )
        finally:
            audio_bytes = b""

    @app.post("/api/v1/turns/{turn_id}/confirm")
    def confirm_turn(
        user: Owner, turn_id: UUID, data: ConfirmTurnInput, request_id: Key
    ) -> AttemptView:
        require_live_practice(data.mode)
        claim = store.claim_confirm_turn(
            user, turn_id, data.mode, data.text, data.revision, request_id
        )
        return dispatch_claim(user, data.mode, request_id, claim)

    @app.post("/api/v1/turns/{turn_id}/correct")
    def correct_turn(
        user: Owner, turn_id: UUID, data: CorrectTurnInput, request_id: Key
    ) -> AttemptView:
        require_live_practice(data.mode)
        claim = store.claim_correct_turn(
            user, turn_id, data.mode, data.text, data.revision, request_id
        )
        return dispatch_claim(user, data.mode, request_id, claim)

    @app.post("/api/v1/attempts/{attempt_id}/retry")
    def retry_attempt(
        user: Owner, attempt_id: UUID, data: RetryAttemptInput, request_id: Key
    ) -> AttemptView:
        require_live_practice(data.mode)
        claim = store.claim_retry_attempt(
            user, attempt_id, data.mode, data.revision, request_id
        )
        return dispatch_claim(user, data.mode, request_id, claim)

    @app.post("/api/v1/verdicts/{verdict_id}/accept")
    def accept_verdict(
        user: Owner, verdict_id: UUID, data: AcceptVerdictInput, request_id: Key
    ) -> AttemptView:
        return store.accept_verdict(
            user,
            verdict_id,
            data.mode,
            data.verdict_revision,
            data.attempt_revision,
            request_id,
        )

    @app.post("/api/v1/verdicts/{verdict_id}/object")
    def object_verdict(
        user: Owner, verdict_id: UUID, data: ObjectVerdictInput, request_id: Key
    ) -> AttemptView:
        require_live_practice(data.mode)
        claim = store.claim_object_verdict(
            user,
            verdict_id,
            data.mode,
            data.verdict_revision,
            data.attempt_revision,
            data.reason,
            data.alternate_passage_id,
            request_id,
        )
        return dispatch_claim(user, data.mode, request_id, claim)

    @app.post("/api/v1/probes/{service}")
    def probe(user: Owner, service: Service, request_id: Key) -> ProbeResult:
        return probes.run(user, request_id, service)

    return app


app = create_app(Settings.load())

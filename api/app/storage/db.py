from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.config import Settings
from app.domain.contracts import (
    AddPassageInput,
    AttemptInput,
    AttemptView,
    ConceptDetailView,
    ConsentInput,
    ConsentView,
    DimensionVerdictView,
    DraftInput,
    EnglishRetryView,
    Mode,
    ObjectionView,
    OpenQuestionView,
    PassageView,
    PracticeTaskView,
    Problem,
    ProfileEntryView,
    ProfileSummaryView,
    SourceBlockView,
    SourceInput,
    SourceView,
    TargetProgressView,
    TurnPublicView,
    VerdictView,
    VerifyResult,
    VerifySourceInput,
    WhyQuestionView,
    WorkspaceView,
)
from app.domain.practice import derive_actions, find_exact_excerpt, slug_skill
from app.domain.progression import (
    AcceptedEvent,
    compute_progression,
    plan_next_tasks,
)


def _input_hash(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class Store:
    def __init__(self, settings: Settings):
        self.settings = settings

    @contextmanager
    def connection(self):
        if not self.settings.database:
            raise Problem(503, "Storage is not configured.")
        try:
            with psycopg.connect(
                self.settings.database,
                connect_timeout=6,
                row_factory=dict_row,
                prepare_threshold=None,
            ) as db:
                role = self.settings.schema + "_app"
                if db.execute("select current_user as name").fetchone()["name"] != role:
                    raise Problem(503, "Check the database role for this environment.")
                db.execute(f"set local search_path={self.settings.schema},pg_catalog")
                db.execute("set local statement_timeout='8s'")
                yield db
        except psycopg.Error:
            raise Problem(503, "Storage unavailable. Please retry.") from None

    @contextmanager
    def owned(self, user):
        with self.connection() as db:
            state = db.execute(
                "select pramaan_control.identity_state(%s,%s) as state",
                (user.id, user.session),
            ).fetchone()["state"]
            if state == "inactive":
                raise Problem(401, "Please sign in again.")
            if state != "ok":
                raise Problem(403, "Use your Google account.")
            db.execute("select set_config('pramaan.owner',%s,true)", (str(user.id),))
            yield db

    def list(self, user, mode):
        with self.owned(user) as db:
            return db.execute(
                """select id,title,mode,revision,updated_at,step,topic,concept_id,target_role,
                          voice_consent_granted,voice_consent_at
                   from sessions
                   where owner_id=%s and mode=%s order by updated_at desc,id""",
                (user.id, mode),
            ).fetchall()

    @staticmethod
    def _read(db, user, session_id: UUID, mode: str, lock: bool = False):
        suffix = " for update" if lock else ""
        row = db.execute(
            f"""select id,title,mode,revision,updated_at,step,topic,concept_id,target_role,
                       voice_consent_granted,voice_consent_at
                from sessions
                where owner_id=%s and id=%s and mode=%s{suffix}""",
            (user.id, session_id, mode),
        ).fetchone()
        if not row:
            raise Problem(404, "Session unavailable.")
        return row

    def get(self, user, session_id, mode):
        with self.owned(user) as db:
            return self._read(db, user, session_id, mode)

    def create(self, user, data: DraftInput, request_id: UUID):
        with self.owned(user) as db:
            session_id = uuid4()
            first = db.execute(
                """insert into creations(owner_id,request_id,session_id) values(%s,%s,%s)
                   on conflict do nothing returning session_id""",
                (user.id, request_id, session_id),
            ).fetchone()
            if first:
                db.execute(
                    "insert into sessions(id,owner_id,title,mode) values(%s,%s,%s,%s)",
                    (session_id, user.id, data.title, data.mode),
                )
            else:
                prior = db.execute(
                    """select s.id,s.mode,s.title from creations c join sessions s on s.id=c.session_id
                       where c.owner_id=%s and c.request_id=%s""",
                    (user.id, request_id),
                ).fetchone()
                if (
                    not prior
                    or prior["mode"] != data.mode
                    or prior["title"] != data.title
                ):
                    raise Problem(409, "This request has already been used.")
                session_id = prior["id"]
            return self._read(db, user, session_id, data.mode)

    @staticmethod
    def _rebuild_profile(db, user, mode: Mode):
        """Recompute profile_entries and active practice_tasks from surviving accepted verdicts."""
        db.execute(
            "delete from profile_entries where owner_id=%s and mode=%s",
            (user.id, mode),
        )
        accepted_rows = db.execute(
            """select v.id as verdict_id, v.attempt_id, v.session_id, v.skill_id,
                      v.dimension, v.rating, v.dimensions, v.accepted_at,
                      v.verdict_revision, v.communication_feedback, v.missed_step,
                      v.answer_excerpt, v.passage_ref, v.passage_excerpt, v.reason,
                      v.is_english_retry,
                      a.concept_id, a.attempt_order, a.attempt_kind, a.module,
                      coalesce(a.scenario, first_turn.question, s.title) as scenario,
                      a.hints_used, a.prior_answer_shown
               from verdicts v
               join attempts a on a.id = v.attempt_id
               join sessions s on s.id = v.session_id
               left join turns first_turn on first_turn.attempt_id=a.id
                   and first_turn.owner_id=a.owner_id and first_turn.turn_order=1
                   and first_turn.active
               where v.owner_id=%s and a.mode=%s
                 and v.review_state='accepted' and v.status='supported'
                 and v.is_english_retry=false
               order by a.attempt_order asc, v.accepted_at asc nulls last, v.verdict_revision asc""",
            (user.id, mode),
        ).fetchall()

        events: list[AcceptedEvent] = []
        primary_dimensions = {
            row["verdict_id"]: row["dimension"] for row in accepted_rows
        }
        for row in accepted_rows:
            dims = row["dimensions"] or []
            if not dims and row["rating"] is not None:
                dims = [
                    {
                        "dimension": row["dimension"],
                        "rating": row["rating"],
                        "status": "supported",
                        "reason": row["reason"],
                        "answer_excerpt": row["answer_excerpt"],
                        "passage_ref": row["passage_ref"],
                        "passage_excerpt": row["passage_excerpt"],
                    }
                ]
            for d in dims:
                if d.get("status") != "supported" or d.get("rating") is None:
                    continue
                events.append(
                    AcceptedEvent(
                        concept_id=row["concept_id"],
                        session_id=row["session_id"],
                        attempt_id=row["attempt_id"],
                        verdict_id=row["verdict_id"],
                        attempt_order=row["attempt_order"],
                        verdict_revision=row["verdict_revision"],
                        attempt_kind=row["attempt_kind"],
                        module=row["module"],
                        skill_id=row["skill_id"],
                        dimension=d["dimension"],
                        rating=int(d["rating"]),
                        scenario=row["scenario"] or "",
                        hints_used=bool(row["hints_used"]),
                        prior_answer_shown=bool(row["prior_answer_shown"]),
                        is_english_retry=bool(row["is_english_retry"]),
                        accepted_at=row["accepted_at"],
                        communication_feedback=row["communication_feedback"],
                        reason=d.get("reason") or row["reason"] or "",
                        missed_step=row["missed_step"],
                        answer_excerpt=d.get("answer_excerpt")
                        or row["answer_excerpt"]
                        or "",
                        passage_ref=d.get("passage_ref") or row["passage_ref"] or "",
                        passage_excerpt=d.get("passage_excerpt")
                        or row["passage_excerpt"]
                        or "",
                    )
                )

        transitions, summaries = compute_progression(events)
        verdict_status_map: dict[UUID, tuple[str | None, str]] = {}
        for tr in transitions:
            ev = tr.event
            if ev.dimension == primary_dimensions[ev.verdict_id]:
                verdict_status_map[ev.verdict_id] = (
                    tr.status_after,
                    tr.evidence_reason,
                )
            db.execute(
                """insert into profile_entries(
                     id,owner_id,mode,concept_id,session_id,attempt_id,verdict_id,
                     skill_id,dimension,rating,status,accepted_at,
                     attempt_order,attempt_kind,module,scenario,
                     status_before,evidence_reason,communication_feedback,
                     hints_used,prior_answer_shown
                   )
                   values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   on conflict (owner_id,mode,verdict_id,dimension) do nothing""",
                (
                    uuid4(),
                    user.id,
                    mode,
                    ev.concept_id,
                    ev.session_id,
                    ev.attempt_id,
                    ev.verdict_id,
                    ev.skill_id,
                    ev.dimension,
                    ev.rating,
                    tr.status_after,
                    ev.accepted_at,
                    ev.attempt_order,
                    ev.attempt_kind,
                    ev.module,
                    ev.scenario,
                    tr.status_before,
                    tr.evidence_reason,
                    ev.communication_feedback,
                    ev.hints_used,
                    ev.prior_answer_shown,
                ),
            )

        for vid, (st_after, note) in verdict_status_map.items():
            db.execute(
                "update verdicts set status_after=%s, evidence_note=%s where id=%s and owner_id=%s",
                (st_after, note, vid, user.id),
            )

        # Reconcile active tasks per concept deterministically without duplicating existing IDs.
        desired, _recommended = plan_next_tasks(summaries)
        desired_keys = {
            (t.concept_id, t.skill_id, t.dimension, t.purpose): t for t in desired
        }
        existing_active = db.execute(
            """select id,concept_id,skill_id,dimension,purpose,verdict_id,state
               from practice_tasks
               where owner_id=%s and mode=%s and state in ('ready','waiting')""",
            (user.id, mode),
        ).fetchall()
        kept_keys: set[tuple] = set()
        for row in existing_active:
            k = (row["concept_id"], row["skill_id"], row["dimension"], row["purpose"])
            spec = desired_keys.get(k)
            if spec and row["verdict_id"] == spec.verdict_id:
                db.execute(
                    """update practice_tasks
                       set state=%s, destination_module=%s, reason=%s, updated_at=now()
                       where id=%s and owner_id=%s""",
                    (
                        spec.state,
                        spec.destination_module,
                        spec.reason,
                        row["id"],
                        user.id,
                    ),
                )
                kept_keys.add(k)
            else:
                db.execute(
                    "update practice_tasks set state='cancelled', updated_at=now() where id=%s and owner_id=%s",
                    (row["id"], user.id),
                )

        for k, spec in desired_keys.items():
            if k in kept_keys:
                continue
            db.execute(
                """insert into practice_tasks(
                     id,owner_id,session_id,mode,concept_id,verdict_id,source_attempt_id,
                     skill_id,dimension,purpose,destination_module,reason,
                     origin_answer_excerpt,origin_passage_ref,origin_passage_text,state
                   )
                   values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   on conflict do nothing""",
                (
                    uuid4(),
                    user.id,
                    spec.session_id,
                    mode,
                    spec.concept_id,
                    spec.verdict_id,
                    spec.source_attempt_id,
                    spec.skill_id,
                    spec.dimension,
                    spec.purpose,
                    spec.destination_module,
                    spec.reason,
                    spec.origin_answer_excerpt,
                    spec.origin_passage_ref,
                    spec.origin_passage_text,
                    spec.state,
                ),
            )

    def delete(self, user, session_id, mode, revision, request_id):
        with self.owned(user) as db:
            row = self._read(db, user, session_id, mode, lock=True)
            if not db.execute(
                "insert into deletions(owner_id,request_id,session_id) values(%s,%s,%s) on conflict do nothing",
                (user.id, request_id, session_id),
            ).rowcount:
                raise Problem(409, "This request has already been used.")
            if row["revision"] != revision:
                raise Problem(409, "Session changed. Refresh your history.")
            db.execute(
                "update operations set response=null where owner_id=%s and session_id=%s",
                (user.id, session_id),
            )
            if not db.execute(
                "delete from sessions where owner_id=%s and id=%s and mode=%s and revision=%s",
                (user.id, session_id, mode, revision),
            ).rowcount:
                raise Problem(409, "Session changed. Refresh your history.")
            self._rebuild_profile(db, user, mode)
            db.execute(
                """delete from concepts c
                   where c.owner_id=%s
                     and not exists (select 1 from sessions s where s.concept_id=c.id)
                     and not exists (select 1 from passages p where p.concept_id=c.id)""",
                (user.id,),
            )

    def reserve(self, user, request_id, service, units):
        with self.owned(user) as db:
            result = db.execute(
                "select pramaan_control.reserve(%s,%s,%s,%s) as result",
                (request_id, user.id, service, units),
            ).fetchone()["result"]
            if result != "ok":
                raise Problem(
                    409 if result == "duplicate" else 429,
                    f"Live check blocked ({result}).",
                )

    def finish(self, user, request_id, outcome, ms, usage):
        with self.connection() as db:
            db.execute(
                "select pramaan_control.finish(%s,%s,%s,%s,%s)",
                (request_id, user.id, outcome, ms, Jsonb(usage)),
            )

    # --- Idempotency helpers ---

    @staticmethod
    def _check_or_insert_op(
        db,
        user,
        request_id: UUID,
        *,
        operation: str,
        target_id: UUID,
        session_id: UUID,
        mode: Mode,
        payload: dict,
    ):
        digest = _input_hash(payload)
        inserted = db.execute(
            """insert into operations(owner_id,request_id,session_id,operation,target_id,mode,input_hash,state)
               values(%s,%s,%s,%s,%s,%s,%s,'pending')
               on conflict do nothing returning request_id""",
            (user.id, request_id, session_id, operation, target_id, mode, digest),
        ).fetchone()
        if inserted:
            return None
        prior = db.execute(
            """select session_id,operation,target_id,mode,input_hash,state,response
               from operations where owner_id=%s and request_id=%s""",
            (user.id, request_id),
        ).fetchone()
        if (
            not prior
            or prior["operation"] != operation
            or prior["target_id"] != target_id
            or prior["mode"] != mode
            or prior["input_hash"] != digest
            or prior["response"] is None
        ):
            raise Problem(409, "This request has already been used.")
        if prior["state"] == "pending":
            raise Problem(409, "This request is already in progress.")
        return prior["response"]

    @staticmethod
    def _complete_op(db, user, request_id: UUID, response_payload: dict):
        db.execute(
            """update operations set state='completed', response=%s
               where owner_id=%s and request_id=%s""",
            (Jsonb(response_payload), user.id, request_id),
        )

    @staticmethod
    def _load_profile_entries(
        db, user, mode: Mode, concept_id: UUID | None = None
    ) -> list[ProfileEntryView]:
        where_extra = "and pe.concept_id=%s" if concept_id is not None else ""
        params = (
            (user.id, mode, concept_id) if concept_id is not None else (user.id, mode)
        )
        rows = db.execute(
            f"""select pe.id,pe.concept_id,c.name as topic,pe.session_id,pe.attempt_id,
                       pe.verdict_id,pe.attempt_order,pe.attempt_kind,pe.module,pe.scenario,
                       pe.skill_id,pe.dimension,pe.rating,pe.status_before,pe.status,
                       pe.evidence_reason,pe.communication_feedback,
                       pe.hints_used,pe.prior_answer_shown,pe.accepted_at,
                       v.learner_words,
                       coalesce(d->>'passage_ref',v.passage_ref) as passage_ref,
                       coalesce(d->>'passage_excerpt',v.passage_excerpt) as passage_excerpt
                from profile_entries pe
                join concepts c on c.id=pe.concept_id
                join verdicts v on v.id=pe.verdict_id and v.owner_id=pe.owner_id
                    and v.review_state='accepted' and v.status='supported'
                left join lateral jsonb_array_elements(v.dimensions) d
                    on d->>'dimension'=pe.dimension
                where pe.owner_id=%s and pe.mode=%s {where_extra}
                order by pe.attempt_order asc, pe.accepted_at asc, pe.dimension""",
            params,
        ).fetchall()
        return [ProfileEntryView(**r) for r in rows]

    @staticmethod
    def _load_tasks(
        db,
        user,
        mode: Mode,
        session_id: UUID | None = None,
        concept_id: UUID | None = None,
    ) -> list[PracticeTaskView]:
        clauses = ["owner_id=%s", "mode=%s"]
        params: list = [user.id, mode]
        if session_id is not None:
            clauses.append("session_id=%s")
            params.append(session_id)
        if concept_id is not None:
            clauses.append("concept_id=%s")
            params.append(concept_id)
        if session_id is None:
            clauses.append("state in ('ready','waiting')")
        rows = db.execute(
            f"""select id,session_id,concept_id,verdict_id,source_attempt_id,
                       skill_id,dimension,purpose,destination_module,reason,
                       origin_answer_excerpt,origin_passage_ref,origin_passage_text,
                       state,created_at
                from practice_tasks
                where {" and ".join(clauses)}
                order by case when state='ready' then 0 else 1 end, created_at asc""",
            params,
        ).fetchall()
        return [PracticeTaskView(**r) for r in rows]

    @staticmethod
    def _build_targets_and_recommended(
        entries: list[ProfileEntryView], tasks: list[PracticeTaskView]
    ) -> tuple[list[TargetProgressView], PracticeTaskView | None]:
        by_key: dict[tuple[UUID, str, str], list[ProfileEntryView]] = {}
        for e in entries:
            by_key.setdefault((e.concept_id, e.skill_id, e.dimension), []).append(e)
        targets: list[TargetProgressView] = []
        for (cid, sid, dim), group in sorted(
            by_key.items(), key=lambda kv: (kv[0][1], kv[0][2])
        ):
            latest = group[-1]
            pending = latest.status == "Improving" or (
                latest.status != "Demonstrated" and latest.rating == 2
            )
            targets.append(
                TargetProgressView(
                    concept_id=cid,
                    topic=latest.topic,
                    skill_id=sid,
                    dimension=dim,
                    latest_rating=latest.rating,
                    current_status=latest.status,
                    independent_check_pending=pending,
                    supporting_verdict_ids=[g.verdict_id for g in group],
                    history=group,
                )
            )
        # Pick the one recommended task matching ARCHITECTURE.md ranking.
        target_map = {(t.concept_id, t.skill_id, t.dimension): t for t in targets}
        ready_gaps = [t for t in tasks if t.state == "ready" and t.purpose == "gap"]
        ready_gaps.sort(
            key=lambda t: (
                target_map[(t.concept_id, t.skill_id, t.dimension)].latest_rating
                if (t.concept_id, t.skill_id, t.dimension) in target_map
                else 9,
                -(
                    target_map[(t.concept_id, t.skill_id, t.dimension)]
                    .history[-1]
                    .attempt_order
                    if (t.concept_id, t.skill_id, t.dimension) in target_map
                    and target_map[(t.concept_id, t.skill_id, t.dimension)].history
                    else 0
                ),
                t.skill_id,
                t.dimension,
            )
        )
        ready_checks = [
            t for t in tasks if t.state == "ready" and t.purpose == "independent_check"
        ]
        recommended = (
            ready_gaps[0] if ready_gaps else (ready_checks[0] if ready_checks else None)
        )
        return targets, recommended

    @staticmethod
    def _load_english_retries(
        db, user, mode: Mode, concept_id: UUID | None = None
    ) -> list[EnglishRetryView]:
        where_extra = "and a.concept_id=%s" if concept_id is not None else ""
        params = (
            (user.id, mode, concept_id) if concept_id is not None else (user.id, mode)
        )
        rows = db.execute(
            f"""select v.session_id,v.attempt_id,a.retry_parent_attempt_id,
                       v.id as verdict_id,v.skill_id,v.learner_words,
                       coalesce(v.communication_feedback, v.reason) as communication_feedback,
                       v.accepted_at
                from verdicts v
                join attempts a on a.id=v.attempt_id
                where v.owner_id=%s and a.mode=%s
                  and v.is_english_retry=true and v.review_state='accepted'
                  {where_extra}
                order by v.accepted_at desc nulls last, v.created_at desc""",
            params,
        ).fetchall()
        return [EnglishRetryView(**r) for r in rows]

    @staticmethod
    def _load_open_questions(
        db, user, mode: Mode, concept_id: UUID | None = None
    ) -> list[OpenQuestionView]:
        where_extra = "and a.concept_id=%s" if concept_id is not None else ""
        params = (
            (user.id, mode, concept_id) if concept_id is not None else (user.id, mode)
        )
        rows = db.execute(
            f"""select v.session_id, s.title as session_title, v.id as verdict_id,
                       coalesce(v.open_question, v.reason) as open_question,
                       v.reason, v.created_at
                from verdicts v
                join attempts a on a.id=v.attempt_id
                join sessions s on s.id=v.session_id
                where v.owner_id=%s and a.mode=%s
                  and v.review_state='unresolved' and v.is_english_retry=false
                  {where_extra}
                order by v.created_at desc""",
            params,
        ).fetchall()
        return [OpenQuestionView(**r) for r in rows]

    @staticmethod
    def _build_attempt_view(db, user, attempt_row) -> AttemptView:
        turn_rows = db.execute(
            """select id,turn_order,role,question,confirmed_text,answer_revision,confirmed_at,generation
               from turns
               where owner_id=%s and attempt_id=%s and active=true
               order by turn_order asc""",
            (user.id, attempt_row["id"]),
        ).fetchall()
        verdict_row = db.execute(
            """select id,turn_id,answer_revision,verdict_revision,rubric_version,
                      dimension,rating,status,review_state,learner_words,answer_excerpt,
                      passage_version_id,passage_ref,passage_location,passage_excerpt,
                      reason,input_revisions,dimensions,supported_points,missed_step,
                      communication_feedback,prism_status,needs_review,open_question,
                      accepted_at,skill_id,attempt_kind,is_english_retry,status_after,
                      evidence_note,created_at
               from verdicts
               where owner_id=%s and attempt_id=%s
               order by verdict_revision desc, created_at desc limit 1""",
            (user.id, attempt_row["id"]),
        ).fetchone()
        objection_rows = db.execute(
            """select id,verdict_id,reason,alternate_passage_id,outcome,
                      replacement_verdict_id,created_at
               from objections
               where owner_id=%s and attempt_id=%s
               order by created_at desc""",
            (user.id, attempt_row["id"]),
        ).fetchall()
        verdict_view = None
        if verdict_row:
            dims = [
                DimensionVerdictView(**d) for d in (verdict_row["dimensions"] or [])
            ]
            verdict_view = VerdictView(
                **{
                    **verdict_row,
                    "dimensions": dims,
                    "input_revisions": verdict_row["input_revisions"] or {},
                    "supported_points": verdict_row["supported_points"] or [],
                }
            )
        why = (
            WhyQuestionView(**attempt_row["why_question"])
            if attempt_row.get("why_question")
            and attempt_row["attempt_kind"] != "independent_check"
            else None
        )
        turns = [TurnPublicView(**t) for t in turn_rows]
        return AttemptView(
            id=attempt_row["id"],
            session_id=attempt_row["session_id"],
            mode=attempt_row["mode"],
            module=attempt_row["module"],
            attempt_kind=attempt_row["attempt_kind"],
            attempt_order=attempt_row["attempt_order"],
            scenario=attempt_row["scenario"],
            concept_id=attempt_row["concept_id"],
            passage_version_id=attempt_row["passage_version_id"],
            skill_id=attempt_row["skill_id"],
            target_dimension=attempt_row["target_dimension"],
            origin_verdict_id=attempt_row["origin_verdict_id"],
            origin_task_id=attempt_row["origin_task_id"],
            retry_parent_attempt_id=attempt_row["retry_parent_attempt_id"],
            hints_used=bool(attempt_row["hints_used"]),
            prior_answer_shown=bool(attempt_row["prior_answer_shown"]),
            why_question=why,
            state=attempt_row["state"],
            last_error=attempt_row["last_error"],
            revision=attempt_row["revision"],
            turn=turns[-1] if turns else None,
            turns=turns,
            verdict=verdict_view,
            objections=[ObjectionView(**o) for o in objection_rows],
            updated_at=attempt_row["updated_at"],
        )

    def profile_summary(self, user, mode: Mode) -> ProfileSummaryView:
        with self.owned(user) as db:
            entries = self._load_profile_entries(db, user, mode)
            tasks = self._load_tasks(db, user, mode)
            targets, recommended = self._build_targets_and_recommended(entries, tasks)
            return ProfileSummaryView(
                mode=mode,
                entries=entries,
                targets=targets,
                tasks=tasks,
                recommended_task=recommended,
                english_retries=self._load_english_retries(db, user, mode),
                open_questions=self._load_open_questions(db, user, mode),
            )

    def concept_detail(self, user, concept_id: UUID, mode: Mode) -> ConceptDetailView:
        with self.owned(user) as db:
            concept = db.execute(
                "select id,name from concepts where owner_id=%s and mode=%s and id=%s",
                (user.id, mode, concept_id),
            ).fetchone()
            if not concept:
                raise Problem(404, "Concept unavailable.")
            entries = self._load_profile_entries(db, user, mode, concept_id=concept_id)
            tasks = self._load_tasks(db, user, mode, concept_id=concept_id)
            targets, recommended = self._build_targets_and_recommended(entries, tasks)
            return ConceptDetailView(
                mode=mode,
                concept_id=concept["id"],
                topic=concept["name"],
                targets=targets,
                tasks=tasks,
                recommended_task=recommended,
                english_retries=self._load_english_retries(
                    db, user, mode, concept_id=concept_id
                ),
                open_questions=self._load_open_questions(
                    db, user, mode, concept_id=concept_id
                ),
            )

    @staticmethod
    def _row_to_source_view(row) -> SourceView:
        raw_blocks = row.get("extracted_blocks") or []
        blocks = [SourceBlockView.model_validate(b) for b in raw_blocks]
        return SourceView(
            id=row["id"],
            session_id=row["session_id"],
            mode=row["mode"],
            source_type=row["source_type"],
            label=row["label"],
            raw_text=row["raw_text"],
            state=row["state"],
            blocks=blocks,
            page_count=row.get("page_count"),
            partial=bool(row.get("partial")),
            last_error=row.get("last_error"),
            created_at=row["created_at"],
        )

    def workspace(self, user, session_id: UUID, mode: Mode) -> WorkspaceView:
        with self.owned(user) as db:
            session = self._read(db, user, session_id, mode)
            source_row = db.execute(
                """select id,session_id,mode,source_type,label,raw_text,state,
                          extracted_blocks,page_count,partial,last_error,created_at
                   from sources where owner_id=%s and session_id=%s and mode=%s
                   order by created_at desc limit 1""",
                (user.id, session_id, mode),
            ).fetchone()
            passage_rows = db.execute(
                """select id,source_id,concept_id,ref_code,source_label,location,version,text,created_at
                   from passages where owner_id=%s and session_id=%s and mode=%s
                   order by version desc, created_at desc""",
                (user.id, session_id, mode),
            ).fetchall()
            attempt_rows = db.execute(
                """select id,session_id,mode,module,attempt_kind,attempt_order,scenario,
                          concept_id,passage_version_id,skill_id,target_dimension,
                          origin_verdict_id,origin_task_id,retry_parent_attempt_id,
                          hints_used,prior_answer_shown,why_question,
                          state,last_error,revision,updated_at
                   from attempts where owner_id=%s and session_id=%s and mode=%s
                   order by attempt_order asc, created_at asc""",
                (user.id, session_id, mode),
            ).fetchall()
            attempts = [self._build_attempt_view(db, user, r) for r in attempt_rows]
            latest_attempt = attempts[-1] if attempts else None
            tasks = self._load_tasks(db, user, mode, session_id=session_id)
            profile_entries = (
                self._load_profile_entries(
                    db, user, mode, concept_id=session["concept_id"]
                )
                if session["concept_id"]
                else []
            )
            actions = derive_actions(
                has_source=source_row is not None,
                has_passage=bool(passage_rows),
                attempt_state=latest_attempt.state if latest_attempt else None,
                verdict_review_state=latest_attempt.verdict.review_state
                if latest_attempt and latest_attempt.verdict
                else None,
                verdict_status=latest_attempt.verdict.status
                if latest_attempt and latest_attempt.verdict
                else None,
            )
            if (
                latest_attempt
                and latest_attempt.attempt_kind != "english_retry"
                and latest_attempt.verdict
                and latest_attempt.verdict.review_state == "accepted"
            ):
                actions.append("start_english_retry")
            return WorkspaceView(
                session=session,
                source=self._row_to_source_view(source_row) if source_row else None,
                passages=[PassageView(**p) for p in passage_rows],
                attempt=latest_attempt,
                attempts=attempts,
                tasks=tasks,
                profile_entries=profile_entries,
                allowed_actions=actions,
            )

    def create_source(
        self, user, session_id: UUID, data: SourceInput, request_id: UUID
    ) -> SourceView:
        with self.owned(user) as db:
            session = self._read(db, user, session_id, data.mode, lock=True)
            replay = self._check_or_insert_op(
                db,
                user,
                request_id,
                operation="create_source",
                target_id=session_id,
                session_id=session_id,
                mode=data.mode,
                payload=data.model_dump(mode="json"),
            )
            if replay is not None:
                return SourceView.model_validate(replay)
            if session["revision"] != data.revision:
                raise Problem(409, "Session changed. Refresh and try again.")
            if session["step"] != "draft":
                raise Problem(409, "This session already has a verified passage.")
            # Discard any pending document upload so late poll results cannot overwrite paste recovery.
            db.execute(
                """update sources
                   set state='failed', provider_job_id=null,
                       last_error='Replaced by pasted notes.', updated_at=now()
                   where owner_id=%s and session_id=%s and state='pending'""",
                (user.id, session_id),
            )
            source_id = uuid4()
            row = db.execute(
                """insert into sources(id,owner_id,session_id,mode,source_type,label,raw_text,state)
                   values(%s,%s,%s,%s,%s,%s,%s,'ready')
                   returning id,session_id,mode,source_type,label,raw_text,state,
                             extracted_blocks,page_count,partial,last_error,created_at""",
                (
                    source_id,
                    user.id,
                    session_id,
                    data.mode,
                    data.source_type,
                    data.label,
                    data.text,
                ),
            ).fetchone()
            db.execute(
                "update sessions set revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                (session_id, user.id),
            )
            result = self._row_to_source_view(row)
            self._complete_op(db, user, request_id, result.model_dump(mode="json"))
            return result

    def claim_upload_source(
        self,
        user,
        *,
        session_id: UUID,
        mode: Mode,
        source_type: str,
        label: str,
        filename: str,
        revision: int,
        request_id: UUID,
    ) -> dict:
        with self.owned(user) as db:
            session = self._read(db, user, session_id, mode, lock=True)
            replay = self._check_or_insert_op(
                db,
                user,
                request_id,
                operation="upload_source",
                target_id=session_id,
                session_id=session_id,
                mode=mode,
                payload={
                    "mode": mode,
                    "source_type": source_type,
                    "label": label,
                    "filename": filename,
                    "revision": revision,
                },
            )
            if replay is not None:
                return {"replay": SourceView.model_validate(replay), "source_id": None}
            if session["revision"] != revision:
                raise Problem(409, "Session changed. Refresh and try again.")
            if session["step"] != "draft":
                raise Problem(409, "This session already has a verified passage.")
            source_id = uuid4()
            db.execute(
                """update sources
                   set state='failed', provider_job_id=null,
                       last_error='Replaced by a newer upload.', updated_at=now()
                   where owner_id=%s and session_id=%s and state='pending'""",
                (user.id, session_id),
            )
            db.execute(
                """insert into sources(id,owner_id,session_id,mode,source_type,label,raw_text,state)
                   values(%s,%s,%s,%s,%s,%s,'','pending')""",
                (source_id, user.id, session_id, mode, source_type, label),
            )
            db.execute(
                "update sessions set revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                (session_id, user.id),
            )
            return {"replay": None, "source_id": source_id}

    def attach_source_job(
        self,
        user,
        *,
        source_id: UUID,
        session_id: UUID,
        request_id: UUID,
        provider_job_id: str | None = None,
        error: str | None = None,
    ) -> SourceView | None:
        with self.owned(user) as db:
            row = db.execute(
                """select id,state from sources
                   where owner_id=%s and id=%s and session_id=%s for update""",
                (user.id, source_id, session_id),
            ).fetchone()
            if not row or row["state"] != "pending":
                # Session/source deleted or replaced by paste mid-upload; discard late job.
                return None
            if provider_job_id:
                updated = db.execute(
                    """update sources
                       set provider_job_id=%s, updated_at=now()
                       where id=%s and owner_id=%s
                       returning id,session_id,mode,source_type,label,raw_text,state,
                                 extracted_blocks,page_count,partial,last_error,created_at""",
                    (provider_job_id, source_id, user.id),
                ).fetchone()
            else:
                updated = db.execute(
                    """update sources
                       set state='failed', provider_job_id=null, last_error=%s, updated_at=now()
                       where id=%s and owner_id=%s
                       returning id,session_id,mode,source_type,label,raw_text,state,
                                 extracted_blocks,page_count,partial,last_error,created_at""",
                    (
                        error or "Document upload failed. Paste your notes instead.",
                        source_id,
                        user.id,
                    ),
                ).fetchone()
            view = self._row_to_source_view(updated)
            self._complete_op(db, user, request_id, view.model_dump(mode="json"))
            return view

    def get_source_for_poll(self, user, source_id: UUID, mode: Mode) -> dict:
        with self.owned(user) as db:
            row = db.execute(
                """select id,session_id,mode,source_type,label,raw_text,state,
                          provider_job_id,extracted_blocks,page_count,partial,last_error,created_at
                   from sources where owner_id=%s and id=%s and mode=%s""",
                (user.id, source_id, mode),
            ).fetchone()
            if not row:
                raise Problem(404, "Source unavailable.")
            if row["state"] != "pending" or not row["provider_job_id"]:
                return {"source": self._row_to_source_view(row), "job_id": None}
            return {
                "source": self._row_to_source_view(row),
                "job_id": row["provider_job_id"],
                "source_type": row["source_type"],
                "session_id": row["session_id"],
            }

    def finalize_source_poll(
        self,
        user,
        *,
        source_id: UUID,
        session_id: UUID,
        mode: Mode,
        expected_job_id: str,
        outcome,
    ) -> SourceView | None:
        with self.owned(user) as db:
            row = db.execute(
                """select id,session_id,mode,source_type,label,raw_text,state,
                          provider_job_id,extracted_blocks,page_count,partial,last_error,created_at
                   from sources where owner_id=%s and id=%s and session_id=%s and mode=%s for update""",
                (user.id, source_id, session_id, mode),
            ).fetchone()
            if not row:
                # Session/source deleted mid-poll — never restore stale results (R7).
                return None
            if row["state"] != "pending":
                # Already finalized by an earlier concurrent poll; return current state cleanly.
                return self._row_to_source_view(row)
            if row["provider_job_id"] != expected_job_id:
                # Superseded by a newer job — discard late result.
                return None
            if outcome.state == "pending":
                return self._row_to_source_view(row)
            blocks_json = [b.model_dump(mode="json") for b in outcome.blocks]
            combined = "\n\n".join(b.text for b in outcome.blocks)[:8000]
            if outcome.state == "failed":
                updated = db.execute(
                    """update sources
                       set state='failed', provider_job_id=null, page_count=%s,
                           partial=false, last_error=%s, updated_at=now()
                       where id=%s and owner_id=%s
                       returning id,session_id,mode,source_type,label,raw_text,state,
                                 extracted_blocks,page_count,partial,last_error,created_at""",
                    (outcome.page_count, outcome.error, source_id, user.id),
                ).fetchone()
            else:
                updated = db.execute(
                    """update sources
                       set state=%s, raw_text=%s, extracted_blocks=%s, page_count=%s,
                           partial=%s, last_error=%s, provider_job_id=null, updated_at=now()
                       where id=%s and owner_id=%s
                       returning id,session_id,mode,source_type,label,raw_text,state,
                                 extracted_blocks,page_count,partial,last_error,created_at""",
                    (
                        outcome.state,
                        combined,
                        Jsonb(blocks_json),
                        outcome.page_count,
                        outcome.partial,
                        outcome.error,
                        source_id,
                        user.id,
                    ),
                ).fetchone()
            db.execute(
                "update sessions set revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                (session_id, user.id),
            )
            return self._row_to_source_view(updated)

    def get_source(self, user, source_id: UUID, mode: Mode) -> SourceView:
        with self.owned(user) as db:
            row = db.execute(
                """select id,session_id,mode,source_type,label,raw_text,state,
                          extracted_blocks,page_count,partial,last_error,created_at
                   from sources where owner_id=%s and id=%s and mode=%s""",
                (user.id, source_id, mode),
            ).fetchone()
            if not row:
                raise Problem(404, "Source unavailable.")
            return self._row_to_source_view(row)

    def verify_source(
        self, user, source_id: UUID, data: VerifySourceInput, request_id: UUID
    ) -> VerifyResult:
        with self.owned(user) as db:
            source = db.execute(
                """select id,session_id,mode,source_type,label,raw_text,state,extracted_blocks
                   from sources where owner_id=%s and id=%s and mode=%s for update""",
                (user.id, source_id, data.mode),
            ).fetchone()
            if not source:
                raise Problem(404, "Source unavailable.")
            session = self._read(db, user, source["session_id"], data.mode, lock=True)
            replay = self._check_or_insert_op(
                db,
                user,
                request_id,
                operation="verify_source",
                target_id=source_id,
                session_id=session["id"],
                mode=data.mode,
                payload=data.model_dump(mode="json"),
            )
            if replay is not None:
                return VerifyResult.model_validate(replay)
            if session["revision"] != data.revision:
                raise Problem(409, "Session changed. Refresh and try again.")
            if session["step"] != "draft":
                raise Problem(409, "Passage is already verified for this session.")
            if source["state"] not in ("ready", "partial", "verified"):
                raise Problem(
                    409,
                    "Wait for extraction to finish or paste your notes before verifying.",
                )
            blocks = source.get("extracted_blocks") or []
            matched_block = None
            if data.block_ref:
                if source["source_type"] == "paste":
                    raise Problem(
                        422,
                        "Pasted text cannot claim a PDF or image page reference.",
                    )
                matched_block = next(
                    (b for b in blocks if b.get("ref_code") == data.block_ref), None
                )
                if not matched_block:
                    raise Problem(
                        422,
                        "Selected page block was not found in this upload. Verify as pasted text instead.",
                    )
                canonical = find_exact_excerpt(
                    matched_block["text"], data.selected_text
                )
                if canonical is None:
                    raise Problem(
                        422,
                        "Edited text no longer matches the extracted block. Clear the block link to verify it as pasted text.",
                    )
            else:
                canonical = find_exact_excerpt(source["raw_text"], data.selected_text)
                if canonical is None:
                    raise Problem(
                        422,
                        "Selected passage must match text from the verified source.",
                    )
            existing_concept = db.execute(
                """select id from concepts
                   where owner_id=%s and mode=%s and lower(btrim(name))=lower(btrim(%s))""",
                (user.id, data.mode, data.topic),
            ).fetchone()
            if existing_concept:
                concept_id = existing_concept["id"]
            else:
                concept_id = uuid4()
                db.execute(
                    "insert into concepts(id,owner_id,mode,name) values(%s,%s,%s,%s)",
                    (concept_id, user.id, data.mode, data.topic),
                )
            next_version = db.execute(
                "select coalesce(max(version),0)+1 as v from passages where owner_id=%s and session_id=%s",
                (user.id, session["id"]),
            ).fetchone()["v"]
            passage_id = uuid4()
            if matched_block is not None:
                ref_code = matched_block["ref_code"]
                passage_location = matched_block["location"]
                passage_label = source["label"]
            else:
                ref_code = f"paste-v{next_version}-b1"
                passage_location = (
                    "Paste · Verified text"
                    if source["source_type"] != "paste"
                    else data.location
                )
                passage_label = (
                    f"{source['label']} (pasted edit)"
                    if source["source_type"] != "paste"
                    else source["label"]
                )
            p_row = db.execute(
                """insert into passages(id,owner_id,session_id,source_id,concept_id,mode,ref_code,source_label,location,version,text)
                   values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   returning id,source_id,concept_id,ref_code,source_label,location,version,text,created_at""",
                (
                    passage_id,
                    user.id,
                    session["id"],
                    source_id,
                    concept_id,
                    data.mode,
                    ref_code,
                    passage_label,
                    passage_location,
                    next_version,
                    canonical,
                ),
            ).fetchone()
            db.execute(
                "update sources set state='verified' where id=%s and owner_id=%s",
                (source_id, user.id),
            )
            new_rev = db.execute(
                """update sessions
                   set topic=%s, concept_id=%s, step='verified', revision=revision+1, updated_at=now()
                   where id=%s and owner_id=%s
                   returning revision""",
                (data.topic, concept_id, session["id"], user.id),
            ).fetchone()["revision"]
            result = VerifyResult(
                concept_id=concept_id,
                topic=data.topic,
                passage=PassageView(**p_row),
                session_revision=new_rev,
            )
            self._complete_op(db, user, request_id, result.model_dump(mode="json"))
            return result

    def add_passage(
        self, user, session_id: UUID, data: AddPassageInput, request_id: UUID
    ) -> PassageView:
        with self.owned(user) as db:
            session = self._read(db, user, session_id, data.mode, lock=True)
            replay = self._check_or_insert_op(
                db,
                user,
                request_id,
                operation="add_passage",
                target_id=session_id,
                session_id=session_id,
                mode=data.mode,
                payload=data.model_dump(mode="json"),
            )
            if replay is not None:
                return PassageView.model_validate(replay)
            if session["revision"] != data.revision:
                raise Problem(409, "Session changed. Refresh and try again.")
            if not session["concept_id"]:
                raise Problem(
                    409, "Verify an initial passage before adding alternates."
                )
            source_id = uuid4()
            db.execute(
                """insert into sources(id,owner_id,session_id,mode,source_type,label,raw_text,state)
                   values(%s,%s,%s,%s,'paste',%s,%s,'verified')""",
                (source_id, user.id, session_id, data.mode, data.label, data.text),
            )
            next_version = db.execute(
                "select coalesce(max(version),0)+1 as v from passages where owner_id=%s and session_id=%s",
                (user.id, session_id),
            ).fetchone()["v"]
            passage_id = uuid4()
            ref_code = f"paste-v{next_version}-b1"
            p_row = db.execute(
                """insert into passages(id,owner_id,session_id,source_id,concept_id,mode,ref_code,source_label,location,version,text)
                   values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   returning id,source_id,concept_id,ref_code,source_label,location,version,text,created_at""",
                (
                    passage_id,
                    user.id,
                    session_id,
                    source_id,
                    session["concept_id"],
                    data.mode,
                    ref_code,
                    data.label,
                    data.location,
                    next_version,
                    data.text,
                ),
            ).fetchone()
            db.execute(
                "update sessions set revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                (session_id, user.id),
            )
            view = PassageView(**p_row)
            self._complete_op(db, user, request_id, view.model_dump(mode="json"))
            return view

    @staticmethod
    def _session_passages_payload(
        db, user, session_id: UUID
    ) -> tuple[list[dict], dict]:
        rows = db.execute(
            """select id,ref_code,location,text from passages
               where owner_id=%s and session_id=%s
               order by version asc, created_at asc""",
            (user.id, session_id),
        ).fetchall()
        items = [
            {
                "id": str(r["id"]),
                "ref_code": r["ref_code"],
                "location": r["location"],
                "text": r["text"],
            }
            for r in rows
        ]
        by_id = {str(r["id"]): r for r in rows}
        return items, by_id

    @staticmethod
    def _prior_questions_for_concept(
        db, user, mode: Mode, concept_id: UUID
    ) -> list[str]:
        rows = db.execute(
            """select t.question
               from turns t
               join attempts a on a.id=t.attempt_id
               where t.owner_id=%s and a.mode=%s and a.concept_id=%s
                 and t.active=true and a.attempt_kind <> 'english_retry'
               order by t.created_at asc""",
            (user.id, mode, concept_id),
        ).fetchall()
        return [r["question"] for r in rows]

    def claim_start_attempt(
        self,
        user,
        session_id: UUID,
        data: AttemptInput,
        request_id: UUID,
    ) -> dict:
        with self.owned(user) as db:
            session = self._read(db, user, session_id, data.mode, lock=True)
            replay = self._check_or_insert_op(
                db,
                user,
                request_id,
                operation="start_attempt",
                target_id=session_id,
                session_id=session_id,
                mode=data.mode,
                payload=data.model_dump(mode="json"),
            )
            if replay is not None:
                return {"replay": AttemptView.model_validate(replay)}
            if session["revision"] != data.revision:
                raise Problem(409, "Session changed. Refresh and try again.")
            if session["step"] == "draft" or not session["concept_id"]:
                raise Problem(409, "Verify a study passage before starting a turn.")
            passage = db.execute(
                """select id,concept_id,ref_code,location,text
                   from passages
                   where owner_id=%s and session_id=%s and mode=%s and id=%s""",
                (user.id, session_id, data.mode, data.passage_version_id),
            ).fetchone()
            if not passage:
                raise Problem(404, "Verified passage unavailable.")

            next_order = db.execute(
                "select coalesce(max(attempt_order),0)+1 as n from attempts where owner_id=%s and mode=%s",
                (user.id, data.mode),
            ).fetchone()["n"]

            # --- English retry: linked to an existing accepted/reviewed attempt ---
            if data.attempt_kind == "english_retry":
                if not data.retry_parent_attempt_id:
                    raise Problem(422, "Select the attempt to retry in English.")
                parent = db.execute(
                    """select id,skill_id,target_dimension,passage_version_id,concept_id,
                              state,attempt_kind
                       from attempts
                       where owner_id=%s and mode=%s and session_id=%s and id=%s""",
                    (user.id, data.mode, session_id, data.retry_parent_attempt_id),
                ).fetchone()
                if not parent:
                    raise Problem(404, "Original attempt unavailable.")
                if (
                    parent["state"] != "accepted"
                    or parent["attempt_kind"] == "english_retry"
                    or data.task_id is not None
                    or parent["passage_version_id"] != passage["id"]
                ):
                    raise Problem(409, "Choose an accepted technical answer to retry.")
                parent_turn = db.execute(
                    """select confirmed_text from turns
                       where owner_id=%s and attempt_id=%s and active=true and confirmed_text is not null
                       order by turn_order desc limit 1""",
                    (user.id, parent["id"]),
                ).fetchone()
                if not parent_turn:
                    raise Problem(
                        409, "Confirm the original answer before retrying in English."
                    )
                attempt_id = uuid4()
                db.execute(
                    """insert into attempts(
                         id,owner_id,session_id,mode,module,attempt_kind,attempt_order,
                         scenario,concept_id,passage_version_id,skill_id,target_dimension,
                         retry_parent_attempt_id,hints_used,prior_answer_shown,
                         state,active_request_id
                       )
                       values(%s,%s,%s,%s,'interview','english_retry',%s,'English retry',%s,%s,%s,%s,%s,false,true,'awaiting_answer',null)""",
                    (
                        attempt_id,
                        user.id,
                        session_id,
                        data.mode,
                        next_order,
                        parent["concept_id"],
                        parent["passage_version_id"],
                        parent["skill_id"],
                        parent["target_dimension"],
                        parent["id"],
                    ),
                )
                db.execute(
                    """insert into turns(
                         id,owner_id,session_id,attempt_id,turn_order,role,question,
                         expected_reasoning,allowed_passage_ids,active,generation
                       )
                       values(%s,%s,%s,%s,1,'interviewer',%s,%s,%s,true,1)""",
                    (
                        uuid4(),
                        user.id,
                        session_id,
                        attempt_id,
                        "Re-explain your previous answer clearly in English. This updates communication feedback only — technical progress stays unchanged.",
                        "Communication clarity retry only.",
                        Jsonb([str(parent["passage_version_id"])]),
                    ),
                )
                db.execute(
                    "update sessions set step='answering', revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                    (session_id, user.id),
                )
                row = db.execute(
                    """select id,session_id,mode,module,attempt_kind,attempt_order,scenario,
                              concept_id,passage_version_id,skill_id,target_dimension,
                              origin_verdict_id,origin_task_id,retry_parent_attempt_id,
                              hints_used,prior_answer_shown,why_question,
                              state,last_error,revision,updated_at
                       from attempts where id=%s and owner_id=%s""",
                    (attempt_id, user.id),
                ).fetchone()
                view = self._build_attempt_view(db, user, row)
                self._complete_op(db, user, request_id, view.model_dump(mode="json"))
                return {"replay": view}

            # --- Defense / Interview / Independent Check ---
            task = None
            origin_verdict_id = None
            why_question = None
            skill_id = slug_skill(data.skill_id) if data.skill_id else "general-concept"
            target_dim = data.target_dimension or "application"
            missed_step = None
            module = data.module
            role = (data.target_role or session.get("target_role") or "").strip()

            if data.task_id is not None:
                task = db.execute(
                    """select id,verdict_id,skill_id,dimension,purpose,destination_module,state,
                              reason,origin_answer_excerpt,origin_passage_ref,origin_passage_text
                       from practice_tasks
                       where owner_id=%s and mode=%s and id=%s and concept_id=%s
                         and session_id=%s for update""",
                    (
                        user.id,
                        data.mode,
                        data.task_id,
                        passage["concept_id"],
                        session_id,
                    ),
                ).fetchone()
                if not task:
                    raise Problem(404, "Practice task unavailable.")
                expected_kind = (
                    "independent_check"
                    if task["purpose"] == "independent_check"
                    else "interview"
                    if task["destination_module"] == "interview"
                    else "defense"
                )
                if (
                    task["state"] != "ready"
                    or data.attempt_kind != expected_kind
                    or task["destination_module"] != data.module
                    or task["origin_passage_ref"] != passage["ref_code"]
                ):
                    raise Problem(409, "Exercise changed. Refresh your history.")
                origin_verdict_id = task["verdict_id"]
                skill_id = task["skill_id"]
                target_dim = task["dimension"]
                missed_step = task["reason"]
                module = task["destination_module"]
                if data.attempt_kind != "independent_check":
                    why_question = {
                        "source_answer": task["origin_answer_excerpt"] or None,
                        "source_passage_ref": task["origin_passage_ref"]
                        or passage["ref_code"],
                        "source_passage_text": task["origin_passage_text"] or None,
                        "missed_step": task["reason"],
                        "reason": f"Selected from your accepted gap on {skill_id} ({target_dim}).",
                    }
            elif data.attempt_kind != "defense" or module != "mindcourt":
                raise Problem(409, "Choose a ready exercise from your profile.")

            if data.attempt_kind in ("interview", "independent_check"):
                if not role:
                    role = "Machine learning engineer"
                module = "interview"
                db.execute(
                    "update sessions set target_role=%s where id=%s and owner_id=%s",
                    (role, session_id, user.id),
                )

            is_indep = data.attempt_kind == "independent_check"
            prior_shown = data.prior_answer_shown
            hints = data.hints_used

            attempt_id = uuid4()
            db.execute(
                """insert into attempts(
                     id,owner_id,session_id,mode,module,attempt_kind,attempt_order,
                     concept_id,passage_version_id,skill_id,target_dimension,
                     origin_verdict_id,origin_task_id,hints_used,prior_answer_shown,
                     why_question,state,active_request_id
                   )
                   values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'generating',%s)""",
                (
                    attempt_id,
                    user.id,
                    session_id,
                    data.mode,
                    module,
                    data.attempt_kind,
                    next_order,
                    passage["concept_id"],
                    data.passage_version_id,
                    skill_id,
                    target_dim,
                    origin_verdict_id,
                    data.task_id,
                    hints,
                    prior_shown,
                    Jsonb(why_question) if why_question else None,
                    request_id,
                ),
            )
            db.execute(
                "update sessions set revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                (session_id, user.id),
            )
            prior_qs = self._prior_questions_for_concept(
                db, user, data.mode, passage["concept_id"]
            )
            if data.attempt_kind in ("interview", "independent_check"):
                return {
                    "replay": None,
                    "kind": "interview_question",
                    "attempt_id": attempt_id,
                    "session_id": session_id,
                    "topic": session["topic"],
                    "target_role": role,
                    "skill_id": skill_id,
                    "target_dimension": target_dim,
                    "passage_id": str(passage["id"]),
                    "passage_text": passage["text"],
                    "missed_step": missed_step,
                    "prior_questions": prior_qs,
                    "independent_check": is_indep,
                }
            return {
                "replay": None,
                "kind": "question",
                "focus": {
                    "skill_id": skill_id,
                    "dimension": target_dim,
                    "missed_step": missed_step,
                }
                if task
                else None,
                "attempt_id": attempt_id,
                "topic": session["topic"],
                "passage_id": str(passage["id"]),
                "passage_text": passage["text"],
                "session_id": session_id,
            }

    def claim_confirm_turn(
        self,
        user,
        turn_id: UUID,
        mode: Mode,
        text: str,
        revision: int,
        request_id: UUID,
    ) -> dict:
        with self.owned(user) as db:
            turn = db.execute(
                """select t.id,t.session_id,t.attempt_id,t.turn_order,t.role,
                          t.question,t.expected_reasoning,t.answer_revision,t.active
                   from turns t
                   where t.owner_id=%s and t.id=%s for update""",
                (user.id, turn_id),
            ).fetchone()
            if not turn or not turn["active"]:
                raise Problem(404, "Turn unavailable.")
            attempt = db.execute(
                """select id,session_id,mode,module,attempt_kind,scenario,
                          passage_version_id,target_dimension,retry_parent_attempt_id,
                          state,revision
                   from attempts where owner_id=%s and id=%s and mode=%s for update""",
                (user.id, turn["attempt_id"], mode),
            ).fetchone()
            if not attempt:
                raise Problem(404, "Attempt unavailable.")
            session = self._read(db, user, attempt["session_id"], mode, lock=True)
            replay = self._check_or_insert_op(
                db,
                user,
                request_id,
                operation="confirm_turn",
                target_id=turn_id,
                session_id=session["id"],
                mode=mode,
                payload={"mode": mode, "text": text, "revision": revision},
            )
            if replay is not None:
                return {"replay": AttemptView.model_validate(replay)}
            if attempt["revision"] != revision:
                raise Problem(409, "Attempt changed. Refresh and try again.")
            if attempt["state"] != "awaiting_answer":
                raise Problem(409, "This question is not waiting for confirmation.")
            latest_active = db.execute(
                """select id from turns where owner_id=%s and attempt_id=%s and active=true
                   order by turn_order desc limit 1""",
                (user.id, attempt["id"]),
            ).fetchone()
            if not latest_active or latest_active["id"] != turn_id:
                raise Problem(409, "Answer the current active turn.")

            new_answer_rev = turn["answer_revision"] + 1
            db.execute(
                """update turns
                   set confirmed_text=%s, answer_revision=%s, confirmed_at=now()
                   where id=%s and owner_id=%s""",
                (text, new_answer_rev, turn_id, user.id),
            )
            passages_list, passages_by_id = self._session_passages_payload(
                db, user, session["id"]
            )
            primary = passages_by_id[str(attempt["passage_version_id"])]

            # --- English retry: communication-only feedback, never technical scoring ---
            if attempt["attempt_kind"] == "english_retry":
                parent_ans = ""
                if attempt["retry_parent_attempt_id"]:
                    pt = db.execute(
                        """select confirmed_text from turns
                           where owner_id=%s and attempt_id=%s and active=true and confirmed_text is not null
                           order by turn_order desc limit 1""",
                        (user.id, attempt["retry_parent_attempt_id"]),
                    ).fetchone()
                    if pt:
                        parent_ans = pt["confirmed_text"] or ""
                db.execute(
                    """update attempts
                       set state='assessing', active_request_id=%s, last_error=null,
                           revision=revision+1, updated_at=now()
                       where id=%s and owner_id=%s""",
                    (request_id, attempt["id"], user.id),
                )
                db.execute(
                    "update sessions set revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                    (session["id"], user.id),
                )
                return {
                    "replay": None,
                    "kind": "english_retry",
                    "attempt_id": attempt["id"],
                    "session_id": session["id"],
                    "turn_id": turn_id,
                    "answer_revision": new_answer_rev,
                    "parent_answer": parent_ans,
                    "retry_text": text,
                    "passage_id": str(primary["id"]),
                    "passage_ref": primary["ref_code"],
                    "passage_location": primary["location"],
                    "passage_text": primary["text"],
                }

            next_state = "generating" if turn["turn_order"] == 1 else "assessing"
            db.execute(
                """update attempts
                   set state=%s, active_request_id=%s, last_error=null,
                       revision=revision+1, updated_at=now()
                   where id=%s and owner_id=%s""",
                (next_state, request_id, attempt["id"], user.id),
            )
            db.execute(
                "update sessions set revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                (session["id"], user.id),
            )
            if turn["turn_order"] == 1:
                if attempt["attempt_kind"] in ("interview", "independent_check"):
                    return {
                        "replay": None,
                        "kind": "interview_followup",
                        "attempt_id": attempt["id"],
                        "session_id": session["id"],
                        "topic": session["topic"],
                        "target_role": session["target_role"]
                        or "Machine learning engineer",
                        "scenario": attempt["scenario"]
                        or session["topic"]
                        or "Interview",
                        "turn1_question": turn["question"],
                        "turn1_answer": text,
                        "passage_id": str(primary["id"]),
                        "passage_text": primary["text"],
                    }
                return {
                    "replay": None,
                    "kind": "followup",
                    "attempt_id": attempt["id"],
                    "session_id": session["id"],
                    "topic": session["topic"],
                    "turn1_question": turn["question"],
                    "turn1_answer": text,
                    "passage_id": str(primary["id"]),
                    "passage_text": primary["text"],
                }
            all_turns = db.execute(
                """select id,turn_order,role,question,expected_reasoning,confirmed_text,answer_revision
                   from turns where owner_id=%s and attempt_id=%s and active=true
                   order by turn_order asc""",
                (user.id, attempt["id"]),
            ).fetchall()
            return {
                "replay": None,
                "kind": "judge",
                "attempt_id": attempt["id"],
                "session_id": session["id"],
                "topic": session["topic"],
                "turn_id": turn_id,
                "turns": [dict(t) for t in all_turns],
                "passages": passages_list,
                "passages_by_id": passages_by_id,
                "target_dimension": attempt["target_dimension"],
                "answer_revision": new_answer_rev,
                "input_revisions": {
                    str(t["turn_order"]): t["answer_revision"] for t in all_turns
                },
                "combined_answer": "\n".join(
                    t["confirmed_text"] for t in all_turns if t["confirmed_text"]
                ),
                "objection_id": None,
                "objection_reason": None,
            }

    def claim_correct_turn(
        self,
        user,
        turn_id: UUID,
        mode: Mode,
        text: str,
        revision: int,
        request_id: UUID,
    ) -> dict:
        with self.owned(user) as db:
            turn = db.execute(
                """select id,session_id,attempt_id,turn_order,role,question,expected_reasoning,answer_revision,active
                   from turns where owner_id=%s and id=%s for update""",
                (user.id, turn_id),
            ).fetchone()
            if not turn or not turn["active"]:
                raise Problem(404, "Turn unavailable.")
            attempt = db.execute(
                """select id,session_id,mode,attempt_kind,scenario,passage_version_id,
                          target_dimension,state,revision
                   from attempts where owner_id=%s and id=%s and mode=%s for update""",
                (user.id, turn["attempt_id"], mode),
            ).fetchone()
            if not attempt:
                raise Problem(404, "Attempt unavailable.")
            session = self._read(db, user, attempt["session_id"], mode, lock=True)
            replay = self._check_or_insert_op(
                db,
                user,
                request_id,
                operation="correct_turn",
                target_id=turn_id,
                session_id=session["id"],
                mode=mode,
                payload={"mode": mode, "text": text, "revision": revision},
            )
            if replay is not None:
                return {"replay": AttemptView.model_validate(replay)}
            if attempt["revision"] != revision:
                raise Problem(409, "Attempt changed. Refresh and try again.")
            if attempt["state"] not in (
                "awaiting_answer",
                "assessment_failed",
                "provisional_review",
                "accepted",
                "unresolved",
            ):
                raise Problem(409, "This answer cannot be corrected right now.")

            db.execute(
                """update verdicts set review_state='superseded'
                   where owner_id=%s and attempt_id=%s
                     and review_state in ('provisional','accepted','unresolved')""",
                (user.id, attempt["id"]),
            )
            self._rebuild_profile(db, user, mode)

            new_answer_rev = turn["answer_revision"] + 1
            db.execute(
                """update turns
                   set confirmed_text=%s, answer_revision=%s, confirmed_at=now()
                   where id=%s and owner_id=%s""",
                (text, new_answer_rev, turn_id, user.id),
            )
            passages_list, passages_by_id = self._session_passages_payload(
                db, user, session["id"]
            )
            if turn["turn_order"] == 1 and attempt["attempt_kind"] != "english_retry":
                db.execute(
                    """update turns set active=false
                       where owner_id=%s and attempt_id=%s and turn_order=2 and active=true""",
                    (user.id, attempt["id"]),
                )
                db.execute(
                    """update attempts
                       set state='generating', active_request_id=%s, last_error=null,
                           revision=revision+1, updated_at=now()
                       where id=%s and owner_id=%s""",
                    (request_id, attempt["id"], user.id),
                )
                db.execute(
                    "update sessions set step='answering', revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                    (session["id"], user.id),
                )
                primary = passages_by_id[str(attempt["passage_version_id"])]
                if attempt["attempt_kind"] in ("interview", "independent_check"):
                    return {
                        "replay": None,
                        "kind": "interview_followup",
                        "attempt_id": attempt["id"],
                        "session_id": session["id"],
                        "topic": session["topic"],
                        "target_role": session["target_role"]
                        or "Machine learning engineer",
                        "scenario": attempt["scenario"] or "Interview",
                        "turn1_question": turn["question"],
                        "turn1_answer": text,
                        "passage_id": str(primary["id"]),
                        "passage_text": primary["text"],
                    }
                return {
                    "replay": None,
                    "kind": "followup",
                    "attempt_id": attempt["id"],
                    "session_id": session["id"],
                    "topic": session["topic"],
                    "turn1_question": turn["question"],
                    "turn1_answer": text,
                    "passage_id": str(primary["id"]),
                    "passage_text": primary["text"],
                }

            all_turns = db.execute(
                """select id,turn_order,role,question,expected_reasoning,confirmed_text,answer_revision
                   from turns where owner_id=%s and attempt_id=%s and active=true
                   order by turn_order asc""",
                (user.id, attempt["id"]),
            ).fetchall()
            if len(all_turns) < 2 or not all(t["confirmed_text"] for t in all_turns):
                raise Problem(409, "Confirm both turns before requesting reassessment.")
            db.execute(
                """update attempts
                   set state='assessing', active_request_id=%s, last_error=null,
                       revision=revision+1, updated_at=now()
                   where id=%s and owner_id=%s""",
                (request_id, attempt["id"], user.id),
            )
            db.execute(
                "update sessions set step='answering', revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                (session["id"], user.id),
            )
            return {
                "replay": None,
                "kind": "judge",
                "attempt_id": attempt["id"],
                "session_id": session["id"],
                "topic": session["topic"],
                "turn_id": turn_id,
                "turns": [dict(t) for t in all_turns],
                "passages": passages_list,
                "passages_by_id": passages_by_id,
                "target_dimension": attempt["target_dimension"],
                "answer_revision": new_answer_rev,
                "input_revisions": {
                    str(t["turn_order"]): t["answer_revision"] for t in all_turns
                },
                "combined_answer": "\n".join(
                    t["confirmed_text"] for t in all_turns if t["confirmed_text"]
                ),
                "objection_id": None,
                "objection_reason": None,
            }

    def claim_retry_attempt(
        self, user, attempt_id: UUID, mode: Mode, revision: int, request_id: UUID
    ) -> dict:
        with self.owned(user) as db:
            attempt = db.execute(
                """select id,session_id,mode,attempt_kind,scenario,concept_id,
                          passage_version_id,skill_id,target_dimension,
                          origin_task_id,retry_parent_attempt_id,state,revision,why_question,
                          (updated_at < now() - interval '30 seconds') as stale_inflight
                   from attempts where owner_id=%s and id=%s and mode=%s for update""",
                (user.id, attempt_id, mode),
            ).fetchone()
            if not attempt:
                raise Problem(404, "Attempt unavailable.")
            session = self._read(db, user, attempt["session_id"], mode, lock=True)
            replay = self._check_or_insert_op(
                db,
                user,
                request_id,
                operation="retry_attempt",
                target_id=attempt_id,
                session_id=session["id"],
                mode=mode,
                payload={"mode": mode, "revision": revision},
            )
            if replay is not None:
                return {"replay": AttemptView.model_validate(replay)}
            if attempt["revision"] != revision:
                raise Problem(409, "Attempt changed. Refresh and try again.")
            if attempt["state"] in ("generating", "assessing"):
                if not attempt["stale_inflight"]:
                    raise Problem(
                        409,
                        "This request is still running. Wait a few seconds and refresh.",
                    )
            elif attempt["state"] not in ("question_failed", "assessment_failed"):
                raise Problem(409, "This attempt does not need a retry.")
            passages_list, passages_by_id = self._session_passages_payload(
                db, user, session["id"]
            )
            primary = passages_by_id.get(str(attempt["passage_version_id"]))
            if not primary:
                raise Problem(404, "Verified passage unavailable.")
            active_turns = db.execute(
                """select id,turn_order,role,question,expected_reasoning,confirmed_text,answer_revision
                   from turns where owner_id=%s and attempt_id=%s and active=true
                   order by turn_order asc""",
                (user.id, attempt_id),
            ).fetchall()

            if attempt["state"] in ("question_failed", "generating"):
                db.execute(
                    """update attempts
                       set state='generating', active_request_id=%s, last_error=null,
                           revision=revision+1, updated_at=now()
                       where id=%s and owner_id=%s""",
                    (request_id, attempt_id, user.id),
                )
                db.execute(
                    "update sessions set revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                    (session["id"], user.id),
                )
                if active_turns and active_turns[0]["confirmed_text"]:
                    kind = (
                        "interview_followup"
                        if attempt["attempt_kind"] in ("interview", "independent_check")
                        else "followup"
                    )
                    return {
                        "replay": None,
                        "kind": kind,
                        "attempt_id": attempt_id,
                        "session_id": session["id"],
                        "topic": session["topic"],
                        "target_role": session["target_role"]
                        or "Machine learning engineer",
                        "scenario": attempt["scenario"] or "Interview",
                        "turn1_question": active_turns[0]["question"],
                        "turn1_answer": active_turns[0]["confirmed_text"],
                        "passage_id": str(primary["id"]),
                        "passage_text": primary["text"],
                    }
                if attempt["attempt_kind"] in ("interview", "independent_check"):
                    prior_qs = self._prior_questions_for_concept(
                        db, user, mode, attempt["concept_id"]
                    )
                    missed = None
                    if attempt["origin_task_id"]:
                        tk = db.execute(
                            "select reason from practice_tasks where id=%s and owner_id=%s",
                            (attempt["origin_task_id"], user.id),
                        ).fetchone()
                        missed = tk["reason"] if tk else None
                    return {
                        "replay": None,
                        "kind": "interview_question",
                        "attempt_id": attempt_id,
                        "session_id": session["id"],
                        "topic": session["topic"],
                        "target_role": session["target_role"]
                        or "Machine learning engineer",
                        "skill_id": attempt["skill_id"],
                        "target_dimension": attempt["target_dimension"],
                        "passage_id": str(primary["id"]),
                        "passage_text": primary["text"],
                        "missed_step": missed,
                        "prior_questions": prior_qs,
                        "independent_check": attempt["attempt_kind"]
                        == "independent_check",
                    }
                return {
                    "replay": None,
                    "kind": "question",
                    "focus": {
                        "skill_id": attempt["skill_id"],
                        "dimension": attempt["target_dimension"],
                        "missed_step": attempt["why_question"]["missed_step"],
                    }
                    if attempt["why_question"]
                    else None,
                    "attempt_id": attempt_id,
                    "session_id": session["id"],
                    "topic": session["topic"],
                    "passage_id": str(primary["id"]),
                    "passage_text": primary["text"],
                }

            if not active_turns or not all(t["confirmed_text"] for t in active_turns):
                raise Problem(409, "No confirmed answers are available to retry.")
            db.execute(
                """update attempts
                   set state='assessing', active_request_id=%s, last_error=null,
                       revision=revision+1, updated_at=now()
                   where id=%s and owner_id=%s""",
                (request_id, attempt_id, user.id),
            )
            db.execute(
                "update sessions set revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                (session["id"], user.id),
            )
            if attempt["attempt_kind"] == "english_retry":
                parent_ans = ""
                if attempt["retry_parent_attempt_id"]:
                    pt = db.execute(
                        """select confirmed_text from turns
                           where owner_id=%s and attempt_id=%s and active=true and confirmed_text is not null
                           order by turn_order desc limit 1""",
                        (user.id, attempt["retry_parent_attempt_id"]),
                    ).fetchone()
                    parent_ans = (pt["confirmed_text"] or "") if pt else ""
                return {
                    "replay": None,
                    "kind": "english_retry",
                    "attempt_id": attempt_id,
                    "session_id": session["id"],
                    "turn_id": active_turns[0]["id"],
                    "answer_revision": active_turns[0]["answer_revision"],
                    "parent_answer": parent_ans,
                    "retry_text": active_turns[0]["confirmed_text"],
                    "passage_id": str(primary["id"]),
                    "passage_ref": primary["ref_code"],
                    "passage_location": primary["location"],
                    "passage_text": primary["text"],
                }
            latest_obj = db.execute(
                """select id,reason,alternate_passage_id from objections
                   where owner_id=%s and attempt_id=%s and outcome='failed'
                   order by created_at desc limit 1""",
                (user.id, attempt_id),
            ).fetchone()
            return {
                "replay": None,
                "kind": "judge",
                "attempt_id": attempt_id,
                "session_id": session["id"],
                "topic": session["topic"],
                "turn_id": active_turns[-1]["id"],
                "turns": [dict(t) for t in active_turns],
                "passages": passages_list,
                "passages_by_id": passages_by_id,
                "target_dimension": attempt["target_dimension"],
                "answer_revision": active_turns[-1]["answer_revision"],
                "input_revisions": {
                    str(t["turn_order"]): t["answer_revision"] for t in active_turns
                },
                "combined_answer": "\n".join(
                    t["confirmed_text"] for t in active_turns if t["confirmed_text"]
                ),
                "objection_id": latest_obj["id"] if latest_obj else None,
                "objection_reason": latest_obj["reason"] if latest_obj else None,
            }

    def accept_verdict(
        self,
        user,
        verdict_id: UUID,
        mode: Mode,
        verdict_revision: int,
        attempt_revision: int,
        request_id: UUID,
    ) -> AttemptView:
        with self.owned(user) as db:
            verdict = db.execute(
                """select v.id,v.session_id,v.attempt_id,v.verdict_revision,v.review_state,
                          v.status,v.rating,v.is_english_retry,
                          a.mode,a.revision as attempt_rev
                   from verdicts v
                   join attempts a on a.id=v.attempt_id
                   where v.owner_id=%s and v.id=%s and a.mode=%s for update""",
                (user.id, verdict_id, mode),
            ).fetchone()
            if not verdict:
                raise Problem(404, "Verdict unavailable.")
            replay = self._check_or_insert_op(
                db,
                user,
                request_id,
                operation="accept_verdict",
                target_id=verdict_id,
                session_id=verdict["session_id"],
                mode=mode,
                payload={
                    "mode": mode,
                    "verdict_revision": verdict_revision,
                    "attempt_revision": attempt_revision,
                },
            )
            if replay is not None:
                return AttemptView.model_validate(replay)
            if (
                verdict["verdict_revision"] != verdict_revision
                or verdict["attempt_rev"] != attempt_revision
            ):
                raise Problem(409, "Verdict changed. Reload before accepting.")
            if verdict["review_state"] != "provisional":
                raise Problem(409, "Only a provisional verdict can be accepted.")
            if not verdict["is_english_retry"] and (
                verdict["status"] != "supported" or verdict["rating"] is None
            ):
                raise Problem(
                    409,
                    "Unresolved verdicts stay unrated and cannot enter your profile.",
                )

            db.execute(
                """update verdicts
                   set review_state='accepted', accepted_at=now()
                   where id=%s and owner_id=%s""",
                (verdict_id, user.id),
            )
            updated = db.execute(
                """update attempts
                   set state='accepted', last_error=null, revision=revision+1, updated_at=now()
                   where id=%s and owner_id=%s
                   returning id,session_id,mode,module,attempt_kind,attempt_order,scenario,
                             concept_id,passage_version_id,skill_id,target_dimension,
                             origin_verdict_id,origin_task_id,retry_parent_attempt_id,
                             hints_used,prior_answer_shown,why_question,
                             state,last_error,revision,updated_at""",
                (verdict["attempt_id"], user.id),
            ).fetchone()
            db.execute(
                "update sessions set step='accepted', revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                (verdict["session_id"], user.id),
            )
            # Only technical verdicts rebuild profile_entries & tasks (A6).
            if not verdict["is_english_retry"]:
                self._rebuild_profile(db, user, mode)

            view = self._build_attempt_view(db, user, updated)
            self._complete_op(db, user, request_id, view.model_dump(mode="json"))
            return view

    def claim_object_verdict(
        self,
        user,
        verdict_id: UUID,
        mode: Mode,
        verdict_revision: int,
        attempt_revision: int,
        reason: str,
        alternate_passage_id: UUID | None,
        request_id: UUID,
    ) -> dict:
        with self.owned(user) as db:
            verdict = db.execute(
                """select v.id,v.session_id,v.attempt_id,v.verdict_revision,v.review_state,
                          v.is_english_retry,
                          a.mode,a.concept_id,a.target_dimension,a.revision as attempt_rev
                   from verdicts v
                   join attempts a on a.id=v.attempt_id
                   where v.owner_id=%s and v.id=%s and a.mode=%s for update""",
                (user.id, verdict_id, mode),
            ).fetchone()
            if not verdict:
                raise Problem(404, "Verdict unavailable.")
            if verdict["is_english_retry"]:
                raise Problem(
                    409,
                    "English retry feedback does not carry a technical rating to challenge.",
                )
            session = self._read(db, user, verdict["session_id"], mode, lock=True)
            replay = self._check_or_insert_op(
                db,
                user,
                request_id,
                operation="object_verdict",
                target_id=verdict_id,
                session_id=session["id"],
                mode=mode,
                payload={
                    "mode": mode,
                    "verdict_revision": verdict_revision,
                    "attempt_revision": attempt_revision,
                    "reason": reason,
                    "alternate_passage_id": str(alternate_passage_id)
                    if alternate_passage_id
                    else None,
                },
            )
            if replay is not None:
                return {"replay": AttemptView.model_validate(replay)}
            if (
                verdict["verdict_revision"] != verdict_revision
                or verdict["attempt_rev"] != attempt_revision
            ):
                raise Problem(409, "Verdict changed. Reload before objecting.")
            if verdict["review_state"] not in ("provisional", "accepted", "unresolved"):
                raise Problem(409, "This verdict has already been replaced.")
            if alternate_passage_id is not None:
                alt = db.execute(
                    """select id from passages
                       where owner_id=%s and id=%s and session_id=%s and mode=%s and concept_id=%s""",
                    (
                        user.id,
                        alternate_passage_id,
                        session["id"],
                        mode,
                        verdict["concept_id"],
                    ),
                ).fetchone()
                if not alt:
                    raise Problem(404, "Alternate passage unavailable.")

            db.execute(
                "update verdicts set review_state='challenged' where id=%s and owner_id=%s",
                (verdict_id, user.id),
            )
            self._rebuild_profile(db, user, mode)

            objection_id = uuid4()
            db.execute(
                """insert into objections(id,owner_id,session_id,attempt_id,verdict_id,reason,alternate_passage_id,outcome)
                   values(%s,%s,%s,%s,%s,%s,%s,'pending')""",
                (
                    objection_id,
                    user.id,
                    session["id"],
                    verdict["attempt_id"],
                    verdict_id,
                    reason,
                    alternate_passage_id,
                ),
            )
            db.execute(
                """update attempts
                   set state='assessing', active_request_id=%s, last_error=null,
                       revision=revision+1, updated_at=now()
                   where id=%s and owner_id=%s""",
                (request_id, verdict["attempt_id"], user.id),
            )
            db.execute(
                "update sessions set revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                (session["id"], user.id),
            )

            all_turns = db.execute(
                """select id,turn_order,role,question,expected_reasoning,confirmed_text,answer_revision
                   from turns where owner_id=%s and attempt_id=%s and active=true
                   order by turn_order asc""",
                (user.id, verdict["attempt_id"]),
            ).fetchall()
            passages_list, passages_by_id = self._session_passages_payload(
                db, user, session["id"]
            )
            if alternate_passage_id is not None:
                aid = str(alternate_passage_id)
                passages_list = [p for p in passages_list if p["id"] != aid] + [
                    p for p in passages_list if p["id"] == aid
                ]
            return {
                "replay": None,
                "kind": "judge",
                "attempt_id": verdict["attempt_id"],
                "session_id": session["id"],
                "topic": session["topic"],
                "turn_id": all_turns[-1]["id"],
                "turns": [dict(t) for t in all_turns],
                "passages": passages_list,
                "passages_by_id": passages_by_id,
                "target_dimension": verdict["target_dimension"],
                "answer_revision": all_turns[-1]["answer_revision"],
                "input_revisions": {
                    str(t["turn_order"]): t["answer_revision"] for t in all_turns
                },
                "combined_answer": "\n".join(
                    t["confirmed_text"] for t in all_turns if t["confirmed_text"]
                ),
                "objection_id": objection_id,
                "objection_reason": reason,
            }

    def finalize_turn(
        self,
        user,
        *,
        attempt_id: UUID,
        session_id: UUID,
        request_id: UUID,
        turn_order: int,
        role: str,
        proposal=None,
        scenario: str | None = None,
        error: str | None = None,
    ) -> AttemptView | None:
        with self.owned(user) as db:
            attempt = db.execute(
                """select id,session_id,mode,module,attempt_kind,attempt_order,scenario,
                          concept_id,passage_version_id,skill_id,target_dimension,
                          origin_verdict_id,origin_task_id,retry_parent_attempt_id,
                          hints_used,prior_answer_shown,why_question,
                          state,active_request_id,revision
                   from attempts where owner_id=%s and id=%s for update""",
                (user.id, attempt_id),
            ).fetchone()
            if not attempt or attempt["active_request_id"] != request_id:
                return None
            if proposal is not None:
                next_gen = db.execute(
                    "select coalesce(max(generation),0)+1 as g from turns where owner_id=%s and attempt_id=%s and turn_order=%s",
                    (user.id, attempt_id, turn_order),
                ).fetchone()["g"]
                db.execute(
                    """insert into turns(id,owner_id,session_id,attempt_id,turn_order,role,question,expected_reasoning,allowed_passage_ids,active,generation)
                       values(%s,%s,%s,%s,%s,%s,%s,%s,%s,true,%s)""",
                    (
                        uuid4(),
                        user.id,
                        session_id,
                        attempt_id,
                        turn_order,
                        role,
                        proposal.question,
                        proposal.expected_reasoning,
                        Jsonb([proposal.passage_id]),
                        next_gen,
                    ),
                )
                updated = db.execute(
                    """update attempts
                       set state='awaiting_answer',
                           target_dimension=case
                             when %s = 1 and attempt_kind = 'defense' and origin_task_id is null then %s
                             else target_dimension
                           end,
                           scenario=coalesce(%s, scenario),
                           active_request_id=null, last_error=null,
                           revision=revision+1, updated_at=now()
                       where id=%s and owner_id=%s
                       returning id,session_id,mode,module,attempt_kind,attempt_order,scenario,
                                 concept_id,passage_version_id,skill_id,target_dimension,
                                 origin_verdict_id,origin_task_id,retry_parent_attempt_id,
                                 hints_used,prior_answer_shown,why_question,
                                 state,last_error,revision,updated_at""",
                    (turn_order, proposal.dimension, scenario, attempt_id, user.id),
                ).fetchone()
                db.execute(
                    "update sessions set step='answering', revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                    (session_id, user.id),
                )
            else:
                updated = db.execute(
                    """update attempts
                       set state='question_failed', active_request_id=null, last_error=%s,
                           revision=revision+1, updated_at=now()
                       where id=%s and owner_id=%s
                       returning id,session_id,mode,module,attempt_kind,attempt_order,scenario,
                                 concept_id,passage_version_id,skill_id,target_dimension,
                                 origin_verdict_id,origin_task_id,retry_parent_attempt_id,
                                 hints_used,prior_answer_shown,why_question,
                                 state,last_error,revision,updated_at""",
                    (
                        error or "Could not generate a question. Please retry.",
                        attempt_id,
                        user.id,
                    ),
                ).fetchone()
                db.execute(
                    "update sessions set step='question_failed', revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                    (session_id, user.id),
                )
            view = self._build_attempt_view(db, user, updated)
            self._complete_op(db, user, request_id, view.model_dump(mode="json"))
            return view

    def finalize_english_retry(
        self,
        user,
        *,
        attempt_id: UUID,
        session_id: UUID,
        turn_id: UUID,
        request_id: UUID,
        answer_revision: int,
        retry_text: str,
        passage_version_id: UUID,
        passage_ref: str,
        passage_location: str,
        feedback=None,
        error: str | None = None,
    ) -> AttemptView | None:
        with self.owned(user) as db:
            attempt = db.execute(
                """select id,session_id,mode,module,attempt_kind,attempt_order,scenario,
                          concept_id,passage_version_id,skill_id,target_dimension,
                          origin_verdict_id,origin_task_id,retry_parent_attempt_id,
                          hints_used,prior_answer_shown,why_question,
                          state,active_request_id,revision
                   from attempts where owner_id=%s and id=%s for update""",
                (user.id, attempt_id),
            ).fetchone()
            if not attempt or attempt["active_request_id"] != request_id:
                return None
            if feedback is not None:
                next_ver = db.execute(
                    "select coalesce(max(verdict_revision),0)+1 as v from verdicts where owner_id=%s and attempt_id=%s",
                    (user.id, attempt_id),
                ).fetchone()["v"]
                db.execute(
                    """insert into verdicts(
                         id,owner_id,session_id,attempt_id,turn_id,request_id,
                         answer_revision,verdict_revision,rubric_version,
                         dimension,rating,status,review_state,
                         learner_words,answer_excerpt,
                         passage_version_id,passage_ref,passage_location,passage_excerpt,reason,
                         supported_points,communication_feedback,skill_id,
                         attempt_kind,is_english_retry
                       )
                       values(%s,%s,%s,%s,%s,%s,%s,%s,'m3-en-v1',%s,null,'unresolved','provisional',%s,'',%s,%s,%s,'',%s,%s,%s,%s,'english_retry',true)""",
                    (
                        uuid4(),
                        user.id,
                        session_id,
                        attempt_id,
                        turn_id,
                        request_id,
                        answer_revision,
                        next_ver,
                        attempt["target_dimension"],
                        retry_text,
                        passage_version_id,
                        passage_ref,
                        passage_location,
                        feedback.communication_feedback,
                        Jsonb(feedback.clarity_points),
                        feedback.communication_feedback,
                        attempt["skill_id"],
                    ),
                )
                updated = db.execute(
                    """update attempts
                       set state='provisional_review', active_request_id=null, last_error=null,
                           revision=revision+1, updated_at=now()
                       where id=%s and owner_id=%s
                       returning id,session_id,mode,module,attempt_kind,attempt_order,scenario,
                                 concept_id,passage_version_id,skill_id,target_dimension,
                                 origin_verdict_id,origin_task_id,retry_parent_attempt_id,
                                 hints_used,prior_answer_shown,why_question,
                                 state,last_error,revision,updated_at""",
                    (attempt_id, user.id),
                ).fetchone()
                db.execute(
                    "update sessions set step='review', revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                    (session_id, user.id),
                )
            else:
                updated = db.execute(
                    """update attempts
                       set state='assessment_failed', active_request_id=null, last_error=%s,
                           revision=revision+1, updated_at=now()
                       where id=%s and owner_id=%s
                       returning id,session_id,mode,module,attempt_kind,attempt_order,scenario,
                                 concept_id,passage_version_id,skill_id,target_dimension,
                                 origin_verdict_id,origin_task_id,retry_parent_attempt_id,
                                 hints_used,prior_answer_shown,why_question,
                                 state,last_error,revision,updated_at""",
                    (
                        error or "English retry feedback failed. Retry when ready.",
                        attempt_id,
                        user.id,
                    ),
                ).fetchone()
                db.execute(
                    "update sessions set step='assessment_failed', revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                    (session_id, user.id),
                )
            view = self._build_attempt_view(db, user, updated)
            self._complete_op(db, user, request_id, view.model_dump(mode="json"))
            return view

    def finalize_judge(
        self,
        user,
        *,
        attempt_id: UUID,
        session_id: UUID,
        turn_id: UUID,
        request_id: UUID,
        answer_revision: int,
        input_revisions: dict[str, int],
        combined_answer: str,
        passages_by_id: dict,
        judge=None,
        objection_id: UUID | None = None,
        error: str | None = None,
    ) -> AttemptView | None:
        with self.owned(user) as db:
            attempt = db.execute(
                """select id,session_id,mode,module,attempt_kind,attempt_order,scenario,
                          concept_id,passage_version_id,skill_id,target_dimension,
                          origin_verdict_id,origin_task_id,retry_parent_attempt_id,
                          hints_used,prior_answer_shown,why_question,
                          state,active_request_id,revision
                   from attempts where owner_id=%s and id=%s for update""",
                (user.id, attempt_id),
            ).fetchone()
            if not attempt or attempt["active_request_id"] != request_id:
                return None

            if judge is not None:
                next_ver = db.execute(
                    "select coalesce(max(verdict_revision),0)+1 as v from verdicts where owner_id=%s and attempt_id=%s",
                    (user.id, attempt_id),
                ).fetchone()["v"]
                primary_p = passages_by_id[judge.passage_id]
                dims_json = [
                    {
                        "dimension": d.dimension,
                        "rating": d.rating,
                        "status": d.status,
                        "passage_version_id": d.passage_id,
                        "passage_ref": passages_by_id[d.passage_id]["ref_code"],
                        "passage_location": passages_by_id[d.passage_id]["location"],
                        "passage_excerpt": d.passage_excerpt,
                        "answer_excerpt": d.answer_excerpt,
                        "reason": d.reason,
                        "prism_choice": d.prism_choice,
                        "prism_agrees": d.prism_agrees,
                    }
                    for d in judge.dimensions
                ]
                # Keep the skill selected by the accepted task in both directions.
                kept_skill = (
                    attempt["skill_id"]
                    if attempt["origin_task_id"] is not None
                    and attempt["skill_id"] != "general-concept"
                    else judge.skill_id
                )
                is_unresolved = judge.status == "unresolved"
                review_state = "unresolved" if is_unresolved else "provisional"
                attempt_state = "unresolved" if is_unresolved else "provisional_review"
                session_step = "unresolved" if is_unresolved else "review"
                new_vid = uuid4()
                db.execute(
                    """insert into verdicts(
                         id,owner_id,session_id,attempt_id,turn_id,request_id,
                         answer_revision,verdict_revision,rubric_version,
                         dimension,rating,status,review_state,
                         learner_words,answer_excerpt,
                         passage_version_id,passage_ref,passage_location,passage_excerpt,reason,
                         input_revisions,dimensions,supported_points,missed_step,
                         communication_feedback,prism_status,needs_review,open_question,
                         skill_id,attempt_kind,is_english_retry
                       )
                       values(
                         %s,%s,%s,%s,%s,%s,
                         %s,%s,'m3-v1',
                         %s,%s,%s,%s,
                         %s,%s,
                         %s,%s,%s,%s,%s,
                         %s,%s,%s,%s,
                         %s,%s,%s,%s,
                         %s,%s,false
                       )""",
                    (
                        new_vid,
                        user.id,
                        session_id,
                        attempt_id,
                        turn_id,
                        request_id,
                        answer_revision,
                        next_ver,
                        judge.primary_dimension,
                        judge.rating,
                        judge.status,
                        review_state,
                        combined_answer,
                        judge.answer_excerpt,
                        UUID(judge.passage_id),
                        primary_p["ref_code"],
                        primary_p["location"],
                        judge.passage_excerpt,
                        judge.reason,
                        Jsonb(input_revisions),
                        Jsonb(dims_json),
                        Jsonb(judge.supported_points),
                        judge.missed_step,
                        judge.communication_feedback,
                        judge.prism_status,
                        judge.needs_review,
                        judge.open_question,
                        kept_skill,
                        attempt["attempt_kind"],
                    ),
                )
                if objection_id is not None:
                    db.execute(
                        """update objections
                           set outcome=%s, replacement_verdict_id=%s
                           where id=%s and owner_id=%s""",
                        (
                            "unresolved" if is_unresolved else "reassessed",
                            new_vid,
                            objection_id,
                            user.id,
                        ),
                    )
                updated = db.execute(
                    """update attempts
                       set state=%s, skill_id=%s, active_request_id=null, last_error=null,
                           revision=revision+1, updated_at=now()
                       where id=%s and owner_id=%s
                       returning id,session_id,mode,module,attempt_kind,attempt_order,scenario,
                                 concept_id,passage_version_id,skill_id,target_dimension,
                                 origin_verdict_id,origin_task_id,retry_parent_attempt_id,
                                 hints_used,prior_answer_shown,why_question,
                                 state,last_error,revision,updated_at""",
                    (attempt_state, kept_skill, attempt_id, user.id),
                ).fetchone()
                db.execute(
                    "update sessions set step=%s, revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                    (session_step, session_id, user.id),
                )
            else:
                if objection_id is not None:
                    db.execute(
                        "update objections set outcome='failed' where id=%s and owner_id=%s",
                        (objection_id, user.id),
                    )
                updated = db.execute(
                    """update attempts
                       set state='assessment_failed', active_request_id=null, last_error=%s,
                           revision=revision+1, updated_at=now()
                       where id=%s and owner_id=%s
                       returning id,session_id,mode,module,attempt_kind,attempt_order,scenario,
                                 concept_id,passage_version_id,skill_id,target_dimension,
                                 origin_verdict_id,origin_task_id,retry_parent_attempt_id,
                                 hints_used,prior_answer_shown,why_question,
                                 state,last_error,revision,updated_at""",
                    (
                        error
                        or "Judge assessment failed. Your confirmed answers are saved — retry when ready.",
                        attempt_id,
                        user.id,
                    ),
                ).fetchone()
                db.execute(
                    "update sessions set step='assessment_failed', revision=revision+1, updated_at=now() where id=%s and owner_id=%s",
                    (session_id, user.id),
                )
            view = self._build_attempt_view(db, user, updated)
            self._complete_op(db, user, request_id, view.model_dump(mode="json"))
            return view

    def set_voice_consent(
        self, user, session_id: UUID, data: ConsentInput, request_id: UUID
    ) -> ConsentView:
        with self.owned(user) as db:
            session = self._read(db, user, session_id, data.mode, lock=True)
            replay = self._check_or_insert_op(
                db,
                user,
                request_id,
                operation="set_voice_consent",
                target_id=session_id,
                session_id=session_id,
                mode=data.mode,
                payload=data.model_dump(mode="json"),
            )
            if replay is not None:
                return ConsentView.model_validate(replay)
            if session["revision"] != data.revision:
                raise Problem(409, "Session changed. Refresh and try again.")
            if data.granted:
                row = db.execute(
                    """update sessions
                       set voice_consent_granted=true,
                           voice_consent_at=now(),
                           voice_consent_withdrawn_at=null,
                           voice_consent_version=%s,
                           revision=revision+1,
                           updated_at=now()
                       where id=%s and owner_id=%s
                       returning id,voice_consent_granted,voice_consent_at,
                                 voice_consent_withdrawn_at,voice_consent_version,revision""",
                    (data.notice_version, session_id, user.id),
                ).fetchone()
            else:
                row = db.execute(
                    """update sessions
                       set voice_consent_granted=false,
                           voice_consent_withdrawn_at=now(),
                           voice_consent_version=%s,
                           revision=revision+1,
                           updated_at=now()
                       where id=%s and owner_id=%s
                       returning id,voice_consent_granted,voice_consent_at,
                                 voice_consent_withdrawn_at,voice_consent_version,revision""",
                    (data.notice_version, session_id, user.id),
                ).fetchone()
            result = ConsentView(
                session_id=row["id"],
                voice_consent_granted=bool(row["voice_consent_granted"]),
                voice_consent_at=row["voice_consent_at"],
                voice_consent_withdrawn_at=row["voice_consent_withdrawn_at"],
                voice_consent_version=row["voice_consent_version"],
                session_revision=row["revision"],
            )
            self._complete_op(db, user, request_id, result.model_dump(mode="json"))
            return result

    def authorize_turn_voice(
        self,
        user,
        *,
        turn_id: UUID,
        mode: Mode,
        operation: str,
        request_id: UUID,
        require_consent: bool,
        meta_payload: dict,
    ) -> dict:
        """Validate owner, mode, turn state, and consent; record an audio-free op tombstone."""
        with self.owned(user) as db:
            row = db.execute(
                """select t.id as turn_id, t.role, t.question, t.active,
                          a.id as attempt_id, a.state as attempt_state, a.mode,
                          s.id as session_id, s.voice_consent_granted
                   from turns t
                   join attempts a on a.id = t.attempt_id
                   join sessions s on s.id = t.session_id
                   where t.owner_id=%s and t.id=%s and a.mode=%s""",
                (user.id, turn_id, mode),
            ).fetchone()
            if not row or not row["active"]:
                raise Problem(404, "Turn unavailable.")
            if require_consent:
                if row["attempt_state"] != "awaiting_answer":
                    raise Problem(
                        409, "This turn is no longer accepting draft recordings."
                    )
                if not row["voice_consent_granted"]:
                    raise Problem(
                        403,
                        "Grant recording consent before sending audio. You can still type your answer.",
                    )
            else:
                if row["attempt_state"] in ("generating", "question_failed"):
                    raise Problem(409, "Question audio is not ready yet.")
            # Record idempotency key without storing audio or transcript bytes.
            replay = self._check_or_insert_op(
                db,
                user,
                request_id,
                operation=operation,
                target_id=turn_id,
                session_id=row["session_id"],
                mode=mode,
                payload=meta_payload,
            )
            if replay is not None:
                raise Problem(
                    409,
                    "This voice request was already processed. Tap again for a fresh request.",
                )
            return {
                "turn_id": row["turn_id"],
                "session_id": row["session_id"],
                "role": row["role"],
                "question": row["question"],
            }

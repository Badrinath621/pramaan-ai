# Pramaan AI Architecture

Pramaan AI connects two practice modules — **MindCourt** and **InterviewMitra** — through a single evidence-backed learning history. Every interview question traces directly back to the student's earlier confirmed answer, the verified study passage, and the specific reasoning step they missed.

See [PROJECT.md](./PROJECT.md) for the problem statement and learner walkthrough, [README.md](./README.md) for the quick start, and [SETUP.md](./SETUP.md) for account configuration and automated checks.

---

## System architecture

```mermaid
flowchart LR
    User(["Student (Browser)"])

    subgraph Web["Frontend · React 19 + TypeScript + Vite"]
        Landing["Landing & Google OAuth"]
        History["My History & ProfilePanel"]
        Practice["Practice (MindCourt / InterviewMitra)"]
        Voice["VoiceControls (MediaRecorder / Audio)"]
        Client["Typed API Client (OpenAPI schema)"]
    end

    subgraph Auth["Supabase Auth"]
        Google["Google OAuth (PKCE)"]
        JWKS["ES256 / RS256 JWKS"]
    end

    subgraph API["Backend · FastAPI (Python 3.13)"]
        Routes["REST API (/api/v1)"]
        Verifier["JWT & Session Verifier"]
        Domain["Domain Layer (practice & progression rules)"]
        Store["Store (owner-scoped SQL + RLS)"]
        Adapters["Provider Adapters (live / simulated)"]
    end

    subgraph DB["Supabase PostgreSQL"]
        Control["pramaan_control (identity_state, budget, reservations)"]
        DevSchema["pramaan_dev (13 RLS-protected tables)"]
        ProdSchema["pramaan_prod (13 RLS-protected tables)"]
    end

    subgraph Sarvam["Sarvam AI (Live Mode Only)"]
        S105B["sarvam-105b · Chat Completions"]
        Prism["sarvam-prism · Decisions API"]
        Bulbul["bulbul:v4-flash · Text-to-Speech"]
        Saaras["saaras:v4 · Speech-to-Text"]
        DocAI["Document AI · PDF / Image Parse"]
    end

    User --> Web
    Landing <--> Google
    Web --> Client
    Client -->|Bearer JWT + Idempotency-Key| Routes
    Routes --> Verifier
    Verifier -.->|Verify signature, iss, aud| JWKS
    Routes --> Domain
    Routes --> Store
    Routes --> Adapters
    Store --> Control
    Store --> DevSchema
    Store --> ProdSchema
    Adapters -->|Structured JSON + schema| S105B
    Adapters -->|Independent rubric check| Prism
    Adapters -->|Role-specific WAV audio| Bulbul
    Adapters -->|Code-mixed <=30s clips| Saaras
    Adapters -->|In-memory PDF/image jobs| DocAI
```

**Ownership boundaries:**
- The **browser** owns temporary text drafts, microphone state, audio playback, consent prompts, and UI navigation. It never holds the Sarvam API key, database password, or Google client secret.
- **FastAPI** owns authentication enforcement, turn ordering, citation verification, rubric/progression rules, task routing, idempotency, and all Sarvam calls. Courtroom characters (Prosecutor, Expert Witness, Judge) and the Interviewer are controlled prompt roles inside the server — they cannot call tools or write to the database directly.
- **PostgreSQL** enforces schema separation (`pramaan_dev` vs `pramaan_prod`), restricted app roles (`pramaan_dev_app`, `pramaan_prod_app`), row-level security (`pramaan.owner`), and transactional credit reservations (`pramaan_control`).

---

## Technology stack

| Layer | Technologies & key versions |
| --- | --- |
| Frontend | React `19.2`, TypeScript `5.9`, Vite `7.3`, `@supabase/supabase-js` `2.121`, `lucide-react`, `@fontsource-variable/dm-sans`, `@fontsource-variable/newsreader` |
| API & contracts | Python `3.13`, FastAPI `0.168`, Uvicorn `0.58`, Pydantic `2.14`, OpenAPI → `openapi-typescript` `7.10` (`web/src/api/schema.ts`) |
| Auth & database | Supabase Auth (Google OAuth only, PKCE, `ES256`/`RS256`), `PyJWT[crypto]` `2.15`, PostgreSQL via `psycopg[binary]` `3.3` |
| Media & documents | `Pillow` `13.0` (image validation and 1-page PDF wrapping), `httpx` `0.29`, Web `MediaRecorder` / `HTMLAudioElement` |
| AI services (live mode) | Sarvam `sarvam-105b`, `sarvam-prism`, `bulbul:v4-flash`, `saaras:v4`, Document AI (`/doc-ai/v1/job/parse`) |
| Tooling & tests | `pytest` `9.2`, `ruff` `0.17`, Playwright `1.58` (Chrome), Prettier `3.10`, embedded PostgreSQL `17.12` (local isolated DB tests) |

---

## Component responsibilities

| Path | Responsibility |
| --- | --- |
| `pramaan.py` | Local launcher: dependency installation (`setup`), config/DB diagnostics (`check`), combined dev server startup (`start`), and `.local/supabase.sql` generation |
| `web/src/main.tsx` | Supabase Auth bootstrap, session recovery, cross-tab sign-out lock, and account-keyed remounting (`<History key={id} />`) |
| `web/src/Landing.tsx` | Public landing page, Google sign-in trigger, and product overview dialog |
| `web/src/History.tsx` | Mode switcher (`Simulated` / `Live`), URL-persisted session resume (`?mode=...&session=...`), session creation, full-scope deletion dialog, and optional operator checks |
| `web/src/Practice.tsx` | End-to-end session flow: paste/PDF/image intake, sequential extraction polling, passage verification, multi-attempt switcher, MindCourt / InterviewMitra turns, provisional verdict review, correction, objection, English retry, and interrupted-request recovery |
| `web/src/VoiceControls.tsx` | Explicit recording consent/withdrawal, Bulbul Play/Replay/Stop (`QuestionPlayer`), and Saaras `<= 30s` clip recorder (`AnswerRecorder`) with mutually exclusive audio/mic control and typing fallback |
| `web/src/Profile.tsx` | Recommended next exercise card with provenance, skill/dimension mastery rows, Compare dialog, separated English retry feedback, and open unresolved questions |
| `web/src/api/` | Generated OpenAPI types (`schema.ts`) and bearer-authenticated client with one-shot token refresh (`client.ts`) |
| `api/app/main.py` | FastAPI app factory (`v0.6.0`), `Cache-Control: no-store` middleware, auth dependency, error handlers, and all 26 `/api/v1` endpoints |
| `api/app/auth.py` | Asymmetric JWKS signature verification (`ES256`/`RS256`), `iss`/`aud`/`exp` checks, non-anonymous + Google-provider enforcement |
| `api/app/config.py` | Environment loader (`PRAMAAN_ENV_FILE` or `api/.env`), strict HTTPS Supabase origin and `sb_publishable_` validation, server-only credit bounds |
| `api/app/domain/contracts.py` | Shared Pydantic request/response contracts (exported to `web/openapi.json` via `api/export_schema.py`) |
| `api/app/domain/practice.py` | Exact-excerpt verification, citation/passage validation, 3-dimension Judge rubric validation, untrusted-input/injection guards, and `open_question` unresolved override |
| `api/app/domain/progression.py` | Stemmed paraphrase detection, evidence-based mastery transitions (`Needs practice` → `Improving` → `Demonstrated`), and deterministic 4-step next-exercise ranking |
| `api/app/providers/practice.py` | Live `sarvam-105b` and optional `sarvam-prism` calls (`reasoning_effort="none"`, `4096`/`6000` ceilings, `60s` timeout) plus deterministic simulated mode |
| `api/app/providers/voice.py` | Transient in-memory validation (`<= 30s`, `<= 5 MB`, silent-WAV detection), distinct `bulbul:v4-flash` role speakers, `saaras:v4` `codemix` STT, and simulated doubles |
| `api/app/providers/document.py` | Transient PDF/image validation (`<= 8 MB`, `<= 5` pages), Pillow 1-page PDF wrap for PNG/JPEG, Document AI submit/poll/parse, and simulated fixtures |
| `api/app/providers/sarvam.py` | Positive decimal credit-bound parser (`units`) and optional fixed-fixture operator readiness probes (`SARVAM_PROBES_ENABLED`) |
| `api/app/storage/db.py` | Connection role check, `pramaan_control.identity_state` gate, RLS owner scoping, idempotency replay/conflict tracking, profile reconstruction, and deletion cleanup |
| `api/migrations/` | Six ordered, idempotent PostgreSQL migrations (`001_foundation.sql` through `006_document_uploads.sql`) |
| `api/check_config.py` | Secret-free local settings and restricted-role schema check |
| `fixtures/evaluation.json` | Synthetic study passages and evaluation test cases (zero personal data) |

---

## End-to-end data flow

```mermaid
sequenceDiagram
    autonumber
    actor Learner
    participant Web as React Client
    participant API as FastAPI
    participant DB as PostgreSQL
    participant AI as Sarvam AI (Live)

    Learner->>Web: Sign in with Google (Supabase PKCE)
    Learner->>Web: Paste notes or upload PDF / PNG / JPEG
    Web->>API: POST /sessions/{id}/sources(/upload)
    API->>DB: Reserve credit (live) & create source (pending/ready)
    opt Upload (PDF or Image)
        API->>AI: POST /doc-ai/v1/job/parse
        loop Sequential poll (2.5s) until terminal
            Web->>API: POST /sources/{id}/poll
            API->>AI: GET /doc-ai/v1/job/{id}/status & /results
            API->>DB: Store doc/img-pN-bM blocks (clear job ID)
        end
    end
    Learner->>Web: Verify exact passage & topic
    Web->>API: POST /sources/{id}/verify
    API->>DB: Freeze passage version + concept_id

    Learner->>Web: Start MindCourt (Turn 1)
    Web->>API: POST /sessions/{id}/attempts
    API->>AI: Generate Prosecutor question + private expected_reasoning
    API->>DB: Save turn (public question only sent to browser)
    opt Voice enabled (consent granted)
        Web->>API: POST /turns/{id}/speech (Bulbul WAV)
        Web->>API: POST /turns/{id}/transcribe (Saaras <=30s draft)
    end
    Learner->>Web: Edit if needed & Confirm answer (Turn 1 -> Turn 2)
    Web->>API: POST /turns/{id}/confirm
    API->>AI: Turn 2 follow-up (temp 0.7), then Judge (105B) + Prism cross-check
    API->>API: Validate exact quotes, rubric invariants, injection guards
    API->>DB: Save provisional verdict (profile unchanged)

    alt Correct or Object
        Web->>API: POST /turns/{id}/correct or /verdicts/{id}/object
        API->>DB: Supersede old verdict and rebuild profile, unresolved stays unrated
    else Explicit Acceptance
        Learner->>Web: Accept verdict
        Web->>API: POST /verdicts/{id}/accept
        API->>DB: Record acceptance, recompute mastery & queue 1 top task
    end

    Learner->>Web: Launch InterviewMitra ("Why this question?") / English retry / Independent check
    Web->>API: POST /sessions/{id}/attempts (linked task or retry parent)
    Note over API,DB: English retry updates communication feedback only.<br/>Demonstrated requires an unassisted fresh 2/2.
```

---

## Database structure

Migrations `001`–`006` create three schemas:
- **`pramaan_control`** — shared across environments, inaccessible to direct table reads from app roles (`SECURITY DEFINER` functions only).
- **`pramaan_dev`** and **`pramaan_prod`** — identical 13-table layouts protected by PostgreSQL Row-Level Security (`owner_id = nullif(current_setting('pramaan.owner', true), '')::uuid`) and separate roles (`pramaan_dev_app`, `pramaan_prod_app`). `pramaan_prod_app` stays locked until deployment.

```mermaid
erDiagram
    sessions ||--o{ sources : contains
    sessions ||--o{ passages : freezes
    sessions ||--o{ attempts : runs
    sessions ||--o{ operations : tracks
    concepts ||--o{ passages : groups
    concepts ||--o{ attempts : targets
    sources ||--o{ passages : yields
    attempts ||--o{ turns : includes
    attempts ||--o{ verdicts : produces
    attempts ||--o{ practice_tasks : spawns
    verdicts ||--o{ objections : receives
    verdicts ||--o{ profile_entries : records
    verdicts ||--o{ practice_tasks : originates
```

| Schema | Table | Purpose & key fields |
| --- | --- | --- |
| `pramaan_control` | `budget` | Singleton shared credit ledger (`initial`, `development`, `demo`, `phase`: `development` / `rehearsal` / `hosted` / `paused`). Stored in millionths of a credit (`bigint`). |
| `pramaan_control` | `reservations` | Per-request spending records (`request_id`, `owner_id`, `service`, `phase`, `units`, `outcome`, `elapsed_ms`, numeric `usage`). Never deleted with student data. |
| `pramaan_dev` / `prod` | `sessions` | Owner-scoped practice session (`id`, `owner_id`, `mode`, `title`, `topic`, `concept_id`, `target_role`, `step`, `revision`, `voice_consent_*`, `updated_at`). |
| `pramaan_dev` / `prod` | `creations` / `deletions` | Minimal owner + request ID tombstones preventing deleted sessions from being recreated on replay. |
| `pramaan_dev` / `prod` | `concepts` | Per-owner, per-mode topic grouping (`unique (owner_id, mode, lower(btrim(name)))`). Orphaned concepts are removed on session deletion. |
| `pramaan_dev` / `prod` | `sources` | Study intake (`source_type`: `paste`/`pdf`/`image`, `state`: `ready`/`pending`/`partial`/`failed`/`verified`, `raw_text`, private `provider_job_id`, `extracted_blocks`, `page_count`, `partial`, `last_error`). |
| `pramaan_dev` / `prod` | `passages` | Frozen verified passage versions (`ref_code`: `paste-vN-b1`, `doc-pN-bM`, `img-pN-bM`, `source_label`, `location`, `version`, `text`). |
| `pramaan_dev` / `prod` | `attempts` | Defense, interview, independent check, or English retry (`attempt_kind`, `attempt_order`, `module`, `scenario`, `skill_id`, `target_dimension`, `origin_verdict_id`, `origin_task_id`, `retry_parent_attempt_id`, `hints_used`, `prior_answer_shown`, `why_question`, `state`, `revision`). |
| `pramaan_dev` / `prod` | `turns` | Ordered turns per attempt (`turn_order`, `role`, `question`, server-only `expected_reasoning`, `allowed_passage_ids`, `confirmed_text`, `answer_revision`, `active`, `generation`). |
| `pramaan_dev` / `prod` | `verdicts` | Versioned assessments (`verdict_revision`, `rubric_version`, `dimension`, `rating` `0/1/2` or `null`, `status`, `review_state`, `learner_words`, verbatim excerpts, `dimensions`, `supported_points`, `missed_step`, `communication_feedback`, `prism_status`, `needs_review`, `open_question`, `is_english_retry`, `status_after`, `evidence_note`, `accepted_at`). |
| `pramaan_dev` / `prod` | `objections` | Challenges linked to a verdict (`reason`, optional `alternate_passage_id`, `outcome`, `replacement_verdict_id`). |
| `pramaan_dev` / `prod` | `practice_tasks` | Active and completed exercises (`purpose`: `gap`/`independent_check`, `destination_module`, `skill_id`, `dimension`, `state`, provenance excerpts). Unique active index on `(owner_id, mode, concept_id, skill_id, dimension, purpose)`. |
| `pramaan_dev` / `prod` | `profile_entries` | Rebuilt strictly from current accepted, supported, non-English-retry verdicts (`attempt_order`, `rating`, `status_before`, `status`, `evidence_reason`, `communication_feedback`, `hints_used`, `prior_answer_shown`). |
| `pramaan_dev` / `prod` | `operations` | Owner-scoped idempotency log (`input_hash`, `state`, `response`). `response` is cleared to `null` on deletion; raw audio and documents are never stored. |

---

## API surface (`/api/v1`)

Every private route validates the bearer JWT (`ES256`/`RS256`, Google provider, non-anonymous) and checks `pramaan_control.identity_state(user_id, session_id)` before reading data, replaying results, or reserving credits. Mutating writes (except `/sources/{id}/poll`) require a UUID `Idempotency-Key` header.

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Process health (`{"status":"ok"}`) |
| `GET` | `/config` | Public Supabase URL and publishable key only |
| `GET` | `/access` | Authenticated readiness flags (`live`, `operator`, `live_practice`, `prism_ready`, `voice_tts_ready`, `voice_stt_ready`, `document_ready`) |
| `GET` | `/profile`, `/profile/concepts/{concept_id}` | Progress summary, target transitions, English retries, open questions, and recommended next exercise |
| `GET` / `POST` | `/sessions` | List drafts/sessions for `mode` or create a new draft |
| `GET` / `DELETE` | `/sessions/{session_id}` | Read session metadata or delete session (cascades content, clears `operations.response`, rebuilds profile) |
| `GET` | `/sessions/{session_id}/workspace` | Full owner-scoped workspace snapshot (`session`, `source`, `passages`, `attempts`, `tasks`, `profile_entries`, `allowed_actions`) |
| `POST` | `/sessions/{session_id}/sources` | Save pasted notes (also used for paste recovery after a failed/partial upload) |
| `POST` | `/sessions/{session_id}/sources/upload` | Validate & submit PDF or PNG/JPEG upload to Document AI |
| `POST` | `/sources/{source_id}/poll` | Idempotent sequential poll for extraction completion (never exposes `provider_job_id`; discards late results after delete) |
| `GET` | `/sources/{source_id}` | Fetch source state and extracted page/block list |
| `POST` | `/sources/{source_id}/verify` | Freeze verified passage (`doc-pN-bM` / `img-pN-bM` only if text matches that exact block; otherwise `paste-vN-b1`) |
| `POST` | `/sessions/{session_id}/passages` | Add an alternate verified passage on the same concept (for objections) |
| `POST` | `/sessions/{session_id}/attempts` | Start a MindCourt defense, InterviewMitra transfer, blind independent check, or English retry |
| `POST` | `/sessions/{session_id}/consent` | Grant or withdraw session-scoped voice recording consent |
| `POST` | `/turns/{turn_id}/speech` | Synthesize role-specific question WAV via `bulbul:v4-flash` (or distinct synthetic tone offline) |
| `POST` | `/turns/{turn_id}/transcribe` | Transcribe `<= 30s` audio clip in memory via `saaras:v4` (`codemix`); requires active consent (`403` otherwise) |
| `POST` | `/turns/{turn_id}/confirm` | Confirm reviewed answer (advances Turn 1 → Turn 2 or triggers provisional verdict / English retry feedback) |
| `POST` | `/turns/{turn_id}/correct` | Replace confirmed answer, invalidate superseded verdict/tasks, and regenerate dependent follow-up or verdict |
| `POST` | `/attempts/{attempt_id}/retry` | Retry a failed or stale interrupted (`> 30s`) generation/assessment from saved confirmed inputs |
| `POST` | `/verdicts/{verdict_id}/accept` | Explicitly accept the displayed verdict revision and atomically recompute profile & tasks |
| `POST` | `/verdicts/{verdict_id}/object` | Challenge verdict with reason + optional alternate passage; unsettled objections remain `unresolved` / unrated |
| `POST` | `/probes/{service}` | Operator-only fixed synthetic readiness probe (`SARVAM_PROBES_ENABLED=true` required) |

**Standard error responses:** `401` (missing/invalid/revoked session), `403` (non-Google account or missing recording consent), `404` (deleted or other owner's record), `409` (stale revision or conflicting request ID), `413` (oversized audio/file), `422` (validation/audio/file/citation error), `429` (budget exhausted/paused), `502`/`503`/`504` (provider or auth verifier unavailable).

---

## Sarvam AI integrations

Live and simulated adapters share identical contracts and validators. Simulated mode never calls Sarvam or reserves credits. Live mode never silently falls back to simulated output on failure.

| Service | Endpoint & model | Configuration & safeguards |
| --- | --- | --- |
| Chat Completions | `POST /v2/chat/completions` · `sarvam-105b` | `reasoning_effort: "none"`, `4096` token ceiling (`6000` for Judge), `60s` timeout, `temperature: 0.7` on Turn 2 follow-ups, strict JSON schema, verbatim excerpt validation, prompt-injection guard, `finish_reason == "length"` guard |
| Decisions API | `POST /v2/systemone` · `sarvam-prism` | Optional cross-check (`15s` timeout); discrete choices `0`/`1`/`2`/`unrated`; disagreements or failures flag `needs_review` without erasing the 105B assessment |
| Text-to-Speech | `POST /text-to-speech` · `bulbul:v4-flash` | Distinct personas: `prosecutor` (`shubh_enhi_ads`), `expert_witness` (`simran_en_customer`), `interviewer` (`shubh_en_narration`); WAV validation (`<= 4 MB`, `<= 60s`); question text stays readable on failure |
| Speech-to-Text | `POST /speech-to-text` · `saaras:v4` | `mode="codemix"` (`en-IN` / `te-IN`); `<= 30s`, `<= 5 MB`, MIME allowlist, silent-WAV rejection; raw audio dropped immediately in `finally` |
| Document AI | `POST /doc-ai/v1/job/parse` + `/status` + `/results` | `<= 8 MB`, PDF magic-byte check & `<= 5` pages, PNG/JPEG Pillow wrap into 1-page PDF; partial/empty flags; instant paste recovery |

**Credit ledger (`pramaan_control`):** Before any live Sarvam call, FastAPI calls `pramaan_control.reserve` in a transaction using the configured upper bound (`PRACTICE_MAX_*` in millionths of a credit). Half of `initial` is allocated to `development` and half to `rehearsal`/`hosted`. Uncertain/timed-out charges stay reserved until reconciled manually against the [Indus](https://indus.sarvam.ai/) dashboard.

---

## Learning rules & routing

- **Evidence & rating:** Technical ratings require exact verbatim passage and answer excerpts linked to the expected reasoning. `0` = contradicted/missing reasoning, `1` = partial, `2` = supported, `null` = unresolved/insufficient evidence. Communication feedback is separate; accent, grammar, and language choice never affect technical scores.
- **Student review:** Confirming an answer records what the learner said. Only explicit **Accept verdict** writes to `profile_entries` or queues `practice_tasks`. Reloading preserves provisional review without changing progress. Corrections and objections supersede affected verdicts and recompute surviving history in original `attempt_order`.
- **Mastery progression** (per `(concept_id, skill_id, dimension)` in distinct non-paraphrase scenarios):
  - First accepted `0` or `1` → **Needs practice**.
  - First accepted `2` → status unset (*Independent check pending*).
  - Higher accepted rating in a fresh scenario from *Needs practice* (including `0 → 2`) → **Improving** (*Independent check pending*).
  - Independent fresh `2` (`hints_used=false`, `prior_answer_shown=false`) when *Improving* or awaiting confirmation → **Demonstrated**.
  - Later decline → reopens **Needs practice**. English retries never alter technical status. Withdrawing a supporting verdict recomputes the prior supported status.
- **Next-exercise ranker:** Ranks latest accepted targets with `rating < 2` by `(rating asc, attempt_order desc, skill_id, dimension)`. MindCourt gaps route to InterviewMitra; interview gaps return to MindCourt. When no gaps remain, the oldest pending independent check is recommended. Only one recommended action is highlighted at a time.

---

## Privacy, security & deletion

- **Credentials:** Only `SUPABASE_URL` and `SUPABASE_PUBLISHABLE_KEY` (`sb_publishable_...`) reach the browser via `GET /api/v1/config`. Database credentials, Google client secret, and `SARVAM_API_KEY` remain server-side. Responses set `Cache-Control: no-store`. Server runs with `--no-access-log`; logs never include tokens, transcripts, or raw payloads.
- **Transient media:** Raw microphone recordings and uploaded PDF/image bytes exist only in memory during the request and are dropped immediately afterward. Browser Blob URLs and `MediaStream` tracks are cleaned up on unmount, turn change, cancel, and sign-out.
- **Deletion scope:** `DELETE /api/v1/sessions/{id}` removes the session, sources (including private `provider_job_id` and extracted blocks), passages, attempts, turns, verdicts, objections, tasks, profile entries, and cached `operations.response`; orphaned concepts are deleted and surviving history is recomputed. Late provider responses cannot restore deleted rows. The Google account and `pramaan_control.reservations` remain intact. [Sarvam Document AI](https://docs.sarvam.ai/doc-ai/parse/response-format) separately retains parsed provider jobs for 8 days.

-- M1: Typed practice (pasted sources, verified passages, single-turn defense, provisional verdict).
-- Apply as the project database administrator after 001_foundation.sql.
do $m1$
declare
  area text;
  app_role text;
  tbl text;
begin
  foreach area in array array['pramaan_dev','pramaan_prod'] loop
    app_role := area || '_app';

    execute format(
      'alter table %I.sessions add column if not exists topic text',
      area
    );
    execute format(
      'alter table %I.sessions add column if not exists concept_id uuid',
      area
    );
    execute format(
      $ddl$
        alter table %I.sessions
        add column if not exists step text not null default 'draft'
          check (step in ('draft','verified','question_failed','answering','assessment_failed','review'))
      $ddl$,
      area
    );
    execute format('grant update on %I.sessions to %I', area, app_role);

    execute format($ddl$
      create table if not exists %I.concepts (
        id uuid primary key,
        owner_id uuid not null references auth.users(id) on delete cascade,
        mode text not null check (mode in ('live','simulated')),
        name text not null check (char_length(btrim(name)) between 1 and 120),
        created_at timestamptz not null default now()
      )
    $ddl$, area);
    execute format(
      'create unique index if not exists concept_owner_mode_name on %I.concepts(owner_id, mode, lower(btrim(name)))',
      area
    );

    execute format($ddl$
      create table if not exists %I.sources (
        id uuid primary key,
        owner_id uuid not null references auth.users(id) on delete cascade,
        session_id uuid not null references %I.sessions(id) on delete cascade,
        mode text not null check (mode in ('live','simulated')),
        source_type text not null check (source_type in ('paste')),
        label text not null check (char_length(btrim(label)) between 1 and 120),
        raw_text text not null check (char_length(btrim(raw_text)) between 1 and 8000),
        state text not null check (state in ('ready','verified')),
        created_at timestamptz not null default now()
      )
    $ddl$, area, area);
    execute format(
      'create index if not exists sources_by_session on %I.sources(owner_id, session_id, created_at desc)',
      area
    );

    execute format($ddl$
      create table if not exists %I.passages (
        id uuid primary key,
        owner_id uuid not null references auth.users(id) on delete cascade,
        session_id uuid not null references %I.sessions(id) on delete cascade,
        source_id uuid not null references %I.sources(id) on delete cascade,
        concept_id uuid not null references %I.concepts(id) on delete cascade,
        mode text not null check (mode in ('live','simulated')),
        ref_code text not null check (char_length(btrim(ref_code)) between 1 and 64),
        source_label text not null check (char_length(btrim(source_label)) between 1 and 120),
        location text not null check (char_length(btrim(location)) between 1 and 120),
        version integer not null check (version >= 1),
        text text not null check (char_length(btrim(text)) between 1 and 8000),
        created_at timestamptz not null default now()
      )
    $ddl$, area, area, area, area);
    execute format(
      'create index if not exists passages_by_session on %I.passages(owner_id, session_id, version desc)',
      area
    );

    execute format($ddl$
      create table if not exists %I.attempts (
        id uuid primary key,
        owner_id uuid not null references auth.users(id) on delete cascade,
        session_id uuid not null references %I.sessions(id) on delete cascade,
        mode text not null check (mode in ('live','simulated')),
        module text not null default 'mindcourt' check (module in ('mindcourt','interview')),
        concept_id uuid not null references %I.concepts(id) on delete cascade,
        passage_version_id uuid not null references %I.passages(id) on delete cascade,
        state text not null check (
          state in (
            'generating',
            'question_failed',
            'awaiting_answer',
            'assessing',
            'assessment_failed',
            'provisional_review'
          )
        ),
        active_request_id uuid,
        last_error text,
        revision integer not null default 1 check (revision >= 1),
        created_at timestamptz not null default now(),
        updated_at timestamptz not null default now()
      )
    $ddl$, area, area, area, area);
    execute format(
      'create index if not exists attempts_by_session on %I.attempts(owner_id, session_id, created_at desc)',
      area
    );

    execute format($ddl$
      create table if not exists %I.turns (
        id uuid primary key,
        owner_id uuid not null references auth.users(id) on delete cascade,
        session_id uuid not null references %I.sessions(id) on delete cascade,
        attempt_id uuid not null references %I.attempts(id) on delete cascade,
        turn_order integer not null default 1 check (turn_order >= 1),
        role text not null default 'prosecutor'
          check (role in ('prosecutor','expert_witness','judge','interviewer')),
        question text not null,
        expected_reasoning text not null,
        allowed_passage_ids jsonb not null,
        confirmed_text text,
        answer_revision integer not null default 0 check (answer_revision >= 0),
        confirmed_at timestamptz,
        created_at timestamptz not null default now()
      )
    $ddl$, area, area, area);
    execute format(
      'create unique index if not exists turns_attempt_order on %I.turns(attempt_id, turn_order)',
      area
    );

    execute format($ddl$
      create table if not exists %I.verdicts (
        id uuid primary key,
        owner_id uuid not null references auth.users(id) on delete cascade,
        session_id uuid not null references %I.sessions(id) on delete cascade,
        attempt_id uuid not null references %I.attempts(id) on delete cascade,
        turn_id uuid not null references %I.turns(id) on delete cascade,
        request_id uuid not null,
        answer_revision integer not null check (answer_revision >= 1),
        verdict_revision integer not null default 1 check (verdict_revision >= 1),
        rubric_version text not null default 'm1-v1',
        dimension text not null check (dimension in ('understanding','reasoning','application')),
        rating smallint check (rating in (0,1,2)),
        status text not null check (status in ('supported','unresolved')),
        review_state text not null default 'provisional' check (review_state in ('provisional')),
        learner_words text not null,
        answer_excerpt text not null,
        passage_version_id uuid not null references %I.passages(id) on delete cascade,
        passage_ref text not null,
        passage_location text not null,
        passage_excerpt text not null,
        reason text not null,
        created_at timestamptz not null default now(),
        unique (attempt_id, request_id),
        check (
          (status = 'unresolved' and rating is null)
          or (status = 'supported' and rating in (0,1,2))
        )
      )
    $ddl$, area, area, area, area, area);
    execute format(
      'create index if not exists verdicts_by_attempt on %I.verdicts(owner_id, attempt_id, verdict_revision desc)',
      area
    );

    -- Retain only owner/request metadata after session deletion (response is cleared on delete).
    execute format($ddl$
      create table if not exists %I.operations (
        owner_id uuid not null references auth.users(id) on delete cascade,
        request_id uuid not null,
        session_id uuid,
        operation text not null,
        target_id uuid not null,
        mode text not null check (mode in ('live','simulated')),
        input_hash text not null,
        state text not null check (state in ('pending','completed')),
        response jsonb,
        created_at timestamptz not null default now(),
        primary key (owner_id, request_id)
      )
    $ddl$, area);
    execute format(
      'create index if not exists operations_by_session on %I.operations(owner_id, session_id)',
      area
    );

    foreach tbl in array array['concepts','sources','passages','attempts','turns','verdicts','operations'] loop
      execute format('alter table %I.%I enable row level security', area, tbl);
      execute format('drop policy if exists own_rows on %I.%I', area, tbl);
      execute format($ddl$
        create policy own_rows on %I.%I to %I using
          (owner_id = nullif(current_setting('pramaan.owner', true), '')::uuid)
        with check (owner_id = nullif(current_setting('pramaan.owner', true), '')::uuid)
      $ddl$, area, tbl, app_role);
    end loop;

    execute format('grant select, insert, delete on %I.concepts to %I', area, app_role);
    execute format('grant select, insert, update, delete on %I.sources to %I', area, app_role);
    execute format('grant select, insert, delete on %I.passages to %I', area, app_role);
    execute format('grant select, insert, update, delete on %I.attempts to %I', area, app_role);
    execute format('grant select, insert, update, delete on %I.turns to %I', area, app_role);
    execute format('grant select, insert, delete on %I.verdicts to %I', area, app_role);
    execute format('grant select, insert, update on %I.operations to %I', area, app_role);
  end loop;
end $m1$;

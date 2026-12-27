-- M2: MindCourt (2-turn defense, Judge 3-dimension verdict, Prism cross-check,
-- corrections, objections, accepted-only profile entries and eligible practice tasks).
-- Apply as the project database administrator after 002_typed_practice.sql.
do $m2$
declare
  area text;
  app_role text;
  tbl text;
  cname text;
begin
  foreach area in array array['pramaan_dev','pramaan_prod'] loop
    app_role := area || '_app';

    -- Expand sessions.step check constraint idempotently.
    for cname in
      select con.conname
      from pg_constraint con
      join pg_class rel on rel.oid = con.conrelid
      join pg_namespace nsp on nsp.oid = rel.relnamespace
      where nsp.nspname = area and rel.relname = 'sessions' and con.contype = 'c'
        and pg_get_constraintdef(con.oid) ilike '%step%'
    loop
      execute format('alter table %I.sessions drop constraint %I', area, cname);
    end loop;
    execute format(
      $ddl$
        alter table %I.sessions
        add constraint sessions_step_check check (
          step in (
            'draft','verified','question_failed','answering',
            'assessment_failed','review','accepted','unresolved'
          )
        )
      $ddl$,
      area
    );

    -- Expand attempts.state and add skill/dimension metadata.
    for cname in
      select con.conname
      from pg_constraint con
      join pg_class rel on rel.oid = con.conrelid
      join pg_namespace nsp on nsp.oid = rel.relnamespace
      where nsp.nspname = area and rel.relname = 'attempts' and con.contype = 'c'
        and pg_get_constraintdef(con.oid) ilike '%state%'
    loop
      execute format('alter table %I.attempts drop constraint %I', area, cname);
    end loop;
    execute format(
      $ddl$
        alter table %I.attempts
        add constraint attempts_state_check check (
          state in (
            'generating','question_failed','awaiting_answer','assessing',
            'assessment_failed','provisional_review','accepted','unresolved'
          )
        )
      $ddl$,
      area
    );
    execute format(
      $ddl$
        alter table %I.attempts
        add column if not exists skill_id text not null default 'general-concept'
      $ddl$,
      area
    );
    execute format(
      $ddl$
        alter table %I.attempts
        add column if not exists target_dimension text not null default 'application'
          check (target_dimension in ('understanding','reasoning','application'))
      $ddl$,
      area
    );

    -- Allow replacing Turn 2 while keeping history when Turn 1 is corrected.
    execute format('alter table %I.turns add column if not exists active boolean not null default true', area);
    execute format('alter table %I.turns add column if not exists generation integer not null default 1 check (generation >= 1)', area);
    execute format('drop index if exists %I.turns_attempt_order', area);
    execute format(
      'create unique index if not exists turns_attempt_active_order on %I.turns(attempt_id, turn_order) where active',
      area
    );

    -- Expand verdicts with M2 Judge, review_state, communication, Prism and open-question fields.
    for cname in
      select con.conname
      from pg_constraint con
      join pg_class rel on rel.oid = con.conrelid
      join pg_namespace nsp on nsp.oid = rel.relnamespace
      where nsp.nspname = area and rel.relname = 'verdicts' and con.contype = 'c'
        and pg_get_constraintdef(con.oid) ilike '%review_state%'
    loop
      execute format('alter table %I.verdicts drop constraint %I', area, cname);
    end loop;
    execute format(
      $ddl$
        alter table %I.verdicts
        add constraint verdicts_review_state_check check (
          review_state in ('provisional','accepted','superseded','challenged','unresolved')
        )
      $ddl$,
      area
    );
    execute format($ddl$
      alter table %I.verdicts
        add column if not exists input_revisions jsonb not null default '{}'::jsonb,
        add column if not exists dimensions jsonb not null default '[]'::jsonb,
        add column if not exists supported_points jsonb not null default '[]'::jsonb,
        add column if not exists missed_step text,
        add column if not exists communication_feedback text,
        add column if not exists prism_status text not null default 'disabled',
        add column if not exists needs_review boolean not null default false,
        add column if not exists open_question text,
        add column if not exists accepted_at timestamptz,
        add column if not exists skill_id text not null default 'general-concept'
    $ddl$, area);
    execute format('grant update on %I.verdicts to %I', area, app_role);

    -- Objections against provisional or accepted verdicts.
    execute format($ddl$
      create table if not exists %I.objections (
        id uuid primary key,
        owner_id uuid not null references auth.users(id) on delete cascade,
        session_id uuid not null references %I.sessions(id) on delete cascade,
        attempt_id uuid not null references %I.attempts(id) on delete cascade,
        verdict_id uuid not null references %I.verdicts(id) on delete cascade,
        reason text not null check (char_length(btrim(reason)) between 3 and 1000),
        alternate_passage_id uuid references %I.passages(id) on delete set null,
        outcome text not null check (outcome in ('pending','reassessed','unresolved','failed')),
        replacement_verdict_id uuid references %I.verdicts(id) on delete set null,
        created_at timestamptz not null default now()
      )
    $ddl$, area, area, area, area, area, area);
    execute format(
      'create index if not exists objections_by_attempt on %I.objections(owner_id, attempt_id, created_at desc)',
      area
    );

    -- Practice tasks created ONLY on explicit acceptance of a supported verdict.
    execute format($ddl$
      create table if not exists %I.practice_tasks (
        id uuid primary key,
        owner_id uuid not null references auth.users(id) on delete cascade,
        session_id uuid not null references %I.sessions(id) on delete cascade,
        mode text not null check (mode in ('live','simulated')),
        concept_id uuid not null references %I.concepts(id) on delete cascade,
        verdict_id uuid not null references %I.verdicts(id) on delete cascade,
        skill_id text not null,
        dimension text not null check (dimension in ('understanding','reasoning','application')),
        destination_module text not null check (destination_module in ('mindcourt','interview')),
        reason text not null,
        state text not null check (state in ('ready','waiting','completed','cancelled')),
        created_at timestamptz not null default now(),
        updated_at timestamptz not null default now()
      )
    $ddl$, area, area, area, area);
    execute format(
      'create unique index if not exists active_task_unique on %I.practice_tasks(owner_id, mode, concept_id, skill_id, dimension) where state in (''ready'',''waiting'')',
      area
    );

    -- Derived profile rows built solely from current accepted verdicts.
    execute format($ddl$
      create table if not exists %I.profile_entries (
        id uuid primary key,
        owner_id uuid not null references auth.users(id) on delete cascade,
        mode text not null check (mode in ('live','simulated')),
        concept_id uuid not null references %I.concepts(id) on delete cascade,
        session_id uuid not null references %I.sessions(id) on delete cascade,
        attempt_id uuid not null references %I.attempts(id) on delete cascade,
        verdict_id uuid not null references %I.verdicts(id) on delete cascade,
        skill_id text not null,
        dimension text not null check (dimension in ('understanding','reasoning','application')),
        rating smallint not null check (rating in (0,1,2)),
        status text check (status in ('Needs practice','Improving','Demonstrated') or status is null),
        accepted_at timestamptz not null,
        unique (owner_id, mode, verdict_id, dimension)
      )
    $ddl$, area, area, area, area, area);

    foreach tbl in array array['objections','practice_tasks','profile_entries'] loop
      execute format('alter table %I.%I enable row level security', area, tbl);
      execute format('drop policy if exists own_rows on %I.%I', area, tbl);
      execute format($ddl$
        create policy own_rows on %I.%I to %I using
          (owner_id = nullif(current_setting('pramaan.owner', true), '')::uuid)
        with check (owner_id = nullif(current_setting('pramaan.owner', true), '')::uuid)
      $ddl$, area, tbl, app_role);
      execute format('grant select, insert, update, delete on %I.%I to %I', area, tbl, app_role);
    end loop;
  end loop;
end $m2$;

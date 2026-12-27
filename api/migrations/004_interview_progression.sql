-- M3: InterviewMitra transfer, two-way routing, English retries, and evidence-based progression.
-- Apply as the project database administrator after 003_mindcourt_review.sql.
do $m3$
declare
  area text;
  app_role text;
  cname text;
begin
  foreach area in array array['pramaan_dev','pramaan_prod'] loop
    app_role := area || '_app';

    -- Target role / short project context on session.
    execute format(
      'alter table %I.sessions add column if not exists target_role text',
      area
    );

    -- Expand attempts with transfer, provenance, order, and retry metadata.
    execute format($ddl$
      alter table %I.attempts
        add column if not exists attempt_kind text not null default 'defense',
        add column if not exists attempt_order integer not null default 1 check (attempt_order >= 1),
        add column if not exists scenario text,
        add column if not exists origin_verdict_id uuid references %I.verdicts(id) on delete set null,
        add column if not exists origin_task_id uuid references %I.practice_tasks(id) on delete set null,
        add column if not exists retry_parent_attempt_id uuid references %I.attempts(id) on delete set null,
        add column if not exists hints_used boolean not null default false,
        add column if not exists prior_answer_shown boolean not null default false,
        add column if not exists why_question jsonb
    $ddl$, area, area, area, area);

    for cname in
      select con.conname
      from pg_constraint con
      join pg_class rel on rel.oid = con.conrelid
      join pg_namespace nsp on nsp.oid = rel.relnamespace
      where nsp.nspname = area and rel.relname = 'attempts' and con.contype = 'c'
        and pg_get_constraintdef(con.oid) ilike '%attempt_kind%'
    loop
      execute format('alter table %I.attempts drop constraint %I', area, cname);
    end loop;
    execute format(
      $ddl$
        alter table %I.attempts
        add constraint attempts_kind_check check (
          attempt_kind in ('defense','interview','independent_check','english_retry')
        )
      $ddl$,
      area
    );

    -- Expand verdicts for attempt_kind, English retry separation, and status transition evidence.
    execute format($ddl$
      alter table %I.verdicts
        add column if not exists attempt_kind text not null default 'defense',
        add column if not exists is_english_retry boolean not null default false,
        add column if not exists status_after text,
        add column if not exists evidence_note text
    $ddl$, area);

    -- Expand practice_tasks to support both gap exercises and waiting independent checks.
    execute format($ddl$
      alter table %I.practice_tasks
        add column if not exists purpose text not null default 'gap',
        add column if not exists source_attempt_id uuid references %I.attempts(id) on delete set null,
        add column if not exists origin_answer_excerpt text,
        add column if not exists origin_passage_ref text,
        add column if not exists origin_passage_text text
    $ddl$, area, area);

    for cname in
      select con.conname
      from pg_constraint con
      join pg_class rel on rel.oid = con.conrelid
      join pg_namespace nsp on nsp.oid = rel.relnamespace
      where nsp.nspname = area and rel.relname = 'practice_tasks' and con.contype = 'c'
        and pg_get_constraintdef(con.oid) ilike '%purpose%'
    loop
      execute format('alter table %I.practice_tasks drop constraint %I', area, cname);
    end loop;
    execute format(
      $ddl$
        alter table %I.practice_tasks
        add constraint practice_tasks_purpose_check check (
          purpose in ('gap','independent_check')
        )
      $ddl$,
      area
    );

    execute format('drop index if exists %I.active_task_unique', area);
    execute format(
      'create unique index if not exists active_task_unique on %I.practice_tasks(owner_id, mode, concept_id, skill_id, dimension, purpose) where state in (''ready'',''waiting'')',
      area
    );

    -- Expand profile_entries to capture attempt ordering and status-change evidence.
    execute format($ddl$
      alter table %I.profile_entries
        add column if not exists attempt_order integer not null default 1,
        add column if not exists attempt_kind text not null default 'defense',
        add column if not exists module text not null default 'mindcourt',
        add column if not exists scenario text,
        add column if not exists status_before text,
        add column if not exists evidence_reason text,
        add column if not exists communication_feedback text,
        add column if not exists hints_used boolean not null default false,
        add column if not exists prior_answer_shown boolean not null default false
    $ddl$, area);
  end loop;
end $m3$;

-- M5: PDF/image note uploads via Document AI (private job refs, extracted page/block metadata).
-- Apply as the project database administrator after 005_voice_consent.sql.
do $m5$
declare
  area text;
  cname text;
begin
  foreach area in array array['pramaan_dev','pramaan_prod'] loop
    -- Drop old CHECK constraints on sources.source_type, sources.state, and sources.raw_text.
    for cname in
      select con.conname
      from pg_constraint con
      join pg_class rel on rel.oid = con.conrelid
      join pg_namespace nsp on nsp.oid = rel.relnamespace
      where nsp.nspname = area and rel.relname = 'sources' and con.contype = 'c'
        and (
          pg_get_constraintdef(con.oid) ilike '%source_type%'
          or pg_get_constraintdef(con.oid) ilike '%state%'
          or pg_get_constraintdef(con.oid) ilike '%raw_text%'
        )
    loop
      execute format('alter table %I.sources drop constraint %I', area, cname);
    end loop;

    execute format($ddl$
      alter table %I.sources
        add column if not exists provider_job_id text,
        add column if not exists extracted_blocks jsonb not null default '[]'::jsonb,
        add column if not exists page_count integer,
        add column if not exists partial boolean not null default false,
        add column if not exists last_error text,
        add column if not exists updated_at timestamptz not null default now()
    $ddl$, area);

    execute format(
      $ddl$
        alter table %I.sources
        add constraint sources_type_check check (source_type in ('paste','pdf','image')),
        add constraint sources_state_check check (state in ('ready','pending','partial','failed','verified')),
        add constraint sources_raw_text_check check (
          char_length(raw_text) <= 8000
          and (state in ('pending','failed') or char_length(btrim(raw_text)) >= 1)
        )
      $ddl$,
      area
    );
  end loop;
end $m5$;

-- M4: Session-scoped voice recording consent metadata (raw audio is never stored).
-- Apply as the project database administrator after 004_interview_progression.sql.
do $m4$
declare
  area text;
begin
  foreach area in array array['pramaan_dev','pramaan_prod'] loop
    execute format($ddl$
      alter table %I.sessions
        add column if not exists voice_consent_granted boolean not null default false,
        add column if not exists voice_consent_at timestamptz,
        add column if not exists voice_consent_withdrawn_at timestamptz,
        add column if not exists voice_consent_version text
    $ddl$, area);
  end loop;
end $m4$;

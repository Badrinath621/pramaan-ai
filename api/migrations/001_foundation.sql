-- Apply as the project database administrator. Runtime logins are provisioned separately.
do $roles$
begin
  if not exists(select from pg_roles where rolname='pramaan_dev_app') then
    create role pramaan_dev_app nologin;
  end if;
  if not exists(select from pg_roles where rolname='pramaan_prod_app') then
    create role pramaan_prod_app nologin;
  end if;
end $roles$;

create schema if not exists pramaan_control;
revoke all on schema pramaan_control from public;

create or replace function pramaan_control.identity_state(p_user uuid,p_session uuid)
returns text language sql stable security definer set search_path='' as $fn$
  select case
    when not exists (select from auth.sessions where user_id=p_user and id=p_session
                      and (not_after is null or not_after>now())) then 'inactive'
    when not exists (select from auth.identities where user_id=p_user and provider='google') then 'forbidden'
    else 'ok' end
$fn$;

-- Credits are counted in millionths. Only an administrator can initialize or change a phase.
create table if not exists pramaan_control.budget (
  singleton boolean primary key default true check(singleton),
  initial bigint not null check(initial>0),
  development bigint not null default 0 check(development>=0 and development<=initial/2),
  demo bigint not null default 0 check(demo>=0 and demo<=initial-initial/2),
  phase text not null default 'development' check(phase in ('development','rehearsal','hosted','paused'))
);
create table if not exists pramaan_control.reservations (
  request_id uuid primary key,
  owner_id uuid not null,
  service text not null,
  phase text not null,
  units bigint not null check(units>0),
  created_at timestamptz not null default now(),
  outcome text not null default 'pending',
  elapsed_ms integer,
  usage jsonb
);

create or replace function pramaan_control.reserve(p_request uuid,p_user uuid,p_service text,p_units bigint)
returns text language plpgsql security definer set search_path='' as $fn$
declare b pramaan_control.budget%rowtype;
begin
  if p_units is null or p_units<=0 then return 'unbounded'; end if;
  select * into b from pramaan_control.budget where singleton for update;
  if not found or b.phase='paused' then return 'paused'; end if;
  if (b.phase='hosted' and not pg_has_role(session_user,'pramaan_prod_app','member'))
    or (b.phase<>'hosted' and not pg_has_role(session_user,'pramaan_dev_app','member'))
  then return 'paused'; end if;
  if exists(select from pramaan_control.reservations where request_id=p_request) then return 'duplicate'; end if;
  if b.phase='development' then
    if p_units>b.initial/2-b.development then return 'exhausted'; end if;
    update pramaan_control.budget set development=development+p_units where singleton;
  else
    if p_units>b.initial-b.initial/2-b.demo then return 'exhausted'; end if;
    update pramaan_control.budget set demo=demo+p_units where singleton;
  end if;
  insert into pramaan_control.reservations(request_id,owner_id,service,phase,units)
    values(p_request,p_user,p_service,b.phase,p_units);
  return 'ok';
end $fn$;

create or replace function pramaan_control.finish(p_request uuid,p_user uuid,p_outcome text,p_ms integer,p_usage jsonb)
returns void language sql security definer set search_path='' as $fn$
  update pramaan_control.reservations set outcome=p_outcome,elapsed_ms=p_ms,usage=p_usage
  where request_id=p_request and owner_id=p_user and outcome='pending'
$fn$;
revoke all on all functions in schema pramaan_control from public;
grant usage on schema pramaan_control to pramaan_dev_app, pramaan_prod_app;
grant execute on all functions in schema pramaan_control to pramaan_dev_app, pramaan_prod_app;

do $schemas$
declare area text;
begin
  foreach area in array array['pramaan_dev','pramaan_prod'] loop
    execute format('create schema if not exists %I',area);
    execute format('revoke all on schema %I from public',area);
    execute format('grant usage on schema %I to %I',area,area||'_app');
    execute format($ddl$
      create table if not exists %I.sessions (
        id uuid primary key,
        owner_id uuid not null references auth.users(id) on delete cascade,
        mode text not null check (mode in ('live','simulated')),
        title text not null check(char_length(btrim(title)) between 1 and 120),
        revision integer not null default 1,
        updated_at timestamptz not null default now()
      )
    $ddl$,area);
    execute format('create index if not exists history_order on %I.sessions(owner_id,mode,updated_at desc)',area);
    -- Retain only an owner-bound request tombstone after deletion.
    execute format($ddl$
      create table if not exists %I.creations (
        owner_id uuid not null references auth.users(id) on delete cascade,
        request_id uuid not null,
        session_id uuid not null,
        primary key(owner_id,request_id)
      )
    $ddl$,area);
    execute format($ddl$
      create table if not exists %I.deletions (
        owner_id uuid not null references auth.users(id) on delete cascade,
        request_id uuid not null,
        session_id uuid not null,
        primary key(owner_id,request_id)
      )
    $ddl$,area);
    declare t text;
    begin
      foreach t in array array['sessions','creations','deletions'] loop
        execute format('alter table %I.%I enable row level security',area,t);
        execute format('drop policy if exists own_rows on %I.%I',area,t);
        execute format($ddl$
          create policy own_rows on %I.%I to %I using
            (owner_id=nullif(current_setting('pramaan.owner',true),'')::uuid)
          with check (owner_id=nullif(current_setting('pramaan.owner',true),'')::uuid)
        $ddl$,area,t,area||'_app');
        execute format('grant select, insert on %I.%I to %I',area,t,area||'_app');
      end loop;
    end;
    execute format('grant delete on %I.sessions to %I',area,area||'_app');
  end loop;
end $schemas$;

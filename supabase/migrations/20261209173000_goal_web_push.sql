-- Almacenamiento y cola de Web Push. No habilita el cron ni envía mensajes.
create schema if not exists goal_push_private;
revoke all on schema goal_push_private from public, anon, authenticated;

create table public.goal_push_subscriptions (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
  endpoint text not null unique check (
    length(endpoint) <= 1500 and endpoint ~ '^https://(fcm\.googleapis\.com|updates\.push\.services\.mozilla\.com|web\.push\.apple\.com)/[^[:space:]]+$'
    and endpoint !~ '[#\\]'
  ),
  p256dh text not null check (p256dh ~ '^[A-Za-z0-9_-]{87}$'),
  auth text not null check (auth ~ '^[A-Za-z0-9_-]{22}$')
);
create index goal_push_subscriptions_user_idx on public.goal_push_subscriptions(user_id);
alter table public.goal_push_subscriptions enable row level security;
revoke all on public.goal_push_subscriptions from public, anon, authenticated;
grant select (endpoint), insert (endpoint,p256dh,auth), update (p256dh,auth), delete
  on public.goal_push_subscriptions to authenticated;
grant select, delete on public.goal_push_subscriptions to service_role;
create policy goal_push_own_select on public.goal_push_subscriptions
  for select to authenticated using (user_id = (select auth.uid()));
create policy goal_push_own_insert on public.goal_push_subscriptions
  for insert to authenticated with check (user_id = (select auth.uid()));
create policy goal_push_own_update on public.goal_push_subscriptions
  for update to authenticated using (user_id = (select auth.uid())) with check (user_id = (select auth.uid()));
create policy goal_push_own_delete on public.goal_push_subscriptions
  for delete to authenticated using (user_id = (select auth.uid()));

create function goal_push_private.limit_subscriptions() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  if new.user_id is distinct from auth.uid() then
    raise insufficient_privilege;
  end if;
  perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(new.user_id::text, 4109));
  if (select count(*) from public.goal_push_subscriptions s
      where s.user_id = new.user_id and s.endpoint <> new.endpoint) >= 10 then
    raise exception 'Límite de dispositivos alcanzado' using errcode = 'P0001';
  end if;
  return new;
end;
$$;
revoke all on function goal_push_private.limit_subscriptions() from public, anon, authenticated;
create trigger goal_push_limit_devices before insert on public.goal_push_subscriptions
  for each row execute function goal_push_private.limit_subscriptions();

create table goal_push_private.jobs (
  id uuid primary key default gen_random_uuid(),
  notification_id bigint not null references public.movement_notifications(id) on delete cascade,
  subscription_id uuid not null references public.goal_push_subscriptions(id) on delete cascade,
  attempts integer not null default 0,
  ready_at timestamptz not null default now(),
  created_at timestamptz not null default now(),
  unique (notification_id, subscription_id)
);
create index goal_push_jobs_ready_idx on goal_push_private.jobs(ready_at,id);
create index goal_push_jobs_sub_idx on goal_push_private.jobs(subscription_id);
alter table goal_push_private.jobs enable row level security;
revoke all on goal_push_private.jobs from public, anon, authenticated;
grant usage on schema goal_push_private to service_role;
grant select, update, delete on goal_push_private.jobs to service_role;
grant select on public.movement_notifications, public.dashboard_members to service_role;

create function goal_push_private.enqueue() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  if auth.uid() is null then return new; end if;
  insert into goal_push_private.jobs(notification_id, subscription_id)
    select new.id, s.id
    from public.dashboard_members m
    join public.goal_push_subscriptions s on s.user_id = m.user_id
    where m.dashboard_id = new.dashboard_id
    on conflict do nothing;
  return new;
end;
$$;
revoke all on function goal_push_private.enqueue() from public, anon, authenticated;
create trigger goal_push_after_notice after insert on public.movement_notifications
  for each row execute function goal_push_private.enqueue();

create function public.goal_claim_push() returns table(
  job_id uuid, notice_id text, subscription_id uuid, endpoint text, p256dh text, auth text, attempt integer
)
language plpgsql security invoker set search_path = '' as $$
begin
  delete from goal_push_private.jobs j
   where j.ready_at <= now() and (j.attempts >= 4 or j.created_at < now() - interval '30 minutes'
     or not exists (
       select 1 from public.movement_notifications n
       join public.goal_push_subscriptions s on s.id = j.subscription_id
       join public.dashboard_members m on m.dashboard_id = n.dashboard_id and m.user_id = s.user_id
       where n.id = j.notification_id and n.movement_id is not null
     ));
  return query
    with next_jobs as (
      select j.id
      from goal_push_private.jobs j
      join public.movement_notifications n on n.id = j.notification_id
      join public.goal_push_subscriptions s on s.id = j.subscription_id
      join public.dashboard_members m on m.dashboard_id = n.dashboard_id and m.user_id = s.user_id
      where j.ready_at <= now() and j.attempts < 4 and n.movement_id is not null
      order by j.ready_at, j.id
      limit 20
      for update of j skip locked
    ), leased as (
      update goal_push_private.jobs j
         set attempts = j.attempts + 1, ready_at = now() + interval '90 seconds'
        from next_jobs nxt where j.id = nxt.id
      returning j.*
    )
    select j.id, j.notification_id::text, s.id, s.endpoint, s.p256dh, s.auth, j.attempts
      from leased j join public.goal_push_subscriptions s on s.id = j.subscription_id;
end;
$$;

create function public.goal_finish_push(job uuid, leased_attempt integer, outcome text) returns void
language plpgsql security invoker set search_path = '' as $$
begin
  if outcome = 'expired' then
    delete from public.goal_push_subscriptions s where s.id = (
      select j.subscription_id from goal_push_private.jobs j where j.id = job and j.attempts = leased_attempt
    );
  elsif outcome = 'sent' or outcome = 'failed' then
    delete from goal_push_private.jobs j where j.id = job and j.attempts = leased_attempt;
  elsif outcome = 'retry' then
    update goal_push_private.jobs j
      set ready_at = now() + make_interval(mins => (2 ^ j.attempts)::int)
      where j.id = job and j.attempts = leased_attempt;
  else
    raise exception 'Invalid outcome';
  end if;
end;
$$;

revoke all on function public.goal_claim_push(), public.goal_finish_push(uuid,integer,text) from public, anon, authenticated;
grant execute on function public.goal_claim_push(), public.goal_finish_push(uuid,integer,text) to service_role;
notify pgrst, 'reload schema';

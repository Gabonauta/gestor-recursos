begin;

create table public.credit_cards (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
  dashboard_id uuid references public.dashboards(id) on delete cascade,
  name text not null check (length(trim(name)) between 1 and 80),
  credit_limit numeric(14,2) not null check (credit_limit > 0 and credit_limit <= 999999999999.99),
  cutoff_day smallint not null check (cutoff_day between 1 and 31)
);
create index credit_cards_dashboard_idx on public.credit_cards(dashboard_id);
create index credit_cards_user_idx on public.credit_cards(user_id);
alter table public.credit_cards enable row level security;
revoke all on public.credit_cards from public, anon, authenticated;
grant select, insert (id,dashboard_id,name,credit_limit,cutoff_day), update (name,credit_limit,cutoff_day)
  on public.credit_cards to authenticated;
create policy goal_cards_read on public.credit_cards for select to authenticated
  using ((dashboard_id is null and user_id = (select auth.uid())) or public.dashboard_role(dashboard_id) is not null);
create policy goal_cards_add on public.credit_cards for insert to authenticated
  with check (user_id = (select auth.uid()) and (dashboard_id is null or public.dashboard_role(dashboard_id) in ('owner','editor')));
create policy goal_cards_edit on public.credit_cards for update to authenticated
  using ((dashboard_id is null and user_id = (select auth.uid())) or public.dashboard_role(dashboard_id) in ('owner','editor'))
  with check ((dashboard_id is null and user_id = (select auth.uid())) or public.dashboard_role(dashboard_id) in ('owner','editor'));
create trigger credit_cards_immutable_scope before update on public.credit_cards
  for each row execute function public.prevent_financial_scope_change();

alter table public.movements add column card_id uuid references public.credit_cards(id) on delete set null;
create index movements_card_idx on public.movements(card_id) where card_id is not null;
alter table public.movements add constraint goal_card_expense_only check (
  card_id is null or (kind = 'gasto' and translate(lower(btrim(category)), 'áéíóúü', 'aeiouu') not in
    ('ahorro','ahorro a corto plazo','fondo de emergencia','metas proximas','viajes planificados','compras planificadas'))
);

create function goal_movement_private.check_movement_card() returns trigger
language plpgsql security invoker set search_path = '' as $$
begin
  if new.card_id is not null and not exists (
    select 1 from public.credit_cards c where c.id = new.card_id
      and c.dashboard_id is not distinct from new.dashboard_id
      and (new.dashboard_id is not null or c.user_id = new.user_id)
  ) then
    raise exception using errcode = '23514', message = 'Elige una tarjeta de este espacio';
  end if;
  return new;
end;
$$;
revoke all on function goal_movement_private.check_movement_card() from public, anon, authenticated;
create trigger movement_card_scope before insert or update of card_id, dashboard_id, user_id on public.movements
  for each row execute function goal_movement_private.check_movement_card();
-- Preserve the legacy RPC and hashes for movements without a card.
create function public.create_card_movement_once(
  p_key uuid, p_kind text, p_description text, p_category text,
  p_amount numeric, p_occurred_on date, p_dashboard_id uuid, p_budget_bucket text, p_card_id uuid
) returns setof public.movements
language plpgsql volatile security invoker set search_path = '' as $$
declare
  caller uuid := auth.uid();
  payload_digest bytea;
  prior goal_movement_private.create_receipts%rowtype;
  saved public.movements%rowtype;
begin
  if caller is null then
    raise exception using errcode = '42501', message = 'Authentication required';
  end if;
  if p_key is null or p_key::text !~ '^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$' then
    raise exception using errcode = '22023', message = 'Invalid idempotency key';
  end if;
  if p_card_id is null or p_kind is distinct from 'gasto' then
    raise exception using errcode = '22023', message = 'La tarjeta solo se registra en un gasto';
  end if;
  if p_amount is null or not (p_amount > 0 and p_amount <= 999999999999.99) or p_amount <> pg_catalog.round(p_amount, 2) then
    raise exception using errcode = '22023', message = 'Invalid movement amount';
  end if;
  payload_digest := pg_catalog.sha256(pg_catalog.convert_to(pg_catalog.jsonb_build_array(
    p_kind, p_description, p_category, pg_catalog.round(p_amount, 2), p_occurred_on, p_dashboard_id, p_budget_bucket, p_card_id
  )::text, 'UTF8'));
  perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(caller::text || ':' || p_key::text, 0));
  select r.* into prior from goal_movement_private.create_receipts r where r.user_id = caller and r.request_key = p_key;
  if found then
    if prior.payload_hash <> payload_digest then
      raise exception using errcode = 'PT409', message = 'Idempotency key used with another payload';
    end if;
    return query select m.* from public.movements m where m.id = prior.movement_id and m.user_id = caller;
    if not found then
      raise exception using errcode = 'PT410', message = 'Previously created movement is no longer available';
    end if;
    return;
  end if;
  insert into public.movements (user_id, kind, description, category, amount, occurred_on, dashboard_id, budget_bucket, card_id)
  values (caller, p_kind, p_description, p_category, p_amount, p_occurred_on, p_dashboard_id, p_budget_bucket, p_card_id)
  returning * into saved;
  insert into goal_movement_private.create_receipts (user_id, request_key, payload_hash, movement_id)
  values (caller, p_key, payload_digest, saved.id);
  return next saved;
end;
$$;
revoke all on function public.create_card_movement_once(uuid,text,text,text,numeric,date,uuid,text,uuid) from public, anon, authenticated;
grant execute on function public.create_card_movement_once(uuid,text,text,text,numeric,date,uuid,text,uuid) to authenticated;

-- Reminders reuse the bell and existing push queue; only the creator receives
-- reminders, even for a card in a shared space.
alter table public.movement_notifications alter column dashboard_id drop not null;
alter table public.movement_notifications drop constraint movement_notifications_kind_check;
alter table public.movement_notifications
  add column recipient_id uuid references auth.users(id) on delete cascade,
  add column card_id uuid references public.credit_cards(id) on delete cascade,
  add column cutoff_date date,
  add column cutoff_month date,
  add constraint goal_notice_shape check (
    (kind in ('ingreso','gasto') and dashboard_id is not null and recipient_id is null
      and card_id is null and cutoff_date is null and cutoff_month is null)
    or (kind = 'card_cutoff' and recipient_id is not null and card_id is not null
      and movement_id is null and cutoff_date is not null and cutoff_month is not null)
  ),
  add constraint goal_one_cutoff_notice_per_month unique (card_id, cutoff_month);
create index goal_cutoff_notice_recipient_idx on public.movement_notifications(recipient_id, id desc)
  where recipient_id is not null;
drop policy member_notification_history on public.movement_notifications;
create policy goal_notification_history on public.movement_notifications for select to authenticated using (
  (recipient_id is null and public.dashboard_role(dashboard_id) is not null)
  or (recipient_id = (select auth.uid()) and (dashboard_id is null or public.dashboard_role(dashboard_id) is not null))
);

create or replace function goal_push_private.enqueue() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  if new.kind = 'card_cutoff' then
    insert into goal_push_private.jobs(notification_id, subscription_id)
      select new.id, s.id from public.goal_push_subscriptions s where s.user_id = new.recipient_id
      on conflict do nothing;
  elsif auth.uid() is not null then
    insert into goal_push_private.jobs(notification_id, subscription_id)
      select new.id, s.id from public.dashboard_members m
      join public.goal_push_subscriptions s on s.user_id = m.user_id
      where m.dashboard_id = new.dashboard_id on conflict do nothing;
  end if;
  return new;
end;
$$;

create function goal_push_private.queue_card_cutoffs(local_day date) returns void
language sql security invoker set search_path = '' as $$
  with dates as (
    select (local_day + 3) as cutoff,
           date_trunc('month', (local_day + 3)::timestamp)::date as month_start
  )
  insert into public.movement_notifications(dashboard_id,kind,recipient_id,card_id,cutoff_date,cutoff_month)
    select c.dashboard_id,'card_cutoff',c.user_id,c.id,d.cutoff,d.month_start
    from public.credit_cards c cross join dates d
    where d.cutoff = d.month_start
        + (least(c.cutoff_day::int, extract(day from (d.month_start + interval '1 month - 1 day'))::int) - 1)
      and (c.dashboard_id is null or exists (
        select 1 from public.dashboard_members m where m.dashboard_id = c.dashboard_id and m.user_id = c.user_id
      ))
    on conflict (card_id, cutoff_month) do nothing
$$;
revoke all on function goal_push_private.queue_card_cutoffs(date) from public, anon, authenticated;

-- First check at 09:00 in continental Ecuador, then hourly until 23:00.
-- The unique constraint prevents duplicates and later checks include newly added cards.
select cron.schedule('goal-card-cutoffs', '0 0-4,14-23 * * *',
  $cron$select goal_push_private.queue_card_cutoffs((now() at time zone 'America/Guayaquil')::date)$cron$);
create or replace function public.goal_notifications(before_id bigint default null) returns jsonb
language sql stable security invoker set search_path = '' as $$
  with recent as (
    select n.id, n.created_at, n.kind, coalesce(d.name, 'Personal') as space, coalesce(m.description,c.name) as description, n.cutoff_date,
           (r.notification_id is not null) as is_read
    from public.movement_notifications n
    left join public.dashboards d on d.id = n.dashboard_id
    left join public.credit_cards c on c.id = n.card_id
    left join public.movements m on m.id = n.movement_id and m.dashboard_id = n.dashboard_id
    left join public.movement_notification_reads r
      on r.notification_id = n.id and r.user_id = (select auth.uid())
    where before_id is null or n.id < before_id
    order by n.id desc
    limit 26
  ), page as (select * from recent order by id desc limit 25)
  select jsonb_build_object(
    'items', coalesce((select jsonb_agg(to_jsonb(p) - 'id' || jsonb_build_object('id', p.id::text) order by p.id desc) from page p), '[]'::jsonb),
    'next_id', case when (select count(*) from recent) > 25 then (select min(id)::text from page) end,
    'unread', case when before_id is null then (
       select count(*) from public.movement_notifications n
       where not exists (
         select 1 from public.movement_notification_reads r
         where r.notification_id = n.id and r.user_id = (select auth.uid())
       )
    ) end
  )
$$;

create or replace function public.open_goal_notification(notice_id bigint) returns jsonb
language plpgsql security invoker set search_path = '' as $$
declare result jsonb;
begin
  select jsonb_build_object(
    'space', coalesce(d.name, 'Personal'), 'card', case when c.id is not null then jsonb_build_object('name', c.name, 'cutoff_date', n.cutoff_date) end, 'movement', case when m.id is not null then jsonb_build_object(
      'description', m.description, 'kind', m.kind, 'category', m.category, 'amount', m.amount::text,
      'date', m.occurred_on, 'budget_bucket', m.budget_bucket
    ) end
  )
  into result
  from public.movement_notifications n
  left join public.dashboards d on d.id = n.dashboard_id
  left join public.credit_cards c on c.id = n.card_id
  left join public.movements m on m.id = n.movement_id and m.dashboard_id = n.dashboard_id
  where n.id = notice_id;
  if not found then return null; end if;

  insert into public.movement_notification_reads(notification_id, user_id)
  values (notice_id, auth.uid()) on conflict (notification_id, user_id) do nothing;
  return result;
end;
$$;


drop function public.goal_claim_push();
create function public.goal_claim_push() returns table(
  job_id uuid, notice_id text, subscription_id uuid, endpoint text, p256dh text, auth text, attempt integer, notice_kind text
)
language plpgsql security invoker set search_path = '' as $$
begin
  delete from goal_push_private.jobs j
   where j.ready_at <= now() and (j.attempts >= 4 or j.created_at < now() - interval '30 minutes'
     or not exists (
       select 1 from public.movement_notifications n
       join public.goal_push_subscriptions s on s.id = j.subscription_id
       left join public.dashboard_members m on m.dashboard_id = n.dashboard_id and m.user_id = s.user_id
       where n.id = j.notification_id and ((n.movement_id is not null and m.user_id is not null) or (n.kind = 'card_cutoff' and n.recipient_id = s.user_id and (n.dashboard_id is null or m.user_id is not null)))
     ));
  return query
    with next_jobs as (
      select j.id
      from goal_push_private.jobs j
      join public.movement_notifications n on n.id = j.notification_id
      join public.goal_push_subscriptions s on s.id = j.subscription_id
      left join public.dashboard_members m on m.dashboard_id = n.dashboard_id and m.user_id = s.user_id
      where j.ready_at <= now() and j.attempts < 4 and ((n.movement_id is not null and m.user_id is not null) or (n.kind = 'card_cutoff' and n.recipient_id = s.user_id and (n.dashboard_id is null or m.user_id is not null)))
      order by j.ready_at, j.id
      limit 20
      for update of j skip locked
    ), leased as (
      update goal_push_private.jobs j
         set attempts = j.attempts + 1, ready_at = now() + interval '90 seconds'
        from next_jobs nxt where j.id = nxt.id
      returning j.*
    )
    select j.id, j.notification_id::text, s.id, s.endpoint, s.p256dh, s.auth, j.attempts, n.kind
      from leased j join public.movement_notifications n on n.id = j.notification_id
      join public.goal_push_subscriptions s on s.id = j.subscription_id;
end;
$$;


revoke all on function public.goal_claim_push() from public, anon, authenticated;
grant execute on function public.goal_claim_push() to service_role;
notify pgrst,'reload schema';
commit;

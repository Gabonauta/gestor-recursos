begin;
create schema goal_movement_private;
revoke all on schema goal_movement_private from public, anon, authenticated;
grant usage on schema goal_movement_private to authenticated;
-- Keep the receipt even if the movement is deleted, so a retry cannot recreate it.
create table goal_movement_private.create_receipts (
  user_id uuid not null references auth.users(id) on delete cascade,
  request_key uuid not null,
  payload_hash bytea not null,
  movement_id bigint not null,
  primary key (user_id, request_key)
);
alter table goal_movement_private.create_receipts enable row level security;
revoke all on goal_movement_private.create_receipts from public, anon, authenticated;
grant select, insert on goal_movement_private.create_receipts to authenticated;
create policy create_receipts_select on goal_movement_private.create_receipts for select to authenticated using (user_id = (select auth.uid()));
create policy create_receipts_insert on goal_movement_private.create_receipts for insert to authenticated with check (user_id = (select auth.uid()));

create function public.create_movement_once(
  p_key uuid, p_kind text, p_description text, p_category text,
  p_amount numeric, p_occurred_on date, p_dashboard_id uuid, p_budget_bucket text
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
  if p_amount is null or not (p_amount > 0 and p_amount <= 999999999999.99) or p_amount <> pg_catalog.round(p_amount, 2) then
    raise exception using errcode = '22023', message = 'Invalid movement amount';
  end if;
  payload_digest := pg_catalog.sha256(pg_catalog.convert_to(pg_catalog.jsonb_build_array(
    p_kind, p_description, p_category, pg_catalog.round(p_amount, 2), p_occurred_on, p_dashboard_id, p_budget_bucket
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
  insert into public.movements (user_id, kind, description, category, amount, occurred_on, dashboard_id, budget_bucket)
  values (caller, p_kind, p_description, p_category, p_amount, p_occurred_on, p_dashboard_id, p_budget_bucket)
  returning * into saved;
  insert into goal_movement_private.create_receipts (user_id, request_key, payload_hash, movement_id)
  values (caller, p_key, payload_digest, saved.id);
  return next saved;
end;
$$;
revoke all on function public.create_movement_once(uuid,text,text,text,numeric,date,uuid,text) from public, anon, authenticated;
grant execute on function public.create_movement_once(uuid,text,text,text,numeric,date,uuid,text) to authenticated;
notify pgrst, 'reload schema';
commit;

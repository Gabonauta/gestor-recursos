-- Notificaciones de Goal: aplicar después de las migraciones de espacios.
begin;

create table public.movement_notifications (
  id bigint generated always as identity primary key,
  dashboard_id uuid not null references public.dashboards(id) on delete cascade,
  movement_id bigint unique references public.movements(id) on delete set null,
  kind text not null check (kind in ('ingreso', 'gasto')),
  created_at timestamptz not null default now()
);
create index movement_notifications_space_idx
  on public.movement_notifications(dashboard_id, id desc);

create table public.movement_notification_reads (
  notification_id bigint not null references public.movement_notifications(id) on delete cascade,
  user_id uuid not null references auth.users(id) on delete cascade,
  read_at timestamptz not null default now(),
  primary key (notification_id, user_id)
);
create index movement_notification_reads_user_idx
  on public.movement_notification_reads(user_id, notification_id);

alter table public.movement_notifications enable row level security;
alter table public.movement_notification_reads enable row level security;
revoke all on public.movement_notifications, public.movement_notification_reads from public, anon, authenticated;
grant select on public.movement_notifications to authenticated;
grant select, insert on public.movement_notification_reads to authenticated;

create policy member_notification_history on public.movement_notifications
  for select to authenticated using (public.dashboard_role(dashboard_id) is not null);

create policy member_notification_own_reads on public.movement_notification_reads
  for select to authenticated using (
    user_id = (select auth.uid())
    and exists (select 1 from public.movement_notifications n where n.id = notification_id)
  );

create policy member_notification_mark_read on public.movement_notification_reads
  for insert to authenticated with check (
    user_id = (select auth.uid())
    and exists (select 1 from public.movement_notifications n where n.id = notification_id)
  );

create function public.record_shared_movement_notification() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  insert into public.movement_notifications(dashboard_id, movement_id, kind)
  values (new.dashboard_id, new.id, new.kind);
  return new;
end;
$$;
revoke all on function public.record_shared_movement_notification() from public, anon, authenticated;

create trigger shared_movement_notification
  after insert on public.movements for each row
  when (new.dashboard_id is not null)
  execute function public.record_shared_movement_notification();

-- Los RPC respetan RLS. No exponen datos de otro espacio si se mueve el registro.
create function public.goal_notifications(before_id bigint default null) returns jsonb
language sql stable security invoker set search_path = '' as $$
  with recent as (
    select n.id, n.created_at, n.kind, d.name as space, m.description,
           (r.notification_id is not null) as is_read
    from public.movement_notifications n
    join public.dashboards d on d.id = n.dashboard_id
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

create function public.open_goal_notification(notice_id bigint) returns jsonb
language plpgsql security invoker set search_path = '' as $$
declare result jsonb;
begin
  select jsonb_build_object(
    'space', d.name, 'movement', case when m.id is not null then jsonb_build_object(
      'description', m.description, 'kind', m.kind, 'category', m.category, 'amount', m.amount::text,
      'date', m.occurred_on, 'budget_bucket', m.budget_bucket
    ) end
  )
  into result
  from public.movement_notifications n
  join public.dashboards d on d.id = n.dashboard_id
  left join public.movements m on m.id = n.movement_id and m.dashboard_id = n.dashboard_id
  where n.id = notice_id;
  if not found then return null; end if;

  insert into public.movement_notification_reads(notification_id, user_id)
  values (notice_id, auth.uid()) on conflict (notification_id, user_id) do nothing;
  return result;
end;
$$;

revoke all on function public.goal_notifications(bigint), public.open_goal_notification(bigint) from public, anon, authenticated;
grant execute on function public.goal_notifications(bigint), public.open_goal_notification(bigint) to authenticated;
notify pgrst, 'reload schema';
commit;

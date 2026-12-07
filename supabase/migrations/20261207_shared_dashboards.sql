-- Aplicar una sola vez después de schema.sql. Los movimientos existentes permanecen personales.
begin;
create table public.dashboards (
  id uuid primary key default gen_random_uuid(),
  name text not null check (length(trim(name)) between 1 and 80),
  owner_id uuid not null default auth.uid() references auth.users(id),
  created_at timestamptz not null default now()
);
create table public.dashboard_members (
  dashboard_id uuid not null references public.dashboards(id) on delete cascade,
  user_id uuid not null references auth.users(id) on delete cascade,
  role text not null check (role in ('owner','editor','viewer')),
  primary key (dashboard_id,user_id)
);
alter table public.movements add column dashboard_id uuid references public.dashboards(id);
create index movements_dashboard_date_idx on public.movements(dashboard_id,occurred_on desc);
alter table public.dashboards enable row level security;
alter table public.dashboard_members enable row level security;
create function public.dashboard_role(did uuid) returns text
language sql stable security definer set search_path = '' as $$
 select role from public.dashboard_members where dashboard_id=did and user_id=(select auth.uid())
$$;
revoke all on function public.dashboard_role(uuid) from public;
grant execute on function public.dashboard_role(uuid) to authenticated;
create policy dashboards_select on public.dashboards for select to authenticated using (public.dashboard_role(id) is not null);
create policy dashboard_members_select on public.dashboard_members for select to authenticated using (user_id=(select auth.uid()) or public.dashboard_role(dashboard_id)='owner');
grant select on public.dashboards,public.dashboard_members to authenticated;
create function public.list_my_dashboards() returns table(id uuid, name text, role text)
language sql stable security definer set search_path = '' as $$
 select d.id,d.name,m.role from public.dashboards d join public.dashboard_members m on m.dashboard_id=d.id where m.user_id=(select auth.uid()) order by d.created_at
$$;
revoke all on function public.list_my_dashboards() from public;
grant execute on function public.list_my_dashboards() to authenticated;
create function public.create_dashboard(dashboard_name text) returns uuid
language plpgsql security definer set search_path = '' as $$
declare did uuid; uid uuid := auth.uid();
begin
 if uid is null then raise exception 'No autenticado'; end if;
 if length(trim(dashboard_name)) not between 1 and 80 then raise exception 'Nombre inválido'; end if;
 insert into public.dashboards(name,owner_id) values(trim(dashboard_name),uid) returning id into did;
 insert into public.dashboard_members(dashboard_id,user_id,role) values(did,uid,'owner');
 return did;
end $$;
create function public.add_dashboard_member(did uuid, member_email text, member_role text) returns void
language plpgsql security definer set search_path = '' as $$
declare member_id uuid;
begin
 if public.dashboard_role(did) is distinct from 'owner' then raise exception 'Solo el propietario puede agregar personas'; end if;
 if member_role not in ('editor','viewer') then raise exception 'Rol inválido'; end if;
 select id into member_id from auth.users where lower(email)=lower(trim(member_email)) and email_confirmed_at is not null limit 1;
 if member_id is null then raise exception 'No se encontró una cuenta confirmada con ese correo'; end if;
 if member_id=auth.uid() then raise exception 'Ya eres propietario de este espacio'; end if;
 insert into public.dashboard_members(dashboard_id,user_id,role) values(did,member_id,member_role)
 on conflict (dashboard_id,user_id) do update set role=excluded.role where public.dashboard_members.role <> 'owner';
end $$;
revoke all on function public.create_dashboard(text),public.add_dashboard_member(uuid,text,text) from public;
grant execute on function public.create_dashboard(text),public.add_dashboard_member(uuid,text,text) to authenticated;
drop policy movements_select_own on public.movements;
drop policy movements_insert_own on public.movements;
drop policy movements_update_own on public.movements;
drop policy movements_delete_own on public.movements;
create policy movements_select_access on public.movements for select to authenticated using ((dashboard_id is null and user_id=(select auth.uid())) or public.dashboard_role(dashboard_id) is not null);
create policy movements_insert_access on public.movements for insert to authenticated with check (user_id=(select auth.uid()) and (dashboard_id is null or public.dashboard_role(dashboard_id) in ('owner','editor')));
create policy movements_update_access on public.movements for update to authenticated using ((dashboard_id is null and user_id=(select auth.uid())) or public.dashboard_role(dashboard_id) in ('owner','editor')) with check ((dashboard_id is null and user_id=(select auth.uid())) or public.dashboard_role(dashboard_id) in ('owner','editor'));
create policy movements_delete_access on public.movements for delete to authenticated using ((dashboard_id is null and user_id=(select auth.uid())) or public.dashboard_role(dashboard_id) in ('owner','editor'));
commit;

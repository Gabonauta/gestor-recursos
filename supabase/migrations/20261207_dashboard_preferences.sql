-- Espacio predeterminado por usuario y eliminación de espacios compartidos.
begin;
create table public.user_dashboard_preferences (
 user_id uuid primary key references auth.users(id) on delete cascade,
 dashboard_id uuid references public.dashboards(id) on delete set null
);
alter table public.user_dashboard_preferences enable row level security;
create function public.get_default_dashboard() returns uuid
language sql stable security definer set search_path = '' as $$
 select p.dashboard_id from public.user_dashboard_preferences p
 where p.user_id = (select auth.uid())
   and (p.dashboard_id is null or public.dashboard_role(p.dashboard_id) is not null)
$$;
create function public.set_default_dashboard(did uuid) returns void
language plpgsql security definer set search_path = '' as $$
declare uid uuid := auth.uid();
begin
 if uid is null then raise exception 'No autenticado'; end if;
 if did is not null and public.dashboard_role(did) is null then
   raise exception 'No tienes acceso a este espacio';
 end if;
 insert into public.user_dashboard_preferences(user_id,dashboard_id) values(uid,did)
 on conflict (user_id) do update set dashboard_id=excluded.dashboard_id;
end $$;
create function public.delete_dashboard(did uuid) returns void
language plpgsql security definer set search_path = '' as $$
begin
 if auth.uid() is null or did is null or public.dashboard_role(did) is distinct from 'owner' then
   raise exception 'Solo el propietario puede eliminar el espacio';
 end if;
 -- Todos los datos compartidos se eliminan en la misma transacción.
 delete from public.movements where dashboard_id=did;
 delete from public.financial_goals where dashboard_id=did;
 delete from public.budget_settings where dashboard_id=did;
 delete from public.dashboards where id=did and owner_id=auth.uid();
 if not found then raise exception 'No se encontró el espacio o no eres su propietario'; end if;
end $$;
revoke all on function public.get_default_dashboard(), public.set_default_dashboard(uuid), public.delete_dashboard(uuid) from public;
grant execute on function public.get_default_dashboard(), public.set_default_dashboard(uuid), public.delete_dashboard(uuid) to authenticated;
commit;

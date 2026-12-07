-- Solo el propietario puede consultar la lista de miembros y sus correos.
begin;
create or replace function public.list_dashboard_members(did uuid)
returns table(email text, role text)
language plpgsql stable security definer set search_path = '' as $$
begin
 if auth.uid() is null or did is null or public.dashboard_role(did) is distinct from 'owner' then
  raise exception 'Solo el propietario puede consultar los miembros de este espacio';
 end if;
 return query
 select u.email::text, m.role::text
 from public.dashboard_members m
 join auth.users u on u.id = m.user_id
 where m.dashboard_id = did
 order by case m.role when 'owner' then 0 when 'editor' then 1 else 2 end, lower(u.email);
end $$;
revoke all on function public.list_dashboard_members(uuid) from public;
grant execute on function public.list_dashboard_members(uuid) to authenticated;
commit;

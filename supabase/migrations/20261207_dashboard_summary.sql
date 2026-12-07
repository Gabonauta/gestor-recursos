begin;
create or replace function public.get_dashboard_summary(did uuid)
returns table(email text, member_count bigint)
language plpgsql stable security definer set search_path = '' as $$
begin
 if auth.uid() is null or did is null or public.dashboard_role(did) is null then
  raise exception 'No tienes acceso a este espacio';
 end if;
 return query select u.email::text,
  (select count(*) from public.dashboard_members m where m.dashboard_id = did)
 from auth.users u where u.id = auth.uid();
end $$;
revoke all on function public.get_dashboard_summary(uuid) from public;
grant execute on function public.get_dashboard_summary(uuid) to authenticated;
commit;

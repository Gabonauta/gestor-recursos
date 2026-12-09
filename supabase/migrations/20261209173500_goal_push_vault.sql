-- Expose only the goal dispatcher settings to the existing server role.
-- Vault values themselves never appear in migration history or in the frontend.
create function public.goal_push_runtime_config(dispatch text) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare expected text;
begin
  if dispatch is null or dispatch !~ '^[0-9a-f]{64}$' then return null; end if;
  select decrypted_secret into expected
    from vault.decrypted_secrets where name = 'goal_push_dispatch_secret';
  if expected is null or pg_catalog.sha256(pg_catalog.convert_to(dispatch, 'UTF8'))
      <> pg_catalog.sha256(pg_catalog.convert_to(expected, 'UTF8')) then
    return null;
  end if;
  return (
    select jsonb_build_object(
      'subject', max(decrypted_secret) filter (where name='goal_push_vapid_subject'),
      'publicKey', max(decrypted_secret) filter (where name='goal_push_vapid_public'),
      'privateKey', max(decrypted_secret) filter (where name='goal_push_vapid_private')
    ) from vault.decrypted_secrets
    where name in ('goal_push_vapid_subject','goal_push_vapid_public','goal_push_vapid_private')
  );
end;
$$;
revoke all on function public.goal_push_runtime_config(text) from public, anon, authenticated;
grant execute on function public.goal_push_runtime_config(text) to service_role;
notify pgrst,'reload schema';

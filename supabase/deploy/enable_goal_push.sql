-- RUN ONLY AT RELEASE. Supply these two Vault entries outside source control:
-- goal_push_url: canonical HTTPS URL for the deployed goal-push Edge Function
-- goal_push_dispatch_secret: a random secret matching GOAL_PUSH_DISPATCH_SECRET
-- Require pg_cron and pg_net, enabled in the Supabase dashboard.
do $$
begin
  if not exists (select 1 from vault.decrypted_secrets where name = 'goal_push_url')
    or not exists (select 1 from vault.decrypted_secrets where name = 'goal_push_dispatch_secret') then
    raise exception 'Configura primero la URL y el secreto de envío en Vault';
  end if;
end;
$$;

select cron.schedule('goal-web-push', '* * * * *', $job$
  select net.http_post(
    url := (select decrypted_secret from vault.decrypted_secrets where name = 'goal_push_url'),
    headers := jsonb_build_object(
      'Content-Type','application/json',
      'x-goal-dispatch',(select decrypted_secret from vault.decrypted_secrets where name = 'goal_push_dispatch_secret')
    ),
    body := '{}'::jsonb,
    timeout_milliseconds := 45000
  )
  where exists (select 1 from goal_push_private.jobs where ready_at <= now());
$job$);

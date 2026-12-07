-- Objetivos y configuración de presupuesto para cada espacio.
begin;
create table public.financial_goals (
 id uuid primary key default gen_random_uuid(),
 user_id uuid not null default auth.uid() references auth.users(id),
 dashboard_id uuid references public.dashboards(id),
 description text not null check (length(trim(description)) between 1 and 120),
 target_amount numeric(14,2) not null check (target_amount > 0),
 duration_months integer not null check (duration_months between 1 and 600),
 created_at timestamptz not null default now()
);
alter table public.financial_goals enable row level security;
grant select, insert, update, delete on public.financial_goals to authenticated;
create policy goals_select on public.financial_goals for select to authenticated using ((dashboard_id is null and user_id=(select auth.uid())) or public.dashboard_role(dashboard_id) is not null);
create policy goals_insert on public.financial_goals for insert to authenticated with check (user_id=(select auth.uid()) and (dashboard_id is null or public.dashboard_role(dashboard_id) in ('owner','editor')));
create policy goals_update on public.financial_goals for update to authenticated using ((dashboard_id is null and user_id=(select auth.uid())) or public.dashboard_role(dashboard_id) in ('owner','editor')) with check ((dashboard_id is null and user_id=(select auth.uid())) or public.dashboard_role(dashboard_id) in ('owner','editor'));
create policy goals_delete on public.financial_goals for delete to authenticated using ((dashboard_id is null and user_id=(select auth.uid())) or public.dashboard_role(dashboard_id) in ('owner','editor'));
create table public.budget_settings (
 id uuid primary key default gen_random_uuid(),
 user_id uuid not null default auth.uid() references auth.users(id),
 dashboard_id uuid references public.dashboards(id),
 needs numeric(5,2) not null default 50 check (needs between 0 and 100),
 savings numeric(5,2) not null default 10 check (savings between 0 and 100),
 donations numeric(5,2) not null default 10 check (donations between 0 and 100),
 fun numeric(5,2) not null default 10 check (fun between 0 and 100),
 education numeric(5,2) not null default 10 check (education between 0 and 100),
 investment numeric(5,2) not null default 10 check (investment between 0 and 100),
 constraint percentages_total_100 check (needs+savings+donations+fun+education+investment=100)
);
create unique index one_personal_budget on public.budget_settings(user_id) where dashboard_id is null;
create unique index one_shared_budget on public.budget_settings(dashboard_id) where dashboard_id is not null;
alter table public.budget_settings enable row level security;
grant select, insert, update on public.budget_settings to authenticated;
create policy budget_select on public.budget_settings for select to authenticated using ((dashboard_id is null and user_id=(select auth.uid())) or public.dashboard_role(dashboard_id) is not null);
create policy budget_insert on public.budget_settings for insert to authenticated with check (user_id=(select auth.uid()) and (dashboard_id is null or public.dashboard_role(dashboard_id) in ('owner','editor')));
create policy budget_update on public.budget_settings for update to authenticated using ((dashboard_id is null and user_id=(select auth.uid())) or public.dashboard_role(dashboard_id) in ('owner','editor')) with check ((dashboard_id is null and user_id=(select auth.uid())) or public.dashboard_role(dashboard_id) in ('owner','editor'));
create function public.prevent_financial_scope_change() returns trigger language plpgsql set search_path = '' as $$
begin
 if new.user_id is distinct from old.user_id or new.dashboard_id is distinct from old.dashboard_id then
   raise exception 'No se puede cambiar el propietario ni el espacio del registro';
 end if;
 return new;
end $$;
create trigger goals_immutable_scope before update on public.financial_goals for each row execute function public.prevent_financial_scope_change();
create trigger budget_immutable_scope before update on public.budget_settings for each row execute function public.prevent_financial_scope_change();
alter table public.movements add column budget_bucket text check (budget_bucket is null or (kind='ingreso' and budget_bucket in ('Necesidades','Ahorro','Donaciones','Diversión','Educación','Inversión')));
commit;

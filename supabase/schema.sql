create table if not exists public.movements (
  id bigint generated always as identity primary key,
  user_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
  kind text not null check (kind in ('ingreso', 'gasto')),
  description text not null check (length(trim(description)) between 1 and 120),
  category text not null check (length(trim(category)) between 1 and 60),
  amount numeric(14,2) not null check (amount > 0),
  occurred_on date not null,
  created_at timestamptz not null default now()
);
alter table public.movements enable row level security;
grant usage on schema public to authenticated;
grant select, insert, update, delete on public.movements to authenticated;
grant usage, select on sequence public.movements_id_seq to authenticated;
create policy "movements_select_own" on public.movements for select to authenticated using ((select auth.uid()) = user_id);
create policy "movements_insert_own" on public.movements for insert to authenticated with check ((select auth.uid()) = user_id);
create policy "movements_update_own" on public.movements for update to authenticated using ((select auth.uid()) = user_id) with check ((select auth.uid()) = user_id);
create policy "movements_delete_own" on public.movements for delete to authenticated using ((select auth.uid()) = user_id);
create index if not exists movements_user_date_idx on public.movements(user_id, occurred_on desc);

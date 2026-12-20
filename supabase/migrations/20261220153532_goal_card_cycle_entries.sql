begin;

-- Card ledger entries affect the card balance only; they are not budget movements.
create table public.goal_card_entries (
  id uuid primary key,
  card_id uuid not null references public.credit_cards(id) on delete cascade,
  kind text not null check (kind in ('credit','charge','opening')),
  amount numeric not null check (amount > 0 and amount <= 999999999999.99 and amount = round(amount, 2)),
  occurred_on date not null check (occurred_on >= date '1900-01-01' and occurred_on <= date '9999-12-31'),
  note text not null default '' check (char_length(note) <= 120)
);
create index goal_card_entries_card_date_idx on public.goal_card_entries(card_id, occurred_on desc, id desc);
alter table public.goal_card_entries enable row level security;
revoke all on public.goal_card_entries from public, anon, authenticated;
grant select, delete, insert (id,card_id,kind,amount,occurred_on,note), update (kind,amount,occurred_on,note)
  on public.goal_card_entries to authenticated;

-- Visibility follows the same RLS as the parent credit card.
create policy goal_card_entries_read on public.goal_card_entries for select to authenticated
  using (exists (select 1 from public.credit_cards c where c.id = goal_card_entries.card_id));

create policy goal_card_entries_add on public.goal_card_entries for insert to authenticated
  with check (exists (select 1 from public.credit_cards c where c.id = goal_card_entries.card_id and (
    (c.dashboard_id is null and c.user_id = (select auth.uid()))
    or public.dashboard_role(c.dashboard_id) in ('owner','editor')
  )));

-- Keep write access separate from SELECT so shared viewers cannot change the ledger.
create policy goal_card_entries_edit on public.goal_card_entries for update to authenticated
  using (exists (select 1 from public.credit_cards c where c.id = goal_card_entries.card_id and (
    (c.dashboard_id is null and c.user_id = (select auth.uid()))
    or public.dashboard_role(c.dashboard_id) in ('owner','editor')
  )))
  with check (exists (select 1 from public.credit_cards c where c.id = goal_card_entries.card_id and (
    (c.dashboard_id is null and c.user_id = (select auth.uid()))
    or public.dashboard_role(c.dashboard_id) in ('owner','editor')
  )));

create policy goal_card_entries_delete on public.goal_card_entries for delete to authenticated
  using (exists (select 1 from public.credit_cards c where c.id = goal_card_entries.card_id and (
    (c.dashboard_id is null and c.user_id = (select auth.uid()))
    or public.dashboard_role(c.dashboard_id) in ('owner','editor')
  )));

commit;

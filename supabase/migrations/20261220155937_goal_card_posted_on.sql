begin;

alter table public.movements add column card_posted_on date;
alter table public.movements add constraint goal_movement_card_posting_valid check (
  card_posted_on is null or (
    card_id is not null and kind = 'gasto' and isfinite(card_posted_on) and card_posted_on >= occurred_on
    and card_posted_on <= date '9999-12-31'
  )
);
grant select (card_posted_on), update (card_posted_on) on public.movements to authenticated;

create function goal_movement_private.reset_card_posted_on()
returns trigger language plpgsql security invoker set search_path = '' as $$
begin
  if old.card_id is distinct from new.card_id or
     (old.occurred_on is distinct from new.occurred_on and new.card_posted_on < new.occurred_on) then
    new.card_posted_on := null;
  end if;
  return new;
end;
$$;
revoke all on function goal_movement_private.reset_card_posted_on() from public, anon, authenticated;
create trigger goal_reset_card_posted_on before update of card_id, occurred_on on public.movements
  for each row execute function goal_movement_private.reset_card_posted_on();

create function public.goal_set_card_posted_on(p_id bigint, p_dashboard_id uuid, p_card_id uuid, p_posted_on date)
returns boolean language plpgsql security invoker set search_path = '' as $$
declare
  purchased_on date;
begin
  if auth.uid() is null then
    raise sqlstate 'PT401' using message = 'Inicia sesión para continuar.';
  end if;
  if p_posted_on is not null and (not pg_catalog.isfinite(p_posted_on)
     or p_posted_on > (pg_catalog.now() at time zone 'America/Guayaquil')::date) then
    raise sqlstate 'PT422' using message = 'La fecha de contabilización no puede estar en el futuro.';
  end if;

  select occurred_on into purchased_on from public.movements
   where id = p_id and dashboard_id is not distinct from p_dashboard_id and card_id = p_card_id and kind = 'gasto'
     and ((dashboard_id is null and user_id = (select auth.uid()))
          or public.dashboard_role(dashboard_id) in ('owner', 'editor'))
   for update;
  if not found then
    raise sqlstate 'PT404' using message = 'No se encontró el gasto en esta tarjeta.';
  end if;
  if p_posted_on < purchased_on then
    raise sqlstate 'PT422' using message = 'La fecha de contabilización no puede ser anterior a la compra.';
  end if;
  update public.movements set card_posted_on = p_posted_on where id = p_id;
  return true;
end;
$$;
revoke all on function public.goal_set_card_posted_on(bigint,uuid,uuid,date) from public, anon, authenticated;
grant execute on function public.goal_set_card_posted_on(bigint,uuid,uuid,date) to authenticated;

commit;

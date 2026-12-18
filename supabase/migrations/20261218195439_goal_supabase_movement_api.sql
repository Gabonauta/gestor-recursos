-- Mutaciones de movimientos bajo el JWT del usuario. Las políticas RLS existentes
-- autorizan cada fila; estas funciones no pueden cambiar de espacio ni de dueño.
create function public.goal_update_movement(
  p_id bigint, p_dashboard_id uuid, p_kind text, p_description text,
  p_category text, p_amount numeric, p_occurred_on date,
  p_budget_bucket text default null, p_card_id uuid default null
) returns boolean
language plpgsql security invoker set search_path = ''
as $$
begin
  if auth.uid() is null then
    raise sqlstate 'PT401' using message = 'Inicia sesión para continuar.';
  end if;
  if p_kind is null or p_kind not in ('ingreso', 'gasto')
     or p_description is null or pg_catalog.char_length(pg_catalog.btrim(p_description)) not between 1 and 120
     or p_category is null or pg_catalog.char_length(pg_catalog.btrim(p_category)) not between 1 and 60
     or p_amount is null or p_amount <= 0 or p_amount >= 1000000000000
     or pg_catalog.round(p_amount, 2) <> p_amount
     or p_occurred_on is null or not pg_catalog.isfinite(p_occurred_on)
     or (p_budget_bucket is not null and (p_kind <> 'ingreso'
         or p_budget_bucket not in ('Necesidades','Ahorro','Donaciones','Diversión','Educación','Inversión'))) then
    raise sqlstate 'PT422' using message = 'Revisa el monto, la fecha y los campos obligatorios.';
  end if;

  update public.movements
  set kind = p_kind, description = pg_catalog.btrim(p_description),
      category = pg_catalog.btrim(p_category), amount = p_amount,
      occurred_on = p_occurred_on, budget_bucket = p_budget_bucket, card_id = p_card_id
  where id = p_id and dashboard_id is not distinct from p_dashboard_id;
  if not found then
    raise sqlstate 'PT404' using message = 'Movimiento no disponible en este espacio.';
  end if;
  return true;
end
$$;

create function public.goal_delete_movement(p_id bigint, p_dashboard_id uuid)
returns boolean
language plpgsql security invoker set search_path = ''
as $$
begin
  if auth.uid() is null then
    raise sqlstate 'PT401' using message = 'Inicia sesión para continuar.';
  end if;

  delete from public.movements
  where id = p_id and dashboard_id is not distinct from p_dashboard_id;
  if not found then
    raise sqlstate 'PT404' using message = 'Movimiento no disponible en este espacio.';
  end if;
  return true;
end
$$;

revoke all on function public.goal_update_movement(bigint,uuid,text,text,text,numeric,date,text,uuid),
  public.goal_delete_movement(bigint,uuid) from public, anon, authenticated;
grant execute on function public.goal_update_movement(bigint,uuid,text,text,text,numeric,date,text,uuid),
  public.goal_delete_movement(bigint,uuid) to authenticated;

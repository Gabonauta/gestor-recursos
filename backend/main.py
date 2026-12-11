"""API de movimientos: valida entradas y delega autorización a Supabase RLS."""
import os
from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import RFC_4122, UUID

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

SUPABASE_URL = os.environ.get('SUPABASE_URL', '').rstrip('/')
SUPABASE_KEY = os.environ.get('SUPABASE_PUBLISHABLE_KEY', '')
ALLOWED_ORIGINS = [x.strip() for x in os.environ.get('ALLOWED_ORIGINS', 'http://localhost:8000').split(',') if x.strip()]
app = FastAPI(title='Gestor de recursos API')
app.add_middleware(CORSMiddleware, allow_origins=ALLOWED_ORIGINS, allow_methods=['GET','POST','PATCH','DELETE'], allow_headers=['Authorization','Content-Type','Idempotency-Key'])

class Movement(BaseModel):
    kind: Literal['ingreso', 'gasto']
    description: str = Field(min_length=1, max_length=120)
    category: str = Field(min_length=1, max_length=60)
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    occurred_on: date
    dashboard_id: UUID | None = None
    budget_bucket: Literal['Necesidades', 'Ahorro', 'Donaciones', 'Diversión', 'Educación', 'Inversión'] | None = None

class SupabaseRepository:
    """Forward user's JWT; never use a privileged server key."""
    def __init__(self, token: str):
        if not SUPABASE_URL or not SUPABASE_KEY:
            raise HTTPException(503, 'Configura SUPABASE_URL y SUPABASE_PUBLISHABLE_KEY.')
        self.headers = {'apikey': SUPABASE_KEY, 'Authorization': token, 'Content-Type': 'application/json', 'Prefer': 'return=representation'}

    async def request(self, method: str, path: str, **kwargs):
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                result = await client.request(method, f'{SUPABASE_URL}/rest/v1/{path}', headers=self.headers, **kwargs)
        except httpx.RequestError:
            raise HTTPException(502, 'No se pudo conectar con Supabase.')
        if result.is_error:
            raise HTTPException(result.status_code, 'La operación fue rechazada. Verifica tu sesión y los permisos.')
        return result.json() if result.content else None

def repository(authorization: str = Header(default='')):
    if not authorization.startswith('Bearer ') or len(authorization) <= 7:
        raise HTTPException(401, 'Inicia sesión para continuar.')
    return SupabaseRepository(authorization)

@app.get('/health')
def health():
    return {'status': 'ok'}

@app.get('/movements')
async def list_movements(dashboard_id: UUID | None = None, repo: SupabaseRepository = Depends(repository)):
    scope = f'eq.{dashboard_id}' if dashboard_id else 'is.null'
    return await repo.request('GET', 'movements', params={'select': '*', 'dashboard_id': scope, 'order': 'occurred_on.desc,created_at.desc'})

@app.post('/movements', status_code=201)
async def create_movement(
    movement: Movement,
    repo: SupabaseRepository = Depends(repository),
    idempotency_key: UUID | None = Header(default=None, alias='Idempotency-Key'),
):
    payload = movement.model_dump(mode='json')
    if idempotency_key is None:
        return await repo.request('POST', 'movements', json=payload)
    if idempotency_key.version != 4 or idempotency_key.variant != RFC_4122:
        raise HTTPException(422, 'Identificador de intento inválido.')
    args = {'p_key': str(idempotency_key), **{f'p_{name}': value for name, value in payload.items()}}
    try:
        return await repo.request('POST', 'rpc/create_movement_once', json=args)
    except HTTPException as exc:
        if exc.status_code == 409:
            raise HTTPException(409, 'Este intento ya se usó para un movimiento distinto.') from exc
        if exc.status_code == 410:
            raise HTTPException(410, 'El movimiento se guardó antes, pero ya no está disponible.') from exc
        raise

@app.patch('/movements/{movement_id}')
async def update_movement(movement_id: int, movement: Movement, repo: SupabaseRepository = Depends(repository)):
    rows = await repo.request('PATCH', 'movements', params={'id': f'eq.{movement_id}'}, json=movement.model_dump(mode='json'))
    if not rows: raise HTTPException(404, 'Movimiento no encontrado.')
    return rows

@app.delete('/movements/{movement_id}', status_code=204)
async def delete_movement(movement_id: int, repo: SupabaseRepository = Depends(repository)):
    rows = await repo.request('DELETE', 'movements', params={'id': f'eq.{movement_id}'})
    if not rows: raise HTTPException(404, 'Movimiento no encontrado.')
    return Response(status_code=204)

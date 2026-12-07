"""Interfaz Python ejecutada en el navegador mediante PyScript."""
import asyncio
import json
from datetime import date
from decimal import Decimal
from html import escape
from js import document, sessionStorage, window
from pyodide.ffi import create_proxy
from pyodide.http import pyfetch


def element(name): return document.getElementById(name)
def show(name, visible=True): element(name).classList.toggle('hidden', not visible)
def notice(message='', error=False):
    element('notice').textContent = message
    element('notice').classList.toggle('error', error)
    show('notice', bool(message))

class HttpClient:
    async def request(self, url, method='GET', headers=None, body=None):
        args = {'method': method, 'headers': headers or {}}
        if body is not None: args['body'] = json.dumps(body)
        response = await pyfetch(url, **args)
        text = await response.string()
        data = json.loads(text) if text else None
        if not response.ok:
            message = data.get('msg', data.get('error_description', data.get('detail', 'No se pudo completar la operación.'))) if isinstance(data, dict) else 'No se pudo completar la operación.'
            raise ValueError(str(message))
        return data

class AuthService:
    def __init__(self, http, config): self.http, self.config = http, config
    async def login(self, email, password, signup=False):
        path = '/auth/v1/signup' if signup else '/auth/v1/token?grant_type=password'
        return await self.http.request(self.config['supabase_url'].rstrip('/') + path, 'POST', {'apikey': self.config['supabase_publishable_key'], 'Content-Type':'application/json'}, {'email':email,'password':password})

class MovementRepository:
    def __init__(self, http, config): self.http, self.config = http, config
    async def request(self, path='', method='GET', body=None):
        token = sessionStorage.getItem('claro_token')
        return await self.http.request(self.config['api_url'].rstrip('/') + '/movements' + path, method, {'Authorization': 'Bearer ' + str(token), 'Content-Type':'application/json'}, body)

class Application:
    def __init__(self, config):
        http = HttpClient()
        self.auth = AuthService(http, config)
        self.repo = MovementRepository(http, config)
        self.movements = []
        self.edit_id = None
        self.proxies = []
    def bind(self, name, event, callback):
        def invoke(e):
            e.preventDefault()
            asyncio.ensure_future(self.safe(callback, e))
        proxy = create_proxy(invoke)
        self.proxies.append(proxy)
        element(name).addEventListener(event, proxy)
    async def safe(self, callback, event):
        try: await callback(event)
        except Exception as exc: notice(str(exc), True)
    async def start(self):
        for name, event, callback in [('auth-form','submit',self.login),('signup','click',self.signup),('logout','click',self.logout),('movement-form','submit',self.save),('cancel','click',self.cancel),('filter','change',self.render),('month','change',self.render),('rows','click',self.row_action)]: self.bind(name,event,callback)
        element('date').value = date.today().isoformat()
        element('month').value = date.today().isoformat()[:7]
        if sessionStorage.getItem('claro_token'):
            try:
                await self.load()
                self.authenticated(True)
            except Exception:
                sessionStorage.removeItem('claro_token')
                self.authenticated(False)
                notice('La sesión expiró o la API no está disponible. Vuelve a iniciar sesión.', True)
        else:
            self.authenticated(False)
            notice('')
    def authenticated(self, value):
        show('auth', not value); show('app', value); show('logout', value)
    async def do_auth(self, signup=False):
        email, password = element('email').value.strip(), element('password').value
        if not email or len(password) < 6: raise ValueError('Introduce tu correo y una contraseña de al menos 6 caracteres.')
        data = await self.auth.login(email,password,signup)
        token = data.get('access_token')
        if not token:
            notice('Revisa tu correo y confirma tu cuenta antes de iniciar sesión.')
            return
        sessionStorage.setItem('claro_token', token)
        try: await self.load()
        except Exception:
            sessionStorage.removeItem('claro_token')
            raise
        self.authenticated(True); element('password').value=''; notice('')
    async def login(self, event): await self.do_auth()
    async def signup(self, event): await self.do_auth(True)
    async def logout(self, event):
        sessionStorage.removeItem('claro_token'); self.movements=[]; self.authenticated(False); notice('Sesión cerrada.')
    async def load(self):
        self.movements = await self.repo.request()
        await self.render(None)
    async def render(self, event):
        month, kind = element('month').value, element('filter').value
        selected = [m for m in self.movements if not month or m['occurred_on'][:7] == month]
        income = sum((Decimal(str(m['amount'])) for m in selected if m['kind']=='ingreso'), Decimal('0'))
        expenses = sum((Decimal(str(m['amount'])) for m in selected if m['kind']=='gasto'), Decimal('0'))
        for name, value in [('balance', income-expenses),('income', income),('expenses', expenses)]: element(name).textContent=f'${value:,.2f}'
        shown = [m for m in selected if kind=='todos' or m['kind']==kind]
        rows=[]
        for m in shown:
            positive = m['kind']=='ingreso'
            rows.append(f"<tr><td>{escape(m['description'])}</td><td><span class='tag'>{escape(m['category'])}</span></td><td>{escape(m['occurred_on'])}</td><td class={'positive' if positive else 'negative'}>{'+' if positive else '−'} ${Decimal(str(m['amount'])):,.2f}</td><td><button type='button' data-action='edit' data-id='{int(m['id'])}'>Editar</button><button type='button' data-action='delete' data-id='{int(m['id'])}'>Eliminar</button></td></tr>")
        element('rows').innerHTML=''.join(rows); show('empty',not shown)
    async def save(self, event):
        description, category = element('description').value.strip(), element('category').value.strip()
        if not description or not category: raise ValueError('Completa la descripción y la categoría.')
        payload={'kind':element('kind').value,'description':description,'category':category,'amount':element('amount').value,'occurred_on':element('date').value}
        await self.repo.request('/'+str(self.edit_id) if self.edit_id else '', 'PATCH' if self.edit_id else 'POST', payload)
        await self.cancel(None); await self.load(); notice('Movimiento guardado correctamente.')
    async def cancel(self,event):
        self.edit_id=None; element('movement-form').reset(); element('date').value=date.today().isoformat(); element('form-title').textContent='Nuevo movimiento'; element('save').textContent='+   Guardar movimiento'; show('cancel',False)
    async def row_action(self,event):
        target=event.target
        action=target.getAttribute('data-action')
        if not action: return
        mid=int(target.getAttribute('data-id'))
        item=next((m for m in self.movements if int(m['id'])==mid),None)
        if not item: return
        if action=='delete':
            if not window.confirm('¿Deseas eliminar este movimiento?'): return
            await self.repo.request('/'+str(mid),'DELETE'); await self.load(); notice('Movimiento eliminado.')
        elif action=='edit':
            self.edit_id=mid
            for field,key in [('kind','kind'),('description','description'),('category','category'),('amount','amount'),('date','occurred_on')]: element(field).value=str(item[key])
            element('form-title').textContent='Editar movimiento'; element('save').textContent='Guardar cambios'; show('cancel',True)

async def main():
    try:
        config=await HttpClient().request('config.json')
        if not all(config.get(k) for k in ('supabase_url','supabase_publishable_key','api_url')):
            notice('Configura Supabase y la URL de la API en frontend/config.json para comenzar.',True); return
        app=Application(config)
        window.claro_app = 'ready'
        # Preserve Python event handlers for the lifetime of the page.
        globals()['application']=app
        await app.start()
    except Exception as exc: notice('No se pudo iniciar la aplicación: '+str(exc),True)

asyncio.ensure_future(main())

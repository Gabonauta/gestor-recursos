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
            message = data.get('msg', data.get('error_description', data.get('message', data.get('detail', 'No se pudo completar la operación.')))) if isinstance(data, dict) else 'No se pudo completar la operación.'
            raise ValueError(str(message))
        return data

class AuthService:
    def __init__(self, http, config): self.http, self.config = http, config
    async def login(self, email, password, signup=False):
        path = '/auth/v1/signup' if signup else '/auth/v1/token?grant_type=password'
        return await self.http.request(self.config['supabase_url'].rstrip('/') + path, 'POST', {'apikey': self.config['supabase_publishable_key'], 'Content-Type':'application/json'}, {'email':email,'password':password})

class MovementRepository:
    def __init__(self, http, config): self.http, self.config = http, config
    async def request(self, path='', method='GET', body=None, dashboard_id=None):
        token = sessionStorage.getItem('claro_token')
        suffix = ('?dashboard_id=' + dashboard_id) if dashboard_id else ''
        return await self.http.request(self.config['api_url'].rstrip('/') + '/movements' + path + suffix, method, {'Authorization': 'Bearer ' + str(token), 'Content-Type':'application/json'}, body)

class DashboardRepository:
    def __init__(self, http, config): self.http, self.config = http, config
    async def rpc(self, function, body):
        headers = {'apikey': self.config['supabase_publishable_key'], 'Authorization': 'Bearer ' + str(sessionStorage.getItem('claro_token')), 'Content-Type': 'application/json'}
        return await self.http.request(self.config['supabase_url'].rstrip('/') + '/rest/v1/rpc/' + function, 'POST', headers, body)

BUDGET_GROUPS = (
    ('Necesidades', Decimal('0.50'), ('alimentacion','medicinas','medicina','salud','hogar','transporte','servicios basicos','necesidades')),
    ('Ahorro', Decimal('0.10'), ('ahorro',)),
    ('Donaciones', Decimal('0.10'), ('donacion','donaciones')),
    ('Diversión', Decimal('0.10'), ('diversion','entretenimiento','ocio')),
    ('Educación', Decimal('0.10'), ('educacion',)),
    ('Inversión', Decimal('0.10'), ('inversion','inversiones')),
)

def normalize_category(value):
    import unicodedata
    return ''.join(c for c in unicodedata.normalize('NFKD', value.strip().casefold()) if not unicodedata.combining(c))

def budget_summary(movements):
    income = sum((Decimal(str(m['amount'])) for m in movements if m['kind'] == 'ingreso'), Decimal('0'))
    totals = {name: Decimal('0') for name, _, _ in BUDGET_GROUPS}
    unclassified = Decimal('0')
    for movement in movements:
        if movement['kind'] != 'gasto': continue
        category = normalize_category(movement['category'])
        group = next((name for name, _, aliases in BUDGET_GROUPS if category in aliases), None)
        if group: totals[group] += Decimal(str(movement['amount']))
        else: unclassified += Decimal(str(movement['amount']))
    return income, totals, unclassified

class Application:
    def __init__(self, config):
        http = HttpClient()
        self.auth = AuthService(http, config)
        self.repo = MovementRepository(http, config)
        self.dashboards = DashboardRepository(http, config)
        self.dashboard_list = []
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
        for name, event, callback in [('auth-form','submit',self.login),('signup','click',self.signup),('logout','click',self.logout),('movement-form','submit',self.save),('cancel','click',self.cancel),('filter','change',self.render),('month','change',self.render),('rows','click',self.row_action),('dashboard','change',self.change_dashboard),('create-dashboard','click',self.create_dashboard),('add-member','click',self.add_member)]: self.bind(name,event,callback)
        element('date').value = date.today().isoformat()
        element('month').value = date.today().isoformat()[:7]
        if sessionStorage.getItem('claro_token'):
            try:
                await self.load_dashboards()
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
        try:
            await self.load_dashboards()
            await self.load()
        except Exception:
            sessionStorage.removeItem('claro_token')
            raise
        self.authenticated(True); element('password').value=''; notice('')
    async def login(self, event): await self.do_auth()
    async def signup(self, event): await self.do_auth(True)
    async def logout(self, event):
        sessionStorage.removeItem('claro_token'); self.movements=[]; self.authenticated(False); notice('Sesión cerrada.')
    async def load_dashboards(self, selected=''):
        self.dashboard_list = await self.dashboards.rpc('list_my_dashboards', {})
        options = ["<option value=''>Personal</option>"]
        for dashboard in self.dashboard_list:
            options.append(f"<option value='{escape(dashboard['id'], quote=True)}'>{escape(dashboard['name'])}</option>")
        element('dashboard').innerHTML = ''.join(options)
        element('dashboard').value = selected
        self.apply_dashboard_role()
    def apply_dashboard_role(self):
        did = element('dashboard').value
        entry = next((d for d in self.dashboard_list if d['id'] == did), None)
        show('share-area', bool(entry and entry['role'] == 'owner'))
        show('movement-form', not entry or entry['role'] != 'viewer')
        return entry
    async def change_dashboard(self, event):
        await self.cancel(None)
        self.apply_dashboard_role()
        await self.load()
    async def create_dashboard(self, event):
        name = element('dashboard-name').value.strip()
        if not name: raise ValueError('Escribe un nombre para el espacio.')
        did = await self.dashboards.rpc('create_dashboard', {'dashboard_name':name})
        element('dashboard-name').value = ''
        await self.load_dashboards(did)
        await self.load()
        notice('Espacio compartido creado. Agrega a otra persona con su correo.')
    async def add_member(self, event):
        email = element('member-email').value.strip()
        if not email or '@' not in email: raise ValueError('Introduce un correo válido.')
        await self.dashboards.rpc('add_dashboard_member', {'did': element('dashboard').value, 'member_email':email, 'member_role':element('member-role').value})
        element('member-email').value = ''
        notice('Persona agregada al espacio. Aparecerá al iniciar sesión o recargar la página.')
    async def load(self):
        self.movements = await self.repo.request(dashboard_id=element('dashboard').value)
        await self.render(None)
    async def render(self, event):
        month, kind = element('month').value, element('filter').value
        selected = [m for m in self.movements if not month or m['occurred_on'][:7] == month]
        income = sum((Decimal(str(m['amount'])) for m in selected if m['kind']=='ingreso'), Decimal('0'))
        expenses = sum((Decimal(str(m['amount'])) for m in selected if m['kind']=='gasto'), Decimal('0'))
        for name, value in [('balance', income-expenses),('income', income),('expenses', expenses)]: element(name).textContent=f'${value:,.2f}'
        self.render_budget(selected)
        shown = [m for m in selected if kind=='todos' or m['kind']==kind]
        rows=[]
        entry = self.apply_dashboard_role()
        can_edit = not entry or entry['role'] != 'viewer'
        for m in shown:
            positive = m['kind']=='ingreso'
            actions = f"<button type='button' data-action='edit' data-id='{int(m['id'])}'>Editar</button><button type='button' data-action='delete' data-id='{int(m['id'])}'>Eliminar</button>" if can_edit else ""
            rows.append(f"<tr><td>{escape(m['description'])}</td><td><span class='tag'>{escape(m['category'])}</span></td><td>{escape(m['occurred_on'])}</td><td class={'positive' if positive else 'negative'}>{'+' if positive else '−'} ${Decimal(str(m['amount'])):,.2f}</td><td>{actions}</td></tr>")
        element('rows').innerHTML=''.join(rows); show('empty',not shown)
    def render_budget(self, movements):
        income, totals, unclassified = budget_summary(movements)
        cards = []
        over_names = []
        near_names = []
        for index, (name, fraction, _) in enumerate(BUDGET_GROUPS, 1):
            limit = income * fraction
            used = totals[name]
            remaining = limit - used
            ratio = used / limit if limit > 0 else (Decimal('2') if used > 0 else Decimal('0'))
            progress = min(float(ratio * 100), 100)
            if used > limit:
                level, label = 'over', 'Límite superado'
                over_names.append(name)
            elif limit > 0 and ratio >= Decimal('0.8'):
                level, label = 'near', 'Cerca del límite'
                near_names.append(name)
            elif limit <= 0:
                level, label = 'empty', 'Registra ingresos'
            else:
                level, label = 'good', 'Con margen'
            cards.append(f"<article class='budget-card category-{index} {level}'><div class='budget-head'><strong>{escape(name)}</strong><span>{int(fraction * 100)} %</span></div><div class='budget-amount'>${limit:,.2f}</div><div class='budget-caption'>Tope según ingresos del período</div><div class='budget-track'><div style='width:{progress:.1f}%'></div></div><div class='budget-details'><span>Registrado ${used:,.2f}</span><span>{'Excedido' if remaining < 0 else 'Disponible'} ${abs(remaining):,.2f}</span></div><div class='budget-status {level}'><span aria-hidden='true'>●</span> {label}</div></article>")
        element('budget-cards').innerHTML = ''.join(cards)
        alert = element('budget-alert')
        show('budget-alert', bool(over_names or near_names))
        alert.classList.toggle('is-over', bool(over_names))
        alert.classList.toggle('is-near', not over_names and bool(near_names))
        parts = []
        if over_names: parts.append('Estás gastando por encima del límite en: ' + ', '.join(over_names) + '.')
        if near_names: parts.append('Te acercas al límite en: ' + ', '.join(near_names) + '.')
        alert.textContent = ' '.join(parts)
        show('budget-unclassified', unclassified > 0)
        element('budget-unclassified').textContent = f'Hay ${unclassified:,.2f} en gastos sin clasificar. Edita su categoría para incluirlos en el plan.' if unclassified else ''

    async def save(self, event):
        description, category = element('description').value.strip(), element('category').value.strip()
        if not description or not category: raise ValueError('Completa la descripción y la categoría.')
        payload={'kind':element('kind').value,'description':description,'category':category,'amount':element('amount').value,'occurred_on':element('date').value,'dashboard_id':element('dashboard').value or None}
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
            category = item['category']
            select = element('category')
            if not any(str(option.value) == category for option in select.options):
                option = document.createElement('option')
                option.value = category
                option.textContent = category + ' (categoría anterior)'
                select.appendChild(option)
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

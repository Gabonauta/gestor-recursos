"""Interfaz Python ejecutada en el navegador mediante PyScript."""
import asyncio
import json
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP, ROUND_UP
from html import escape
from hashlib import sha256
from time import time
from uuid import uuid4
from js import AbortController, Object, document, localStorage, window
from pyodide.ffi import create_proxy, to_js
from pyodide.http import pyfetch


def element(name): return document.getElementById(name)
def show(name, visible=True): element(name).classList.toggle('hidden', not visible)
def reveal_form(title):
    heading = element(title)
    heading.focus(to_js({'preventScroll': True}, dict_converter=Object.fromEntries))
    behavior = 'auto' if window.matchMedia('(prefers-reduced-motion: reduce)').matches else 'smooth'
    heading.scrollIntoView(to_js({'behavior': behavior, 'block': 'start'}, dict_converter=Object.fromEntries))

def notice(message='', error=False):
    element('notice').textContent = message
    element('notice').classList.toggle('error', error)
    show('notice', bool(message))

def progress(message=''):
    element('progress-text').textContent = message
    show('app-progress', bool(message))


class RequestError(ValueError):
    def __init__(self, message, *, status=None, code=None):
        super().__init__(message)
        self.status, self.code = status, code


def connection_error():
    if not window.navigator.onLine:
        return RequestError('No tienes conexión a internet. Conéctate y vuelve a intentar.')
    return RequestError('No pudimos conectar con el servicio. Revisa tu conexión y vuelve a intentar.')


class HttpClient:
    async def request(self, url, method='GET', headers=None, body=None):
        if not window.navigator.onLine:
            raise connection_error()
        controller = AbortController.new()
        args = {'method': method, 'headers': headers or {}, 'signal': controller.signal}
        if body is not None: args['body'] = json.dumps(body)

        async def read():
            response = await pyfetch(url, **args)
            return response, await response.string()

        try:
            response, text = await asyncio.wait_for(read(), timeout=25)
        except TimeoutError:
            raise RequestError('El servicio tardó demasiado en responder. Vuelve a intentar.') from None
        except asyncio.CancelledError:
            raise
        except Exception:
            raise connection_error() from None
        finally:
            controller.abort()

        status = response.status
        if status == 429:
            raise RequestError('Demasiados intentos. Espera un momento antes de volver a intentar.', status=status)
        if status >= 500:
            raise RequestError('El servicio no está disponible en este momento. Vuelve a intentar en unos minutos.', status=status)

        try:
            data = json.loads(text) if text else None
        except ValueError:
            raise RequestError('El servicio devolvió una respuesta inesperada. Vuelve a intentar.', status=status) from None
        if not response.ok:
            details = data if isinstance(data, dict) else {}
            message = next((details[key] for key in ('msg', 'error_description', 'message', 'detail') if details.get(key)), 'No se pudo completar la operación.')
            raise RequestError(str(message), status=status, code=details.get('error_code') or details.get('code'))
        return data

SESSION_KEY = 'goal.gestor-recursos.auth.v1'
INVALID_REFRESH = {
    'refresh_token_not_found', 'refresh_token_already_used', 'session_not_found',
    'session_expired', 'user_not_found', 'user_banned', 'invalid_grant',
}


class AuthService:
    def __init__(self, http, config):
        self.http, self.config = http, config
        self.lock = asyncio.Lock()
        self.scope = None
        self.on_end = lambda: None
        self.on_token = lambda token: None

    def saved(self):
        try:
            return json.loads(str(localStorage.getItem(SESSION_KEY) or 'null'))
        except ValueError:
            return None

    def session(self):
        record = self.saved()
        if not isinstance(record, dict) or not all(record.get(key) for key in
                ('id', 'access_token', 'refresh_token', 'expires_at')):
            return None
        return record if self.scope in (None, record['id']) else None

    def retain(self, data, scope):
        try:
            record = {'id': scope, 'access_token': data['access_token'],
                      'refresh_token': data['refresh_token'],
                      'expires_at': int(data.get('expires_at') or (time() + int(data['expires_in'])))}
            if not all(isinstance(record[key], str) and record[key]
                       for key in ('access_token', 'refresh_token')):
                raise ValueError
        except (AttributeError, TypeError, KeyError, ValueError):
            raise ValueError('El servicio no devolvió una sesión válida. Vuelve a intentar.') from None
        try:
            localStorage.setItem(SESSION_KEY, json.dumps(record))
        except Exception:
            raise ValueError('El navegador no permitió guardar la sesión. Revisa los permisos de almacenamiento de Goal.') from None
        self.scope = scope
        self.on_token(record['access_token'])
        return record['access_token']

    def forget(self):
        record = self.session()
        if record:
            localStorage.removeItem(SESSION_KEY)
        self.scope = None
        return record

    async def auth_request(self, path, body=None, token=None):
        headers = {'apikey': self.config['supabase_publishable_key'], 'Content-Type': 'application/json'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        return await self.http.request(self.config['supabase_url'].rstrip('/') + '/auth/v1/' + path,
                                       'POST', headers, body)

    async def login(self, email, password):
        try:
            return await self.auth_request('token?grant_type=password', {'email': email, 'password': password})
        except RequestError as exc:
            if exc.code == 'invalid_credentials':
                raise ValueError('El correo o la contraseña no son correctos.') from None
            if exc.code == 'email_not_confirmed':
                raise ValueError('Confirma tu correo antes de iniciar sesión.') from None
            raise

    async def access_token(self):
        record = self.session()
        if not record:
            raise ValueError('Inicia sesión para continuar.')
        self.scope = record['id']
        if record['expires_at'] > time() + 60:
            return record['access_token']

        async def refresh(_lock=None):
            latest = self.session()
            if not latest:
                raise ValueError('Inicia sesión para continuar.')
            if latest['expires_at'] > time() + 60:
                return latest['access_token']
            try:
                data = await self.auth_request('token?grant_type=refresh_token',
                                               {'refresh_token': latest['refresh_token']})
            except RequestError as exc:
                # Network errors and rate limits must not discard credentials.
                if exc.code not in INVALID_REFRESH:
                    raise
                if self.session() == latest:
                    self.forget()
                    self.on_end()
                raise ValueError('Tu sesión expiró. Vuelve a iniciar sesión.') from None
            if self.session() != latest:
                raise ValueError('La sesión cambió. Vuelve a abrir Goal.')
            return self.retain(data, latest['id'])

        # Supabase rotates refresh tokens. Serialize refresh across installed app and tabs.
        browser_locks = getattr(window.navigator, 'locks', None)
        if browser_locks:
            failure = None
            task = None
            controller = AbortController.new()

            async def under_lock(lock):
                nonlocal failure, task
                try:
                    task = asyncio.create_task(refresh(lock))
                    return await task
                except Exception as exc:
                    # Keep the Python exception type outside the JS Promise.
                    failure = exc
                    return None

            callback = create_proxy(under_lock)
            options = to_js({'signal': controller.signal}, dict_converter=Object.fromEntries)
            try:
                token = await browser_locks.request(SESSION_KEY, options, callback)
                if failure:
                    raise failure
                return str(token)
            finally:
                controller.abort()
                if task and not task.done():
                    task.cancel()
                callback.destroy()
        async with self.lock:
            return await refresh()

    async def revoke(self, record):
        if record and record['expires_at'] > time():
            try:
                await self.auth_request('logout?scope=local', token=record['access_token'])
            except RequestError:
                pass

class MovementIntentKeys:
    """Retain only request IDs and fingerprints, never the form contents."""

    STORAGE = 'goal.gestor-recursos.movement-intents.v1'
    MAX_AGE = 7 * 86400
    MAX_ITEMS = 32

    def __init__(self):
        self.memory = {}
        self.storage_failed = False

    def read(self):
        if not self.storage_failed:
            try:
                stored = json.loads(str(localStorage.getItem(self.STORAGE) or '{}'))
                if isinstance(stored, dict):
                    self.memory = stored
            except Exception:
                self.storage_failed = True
        cutoff = time() - self.MAX_AGE
        return {k: v for k, v in self.memory.items()
                if isinstance(v, list) and len(v) == 2 and isinstance(v[1], (int, float)) and v[1] > cutoff}

    def write(self, entries):
        self.memory = dict(sorted(entries.items(), key=lambda item: item[1][1])[-self.MAX_ITEMS:])
        try:
            localStorage.setItem(self.STORAGE, json.dumps(self.memory))
            self.storage_failed = False
        except Exception:
            self.storage_failed = True

    def obtain(self, scope, payload):
        normalized = dict(payload)
        normalized['amount'] = format(Decimal(str(payload['amount'])).normalize(), 'f')
        normalized.setdefault('budget_bucket', None)
        data = json.dumps([scope, normalized], sort_keys=True, ensure_ascii=False)
        fingerprint = sha256(data.encode()).hexdigest()
        entries = self.read()
        if fingerprint not in entries:
            entries[fingerprint] = [str(uuid4()), time()]
            self.write(entries)
        return fingerprint, entries[fingerprint][0]

    def complete(self, fingerprint, key):
        entries = self.read()
        if fingerprint in entries and entries[fingerprint][0] == key:
            del entries[fingerprint]
        self.write(entries)


async def list_pages(http, url, headers):
    rows, size = [], 500
    while True:
        page = await http.request(f'{url}&limit={size}&offset={len(rows)}', headers=headers)
        rows.extend(page)
        if len(page) < size:
            return rows


def cutoff_in_month(reference, cutoff_day):
    return reference.replace(day=min(cutoff_day, monthrange(reference.year, reference.month)[1]))


def cutoff_for_day(day, cutoff_day):
    current = cutoff_in_month(day, cutoff_day)
    if day <= current:
        return current
    return cutoff_in_month(day.replace(day=28) + timedelta(days=4), cutoff_day)


def card_period(close, cutoff_day):
    previous = cutoff_in_month(close.replace(day=1) - timedelta(days=1), cutoff_day)
    return previous + timedelta(days=1), close


def card_cycle_totals(rows, start, end):
    totals = dict.fromkeys(('previous', 'purchase', 'charge', 'opening', 'credit'), Decimal('0'))
    detail = []
    for row in rows:
        day, kind, amount = row['day'], row['kind'], row['amount']
        if day > end:
            continue
        if day < start:
            totals['previous'] += -amount if kind == 'credit' else amount
        else:
            totals[kind] += amount
            detail.append(row)
    totals['balance'] = totals['previous'] + totals['purchase'] + totals['charge'] + totals['opening'] - totals['credit']
    return totals, sorted(detail, key=lambda row: row['day'], reverse=True)


CARD_ENTRY_LABELS = {'purchase': 'Compra', 'credit': 'Pago o crédito', 'charge': 'Cargo adicional', 'opening': 'Saldo anterior'}


class CardEntriesRepository:
    def __init__(self, repo):
        self.repo = repo

    async def list(self, cards):
        if not cards:
            return []
        headers = await self.repo.headers()
        ids = ','.join(str(c['id']) for c in cards)
        return await list_pages(self.repo.http, self.repo.base + 'goal_card_entries?select=id,card_id,kind,amount,occurred_on,note&order=occurred_on.desc,id.desc&card_id=in.(' + ids + ')', headers)

    async def write(self, card_id, entry_id, method, payload=None):
        headers = await self.repo.headers()
        headers.update({'Content-Type': 'application/json', 'Prefer': 'return=representation'})
        base = self.repo.base + 'goal_card_entries'
        path = base + '?id=eq.' + entry_id + '&card_id=eq.' + card_id
        if method == 'POST':
            # Retry an ambiguous response with the same ID, without overwriting any existing row.
            try:
                return await self.repo.http.request(base, 'POST', headers, dict(payload, id=entry_id, card_id=card_id))
            except RequestError as exc:
                if exc.code != '23505':
                    raise
                found = await self.repo.http.request(path, headers=headers)
                if (found and all(found[0].get(k) == v for k, v in payload.items() if k != 'amount')
                        and Decimal(str(found[0]['amount'])) == Decimal(payload['amount'])):
                    return found
                raise
        return await self.repo.http.request(path, method, headers, payload)


class MovementRepository:
    def __init__(self, http, config, auth):
        self.http, self.auth = http, auth
        self.base = config['supabase_url'].rstrip('/') + '/rest/v1/'
        self.key = config['supabase_publishable_key']

    async def headers(self):
        return {'apikey': self.key, 'Authorization': 'Bearer ' + await self.auth.access_token()}

    async def list(self, dashboard_id=None):
        scope = 'eq.' + str(dashboard_id) if dashboard_id else 'is.null'
        path = 'movements?select=*&dashboard_id=' + scope + '&order=occurred_on.desc,created_at.desc,id.desc'
        return await list_pages(self.http, self.base + path, await self.headers())

    async def rpc(self, name, args):
        headers = await self.headers()
        headers['Content-Type'] = 'application/json'
        return await self.http.request(self.base + 'rpc/' + name, 'POST', headers, args)

    async def create(self, payload, intent):
        if not intent:
            raise ValueError('No se pudo identificar el envío. Vuelve a intentar.')
        args = {'p_key': intent, 'p_budget_bucket': None, **{f'p_{k}': v for k, v in payload.items()}}
        name = 'create_card_movement_once' if payload.get('card_id') else 'create_movement_once'
        return await self.rpc(name, args)

    async def update(self, movement_id, payload):
        args = {'p_id': movement_id, **{f'p_{k}': v for k, v in payload.items()}}
        if await self.rpc('goal_update_movement', args) is not True:
            raise RequestError('No se pudo confirmar la actualización.')

    async def set_card_posted_on(self, movement_id, dashboard_id, card_id, posted_on):
        result = await self.rpc('goal_set_card_posted_on', {
            'p_id': movement_id, 'p_dashboard_id': dashboard_id or None,
            'p_card_id': card_id, 'p_posted_on': posted_on,
        })
        if result is not True:
            raise RequestError('No se pudo confirmar la fecha de contabilización.')

    async def delete(self, movement_id, dashboard_id):
        if await self.rpc('goal_delete_movement', {'p_id': movement_id, 'p_dashboard_id': dashboard_id or None}) is not True:
            raise RequestError('No se pudo confirmar la eliminación.')


class DashboardRepository:
    def __init__(self, http, config, auth): self.http, self.config, self.auth = http, config, auth
    async def rpc(self, function, body):
        headers = {'apikey': self.config['supabase_publishable_key'], 'Authorization': 'Bearer ' + await self.auth.access_token(), 'Content-Type': 'application/json'}
        return await self.http.request(self.config['supabase_url'].rstrip('/') + '/rest/v1/rpc/' + function, 'POST', headers, body)

SAVINGS_CATEGORIES = (
    'ahorro', 'ahorro a corto plazo', 'fondo de emergencia', 'metas proximas',
    'viajes planificados', 'compras planificadas',
)
BUDGET_GROUPS = (
    ('Necesidades', 'Necesidades básicas', 'Vivienda, alimentación, vestimenta, servicios, transporte, salud y pagos mínimos obligatorios.',
     ('vivienda', 'alimentacion', 'medicinas', 'medicina', 'salud', 'hogar', 'transporte',
      'servicios basicos', 'vestimenta', 'necesidades', 'pagos minimos obligatorios')),
    ('Ahorro', 'Ahorro a corto plazo / emergencia', 'Fondo de imprevistos, viajes y compras planificadas.',
     SAVINGS_CATEGORIES),
    ('Inversión', 'Inversión / crecimiento patrimonial', 'Aportes a largo plazo e instrumentos de inversión.',
     ('inversion', 'aportes a largo plazo', 'instrumentos de inversion')),
    ('Educación', 'Formación / desarrollo', 'Cursos, libros, talleres y certificaciones.',
     ('educacion', 'formacion', 'cursos', 'libros', 'talleres', 'certificaciones')),
    ('Diversión', 'Estilo de vida / ocio', 'Salidas, restaurantes, suscripciones y gustos personales.',
     ('diversion', 'entretenimiento', 'ocio', 'salidas', 'restaurantes', 'suscripciones', 'gustos personales')),
    ('Donaciones', 'Donaciones', 'Donativos y aportes a causas.',
     ('donacion', 'donaciones')),
)


def normalize_category(value):
    import unicodedata
    return ''.join(c for c in unicodedata.normalize('NFKD', value.strip().casefold()) if not unicodedata.combining(c))

INCOME_CATEGORIES = ('salario', 'arriendo', 'encargo', 'encargos', 'venta de articulos')
BUDGET_CATEGORIES = {alias: name for name, _, _, aliases in BUDGET_GROUPS for alias in aliases}


def category_filter_token(movement):
    if movement.get('budget_bucket'):
        return 'directo:' + normalize_category(movement['budget_bucket'])
    return 'categoria:' + normalize_category(movement.get('category') or '')


def budget_group_token(name):
    return 'grupo:' + normalize_category(name)


def category_filter_matches(movement, selected):
    if selected == 'todos':
        return True
    if selected == 'sin-clasificar':
        return category_needs_review(movement)
    if selected.startswith('grupo:'):
        # Use the transactions assigned to the card, not income apportioned by percentage.
        if movement['kind'] == 'ingreso':
            group = movement.get('budget_bucket')
        elif movement['kind'] == 'gasto':
            group = BUDGET_CATEGORIES.get(normalize_category(movement.get('category') or ''))
        else:
            group = None
        return bool(group and budget_group_token(group) == selected)
    return category_filter_token(movement) == selected


def category_needs_review(movement):
    if movement.get('budget_bucket'):
        return False
    category = normalize_category(movement.get('category') or '')
    if movement['kind'] == 'ingreso':
        return category not in INCOME_CATEGORIES
    return category not in BUDGET_CATEGORIES


def movement_kind(movement):
    # Savings are stored using the API's existing gasto + Ahorro representation.
    if movement['kind'] == 'gasto' and normalize_category(movement.get('category') or '') in SAVINGS_CATEGORIES:
        return 'ahorro'
    return movement['kind']


def savings_status(required, saved):
    difference = required - saved
    if difference < 0:
        return 'over', f'¡Buen trabajo! Superaste el objetivo por ${-difference:,.2f}.'
    if difference == 0:
        return 'met', '¡Buen trabajo! Completaste el objetivo mensual.'
    if saved >= required * Decimal('0.8'):
        return 'near', f'¡Estás cerca! Te faltan ${difference:,.2f} para completar el objetivo mensual.'
    return 'pending', f'Te faltan ${difference:,.2f} para completar el objetivo mensual.'


def budget_summary(movements):
    income = sum((Decimal(str(m['amount'])) for m in movements if m['kind'] == 'ingreso' and not m.get('budget_bucket')), Decimal('0'))
    directed = {name: Decimal('0') for name, _, _, _ in BUDGET_GROUPS}
    for m in movements:
        if m['kind'] == 'ingreso' and m.get('budget_bucket') in directed:
            directed[m['budget_bucket']] += Decimal(str(m['amount']))
    totals = {name: Decimal('0') for name, _, _, _ in BUDGET_GROUPS}
    unclassified = Decimal('0')
    for movement in movements:
        if movement['kind'] != 'gasto': continue
        category = normalize_category(movement['category'])
        group = next((name for name, _, _, aliases in BUDGET_GROUPS if category in aliases), None)
        if group: totals[group] += Decimal(str(movement['amount']))
        else: unclassified += Decimal(str(movement['amount']))
    return income, totals, unclassified, directed

DEFAULT_PERCENTS = {'needs': Decimal('50'), 'savings': Decimal('10'), 'donations': Decimal('10'), 'fun': Decimal('10'), 'education': Decimal('10'), 'investment': Decimal('10')}
PERCENT_KEYS = ('needs','savings','investment','education','fun','donations')

class PlanningRepository:
    def __init__(self, http, config, auth): self.http, self.config, self.auth = http, config, auth
    async def request(self, table, dashboard_id, method='GET', body=None, row_id=None):
        headers = {'apikey': self.config['supabase_publishable_key'], 'Authorization': 'Bearer ' + await self.auth.access_token(), 'Content-Type': 'application/json', 'Prefer': 'return=representation'}
        scope = 'eq.' + dashboard_id if dashboard_id else 'is.null'
        path = table if method == 'POST' else table + '?dashboard_id=' + scope
        if row_id and method != 'POST':
            path += '&id=eq.' + row_id
        return await self.http.request(self.config['supabase_url'].rstrip('/') + '/rest/v1/' + path, method, headers, body)

class MovementNotifications:
    def __init__(self, dashboards):
        self.dashboards = dashboards
        self.lock = asyncio.Lock()
        self.task = None
        self.version = 0
        self.items = {}
        self.cursor = None
        self.more_loaded = False
        self.unread = 0

    def set_active(self, active):
        self.version += 1
        if self.task:
            self.task.cancel()
        self.items.clear()
        self.cursor = None
        self.more_loaded = False
        self.unread = 0
        self.render()
        element('notification-widget').open = False
        if element('notification-dialog').open:
            element('notification-dialog').close()
        show('notification-widget', active)
        self.task = asyncio.create_task(self.watch()) if active else None

    def render(self):
        count = self.unread
        show('notification-count', count > 0)
        element('notification-count').textContent = '99+' if count > 99 else str(count)
        element('notification-toggle').setAttribute(
            'aria-label', f'Notificaciones: {count} sin leer' if count else 'Notificaciones')
        # Keep focus on the existing notice if a background refresh replaces its button.
        focused = document.activeElement
        restore_id = focused.getAttribute('data-notification-id') if focused else None
        rows = []
        for row in sorted(self.items.values(), key=lambda item: int(item['id']), reverse=True):
            nid = str(int(row['id']))
            label = {'ingreso': 'Nuevo ingreso', 'card_cutoff': 'Próximo corte de tarjeta'}.get(row['kind'], 'Nuevo movimiento')
            when = window.Date.new(row['created_at']).toLocaleString('es-EC')
            description = escape(row.get('description') or 'Movimiento no disponible')
            space = escape(row['space'])
            unread = '' if row['is_read'] else '<span class="notification-unread">Sin leer</span>'
            rows.append(f'<li><button type="button" class="notification-item" data-notification-id="{nid}">'
                        f'<strong>{label}</strong> {unread}<span>{description}</span>'
                        f'<small>{space} · {escape(str(when))}</small></button></li>')
        element('notification-list').innerHTML = ''.join(rows)
        if restore_id and restore_id.isdigit():
            replacement = element('notification-list').querySelector(f'[data-notification-id="{restore_id}"]')
            if replacement:
                replacement.focus()
        show('notification-more', self.cursor is not None)

    def status(self, message):
        element('notification-status').textContent = message
        show('notification-status', bool(message))

    async def refresh(self, older=False, interactive=False):
        version = self.version
        if self.task is None:
            return
        async with self.lock:
            if version != self.version or (older and self.cursor is None):
                return
            if interactive:
                self.status('Cargando notificaciones…')
            element('notification-more').disabled = True
            try:
                data = await self.dashboards.rpc('goal_notifications', {'before_id': self.cursor if older else None})
                if version != self.version:
                    return
                if not older and (interactive or not element('notification-widget').open):
                    self.items.clear()
                    self.more_loaded = False
                self.items.update((item['id'], item) for item in data['items'])
                if older or not self.more_loaded:
                    self.cursor = data['next_id']
                if older:
                    self.more_loaded = True
                else:
                    self.unread = int(data['unread'])
                self.render()
                self.status('' if self.items else 'No hay notificaciones todavía.')
            except Exception:
                if version == self.version and interactive:
                    self.status('No pudimos cargar las notificaciones. Vuelve a abrir la campana para reintentar.')
            finally:
                if version == self.version:
                    element('notification-more').disabled = False

    async def watch(self):
        while True:
            if not document.hidden:
                await self.refresh()
            await asyncio.sleep(30)

    async def toggle(self, event):
        if element('notification-widget').open:
            await self.refresh(interactive=True)

    async def older(self, event):
        await self.refresh(older=True, interactive=True)

    async def open(self, event):
        button = event.target.closest('[data-notification-id]')
        if not button or button.disabled:
            return
        nid = str(button.getAttribute('data-notification-id'))
        await self.open_id(nid, button)

    async def follow_push(self):
        url = window.URL.new(window.location.href)
        nid = str(url.searchParams.get('goal_notice') or '')
        if not nid.isascii() or not nid.isdigit() or not 1 <= len(nid) <= 19:
            return
        if await self.open_id(nid):
            url.searchParams.delete('goal_notice')
            window.history.replaceState(None, '', url.href)

    async def open_id(self, nid, button=None):
        version = self.version
        if button:
            button.disabled = True
        async with self.lock:
            try:
                if version != self.version:
                    return
                data = await self.dashboards.rpc('open_goal_notification', {'notice_id': nid})
                if version != self.version:
                    return
                if not data:
                    self.items.pop(nid, None)
                    self.render()
                    result = 'Ya no tienes acceso a esta notificación.'
                    self.status(result) if button else notice(result, True)
                    return True
                if nid in self.items and not self.items[nid]['is_read']:
                    self.items[nid]['is_read'] = True
                    self.unread = max(0, self.unread - 1)
                self.render()
                element('notification-widget').open = False
                dialog = element('notification-dialog')
                card = data.get('card')
                element('notification-detail-title').textContent = 'Próximo corte de tarjeta' if card else 'Detalle del movimiento'
                show('notification-cutoff', bool(card))
                if card:
                    when = date.fromisoformat(card['cutoff_date']).strftime('%d/%m/%Y')
                    element('notification-cutoff').textContent = f"{card['name']} · Fecha de corte: {when}"
                element('notification-detail-space').textContent = data['space']
                movement = data['movement']
                show('notification-fields', bool(movement))
                show('notification-missing', not movement and not card)
                if movement:
                    fields = {
                        'description': movement['description'],
                        'kind': {'ingreso': 'Ingreso', 'gasto': 'Gasto', 'ahorro': 'Ahorro'}[movement_kind(movement)],
                        'category': movement['budget_bucket'] or movement['category'],
                        'amount': f"${Decimal(movement['amount']):,.2f}",
                        'date': movement['date'],
                    }
                    for key, value in fields.items():
                        element('notification-detail-' + key).textContent = value
                if not dialog.open:
                    dialog.showModal()
                return True
            except Exception:
                if version == self.version:
                    result = 'No pudimos abrir la notificación. Intenta nuevamente.'
                    self.status(result) if button else notice(result, True)
                return False
            finally:
                if button:
                    button.disabled = False

    async def close(self, event):
        element('notification-dialog').close()

    async def restore_focus(self, event):
        if self.task is not None:
            element('notification-toggle').focus()


class Application:
    def __init__(self, config):
        self.config = config
        http = HttpClient()
        self.auth = AuthService(http, config)
        self.repo = MovementRepository(http, config, self.auth)
        self.dashboards = DashboardRepository(http, config, self.auth)
        self.notifications = MovementNotifications(self.dashboards)
        self.planning = PlanningRepository(http, config, self.auth)
        self.card_entries_repo = CardEntriesRepository(self.repo)
        self.card_entries = []
        self.card_entries_scope = None
        self.card_cycle_scope = None
        self.card_cycle_active = ''
        self.card_cycle_selected = ''
        self.card_entry_edit = None
        self.card_entry_intent = None
        self.card_entry_busy = False
        self.card_posting_edit = None
        self.card_posting_busy = False
        self.cards = []
        self.cards_scope = None
        self.card_edit_id = None
        self.card_busy = False
        self.card_draft = None
        self.quick_card_pending = None
        self.quick_card_busy = False
        self.goals = []
        self.goals_scope = None
        self.goal_edit_id = None
        self.goal_busy = False
        self.settings = None
        self.dashboard_list = []
        self.default_dashboard = ''
        self.movements = []
        self.edit_id = None
        self.movement_busy = False
        self.movement_intents = MovementIntentKeys()
        self.proxies = []
        self.auth_busy = False
        self.authenticated_session = False
        self.auth.on_end = self.session_ended
    def bind(self, name, event, callback):
        def invoke(e):
            if not (name == 'rows' and event == 'click'):
                e.preventDefault()
            asyncio.ensure_future(self.safe(callback, e))
        proxy = create_proxy(invoke)
        self.proxies.append(proxy)
        element(name).addEventListener(event, proxy)
    async def safe(self, callback, event):
        try: await callback(event)
        except Exception as exc: notice(str(exc), True)
    async def start(self):
        def dismiss(event):
            widget = element('notification-widget')
            if not widget.open:
                return
            if event.type == 'keydown':
                if event.key == 'Escape':
                    widget.open = False
                    element('notification-toggle').focus()
            elif not widget.contains(event.target):
                widget.open = False

        dismiss_proxy = create_proxy(dismiss)
        self.proxies.append(dismiss_proxy)
        document.addEventListener('click', dismiss_proxy)
        document.addEventListener('keydown', dismiss_proxy)
        for name, event, callback in (
            ('card-expense', 'change', self.change_card_expense),
            ('rows', 'change', self.quick_card_change),
            ('credit-card-form', 'submit', self.save_card),
            ('credit-card-cancel', 'click', self.cancel_card),
            ('credit-cards-list', 'click', self.edit_card),
            ('card-cycle-card', 'change', self.change_cycle_card),
            ('card-cycle-period', 'change', self.change_cycle_period),
            ('card-entry-form', 'submit', self.save_card_entry),
            ('card-entry-cancel', 'click', self.cancel_card_entry),
            ('card-cycle-rows', 'click', self.card_entry_action),
            ('card-posting-form', 'submit', self.save_card_posting),
            ('card-posting-cancel', 'click', self.cancel_card_posting),
            ('notification-widget', 'toggle', self.notifications.toggle),
            ('notification-more', 'click', self.notifications.older),
            ('notification-list', 'click', self.notifications.open),
            ('notification-detail-close', 'click', self.notifications.close),
            ('notification-dialog', 'close', self.notifications.restore_focus),
        ):
            self.bind(name, event, callback)
        for name, event, callback in [('auth-form','submit',self.login),('retry-session','click',self.restore_session),('restore-logout','click',self.logout),('logout','click',self.logout),('movement-form','submit',self.save),('kind','change',self.change_movement_kind),('cancel','click',self.cancel),('filter','change',self.render),('category-filter','change',self.render),('month','change',self.render),('rows','click',self.row_action),('dashboard','change',self.change_dashboard),('create-dashboard','click',self.create_dashboard),('set-default-dashboard','click',self.set_default_dashboard),('delete-dashboard','click',self.delete_dashboard),('add-member','click',self.add_member),('goal-form','submit',self.save_goal),('goal-list','click',self.goal_action),('goal-cancel','click',self.cancel_goal),('percent-form','submit',self.save_percents),('direct-income-form','submit',self.add_direct_income),('budget-cards','click',self.budget_card_action)]: self.bind(name,event,callback)
        element('date').value = date.today().isoformat()
        element('direct-date').value = date.today().isoformat()
        element('month').value = date.today().isoformat()[:7]
        window.goalBoot.finish()
        has_saved_session = bool(self.auth.session())
        self.authenticated(False, restoring=has_saved_session)

        def sync_session(event):
            if event.key not in (None, SESSION_KEY) or not self.authenticated_session:
                return
            record = self.auth.session()
            if not record:
                self.session_ended()
            else:
                self.update_push_token(record['access_token'])

        self.auth.on_token = self.update_push_token
        listener = create_proxy(sync_session)
        self.proxies.append(listener)
        window.addEventListener('storage', listener)
        if has_saved_session:
            await self.restore_session()
        else:
            notice('')
    def authenticated(self, value, *, restoring=False):
        self.authenticated_session = value
        show('auth', not value and not restoring)
        show('session-recovery', False)
        show('app', value); show('logout', value); show('header-space-controls', value)
        self.notifications.set_active(value)
    def set_auth_busy(self, busy):
        self.auth_busy = busy
        element('auth-form').setAttribute('aria-busy', 'true' if busy else 'false')
        for name in ('email', 'password', 'signin', 'retry-session', 'restore-logout'):
            element(name).disabled = busy
    async def open_session(self):
        progress('Cargando tu espacio…')
        await self.auth.access_token()
        await self.load_dashboards()
        await self.load()
        record = self.auth.session()
        if not record:
            raise ValueError('La sesión cambió. Vuelve a abrir Goal.')
        self.authenticated(True)
        element('password').value = ''
        notice('')
        if getattr(window, 'goalPush', None):
            settings = {
                'url': self.config['supabase_url'].rstrip('/'),
                'apiKey': self.config['supabase_publishable_key'],
                'vapidKey': self.config.get('web_push_vapid_public_key', ''),
            }
            window.goalPush.start(to_js(settings, dict_converter=Object.fromEntries),
                                  record['access_token'])
        asyncio.create_task(self.notifications.follow_push())
    async def run_auth(self, credentials=None):
        if self.auth_busy: return
        self.set_auth_busy(True)
        show('session-recovery', False)
        if not credentials:
            show('auth', False)
        notice('')
        progress('Iniciando sesión…' if credentials else 'Restaurando tu sesión…')

        async def mark_slow():
            await asyncio.sleep(5)
            progress('Goal está tardando más de lo habitual. Seguimos esperando…')

        async def attempt():
            if credentials:
                data = await self.auth.login(*credentials)
                if not isinstance(data, dict):
                    raise ValueError('No pudimos verificar la respuesta de inicio de sesión. Vuelve a intentar.')
                token = data.get('access_token')
                if not token:
                    raise ValueError('El servicio no devolvió una sesión válida. Vuelve a intentar.')
                self.auth.retain(data, uuid4().hex)
                element('password').value = ''
                show('auth', False)
                if getattr(window, 'goalPwa', None):
                    window.goalPwa.preserveStorage()
            await self.open_session()

        slow = asyncio.create_task(mark_slow())
        try:
            await asyncio.wait_for(attempt(), timeout=35)
        except TimeoutError:
            notice('Goal tardó demasiado en responder. Vuelve a intentar.', True)
        except ValueError as exc:
            notice(str(exc), True)
        except Exception:
            notice('No pudimos abrir Goal. Vuelve a intentar.', True)
        finally:
            slow.cancel()
            progress()
            if not self.authenticated_session:
                saved = bool(self.auth.session())
                show('auth', not saved)
                show('session-recovery', saved)
            self.set_auth_busy(False)
    async def restore_session(self, event=None): await self.run_auth()
    async def do_auth(self):
        email, password = element('email').value.strip(), element('password').value
        if not email or len(password) < 6: raise ValueError('Introduce tu correo y una contraseña de al menos 6 caracteres.')
        await self.run_auth((email, password))
    async def login(self, event): await self.do_auth()
    def update_push_token(self, token):
        if getattr(window, 'goalPush', None):
            window.goalPush.updateToken(token)

    def session_ended(self, revoke_push=False):
        if getattr(window, 'goalPush', None):
            window.goalPush.stop(revoke_push)
        self.movements = []
        self.cards = []
        self.cards_scope = None
        self.card_edit_id = None
        self.card_busy = False
        self.card_draft = None
        self.quick_card_pending = None
        self.quick_card_busy = False
        self.goals = []
        self.goals_scope = None
        self.reset_goal_form()
        self.reset_card_form()
        self.card_entries = []
        self.card_entries_scope = None
        self.card_cycle_scope = None
        self.card_cycle_active = ''
        self.card_cycle_selected = ''
        self.reset_card_entry()
        self.reset_card_posting()
        self.render_card_cycles()
        self.quick_card_pending = None
        self.authenticated(False)
        notice('Sesión cerrada.')

    async def logout(self, event):
        record = self.auth.forget()
        self.session_ended(revoke_push=True)
        asyncio.create_task(self.auth.revoke(record))

    async def load_dashboards(self, selected=None):
        self.dashboard_list = await self.dashboards.rpc('list_my_dashboards', {})
        options = ["<option value=''>Personal</option>"]
        for dashboard in self.dashboard_list:
            options.append(f"<option value='{escape(dashboard['id'], quote=True)}'>{escape(dashboard['name'])}</option>")
        element('dashboard').innerHTML = ''.join(options)
        self.default_dashboard = await self.dashboards.rpc('get_default_dashboard', {}) or ''
        if self.default_dashboard and not any(d['id'] == self.default_dashboard for d in self.dashboard_list):
            self.default_dashboard = ''
        if selected is None: selected = self.default_dashboard
        if selected and not any(d['id'] == selected for d in self.dashboard_list): selected = ''
        element('dashboard').value = selected
        if selected != self.goals_scope:
            self.reset_goal_form()
        self.apply_dashboard_role()
    def apply_dashboard_role(self):
        did = element('dashboard').value
        entry = next((d for d in self.dashboard_list if d['id'] == did), None)
        show('set-default-dashboard', did != self.default_dashboard)
        show('share-area', bool(entry and entry['role'] == 'owner'))
        show('delete-dashboard', bool(entry and entry['role'] == 'owner'))
        editable = not entry or entry['role'] != 'viewer'
        for target in ('movement-form','goal-editor','percent-form','direct-income-details'):
            show(target, editable)
        return entry
    async def change_dashboard(self, event):
        self.reset_goal_form()
        self.reset_card_form()
        self.quick_card_pending = None
        await self.cancel(None)
        self.apply_dashboard_role()
        await self.load()
    async def set_default_dashboard(self, event):
        did = element('dashboard').value or None
        await self.dashboards.rpc('set_default_dashboard', {'did': did})
        self.default_dashboard = did or ''
        self.apply_dashboard_role()
        notice('Espacio predeterminado actualizado.')

    async def delete_dashboard(self, event):
        did = element('dashboard').value
        entry = next ( (d for d in self.dashboard_list if d['id'] == did), None)
        if not entry or entry['role'] != 'owner':
            raise ValueError('Solo el propietario puede eliminar un espacio compartido.')
        message = f"¿Eliminar el espacio «{entry['name']}»? Se borrarán permanentemente sus movimientos, objetivos, porcentajes y acceso de todos sus miembros. Esta acción no se puede deshacer."
        if not window.confirm(message): return
        await self.dashboards.rpc('delete_dashboard', {'did': did})
        await self.cancel(None)
        await self.load_dashboards('')
        await self.load()
        notice('Espacio compartido eliminado.')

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
        await self.load_members()
        notice('Persona agregada al espacio. Aparecerá al iniciar sesión o recargar la página.')
    async def load_members(self):
        did = element('dashboard').value
        entry = next((d for d in self.dashboard_list if d['id'] == did), None)
        element('space-summary-name').textContent = entry['name'] if entry else 'Personal'
        element('space-summary-email').textContent = ''
        if entry:
            summary = await self.dashboards.rpc('get_dashboard_summary', {'did': did})
            if element('dashboard').value != did: return
            if summary:
                info = summary[0]
                element('space-summary-email').textContent = (info.get('email') or '') + (' …' if info['member_count'] > 1 else '')
        element('member-list').innerHTML = ''
        show('members-area', bool(entry and entry['role'] == 'owner'))
        if not entry or entry['role'] != 'owner': return
        members = await self.dashboards.rpc('list_dashboard_members', {'did': did})
        if element('dashboard').value != did: return
        labels = {'owner': 'Propietario', 'editor': 'Puede gestionar movimientos', 'viewer': 'Solo puede consultar'}
        items = [f"<li><span>{escape(str(member.get('email') or 'Sin correo'))}</span> <strong>{escape(labels.get(member['role'], member['role']))}</strong></li>" for member in members]
        element('member-list').innerHTML = ''.join(items) if items else '<li>No hay personas registradas.</li>'

    async def load(self):
        await self.load_members()
        did = element('dashboard').value
        scope = self.auth.scope
        if did != self.cards_scope:
            self.reset_card_form()
            self.cards = []
            self.cards_scope = None
            self.sync_card_expense()
        movements, goals, settings, card_data = await asyncio.gather(
            self.repo.list(did),
            self.planning.request('financial_goals', did),
            self.planning.request('budget_settings', did),
            self.fetch_card_data(did),
        )
        if element('dashboard').value != did or self.auth.scope != scope:
            return
        cards, entries = card_data
        self.movements = movements
        self.cards, self.cards_scope = cards or [], did if cards is not None else None
        self.card_entries, self.card_entries_scope = entries or [], did if entries is not None else None
        self.populate_movement_cards()
        self.goals, self.goals_scope = goals, did
        self.populate_category_filter()
        self.settings = settings[0] if settings else None
        values = self.settings or DEFAULT_PERCENTS
        for key in PERCENT_KEYS: element('pct-' + key).value = str(values[key])
        await self.render(None)
    async def fetch_card_data(self, did):
        cards = await self.fetch_cards(did)
        try:
            entries = await self.card_entries_repo.list(cards) if cards is not None else None
        except RequestError:
            entries = None
        return cards, entries

    async def fetch_cards(self, did):
        try:
            return await self.planning.request('credit_cards', did)
        except RequestError:
            return None

    def sync_card_expense(self):
        gasto = element('kind').value == 'gasto'
        checked = element('card-expense').checked
        ready = self.cards_scope == element('dashboard').value
        show('card-expense-field', gasto)
        element('card-expense').disabled = not gasto or not ready or self.movement_busy
        show('movement-card-label', gasto and checked)
        show('movement-card-hint', gasto and checked and not self.cards)
        element('movement-card').disabled = not (gasto and checked and ready and self.cards) or self.movement_busy
        element('movement-card').required = bool(gasto and checked and self.cards)

    def populate_movement_cards(self):
        field = element('movement-card')
        previous = str(field.value)
        options = ['<option value="">Selecciona una tarjeta</option>']
        options += [f'<option value="{escape(c["id"], quote=True)}">{escape(c["name"])}</option>'
                    for c in sorted(self.cards, key=lambda row: row['name'].casefold())]
        field.innerHTML = ''.join(options)
        field.value = previous if any(c['id'] == previous for c in self.cards) else ''
        self.sync_card_expense()

    async def change_card_expense(self, event):
        if not element('card-expense').checked:
            element('movement-card').value = ''
        elif len(self.cards) == 1:
            element('movement-card').value = self.cards[0]['id']
        elif not self.cards:
            element('credit-cards-panel').open = True
            element('credit-card-name').focus()
        self.sync_card_expense()

    def can_edit_cards(self):
        did = element('dashboard').value
        return self.cards_scope == did and (not did or any(
            d['id'] == did and d['role'] in ('owner', 'editor') for d in self.dashboard_list))

    def render_cards(self, movements):
        ready = self.cards_scope == element('dashboard').value
        amounts = {c['id']: Decimal('0') for c in self.cards} if ready else {}
        for row in movements:
            cid = row.get('card_id')
            if cid in amounts and movement_kind(row) == 'gasto':
                amounts[cid] += Decimal(str(row['amount']))
        limit = sum((Decimal(str(c['credit_limit'])) for c in self.cards), Decimal('0')) if ready else Decimal('0')
        used = sum(amounts.values(), Decimal('0'))
        maximum = max(limit, used)
        for key, value in [('limit', limit), ('used', used)]:
            element(f'card-{key}-bar').style.width = f'{(value / maximum * 100 if maximum else 0):.2f}%'
            element(f'card-{key}-value').textContent = f'${value:,.2f}' if ready else '—'
        label = f'Cupo registrado $ {limit:,.2f}; gastos con tarjeta $ {used:,.2f}' if ready else 'Tarjetas no disponibles'
        element('card-comparison').setAttribute('aria-label', label)
        can_edit = self.can_edit_cards()
        show('credit-card-form', can_edit)
        rows = []
        for c in sorted(self.cards if ready else [], key=lambda row: row['name'].casefold()):
            cid = c['id']
            action = (f'<button type="button" class="outline" data-card-edit="{escape(cid, quote=True)}">Editar</button>'
                      if can_edit else '')
            rows.append(f'<li><div><strong>{escape(c["name"])}</strong>'
                        f'<small>Corte: día {int(c["cutoff_day"])} · Gasto del período: ${amounts[cid]:,.2f}'
                        f' de ${Decimal(str(c["credit_limit"])):,.2f}</small></div>{action}</li>')
        empty = 'No pudimos cargar las tarjetas. Recarga el espacio para reintentar.' if not ready else 'Todavía no hay tarjetas en este espacio.'
        element('credit-cards-list').innerHTML = ''.join(rows) if rows else f'<li>{empty}</li>'

    def reset_card_entry(self):
        self.card_entry_edit = None
        self.card_entry_intent = None
        element('card-entry-form').reset()
        today = date.today().isoformat()
        element('card-entry-date').value = today
        element('card-entry-date').max = today
        element('card-entry-save').textContent = 'Registrar en tarjeta'
        show('card-entry-cancel', False)
        self.entry_message('card-entry-status', '')

    async def cancel_card_entry(self, event):
        if not self.card_entry_busy:
            self.reset_card_entry()
            element('card-entry-kind').focus()

    async def change_cycle_card(self, event):
        self.card_cycle_active = str(element('card-cycle-card').value)
        self.card_cycle_selected = ''
        self.reset_card_entry()
        self.reset_card_posting()
        self.render_card_cycles()

    async def change_cycle_period(self, event):
        self.card_cycle_selected = str(element('card-cycle-period').value)
        self.reset_card_posting()
        self.render_card_cycles()

    def render_card_cycles(self):
        did = str(element('dashboard').value)
        if self.card_cycle_scope != did:
            self.card_cycle_scope, self.card_cycle_active, self.card_cycle_selected = did, '', ''
            self.reset_card_entry()
            self.reset_card_posting()
            element('card-entry-panel').open = False
        cards = sorted(self.cards, key=lambda row: row['name'].casefold()) if self.cards_scope == did else []
        show('card-cycle-content', bool(cards))
        show('card-cycle-empty', not cards)
        element('card-cycle-empty').textContent = (
            'Agrega una tarjeta para ver sus ciclos.' if self.cards_scope == did else 'Tarjetas no disponibles.')
        if not cards:
            return
        selected = next((c for c in cards if c['id'] == self.card_cycle_active), cards[0])
        cid, cutoff = selected['id'], int(selected['cutoff_day'])
        if cid != self.card_cycle_active:
            self.card_cycle_active, self.card_cycle_selected = cid, ''
            self.reset_card_entry()
            self.reset_card_posting()
        card_select = element('card-cycle-card')
        card_select.innerHTML = ''.join(f'<option value="{escape(c["id"], quote=True)}">{escape(c["name"])}</option>' for c in cards)
        card_select.value = cid

        today = date.today()
        current = cutoff_for_day(today, cutoff)
        ledger_ready = self.card_entries_scope == did
        can_edit_card = self.can_edit_cards()
        editable = ledger_ready and can_edit_card
        purchases = [dict(kind='purchase', day=date.fromisoformat(m.get('card_posted_on') or m['occurred_on']),
                          original_day=date.fromisoformat(m['occurred_on']), movement_id=int(m['id']),
                          amount=Decimal(str(m['amount'])), note=m['description'])
                     for m in self.movements if m.get('card_id') == cid and movement_kind(m) == 'gasto']
        entries = [dict(id=e['id'], kind=e['kind'], day=date.fromisoformat(e['occurred_on']),
                        amount=Decimal(str(e['amount'])), note=e.get('note') or '')
                   for e in self.card_entries if e['card_id'] == cid] if ledger_ready else []
        rows = purchases + entries
        history = {current}
        past = current
        for _ in range(12):
            past = cutoff_in_month(past.replace(day=1) - timedelta(days=1), cutoff)
            history.add(past)
        history.update(cutoff_for_day(row['day'], cutoff) for row in rows if row['day'] <= today)
        by_value = {close.isoformat(): close for close in sorted(history, reverse=True)}
        close = by_value.get(self.card_cycle_selected, current)
        self.card_cycle_selected = close.isoformat() if close != current else ''
        selector = element('card-cycle-period')
        selector.innerHTML = ''.join(
            f'<option value="{key}">{"Actual · " if target == current else ""}Corte {target:%d/%m/%Y}</option>'
            for key, target in by_value.items())
        selector.value = close.isoformat()
        start, end = card_period(close, cutoff)
        totals, detail = card_cycle_totals(rows, start, min(end, today))
        element('card-cycle-dates').textContent = f'{start:%d/%m/%Y} al {end:%d/%m/%Y}'
        metrics = [('Compras del ciclo', 'purchase'), ('Saldo de ciclos previos', 'previous'),
                   ('Otros cargos y saldo inicial', 'adjustments'), ('Pagos y créditos del ciclo', 'credit'),
                   ('Saldo actual estimado' if close == current else 'Saldo estimado al corte', 'balance')]
        totals['adjustments'] = totals['charge'] + totals['opening']
        def money(value, credit=False):
            return f'{"−" if value < 0 or credit and value else ""}${abs(value):,.2f}'
        element('card-cycle-totals').innerHTML = ''.join(
            f'<div><dt>{label}</dt><dd>{money(totals[key], key == "credit") if ledger_ready or key == "purchase" else "—"}</dd></div>'
            for label, key in metrics)
        element('card-cycle-note').textContent = (
            'Estimado con los registros de Goal, no consultado al banco. No repitas un saldo anterior ya registrado.'
            if ledger_ready else 'No se cargaron los pagos y ajustes. Las compras se muestran, pero aún no se puede calcular el saldo.')
        html = []
        for row in detail:
            note = ' · ' + escape(row['note']) if row['note'] else ''
            actions = ''
            if editable and row.get('id'):
                rid = escape(row['id'], quote=True)
                actions = (f'<div class="goal-actions"><button type="button" class="outline" data-entry-edit="{rid}">Editar</button>'
                           f'<button type="button" class="outline" data-entry-delete="{rid}">Eliminar</button></div>')
            day_label = f'{row["day"]:%d/%m/%Y}'
            if row['kind'] == 'purchase':
                if row['day'] != row['original_day']:
                    day_label = f'Gasto: {row["original_day"]:%d/%m/%Y} · Contabilizado: {row["day"]:%d/%m/%Y}'
                if can_edit_card:
                    actions = (f'<button type="button" class="outline" data-card-posting="{row["movement_id"]}">'
                               'Fecha de contabilización</button>')
            html.append(f'<li><div><strong>{CARD_ENTRY_LABELS[row["kind"]]}{note}</strong>'
                        f'<small>{day_label} · {money(row["amount"], row["kind"] == "credit")}</small></div>{actions}</li>')
        element('card-cycle-rows').innerHTML = ''.join(html) or '<li>No hay movimientos registrados en este ciclo.</li>'
        show('card-entry-panel', editable)

    async def card_entry_action(self, event):
        button = event.target.closest('[data-entry-edit], [data-entry-delete], [data-card-posting]')
        if not button or self.card_entry_busy or self.card_posting_busy or not self.can_edit_cards():
            return
        posting = button.getAttribute('data-card-posting')
        if posting:
            self.open_card_posting(int(posting))
            return
        edit = button.getAttribute('data-entry-edit')
        rid = str(edit or button.getAttribute('data-entry-delete'))
        row = next((r for r in self.card_entries if r['id'] == rid and r['card_id'] == self.card_cycle_active), None)
        if not row:
            return
        if edit:
            self.reset_card_entry()
            self.card_entry_edit = rid
            for name, key in (('kind', 'kind'), ('date', 'occurred_on'), ('amount', 'amount'), ('note', 'note')):
                element('card-entry-' + name).value = str(row.get(key) or '')
            element('card-entry-panel').open = True
            element('card-entry-save').textContent = 'Guardar ajuste'
            show('card-entry-cancel')
            element('card-entry-kind').focus()
        elif window.confirm('¿Eliminar este registro de la tarjeta? El saldo se volverá a calcular.'):
            await self.write_card_entry('DELETE', rid)

    def reset_card_posting(self):
        self.card_posting_edit = None
        element('card-posting-form').reset()
        show('card-posting-form', False)
        self.entry_message('card-posting-status', '')

    async def cancel_card_posting(self, event):
        if not self.card_posting_busy:
            self.reset_card_posting()
            element('card-cycle-period').focus()

    def open_card_posting(self, mid):
        cid = self.card_cycle_active
        row = next((m for m in self.movements if int(m['id']) == mid and m.get('card_id') == cid), None)
        if not row or not self.can_edit_cards():
            return
        self.reset_card_posting()
        self.card_posting_edit = mid
        element('card-posting-title').textContent = f'Fecha bancaria: {row["description"]}'
        field = element('card-posting-date')
        field.min = row['occurred_on']
        field.max = date.today().isoformat()
        field.value = row.get('card_posted_on') or ''
        show('card-posting-form')
        field.focus()

    async def save_card_posting(self, event):
        mid, cid = self.card_posting_edit, self.card_cycle_active
        did, account = str(element('dashboard').value), self.auth.scope
        if mid is None or self.card_posting_busy or not self.can_edit_cards():
            return
        row = next((m for m in self.movements if int(m['id']) == mid and m.get('card_id') == cid), None)
        card = next((c for c in self.cards if c['id'] == cid), None)
        if not row or not card:
            self.reset_card_posting()
            return
        value = str(element('card-posting-date').value) or None
        if value and not date.fromisoformat(row['occurred_on']) <= date.fromisoformat(value) <= date.today():
            self.entry_message('card-posting-status', 'La fecha debe estar entre la compra y hoy.', 'error')
            return
        self.card_posting_busy = True
        controls = ('card-posting-save', 'card-posting-cancel', 'card-posting-date')
        for name in controls:
            element(name).disabled = True
        self.entry_message('card-posting-status', 'Guardando fecha…')
        changed_scope = lambda: (str(element('dashboard').value) != did or self.auth.scope != account)
        try:
            await self.repo.set_card_posted_on(mid, did, cid, value)
            if not changed_scope():
                for m in self.movements:
                    if int(m['id']) == mid and m.get('card_id') == cid:
                        m['card_posted_on'] = value
                if self.card_cycle_active == cid and self.card_posting_edit == mid:
                    cutoff = cutoff_for_day(date.fromisoformat(value or row['occurred_on']), int(card['cutoff_day']))
                    self.card_cycle_selected = cutoff.isoformat()
                    self.reset_card_posting()
                    self.render_card_cycles()
                    element('card-cycle-period').focus()
                    self.entry_message('card-posting-status', f'Fecha guardada. Compra incluida en el corte del {cutoff:%d/%m/%Y}.')
        except RequestError as exc:
            if not changed_scope() and self.card_posting_edit == mid:
                self.entry_message('card-posting-status', str(exc), 'error')
        finally:
            self.card_posting_busy = False
            for name in controls:
                element(name).disabled = False

    async def save_card_entry(self, event):
        if self.card_entry_busy or not self.can_edit_cards():
            return
        kind = str(element('card-entry-kind').value)
        day = date.fromisoformat(str(element('card-entry-date').value))
        amount = Decimal(str(element('card-entry-amount').value))
        if (kind not in ('credit', 'charge', 'opening') or not date(1900, 1, 1) <= day <= date.today()
                or not 0 < amount <= Decimal('999999999999.99') or amount != amount.quantize(Decimal('.01'))):
            self.entry_message('card-entry-status', 'Revisa la fecha y el monto antes de guardar.', 'error')
            return
        payload = {'kind': kind, 'occurred_on': day.isoformat(), 'amount': format(amount, '.2f'),
                   'note': str(element('card-entry-note').value).strip()}
        if self.card_entry_edit:
            await self.write_card_entry('PATCH', self.card_entry_edit, payload)
            return
        intent = (self.card_cycle_active, payload)
        if not self.card_entry_intent or self.card_entry_intent[0] != intent:
            self.card_entry_intent = intent, str(uuid4())
        await self.write_card_entry('POST', self.card_entry_intent[1], payload)

    async def write_card_entry(self, method, rid, payload=None):
        did, cid, account = str(element('dashboard').value), self.card_cycle_active, self.auth.scope
        if self.card_entry_busy or not cid or self.card_entries_scope != did:
            return
        self.card_entry_busy = True
        controls = ['card-cycle-card', 'card-cycle-period', 'card-entry-save', 'card-entry-cancel',
                    'card-entry-kind', 'card-entry-date', 'card-entry-amount', 'card-entry-note']
        def current():
            return str(element('dashboard').value) == did and self.auth.scope == account and self.card_cycle_active == cid
        for control in controls:
            element(control).disabled = True
        self.entry_message('card-entry-status', 'Guardando…')
        try:
            result = await self.card_entries_repo.write(cid, rid, method, payload)
            if not result and method != 'DELETE':
                raise RequestError('No se pudo confirmar el registro.')
            if current():
                self.card_entries = [e for e in self.card_entries if e['id'] != rid] + ([] if method == 'DELETE' else result)
                if payload:
                    card = next(c for c in self.cards if c['id'] == cid)
                    close = cutoff_for_day(date.fromisoformat(payload['occurred_on']), int(card['cutoff_day']))
                    self.card_cycle_selected = close.isoformat()
                self.reset_card_entry()
                self.render_card_cycles()
                element('card-cycle-detail').open = True
                self.entry_message('card-entry-status', 'Registro eliminado.' if method == 'DELETE' else 'Registro guardado.')
        except RequestError as exc:
            if current():
                self.entry_message('card-entry-status', str(exc), 'error')
        finally:
            self.card_entry_busy = False
            for control in controls:
                element(control).disabled = False

    def reset_card_form(self):
        self.card_edit_id = None
        self.card_draft = None
        element('credit-card-form').reset()
        element('credit-card-save').textContent = 'Agregar tarjeta'
        self.entry_message('credit-card-status', '')
        show('credit-card-cancel', False)

    async def cancel_card(self, event):
        if not self.card_busy:
            self.reset_card_form()
            element('credit-card-name').focus()

    async def edit_card(self, event):
        target = event.target.closest('[data-card-edit]')
        if not target or self.card_busy or not self.can_edit_cards():
            return
        cid = str(target.getAttribute('data-card-edit'))
        card = next((c for c in self.cards if c['id'] == cid), None)
        if not card:
            return
        self.card_edit_id = cid
        self.card_draft = None
        for field, key in (('name', 'name'), ('limit', 'credit_limit'), ('day', 'cutoff_day')):
            element('credit-card-' + field).value = str(card[key])
        element('credit-card-save').textContent = 'Guardar cambios'
        show('credit-card-cancel')
        self.entry_message('credit-card-status', '')
        element('credit-card-name').focus()

    async def save_card(self, event):
        if self.card_busy or not self.can_edit_cards():
            return
        name = str(element('credit-card-name').value).strip()
        if not name:
            self.entry_message('credit-card-status', 'Escribe un nombre para la tarjeta.', 'error')
            return
        payload = {'name': name, 'credit_limit': str(element('credit-card-limit').value),
                   'cutoff_day': int(element('credit-card-day').value)}
        cid, did, scope = self.card_edit_id, str(element('dashboard').value), self.auth.scope
        form = element('credit-card-form')
        form.setAttribute('aria-busy', 'true')
        for control in form.querySelectorAll('input,button'):
            control.disabled = True
        self.card_busy = True
        self.entry_message('credit-card-status', 'Guardando tarjeta…')
        current = lambda: self.auth.scope == scope and element('dashboard').value == did and self.authenticated_session
        try:
            if cid:
                rows = await self.planning.request('credit_cards', did, 'PATCH', payload, cid)
            else:
                fingerprint = (scope, did, name, Decimal(payload['credit_limit']), payload['cutoff_day'])
                if self.card_draft is None or fingerprint != self.card_draft[0]:
                    self.card_draft = (fingerprint, str(uuid4()))
                new_id = self.card_draft[1]
                try:
                    rows = await self.planning.request('credit_cards', did, 'POST', dict(payload, id=new_id, dashboard_id=did or None))
                except RequestError as exc:
                    if exc.code != '23505':
                        raise
                    rows = await self.planning.request('credit_cards', did, row_id=new_id)
                    rows = [c for c in rows if c['name'] == name and Decimal(str(c['credit_limit'])) == fingerprint[3]
                            and c['cutoff_day'] == payload['cutoff_day']]
            if not rows:
                raise ValueError('No se pudo guardar la tarjeta.')
            if current():
                saved = rows[0]
                self.cards = [c for c in self.cards if c['id'] != saved['id']] + [saved]
                self.reset_card_form()
                self.populate_movement_cards()
                if element('card-expense').checked and not element('movement-card').value:
                    element('movement-card').value = saved['id']
                await self.render(None)
                self.entry_message('credit-card-status', 'Tarjeta guardada.', 'success')
        except (RequestError, ValueError):
            if current():
                self.entry_message('credit-card-status', 'No pudimos confirmar el guardado. Verifica tu conexión y reintenta.', 'error')
        finally:
            self.card_busy = False
            form.removeAttribute('aria-busy')
            for control in form.querySelectorAll('input,button'):
                control.disabled = False

    def populate_category_filter(self):
        select = element('category-filter')
        previous = str(select.value)
        options = {}
        for movement in self.movements:
            label = str(movement.get('category') or '').strip()
            if movement.get('budget_bucket'):
                label = 'Ingreso directo: ' + movement['budget_bucket']
            if label:
                options.setdefault(category_filter_token(movement), label)
        html = ['<option value="todos">Todas las categorías</option>',
                '<option value="sin-clasificar">Sin clasificar / Otros</option>']
        html += [f'<option value="{escape(key, quote=True)}">{escape(label)}</option>'
                 for key, label in sorted(options.items(), key=lambda item: normalize_category(item[1]))]
        groups = {budget_group_token(name): title for name, title, _, _ in BUDGET_GROUPS}
        html[2:2] = ['<optgroup label="Tarjetas del plan">', *(
            f'<option value="{escape(key, quote=True)}">{escape(title)}</option>'
            for key, title in groups.items()
        ), '</optgroup>']
        select.innerHTML = ''.join(html)
        select.value = previous if previous in options or previous in groups or previous == 'sin-clasificar' else 'todos'

    async def render(self, event):
        month, kind = element('month').value, element('filter').value
        category = str(element('category-filter').value or 'todos')
        selected = [m for m in self.movements if not month or m['occurred_on'][:7] == month]
        income = sum((Decimal(str(m['amount'])) for m in selected if m['kind']=='ingreso'), Decimal('0'))
        expenses = sum((Decimal(str(m['amount'])) for m in selected if movement_kind(m)=='gasto'), Decimal('0'))
        for name, value in [('balance', income-expenses),('income', income),('expenses', expenses)]: element(name).textContent=f'${value:,.2f}'
        maximum = max(income, expenses)
        for name, value in [('income', income), ('expense', expenses)]:
            width = (value / maximum * 100) if maximum else Decimal('0')
            element(name + '-bar').style.width = f'{width:.2f}%'
            element(name + '-chart-value').textContent = f'${value:,.2f}'
        element('comparison-chart').setAttribute('aria-label', f'Ingresos ${income:,.2f}; gastos ${expenses:,.2f}')
        self.render_cards(selected)
        self.render_card_cycles()
        self.render_budget(selected)
        goals_month = month or date.today().isoformat()[:7]
        self.render_goals([m for m in selected if m['occurred_on'][:7] == goals_month], goals_month)
        shown = [m for m in selected if (kind == 'todos' or movement_kind(m) == kind)
                 and category_filter_matches(m, category)]
        element('empty').textContent = ('No hay movimientos con estos filtros.' if selected else
                                        'No hay movimientos en este período.')
        rows=[]
        entry = self.apply_dashboard_role()
        can_edit = not entry or entry['role'] != 'viewer'
        for m in shown:
            movement_type = movement_kind(m)
            amount_class, sign = {'ingreso': ('positive', '+'), 'gasto': ('negative', '−'), 'ahorro': ('saving', '')}[movement_type]
            actions = f"<button type='button' data-action='edit' data-id='{int(m['id'])}'>Editar</button><button type='button' data-action='delete' data-id='{int(m['id'])}'>Eliminar</button>" if can_edit else ""
            category_label = ('Ingreso directo: ' + m['budget_bucket']) if m.get('budget_bucket') else m['category']
            paid_by_card = m.get('card_id')
            card_tag = " <span class='tag'>Tarjeta</span>" if paid_by_card else ''
            if movement_type == 'gasto' and self.can_edit_cards():
                card_tag = self.quick_card_control(m)
            rows.append(f"<tr><td>{escape(m['description'])}{card_tag}</td><td><span class='tag'>{escape(category_label)}</span></td><td>{escape(m['occurred_on'])}</td><td class={amount_class}>{sign} ${Decimal(str(m['amount'])):,.2f}</td><td>{actions}</td></tr>")
        element('rows').innerHTML=''.join(rows); show('empty',not shown)
    def quick_card_control(self, row):
        mid = int(row['id'])
        current = row.get('card_id') or ''
        pending = self.quick_card_pending == mid
        name = escape(str(row['description']), quote=True)
        checked = ' checked' if current or pending else ''
        disabled = ' disabled' if self.quick_card_busy else ''
        picker = ''
        if self.cards and (current or pending):
            placeholder = '' if current in {card['id'] for card in self.cards} else ' selected'
            options = [f'<option value="" disabled{placeholder}>Elige tarjeta</option>']
            for card in sorted(self.cards, key=lambda c: c['name'].casefold()):
                cid = card['id']
                selected = ' selected' if cid == current else ''
                options.append(f'<option value="{escape(cid, quote=True)}"{selected}>{escape(card["name"])}</option>')
            picker = (f'<select data-quick-card="{mid}" aria-label="Tarjeta de {name}"{disabled}>'
                      + ''.join(options) + '</select>')
        return (f'<div class="quick-card"><label class="goal-check"><input type="checkbox" '
                f'data-quick-check="{mid}" aria-label="Gasto con tarjeta: {name}"{checked}{disabled}> Tarjeta</label>'
                f'{picker}</div>')

    async def quick_card_change(self, event):
        control = event.target
        checkbox = control.getAttribute('data-quick-check')
        selection = control.getAttribute('data-quick-card')
        if not (checkbox or selection):
            return
        mid = int(checkbox or selection)
        item = next((m for m in self.movements if int(m['id']) == mid), None)
        if not item or not self.can_edit_cards() or movement_kind(item) != 'gasto':
            return
        status = element('quick-card-status')
        if self.edit_id == mid or self.movement_busy or self.quick_card_busy:
            if checkbox:
                control.checked = bool(item.get('card_id') or self.quick_card_pending == mid)
            else:
                control.value = item.get('card_id') or ''
            status.textContent = 'Termina la edición abierta antes de cambiar la tarjeta.'
            return
        valid_ids = {card['id'] for card in self.cards}
        if checkbox and control.checked:
            if not valid_ids:
                control.checked = False
                status.textContent = 'Agrega primero una tarjeta en este espacio.'
                element('credit-cards-panel').open = True
                element('credit-card-name').focus()
                return
            if len(valid_ids) > 1:
                self.quick_card_pending = mid
                await self.render(None)
                status.textContent = 'Elige la tarjeta para guardar el cambio.'
                picker = element('rows').querySelector(f'[data-quick-card="{mid}"]')
                if picker:
                    picker.focus()
                return
            cid = next(iter(valid_ids))
        else:
            cid = str(control.value) if selection else None
        if cid is not None and cid not in valid_ids:
            return
        self.quick_card_pending = None
        if cid == item.get('card_id'):
            await self.render(None)
            status.textContent = ''
            return
        scope, did = self.auth.scope, str(element('dashboard').value)
        current = lambda: self.auth.scope == scope and self.authenticated_session and element('dashboard').value == did
        self.quick_card_busy = True
        status.textContent = 'Guardando el cambio de tarjeta…'
        try:
            for field in element('rows').querySelectorAll('[data-quick-card],[data-quick-check]'):
                field.disabled = True
            rows = await self.planning.request('movements', did, 'PATCH', {'card_id': cid}, str(mid))
            if not rows:
                raise ValueError('No se pudo actualizar el movimiento.')
            if current():
                for row in self.movements:
                    if int(row['id']) == mid:
                        row['card_id'] = rows[0].get('card_id')
                status.textContent = 'Tarjeta actualizada.' if cid else 'Gasto desmarcado como tarjeta.'
        except (RequestError, ValueError):
            if current():
                status.textContent = 'No se pudo confirmar el cambio de tarjeta. Vuelve a intentar.'
        finally:
            self.quick_card_busy = False
            if self.authenticated_session:
                await self.render(None)
                if current():
                    focus = element('rows').querySelector(f'[data-quick-check="{mid}"]')
                    if focus:
                        focus.focus(to_js({'preventScroll': True}, dict_converter=Object.fromEntries))

    def render_budget(self, movements):
        income, totals, unclassified, directed = budget_summary(movements)
        cards = []
        entry = self.apply_dashboard_role()
        can_edit = not entry or entry['role'] != 'viewer'
        over_names = []
        near_names = []
        for index, (name, title, examples, _) in enumerate(BUDGET_GROUPS, 1):
            key = PERCENT_KEYS[index - 1]
            percent = Decimal(str((self.settings or DEFAULT_PERCENTS)[key]))
            fraction = percent / Decimal('100')
            limit = income * fraction + directed[name]
            used = totals[name]
            remaining = limit - used
            ratio = used / limit if limit > 0 else (Decimal('2') if used > 0 else Decimal('0'))
            progress = min(float(ratio * 100), 100)
            direct_button = f"<button type='button' class='direct-add' data-bucket='{escape(name, quote=True)}'>+ Agregar ingreso</button>" if can_edit else ''
            shortcut = (
                "<button type='button' class='budget-open' "
                f"aria-label='Ver movimientos de {escape(title, quote=True)}' aria-controls='movement-list-panel'>"
                f"{escape(title)} <span aria-hidden='true'>↓</span></button>"
            )
            if name == 'Ahorro':
                cards.append(f"<article class='budget-card category-{index} good' data-budget-filter='{escape(budget_group_token(name), quote=True)}'><div class='budget-head'>{shortcut}<span>{percent.normalize():f} %</span></div><div class='budget-examples'>{escape(examples)}</div><div class='budget-amount'>${limit:,.2f}</div><div class='budget-caption'>Ahorro planificado según ingresos</div><div class='budget-track'><div style='width:{progress:.1f}%'></div></div><div class='budget-details'><span>Ahorro registrado ${used:,.2f}</span></div>{direct_button}</article>")
                continue
            if used > limit:
                level, label = 'over', 'Límite superado'
                over_names.append(title)
            elif limit > 0 and ratio >= Decimal('0.8'):
                level, label = 'near', 'Cerca del límite'
                near_names.append(title)
            elif limit <= 0:
                level, label = 'empty', 'Registra ingresos'
            else:
                level, label = 'good', 'Con margen'
            cards.append(f"<article class='budget-card category-{index} {level}' data-budget-filter='{escape(budget_group_token(name), quote=True)}'><div class='budget-head'>{shortcut}<span>{percent.normalize():f} %</span></div><div class='budget-examples'>{escape(examples)}</div><div class='budget-amount'>${limit:,.2f}</div><div class='budget-caption'>Tope según ingresos del período</div><div class='budget-track'><div style='width:{progress:.1f}%'></div></div><div class='budget-details'><span>Registrado ${used:,.2f}</span><span>{'Excedido' if remaining < 0 else 'Disponible'} ${abs(remaining):,.2f}</span></div><div class='budget-status {level}'><span aria-hidden='true'>●</span> {label}</div>{direct_button}</article>")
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

    def render_goals(self, movements, month):
        ordinary, totals, _, directed = budget_summary(movements)
        cards = []
        required = Decimal('0')
        can_edit = self.can_edit_goals()
        for goal in self.goals:
            amount = Decimal(str(goal['target_amount']))
            months = int(goal['duration_months'])
            monthly = (amount / months).quantize(Decimal('0.01'), rounding=ROUND_UP)
            required += monthly
            description = escape(goal['description'], quote=True)
            gid = escape(str(goal['id']), quote=True)
            actions = (
                f"<div class='goal-actions'><button type='button' class='outline' data-goal-action='edit' data-goal-id='{gid}' aria-label='Editar objetivo: {description}'>Editar</button>"
                f"<button type='button' class='outline goal-delete' data-goal-action='delete' data-goal-id='{gid}' aria-label='Eliminar objetivo: {description}'>Eliminar</button></div>"
            ) if can_edit else ''
            cards.append(f"<article class='goal-card'><div class='goal-card-top'><span class='goal-icon' aria-hidden='true'>◎</span><span class='goal-card-label'>OBJETIVO</span></div><strong>{description}</strong><span>Meta: ${amount:,.2f} · {months} meses</span><b>${monthly:,.2f} / mes</b>{actions}</article>")
        element('goal-list').innerHTML = ''.join(cards)
        if not self.goals:
            element('goals-summary').textContent = 'Sin objetivos registrados. Agrega tu primera meta.'
            return
        percent = Decimal(str((self.settings or DEFAULT_PERCENTS)['savings']))
        automatic = (ordinary * percent / Decimal('100')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        extras = totals['Ahorro']
        direct_savings = directed['Ahorro']
        saved = automatic + extras + direct_savings
        state, message = savings_status(required, saved)
        ratio = min(saved / required * 100, Decimal('100'))
        year, _, month_number = month.partition('-')
        element('goals-summary').innerHTML = (
            f"<div class='goals-month'>META MENSUAL · {escape(month_number)}/{escape(year)}</div>"
            f"<strong>${saved:,.2f} ahorrados de ${required:,.2f}</strong>"
            f"<progress value='{ratio:.2f}' max='100' aria-label='Avance de la meta mensual'></progress>"
            f"<div class='goals-message {state}'>{message}</div>"
            f"<div class='goals-planned'>Automático ({percent.normalize():f} % de ingresos generales): ${automatic:,.2f}"
            f" · Aportes extra registrados: ${extras:,.2f}"
            f" · Ingresos directos a Ahorro: ${direct_savings:,.2f}</div>"
        )

    def can_edit_goals(self):
        did = element('dashboard').value
        if did != self.goals_scope:
            return False
        return not did or any(d['id'] == did and d['role'] in ('owner', 'editor') for d in self.dashboard_list)

    def reset_goal_form(self):
        self.goal_edit_id = None
        element('goal-form').reset()
        element('goal-editor-title').textContent = '+ Agregar objetivo'
        element('goal-save').textContent = 'Guardar objetivo'
        element('goal-editor').open = False
        show('goal-cancel', False)

    async def cancel_goal(self, event):
        self.reset_goal_form()
        element('goal-editor-title').focus()

    async def goal_action(self, event):
        button = event.target.closest('button[data-goal-action]')
        if not button or self.goal_busy or not self.can_edit_goals():
            return
        gid = str(button.getAttribute('data-goal-id'))
        action = button.getAttribute('data-goal-action')
        goal = next((item for item in self.goals if str(item['id']) == gid), None)
        if not goal:
            return
        if action == 'edit':
            self.goal_edit_id = gid
            for field, key in (('goal-description', 'description'), ('goal-amount', 'target_amount'), ('goal-months', 'duration_months')):
                element(field).value = str(goal[key])
            element('goal-editor-title').textContent = 'Editar objetivo'
            element('goal-save').textContent = 'Guardar cambios'
            show('goal-cancel', True)
            element('goal-editor').open = True
            reveal_form('goal-editor-title')
        elif action == 'delete':
            if not window.confirm(f"¿Eliminar el objetivo «{goal['description']}»? Esta acción no elimina tus ahorros registrados."):
                return
            did = str(element('dashboard').value)
            self.goal_busy = True
            try:
                rows = await self.planning.request('financial_goals', did, 'DELETE', row_id=gid)
                if not rows:
                    raise ValueError('El objetivo ya no está disponible o no tienes permiso para eliminarlo.')
                if element('dashboard').value == did and self.authenticated_session:
                    if self.goal_edit_id == gid:
                        self.reset_goal_form()
                    await self.load()
                    notice('Objetivo eliminado.')
            finally:
                self.goal_busy = False

    async def save_goal(self, event):
        if self.goal_busy or not self.can_edit_goals():
            return
        description = element('goal-description').value.strip()
        if not description:
            raise ValueError('Escribe la descripción del objetivo.')
        did, gid = str(element('dashboard').value), self.goal_edit_id
        payload = {'description': description, 'target_amount': element('goal-amount').value,
                   'duration_months': int(element('goal-months').value)}
        if not gid:
            payload['dashboard_id'] = did or None
        self.goal_busy = True
        try:
            rows = await self.planning.request('financial_goals', did, 'PATCH' if gid else 'POST', payload, gid)
            if not rows:
                raise ValueError('No se pudo guardar el objetivo. Revisa tus permisos.')
            if element('dashboard').value == did and self.authenticated_session:
                self.reset_goal_form()
                await self.load()
                notice('Objetivo actualizado.' if gid else 'Objetivo agregado.')
        finally:
            self.goal_busy = False

    async def save_percents(self, event):
        try: values = {key: Decimal(element('pct-' + key).value) for key in PERCENT_KEYS}
        except Exception: raise ValueError('Introduce porcentajes válidos.')
        if any(not value.is_finite() or value < 0 or value > 100 or value.as_tuple().exponent < -2 for value in values.values()): raise ValueError('Cada porcentaje debe estar entre 0 y 100 y tener máximo dos decimales.')
        if sum(values.values()) != Decimal('100'): raise ValueError('Los porcentajes deben sumar exactamente 100 %.')
        did = element('dashboard').value
        payload = {key:str(value) for key,value in values.items()}
        if self.settings:
            await self.planning.request('budget_settings', did, 'PATCH', payload, self.settings['id'])
        else:
            payload['dashboard_id'] = did or None
            await self.planning.request('budget_settings', did, 'POST', payload)
        await self.load()
        notice('Porcentajes guardados para este espacio.')

    async def budget_card_action(self, event):
        button = event.target.closest('[data-bucket]')
        if button:
            if not self.movement_busy:
                element('direct-bucket').value = button.getAttribute('data-bucket')
                element('direct-income-details').open = True
                element('direct-income-form').scrollIntoView()
                element('direct-amount').focus()
            return
        if event.target.closest('a, input, select, button:not(.budget-open)'):
            return
        card = event.target.closest('[data-budget-filter]')
        if card:
            element('filter').value = 'todos'
            element('category-filter').value = card.getAttribute('data-budget-filter')
            await self.render(None)
            reveal_form('movements-title')

    def entry_message(self, status_id, message, tone='pending'):
        node = element(status_id)
        node.textContent = message
        node.setAttribute('data-tone', tone)

    async def submit_entry(self, payload, *, direct=False, edit_id=None):
        if self.movement_busy or self.quick_card_busy:
            return
        form_id = 'direct-income-form' if direct else 'movement-form'
        status_id = form_id + '-status'
        overlay_id = form_id + '-overlay'
        button_id = 'direct-save' if direct else 'save'
        button = element(button_id)
        original_label = button.textContent
        scope = self.auth.scope
        fingerprint, intent = (None, None) if edit_id else self.movement_intents.obtain(scope, payload)
        self.movement_busy = True
        locks = []
        for name in ('movement-form', 'direct-income-form'):
            for control in element(name).querySelectorAll('input,select,button'):
                if not control.disabled:
                    locks.append(control)
        for name in ('dashboard', 'create-dashboard', 'delete-dashboard'):
            control = element(name)
            if not control.disabled:
                locks.append(control)
        for control in locks:
            control.disabled = True
        button.setAttribute('aria-busy', 'true')
        button.textContent = 'Guardando…'
        show(overlay_id)
        self.entry_message(status_id, 'Guardando en este espacio…')

        async def show_slow():
            await asyncio.sleep(4)
            self.entry_message(status_id, 'Sigue guardando. No necesitas volver a tocar el botón.')

        slow = asyncio.create_task(show_slow())
        confirmed = False
        message = 'Ingreso directo guardado.' if direct else 'Movimiento actualizado.' if edit_id else 'Movimiento guardado.'
        try:
            if edit_id:
                await self.repo.update(edit_id, payload)
            else:
                await self.repo.create(payload, intent)
            confirmed = True
            show(overlay_id, False)
            if intent:
                self.movement_intents.complete(fingerprint, intent)
            slow.cancel()
            if self.auth.scope != scope or not self.authenticated_session:
                return
            if direct:
                element(form_id).reset()
                element('direct-date').value = date.today().isoformat()
            else:
                await self.cancel(None)
            button.textContent = 'Actualizando…'
            self.entry_message(status_id, message, 'success')
            await self.load()
            if not edit_id and payload['dashboard_id']:
                asyncio.create_task(self.notifications.refresh())
        except RequestError as exc:
            if self.auth.scope != scope or not self.authenticated_session:
                return
            if confirmed:
                self.entry_message(status_id, message + ' No se pudo actualizar la lista. Vuelve a abrir el espacio.', 'success')
            elif exc.status == 404 and edit_id:
                self.entry_message(status_id, 'Este movimiento ya no está disponible en este espacio. Tus datos siguen en el formulario.', 'error')
            elif exc.status == 410:
                self.entry_message(status_id, 'Este envío ya se procesó, pero el movimiento ya no está disponible. No se creó otra copia.', 'error')
            elif exc.status == 409:
                self.entry_message(status_id, 'Hay un conflicto con un envío anterior. Revisa la lista antes de volver a guardar.', 'error')
            elif exc.status == 422:
                self.entry_message(status_id, 'Revisa el monto, la fecha y los campos obligatorios. Tus datos siguen en el formulario.', 'error')
            elif exc.status in (401, 403):
                self.entry_message(status_id, 'No puedes guardar en este espacio con la sesión actual. Tus datos siguen en el formulario.', 'error')
            elif not window.navigator.onLine:
                self.entry_message(status_id, 'Sin conexión. Tus datos siguen aquí; vuelve a intentar cuando tengas internet.', 'error')
            else:
                self.entry_message(status_id, 'No pudimos confirmar el guardado. Reintenta sin cambiar los datos.', 'error')
        except Exception:
            if self.auth.scope != scope or not self.authenticated_session:
                return
            fallback = message + ' No se pudo actualizar la lista.' if confirmed else 'No pudimos confirmar el guardado. Reintenta sin cambiar los datos.'
            self.entry_message(status_id, fallback, 'success' if confirmed else 'error')
        finally:
            slow.cancel()
            show(overlay_id, False)
            for control in locks:
                control.disabled = False
            button.removeAttribute('aria-busy')
            button.textContent = '+ Guardar movimiento' if confirmed and not direct and self.edit_id is None else original_label
            self.movement_busy = False
            self.sync_card_expense()

    async def add_direct_income(self, event):
        if self.movement_busy:
            return
        description = element('direct-description').value.strip()
        if not description:
            self.entry_message('direct-income-form-status', 'Escribe una descripción para el ingreso.', 'error')
            return
        payload={'kind':'ingreso','category':'Otros ingresos','description':description,'amount':element('direct-amount').value,'occurred_on':element('direct-date').value,'dashboard_id':element('dashboard').value or None,'budget_bucket':element('direct-bucket').value}
        await self.submit_entry(payload, direct=True)

    def sync_movement_kind(self):
        category = element('category')
        saving = element('kind').value == 'ahorro'
        selected_is_saving = normalize_category(str(category.value)) in SAVINGS_CATEGORIES
        for group in category.querySelectorAll('optgroup'):
            excluded = (group.id == 'saving-options') != saving
            if group.id == 'income-options' and element('kind').value != 'ingreso':
                excluded = True
                if not saving and normalize_category(str(category.value)) in (*INCOME_CATEGORIES, 'otros ingresos'):
                    category.value = ''
            group.hidden = excluded
            group.disabled = excluded
        for option in category.querySelectorAll('[data-legacy]'):
            excluded = (normalize_category(str(option.value)) in SAVINGS_CATEGORIES) != saving
            option.hidden = excluded
            option.disabled = excluded
        if saving and not selected_is_saving:
            category.value = 'Ahorro'
        elif not saving and selected_is_saving:
            category.value = ''

    async def change_movement_kind(self, event):
        self.sync_movement_kind()
        if element('kind').value != 'gasto':
            element('card-expense').checked = False
            element('movement-card').value = ''
        self.sync_card_expense()

    async def save(self, event):
        if self.movement_busy:
            return
        kind = str(element('kind').value)
        description = element('description').value.strip()
        category = str(element('category').value).strip()
        if kind == 'ahorro' and normalize_category(category) not in SAVINGS_CATEGORIES:
            raise ValueError('Elige una categoría de ahorro.')
        if not description or not category: raise ValueError('Completa la descripción y la categoría.')
        payload={'kind':'gasto' if kind == 'ahorro' else kind,'description':description,'category':category,'amount':element('amount').value,'occurred_on':element('date').value,'dashboard_id':element('dashboard').value or None}
        if kind == 'gasto' and element('card-expense').checked:
            card = str(element('movement-card').value)
            if self.cards_scope != element('dashboard').value or not any(c['id'] == card for c in self.cards):
                self.entry_message('movement-form-status', 'Elige una tarjeta de este espacio.', 'error')
                return
            payload['card_id'] = card
        elif self.edit_id:
            payload['card_id'] = None
        if self.edit_id:
            original = next((m for m in self.movements if int(m['id']) == self.edit_id), None)
            if original and original.get('budget_bucket') and payload['kind'] == 'ingreso': payload['budget_bucket'] = original['budget_bucket']
        await self.submit_entry(payload, edit_id=self.edit_id)
    async def cancel(self,event):
        self.edit_id=None; element('movement-form').reset(); self.sync_card_expense(); self.sync_movement_kind(); element('date').value=date.today().isoformat(); element('form-title').textContent='Nuevo movimiento'; element('save').textContent='+   Guardar movimiento'; show('cancel',False)
    async def row_action(self,event):
        if self.movement_busy:
            return
        target=event.target
        action=target.getAttribute('data-action')
        if not action: return
        mid=int(target.getAttribute('data-id'))
        item=next((m for m in self.movements if int(m['id'])==mid),None)
        if not item: return
        if action=='delete':
            if not window.confirm('¿Deseas eliminar este movimiento?'): return
            await self.repo.delete(mid, element('dashboard').value)
            try:
                await self.load()
            except RequestError:
                notice('Movimiento eliminado. No se pudo actualizar la lista; vuelve a abrir el espacio.')
            else:
                notice('Movimiento eliminado.')
        elif action=='edit':
            if item.get('card_id') and self.cards_scope != element('dashboard').value:
                raise ValueError('No pudimos cargar las tarjetas. Recarga el espacio antes de editar.')
            self.edit_id=mid
            element('card-expense').checked = bool(item.get('card_id'))
            element('movement-card').value = item.get('card_id') or ''
            category = item['category']
            select = element('category')
            if not any(str(option.value) == category for option in select.options):
                option = document.createElement('option')
                option.value = category
                option.textContent = category + ' (categoría anterior)'
                option.setAttribute('data-legacy', '')
                select.appendChild(option)
            element('kind').value = movement_kind(item)
            self.sync_movement_kind()
            self.sync_card_expense()
            for field,key in [('description','description'),('category','category'),('amount','amount'),('date','occurred_on')]:
                element(field).value = str(item[key])
            element('form-title').textContent='Editar movimiento'; element('save').textContent='Guardar cambios'; show('cancel',True)
            self.entry_message('movement-form-status', '')
            reveal_form('form-title')

async def main():
    try:
        config=await HttpClient().request('config.json')
        if not all(config.get(k) for k in ('supabase_url','supabase_publishable_key')):
            window.goalBoot.fail('No pudimos cargar la configuración de Goal. Vuelve a intentar.'); return
        app=Application(config)
        window.claro_app = 'ready'
        # Preserve Python event handlers for the lifetime of the page.
        globals()['application']=app
        await app.start()
    except RequestError as exc: window.goalBoot.fail(str(exc))
    except Exception: window.goalBoot.fail('No pudimos iniciar Goal. Vuelve a cargar la página.')

asyncio.ensure_future(main())

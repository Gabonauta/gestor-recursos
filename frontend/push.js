// Per-device opt-in. Neither installation nor signing in enables system alerts.
(() => {
  const el = id => document.getElementById(id);
  const toggle = el('push-toggle');
  const banner = el('push-banner');
  const status = el('push-status');
  let state = null;
  let revision = 0;
  const setHidden = (node, hidden) => node.classList.toggle('hidden', hidden);
  const isSupported = () => window.isSecureContext && 'serviceWorker' in navigator
    && 'PushManager' in window && 'Notification' in window;
  const message = text => {
    status.textContent = text;
    el('push-banner-status').textContent = text;
  };
  const isDismissed = () => {
    try { return localStorage.getItem('goal_push_banner_dismissed') === '1'; }
    catch { return false; }
  };
  const keyBytes = key => Uint8Array.from(atob(key.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
  const stillCurrent = current => state === current && current.revision === revision;
  function update(current) {
    if (!stillCurrent(current)) return;
    const denied = Notification.permission === 'denied';
    setHidden(banner, current.enabled || denied || isDismissed());
    toggle.disabled = denied;
    toggle.textContent = current.enabled ? 'Desactivar en este dispositivo' : 'Activar en este dispositivo';
    message(denied ? 'Los avisos están bloqueados en los permisos de este sitio.'
      : current.enabled ? 'Avisos del sistema activados en este dispositivo.'
        : 'Recibe avisos de movimientos compartidos aunque cierres Goal.');
  }
  async function db(current, method, endpoint, body) {
    const url = new URL(current.url + '/rest/v1/goal_push_subscriptions');
    if (endpoint) url.searchParams.set('endpoint', 'eq.' + endpoint);
    if (method === 'GET') url.searchParams.set('select', 'endpoint');
    const response = await fetch(url, {
      method, headers: { apikey: current.apiKey, Authorization: 'Bearer ' + current.token,
        'Content-Type': 'application/json', Prefer: 'return=minimal' },
      body: body ? JSON.stringify(body) : undefined,
      signal: AbortSignal.timeout(6000),
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw Object.assign(Error('No se pudo guardar la suscripción.'), { code: error.code });
    }
    return method === 'GET' ? await response.json() : null;
  }
  async function persist(current, sub) {
    const { endpoint, keys } = sub.toJSON();
    const body = { p256dh: keys.p256dh, auth: keys.auth };
    const existing = await db(current, 'GET', endpoint);
    if (!stillCurrent(current)) throw Error('Sesión cerrada');
    if (existing.length) await db(current, 'PATCH', endpoint, body);
    else await db(current, 'POST', null, { endpoint, ...body });
  }
  async function enable() {
    const current = state;
    if (!current || current.busy || current.enabled) return;
    current.busy = true;
    toggle.disabled = true;
    el('push-banner-enable').disabled = true;
    message('Activando avisos…');
    try {
      const permission = await Notification.requestPermission();
      if (!stillCurrent(current)) return;
      if (permission !== 'granted') { update(current); return; }
      const manager = current.registration.pushManager;
      const subscribe = () => manager.subscribe({ userVisibleOnly: true, applicationServerKey: current.key });
      let sub = await manager.getSubscription() || await subscribe();
      try { await persist(current, sub); }
      catch (e) {
        // The same browser could still have a subscription tied to a prior account.
        if (!['23505', '42501'].includes(e.code) || !stillCurrent(current)) throw e;
        await sub.unsubscribe();
        sub = await subscribe();
        await persist(current, sub);
      }
      if (!stillCurrent(current)) {
        await sub.unsubscribe().catch(() => {});
        await db(current, 'DELETE', sub.endpoint).catch(() => {});
        return;
      }
      current.enabled = true;
      update(current);
    } catch {
      if (stillCurrent(current)) message('No pudimos activar los avisos. Abre la campana y vuelve a intentar.');
    } finally {
      if (stillCurrent(current)) {
        current.busy = false;
        toggle.disabled = Notification.permission === 'denied';
        el('push-banner-enable').disabled = false;
      }
    }
  }
  async function remove(current) {
    const sub = await current.registration?.pushManager.getSubscription();
    if (!sub) return;
    // Disable delivery even if one of the two cleanup operations fails.
    const results = await Promise.allSettled([db(current, 'DELETE', sub.endpoint), sub.unsubscribe()]);
    if (results.every(item => item.status === 'rejected')) throw Error('No se pudo quitar la suscripción');
  }
  async function disable() {
    const current = state;
    if (!current || current.busy) return;
    current.busy = true;
    toggle.disabled = true;
    try {
      await remove(current);
      current.enabled = false;
      update(current);
    } catch {
      if (stillCurrent(current)) message('No pudimos desactivar los avisos. Vuelve a intentar.');
    } finally {
      if (stillCurrent(current)) {
        current.busy = false;
        toggle.disabled = false;
      }
    }
  }
  async function start(config, token) {
    const run = ++revision;
    state = null;
    if (!config.vapidKey || !isSupported()) return;
    try {
      const registration = await Promise.race([
        navigator.serviceWorker.ready,
        new Promise((_, reject) => setTimeout(() => reject(Error('Service worker no disponible')), 5000)),
      ]);
      if (run !== revision) return;
      const key = keyBytes(config.vapidKey);
      if (key.length !== 65 || key[0] !== 4) return;
      const current = { ...config, revision: run, registration, key, token, busy: false, enabled: false };
      const sub = await registration.pushManager.getSubscription();
      if (sub && Notification.permission === 'granted') {
        current.enabled = (await db(current, 'GET', sub.endpoint)).length > 0;
      }
      if (run !== revision) return;
      state = current;
      setHidden(el('push-controls'), false);
      update(current);
    } catch {
      if (run !== revision) return;
      setHidden(el('push-controls'), false);
      toggle.disabled = true;
      message('Los avisos del sistema no están disponibles en este dispositivo por ahora.');
    }
  }
  function updateToken(token) {
    if (state) state.token = token;
  }
  function stop(revoke = true) {
    const previous = state;
    revision += 1;
    state = null;
    setHidden(banner, true);
    setHidden(el('push-controls'), true);
    // Closing the app preserves the subscription; signing out explicitly removes it.
    if (revoke && previous?.enabled) void remove(previous).catch(() => {});
  }
  el('push-banner-enable').addEventListener('click', enable);
  el('push-banner-dismiss').addEventListener('click', () => {
    try { localStorage.setItem('goal_push_banner_dismissed', '1'); } catch {}
    setHidden(banner, true);
  });
  toggle.addEventListener('click', () => state?.enabled ? disable() : enable());
  window.goalPush = { start, stop, updateToken };
})();

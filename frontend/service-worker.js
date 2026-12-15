const CACHE_NAME = 'goal-offline-v1';
const OFFLINE_URL = new URL('offline.html', self.registration.scope).href;
self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE_NAME).then(cache => cache.add(OFFLINE_URL)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', event => {
  event.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(key => key.startsWith('goal-offline-') && key !== CACHE_NAME).map(key => caches.delete(key)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', event => {
  if (event.request.mode !== 'navigate') return;
  if (!event.request.url.startsWith(self.registration.scope)) return;
  // Revalidate the app shell on each launch so an installed copy adopts fixes.
  event.respondWith(fetch(event.request, { cache: 'no-cache' }).catch(() => caches.match(OFFLINE_URL)));
});

self.addEventListener('push', event => {
  let id, kind;
  try { ({ id, kind } = event.data?.json() ?? {}); } catch {}
  if (typeof id !== 'string' || !/^\d{1,19}$/.test(id)) return;
  event.waitUntil(self.registration.showNotification(kind === 'card_cutoff' ? 'Próximo corte de tarjeta en Goal' : 'Nuevo movimiento en Goal', {
    body: 'Abre Goal para ver el detalle.',
    icon: new URL('icons/icon-192.png', self.registration.scope).href,
    tag: 'goal-movement-' + id,
    data: { id },
  }));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const id = event.notification.data?.id;
  if (typeof id !== 'string' || !/^\d{1,19}$/.test(id)) return;
  const target = new URL(self.registration.scope);
  target.searchParams.set('goal_notice', id);
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    const existing = windows.find(client => client.url.startsWith(self.registration.scope));
    if (existing) {
      try {
        const moved = await existing.navigate(target.href);
        if (moved) return await moved.focus();
      } catch {}
    }
    return self.clients.openWindow(target.href);
  })());
});

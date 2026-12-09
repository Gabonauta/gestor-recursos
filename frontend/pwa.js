(() => {
  if ('serviceWorker' in navigator) {
    const register = () => navigator.serviceWorker.register('./service-worker.js', {
      updateViaCache: 'none',
    }).catch(() => {});
    if (document.readyState === 'complete') void register();
    else window.addEventListener('load', register, { once: true });
  }

  // Ask Chrome to protect the installed app's site data from storage pressure.
  // Never bypass a browser setting that forbids or clears the site's data.
  async function preserveStorage() {
    const android = navigator.userAgentData?.platform === 'Android' || /Android/i.test(navigator.userAgent);
    if (!android || !window.matchMedia('(display-mode: standalone)').matches || !navigator.storage?.persist) return;
    try {
      if (!(await navigator.storage.persisted())) await navigator.storage.persist();
    } catch {}
  }
  window.goalPwa = { preserveStorage };
})();

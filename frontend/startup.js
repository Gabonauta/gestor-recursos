// Independent of PyScript so a failed or slow runtime never leaves a frozen loader.
(() => {
  const status = document.getElementById('app-progress');
  const text = document.getElementById('progress-text');
  const notice = document.getElementById('notice');
  const reload = document.getElementById('reload-goal');
  let ready = false;
  const slow = setTimeout(() => {
    text.textContent = 'Goal está tardando más de lo habitual en abrir…';
  }, 5000);
  const timeout = setTimeout(() => fail(), 35000);

  function finish() {
    ready = true;
    clearTimeout(slow);
    clearTimeout(timeout);
    status.classList.add('hidden');
    reload.classList.add('hidden');
    notice.classList.add('hidden');
  }
  function fail(message) {
    finish();
    notice.textContent = message || (navigator.onLine
      ? 'No pudimos iniciar Goal. Vuelve a cargar la página.'
      : 'No tienes conexión a internet. Conéctate y vuelve a cargar Goal.');
    notice.classList.add('error');
    notice.classList.remove('hidden');
    reload.classList.remove('hidden');
  }
  function onLoadError(event) {
    if (!ready && event.target.id === 'goal-runtime') fail();
  }

  reload.addEventListener('click', () => location.reload());
  window.addEventListener('error', onLoadError, true);
  window.goalBoot = {finish, fail};
})();

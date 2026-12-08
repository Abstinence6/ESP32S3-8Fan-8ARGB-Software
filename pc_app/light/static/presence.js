/* Explicit controller policy and one-time USB pairing; no automatic writes. */
(() => {
  'use strict';
  const root = document.getElementById('light-presence');
  if (!root) return;
  root.innerHTML = '<h4>Присутність ПК і відновлення сцени</h4>' +
    '<p class="case-help">Heartbeat показує зв’язок із Light. Події Windows повідомляють про сон, пробудження та завершення сеансу; фізичний стан PWR_LED зчитується окремо. При раптовому вимкненні діє тайм-аут.</p>' +
    '<div class="case-actions"><button id="presence-read" type="button">Зчитати політику</button></div>' +
    '<form id="presence-form" class="case-form" hidden>' +
    '<label><input id="presence-enabled" type="checkbox"> Гасити ARGB, коли ПК відсутній</label>' +
    '<label>Тайм-аут, с <input id="presence-timeout" type="number" min="5" max="600" step="1" required></label>' +
    '<label>Після запуску контролера <select id="presence-startup"><option value="standalone">Автономна сцена до першого зв’язку</option><option value="wait">Очікувати перший зв’язок із ПК</option></select></label>' +
    '<label><input id="presence-host-events" type="checkbox"> Враховувати події сну та завершення сеансу Windows</label>' +
    '<label><input id="presence-restore" type="checkbox"> Повертати попередню сцену після зовнішнього RGB-потоку</label>' +
    '<button id="presence-save" type="submit">Зберегти політику</button></form>' +
    '<p id="presence-status" class="case-help" role="status">Зчитайте політику поточного контролера.</p>' +
    '<p id="presence-host" class="case-help"></p>' +
    '<h4>Сполучення для повного LAN-керування</h4>' +
    '<p class="case-help">Один раз підключіть USB і сполучіть цей ПК з контролером. Потім керування, профілі, RGB-потоки й OTA працюють через LAN. Локальний ключ зберігається у профілі користувача; не передавайте файл ключів іншим.</p>' +
    '<div class="case-actions"><button id="pairing-read" type="button">Зчитати сполучення USB</button>' +
    '<button id="pairing-install" type="button" disabled>Сполучити цей ПК через USB</button></div>' +
    '<p id="pairing-status" class="case-help" role="status"></p>' +
    '<p id="presence-error" class="ui-status" role="alert" hidden></p>';
  const node = id => document.getElementById(id), api = () => window.FanARGBLight;
  let session = null, policy = null, pairing = null, pending = false, state = null;
  function error(text = '') { node('presence-error').textContent = text; node('presence-error').hidden = !text; }
  function valid(value) {
    return value && Object.keys(value).sort().join(',') === 'enabled,host_events,restore_stream,startup,timeout_ms' &&
      ['enabled', 'host_events', 'restore_stream'].every(key => typeof value[key] === 'boolean') &&
      Number.isInteger(value.timeout_ms) && value.timeout_ms >= 5000 && value.timeout_ms <= 600000 &&
      value.timeout_ms % 1000 === 0 && ['standalone', 'wait'].includes(value.startup);
  }
  function setPolicy(result) {
    if (typeof result?.supported !== 'boolean' || (result.supported && !valid(result.policy))) throw new Error('Некоректна відповідь політики ПК.');
    policy = result.supported ? result.policy : null;
    if (policy) {
      node('presence-enabled').checked = policy.enabled;
      node('presence-timeout').value = policy.timeout_ms / 1000;
      node('presence-startup').value = policy.startup;
      node('presence-host-events').checked = policy.host_events;
      node('presence-restore').checked = policy.restore_stream;
    }
    node('presence-status').textContent = policy ? 'Політику підтверджено контролером.' : 'Ця прошивка не підтримує налаштування політики ПК.';
  }
  function setPairing(result) {
    if (typeof result?.supported !== 'boolean' || (result.supported &&
      (typeof result.paired !== 'boolean' || typeof result.remembered !== 'boolean' ||
       !(result.key_id === null || /^[0-9a-f]{16}$/.test(result.key_id))))) throw new Error('Некоректна відповідь сполучення.');
    pairing = result;
    node('pairing-status').textContent = !result.supported ? 'Оновіть прошивку для захищеного LAN.' :
      result.remembered ? 'Цей ПК сполучено з контролером.' : result.paired ?
        'Контролер має ключ іншого ПК. Повторне сполучення замінить його.' : 'Контролер ще не сполучено.';
  }
  function render() {
    const hooks = api(), current = hooks?.managedSession?.() ?? null;
    if (current !== session) {
      session = current; policy = pairing = null;
      node('presence-status').textContent = 'Зчитайте політику поточного контролера.';
      node('pairing-status').textContent = state?.lan?.authenticated ? 'Захищене LAN-з’єднання підтверджено.' : '';
    }
    node('presence-form').hidden = !policy;
    node('presence-read').disabled = pending || !session;
    node('presence-save').disabled = pending || !session || !policy;
    for (const input of node('presence-form').querySelectorAll('input,select')) input.disabled = pending || !session;
    node('pairing-read').disabled = pending || !hooks?.usbSession?.();
    node('pairing-install').disabled = pending || !hooks?.usbSession?.() || !pairing?.supported || pairing.remembered;
    const labels = {AWAKE: 'ПК повідомив про активний сеанс', SUSPEND: 'ПК повідомив про сон',
      SESSION_END: 'ПК повідомив про завершення сеансу', UNKNOWN: 'Подія ОС не визначає стан живлення'};
    node('presence-host').textContent = labels[state?.host_lifecycle?.state] ?? '';
  }
  async function perform(path, body, receive, usb = false) {
    const hooks = api();
    if (!hooks || pending || !(usb ? hooks.usbSession() : hooks.managedSession())) return;
    pending = true; error(); render();
    try {
      await hooks.workspaceAction(() => !!(usb ? hooks.usbSession() : hooks.managedSession()),
        () => hooks.request(path, body), receive);
    } catch (failure) { error(failure.message || 'Не вдалося підтвердити налаштування.'); }
    finally { pending = false; render(); }
  }
  node('presence-read').addEventListener('click', () => perform('/api/pc/presence/read', {}, setPolicy));
  node('pairing-read').addEventListener('click', () => perform('/api/pairing/read', {}, setPairing, true));
  node('pairing-install').addEventListener('click', () => {
    if (!window.confirm('Сполучити цей ПК через USB? Попередній ключ LAN контролера буде замінено, якщо він відрізняється.')) return;
    perform('/api/pairing/install', {confirm: true}, setPairing, true);
  });
  node('presence-form').addEventListener('submit', event => {
    event.preventDefault();
    const value = {enabled: node('presence-enabled').checked, timeout_ms: Number(node('presence-timeout').value) * 1000,
      startup: node('presence-startup').value, host_events: node('presence-host-events').checked,
      restore_stream: node('presence-restore').checked};
    if (!valid(value)) { error('Задайте тайм-аут цілим числом від 5 до 600 секунд.'); return; }
    perform('/api/pc/presence/set', {policy: value, confirm: true}, result => {
      setPolicy(result);
      if (!policy || Object.keys(value).some(key => policy[key] !== value[key])) throw new Error('Контролер підтвердив іншу політику; зчитайте стан знову.');
    });
  });
  window.addEventListener('light-state', event => { state = event.detail; render(); });
  render();
})();

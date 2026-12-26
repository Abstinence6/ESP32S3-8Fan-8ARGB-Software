/* Explicit controller policy and one-time USB pairing; no automatic writes. */
(() => {
  'use strict';
  const root = document.getElementById('light-presence');
  if (!root) return;
  document.getElementById('presence-controls').innerHTML = `
    <form id="presence-form" hidden>
      <label><input id="presence-enabled" type="checkbox"> Гасити ARGB, коли ПК відсутній</label>
      <div class="presence-fields">
        <label>Як визначати присутність ПК
          <select id="presence-source">
            <option value="light">Light через USB або LAN</option>
            <option value="usb">Лише USB</option>
            <option value="ping">Ping ПК через Wi-Fi</option>
            <option value="usb_or_ping">USB або Ping ПК</option>
          </select>
        </label>
        <label id="presence-address" hidden>IPv4-адреса ПК
          <input id="presence-ip" placeholder="192.168.1.42" maxlength="15" inputmode="decimal" autocomplete="off">
        </label>
        <label>Тайм-аут, с <input id="presence-timeout" type="number" min="5" max="600" step="1" required></label>
        <label>Після запуску контролера
          <select id="presence-startup">
            <option value="standalone">Автономна сцена до першого зв’язку</option>
            <option value="wait">Очікувати перший зв’язок із ПК</option>
          </select>
        </label>
      </div>
      <p id="presence-hint" class="case-help"></p>
      <label><input id="presence-host-events" type="checkbox"> Враховувати сон і завершення сеансу Windows</label>
      <label><input id="presence-restore" type="checkbox"> Повертати попередню сцену після зовнішнього RGB-потоку</label>
    </form>
    <div class="case-actions">
      <button id="presence-save" type="submit" form="presence-form" hidden>Зберегти</button>
      <button id="presence-read" type="button">Зчитати знову</button>
      <span id="presence-status" class="case-help" role="status"></span></div>
    <p id="presence-host" class="case-help"></p>
    <p id="presence-error" class="ui-status" role="alert" hidden></p>`;
  document.getElementById('light-pairing').innerHTML =
    '<h4>Сполучення для повного LAN-керування</h4>' +
    '<p class="case-help">Один раз підключіть USB і сполучіть цей ПК з контролером. Потім керування, профілі, RGB-потоки й OTA працюють через LAN. Локальний ключ зберігається у профілі користувача; не передавайте файл ключів іншим.</p>' +
    '<div class="case-actions"><button id="pairing-read" type="button">Зчитати сполучення USB</button>' +
    '<button id="pairing-install" type="button" disabled>Сполучити цей ПК через USB</button></div>' +
    '<p id="pairing-status" class="case-help" role="status"></p>' +
    '<p id="pairing-error" class="ui-status" role="alert" hidden></p>';
  const node = id => document.getElementById(id), api = () => window.FanARGBLight;
  let session = null, policy = null, pairing = null, pending = false, state = null, recovering = false;
  function error(text = '', usb = false) {
    const output = node(usb ? 'pairing-error' : 'presence-error');
    output.textContent = text; output.hidden = !text;
  }
  const usesPing = source => ['ping', 'usb_or_ping'].includes(source);
  function validIp(ip) {
    if (typeof ip !== 'string') return false;
    const octets = ip.split('.');
    if (octets.length !== 4 || octets.some(o => !/^(0|[1-9][0-9]{0,2})$/.test(o) || Number(o) > 255)) return false;
    const [a, b] = octets.map(Number);
    return a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168);
  }
  function renderSource() {
    const source = node('presence-source').value;
    node('presence-address').hidden = !usesPing(source);
    node('presence-ip').required = usesPing(source);
    node('presence-hint').textContent = !policy?.source ? 'Для вибору USB або Ping оновіть прошивку ESP32-C6.' :
      usesPing(source) ? (source === 'usb_or_ping' ? 'Достатньо зв’язку через USB або відповіді на Ping. ' : '') +
      'Вкажіть адресу ПК у підмережі ESP32. Дозвольте відповіді ICMP на ПК. Якщо ввімкнено події Windows, після сну потрібен сигнал пробудження від Light.' :
      source === 'usb' ? 'Таймер поновлюють сигнали Light і кадри RGB через USB.' :
      'Таймер поновлюють сигнали Light та кадри RGB через USB або мережу.';
  }
  function valid(value) {
    if (!value || typeof value !== 'object') return false;
    const keys = Object.keys(value).sort().join(',');
    const base = keys === 'enabled,host_events,restore_stream,startup,timeout_ms';
    const extended = keys === 'enabled,host_events,ip,restore_stream,source,startup,timeout_ms' &&
      ['light', 'usb', 'ping', 'usb_or_ping'].includes(value.source) &&
      (usesPing(value.source) ? validIp(value.ip) : value.ip === '');
    return (base || extended) &&
      ['enabled', 'host_events', 'restore_stream'].every(key => typeof value[key] === 'boolean') &&
      Number.isInteger(value.timeout_ms) && value.timeout_ms >= 5000 && value.timeout_ms <= 600000 &&
      value.timeout_ms % 1000 === 0 && ['standalone', 'wait'].includes(value.startup);
  }
  function setPolicy(result) {
    if (typeof result?.supported !== 'boolean' || (result.supported && !valid(result.policy))) throw new Error('Некоректна відповідь політики ПК.');
    policy = result.supported ? result.policy : null;
    if (policy) {
      node('presence-source').value = policy.source || 'light';
      node('presence-ip').value = policy.ip || '';
      renderSource();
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
    // A failed state poll is not a new session. Keep drafts hidden until recovery.
    if (!state && session) {
      recovering = true;
      node('presence-form').hidden = node('presence-save').hidden = true;
      node('presence-read').disabled = node('pairing-read').disabled = node('pairing-install').disabled = true;
      node('presence-status').textContent = 'Очікуємо відновлення зв’язку…';
      return;
    }
    if (recovering && current && current === session && policy)
      node('presence-status').textContent = 'Зв’язок відновлено.';
    recovering = false;
    if (current !== session) {
      session = current; policy = pairing = null;
      node('presence-status').textContent = '';
      error(); error('', true);
      node('pairing-status').textContent = state?.lan?.authenticated ? 'Захищене LAN-з’єднання підтверджено.' : '';
    }
    const readback = hooks?.presenceReadback?.();
    const loading = !!readback?.pending;
    if (!session) node('presence-status').textContent = 'Підключіть контролер через USB або сполучене LAN.';
    else if (readback?.error) node('presence-status').textContent = readback.error;
    else if (loading) node('presence-status').textContent = 'Зчитування…';
    node('presence-form').hidden = node('presence-save').hidden = !policy;
    node('presence-read').disabled = pending || loading || !session;
    node('presence-save').disabled = pending || loading || !session || !policy;
    for (const input of node('presence-form').querySelectorAll('input,select')) input.disabled = pending || loading || !session;
    node('presence-source').disabled = pending || loading || !policy?.source;
    node('pairing-read').disabled = pending || !hooks?.usbSession?.();
    node('pairing-install').disabled = pending || !hooks?.usbSession?.() || !pairing?.supported || pairing.remembered;
    const labels = {AWAKE: 'ПК повідомив про активний сеанс', SUSPEND: 'ПК повідомив про сон',
      SESSION_END: 'ПК повідомив про завершення сеансу', UNKNOWN: 'Подія ОС не визначає стан живлення'};
    node('presence-host').textContent = labels[state?.host_lifecycle?.state] ?? '';
  }
  async function perform(path, body, receive, usb = false) {
    const hooks = api();
    if (!hooks || pending || !(usb ? hooks.usbSession() : hooks.managedSession())) return;
    pending = true; error('', usb); render();
    try {
      await hooks.workspaceAction(() => !!(usb ? hooks.usbSession() : hooks.managedSession()),
        () => hooks.request(path, body), receive);
    } catch (failure) { error(failure.message || 'Не вдалося підтвердити налаштування.', usb); }
    finally { pending = false; render(); }
  }
  root.addEventListener('toggle', () => {
    if (root.open && !policy) api()?.refreshPresence();
  });
  window.addEventListener('light-presence-read', event => {
    try { setPolicy(event.detail); error(); }
    catch (failure) { policy = null; node('presence-status').textContent = failure.message; }
  });
  node('presence-read').addEventListener('click', () => { error(); api().refreshPresence(); });
  node('presence-source').addEventListener('change', renderSource);
  node('presence-form').addEventListener('input', () => {
    node('presence-status').textContent = 'Є незбережені зміни.';
    error();
  });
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
    if (!policy || !session || pending || node('presence-save').disabled) return;
    if (policy.source) {
      value.source = node('presence-source').value;
      value.ip = usesPing(value.source) ? node('presence-ip').value.trim() : '';
      if (usesPing(value.source) && !validIp(value.ip)) { error('Вкажіть приватну IPv4-адресу ПК у мережі контролера.'); return; }
    }
    if (!valid(value)) { error('Задайте тайм-аут цілим числом від 5 до 600 секунд.'); return; }
    perform('/api/pc/presence/set', {policy: value, confirm: true}, result => {
      setPolicy(result);
      if (!policy || Object.keys(value).some(key => policy[key] !== value[key])) throw new Error('Контролер підтвердив іншу політику; зчитайте стан знову.');
    });
  });
  window.addEventListener('light-state', event => { state = event.detail; render(); });
  render();
})();

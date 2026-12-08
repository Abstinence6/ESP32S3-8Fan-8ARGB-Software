/* Counter-Strike 2 Game State Integration: explicit setup and shared RGB owner. */
(() => {
  'use strict';
  const root = document.getElementById('light-game-integration');
  if (!root) return;
  root.innerHTML = `<h4>Counter-Strike 2</h4>
    <p class="case-help">Кольори команди, здоров’я, бомби й результату раунду. Потрібна конфігурація GSI у грі та доступне підключення до контролера.</p>
    <details><summary>Налаштувати гру</summary>
      <p class="case-help">Збережіть файл <code>gamestate_integration_fanargb_light.cfg</code> у <code>Counter-Strike Global Offensive/game/csgo/cfg</code> у папці гри Steam і перезапустіть гру. Файл містить локальний секрет: не публікуйте його. Light не змінює файли гри автоматично.</p>
      <button type="button" id="game-config-export">Завантажити конфігурацію CS2</button>
      <p class="case-help">Дані надходять лише на <code>127.0.0.1:8767/gsi</code>. Увімкніть інтеграцію нижче для цього сеансу. Інші ігри не підтримуються.</p>
    </details>
    <fieldset class="game-channel-field"><legend>Канали підсвітки у грі</legend><div id="game-channels" class="game-channel-list"></div></fieldset>
    <label for="game-brightness">Яскравість гри, %</label>
    <div class="strip-brightness"><input id="game-brightness" type="range" min="0" max="100" value="25"><output id="game-brightness-value" for="game-brightness">25%</output></div>
    <div class="case-actions"><button id="game-start" type="button" disabled>Увімкнути CS2</button><button id="game-stop" type="button" disabled>Зупинити CS2</button></div>
    <p id="game-status" class="case-help" role="status">Інтеграцію вимкнено.</p><p id="game-error" class="ui-status" role="alert" hidden></p>`;
  const node = id => document.getElementById(id);
  const hooks = () => window.FanARGBLight;
  let status = {}, pending = false, reading = false, lastRead = 0, selected = new Set(), seeded = false;
  const themeNames = {blue: 'Команда CT', amber: 'Команда T', active: 'Гра', danger: 'Мало здоров’я',
    victory: 'Перемога в раунді', defeat: 'Поразка / загибель', planted: 'Бомбу встановлено'};
  const unwrap = result => result?.games || (typeof result?.game === 'object' ? result.game : result);
  function error(message) {
    node('game-error').textContent = message || '';
    node('game-error').hidden = !message;
  }
  function render() {
    const api = hooks(), channels = api?.liveChannels?.() || [], canStream = !!api?.canStream?.();
    const available = channels.filter(row => row.available).map(row => row.channel);
    if (!seeded && available.length) { selected = new Set(available); seeded = true; }
    const signature = JSON.stringify(channels.map(row => [row.channel, !!row.available]));
    if (node('game-channels').dataset.channels !== signature) {
      node('game-channels').replaceChildren();
      for (let channel = 1; channel <= 8; channel++) {
        const label = document.createElement('label'), checkbox = document.createElement('input');
        checkbox.type = 'checkbox'; checkbox.value = String(channel); checkbox.dataset.channel = String(channel);
        checkbox.addEventListener('change', () => { checkbox.checked ? selected.add(channel) : selected.delete(channel); render(); });
        label.append(checkbox, document.createTextNode(`ARGB ${String(channel).padStart(2, '0')}`));
        node('game-channels').append(label);
      }
      node('game-channels').dataset.channels = signature;
    }
    for (const checkbox of node('game-channels').querySelectorAll('input')) {
      const channel = Number(checkbox.value);
      checkbox.checked = selected.has(channel);
      checkbox.disabled = pending || !available.includes(channel);
    }
    const chosen = available.filter(channel => selected.has(channel));
    node('game-start').disabled = pending || !canStream || !chosen.length;
    node('game-start').textContent = status.enabled ? 'Застосувати CS2' : 'Увімкнути CS2';
    node('game-stop').disabled = pending || !status.enabled || !api?.deviceSession?.();
    node('game-config-export').disabled = pending;
    node('game-brightness').disabled = pending;
    node('game-brightness-value').textContent = `${node('game-brightness').value}%`;
    let message = 'Інтеграцію вимкнено.';
    if (status.enabled) message = status.fresh ? `${themeNames[status.theme] || 'Подія гри'} · RGB-потік активний.` :
      status.age_seconds == null ? 'Очікування даних CS2. Перевірте конфігурацію та відкрийте матч.' :
      status.age_seconds > 5 ? 'Дані CS2 застаріли. Кадри зупинено; контролер повертає попередню сцену.' :
      'Меню, спостереження або немає локального гравця. Кадри зупинено.';
    if (!canStream && !status.enabled) message += ' Підключіть USB або сполучене LAN.';
    node('game-status').textContent = message;
    if (status.error) error(status.error);
  }
  async function read(force = false) {
    const api = hooks();
    if (!api || reading || pending || (!force && Date.now() - lastRead < 1500)) return;
    reading = true; lastRead = Date.now();
    try { status = unwrap(await api.request('/api/games')) || {}; }
    catch (failure) { error(failure.message || 'Не вдалося зчитати ігрову інтеграцію.'); }
    finally { reading = false; render(); }
  }
  async function configure(enabled) {
    const api = hooks();
    if (!api || pending || !api.deviceSession()) return;
    const channels = api.liveChannels().filter(row => row.available && selected.has(row.channel)).map(row => row.channel);
    if (enabled && (!api.canStream() || !channels.length)) return;
    pending = true; error(''); render();
    try {
      await api.workspaceAction(() => enabled ? api.canStream() : !!api.deviceSession(),
        () => api.request('/api/games', {action: enabled ? 'start' : 'stop', channels: channels.length ? channels : [1],
          brightness: Math.round(Number(node('game-brightness').value) * 255 / 100), confirm: true}),
        result => { status = unwrap(result) || {}; });
    } catch (failure) { error(failure.message || 'Не вдалося змінити ігрову інтеграцію.'); }
    finally { pending = false; render(); await read(true); }
  }
  node('game-start').addEventListener('click', () => configure(true));
  node('game-stop').addEventListener('click', () => configure(false));
  node('game-brightness').addEventListener('input', render);
  node('game-config-export').addEventListener('click', async () => {
    const api = hooks();
    if (!api || pending) return;
    pending = true; error(''); render();
    try {
      const result = await api.request('/api/games/config', {confirm: true});
      if (result?.filename !== 'gamestate_integration_fanargb_light.cfg' || typeof result.text !== 'string') throw new Error('Некоректна конфігурація CS2.');
      const url = URL.createObjectURL(new Blob([result.text], {type: 'text/plain;charset=utf-8'}));
      const anchor = document.createElement('a'); anchor.href = url; anchor.download = result.filename;
      anchor.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (failure) { error(failure.message || 'Не вдалося експортувати конфігурацію.'); }
    finally { pending = false; render(); }
  });
  window.addEventListener('light-state', event => {
    if (event.detail?.games) status = event.detail.games;
    render(); read();
  });
  render(); read(true);
})();

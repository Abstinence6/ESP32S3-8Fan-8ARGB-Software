/* Documented game telemetry: explicit setup and the shared RGB owner. */
(() => {
  'use strict';
  const root = document.getElementById('light-game-integration');
  if (!root) return;
  root.innerHTML = `<h4>Підсвітка в іграх</h4>
    <p class="case-help">Виберіть гру та її локальну телеметрію. Підсвітка використовує доступне USB або сполучене LAN; гра працює на цьому ж ПК.</p>
    <label for="game-select">Гра / протокол</label><select id="game-select"></select>
    <label for="game-port">Локальний порт гри</label><input id="game-port" type="number" min="1" max="65535" step="1" value="8767" inputmode="numeric">
    <details><summary>Налаштувати гру</summary>
      <p id="game-setup-text" class="case-help"></p><p id="game-titles" class="case-help"></p>
      <button type="button" id="game-config-export">Завантажити налаштування</button>
      <p id="game-endpoint" class="case-help"></p>
      <p class="case-help">Light не змінює файли гри автоматично. Завантаження інструкції та вибір гри не запускають приймач. Для невказаних ігор адаптер ще не реалізовано.</p>
    </details>
    <fieldset class="game-channel-field"><legend>Канали підсвітки у грі</legend><div id="game-channels" class="game-channel-list"></div></fieldset>
    <label for="game-brightness">Яскравість гри, %</label>
    <div class="strip-brightness"><input id="game-brightness" type="range" min="0" max="100" value="25"><output id="game-brightness-value" for="game-brightness">25%</output></div>
    <div class="case-actions"><button id="game-start" type="button" disabled>Увімкнути</button><button id="game-stop" type="button" disabled>Зупинити гру</button></div>
    <p class="case-help">Додаткові ігри можуть працювати через сторонні клієнти OpenRGB, зокрема Aurora або Artemis. <a href="https://openrgb.org/sdk.html" target="_blank" rel="noopener noreferrer">Клієнти та інтеграції OpenRGB</a>. Підтримка подій залежить від клієнта; для нього виберіть джерело OpenRGB, а налаштування виконайте окремо.</p>
    <p id="game-status" class="case-help" role="status">Інтеграцію вимкнено.</p><p id="game-diagnostics" class="case-help"></p><p id="game-error" class="ui-status" role="alert" hidden></p>`;
  const node = id => document.getElementById(id);
  const hooks = () => window.FanARGBLight;
  let status = {}, pending = false, reading = false, lastRead = 0, selected = new Set(), seeded = false, catalog = [], gameSeeded = false;
  const legacy = {id: 'cs2', name: 'Counter-Strike 2', port: 8767, transport: 'http', config_kind: 'cfg',
    setup: 'Збережіть gamestate_integration_fanargb_light.cfg у game/csgo/cfg у папці Counter-Strike 2 та перезапустіть гру. CFG містить локальний секрет — не публікуйте його.'};
  const themeNames = {blue: 'Команда CT', amber: 'Команда T', active: 'Гра', danger: 'Мало здоров’я',
    victory: 'Перемога в раунді', defeat: 'Поразка / загибель', planted: 'Бомбу встановлено',
    radiant: 'Radiant', dire: 'Dire', mana: 'Мало мани', cruise: 'Рух', accelerating: 'Розгін',
    braking: 'Гальмування', shift: 'Перемикання передачі', slip: 'Ковзання', fuel: 'Мало пального', drs: 'DRS', warning: 'Попередження автомобіля'};
  const choices = () => catalog.length ? catalog : [legacy];
  const chosenGame = () => choices().find(row => row.id === node('game-select').value) || choices()[0];
  const portValue = () => Number(node('game-port').value);
  const validPort = () => node('game-port').value.trim() !== '' && Number.isInteger(portValue()) && portValue() >= 1 && portValue() <= 65535 &&
    !(chosenGame().id === 'forza' && portValue() >= 5200 && portValue() <= 5300);
  const selectionBody = () => catalog.length ? {game: chosenGame().id, port: portValue()} : {};
  const unwrap = result => result?.games || (typeof result?.game === 'object' ? result.game : result);
  function error(message) {
    node('game-error').textContent = message || '';
    node('game-error').hidden = !message;
  }
  function render() {
    if (Array.isArray(status.catalog) && status.catalog.length) catalog = status.catalog;
    const signatureGames = JSON.stringify(choices().map(row => [row.id, row.name]));
    if (node('game-select').dataset.catalog !== signatureGames) {
      const previous = node('game-select').value;
      node('game-select').replaceChildren(...choices().map(row => { const option = document.createElement('option'); option.value = row.id; option.textContent = row.name; return option; }));
      if (choices().some(row => row.id === previous)) node('game-select').value = previous;
      node('game-select').dataset.catalog = signatureGames;
    }
    if (catalog.length && !gameSeeded) {
      const initial = status.enabled && catalog.find(row => row.id === status.game) || catalog[0];
      node('game-select').value = initial.id;
      node('game-port').value = String(status.enabled ? status.port : initial.port);
      if (status.enabled && Number.isInteger(status.brightness)) node('game-brightness').value = String(Math.round(status.brightness * 100 / 255));
      gameSeeded = true;
    }
    const game = chosenGame();
    node('game-select').disabled = pending || !catalog.length;
    node('game-port').disabled = pending || !catalog.length;
    node('game-setup-text').textContent = game.setup || '';
    node('game-titles').textContent = game.titles?.length > 1 ? `Ігри: ${game.titles.join('; ')}.` : '';
    node('game-endpoint').textContent = validPort() ? `Лише ${game.transport === 'http' ? 'HTTP' : 'UDP'} 127.0.0.1:${portValue()}${game.transport === 'http' ? '/gsi' : ''}. Порт у грі та Light має збігатися.` :
      'Вкажіть цілий порт від 1 до 65535. Forza резервує 5200–5300.';
    node('game-config-export').textContent = game.config_kind === 'cfg' ? 'Завантажити CFG для гри' : 'Завантажити інструкцію';
    const api = hooks(), channels = api?.liveChannels?.() || [], canStream = !!api?.canStream?.();
    const available = channels.filter(row => row.available).map(row => row.channel);
    if (!seeded && available.length) { selected = new Set(status.enabled && status.channels?.length ? status.channels : available); seeded = true; }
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
    node('game-start').disabled = pending || !canStream || !chosen.length || !validPort();
    node('game-start').textContent = status.enabled && status.game === game.id ? 'Застосувати налаштування гри' : 'Увімкнути гру';
    node('game-stop').disabled = pending || !status.enabled || !api?.deviceSession?.();
    node('game-config-export').disabled = pending || !validPort();
    node('game-brightness').disabled = pending;
    node('game-brightness-value').textContent = `${node('game-brightness').value}%`;
    let message = 'Інтеграцію вимкнено.';
    const activeName = choices().find(row => row.id === status.game)?.name || 'гра';
    if (status.enabled) message = status.fresh ? `${activeName}: ${themeNames[status.theme] || 'Подія гри'} · RGB-потік активний.` :
      status.age_seconds == null ? `${activeName}: очікування даних. Перевірте налаштування та розпочніть гру.` :
      status.age_seconds > 5 ? `${activeName}: дані застаріли. Кадри зупинено; контролер повертає попередню сцену.` :
      'Меню, спостереження або немає локального гравця. Кадри зупинено.';
    if (!canStream && !status.enabled) message += ' Підключіть USB або сполучене LAN.';
    node('game-status').textContent = message;
    node('game-diagnostics').textContent = Number.isInteger(status.received) ?
      `Прийнято: ${status.received}; відхилено: ${status.rejected || 0}; інші пакети: ${status.ignored || 0}.${status.last_rejection ? ` Останнє відхилення: ${status.last_rejection}` : ''}` : '';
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
    if (enabled && (!api.canStream() || !channels.length || !validPort())) return;
    const selection = enabled ? selectionBody() : (catalog.length ? {game: status.game, port: status.port} : {});
    pending = true; error(''); render();
    try {
      await api.workspaceAction(() => enabled ? api.canStream() : !!api.deviceSession(),
        () => api.request('/api/games', {action: enabled ? 'start' : 'stop', channels: channels.length ? channels : [1],
          brightness: Math.round(Number(node('game-brightness').value) * 255 / 100), ...selection, confirm: true}),
        result => { status = unwrap(result) || {}; });
    } catch (failure) { error(failure.message || 'Не вдалося змінити ігрову інтеграцію.'); }
    finally { pending = false; render(); await read(true); }
  }
  node('game-start').addEventListener('click', () => configure(true));
  node('game-stop').addEventListener('click', () => configure(false));
  node('game-brightness').addEventListener('input', render);
  node('game-select').addEventListener('change', () => { node('game-port').value = String(chosenGame().port); error(''); render(); });
  node('game-port').addEventListener('input', render);
  node('game-config-export').addEventListener('click', async () => {
    const api = hooks();
    if (!api || pending || !validPort()) return;
    pending = true; error(''); render();
    try {
      const result = await api.request('/api/games/config', {...selectionBody(), confirm: true});
      if (!/^[A-Za-z0-9_-]{1,96}\.(cfg|txt)$/.test(result?.filename || '') || typeof result.text !== 'string' || result.text.length > 16384) throw new Error('Некоректна конфігурація гри.');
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

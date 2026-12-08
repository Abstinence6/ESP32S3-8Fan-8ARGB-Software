'use strict';

const byId = (id) => document.getElementById(id);
const unknown = 'Невідомо';
const number = new Intl.NumberFormat('uk-UA', {maximumFractionDigits: 3});
const isByte = (value) => Number.isInteger(value) && value >= 0 && value <= 255;
const nonempty = (value) => typeof value === 'string' && value.trim() !== '';
const validColor = (value) => typeof value === 'string' && /^#[\da-f]{6}$/i.test(value);
const effectLabels = {
  off: 'Вимкнено', solid: 'Статичний колір', rainbow: 'Веселка', external: 'Зовнішнє керування',
  native: 'Вбудований ефект', reactive: 'Реактивний', audio: 'Аудіореактивний', group: 'Груповий ефект',
};

let snapshot = null;
let reading = null;
let autoReading = null;
const readbacks = new Map();
let busy = false;
let readError = '';
let actionError = '';
let renderedPorts = '';
let renderedSensors = '';
let gpioReadback = null;
let gpioFeedback = '';
const gpioRows = [];
const gpioPinDrafts = new Map();
const gpioCountDrafts = new Map();
let lightingDiagnostics = null;
let renderedLightingDiagnostics = null;
let diagnosticResult = null;
let renderedDiagnosticJournal = '';
let lastDeviceSession = null;
const usbSession = (state = snapshot) => state?.connected && !state.firmware?.active ? state.session ?? null : null;
const lanSession = (state = snapshot) => state?.lan?.advanced && !state.firmware?.active ? state.lan.session ?? null : null;
const deviceSession = (state = snapshot) => usbSession(state) ?? lanSession(state);
const devicePort = () => lanSession() ? snapshot.lan.identity.ip : snapshot?.port;
const liveChannels = () => lanSession() ? snapshot.lan.channels : snapshot?.channels ?? [];
const hostRequest = (path) => path === '/api/pc-sensors' || path.startsWith('/api/pc-sensors/') || path.startsWith('/api/lan/') ||
  ['/api/state', '/api/connect', '/api/disconnect', '/api/auto-connect', '/api/releases/windows',
    '/api/windows-host', '/api/sensor-history'].includes(path);

function setText(id, text) {
  const node = byId(id);
  if (node.textContent !== text) node.textContent = text;
}

function showError(message) {
  setText('error', message);
  byId('error').hidden = !message;
}

function hasPort(port) {
  return snapshot?.connected === false && !snapshot.firmware?.active && !snapshot.lan?.reserved &&
    snapshot.ports.some((entry) => entry.device === port);
}

function updateConnectButton() {
  byId('connect').disabled = busy || !hasPort(byId('port').value);
}

function renderPorts() {
  const ports = snapshot?.ports ?? [];
  const select = byId('port');
  const portKey = JSON.stringify(ports);
  if (portKey !== renderedPorts) {
    const previous = select.value;
    select.replaceChildren(new Option(ports.length ? 'Оберіть порт' : 'Порти не знайдено', ''),
      ...ports.map(({device, label}) => new Option(nonempty(label) && label !== device ? `${device} · ${label}` : device, device)));
    if (hasPort(previous)) select.value = previous;
    renderedPorts = portKey;
  }
  byId('connect-form').hidden = snapshot?.connected !== false || snapshot.firmware?.active === true || snapshot.lan?.reserved === true;
  select.disabled = busy || !ports.length;
  updateConnectButton();
  const auto = snapshot?.auto_connect;
  const connected = snapshot?.connected === true;
  byId('disconnect').hidden = !connected && auto?.armed !== true;
  byId('disconnect').disabled = busy;
  setText('disconnect', connected ? 'Відключити' : 'Зупинити автопідключення');
  byId('auto-connect-setting').hidden = typeof auto?.enabled !== 'boolean';
  if (!busy) byId('auto-connect').checked = auto?.enabled === true;
  byId('auto-connect').disabled = busy || snapshot?.firmware?.active === true || snapshot?.lan?.reserved === true;
  setText('auto-connect-note', !auto?.enabled ? 'Автопідключення вимкнено.' :
    !auto.remembered ? 'Підключіть контролер з унікальним USB-серійним номером вручну один раз.' :
    auto.armed ? 'Після запуску або втрати зв’язку Light шукає лише запам’ятований контролер.' :
    'Призупинено. Підключіть контролер вручну.');
}

function controllerAddressKnown() {
  return snapshot?.connected === true && nonempty(snapshot.port);
}

function channelAvailable(channel) {
  return (controllerAddressKnown() || !!lanSession()) &&
    liveChannels().some((entry) => entry.channel === channel && entry.available === true &&
      (!lanSession() || entry.effect !== 'external'));
}

function renderChannelAvailability() {
  const channels = liveChannels();
  const available = channelIds.some(channelAvailable);
  const disconnected = snapshot?.connected === false && !snapshot.firmware?.active && !snapshot.lan?.reserved;
  const noLeds = !available && (controllerAddressKnown() || !!lanSession()) && !snapshot.firmware?.active &&
    !nonempty(snapshot.error) && channels.length === 8 && new Set(channels.map((entry) => entry.channel)).size === 8 &&
    channels.every((entry) => entry.available === false);
  const pins = currentGpio();
  const unconfigured = noLeds && ['EMPTY', 'VALID'].includes(pins?.state) && pins.effective.every((pin) => pin === -1);
  byId('channel-note').hidden = available;
  byId('channel-connect').hidden = !disconnected;
  byId('channel-gpio').hidden = !noLeds || pins?.supported === false;
  if (available) return;
  let note = 'Дані про канали недоступні.';
  if (snapshot?.firmware?.active) note = 'Триває оновлення прошивки. Дочекайтеся відновлення USB-зв’язку.';
  else if (disconnected) note = nonempty(snapshot.error) ?
    'Зв’язок із контролером через USB не встановлено. Перевірте кабель і порт та підключіться знову.' :
    'Підключіть контролер через USB, щоб зчитати канали ARGB.';
  else if (unconfigured) note = pins.pending ? 'Призначення GPIO збережено, але ще не застосовано. На контролері немає активних виходів ARGB.' :
    'На контролері немає налаштованих каналів ARGB. Перевірте призначення виходів у розділі GPIO.';
  else if (noLeds && pins?.supported && !pins.pending && pins.effective.some((pin) => pin !== -1)) {
    note = 'GPIO вже активні, але контролер повідомляє 0 LED на всіх каналах ARGB.' +
      (pins.writable ? ' Вкажіть кількість LED для підключеної стрічки в налаштуваннях GPIO.' : '');
  } else if (noLeds) note = 'Контролер повідомляє 0 LED на всіх каналах ARGB.';
  else if (lanSession() && channels.some((row) => row.effect === 'external')) note = 'Виходами керує зовнішній RGB-потік.';
  setText('channel-note', note);
}

function renderSensors() {
  const sensors = snapshot?.sensors ?? [];
  const error = nonempty(snapshot?.sensor_error) ? snapshot.sensor_error : '';
  renderPcSensorSettings(sensors.length, error);
  byId('sensor-error').hidden = !error;
  setText('sensor-error', error);
  const key = JSON.stringify(sensors);
  if (key === renderedSensors) return;
  renderedSensors = key;
  byId('sensor-note').hidden = sensors.length > 0;
  byId('sensors').replaceChildren(...sensors.map(({name, value, unit}) => {
    const row = document.createElement('div');
    const label = document.createElement('dt');
    const sample = document.createElement('dd');
    const known = Number.isFinite(value) || nonempty(value);
    const text = Number.isFinite(value) ? number.format(value) : value;
    label.textContent = name;
    sample.textContent = known ? `${text}${nonempty(unit) ? ` ${unit}` : ''}` : unknown;
    sample.toggleAttribute('data-unknown', !known);
    row.append(label, sample);
    return row;
  }));
}

let pcSensorAction = false;
const pcSensorInterval = byId('pc-sensor-interval');
const pcSensorRetry = byId('pc-sensor-retry');
const pcSensorTime = byId('pc-sensor-last-poll').querySelector('time');
const pcSensorClock = new Intl.DateTimeFormat('uk-UA', {dateStyle: 'short', timeStyle: 'medium'});

function renderPcSensorSettings(count, error) {
  const status = snapshot?.pc_sensors;
  pcSensorInterval.disabled = pcSensorAction || !status?.supported;
  pcSensorRetry.disabled = pcSensorAction || !status?.running;
  if (!pcSensorAction) pcSensorInterval.value = status?.supported ? String(status.interval_ms) : '';
  const state = !status ? 'Стан опитування невідомий.' : !status.supported ? 'Датчики ПК доступні лише у Windows.' :
    status.stale || !status.running ? 'Опитування недоступне.' : status.last_poll_ms === null ? 'Очікуємо перше опитування…' :
    count ? `Доступні показання: ${number.format(count)}.` : 'Доступних показань поки немає.';
  setText('pc-sensor-state', [state, error].filter(Boolean).join(' '));
  const observed = Number.isFinite(status?.last_poll_ms);
  byId('pc-sensor-last-poll').hidden = !observed;
  if (observed) {
    const date = new Date(status.last_poll_ms);
    if (pcSensorTime.dateTime !== date.toISOString()) {
      pcSensorTime.dateTime = date.toISOString();
      pcSensorTime.textContent = pcSensorClock.format(date);
    }
  }
  const helper = status?.helper_connected;
  setText('pc-sensor-helper', !status?.supported ? '' : `Привілейований помічник: ${
    helper === true ? 'на зв’язку.' : helper === false ? 'зв’язку немає.' : 'стан не підтверджено.'}`);
}

async function savePcSensorAction(action, payload) {
  if (pcSensorAction) return;
  pcSensorAction = true;
  renderSensors();
  setText('pc-sensor-feedback', '');
  try {
    await request(`/api/pc-sensors/${action}`, payload);
    await reading;
    const result = await request('/api/pc-sensors');
    if (snapshot && result?.pc_sensors) Object.assign(snapshot, result);
    if (action === 'interval' && result?.pc_sensors?.interval_ms !== payload.interval_ms) {
      throw new Error('Збережений інтервал не підтверджено.');
    }
    setText('pc-sensor-feedback', action === 'interval' ? 'Інтервал опитування збережено.' : 'Повторне опитування заплановано.');
  } catch (error) {
    setText('pc-sensor-feedback', messageFor(error));
  } finally {
    pcSensorAction = false;
    renderSensors();
  }
}

pcSensorInterval.addEventListener('change', () => {
  if (!pcSensorInterval.disabled) savePcSensorAction('interval', {interval_ms: Number(pcSensorInterval.value)});
});
pcSensorRetry.addEventListener('click', () => {
  if (!pcSensorRetry.disabled) savePcSensorAction('retry', {});
});

function render() {
  const lan = snapshot?.lan;
  const state = snapshot?.connected === true || lan?.session ? 'connected' : snapshot?.connected === false ? 'disconnected' : 'unknown';
  byId('status').dataset.state = state;
  setText('status', snapshot?.firmware?.active ? 'Оновлення USB' :
    lan?.session ? 'Підключено через LAN' :
    {connected: 'Підключено', disconnected: 'Не підключено', unknown: 'Стан невідомий'}[state]);
  setText('connection-note', lan?.session ? `LAN: ${lan.identity.ip} · ${lan.identity.device_id}` :
    state === 'connected' ? `Порт: ${nonempty(snapshot.port) ? snapshot.port : unknown}` :
    state === 'disconnected' ? 'Підключіть контролер, щоб керувати підсвіткою.' : 'Немає актуальних даних з локального сервера.');
  byId('operation').hidden = !busy;
  setText('operation', busy ? 'Очікуємо відповідь контролера…' : '');
  showError([...new Set([actionError, readError].filter(Boolean))].join(' '));
  renderPorts();
  renderLan();
  renderChannelAvailability();
  renderSensors();
  renderCaseReadback();
  renderChannelSetupReadback();
  refreshPreviewReadback();
  renderProfileBank();
  renderSettings();
}

function parseState(data) {
  if (typeof data?.connected !== 'boolean' || !Array.isArray(data.channels) ||
      !Array.isArray(data.sensors) || !Array.isArray(data.ports)) {
    throw new Error('Некоректні дані від локального сервера.');
  }
  return {
    ...data,
    channels: data.channels.filter((entry) => Number.isInteger(entry?.channel) && entry.channel >= 1 && entry.channel <= 8),
    sensors: data.sensors.filter((entry) => nonempty(entry?.name)),
    ports: data.ports.filter((entry) => nonempty(entry?.device)),
  };
}

async function request(path, body) {
  const headers = body === undefined ? {Accept: 'application/json'} :
    {Accept: 'application/json', 'Content-Type': 'application/json'};
  const session = usbSession();
  if (!hostRequest(path) && session) headers['X-Light-USB-Session'] = session;
  const response = await fetch(path, {
    method: body === undefined ? 'GET' : 'POST',
    mode: 'same-origin',
    cache: 'no-store',
    signal: AbortSignal.timeout(body === undefined ? 8000 : 15000),
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) {
    const error = new Error(nonempty(data?.error) ? data.error : `Помилка локального сервера (HTTP ${response.status}).`);
    error.status = response.status;
    throw error;
  }
  if (body !== undefined && (nonempty(data?.error) || data?.ok === false)) {
    throw new Error(data.error || 'Локальний сервер не підтвердив дію.');
  }
  return data;
}

function messageFor(error) {
  if (error.name === 'TimeoutError') return 'Локальний сервер не відповів вчасно.';
  return error instanceof TypeError ? 'Локальний сервер недоступний.' : error.message;
}

async function readState() {
  try {
    const next = parseState(await request('/api/state'));
    const session = deviceSession(next);
    if (lastDeviceSession !== session) {
      lastDeviceSession = session;
      for (const row of channelRows) {
        row.colorForm.reset();
        row.effectForm.reset();
      }
      readbacks.clear();
      espLayout = layoutReadyRevision = calibration = confirmedGroup = networkStatus = null;
      caseNote = effectNote = caseGroupNote = layoutNote = channelSaveStatus = '';
      channelDevices.clear();
      channelDrafts.clear();
      sceneReadbacks.clear();
      inputReadback = budgetReadback = null;
      byId('case-scene-boot').checked = false;
      byId('channel-budget-form').reset();
      showSensorChoices();
      networkSettings.mqtt = null;
      mqttBrokerDirty = false;
      byId('mqtt-broker-form').reset();
      byId('mqtt-auth-form').reset();
      setText('mqtt-feedback', '');
      if (gpioReadback || session) gpioFeedback = '';
      gpioReadback = firmwareIdentity = firmwareCompatibility = lightingDiagnostics = receiverReadback = null;
      diagnosticResult = null;
      gpioPinDrafts.clear();
      gpioCountDrafts.clear();
      byId('gpio-form').reset();
      byId('gpio-reboot-form').reset();
      byId('firmware-confirm').checked = false;
    }
    snapshot = next;
    readError = nonempty(snapshot.error) ? snapshot.error : '';
    setWifiSession(usbSession());
  } catch (error) {
    snapshot = null;
    readError = messageFor(error);
    // A failed HTTP refresh does not prove USB disconnected. Hide readback but keep the draft until the session is known.
    if (wifiSession) wifiSession.pending = true;
  }
  sampleSensors();
  render();
}

function refresh() {
  if (busy || reading) return;
  reading = readState().finally(() => {
    reading = null;
    readAutomatically(true);
  });
}

async function runAction(path, payload, stillAvailable, accept = () => {}) {
  if (busy || !stillAvailable()) return;
  const session = usbSession();
  busy = true;
  actionError = '';
  if (path === '/api/disconnect') setWifiSession(null);
  render();
  try {
    await drainReads();
    if (!stillAvailable() || (!hostRequest(path) && usbSession() !== session)) {
      throw new Error('Ціль дії більше недоступна.');
    }
    accept(await request(path, payload), session);
  } catch (error) {
    actionError = messageFor(error);
  } finally {
    // An acknowledgment is not readback; never render the submitted values as device state.
    await readState();
    busy = false;
    render();
    readAutomatically();
  }
}

byId('port').addEventListener('change', updateConnectButton);
byId('channel-connect').addEventListener('click', () => {
  const port = byId('port');
  (port.disabled ? byId('connection-title') : port).focus();
});
byId('connect-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const port = byId('port').value;
  runAction('/api/connect', {port}, () => hasPort(port));
});
byId('disconnect').addEventListener('click', () => {
  runAction('/api/disconnect', {}, () => !snapshot?.firmware?.active &&
    (snapshot?.connected === true || snapshot?.auto_connect?.armed === true));
});
byId('auto-connect').addEventListener('change', (event) => {
  runAction('/api/auto-connect', {enabled: event.target.checked}, () =>
    typeof snapshot?.auto_connect?.enabled === 'boolean' && !snapshot.firmware?.active);
});

const lanCandidate = byId('lan-candidate');
const lanIp = byId('lan-ip');
const lanChannel = byId('lan-channel');
const lanColor = byId('lan-color');
let lanCandidateKey = '';
let lanChannelKey = '';
let lanDraftKey = '';
let lanColorDirty = false;
let receiverReadback = null;
const canConnectLan = () => Boolean(snapshot?.lan && !snapshot.connected && !snapshot.firmware?.active && !snapshot.lan.reserved);
const currentLanChannel = () => snapshot?.lan?.session && snapshot.lan.channels.find(
  (row) => row.available && row.channel === Number(lanChannel.value));

function renderLan() {
  const lan = snapshot?.lan;
  byId('lan-settings').hidden = !lan;
  renderReceivers();
  byId('lan-panel').hidden = !lan?.reserved;
  byId('usb-lighting').hidden = lan?.reserved === true && !lanSession();
  byId('lan-expanded-note').hidden = !lanSession();
  if (!lan) return;
  const candidateKey = JSON.stringify(lan.candidates);
  if (candidateKey !== lanCandidateKey) {
    const previous = lanCandidate.value;
    lanCandidate.replaceChildren(new Option('Ввести IPv4 вручну', ''), ...lan.candidates.map(({ip, device_id, target}) =>
      new Option(`${device_id} · ${ip} · ${target.split('-').at(-1)}`, JSON.stringify({ip, device_id, target}))));
    if ([...lanCandidate.options].some((option) => option.value === previous)) lanCandidate.value = previous;
    lanCandidateKey = candidateKey;
  }
  byId('lan-connect-form').hidden = lan.reserved;
  byId('lan-search').disabled = busy || lan.searching;
  lanCandidate.disabled = busy || lan.searching || !lan.candidates.length;
  lanIp.disabled = busy || Boolean(lanCandidate.value);
  byId('lan-connect').disabled = busy || !canConnectLan() || !(lanCandidate.value || lanIp.value);
  byId('lan-disconnect').hidden = !lan.reserved;
  byId('lan-disconnect').disabled = busy;
  setText('lan-status', lan.error || lan.search_error || (lan.connecting ? 'Перевірка контролера LAN…' :
    lan.session ? `Підтверджений варіант: ${lan.identity.target.split('-').at(-1)}${lan.release ? ` · випуск ${lan.release}` : ''}.` :
    lan.searching ? 'Пошук контролерів…' : snapshot.connected ? 'Спочатку відключіть USB.' :
    lan.candidates.length ? `Знайдено: ${lan.candidates.length}.` : ''));

  const channels = lan.channels.filter((row) => row.available).map((row) => row.channel);
  const channelKey = JSON.stringify([lan.session, channels]);
  if (channelKey !== lanChannelKey) {
    const previous = lanChannel.value;
    lanChannel.replaceChildren(new Option('Оберіть канал', ''), ...channels.map((channel) =>
      new Option(`ARGB ${String(channel).padStart(2, '0')}`, String(channel))));
    if (lanDraftKey.startsWith(`${lan.session}:`) && channels.includes(Number(previous))) lanChannel.value = previous;
    else if (channels.length === 1) lanChannel.value = String(channels[0]);
    lanChannelKey = channelKey;
  }
  const row = currentLanChannel();
  const draftKey = `${lan.session}:${lanChannel.value}`;
  if (lanDraftKey !== draftKey) {
    lanDraftKey = draftKey;
    lanColorDirty = false;
  }
  byId('lan-lighting-form').hidden = !lan.session || !channels.length;
  setText('lan-lighting-status', !lan.session ? 'Немає підтвердженого з’єднання LAN.' :
    channels.length ? 'Стан каналів зчитано з контролера.' : 'Контролер не повідомляє активних каналів ARGB.');
  setText('lan-channel-state', row ? `${row.count} LED · ${effectLabels[row.effect] ?? unknown} · ${row.color ?? unknown}` : 'Оберіть канал.');
  if (!lanColorDirty) lanColor.value = validColor(row?.color) ? row.color : '#ffffff';
  lanChannel.disabled = busy;
  const canWrite = !busy && row && row.effect !== 'external';
  for (const id of ['lan-color', 'lan-apply-color', 'lan-rainbow', 'lan-off']) byId(id).disabled = !canWrite;
}

function renderReceivers() {
  const session = usbSession();
  byId('lan-usb-setup').hidden = !snapshot?.lan || !session;
  if (!session) return;
  const data = receiverReadback;
  const state = (enabled) => enabled ? 'дозволено' : 'вимкнено';
  const saved = (item) => data?.persistent ? ` · збережено: ${state(item.stored)}` : ' · лише до перезапуску';
  setText('lan-receiver-readback', data?.supported === false ? 'Ця прошивка не надає керування приймачами через Light.' :
    data ? `TCP LAN: ${state(data.lan.enabled)}${saved(data.lan)}${data.lan.active ? ' · є клієнт' : ''} · IPv4: ${data.lan.ip ?? '—'}. ` +
      `Прямий RGB: ${state(data.rgb.enabled)}${saved(data.rgb)}${data.rgb.listening ? ' · слухає UDP' : ''}.` : readbackStatus('receivers'));
  for (const [name, label] of [['lan', 'LAN'], ['rgb', 'прямий RGB']]) {
    const button = byId(`receiver-${name}`);
    const enabled = data?.[name]?.enabled || data?.[name]?.stored;
    button.disabled = busy || !data?.supported || (!enabled && !data.lan.ip);
    setText(button.id, `${enabled ? 'Вимкнути' : 'Дозволити'} ${label}`);
  }
}

function validateReceivers(data) {
  requireReadback(data?.supported === false || data?.supported === true &&
    typeof data.lan?.enabled === 'boolean' && typeof data.lan?.active === 'boolean' &&
    (data.lan.ip === null || nonempty(data.lan.ip)) && typeof data.rgb?.enabled === 'boolean' &&
    typeof data.rgb?.listening === 'boolean' && (!data.persistent ||
      typeof data.lan?.stored === 'boolean' && typeof data.rgb?.stored === 'boolean'), 'Некоректний стан мережевих приймачів.');
}

for (const receiver of ['lan', 'rgb']) byId(`receiver-${receiver}`).addEventListener('click', () => {
  const session = usbSession();
  if (!session || busy || !receiverReadback?.supported) return;
  const enabled = !(receiverReadback[receiver].enabled || receiverReadback[receiver].stored);
  if (!window.confirm(enabled ? (receiverReadback.persistent ?
    'Дозволити приймач без автентифікації постійно, зокрема після перезапуску ESP32? Лише для довіреної локальної мережі.' :
    'Дозволити приймач без автентифікації до перезапуску ESP32? Для постійного дозволу потрібна нова прошивка. Лише для довіреної локальної мережі.') :
    'Вимкнути приймач ESP32 та завершити його активні з’єднання?')) return;
  receiverReadback = null;
  readbacks.delete('receivers');
  runAction('/api/receivers/set', {receiver, enabled, confirm: true}, () => usbSession() === session, (data) => {
    validateReceivers(data);
    requireReadback(data[receiver]?.enabled === enabled);
    receiverReadback = data;
    readbacks.set('receivers', {});
  });
});
byId('lan-settings').addEventListener('toggle', () => {
  if (!byId('lan-settings').open || !usbSession()) return;
  if (!readbacks.get('receivers')?.pending) readbacks.delete('receivers');
  autoSelectionChanged();
});

for (const field of [lanCandidate, lanIp, lanChannel]) {
  field.addEventListener(field === lanIp ? 'input' : 'change', renderLan);
}
lanColor.addEventListener('input', () => { lanColorDirty = true; });
byId('lan-search').addEventListener('click', () => runAction('/api/lan/discover', {}, () => snapshot?.lan && !snapshot.lan.searching));
byId('lan-connect-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const selection = lanCandidate.value ? JSON.parse(lanCandidate.value) : {ip: lanIp.value, device_id: null, target: null};
  runAction('/api/lan/connect', selection, canConnectLan);
});
byId('lan-disconnect').addEventListener('click', () => runAction('/api/lan/disconnect', {}, () => snapshot?.lan?.reserved));

function applyLan(kind, value) {
  const session = snapshot?.lan?.session;
  const channel = Number(lanChannel.value);
  runAction('/api/lan/argb', {session, channel, kind, value}, () =>
    Boolean(session && snapshot?.lan?.session === session && currentLanChannel()?.channel === channel), () => {
    lanColorDirty = false;
  });
}
byId('lan-lighting-form').addEventListener('submit', (event) => {
  event.preventDefault();
  applyLan('rgb', lanColor.value);
});
byId('lan-rainbow').addEventListener('click', () => applyLan('effect', 'rainbow'));
byId('lan-off').addEventListener('click', () => applyLan('power', false));

// Case coordinates are millimetres (rear→front, glass→tray, bottom→top).
const vingaDimensions = [391, 205, 325];
const sizes = [80, 92, 120, 140];
const mounts = {
  front: ['Перед', 0, 1], rear: ['Зад', 0, -1], top: ['Верх', 2, 1], bottom: ['Низ', 2, -1],
  side: ['Бічна панель', 1, -1], tray: ['Панель за платою', 1, 1], cpu: ['Кулер CPU'], free: ['Вільне розміщення'],
};
const viewData = {
  vinga: ['Vinga Elegant', '', [[1, 0, 0], [0, 0, -1]]],
  side: ['Збоку', 'Зад ← X → Перед · Z ↑', [[1, 0, 0], [0, 0, -1]]],
  front: ['Спереду', 'Скло ← Y → Плата · Z ↑', [[0, 1, 0], [0, 0, -1]]],
  top: ['Зверху', 'Зад ← X → Перед · Y ↓', [[1, 0, 0], [0, 1, 0]]],
  iso: ['Ізометрія', 'X — глибина · Y — ширина · Z — висота', [[.866, .866, 0], [.5, -.5, -1]]],
  xy: ['ARGB XY', 'X → · Y ↓ · координати ефекту, не міліметри', [[1, 0, 0], [0, 1, 0]]],
};
const axes = ['x', 'y', 'z'];
const channelIds = Array.from({length: 8}, (_, i) => i + 1);
const padId = (ch) => String(ch).padStart(2, '0');
const dot = (a, b) => a.reduce((sum, value, i) => sum + value * b[i], 0);
const cap = (value, min, max) => Math.min(max, Math.max(min, Math.round(value)));
const tuple = (value, length, lo, hi) => Array.isArray(value) && value.length === length &&
  value.every((n) => Number.isInteger(n) && n >= lo && n <= hi);
const storageKey = 'light.case.v1';
const caseGrid = 10;
const snapToCaseGrid = (value) => Math.round(value / caseGrid) * caseGrid;
const defaultEffectXY = [[400, 40], [275, 40], [514, 165], [514, 290], [514, 415], [150, 40], [41, 185], [278, 453]];
let caseChannel = 1;
// Match the main application's 2.5D overview on first open. The v38 Vinga
// illustration remains available explicitly and existing geometry is untouched.
let caseView = 'iso';
let casePart = 'argb';
let caseAppearance = 'atx';
let caseSnap = true;
try { caseSnap = localStorage.getItem('light.case.snap') !== 'off'; } catch { /* local storage disabled */ }
let drag = null;
let caseNote = '';
let caseStoreNote = '';
let caseGroup = null;
let caseGroupNote = '';

const vingaMounts = [
  ['top', [80, 98, 312], 'out'], ['bottom', [201, 102, 13], 'in'],
  ['front', [378, 104, 252], 'in'], ['front', [378, 104, 167], 'in'],
  ['cpu', [161, 122, 214], 'out'], ['bottom', [81, 102, 13], 'in'],
  ['rear', [13, 100, 218], 'out'], ['front', [378, 98, 81], 'in'],
];
// Exploded v38 ARGB markers, not physical footprints or ESP XY coordinates.
const vingaMarkers = [[320, 40], [240, 40], [514, 163], [514, 245], [514, 327], [160, 40], [41, 185], [278, 453]];

function defaultCase() {
  return {
    geometry: {version: 2, dimensions: [...vingaDimensions], strips: channelIds.map(() => null),
      fans: vingaMounts.map(([plane, xyz, airflow]) => ({plane, xyz: [...xyz], airflow, rotation: plane === 'cpu' ? [0, 0, 90] : [0, 0, 0]}))},
    sizes: channelIds.map(() => 120),
    positions: defaultEffectXY.map(([x, y], i) => [x, y, i === 0 ? 45 : 0]),
    groups: channelIds.map(groupDefaults), group_names: channelIds.map(() => ''),
    argb_names: channelIds.map(() => ''), argb_mask: 255,
  };
}

function parseCase(value) {
  const g = value?.geometry;
  if (g?.version !== 2 || !tuple(g.dimensions, 3, 160, 1000) || !Array.isArray(g.fans) || g.fans.length !== 8 ||
      !Array.isArray(g.strips) || g.strips.length !== 8 || !tuple(value.sizes, 8, 80, 140) ||
      !value.sizes.every((size) => sizes.includes(size)) || !Array.isArray(value.positions) || value.positions.length !== 8 ||
      !value.positions.every((p) => tuple(p, 3, 0, 515) && p[0] >= 40 && p[1] >= 40 && p[1] <= 453 && p[2] <= 359) ||
      !g.fans.every((fan) => fan && Object.hasOwn(mounts, fan.plane) && ['in', 'out'].includes(fan.airflow) &&
        tuple(fan.xyz, 3, 0, 1000) && tuple(fan.rotation, 3, 0, 359)) ||
      !g.strips.every((strip) => strip === null || (tuple(strip.xyz, 3, 0, 1000) && tuple(strip.rotation, 3, 0, 359) &&
        tuple(strip.size, 3, 1, 1000) && strip.size[1] === 12 && strip.size[2] === 5)) ||
      !Array.isArray(value.groups) || value.groups.length !== 8 || !value.groups.every(validCaseGroup) ||
      !validNames(value.group_names, 48) || !validNames(value.argb_names, 32) || !isByte(value.argb_mask)) {
    throw new Error('Некоректний формат макета. Поточна чернетка не змінена.');
  }
  return value;
}

function restoreCase() {
  try {
    const stored = JSON.parse(localStorage.getItem(storageKey));
    return {draft: stored?.draft ? parseCase(stored.draft) : defaultCase(), previous: stored?.previous ? parseCase(stored.previous) : null,
      beforeImport: stored?.beforeImport ? parseCase(stored.beforeImport) : null};
  } catch {
    caseStoreNote = 'Локальне сховище недоступне або пошкоджене.';
    return {draft: defaultCase(), previous: null, beforeImport: null};
  }
}

function saveCase(previous) {
  if (JSON.stringify(draft) === JSON.stringify(previous)) return;
  priorCase = previous;
  try {
    localStorage.setItem(storageKey, JSON.stringify({draft, previous: priorCase, beforeImport: priorImport}));
    caseStoreNote = '';
  } catch {
    caseStoreNote = 'Локальне сховище недоступне: зміни лише в цій вкладці.';
  }
}

function editCase(change) {
  const previous = structuredClone(draft);
  change();
  saveCase(previous);
  renderCase();
  autoSelectionChanged();
}

function rotateXYZ(vector, angles) {
  let [x, y, z] = vector;
  const [a, b, c] = angles.map((angle) => angle * Math.PI / 180);
  [y, z] = [y * Math.cos(a) - z * Math.sin(a), y * Math.sin(a) + z * Math.cos(a)];
  [x, z] = [x * Math.cos(b) + z * Math.sin(b), -x * Math.sin(b) + z * Math.cos(b)];
  return [x * Math.cos(c) - y * Math.sin(c), x * Math.sin(c) + y * Math.cos(c), z];
}

function caseObject(index, part = 'argb') {
  const fan = draft.geometry.fans[index];
  const strip = part === 'argb' ? draft.geometry.strips[index] : null;
  const [label, fixed, sign] = strip ? ['ARGB-планка'] : mounts[fan.plane];
  const unit = (axis, s = 1) => axes.map((_, j) => j === axis ? s : 0);
  const basis = fixed === undefined
    ? (strip ? [unit(0), unit(1), unit(2)] : [unit(0), unit(2), unit(1, -1)]).map((v) => rotateXYZ(v, (strip ?? fan).rotation))
    : [...axes.keys()].filter((i) => i !== fixed).map((i) => unit(i)).concat([unit(fixed, sign)]);
  const half = (strip ? strip.size : [draft.sizes[index], draft.sizes[index], 25]).map((n) => n / 2);
  return {entry: strip ?? fan, strip, fixed, sign, label, basis, half, fan};
}

function caseExtent(basis, half, i) {
  return Math.ceil(dot(basis.map((v) => Math.abs(v[i])), half) - 1e-9);
}

function fitObject(index, xyz, part = 'argb') {
  const {entry, fixed, sign, basis, half} = caseObject(index, part);
  entry.xyz = draft.geometry.dimensions.map((d, i) => {
    if (fixed === i) return sign > 0 ? d - 13 : 13;
    const edge = caseExtent(basis, half, i);
    return d < 2 * edge ? Math.floor(d / 2) : cap(xyz[i], edge, d - edge);
  });
}

function refitCase() {
  for (let i = 0; i < 8; i++) {
    const strip = draft.geometry.strips[i];
    fitObject(i, draft.geometry.fans[i].xyz, 'fan');
    if (strip) fitObject(i, strip.xyz);
  }
}

function projectCase() {
  const matrix = viewData[caseView][2];
  if (caseView === 'vinga') return {matrix, scale: 1};
  const mm = caseView === 'xy' ? [555, 493, 0] : draft.geometry.dimensions;
  const vectors = [0, 1, 2, 3, 4, 5, 6, 7].map((mask) => mm.map((v, i) => mask & 1 << i ? v : 0));
  const extent = matrix.map((row) => vectors.map((v) => dot(v, row)));
  const lo = extent.map((row) => Math.min(...row));
  const span = extent.map((row, i) => Math.max(...row) - lo[i]);
  const scale = Math.min(466 / span[0], 344 / span[1]);
  const offset = [280, 210].map((v, i) => v - (lo[i] + span[i] / 2) * scale);
  return {matrix, scale, point: (v) => matrix.map((row, i) => offset[i] + scale * dot(v, row))};
}

function svgNode(tag, attrs = {}, text = '') {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  Object.entries(attrs).forEach(([key, value]) => node.setAttribute(key, value));
  if (text) node.textContent = text;
  return node;
}

const boxFaces = [[0, 1, 5, 4], [0, 2, 6, 4], [0, 1, 3, 2], [2, 3, 7, 6], [1, 3, 7, 5], [4, 5, 7, 6]];
const boxVertices = (lo, hi) => Array.from({length: 8}, (_, mask) => lo.map((n, i) => mask & 1 << i ? hi[i] : n));
const poly = (coords, attrs) => svgNode('polygon', {...attrs, points: coords.map((p) => p.join(',')).join(' ')});

function drawChassis(map, point) {
  const [d, w, h] = draft.geometry.dimensions;
  const caseVertices = boxVertices([0, 0, 0], [d, w, h]).map(point);
  const face = (indices, attrs) => poly(indices.map((i) => caseVertices[i]), attrs);
  for (const i of [3, 2, 4]) map.append(face(boxFaces[i], {fill: ['#141a23', '#1a212a', '#242f3b'][i % 3]}));
  const direction = {side: [0, -1, 0], front: [1, 0, 0], top: [0, 0, 1], iso: [1, -1, 1]}[caseView];
  const visibleFaces = direction.flatMap((n, axis) => !n ? [] : [(n > 0 ? [4, 3, 5] : [1, 0, 2])[axis]]);
  function part(lo, hi, color, label) {
    lo = lo.map((n, i) => cap(n, 0, draft.geometry.dimensions[i]));
    hi = hi.map((n, i) => cap(n, 0, draft.geometry.dimensions[i]));
    if (hi.some((n, i) => n <= lo[i])) return;
    const points = boxVertices(lo, hi).map(point);
    for (const i of visibleFaces) map.append(poly(boxFaces[i].map((j) => points[j]), {fill: color, stroke: '#16232f', 'stroke-width': .65}));
    if (!label) return;
    const [x, y] = point(lo.map((n, i) => (n + hi[i]) / 2));
    map.append(svgNode('text', {x, y, class: 'map-part-label'}, label));
  }
  // Structural shell follows case_artwork.build_artwork from the main app.
  // These parts are illustrative, not measured clearances or editable pins.
  part([8, w - 5, 8], [d - 8, w - 2, h - 8], '#263544');
  part([8, 8, 2], [d - 8, w - 8, 8], '#283848');
  const rail = (lo, hi) => part(lo, hi, '#465568');
  const r = 7;
  for (const x of [0, d - r]) for (const y of [0, w - r]) rail([x, y, 0], [x + r, y + r, h]);
  for (const z of [0, h - r]) {
    for (const y of [0, w - r]) rail([0, y, z], [d, y + r, z + r]);
    for (const x of [0, d - r]) rail([x, 0, z], [x + r, w, z + r]);
  }
  for (const x of [2, d - 5]) for (const y of [10, w - 20])
    part([x, y, 10], [x + 3, y + 10, h - 10], '#596a7e');
  for (const y of [20, w - 26]) part([12, y, h - 10], [d - 12, y + 6, h - 7], '#4d6072');
  for (let x = 16; x < d - 16; x += 16) part([x, 12, h - 10], [x + 3, w - 12, h - 7], '#4d6072');
  if (d >= 264 && h >= 294) {
    // Same illustrative mATX components and coordinates as the desktop
    // case_artwork model. Physical channel geometry remains independent.
    const by = w - 8, dz = Math.max(30, h - 286) - 30;
    const board = (lo, hi, color, label) => part(
      [lo[0], lo[1], lo[2] + dz], [hi[0], hi[1], hi[2] + dz], color, label);
    board([15, by, 30], [259, by + 2, 274], '#264b43', 'mATX');
    board([18, by - 27, 164], [38, by, 263], '#8194a4');
    for (let z = 171; z < 257; z += 17) board([17, by - 25, z], [20, by - 8, z + 10], '#18232e');
    const cx = 100, cz = Math.max(30, h - 286) + 175;
    part([cx - 25, by - 5, cz - 25], [cx + 25, by, cz + 25], '#8194a4');
    part([cx - 18, by - 8, cz - 18], [cx + 18, by - 5, cz + 18], '#bec9d1', 'CPU');
    board([48, by - 18, 241], [126, by, 261], '#637588');
    board([43, by - 16, 180], [60, by, 235], '#637588');
    board([191, by - 13, 57], [237, by, 91], '#637588');
    for (const x of [145, 157, 169, 181]) board([x, by - 4, 128], [x + 7, by, 261], '#151f29');
    for (const x of [145, 169]) {
      board([x + 1, by - 30, 132], [x + 6, by - 4, 257], '#435e76');
      board([x + 1, by - 31, 135], [x + 6, by - 29, 254], '#8194a4');
    }
    board([241, by - 13, 131], [253, by, 200], '#18232e');
    for (const [z, length] of [[120, 172], [78, 82], [50, 82]])
      board([44, by - 6, z], [44 + length, by, z + 5], '#151f29');
    board([106, by - 6, 153], [187, by, 173], '#394c60');
    if (d >= 380 && w >= 170 && h >= 300) {
      const py = Math.floor((w - 150) / 2), px = d - 100, pz = h - 158;
      part([px, py, pz], [px + 86, py + 150, pz + 140], '#334152', 'PSU');
      for (let z = pz + 10; z < h - 25; z += 11) part([px - 1, py + 10, z], [px + 1, py + 140, z + 4], '#4d6072');
      part([d - 36, py + 10, h - 34], [d - 20, py + 34, h - 20], '#18232e');
    }
    const gpuEnd = Math.min(d - 18, 320), gpuY = Math.max(12, by - 126);
    if (gpuEnd > 150) {
      board([15, gpuY, 88], [21, by, 148], '#8194a4');
      board([21, gpuY, 95], [gpuEnd, by - 3, 143], '#354252', 'GPU');
      board([24, gpuY - 1, 140], [gpuEnd - 3, by - 3, 144], '#526578');
      for (let x = 31; x < gpuEnd - 8; x += 13)
        board([x, gpuY - 2, 100], [x + 3, gpuY + 3, 137], '#637588');
    }
  }
  for (let i = 0; i < 8; i++) for (const b of [1, 2, 4]) {
    if (i & b) continue;
    const a = caseVertices[i]; const end = caseVertices[i | b];
    map.append(svgNode('line', {x1: a[0], y1: a[1], x2: end[0], y2: end[1], stroke: '#60778e', 'stroke-width': 2}));
  }
}

function drawCaseObject(map, point, index, part) {
  const ch = index + 1;
  const {entry, basis, half, strip, fan, label} = caseObject(index, part);
  const xy = caseView === 'xy';
  const center = xy ? [...draft.positions[index].slice(0, 2), 0] : entry.xyz;
  const shapePoint = (vec) => point(center.map((n, i) => n + (xy ? vec[i] : dot(vec, basis.map((v) => v[i])))));
  const radius = xy ? 24 : half[0] * .82;
  const box = boxVertices(half.map((n) => -n), half);
  const [cx, cy] = point(center);
  const fanOnly = part === 'fan' && draft.geometry.strips[index];
  const g = svgNode('g', {class: 'case-object', 'data-case-channel': ch, 'data-case-part': part, tabindex: 0, role: 'button',
    'aria-label': `${fanOnly ? 'FAN' : 'ARGB'} ${padId(ch)} · ${label}`, 'aria-pressed': ch === caseChannel && part === casePart});
  if (!xy) for (const indices of boxFaces) g.append(poly(indices.map((i) => shapePoint(box[i])), {class: 'map-object'}));
  if (!strip || xy) {
    const ring = Array.from({length: 28}, (_, j) => {
      const a = j * Math.PI / 14;
      return shapePoint([Math.sin(a) * radius, Math.cos(a) * radius, 0]);
    });
    g.append(poly(ring, {class: xy ? 'map-object map-ring' : 'map-ring'}));
  }
  if (!strip && !xy) {
    // Match the nine-blade physical fan illustration from the main 2.5D view.
    // The direction and basis are in the shared physical XYZ frame; this is
    // decorative only and never changes the device or the geometry model.
    const eye = {side: [0, -1, 0], front: [1, 0, 0], top: [0, 0, 1], iso: [1, -1, 1]}[caseView];
    const facing = dot(basis[2], eye);
    if (Math.abs(facing) > 1e-6) {
      const size = 2 * half[0], face = Math.sign(facing) * half[2];
      const at = (r, a) => shapePoint([size * r * Math.sin(a), size * r * Math.cos(a), face]);
      const ring = (r, n) => Array.from({length: n}, (_, j) => at(r, j * tau / n));
      g.append(poly(ring(.465, 48), {fill: '#16212c', stroke: '#788b9e', 'stroke-width': .8}));
      g.append(poly(ring(.345, 48), {fill: '#0e1620', stroke: '#53677d', 'stroke-width': .6}));
      const shape = [[.105, 0], [.19, -.06], [.29, -.16], [.335, -.13],
        [.332, .20], [.29, .33], [.21, .34], [.12, .20]];
      for (let blade = 0; blade < 9; blade++) {
        const a = blade * tau / 9;
        g.append(poly(shape.map(([r, delta]) => at(r, a + delta)),
          {class: 'map-fan-blade', fill: '#8093a8', stroke: '#334456', 'stroke-width': .55}));
      }
      g.append(poly(ring(.115, 24), {fill: '#344658', stroke: '#6c8298', 'stroke-width': .8}));
      g.append(poly(ring(.072, 20), {fill: '#5f7389'}));
    }
  }
  if (!fanOnly) {
    const theta = draft.positions[index][2] * tau / 360;
    addPreviewLeds(g, ch, 2.8, (i, n) => {
      const a = theta + i / n * tau;
      return shapePoint(strip && !xy ? [(i / Math.max(1, n - 1) * 1.7 - .85) * half[0], 0, 0] :
        [Math.sin(a) * radius, Math.cos(a) * radius, 0]);
    });
  }
  if (!strip && !xy) {
    const sign = fan.airflow === 'in' ? -1 : 1;
    const end = shapePoint([0, 0, sign * 41]);
    const [dx, dy] = [end[0] - cx, end[1] - cy];
    const length = Math.hypot(dx, dy);
    const color = sign < 0 ? '#77d8c8' : '#efc780';
    if (length > 4) {
      const [u, v] = [dx / length, dy / length];
      g.append(svgNode('line', {x1: cx, y1: cy, x2: end[0], y2: end[1], stroke: color}));
      g.append(poly([end, [end[0] - 6*u + 3*v, end[1] - 6*v - 3*u], [end[0] - 6*u - 3*v, end[1] - 6*v + 3*u]], {fill: color}));
    }
  }
  const tag = xy ? padId(ch) : strip ? `${padId(ch)} LED` : fan.plane === 'cpu' ? `CPU ${padId(ch)}` : `${padId(ch)} ${fan.airflow.toUpperCase()}`;
  g.append(svgNode('rect', {x: cx - 29, y: cy - 8, width: 58, height: 16, rx: 3, class: 'map-tag'}),
    svgNode('text', {x: cx, y: cy, class: 'map-label'}, tag),
    svgNode('rect', {x: cx - 30, y: cy - 13, width: 60, height: 26, class: 'map-pick'}));
  map.append(g);
}

function caseMarkerPoint(index, point) {
  if (caseView === 'xy') return point([...draft.positions[index].slice(0, 2), 0]);
  const xyz = caseObject(index).entry.xyz;
  if (caseView !== 'vinga') return point(xyz);
  const [depth, , height] = draft.geometry.dimensions;
  const [, [baseX, , baseZ]] = vingaMounts[index];
  const [x, y] = vingaMarkers[index];
  return [cap(x + xyz[0] - baseX * depth / vingaDimensions[0], 35, 520),
    cap(y - xyz[2] + baseZ * height / vingaDimensions[2], 35, 458)];
}

function drawVingaMarker(map, index) {
  const ch = index + 1;
  const [x, y] = caseMarkerPoint(index);
  const {label, strip} = caseObject(index);
  const group = draft.groups[caseGroup];
  const order = byId('case-show-route').checked ? group?.channels.filter(caseChannelShown).indexOf(ch) ?? -1 : -1;
  const g = svgNode('g', {class: 'case-object vinga-zone', transform: `translate(${x} ${y})`, 'data-case-channel': ch,
    'data-case-part': 'argb', tabindex: 0, role: 'button', 'aria-label': `${zoneTitle(ch)} · ${label}`,
    'aria-pressed': !group && ch === caseChannel});
  g.append(svgNode('rect', {x: -31, y: -31, width: 62, height: 62, rx: 8, class: 'map-pick vinga-tile'}));
  if (strip) g.append(svgNode('rect', {x: -25, y: -8, width: 50, height: 16, rx: 4, class: 'map-object'}));
  else g.append(svgNode('use', {href: '#argb-ring-art', transform: 'translate(-27.5 -27.5) scale(.5)', 'aria-hidden': 'true'}));
  addPreviewLeds(g, ch, strip ? 1.3 : 2.1, (i, n) => {
    const a = (draft.positions[index][2] / 360 + i / n) * tau;
    return strip ? [44 * i / Math.max(1, n - 1) - 22, 0] : [21 * Math.sin(a), -21 * Math.cos(a)];
  });
  g.append(svgNode('rect', {x: -12, y: 17, width: 24, height: 16, rx: 5, class: 'map-tag'}),
    svgNode('text', {x: 0, y: 25, class: 'map-label'}, padId(ch)));
  if (order >= 0) g.append(svgNode('circle', {cx: 22, cy: -22, r: 8, class: 'vinga-order'}),
    svgNode('text', {x: 22, y: -22, class: 'map-label'}, order + 1));
  map.append(g);
}

function drawCase() {
  const map = byId('case-drawing');
  const focused = Number(document.activeElement?.dataset.caseChannel);
  const focusPart = document.activeElement?.dataset.casePart;
  map.replaceChildren();
  map.setAttribute('viewBox', caseView === 'vinga' ? '0 0 555 493' : '0 0 560 420');
  map.dataset.appearance = caseView === 'vinga' ? caseAppearance : '';
  map.classList.toggle('vinga-grid', caseView === 'vinga' && caseSnap);
  const {point, scale} = projectCase();
  if (caseView === 'vinga') map.append(svgNode('use', {href: '#vinga-chassis', 'aria-hidden': 'true'}));
  else if (caseView === 'xy') {
    const a = point([40, 40, 0]), b = point([515, 453, 0]);
    map.append(svgNode('rect', {x: a[0], y: a[1], width: b[0] - a[0], height: b[1] - a[1], fill: '#202e3c', stroke: '#60778e'}));
    if (caseSnap) {
      const step = caseGrid * scale;
      const grid = svgNode('pattern', {id: 'case-xy-grid', patternUnits: 'userSpaceOnUse', x: a[0], y: a[1], width: step, height: step});
      grid.append(svgNode('path', {d: `M0 ${step}V0H${step}`, class: 'case-xy-grid-line'}));
      map.append(grid, svgNode('rect', {x: a[0], y: a[1], width: b[0] - a[0], height: b[1] - a[1], fill: 'url(#case-xy-grid)'}));
    }
  } else drawChassis(map, point);
  const routeChannels = byId('case-show-route').checked ? draft.groups[caseGroup]?.channels ?? [] : [];
  const points = routeChannels.filter(caseChannelShown)
    .map((ch) => caseMarkerPoint(ch - 1, point));
  if (points.length > 1) {
    const route = svgNode('g', {class: 'case-route', 'aria-hidden': 'true'});
    route.append(svgNode('polyline', {points: points.map((p) => p.join(',')).join(' '), 'stroke-dasharray': '4 4'}));
    points.slice(1).forEach(([x, y], i) => {
      const [fromX, fromY] = points[i], dx = x - fromX, dy = y - fromY;
      if (Math.hypot(dx, dy) < 10) return;
      route.append(svgNode('path', {d: 'M-5 -4L0 0 -5 4', transform:
        `translate(${fromX + .55 * dx} ${fromY + .55 * dy}) rotate(${180 * Math.atan2(dy, dx) / Math.PI})`}));
    });
    map.append(route);
  }
  const channels = channelIds.filter((ch) => draft.argb_mask & 1 << (ch - 1));
  if (caseView === 'vinga' || caseView === 'xy') {
    // Preserve the existing 2D/Vinga selection layering.
    for (const ch of channels.filter((value) => value !== caseChannel).concat(channels.includes(caseChannel) ? [caseChannel] : [])) {
      if (caseView === 'vinga') drawVingaMarker(map, ch - 1);
      else drawCaseObject(map, point, ch - 1, 'argb');
    }
  } else {
    // Main's PhysicalCaseCanvas sorts individual fan and strip objects by
    // camera depth. A strip and its fan can sit at different XYZ positions.
    const eye = {side: [0, -1, 0], front: [1, 0, 0], top: [0, 0, 1], iso: [1, -1, 1]}[caseView];
    const objects = channels.flatMap((ch) => {
      const i = ch - 1;
      return (draft.geometry.strips[i] ? ['fan', 'argb'] : ['argb'])
        .map((part) => ({i, part, depth: dot(caseObject(i, part).entry.xyz, eye)}));
    });
    objects.sort((a, b) => a.depth - b.depth);
    for (const item of objects) drawCaseObject(map, point, item.i, item.part);
  }
  if (focused) map.querySelector(`[data-case-channel="${focused}"][data-case-part="${focusPart}"]`)?.focus({preventScroll: true});
  restartCasePreview();
}

function setOptions(id, entries) {
  byId(id).replaceChildren(...entries.map(([value, label]) => new Option(label, value)));
}

function toggleCaseFields(ids, hidden) {
  for (const id of ids) byId(id).hidden = hidden;
}

function caseSelect(ch, part = 'argb', keepGroup = false) {
  caseChannel = ch;
  casePart = part;
  caseDraftFor(ch);
  if (!keepGroup) caseGroup = null;
  caseNote = '';
  renderCase();
  autoSelectionChanged();
}

function renderCase() {
  const i = caseChannel - 1;
  const dims = draft.geometry.dimensions;
  const vinga = dims.every((n, j) => n === vingaDimensions[j]);
  if (!vinga && caseView === 'vinga') caseView = 'side';
  byId('case-view').querySelector('[value="vinga"]').disabled = !vinga;
  const bar = draft.geometry.strips[i];
  if (!bar || caseView === 'xy' || caseView === 'vinga') casePart = 'argb';
  const {entry, strip, fixed, label, fan, basis, half} = caseObject(i, casePart);
  const group = draft.groups[caseGroup];
  setText('case-target', group ? draft.group_names[caseGroup] || groupFallback(caseGroup) : zoneTitle(caseChannel));
  setText('case-effect-target', zoneTitle(caseChannel));
  setText('case-inspector-label', `${strip ? 'ПЛАНКА / ' : ''}ARGB ${padId(caseChannel)}`);
  setText('case-zone-description', draft.argb_names[i] || label);
  setText('case-caption', caseView === 'xy' ? viewData.xy[0] : `${viewData[caseView][0]} · ${dims.join(' × ')} мм`);
  setText('case-axis', viewData[caseView][1]);
  setText('case-title-label', caseView === 'vinga' ? 'Vinga Elegant · mATX' : 'Корпус · 2.5D');
  for (const id of ['case-caption', 'case-axis', 'case-physical-key']) byId(id).hidden = caseView === 'vinga';
  byId('case-view').value = caseView;
  toggleCaseFields(['case-copy-xy', 'case-reset-xy'], caseView !== 'xy');
  const options = channelIds.filter((ch) => caseChannelShown(ch) || ch === caseChannel);
  const choiceKey = JSON.stringify([options, draft.argb_names]);
  if (byId('case-channel').dataset.choices !== choiceKey) {
    setOptions('case-channel', options.map((ch) => [ch, zoneTitle(ch)]));
    byId('case-channel').dataset.choices = choiceKey;
  }
  byId('case-channel').value = caseChannel;
  byId('case-kind').value = bar ? 'strip' : 'ring';
  byId('case-part').value = casePart;
  toggleCaseFields(['case-part', 'case-part-label'], !bar || caseView === 'xy');
  byId('case-length').value = strip?.size[0] ?? '';
  byId('case-mount').value = fan.plane;
  byId('case-air').value = fan.airflow;
  byId('case-size').value = draft.sizes[i];
  for (const id of ['case-angle', 'case-angle-slider']) byId(id).value = draft.positions[i][2];
  toggleCaseFields(['case-length', 'case-length-label'], !strip);
  toggleCaseFields(['case-mount', 'case-mount-label', 'case-air', 'case-air-label', 'case-size', 'case-size-label'], !!strip);
  byId('case-rotation').hidden = fixed !== undefined;
  byId('case-xy').hidden = caseView !== 'xy';
  for (const [j, name] of axes.entries()) {
    const input = byId(`case-${name}`);
    input.value = entry.xyz[j]; input.max = dims[j]; input.disabled = fixed === j;
    byId(`case-r${name}`).value = entry.rotation[j];
  }
  byId('case-legacy-x').value = draft.positions[i][0];
  byId('case-legacy-y').value = draft.positions[i][1];
  const oversize = dims.some((d, j) => 2 * caseExtent(basis, half, j) > d);
  const placementNote = fixed === undefined ? 'Положення та обертання XYZ — лише макет.' : 'Координата нормалі зафіксована на панелі. Потік — орієнтація на макеті.';
  setText('case-placement-note', oversize ? `Об’єкт виходить за габарити корпусу. ${placementNote}` : placementNote);
  renderCaseGroup();
  renderCaseReadback();
  drawEffectPreview();
  renderChannelSetup();
  drawCase();
}

function casePointer(event) {
  const matrix = byId('case-drawing').getScreenCTM();
  return new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
}

function translateCase(dx, dy, index, start, part, snap = false) {
  const {matrix, scale} = projectCase();
  if (caseView === 'xy') {
    const x = start[0] + dx / scale, y = start[1] + dy / scale;
    draft.positions[index].splice(0, 2, cap(snap && dx ? snapToCaseGrid(x) : x, 40, 515),
      cap(snap && dy ? snapToCaseGrid(y) : y, 40, 453));
    return;
  }
  const {fixed} = caseObject(index, part);
  const candidates = [0, 1, 2].filter((j) => j !== fixed);
  const [a, b] = matrix;
  let determinant = 0;
  let pair;
  for (const i of candidates) for (const j of candidates) {
    const det = a[i] * b[j] - a[j] * b[i];
    if (Math.abs(det) > Math.abs(determinant)) { determinant = det; pair = [i, j]; }
  }
  const xyz = [...start];
  if (pair) {
    const [i, j] = pair;
    xyz[i] += (b[j] * dx - a[j] * dy) / (determinant * scale);
    xyz[j] += (a[i] * dy - b[i] * dx) / (determinant * scale);
  } else {
    const i = candidates.find((j) => a[j] || b[j]);
    if (i === undefined) return;
    xyz[i] += (a[i] * dx + b[i] * dy) / ((a[i] ** 2 + b[i] ** 2) * scale);
  }
  fitObject(index, xyz, part);
}

function bindCaseEditor() {
  setOptions('case-channel', channelIds.map((ch) => [ch, `ARGB ${padId(ch)}`]));
  setOptions('case-size', sizes.map((size) => [size, `${size} мм`]));
  setOptions('case-mount', Object.entries(mounts).map(([key, [label]]) => [key, label]));
  byId('case-channel').addEventListener('change', (event) => caseSelect(Number(event.target.value), 'argb', true));
  byId('case-view').addEventListener('change', (event) => { caseView = event.target.value; renderCase(); });
  byId('case-part').addEventListener('change', (event) => {
    casePart = event.target.value;
    if (caseView === 'vinga' && casePart === 'fan') caseView = 'side';
    renderCase();
  });
  const change = (id, options, apply) => byId(id).addEventListener(options, (event) => {
    const input = event.target;
    if (!input.validity.valid || !input.value) return;
    editCase(() => apply(input.type === 'number' || input.type === 'range' ? input.valueAsNumber : input.value, caseChannel - 1));
  });
  for (const id of ['case-angle', 'case-angle-slider']) change(id, 'input', (value, i) => { draft.positions[i][2] = value; });
  change('case-size', 'change', (value, i) => { draft.sizes[i] = Number(value); fitObject(i, draft.geometry.fans[i].xyz, 'fan'); });
  change('case-air', 'change', (value, i) => { draft.geometry.fans[i].airflow = value; });
  change('case-kind', 'change', (value, i) => {
    draft.geometry.strips[i] = value === 'strip' ? {xyz: [Math.floor(draft.geometry.dimensions[0] / 2), 15, 15], size: [200, 12, 5], rotation: [0, 0, 0]} : null;
    casePart = 'argb';
    fitObject(i, caseObject(i).entry.xyz);
  });
  change('case-length', 'change', (value, i) => { const {strip} = caseObject(i); strip.size[0] = value; fitObject(i, strip.xyz); });
  change('case-mount', 'change', (value, i) => {
    const fan = draft.geometry.fans[i];
    const old = fan.plane;
    fan.plane = value;
    if (value === 'cpu' && old !== 'cpu') {
      const [d, w, h] = draft.geometry.dimensions;
      fan.xyz = [Math.min(100, d / 2), w - 81, Math.max(30, h - 286) + 175];
      fan.rotation = [0, 0, 90];
    } else if (value === 'free') {
      fan.rotation = {front: [0, 0, 90], rear: [0, 0, 270], side: [0, 0, 0], tray: [0, 0, 180], top: [270, 0, 0], bottom: [90, 0, 0]}[old] ?? fan.rotation;
    }
    fitObject(i, fan.xyz, 'fan');
  });
  for (const [j, axis] of axes.entries()) {
    change(`case-${axis}`, 'change', (value, i) => { const xyz = [...caseObject(i, casePart).entry.xyz]; xyz[j] = value; fitObject(i, xyz, casePart); });
    change(`case-r${axis}`, 'change', (value, i) => { const {entry} = caseObject(i, casePart); entry.rotation[j] = value; fitObject(i, entry.xyz, casePart); });
  }
  for (const [j, axis] of axes.slice(0, 2).entries()) change(`case-legacy-${axis}`, 'change', (value, i) => { draft.positions[i][j] = value; });
  byId('case-copy-xy').addEventListener('click', () => editCase(() => {
    const [depth, , height] = draft.geometry.dimensions;
    draft.positions.forEach((p, i) => {
      const [x, , z] = caseObject(i).entry.xyz;
      p[0] = cap(40 + x / depth * 475, 40, 515); p[1] = cap(453 - z / height * 413, 40, 453);
    });
  }));
  byId('case-reset-xy').addEventListener('click', () => editCase(() => {
    draft.positions.forEach((p, i) => p.splice(0, 2, ...defaultEffectXY[i]));
  }));
  const dimIds = ['case-depth', 'case-width', 'case-height'];
  const fillDimensions = (dims) => dims.forEach((value, i) => { byId(dimIds[i]).value = value; });
  byId('case-size-open').addEventListener('click', () => {
    fillDimensions(draft.geometry.dimensions);
    byId('case-appearance').value = caseAppearance;
    byId('case-snap').checked = caseSnap;
    byId('case-dimensions').showModal();
  });
  byId('case-vinga').addEventListener('click', () => fillDimensions(vingaDimensions));
  byId('case-cancel-size').addEventListener('click', () => byId('case-dimensions').close());
  byId('case-size-form').addEventListener('submit', (event) => {
    event.preventDefault();
    caseAppearance = byId('case-appearance').value;
    caseSnap = byId('case-snap').checked;
    try { localStorage.setItem('light.case.snap', caseSnap ? 'on' : 'off'); } catch { /* preference remains in memory */ }
    const dims = dimIds.map((id) => byId(id).valueAsNumber);
    if (dims.some((value, i) => value !== draft.geometry.dimensions[i])) {
      editCase(() => { draft.geometry.dimensions = dims; refitCase(); });
    } else drawCase();
    byId('case-dimensions').close();
  });
  byId('case-previous').addEventListener('click', () => {
    const previous = priorImport ?? priorCase;
    if (!previous) return;
    editCase(() => { draft = previous; priorImport = null; caseGroup = null; layoutNote = 'Відновлено локальну копію. ESP32 не змінено.'; });
  });

  const map = byId('case-drawing');
  map.addEventListener('pointerdown', (event) => {
    const object = event.target.closest('[data-case-channel]');
    const ch = Number(object?.dataset.caseChannel);
    if (!ch || event.button !== 0 || drag) return;
    event.preventDefault();
    const part = object.dataset.casePart;
    const index = ch - 1;
    drag = {id: event.pointerId, index, part, origin: casePointer(event), previous: structuredClone(draft),
      marker: caseView === 'vinga' ? caseMarkerPoint(index) : null, moved: false,
      xyz: [...(caseView === 'xy' ? draft.positions[index] : caseObject(index, part).entry.xyz)]};
    map.setPointerCapture(event.pointerId);
  });
  map.addEventListener('pointermove', (event) => {
    if (drag?.id !== event.pointerId) return;
    const now = casePointer(event);
    let dx = now.x - drag.origin.x, dy = now.y - drag.origin.y;
    if (!drag.moved && Math.hypot(dx, dy) < 4) return;
    drag.moved = true;
    if (caseSnap && drag.marker) {
      const [x, y] = drag.marker;
      if (Math.abs(dx) >= 1) dx = snapToCaseGrid(x + dx) - x;
      if (Math.abs(dy) >= 1) dy = snapToCaseGrid(y + dy) - y;
    }
    translateCase(dx, dy, drag.index, drag.xyz, drag.part, caseSnap);
    renderCase();
  });
  for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) map.addEventListener(type, (event) => {
    if (drag?.id !== event.pointerId) return;
    const {previous, moved, index, part} = drag;
    drag = null;
    if (type === 'pointerup') {
      if (moved) saveCase(previous);
      caseSelect(index + 1, part, moved);
    } else {
      draft = previous;
      renderCase();
    }
  });
  map.addEventListener('wheel', (event) => {
    const object = event.target.closest('[data-case-channel]');
    if (!object || !event.shiftKey || !event.deltaY || drag) return;
    event.preventDefault();
    const ch = Number(object.dataset.caseChannel);
    caseSelect(ch, object.dataset.casePart, true);
    editCase(() => { draft.positions[ch - 1][2] = (draft.positions[ch - 1][2] + (event.deltaY < 0 ? 15 : 345)) % 360; });
  }, {passive: false});
  map.addEventListener('keydown', (event) => {
    const ch = Number(event.target.dataset.caseChannel);
    if (!ch) return;
    const part = event.target.dataset.casePart;
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); caseSelect(ch, part); return; }
    const vector = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]}[event.key];
    if (!vector) return;
    event.preventDefault();
    const i = ch - 1, step = projectCase().scale * (event.shiftKey ? 10 : 1);
    const xyz = [...(caseView === 'xy' ? draft.positions[i] : caseObject(i, part).entry.xyz)];
    editCase(() => translateCase(vector[0] * step, vector[1] * step, i, xyz, part));
  });
}

const groupLayoutLabels = ['Послідовно', 'Паралельно', 'Зсув фази', 'По кільцях', 'Парні / непарні', 'Назустріч', 'Від центру', 'До центру',
  'Група · рівні кроки', 'Група · чергування кілець', 'Група · від центру', 'Простір · горизонталь', 'Простір · вертикаль', 'Простір · діагональ ↘',
  'Простір · діагональ ↙', 'Простір · радіальна хвиля', 'Простір · обертання', 'Простір · ромб', 'Простір · 2D сітка', 'Простір · спіраль',
  'Простір · хрест', 'Простір · хвиля з кута', 'Простір · шахове поле', 'Простір · орбіта', 'Простір · обертальна площина'];
// Legacy case_layout.py GROUP_PRESETS: preserve wire layout and mode IDs.
const groupPresets = [
  ["Група · біг по кільцях", 8, 4],
  ["Група · чергування кольорів", 9, 1],
  ["Група · пульс від центру", 10, 2],
  ["Група · комета по ланцюгу", 0, 5],
  ["Група · хвиля зі зсувом фази", 2, 2],
  ["Група · синхронне дихання", 1, 3],
  ["Простір · горизонтальна веселка", 11, 7],
  ["Простір · вертикальна хвиля", 12, 2],
  ["Простір · діагональна комета ↘", 13, 5],
  ["Простір · діагональний сканер ↙", 14, 6],
  ["Простір · радіальна хвиля", 15, 2],
  ["Простір · кільцева веселка", 16, 7],
  ["Простір · обертальний промінь", 16, 4],
  ["Простір · ромбова хвиля", 17, 2],
  ["Простір · 2D плазма", 18, 8],
  ["Простір · вертикальний дощ", 12, 11],
  ["Група · хвиля по ланцюгу", 0, 2],
  ["Група · подвійна комета", 0, 19],
  ["Група · зустрічні промені", 0, 20],
  ["Група · потяг імпульсів", 8, 21],
  ["Група · кольорові смуги", 2, 22],
  ["Група · театральний біг", 0, 23],
  ["Група · плавне мерехтіння", 1, 24],
  ["Група · світлячки", 0, 25],
  ["Група · метеорний дощ", 0, 26],
  ["Група · океан", 2, 27],
  ["Група · неоновий шлейф", 8, 28],
  ["Група · зміна кольору", 1, 29],
  ["Група · інтерференція", 0, 30],
  ["Простір · спіральна веселка", 19, 7],
  ["Простір · спіральні комети", 19, 19],
  ["Простір · неоновий хрест", 20, 28],
  ["Простір · імпульси з кута", 21, 21],
  ["Простір · шахові смуги", 22, 22],
  ["Простір · орбітальний градієнт", 23, 1],
  ["Простір · обертальні смуги", 24, 22],
  ["Простір · обертальна хвиля", 24, 2],
  ["Простір · вертикальні метеори", 12, 26],
  ["Простір · зустрічні промені", 11, 20],
  ["Простір · радіальна інтерференція", 15, 30],
  ["Простір · світлячки на сітці", 18, 25],
];
const nativeModes = ['Gradient', 'Wave', 'Breathe', 'Chase', 'Comet', 'Scanner', 'Rainbow drift', 'Plasma', 'Fire', 'Sparkle', 'Rain', 'Gradient flow',
  'Ripple', 'Starfield', 'Color wipe', 'Lava', 'Aurora', 'Noise', 'Dual comet', 'Collision', 'Pulse train', 'Color bands', 'Theater chase', 'Twinkle fade',
  'Fireflies', 'Meteor shower', 'Ocean', 'Neon trail', 'Color shift', 'Interference'];
const rgbArray = (hex) => hex.slice(1).match(/../g).map((byte) => parseInt(byte, 16));
const rgbHex = (rgb) => '#' + rgb.map((byte) => byte.toString(16).padStart(2, '0')).join('');
const groupRanges = {layout: [0, 24], mode: [1, 30], speed: [1, 10], bright: [0, 255], gap: [0, 64], fade: [0, 10000], direction: [0, 1]};
const groupFallback = (i) => `Група ${padId(i + 1)}`;
const caseChannelShown = (ch) => !!(draft.argb_mask & 1 << (ch - 1));
const groupDefaults = () => ({channels: [], layout: 0, gap: 0, reverse: 0, mode: 2, speed: 3, bright: 64, direction: 0,
  fade: 1200, primary: [20, 160, 255], secondary: [255, 50, 140], boot: false});

function validCaseGroup(group) {
  if (!group || !Array.isArray(group.channels) || group.channels.length > 8 || new Set(group.channels).size !== group.channels.length ||
      !group.channels.every((ch) => channelIds.includes(ch)) || !isByte(group.reverse) || typeof group.boot !== 'boolean') return false;
  const mask = group.channels.reduce((value, ch) => value | 1 << (ch - 1), 0);
  return !(group.reverse & ~mask) && ['primary', 'secondary'].every((key) => tuple(group[key], 3, 0, 255)) &&
    Object.entries(groupRanges).every(([key, [lo, hi]]) => Number.isInteger(group[key]) && group[key] >= lo && group[key] <= hi);
}

function validNames(value, length) {
  return Array.isArray(value) && value.length === 8 && value.every((name) => typeof name === 'string' && name.length <= length && !/[\u0000-\u001f]/.test(name));
}

function zoneTitle(ch) {
  const name = draft.argb_names[ch - 1];
  return `ARGB ${padId(ch)}${name ? ` · ${name}` : ''}`;
}

function visibleGroup(index) {
  const name = draft.group_names[index];
  return index === 0 || index === caseGroup || (name && name !== groupFallback(index)) || draft.groups[index].channels.length > 0;
}

function groupButton(text, handler, description = '') {
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = text;
  if (description) button.setAttribute('aria-label', description);
  button.addEventListener('click', handler);
  return button;
}

function removeGroupChannel(group, ch) {
  group.channels.splice(group.channels.indexOf(ch), 1);
  group.reverse &= ~(1 << (ch - 1));
}

function moveGroupChannel(group, from, to) {
  if (from < 0 || to < 0 || from === to || to >= group.channels.length) return;
  const ch = group.channels[from];
  editCase(() => {
    group.channels.splice(from, 1);
    group.channels.splice(to, 0, ch);
  });
  byId('case-order').querySelector(`[data-order-channel="${ch}"]`)?.focus({preventScroll: true});
}

let groupRenderKey = '';
function renderCaseGroup() {
  const group = draft.groups[caseGroup];
  const member = group?.channels.includes(caseChannel);
  byId('case-group-member-tools').hidden = !group;
  byId('case-toggle-member').disabled = !member && !caseChannelShown(caseChannel);
  setText('case-toggle-member', member ? 'Виключити з групи' : 'Додати до групи');
  byId('case-member-reverse').disabled = !member;
  byId('case-member-reverse').checked = !!(group?.reverse & 1 << (caseChannel - 1));
  const key = JSON.stringify([caseGroup, draft.group_names, draft.groups, draft.argb_names, draft.argb_mask]);
  if (key === groupRenderKey) return;
  groupRenderKey = key;
  const chips = [...draft.groups.keys()].filter(visibleGroup).map((i) => {
    const button = groupButton(draft.group_names[i] || groupFallback(i), () => { caseGroup = i; renderCase(); autoSelectionChanged(); });
    button.setAttribute('aria-pressed', caseGroup === i);
    return button;
  });
  byId('case-group-chips').replaceChildren(...chips);
  byId('case-new-group').disabled = chips.length === 8;
  byId('case-channel-return').hidden = !group;
  byId('case-order-panel').hidden = !group;
  byId('case-group-panel').hidden = !group;
  byId('case-effect-panel').hidden = !!group;
  if (!group) return;
  byId('case-group-name').value = draft.group_names[caseGroup] || groupFallback(caseGroup);
  const preset = groupPresets.findIndex(([, layout, mode]) => layout === group.layout && mode === group.mode);
  byId('case-group-preset').value = preset < 0 ? '' : preset;
  byId('case-group-boot').checked = group.boot;
  for (const key of Object.keys(groupRanges)) byId(`case-group-${key}`).value = group[key];
  for (const key of ['primary', 'secondary']) byId(`case-group-${key}`).value = rgbHex(group[key]);
  const order = byId('case-order');
  order.replaceChildren(...group.channels.map((ch, i) => {
    const slot = caseGroup;
    const item = document.createElement('li');
    item.tabIndex = 0;
    item.draggable = true;
    item.dataset.orderChannel = ch;
    item.addEventListener('dragstart', (event) => {
      event.dataTransfer.effectAllowed = 'move';
      event.dataTransfer.setData('application/x-fanargb-order', `${slot}:${ch}`);
    });
    item.addEventListener('dragover', (event) => {
      if (event.dataTransfer.types.includes('application/x-fanargb-order')) event.preventDefault();
    });
    item.addEventListener('drop', (event) => {
      event.preventDefault();
      const [sourceSlot, sourceChannel] = event.dataTransfer.getData('application/x-fanargb-order').split(':');
      if (sourceSlot === String(slot) && slot === caseGroup) moveGroupChannel(group, group.channels.indexOf(Number(sourceChannel)), i);
    });
    const row = document.createElement('div'); row.className = 'case-order-row';
    const reverse = document.createElement('input'); reverse.type = 'checkbox'; reverse.checked = !!(group.reverse & 1 << (ch - 1));
    reverse.setAttribute('aria-label', `Реверс LED ${zoneTitle(ch)}`);
    reverse.addEventListener('change', () => editCase(() => { group.reverse ^= 1 << (ch - 1); }));
    const label = document.createElement('label'); label.append(reverse, ` Реверс LED · ${zoneTitle(ch)}`);
    const move = (offset) => moveGroupChannel(group, i, i + offset);
    const removeChannel = () => {
      editCase(() => removeGroupChannel(group, ch));
      const next = order.querySelectorAll('[data-order-channel]')[Math.min(i, group.channels.length - 1)];
      (next ?? byId('case-member')).focus({preventScroll: true});
    };
    item.addEventListener('keydown', (event) => {
      if (event.key === 'Delete') { event.preventDefault(); removeChannel(); }
      else if (event.altKey && ['ArrowUp', 'ArrowDown'].includes(event.key)) {
        event.preventDefault();
        move(event.key === 'ArrowUp' ? -1 : 1);
      }
    });
    const up = groupButton('↑', () => move(-1), `Посунути ${zoneTitle(ch)} вгору`); up.disabled = i === 0;
    const down = groupButton('↓', () => move(1), `Посунути ${zoneTitle(ch)} вниз`); down.disabled = i === group.channels.length - 1;
    const remove = groupButton('×', removeChannel, `Виключити ${zoneTitle(ch)}`);
    const controls = document.createElement('div'); controls.className = 'case-order-controls';
    controls.append(up, down, remove);
    row.append(label, controls); item.append(row); return item;
  }));
  if (!group.channels.length) {
    const empty = document.createElement('li'); empty.textContent = 'У групі немає каналів.'; order.append(empty);
  }
  const choices = channelIds.filter((ch) => !group.channels.includes(ch) && caseChannelShown(ch));
  setOptions('case-member', choices.map((ch) => [ch, zoneTitle(ch)]));
  byId('case-add-member').disabled = choices.length === 0;
}

function bindCaseGroups() {
  byId('case-show-route').addEventListener('change', drawCase);
  byId('case-toggle-member').addEventListener('click', () => {
    const group = draft.groups[caseGroup], ch = caseChannel;
    if (!group) return;
    if (group.channels.includes(ch)) editCase(() => removeGroupChannel(group, ch));
    else if (caseChannelShown(ch)) editCase(() => { group.channels.push(ch); });
  });
  byId('case-member-reverse').addEventListener('change', () => {
    const group = draft.groups[caseGroup], ch = caseChannel;
    if (group?.channels.includes(ch)) editCase(() => { group.reverse ^= 1 << (ch - 1); });
  });
  setOptions('case-group-layout', groupLayoutLabels.map((label, i) => [i, label]));
  setOptions('case-group-mode', nativeModes.map((label, i) => [i + 1, label]));
  setOptions('case-group-preset', [['', 'Власні налаштування'], ...groupPresets.map(([label], i) => [i, label])]);
  byId('case-group-preset').addEventListener('change', (event) => {
    if (!event.target.value) return;
    const [, layout, mode] = groupPresets[Number(event.target.value)];
    editCase(() => Object.assign(draft.groups[caseGroup], {layout, mode}));
  });
  byId('case-new-group').addEventListener('click', () => {
    const free = draft.groups.findIndex((_, i) => !visibleGroup(i));
    if (free >= 0) editCase(() => { caseGroup = free; draft.group_names[free] = groupFallback(free); caseGroupNote = ''; });
  });
  byId('case-channel-return').addEventListener('click', () => caseSelect(caseChannel));
  byId('case-add-member').addEventListener('click', () => {
    const ch = Number(byId('case-member').value);
    const group = draft.groups[caseGroup];
    if (group && channelIds.includes(ch) && !group.channels.includes(ch)) editCase(() => { group.channels.push(ch); });
  });
  for (const key of ['name', ...Object.keys(groupRanges), 'primary', 'secondary']) byId(`case-group-${key}`).addEventListener('change', (event) => {
    const group = draft.groups[caseGroup];
    const input = event.target;
    if (!group || !input.validity.valid) return;
    editCase(() => {
      if (key === 'name') draft.group_names[caseGroup] = input.value.trim();
      else group[key] = input.type === 'color' ? rgbArray(input.value) : Number(input.value);
    });
  });
  byId('case-group-boot').addEventListener('change', (event) => editCase(() => { draft.groups[caseGroup].boot = event.target.checked; }));
}

const localEffects = {
  'preset:Static warm': ['Static warm', '#ff6e1e', 64], 'preset:Static cool': ['Static cool', '#3c82ff', 64],
  'preset:Static white': ['Static white', '#ffffff', 153], 'preset:Rainbow': ['Rainbow', null, 64],
  'preset:Off': ['Off'], static: ['Статичний', '#70c9ff', 153],
};
const effectDrafts = new Map();
const unavailableEffects = [['temperature', 'За температурою']];
const studioPresetKey = 'fanargb-light-studio-v1';
const nativeKeys = ['primary', 'secondary', 'speed', 'bright', 'direction'];
const inputDrafts = new Map();
const inputDraftIds = ['case-reactive-slot', 'case-reactive-style', 'case-reactive-low', 'case-reactive-high',
  'case-reactive-pattern', 'case-audio-style', 'case-audio-gain'];
const sceneReadbacks = new Map();
let inputReadback = null;
let budgetReadback = null;
let espLayout = null;
let layoutReadyRevision = null;
let layoutNote = '';
let effectNote = '';
let calibration = null;
let channelSaveStatus = '';
const channelRows = [];
const channelDevices = new Map();
const channelDrafts = new Map();
let confirmedGroup = null;

function comparable(value) {
  if (Array.isArray(value)) return value.map(comparable);
  if (value && typeof value === 'object') return Object.fromEntries(Object.keys(value).sort().map((key) => [key, comparable(value[key])]));
  return value;
}

const same = (a, b) => JSON.stringify(comparable(a)) === JSON.stringify(comparable(b));

function requireReadback(condition, message = 'ESP32 не підтвердив запитані значення.') {
  if (!condition) throw new Error(message);
}

async function workspaceAction(stillAvailable, action, confirm) {
  const session = deviceSession();
  if (busy || !session || !stillAvailable()) return;
  busy = true;
  actionError = '';
  render();
  try {
    await drainReads();
    requireReadback(stillAvailable() && deviceSession() === session, 'Ціль дії більше недоступна.');
    const result = await (async () => {
      try { return await action(); }
      finally { await readState(); }
    })();
    requireReadback(stillAvailable() && deviceSession() === session, 'Зв’язок або ціль змінилися; стан дії невідомий.');
    confirm(result);
  } catch (error) {
    actionError = messageFor(error);
  } finally {
    busy = false;
    render();
    readAutomatically();
  }
}

async function requestLighting(action, value) {
  const session = lanSession();
  const data = session ? await request('/api/lan/lighting', {session, action, value}) :
    await request('/api/lighting', {action, value});
  requireReadback(data?.ok === true && data.result && typeof data.result === 'object');
  return data.result;
}

function requestArgb(value) {
  const session = lanSession();
  return session ? request('/api/lan/argb', {session, ...value}) : request('/api/argb', value);
}

const sceneFamily = (effect) => effect === 'sensors' ? 'reactive' : effect === 'audio' ? 'audio' :
  effect.startsWith('native:') ? 'effect' : null;

function sceneDraft(effect) {
  const [p, s, speed, brightness, direction] = nativeKeys.map((key) => byId(`case-native-${key}`).value);
  const scene = {primary: rgbArray(p), secondary: rgbArray(s), brightness: Number(brightness)};
  const number = (key) => Number(byId(`case-${key}`).value);
  if (effect === 'audio') return {...scene, style: number('audio-style'), gain: number('audio-gain')};
  const motion = {speed: Number(speed), direction: Number(direction)};
  if (effect !== 'sensors') return {...scene, ...motion, mode: Number(effect.split(':')[1])};
  return {...scene, ...motion, source: number('reactive-slot') + 24, fallback: 0, style: number('reactive-style'),
    low: number('reactive-low'), high: number('reactive-high'), pattern: number('reactive-pattern')};
}

function rememberSceneDraft() {
  effectDrafts.set(caseChannel, {effect: byId('case-effect').value, color: byId('case-effect-color').value,
    bright: byId('case-effect-bright').value, native: nativeKeys.map((key) => byId(`case-native-${key}`).value)});
  inputDrafts.set(caseChannel, inputDraftIds.map((id) => byId(id).value));
}

function setSceneReadback(family, channel, row, load = false) {
  requireReadback(row.channel === channel && row.scene && typeof row.boot === 'boolean' && typeof row.saved === 'boolean');
  const scene = row.scene;
  sceneReadbacks.set(`${family}:${channel}`, row);
  byId('case-scene-boot').checked = row.boot;
  if (load) {
    const set = (id, value) => { byId(`case-${id}`).value = value; };
    set('native-primary', rgbHex(scene.primary));
    set('native-secondary', rgbHex(scene.secondary));
    set('native-bright', scene.brightness);
    if (family !== 'audio') {
      set('native-speed', scene.speed);
      set('native-direction', scene.direction);
    }
    if (family === 'effect') set('effect', `native:${scene.mode}`);
    if (family === 'reactive') {
      set('reactive-slot', scene.source >= 25 && scene.source <= 32 ? scene.source - 24 : 1);
      for (const key of ['style', 'low', 'high', 'pattern']) set(`reactive-${key}`, scene[key]);
      showSensorChoices();
    }
    if (family === 'audio') for (const key of ['style', 'gain']) set(`audio-${key}`, scene[key]);
    rememberSceneDraft();
  }
  const fresh = row.fresh === undefined ? '' : row.fresh ?
    (family === 'reactive' ? ` · дані на час зчитування: ${row.value / 10}` : ' · на час зчитування рівні звуку отримано') :
    ' · на час зчитування свіжих даних немає';
  effectNote = `Зчитано ESP32 · ${row.saved ? 'відповідає збереженому стану' : 'є незбережені зміни'}${fresh}.`;
  restartCasePreview();
}

function sceneStorage(op) {
  const effect = byId('case-effect').value, family = sceneFamily(effect), channel = caseChannel;
  if (!family) return;
  const row = sceneReadbacks.get(`${family}:${channel}`), boot = byId('case-scene-boot').checked;
  if (op === 'save' && (!row || !same(row.scene, sceneDraft(effect)))) return;
  const values = op === 'save' ? {channel, boot, expected: row.scene} : {channel};
  workspaceAction(() => caseChannel === channel && channelAvailable(channel) && byId('case-effect').value === effect,
    () => requestLighting(`${family}_${op}`, values), (result) => setSceneReadback(family, channel, result, op === 'get'));
}

function showSensorChoices() {
  const slot = Number(byId('case-reactive-slot').value);
  const mapped = inputReadback?.slots[slot - 1] ?? '';
  const choices = (inputReadback?.sensors ?? []).map((row) => [row.id, `${row.name} (${row.unit})`]);
  const entries = [['', 'Не призначено'], ...choices];
  if (mapped && !choices.some(([id]) => id === mapped)) entries.push([mapped, 'Призначене джерело недоступне']);
  setOptions('case-reactive-source', entries);
  byId('case-reactive-source').value = mapped;
}

function inputAction(action, value) {
  workspaceAction(() => !!usbSession(), async () => {
    const data = await request('/api/lighting/inputs', {action, value});
    requireReadback(data?.ok === true && Array.isArray(data.result?.slots) && Array.isArray(data.result?.sensors));
    return data.result;
  }, (result) => {
    inputReadback = result;
    showSensorChoices();
  });
}

function budgetAction(action) {
  const input = byId('channel-budget-ma');
  const values = action === 'budget_set' ? {budget_ma: input.valueAsNumber} : {};
  workspaceAction(() => action === 'budget_get' ? !!deviceSession() : !!usbSession(), () => requestLighting(action, values), (result) => {
    requireReadback(tuple([result.budget_ma], 1, 100, 20000) &&
      tuple([result.requested_ma, result.limited_ma], 2, 0, 82960));
    budgetReadback = result;
    input.value = result.budget_ma;
    for (const row of channelDevices.values()) row.budget_ma = result.budget_ma;
  });
}

function rgbAction(action, source, config = {}) {
  workspaceAction(() => controllerAddressKnown(), () => request('/api/rgb', {action, source, config}), (result) => {
    requireReadback(result && result.owner === (action === 'start' ? source : null));
  });
}

const studioValue = (key) => byId(`case-studio-${key}`).value;
const studioScope = (value) => document.querySelector(`input[name="case-scope"][value="${value}"]`);
const studioHasNumbers = () => ['brightness', 'speed'].every((key) => studioValue(key) !== '');
const studioTargets = () => channelIds.filter((ch) => (draft.argb_mask & 1 << (ch - 1)) && channelAvailable(ch));

function studioDraft() {
  return {mode: studioValue('mode'), colors: [studioValue('primary'), studioValue('secondary')],
    brightness: Number(studioValue('brightness')), speed: Number(studioValue('speed')), all: studioScope('all').checked};
}

function validStudioDraft(value) {
  return snapshot?.rgb?.studio_modes?.includes(value?.mode) &&
    Array.isArray(value.colors) && value.colors.length === 2 && value.colors.every(validColor) &&
    isByte(value.brightness) && Number.isInteger(value.speed) && value.speed >= 10 && value.speed <= 250 &&
    typeof value.all === 'boolean';
}

function studioPreset(load) {
  try {
    const value = load ? JSON.parse(localStorage.getItem(studioPresetKey)) : studioDraft();
    if (!validStudioDraft(value) || (!load && !studioHasNumbers())) throw new Error('Некоректний або відсутній пресет Studio.');
    if (load) {
      const [primary, secondary] = value.colors;
      for (const [key, setting] of Object.entries({mode: value.mode, brightness: value.brightness, speed: value.speed, primary, secondary})) {
        byId(`case-studio-${key}`).value = setting;
      }
      studioScope(value.all ? 'all' : 'one').checked = true;
      renderCaseReadback();
    } else localStorage.setItem(studioPresetKey, JSON.stringify(value));
    setText('case-studio-preset', load ? 'Пресет завантажено локально.' : 'Пресет збережено в цьому браузері.');
  } catch (error) {
    setText('case-studio-preset', messageFor(error));
  }
}

function renderRgb(studio, online) {
  const rgb = snapshot?.rgb;
  const modes = rgb?.studio_modes;
  const mode = byId('case-studio-mode');
  if (modes?.length && mode.options.length === 0) setOptions('case-studio-mode', modes.map((name) => [name, name]));
  const owner = rgb?.owner;
  const restarting = ['preparing', 'staged', 'restarting'].includes(snapshot?.updates?.windows?.restart);
  const canStream = !busy && !restarting && Boolean(usbSession());
  const targets = studioScope('all').checked ? studioTargets().length > 0 : online;
  for (const id of ['controls', 'actions', 'status']) byId(`case-studio-${id}`).hidden = !studio;
  for (const key of ['brightness', 'speed']) byId(`case-studio-${key}`).disabled = !studio;
  byId('case-studio-start').disabled = !canStream || !targets || !studioHasNumbers() || !validStudioDraft(studioDraft());
  byId('case-studio-stop').disabled = !canStream || owner !== 'studio';
  byId('rgb-sdk-start').disabled = !canStream || !rgb?.sdk_allowed || owner === 'sdk';
  byId('rgb-e131-start').disabled = !canStream || !rgb?.e131_address || owner === 'e131';
  byId('rgb-stop').disabled = !canStream || !owner;
  setText('rgb-sdk-address', rgb?.sdk_address ? `${rgb.sdk_address.join(':')}/TCP` : '127.0.0.1:6743/TCP');
  const label = owner === 'studio' ? `Studio · ARGB ${rgb.channels.map(padId).join(', ')}` :
    owner === 'sdk' ? 'OpenRGB SDK активний' :
    owner === 'e131' ? `E1.31 · ${rgb.e131_address.join(':')}/UDP` : 'Передавання RGB не активне';
  const status = [label, rgb?.error].filter(Boolean).join(' · ');
  setText('rgb-owner', status);
  setText('case-studio-status', status);
}

function layoutEdits(base, target) {
  const result = {};
  for (const field of ['positions', 'sizes', 'groups', 'group_names', 'argb_mask', 'argb_names']) {
    if (!same(base[field], target[field])) result[field] = target[field];
  }
  const geometry = {};
  for (const field of ['dimensions', 'fans', 'strips']) {
    const value = (layout) => field === 'fans' ? layout.geometry.fans.map(({plane, xyz, rotation}) => ({plane, xyz, rotation})) : layout.geometry[field];
    if (!same(value(base), value(target))) geometry[field] = value(target);
  }
  if (Object.keys(geometry).length) result.geometry = geometry;
  return result;
}

function readLayoutResponse(data) {
  if (!data?.writable) {
    if (typeof data?.supported === 'boolean' && data.writable === false) {
      layoutNote = data.reason || 'Запис макета не підтримується цим ESP32.';
      return null;
    }
    throw new Error('Некоректна відповідь сховища ESP32.');
  }
  requireReadback(data.supported === true && /^[a-f0-9]{64}$/.test(data.revision));
  return {revision: data.revision, layout: parseCase(data.layout)};
}

function useEspLayout() {
  if (!espLayout || !usbSession() || busy) return;
  const before = structuredClone(draft);
  // Fan airflow is local-only, never a value reported by the ESP.
  const layout = structuredClone(espLayout.layout);
  layout.geometry.fans.forEach((fan, i) => { fan.airflow = before.geometry.fans[i].airflow; });
  layoutReadyRevision = espLayout.revision;
  layoutNote = 'Макет зчитано з ESP. Попередню чернетку можна відновити.';
  editCase(() => {
    if (!same(before, layout)) priorImport = before;
    draft = layout;
  });
}

function saveEspLayout() {
  const before = structuredClone(draft);
  const baseline = espLayout;
  const changes = baseline && layoutEdits(baseline.layout, before);
  if (!usbSession() || !changes || baseline.revision !== layoutReadyRevision || !Object.keys(changes).length) return;
  workspaceAction(() => Boolean(usbSession()), async () => {
    espLayout = null; // A conflict or timeout needs a fresh GET before another save.
    readbacks.delete('layout');
    layoutNote = '';
    return readLayoutResponse(await request('/api/layout', {revision: baseline.revision, layout: changes}));
  }, (current) => {
    requireReadback(current && Object.keys(layoutEdits(before, current.layout)).length === 0);
    espLayout = current;
    layoutReadyRevision = current.revision;
    readbacks.set('layout', {});
    layoutNote = 'Збереження підтверджено зчитуванням ESP32. Потік лишається локальним.';
  });
}

function overlayAction(isCalibration) {
  const channel = caseChannel, port = devicePort();
  const enabled = !activeCalibration();
  const controls = isCalibration ? {channel, enabled} : {channel};
  workspaceAction(() => devicePort() === port && channelAvailable(channel), () =>
    requestLighting(isCalibration ? 'calibration' : 'identify', controls), (result) => {
    requireReadback(result.channel === channel && result.acknowledged === true && (!isCalibration || result.enabled === enabled));
    if (isCalibration) calibration = enabled ? {channel, port, until: Date.now() + 60000} : null;
    if (caseChannel !== channel) return;
    const label = isCalibration ? (enabled ? 'Калібрування LED прийнято (до 60 с)' : 'Зупинку калібрування LED прийнято') : 'Команду блимання прийнято';
    caseNote = `${label} · ARGB ${padId(channel)}; фізичне світло не вимірюється.`;
  });
}

const activeCalibration = () => calibration && calibration.port === devicePort() && calibration.channel === caseChannel && calibration.until > Date.now();

function groupMatches(value, group, positions) {
  if (!value?.group || !Array.isArray(value.positions) || value.positions.length !== 8) return false;
  const {fade: _fade, boot: _boot, ...wanted} = group;
  return Object.keys(wanted).every((key) => same(wanted[key], value.group[key])) && value.positions.every((p, i) =>
    p?.[2] === positions[i][2] && (group.layout < 11 || same(p, positions[i])));
}

function validateGroupReadback(value, slot) {
  const read = {...value.group, fade: 0};
  requireReadback(value.slot === slot && validCaseGroup(read) && isByte(value.active_mask) &&
    Array.isArray(value.positions) && value.positions.length === 8 && value.positions.every((p) =>
      Array.isArray(p) && p.length === 3 && tuple([p[2]], 1, 0, 359) &&
      (read.layout < 11 ? p[0] === null && p[1] === null : tuple([p[0]], 1, 40, 515) && tuple([p[1]], 1, 40, 453))));
  return read;
}

function confirmGroupReadback(value) {
  const {slot, group: read} = value;
  confirmedGroup = {slot, value};
  caseGroupNote = `Зчитано ESP32 · група ${padId(slot)} · ${read.channels.map(padId).join(' → ') || 'без каналів'} · активні канали: ${channelIds.filter((ch) => value.active_mask & 1 << (ch - 1)).map(padId).join(', ') || '—'} · автозапуск: ${read.boot ? 'так' : 'ні'} · час переходу не зчитується.`;
}

function useEspGroup() {
  if (busy || !deviceSession() || confirmedGroup?.slot !== caseGroup + 1) return;
  const {group, positions} = confirmedGroup.value;
  editCase(() => {
    draft.groups[caseGroup] = {...group, fade: draft.groups[caseGroup].fade};
    draft.positions = positions.map(([x, y, angle], i) => [x ?? draft.positions[i][0], y ?? draft.positions[i][1], angle]);
  });
}

function groupTask(action) {
  if (caseGroup === null) return;
  const slot = caseGroup + 1, port = devicePort();
  const group = structuredClone(draft.groups[slot - 1]);
  const positions = structuredClone(draft.positions);
  workspaceAction(() => !!deviceSession() && devicePort() === port &&
    (action !== 'group_set' || group.channels.every(channelAvailable)), async () => {
    if (!['group_set', 'group_save'].includes(action)) return requestLighting(action, {slot});
    const before = await requestLighting('group_get', {slot});
    requireReadback(before.slot === slot && typeof before.group?.boot === 'boolean');
    if (action === 'group_set') {
      // Applying a live effect cannot change the controller's stored boot flag.
      return requestLighting(action, {slot, group: {...group, boot: before.group.boot}, positions});
    }
    requireReadback(groupMatches(before, group, positions), 'Група ESP32 відрізняється від чернетки. Спочатку застосуйте чернетку.');
    return requestLighting(action, {slot, boot: group.boot});
  }, (value) => {
    const read = validateGroupReadback(value, slot);
    const mask = read.channels.reduce((bits, ch) => bits | 1 << (ch - 1), 0);
    if (action === 'group_set') {
      requireReadback(groupMatches(value, group, positions) && value.active_mask === mask);
    } else if (action === 'group_save') requireReadback(groupMatches(value, group, positions) && read.boot === group.boot);
    else if (action === 'group_start') requireReadback(value.active_mask === mask);
    else if (action === 'group_stop') requireReadback(value.active_mask === 0);
    confirmGroupReadback(value);
  });
}

let networkStatus = null;

function applyCaseEffect(event) {
  event.preventDefault();
  const effect = byId('case-effect').value;
  const all = document.querySelector('input[name="case-scope"]:checked').value === 'all';
  const channel = caseChannel, port = devicePort();
  const family = sceneFamily(effect);
  if (family === 'reactive' || family === 'audio') {
    if (lanSession()) return;
    const scene = sceneDraft(effect);
    workspaceAction(() => caseChannel === channel && channelAvailable(channel) && byId('case-effect').value === effect,
      () => requestLighting(`${family}_set`, {channel, scene}), (result) => {
        requireReadback(result.active === true && same(result.scene, scene));
        setSceneReadback(family, channel, result);
      });
    return;
  }
  const targets = all ? channelIds.filter(channelAvailable) : [channel];
  if (effect === 'studio') {
    const config = studioDraft();
    if (!byId('case-studio-start').disabled && validStudioDraft(config)) {
      rgbAction('start', 'studio', {channel: all ? studioTargets() : channel, mode: config.mode,
        colors: config.colors.map(rgbArray), brightness: config.brightness, speed: config.speed});
    }
    return;
  }
  const available = () => devicePort() === port && !!targets.length && targets.every(channelAvailable);
  if (effect.startsWith('native:')) {
    const [p, s, speed, brightness, direction] = nativeKeys.map((key) => byId(`case-native-${key}`).value);
    const settings = {mode: Number(effect.split(':')[1]), primary: rgbArray(p), secondary: rgbArray(s),
      speed: Number(speed), brightness: Number(brightness), direction: Number(direction)};
    workspaceAction(available, () => requestLighting('effect', {channel: all ? 'all' : channel, ...settings}), (result) => {
      requireReadback(Array.isArray(result.effects) && result.effects.length === targets.length && targets.every((ch) =>
        result.effects.some((row) => row.channel === ch && row.active === true && Object.keys(settings).every((key) => same(row[key], settings[key])))));
      if (caseChannel === channel && byId('case-effect').value === effect) effectNote = `Зчитано ESP32 · ${nativeModes[settings.mode - 1]} · ARGB ${targets.map(padId).join(', ')}.`;
    });
    return;
  }
  if (!Object.hasOwn(localEffects, effect)) return;
  const [, presetColor, presetBright] = localEffects[effect];
  const color = effect === 'static' ? byId('case-effect-color').value : presetColor;
  const bright = effect === 'static' ? byId('case-effect-bright').valueAsNumber : presetBright;
  const wanted = effect === 'preset:Off' ? {on: false} : color ? {color, brightness: bright, effect: 'solid'} : {brightness: bright, effect: 'rainbow'};
  workspaceAction(available, async () => {
    for (const ch of targets) {
      if (effect === 'preset:Off') await requestArgb({channel: ch, kind: 'power', value: false});
      else {
        invalidateChannelReadback(ch);
        await requestArgb({channel: ch, kind: 'brightness', value: bright});
        await requestArgb({channel: ch, kind: color ? 'rgb' : 'effect', value: color || 'rainbow'});
      }
    }
  }, () => {
    requireReadback(targets.every((ch) => {
      const row = liveChannels().find((entry) => entry.channel === ch);
      return Object.keys(wanted).every((key) => key === 'color' ? row.color?.toLowerCase() === color.toLowerCase() : row[key] === wanted[key]);
    }));
    if (caseChannel === channel && byId('case-effect').value === effect) effectNote = `Зчитано ESP32 · ${localEffects[effect][0]} · ARGB ${targets.map(padId).join(', ')}.`;
  });
}

const brightnessPercent = (value) => Math.round(value * 100 / 255);

function channelChanges(channel, device) {
  return Object.fromEntries(Object.entries(channelDrafts.get(channel) ?? {}).filter(([key, value]) => value !== device[key]));
}

function renderChannelSetup() {
  for (const row of channelRows) {
    if (document.activeElement !== row.name) row.name.value = draft.argb_names[row.channel - 1];
    row.visible.checked = Boolean(draft.argb_mask & 1 << (row.channel - 1));
    row.visibility.textContent = row.visible.checked ? 'Показано' : 'Приховано';
  }
  renderChannelSetupReadback();
}

function renderChannelSetupReadback() {
  const session = deviceSession();
  let available = 0, budget = null;
  for (const row of channelRows) {
    const live = session && liveChannels().find((entry) => entry.channel === row.channel);
    const online = live?.available === true;
    const streamed = lanSession() && live?.effect === 'external';
    const device = online && channelDevices.get(row.channel);
    const values = device ? {...device, ...channelDrafts.get(row.channel)} : null;
    const edits = device ? Object.keys(channelChanges(row.channel, device)) : [];
    const count = Number.isInteger(values?.count) ? String(values.count) : '';
    if (row.count.value !== count) row.count.value = count;
    row.reverse.checked = values?.reverse ?? false;
    row.brightness.value = brightnessPercent(values?.brightness ?? 0);
    row.percent.textContent = values ? `${row.brightness.value}%` : '—';
    for (const input of [row.count, row.reverse, row.brightness]) input.disabled = busy || !device || !!streamed;
    row.save.hidden = !edits.length;
    row.save.disabled = busy || !!streamed || !edits.length || !row.count.validity.valid;
    row.power.disabled = busy || !online || !!streamed || (lanSession() && !live.on && !live.color) || typeof live.on !== 'boolean';
    row.power.textContent = live?.on === true ? 'Вимкнути' : 'Увімкнути';
    row.advanced.disabled = busy;
    for (const control of [...row.colorForm.elements, ...row.effectForm.elements]) control.disabled = busy || !online || !!streamed;
    const color = online && validColor(live.color) ? live.color.toUpperCase() : '';
    row.colorReadback.textContent = online ? `ESP: ${color || unknown}` : '—';
    row.colorSwatch.style.backgroundColor = color;
    const rawBrightness = online && isByte(live.brightness) ? `${live.brightness} / 255` : '';
    row.output.title = rawBrightness ? `Яскравість ESP: ${rawBrightness}` : '';
    const mode = live?.on === false ? effectLabels.off : live?.on === true ?
      (Object.hasOwn(effectLabels, live.effect) ? effectLabels[live.effect] : 'Увімкнено') : 'Режим невідомий';
    const settings = device ? `ESP: ${device.count} LED · ${brightnessPercent(device.brightness)}%${device.reverse ? ' · реверс' : ''}` :
      [rawBrightness, readbackStatus(`channel:${row.channel}`)].filter(Boolean).join(' · ');
    row.output.textContent = online ? [mode, settings, edits.length ? 'Чернетка' : ''].filter(Boolean).join(' · ') :
      live?.available === false ? 'Вихід недоступний' : '—';
    if (online) available += 1;
    if (device) budget ??= device.budget_ma;
  }
  const dirtyRows = channelRows.filter((row) => !row.save.hidden);
  byId('channel-save-all').disabled = !dirtyRows.length || dirtyRows.some((row) => row.save.disabled);
  const shown = channelRows.filter((row) => row.visible.checked).length;
  setText('channel-summary', `${shown} / 8 показано · ${session ? available : '—'} доступно в ESP32`);
  setText('channel-budget', `Бюджет 5 В: ${budget === null ? '—' : `${budget} мА`} · усі 8 ARGB`);
  byId('channel-budget-read').disabled = busy || !session;
  byId('channel-budget-save').disabled = busy || !usbSession() || !budgetReadback;
  byId('channel-budget-ma').readOnly = !!lanSession();
  setText('channel-budget-status', budgetReadback ?
    `Зчитано ESP32: ліміт ${budgetReadback.budget_ma} мА · оцінка запиту ${budgetReadback.requested_ma} мА · після обмеження ${budgetReadback.limited_ma} мА. Це не вимір струму.` :
    'Оцінка прошивки, не вимір струму і не електричний захист.');
  setText('channel-save-status', channelSaveStatus);
  byId('channel-save-status').hidden = !channelSaveStatus;
}

function wifiStatusText(status) {
  if (!status) return 'Стан Wi-Fi ESP32 не зчитано.';
  const connection = status.connected ? `підключено · ${status.ip}` : 'не підключено';
  return `ESP32 · Wi-Fi ${status.enabled ? 'увімкнений' : 'вимкнений'} · ${connection}. Це не підтверджує отримання DDP / E1.31.`;
}

function validateChannelReadback(row, channel) {
  requireReadback(row.channel === channel && tuple([row.count], 1, 1, 170) && typeof row.reverse === 'boolean' &&
    isByte(row.brightness) && tuple([row.budget_ma], 1, 100, 20000));
}

function invalidateChannelReadback(channel) {
  channelDevices.delete(channel);
  readbacks.delete(`channel:${channel}`);
}

function saveChannelRows(rows) {
  if (busy || !rows.length || rows.some((row) => row.save.disabled)) return;
  const channels = rows.map((row) => row.channel);
  if (!window.confirm(`Зберегти в ESP32: ${channels.map((ch) => `ARGB ${padId(ch)}`).join(', ')}? Зміна кількості LED чи реверсу може вимкнути вихід і вилучити його з групи.`)) return;
  const stillAvailable = () => channels.every(channelAvailable);
  channelSaveStatus = '';
  workspaceAction(stillAvailable, async () => {
    for (const channel of channels) {
      try {
        const values = {channel, ...channelChanges(channel, channelDevices.get(channel))};
        if (Object.hasOwn(values, 'count')) {
          gpioReadback = null;
          gpioFeedback = '';
          readbacks.delete('gpio');
        }
        const result = await requestLighting('channel_set', values);
        validateChannelReadback(result, channel);
        requireReadback(Object.keys(values).every((key) => result[key] === values[key]));
        channelDevices.set(channel, result);
        channelDrafts.delete(channel);
      } catch (error) {
        invalidateChannelReadback(channel);
        channelSaveStatus = `Запис зупинено на ARGB ${padId(channel)}. Попередні записи можуть бути застосовані.`;
        throw error;
      } finally {
        lightingDiagnostics = null;
        readbacks.delete('diagnostics');
      }
    }
  }, () => {
    channelSaveStatus = `Підтверджено ESP32: ${channels.map((ch) => `ARGB ${padId(ch)}`).join(', ')}.`;
  });
}

function saveChannelNames(rows) {
  editCase(() => {
    for (const row of rows) {
      const index = row.channel - 1;
      if (!/[\u0000-\u001f]/.test(row.name.value)) draft.argb_names[index] = row.name.value.trim();
      row.name.value = draft.argb_names[index];
    }
  });
}

function bindChannelSetup(showPane) {
  const body = byId('channel-table').tBodies[0];
  for (const channel of channelIds) {
    const node = byId('channel-row').content.firstElementChild.cloneNode(true);
    const row = {channel, name: node.querySelector('[data-name]'), visible: node.querySelector('[data-visible]'),
      visibility: node.querySelector('[data-visibility]'), count: node.querySelector('[data-leds]'),
      reverse: node.querySelector('[data-reverse]'), brightness: node.querySelector('[data-brightness]'),
      percent: node.querySelector('[data-percent]'), output: node.querySelector('[data-output]'),
      power: node.querySelector('[data-power]'), save: node.querySelector('[data-save]'),
      colorForm: node.querySelector('[data-color-form]'), effectForm: node.querySelector('[data-effect-form]'),
      colorReadback: node.querySelector('[data-color-readback]'), colorSwatch: node.querySelector('[data-color-swatch]'),
      advanced: node.querySelector('[data-advanced]')};
    const name = `ARGB ${padId(channel)}`;
    node.querySelector('th').textContent = row.name.placeholder = name;
    for (const [key, label] of Object.entries({name: 'Назва', visible: 'Показувати на макеті', count: 'Кількість LED',
      reverse: 'Реверс LED', brightness: 'Яскравість, %', power: 'Живлення виходу', save: 'Зберегти в ESP32',
      advanced: 'Розширені ефекти'})) {
      row[key].setAttribute('aria-label', `${name} · ${label}`);
    }
    for (const control of [...row.colorForm.elements, ...row.effectForm.elements]) {
      control.setAttribute('aria-label', `${name} · ${control.getAttribute('aria-label')}`);
    }
    const apply = (kind, value) => {
      const session = lanSession();
      if (session) return runAction('/api/lan/argb', {session, channel, kind, value},
        () => lanSession() === session && channelAvailable(channel));
      return runAction('/api/argb', {channel, kind, value}, () => !!usbSession() && channelAvailable(channel));
    };
    const picker = row.colorForm.querySelector('[type="color"]');
    const rgb = row.colorForm.querySelector('[data-rgb]');
    const effect = row.effectForm.querySelector('select');
    picker.addEventListener('input', () => { rgb.value = picker.value.toUpperCase(); });
    rgb.addEventListener('input', () => { if (validColor(rgb.value)) picker.value = rgb.value.toLowerCase(); });
    row.colorForm.addEventListener('submit', (event) => {
      event.preventDefault();
      if (validColor(rgb.value)) apply('rgb', rgb.value.toLowerCase());
    });
    row.effectForm.addEventListener('submit', (event) => {
      event.preventDefault();
      if (effect.value === 'solid' || effect.value === 'rainbow') apply('effect', effect.value);
    });
    row.advanced.addEventListener('click', () => {
      document.querySelector('input[name="case-scope"][value="one"]').checked = true;
      caseSelect(channel);
      showPane('lighting-control');
      byId('case-effect').focus();
    });
    row.name.addEventListener('change', () => saveChannelNames([row]));
    row.visible.addEventListener('change', () => editCase(() => {
      const bit = 1 << (channel - 1);
      draft.argb_mask = row.visible.checked ? draft.argb_mask | bit : draft.argb_mask & ~bit;
    }));
    for (const input of ['count', 'reverse', 'brightness']) row[input].addEventListener('input', () => {
      const device = channelDevices.get(channel);
      if (row[input].disabled || !device) return;
      const slider = row.brightness.valueAsNumber;
      const value = input === 'count' ? row.count.valueAsNumber : input === 'reverse' ? row.reverse.checked :
        slider === brightnessPercent(device.brightness) ? device.brightness : Math.round(slider * 255 / 100);
      const changes = channelDrafts.get(channel) ?? {};
      if (value === device[input]) delete changes[input];
      else changes[input] = value;
      channelDrafts.set(channel, changes);
      renderChannelSetupReadback();
    });
    row.power.addEventListener('click', () => {
      if (row.power.disabled) return;
      const live = liveChannels().find((entry) => entry.channel === channel);
      apply('power', !live.on);
    });
    row.save.addEventListener('click', () => saveChannelRows([row]));
    channelRows.push(row);
    body.append(node);
  }
  byId('channel-names-save').addEventListener('click', () => {
    saveChannelNames(channelRows);
    channelSaveStatus = caseStoreNote || 'Назви ARGB збережено локально.';
    renderChannelSetupReadback();
  });
  byId('channel-save-all').addEventListener('click', () => saveChannelRows(channelRows.filter((row) => !row.save.hidden)));
}
function caseDraftFor(ch) {
  const stored = effectDrafts.get(ch) ?? {effect: 'preset:Static warm', color: '#70c9ff', bright: 153,
    native: ['#14a0ff', '#ff328c', 3, 64, 0]};
  effectDrafts.set(ch, stored);
  byId('case-effect').value = stored.effect;
  byId('case-effect-color').value = stored.color;
  byId('case-effect-bright').value = stored.bright;
  nativeKeys.forEach((key, i) => { byId(`case-native-${key}`).value = stored.native[i]; });
  const inputs = inputDrafts.get(ch) ?? [1, 1, 0, 1000, 2, 1, 100];
  inputDraftIds.forEach((id, i) => { byId(id).value = inputs[i]; });
  byId('case-scene-boot').checked = sceneReadbacks.get(`${sceneFamily(stored.effect)}:${ch}`)?.boot ?? false;
  showSensorChoices();
  effectNote = '';
}

const previewMotion = matchMedia('(prefers-reduced-motion: reduce)');
const tau = Math.PI * 2;
const triangle = (value) => Math.min(value & 255, 255 - (value & 255)) * 2;
function pixelNoise(value) {
  value = Math.imul(value ^ value >>> 16, 0x7feb352d);
  value = Math.imul(value ^ value >>> 15, 0x846ca68b);
  return (value ^ value >>> 16) & 255;
}

// Local illustrations of the existing firmware patterns (ArgbEffects.h); never a device frame.
function previewPixel(scene, index, length, tick) {
  const {mode, primary, secondary, direction} = scene;
  const pos = direction ? length - index - 1 : index;
  const p = Math.floor(pos * 255 / Math.max(1, length - 1));
  const phase = tick + Math.floor(pos * 256 / length);
  const wave = triangle(phase);
  const head = Math.floor(tick / 3) % length;
  const dist = Math.abs(pos - head);
  const width = Math.max(1, Math.floor(length / 6));
  const falloff = (d, w = width, floor = 0) => Math.max(floor, 255 - d * (255 - floor) / w);
  let mix = p, intensity = 255;
  switch (mode) {
    case 1: break; // Gradient
    case 2: mix = wave; break;
    case 3: intensity = 24 + triangle(tick) * 231 / 255; break;
    case 4: mix = 0; intensity = falloff(Math.min(dist, length - dist)); break;
    case 5: { const tail = (head + length - pos) % length; mix = Math.min(255, tail * 255 / width); intensity = falloff(tail); break; }
    case 6: mix = 0; intensity = falloff(Math.abs(pos - Math.floor(triangle(tick) * (length - 1) / 255))); break;
    case 7: return [rgbHex([0, 85, 170].map((shift) => triangle(phase + shift))), 1];
    case 8: mix = (wave + triangle(tick / 2 + p * 3)) / 2; break;
    case 9: mix = (wave + pixelNoise(pos + Math.floor(tick / 5) * 4099)) / 2; intensity = 120 + mix * 135 / 255; break;
    case 10: mix = pixelNoise(pos + Math.floor(tick / 8) * 4099); intensity = mix > 225 ? 255 : 22; break;
    case 11: mix = 0; intensity = triangle(p * 7 - tick * 3) > 195 ? 220 : 20; break;
    case 12: mix = triangle(p + tick); break;
    case 13: mix = triangle(Math.abs(p - 128) * 4 - tick); break;
    case 14: mix = pixelNoise(pos + Math.floor(tick / 18) * 2053); intensity = mix > 244 ? 255 : 8; break;
    case 15: mix = p < triangle(tick) ? 0 : 255; break;
    case 16: mix = triangle(p * 2 + Math.floor(tick / 2) + wave / 3); break;
    case 17: mix = wave; intensity = 90 + triangle(p * 2 - Math.floor(tick / 3)) * 165 / 255; break;
    case 18: mix = pixelNoise(Math.floor(pos / 3) + Math.floor(tick / 12) * 4099); break;
    case 19: { const tail = (tick - p) & 255; mix = tail & 128 ? 255 : 0; intensity = falloff(tail & 127, 42, 8); break; }
    case 20: {
      const a = triangle(tick) / 2, da = Math.abs(p - a), db = Math.abs(p - (255 - a));
      mix = da <= db ? 0 : 255; intensity = falloff(Math.min(da, db), 32, 8); break;
    }
    case 21: mix = triangle(p + tick / 4); intensity = 16 + (triangle(p * 3 - tick) / 255) ** 2 * 239; break;
    case 22: mix = triangle(p * 3 - tick) >= 128 ? 255 : 0; break;
    case 23: {
      const lit = (pos + Math.floor(tick / 8)) % 3 === 0;
      mix = lit ? 0 : 255; intensity = lit ? 255 : 12; break;
    }
    case 24: {
      const epoch = Math.floor(tick / 64);
      mix = pixelNoise(pos + epoch * 2053);
      intensity = pixelNoise(pos + epoch * 4099) < 64 ? 12 + triangle(tick % 64 * 4) * 243 / 255 : 8; break;
    }
    case 25: {
      const seed = pixelNoise(pos + 1337);
      mix = (seed * 3) & 255; intensity = seed < 80 ? 8 + (triangle(seed + tick / 2) / 255) ** 2 * 247 : 8; break;
    }
    case 26: {
      const tail = ((tick * 2 - p) & 255) % 85;
      mix = Math.min(255, tail * 255 / 32); intensity = falloff(tail, 32, 8); break;
    }
    case 27: mix = (wave + triangle(p * 2 + tick / 2)) / 2; intensity = 80 + triangle(p - Math.floor(tick / 3)) * 175 / 255; break;
    case 28: {
      const z = (p - tick) & 255, d = Math.min(z, 256 - z);
      mix = triangle(p + tick / 2); intensity = d < 12 ? 255 : d < 64 ? 12 + (64 - d) * 160 / 52 : 12; break;
    }
    case 29: mix = triangle(tick / 2); break;
    case 30: {
      const a = triangle(p * 2 + tick), b = triangle(p * 3 - tick);
      mix = Math.abs(a - b); intensity = 32 + a * b * 223 / 65025; break;
    }
  }
  return [rgbHex(primary.map((a, i) => Math.round(a + (secondary[i] - a) * mix / 255))), intensity / 255];
}

function spatialPreviewIndex(layout, x, y, field) {
  const w = 555, h = 493, dx = x - w / 2, dy = y - h / 2;
  const radius = Math.hypot(w / 2, h / 2);
  const fract = (n) => n - Math.floor(n);
  const angular = Math.atan2(dx, -dy) / tau;
  const radial = Math.hypot(dx, dy) / radius;
  const u = Math.abs(dx) / (w / 2), v = Math.abs(dy) / (h / 2);
  let p;
  switch (layout) {
    case 11: p = x / w; break;
    case 12: p = y / h; break;
    case 13: p = (x + y) / (w + h); break;
    case 14: p = (w - x + y) / (w + h); break;
    case 15: p = radial; break;
    case 16: p = fract(angular); break;
    case 17: p = (u + v) / 2; break;
    case 18: p = (1 - Math.abs(2 * fract(x * 3 / w) - 1)) * (1 - Math.abs(2 * fract(y * 3 / h) - 1)); break;
    case 19: p = fract(angular + 1.5 * radial); break;
    case 20: p = Math.min(u, v); break;
    case 21: p = Math.hypot(x, y) / (2 * radius); break;
    case 22: p = (Math.floor(x * 4 / w) + Math.floor(y * 4 / h)) % 2; break;
    case 23: p = Math.hypot(dx - w * .325 * Math.cos(field), dy - h * .325 * Math.sin(field)) / (1.65 * radius); break;
    case 24: p = .5 + (dx * Math.cos(field) + dy * Math.sin(field)) / (2 * radius); break;
  }
  return cap(p * 255, 0, 255);
}

function groupPixelPosition(group, member, led, tick) {
  const {index, count, offset, total, longest, xyz: [x, y, angle], reverse} = member;
  const {layout, direction} = group;
  const members = group.channels.length;
  const rotated = (led + Math.floor(angle * count / 360)) % count;
  const local = reverse ? count - rotated - 1 : rotated;
  const p = offset + local;
  if (layout >= 11) {
    const a = local * tau / count, field = (direction ? -tau : tau) * (tick % 1024) / 1024;
    return [spatialPreviewIndex(layout, x + 24 * Math.sin(a), y - 24 * Math.cos(a), field), 256];
  }
  if (layout >= 8) {
    const step = Math.floor(index * 255 / Math.max(1, members - 1));
    const slot = members === 1 ? 0 : layout === 9 ? (index % 2) * 255 : layout === 10 ? Math.abs(2 * step - 255) : step;
    return [slot, 256];
  }
  switch (layout) {
    case 1: return [local, count];
    case 2: return [(local + Math.floor(index * longest / members)) % longest, longest];
    case 3: return [offset + Math.floor(count / 2), total];
    case 4: return [index % 2 ? count - local - 1 : local, count];
    case 5: return [index >= Math.ceil(members / 2) ? offset + count - local - 1 : p, total];
    case 6: return [Math.abs(2 * p - total + 1), total];
    case 7: return [total - 1 - Math.abs(2 * p - total + 1), total];
    default: return [p, total];
  }
}

function stripPreviewReadback(ch) {
  if (!deviceSession() || !channelAvailable(ch)) return null;
  const count = liveChannels().find((row) => row.channel === ch)?.count ?? channelDevices.get(ch)?.count;
  return Number.isInteger(count) && count > 0 ? {count, reverse: channelDevices.get(ch)?.reverse === true} : null;
}

let previewReadbackKey;
function refreshPreviewReadback() {
  if (drag) return;
  const key = JSON.stringify([!!deviceSession(), channelIds.map((ch) => [channelAvailable(ch), stripPreviewReadback(ch)])]);
  if (key === previewReadbackKey) return;
  previewReadbackKey = key;
  drawEffectPreview();
  drawCase();
}

// At most 32 rendered samples per zone, as in v38. Unknown lengths use illustration samples only.
const illustrationCount = 24;
const previewLength = (ch) => stripPreviewReadback(ch)?.count ?? illustrationCount;
function addPreviewLeds(parent, ch, radius, position) {
  const group = svgNode('g', {class: 'preview-leds', 'data-preview-channel': ch, 'aria-hidden': 'true'});
  const samples = Math.min(32, previewLength(ch));
  for (let i = 0; i < samples; i++) {
    const [cx, cy] = position(i, samples);
    group.append(svgNode('circle', {cx, cy, r: Math.min(radius, radius * 24 / samples)}));
  }
  parent.append(group);
}

function channelPreviewScene() {
  const effect = byId('case-effect').value;
  if (!effect.startsWith('native:')) {
    if (!Object.hasOwn(localEffects, effect)) return null;
    const [, color, bright] = localEffects[effect];
    return {mode: effect === 'preset:Rainbow' ? 7 : 0, speed: 4, bright: effect === 'static' ?
      cap(byId('case-effect-bright').value, 0, 255) : bright ?? 0,
    color: effect === 'static' ? byId('case-effect-color').value : color};
  }
  const [p, s, speed, bright, direction] = nativeKeys.map((key) => byId(`case-native-${key}`).value);
  return {mode: Number(effect.split(':')[1]), primary: rgbArray(p), secondary: rgbArray(s),
    speed: cap(speed, 1, 10), bright: cap(bright, 0, 255), direction: Number(direction)};
}

function previewPlans(group) {
  const plans = new Map();
  if (group) {
    // Preview valid in-progress controls without changing the saved draft or firmware.
    group = {...group};
    for (const key of ['mode', 'layout', 'gap', 'speed', 'bright', 'direction', 'primary', 'secondary']) {
      const input = byId(`case-group-${key}`);
      if (input.validity.valid && input.value !== '') group[key] = input.type === 'color' ? rgbArray(input.value) : Number(input.value);
    }
    const counts = group.channels.map(previewLength);
    const total = counts.reduce((sum, n) => sum + n, 0) + group.gap * Math.max(0, counts.length - 1);
    const longest = Math.max(1, ...counts);
    let offset = 0;
    group.channels.forEach((ch, index) => {
      const count = counts[index];
      const member = {index, count, offset, total, longest, xyz: draft.positions[ch - 1], reverse: !!(group.reverse & 1 << (ch - 1))};
      plans.set(ch, {scene: group, count, position: (i, tick) => groupPixelPosition(group, member, i, tick)});
      offset += count + group.gap;
    });
    return plans;
  }
  const scene = channelPreviewScene();
  if (!scene) return plans;
  const all = document.querySelector('input[name="case-scope"]:checked').value === 'all';
  for (const ch of all ? channelIds.filter((ch) => !deviceSession() || channelAvailable(ch)) : [caseChannel]) {
    const count = previewLength(ch);
    plans.set(ch, {scene, count, position: (i) => [i, count]});
  }
  return plans;
}

let casePreviewFrame = 0;
function restartCasePreview() {
  cancelAnimationFrame(casePreviewFrame);
  casePreviewFrame = 0;
  const visible = paneOpen('lighting-workspace', 'lighting-control') && !document.hidden;
  if (!visible) return;
  const group = draft.groups[caseGroup];
  const enabled = byId('case-map-preview').checked;
  const plans = enabled ? previewPlans(group) : new Map();
  const active = [];
  for (const dots of document.querySelectorAll('.preview-leds')) {
    const ch = Number(dots.dataset.previewChannel);
    const plan = draft.argb_mask & 1 << (ch - 1) ? plans.get(ch) : null;
    dots.classList.toggle('map-preview', !!plan);
    if (!plan) continue;
    const reverse = stripPreviewReadback(ch)?.reverse;
    const circles = [...dots.children];
    active.push({...plan, ch, dots: circles.map((dot, i) => {
      const index = Math.round(i * (plan.count - 1) / Math.max(1, circles.length - 1));
      return [dot, reverse ? plan.count - 1 - index : index];
    })});
  }
  const sampled = active.some(({count}) => count > 32);
  const unknown = active.some(({ch}) => !stripPreviewReadback(ch));
  setText('case-preview-note', !enabled ? 'Передперегляд вимкнено · стан LED не вимірюється.' : !active.length ?
    'Немає доступної чернетки для передперегляду.' : `Локальний передперегляд · без запису в ESP32.${
      unknown ? ' Якщо кількість LED невідома, показано умовні точки.' : sampled ? ' До 32 зразків на зону.' : ''}`);
  const animated = !previewMotion.matches && active.some(({scene}) => scene.bright > 0 &&
    (scene.mode > 1 || scene.layout >= 23));
  function paint(now) {
    for (const {scene, dots, position} of active) {
      const tick = Math.floor(now / 40) * scene.speed;
      for (const [dot, led] of dots) {
        const [index, length] = position(led, tick);
        const [fill, intensity] = scene.mode ? previewPixel(scene, index, length, tick) : [scene.color || '#000000', 1];
        dot.setAttribute('fill', fill);
        dot.setAttribute('fill-opacity', intensity * scene.bright / 255);
      }
    }
  }
  let last = performance.now();
  paint(previewMotion.matches ? 0 : last);
  if (!animated) return;
  function animate(now) {
    if (now - last >= 40) { paint(now); last = now; }
    casePreviewFrame = requestAnimationFrame(animate);
  }
  casePreviewFrame = requestAnimationFrame(animate);
}

function drawEffectPreview() {
  const map = byId('case-ring');
  const angle = draft.positions[caseChannel - 1][2] * tau / 360;
  map.replaceChildren();
  const strip = draft.geometry.strips[caseChannel - 1];
  map.append(strip ? svgNode('rect', {x: 2, y: 32, width: 76, height: 16, rx: 3, class: 'map-object'}) :
    svgNode('use', {href: '#argb-ring-art', transform: 'scale(.7272727)', 'aria-hidden': 'true'}));
  addPreviewLeds(map, caseChannel, strip ? 1.6 : 3, (i, n) => {
    const a = angle + i / n * tau;
    return strip ? [8 + 64 * i / Math.max(1, n - 1), 40] : [40 + 30.5 * Math.sin(a), 40 - 30.5 * Math.cos(a)];
  });
}
function renderCaseReadback() {
  const port = usbSession() ? snapshot.port : null;
  const hasEdits = !!espLayout && Object.keys(layoutEdits(espLayout.layout, draft)).length > 0;
  setText('case-source', ['Макет: локальна чернетка браузера.', port ? layoutNote || readbackStatus('layout') : '',
    port && hasEdits ? (layoutReadyRevision === espLayout.revision ? 'Є локальні зміни для запису.' :
      'Для запису спершу відкрийте копію ESP. Попередню чернетку можна відновити.') : '', caseStoreNote].filter(Boolean).join(' '));
  byId('case-use-esp').hidden = !port || !hasEdits;
  byId('case-use-esp').disabled = busy;
  byId('case-save-esp').disabled = busy || !port || !hasEdits || espLayout.revision !== layoutReadyRevision;
  byId('case-previous').disabled = busy || !(priorImport ?? priorCase);
  const channel = liveChannels().find((row) => row.channel === caseChannel && row.available);
  const online = !!channel && !!deviceSession() && !!(draft.argb_mask & 1 << (caseChannel - 1));
  const liveEffect = online && effectLabels[channel.effect] ? effectLabels[channel.effect] : 'режим невідомий';
  const count = online ? stripPreviewReadback(caseChannel)?.count : null;
  setText('case-effect-readback', online ? `${liveEffect} · ${Number.isInteger(count) ? `${count} LED` : '— LED'} · ESP32` : 'Немає даних ESP32');
  const effect = byId('case-effect').value;
  const family = sceneFamily(effect);
  const reactive = family === 'reactive', audio = family === 'audio';
  const usbOnlyEffect = lanSession() && (reactive || audio || effect === 'studio');
  const canApply = !usbOnlyEffect && (Object.hasOwn(localEffects, effect) || !!family);
  for (const option of byId('case-effect').options) {
    if (['sensors', 'audio', 'studio'].includes(option.value)) option.disabled = !!lanSession();
  }
  const studio = effect === 'studio';
  byId('case-static-controls').hidden = effect !== 'static';
  byId('case-effect-bright').disabled = effect !== 'static';
  byId('case-native-controls').hidden = !family;
  for (const k of nativeKeys) byId(`case-native-${k}`).disabled = !family || (audio && ['speed', 'direction'].includes(k));
  byId('case-reactive-controls').hidden = !reactive;
  byId('case-audio-controls').hidden = !audio;
  byId('case-effect-form').querySelector('.case-scope').hidden = reactive || audio;
  for (const key of ['low', 'high']) byId(`case-reactive-${key}`).disabled = !reactive;
  byId('case-audio-gain').disabled = !audio;
  const scene = sceneReadbacks.get(`${family}:${caseChannel}`);
  byId('case-scene-storage').hidden = !family || !!usbOnlyEffect;
  byId('case-scene-read').disabled = !online || busy;
  byId('case-scene-save').disabled = !online || busy || !scene || !same(scene.scene, sceneDraft(effect));
  byId('case-reactive-refresh').disabled = !port || busy;
  byId('case-reactive-bind').disabled = !port || busy || !inputReadback;
  for (const action of ['start', 'stop', 'refresh']) byId(`case-audio-${action}`).disabled = !port || busy;
  setText('case-audio-input-status', inputReadback?.error || (inputReadback?.consent ?
    (inputReadback.capturing ? 'Захоплення активне на час зчитування.' : 'Дозвіл надано; перевірте стан.') : 'Дозвіл не надано.'));
  byId('case-identify').disabled = !online || busy || !channelAvailable(caseChannel);
  byId('case-calibrate').disabled = !online || busy || !channelAvailable(caseChannel);
  setText('case-identify', `Блимнути ARGB ${padId(caseChannel)}`);
  setText('case-calibrate', activeCalibration() ? 'Зупинити калібрування LED' : 'Калібрування LED');
  byId('case-apply-effect').disabled = !online || busy || !canApply || !channelAvailable(caseChannel);
  byId('case-apply-effect').hidden = studio;
  renderRgb(studio, online);
  const group = draft.groups[caseGroup];
  const hasGroupReadback = !!deviceSession() && !!group && confirmedGroup?.slot === caseGroup + 1;
  byId('case-group-use').hidden = !hasGroupReadback || (groupMatches(confirmedGroup.value, group, draft.positions) &&
    confirmedGroup.value.group.boot === group.boot);
  byId('case-group-use').disabled = busy;
  for (const action of ['apply', 'start', 'stop', 'save']) byId(`case-group-${action}`).disabled = busy || !deviceSession() || !group ||
    (action === 'apply' && (!group.channels.length || !group.channels.every(channelAvailable))) ||
    (['start', 'stop', 'save'].includes(action) && !hasGroupReadback) ||
    (action === 'start' && !confirmedGroup?.value.group.channels.length) ||
    (action === 'save' && (!group.channels.length || !groupMatches(confirmedGroup?.value, group, draft.positions)));
  setText('case-action-status', caseNote || (online ? '' : 'Блимання й калібрування LED потребують ESP32.'));
  setText('case-group-note', 'Чернетка групи зберігається в браузері. ' +
    (hasGroupReadback ? caseGroupNote : group ? readbackStatus(`group:${caseGroup + 1}`) : ''));
  setText('case-effect-note', usbOnlyEffect ? 'Цей режим потребує USB.' : studio ? 'Studio працює на ПК через USB. Правки й пресет не змінюють потік до нового запуску.' :
    effectNote || (!canApply ? 'Цей режим потребує повного застосунку; у Light не запускається.' :
    !online ? 'Локальний перегляд · потрібне підключення ESP32.' : reactive ?
      'Для C6 · без свіжого сигналу ESP32 пульсує жовтим. Призначення датчиків діє лише в поточному підключенні.' : audio ?
      'Для C6 · без свіжих рівнів звуку ESP32 гасить сцену. Збереження не надає дозволу на захоплення.' :
      'Вибір не змінює підсвітку; застосування до всіх зон послідовне.'));
}

function bindCaseEffects() {
  setOptions('case-effect', [...Object.entries(localEffects).map(([key, [label]]) => [key, label]),
    ...nativeModes.map((label, i) => [`native:${i + 1}`, label]), ['sensors', 'За показниками датчиків'],
    ['audio', 'За звуком'], ...unavailableEffects, ['studio', 'Власний ефект (Studio)']]);
  setOptions('case-reactive-slot', Array.from({length: 8}, (_, i) => [String(i + 1), `Слот ${i + 1}`]));
  caseDraftFor(caseChannel);
  for (const id of ['case-effect', 'case-effect-color', 'case-effect-bright', ...nativeKeys.map((key) => `case-native-${key}`),
    ...inputDraftIds]) byId(id).addEventListener('input', () => {
    rememberSceneDraft();
    if (id === 'case-effect') byId('case-scene-boot').checked =
      sceneReadbacks.get(`${sceneFamily(byId(id).value)}:${caseChannel}`)?.boot ?? false;
    if (id === 'case-reactive-slot') showSensorChoices();
    effectNote = '';
    renderCaseReadback();
    restartCasePreview();
  });
  byId('case-map-preview').addEventListener('change', restartCasePreview);
  byId('case-effect-form').querySelector('.case-scope').addEventListener('change', () => {
    renderCaseReadback();
    restartCasePreview();
  });
  byId('case-studio-controls').addEventListener('input', renderCaseReadback);
  byId('case-studio-save').addEventListener('click', () => studioPreset(false));
  byId('case-studio-load').addEventListener('click', () => studioPreset(true));
  byId('case-studio-stop').addEventListener('click', () => rgbAction('stop', 'studio'));
  byId('rgb-sdk-start').addEventListener('click', () => rgbAction('start', 'sdk'));
  byId('rgb-e131-start').addEventListener('click', () => rgbAction('start', 'e131'));
  byId('rgb-stop').addEventListener('click', () => rgbAction('stop', null));
  byId('case-group-form').addEventListener('input', restartCasePreview);
  previewMotion.addEventListener('change', restartCasePreview);
  document.addEventListener('visibilitychange', restartCasePreview);
  byId('case-effect-form').addEventListener('submit', applyCaseEffect);
  byId('case-scene-read').addEventListener('click', () => sceneStorage('get'));
  byId('case-scene-save').addEventListener('click', () => sceneStorage('save'));
  for (const id of ['case-reactive-refresh', 'case-audio-refresh'])
    byId(id).addEventListener('click', () => inputAction('status', {}));
  byId('case-reactive-bind').addEventListener('click', () => inputAction('slot', {
    slot: Number(byId('case-reactive-slot').value), source: byId('case-reactive-source').value}));
  byId('case-audio-start').addEventListener('click', () => inputAction('capture', {consent: true}));
  byId('case-audio-stop').addEventListener('click', () => inputAction('capture', {consent: false}));
  byId('channel-budget-read').addEventListener('click', () => budgetAction('budget_get'));
  byId('channel-budget-form').addEventListener('submit', (event) => { event.preventDefault(); budgetAction('budget_set'); });
  byId('case-group-form').addEventListener('submit', (event) => { event.preventDefault(); groupTask('group_set'); });
  byId('case-use-esp').addEventListener('click', useEspLayout);
  byId('case-group-use').addEventListener('click', useEspGroup);
  byId('case-save-esp').addEventListener('click', saveEspLayout);
  byId('case-identify').addEventListener('click', () => overlayAction(false));
  byId('case-calibrate').addEventListener('click', () => overlayAction(true));
  for (const [button, action] of [['start', 'start'], ['stop', 'stop'], ['save', 'save']]) {
    byId(`case-group-${button}`).addEventListener('click', () => groupTask(`group_${action}`));
  }
}

function bindNavigation(key, onNavigate = () => {}) {
  const buttons = [...document.querySelectorAll(`[data-${key}]`)];
  const show = (id, notify = true) => {
    for (const button of buttons) {
      const active = button.dataset[key] === id;
      byId(button.dataset[key]).hidden = !active;
      button.setAttribute('aria-pressed', active);
    }
    if (notify) onNavigate();
  };
  for (const button of buttons) button.addEventListener('click', () => show(button.dataset[key]));
  return show;
}

const sensorSamples = [];
const graphDuration = 300000;
let diskGraph = null;
let graphReading = false;
let graphDeadline = 0;
let graphError = '';

function sampleSensors() {
  if (snapshot?.sensor_history) return;
  const time = performance.now();
  const readings = new Map((snapshot?.sensors ?? []).map((sensor) => [sensor.name, sensor]));
  sensorSamples.push({time, readings});
  while (sensorSamples.length > 180 || sensorSamples[0].time < time - graphDuration) sensorSamples.shift();
}

async function loadSensorGraph() {
  if (!snapshot?.sensor_history || graphReading || performance.now() < graphDeadline) return;
  graphReading = true;
  graphDeadline = performance.now() + 4000;
  try {
    const result = await request('/api/sensor-history');
    const frames = new Map();
    const names = new Map();
    for (const {time_ms, id, name, unit, value} of result.rows) {
      if (!frames.has(time_ms)) frames.set(time_ms, new Map());
      frames.get(time_ms).set(id, {name, value, unit});
      names.set(id, name);
    }
    diskGraph = {end: result.end_ms, names, truncated: result.truncated,
      frames: [...frames].map(([time, readings]) => ({time, readings}))};
    graphError = '';
  } catch (error) {
    diskGraph = null;
    graphError = messageFor(error);
  } finally {
    graphReading = false;
    drawSensorGraph();
  }
}

function drawSensorGraph() {
  if (!paneOpen('controller-workspace', 'settings-graphs')) return;
  const persistent = snapshot?.sensor_history === true;
  if (persistent) void loadSensorGraph();
  byId('sensor-csv').hidden = !persistent || !diskGraph;
  setText('sensor-graph-note', persistent ? graphError || (diskGraph ?
    `Дані ПК за останні п’ять хвилин. Пропуски не заповнюються.${diskGraph.truncated ? ' Показано лише найновіші записи.' : ''}` :
    'Завантаження локальної історії…') : 'Тимчасові дані цієї вкладки за останні п’ять хвилин.');
  const samples = persistent ? diskGraph?.frames ?? [] : sensorSamples;
  const select = byId('sensor-graph-select');
  const names = persistent ? [...(diskGraph?.names ?? [])] :
    [...new Set(samples.flatMap((sample) => [...sample.readings.keys()]))].map((name) => [name, name]);
  const key = JSON.stringify(names);
  if (select.dataset.sensorKey !== key) {
    const previous = select.value;
    setOptions('sensor-graph-select', names.length ? names : [['', 'Немає датчиків']]);
    if (names.some(([id]) => id === previous)) select.value = previous;
    select.dataset.sensorKey = key;
  }
  select.disabled = names.length === 0;
  const plot = byId('sensor-plot');
  plot.replaceChildren();
  const selectedName = names.find(([id]) => id === select.value)?.[1];
  const end = persistent ? {time: diskGraph?.end} : samples.at(-1);
  const current = persistent ? (snapshot?.sensors ?? []).find((row) => row.id === select.value) :
    end?.readings.get(select.value);
  const lastKnown = samples.findLast((sample) => Number.isFinite(sample.readings.get(select.value)?.value));
  const unit = current?.unit ?? lastKnown?.readings.get(select.value)?.unit;
  const points = samples.filter(({readings}) => !persistent || readings.has(select.value)).map(({time, readings}) => {
    const sensor = readings.get(select.value);
    return {time, value: sensor?.unit === unit ? sensor?.value : null};
  });
  const numeric = points.filter(({value}) => Number.isFinite(value)).map(({value}) => value);
  const live = Number.isFinite(current?.value) ? `${number.format(current.value)}${unit ? ` ${unit}` : ''}` : unknown;
  setText('sensor-graph-value', live);
  plot.setAttribute('aria-label', selectedName ? `Історія ${selectedName}: ${live}` : 'Немає даних датчиків');
  if (!numeric.length) {
    plot.append(svgNode('text', {x: 360, y: 125, class: 'map-label'}, 'Немає числових даних'));
    return;
  }
  const hi = Math.max(...numeric), lo = Math.min(...numeric);
  const span = hi - lo || 1;
  const yMax = hi + span * .08, yMin = lo - span * .08;
  const elapsed = persistent ? graphDuration : Math.max(2500, end.time - samples[0].time);
  for (const fraction of [0, .5, 1]) {
    const y = 18 + 194 * fraction;
    plot.append(svgNode('line', {x1: 70, x2: 696, y1: y, y2: y, class: 'plot-grid'}),
      svgNode('text', {x: 64, y: y + 4, class: 'plot-scale plot-y'}, number.format(yMax - (yMax - yMin) * fraction)));
  }
  plot.append(svgNode('text', {x: 70, y: 234, class: 'plot-scale'}, `−${number.format(elapsed / 1000)} с`),
    svgNode('text', {x: 696, y: 234, class: 'plot-scale plot-y'}, 'зараз'));
  let line = [];
  function flushLine() {
    if (line.length > 1) plot.append(svgNode('polyline', {points: line.map((p) => p.join(',')).join(' '), class: 'plot-line'}));
    else if (line.length === 1) plot.append(svgNode('circle', {cx: line[0][0], cy: line[0][1], r: 4, class: 'plot-point'}));
    line = [];
  }
  let previousTime = 0;
  for (const {value, time} of points) {
    if (time - previousTime > (persistent ? 10000 : 5500)) flushLine();
    previousTime = time;
    if (Number.isFinite(value)) line.push([696 - (end.time - time) / elapsed * 626, 18 + (yMax - value) / (yMax - yMin) * 194]);
    else flushLine();
  }
  flushLine();
}

const hostButtons = [...document.querySelectorAll('[data-windows-host]')];
const hostStateLabels = {Ready: 'готове', Running: 'виконується', Disabled: 'вимкнено', disabled: 'вимкнено',
  not_configured: 'не налаштовано', mismatch: 'інша конфігурація — змін не внесено', missing_exe: 'EXE відсутній',
  source_only: 'потрібен упакований EXE', arguments_changed: 'параметри запуску змінилися — застосуйте поточні'};
let hostSending = false;
let hostError = '';

function renderWindowsHost() {
  const host = snapshot?.windows_host;
  byId('windows-host').hidden = !host?.supported;
  if (!host?.supported) return;
  setText('windows-host-logon', `Завдання Light: ${hostStateLabels[host.logon] || 'стан невідомий'}.`);
  setText('windows-host-helper', `Завдання помічника: ${hostStateLabels[host.helper_task] || 'стан невідомий'}.`);
  setText('windows-host-feedback', hostError || (host.pending ? 'Перевірка Windows…' : host.error ||
    (host.receipt === 'uac_requested' ? 'Запит UAC передано Windows. Результат не підтверджено; після діалогу перевірте завдання.' :
      host.receipt === 'test_requested' ? 'Запит на запуск передано. Якщо Light уже працює, другий екземпляр не відкриє COM.' : '')));
  const possible = {
    enable: ['disabled', 'not_configured', 'arguments_changed'].includes(host.logon),
    test: host.logon === 'Ready',
    remove: ['Ready', 'Running', 'disabled', 'arguments_changed'].includes(host.logon),
    helper_install: host.helper_bundle && !['unknown', 'mismatch'].includes(host.helper_task),
    helper_remove: ['Ready', 'Running', 'Disabled', 'missing_exe'].includes(host.helper_task),
    refresh: true,
  };
  for (const button of hostButtons) button.disabled = hostSending || host.pending || !possible[button.dataset.windowsHost];
}

for (const button of hostButtons) button.addEventListener('click', async () => {
  const action = button.dataset.windowsHost;
  if (action !== 'refresh' && !window.confirm(`${button.textContent.trim()}?`)) return;
  hostSending = true;
  hostError = '';
  renderWindowsHost();
  try {
    await request('/api/windows-host', {action, confirm: action !== 'refresh'});
    const state = await request('/api/windows-host');
    if (snapshot) snapshot.windows_host = state;
  } catch (error) {
    hostError = messageFor(error);
  } finally {
    hostSending = false;
    renderWindowsHost();
  }
});

let firmwareCompatibility = null;
let firmwareIdentity = null;
let firmwareMessage = '';
const firmwareMaxImage = 0x140000;

function renderFirmware() {
  const status = snapshot?.firmware;
  const unavailable = !controllerAddressKnown() || status?.active === true;
  const identity = unavailable ? null : firmwareIdentity;
  byId('controller-summary').hidden = unavailable;
  setText('controller-summary', identity ? `Прошивка: ${identity.version}${identity.release === null ? '' : ` · випуск OTA: ${identity.release}`}` :
    readbackStatus('version'));
  setText('firmware-version', identity ? [
    `VERSION?: ${identity.version}`, identity.serial ? `SERIAL: ${identity.serial}` : '',
    identity.target ? `TARGET: ${identity.target}` : '', identity.usb ? `USB: ${identity.usb}` : '',
    `Лічильник випуску OTA: ${identity.release ?? 'не повідомлено'}`
  ].filter(Boolean).join(' · ') : readbackStatus('version'));
  const compatibility = unavailable ? null : firmwareCompatibility;
  const target = compatibility?.supported && compatibility.manual ? compatibility : null;
  byId('firmware-usb-form').hidden = !target;
  const file = byId('firmware-file').files[0];
  const ready = !busy && target && file && file.size >= 1024 && file.size <= firmwareMaxImage &&
    /^[0-9a-f]{64}$/i.test(byId('firmware-sha').value) && byId('firmware-confirm').checked;
  byId('firmware-write').disabled = !ready;
  byId('firmware-ota').disabled = !ready || !target?.local_ota_ready;
  setText('firmware-ota-reason', target?.local_ota_ready ?
    'Залиште USB підключеним. Light дозволить один запис вибраного BIN з IP цього ПК. SHA-256 перевіряє цілісність, а не автора файлу. Використовуйте лише довірену збірку.' :
    target ? 'Локальне OTA потребує сумісної прошивки Waveshare Native USB та Wi-Fi в приватній мережі. За потреби спочатку оновіть застосунок через USB.' : '');
  setText('firmware-inspection', compatibility?.supported ?
    `${compatibility.port} · ${compatibility.variant === 'uart' ? 'USB–UART' : 'Native USB'} · ${compatibility.slot} · VERSION?: ${compatibility.version} · лічильник випуску OTA: ${compatibility.release}` +
    (target ? '' : ' · Ручне обслуговування потребує порту COM.') : compatibility?.supported === false ?
    `Оновлення не підтримується. ${compatibility.reason}` : readbackStatus('compatibility'));
  const phases = {arm: 'Активуємо коротке вікно LAN через USB…', upload: 'Передаємо образ локальною мережею…', bootloader: 'Очікуємо завантажувач C6…', partition: 'Перевіряємо фактичну таблицю розділів…',
    write: 'Запис застосунку — не відключайте USB…', verify: 'Звіряємо записаний застосунок…',
    reconnect: 'Відновлюємо USB і перевіряємо версію…'};
  const progress = status?.active ? (phases[status.phase] ?? 'Оновлення USB…') : status?.phase === 'complete' ?
    `Версію ${status.version} підтверджено після перезапуску (${status.port}, з VERSION?). Лічильник випуску OTA: ${status.release}.` : status?.phase === 'failed' ? status.error : '';
  setText('firmware-progress', firmwareMessage || progress);
}

async function firmwareAction(action) {
  if (busy) return;
  const session = usbSession();
  busy = true;
  firmwareMessage = '';
  render();
  try {
    await drainReads();
    requireReadback(usbSession() === session, 'Контролер більше недоступний.');
    await action();
  } catch (error) {
    firmwareMessage = messageFor(error);
  } finally {
    await readState();
    busy = false;
    render();
  }
}

let windowsReleaseFeedback = '';
let windowsReleaseVersion = null;
let windowsRestartUntil = 0;

function renderReleases() {
  const windows = snapshot?.updates?.windows;
  const candidate = windows?.state === 'ready' && windows.version;
  const restarting = ['preparing', 'staged', 'restarting'].includes(windows?.restart);
  if (windows?.current && windows.current === windowsReleaseVersion) {
    windowsReleaseVersion = null;
    windowsRestartUntil = 0;
    windowsReleaseFeedback = `FanARGB Light ${windows.current}: нову версію запущено.`;
  } else if (windows?.restart === 'failed') {
    windowsRestartUntil = 0;
  } else if (windowsRestartUntil && Date.now() >= windowsRestartUntil) {
    windowsRestartUntil = 0;
    windowsReleaseFeedback = 'Новий запуск не підтверджено. Перевірте повідомлення помічника та резервну копію.';
  }
  const windowsRestartPending = windowsRestartUntil > 0;
  byId('windows-release-check').disabled = busy || !windows || windows.state === 'unsupported' || windows.state === 'checking' || restarting || windowsRestartPending;
  const windowsNote = windows?.error || windowsReleaseFeedback || (restarting || windowsRestartPending
    ? 'Перевіряємо EXE та перезапускаємо Light…' : candidate
      ? `FanARGB Light ${windows.version} перевірено й завантажено. Встановлення потребує підтвердження.`
      : ({checking: 'Перевіряємо GitHub Releases…', none: 'Новішого стабільного випуску немає.',
        unavailable: 'GitHub недоступний або випуск не пройшов перевірку. Спробуємо знову автоматично.',
        unsupported: 'Автоматичне оновлення потребує версійного портативного EXE для Windows x64.'}[windows?.state] ?? ''));
  setText('windows-release-state', windows?.current ? `Поточна версія: ${windows.current}. ${windowsNote}` : windowsNote);
  byId('windows-update-banner').hidden = !(candidate || restarting || windowsRestartPending || windows?.error || windowsReleaseFeedback);
  setText('windows-update-banner-message', windowsNote);
  byId('windows-update-install').hidden = !candidate || restarting || windowsRestartPending;
  byId('windows-update-install').disabled = !candidate || busy || restarting || windowsRestartPending || !!snapshot?.firmware?.active;

  const firmware = snapshot?.updates?.firmware;
  byId('firmware-release-check').disabled = busy || !usbSession() || !firmware || ['checking', 'waiting', 'unsupported'].includes(firmware.state) || restarting || windowsRestartPending;
  const ready = controllerAddressKnown() && !snapshot?.firmware?.active && firmware?.state === 'ready';
  setText('firmware-release-state', ready ? `Випуск ${firmware.version} перевірено й завантажено.${firmware.ota_ready ? '' : ' LAN недоступна; використайте USB.'}` :
    ({waiting: 'Підключіть Waveshare ESP32-C6-Zero через USB для автоматичної перевірки.',
      checking: 'Перевіряємо сумісний випуск…', none: 'Новішого сумісного випуску немає.',
      unsupported: 'Контролер не підтвердив профіль Waveshare ESP32-C6-Zero для автоматичного оновлення.',
      untrusted: 'На контролері не підтверджено довірений ключ видавця.',
      unavailable: 'GitHub недоступний або випуск не пройшов перевірку. Спробуємо знову автоматично.'}[firmware?.state] ?? ''));
  byId('firmware-release-usb').disabled = !ready || busy || restarting || windowsRestartPending;
  byId('firmware-release-ota').disabled = byId('firmware-release-usb').disabled || !firmware?.ota_ready;
}

function bindReleases() {
  for (const component of ['windows', 'firmware']) {
    byId(`${component}-release-check`).addEventListener('click', async () => {
      if (busy) return;
      busy = true;
      renderReleases();
      try {
        await request('/api/releases/check', {component});
        setText(`${component}-check-feedback`, 'Перевірку запущено. Результат з’явиться вище.');
        await readState();
      } catch (error) {
        setText(`${component}-check-feedback`, messageFor(error));
      } finally {
        busy = false;
        renderReleases();
      }
    });
  }
  byId('windows-update-install').addEventListener('click', () => {
    const offer = snapshot?.updates?.windows;
    if (busy || offer?.state !== 'ready' ||
        !window.confirm(`Встановити FanARGB Light ${offer.version} і перезапустити програму? Чинний EXE залишиться резервною копією.`)) return;
    windowsReleaseFeedback = '';
    firmwareAction(async () => {
      try {
        await request('/api/releases/windows', {version: offer.version, digest: offer.digest});
        windowsReleaseVersion = offer.version;
        windowsRestartUntil = Date.now() + 180000;
      } catch (error) {
        windowsReleaseFeedback = messageFor(error);
      }
    });
  });
  for (const method of ['usb', 'ota']) {
    byId(`firmware-release-${method}`).addEventListener('click', () => firmwareAction(async () => {
      const target = await request('/api/releases/firmware/inspect', {method});
      const connection = method === 'ota' ? 'LAN (OTA)' : 'USB (закрийте інші програми, які використовують COM)';
      if (!window.confirm(`Оновити Waveshare ESP32-C6-Zero (${target.port}, ${target.variant === 'uart' ? 'USB–UART' : 'Native USB'}) через ${connection}?\nВипуск ${target.release} → ${target.candidate}.${target.signed ? '' : '\nВипуск без підпису: SHA-256 не підтверджує автора. Довіряйте лише офіційному репозиторію.'} Не від’єднуйте контролер до перевірки запуску.`)) return;
      await request('/api/releases/firmware/apply', {token: target.token});
    }));
  }
}

function bindFirmware() {
  for (const id of ['firmware-file', 'firmware-sha', 'firmware-confirm']) {
    byId(id).addEventListener('input', () => {
      if (id !== 'firmware-confirm') byId('firmware-confirm').checked = false;
      renderFirmware();
    });
  }
  byId('firmware-usb-form').addEventListener('submit', (event) => {
    event.preventDefault();
    const ota = event.submitter === byId('firmware-ota');
    if (!event.submitter || event.submitter.disabled) return;
    const target = firmwareCompatibility;
    const file = byId('firmware-file').files[0];
    const headers = {'Content-Type': 'application/octet-stream',
      'X-Light-Image-SHA256': byId('firmware-sha').value.toLowerCase()};
    const session = usbSession();
    if (session) headers['X-Light-USB-Session'] = session;
    firmwareAction(async () => {
      requireReadback(firmwareCompatibility === target, 'Перевірений контролер більше недоступний.');
      // Prepare a one-shot update offer only after the user confirms this file.
      const offer = await request('/api/firmware/inspect', {});
      requireReadback(nonempty(offer?.offer) && ['port', 'variant', 'slot', 'board', 'version', 'release'].every((key) =>
        offer[key] === target[key]) && (!ota || offer.local_ota_ready), 'Сумісність контролера змінилась; запис не розпочато.');
      headers['X-Light-USB-Confirm'] = offer.offer;
      byId('firmware-usb-form').reset();
      const response = await fetch(ota ? '/api/firmware/ota/local' : '/api/firmware/usb', {method: 'POST',
        mode: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(15000), headers, body: file});
      if (response.status !== 202) {
        const body = await response.json().catch(() => null);
        throw new Error(body?.error || `Помилка локального сервера (HTTP ${response.status}).`);
      }
    });
  });
}

const networkSettings = {wifi: null, mqtt: null};
const wifiPollLimit = 6;
let wifiSession = null;
let mqttBrokerDirty = false;

function wifiTabOpen() {
  return paneOpen('controller-workspace', 'settings-wifi');
}

function setWifiSession(id) {
  if ((wifiSession?.id ?? null) === id) return;
  wifiSession = id ? {id, pending: true, reading: null, polls: wifiPollLimit, dirty: false, error: ''} : null;
  networkSettings.wifi = networkStatus = null;
  byId('wifi-form').reset();
  setText('wifi-feedback', '');
}

function queueWifiRead() {
  if (!wifiSession || wifiSession.reading) return;
  wifiSession.pending = true;
  readAutomatically();
}

function readWifiIfDue(periodic = false) {
  const session = wifiSession;
  if (!session || usbSession() !== session.id) return false;
  const wifi = networkSettings.wifi?.data;
  if (!session.pending) {
    const visible = wifiTabOpen() || paneOpen('lighting-workspace', 'lighting-network');
    if (!periodic || !visible || !wifi?.enabled || wifi.connected || session.error || !session.polls) return false;
    session.polls--;
  }
  session.pending = false;
  session.reading = true;
  startAutomaticRead(async () => {
    try { await readWifi(session); }
    finally { session.reading = false; }
  });
  return true;
}

async function readWifi(session) {
  try {
    const data = await request('/api/wifi/read', {session: session.id});
    await reading;
    if (wifiSession !== session || usbSession() !== session.id) return;
    validateWifi(data);
    const previous = networkSettings.wifi?.data;
    if (previous && previous.ip !== data.ip) invalidateFirmwareCompatibility();
    networkSettings.wifi = {port: snapshot.port, data};
    networkStatus = null;
    session.error = '';
    session.legacy = false;
    if (!session.dirty) fillWifiForm(data);
  } catch (error) {
    if (wifiSession === session && usbSession() === session.id) {
      session.error = messageFor(error);
      session.legacy = error.status === 409;
    }
  } finally {
    session.lastRead = Date.now();
  }
}

function validateWifi(data) {
  requireReadback(typeof data?.enabled === 'boolean' && typeof data.connected === 'boolean' &&
    typeof data.password_set === 'boolean' && (data.enabled ? typeof data.ssid === 'string' && data.ssid.length > 0 : data.ssid === null && !data.password_set) &&
    (data.connected ? data.enabled && nonempty(data.ip) : data.ip === null));
}

function fillWifiForm(data) {
  byId('wifi-form').reset();
  byId('wifi-ssid').value = data.ssid ?? '';
  byId('wifi-password-mode').value = data.password_set ? 'keep' : '';
}

async function networkTask(section, action, payload, accept) {
  const port = snapshot?.port;
  const usbId = usbSession();
  if (busy || !usbId || !networkSettings[section]) return;
  const session = wifiSession;
  busy = true;
  setText(`${section}-feedback`, '');
  render();
  try {
    await drainReads();
    requireReadback(controllerAddressKnown() && usbSession() === usbId, 'Контролер більше недоступний.');
    if (section === 'wifi') {
      requireReadback(session && wifiSession === session, 'Контролер більше недоступний.');
      invalidateFirmwareCompatibility();
      networkSettings.wifi = networkStatus = networkSettings.mqtt = null;
      readbacks.delete('mqtt');
      readbacks.delete('network');
      session.error = '';
    }
    const data = await request(`/api/${section}/${action}`, payload);
    accept(data);
    networkSettings[section] = {port, data};
    const password = section === 'wifi' && payload.password_mode === 'set' || section === 'mqtt' && action === 'auth' && payload.password;
    setText(`${section}-feedback`, password ? 'Налаштування підтверджено через USB; значення пароля не зчитується.' :
      'Зміну налаштувань перевірено через USB.');
  } catch (error) {
    setText(`${section}-feedback`, messageFor(error));
    if (section === 'wifi' && session && wifiSession === session) session.pending = true;
  } finally {
    await readState();
    busy = false;
    render();
    readAutomatically();
  }
}

function wifiTask(action, payload = {}) {
  networkTask('wifi', action, payload, (data) => {
    validateWifi(data);
    requireReadback((action !== 'off' || !data.enabled) &&
      (action !== 'save' || data.enabled && (payload.password_mode === 'keep' || data.password_set === (payload.password_mode === 'set'))));
    wifiSession.dirty = false;
    wifiSession.polls = wifiPollLimit;
    fillWifiForm(data);
  });
}

function acceptMqtt(data, expected = {}) {
  requireReadback(data && ['enabled', 'connected', 'auth', 'discovery'].every((key) => typeof data[key] === 'boolean') &&
    (data.broker === null || nonempty(data.broker)) && tuple([data.port], 1, 1, 65535) && nonempty(data.topic) &&
    Object.entries(expected).every(([key, value]) => data[key] === value));
  if (!mqttBrokerDirty || Object.hasOwn(expected, 'broker')) {
    mqttBrokerDirty = false;
    byId('mqtt-broker').value = data.broker ?? '';
    byId('mqtt-port').value = data.port;
  }
}

function mqttTask(action, payload) {
  const expected = action === 'broker' ? payload : action === 'auth' ? {auth: payload.username !== ''} : {[action]: payload.enabled};
  networkTask('mqtt', action, payload, (data) => acceptMqtt(data, expected));
}

function currentGpio() {
  return deviceSession() && gpioReadback?.port === devicePort() ? gpioReadback : null;
}

const gpioLabel = (pin) => pin == null || pin === -1 ? '—' : `GPIO ${pin}`;
const gpioRoles = [['PWR_SW', 'Вихід'], ['PWR_LED', 'Вхід']];
const gpioAssignments = (pins, key) => [...pins[key], ...(pins[`pc_${key}`] ?? [])];
const gpioMapDraft = (pins) => gpioAssignments(pins, 'configured').map((pin, index) => gpioPinDrafts.get(index) ?? pin);

function renderGpio() {
  const readback = currentGpio();
  const pins = readback?.supported ? readback : null;
  const editable = pins?.writable === true && pins.state !== 'UNAVAILABLE' && !pins.pending;
  const countReady = editable && pins.effective.some((pin) => pin !== -1);
  const mapReady = editable && pins.map_writable !== false;
  const rebootReady = pins?.writable && pins.map_writable !== false && pins.pending;
  const configured = pins ? gpioAssignments(pins, 'configured') : [];
  const active = pins ? gpioAssignments(pins, 'effective') : [];
  const draft = editable ? gpioMapDraft(pins) : configured;
  byId('gpio-pc-help').hidden = !pins?.pc_configured;
  const powerReady = !!usbSession() && pins?.power_pulse === true && !pins.pending && pins.pc_effective?.[0] >= 0 && !busy && !snapshot?.firmware?.active;
  byId('pc-power-press').disabled = !powerReady;
  byId('pc-power-force').disabled = !powerReady;
  let mapInvalid = false;
  for (const [index, row] of gpioRows.entries()) {
    if (row.role) {
      if (!pins?.pc_configured) {
        row.node.remove();
        continue;
      }
      if (!row.node.parentNode) byId('gpio-table').tBodies[0].append(row.node);
    }
    const pin = draft[index];
    const effective = active[index];
    const observedCount = pins?.counts[index];
    const dirtyPin = pins && pin !== configured[index];
    const countDraft = editable && gpioCountDrafts.get(index);
    const dirtyCount = countDraft && countDraft.value !== String(observedCount);
    const countTargetChanged = dirtyCount && countDraft.gpio !== effective;
    const duplicate = pin >= 0 && draft.filter((value) => value === pin).length > 1;
    const notAllowed = pin >= 0 && !pins.allowed.includes(pin);
    const owner = pin >= 0 ? active.indexOf(pin) : -1;
    const liveConflict = owner !== -1 && owner !== index && Math.max(index, owner) >= channelIds.length;
    mapInvalid ||= duplicate || notAllowed || liveConflict;
    if (row.readback !== pins) {
      const options = pins ? [[-1, '—'], ...pins.allowed.map((value) => [value, String(value)])] : [['', '—']];
      if (notAllowed) options.push([pin, String(pin)]);
      row.pin.replaceChildren(...options.map(([value, label]) => new Option(label, value)));
      row.readback = pins;
    }
    row.pin.value = String(pin ?? '');
    row.pin.disabled = busy || !mapReady;
    row.pin.setAttribute('aria-invalid', String(duplicate || notAllowed || liveConflict));
    row.configured.hidden = !dirtyPin;
    row.configured.textContent = dirtyPin ? `ESP: ${gpioLabel(configured[index])}` : '';
    row.effective.textContent = gpioLabel(effective);
    if (!row.role) {
      const count = String(countDraft?.value ?? observedCount ?? '');
      if (row.count.value !== count) row.count.value = count;
      row.count.disabled = busy || !editable || effective === -1 ||
        (!!lanSession() && liveChannels()[index]?.effect === 'external');
      row.observed.hidden = !dirtyCount;
      row.observed.textContent = dirtyCount ? `ESP: ${observedCount}` : '';
      row.saveCount.hidden = !dirtyCount || !editable || effective === -1;
      row.saveCount.disabled = row.count.disabled || !dirtyCount || !row.count.validity.valid || countTargetChanged;
    }
    row.status.textContent = !pins ? '—' : duplicate ? 'Дубль GPIO' : notAllowed ? 'GPIO недоступний' :
      liveConflict ? 'Звільніть GPIO та перезапустіть' :
      pins.pending && configured[index] !== effective ? 'Очікує перезапуску' :
      countTargetChanged ? 'GPIO змінився; перевірте LED' : dirtyPin || dirtyCount ? 'Чернетка' :
      effective === -1 ? 'Не призначено' : row.role === 'PWR_SW' ? 'Високий імпеданс' :
      row.role === 'PWR_LED' ? `Зчитаний рівень: ${pins.pwr_led_level ?? 'невідомо'}` : observedCount === 0 ? 'Задайте LED' : 'Активний';
  }
  byId('gpio-form').hidden = !mapReady;
  byId('lan-gpio-refresh').hidden = !lanSession();
  byId('lan-gpio-refresh').disabled = busy || !!autoReading;
  byId('gpio-reboot-form').hidden = !rebootReady;
  byId('gpio-count-help').hidden = !countReady;
  byId('gpio-save').disabled = busy || !mapReady || mapInvalid || same(draft, configured) || !byId('gpio-confirm').checked;
  byId('gpio-reboot').disabled = busy || !rebootReady || !byId('gpio-reboot-confirm').checked;
  const note = !snapshot ? 'Немає актуальних даних про USB-зв’язок.' :
    !deviceSession() ? 'Підключіть ESP32-C6, щоб зчитати GPIO.' :
      !readback ? readbackStatus('gpio') :
        !pins ? 'Ця прошивка не підтримує налаштування GPIO в Light.' :
          pins.pending ? 'Потрібен перезапуск. Збережені GPIO ще не застосовано.' :
            {EMPTY: 'Збереженої конфігурації немає.', INVALID: 'Збережена конфігурація недійсна.',
              UNAVAILABLE: 'Сховище GPIO недоступне.', VALID: 'Зчитано конфігурацію GPIO з ESP32.'}[pins.state];
  const needsCount = countReady && pins.effective.some((pin, index) => pin !== -1 && pins.counts[index] === 0);
  setText('gpio-state', note + (needsCount ? ' GPIO вже активні. Вкажіть кількість LED для підключеної стрічки.' : ''));
  setText('gpio-feedback', gpioFeedback || (lanSession() ? 'Через LAN доступне читання GPIO та кількість LED. Для призначення GPIO й перезапуску потрібен USB.' :
    pins && !pins.writable ? 'USB-ідентичність не підтверджено; доступне лише читання.' : ''));
}

function acceptGpio(data, port, action = 'read', payload = null, previous = null) {
  if (action === 'read' && data?.supported === false) {
    gpioReadback = {supported: false, port};
    return;
  }
  requireReadback(data?.supported === true && data.port === port && nonempty(data.revision) &&
    typeof data.writable === 'boolean' && typeof data.pending === 'boolean' && ['EMPTY', 'VALID', 'INVALID', 'UNAVAILABLE'].includes(data.state) &&
    Array.isArray(data.allowed) && data.allowed.every((value) => Number.isInteger(value) && value >= 0 && value <= 30) &&
    tuple(data.configured, 8, -1, 30) && tuple(data.effective, 8, -1, 30) && tuple(data.counts, 8, 0, 170) &&
    (['pc_configured', 'pc_effective', 'pwr_led_level'].every((key) => !Object.hasOwn(data, key)) ||
      tuple(data.pc_configured, 2, -1, 30) && tuple(data.pc_effective, 2, -1, 30) &&
      (data.pc_effective[1] === -1 ? data.pwr_led_level === null : [null, 0, 1].includes(data.pwr_led_level))) &&
    (action !== 'map' || data.pending && same(gpioAssignments(data, 'configured'), payload.pins) &&
      same(gpioAssignments(data, 'effective'), gpioAssignments(previous, 'effective'))) &&
    (action !== 'count' || !data.pending && same(gpioAssignments(data, 'configured'), gpioAssignments(previous, 'configured')) &&
      same(gpioAssignments(data, 'effective'), gpioAssignments(previous, 'effective')) &&
      data.count === payload.count && data.counts[payload.channel - 1] === payload.count));
  gpioReadback = data;
  byId('gpio-form').reset();
  byId('gpio-reboot-form').reset();
  if (action === 'map') gpioPinDrafts.clear();
  if (action === 'count') gpioCountDrafts.delete(payload.channel - 1);
  gpioFeedback = action === 'count' ? `Підтверджено ESP32: ARGB ${payload.channel} · ${data.count} LED.` :
    ({applied: 'Підтверджено: збережені GPIO застосовано на тому самому контролері.',
      different_device: 'Виявлено інший контролер. Застосування GPIO не підтверджено.',
      unconfirmed: 'Контролер не підтвердив застосування збережених GPIO.'}[data.verification] ?? gpioFeedback);
}

async function gpioAction(action, payload) {
  if (busy || !deviceSession() || (lanSession() && action !== 'count')) return;
  const port = devicePort(), previous = currentGpio();
  const session = deviceSession();
  busy = true;
  gpioFeedback = '';
  render();
  try {
    await drainReads();
    requireReadback(deviceSession() === session && currentGpio() === previous && previous?.writable,
      'Контролер або налаштування GPIO змінилися; перевірте нове зчитування.');
    if (action === 'count') invalidateChannelReadback(payload.channel);
    const value = {...payload, revision: previous.revision, confirm: true};
    const data = lanSession() ? (await request('/api/lan/gpio', {session, action, value})).result :
      await request(`/api/gpio/${action}`, value);
    lightingDiagnostics = null;
    readbacks.delete('diagnostics');
    if (action === 'reboot') {
      requireReadback(data?.ok === true);
      gpioReadback = null;
      gpioFeedback = 'Запит на перезапуск прийнято. Підключіть той самий контролер, щоб Light підтвердив застосування GPIO.';
    } else {
      acceptGpio(data, port, action, payload, previous);
    }
  } catch (error) {
    gpioReadback = null;
    readbacks.delete('gpio');
    gpioFeedback = messageFor(error);
  } finally {
    await readState();
    busy = false;
    render();
    readAutomatically();
  }
}

function renderWifi() {
  const session = snapshot?.session === wifiSession?.id ? wifiSession : null;
  const wifi = session ? networkSettings.wifi?.data : null;
  const unavailable = !snapshot ? 'Немає актуальних даних про USB-зв’язок.' :
    !session ? 'Підключіть ESP32 через USB, щоб зчитати стан Wi-Fi.' :
      session.reading || session.pending ? 'Зчитуємо стан Wi-Fi ESP32…' : 'Стан Wi-Fi ESP32 не зчитано.';
  setText('settings-wifi-state', session?.error ? `Не вдалося оновити стан Wi-Fi. ${session.error}` : wifi ? (wifi.enabled ?
    `Зчитано через USB · SSID: ${wifi.ssid} · пароль ${wifi.password_set ? 'задано' : 'не задано'} · ${wifi.connected ? `підключено (${wifi.ip})` : 'не підключено'}.` :
    'Зчитано через USB · Wi-Fi вимкнений, налаштування мережі відсутні.') : unavailable);
  setText('lighting-network-status', networkStatus && (session || lanSession()) ? wifiStatusText(networkStatus) :
    session?.legacy ? readbackStatus('network') : session?.error || (wifi ? wifiStatusText(wifi) : unavailable));
  byId('wifi-form').hidden = !wifi;
  const settingPassword = byId('wifi-password-mode').value === 'set';
  byId('wifi-password').disabled = busy || !wifi || !settingPassword;
  byId('wifi-password').required = !byId('wifi-password').disabled;
  if (!settingPassword) byId('wifi-password').value = '';
  byId('wifi-off').disabled = busy || !wifi?.enabled;
  byId('wifi-form').querySelector('button[type="submit"]').disabled = busy;
}

function renderLightingDiagnostics() {
  const result = usbSession() ? lightingDiagnostics : null;
  const data = result?.data ?? null;
  setText('lighting-diagnostics-state', data ? `Зчитано через USB о ${result.time} · VERSION?: ${data.version}` : readbackStatus('diagnostics'));
  if (renderedLightingDiagnostics === data) return;
  renderedLightingDiagnostics = data;
  byId('lighting-diagnostics-results').hidden = !data;
  if (!data) {
    for (const id of ['status-led-readback', 'argb-pin-readback', 'argb-count-readback']) setText(id, '');
    byId('argb-diagnostics-rows').replaceChildren();
    return;
  }

  const {status_led: led, pincfg: pins, argb} = data;
  const txLabel = {WAIT: 'очікування першої передачі', OK: 'успіх драйвера', ERROR: 'помилка драйвера', HALTED: 'передачі зупинено'};
  setText('status-led-readback', led.state === 'readback' ? [
    `GPIO ${led.gpio} · TX=${led.tx} (${txLabel[led.tx]}).`,
    `Спроби: ${led.attempts} · успішні: ${led.ok} · невдалі: ${led.fail}.`,
    `Остання помилка: ${led.last_fail_stage} · ${led.last_fail_err}.`,
  ].join(' ') : led.state === 'unsupported' ? 'Не підтримується цією прошивкою: STATUS_LED=1 не заявлено.' :
    'Контролер відхилив STATUSLED?; стан невідомий.');
  byId('status-led-evidence').hidden = led.state !== 'readback';

  const effective = pins.state === 'readback' ? pins.effective : null;
  const counts = argb.state === 'readback' ? argb.counts : null;
  setText('argb-pin-readback', effective ? `PINCFG? · стан збереження: ${pins.storage_state}${pins.pending ?
    ' · збережені зміни ще не застосовано' : ''}.` : pins.state === 'unsupported' ?
    'Читання активних GPIO не підтримується: PINCFG=1 не заявлено.' : 'Контролер відхилив PINCFG?; активні GPIO невідомі.');
  setText('argb-count-readback', counts ? 'Кількість LED зчитано з контролера (LEDCOUNTS).' :
    'Контролер відхилив LEDS; кількість LED невідома.');
  byId('argb-diagnostics-table').hidden = !effective && !counts;
  byId('argb-diagnostics-rows').replaceChildren(...(!effective && !counts ? [] : channelIds.map((channel, index) => {
    const row = document.createElement('tr');
    const label = document.createElement('th');
    label.scope = 'row';
    label.textContent = String(channel);
    row.append(label);
    const gpio = effective?.[index];
    row.insertCell().textContent = gpio === undefined ? unknown : gpio === -1 ? 'Не призначено' : `GPIO ${gpio}`;
    row.insertCell().textContent = counts?.[index] ?? unknown;
    return row;
  })));
}

const diagnosticOperations = ['version', 'led_counts'];
const diagnosticEvents = {
  usb_connected: 'USB підключено', usb_recovered: 'Зв’язок USB відновлено', usb_disconnected: 'USB відключено',
  usb_failed: 'Не вдалося підтвердити зв’язок USB', usb_auto_enabled: 'Автопідключення USB увімкнено',
  usb_auto_disabled: 'Автопідключення USB вимкнено', lighting_readback: 'Зчитано діагностику підсвітки',
  lighting_rejected: 'Контролер відхилив діагностику підсвітки', console_rejected: 'Контролер відхилив зчитування',
  console_version: 'Зчитано версію прошивки', console_led_counts: 'Зчитано кількість LED',
  maintenance_started: 'Почато оновлення прошивки', maintenance_complete: 'Оновлення прошивки підтверджено',
  maintenance_failed: 'Оновлення прошивки не підтверджено',
  usb_busy: 'USB-порт зайнято', usb_busy_retry: 'USB-порт зайнято; повторимо підключення',
  usb_busy_exhausted: 'USB-порт досі зайнято; автоматичні спроби вичерпано',
};

function canReadDiagnostic() {
  return !!usbSession() && !['preparing', 'staged', 'restarting'].includes(snapshot?.updates?.windows?.restart);
}

function renderDiagnosticConsole() {
  const session = usbSession();
  const disabled = busy || !canReadDiagnostic();
  for (const operation of diagnosticOperations) byId(`diagnostic-${operation}`).disabled = disabled;
  byId('console-command').disabled = disabled;
  byId('console-send').disabled = disabled;
  setText('diagnostic-result', session && diagnosticResult?.session === session ? diagnosticResult.text : '');
  const entries = Array.isArray(snapshot?.journal) ? snapshot.journal : [];
  const key = JSON.stringify(entries);
  if (key === renderedDiagnosticJournal) return;
  renderedDiagnosticJournal = key;
  byId('diagnostic-journal-empty').hidden = entries.length > 0;
  const journal = byId('diagnostic-journal');
  journal.hidden = !entries.length;
  journal.replaceChildren(...entries.map(({sequence, event, observed_utc}) => {
    const row = document.createElement('li');
    row.value = sequence;
    row.textContent = `${observed_utc} · ${Object.hasOwn(diagnosticEvents, event) ? diagnosticEvents[event] : 'Діагностична подія'}`;
    return row;
  }));
}

function renderSettings() {
  const connected = controllerAddressKnown();
  setText('settings-firmware-port', snapshot?.lan?.reserved ? 'Для оновлення прошивки відключіть LAN і підключіть USB для явного підтвердження.' :
    `Порт контролера: ${connected ? snapshot.port : 'не підключено'}`);
  renderFirmware();
  renderReleases();
  renderWindowsHost();
  renderGpio();
  setText('settings-console-state', lanSession() ? `LAN · ${devicePort()} · USB-консоль і діагностика USB недоступні.` : readError || (connected ? `Послідовний зв’язок: ${snapshot.port}` : 'Послідовний зв’язок відсутній.'));
  renderWifi();
  const mqtt = usbSession() ? networkSettings.mqtt?.data : null;
  byId('mqtt-controls').hidden = !mqtt;
  byId('mqtt-auth-off').disabled = busy || !mqtt?.auth;
  byId('mqtt-discovery').disabled = busy || !mqtt;
  byId('mqtt-enabled').disabled = busy || !mqtt?.broker;
  for (const id of ['mqtt-broker-form', 'mqtt-auth-form']) byId(id).querySelector('button[type="submit"]').disabled = busy;
  setText('mqtt-discovery', `${mqtt?.discovery ? 'Вимкнути' : 'Увімкнути'} виявлення Home Assistant`);
  setText('mqtt-enabled', `${mqtt?.enabled ? 'Вимкнути' : 'Увімкнути'} MQTT`);
  setText('settings-mqtt-state', mqtt ? [
    `Зчитано через USB · MQTT ${mqtt.enabled ? 'увімкнено' : 'вимкнено'}`,
    mqtt.broker ? `брокер ${mqtt.broker}:${mqtt.port}` : 'брокер не задано',
    `зв’язок з брокером: ${mqtt.connected ? 'підключено' : 'не підключено'}`,
    `облікові дані ${mqtt.auth ? 'задані' : 'не задані'}`,
    `виявлення HA ${mqtt.discovery ? 'увімкнено' : 'вимкнено'}`, mqtt.topic
  ].join(' · ') : readbackStatus('mqtt'));
  renderLightingDiagnostics();
  renderDiagnosticConsole();
  drawSensorGraph();
}

function bindGpio() {
  for (const action of ['press', 'force']) {
    byId(`pc-power-${action}`).addEventListener('click', async () => {
      if (busy || !usbSession()) return;
      const text = action === 'force' ? 'Подати 2-секундний імпульс? ПК може примусово вимкнутися.' : 'Подати 0,5-секундний імпульс кнопки ПК?';
      if (!window.confirm(text)) return;
      busy = true;
      renderGpio();
      try {
        await request('/api/pc-power', {action, confirm: true});
        setText('pc-power-status', 'Команду прийнято. Стан живлення ПК не підтверджено.');
      } catch (error) {
        setText('pc-power-status', messageFor(error));
      } finally {
        busy = false;
        renderGpio();
      }
    });
  }
  byId('lan-gpio-refresh').addEventListener('click', () => {
    if (busy || autoReading || !lanSession()) return;
    gpioReadback = null;
    gpioFeedback = '';
    readbacks.delete('gpio');
    readAutomatically();
  });
  const body = byId('gpio-table').tBodies[0];
  for (const [index, channel] of [...channelIds, ...gpioRoles].entries()) {
    const [role, direction] = Array.isArray(channel) ? channel : [null, null];
    const node = byId('gpio-row').content.firstElementChild.cloneNode(true);
    const row = {
      node, role,
      pin: node.querySelector('select'), count: node.querySelector('input'), saveCount: node.querySelector('button'),
      configured: node.querySelector('[data-configured]'), effective: node.querySelector('[data-effective]'),
      observed: node.querySelector('[data-count]'), status: node.querySelector('[data-status]'),
    };
    const name = role ?? `ARGB ${channel}`;
    node.querySelector('th').textContent = role ? `${name} · ${direction}` : name;
    row.effective.id = `gpio-effective-${role ? role.toLowerCase() : channel}`;
    row.pin.setAttribute('aria-label', `${name} · ${role ? 'GPIO' : 'DATA GPIO'}`);
    row.pin.addEventListener('change', () => {
      if (row.pin.disabled) return;
      const pin = Number(row.pin.value);
      if (pin === gpioAssignments(currentGpio(), 'configured')[index]) gpioPinDrafts.delete(index);
      else gpioPinDrafts.set(index, pin);
      byId('gpio-confirm').checked = false;
      renderGpio();
    });
    gpioRows.push(row);
    if (role) {
      row.count.closest('td').textContent = '—';
      continue;
    }
    body.append(node);
    row.count.setAttribute('aria-label', `${name} · Кількість LED`);
    row.saveCount.setAttribute('aria-label', `${name} · Зберегти LED`);
    row.count.addEventListener('input', () => {
      if (row.count.disabled) return;
      const {counts, effective} = currentGpio();
      if (row.count.valueAsNumber === counts[index]) gpioCountDrafts.delete(index);
      else gpioCountDrafts.set(index, {value: row.count.value, gpio: effective[index]});
      renderGpio();
    });
    row.saveCount.addEventListener('click', () => {
      if (row.saveCount.disabled) return;
      const count = row.count.valueAsNumber;
      if (window.confirm(`${name}: зберегти фактичну кількість LED (${count})? Поточний ефект цього каналу зупиниться.`)) {
        gpioAction('count', {channel, count});
      }
    });
  }
  for (const [action, form, button, values] of [
    ['map', 'gpio-form', 'gpio-save', () => ({pins: gpioMapDraft(currentGpio())})],
    ['reboot', 'gpio-reboot-form', 'gpio-reboot', () => ({})],
  ]) {
    byId(form).addEventListener('input', renderGpio);
    byId(form).addEventListener('change', renderGpio);
    byId(form).addEventListener('submit', (event) => {
      event.preventDefault();
      if (!byId(button).disabled) gpioAction(action, values());
    });
  }
  renderGpio();
}

function bindSettings() {
  byId('console-command-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    if (busy || !canReadDiagnostic()) return;
    const input = byId('console-command');
    const command = input.value;
    if (!command || !window.confirm('Надіслати цю команду контролеру? Вона може змінити налаштування або стан ПК.')) return;
    input.value = '';
    const session = usbSession();
    busy = true;
    renderDiagnosticConsole();
    setText('console-output', 'Очікуємо відповідь…');
    try {
      const data = await request('/api/diagnostics/command', {command, confirm: true});
      if (usbSession() !== session) throw new Error('USB-сесію змінено; результат не підтверджено.');
      if (!Array.isArray(data?.lines) || !data.lines.every((line) => typeof line === 'string')) throw new Error('Некоректна відповідь консолі.');
      setText('console-output', data.lines.length ? data.lines.join('\n') : 'Контролер не надіслав текстової відповіді.');
    } catch (error) {
      setText('console-output', `${messageFor(error)} Команду не повторено автоматично.`);
    } finally {
      busy = false;
      renderDiagnosticConsole();
    }
  });
  for (const operation of diagnosticOperations) {
    byId(`diagnostic-${operation}`).addEventListener('click', () => {
      if (busy || !canReadDiagnostic()) return;
      diagnosticResult = null;
      runAction('/api/diagnostics/console', {operation}, canReadDiagnostic, (data, session) => {
        const text = operation === 'version' && typeof data?.version === 'string' && /^[0-9]{1,10}$/.test(data.version) ?
          `Версія прошивки: ${data.version}` : operation === 'led_counts' && Array.isArray(data?.counts) &&
            data.counts.length === 8 && data.counts.every(Number.isInteger) ?
            `Кількість LED: ${data.counts.join(', ')}` : '';
        requireReadback(nonempty(text));
        diagnosticResult = {session, text};
      });
    });
  }
  bindFirmware();
  bindReleases();
  bindGpio();
  const navigationChanged = () => {
    if (!wifiTabOpen()) byId('wifi-password').value = '';
    if (!paneOpen('controller-workspace', 'settings-mqtt')) byId('mqtt-auth-form').reset();
    autoSelectionChanged();
    drawSensorGraph();
  };
  const showWorkspace = bindNavigation('workspace', navigationChanged);
  const showController = bindNavigation('controller', navigationChanged);
  const openController = (pane) => {
    showWorkspace('controller-workspace', false);
    showController(pane);
    document.querySelector(`[data-controller="${pane}"]`).focus();
  };
  setText('settings-browser', `Браузер: ${navigator.userAgentData?.platform || navigator.platform || unknown}`);
  setText('settings-origin', `Адреса Light: ${location.origin}`);
  byId('sensor-graph-select').addEventListener('change', drawSensorGraph);
  for (const event of ['input', 'change']) byId('wifi-form').addEventListener(event, () => {
    if (wifiSession) wifiSession.dirty = true;
  });
  byId('wifi-password-mode').addEventListener('change', renderWifi);
  byId('wifi-form').addEventListener('submit', (event) => {
    event.preventDefault();
    const password = byId('wifi-password');
    const payload = {ssid: byId('wifi-ssid').value, password_mode: byId('wifi-password-mode').value, password: password.value};
    password.value = '';
    wifiTask('save', payload);
  });
  byId('wifi-off').addEventListener('click', () => {
    if (!busy && window.confirm('Вимкнути Wi-Fi і стерти збережені SSID та пароль на ESP32?')) wifiTask('off');
  });
  byId('mqtt-broker-form').addEventListener('input', () => { mqttBrokerDirty = true; });
  byId('mqtt-broker-form').addEventListener('submit', (event) => {
    event.preventDefault();
    mqttTask('broker', {broker: byId('mqtt-broker').value, port: byId('mqtt-port').valueAsNumber});
  });
  byId('mqtt-auth-form').addEventListener('submit', (event) => {
    event.preventDefault();
    const payload = {username: byId('mqtt-username').value, password: byId('mqtt-password').value};
    event.target.reset();
    mqttTask('auth', payload);
  });
  byId('mqtt-auth-off').addEventListener('click', () => {
    if (!busy && window.confirm('Стерти збережені облікові дані MQTT на ESP32?')) mqttTask('auth', {username: '', password: ''});
  });
  for (const action of ['enabled', 'discovery']) {
    byId(`mqtt-${action}`).addEventListener('click', () => mqttTask(action, {enabled: !networkSettings.mqtt?.data[action]}));
  }
  byId('channel-gpio').addEventListener('click', () => openController('settings-gpio'));
  byId('lighting-wifi-settings').addEventListener('click', () => openController('settings-wifi'));
}

function paneOpen(workspace, pane) {
  return !byId(workspace).hidden && !byId(pane).hidden;
}

function selectedReadbacks() {
  const keys = [];
  const lighting = (name) => paneOpen('lighting-workspace', `lighting-${name}`);

  if (lighting('control')) {
    if (!lanSession()) keys.push('layout');
    if (caseGroup !== null) keys.push(`group:${caseGroup + 1}`);
  }
  if (lighting('channels')) {
    const available = channelIds.filter(channelAvailable);
    keys.push(...available.map((channel) => `channel:${channel}`));
    // The empty-output hint distinguishes unassigned pins from active pins with no LEDs.
    if (!available.length && liveChannels().length === 8 && liveChannels().every((row) => row.available === false)) keys.push('gpio');
  }
  if (lighting('network') && (lanSession() || wifiSession?.legacy)) keys.push('network');
  if (lanSession()) {
    if (paneOpen('controller-workspace', 'settings-gpio')) keys.push('gpio');
    return keys;
  }
  if (usbSession() && snapshot?.lan && byId('lan-settings').open) keys.push('receivers');
  if (paneOpen('controller-workspace', 'settings-firmware')) keys.push('compatibility');
  if (paneOpen('controller-workspace', 'settings-mqtt')) keys.push('mqtt');
  if (paneOpen('controller-workspace', 'settings-gpio')) keys.push('gpio');
  if (paneOpen('controller-workspace', 'settings-console')) keys.push('diagnostics');
  return keys;
}

let previousReadSelection = [];
let networkWasOpen = false;

function autoSelectionChanged() {
  restartCasePreview();
  const keys = selectedReadbacks();
  for (const key of keys) {
    if (previousReadSelection.includes(key)) continue;
    const current = readbacks.get(key);
    if (current?.error || (key.startsWith('group:') && confirmedGroup?.slot !== Number(key.split(':')[1]))) {
      if (!current?.pending) readbacks.delete(key);
    }
  }
  previousReadSelection = keys;
  const networkOpen = wifiTabOpen() || paneOpen('lighting-workspace', 'lighting-network');
  if (networkOpen && !networkWasOpen && wifiSession &&
      (wifiTabOpen() || Date.now() - (wifiSession.lastRead ?? 0) >= 2500)) {
    wifiSession.polls = wifiPollLimit;
    queueWifiRead();
  }
  networkWasOpen = networkOpen;
  readAutomatically();
}

function readbackStatus(key) {
  if (snapshot?.firmware?.active) return 'Зчитування призупинено під час оновлення прошивки.';
  if (!deviceSession() || (lanSession() && ['mqtt', 'diagnostics'].includes(key))) return 'Підключіть ESP32 через USB, щоб зчитати параметри.';
  const error = readbacks.get(key)?.error;
  return error ? `Не вдалося зчитати. ${error}` : `Зчитуємо через ${lanSession() ? 'LAN' : 'USB'}…`;
}

function invalidateFirmwareCompatibility() {
  readbacks.delete('compatibility');
  firmwareCompatibility = null;
  byId('firmware-confirm').checked = false;
}

async function drainReads() {
  // Do not abort a serial transaction to make room for a write.
  await reading;
  await autoReading;
}

function startAutomaticRead(read) {
  autoReading = read().finally(() => {
    autoReading = null;
    render();
    readAutomatically();
  });
  render();
}

function readAutomatically(periodic = false) {
  const session = deviceSession();
  const restarting = ['preparing', 'staged', 'restarting'].includes(snapshot?.updates?.windows?.restart);
  if (!session || busy || reading || autoReading || document.hidden || restarting || windowsRestartUntil) return;
  // Initial Wi-Fi and the identity summary preempt pane reads. Existing bounded
  // Wi-Fi polling runs only when there is no new pane read to serve.
  if (readWifiIfDue()) return;
  const key = [...(lanSession() ? [] : ['version']), ...selectedReadbacks()].find((name) => !readbacks.has(name));
  if (!key) { if (periodic) readWifiIfDue(true); return; }

  const result = {pending: true};
  readbacks.set(key, result);
  const current = () => deviceSession() === session && readbacks.get(key) === result;
  startAutomaticRead(async () => {
    try {
      const accept = await getReadback(key, session);
      await reading;
      if (!current()) return;
      if (key !== 'version' && !selectedReadbacks().includes(key)) {
        readbacks.delete(key);
        return;
      }
      accept();
    } catch (error) {
      await reading;
      if (current()) result.error = messageFor(error);
    } finally {
      result.pending = false;
      if (deviceSession() !== session && readbacks.get(key) === result) readbacks.delete(key);
    }
  });
}

// Only these fixed read operations run without an explicit user action.
// Return a deferred presenter so a changed USB session/selection cannot hydrate an editor.
async function getReadback(key, session) {
  const port = devicePort();
  const [kind, id] = key.split(':');
  const target = Number(id);
  switch (kind) {
    case 'version': {
      const data = await request('/api/firmware/version');
      requireReadback(typeof data?.version === 'string' && /^[0-9]{1,10}$/.test(data.version) &&
        (data.release === null || tuple([data.release], 1, 1, 0xffffffff)));
      return () => { firmwareIdentity = data; };
    }
    case 'compatibility': {
      const data = await request('/api/firmware/compatibility');
      requireReadback(data?.supported === false ? nonempty(data.reason) : data?.supported === true && data.port === port &&
        typeof data.manual === 'boolean' && typeof data.ota_ready === 'boolean' && ['uart', 'native_usb'].includes(data.variant) &&
        typeof data.slot === 'string' && nonempty(data.version) && tuple([data.release], 1, 1, 0xffffffff));
      return () => { firmwareCompatibility = data; };
    }
    case 'receivers': {
      const data = await request('/api/receivers/read', {});
      validateReceivers(data);
      return () => { receiverReadback = data; };
    }
    case 'layout': {
      const data = await request('/api/layout');
      return () => {
        espLayout = readLayoutResponse(data);
        if (!espLayout) return;
        layoutNote = 'Макет зчитано з ESP. Локальну чернетку збережено.';
        if (!Object.keys(layoutEdits(espLayout.layout, draft)).length) layoutReadyRevision = espLayout.revision;
        if (!priorCase && !priorImport && !drag && same(draft, defaultCase()) &&
            !document.activeElement?.closest('#lighting-control input, #lighting-control select, #case-dimensions')) useEspLayout();
      };
    }
    case 'group': {
      const data = await requestLighting('group_get', {slot: target});
      validateGroupReadback(data, target);
      return () => confirmGroupReadback(data);
    }
    case 'channel': {
      const data = await requestLighting('channel_get', {channel: target});
      validateChannelReadback(data, target);
      return () => channelDevices.set(target, data);
    }
    case 'network': {
      const data = await requestLighting('network', {});
      requireReadback(typeof data.enabled === 'boolean' && typeof data.connected === 'boolean' &&
        (data.connected ? data.enabled && nonempty(data.ip) : data.ip === null));
      return () => { networkStatus = data; };
    }
    case 'mqtt': {
      const data = await request('/api/mqtt/read', {});
      return () => { acceptMqtt(data); networkSettings.mqtt = {port, data}; };
    }
    case 'gpio': {
      const data = lanSession() ? (await request('/api/lan/gpio', {session, action: 'read', value: {}})).result :
        await request('/api/gpio');
      return () => acceptGpio(data, port);
    }
    case 'diagnostics': {
      const data = await request('/api/lighting/diagnostics');
      requireReadback(data?.session === session && data.status_led && data.pincfg && data.argb,
        'Некоректні дані діагностики для поточного USB-зв’язку.');
      return () => { lightingDiagnostics = {data, time: new Date().toLocaleTimeString('uk-UA')}; };
    }
    default: throw new Error('Невідомий параметр ESP32.');
  }
}

let {draft, previous: priorCase, beforeImport: priorImport} = restoreCase();

const profileSelect = byId('argb-profile-select');
const profileDialog = byId('argb-profile-dialog');
const profileEntries = () => Array.isArray(snapshot?.argb_profiles) ? snapshot.argb_profiles : [];
const visibleProfileChannels = () => usbSession() ? channelIds.filter((ch) =>
  channelAvailable(ch) && (draft.argb_mask & (1 << (ch - 1)))) : [];
const profileOnlineAction = (action) => ['create', 'update', 'apply'].includes(action);
const profileTargets = (action, entry) => action === 'apply' && !entry.builtin ? entry.channels : visibleProfileChannels();
const profileScopeLabel = (channels) => `ARGB ${channels.map(padId).join(', ')}`;
let profileLast = null;
let profileFeedback = null;
let profileContext = null;
let profileDialogError = '';
let profileMenuKey = '';
let profileListKey = '';

function profileScopeAvailable(channels) {
  const visible = visibleProfileChannels();
  return channels.length > 0 && channels.every((ch) => visible.includes(ch));
}

function profileContextCurrent(ctx) {
  if (!Array.isArray(snapshot?.argb_profiles)) return false;
  if (ctx.entry && !profileEntries().some(({id, revision}) => id === ctx.entry.id && revision === ctx.entry.revision)) return false;
  if (!profileOnlineAction(ctx.action)) return true;
  return usbSession() === ctx.session && draft.argb_mask === ctx.mask && profileScopeAvailable(ctx.channels) &&
    same(profileTargets(ctx.action, ctx.entry), ctx.channels);
}

function renderProfileBank() {
  const ready = Array.isArray(snapshot?.argb_profiles);
  const entries = profileEntries();
  if (profileLast && (profileLast.session !== usbSession() || !entries.some(({id}) => id === profileLast.id))) profileLast = null;
  const current = entries.find(({id}) => id === profileLast?.id);
  const visible = visibleProfileChannels();
  const bankError = snapshot?.argb_profiles_error;
  const canCapture = !bankError && visible.length > 0;
  const menuKey = JSON.stringify([entries, visible, bankError, current?.id]);
  if (menuKey !== profileMenuKey) {
    const group = (label, options) => {
      const node = document.createElement('optgroup');
      node.label = label;
      node.append(...options);
      return node;
    };
    const option = (label, value, unavailable = false) => {
      const node = new Option(label, value);
      node.disabled = unavailable;
      return node;
    };
    const sceneOptions = (builtin) => entries.filter((entry) => entry.builtin === builtin).map((entry) =>
      option(entry.name, `profile:${entry.id}`, !profileScopeAvailable(profileTargets('apply', entry))));
    const customOptions = sceneOptions(false);
    profileSelect.replaceChildren(option('Власні налаштування', '', true),
      group('Вбудовані сцени', sceneOptions(true)),
      ...(customOptions.length ? [group('Збережені профілі', customOptions)] : []),
      group('Керування профілями', [option('＋ Зберегти як…', 'action:create', !canCapture),
        option('Оновити поточний', 'action:update', !canCapture || !current || current.builtin),
        option('Керувати профілями…', 'action:manage')]));
    profileSelect.value = current ? `profile:${current.id}` : '';
    profileMenuKey = menuKey;
  }
  profileSelect.disabled = busy || !ready;
  setText('argb-profile-note', current ? 'Останній вибір у цій вкладці, не поточний стан ESP32.' :
    'Для видимих доступних каналів ARGB.');
  const feedback = bankError || (profileFeedback && (!profileFeedback.session || profileFeedback.session === usbSession()) ? profileFeedback.text : '');
  setText('argb-profile-status', feedback);
  byId('argb-profile-status').hidden = !feedback;
  if (!profileDialog.open || !profileContext) return;

  const {action, entry, channels} = profileContext;
  const managing = action === 'manage';
  const naming = action === 'create' || action === 'rename';
  const title = {manage: 'Профілі · Підсвітка', create: 'Новий профіль · Підсвітка', update: 'Оновити профіль',
    apply: 'Застосувати профіль', rename: 'Перейменувати профіль', delete: 'Видалити профіль', import: 'Попередній перегляд імпорту Main'};
  const note = {
    manage: bankError || 'Профілі зберігаються на цьому ПК. Застосування потребує підтвердження.',
    create: 'Зчитати застосовані режими та яскравість. Виходи не зміняться.',
    update: `Замінити знімок «${entry?.name}» новим зчитуванням. Виходи не зміняться.`,
    apply: `Застосувати «${entry?.name}» (${snapshot?.port ?? 'USB'})? Зміняться лише ефекти, яскравість і параметри активних груп указаних каналів. Зміна яскравості може зберегтися на контролері; прапорці автозапуску не зміняться.`,
    rename: 'Зміниться лише локальна назва профілю.',
    delete: `Видалити «${entry?.name}» з цього ПК? Налаштування виходів не зміняться.`,
    import: 'Зберегти ці профілі лише на цьому ПК? Контролер і налаштування охолодження не зміняться.',
  };
  setText('argb-profile-dialog-title', title[action]);
  setText('argb-profile-dialog-note', `${channels.length ? profileScopeLabel(channels) + ' · ' : ''}${note[action]}`);
  const actionable = managing || profileContextCurrent(profileContext);
  const error = profileDialogError || (!actionable ? 'Профіль, USB-з’єднання або список каналів змінилися. Відкрийте дію знову.' : '');
  setText('argb-profile-error', error);
  byId('argb-profile-error').hidden = !error;
  const list = byId('argb-profile-list');
  list.hidden = !managing;
  byId('argb-profile-name-field').hidden = !naming;
  byId('argb-profile-name').required = naming;
  byId('argb-profile-name').disabled = !naming || busy || !actionable;
  const submit = byId('argb-profile-confirm');
  submit.hidden = managing;
  submit.disabled = busy || !actionable;
  setText('argb-profile-confirm', {apply: 'Застосувати', update: 'Оновити', delete: 'Видалити', import: 'Імпортувати'}[action] || 'Зберегти');
  byId('argb-profile-new').hidden = !managing;
  byId('argb-profile-new').disabled = busy || !canCapture;
  byId('argb-profile-import').hidden = !managing;
  byId('argb-profile-import').disabled = busy || Boolean(bankError);
  byId('argb-profile-cancel').disabled = busy;
  setText('argb-profile-cancel', managing ? 'Закрити' : 'Скасувати');
  const listKey = JSON.stringify([menuKey, busy]);
  if (!managing || listKey === profileListKey) return;
  profileListKey = listKey;
  list.replaceChildren(...entries.map((entry) => {
    const row = document.createElement('li');
    const text = document.createElement('span');
    const name = document.createElement('b');
    const detail = document.createElement('small');
    name.textContent = entry.name;
    detail.textContent = entry.builtin ? 'Вбудований' : `Власний · ${profileScopeLabel(entry.channels)}`;
    text.append(name, detail);
    const actions = document.createElement('div');
    actions.className = 'profile-actions';
    const button = (label, verb, disabled = false) => {
      const node = groupButton(label, () => openProfileDialog(verb, entry, true), `${label}: ${entry.name}`);
      node.disabled = busy || disabled;
      actions.append(node);
    };
    button('Застосувати', 'apply', !profileScopeAvailable(profileTargets('apply', entry)));
    if (!entry.builtin) {
      button('Оновити', 'update', !canCapture);
      button('Назва', 'rename');
      button('Видалити', 'delete');
      const download = groupButton('Експорт Main', () => exchangeProfile('export', {id: entry.id, revision: entry.revision}),
        `Експорт Main: ${entry.name}`);
      download.disabled = busy;
      actions.append(download);
    }
    row.append(text, actions);
    return row;
  }));
}

function paintProfilePreview(entries, notes) {
  const preview = byId('argb-profile-preview');
  const line = (tag, text) => {
    const node = document.createElement(tag);
    node.textContent = text;
    return node;
  };
  preview.replaceChildren(...entries.flatMap((entry) => {
    const list = document.createElement('ul');
    for (const zone of entry.zones) {
      const label = zone.pattern ? nativeModes[zone.pattern - 1] : effectLabels[zone.effect];
      list.append(line('li', `ARGB ${padId(zone.channel)} · ${label}${zone.color ? ' ' + zone.color : ''} · ${zone.brightness}/255`));
    }
    for (const group of entry.groups) {
      const active = group.channels.filter((ch) => group.active & (1 << (ch - 1)));
      list.append(line('li', `Група ${padId(group.slot)} · ${nativeModes[group.pattern - 1]} · ${groupLayoutLabels[group.layout]} · ` +
        `порядок ${group.channels.map(padId).join(' → ')} · активні ${active.map(padId).join(', ')}`));
    }
    return [line('h3', `${entry.name} · ${profileScopeLabel(entry.channels)}`), list];
  }), ...notes.map((note) => line('p', note)));
  preview.hidden = !entries.length;
}

function openProfileDialog(action, entry = null, back = false, incoming = null) {
  const channels = profileOnlineAction(action) ? profileTargets(action, entry) : [];
  if (busy || (profileOnlineAction(action) && !profileScopeAvailable(channels))) return;
  profileContext = {action, entry, channels, back, incoming, session: usbSession(), mask: draft.argb_mask};
  profileDialogError = '';
  paintProfilePreview(incoming?.entries ?? (action === 'apply' && !entry.builtin ? [entry] : []), incoming?.notes ?? []);
  const input = byId('argb-profile-name');
  input.value = action === 'rename' ? entry.name : '';
  if (!profileDialog.open) profileDialog.showModal();
  renderProfileBank();
  if (action === 'rename' || action === 'create') input.focus();
  else byId('argb-profile-cancel').focus();
}

function cancelProfileDialog() {
  if (busy) return;
  if (profileContext?.back) openProfileDialog('manage');
  else {
    profileContext = null;
    profileDialog.close();
    profileSelect.focus();
  }
}

async function submitProfile(event) {
  event.preventDefault();
  const ctx = profileContext;
  if (busy || !ctx || ctx.action === 'manage' || !profileContextCurrent(ctx)) return;
  const {action, entry, session, channels, mask, back, incoming} = ctx;
  const online = profileOnlineAction(action);
  const value = entry ? {id: entry.id, revision: entry.revision} : {};
  if (online) Object.assign(value, {channels, mask});
  if (['apply', 'delete', 'update', 'import'].includes(action)) value.confirm = true;
  if (action === 'import') value.document = incoming.document;
  if (['create', 'rename'].includes(action)) value.name = byId('argb-profile-name').value;
  profileDialogError = '';
  profileFeedback = null;
  busy = true;
  let succeeded = false;
  render();
  try {
    await drainReads();
    requireReadback(profileContextCurrent(ctx), 'Профіль або ціль дії змінилися.');
    if (action === 'apply') {
      profileLast = null;
      for (const channel of channels) invalidateChannelReadback(channel);
      for (const key of readbacks.keys()) if (key.startsWith('group:')) readbacks.delete(key);
      confirmedGroup = null;
      caseGroupNote = '';
    }
    const result = await (async () => {
      try { return await request('/api/argb/profiles', {action, value}); }
      finally { await readState(); }
    })();
    if (online) requireReadback(session === usbSession(), 'Зв’язок змінився; стан дії невідомий.');
    if (action === 'apply') {
      requireReadback(same(result?.verified, channels), 'ESP32 не підтвердив указані канали.');
      profileLast = {id: entry.id, session};
    } else if (action === 'import') {
      requireReadback(!snapshot?.argb_profiles_error && same(profileEntries(), result?.profiles),
        'Не вдалося підтвердити імпорт із локального сховища профілів.');
    } else {
      requireReadback(result && Array.isArray(snapshot?.argb_profiles) && !snapshot.argb_profiles_error && (action === 'delete' ?
        !profileEntries().some(({id}) => id === entry.id) : result.profile &&
        profileEntries().some(({id, revision}) => id === result.profile.id && revision === result.profile.revision)),
      'Локальне сховище не підтвердило зміну профілю.');
      if (online) profileLast = {id: result.profile.id, session};
    }
    profileFeedback = {session: online ? session : null, text: {
      create: 'Профіль збережено з актуального стану ESP32.', update: 'Профіль оновлено з актуального стану ESP32.',
      apply: `Застосування підтверджено зчитуванням ESP32 · ${profileScopeLabel(channels)}.`,
      rename: 'Локальну назву профілю оновлено.', delete: 'Локальний профіль видалено.',
      import: 'Профілі імпортовано локально. Налаштування ESP32 не змінено.',
    }[action]};
    succeeded = true;
  } catch (error) {
    profileDialogError = action === 'apply' ? `${messageFor(error)} Перевірте зчитаний стан перед новою спробою.` : messageFor(error);
  } finally {
    busy = false;
    if (succeeded && back && ['rename', 'delete', 'import'].includes(action)) openProfileDialog('manage');
    else if (succeeded) {
      profileContext = null;
      profileDialog.close();
    }
    render();
    if (succeeded && !profileDialog.open) profileSelect.focus();
    readAutomatically();
  }
}

profileSelect.addEventListener('change', () => {
  const choice = profileSelect.value;
  profileSelect.value = profileLast ? `profile:${profileLast.id}` : '';
  if (choice === 'action:manage') openProfileDialog('manage');
  else if (choice === 'action:create') openProfileDialog('create');
  else if (choice === 'action:update') {
    const entry = profileEntries().find(({id}) => id === profileLast?.id);
    if (entry && !entry.builtin) openProfileDialog('update', entry);
  } else if (choice.startsWith('profile:')) {
    const entry = profileEntries().find(({id}) => `profile:${id}` === choice);
    if (entry) openProfileDialog('apply', entry);
  }
});
byId('argb-profile-new').addEventListener('click', () => openProfileDialog('create', null, true));
const profileFile = byId('argb-profile-file');
byId('argb-profile-import').addEventListener('click', () => profileFile.click());
profileFile.addEventListener('change', () => {
  const file = profileFile.files[0];
  profileFile.value = '';
  if (file) exchangeProfile('import_preview', {}, file);
});

async function exchangeProfile(action, value, file) {
  if (busy || profileContext?.action !== 'manage') return;
  profileDialogError = '';
  busy = true;
  let incoming = null;
  render();
  try {
    if (action === 'import_preview') {
      requireReadback(file.size <= 64 * 1024, 'Файл профілів завеликий (ліміт 64 КіБ).');
      // Preserve the original JSON for the server's duplicate-key check.
      const document = await file.text();
      const result = await request('/api/argb/profiles', {action, value: {document}});
      requireReadback(Array.isArray(result?.preview) && result.preview.length && Array.isArray(result.notes),
        'Не вдалося отримати попередній перегляд профілів.');
      incoming = {document, entries: result.preview, notes: result.notes};
    } else {
      const result = await request('/api/argb/profiles', {action, value});
      requireReadback(result?.document, 'Експорт не містить профілю.');
      const url = URL.createObjectURL(new Blob([JSON.stringify(result.document, null, 2) + '\n'], {type: 'application/json'}));
      const link = document.createElement('a');
      link.href = url;
      link.download = 'FanARGB-Main-ARGB-profile.json';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }
  } catch (error) {
    profileDialogError = messageFor(error);
  } finally {
    busy = false;
    if (incoming) openProfileDialog('import', null, true, incoming);
    render();
  }
}

byId('argb-profile-cancel').addEventListener('click', cancelProfileDialog);
byId('argb-profile-form').addEventListener('submit', submitProfile);
profileDialog.addEventListener('cancel', (event) => { event.preventDefault(); cancelProfileDialog(); });

const themeToggle = byId('theme-toggle');
const setLightTheme = (light) => {
  document.documentElement.classList.toggle('light-theme', light);
  themeToggle.setAttribute('aria-pressed', light);
};
try { setLightTheme(localStorage.getItem('fanargb-light-theme') === 'light'); } catch { /* local storage disabled */ }
themeToggle.addEventListener('click', () => {
  const light = themeToggle.getAttribute('aria-pressed') !== 'true';
  setLightTheme(light);
  try { localStorage.setItem('fanargb-light-theme', light ? 'light' : 'dark'); } catch { /* session only */ }
});
bindCaseEditor();
bindCaseGroups();
bindCaseEffects();
bindChannelSetup(bindNavigation('pane', autoSelectionChanged));
bindSettings();
renderCase();
document.addEventListener('visibilitychange', readAutomatically);
refresh();
setInterval(refresh, 2500);

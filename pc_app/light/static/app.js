'use strict';

const byId = (id) => document.getElementById(id);
const unknown = 'Невідомо';
const number = new Intl.NumberFormat('uk-UA', {maximumFractionDigits: 3});
const isByte = (value) => Number.isInteger(value) && value >= 0 && value <= 255;
const brightnessPercent = (value) => Math.round(value * 100 / 255);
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
let gpioFeedbackTone = 'muted';
let pcSenseDraft = null;
let pcSenseFeedback = '';
let pcStateReadAt = 0;
const gpioRows = [];
const gpioPinDrafts = new Map();
const gpioCountDrafts = new Map();
let lightingDiagnostics = null;
let lastDeviceSession = null;
let rgbPermissionsDirty = false;
let rgbPermissionsNote = '';
const usbSession = (state = snapshot) => state?.connected && !state.firmware?.active ? state.session ?? null : null;
const lanSession = (state = snapshot) => state?.lan?.advanced && !state.firmware?.active ? state.lan.session ?? null : null;
const deviceSession = (state = snapshot) => usbSession(state) ?? lanSession(state);
const managedSession = (state = snapshot) => usbSession(state) ?? (state?.lan?.authenticated ? lanSession(state) : null);
const devicePort = () => lanSession() ? snapshot.lan.identity.ip : snapshot?.port;
const liveChannels = () => lanSession() ? snapshot.lan.channels : snapshot?.channels ?? [];
const hostRequest = (path) => path === '/api/pc-sensors' || path.startsWith('/api/pc-sensors/') || path.startsWith('/api/lan/') ||
  ['/api/state', '/api/connect', '/api/disconnect', '/api/auto-connect', '/api/reconnect', '/api/releases/windows',
    '/api/windows-host', '/api/sensor-history', '/api/rgb/settings'].includes(path);

function setText(id, text) {
  const node = byId(id);
  if (node.textContent !== text) node.textContent = text;
}

function setUiStatus(id, label, tone = 'muted', detail = '') {
  const node = byId(id);
  if (!node) return;
  if (node.textContent !== label) node.textContent = label;
  node.classList.add('ui-status');
  node.dataset.tone = tone;
  node.hidden = !label;
  if (detail) node.title = detail;
  else node.removeAttribute('title');
}

function showBrightnessPercent(id) {
  const input = byId(id), text = `${input.value}%`;
  setText(`${id}-percent`, text);
  input.setAttribute('aria-valuetext', text);
}

function setBrightness(id, value) {
  const input = byId(id);
  input.dataset.brightnessByte = String(value);
  input.value = brightnessPercent(value);
  showBrightnessPercent(id);
}

function readBrightness(id) {
  const input = byId(id), original = Number(input.dataset.brightnessByte);
  // Keep exact ESP/preset bytes when the displayed percentage has not changed.
  return isByte(original) && input.valueAsNumber === brightnessPercent(original) ?
    original : Math.round(input.valueAsNumber * 255 / 100);
}

function showError(message) {
  setText('error', message);
  byId('error').hidden = !message;
}

function hasPort(port) {
  return snapshot?.connected === false && !snapshot.firmware?.active && !snapshot.lan?.reserved && !snapshot.auto_connect?.opening &&
    snapshot.ports.some((entry) => entry.device === port);
}

function configuredLanConnection(value) {
  const target = normalizeLanTarget(rememberedLanTarget ?? snapshot?.lan?.remembered_identity);
  return target && value === `lan:${target.ip}` ? target : null;
}

function updateConnectButton() {
  const value = byId('port').value;
  byId('connect').disabled = busy || !(hasPort(value) || canConnectLan() && configuredLanConnection(value));
}

function retryTransport(data) {
  if (!data?.auto_connect?.armed || data.connected || data.lan?.session || data.firmware?.active) return null;
  if (data.lan?.reserved) return Number.isInteger(data.lan.retry_in) ? 'lan' : null;
  return data.auto_connect.can_retry ? 'usb' : null;
}

function reconnectNote(data) {
  if (!data?.auto_connect?.armed || data.connected || data.lan?.session || data.firmware?.active) return '';
  const lan = data.lan?.reserved;
  const seconds = lan ? data.lan.retry_in : data.auto_connect.retry_in;
  const transport = lan ? 'LAN' : 'USB';
  if (Number.isInteger(seconds) && seconds > 0) return `${transport} · наступна спроба через ${seconds} с`;
  if (lan ? data.lan.connecting : data.auto_connect.opening) return `Перевіряємо ${transport}…`;
  return '';
}

function renderPorts() {
  const ports = snapshot?.ports ?? [];
  const lanTarget = normalizeLanTarget(rememberedLanTarget ?? snapshot?.lan?.remembered_identity);
  const connections = ports.map(({device, label}) => ({value: device,
    label: nonempty(label) && label !== device ? `${device} · ${label}` : device}));
  if (lanTarget) connections.push({value: `lan:${lanTarget.ip}`, label: `${lanTarget.ip} · LAN`});
  const select = byId('port');
  const portKey = JSON.stringify(connections);
  if (portKey !== renderedPorts) {
    const previous = select.value;
    select.replaceChildren(new Option(connections.length ? 'Оберіть підключення' : 'Підключень не знайдено', ''),
      ...connections.map(({value, label}) => new Option(label, value)));
    if (connections.some(({value}) => value === previous)) select.value = previous;
    renderedPorts = portKey;
  }
  byId('connect-form').hidden = snapshot?.connected !== false || snapshot.firmware?.active === true || snapshot.lan?.reserved === true;
  select.disabled = busy || !connections.length || snapshot?.auto_connect?.opening === true;
  updateConnectButton();
  const auto = snapshot?.auto_connect;
  const connected = snapshot?.connected === true || snapshot?.lan?.reserved === true;
  byId('disconnect').hidden = !connected && auto?.armed !== true;
  byId('disconnect').disabled = busy || snapshot?.firmware?.active === true;
  setText('disconnect', connected ? 'Відключити' : 'Зупинити автопідключення');
  byId('auto-connect-setting').hidden = typeof auto?.enabled !== 'boolean';
  if (!busy) byId('auto-connect').checked = auto?.enabled === true;
  byId('auto-connect').disabled = busy || snapshot?.firmware?.active === true;
  const chooseController = auto?.ambiguous || snapshot?.lan?.auto_connect?.ambiguous;
  byId('retry-connection').hidden = !retryTransport(snapshot);
  byId('retry-connection').disabled = busy;
  const retry = reconnectNote(snapshot);
  setUiStatus('auto-connect-note', !auto?.enabled ? '' : retry || (chooseController ? 'Оберіть контролер' :
    auto.armed ? '' : 'Призупинено'), chooseController && !retry ? 'warning' : 'muted');
}

function controllerAddressKnown() {
  return !!managedSession() && nonempty(devicePort());
}

function channelAvailable(channel) {
  return (controllerAddressKnown() || !!lanSession()) &&
    liveChannels().some((entry) => entry.channel === channel && entry.available === true &&
      (!lanSession() || entry.effect !== 'external' || snapshot.lan.stream_channels?.includes(channel)));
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
  const note = snapshot?.firmware?.active ? 'Оновлення прошивки…' :
    disconnected ? (snapshot.error || 'Підключіть контролер') :
    unconfigured ? (pins.pending ? 'Потрібен перезапуск' : 'Налаштуйте виходи GPIO') :
    noLeds ? 'Вкажіть кількість LED' :
    lanSession() && channels.some((row) => row.effect === 'external') ? 'Зовнішнє керування' : 'Канали недоступні';
  setUiStatus('channel-note', note, snapshot?.error ? 'error' : 'muted');
}


function renderSensors() {
  const sensors = snapshot?.sensors ?? [];
  const error = nonempty(snapshot?.sensor_error) ? snapshot.sensor_error : '';
  renderPcSensorSettings(sensors.length, error);
  setUiStatus('sensor-error', error, 'error');
  byId('sensor-empty').hidden = sensors.length > 0;
  setUiStatus('sensor-note', sensors.length ? '' : snapshot?.pc_sensors?.supported === false ?
    'Потрібен Windows' : snapshot?.pc_sensors?.last_poll_ms === null ? 'Очікуємо показники…' : 'Немає показників');
  const key = JSON.stringify(sensors);
  if (key === renderedSensors) return;
  renderedSensors = key;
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
const pcSensorClock = new Intl.DateTimeFormat('uk-UA', {timeStyle: 'medium'});


function renderPcSensorSettings(count, error) {
  const status = snapshot?.pc_sensors;
  pcSensorInterval.disabled = pcSensorAction || !status?.supported;
  pcSensorRetry.disabled = pcSensorAction || !status?.running;
  if (!pcSensorAction) pcSensorInterval.value = status?.supported ? String(status.interval_ms) : '';
  const state = !status ? 'Стан невідомий' : !status.supported ? 'Лише Windows' :
    status.stale || !status.running ? 'Опитування недоступне' : status.last_poll_ms === null ? 'Очікуємо показники…' :
    count ? `${number.format(count)} датчиків` : 'Немає показників';
  const healthy = status?.supported && status.running && !status.stale && count > 0;
  setUiStatus('pc-sensor-state', error || state, error ? 'error' : healthy ? 'success' :
    status?.supported && (!status.running || status.stale) ? 'warning' : 'muted');
  const observed = Number.isFinite(status?.last_poll_ms);
  byId('pc-sensor-last-poll').hidden = !observed;
  if (observed) {
    const date = new Date(status.last_poll_ms);
    if (pcSensorTime.dateTime !== date.toISOString()) {
      pcSensorTime.dateTime = date.toISOString();
      pcSensorTime.textContent = pcSensorClock.format(date);
      pcSensorTime.title = date.toLocaleString('uk-UA');
    }
  }
  const helper = status?.helper_connected;
  setUiStatus('pc-sensor-helper', !status?.supported ? '' : helper === true ? 'На зв’язку' :
    helper === false ? 'Немає зв’язку' : 'Стан зв’язку невідомий', helper === true ? 'success' : helper === false ? 'warning' : 'muted');
}

async function savePcSensorAction(action, payload) {
  if (pcSensorAction) return;
  pcSensorAction = true;
  renderSensors();
  setUiStatus('pc-sensor-feedback', '');
  try {
    await request(`/api/pc-sensors/${action}`, payload);
    await reading;
    const result = await request('/api/pc-sensors');
    if (snapshot && result?.pc_sensors) Object.assign(snapshot, result);
    if (action === 'interval' && result?.pc_sensors?.interval_ms !== payload.interval_ms) {
      throw new Error('Збережений інтервал не підтверджено.');
    }
    setUiStatus('pc-sensor-feedback', action === 'interval' ? 'Інтервал збережено' : 'Опитування заплановано', action === 'interval' ? 'success' : 'muted');
  } catch (error) {
    setUiStatus('pc-sensor-feedback', messageFor(error), 'error');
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
  setText('status', snapshot?.firmware?.active ? 'Оновлення прошивки' :
    lan?.session ? 'Підключено через LAN' :
    {connected: 'Підключено', disconnected: 'Не підключено', unknown: 'Стан невідомий'}[state]);
  setText('connection-note', lan?.session ? `${lan.identity.ip} · LAN` :
    state === 'connected' ? `${nonempty(snapshot.port) ? snapshot.port : unknown} · USB` : '');
  byId('connection-note').hidden = state !== 'connected';
  byId('connection-note').title = lan?.session ? lan.identity.device_id || '' : '';
  byId('operation').hidden = !busy;
  setText('operation', busy ? 'Очікуємо відповідь контролера…' : '');
  showError([...new Set([actionError, readError].filter(Boolean))].join(' '));
  renderLan();
  renderPorts();
  renderChannelAvailability();
  renderSensors();
  renderCaseReadback();
  renderChannelSetupReadback();
  refreshPreviewReadback();
  renderProfileBank();
  renderSettings();
  window.dispatchEvent(new CustomEvent('light-state', {detail: snapshot}));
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
  const session = managedSession();
  if (!hostRequest(path) && session) headers[usbSession() ? 'X-Light-USB-Session' : 'X-Light-LAN-Session'] = session;
  const response = await fetch(path, {
    method: body === undefined ? 'GET' : 'POST',
    mode: 'same-origin',
    cache: 'no-store',
    signal: AbortSignal.timeout(path === '/api/connect' ? 30000 : body === undefined ? 8000 : 15000),
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) {
    const error = new Error(nonempty(data?.error) ? data.error : `Помилка локального сервера (HTTP ${response.status}).`);
    error.status = response.status;
    if (data?.profile_apply && typeof data.profile_apply === 'object') error.profile_apply = data.profile_apply;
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
      outputFrame = null;
      readbacks.clear();
      espLayout = layoutReadyRevision = calibration = confirmedGroup = networkStatus = null;
      caseNote = effectNote = caseGroupNote = layoutNote = channelSaveStatus = '';
      channelDevices.clear();
      channelDrafts.clear();
      sceneReadbacks.clear();
      inputReadback = null;
      byId('case-scene-boot').checked = false;
      showSensorChoices();
      networkSettings.mqtt = null;
      mqttBrokerDirty = false;
      byId('mqtt-broker-form').reset();
      byId('mqtt-auth-form').reset();
      setText('mqtt-feedback', '');
      if (gpioReadback || session) gpioFeedback = '';
      gpioReadback = firmwareIdentity = firmwareCompatibility = lightingDiagnostics = receiverReadback = null;
      firmwareHealthReads = firmwareHealthReadAt = 0;
      pcSenseDraft = null;
      pcSenseFeedback = '';
      pcStateReadAt = 0;
      gpioPinDrafts.clear();
      gpioCountDrafts.clear();
      byId('gpio-form').reset();
      byId('gpio-reboot-form').reset();
      byId('firmware-confirm').checked = false;
    }
    snapshot = next;
    invalidateStaleChannelReadbacks();
    readError = nonempty(snapshot.error) ? snapshot.error : '';
    setWifiSession(managedSession());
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
  const session = managedSession();
  busy = true;
  actionError = '';
  if (path === '/api/disconnect') setWifiSession(null);
  render();
  try {
    await drainReads();
    if (!stillAvailable() || (!hostRequest(path) && managedSession() !== session)) {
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
  const target = configuredLanConnection(port);
  if (target) {
    runAction('/api/lan/connect', target, () => canConnectLan() && !!configuredLanConnection(port),
      () => rememberLanTarget(target, 'connected'));
  } else runAction('/api/connect', {port}, () => hasPort(port));
});
byId('disconnect').addEventListener('click', () => {
  if (snapshot?.lan?.reserved) {
    runAction('/api/lan/disconnect', {}, () => !snapshot?.firmware?.active && snapshot?.lan?.reserved === true);
  } else runAction('/api/disconnect', {}, () => !snapshot?.firmware?.active &&
    (snapshot?.connected === true || snapshot?.auto_connect?.armed === true));
});
byId('retry-connection').addEventListener('click', () => {
  const transport = retryTransport(snapshot);
  if (transport) runAction('/api/reconnect', {transport}, () => retryTransport(snapshot) === transport);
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
const canConnectLan = () => Boolean(snapshot?.lan && !snapshot.connected && !snapshot.firmware?.active && !snapshot.auto_connect?.opening && !snapshot.lan.reserved);
const currentLanChannel = () => snapshot?.lan?.session && snapshot.lan.channels.find(
  (row) => row.available && row.channel === Number(lanChannel.value));

const lanTargetStorageKey = 'light.lan.target.v1';
const validLanIp = (value) => typeof value === 'string' && /^(?:\d{1,3}\.){3}\d{1,3}$/.test(value) &&
  value.split('.').every((part) => Number(part) <= 255);
const normalizeLanTarget = (value) => validLanIp(value?.ip) ? {ip: value.ip,
  device_id: nonempty(value.device_id) ? value.device_id : null, target: nonempty(value.target) ? value.target : null} : null;
let rememberedLanTarget = null;
try {
  const stored = JSON.parse(localStorage.getItem(lanTargetStorageKey));
  const target = normalizeLanTarget(stored);
  if (target) rememberedLanTarget = {...target, source: ['manual', 'connected', 'receiver'].includes(stored.source) ? stored.source : 'manual'};
} catch { /* This page still works without storage. */ }
let lanTargetEdited = false;
if (rememberedLanTarget) lanIp.value = rememberedLanTarget.ip;

function rememberLanTarget(value, source = 'manual') {
  const target = normalizeLanTarget(value);
  if (!target || source === 'receiver' && rememberedLanTarget && rememberedLanTarget.source !== 'receiver') return;
  const next = {...target, source};
  if (JSON.stringify(next) === JSON.stringify(rememberedLanTarget)) return;
  rememberedLanTarget = next;
  try { localStorage.setItem(lanTargetStorageKey, JSON.stringify(next)); } catch { /* Session-local fallback. */ }
  if (!lanTargetEdited && !lanCandidate.value) lanIp.value = target.ip;
}

// Refresh only receiver-derived LAN targets when Wi-Fi changes.
function forgetReceiverLanTarget() {
  if (rememberedLanTarget?.source !== 'receiver') return;
  const previousIp = rememberedLanTarget.ip;
  rememberedLanTarget = null;
  try { localStorage.removeItem(lanTargetStorageKey); } catch { /* Session-local fallback. */ }
  // Keep anything explicitly typed or selected by the user.
  if (!lanTargetEdited && !lanCandidate.value && lanIp.value === previousIp) lanIp.value = '';
}

function invalidateReceiverReadback() {
  receiverReadback = null;
  readbacks.delete('receivers');
  forgetReceiverLanTarget();
}

function currentLanTarget() {
  if (lanCandidate.value) {
    try { return normalizeLanTarget(JSON.parse(lanCandidate.value)); } catch { return null; }
  }
  return normalizeLanTarget({ip: lanIp.value.trim()});
}

function renderLan() {
  const lan = snapshot?.lan;
  byId('lan-settings').hidden = !lan;
  byId('settings-lan-state').hidden = Boolean(lan);
  setUiStatus('settings-lan-state', lan ? '' : 'LAN недоступний', 'muted');
  renderReceivers();
  if (lan?.session) rememberLanTarget(lan.identity, 'connected');
  else if (lan?.remembered_identity && (!rememberedLanTarget || rememberedLanTarget.source === 'connected'))
    rememberLanTarget(lan.remembered_identity, 'connected');
  byId('lan-panel').hidden = !lan?.reserved || !!lanSession();
  byId('usb-lighting').hidden = lan?.reserved === true && !lanSession();
  byId('lan-expanded-note').hidden = true;
  if (!lan) return;
  const candidateKey = JSON.stringify(lan.candidates);
  if (candidateKey !== lanCandidateKey) {
    const previous = lanCandidate.value;
    lanCandidate.replaceChildren(new Option('Ввести IPv4 вручну', ''), ...lan.candidates.map(({ip, device_id, target}) =>
      new Option(`${device_id} · ${ip}`, JSON.stringify({ip, device_id, target}))));
    if ([...lanCandidate.options].some((option) => option.value === previous)) lanCandidate.value = previous;
    lanCandidateKey = candidateKey;
  }
  byId('lan-connect-form').hidden = lan.reserved;
  byId('lan-search').disabled = busy || lan.searching;
  lanCandidate.disabled = busy || lan.searching;
  lanIp.disabled = busy || Boolean(lanCandidate.value);
  const selection = currentLanTarget();
  byId('lan-save').disabled = busy || !selection;
  byId('lan-connect').disabled = busy || !canConnectLan() || !selection;
  byId('lan-disconnect').hidden = !lan.reserved;
  byId('lan-disconnect').disabled = busy;
  const lanError = lan.error || lan.search_error;
  setUiStatus('lan-status', lanError || (lan.connecting ? 'Підключення…' :
    lan.session ? `Підключено · ${lan.identity.ip}` : lan.searching ? 'Пошук…' :
    snapshot.connected ? 'USB активний' : rememberedLanTarget ? 'Готово до підключення' :
    lan.candidates.length ? `Знайдено: ${lan.candidates.length}` : 'Не налаштовано'),
    lanError ? 'error' : lan.session ? 'success' : snapshot.connected ? 'warning' : 'muted',
    snapshot.connected && !lanError ? 'Відключіть USB, щоб підключитися через LAN.' : '');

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
  setText('lan-lighting-status', !lan.session ? 'LAN не підключено.' :
    channels.length ? '' : 'Немає активних каналів ARGB.');
  setText('lan-channel-state', row ? `${row.count} LED · ${effectLabels[row.effect] ?? unknown} · ${row.color ?? unknown}` : 'Оберіть канал.');
  if (!lanColorDirty) lanColor.value = validColor(row?.color) ? row.color : '#ffffff';
  lanChannel.disabled = busy;
  const canWrite = !busy && row && row.effect !== 'external';
  for (const id of ['lan-color', 'lan-apply-color', 'lan-rainbow', 'lan-off']) byId(id).disabled = !canWrite;
}

function renderReceivers() {
  const session = managedSession();
  byId('lan-usb-setup').hidden = !snapshot?.lan || !session;
  byId('lan-usb-required').hidden = Boolean(session);
  if (!session) return;
  const data = receiverReadback;
  if (data?.supported && validLanIp(data.lan.ip) && (data.lan.enabled || data.lan.stored)) {
    rememberLanTarget({ip: data.lan.ip}, 'receiver');
  } else if (data?.supported === false || data?.supported === true) {
    forgetReceiverLanTarget();
  }
  const error = readbacks.get('receivers')?.error;
  for (const [name, id] of [['lan', 'lan-receiver-readback'], ['rgb', 'rgb-receiver-readback']]) {
    const item = data?.[name];
    setUiStatus(id, error || (data?.supported === false ? 'Не підтримується' : item ?
      item.enabled ? 'Увімкнено' : 'Вимкнено' : 'Зчитування…'),
      error ? 'error' : item?.enabled ? 'success' : 'muted', item && !data.persistent ? 'До перезапуску ESP32' : '');
  }
  for (const [name, label] of [['lan', 'LAN'], ['rgb', 'прямий RGB']]) {
    const button = byId(`receiver-${name}`);
    const enabled = data?.[name]?.enabled || data?.[name]?.stored;
    button.disabled = busy || !data?.supported || (!enabled && !data.lan.ip);
    setText(button.id, `${enabled ? 'Вимкнути' : 'Увімкнути'} ${label}`);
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
  const session = managedSession();
  if (!session || busy || !receiverReadback?.supported) return;
  const enabled = !(receiverReadback[receiver].enabled || receiverReadback[receiver].stored);
  if (!window.confirm(enabled ? (receiverReadback.persistent ?
    'Дозволити приймач без автентифікації постійно, зокрема після перезапуску ESP32? Лише для довіреної локальної мережі.' :
    'Дозволити приймач без автентифікації до перезапуску ESP32? Для постійного дозволу потрібна нова прошивка. Лише для довіреної локальної мережі.') :
    'Вимкнути приймач ESP32 та завершити його активні з’єднання?')) return;
  receiverReadback = null;
  readbacks.delete('receivers');
  runAction('/api/receivers/set', {receiver, enabled, confirm: true}, () => managedSession() === session, (data) => {
    validateReceivers(data);
    requireReadback(data[receiver]?.enabled === enabled);
    receiverReadback = data;
    readbacks.set('receivers', {});
  });
});
for (const field of [lanCandidate, lanIp]) {
  field.addEventListener(field === lanIp ? 'input' : 'change', () => {
    lanTargetEdited = true;
    setUiStatus('lan-settings-feedback', '');
    renderLan();
  });
}
lanChannel.addEventListener('change', renderLan);
lanColor.addEventListener('input', () => { lanColorDirty = true; });
byId('lan-search').addEventListener('click', () => runAction('/api/lan/discover', {}, () => snapshot?.lan && !snapshot.lan.searching));
byId('lan-save').addEventListener('click', () => {
  const selection = currentLanTarget();
  if (busy || !selection) return;
  rememberLanTarget(selection, 'manual');
  setUiStatus('lan-settings-feedback', 'Збережено', 'success');
  renderLan();
});
byId('lan-connect-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const selection = currentLanTarget();
  if (!selection) return;
  runAction('/api/lan/connect', selection, canConnectLan, () => rememberLanTarget(selection, 'connected'));
});
byId('lan-disconnect').addEventListener('click', () =>
  runAction('/api/lan/disconnect', {}, () => snapshot?.lan?.reserved));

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
const sizes = [80, 92, 100, 120, 140];
const fanLedLayouts = ['ring', 'hub', 'ring-hub'];
const validFanLedCounts = (value) => value && !Array.isArray(value) &&
  [value.ring, value.hub].every((n) => Number.isInteger(n) && n >= 0 && n <= 170) &&
  value.ring + value.hub >= 1 && value.ring + value.hub <= 170;
const mounts = {
  front: ['Перед', 0, 1], rear: ['Зад', 0, -1], top: ['Верх', 2, 1], bottom: ['Низ', 2, -1],
  side: ['Бічна панель', 1, -1], tray: ['Панель за платою', 1, 1], cpu: ['Кулер CPU'], free: ['Вільне розміщення'],
};
const viewData = {
  vinga: ['Vinga Elegant', '', [[1, 0, 0], [0, 0, -1]]],
  side: ['Збоку', 'Бічна панель · X → · Z ↑', [[1, 0, 0], [0, 0, -1]]],
  left: ['Зліва', 'Бічна панель · X → · Z ↑', [[1, 0, 0], [0, 0, -1]]],
  right: ['Справа', 'Панель за платою · X ← · Z ↑', [[-1, 0, 0], [0, 0, -1]]],
  back: ['Ззаду', 'Задня панель · Z ↑', [[0, -1, 0], [0, 0, -1]]],
  bottom: ['Знизу', 'Нижня панель', [[1, 0, 0], [0, -1, 0]]],
  free: ['Вільний огляд', 'Перетягування — обертання · колесо — масштаб · Shift — зсув', [[.866, .866, 0], [.5, -.5, -1]]],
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
const caseGridSteps = [5, 10, 20, 50];
const caseComponentKeys = ['motherboard', 'gpu', 'psu', 'cpu', 'ram'];
let caseGridStep = 10;
const snapToCaseGrid = (value) => Math.round(value / caseGridStep) * caseGridStep;
const defaultEffectXY = [[400, 40], [275, 40], [514, 165], [514, 290], [514, 415], [150, 40], [41, 185], [278, 453]];
let caseChannel = 1;
let casePcId = null;
const fanLedInputDrafts = new Map();
// The 3D camera is independent of physical geometry and device effect coordinates.
let caseView = 'iso';
let casePart = 'argb';
let caseAppearance = 'atx';
let caseSnap = true;
try {
  caseSnap = localStorage.getItem('light.case.snap') !== 'off';
  const step = Number(localStorage.getItem('light.case.grid-step'));
  if (caseGridSteps.includes(step)) caseGridStep = step;
} catch { /* local storage disabled */ }
let drag = null;
let case3DDrag = null;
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
        (fan.led_layout === undefined || fanLedLayouts.includes(fan.led_layout)) &&
        (fan.led_counts === undefined || validFanLedCounts(fan.led_counts)) &&
        tuple(fan.xyz, 3, 0, 1000) && tuple(fan.rotation, 3, 0, 359)) ||
      !g.strips.every((strip) => strip === null || (tuple(strip.xyz, 3, 0, 1000) && tuple(strip.rotation, 3, 0, 359) &&
        tuple(strip.size, 3, 1, 1000) && strip.size[1] === 12 && strip.size[2] === 5)) ||
      (g.components !== undefined && (!g.components || Array.isArray(g.components) || typeof g.components !== 'object' ||
        !Object.entries(g.components).every(([key, offset]) => caseComponentKeys.includes(key) && Array.isArray(offset) &&
          offset.length === 3 && offset.every((n) => Number.isFinite(n) && Math.abs(n) <= 1000)))) ||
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
  case3DViewer?.cancelDrag();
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
  refitCaseComponents();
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
    'aria-label': `${fanOnly ? 'FAN' : 'ARGB'} ${padId(ch)} · ${label}${!strip && !xy ? ` · ${fan.airflow === 'in' ? 'Вдув' : 'Видув'}` : ''}`, 'aria-pressed': ch === caseChannel && part === casePart});
  g.append(svgNode('title', {}, `${zoneTitle(ch)} · ${label}${!strip && !xy ? ` · ${fan.airflow === 'in' ? 'Вдув' : 'Видув'}` : ''}`));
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
  const tag = xy ? padId(ch) : strip ? `${padId(ch)} LED` : fan.plane === 'cpu' ? `CPU ${padId(ch)}` : padId(ch);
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

// The camera is presentation state only; physical geometry remains in the layout draft.
let case3DViewer = null;

// PC hardware is visual layout state. Offsets follow the selected case dimensions
// and remain local, like airflow; they are not part of the ESP lighting protocol.
function caseComponents() {
  const definitions = window.LightCase3D?.componentDefinitions?.(draft.geometry.dimensions, caseAppearance) ?? [];
  return definitions.map((component) => {
    const offset = draft.geometry.components?.[component.key] ?? [0, 0, 0];
    return {...component, origin: [...component.position], position: component.position.map((n, i) => n + offset[i])};
  });
}

function fitCaseComponent(id, position) {
  const component = caseComponents().find((item) => item.id === id);
  if (!component) return null;
  const actual = draft.geometry.dimensions.map((dimension, i) => {
    const edge = component.half[i];
    return dimension < 2 * edge ? dimension / 2 :
      Math.min(dimension - edge, Math.max(edge, Math.round(position[i] * 2) / 2));
  });
  const offset = actual.map((n, i) => n - component.origin[i]);
  draft.geometry.components ??= {};
  if (offset.some((n) => n !== 0)) draft.geometry.components[component.key] = offset;
  else delete draft.geometry.components[component.key];
  if (!Object.keys(draft.geometry.components).length) delete draft.geometry.components;
  return actual;
}

function refitCaseComponents() {
  for (const component of caseComponents()) {
    if (draft.geometry.components?.[component.key]) fitCaseComponent(component.id, component.position);
  }
}

function caseObjectVisible(id) {
  return channelIds.includes(id) ? caseChannelShown(id) : caseComponents().some((component) => component.id === id);
}

function selectCase3DObject(id) {
  if (caseComponents().some((component) => component.id === id)) {
    casePcId = id;
    renderCase();
  } else if (channelIds.includes(id)) {
    const wasPc = casePcId !== null;
    casePcId = null;
    if (id !== caseChannel || caseGroup !== null) caseSelect(id);
    else if (wasPc) renderCase();
  }
}

function renderCasePcInspector() {
  const components = caseComponents();
  const selected = components.find((component) => component.id === casePcId);
  if (!selected) casePcId = null;
  const pc = !!selected;
  byId('case-pc-inspector').hidden = !pc;
  byId('case-zone-inspector').hidden = pc;
  byId('case-effect-panel').hidden = pc || caseGroup !== null;
  byId('case-group-panel').hidden = pc || caseGroup === null;
  byId('case-order-panel').hidden = pc || caseGroup === null;
  byId('case-identify').hidden = pc;
  byId('case-calibrate').hidden = pc;
  if (!selected) return;
  setText('case-pc-label', selected.label);
  const select = byId('case-pc-component');
  const key = components.map(({id, label}) => `${id}:${label}`).join('|');
  if (select.dataset.choices !== key) {
    setOptions('case-pc-component', components.map(({id, label}) => [id, label]));
    select.dataset.choices = key;
  }
  select.value = String(selected.id);
  for (const [i, axis] of axes.entries()) {
    const input = byId(`case-pc-${axis}`);
    input.value = selected.position[i];
    input.max = draft.geometry.dimensions[i];
  }
  byId('case-pc-reset').disabled = !draft.geometry.components?.[selected.key];
}

function syncCaseGridControls() {
  byId('case-grid-enabled').checked = caseSnap;
  byId('case-grid-step').value = String(caseGridStep);
  byId('case-grid-step').disabled = !caseSnap;
  byId('case-snap').checked = caseSnap;
}

function setCaseGrid(enabled, step = caseGridStep) {
  case3DViewer?.cancelDrag();
  caseSnap = enabled;
  if (caseGridSteps.includes(step)) caseGridStep = step;
  try {
    localStorage.setItem('light.case.snap', caseSnap ? 'on' : 'off');
    localStorage.setItem('light.case.grid-step', String(caseGridStep));
  } catch { /* preference remains in memory */ }
  syncCaseGridControls();
  drawCase();
}

function beginCase3DDrag(ch) {
  if (drag || case3DDrag || !caseObjectVisible(ch)) return null;
  case3DDrag = {id: ch, draft, previous: structuredClone(draft)};
  const component = caseComponents().find((item) => item.id === ch);
  if (component) {
    casePcId = ch;
    renderCase();
    return {position: [...component.position], fixed: null, step: caseSnap ? caseGridStep : 0};
  }
  const wasPc = casePcId !== null;
  casePcId = null;
  // Switching channels is a real selection; moving the current one must retain its effect draft.
  if (caseChannel !== ch) caseSelect(ch, 'argb', true);
  else if (wasPc) renderCase();
  const {entry, fixed} = caseObject(ch - 1);
  return {position: [...entry.xyz], fixed: fixed ?? null, step: caseSnap ? caseGridStep : 0};
}

function moveCase3DDrag(ch, position) {
  if (case3DDrag?.id !== ch || case3DDrag.draft !== draft || !caseObjectVisible(ch) ||
      !Array.isArray(position) || position.length !== 3 || !position.every(Number.isFinite)) return;
  const component = caseComponents().find((item) => item.id === ch);
  if (component) {
    if (position.every((value, axis) => value === component.position[axis])) return [...component.position];
    const actual = fitCaseComponent(ch, position);
    if (actual.some((value, axis) => value !== component.position[axis])) renderCase();
    return actual;
  }
  const before = [...caseObject(ch - 1).entry.xyz];
  fitObject(ch - 1, position);
  const actual = [...caseObject(ch - 1).entry.xyz];
  if (actual.some((value, axis) => value !== before[axis])) renderCase();
  return actual;
}

function endCase3DDrag(ch, cancelled) {
  if (case3DDrag?.id !== ch) return;
  const transaction = case3DDrag;
  case3DDrag = null;
  // An authoritative replacement must never be overwritten by a stale gesture.
  if (transaction.draft !== draft) return;
  if (cancelled) draft = transaction.previous;
  else if (!same(draft, transaction.previous)) {
    // A committed move is the newest layout action, including after an ESP import.
    priorImport = null;
    saveCase(transaction.previous);
  }
  renderCase();
}

function drawCase() {
  if (!case3DViewer) {
    if (!window.LightCase3D) {
      setUiStatus('case-3d-status', 'Не вдалося завантажити 3D-перегляд.', 'error');
      return;
    }
    case3DViewer = window.LightCase3D.create(byId('case-3d'), byId('case-3d-labels'), {
      onSelect: selectCase3DObject,
      onDragStart: beginCase3DDrag,
      onDragMove: moveCase3DDrag,
      onDragEnd: endCase3DDrag,
      onViewChange: (view) => {
        caseView = view;
        const select = byId('case-view');
        select.value = view;
        select.title = viewData[view][1];
        select.setAttribute('aria-description', viewData[view][1]);
      },
    });
  }
  if (case3DDrag && (case3DDrag.draft !== draft || !caseObjectVisible(case3DDrag.id))) case3DViewer.cancelDrag();
  case3DViewer.update({
    dimensions: [...draft.geometry.dimensions],
    appearance: caseAppearance,
    selected: casePcId ?? caseChannel,
    view: caseView,
    grid: {enabled: caseSnap, step: caseGridStep},
    components: caseComponents(),
    route: byId('case-show-route').checked ? [...(draft.groups[caseGroup]?.channels ?? [])] : [],
    zones: channelIds.filter(caseChannelShown).map((ch) => {
      const {entry, strip, basis, half, label, fan} = caseObject(ch - 1, 'argb');
      return {id: ch, position: [...entry.xyz], basis: basis.map((axis) => [...axis]), half: [...half],
        kind: strip ? 'strip' : 'fan', ledLayout: strip ? 'ring' : fanLedLayout(previewFanCounts(ch)),
        ledCounts: strip ? undefined : previewFanCounts(ch), samples: previewSamples(ch), angle: draft.positions[ch - 1][2],
        label: `${zoneTitle(ch)} · ${label}${strip ? '' : ` · ${fan.airflow === 'in' ? 'вдув' : 'видув'}`}`};
    }),
  });
  restartCasePreview();
}

function paintCase3D(now, plans) {
  if (!case3DViewer) return;
  const colors = {};
  for (const ch of channelIds.filter(caseChannelShown)) {
    const plan = plans.get(ch), samples = previewSamples(ch);
    const reverse = stripPreviewReadback(ch)?.reverse;
    if (plan) {
      const {scene, count, position} = plan, tick = Math.floor(now / 40) * scene.speed;
      colors[ch] = Array.from({length: samples}, (_, i) => {
        const sample = Math.round(i * (count - 1) / Math.max(1, samples - 1));
        const [index, length] = position(reverse ? count - 1 - sample : sample, tick);
        const [fill, intensity] = scene.mode ? previewPixel(scene, index, length, tick) : [scene.color || '#000000', 1];
        const level = Math.max(0, Math.min(1, intensity * scene.bright / 255));
        return rgbArray(validColor(fill) ? fill : '#000000').map((byte) => byte / 255 * level);
      });
    } else {
      const row = deviceSession() ? liveChannels().find((entry) => entry.channel === ch) : null;
      const color = row?.on && validColor(row.color) ? rgbArray(row.color).map((byte) => byte / 255 * (row.brightness ?? 0) / 255) : [.025, .035, .045];
      colors[ch] = Array.from({length: samples}, () => color);
    }
  }
  case3DViewer.setLights(colors);
}

function setOptions(id, entries) {
  byId(id).replaceChildren(...entries.map(([value, label]) => new Option(label, value)));
}

function toggleCaseFields(ids, hidden) {
  for (const id of ids) byId(id).hidden = hidden;
}

function caseSelect(ch, part = 'argb', keepGroup = false) {
  casePcId = null;
  caseChannel = ch;
  casePart = part;
  caseDraftFor(ch);
  if (!keepGroup) caseGroup = null;
  caseNote = '';
  renderCase();
  autoSelectionChanged();
}

function renderCase() {
  syncCaseGridControls();
  const i = caseChannel - 1;
  const dims = draft.geometry.dimensions;
  const vinga = dims.every((n, j) => n === vingaDimensions[j]);
  if (!vinga && caseView === 'vinga') caseView = 'side';

  const bar = draft.geometry.strips[i];
  casePart = 'argb';
  const {entry, strip, fixed, label, fan, basis, half} = caseObject(i, casePart);
  const group = draft.groups[caseGroup];
  setText('case-effect-target', zoneTitle(caseChannel));
  setText('case-inspector-label', `${strip ? 'ПЛАНКА / ' : ''}ARGB ${padId(caseChannel)}`);
  setText('case-zone-description', draft.argb_names[i] || label);
  setText('case-caption', caseView === 'xy' ? '' : `${dims.join(' × ')} мм`);
  setText('case-axis', '');
  setText('case-title-label', caseView === 'vinga' ? 'Vinga Elegant · mATX' : 'Корпус');
  byId('case-caption').hidden = caseView === 'vinga' || caseView === 'xy';
  byId('case-axis').hidden = byId('case-physical-key').hidden = true;
  byId('case-view').title = viewData[caseView][1];
  byId('case-view').setAttribute('aria-description', viewData[caseView][1]);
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
  toggleCaseFields(['case-part', 'case-part-label'], true);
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
    input.title = fixed === j ? 'Положення визначає вибране кріплення' : `${['Глибина', 'Ширина', 'Висота'][j]}, мм`;
    byId(`case-r${name}`).value = entry.rotation[j];
  }
  byId('case-legacy-x').value = draft.positions[i][0];
  byId('case-legacy-y').value = draft.positions[i][1];
  const oversize = dims.some((d, j) => 2 * caseExtent(basis, half, j) > d);
  setUiStatus('case-placement-note', oversize ? 'Не вміщується' : '', 'warning', 'Об’єкт виходить за габарити корпусу.');
  renderCaseGroup();
  renderCasePcInspector();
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
  byId('case-channel').addEventListener('change', (event) => {
    case3DViewer?.cancelDrag();
    caseSelect(Number(event.target.value), 'argb', true);
  });
  byId('case-view').addEventListener('change', (event) => {
    case3DViewer?.cancelDrag();
    caseView = event.target.value;
    renderCase();
  });
  byId('case-grid-enabled').addEventListener('change', (event) => setCaseGrid(event.target.checked));
  byId('case-grid-step').addEventListener('change', (event) => setCaseGrid(caseSnap, Number(event.target.value)));
  byId('case-pc-component').addEventListener('change', (event) => {
    case3DViewer?.cancelDrag();
    selectCase3DObject(Number(event.target.value));
  });
  byId('case-pc-return').addEventListener('click', () => {
    casePcId = null;
    renderCase();
  });
  byId('case-pc-reset').addEventListener('click', () => {
    const component = caseComponents().find((item) => item.id === casePcId);
    if (!component) return;
    editCase(() => {
      delete draft.geometry.components?.[component.key];
      if (!Object.keys(draft.geometry.components ?? {}).length) delete draft.geometry.components;
    });
  });
  for (const [axis, name] of axes.entries()) byId(`case-pc-${name}`).addEventListener('change', (event) => {
    const component = caseComponents().find((item) => item.id === casePcId);
    const value = event.target.valueAsNumber;
    if (!component || !Number.isFinite(value) || !event.target.validity.valid) return;
    editCase(() => {
      const position = [...component.position];
      position[axis] = value;
      fitCaseComponent(component.id, position);
    });
  });
  byId('case-preview-zones').addEventListener('click', () => {
    document.querySelector('[data-pane="lighting-channels"]')?.click();
    byId('channel-table')?.querySelector('input:not(:disabled)')?.focus();
  });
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
  for (const id of ['case-led-ring', 'case-led-hub']) {
    byId(id).addEventListener('input', () => {
      fanLedInputDrafts.set(caseChannel, {ring: byId('case-led-ring').value, hub: byId('case-led-hub').value});
      renderFanLedControls();
    });
    byId(id).addEventListener('change', () => commitFanLedCounts(caseChannel));
  }
  byId('case-led-save').addEventListener('click', saveFanLedCount);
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
    setCaseGrid(byId('case-snap').checked);
    const dims = dimIds.map((id) => byId(id).valueAsNumber);
    if (dims.some((value, i) => value !== draft.geometry.dimensions[i])) {
      editCase(() => { draft.geometry.dimensions = dims; refitCase(); });
    } else drawCase();
    byId('case-dimensions').close();
  });
  byId('case-previous').addEventListener('click', () => {
    const previous = priorImport ?? priorCase;
    if (!previous) return;
    editCase(() => { draft = previous; priorImport = null; caseGroup = null; layoutNote = 'Відновлено'; });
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
  'Простір · хрест', 'Простір · хвиля з кута', 'Простір · шахове поле', 'Простір · орбіта', 'Простір · обертальна площина',
  'XYZ · глибина', 'XYZ · ширина', 'XYZ · висота', 'XYZ · діагональ', 'XYZ · радіальна хвиля',
  'XYZ · об’ємна сітка', 'XYZ · обертальна площина', 'XYZ · рухоме джерело'];
// Legacy case_layout.py GROUP_PRESETS: preserve wire layout and mode IDs.
const nativeModes = ['Gradient', 'Wave', 'Breathe', 'Chase', 'Comet', 'Scanner', 'Rainbow drift', 'Plasma', 'Fire', 'Sparkle', 'Rain', 'Gradient flow',
  'Ripple', 'Starfield', 'Color wipe', 'Lava', 'Aurora', 'Noise', 'Dual comet', 'Collision', 'Pulse train', 'Color bands', 'Theater chase', 'Twinkle fade',
  'Fireflies', 'Meteor shower', 'Ocean', 'Neon trail', 'Color shift', 'Interference'];
const rgbArray = (hex) => hex.slice(1).match(/../g).map((byte) => parseInt(byte, 16));
const rgbHex = (rgb) => '#' + rgb.map((byte) => byte.toString(16).padStart(2, '0')).join('');
const groupRanges = {layout: [0, 32], mode: [1, 30], speed: [1, 10], bright: [0, 255], gap: [0, 64], fade: [0, 10000], direction: [0, 1]};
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
  if (description) { button.setAttribute('aria-label', description); button.title = description; }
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
  byId('case-group-member-tools').hidden = !group?.channels.length;
  byId('case-toggle-member').disabled = !member && !caseChannelShown(caseChannel);
  setText('case-toggle-member', member ? 'Виключити з групи' : 'Додати до групи');
  byId('case-member-reverse').disabled = !member;
  byId('case-member-reverse').checked = !!(group?.reverse & 1 << (caseChannel - 1));
  const key = JSON.stringify([caseGroup, draft.group_names, draft.groups, draft.argb_names, draft.argb_mask]);
  if (key === groupRenderKey) return;
  groupRenderKey = key;
  const chips = [...draft.groups.keys()].filter(visibleGroup).map((i) => {
    const button = groupButton(draft.group_names[i] || groupFallback(i), () => { casePcId = null; caseGroup = i; renderCase(); autoSelectionChanged(); });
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
  byId('case-group-boot').checked = group.boot;
  for (const key of Object.keys(groupRanges)) {
    if (key === 'bright') setBrightness('case-group-bright', group.bright);
    else byId(`case-group-${key}`).value = group[key];
  }
  for (const key of ['primary', 'secondary']) byId(`case-group-${key}`).value = rgbHex(group[key]);
  const order = byId('case-order');
  order.replaceChildren(...group.channels.map((ch, i) => {
    const slot = caseGroup;
    const item = document.createElement('li');
    item.tabIndex = 0;
    item.draggable = true;
    item.dataset.orderChannel = ch;
    item.setAttribute('aria-keyshortcuts', 'Alt+ArrowUp Alt+ArrowDown Delete');
    item.title = 'Перетягнути · Alt + ↑/↓ · Delete';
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
    const handle = document.createElement('span'); handle.className = 'case-order-handle';
    handle.textContent = '⠿'; handle.setAttribute('aria-hidden', 'true');
    const memberChip = document.createElement('span'); memberChip.className = 'case-member-chip';
    memberChip.textContent = zoneTitle(ch);
    const reverse = document.createElement('input'); reverse.type = 'checkbox'; reverse.checked = !!(group.reverse & 1 << (ch - 1));
    reverse.setAttribute('aria-label', `Реверс LED ${zoneTitle(ch)}`);
    reverse.addEventListener('change', () => editCase(() => { group.reverse ^= 1 << (ch - 1); }));
    const label = document.createElement('label'); label.className = 'case-reverse-control';
    label.title = 'Реверс LED'; label.append(reverse, '↶');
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
    row.append(handle, memberChip, label, controls); item.append(row); return item;
  }));
  order.hidden = !group.channels.length;
  byId('case-show-route').closest('label').hidden = !group.channels.length;
  const choices = channelIds.filter((ch) => !group.channels.includes(ch) && caseChannelShown(ch));
  setOptions('case-member', choices.map((ch) => [ch, zoneTitle(ch)]));
  byId('case-add-member').disabled = choices.length === 0;
  byId('case-member').disabled = choices.length === 0;
  setText('case-add-member', group.channels.length ? '+ Додати' : '+ Додати перший канал');
  byId('case-add-member').title = choices.length ? 'Додати вибраний канал до групи' :
    group.channels.length ? 'Усі видимі канали вже додано' : 'Покажіть зони у вкладці «Канали ARGB»';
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
  byId('case-new-group').addEventListener('click', () => {
    const free = draft.groups.findIndex((_, i) => !visibleGroup(i));
    if (free >= 0) editCase(() => { casePcId = null; caseGroup = free; draft.group_names[free] = groupFallback(free); caseGroupNote = ''; });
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
      else group[key] = key === 'bright' ? readBrightness(input.id) : input.type === 'color' ? rgbArray(input.value) : Number(input.value);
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
const studioPresetKey = 'fanargb-light-studio-v1';
const nativeKeys = ['primary', 'secondary', 'speed', 'bright', 'direction'];
const nativeValues = () => nativeKeys.map((key) => key === 'bright' ? readBrightness('case-native-bright') : byId(`case-native-${key}`).value);
const inputDrafts = new Map();
const inputDraftIds = ['case-reactive-slot', 'case-reactive-style', 'case-reactive-low', 'case-reactive-high',
  'case-reactive-pattern', 'case-audio-style', 'case-audio-gain', 'case-temperature-low', 'case-temperature-high'];
const sceneReadbacks = new Map();
let inputReadback = null;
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
let confirmedSpatial = null;
let spatialEditBase = null;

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

const sceneFamily = (effect) => ['sensors', 'temperature'].includes(effect) ? 'reactive' : effect === 'audio' ? 'audio' :
  effect.startsWith('native:') ? 'effect' : null;

function sceneDraft(effect) {
  const [p, s, speed, brightness, direction] = nativeValues();
  const scene = {primary: rgbArray(p), secondary: rgbArray(s), brightness: Number(brightness)};
  const number = (key) => Number(byId(`case-${key}`).value);
  if (effect === 'audio') return {...scene, style: number('audio-style'), gain: number('audio-gain')};
  const motion = {speed: Number(speed), direction: Number(direction)};
  if (effect === 'temperature') return {...scene, ...motion, source: number('reactive-slot') + 24,
    fallback: 0, style: 1, pattern: 1, low: Math.round(number('temperature-low') * 10),
    high: Math.round(number('temperature-high') * 10)};
  if (effect !== 'sensors') return {...scene, ...motion, mode: Number(effect.split(':')[1])};
  return {...scene, ...motion, source: number('reactive-slot') + 24, fallback: 0, style: number('reactive-style'),
    low: number('reactive-low'), high: number('reactive-high'), pattern: number('reactive-pattern')};
}

function rememberSceneDraft() {
  effectDrafts.set(caseChannel, {effect: byId('case-effect').value, color: byId('case-effect-color').value,
    bright: readBrightness('case-effect-bright'), native: nativeValues()});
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
    setBrightness('case-native-bright', scene.brightness);
    if (family !== 'audio') {
      set('native-speed', scene.speed);
      set('native-direction', scene.direction);
    }
    if (family === 'effect') set('effect', `native:${scene.mode}`);
    if (family === 'reactive') {
      set('reactive-slot', scene.source >= 25 && scene.source <= 32 ? scene.source - 24 : 1);
      for (const key of ['style', 'low', 'high', 'pattern']) set(`reactive-${key}`, scene[key]);
      if (byId('case-effect').value === 'temperature') {
        if (scene.source >= 25 && scene.source <= 32 && scene.style === 1 && scene.pattern === 1 && scene.high <= 10000) {
          set('temperature-low', scene.low / 10);
          set('temperature-high', scene.high / 10);
        } else set('effect', 'sensors');
      }
      showSensorChoices();
    }
    if (family === 'audio') for (const key of ['style', 'gain']) set(`audio-${key}`, scene[key]);
    rememberSceneDraft();
  }
  effectNote = row.saved ? 'Збережено' : 'Є зміни';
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
  const choices = (inputReadback?.sensors ?? [])
    .filter((row) => byId('case-effect').value !== 'temperature' || row.unit === '°C')
    .map((row) => [row.id, `${row.name} (${row.unit})`]);
  const entries = [['', 'Не призначено'], ...choices];
  if (mapped && !choices.some(([id]) => id === mapped)) entries.push([mapped, 'Призначене джерело недоступне']);
  setOptions('case-reactive-source', entries);
  byId('case-reactive-source').value = mapped;
}

function temperatureSourceReady() {
  const source = inputReadback?.slots[Number(byId('case-reactive-slot').value) - 1];
  return !!source && inputReadback.sensors.some((row) => row.id === source && row.unit === '°C' && Number.isFinite(row.value));
}

function inputAction(action, value) {
  workspaceAction(() => !!managedSession(), async () => {
    const data = await request('/api/lighting/inputs', {action, value});
    requireReadback(data?.ok === true && Array.isArray(data.result?.slots) && Array.isArray(data.result?.sensors));
    return data.result;
  }, (result) => {
    inputReadback = result;
    showSensorChoices();
  });
}

function rgbAction(action, source, config = {}) {
  workspaceAction(() => controllerAddressKnown(), () => request('/api/rgb', {action, source, config}), (result) => {
    requireReadback(result && result.owner === (action === 'start' ? source : null));
  });
}

function renderRgbPermissions() {
  const permissions = snapshot?.rgb?.permissions;
  const supported = typeof permissions?.sdk === 'boolean' && typeof permissions?.e131 === 'boolean';
  const restarting = ['preparing', 'staged', 'restarting'].includes(snapshot?.updates?.windows?.restart);
  for (const key of ['sdk', 'e131']) {
    const input = byId(`rgb-${key}-enabled`);
    if (supported && !rgbPermissionsDirty) input.checked = permissions[key];
    input.disabled = busy || restarting || !supported;
  }
  byId('rgb-permissions-save').disabled = busy || restarting || !supported ||
    (!rgbPermissionsDirty && permissions.saved && !permissions.error);
  const message = permissions?.error || (rgbPermissionsDirty ? 'Є незбережені дозволи.' : rgbPermissionsNote);
  setUiStatus('rgb-permissions-status', message, permissions?.error ? 'error' :
    rgbPermissionsDirty ? 'warning' : rgbPermissionsNote ? 'success' : 'muted');
}

function saveRgbPermissions(event) {
  event.preventDefault();
  if (byId('rgb-permissions-save').disabled) return;
  const value = {sdk: byId('rgb-sdk-enabled').checked, e131: byId('rgb-e131-enabled').checked, confirm: true};
  runAction('/api/rgb/settings', value, () => Boolean(snapshot?.rgb?.permissions), (data) => {
    requireReadback(data?.sdk === value.sdk && data?.e131 === value.e131 && data?.saved === true,
      'Локальний сервер не підтвердив збереження дозволів OpenRGB.');
    rgbPermissionsDirty = false;
    rgbPermissionsNote = 'Дозволи збережено';
  });
}

const studioValue = (key) => byId(`case-studio-${key}`).value;
const studioScope = (value) => document.querySelector(`input[name="case-scope"][value="${value}"]`);
const studioHasNumbers = () => ['brightness', 'speed'].every((key) => studioValue(key) !== '');
const studioTargets = () => channelIds.filter((ch) => (draft.argb_mask & 1 << (ch - 1)) && channelAvailable(ch));

function studioDraft() {
  return {mode: studioValue('mode'), colors: [studioValue('primary'), studioValue('secondary')],
    brightness: readBrightness('case-studio-brightness'), speed: Number(studioValue('speed')), all: studioScope('all').checked};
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
        if (key === 'brightness') setBrightness('case-studio-brightness', setting);
        else byId(`case-studio-${key}`).value = setting;
      }
      studioScope(value.all ? 'all' : 'one').checked = true;
      renderCaseReadback();
    } else localStorage.setItem(studioPresetKey, JSON.stringify(value));
    setUiStatus('case-studio-preset', load ? 'Завантажено' : 'Збережено', 'success');
  } catch (error) {
    setUiStatus('case-studio-preset', messageFor(error), 'error');
  }
}

function renderRgb(studio, online) {
  const rgb = snapshot?.rgb;
  renderRgbPermissions();
  const modes = rgb?.studio_modes;
  const mode = byId('case-studio-mode');
  if (modes?.length && mode.options.length === 0) setOptions('case-studio-mode', modes.map((name) => [name, name]));
  const owner = rgb?.owner;
  const restarting = ['preparing', 'staged', 'restarting'].includes(snapshot?.updates?.windows?.restart);
  const canStream = !busy && !restarting && Boolean(managedSession());
  const targets = studioScope('all').checked ? studioTargets().length > 0 : online;
  for (const id of ['controls', 'actions', 'status']) byId(`case-studio-${id}`).hidden = !studio;
  for (const key of ['brightness', 'speed']) byId(`case-studio-${key}`).disabled = !studio;
  byId('case-studio-start').disabled = !canStream || !targets || !studioHasNumbers() || !validStudioDraft(studioDraft());
  byId('case-studio-stop').disabled = !canStream || owner !== 'studio';
  byId('rgb-sdk-start').disabled = !canStream || !rgb?.sdk_allowed || owner === 'sdk';
  byId('rgb-e131-start').disabled = !canStream || !(rgb?.e131_allowed ?? rgb?.e131_address) || owner === 'e131';
  byId('rgb-stop').disabled = !canStream || !owner;
  setText('rgb-sdk-address', rgb?.sdk_address ? `${rgb.sdk_address.join(':')}/TCP` : '127.0.0.1:6743/TCP');
  const label = owner === 'studio' ? `Studio · ARGB ${rgb.channels.map(padId).join(', ')}` :
    owner === 'sdk' ? 'OpenRGB SDK активний' :
    owner === 'e131' ? `E1.31 · ${rgb.e131_address.join(':')}/UDP` :
    'Зупинено';
  const status = [label, rgb?.error].filter(Boolean).join(' · ');
  setUiStatus('rgb-owner', status, rgb?.error ? 'error' : owner ? 'success' : 'muted');
  setUiStatus('case-studio-status', !studio ? '' : rgb?.error ||
    (owner === 'studio' ? 'Працює' : owner === 'sdk' ? 'Керує OpenRGB' : owner === 'e131' ? 'Керує E1.31' : 'Зупинено'),
    rgb?.error ? 'error' : owner === 'studio' ? 'success' : 'muted');
}

function layoutEdits(base, target, complete = false) {
  const result = {};
  for (const field of ['positions', 'sizes', 'groups', 'group_names', 'argb_mask', 'argb_names']) {
    if (complete || !same(base[field], target[field])) result[field] = target[field];
  }
  const geometry = {};
  for (const field of ['dimensions', 'fans', 'strips']) {
    const value = (layout) => field === 'fans' ? layout.geometry.fans.map(({plane, xyz, rotation}) => ({plane, xyz, rotation})) : layout.geometry[field];
    if (complete || !same(value(base), value(target))) geometry[field] = value(target);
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
  requireReadback(data.supported === true && data.writable === true && typeof data.revision === 'string' && /^[a-f0-9]{64}$/.test(data.revision) &&
    (data.empty === undefined || typeof data.empty === 'boolean') &&
    (data.empty !== true || data.revision === 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'));
  return {revision: data.revision, layout: parseCase(data.layout), empty: data.empty === true};
}

function fanLedRestoreState() {
  let changed = fanLedInputDrafts.size > 0, ready = true;
  for (const ch of channelIds) {
    if (!channelAvailable(ch)) continue;
    const fan = draft.geometry.fans[ch - 1], row = channelDevices.get(ch);
    if (!row && (fan.led_counts || fan.led_layout || fanLedInputDrafts.has(ch))) {
      changed = true;
      ready = false;
    } else if (row?.led_counts) {
      const counts = caseFanLedCounts(ch);
      changed ||= counts.ring !== row.led_counts.ring || counts.hub !== row.led_counts.hub;
    }
  }
  return {changed, ready};
}

function useEspLayout() {
  if (!espLayout || espLayout.empty || !managedSession() || busy || !fanLedRestoreState().ready) return;
  case3DViewer?.cancelDrag();
  const before = structuredClone(draft);
  // Airflow and PC positions stay local; supported LED splits come from channel readback.
  const layout = structuredClone(espLayout.layout);
  layout.geometry.fans.forEach((fan, i) => {
    const local = before.geometry.fans[i];
    fan.airflow = local.airflow;
    if (local.led_layout === undefined) delete fan.led_layout;
    else fan.led_layout = local.led_layout;
    const counts = stripPreviewReadback(i + 1)?.led_counts ?? local.led_counts;
    if (counts === undefined) delete fan.led_counts;
    else { fan.led_counts = {...counts}; delete fan.led_layout; }
  });
  if (before.geometry.components) layout.geometry.components = structuredClone(before.geometry.components);
  fanLedInputDrafts.clear();
  layoutReadyRevision = espLayout.revision;
  layoutNote = '';
  editCase(() => {
    if (!same(before, layout)) priorImport = before;
    draft = layout;
    refitCaseComponents();
  });
}

function saveEspLayout() {
  case3DViewer?.cancelDrag();
  const before = structuredClone(draft);
  const baseline = espLayout;
  const changes = baseline && layoutEdits(baseline.layout, before, baseline.empty);
  if (!managedSession() || !changes || baseline.revision !== layoutReadyRevision || !Object.keys(changes).length) return;
  workspaceAction(() => Boolean(managedSession()), async () => {
    espLayout = null; // A conflict or timeout needs a fresh GET before another save.
    readbacks.delete('layout');
    layoutNote = '';
    return readLayoutResponse(await request('/api/layout', {revision: baseline.revision, layout: changes}));
  }, (current) => {
    requireReadback(current && !current.empty && (!baseline.empty || current.revision !== baseline.revision) &&
      Object.keys(layoutEdits(before, current.layout)).length === 0);
    espLayout = current;
    layoutReadyRevision = current.revision;
    readbacks.set('layout', {});
    layoutNote = 'Збережено';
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
    caseNote = isCalibration ? (enabled ? 'Калібрування' : 'Зупинено') : 'Блимання надіслано';
  });
}

const activeCalibration = () => liveOutput() ? liveOutput().calibration === caseChannel : calibration && calibration.port === devicePort() && calibration.channel === caseChannel && calibration.until > Date.now();

function spatialDraft(channels) {
  return {box: [...draft.geometry.dimensions], channels: channels.map(ch => window.LightSpatial3D.fromObject(ch, caseObject(ch - 1)))};
}

function confirmSpatial(value, expected = null, refreshBase = false) {
  requireReadback(window.LightSpatial3D.validReadback(value) && (!expected || window.LightSpatial3D.matches(value, expected)),
    'ESP32 не підтвердив фізичну геометрію XYZ. Зчитайте її повторно.');
  confirmedSpatial = {session: deviceSession(), value};
  // Background group readbacks must not rebase an unsaved geometry draft.
  if (refreshBase || spatialEditBase?.session !== deviceSession()) spatialEditBase = {session: deviceSession(), value};
}

const spatialBase = () => deviceSession() && spatialEditBase?.session === deviceSession() ? spatialEditBase.value : null;
const spatialUpgradeMessage = 'Оновіть прошивку для збереження всієї XYZ-геометрії однією операцією.';

function spatialTask(write) {
  const channel = caseChannel, session = deviceSession();
  const expected = write ? spatialDraft([channel]) : null;
  const base = spatialBase();
  workspaceAction(() => !!deviceSession() && deviceSession() === session &&
    (!write || base?.version === 2 && channelAvailable(channel)),
    () => requestLighting(write ? 'spatial_set' : 'spatial_read', write ? {...expected, revision: base.revision} : {}),
    value => confirmSpatial(value, expected, true));
}

function renderSpatialGeometry() {
  const session = deviceSession(), readback = session && confirmedSpatial?.session === session ? confirmedSpatial.value : null;
  const base = spatialBase();
  const managed = !!session && (!lanSession() || snapshot.lan?.authenticated === true);
  byId('case-spatial-read').disabled = busy || !session;
  byId('case-spatial-write').disabled = busy || !managed || base?.version !== 2 || !channelAvailable(caseChannel);
  byId('case-spatial-write').title = base?.version === 1 ? spatialUpgradeMessage : !base ? 'Спочатку зчитайте XYZ контролера.' :
    'Зберегти корпус і геометрію зони разом; інші зони залишаться без змін.';
  const expected = spatialDraft([caseChannel]);
  const matching = !!readback && window.LightSpatial3D.matches(readback, expected);
  byId('case-spatial-status').textContent = !session ? 'Підключіть контролер, щоб зчитати XYZ.' : base?.version === 1 ? spatialUpgradeMessage :
    readback?.version === 2 && base?.revision !== readback.revision ? 'XYZ у контролері змінилося. Зчитайте XYZ та перевірте макет перед збереженням.' : !readback ?
    'Геометрію XYZ ще не зчитано. Зміни макета залишаються локальними до явного запису.' : matching ?
    'XYZ зони підтверджено контролером.' : 'XYZ відрізняється від макета. Запишіть геометрію зони або застосуйте XYZ-групу.';
  byId('case-spatial-readback').hidden = !readback;
  if (readback) {
    const row = readback.channels[caseChannel - 1];
    byId('case-spatial-values').textContent = `Корпус: ${readback.box.join(' × ')} мм\nARGB ${padId(caseChannel)}: ${row.kind}\n` +
      `Центр: ${row.center.join(', ')} мм\nU: ${row.u.join(', ')}\nV: ${row.v.join(', ')}\nРозмір: ${row.size} мм`;
  }
}

function groupSettingsMatch(value, group, positions) {
  if (!value?.group || !Array.isArray(value.positions) || value.positions.length !== 8) return false;
  const {fade: _fade, boot: _boot, ...wanted} = group;
  return Object.keys(wanted).every((key) => same(wanted[key], value.group[key])) && value.positions.every((p, i) =>
    p?.[2] === positions[i][2] && (group.layout < 11 || group.layout >= 25 || same(p, positions[i])));
}

function groupMatches(value, group, positions, expectedSpatial = null) {
  return groupSettingsMatch(value, group, positions) && (group.layout < 25 ||
    window.LightSpatial3D.matches(value.spatial3d, expectedSpatial || spatialDraft(group.channels)));
}

function validateGroupReadback(value, slot) {
  const read = {...value.group, fade: 0};
  requireReadback(value.slot === slot && validCaseGroup(read) && isByte(value.active_mask) &&
    Array.isArray(value.positions) && value.positions.length === 8 && value.positions.every((p) =>
      Array.isArray(p) && p.length === 3 && tuple([p[2]], 1, 0, 359) &&
      (read.layout < 11 ? p[0] === null && p[1] === null : tuple([p[0]], 1, read.layout >= 25 ? 0 : 40, 515) && tuple([p[1]], 1, read.layout >= 25 ? 0 : 40, 453))) &&
    (read.layout < 25 || window.LightSpatial3D.validReadback(value.spatial3d)));
  return read;
}

function confirmGroupReadback(value) {
  const {slot} = value;
  confirmedGroup = {slot, value};
  if (value.spatial3d) confirmSpatial(value.spatial3d);
  caseGroupNote = '';
}

function useEspGroup() {
  if (busy || !deviceSession() || confirmedGroup?.slot !== caseGroup + 1) return;
  const {group, positions} = confirmedGroup.value;
  editCase(() => {
    draft.groups[caseGroup] = {...group, fade: draft.groups[caseGroup].fade};
    draft.positions = positions.map(([x, y, angle], i) => [group.layout >= 25 ? draft.positions[i][0] : x ?? draft.positions[i][0],
      group.layout >= 25 ? draft.positions[i][1] : y ?? draft.positions[i][1], angle]);
  });
}

function groupTask(action) {
  if (caseGroup === null) return;
  const slot = caseGroup + 1, port = devicePort(), session = deviceSession();
  const group = structuredClone(draft.groups[slot - 1]);
  const positions = structuredClone(draft.positions);
  const physical = group.layout >= 25 ? spatialDraft(group.channels) : null;
  const base = spatialBase();
  workspaceAction(() => !!deviceSession() && deviceSession() === session && devicePort() === port &&
    (action !== 'group_set' || group.channels.every(channelAvailable)), async () => {
    if (!['group_set', 'group_save'].includes(action)) return requestLighting(action, {slot});
    const before = await requestLighting('group_get', {slot});
    requireReadback(before.slot === slot && typeof before.group?.boot === 'boolean');
    if (action === 'group_set') {
      if (physical) {
        requireReadback(deviceSession() === session, 'Підключення змінилося перед записом XYZ.');
        const initial = base || await requestLighting('spatial_read', {});
        requireReadback(deviceSession() === session, 'Підключення змінилося перед записом XYZ.');
        if (!base) confirmSpatial(initial, null, true);
        requireReadback(initial.version === 2, spatialUpgradeMessage);
        const geometry = await requestLighting('spatial_set', {...physical, revision: initial.revision});
        requireReadback(deviceSession() === session, 'Підключення змінилося після запису XYZ.');
        confirmSpatial(geometry, physical, true);
      }
      requireReadback(deviceSession() === session, 'Підключення змінилося перед застосуванням групи.');
      // Applying a live effect cannot change the controller's stored boot flag.
      return requestLighting(action, {slot, group: {...group, boot: before.group.boot}, positions});
    }
    requireReadback(groupMatches(before, group, positions, physical), 'Група ESP32 відрізняється від чернетки. Спочатку застосуйте чернетку.');
    return requestLighting(action, {slot, boot: group.boot});
  }, (value) => {
    const read = validateGroupReadback(value, slot);
    const mask = read.channels.reduce((bits, ch) => bits | 1 << (ch - 1), 0);
    if (action === 'group_set') {
      requireReadback(groupMatches(value, group, positions, physical) && value.active_mask === mask);
    } else if (action === 'group_save') requireReadback(groupMatches(value, group, positions, physical) && read.boot === group.boot);
    else if (action === 'group_start') requireReadback(value.active_mask === mask);
    else if (action === 'group_stop') requireReadback(value.active_mask === 0);
    confirmGroupReadback(value);
    caseGroupNote = {group_set: 'Застосовано', group_save: 'Збережено', group_start: 'Працює', group_stop: 'Зупинено'}[action] || '';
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
    if (!managedSession()) return;
    const scene = sceneDraft(effect);
    if (effect === 'temperature' && (!temperatureSourceReady() || scene.low < 0 || scene.high > 10000 || scene.low >= scene.high)) {
      effectNote = 'Призначте датчик температури та задайте мінімум нижче максимуму.';
      renderCaseReadback();
      return;
    }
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
    const [p, s, speed, brightness, direction] = nativeValues();
    const settings = {mode: Number(effect.split(':')[1]), primary: rgbArray(p), secondary: rgbArray(s),
      speed: Number(speed), brightness: Number(brightness), direction: Number(direction)};
    workspaceAction(available, () => requestLighting('effect', {channel: all ? 'all' : channel, ...settings}), (result) => {
      requireReadback(Array.isArray(result.effects) && result.effects.length === targets.length && targets.every((ch) =>
        result.effects.some((row) => row.channel === ch && row.active === true && Object.keys(settings).every((key) => same(row[key], settings[key])))));
      if (caseChannel === channel && byId('case-effect').value === effect) effectNote = 'Застосовано';
    });
    return;
  }
  if (!Object.hasOwn(localEffects, effect)) return;
  const [, presetColor, presetBright] = localEffects[effect];
  const color = effect === 'static' ? byId('case-effect-color').value : presetColor;
  const bright = effect === 'static' ? readBrightness('case-effect-bright') : presetBright;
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
    if (caseChannel === channel && byId('case-effect').value === effect) effectNote = 'Застосовано';
  });
}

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
  let available = 0;
  for (const row of channelRows) {
    const live = session && liveChannels().find((entry) => entry.channel === row.channel);
    const online = live?.available === true;
    const streamed = lanSession() && live?.effect === 'external' && !snapshot.lan.stream_channels?.includes(row.channel);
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
    const brightnessText = online && isByte(live.brightness) ? `${brightnessPercent(live.brightness)}%` : '';
    const mode = live?.on === false ? effectLabels.off : live?.on === true ?
      (Object.hasOwn(effectLabels, live.effect) ? effectLabels[live.effect] : 'Увімкнено') : 'Режим невідомий';
    const channelError = readbacks.get(`channel:${row.channel}`)?.error;
    row.output.title = [brightnessText && `Яскравість ESP: ${brightnessText}`,
      channelError && `Налаштування: ${channelError}`].filter(Boolean).join('\n');
    row.output.textContent = online ? [mode, edits.length ? 'Є зміни' : ''].filter(Boolean).join(' · ') :
      channelError || (live?.available === false ? 'Недоступний' : '—');
    row.output.dataset.tone = !online && channelError ? 'error' : edits.length ? 'warning' : live?.on ? 'success' : 'muted';
    if (online) available += 1;
  }
  const dirtyRows = channelRows.filter((row) => !row.save.hidden);
  byId('channel-save-all').disabled = !dirtyRows.length || dirtyRows.some((row) => row.save.disabled);
  const shown = channelRows.filter((row) => row.visible.checked).length;
  setText('channel-summary', `На макеті: ${shown} / 8`);
  byId('channel-summary').title = session ? `Доступні канали: ${available} / 8` : 'Підключіть контролер';
  setUiStatus('channel-save-status', channelSaveStatus, channelSaveStatus.startsWith('Збережено') ? 'success' : 'error');
}

function wifiStatusText(status) {
  if (!status) return 'Wi-Fi недоступний';
  return status.connected ? `${status.ip} · Wi-Fi` : status.enabled ? 'Wi-Fi без з’єднання' : 'Wi-Fi вимкнено';
}

function validateChannelReadback(row, channel) {
  requireReadback(row.channel === channel && tuple([row.count], 1, 1, 170) && typeof row.reverse === 'boolean' &&
    isByte(row.brightness) && tuple([row.budget_ma], 1, 100, 20000) &&
    (row.led_counts === undefined || validFanLedCounts(row.led_counts) && row.led_counts.ring + row.led_counts.hub === row.count));
}

function invalidateChannelReadback(channel) {
  channelDevices.delete(channel);
  readbacks.delete(`channel:${channel}`);
}

function invalidateStaleChannelReadbacks() {
  for (const row of liveChannels()) {
    const cached = channelDevices.get(row.channel);
    if (cached && Number.isInteger(row.count) && row.count !== cached.count) invalidateChannelReadback(row.channel);
  }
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
    channelSaveStatus = `Збережено · ARGB ${channels.map(padId).join(', ')}`;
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

function bindChannelSetup() {
  const body = byId('channel-table').tBodies[0];
  for (const channel of channelIds) {
    const node = byId('channel-row').content.firstElementChild.cloneNode(true);
    const row = {channel, name: node.querySelector('[data-name]'), visible: node.querySelector('[data-visible]'),
      visibility: node.querySelector('[data-visibility]'), count: node.querySelector('[data-leds]'),
      reverse: node.querySelector('[data-reverse]'), brightness: node.querySelector('[data-brightness]'),
      percent: node.querySelector('[data-percent]'), output: node.querySelector('[data-output]'),
      power: node.querySelector('[data-power]'), save: node.querySelector('[data-save]')};
    const name = `ARGB ${padId(channel)}`;
    node.querySelector('th').textContent = row.name.placeholder = name;
    for (const [key, label] of Object.entries({name: 'Назва', visible: 'Показувати на макеті', count: 'Кількість LED',
      reverse: 'Реверс LED', brightness: 'Яскравість, %', power: 'Живлення виходу', save: 'Зберегти в ESP32'})) {
      row[key].setAttribute('aria-label', `${name} · ${label}`);
    }
    const apply = (kind, value) => {
      const session = lanSession();
      if (session) return runAction('/api/lan/argb', {session, channel, kind, value},
        () => lanSession() === session && channelAvailable(channel));
      return runAction('/api/argb', {channel, kind, value}, () => !!managedSession() && channelAvailable(channel));
    };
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
    channelSaveStatus = caseStoreNote || 'Збережено';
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
  setBrightness('case-effect-bright', stored.bright);
  nativeKeys.forEach((key, i) => {
    if (key === 'bright') setBrightness('case-native-bright', stored.native[i]);
    else byId(`case-native-${key}`).value = stored.native[i];
  });
  const inputs = inputDrafts.get(ch) ?? [1, 1, 0, 1000, 2, 1, 100, 30, 85];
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
  if (layout >= 25) {
    const point = window.LightSpatial3D.point(member.physical, member.ledCounts || {ring: count, hub: 0}, count, led, angle, reverse);
    const field = (direction ? -tau : tau) * (tick % 1024) / 1024;
    return [window.LightSpatial3D.index(layout, point, member.box, Math.cos(field), Math.sin(field)), 256];
  }
  if (layout >= 11) {
    const field = (direction ? -tau : tau) * (tick % 1024) / 1024;
    // FAN_GEOMETRY uses a separate rotation/reversal inside each physical ring.
    // Keeping the old path for hub=0 preserves existing scene phases exactly.
    if (member.ledCounts?.hub > 0) {
      const {ring, hub} = member.ledCounts, central = led >= ring;
      const length = central ? hub : ring, first = central ? ring : 0;
      const shifted = (led - first + Math.floor(angle * length / 360)) % length;
      const index = reverse ? length - shifted - 1 : shifted;
      const point = window.LightCase3D.fanLedPoint(first + index, count, 'ring-hub', 0, member.ledCounts);
      return [spatialPreviewIndex(layout, x + point.x * 24 / .86, y - point.y * 24 / .86, field), 256];
    }
    const a = local * tau / count;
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
  const row = channelDevices.get(ch);
  const count = row?.count ?? liveChannels().find((entry) => entry.channel === ch)?.count;
  if (!Number.isInteger(count) || count <= 0) return null;
  const result = {count, reverse: row?.reverse === true};
  if (validFanLedCounts(row?.led_counts) && row.led_counts.ring + row.led_counts.hub === count)
    result.led_counts = {...row.led_counts};
  return result;
}

let previewReadbackKey;
function refreshPreviewReadback() {
  if (drag) return;
  const key = JSON.stringify([deviceSession(), frameSession(), channelIds.map((ch) => [channelAvailable(ch), stripPreviewReadback(ch)])]);
  if (key === previewReadbackKey) return;
  previewReadbackKey = key;
  drawEffectPreview();
  drawCase();
}

// Actual output is already in DIN order, with brightness and overlays applied.
// Keep it separate from editable geometry, effects and the saved PC layout.
let outputFrame = null, frameRead = null, frameTimer = 0, frameExpiry = 0;
const frameSession = () => (usbSession() ? snapshot : snapshot?.lan)?.led_frame === true ? managedSession() : null;
const frameVisible = () => frameSession() && !document.hidden && paneOpen('lighting-workspace', 'lighting-control');
const liveOutput = () => outputFrame?.session === frameSession() ? outputFrame : null;
const outputRow = ch => liveOutput()?.channels[ch - 1];
const previewFanCounts = ch => outputRow(ch)?.counts ?? caseFanLedCounts(ch);

function paintOutput() {
  const frame = liveOutput();
  byId('case-preview-zones').hidden = draft.argb_mask !== 0;
  const note = !frame ? 'Очікуємо кадр із контролера…' :
    frame.calibration ? 'Кадр із контролера · Калібрування LED · ARGB ' + frame.calibration : 'Кадр із контролера';
  setUiStatus('case-preview-note', note);
  byId('case-ring').setAttribute('aria-label', note);
  const colors = {};
  for (const ch of channelIds.filter(caseChannelShown)) {
    colors[ch] = outputRow(ch)?.colors ?? Array.from({length: previewSamples(ch)}, () => [0, 0, 0]);
  }
  case3DViewer?.setLights(colors);
  for (const group of document.querySelectorAll('.preview-leds')) {
    const row = outputRow(Number(group.dataset.previewChannel));
    group.classList.add('map-preview');
    Array.from(group.children).forEach((dot, i) => {
      const fill = row?.fills[i] ?? '#000000';
      if (dot.getAttribute('fill') !== fill) dot.setAttribute('fill', fill);
      dot.setAttribute('fill-opacity', '1');
    });
  }
  if (frame) setText('case-calibrate', activeCalibration() ? 'Зупинити калібрування LED' : 'Калібрування LED');
}

function acceptOutput(session, data) {
  if (!Array.isArray(data?.channels) || data.channels.length !== 8 ||
      !Number.isInteger(data.calibration) || data.calibration < 0 || data.calibration > 8) throw Error('LED frame');
  const channels = data.channels.map(({ring, rgb}) => {
    if (typeof rgb !== 'string' || !/^(?:[0-9a-f]{6}){0,170}$/i.test(rgb) ||
        !Number.isInteger(ring) || ring < 0 || ring > rgb.length / 6) throw Error('LED data');
    const fills = (rgb.match(/.{6}/g) ?? []).map(value => '#' + value);
    return {fills, counts: {ring, hub: fills.length - ring}, colors: fills.map(hex => rgbArray(hex).map(v => v / 255))};
  });
  const shape = JSON.stringify(channels.map(row => row.counts));
  const resize = shape !== liveOutput()?.shape;
  outputFrame = {session, shape, channels, calibration: data.calibration};
  clearTimeout(frameExpiry);
  frameExpiry = setTimeout(() => {
    outputFrame = null;
    if (frameVisible()) paintOutput();
  }, 1500);
  if (resize) { drawEffectPreview(); drawCase(); }
  else paintOutput();
}

function scheduleOutput(delay = 0) {
  if (frameTimer || frameRead || !frameVisible()) return;
  frameTimer = setTimeout(async () => {
    frameTimer = 0;
    if (!frameVisible()) return;
    if (busy || reading || autoReading) { scheduleOutput(50); return; }
    const session = frameSession();
    let wait = 60;
    frameRead = request('/api/lighting/frame', {}).then(data => {
      if (frameVisible() && session === frameSession()) acceptOutput(session, data);
    }).catch(() => {
      wait = 500;
      if (frameVisible() && session === frameSession()) {
        outputFrame = null;
        paintOutput();
        setUiStatus('case-preview-note', 'Кадр недоступний. Повторюємо зчитування…', 'warning');
      }
    });
    await frameRead;
    frameRead = null;
    scheduleOutput(wait);
  }, delay);
}

const illustrationCount = 24;
function caseFanLedCounts(ch) {
  const fan = draft.geometry.fans[ch - 1];
  const reported = stripPreviewReadback(ch);
  return window.LightCase3D.fanLedCounts(reported?.count ?? illustrationCount,
    fan.led_layout ?? 'ring', fan.led_counts ?? reported?.led_counts);
}
const fanLedLayout = ({ring, hub}) => hub === 0 ? 'ring' : ring === 0 ? 'hub' : 'ring-hub';
const previewLength = (ch) => {
  if (outputRow(ch)) return outputRow(ch).fills.length;
  if (draft.geometry.strips[ch - 1]) return stripPreviewReadback(ch)?.count ?? illustrationCount;
  const {ring, hub} = caseFanLedCounts(ch);
  return ring + hub;
};
const previewSamples = (ch) => !frameSession() && draft.geometry.strips[ch - 1] ? Math.min(32, previewLength(ch)) : previewLength(ch);
function addPreviewLeds(parent, ch, radius, position) {
  const group = svgNode('g', {class: 'preview-leds', 'data-preview-channel': ch, 'aria-hidden': 'true'});
  const samples = previewSamples(ch);
  for (let i = 0; i < samples; i++) {
    const [cx, cy] = position(i, samples);
    const size = typeof radius === 'function' ? radius(i, samples) : Math.min(radius, radius * 24 / samples);
    group.append(svgNode('circle', {cx, cy, r: size}));
  }
  parent.append(group);
}

function channelPreviewScene() {
  const effect = byId('case-effect').value;
  if (!effect.startsWith('native:')) {
    if (!Object.hasOwn(localEffects, effect)) return null;
    const [, color, bright] = localEffects[effect];
    return {mode: effect === 'preset:Rainbow' ? 7 : 0, speed: 4, bright: effect === 'static' ?
      readBrightness('case-effect-bright') : bright ?? 0,
    color: effect === 'static' ? byId('case-effect-color').value : color};
  }
  const [p, s, speed, bright, direction] = nativeValues();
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
      if (input.validity.valid && input.value !== '') group[key] = key === 'bright' ? readBrightness(input.id) :
        input.type === 'color' ? rgbArray(input.value) : Number(input.value);
    }
    const counts = group.channels.map(previewLength);
    const total = counts.reduce((sum, n) => sum + n, 0) + group.gap * Math.max(0, counts.length - 1);
    const longest = Math.max(1, ...counts);
    let offset = 0;
    group.channels.forEach((ch, index) => {
      const count = counts[index];
      const member = {index, count, offset, total, longest, xyz: draft.positions[ch - 1],
        physical: group.layout >= 25 ? window.LightSpatial3D.fromObject(ch, caseObject(ch - 1)) : null,
        box: [...draft.geometry.dimensions],
        ledCounts: draft.geometry.strips[ch - 1] ? undefined : caseFanLedCounts(ch), reverse: !!(group.reverse & 1 << (ch - 1))};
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
  if (!visible) {
    clearTimeout(frameTimer); frameTimer = 0;
    outputFrame = null;
    return;
  }
  if (frameSession()) { paintOutput(); scheduleOutput(); return; }
  byId('case-ring').setAttribute('aria-label', 'Локальний перегляд LED');
  const group = draft.groups[caseGroup];
  const plans = previewPlans(group);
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
  const visiblePlans = [...plans].filter(([ch]) => caseChannelShown(ch))
    .map(([ch, plan]) => ({...plan, ch}));
  setUiStatus('case-preview-note', deviceSession() ?
    (managedSession() ? 'Локальний перегляд · Для кадрів із контролера оновіть прошивку C6.' :
      'Локальний перегляд · Для кадрів із контролера підключіть USB або сполучене LAN.') : '');
  const chooseZones = (!visiblePlans.length && plans.size > 0) || (!!group && !group.channels.length && !draft.argb_mask);
  const previewAction = byId('case-preview-zones');
  previewAction.hidden = !chooseZones;
  previewAction.textContent = 'Обрати зони';
  previewAction.title = 'Показати зони на макеті';
  const animated = !previewMotion.matches && [...visiblePlans, ...active].some(({scene}) => scene.bright > 0 &&
    (scene.mode > 1 || scene.layout >= 23));
  function paint(now) {
    paintCase3D(now, plans);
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
    if (document.hidden || !paneOpen('lighting-workspace', 'lighting-control')) { casePreviewFrame = 0; return; }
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
  const counts = previewFanCounts(caseChannel), layout = fanLedLayout(counts);
  const ledPoint = (i, n) => window.LightCase3D.fanLedPoint(i, n, layout, angle * 360 / tau, counts);
  const ledRadius = strip ? 1.6 : (i, n) => {
    const point = ledPoint(i, n);
    return point.hub ? Math.min(2.3, 30.5 / .86 * point.radius * tau / point.count * .4) : Math.min(3, 72 / point.count);
  };
  addPreviewLeds(map, caseChannel, ledRadius, (i, n) => {
    if (strip) return [8 + 64 * i / Math.max(1, n - 1), 40];
    const point = ledPoint(i, n);
    return [40 + point.x * 30.5 / .86, 40 - point.y * 30.5 / .86];
  });
}

function fanLedInputState(ch) {
  const values = fanLedInputDrafts.get(ch) ?? caseFanLedCounts(ch);
  const counts = {ring: Number(values.ring), hub: Number(values.hub)};
  const empty = [values.ring, values.hub].some((value) => String(value).trim() === '');
  const numbers = [counts.ring, counts.hub].every((n) => Number.isInteger(n) && n >= 0 && n <= 170);
  const total = counts.ring + counts.hub;
  const error = empty ? 'Вкажіть обидві кількості' : !numbers ? 'Кожне значення — від 0 до 170' :
    total === 0 ? 'Потрібен хоча б 1 LED' : total > 170 ? 'Разом — максимум 170 LED' : '';
  return {values, counts, total: empty || !numbers ? null : total, error};
}

function fanLedWriteState(ch) {
  const strip = !!draft.geometry.strips[ch - 1], reported = stripPreviewReadback(ch);
  const confirmed = reported?.count, geometry = reported?.led_counts;
  const state = strip ? {values: {ring: confirmed ?? '', hub: 0}, counts: {ring: confirmed, hub: 0},
    total: confirmed ?? null, error: ''} : fanLedInputState(ch);
  const loaded = channelDevices.has(ch), supported = !!geometry, countChanged = state.total !== confirmed;
  const geometryChanged = supported && (geometry.ring !== state.counts.ring || geometry.hub !== state.counts.hub);
  const needsFirmware = !strip && state.counts.hub > 0 && loaded && Number.isInteger(confirmed) && !supported;
  return {...state, strip, confirmed, geometry, loaded, supported, countChanged, geometryChanged, needsFirmware,
    changed: countChanged || geometryChanged || needsFirmware};
}

function renderFanLedControls() {
  const ch = caseChannel, state = fanLedWriteState(ch), {strip} = state;
  byId('case-fan-leds').hidden = strip && !state.geometryChanged;
  byId('case-fan-led-inputs').hidden = strip;
  for (const part of ['ring', 'hub']) {
    const input = byId(`case-led-${part}`);
    if (input.value !== String(state.values[part])) input.value = state.values[part];
    input.disabled = strip || busy;
    input.setCustomValidity(state.error);
    input.setAttribute('aria-invalid', String(!!state.error));
  }
  setText('case-led-total', `Разом: ${state.total === null ? '—' : state.total} LED`);
  setUiStatus('case-led-error', state.error, 'error');
  const reported = state.needsFirmware ? 'Оновіть прошивку ESP' :
    Number.isInteger(state.confirmed) && state.countChanged ? `ESP: ${state.confirmed} LED` :
    state.geometryChanged ? `ESP: ${state.geometry.ring} + ${state.geometry.hub}` : '';
  setUiStatus('case-led-esp', reported, state.needsFirmware ? 'warning' : 'muted');
  const button = byId('case-led-save');
  button.hidden = !state.changed || !(strip || draft.geometry.fans[ch - 1].led_counts || fanLedInputDrafts.has(ch));
  button.disabled = busy || !!state.error || state.needsFirmware || !state.loaded || !deviceSession() || !channelAvailable(ch) ||
    !Number.isInteger(state.confirmed) || !state.changed;
  button.title = state.error || (busy ? 'Дочекайтеся завершення дії' : !deviceSession() ? 'Підключіть контролер' :
    !channelAvailable(ch) ? 'Канал недоступний' : !state.loaded || !Number.isInteger(state.confirmed) ? 'Зчитування кількості LED…' :
    state.needsFirmware ? 'Для збереження центру та кола потрібна прошивка з FAN_GEOMETRY' :
    `Зберегти ${state.total} LED у каналі ARGB ${padId(ch)}`);
}

function commitFanLedCounts(ch) {
  if (!fanLedInputDrafts.has(ch) || draft.geometry.strips[ch - 1]) return;
  const state = fanLedInputState(ch);
  if (state.error) { renderFanLedControls(); return; }
  fanLedInputDrafts.delete(ch);
  if (same(state.counts, draft.geometry.fans[ch - 1].led_counts)) { renderFanLedControls(); return; }
  editCase(() => {
    priorImport = null;
    const fan = draft.geometry.fans[ch - 1];
    fan.led_counts = {...state.counts};
    delete fan.led_layout;
  });
}

function saveFanLedCount() {
  const channel = caseChannel;
  commitFanLedCounts(channel);
  const state = fanLedWriteState(channel), count = state.total;
  const available = () => channelAvailable(channel) && !!draft.geometry.strips[channel - 1] === state.strip;
  if (busy || state.error || state.needsFirmware || !state.loaded || !deviceSession() || !available() ||
      !Number.isInteger(state.confirmed) || !state.changed) return;
  const detail = state.countChanged ? ' Зміна кількості LED вимкне вихід і вилучить його з активної групи.' : '';
  if (!window.confirm(`Зберегти ${count} LED для ARGB ${padId(channel)}?${detail}`)) return;
  const values = {channel, count};
  if (state.supported) values.led_counts = {...state.counts};
  workspaceAction(available, async () => {
    if (state.countChanged) {
      gpioReadback = null;
      gpioFeedback = '';
      readbacks.delete('gpio');
    }
    lightingDiagnostics = null;
    readbacks.delete('diagnostics');
    invalidateChannelReadback(channel);
    return requestLighting('channel_set', values);
  }, (result) => {
    validateChannelReadback(result, channel);
    requireReadback(result.count === count && (!values.led_counts ||
      result.led_counts?.ring === values.led_counts.ring && result.led_counts?.hub === values.led_counts.hub));
    channelDevices.set(channel, result);
    readbacks.set(`channel:${channel}`, {});
    // Saving count and topology must leave unrelated channel edits intact.
    const pending = channelDrafts.get(channel);
    if (pending?.count === count) {
      delete pending.count;
      if (!Object.keys(pending).length) channelDrafts.delete(channel);
    }
    channelSaveStatus = `Збережено · ARGB ${padId(channel)}`;
  });
}

function renderCaseReadback() {
  renderFanLedControls();
  renderSpatialGeometry();
  const port = managedSession() ? devicePort() : null;
  const emptyLayout = espLayout?.empty === true;
  const hasEdits = !!espLayout && Object.keys(layoutEdits(espLayout.layout, draft)).length > 0;
  const canSaveLayout = emptyLayout || hasEdits;
  const ledRestore = fanLedRestoreState();
  const layoutError = port ? readbacks.get('layout')?.error : null;
  const layoutMessage = caseStoreNote || (layoutError ? `Не вдалося зчитати: ${layoutError}` :
    emptyLayout && port ? 'Макет ще не збережений у контролері. Натисніть «Зберегти в ESP», щоб створити його з поточного макета.' :
    hasEdits ? (port ? 'Є зміни' : 'Потрібен USB або сполучене LAN') : port ? layoutNote ||
      (!espLayout && readbacks.get('layout')?.pending ? 'Оновлення…' : '') : '');
  setUiStatus('case-source', layoutMessage, caseStoreNote || layoutError ? 'error' : emptyLayout ? 'muted' : hasEdits ? 'warning' :
    ['Збережено', 'Відновлено'].includes(layoutNote) ? 'success' : layoutNote ? 'warning' : 'muted',
    canSaveLayout && port && layoutReadyRevision !== espLayout.revision ? 'Зчитайте макет перед збереженням' : '');
  byId('case-use-esp').hidden = !port || !espLayout || emptyLayout || !(hasEdits || ledRestore.changed);
  byId('case-use-esp').disabled = busy || emptyLayout || !ledRestore.ready;
  byId('case-use-esp').title = !ledRestore.ready ? 'Зчитування кількості LED…' : 'Відновити макет і кількість LED з ESP';
  byId('case-save-esp').disabled = busy || !port || !canSaveLayout || espLayout.revision !== layoutReadyRevision;
  byId('case-previous').disabled = busy || !(priorImport ?? priorCase);
  byId('case-save-esp').title = busy ? 'Дочекайтеся завершення дії' : !port ? 'Для збереження макета підключіть USB або сполучене LAN' :
    !canSaveLayout ? 'Немає змін для збереження' : espLayout.revision !== layoutReadyRevision ? 'Спочатку зчитайте макет' :
      emptyLayout ? 'Створити макет у контролері з поточного макета' : 'Зберегти макет в ESP';
  byId('case-previous').title = priorImport ?? priorCase ? 'Відновити попередню версію макета' : 'Немає попередньої версії';
  const channel = liveChannels().find((row) => row.channel === caseChannel && row.available);
  const online = !!channel && !!deviceSession() && !!(draft.argb_mask & 1 << (caseChannel - 1));
  const liveEffect = online && effectLabels[channel.effect] ? effectLabels[channel.effect] : 'режим невідомий';
  const count = online ? stripPreviewReadback(caseChannel)?.count : null;
  setUiStatus('case-effect-readback', online ? `${liveEffect}${Number.isInteger(count) ? ` · ${count} LED` : ''}` : '', channel?.on ? 'success' : 'muted');
  const effect = byId('case-effect').value;
  const family = sceneFamily(effect);
  const reactive = family === 'reactive', audio = family === 'audio';
  const usbOnlyEffect = !managedSession() && (reactive || audio || effect === 'studio');
  const canApply = !usbOnlyEffect && (Object.hasOwn(localEffects, effect) || !!family);
  for (const option of byId('case-effect').options) {
    if (['sensors', 'temperature', 'audio', 'studio'].includes(option.value)) option.disabled = !managedSession();
  }
  const studio = effect === 'studio';
  byId('case-static-controls').hidden = effect !== 'static';
  byId('case-effect-bright').disabled = effect !== 'static';
  byId('case-native-controls').hidden = !family;
  for (const k of nativeKeys) byId(`case-native-${k}`).disabled = !family || (audio && ['speed', 'direction'].includes(k));
  byId('case-reactive-controls').hidden = !reactive;
  const temperature = effect === 'temperature';
  byId('case-temperature-controls').hidden = !temperature;
  for (const node of document.querySelectorAll('[data-reactive-general]')) node.hidden = temperature;
  for (const key of ['low', 'high']) byId(`case-temperature-${key}`).disabled = !temperature;
  byId('case-audio-controls').hidden = !audio;
  byId('case-effect-form').querySelector('.case-scope').hidden = reactive || audio;
  for (const key of ['low', 'high']) byId(`case-reactive-${key}`).disabled = !reactive || temperature;
  byId('case-audio-gain').disabled = !audio;
  const scene = sceneReadbacks.get(`${family}:${caseChannel}`);
  byId('case-scene-storage').hidden = !family || !!usbOnlyEffect;
  byId('case-scene-read').disabled = !online || busy;
  byId('case-scene-save').disabled = !online || busy || !scene || !same(scene.scene, sceneDraft(effect));
  byId('case-scene-save').title = !online ? 'Підключіть доступний канал' : !scene ? 'Зчитайте сцену перед збереженням' :
    !same(scene.scene, sceneDraft(effect)) ? 'Спочатку застосуйте зміни' : 'Зберегти сцену й автозапуск';
  byId('case-reactive-refresh').disabled = !port || busy;
  byId('case-reactive-bind').disabled = !port || busy || !inputReadback;
  for (const action of ['start', 'stop', 'refresh']) byId(`case-audio-${action}`).disabled = !port || busy;
  setUiStatus('case-audio-input-status', inputReadback?.error || (inputReadback?.capturing ? 'Звук підключено' :
    inputReadback?.consent ? 'Зупинено' : ''), inputReadback?.error ? 'error' : inputReadback?.capturing ? 'success' : 'muted');
  byId('case-identify').disabled = !online || busy || !channelAvailable(caseChannel);
  byId('case-calibrate').disabled = !online || busy || !channelAvailable(caseChannel);
  setText('case-identify', `Блимнути ARGB ${padId(caseChannel)}`);
  setText('case-calibrate', activeCalibration() ? 'Зупинити калібрування LED' : 'Калібрування LED');
  byId('case-apply-effect').disabled = !online || busy || !canApply || !channelAvailable(caseChannel) ||
    (temperature && !temperatureSourceReady());
  byId('case-apply-effect').hidden = studio;
  renderRgb(studio, online);
  const group = draft.groups[caseGroup];
  const hasGroupReadback = !!deviceSession() && !!group && confirmedGroup?.slot === caseGroup + 1;
  const spatialUpgrade = group?.layout >= 25 && spatialBase()?.version === 1;
  byId('case-group-use').hidden = !hasGroupReadback || (groupSettingsMatch(confirmedGroup.value, group, draft.positions) &&
    confirmedGroup.value.group.boot === group.boot);
  byId('case-group-use').disabled = busy;
  for (const action of ['apply', 'start', 'stop', 'save']) byId(`case-group-${action}`).disabled = busy || !deviceSession() || !group ||
    (action === 'apply' && (spatialUpgrade || !group.channels.length || !group.channels.every(channelAvailable))) ||
    (['start', 'stop', 'save'].includes(action) && !hasGroupReadback) ||
    (action === 'start' && !confirmedGroup?.value.group.channels.length) ||
    (action === 'save' && (!group.channels.length || !groupMatches(confirmedGroup?.value, group, draft.positions)));
  const targetReason = !deviceSession() ? 'Підключіть контролер' : !caseChannelShown(caseChannel) ?
    'Покажіть зону у вкладці «Канали ARGB»' : !channelAvailable(caseChannel) ? 'Канал недоступний' : '';
  byId('case-identify').title = targetReason || `Блимнути ARGB ${padId(caseChannel)}`;
  byId('case-calibrate').title = targetReason || 'Показати порядок LED; автоматична зупинка через 60 с';
  byId('case-apply-effect').title = usbOnlyEffect ? 'Для цього ефекту підключіть USB або сполучене LAN' : targetReason ||
    (!canApply && !studio ? 'Цей режим недоступний у Light' : 'Застосувати вибраний ефект');
  setUiStatus('case-action-status', caseNote === 'Калібрування' && !activeCalibration() ? '' : caseNote,
    'success', `ARGB ${padId(caseChannel)}`);
  const groupReadError = group ? readbacks.get(`group:${caseGroup + 1}`)?.error : null;
  const groupConfigured = !!group && (!!group.channels.length || (hasGroupReadback && !!confirmedGroup.value.group.channels.length));
  const groupChanged = hasGroupReadback && groupConfigured && (!groupMatches(confirmedGroup.value, group, draft.positions) ||
    confirmedGroup.value.group.boot !== group.boot);
  const groupUnavailable = !!group && group.channels.some(ch => !channelAvailable(ch));
  const groupMessage = groupReadError ? `Не вдалося зчитати: ${groupReadError}` : !group ? '' :
    !deviceSession() ? 'Підключіть контролер' : spatialUpgrade ? spatialUpgradeMessage : !groupConfigured ? '' : groupUnavailable ? 'Перевірте канали' :
    groupChanged ? (group.layout >= 25 && groupSettingsMatch(confirmedGroup.value, group, draft.positions) &&
      !window.LightSpatial3D.matches(confirmedGroup.value.spatial3d, spatialDraft(group.channels)) ?
      'XYZ відрізняється від макета; застосуйте групу для запису' : 'Є зміни') : hasGroupReadback ? caseGroupNote ||
      (confirmedGroup.value.active_mask ? 'Працює' : 'Зупинено') : 'Оновлення…';
  setUiStatus('case-group-note', groupMessage, groupReadError ? 'error' : !deviceSession() || spatialUpgrade || groupUnavailable || groupChanged ?
    'warning' : ['Працює', 'Застосовано', 'Збережено'].includes(groupMessage) ? 'success' : 'muted');
  for (const item of byId('case-order').querySelectorAll('[data-order-channel]')) {
    const ch = Number(item.dataset.orderChannel);
    const active = hasGroupReadback && !!(confirmedGroup.value.active_mask & 1 << (ch - 1));
    const available = !deviceSession() || channelAvailable(ch);
    item.dataset.active = String(active);
    item.dataset.available = String(available);
    const memberChip = item.querySelector('.case-member-chip');
    memberChip.title = `${zoneTitle(ch)} · ${!available ? 'Недоступний' : active ? 'Працює' : 'Зупинено'}`;
    memberChip.setAttribute('aria-label', memberChip.title);
  }
  for (const action of ['apply', 'start', 'stop', 'save']) byId(`case-group-${action}`).title = busy ?
    'Дочекайтеся завершення дії' : !deviceSession() ? 'Підключіть контролер' :
    action === 'apply' && spatialUpgrade ? spatialUpgradeMessage :
    action === 'apply' && !group?.channels.length ? 'Спочатку додайте канал' :
    action === 'apply' && groupUnavailable ? 'Перевірте позначені канали' :
    ['start', 'stop', 'save'].includes(action) && !hasGroupReadback ? 'Дочекайтеся стану групи' :
    action === 'save' && groupChanged && !groupMatches(confirmedGroup?.value, group, draft.positions) ? 'Спочатку застосуйте зміни' :
    ({apply: 'Застосувати налаштування групи', start: 'Запустити збережену в контролері групу',
      stop: 'Зупинити поточну групу', save: 'Зберегти групу й автозапуск'})[action];
  const channelReadError = readbacks.get(`channel:${caseChannel}`)?.error;
  const sceneChanged = !!scene && (!same(scene.scene, sceneDraft(effect)) || scene.boot !== byId('case-scene-boot').checked);
  const missingSignal = !!scene && (reactive || audio) && scene.fresh === false && same(scene.scene, sceneDraft(effect));
  const effectProblem = usbOnlyEffect ? 'Потрібен USB або сполучене LAN' : !canApply && !studio ? 'Режим недоступний' :
    !online ? (!deviceSession() ? 'Підключіть контролер' : !caseChannelShown(caseChannel) ? 'Зона прихована' : 'Канал недоступний') :
    temperature && !temperatureSourceReady() ? 'Призначте датчик температури у °C' : missingSignal ? 'Немає сигналу' : '';
  const sceneMessage = effectNote || (sceneChanged ? 'Є зміни' : '');
  setUiStatus('case-effect-note', channelReadError ? `Не вдалося зчитати: ${channelReadError}` : effectProblem || sceneMessage,
    channelReadError ? 'error' : effectProblem || sceneMessage === 'Є зміни' ? 'warning' : 'success',
    missingSignal ? reactive ? 'Перевірте призначення датчика та свіжі показники' : 'Увімкніть захоплення звуку ПК' : '');
}

function bindCaseEffects() {
  for (const input of document.querySelectorAll('[data-brightness-byte]')) {
    setBrightness(input.id, Number(input.dataset.brightnessByte));
    input.addEventListener('input', () => showBrightnessPercent(input.id));
  }
  setOptions('case-effect', [...Object.entries(localEffects).map(([key, [label]]) => [key, label]),
    ...nativeModes.map((label, i) => [`native:${i + 1}`, label]), ['sensors', 'За показниками датчиків'],
    ['temperature', 'За температурою'], ['audio', 'За звуком'], ['studio', 'Власний ефект (Studio)']]);
  setOptions('case-reactive-slot', Array.from({length: 8}, (_, i) => [String(i + 1), `Слот ${i + 1}`]));
  caseDraftFor(caseChannel);
  for (const id of ['case-effect', 'case-effect-color', 'case-effect-bright', ...nativeKeys.map((key) => `case-native-${key}`),
    ...inputDraftIds]) byId(id).addEventListener('input', () => {
    rememberSceneDraft();
    if (id === 'case-effect') byId('case-scene-boot').checked =
      sceneReadbacks.get(`${sceneFamily(byId(id).value)}:${caseChannel}`)?.boot ?? false;
    if (id === 'case-reactive-slot' || id === 'case-effect') showSensorChoices();
    effectNote = '';
    renderCaseReadback();
    restartCasePreview();
  });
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
  byId('rgb-permissions-form').addEventListener('submit', saveRgbPermissions);
  for (const key of ['sdk', 'e131']) byId(`rgb-${key}-enabled`).addEventListener('change', () => {
    rgbPermissionsDirty = true;
    rgbPermissionsNote = '';
    renderRgbPermissions();
  });
  byId('case-group-form').addEventListener('input', restartCasePreview);
  previewMotion.addEventListener('change', restartCasePreview);
  document.addEventListener('visibilitychange', restartCasePreview);
  byId('case-effect-form').addEventListener('submit', applyCaseEffect);
  byId('case-scene-read').addEventListener('click', () => sceneStorage('get'));
  byId('case-scene-save').addEventListener('click', () => sceneStorage('save'));
  byId('case-scene-boot').addEventListener('change', () => { effectNote = ''; renderCaseReadback(); });
  for (const id of ['case-reactive-refresh', 'case-audio-refresh'])
    byId(id).addEventListener('click', () => inputAction('status', {}));
  byId('case-reactive-bind').addEventListener('click', () => inputAction('slot', {
    slot: Number(byId('case-reactive-slot').value), source: byId('case-reactive-source').value}));
  byId('case-audio-start').addEventListener('click', () => inputAction('capture', {consent: true}));
  byId('case-audio-stop').addEventListener('click', () => inputAction('capture', {consent: false}));
  byId('case-group-form').addEventListener('submit', (event) => { event.preventDefault(); groupTask('group_set'); });
  byId('case-use-esp').addEventListener('click', useEspLayout);
  byId('case-group-use').addEventListener('click', useEspGroup);
  byId('case-spatial-read').addEventListener('click', () => spatialTask(false));
  byId('case-spatial-write').addEventListener('click', () => spatialTask(true));
  byId('case-save-esp').addEventListener('click', saveEspLayout);
  byId('case-identify').addEventListener('click', () => overlayAction(false));
  byId('case-calibrate').addEventListener('click', () => overlayAction(true));
  for (const [button, action] of [['start', 'start'], ['stop', 'stop'], ['save', 'save']]) {
    byId(`case-group-${button}`).addEventListener('click', () => groupTask(`group_${action}`));
  }
}

function navigationChanged() {
  if (!paneOpen('lighting-workspace', 'lighting-control')) case3DViewer?.cancelDrag();
  if (!wifiTabOpen()) byId('wifi-password').value = '';
  if (!paneOpen('controller-workspace', 'settings-mqtt')) byId('mqtt-auth-form').reset();
  autoSelectionChanged();
  drawSensorGraph();
}

function bindMainNavigation() {
  const buttons = [...document.querySelectorAll('.side-nav button')];
  const destination = (button) => button.dataset.pane || button.dataset.workspace;
  const show = (id, notify = true) => {
    const selected = buttons.find((button) => destination(button) === id);
    if (!selected) return;
    for (const button of buttons) {
      const active = button === selected;
      byId(destination(button)).hidden = !active;
      button.setAttribute('aria-pressed', active);
    }
    byId('lighting-workspace').hidden = !selected.dataset.pane;
    if (notify) navigationChanged();
  };
  for (const button of buttons) button.addEventListener('click', () => show(destination(button)));
  return show;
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
  setUiStatus('sensor-graph-note', persistent ? graphError || (diskGraph ?
    diskGraph.truncated ? 'Найновіші записи' : '' : 'Завантаження…') : '',
    graphError ? 'error' : 'muted');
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
  const enabled = ['Ready', 'Running'].includes(host.logon);
  const installed = ['Ready', 'Running'].includes(host.helper_task);
  const labels = {mismatch: 'Інша конфігурація', missing_exe: 'EXE не знайдено', source_only: 'Потрібен EXE',
    arguments_changed: 'Оновіть автозапуск', Disabled: 'Вимкнено', disabled: 'Вимкнено'};
  setUiStatus('windows-host-logon', enabled ? 'Увімкнено' : host.logon === 'not_configured' ? 'Вимкнено' :
    labels[host.logon] || 'Стан невідомий', enabled ? 'success' : ['mismatch', 'missing_exe', 'source_only', 'arguments_changed'].includes(host.logon) ? 'warning' : 'muted',
    hostStateLabels[host.logon] || '');
  setUiStatus('windows-host-helper', installed ? 'Встановлено' : host.helper_task === 'not_configured' ? 'Не встановлено' :
    labels[host.helper_task] || 'Стан невідомий', installed ? 'success' : ['mismatch', 'missing_exe', 'source_only'].includes(host.helper_task) ? 'warning' : 'muted',
    hostStateLabels[host.helper_task] || '');
  const failure = hostError || host.error;
  setUiStatus('windows-host-feedback', failure || (host.pending ? 'Перевіряємо…' :
    host.receipt === 'uac_requested' ? 'Підтвердьте UAC, потім перевірте стан' :
      host.receipt === 'test_requested' ? 'Запуск запитано' : ''), failure ? 'error' : host.receipt === 'uac_requested' ? 'warning' : 'muted');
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
let firmwareHealthReads = 0;
let firmwareHealthReadAt = 0;
let firmwareMessage = '';
const firmwareMaxImage = 0x140000;


function renderFirmware() {
  const status = snapshot?.firmware;
  const unavailable = !controllerAddressKnown() || status?.active === true;
  const identity = unavailable ? null : firmwareIdentity;
  const versionError = readbacks.get('version')?.error;
  byId('controller-summary').hidden = unavailable;
  setText('controller-summary', `Програма: ${snapshot?.updates?.windows?.current || unknown} · ` +
    (identity ? `Прошивка: ${identity.version}${identity.release === null ? '' : ` · OTA: ${identity.release}`}` : versionError || 'Зчитування…'));
  setUiStatus('firmware-version', identity ? `Версія ${identity.version}${identity.release === null ? '' : ` · Випуск ${identity.release}`}` :
    status?.active ? 'Оновлення…' : versionError || (!managedSession() ? 'Підключіть USB або сполучене LAN' : 'Зчитування…'), versionError ? 'error' : 'muted',
    identity ? [identity.target, identity.usb, identity.serial && `SERIAL ${identity.serial}`].filter(Boolean).join(' · ') : '');
  const health = identity ? identity.boot_health || (identity.target === 'ESP32C6_LIGHT' ? {state: 'unsupported'} : null) :
    status?.active || status?.phase === 'failed' ? status?.boot_health : null;
  const healthText = {checking: 'Перевіряємо запуск прошивки…', healthy: 'Запуск підтверджено · самоперевірку пройдено',
    failed: 'Самоперевірку запуску не пройдено', unsupported: 'Ця прошивка не надає підтвердження самоперевірки.'};
  const healthReasons = {LOCAL_INIT: 'Не вдалося ініціалізувати локальні налаштування або виходи.',
    PARTITIONS: 'Розділи прошивки не відповідають підтримуваній конфігурації.', OTA_STATE: 'Стан завантаження не підтверджено.',
    IDENTITY: 'Не вдалося перевірити ідентифікатор збірки.', WATCHDOG: 'Не вдалося запустити контроль часу перевірки.',
    CONFIRM: 'Завантажувач не підтвердив нову прошивку.', TIMEOUT: 'Час перевірки запуску вичерпано.',
    ROLLBACK_DISABLED: 'Завантажувач не підтримує підтвердження цього запуску.'};
  const healthDetail = health?.state === 'failed' ? healthReasons[health.reason] || 'Запуск потребує перевірки.' :
    health?.state === 'healthy' ? (health.rollback ? 'Попередня прошивка доступна для відновлення.' : 'Попередньої перевіреної прошивки для повернення немає.') : '';
  const healthTimedOut = identity && health?.state === 'checking' && firmwareHealthReads >= 20;
  setUiStatus('firmware-boot-health', healthTimedOut ? 'Підтвердження запуску не отримано за час очікування.' : healthText[health?.state] || '',
    healthTimedOut ? 'warning' : health?.state === 'healthy' ? 'success' : health?.state === 'failed' ? 'error' : 'muted', healthDetail);
  const compatibility = unavailable ? null : firmwareCompatibility;
  const target = compatibility?.supported && compatibility.manual ? compatibility : null;
  byId('firmware-usb-form').hidden = !target;
  const file = byId('firmware-file').files[0];
  const ready = !busy && target && file && file.size >= 1024 && file.size <= firmwareMaxImage &&
    /^[0-9a-f]{64}$/i.test(byId('firmware-sha').value) && byId('firmware-confirm').checked;
  byId('firmware-write').disabled = !ready || !!lanSession();
  byId('firmware-ota').disabled = !ready || !target?.local_ota_ready;
  const otaDetail = target?.secure_ota_ready ? 'Сполучене LAN: з’єднання зберігається до підтвердження запису.' :
    target?.local_ota_ready ? 'Для цього режиму LAN-оновлення залиште USB підключеним.' :
    target?.ota_reason || 'Для LAN потрібна сумісна прошивка й налаштований Wi-Fi.';
  byId('firmware-ota').title = otaDetail;
  setUiStatus('firmware-ota-reason', target && !target.local_ota_ready ? 'LAN недоступна · використайте USB' : '', 'warning', otaDetail);
  const compatibilityError = readbacks.get('compatibility')?.error;
  const inspected = compatibility?.supported ? `${compatibility.port} · ${compatibility.variant === 'uart' ? 'USB–UART' : 'Native USB'} · ${compatibility.slot}` : '';
  setUiStatus('firmware-inspection', compatibility?.supported ? (target ? 'Сумісність підтверджено' : 'Потрібен COM-порт') :
    compatibility?.supported === false ? `Оновлення недоступне: ${compatibility.reason}` : status?.active ? 'Оновлення…' : compatibilityError ||
      (!managedSession() ? 'Підключіть USB або сполучене LAN' : 'Перевіряємо сумісність…'),
    compatibility?.supported && target ? 'success' : compatibilityError || compatibility?.supported === false ? 'error' : 'muted', inspected);
  const phases = {arm: 'Підготовка LAN…', upload: 'Передавання образу…', bootloader: 'Очікуємо завантажувач…', partition: 'Перевірка розділів…',
    write: 'Запис прошивки…', verify: 'Перевірка запису…', reconnect: 'Підключення й перевірка…',
    boot_wait: 'Очікуємо завершення запуску перед відкриттям USB…', boot_check: 'Перевірка запуску прошивки…'};
  const progress = status?.active ? (phases[status.phase] ?? 'Оновлення…') : status?.phase === 'complete' ?
    `Оновлено · версія ${status.version}${status.boot_health?.state === 'healthy' ? ' · запуск підтверджено' : ''}` :
    status?.phase === 'failed' ? status.error || 'Не вдалося оновити' : '';
  setUiStatus('firmware-progress', firmwareMessage || progress, firmwareMessage || status?.phase === 'failed' ? 'error' :
    status?.phase === 'complete' ? 'success' : 'muted', status?.active ? 'Збережіть живлення й з’єднання до завершення перевірки.' :
      status?.phase === 'complete' ? `${status.port} · Випуск ${status.release}` : '');
}

async function firmwareAction(action) {
  if (busy) return;
  const session = managedSession();
  busy = true;
  firmwareMessage = '';
  render();
  try {
    await drainReads();
    requireReadback(managedSession() === session, 'Контролер більше недоступний.');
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
let windowsReleaseTone = 'muted';
let windowsReleaseVersion = null;
let windowsRestartUntil = 0;


function renderReleases() {
  const windows = snapshot?.updates?.windows;
  const candidate = windows?.state === 'ready' && windows.version;
  const restarting = ['preparing', 'staged', 'restarting'].includes(windows?.restart);
  if (windows?.current && windows.current === windowsReleaseVersion) {
    windowsReleaseVersion = null;
    windowsRestartUntil = 0;
    windowsReleaseFeedback = `Оновлено до ${windows.current}`;
    windowsReleaseTone = 'success';
  } else if (windows?.restart === 'failed') {
    windowsRestartUntil = 0;
  } else if (windowsRestartUntil && Date.now() >= windowsRestartUntil) {
    windowsRestartUntil = 0;
    windowsReleaseFeedback = 'Новий запуск не підтверджено';
    windowsReleaseTone = 'error';
  }
  const windowsRestartPending = windowsRestartUntil > 0;
  byId('windows-release-check').disabled = busy || !windows || windows.state === 'unsupported' || windows.state === 'checking' || restarting || windowsRestartPending;
  const windowsNote = windows?.error || windowsReleaseFeedback || (restarting || windowsRestartPending ? 'Перезапускаємо Light…' :
    candidate ? `Доступна версія ${windows.version}` : ({checking: 'Перевіряємо…', none: 'Актуальна',
      unavailable: 'Не вдалося перевірити', unsupported: 'Автооновлення недоступне'}[windows?.state] ?? ''));
  const windowsTone = windows?.error ? 'error' : windowsReleaseFeedback ? windowsReleaseTone :
    windows?.state === 'unavailable' ? 'warning' : candidate || windows?.state === 'none' ? 'success' : 'muted';
  const windowsDetail = candidate ? 'Сумісний випуск перевірено й завантажено.' : windows?.state === 'unsupported' ?
    'Потрібен портативний EXE для Windows x64.' : windows?.state === 'unavailable' ? 'GitHub недоступний або випуск не пройшов перевірку.' : '';
  setUiStatus('windows-release-state', windows?.current ? `Версія ${windows.current}${windowsNote ? ` · ${windowsNote}` : ''}` : windowsNote, windowsTone, windowsDetail);
  byId('windows-update-banner').hidden = !(candidate || restarting || windowsRestartPending || windows?.error || windowsReleaseFeedback);
  setText('windows-update-banner-message', windowsNote);
  byId('windows-update-install').hidden = !candidate || restarting || windowsRestartPending;
  byId('windows-update-install').disabled = !candidate || busy || restarting || windowsRestartPending || !!snapshot?.firmware?.active;

  const firmware = snapshot?.updates?.firmware;
  byId('firmware-release-check').disabled = busy || !managedSession() || !firmware || ['checking', 'waiting', 'unsupported'].includes(firmware.state) || restarting || windowsRestartPending;
  const ready = controllerAddressKnown() && !snapshot?.firmware?.active && firmware?.state === 'ready';
  const firmwareNote = firmware?.error || (snapshot?.firmware?.active ? 'Оновлення…' : !managedSession() ? 'Підключіть USB або сполучене LAN' : ready ? `Доступний випуск ${firmware.version}` :
    ({waiting: 'Підключіть USB або сполучене LAN', checking: 'Перевіряємо…', none: 'Актуальна', unsupported: 'Автооновлення недоступне',
      untrusted: 'Ключ видавця не підтверджено', unavailable: 'Не вдалося перевірити'}[firmware?.state] ?? ''));
  const firmwareDetail = ready ? (firmware.ota_ready ? 'Випуск перевірено й завантажено.' : 'LAN недоступна; використайте USB.') :
    firmware?.state === 'unsupported' ? 'Контролер не підтвердив профіль Waveshare ESP32-C6-Zero.' :
      firmware?.state === 'unavailable' ? 'GitHub недоступний або випуск не пройшов перевірку.' : '';
  setUiStatus('firmware-release-state', firmwareNote, firmware?.error ? 'error' : snapshot?.firmware?.active || !managedSession() ? 'muted' :
    ['unavailable', 'untrusted', 'unsupported'].includes(firmware?.state) ? 'warning' : ready || firmware?.state === 'none' ? 'success' : 'muted', firmwareDetail);
  byId('firmware-release-usb').disabled = !ready || busy || restarting || windowsRestartPending || !!lanSession();
  byId('firmware-release-ota').disabled = !ready || busy || restarting || windowsRestartPending || !firmware?.ota_ready;
  byId('firmware-release-ota').title = firmware?.ota_ready ? '' : 'LAN недоступна; використайте USB.';
}

function bindReleases() {
  for (const component of ['windows', 'firmware']) {
    byId(`${component}-release-check`).addEventListener('click', async () => {
      if (busy) return;
      busy = true;
      renderReleases();
      try {
        await request('/api/releases/check', {component});
        await readState();
        setUiStatus(`${component}-check-feedback`, '');
      } catch (error) {
        setUiStatus(`${component}-check-feedback`, messageFor(error), 'error');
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
    windowsReleaseTone = 'muted';
    firmwareAction(async () => {
      try {
        await request('/api/releases/windows', {version: offer.version, digest: offer.digest});
        windowsReleaseVersion = offer.version;
        windowsRestartUntil = Date.now() + 180000;
      } catch (error) {
        windowsReleaseFeedback = messageFor(error);
        windowsReleaseTone = 'error';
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
    const session = managedSession();
    if (session) headers[usbSession() ? 'X-Light-USB-Session' : 'X-Light-LAN-Session'] = session;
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
  if (!session || managedSession() !== session.id) return false;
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
    if (wifiSession !== session || managedSession() !== session.id) return;
    validateWifi(data);
    const previous = networkSettings.wifi?.data;
    if (previous && previous.ip !== data.ip) {
      invalidateFirmwareCompatibility();
      invalidateReceiverReadback();
    }
    networkSettings.wifi = {port: devicePort(), data};
    networkStatus = null;
    session.error = '';
    session.legacy = false;
    if (!session.dirty) fillWifiForm(data);
  } catch (error) {
    if (wifiSession === session && managedSession() === session.id) {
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
  const port = devicePort();
  const usbId = managedSession();
  if (busy || !usbId || !networkSettings[section]) return;
  const session = wifiSession;
  busy = true;
  setText(`${section}-feedback`, '');
  render();
  try {
    await drainReads();
    requireReadback(controllerAddressKnown() && managedSession() === usbId, 'Контролер більше недоступний.');
    if (section === 'wifi') {
      requireReadback(session && wifiSession === session, 'Контролер більше недоступний.');
      invalidateFirmwareCompatibility();
      invalidateReceiverReadback();
      networkSettings.wifi = networkStatus = networkSettings.mqtt = null;
      readbacks.delete('mqtt');
      readbacks.delete('network');
      session.error = '';
    }
    const data = await request(`/api/${section}/${action}`, payload);
    accept(data);
    networkSettings[section] = {port, data};
    setUiStatus(`${section}-feedback`, 'Збережено', 'success');
  } catch (error) {
    setUiStatus(`${section}-feedback`, messageFor(error), 'error');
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
const gpioRoles = [['PWR_SW', 'Вихід'], ['PWR_LED', 'Вхід'], ['STATUS_LED', 'Індикація ESP32']];
const gpioAssignments = (pins, key) => [...pins[key], ...(pins[`pc_${key}`] ?? []), ...(pins[`status_${key}`] ?? [])];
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
  const powerReady = !!managedSession() && pins?.power_pulse === true && !pins.pending && pins.pc_effective?.[0] >= 0 && !busy && !snapshot?.firmware?.active;
  const pcState = pins?.pc_state;
  const forceMs = pins?.power_force_ms ?? 2000;
  byId('pc-power-press').disabled = !powerReady || (!!lanSession() && !['on', 'off'].includes(pcState?.state));
  byId('pc-power-force').disabled = !powerReady || ((!!pcState || forceMs === 5000) && pcState?.state !== 'on');
  byId('pc-power-force').textContent = forceMs === 5000 ? 'Примусове вимкнення · 5 с' : 'Примусове натискання · 2 с';
  const senseReady = !!managedSession() && !!pcState && pins.pc_configured?.[1] >= 0 && pins.writable;
  byId('pc-sense-form').hidden = !pcState;
  byId('pc-sense-polarity').value = pcSenseDraft ?? pcState?.polarity ?? 'none';
  byId('pc-sense-polarity').disabled = !senseReady || busy;
  byId('pc-sense-save').disabled = !senseReady || busy || pcSenseDraft === null || pcSenseDraft === pcState.polarity;
  setUiStatus('pc-sense-state', !pcState ? '' : pins.pending ? 'Очікує перезапуску' :
    {on: 'ПК увімкнено', off: 'ПК вимкнено', unknown: 'Стан ПК невідомий'}[pcState.state],
    pcState?.state === 'on' ? 'success' : 'muted');
  setUiStatus('pc-sense-feedback', pcSenseFeedback, 'success');
  let mapInvalid = false;
  for (const [index, row] of gpioRows.entries()) {
    if (row.role) {
      if (!pins?.pc_configured || (row.role === 'STATUS_LED' && !pins.status_configured)) {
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
    const allowed = row.role === 'STATUS_LED' ? pins?.status_allowed : pins?.allowed;
    const notAllowed = pin >= 0 && !allowed?.includes(pin);
    const owner = pin >= 0 ? active.indexOf(pin) : -1;
    const liveConflict = owner !== -1 && owner !== index && Math.max(index, owner) >= channelIds.length;
    mapInvalid ||= duplicate || notAllowed || liveConflict;
    if (row.readback !== pins) {
      const options = pins ? [[-1, '—'], ...(allowed ?? []).map((value) => [value, String(value)])] : [['', '—']];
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
        (!!lanSession() && liveChannels()[index]?.effect === 'external' && !snapshot.lan.stream_channels?.includes(index + 1));
      row.observed.hidden = !dirtyCount;
      row.observed.textContent = dirtyCount ? `ESP: ${observedCount}` : '';
      row.saveCount.hidden = !dirtyCount || !editable || effective === -1;
      row.saveCount.disabled = row.count.disabled || !dirtyCount || !row.count.validity.valid || countTargetChanged;
    }
    row.status.textContent = !pins ? '—' : duplicate ? 'Дубль GPIO' : notAllowed ? 'GPIO недоступний' :
      liveConflict ? 'Звільніть GPIO та перезапустіть' :
      pins.pending && configured[index] !== effective ? 'Очікує перезапуску' :
      countTargetChanged ? 'GPIO змінився; перевірте LED' : dirtyPin || dirtyCount ? 'Чернетка' :
      effective === -1 ? 'Не призначено' : row.role === 'PWR_SW' ?
        (pins.power_pulse === true ? 'Кнопка ПК готова' : 'Високий імпеданс') :
      row.role === 'PWR_LED' ? (pcState?.state === 'on' ? 'ПК увімкнено' : pcState?.state === 'off' ? 'ПК вимкнено' :
        `Рівень: ${pcState?.level ?? pins.pwr_led_level ?? 'невідомо'}`) : observedCount === 0 ? 'Задайте LED' : 'Активний';
  }
  byId('gpio-form').hidden = !mapReady;
  byId('lan-gpio-refresh').hidden = !lanSession();
  byId('lan-gpio-refresh').disabled = busy || !!autoReading;
  byId('gpio-reboot-form').hidden = !rebootReady;
  byId('gpio-save').disabled = busy || !mapReady || mapInvalid || same(draft, configured);
  byId('gpio-reboot').disabled = busy || !rebootReady || !byId('gpio-reboot-confirm').checked;
  const needsCount = countReady && pins.effective.some((pin, index) => pin !== -1 && pins.counts[index] === 0);
  const gpioError = readbacks.get('gpio')?.error;
  const note = !snapshot ? readError || 'Контролер недоступний' : !deviceSession() ? 'Підключіть контролер' :
    !readback ? gpioError || 'Зчитування…' : !pins ? 'GPIO не підтримується' : pins.pending ? 'Перезапустіть контролер' :
      {EMPTY: 'Призначте GPIO', INVALID: 'Некоректна конфігурація GPIO', UNAVAILABLE: 'Сховище GPIO недоступне'}[pins.state] ||
      (needsCount ? 'Задайте кількість LED' : '');
  const detail = pins?.pending ? 'Збережені призначення ще не застосовано.' : needsCount ? 'Вкажіть кількість LED у потрібному рядку.' : '';
  setUiStatus('gpio-state', note, gpioError || !snapshot && readError || ['INVALID', 'UNAVAILABLE'].includes(pins?.state) ? 'error' :
    pins?.pending || needsCount || pins?.state === 'EMPTY' ? 'warning' : 'muted', detail);
  const readOnly = pins && !pins.writable;
  setUiStatus('gpio-feedback', gpioFeedback || (lanSession() && !managedSession() ? 'Призначення GPIO — через USB' : readOnly ? 'Лише читання' : ''),
    gpioFeedback ? gpioFeedbackTone : readOnly ? 'warning' : 'muted', !gpioFeedback && readOnly ? 'USB-ідентичність не підтверджено.' : '');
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
    ( ['status_configured', 'status_effective', 'status_allowed'].every((key) => !Object.hasOwn(data, key)) ||
      tuple(data.status_configured, 1, -1, 30) && tuple(data.status_effective, 1, -1, 30) && Array.isArray(data.status_allowed)) &&
    (action !== 'map' || data.pending && same(gpioAssignments(data, 'configured'), payload.pins) &&
      same(gpioAssignments(data, 'effective'), gpioAssignments(previous, 'effective'))) &&
    (action !== 'count' || !data.pending && same(gpioAssignments(data, 'configured'), gpioAssignments(previous, 'configured')) &&
      same(gpioAssignments(data, 'effective'), gpioAssignments(previous, 'effective')) &&
      data.count === payload.count && data.counts[payload.channel - 1] === payload.count));
  if (data.pc_state !== undefined) validatePcState(data.pc_state);
  requireReadback(data.power_force_ms === undefined || [2000, 5000].includes(data.power_force_ms));
  gpioReadback = data;
  byId('gpio-form').reset();
  byId('gpio-reboot-form').reset();
  if (action === 'map') gpioPinDrafts.clear();
  if (action === 'count') gpioCountDrafts.delete(payload.channel - 1);
  if (action === 'count') {
    gpioFeedback = `ARGB ${payload.channel} · ${data.count} LED збережено`;
    gpioFeedbackTone = 'success';
  } else if (data.verification) {
    gpioFeedback = {applied: 'GPIO застосовано', different_device: 'Інший контролер · GPIO не підтверджено',
      unconfirmed: 'Застосування GPIO не підтверджено'}[data.verification] ?? gpioFeedback;
    gpioFeedbackTone = data.verification === 'applied' ? 'success' : 'warning';
  }
}

function validatePcState(data) {
  requireReadback(data && ['none', 'high', 'low'].includes(data.polarity) &&
    ['unknown', 'on', 'off'].includes(data.state) && [null, 0, 1].includes(data.level) &&
    (data.state === 'unknown' || data.polarity !== 'none' && data.level !== null &&
      (data.state === 'on') === (data.level === Number(data.polarity === 'high'))));
}

function savePcSense(event) {
  event.preventDefault();
  const polarity = byId('pc-sense-polarity').value, port = devicePort();
  if (byId('pc-sense-save').disabled) return;
  pcSenseFeedback = '';
  workspaceAction(() => !!managedSession() && currentGpio()?.pc_configured?.[1] >= 0,
    () => request('/api/pc/state/polarity', {polarity}), (data) => {
      requireReadback(data.supported === true && data.polarity === polarity);
      validatePcState(data);
      if (gpioReadback?.port === port) gpioReadback.pc_state = {polarity: data.polarity, state: data.state, level: data.level};
      pcSenseDraft = null;
      pcSenseFeedback = 'Збережено';
      pcStateReadAt = 0;
      readbacks.delete('pc-state');
    });
}

async function gpioAction(action, payload) {
  if (busy || !deviceSession() || (lanSession() && !managedSession() && action !== 'count')) return;
  const port = devicePort(), previous = currentGpio();
  const session = deviceSession();
  busy = true;
  gpioFeedback = '';
  gpioFeedbackTone = 'muted';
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
      gpioFeedback = 'Перезапуск запитано';
      gpioFeedbackTone = 'warning';
    } else {
      acceptGpio(data, port, action, payload, previous);
    }
  } catch (error) {
    gpioReadback = null;
    readbacks.delete('gpio');
    gpioFeedback = messageFor(error);
    gpioFeedbackTone = 'error';
  } finally {
    await readState();
    busy = false;
    render();
    readAutomatically();
  }
}

function renderWifi() {
  const session = managedSession() === wifiSession?.id ? wifiSession : null;
  const wifi = session ? networkSettings.wifi?.data : null;
  const unavailable = !snapshot ? 'Недоступно' : !session ? 'Потрібен USB або сполучене LAN' :
    session.reading || session.pending ? 'Зчитування…' : 'Не зчитано';
  setUiStatus('settings-wifi-state', session?.error || (wifi ?
    wifi.connected ? 'Підключено' : wifi.enabled ? 'Без з’єднання' : 'Вимкнено' :
    !snapshot ? 'Недоступно' : !session ? 'Потрібен USB або сполучене LAN' : session.reading || session.pending ? 'Зчитування…' : 'Не зчитано'),
    session?.error ? 'error' : wifi?.connected ? 'success' : 'muted',
    wifi?.enabled && !session?.error ? [wifi.ssid, wifi.ip].filter(Boolean).join(' · ') : '');
  const visibleNetwork = networkStatus && (session || lanSession()) ? networkStatus : wifi;
  const networkError = readbacks.get('network')?.error || (visibleNetwork && session?.legacy ? '' : session?.error);
  setUiStatus('lighting-network-status', networkError || (visibleNetwork ? wifiStatusText(visibleNetwork) : unavailable),
    networkError ? 'error' : visibleNetwork?.connected ? 'success' : 'muted');
  byId('wifi-form').hidden = !wifi;
  const settingPassword = byId('wifi-password-mode').value === 'set';
  byId('wifi-password').disabled = busy || !wifi || !settingPassword;
  byId('wifi-password').required = !byId('wifi-password').disabled;
  if (!settingPassword) byId('wifi-password').value = '';
  byId('wifi-off').disabled = busy || !wifi?.enabled;
  byId('wifi-form').querySelector('button[type="submit"]').disabled = busy;
}

const consoleEntries = [];
const consoleCommandHistory = [];
let consoleHistoryIndex = 0;
let consoleHistoryDraft = '';
let consoleSending = false;
let consoleSessionKey = null;
const consoleTimeFormat = new Intl.DateTimeFormat('uk-UA', {hour: '2-digit', minute: '2-digit', second: '2-digit'});
const consoleReadOnlyPattern = /^(?:PING|HELP\??|VERSION\?|LEDS|LEDCOUNTS|ARGBSTATE\?|STATUSLED\?|WIFI (?:CONFIG|STATUS)\?|PINCFG(?: FULL)?\?|RGBBUDGET\?|ARGBSTATUS|STRIPCFG\? [1-8])$/i;
const lanConsolePattern = /^(?:VERSION\?|LEDS|ARGBSTATE\?|PINCFG\?)$/i;

function canReadDiagnostic() {
  return !!managedSession() && !['preparing', 'staged', 'restarting'].includes(snapshot?.updates?.windows?.restart);
}

function scrollConsoleToEnd() {
  if (!byId('console-autoscroll').checked) return;
  const output = byId('console-output');
  output.scrollTop = output.scrollHeight;
}

function appendConsoleLine(kind, text) {
  const date = new Date();
  const entry = {kind, text, time: date.toISOString(), clock: consoleTimeFormat.format(date)};
  consoleEntries.push(entry);
  const row = document.createElement('div');
  row.className = `console-line console-line--${kind}`;
  const time = document.createElement('time');
  time.dateTime = entry.time;
  time.textContent = entry.clock;
  const marker = document.createElement('span');
  marker.className = 'console-marker';
  marker.textContent = kind === 'command' ? '>' : kind === 'error' ? '!' : kind === 'info' ? '·' : '‹';
  marker.setAttribute('aria-hidden', 'true');
  const content = document.createElement('span');
  content.className = 'console-line-text';
  content.textContent = text;
  row.append(time, marker, content);
  byId('console-output').append(row);
  byId('console-empty').hidden = true;
  for (const id of ['console-clear', 'console-copy', 'console-download']) byId(id).disabled = false;
  scrollConsoleToEnd();
}

function consoleTranscript() {
  return consoleEntries.map(({kind, text, time}) => `[${time}] ${kind === 'command' ? '>' : kind === 'error' ? 'ERROR' : kind === 'info' ? 'INFO' : '<'} ${text}`).join('\n') + '\n';
}

function renderDiagnosticConsole() {
  const session = managedSession();
  const ready = canReadDiagnostic();
  const disabled = busy || !ready;
  for (const button of document.querySelectorAll('[data-console-command]')) button.disabled = disabled ||
    (!!lanSession() && !lanConsolePattern.test(button.dataset.consoleCommand));
  byId('console-command').disabled = disabled;
  byId('console-send').disabled = disabled;
  const detail = readError || (snapshot?.firmware?.active ? 'Консоль призупинена на час оновлення прошивки.' :
    lanSession() ? 'LAN: VERSION?, LEDS, ARGBSTATE?, PINCFG?. Налаштування змінюються через відповідні панелі.' :
    !session ? 'Підключіть USB або сполучене LAN.' :
      !ready ? 'Консоль призупинена на час перезапуску Light.' : '');
  setUiStatus('settings-console-state', ready ? `${lanSession() ? 'LAN' : 'USB'} · ${devicePort()}` : readError ? 'Помилка зв’язку' :
    snapshot?.firmware?.active || session ? 'Консоль призупинена' : 'Контролер не підключено',
    readError ? 'error' : ready ? 'success' : 'muted', detail);
  setText('console-run-state', consoleSending ? 'Очікуємо відповідь…' : busy ? 'Контролер зайнятий' : '');
  byId('console-run-state').parentElement.hidden = !consoleSending && !busy;
  byId('console-output').setAttribute('aria-busy', String(consoleSending));
  const key = session ? `${lanSession() ? 'lan' : 'usb'}:${session}` : snapshot ? (snapshot.firmware?.active ? 'maintenance' : 'offline') : null;
  if (key !== consoleSessionKey && key !== null) {
    consoleSessionKey = key;
    appendConsoleLine('info', session ? `${lanSession() ? 'LAN' : 'USB'} підключено: ${devicePort()}.` : detail || 'Контролер відключено.');
  }
  const empty = !consoleEntries.length;
  byId('console-empty').hidden = !empty || ready;
  setText('console-empty', ready ? 'Введіть команду або оберіть запит.' : detail || 'Підключіть USB або сполучене LAN.');
  for (const id of ['console-clear', 'console-copy', 'console-download']) byId(id).disabled = empty;

}

async function sendConsoleCommand(rawCommand) {
  if (busy || !canReadDiagnostic()) return;
  const command = lanSession() ? rawCommand.trim().toUpperCase() : rawCommand.trim();
  if (!command) return;
  if (!/^[\x20-\x7e]{1,192}$/.test(command)) {
    setUiStatus('diagnostic-result', 'Команда: один ASCII-рядок, до 192 символів.', 'error');
    return;
  }
  if (lanSession() && !lanConsolePattern.test(command)) {
    setUiStatus('diagnostic-result', 'Через LAN консоль підтримує лише перелічені запити стану.', 'error');
    return;
  }
  const readOnly = consoleReadOnlyPattern.test(command.replace(/ +/g, ' '));
  if (!readOnly && !window.confirm(`Виконати «${command}»? Команда може змінити налаштування або стан контролера.`)) return;
  const session = managedSession();
  const input = byId('console-command');
  if (consoleCommandHistory.at(-1) !== command) consoleCommandHistory.push(command);
  consoleHistoryIndex = consoleCommandHistory.length;
  consoleHistoryDraft = '';
  input.value = '';
  setUiStatus('diagnostic-result', '');
  appendConsoleLine('command', command);
  consoleSending = true;
  busy = true;
  render();
  try {
    await drainReads();
    requireReadback(managedSession() === session && canReadDiagnostic(), 'Сесію змінено; команду не надіслано.');
    const data = await request('/api/diagnostics/command', {command, confirm: true});
    requireReadback(managedSession() === session, 'Сесію змінено; результат не підтверджено.');
    requireReadback(Array.isArray(data?.lines) && data.lines.every(line => typeof line === 'string'), 'Некоректна відповідь консолі.');
    if (!data.lines.length) appendConsoleLine('info', 'Контролер повернув порожню відповідь.');
    for (const line of data.lines) appendConsoleLine(/^(?:ERR(?:OR)?|FAIL)(?:\b|:)/i.test(line) ? 'error' : 'response', line);
    if (!readOnly) readbacks.clear();
    else readbacks.delete('diagnostics');
  } catch (error) {
    appendConsoleLine('error', messageFor(error));
  } finally {
    await readState();
    consoleSending = false;
    busy = false;
    render();
    readAutomatically();
    if (paneOpen('controller-workspace', 'settings-console') && !input.disabled) input.focus({preventScroll: true});
  }
}

function navigateConsoleHistory(direction) {
  if (!consoleCommandHistory.length) return;
  const input = byId('console-command');
  if (consoleHistoryIndex === consoleCommandHistory.length) consoleHistoryDraft = input.value;
  consoleHistoryIndex = Math.max(0, Math.min(consoleCommandHistory.length, consoleHistoryIndex + direction));
  input.value = consoleHistoryIndex === consoleCommandHistory.length ? consoleHistoryDraft : consoleCommandHistory[consoleHistoryIndex];
  input.setSelectionRange(input.value.length, input.value.length);
}

function clearConsoleOutput() {
  consoleEntries.length = 0;
  byId('console-output').replaceChildren();
  setUiStatus('diagnostic-result', '');
  renderDiagnosticConsole();
}

async function copyConsoleTranscript() {
  if (!consoleEntries.length) return;
  const text = consoleTranscript();
  try {
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(text);
    else {
      const field = document.createElement('textarea');
      field.value = text;
      field.setAttribute('aria-hidden', 'true');
      field.style.cssText = 'position:fixed;left:-9999px;top:0';
      document.body.append(field);
      field.select();
      const copied = document.execCommand('copy');
      field.remove();
      if (!copied) throw new Error('Буфер обміну недоступний.');
    }
    setUiStatus('diagnostic-result', 'Історію скопійовано.', 'success');
  } catch (error) {
    setUiStatus('diagnostic-result', 'Не вдалося скопіювати. Збережіть історію у .txt.', 'error', messageFor(error));
  }
}

function downloadConsoleTranscript() {
  if (!consoleEntries.length) return;
  const url = URL.createObjectURL(new Blob([consoleTranscript()], {type: 'text/plain;charset=utf-8'}));
  const link = document.createElement('a');
  link.href = url;
  link.download = `light-console-${new Date().toISOString().replace(/[:.]/g, '-')}.txt`;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function bindDiagnosticConsole() {
  byId('console-command-form').addEventListener('submit', (event) => {
    event.preventDefault();
    sendConsoleCommand(byId('console-command').value);
  });
  for (const button of document.querySelectorAll('[data-console-command]')) {
    button.addEventListener('click', () => sendConsoleCommand(button.dataset.consoleCommand));
  }
  const input = byId('console-command');
  input.addEventListener('keydown', (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey || !['ArrowUp', 'ArrowDown'].includes(event.key)) return;
    event.preventDefault();
    navigateConsoleHistory(event.key === 'ArrowUp' ? -1 : 1);
  });
  input.addEventListener('input', () => {
    consoleHistoryIndex = consoleCommandHistory.length;
    consoleHistoryDraft = input.value;
  });
  byId('console-autoscroll').addEventListener('change', scrollConsoleToEnd);
  byId('console-clear').addEventListener('click', clearConsoleOutput);
  byId('console-copy').addEventListener('click', copyConsoleTranscript);
  byId('console-download').addEventListener('click', downloadConsoleTranscript);
}


function renderSettings() {
  const connected = controllerAddressKnown();
  setUiStatus('settings-firmware-port', connected ? `${lanSession() ? 'LAN' : 'USB'} · ${devicePort()}` : 'Підключіть USB або сполучене LAN', connected ? 'muted' : 'warning');
  renderFirmware();
  renderReleases();
  renderWindowsHost();
  renderGpio();
  renderWifi();
  const mqtt = managedSession() ? networkSettings.mqtt?.data : null;
  byId('mqtt-controls').hidden = !mqtt;
  byId('mqtt-auth-off').disabled = busy || !mqtt?.auth;
  byId('mqtt-discovery').disabled = busy || !mqtt;
  byId('mqtt-enabled').disabled = busy || !mqtt?.broker;
  for (const id of ['mqtt-broker-form', 'mqtt-auth-form']) byId(id).querySelector('button[type="submit"]').disabled = busy;
  setText('mqtt-discovery', `${mqtt?.discovery ? 'Вимкнути' : 'Увімкнути'} виявлення Home Assistant`);
  setText('mqtt-enabled', `${mqtt?.enabled ? 'Вимкнути' : 'Увімкнути'} MQTT`);
  const mqttError = readbacks.get('mqtt')?.error;
  setUiStatus('settings-mqtt-state', mqttError || (mqtt ? mqtt.connected ? 'Підключено' :
    !mqtt.broker ? 'Не налаштовано' : mqtt.enabled ? 'Без з’єднання' : 'Вимкнено' :
    !managedSession() ? 'Потрібен USB або сполучене LAN' : 'Зчитування…'),
    mqttError ? 'error' : mqtt?.connected ? 'success' : 'muted');
  byId('mqtt-meta').hidden = !mqtt;
  setText('mqtt-topic', mqtt?.topic || '—');
  setText('mqtt-auth-state', mqtt?.auth ? 'Задано' : 'Без пароля');
  setText('mqtt-discovery-state', mqtt?.discovery ? 'Увімкнено' : 'Вимкнено');
  renderDiagnosticConsole();
  drawSensorGraph();
}

function bindGpio() {
  byId('pc-sense-polarity').addEventListener('change', (event) => {
    pcSenseDraft = event.target.value;
    pcSenseFeedback = '';
    renderGpio();
  });
  byId('pc-sense-form').addEventListener('submit', savePcSense);
  for (const action of ['press', 'force']) {
    byId(`pc-power-${action}`).addEventListener('click', async () => {
      if (busy || !managedSession() || byId(`pc-power-${action}`).disabled) return;
      const milliseconds = action === 'force' ? currentGpio()?.power_force_ms ?? 2000 : 500;
      const text = action === 'force' && milliseconds === 5000 ? 'Примусово вимкнути ПК утриманням кнопки протягом 5 секунд?' :
        action === 'force' ? 'Подати 2-секундний імпульс? ПК може примусово вимкнутися.' : 'Подати 0,5-секундний імпульс кнопки ПК?';
      if (!window.confirm(text)) return;
      busy = true;
      renderGpio();
      try {
        const data = await request('/api/pc-power', {action, confirm: true});
        requireReadback(data.accepted === true && data.milliseconds === milliseconds);
        setUiStatus('pc-power-status', data.pulsed === false ? 'ПК уже в запитаному стані' : 'Імпульс надіслано', 'success',
          currentGpio()?.pc_state ? '' : 'Стан живлення ПК не підтверджено.');
      } catch (error) {
        setUiStatus('pc-power-status', messageFor(error), 'error');
      } finally {
        busy = false;
        pcStateReadAt = 0;
        readbacks.delete('pc-state');
        renderGpio();
        readAutomatically();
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

function bindSettings(showMain) {
  bindDiagnosticConsole();
  bindFirmware();
  bindReleases();
  bindGpio();
  const showController = bindNavigation('controller', navigationChanged);
  const openController = (pane) => {
    const network = ['settings-wifi', 'settings-lan'].includes(pane);
    const destination = network ? 'settings-network' : pane;
    showMain('controller-workspace', false);
    showController(destination);
    if (network) {
      const field = byId(pane === 'settings-wifi' ? 'wifi-ssid' : 'lan-ip');
      const target = field && !field.disabled && !field.closest('[hidden]') ? field : byId(pane);
      target.focus({preventScroll: true});
      target.scrollIntoView({block: 'nearest', behavior: 'smooth'});
    } else document.querySelector(`[data-controller="${destination}"]`).focus();
  };
  byId('sensor-settings-open').addEventListener('click', () => openController('settings-windows'));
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
  byId('lan-wifi-settings').addEventListener('click', () => openController('settings-wifi'));
}

function paneOpen(workspace, pane) {
  const owner = byId(workspace), target = byId(pane);
  return Boolean(owner && target && owner.contains(target) && !target.closest('[hidden]'));
}

function selectedReadbacks() {
  const keys = [];
  const lighting = (name) => paneOpen('lighting-workspace', `lighting-${name}`);

  if (managedSession() && paneOpen('controller-workspace', 'light-presence')) keys.push('presence');
  if (lighting('control')) {
    if (managedSession()) keys.push('layout');
    if (channelAvailable(caseChannel)) keys.push(`channel:${caseChannel}`);
    if (caseGroup !== null) keys.push(`group:${caseGroup + 1}`);
    keys.push(...channelIds.filter((ch) => ch !== caseChannel && channelAvailable(ch)).map((ch) => `channel:${ch}`));
  }
  if (lighting('channels')) {
    const available = channelIds.filter(channelAvailable);
    keys.push(...available.map((channel) => `channel:${channel}`));
    // The empty-output hint distinguishes unassigned pins from active pins with no LEDs.
    if (!available.length && liveChannels().length === 8 && liveChannels().every((row) => row.available === false)) keys.push('gpio');
  }
  if (lighting('network') && (lanSession() || wifiSession?.legacy)) keys.push('network');
  if (lanSession() && !managedSession()) {
    if (paneOpen('controller-workspace', 'settings-gpio')) keys.push('gpio');
    return keys;
  }
  if (managedSession() && snapshot?.lan) keys.push('receivers');
  if (paneOpen('controller-workspace', 'settings-firmware')) keys.push('compatibility');
  if (paneOpen('controller-workspace', 'settings-mqtt')) keys.push('mqtt');
  if (paneOpen('controller-workspace', 'settings-gpio')) {
    keys.push('gpio');
    if (currentGpio()?.pc_state) keys.push('pc-state');
  }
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
  if (snapshot?.firmware?.active) return 'Оновлення прошивки…';
  if (!deviceSession() || (lanSession() && !managedSession() && ['mqtt', 'diagnostics'].includes(key))) return 'Потрібен USB або сполучене LAN';
  const error = readbacks.get(key)?.error;
  return error ? `Помилка зчитування: ${error}` : 'Зчитування…';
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
  await frameRead;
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
  if (periodic && managedSession() && paneOpen('controller-workspace', 'settings-gpio') && currentGpio()?.pc_state &&
      Date.now() - pcStateReadAt >= 2000) readbacks.delete('pc-state');
  if (periodic && firmwareIdentity?.boot_health?.state === 'checking' && firmwareHealthReads < 20 &&
      !readbacks.get('version')?.error && Date.now() - firmwareHealthReadAt >= 1000) readbacks.delete('version');
  // Initial Wi-Fi and the identity summary preempt pane reads. Existing bounded
  // Wi-Fi polling runs only when there is no new pane read to serve.
  if (readWifiIfDue()) return;
  // Connecting can populate the current pane before the first tab change.
  // Keep its selection in sync so a shared failed read is not issued twice.
  previousReadSelection = selectedReadbacks();
  const key = [...(lanSession() && !managedSession() ? [] : ['version']), ...previousReadSelection].find((name) => !readbacks.has(name));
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
      return () => {
        firmwareIdentity = data;
        firmwareHealthReadAt = Date.now();
        firmwareHealthReads = data.boot_health?.state === 'checking' ? firmwareHealthReads + 1 : 0;
      };
    }
    case 'compatibility': {
      const data = await request('/api/firmware/compatibility');
      requireReadback(data?.supported === false ? nonempty(data.reason) : data?.supported === true && data.port === port &&
        typeof data.manual === 'boolean' && typeof data.ota_ready === 'boolean' && ['uart', 'native_usb'].includes(data.variant) &&
        typeof data.slot === 'string' && nonempty(data.version) && tuple([data.release], 1, 1, 0xffffffff));
      return () => { firmwareCompatibility = data; };
    }
    case 'presence': {
      const data = await request('/api/pc/presence/read', {});
      return () => window.dispatchEvent(new CustomEvent('light-presence-read', {detail: data}));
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
        layoutNote = '';
        if (espLayout.empty) {
          // An empty read offers an explicit first save; it never replaces the
          // local draft with the server's default template or writes by itself.
          layoutReadyRevision = espLayout.revision;
          return;
        }
        if (!Object.keys(layoutEdits(espLayout.layout, draft)).length) layoutReadyRevision = espLayout.revision;
        if (!priorCase && !priorImport && !drag && !case3DDrag && same(draft, defaultCase()) &&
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
    case 'pc-state': {
      pcStateReadAt = Date.now();
      const data = await request('/api/pc/state/read', {});
      requireReadback(typeof data?.supported === 'boolean');
      if (data.supported) validatePcState(data);
      return () => {
        if (gpioReadback?.port !== port) return;
        if (data.supported) gpioReadback.pc_state = {polarity: data.polarity, state: data.state, level: data.level};
        else delete gpioReadback.pc_state;
      };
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
const visibleProfileChannels = () => managedSession() ? channelIds.filter((ch) =>
  channelAvailable(ch) && (draft.argb_mask & (1 << (ch - 1)))) : [];
const profileOnlineAction = (action) => ['create', 'update', 'apply'].includes(action);
const profileTargets = (action, entry) => action === 'apply' && !entry.builtin ? entry.channels : visibleProfileChannels();
const profileScopeLabel = (channels) => `ARGB ${channels.map(padId).join(', ')}`;
let profileLast = null;
let profileFeedback = null;
let profileContext = null;
let profileDialogError = '';
let profileApplyResult = null;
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
  return managedSession() === ctx.session && draft.argb_mask === ctx.mask && profileScopeAvailable(ctx.channels) &&
    same(profileTargets(ctx.action, ctx.entry), ctx.channels);
}

function renderProfileBank() {
  const ready = Array.isArray(snapshot?.argb_profiles);
  const entries = profileEntries();
  if (profileLast && (profileLast.session !== managedSession() || !entries.some(({id}) => id === profileLast.id))) profileLast = null;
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
  const feedback = bankError || (profileFeedback && (!profileFeedback.session || profileFeedback.session === managedSession()) ? profileFeedback.text : '');
  setUiStatus('argb-profile-status', feedback, bankError ? 'error' : 'success');
  if (!profileDialog.open || !profileContext) return;

  const {action, entry, channels} = profileContext;
  const managing = action === 'manage';
  const naming = action === 'create' || action === 'rename';
  const title = {manage: 'Профілі · Підсвітка', create: 'Новий профіль · Підсвітка', update: 'Оновити профіль',
    apply: 'Застосувати профіль', rename: 'Перейменувати профіль', delete: 'Видалити профіль', import: 'Імпорт профілів'};
  const note = {
    manage: bankError || '', create: '',
    update: `Оновити «${entry?.name}» поточними налаштуваннями?`,
    apply: `«${entry?.name}» · ефекти, яскравість і групи${entry?.geometry ? ' · XYZ' : ''}${entry?.bindings ? ' · датчики ПК' : ''}`,
    rename: '', delete: `Видалити «${entry?.name}»?`, import: '',
  };
  setText('argb-profile-dialog-title', title[action]);
  const dialogNote = [channels.length ? profileScopeLabel(channels) : '', note[action]].filter(Boolean).join(' · ');
  setText('argb-profile-dialog-note', dialogNote);
  byId('argb-profile-dialog-note').hidden = !dialogNote;
  const actionable = managing || profileContextCurrent(profileContext);
  const error = profileDialogError || (!actionable ? 'Профіль, з’єднання або список каналів змінилися. Відкрийте дію знову.' : '');
  setText('argb-profile-error', error);
  byId('argb-profile-error').hidden = !error;
  paintProfileResult();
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
      const format = entry.format === 'light' ? 'Light' : 'Main';
      const download = groupButton(`Експорт ${format}`, () => exchangeProfile('export', {id: entry.id, revision: entry.revision}),
        `Експорт ${format}: ${entry.name}`);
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
      list.append(line('li', `ARGB ${padId(zone.channel)} · ${label}${zone.color ? ' ' + zone.color : ''} · ${brightnessPercent(zone.brightness)}%`));
    }
    for (const group of entry.groups) {
      const active = group.channels.filter((ch) => group.active & (1 << (ch - 1)));
      list.append(line('li', `Група ${padId(group.slot)} · ${nativeModes[group.pattern - 1]} · ${groupLayoutLabels[group.layout]} · ` +
        `порядок ${group.channels.map(padId).join(' → ')} · активні ${active.map(padId).join(', ')}`));
    }
    if (entry.geometry) {
      list.append(line('li', `XYZ · спільні розміри корпусу ${entry.geometry.box.join(' × ')} мм`));
      for (const row of entry.geometry.channels) {
        list.append(line('li', `ARGB ${padId(row.channel)} · ${row.kind === 'FAN' ? 'вентилятор' : 'стрічка'} · ` +
          `центр ${row.center.join(', ')} мм · розмір ${row.size} мм · U ${row.u.join(', ')} · V ${row.v.join(', ')}`));
      }
    }
    for (const row of entry.bindings ?? []) list.append(line('li', `Датчик ПК · слот ${row.slot} · ${row.source}`));
    if (entry.zones.some((row) => row.effect === 'audio')) {
      list.append(line('li', 'Захоплення аудіо вмикається окремо. Профіль відновлює параметри аудіоефекту.'));
    }
    return [line('h3', `${entry.name} · ${profileScopeLabel(entry.channels)}`), list];
  }), ...notes.map((note) => line('p', note)));
  preview.hidden = !entries.length;
}

function paintProfileResult() {
  const target = byId('argb-profile-result');
  const saved = profileApplyResult?.context === profileContext ? profileApplyResult : null;
  target.hidden = !saved;
  target.replaceChildren();
  if (!saved) return;
  const names = {verified: 'Підтверджено', failed: 'Не застосовано повністю',
    unconfirmed: 'Стан не підтверджено', not_attempted: 'Запис не виконувався', not_included: 'Не входить до профілю'};
  const line = (label, state) => {
    const node = document.createElement('p');
    node.textContent = `${label} · ${names[state] ?? names.unconfirmed}`;
    node.dataset.state = state;
    return node;
  };
  const title = document.createElement('h3');
  title.textContent = 'Результат спроби';
  target.append(title);
  if (saved.context.session !== managedSession()) {
    const note = document.createElement('p');
    note.textContent = 'Це результат попереднього з’єднання. Зчитайте поточний контролер перед новою спробою.';
    target.append(note);
  }
  for (const row of saved.report.zones ?? []) target.append(line(`ARGB ${padId(row.channel)}`, row.state));
  for (const [key, label] of [['geometry', 'Геометрія XYZ'], ['bindings', 'Прив’язки датчиків ПК']]) {
    const part = saved.report[key];
    if (part && part.state !== 'not_included') target.append(line(label, part.state));
  }
}

function openProfileDialog(action, entry = null, back = false, incoming = null) {
  const channels = profileOnlineAction(action) ? profileTargets(action, entry) : [];
  if (busy || (profileOnlineAction(action) && !profileScopeAvailable(channels))) return;
  profileContext = {action, entry, channels, back, incoming, session: managedSession(), mask: draft.argb_mask};
  profileDialogError = '';
  profileApplyResult = null;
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
  profileApplyResult = null;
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
      sceneReadbacks.clear();
      if (entry?.geometry) {
        confirmedSpatial = null;
        spatialEditBase = null;
      }
      if (entry?.bindings) {
        inputReadback = null;
        showSensorChoices();
      }
      confirmedGroup = null;
      caseGroupNote = '';
    }
    const result = await (async () => {
      try { return await request('/api/argb/profiles', {action, value}); }
      finally { await readState(); }
    })();
    if (online) requireReadback(session === managedSession(), 'Зв’язок змінився; стан дії невідомий.');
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
      create: 'Профіль збережено', update: 'Профіль оновлено', apply: 'Застосовано',
      rename: 'Перейменовано', delete: 'Профіль видалено', import: 'Профілі імпортовано',
    }[action]};
    succeeded = true;
  } catch (error) {
    if (action === 'apply' && error?.profile_apply) profileApplyResult = {context: ctx, report: error.profile_apply};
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
      link.download = result.format === 'light' ? 'FanARGB-Light-profile.json' : 'FanARGB-Main-ARGB-profile.json';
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
const showMain = bindMainNavigation();
bindChannelSetup();
bindSettings(showMain);
renderCase();
document.addEventListener('visibilitychange', readAutomatically);
window.FanARGBLight = Object.freeze({request, workspaceAction, deviceSession, usbSession,
  presenceReadback: () => readbacks.get('presence'),
  refreshPresence: () => {
    if (!readbacks.get('presence')?.pending) readbacks.delete('presence');
    readAutomatically();
  },
  managedSession, liveChannels, refresh, canStream: () => !!managedSession()});
refresh();
setInterval(refresh, 2500);

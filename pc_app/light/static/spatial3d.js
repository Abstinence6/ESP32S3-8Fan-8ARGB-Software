/* Physical XYZ geometry and the eight C6 projection fields (wire IDs 25..32). */
(() => {
  'use strict';
  const fields = ['channel', 'kind', 'center', 'u', 'v', 'size'];
  const integer = (n, low, high) => Number.isInteger(n) && n >= low && n <= high;
  const vector = (v, low, high) => Array.isArray(v) && v.length === 3 && v.every(n => integer(n, low, high));
  const keys = (value, expected) => value && typeof value === 'object' && !Array.isArray(value) &&
    Object.keys(value).sort().join('|') === [...expected].sort().join('|');
  const equal = (a, b) => Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((value, i) => value === b[i]);
  const clamp = n => Math.min(1, Math.max(0, n));
  function validGeometry(row, allowNone = false) {
    if (!keys(row, fields) || !integer(row.channel, 1, 8)) return false;
    if (allowNone && row.kind === 'NONE') return row.size === 0 && ['center', 'u', 'v'].every(key => equal(row[key], [0, 0, 0]));
    if (!['FAN', 'STRIP'].includes(row.kind) || !vector(row.center, 0, 1000) || !vector(row.u, -1000, 1000) || !vector(row.v, -1000, 1000) ||
        !integer(row.size, row.kind === 'FAN' ? 40 : 1, row.kind === 'FAN' ? 300 : 1000)) return false;
    return [row.u, row.v].every(axis => { const square = axis.reduce((sum, n) => sum + n * n, 0); return square >= 995000 && square <= 1005000; }) &&
      Math.abs(row.u.reduce((sum, n, i) => sum + n * row.v[i], 0)) <= 3000;
  }
  function validReadback(value) {
    const header = value?.version === 2 ? ['version', 'revision', 'box', 'mask', 'channels'] : ['version', 'box', 'mask', 'channels'];
    return keys(value, header) && (value.version === 1 || value.version === 2 && integer(value.revision, 0, 0xffffffff)) &&
      vector(value.box, 160, 1000) && integer(value.mask, 0, 255) &&
      Array.isArray(value.channels) && value.channels.length === 8 && value.channels.every((row, i) => validGeometry(row, true) && row.channel === i + 1) &&
      value.mask === value.channels.reduce((mask, row) => mask | (row.kind === 'NONE' ? 0 : 1 << (row.channel - 1)), 0);
  }
  function matches(value, draft) {
    return validReadback(value) && vector(draft?.box, 160, 1000) && equal(value.box, draft.box) && Array.isArray(draft.channels) &&
      draft.channels.every(row => validGeometry(row) && fields.every(key => Array.isArray(row[key])
        ? equal(row[key], value.channels[row.channel - 1][key]) : row[key] === value.channels[row.channel - 1][key]));
  }
  function fromObject(channel, object) {
    const row = {channel, kind: object.strip ? 'STRIP' : 'FAN', center: object.entry.xyz.map(Math.round),
      u: object.basis[0].map(n => Math.round(n * 1000)), v: object.basis[1].map(n => Math.round(-n * 1000)),
      size: Math.round(object.half[0] * 2)};
    if (!validGeometry(row)) throw new Error('Некоректна фізична геометрія зони.');
    return row;
  }
  function point(row, fan, count, led, rotation = 0, reverse = false) {
    if (!validGeometry(row) || !integer(count, 1, 170) || !integer(led, 0, count - 1) || !integer(rotation, 0, 359) || typeof reverse !== 'boolean') return null;
    let a = 0, b = 0;
    if (row.kind === 'FAN') {
      if (!fan || !integer(fan.ring, 0, 170) || !integer(fan.hub, 0, 170) || fan.ring + fan.hub !== count) return null;
      const hub = led >= fan.ring, n = hub ? fan.hub : fan.ring, local = hub ? led - fan.ring : led;
      const shifted = (local + Math.floor(rotation * n / 360)) % n;
      const index = reverse ? n - shifted - 1 : shifted;
      const angle = 2 * Math.PI * index / n, radius = row.size * (hub ? .09 : .43);
      a = radius * Math.sin(angle); b = -radius * Math.cos(angle);
    } else {
      const shifted = (led + Math.floor(rotation * count / 360)) % count;
      const index = reverse ? count - shifted - 1 : shifted;
      a = count > 1 ? (index / (count - 1) - .5) * row.size : 0;
    }
    return row.center.map((center, i) => center + (row.u[i] * a + row.v[i] * b) / 1000);
  }
  function index(layout, point, box, cs = 1, sn = 0) {
    if (!integer(layout, 25, 32) || !Array.isArray(point) || point.length !== 3 || !point.every(Number.isFinite) || !vector(box, 160, 1000) || !Number.isFinite(cs) || !Number.isFinite(sn)) return 0;
    const p = point.map((value, i) => clamp(value / box[i])), [dx, dy, dz] = p.map(value => value - .5);
    let value;
    switch (layout) {
      case 25: value = p[0]; break;
      case 26: value = p[1]; break;
      case 27: value = p[2]; break;
      case 28: value = (p[0] + p[1] + p[2]) / 3; break;
      case 29: value = Math.hypot(dx, dy, dz) / Math.sqrt(.75); break;
      case 30: value = p.reduce((product, n) => { const t = n * 3; return product * (1 - Math.abs(2 * (t - Math.floor(t)) - 1)); }, 1); break;
      case 31: value = .5 + (dx * cs + dy * sn + dz * cs * sn) / (Math.abs(cs) + Math.abs(sn) + Math.abs(cs * sn)); break;
      case 32: value = Math.hypot(dx - .325 * cs, dy - .325 * sn, dz - .325 * cs * sn) / (1.65 * Math.sqrt(.75)); break;
    }
    return Number.isFinite(value) ? Math.floor(clamp(value) * 255) : 0;
  }
  window.LightSpatial3D = Object.freeze({validGeometry, validReadback, matches, fromObject, point, index});
})();

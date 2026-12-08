/* Light's local 3D case viewer: WebGL with a software depth-buffer fallback. */
(() => {
  'use strict';
  const TAU = Math.PI * 2, FOV = 40 * Math.PI / 180;
  const add = (a, b) => a.map((v, i) => v + b[i]);
  const sub = (a, b) => a.map((v, i) => v - b[i]);
  const scale = (a, n) => a.map(v => v * n);
  const dot = (a, b) => a.reduce((sum, v, i) => sum + v * b[i], 0);
  const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
  const normal = a => scale(a, 1 / (Math.hypot(...a) || 1));
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const rgb = hex => hex.replace('#', '').match(/../g).map(v => parseInt(v, 16) / 255);
  const axes = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];
  const presets = {iso: [-Math.PI / 4, .54], left: [-Math.PI / 2, 0], side: [-Math.PI / 2, 0],
    right: [Math.PI / 2, 0], front: [0, 0], back: [Math.PI, 0], top: [-Math.PI / 2, Math.PI / 2 - .001],
    bottom: [-Math.PI / 2, -Math.PI / 2 + .001]};
  function multiply(a, b) {
    const out = new Float32Array(16);
    for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++)
      for (let k = 0; k < 4; k++) out[c * 4 + r] += a[k * 4 + r] * b[c * 4 + k];
    return out;
  }
  function perspective(aspect, near, far) {
    const f = 1 / Math.tan(FOV / 2), nf = 1 / (near - far);
    return new Float32Array([f / aspect, 0, 0, 0, 0, f, 0, 0, 0, 0, (far + near) * nf, -1, 0, 0, 2 * far * near * nf, 0]);
  }
  function lookAt(eye, target) {
    const z = normal(sub(eye, target)), x = normal(cross([0, 0, 1], z)), y = cross(z, x);
    return new Float32Array([x[0], y[0], z[0], 0, x[1], y[1], z[1], 0, x[2], y[2], z[2], 0,
      -dot(x, eye), -dot(y, eye), -dot(z, eye), 1]);
  }
  function transform(center, basis, p) {
    return center.map((value, i) => value + p.reduce((sum, v, j) => sum + v * basis[j][i], 0));
  }
  class Mesh {
    constructor() { this.values = []; this.lights = []; }
    tri(a, b, c, color, emission = 0, id = 0) {
      const n = normal(cross(sub(b, a), sub(c, a)));
      for (const p of [a, b, c]) this.values.push(...p, ...n, ...color, emission, id);
    }
    quad(a, b, c, d, color, emission = 0, id = 0) {
      this.tri(a, b, c, color, emission, id); this.tri(a, c, d, color, emission, id);
    }
    box(center, half, color, basis = axes, id = 0, emission = 0) {
      const points = Array.from({length: 8}, (_, mask) => transform(center, basis, half.map((h, i) => mask & 1 << i ? h : -h)));
      for (const face of [[0, 2, 3, 1], [4, 5, 7, 6], [0, 1, 5, 4], [2, 6, 7, 3], [0, 4, 6, 2], [1, 3, 7, 5]])
        this.quad(...face.map(i => points[i]), color, emission, id);
    }
    annulus(center, basis, inner, outer, low, high, color, id = 0, segments = 36) {
      const at = (r, a, z) => transform(center, basis, [Math.cos(a) * r, Math.sin(a) * r, z]);
      for (let i = 0; i < segments; i++) {
        const a = TAU * i / segments, b = TAU * (i + 1) / segments;
        this.quad(at(inner, a, high), at(outer, a, high), at(outer, b, high), at(inner, b, high), color, 0, id);
        this.quad(at(inner, b, low), at(outer, b, low), at(outer, a, low), at(inner, a, low), color, 0, id);
        this.quad(at(outer, a, low), at(outer, b, low), at(outer, b, high), at(outer, a, high), color, 0, id);
        if (inner) this.quad(at(inner, b, low), at(inner, a, low), at(inner, a, high), at(inner, b, high), color, 0, id);
      }
    }
    polygon(center, basis, points, low, high, color, id) {
      const mean = points.reduce((out, p) => [out[0] + p[0] / points.length, out[1] + p[1] / points.length], [0, 0]);
      const at = (p, z) => transform(center, basis, [...p, z]);
      for (let i = 0; i < points.length; i++) {
        const a = points[i], b = points[(i + 1) % points.length];
        this.tri(at(mean, high), at(a, high), at(b, high), color, 0, id);
        this.tri(at(mean, low), at(b, low), at(a, low), color, 0, id);
        this.quad(at(a, low), at(b, low), at(b, high), at(a, high), color, 0, id);
      }
    }
    beam(a, b, radius, color, id = 0, emission = 0) {
      const z = normal(sub(b, a));
      const x = normal(cross(Math.abs(z[2]) > .9 ? [0, 1, 0] : [0, 0, 1], z)), y = cross(z, x);
      this.box(scale(add(a, b), .5), [radius, radius, Math.hypot(...sub(b, a)) / 2], color, [x, y, z], id, emission);
    }
    light(center, basis, half, channel, sample, flat = false) {
      const start = this.values.length;
      if (flat) {
        // Dense fan layouts keep every LED, using its light surface instead of a cuboid.
        const points = [[-half[0], -half[1], 0], [half[0], -half[1], 0], [half[0], half[1], 0], [-half[0], half[1], 0]];
        this.quad(...points.map(point => transform(center, basis, point)), [.3, .5, .8], 1, channel);
      } else this.box(center, half, [.3, .5, .8], basis, channel, 1);
      this.lights.push({start, end: this.values.length, channel, sample});
    }
    array() { return new Float32Array(this.values); }
  }
  function componentDefinitions(dimensions, appearance = 'atx') {
    const [d, w, h] = dimensions;
    if (appearance !== 'atx' || d < 264 || h < 294) return [];
    const by = w - 8, dz = Math.max(30, h - 286) - 30, cz = Math.max(30, h - 286) + 175;
    const gpuEnd = Math.min(d - 18, 320), gpuY = Math.max(12, by - 126), parts = [];
    const part = (id, key, label, shortLabel, lo, hi) => {
      lo = lo.map((value, axis) => clamp(value, 0, dimensions[axis]));
      hi = hi.map((value, axis) => clamp(value, 0, dimensions[axis]));
      if (hi.some((value, axis) => value <= lo[axis])) return;
      parts.push({id, key, label, shortLabel, position: scale(add(lo, hi), .5), half: scale(sub(hi, lo), .5), kind: 'component'});
    };
    part(101, 'motherboard', 'Материнська плата', 'Плата', [15, by - 27, 30 + dz], [259, by + 2, 274 + dz]);
    if (gpuEnd > 150) part(102, 'gpu', 'Відеокарта', 'GPU', [15, gpuY - 2, 88 + dz], [gpuEnd, by, 148 + dz]);
    if (d >= 380 && w >= 170 && h >= 300) part(103, 'psu', 'Блок живлення', 'БЖ', [d - 101, (w - 150) / 2, h - 158], [d - 14, (w + 150) / 2, h - 18]);
    part(104, 'cpu', 'Кулер CPU', 'CPU', [75, by - 9, cz - 25], [125, by, cz + 25]);
    part(105, 'ram', 'Оперативна пам’ять', 'RAM', [146, by - 31, 132 + dz], [175, by - 4, 257 + dz]);
    return parts;
  }
  function sceneComponents(scene) {
    return componentDefinitions(scene.dimensions, scene.appearance).map(part => {
      const override = scene.components?.find(item => item.key === part.key || item.id === part.id);
      return {...part, position: Array.isArray(override?.position) && override.position.length === 3 && override.position.every(Number.isFinite) ? [...override.position] : part.position};
    });
  }

  // Each physical channel LED has one position and color index, mirrored on both faces.
  function fanLedCounts(total, layout = 'ring', counts) {
    if (counts && !Array.isArray(counts) && Number.isInteger(counts.ring) && Number.isInteger(counts.hub) &&
        counts.ring >= 0 && counts.hub >= 0 && counts.ring + counts.hub <= 170) {
      return {ring: counts.ring, hub: counts.hub};
    }
    total = Number.isFinite(total) ? clamp(Math.floor(total), 0, 170) : 0;
    // Used only to migrate an old layout that did not store its actual split.
    const hub = layout === 'hub' ? total : layout === 'ring-hub' && total > 1 ? Math.max(1, Math.round(total / 4)) : 0;
    return {ring: total - hub, hub};
  }

  function fanLedPoint(index, total, layout = 'ring', angle = 0, ledCounts) {
    const counts = fanLedCounts(total, layout, ledCounts);
    const length = counts.ring + counts.hub;
    if (!Number.isInteger(index) || index < 0 || index >= length) return null;
    const hub = index >= counts.ring;
    const local = hub ? index - counts.ring : index, count = hub ? counts.hub : counts.ring;
    const radius = hub ? .18 : .86, a = angle * Math.PI / 180 + local / count * TAU;
    return {x: Math.sin(a) * radius, y: Math.cos(a) * radius, radius, hub, count};
  }

  function buildGeometry(scene, lightTheme) {
    const solid = new Mesh(), leds = new Mesh(), [d, w, h] = scene.dimensions;
    const chassis = rgb('#61758a'), dark = rgb('#233343'), metal = rgb('#91a6b9'), plastic = rgb('#293a4c');
    const defaults = new Map(componentDefinitions(scene.dimensions, scene.appearance).map(part => [part.key, part]));
    const components = new Map(sceneComponents(scene).map(part => [part.key, part]));
    let componentKey = null;
    const box = (lo, hi, color) => {
      lo = lo.map((v, i) => clamp(v, 0, scene.dimensions[i]));
      hi = hi.map((v, i) => clamp(v, 0, scene.dimensions[i]));
      if (hi.some((v, i) => v <= lo[i])) return;
      const part = components.get(componentKey), original = defaults.get(componentKey);
      const offset = part && original ? sub(part.position, original.position) : [0, 0, 0];
      solid.box(add(scale(add(lo, hi), .5), offset), scale(sub(hi, lo), .5), typeof color === 'string' ? rgb(color) : color, axes, part?.id ?? 0);
    };
    const r = scene.appearance === 'schematic' ? 3 : 6;
    for (const x of [0, d - r]) for (const y of [0, w - r]) box([x, y, 0], [x + r, y + r, h], chassis);
    for (const z of [0, h - r]) {
      for (const y of [0, w - r]) box([0, y, z], [d, y + r, z + r], chassis);
      for (const x of [0, d - r]) box([x, 0, z], [x + r, w, z + r], chassis);
    }
    if (scene.appearance === 'atx') {
      box([7, 7, 2], [d - 7, w - 7, 6], '#2c3c4d');
      box([10, w - 5, 10], [d - 10, w - 3, h - 10], '#8d9eaf');
      if (d >= 264 && h >= 294) {
        componentKey = 'motherboard';
        const by = w - 8, dz = Math.max(30, h - 286) - 30;
        const board = (lo, hi, color) => box([lo[0], lo[1], lo[2] + dz], [hi[0], hi[1], hi[2] + dz], color);
        board([15, by, 30], [259, by + 2, 274], '#315d51');
        board([18, by - 27, 164], [38, by, 263], '#9cabb8');
        for (let z = 171; z < 257; z += 17) board([16, by - 25, z], [20, by - 8, z + 10], '#23303e');
        componentKey = 'cpu';
        const cz = Math.max(30, h - 286) + 175;
        box([75, by - 5, cz - 25], [125, by, cz + 25], '#8a9eac');
        box([82, by - 9, cz - 18], [118, by - 5, cz + 18], '#d0d8df');
        componentKey = 'motherboard';
        board([48, by - 18, 241], [126, by, 261], '#667d92');
        board([43, by - 16, 180], [60, by, 235], '#667d92');
        board([191, by - 13, 57], [237, by, 91], '#667d92');
        for (const x of [145, 157, 169, 181]) board([x, by - 4, 128], [x + 7, by, 261], '#17222e');
        componentKey = 'ram';
        for (const x of [145, 169]) {
          board([x + 1, by - 30, 132], [x + 6, by - 4, 257], '#536d85');
          board([x + 1, by - 31, 135], [x + 6, by - 29, 254], '#a7b7c6');
        }
        componentKey = 'motherboard';
        board([241, by - 13, 131], [253, by, 200], '#23303e');
        for (const [z, length] of [[120, 172], [78, 82], [50, 82]]) board([44, by - 6, z], [44 + length, by, z + 5], '#17222e');
        board([106, by - 6, 153], [187, by, 173], '#415a70');
        componentKey = 'psu';
        if (d >= 380 && w >= 170 && h >= 300) {
          const py = (w - 150) / 2, px = d - 100, pz = h - 158;
          box([px, py, pz], [px + 86, py + 150, pz + 140], '#384b5e');
          for (let z = pz + 10; z < h - 25; z += 11) box([px - 1, py + 10, z], [px + 1, py + 140, z + 4], '#7d91a4');
        }
        componentKey = 'gpu';
        const gpuEnd = Math.min(d - 18, 320), gpuY = Math.max(12, by - 126);
        if (gpuEnd > 150) {
          board([15, gpuY, 88], [21, by, 148], '#a0afbc');
          board([21, gpuY, 95], [gpuEnd, by - 3, 143], '#35485b');
          board([24, gpuY - 1, 140], [gpuEnd - 3, by - 3, 144], '#7c90a4');
          for (let x = 31; x < gpuEnd - 8; x += 13) board([x, gpuY - 2, 100], [x + 3, gpuY + 3, 137], '#98a9b9');
        }
      }
    }
    componentKey = null;
    for (const part of components.values()) if (part.id === scene.selected) {
      const edge = part.half.map(value => value + 2), highlight = rgb('#91c5ff');
      const vertices = Array.from({length: 8}, (_, mask) => add(part.position, edge.map((value, axis) => mask & 1 << axis ? value : -value)));
      for (let mask = 0; mask < 8; mask++) for (const bit of [1, 2, 4]) if (!(mask & bit))
        solid.beam(vertices[mask], vertices[mask | bit], 1, highlight, part.id, .75);
    }
    // A quiet world-space grid makes rotation and perspective legible.
    const gridColor = lightTheme ? [.63, .68, .74] : [.13, .18, .23];
    const reach = Math.max(d, w) * .15, step = Number(scene.grid?.step) > 0 ? Number(scene.grid.step) : 50;
    if (scene.grid?.enabled !== false) {
      for (let x = -step; x <= d + step; x += step) solid.beam([x, -reach, -8], [x, w + reach, -8], .35, gridColor);
      for (let y = -step; y <= w + step; y += step) solid.beam([-reach, y, -8], [d + reach, y, -8], .35, gridColor);
    }

    for (const zone of scene.zones) {
      const {id, position: p, basis: b, half, kind} = zone;
      const at = point => transform(p, b, point);
      if (kind === 'strip') {
        solid.box(p, half, metal, b, id);
        solid.box(at([0, 0, half[2] + .4]), [half[0] - 1, half[1] * .78, .5], dark, b, id);
        for (let i = 0; i < zone.samples; i++) {
          const x = (i / Math.max(1, zone.samples - 1) * 1.8 - .9) * half[0];
          leds.light(at([x, 0, half[2] + 1.2]), b, [Math.min(2.4, half[0] / zone.samples * .5), 2.4, .7], id, i);
        }
      } else {
        const radius = half[0], thickness = half[2];
        for (const x of [-radius + 4, radius - 4]) solid.box(at([x, 0, 0]), [4, half[1], thickness], plastic, b, id);
        for (const y of [-half[1] + 4, half[1] - 4]) solid.box(at([0, y, 0]), [radius, 4, thickness], plastic, b, id);
        solid.annulus(p, b, radius * .76, radius * .94, -thickness, thickness, dark, id);
        solid.annulus(p, b, radius * .76, radius * .79, -thickness - .4, thickness + .4, metal, id);
        solid.annulus(p, b, 0, radius * .21, -6, 6, metal, id, 28);
        solid.annulus(p, b, 0, radius * .13, -6.5, 6.5, plastic, id, 24);
        const blade = [[.21, -.06], [.36, -.13], [.62, -.29], [.73, -.23], [.72, .13], [.55, .29], [.32, .27], [.20, .12]];
        for (let n = 0; n < 9; n++) {
          const a = n * TAU / 9;
          const shape = blade.map(([r, angle]) => [Math.cos(a + angle) * radius * r, Math.sin(a + angle) * radius * r]);
          solid.polygon(p, b, shape, -2.2, 2.2, rgb(n % 2 ? '#8d9eaf' : '#a6b5c3'), id);
        }
        for (const x of [-.82, .82]) for (const y of [-.82, .82])
          solid.annulus(at([radius * x, half[1] * y, 0]), b, 0, 2.5, -thickness - .3, thickness + .3, metal, id, 12);
        const counts = fanLedCounts(zone.samples, zone.ledLayout, zone.ledCounts);
        const count = counts.ring + counts.hub;
        for (let i = 0; i < count; i++) {
          const point = fanLedPoint(i, count, zone.ledLayout, zone.angle, counts);
          const ledHalf = Math.min(2.5, radius * (point.hub ? point.radius : 1) * TAU / point.count * .25);
          const depth = point.hub ? 7.2 : thickness + .7;
          for (const side of [-1, 1]) leds.light(at([point.x * radius, point.y * radius, side * depth]), b, [ledHalf, ledHalf, .8], id, i, count > 32);
        }
      }
      if (id === scene.selected) {
        const edge = half.map(value => value + 2), highlight = rgb('#91c5ff');
        const vertices = Array.from({length: 8}, (_, mask) => at(edge.map((value, i) => mask & 1 << i ? value : -value)));
        for (let mask = 0; mask < 8; mask++) for (const bit of [1, 2, 4]) if (!(mask & bit))
          solid.beam(vertices[mask], vertices[mask | bit], 1, highlight, id, .75);
      }
    }
    const route = (scene.route ?? []).map(id => scene.zones.find(zone => zone.id === id)?.position).filter(Boolean);
    for (let i = 1; i < route.length; i++) solid.beam(route[i - 1], route[i], 1.1, rgb('#82b6ff'), 0, .8);
    return {solid: solid.array(), leds: leds.array(), lightRanges: leds.lights};
  }
  const vertexShader = `
    attribute vec3 aPosition;
    attribute vec3 aNormal;
    attribute vec3 aColor;
    attribute float aEmission;
    attribute float aId;
    uniform mat4 uMvp;
    varying vec3 vNormal;
    varying vec3 vColor;
    varying float vEmission;
    varying float vId;
    void main(){ gl_Position=uMvp*vec4(aPosition,1.0); vNormal=aNormal; vColor=aColor; vEmission=aEmission; vId=aId; }
  `;
  const fragmentShader = `
    precision mediump float;
    uniform bool uPicking;
    varying vec3 vNormal;
    varying vec3 vColor;
    varying float vEmission;
    varying float vId;
    void main(){
      if(uPicking){ gl_FragColor=vec4(vId/255.0,0.0,0.0,1.0); return; }
      vec3 n=normalize(vNormal); if(!gl_FrontFacing) n=-n;
      float shade=.36+.52*max(dot(n,normalize(vec3(.45,-.7,1.0))),0.0)+.12*max(dot(n,normalize(vec3(-.8,.2,.5))),0.0);
      gl_FragColor=vec4(vColor*mix(shade,1.0,vEmission),1.0);
    }
  `;
  // Software 3D fallback: the same perspective camera, triangles, depth and picking IDs.
  // Static geometry is cached; only LED triangles are redrawn for animated colors.
  const softwareLights = [[.45, -.7, 1], [-.8, .2, .5]].map(normal);
  function rasterizeTriangles(vertices, matrix, width, height, pixels, depth, ids) {
    const planeDistance = (p, plane) => p[3] + (plane % 2 ? -1 : 1) * p[plane >> 1];
    const clip = polygon => {
      for (let plane = 0; plane < 6 && polygon.length; plane++) {
        const output = [];
        let previous = polygon[polygon.length - 1], previousDistance = planeDistance(previous, plane);
        for (const current of polygon) {
          const distance = planeDistance(current, plane);
          if ((distance >= 0) !== (previousDistance >= 0)) {
            const t = previousDistance / (previousDistance - distance);
            output.push(previous.map((value, axis) => value + (current[axis] - value) * t));
          }
          if (distance >= 0) output.push(current);
          previous = current; previousDistance = distance;
        }
        polygon = output;
      }
      return polygon;
    };
    const project = offset => {
      const x = vertices[offset], y = vertices[offset + 1], z = vertices[offset + 2];
      return [matrix[0] * x + matrix[4] * y + matrix[8] * z + matrix[12],
        matrix[1] * x + matrix[5] * y + matrix[9] * z + matrix[13],
        matrix[2] * x + matrix[6] * y + matrix[10] * z + matrix[14],
        matrix[3] * x + matrix[7] * y + matrix[11] * z + matrix[15]];
    };
    const screen = p => [(p[0] / p[3] * .5 + .5) * width, (-p[1] / p[3] * .5 + .5) * height, p[2] / p[3]];
    for (let offset = 0; offset < vertices.length; offset += 33) {
      let polygon = [project(offset), project(offset + 11), project(offset + 22)];
      let inside = true, rejected = false;
      for (let plane = 0; plane < 6; plane++) {
        const a = planeDistance(polygon[0], plane), b = planeDistance(polygon[1], plane), c = planeDistance(polygon[2], plane);
        if (a < 0 && b < 0 && c < 0) { rejected = true; break; }
        if (a < 0 || b < 0 || c < 0) inside = false;
      }
      if (rejected) continue;
      if (!inside) polygon = clip(polygon);
      if (polygon.length < 3) continue;
      const points = polygon.map(screen), first = points[0];
      for (let triangle = 1; triangle < points.length - 1; triangle++) {
        const [ax, ay, az] = first, [bx, by, bz] = points[triangle], [cx, cy, cz] = points[triangle + 1];
        const area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
        if (!Number.isFinite(area) || Math.abs(area) < .0001) continue;
        const minX = Math.max(0, Math.floor(Math.min(ax, bx, cx))), maxX = Math.min(width - 1, Math.ceil(Math.max(ax, bx, cx)));
        const minY = Math.max(0, Math.floor(Math.min(ay, by, cy))), maxY = Math.min(height - 1, Math.ceil(Math.max(ay, by, cy)));
        if (maxX < minX || maxY < minY) continue;
        const sign = area < 0 ? -1 : 1, inverse = 1 / area;
        const nx = vertices[offset + 3] * -sign, ny = vertices[offset + 4] * -sign, nz = vertices[offset + 5] * -sign;
        const lit = light => Math.max(0, nx * light[0] + ny * light[1] + nz * light[2]);
        const shade = .36 + .52 * lit(softwareLights[0]) + .12 * lit(softwareLights[1]);
        const emission = vertices[offset + 9], brightness = shade * (1 - emission) + emission;
        const red = Math.round(clamp(vertices[offset + 6] * brightness, 0, 1) * 255);
        const green = Math.round(clamp(vertices[offset + 7] * brightness, 0, 1) * 255);
        const blue = Math.round(clamp(vertices[offset + 8] * brightness, 0, 1) * 255);
        const id = Math.round(vertices[offset + 10]);
        const a0 = by - cy, b0 = cx - bx, c0 = bx * cy - by * cx;
        const a1 = cy - ay, b1 = ax - cx, c1 = cx * ay - cy * ax;
        const a2 = ay - by, b2 = bx - ax, c2 = ax * by - ay * bx;
        let row0 = a0 * (minX + .5) + b0 * (minY + .5) + c0;
        let row1 = a1 * (minX + .5) + b1 * (minY + .5) + c1;
        let row2 = a2 * (minX + .5) + b2 * (minY + .5) + c2;
        for (let y = minY; y <= maxY; y++) {
          let e0 = row0, e1 = row1, e2 = row2, pixel = y * width + minX;
          for (let x = minX; x <= maxX; x++, pixel++, e0 += a0, e1 += a1, e2 += a2) {
            if (e0 * sign < -.0001 || e1 * sign < -.0001 || e2 * sign < -.0001) continue;
            const z = (e0 * az + e1 * bz + e2 * cz) * inverse;
            if (z < -1 || z > 1 || z > depth[pixel] + .0000001) continue;
            depth[pixel] = z; ids[pixel] = id;
            const color = pixel * 4;
            pixels[color] = red; pixels[color + 1] = green; pixels[color + 2] = blue; pixels[color + 3] = 255;
          }
          row0 += b0; row1 += b1; row2 += b2;
        }
      }
    }
  }


  function measureSceneBounds(scene) {
    const points = Array.from({length: 8}, (_, mask) => scene.dimensions.map((value, axis) => mask & 1 << axis ? value : 0));
    for (const zone of [...scene.zones, ...sceneComponents(scene).map(part => ({...part, basis: axes}))]) {
      // Three millimetres also include LED faces and the selection outline.
      const half = zone.half.map(value => value + 3);
      for (let mask = 0; mask < 8; mask++) points.push(transform(zone.position, zone.basis,
        half.map((value, axis) => mask & 1 << axis ? value : -value)));
    }
    const lo = [0, 1, 2].map(axis => Math.min(...points.map(point => point[axis])));
    const hi = [0, 1, 2].map(axis => Math.max(...points.map(point => point[axis])));
    const center = scale(add(lo, hi), .5);
    const radius = Math.max(1, ...points.map(point => Math.hypot(...sub(point, center))));
    return {points, center, radius, key: points.map(point => point.join(',')).join(';')};
  }

  function placementRay(clientX, clientY, drag) {
    const {rect, right, up, direction, eye} = drag;
    const x = (clientX - rect.left) / rect.width * 2 - 1, y = 1 - (clientY - rect.top) / rect.height * 2;
    const tangent = Math.tan(FOV / 2);
    return {origin: eye, direction: normal(add(add(scale(right, x * rect.width / rect.height * tangent),
      scale(up, y * tangent)), scale(direction, -1)))};
  }
  function placementHit(ray, origin, normalAxis) {
    const denominator = dot(ray.direction, normalAxis);
    if (Math.abs(denominator) < .08) return null;
    const distance = dot(sub(origin, ray.origin), normalAxis) / denominator;
    return distance > 0 && Number.isFinite(distance) ? add(ray.origin, scale(ray.direction, distance)) : null;
  }
  function placementProject(point, drag) {
    const q = sub(point, drag.eye), depth = -dot(q, drag.direction), tangent = Math.tan(FOV / 2);
    if (depth <= .001) return null;
    return [dot(q, drag.right) / (depth * tangent) * drag.rect.height / 2,
      -dot(q, drag.up) / (depth * tangent) * drag.rect.height / 2];
  }
  function placementDelta(clientX, clientY, drag) {
    if (!drag.edgeAxis) {
      const hit = placementHit(placementRay(clientX, clientY, drag), drag.origin, drag.normal);
      if (hit && drag.startHit) return sub(hit, drag.startHit);
    }
    // A mounted plane seen edge-on has only one observable movement direction.
    // Move its most visible world axis instead of dividing by a near-zero ray angle.
    const {axis, projection} = drag.edgeAxis ?? drag.visibleAxis;
    const dx = clientX - drag.startX, dy = clientY - drag.startY;
    const length = projection[0] ** 2 + projection[1] ** 2;
    const delta = [0, 0, 0];
    if (length > 1e-8) delta[axis] = (dx * projection[0] + dy * projection[1]) / length;
    return delta;
  }
  function buildPlacementGrid(drag, lightTheme) {
    if (!drag.step) return null;
    const grid = new Mesh(), step = drag.step;
    const extent = Math.min(Math.max(80, drag.radius), step * 60);
    const origin = drag.displayOrigin ?? drag.position ?? drag.origin, n = drag.normal;
    const minor = lightTheme ? rgb('#8d9eae') : rgb('#3c607f');
    const major = lightTheme ? rgb('#687f94') : rgb('#608bb2');
    // World-coordinate lattice cut by the placement plane. A free plane follows
    // the actual snapped center, so its XYZ grid coordinates meet at that center.
    for (let axis = 0; axis < 3; axis++) {
      const projected = sub(axes[axis], scale(n, n[axis])), squared = dot(projected, projected);
      if (squared < 1e-6) continue;
      const direction = normal(cross(n, axes[axis])), range = extent * Math.sqrt(squared);
      const first = Math.ceil((origin[axis] - range) / step), last = Math.floor((origin[axis] + range) / step);
      for (let i = first; i <= last; i++) {
        const delta = i * step - origin[axis], distanceSquared = delta * delta / squared;
        if (distanceSquared >= extent * extent) continue;
        const center = add(origin, scale(projected, delta / squared));
        const halfLength = Math.sqrt(extent * extent - distanceSquared);
        const a = add(center, scale(direction, -halfLength)), b = add(center, scale(direction, halfLength));
        grid.beam(a, b, i % 5 === 0 ? .5 : .3, i % 5 === 0 ? major : minor, 0, .7);
      }
    }
    return grid.array();
  }

  class Viewer {
    constructor(canvas, labels, callbacks) {
      this.canvas = canvas; this.labels = labels; this.callbacks = callbacks;
      this.status = document.getElementById('case-3d-status');
      this.gl = canvas.getContext('webgl', {antialias: true, alpha: true, depth: true, premultipliedAlpha: false});
      this.scene = null; this.frame = 0; this.colors = {}; this.meshKey = ''; this.tags = new Map(); this.view = 'iso';
      this.camera = {yaw: presets.iso[0], pitch: presets.iso[1], distance: 800, target: [0, 0, 0], autoFit: true};
      this.ready = false;
      this.software = !this.gl;
      if (this.software) {
        this.context2d = canvas.getContext('2d', {alpha: true});
        if (!this.context2d) { this.fail('3D-перегляд недоступний у цьому браузері.'); return; }
        this.ready = true; canvas.dataset.renderer = 'software3d';
        this.status.hidden = true; this.status.textContent = '';
      } else {
        try { this.setup(); } catch (error) { this.fail(`Не вдалося запустити 3D: ${error.message}`); return; }
      }
      this.bind();
      this.resizeObserver = new ResizeObserver(() => { if (this.scene && this.camera.autoFit) this.camera.distance = this.fitDistance(); this.invalidate(); });
      this.resizeObserver.observe(canvas);
      this.themeObserver = new MutationObserver(() => { if (this.scene) { this.meshKey = ''; this.update(this.scene); } });
      this.themeObserver.observe(document.documentElement, {attributes: true, attributeFilter: ['class']});
      canvas.addEventListener('webglcontextlost', event => { event.preventDefault(); this.cancelDrag(); this.ready = false; this.fail('3D-перегляд призупинено.'); });
      canvas.addEventListener('webglcontextrestored', () => { try { this.setup(); this.meshKey = ''; this.update(this.scene); } catch (error) { this.fail(error.message); } });
    }
    fail(message) { this.canvas.dataset.renderer = 'unavailable'; this.status.hidden = false; this.status.textContent = message; }
    setup() {
      const gl = this.gl;
      const compile = (type, code) => { const shader = gl.createShader(type); gl.shaderSource(shader, code); gl.compileShader(shader);
        if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader)); return shader; };
      const program = gl.createProgram(), vs = compile(gl.VERTEX_SHADER, vertexShader), fs = compile(gl.FRAGMENT_SHADER, fragmentShader);
      gl.attachShader(program, vs); gl.attachShader(program, fs); gl.linkProgram(program); gl.deleteShader(vs); gl.deleteShader(fs);
      if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program));
      this.program = program; this.mvpUniform = gl.getUniformLocation(program, 'uMvp'); this.pickUniform = gl.getUniformLocation(program, 'uPicking');
      this.attributes = [['aPosition', 3, 0], ['aNormal', 3, 3], ['aColor', 3, 6], ['aEmission', 1, 9], ['aId', 1, 10]]
        .map(([name, size, offset]) => [gl.getAttribLocation(program, name), size, offset]);
      this.solidBuffer = gl.createBuffer(); this.ledBuffer = gl.createBuffer();
      this.pickBuffer = gl.createFramebuffer(); this.pickTexture = gl.createTexture(); this.pickDepth = gl.createRenderbuffer();
      this.pickSize = ''; this.ready = true; this.canvas.dataset.renderer = 'webgl'; this.status.hidden = true; this.status.textContent = '';
      gl.enable(gl.DEPTH_TEST); gl.depthFunc(gl.LEQUAL); gl.disable(gl.CULL_FACE); gl.disable(gl.BLEND);
    }
    direction() { const {yaw, pitch} = this.camera; return [Math.cos(yaw) * Math.cos(pitch), Math.sin(yaw) * Math.cos(pitch), Math.sin(pitch)]; }
    fitDistance() {
      if (!this.scene) return 800;
      const box = this.canvas.getBoundingClientRect(), aspect = (box.width || 600) / (box.height || 500);
      const z = this.direction(), x = normal(cross([0, 0, 1], z)), y = cross(z, x);
      const tangent = Math.tan(FOV / 2), bounds = this.bounds ?? measureSceneBounds(this.scene);
      let distance = 0;
      for (const point of bounds.points) {
        const p = sub(point, this.camera.target);
        distance = Math.max(distance, dot(p, z) + Math.max(Math.abs(dot(p, x)) / (tangent * aspect), Math.abs(dot(p, y)) / tangent));
      }
      return Math.max(bounds.radius * .1, distance) * 1.16;
    }
    setView(view, notify = false) {
      if (this.componentDrag) return;
      this.view = view;
      if (this.scene) this.scene.view = view;
      if (view !== 'free') {
        const angles = presets[view] || presets.iso;
        this.camera.yaw = angles[0]; this.camera.pitch = angles[1];
        this.camera.target = this.bounds ? [...this.bounds.center] : scale(this.scene?.dimensions ?? [391, 205, 325], .5);
        this.camera.distance = this.fitDistance(); this.camera.autoFit = true;
      }
      if (notify) this.callbacks.onViewChange?.(view);
      this.invalidate();
    }
    freeView() {
      if (this.view !== 'free') { this.view = 'free'; if (this.scene) this.scene.view = 'free'; this.callbacks.onViewChange?.('free'); }
      this.camera.autoFit = false;
    }
    zoom(factor) {
      if (!this.scene || this.componentDrag) return;
      const radius = this.bounds.radius;
      this.camera.distance = clamp(this.camera.distance * factor, radius * .45, radius * 12);
      this.camera.autoFit = false; this.invalidate();
    }
    update(scene) {
      if (!scene || !this.ready) return;
      const oldDimensions = this.scene?.dimensions.join(','), oldBounds = this.bounds?.key;
      const key = JSON.stringify({...scene, view: undefined}) + (this.componentDrag?.grid ? `:drag:${this.componentDrag.id}:${this.componentDrag.step}` : '');
      this.scene = scene;
      if (key !== this.meshKey) {
        this.meshKey = key;
        this.bounds = measureSceneBounds(scene);
        this.geometry = buildGeometry(scene, document.documentElement.classList.contains('light-theme'));
        if (this.componentDrag?.grid) {
          const drag = this.componentDrag, object = this.objects().find(item => item.id === drag.id);
          drag.grid = buildPlacementGrid({...drag, displayOrigin: object?.position ?? drag.position ?? drag.origin}, document.documentElement.classList.contains('light-theme'));
          const original = this.geometry.solid, grid = drag.grid;
          this.geometry.solid = new Float32Array(original.length + grid.length);
          this.geometry.solid.set(original); this.geometry.solid.set(grid, original.length);
        }
        if (!this.software) {
          const gl = this.gl;
          gl.bindBuffer(gl.ARRAY_BUFFER, this.solidBuffer); gl.bufferData(gl.ARRAY_BUFFER, this.geometry.solid, gl.STATIC_DRAW);
        }
        this.syncLabels(); this.setLights(this.colors);
        this.canvas.dataset.objects = String(scene.zones.length);
      }
      if (!this.componentDrag && (oldDimensions !== scene.dimensions.join(',') || this.camera.autoFit && oldBounds !== this.bounds.key)) {
        this.camera.target = [...this.bounds.center]; this.camera.distance = this.fitDistance(); this.camera.autoFit = true;
      }
      if (scene.view !== this.view) this.setView(scene.view);
      this.invalidate();
    }
    setLights(colors) {
      this.colors = colors || {};
      if (!this.ready || !this.geometry) return;
      const array = this.geometry.leds;
      for (const range of this.geometry.lightRanges) {
        const color = this.colors[range.channel]?.[range.sample] ?? [.04, .07, .10];
        for (let i = range.start; i < range.end; i += 11) { array[i + 6] = color[0]; array[i + 7] = color[1]; array[i + 8] = color[2]; }
      }
      if (!this.software) {
        const gl = this.gl; gl.bindBuffer(gl.ARRAY_BUFFER, this.ledBuffer); gl.bufferData(gl.ARRAY_BUFFER, array, gl.DYNAMIC_DRAW);
      }
      this.invalidate();
    }
    objects() { return this.scene ? [...this.scene.zones, ...sceneComponents(this.scene)] : []; }
    syncLabels() {
      const ids = new Set(this.objects().map(zone => zone.id));
      for (const [id, button] of this.tags) if (!ids.has(id)) { button.remove(); this.tags.delete(id); }
      for (const zone of this.objects()) {
        let button = this.tags.get(zone.id);
        if (!button) {
          button = document.createElement('button'); button.type = 'button'; button.className = 'case-3d-tag';
          button.addEventListener('pointerdown', event => this.startPointer(event, zone.id));
          button.addEventListener('click', event => { if (event.detail === 0 && !this.componentDrag) this.callbacks.onSelect?.(zone.id); });
          this.labels.append(button); this.tags.set(zone.id, button);
        }
        const order = (this.scene.route ?? []).indexOf(zone.id);
        button.textContent = zone.kind === 'component' ? zone.shortLabel : `${order >= 0 ? `${order + 1} · ` : ''}${String(zone.id).padStart(2, '0')}`;
        button.dataset.component = String(zone.kind === 'component');
        button.setAttribute('aria-label', zone.label); button.title = zone.label;
        button.setAttribute('aria-pressed', String(zone.id === this.scene.selected));
      }
    }
    invalidate() {
      if (!this.ready || this.frame) return;
      this.frame = requestAnimationFrame(() => { this.frame = 0; if (!document.hidden) this.draw(); });
    }
    prepare() {
      if (!this.scene || !this.geometry || this.canvas.closest('[hidden]')) return false;
      const rect = this.canvas.getBoundingClientRect(); if (!rect.width || !rect.height) return false;
      const ratio = this.software ? Math.min(1, 900 / rect.width, 700 / rect.height) : Math.min(window.devicePixelRatio || 1, 2);
      const width = Math.max(1, Math.round(rect.width * ratio)), height = Math.max(1, Math.round(rect.height * ratio));
      if (this.canvas.width !== width || this.canvas.height !== height) { this.canvas.width = width; this.canvas.height = height; }
      const direction = this.direction(), eye = add(this.camera.target, scale(direction, this.camera.distance));
      const {center, radius} = this.bounds, centerDepth = dot(sub(eye, center), direction);
      const near = Math.max(.05, Math.min(radius * .1, (centerDepth - radius) * .5));
      const far = Math.max(near + 1, centerDepth + radius * 1.25, radius * 2);
      this.mvp = multiply(perspective(width / height, near, far), lookAt(eye, this.camera.target));
      return true;
    }
    renderSoftware() {
      const width = this.canvas.width, height = this.canvas.height, length = width * height;
      const cameraKey = `${width}:${height}:${this.mvp.join(',')}`;
      if (!this.softwareBase || this.softwareBase.geometry !== this.geometry || this.softwareBase.cameraKey !== cameraKey) {
        const image = this.context2d.createImageData(width, height), depth = new Float32Array(length), ids = new Uint8Array(length);
        depth.fill(Infinity);
        rasterizeTriangles(this.geometry.solid, this.mvp, width, height, image.data, depth, ids);
        this.softwareBase = {geometry: this.geometry, cameraKey, image, depth, ids};
      }
      if (!this.softwareImage || this.softwareImage.width !== width || this.softwareImage.height !== height) {
        this.softwareImage = this.context2d.createImageData(width, height);
        this.softwareDepth = new Float32Array(length); this.softwareIds = new Uint8Array(length);
      }
      this.softwareImage.data.set(this.softwareBase.image.data);
      this.softwareDepth.set(this.softwareBase.depth); this.softwareIds.set(this.softwareBase.ids);
      rasterizeTriangles(this.geometry.leds, this.mvp, width, height, this.softwareImage.data, this.softwareDepth, this.softwareIds);
      this.context2d.putImageData(this.softwareImage, 0, 0);
    }
    drawBuffer(buffer, array) {
      if (!array.length) return;
      const gl = this.gl; gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
      for (const [location, size, offset] of this.attributes) { gl.enableVertexAttribArray(location); gl.vertexAttribPointer(location, size, gl.FLOAT, false, 44, offset * 4); }
      gl.drawArrays(gl.TRIANGLES, 0, array.length / 11);
    }
    render(picking) {
      const gl = this.gl;
      gl.viewport(0, 0, this.canvas.width, this.canvas.height); gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      gl.useProgram(this.program); gl.uniformMatrix4fv(this.mvpUniform, false, this.mvp); gl.uniform1i(this.pickUniform, picking ? 1 : 0);
      this.drawBuffer(this.solidBuffer, this.geometry.solid); this.drawBuffer(this.ledBuffer, this.geometry.leds);
    }
    draw() {
      if (!this.ready || !this.prepare()) return;
      if (this.software) {
        const now = performance.now();
        if (this.softwareLastFrame && now - this.softwareLastFrame < 40) { this.invalidate(); return; }
        this.softwareLastFrame = now; this.renderSoftware();
      } else { this.gl.bindFramebuffer(this.gl.FRAMEBUFFER, null); this.render(false); }
      const rect = this.canvas.getBoundingClientRect(), m = this.mvp, projected = [];
      for (const zone of this.objects()) {
        // Keep the hub visible when the fan has central LEDs.
        const p = zone.kind === 'fan' && fanLedCounts(zone.samples, zone.ledLayout, zone.ledCounts).hub > 0
          ? transform(zone.position, zone.basis, [zone.half[0] * .88, -zone.half[1] * .88, zone.half[2] + 3])
          : zone.position;
        const v = [0, 1, 2, 3].map(r => m[r] * p[0] + m[r + 4] * p[1] + m[r + 8] * p[2] + m[r + 12]);
        const tag = this.tags.get(zone.id), x = v[0] / v[3], y = v[1] / v[3], z = v[2] / v[3];
        tag.hidden = v[3] <= 0 || z < -1 || z > 1 || Math.abs(x) > 1.05 || Math.abs(y) > 1.05 ||
          zone.kind === 'component' && zone.id !== this.scene.selected && zone.id !== this.hoveredObject && zone.id !== this.componentDrag?.id;
        const cx = (x * .5 + .5) * rect.width, cy = (-y * .5 + .5) * rect.height;
        tag.style.left = `${cx}px`; tag.style.top = `${cy}px`;
        if (!tag.hidden) projected.push({tag, cx, cy, depth: v[3]});
      }
      // Numbered locators are editor controls. Where they overlap, the nearer
      // physical zone wins rather than DOM/channel order selecting a hidden one.
      const placed = [];
      projected.sort((a, b) => a.depth - b.depth).forEach((item, index) => {
        const width = Math.max(28, item.tag.offsetWidth), height = Math.max(24, item.tag.offsetHeight);
        item.tag.style.zIndex = String(projected.length - index);
        item.tag.hidden = placed.some(other => Math.abs(item.cx - other.cx) < (width + other.width) / 2 + 2 &&
          Math.abs(item.cy - other.cy) < (height + other.height) / 2 + 2);
        if (!item.tag.hidden) placed.push({...item, width, height});
      });
    }
    pick(clientX, clientY) {
      if (!this.ready || !this.prepare()) return 0;
      if (this.software) {
        this.renderSoftware();
        const rect = this.canvas.getBoundingClientRect();
        const x = clamp(Math.floor((clientX - rect.left) / rect.width * this.canvas.width), 0, this.canvas.width - 1);
        const y = clamp(Math.floor((clientY - rect.top) / rect.height * this.canvas.height), 0, this.canvas.height - 1);
        return this.softwareIds[y * this.canvas.width + x];
      }
      const gl = this.gl, size = `${this.canvas.width}:${this.canvas.height}`;
      gl.bindFramebuffer(gl.FRAMEBUFFER, this.pickBuffer);
      if (size !== this.pickSize) {
        this.pickSize = size; gl.bindTexture(gl.TEXTURE_2D, this.pickTexture);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, this.canvas.width, this.canvas.height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, this.pickTexture, 0);
        gl.bindRenderbuffer(gl.RENDERBUFFER, this.pickDepth); gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT16, this.canvas.width, this.canvas.height);
        gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, this.pickDepth);
      }
      gl.disable(gl.DITHER); this.render(true);
      const rect = this.canvas.getBoundingClientRect(), pixel = new Uint8Array(4);
      const x = clamp(Math.floor((clientX - rect.left) / rect.width * this.canvas.width), 0, this.canvas.width - 1);
      const y = clamp(Math.floor((rect.bottom - clientY) / rect.height * this.canvas.height), 0, this.canvas.height - 1);
      gl.readPixels(x, y, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel); gl.enable(gl.DITHER); gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      return pixel[0];
    }
    pan(dx, dy) {
      if (this.componentDrag) return;
      const direction = this.direction(), right = normal(cross([0, 0, 1], direction)), up = cross(direction, right);
      const unit = this.camera.distance * 2 * Math.tan(FOV / 2) / Math.max(1, this.canvas.clientHeight);
      this.camera.target = add(this.camera.target, add(scale(right, -dx * unit), scale(up, dy * unit))); this.freeView();
    }
    startPointer(event, labelId = 0) {
      if (!this.ready || !this.scene || this.pointer || ![0, 1, 2].includes(event.button)) return;
      event.preventDefault(); this.canvas.focus({preventScroll: true});
      const pan = event.button !== 0 || event.shiftKey;
      const picked = pan ? 0 : labelId || this.pick(event.clientX, event.clientY);
      const zone = this.objects().some(item => item.id === picked) ? picked : 0;
      this.pointer = {id: event.pointerId, x: event.clientX, y: event.clientY, startX: event.clientX, startY: event.clientY,
        zone, select: !pan, mode: pan ? 'pan' : zone && this.callbacks.onDragStart ? 'component' : 'orbit', moved: false};
      this.canvas.setPointerCapture(event.pointerId);
    }
    beginComponentDrag(pointer) {
      const camera = {...this.camera, target: [...this.camera.target]}, rect = this.canvas.getBoundingClientRect();
      const direction = this.direction(), right = normal(cross([0, 0, 1], direction)), up = cross(direction, right);
      // Mark and freeze before the callback: selecting its channel may synchronously redraw the app.
      const drag = this.componentDrag = {id: pointer.zone, camera, rect, direction, right, up,
        eye: add(camera.target, scale(direction, camera.distance)), startX: pointer.startX, startY: pointer.startY,
        radius: this.bounds.radius, started: false, frame: 0, grid: null};
      this.camera.autoFit = false;
      let setup;
      try { setup = this.callbacks.onDragStart(pointer.zone); }
      catch (error) { this.componentDrag = null; Object.assign(this.camera, camera); throw error; }
      if (!setup) {
        this.componentDrag = null; Object.assign(this.camera, camera); pointer.mode = 'blocked'; return false;
      }
      drag.started = true;
      if (!Array.isArray(setup.position) || setup.position.length !== 3 || !setup.position.every(Number.isFinite)) {
        this.finishPointer(true); return false;
      }
      drag.origin = [...setup.position]; drag.position = [...setup.position];
      drag.fixed = Number.isInteger(setup.fixed) && setup.fixed >= 0 && setup.fixed < 3 ? setup.fixed : null;
      drag.step = Number.isFinite(setup.step) && setup.step > 0 ? setup.step : 0;
      drag.normal = drag.fixed === null ? direction : axes[drag.fixed];
      drag.startHit = placementHit(placementRay(pointer.startX, pointer.startY, drag), drag.origin, drag.normal);
      const center = placementProject(drag.origin, drag);
      const candidates = axes.map((axis, index) => ({axis: index, projection: placementProject(add(drag.origin, axis), drag)}))
        .filter(item => item.axis !== drag.fixed && item.projection && center)
        .map(item => ({axis: item.axis, projection: sub(item.projection, center)}))
        .sort((a, b) => Math.hypot(...b.projection) - Math.hypot(...a.projection));
      drag.visibleAxis = candidates[0] ?? {axis: drag.fixed === 0 ? 1 : 0, projection: [0, 0]};
      if (!drag.startHit || drag.fixed !== null && Math.abs(dot(direction, drag.normal)) < .15) drag.edgeAxis = drag.visibleAxis;
      drag.grid = buildPlacementGrid(drag, document.documentElement.classList.contains('light-theme'));
      this.canvas.classList.add('is-moving-zone');
      this.canvas.classList.remove('is-dragging', 'can-move-zone');
      this.tags.get(drag.id)?.setAttribute('data-dragging', 'true');
      this.update(this.scene);
      return true;
    }
    moveComponent(clientX, clientY) {
      const drag = this.componentDrag;
      if (!drag?.started) return;
      const delta = placementDelta(clientX, clientY, drag);
      const candidate = drag.origin.map((value, axis) => {
        if (axis === drag.fixed) return value;
        const next = value + delta[axis];
        return drag.step ? Math.round(next / drag.step) * drag.step : next;
      });
      if (!candidate.every(Number.isFinite) || drag.lastRequested?.every((value, axis) => Math.abs(value - candidate[axis]) < 1e-7)) return;
      drag.lastRequested = candidate;
      const actual = this.callbacks.onDragMove?.(drag.id, [...candidate]);
      if (this.componentDrag !== drag) return;
      const valid = Array.isArray(actual) && actual.length === 3 && actual.every(Number.isFinite);
      const zone = this.objects().find(item => item.id === drag.id);
      drag.position = valid ? [...actual] : [...(zone?.position ?? candidate)];
      if (valid && zone && zone.position.some((value, axis) => Math.abs(value - actual[axis]) > 1e-7)) {
        if (zone.kind === 'component') this.update({...this.scene, components: sceneComponents(this.scene).map(item => item.id === drag.id ? {...item, position: [...actual]} : item)});
        else this.update({...this.scene, zones: this.scene.zones.map(item => item.id === drag.id ? {...item, position: [...actual]} : item)});
      }
      this.invalidate();
    }
    queueComponentMove(clientX, clientY) {
      const drag = this.componentDrag;
      if (!drag?.started) return;
      drag.pending = [clientX, clientY];
      if (drag.frame) return;
      const paint = now => {
        if (this.componentDrag !== drag) return;
        if (drag.lastFrame && now - drag.lastFrame < (this.software ? 40 : 16)) { drag.frame = requestAnimationFrame(paint); return; }
        drag.frame = 0; drag.lastFrame = now;
        const point = drag.pending; drag.pending = null;
        if (point) this.moveComponent(...point);
      };
      drag.frame = requestAnimationFrame(paint);
    }
    finishPointer(cancelled, event = null) {
      const pointer = this.pointer;
      if (!pointer || this.finishingPointer) return false;
      this.finishingPointer = true;
      const drag = this.componentDrag;
      try {
        if (drag?.frame) { cancelAnimationFrame(drag.frame); drag.frame = 0; }
        if (drag?.started && !cancelled) {
          const point = event ? [event.clientX, event.clientY] : drag.pending;
          if (point) this.moveComponent(...point);
        }
        this.pointer = null;
        if (drag?.started) this.callbacks.onDragEnd?.(drag.id, !!cancelled);
        else if (!cancelled && !pointer.moved && pointer.select && this.objects().some(zone => zone.id === pointer.zone))
          this.callbacks.onSelect?.(pointer.zone);
      } finally {
        this.pointer = null; this.componentDrag = null;
        if (drag) { Object.assign(this.camera, drag.camera, {target: [...drag.camera.target]}); this.tags.get(drag.id)?.removeAttribute('data-dragging'); }
        this.canvas.classList.remove('is-moving-zone', 'is-dragging', 'can-move-zone');
        if (this.canvas.hasPointerCapture?.(pointer.id)) this.canvas.releasePointerCapture(pointer.id);
        this.finishingPointer = false;
        if (drag && this.scene) this.update(this.scene);
        this.invalidate();
      }
      return !!drag?.started;
    }
    cancelDrag() { return this.finishPointer(true); }
    hoverZone(clientX, clientY) {
      if (this.pointer || !this.callbacks.onDragStart || !this.ready) return;
      const now = performance.now();
      if (this.hoverTime && now - this.hoverTime < 90) return;
      this.hoverTime = now;
      const id = this.pick(clientX, clientY);
      const object = this.objects().find(zone => zone.id === id);
      this.hoveredObject = object?.id ?? 0;
      this.canvas.classList.toggle('can-move-zone', !!object);
      if (!this.controlTitle) this.controlTitle = this.canvas.title;
      this.canvas.title = object?.kind === 'component' ? `${object.label} · Перетягніть для переміщення` : this.controlTitle;
      this.invalidate();
    }

    bind() {
      const canvas = this.canvas;
      canvas.addEventListener('contextmenu', event => event.preventDefault());
      this.labels.addEventListener('contextmenu', event => event.preventDefault());
      canvas.addEventListener('pointerdown', event => this.startPointer(event));
      canvas.addEventListener('pointermove', event => {
        const p = this.pointer;
        if (!p) { this.hoverZone(event.clientX, event.clientY); return; }
        if (p.id !== event.pointerId) return;
        if (!p.moved && Math.hypot(event.clientX - p.startX, event.clientY - p.startY) < 4) return;
        if (!p.moved) {
          p.moved = true;
          if (p.mode === 'component') this.beginComponentDrag(p);
          else if (p.mode !== 'blocked') canvas.classList.add('is-dragging');
        }
        if (p.mode === 'component' && this.componentDrag) this.queueComponentMove(event.clientX, event.clientY);
        else if (p.mode === 'pan') this.pan(event.clientX - p.x, event.clientY - p.y);
        else if (p.mode === 'orbit') {
          this.camera.yaw -= (event.clientX - p.x) * .008;
          this.camera.pitch = clamp(this.camera.pitch + (event.clientY - p.y) * .008, -Math.PI / 2 + .001, Math.PI / 2 - .001);
          this.freeView();
        }
        p.x = event.clientX; p.y = event.clientY; this.invalidate();
      });
      canvas.parentElement.addEventListener('pointerleave', () => { canvas.classList.remove('can-move-zone'); this.hoveredObject = 0; if (this.controlTitle) canvas.title = this.controlTitle; this.invalidate(); });
      for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) canvas.addEventListener(type, event => {
        if (this.pointer?.id === event.pointerId) this.finishPointer(type !== 'pointerup', event);
      });
      canvas.addEventListener('wheel', event => { event.preventDefault(); if (!this.componentDrag) this.zoom(Math.exp(clamp(event.deltaY, -300, 300) * .0015)); }, {passive: false});
      canvas.addEventListener('keydown', event => {
        if (this.componentDrag) {
          if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); this.cancelDrag(); }
          else if (['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', '+', '=', '-', 'Home'].includes(event.key) || /^[1-8]$/.test(event.key)) event.preventDefault();
          return;
        }
        const move = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]}[event.key];
        if (move) {
          event.preventDefault();
          if (event.shiftKey) this.pan(move[0] * 18, move[1] * 18);
          else { this.camera.yaw -= move[0] * .12; this.camera.pitch = clamp(this.camera.pitch + move[1] * .12, -1.569, 1.569); this.freeView(); }
          this.invalidate();
        } else if (event.key === '+' || event.key === '=') { event.preventDefault(); this.zoom(.85); }
        else if (event.key === '-') { event.preventDefault(); this.zoom(1.18); }
        else if (event.key === 'Home') { event.preventDefault(); this.setView('iso', true); }
        else if (/^[1-8]$/.test(event.key) && this.scene?.zones.some(zone => zone.id === Number(event.key))) {
          event.preventDefault(); this.callbacks.onSelect?.(Number(event.key));
        }
      });
      document.getElementById('case-3d-fit').addEventListener('click', () => {
        if (this.componentDrag) return;
        this.camera.target = [...this.bounds.center]; this.camera.distance = this.fitDistance(); this.camera.autoFit = true; this.invalidate();
      });
      document.getElementById('case-3d-zoom-in').addEventListener('click', () => this.zoom(.85));
      document.getElementById('case-3d-zoom-out').addEventListener('click', () => this.zoom(1.18));
      document.addEventListener('keydown', event => { if (event.key === 'Escape' && this.componentDrag) { event.preventDefault(); this.cancelDrag(); } });
      document.addEventListener('visibilitychange', () => { if (document.hidden) this.cancelDrag(); else this.invalidate(); });
      window.addEventListener('blur', () => this.cancelDrag());
    }
  }
  window.LightCase3D = {fanLedCounts, fanLedPoint, componentDefinitions, create: (canvas, labels, callbacks) => new Viewer(canvas, labels, callbacks)};
})();

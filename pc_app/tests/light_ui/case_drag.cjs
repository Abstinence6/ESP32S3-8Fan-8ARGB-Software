// Focused, dependency-free math/state checks. Actual shaders are checked in browser by the integrating agent.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
class Element {
  constructor() { this.dataset = {}; this.style = {}; this.attrs = {}; this.children = []; this.events = {}; this.hidden = false; this.offsetWidth = 30; this.offsetHeight = 28; this.clientHeight = 500; this.classes = new Set(); this.classList = {contains: v => this.classes.has(v), add: (...v) => v.forEach(x => this.classes.add(x)), remove: (...v) => v.forEach(x => this.classes.delete(x)), toggle: (v, yes) => yes ? this.classes.add(v) : this.classes.delete(v)}; }
  addEventListener(name, cb) { this.events[name] = cb; }
  setAttribute(key, value) { this.attrs[key] = value; }
  append(child) { this.children.push(child); }
  remove() {}
  removeAttribute(key) { delete this.attrs[key]; }
  setPointerCapture(id) { this.capture = id; }
  hasPointerCapture(id) { return this.capture === id; }
  releasePointerCapture(id) { this.capture = null; this.events.lostpointercapture?.({pointerId:id}); }
  focus() {}
  closest() { return null; }
  getBoundingClientRect() { return {left: 0, top: 0, right: 600, bottom: 500, width: 600, height: 500}; }
}
const nodes = new Map(), get = id => { if (!nodes.has(id)) nodes.set(id, new Element()); return nodes.get(id); };
const calls = [], gl = new Proxy({}, {get(object, name) {
  if (name in object) return object[name];
  if (/^[A-Z_0-9]+$/.test(name)) return object[name] = name;
  if (name === 'getShaderParameter' || name === 'getProgramParameter') return () => true;
  if (name === 'getAttribLocation') return () => 0;
  if (name.startsWith('create') || name === 'getUniformLocation') return () => ({});
  return (...args) => { if (name === 'bufferData') calls.push(args); };
}});
const canvas = get('case-3d'); canvas.getContext = () => gl; canvas.parentElement = new Element();
const raf = new Map(); let nextRaf = 0;
const observerCallbacks = [];
const document = {hidden: false, documentElement: new Element(), getElementById: get,
  createElement: () => new Element(), addEventListener() {}};
const context = {document, window: {devicePixelRatio: 1, addEventListener() {}}, Float32Array, Uint8Array, Map, Set, Math, JSON,
  requestAnimationFrame: callback => { raf.set(++nextRaf, callback); return nextRaf; },
  cancelAnimationFrame: id => raf.delete(id), performance: {now: () => 100},
  ResizeObserver: class {observe() {}},
  MutationObserver: class {constructor(callback) { observerCallbacks.push(callback); } observe() {}}};
vm.createContext(context);
vm.runInContext(fs.readFileSync(path.resolve(__dirname, '../../light/static/case-3d.js'), 'utf8'), context);

const starts = [], moves = [], ends = [], selections = [], views = [];
let current, saved, fixedAxis = 0, step = 10;
const viewer = context.window.LightCase3D.create(canvas, get('case-3d-labels'), {
  onSelect: id => selections.push(id), onViewChange: view => views.push(view),
  onDragStart(id) {
    starts.push(id); saved = structuredClone(current);
    const object = viewer.objects().find(item => item.id === id);
    current = {...current, selected:id}; viewer.update(current);
    return {position:[...object.position], fixed: id > 100 ? null : fixedAxis, step};
  },
  onDragMove(id, candidate) {
    moves.push({id, candidate:[...candidate]});
    const actual = candidate.map((value, axis) => axis === fixedAxis && id < 100 ? value : Math.max(0, Math.min(500, value)));
    if (id > 100) current = {...current, components: viewer.objects().filter(item => item.kind === 'component').map(item => item.id === id ? {...item,position:actual} : item)};
    else current = {...current, zones: current.zones.map(item => item.id === id ? {...item,position:actual} : item)};
    viewer.update(current); return actual;
  },
  onDragEnd(id,cancelled) { ends.push({id,cancelled}); if(cancelled) current=saved; viewer.update(current); },
});
const zone = {id:3,position:[378,100,167],basis:[[0,1,0],[0,0,1],[1,0,0]],half:[60,60,12.5],kind:'fan',samples:24,angle:0,label:'ARGB03'};
current = {dimensions:[391,205,325],appearance:'atx',selected:3,view:'front',route:[],zones:[zone]};
viewer.update(current);
let pickedId = 3; viewer.pick = () => pickedId;
const event = (x,y,extra={}) => ({pointerId:1,clientX:x,clientY:y,button:0,shiftKey:false,preventDefault(){},stopPropagation(){},...extra});
let clock=100;
function flush() { for(let i=0;i<4;i++){const pending=[...raf.entries()];raf.clear();clock+=50;for(const [,cb]of pending)cb(clock);} }
function pose() { return JSON.stringify([viewer.camera.yaw,viewer.camera.pitch,viewer.camera.distance,viewer.camera.target,viewer.view]); }
const beforePose=pose();
canvas.events.pointerdown(event(300,250));
canvas.events.pointermove(event(340,210)); flush();
assert.equal(starts.length,1); assert.ok(moves.length>=1);
assert.equal(moves.at(-1).candidate[0],378,'fixed mount axis immutable');
assert.equal(moves.at(-1).candidate[1]%10,0); assert.equal(moves.at(-1).candidate[2]%10,0);
assert.equal(pose(),beforePose,'camera frozen through synchronous root redraw');
assert.ok(viewer.componentDrag.grid.length>0,'active placement grid exists');
const duringPose=pose(); viewer.zoom(.5);viewer.pan(20,20);viewer.setView('top');assert.equal(pose(),duringPose);
canvas.events.pointerup(event(340,210));flush();
assert.deepEqual(ends,[{id:3,cancelled:false}]); assert.equal(selections.length,0,'drag does not select again');
assert.equal(pose(),beforePose,'release preserves camera');assert.equal(viewer.componentDrag,null);
// Label drag + Escape performs one rollback despite subsequent capture/up events.
const committed=JSON.stringify(current.zones);
viewer.tags.get(3).events.pointerdown(event(300,250));
canvas.events.pointermove(event(260,270));flush();
canvas.events.keydown(event(0,0,{key:'Escape'}));
canvas.events.pointerup(event(260,270));
assert.deepEqual(ends.at(-1),{id:3,cancelled:true});assert.equal(ends.length,2);
assert.equal(JSON.stringify(current.zones),committed,'cancel restores model');
// Ordinary click selects once; empty-space drag still orbits.
canvas.events.pointerdown(event(300,250));canvas.events.pointerup(event(301,250));
assert.deepEqual(selections,[3]);
pickedId=0;const oldYaw=viewer.camera.yaw;
canvas.events.pointerdown(event(200,150));canvas.events.pointermove(event(230,170));canvas.events.pointerup(event(230,170));
assert.notEqual(viewer.camera.yaw,oldYaw);assert.equal(viewer.view,'free');assert.equal(starts.length,2);
// Exactly edge-on front mount: move only visible Z, never explode Y.
pickedId=3;viewer.setView('left');current={...current,view:'left'};const startPosition=[...current.zones[0].position];
canvas.events.pointerdown(event(300,250));canvas.events.pointermove(event(420,210));flush();
assert.ok(viewer.componentDrag.edgeAxis,'edge-on fallback active');
assert.equal(moves.at(-1).candidate[0],startPosition[0]);assert.equal(moves.at(-1).candidate[1],Math.round(startPosition[1]/10)*10);
assert.ok(moves.at(-1).candidate.every(v=>Number.isFinite(v)&&Math.abs(v)<1000));
viewer.cancelDrag();assert.deepEqual(ends.at(-1),{id:3,cancelled:true});
// Free movement snaps all world coordinates; step0 disables snapping.
fixedAxis=null;viewer.setView('iso');current={...current,view:'iso'};
canvas.events.pointerdown(event(300,250));canvas.events.pointermove(event(331,224));flush();
assert.ok(moves.at(-1).candidate.every(v=>v%10===0));viewer.cancelDrag();
step=0;canvas.events.pointerdown(event(300,250));canvas.events.pointermove(event(331,224));flush();
assert.ok(moves.at(-1).candidate.some(v=>Math.abs(v-Math.round(v))>.001));assert.equal(viewer.componentDrag.grid,null);viewer.cancelDrag();
// Every PC group has its own picking ID and translation preserves its mesh shape.
const definitions=context.window.LightCase3D.componentDefinitions(current.dimensions,'atx');
assert.deepEqual([...definitions.map(part=>part.id)],[101,102,103,104,105]);
function vertices(id){const out=[];for(let i=0;i<viewer.geometry.solid.length;i+=11)if(viewer.geometry.solid[i+10]===id)out.push(...viewer.geometry.solid.slice(i,i+3));return out;}
const gpuBefore=vertices(102);assert.ok(gpuBefore.length>0);
const gpu=definitions.find(part=>part.id===102),shift=[-20,-10,25];
current={...current,components:definitions.map(part=>({...part,position:part.id===102?part.position.map((v,i)=>v+shift[i]):part.position}))};viewer.update(current);
const gpuAfter=vertices(102);assert.equal(gpuBefore.length,gpuAfter.length);
for(let i=0;i<gpuBefore.length;i++)assert.ok(Math.abs(gpuAfter[i]-gpuBefore[i]-shift[i%3])<.0001);
pickedId=102;step=10;const pcPose=pose();
canvas.events.pointerdown(event(300,250));canvas.events.pointermove(event(320,220));flush();
assert.equal(starts.at(-1),102);assert.equal(moves.at(-1).id,102);assert.equal(pose(),pcPose);
canvas.events.pointerup(event(320,220));assert.deepEqual(ends.at(-1),{id:102,cancelled:false});
assert.ok(viewer.objects().find(item=>item.id===102));
console.log('Mounted/free/edge-on math, grid snapping/off, label drag, click/orbit separation, camera freeze, exactly-once commit/cancel, PC group IDs/translations and PC dragging passed.');

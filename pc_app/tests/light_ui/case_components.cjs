'use strict';

// Focused PC-component bridge checks using the actual app functions and the
// renderer's exported component definitions. DOM/storage/network are boundaries.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const sourcePath = process.argv[2] || path.resolve(__dirname, '../../light/static/app.js');
const source = fs.readFileSync(sourcePath, 'utf8');
const html = fs.readFileSync(path.join(path.dirname(sourcePath), 'index.html'), 'utf8');
const renderer = fs.readFileSync(path.join(path.dirname(sourcePath), 'case-3d.js'), 'utf8');
const extract = name => {
  const start = source.indexOf(`function ${name}(`);
  assert.notEqual(start, -1, `Missing ${name}`);
  const end = source.indexOf('\n}', start);
  assert.notEqual(end, -1, `Missing end of ${name}`);
  return source.slice(start, end + 2);
};
const declaration = prefix => {
  const start = source.indexOf(prefix);
  assert.notEqual(start, -1, `Missing ${prefix}`);
  return source.slice(start, source.indexOf(';', start) + 1);
};
const between = (start, end) => {
  const first = source.indexOf(start), last = source.indexOf(end, first + start.length);
  assert.ok(first >= 0 && last > first, `Missing bounded source ${start}`);
  return source.slice(first, last);
};
const axisAttrs = {};
for (const axis of 'xyz') {
  const tag = html.match(new RegExp(`<input id="case-pc-${axis}"[^>]*>`));
  assert.ok(tag, `Missing inspector ${axis}`);
  axisAttrs[`case-pc-${axis}`] = Object.fromEntries([...tag[0].matchAll(/([\w-]+)="([^"]*)"/g)].map(m => [m[1], m[2]]));
}
const functions = ['defaultCase', 'parseCase', 'restoreCase', 'saveCase', 'editCase', 'rotateXYZ', 'caseObject',
  'caseExtent', 'fitObject', 'refitCase', 'refitCaseComponents', 'validCaseGroup', 'validNames', 'comparable',
  'caseComponents', 'fitCaseComponent', 'caseObjectVisible', 'selectCase3DObject', 'renderCasePcInspector',
  'caseSelect', 'beginCase3DDrag', 'moveCase3DDrag', 'endCase3DDrag', 'layoutEdits', 'requireReadback',
  'readLayoutResponse', 'useEspLayout', 'saveEspLayout'].map(extract).join('\n\n');
const context = vm.createContext({structuredClone, console, window: {}});
vm.runInContext(renderer, context, {filename: 'actual-case-3d.js'});
assert.equal(typeof context.window.LightCase3D.componentDefinitions, 'function');
vm.runInContext(`
${between('const vingaDimensions =', 'const viewData =')}
${between('const vingaMounts =', '// Exploded v38')}
${['const defaultEffectXY =', 'const axes =', 'const channelIds =', 'const dot =', 'const cap =', 'const tuple =',
  'const storageKey =', 'const caseComponentKeys =', 'const caseGridSteps =', 'const caseChannelShown =',
  'const groupDefaults =', 'const groupRanges =', 'const same =', 'const isByte ='].map(declaration).join('\n')}
const fanLedInputDrafts=new Map();
const stripPreviewReadback=()=>null;
const fanLedRestoreState=()=>({changed:false,ready:true});
let draft, priorCase, priorImport, drag, case3DDrag, caseChannel, caseGroup, casePcId, casePart;
let caseNote, caseStoreNote, caseSnap, caseGridStep, case3DViewer, caseAppearance;
let controls, stored, writes, renders, saveCalls, effects, selections, selectionReads;
let espLayout, layoutNote, layoutReadyRevision, busy, online, readbacks, pending, requests;
const attrs = ${JSON.stringify(axisAttrs)};
class Control {
  constructor(id) { Object.assign(this, attrs[id] || {}); this.value=''; this.dataset={}; this.handlers={}; this.hidden=false; }
  get valueAsNumber() { return this.value === '' ? NaN : Number(this.value); }
  get validity() {
    const n=this.valueAsNumber, min=Number(this.min || 0), step=this.step === 'any' ? 0 : Number(this.step || 1);
    return {valid:Number.isFinite(n) && (this.min===undefined || n>=Number(this.min)) &&
      (this.max===undefined || n<=Number(this.max)) && (!step || Math.abs((n-min)/step-Math.round((n-min)/step))<1e-8)};
  }
  addEventListener(type, handler) { this.handlers[type]=handler; }
}
const byId = id => controls[id] ??= new Control(id);
const setText = (id, text) => { byId(id).textContent=text; };
const setOptions = (id, entries) => { byId(id).choices=entries; };
const localStorage = {getItem:key=>stored.get(key) ?? null,setItem:(key,value)=>{writes.push([key,value]);stored.set(key,value);}};
function renderCase() { renders++; renderCasePcInspector(); }
function autoSelectionChanged() { selectionReads++; }
function caseDraftFor(ch) { selections.push(ch); effects={channel:ch,color:'#abcdef',brightness:128,boot:false}; }
function usbSession() { return online ? 'usb-session' : null; }
function managedSession() { return usbSession(); }
function workspaceAction(available, action, confirm) { if (available()) pending=Promise.resolve(action()).then(confirm); }
async function request(url, body) {
  requests.push({url,body:structuredClone(body)});
  const layout=structuredClone(draft); delete layout.geometry.components;
  return {supported:true,writable:true,revision:'b'.repeat(64),layout};
}
${functions}
const actualSave=saveCase;
saveCase=previous=>{saveCalls++;return actualSave(previous);};
function bindPcControls() {
${between("  byId('case-pc-component').addEventListener", "  byId('case-preview-zones').addEventListener")}
}
function reset() {
  draft=defaultCase(); priorCase=structuredClone(draft); priorCase.argb_names[0]='Older edit';
  priorImport=structuredClone(draft); priorImport.argb_names[0]='Before import';
  drag=case3DDrag=null; caseChannel=1; caseGroup=2; casePcId=null; casePart='argb';
  caseNote='';caseStoreNote='';caseSnap=true;caseGridStep=10;case3DViewer=null;caseAppearance='atx';
  controls={};stored=new Map();writes=[];renders=saveCalls=selectionReads=0;selections=[];
  effects={channel:1,color:'#123456',brightness:73,boot:true};
  espLayout=null;layoutNote='';layoutReadyRevision=null;busy=false;online=true;readbacks=new Map();pending=null;requests=[];fanLedInputDrafts.clear();
  bindPcControls();
}
reset();
`, context, {filename: 'extracted-pc-bridge.js'});
const run = code => vm.runInContext(code, context);
const value = expression => JSON.parse(run(`JSON.stringify(${expression})`));
const eq = (expression, expected, message) => assert.deepEqual(value(expression), expected, message);
const tests = [];
const test = (name, body) => tests.push({name, body});

test('92 and 100 mm fans retain exact dimensions and restore from storage', () => {
  eq('sizes', [80, 92, 100, 120, 140]);
  for (const [index, size] of [[0, 92], [1, 100]]) {
    run(`editCase(() => { draft.sizes[${index}] = ${size}; fitObject(${index}, draft.geometry.fans[${index}].xyz, 'fan'); })`);
    eq(`caseObject(${index}, 'fan').half`, [size / 2, size / 2, 12.5]);
  }
  eq('parseCase(draft).sizes.slice(0, 2)', [92, 100]);
  eq('restoreCase().draft.sizes.slice(0, 2)', [92, 100]);
  assert.throws(() => run('parseCase({...draft,sizes:[101,...draft.sizes.slice(1)]})'));
});

test('PC selection/return keeps ARGB effect draft, group and histories separate', () => {
  const before=value('draft'), effects=value('effects'), prior=value('priorCase');
  run('selectCase3DObject(102)');
  eq('casePcId',102);eq('caseChannel',1);eq('caseGroup',2);eq('effects',effects);eq('selections',[]);eq('selectionReads',0);
  eq('[controls["case-pc-inspector"].hidden,controls["case-zone-inspector"].hidden,controls["case-effect-panel"].hidden,controls["case-group-panel"].hidden,controls["case-order-panel"].hidden]',[false,true,true,true,true]);
  eq('controls["case-pc-component"].choices.length',5);
  run('controls["case-pc-return"].handlers.click()');
  eq('casePcId',null);eq('caseGroup',2);eq('effects',effects);eq('draft',before);eq('priorCase',prior);eq('writes',[]);
  run('caseGroup=null;selectCase3DObject(104);selectCase3DObject(1)');
  eq('casePcId',null);eq('effects',effects);eq('selections',[]);
});

test('half-millimetre default centers are valid inspector values; one-axis edits preserve others', () => {
  for (const id of [101,102,103,104,105]) {
    run(`selectCase3DObject(${id})`);
    eq('axes.map(a=>byId("case-pc-"+a).validity.valid)',[true,true,true],`Native number validity for ${id}`);
    const original=value(`caseComponents().find(c=>c.id===${id}).position`);
    run(`byId('case-pc-x').value=${original[0]+1};byId('case-pc-x').handlers.change({target:byId('case-pc-x')})`);
    eq(`caseComponents().find(c=>c.id===${id}).position.slice(1)`,original.slice(1),'Untouched Y/Z must remain exact');
    run('byId("case-pc-reset").handlers.click()');
    eq(`caseComponents().find(c=>c.id===${id}).position`,original);
  }
});

test('PC drag clamps real extents, retains fractional offsets and persists once locally', () => {
  const baseline=value('draft'), effects=value('effects');
  eq('beginCase3DDrag(102)',{position:[167.5,133,127],fixed:null,step:10});
  run('moveCase3DDrag(102,[999,-999,999]);moveCase3DDrag(102,[230,140,250])');
  eq('draft.geometry.components.gpu',[62.5,7,123]);eq('saveCalls',0);eq('writes',[]);eq('effects',effects);
  eq('draft.positions',baseline.positions);eq('draft.groups',baseline.groups);
  assert.equal(run('caseComponents().every(c=>c.position.every((v,i)=>v-c.half[i]>=-1e-8&&v+c.half[i]<=draft.geometry.dimensions[i]+1e-8))'),true);
  run('endCase3DDrag(102,false);endCase3DDrag(102,false)');
  eq('saveCalls',1);eq('writes.length',1);eq('priorCase',baseline);eq('priorImport',null);
  eq('JSON.parse(writes[0][1]).draft.geometry.components.gpu',[62.5,7,123]);
  eq('restoreCase().draft',value('draft'));
  eq('layoutEdits(priorCase,draft)',{},'PC offsets never become ESP edits');
});

test('all default fractional centers survive exact out-and-back with no history pollution', () => {
  for (const id of [101,102,103,104,105]) {
    run('reset()');
    const baseline=value('draft'), prior=value('priorCase'), imported=value('priorImport');
    const origin=value(`caseComponents().find(c=>c.id===${id}).position`);
    run(`beginCase3DDrag(${id});moveCase3DDrag(${id},${JSON.stringify(origin.map(n=>n-5))});moveCase3DDrag(${id},${JSON.stringify(origin)});endCase3DDrag(${id},false)`);
    eq('draft',baseline,`Exact return for ${id}`);eq('priorCase',prior);eq('priorImport',imported);eq('saveCalls',0);eq('writes',[]);
  }
});

test('PC cancel rolls back and Previous undoes one committed drag', () => {
  const baseline=value('draft'), prior=value('priorCase'), imported=value('priorImport'), effects=value('effects');
  run('beginCase3DDrag(105);moveCase3DDrag(105,[200,120,150]);endCase3DDrag(105,true)');
  eq('draft',baseline);eq('priorCase',prior);eq('priorImport',imported);eq('effects',effects);eq('writes',[]);eq('saveCalls',0);
  run('beginCase3DDrag(105);moveCase3DDrag(105,[200,120,150]);endCase3DDrag(105,false)');
  const committed=value('draft');
  run('const pcUndo=priorImport??priorCase;editCase(()=>{draft=pcUndo;priorImport=null;caseGroup=null;})');
  eq('draft',baseline);eq('priorCase',committed);
});

test('optional components parse backward-compatible layouts and reject malformed offsets', () => {
  assert.equal(run('parseCase(defaultCase()).geometry.components===undefined'),true);
  run('draft.geometry.components={motherboard:[1,.5,-2],gpu:[-10,0,20],psu:[0,0,0],cpu:[1000,-1000,.25],ram:[0,.5,0]}');
  eq('parseCase(structuredClone(draft)).geometry.components',value('draft.geometry.components'));
  for (const bad of ['null','[]','"gpu"','{unknown:[0,0,0]}','{gpu:[0,0]}','{gpu:[0,0,0,0]}','{gpu:[NaN,0,0]}','{gpu:[Infinity,0,0]}','{gpu:[1001,0,0]}','{gpu:["0",0,0]}']) {
    assert.throws(()=>run(`parseCase({...defaultCase(),geometry:{...defaultCase().geometry,components:${bad}}})`),/Некоректний формат/);
  }
});

test('actual ESP save request excludes component offsets and preserves them locally', async () => {
  run('espLayout={revision:"a".repeat(64),layout:defaultCase()};layoutReadyRevision=espLayout.revision;fitCaseComponent(102,[230,140,250]);saveEspLayout()');
  eq('requests',[],'Only PC changes must not send ESP writes');
  const offsets=value('draft.geometry.components');
  run('draft.positions[0][2]=51;saveEspLayout()');await run('pending');
  eq('requests.length',1);eq('requests[0].url','/api/layout');
  eq('Object.keys(requests[0].body.layout)',['positions']);
  assert.equal(run('JSON.stringify(requests[0].body).includes("components")'),false);
  eq('draft.geometry.components',offsets);
});

test('ESP restore preserves local offsets and airflow', () => {
  run('fitCaseComponent(102,[230,140,250]);draft.geometry.fans[0].airflow="in";espLayout={revision:"a".repeat(64),layout:defaultCase()};espLayout.layout.positions[0][2]=90');
  const offsets=value('draft.geometry.components');
  run('useEspLayout()');eq('draft.geometry.components',offsets);eq('draft.geometry.fans[0].airflow','in');eq('draft.positions[0][2]',90);
  assert.equal(run('draft.geometry.components===priorImport.geometry.components'),false);
});

test('ESP restore during a PC gesture cancels the uncommitted offset before importing', () => {
  const baseline=value('draft');
  run('case3DViewer={cancelDrag(){if(case3DDrag)endCase3DDrag(case3DDrag.id,true)}};beginCase3DDrag(102);moveCase3DDrag(102,[230,140,250]);espLayout={revision:"a".repeat(64),layout:defaultCase()};espLayout.layout.positions[0][2]=90;useEspLayout()');
  eq('case3DDrag',null);
  assert.equal(run('draft.geometry.components===undefined'),true,'Cancelled drag offsets must not be copied into imported layout');
  eq('priorImport',baseline,'Undo import should restore the committed pre-gesture layout');
  eq('draft.positions[0][2]',90);
});

test('ESP dimensions/refit clamp custom component bounds and do not create default offsets', () => {
  run('refitCaseComponents()');assert.equal(run('draft.geometry.components===undefined'),true);
  run('fitCaseComponent(102,[230,140,250]);espLayout={revision:"a".repeat(64),layout:defaultCase()};espLayout.layout.geometry.dimensions=[270,160,300];useEspLayout()');
  assert.equal(run('caseComponents().every(c=>c.position.every((v,i)=>v-c.half[i]>=-1e-8&&v+c.half[i]<=draft.geometry.dimensions[i]+1e-8))'),true,'ESP smaller dimensions refit local PC components');
  run('draft.geometry.components={motherboard:[700,700,700],gpu:[700,-700,700],cpu:[-700,700,700],ram:[700,-700,-700]};draft.geometry.dimensions=[300,160,300];refitCase()');
  assert.equal(run('caseComponents().every(c=>c.position.every((v,i)=>v-c.half[i]>=-1e-8&&v+c.half[i]<=draft.geometry.dimensions[i]+1e-8))'),true,'All visible custom parts refit');
  assert.equal(run('parseCase(draft)===draft'),true);
});

test('authoritative replacement makes an active PC gesture inert', () => {
  run('beginCase3DDrag(102);moveCase3DDrag(102,[230,140,250]);draft=defaultCase();draft.argb_names[0]="Replacement"');
  const replacement=value('draft'), prior=value('priorCase');
  run('moveCase3DDrag(102,[180,120,200]);endCase3DDrag(102,true)');
  eq('draft',replacement);eq('priorCase',prior);eq('saveCalls',0);eq('writes',[]);
});

(async()=>{
  let passed=0,failed=0;
  for(const {name,body} of tests){
    run('reset()');
    try{await body();passed++;console.log(`PASS ${name}`);}
    catch(error){failed++;console.error(`FAIL ${name}\n${error.stack}`);}
  }
  const digest=crypto.createHash('sha256').update(source).digest('hex').slice(0,12);
  console.log(`\n${passed} passed; ${failed} failed. app.js SHA256 ${digest}. Source: ${sourcePath}`);
  if(failed)process.exitCode=1;
})().catch(error=>{console.error(error.stack);process.exitCode=1;});

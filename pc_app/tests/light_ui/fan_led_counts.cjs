'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict'),path=require('node:path'),crypto=require('node:crypto');
const file=process.argv[2]||path.resolve(__dirname, '../../light/static/app.js'),source=fs.readFileSync(file,'utf8');
const renderer=fs.readFileSync(path.join(path.dirname(file),'case-3d.js'),'utf8');
function fn(name){let start=source.indexOf(`function ${name}(`);assert.ok(start>=0,name);if(source.slice(start-6,start)==='async ')start-=6;return source.slice(start,source.indexOf('\n}',start)+2);}
function decl(prefix){const start=source.indexOf(prefix);assert.ok(start>=0,prefix);return source.slice(start,source.indexOf(';',start)+1);}
function span(a,b){const start=source.indexOf(a),end=source.indexOf(b,start+a.length);assert.ok(start>=0&&end>start,a);return source.slice(start,end);}
const ctx=vm.createContext({structuredClone,console,window:{confirm:()=>true}});
vm.runInContext(renderer,ctx);
vm.runInContext(`
${span('const vingaDimensions =','const viewData =')}
${span('const vingaMounts =','// Exploded v38')}
${['const defaultEffectXY =','const channelIds =','const storageKey =','const caseComponentKeys =','const groupDefaults =','const groupRanges =','const tuple =','const same =','const isByte =','const padId =','const illustrationCount ='].map(decl).join('\n')}
const fanLedInputDrafts=new Map(),channelDevices=new Map(),channelDrafts=new Map();
let draft,priorCase,priorImport,caseChannel,busy,case3DViewer,caseStoreNote,controls,stored,writes,live,session,transport;
let requests,pending,drainHook,readHook,requestHook,wrongReply,actionError,channelSaveStatus,gpioReadback,gpioFeedback,lightingDiagnostics,readbacks;
let espLayout,layoutReadyRevision,layoutNote;
class Control{constructor(){this.value='';this.hidden=false;this.dataset={};this.attributes={};}setCustomValidity(s){this.validationMessage=s;}setAttribute(k,v){this.attributes[k]=v;}}
const byId=id=>controls[id]??=new Control();
const setText=(id,text)=>{byId(id).textContent=text;};
const setUiStatus=(id,text,tone)=>{Object.assign(byId(id),{textContent:text,tone,hidden:!text});};
const localStorage={getItem:key=>stored.get(key)??null,setItem:(key,value)=>{stored.set(key,value);writes.push([key,value]);}};
const deviceSession=()=>session,usbSession=()=>transport==='usb'?session:null,lanSession=()=>transport==='lan'?session:null;
const controllerAddressKnown=()=>!!usbSession(),liveChannels=()=>live;
function render(){renderFanLedControls();}function renderCase(){renderFanLedControls();}
function autoSelectionChanged(){}function readAutomatically(){}function refitCaseComponents(){}
function messageFor(error){return error.message;}
async function drainReads(){if(drainHook)await drainHook();}
async function readState(){const old=session;if(readHook)await readHook();if(old!==session){channelDevices.clear();channelDrafts.clear();readbacks.clear();}render();}
async function request(url,body){
 requests.push({url,body:structuredClone(body)});if(requestHook)await requestHook();
 const {channel,count}=body.value;live[channel-1].count=count;
 return {ok:true,result:{channel,count:wrongReply??count,reverse:false,brightness:64,budget_ma:5000}};
}
${['defaultCase','parseCase','validCaseGroup','validNames','comparable','saveCase','editCase','channelAvailable','stripPreviewReadback',
 'caseFanLedCounts','fanLedInputState','renderFanLedControls','commitFanLedCounts','saveFanLedCount',
 'requireReadback','validateChannelReadback','invalidateChannelReadback','workspaceAction','requestLighting','useEspLayout'].map(fn).join('\n\n')}
${span('const previewLength =','function addPreviewLeds(')}
const realWorkspaceAction=workspaceAction;workspaceAction=(...args)=>pending=realWorkspaceAction(...args);
function reset(){
 draft=defaultCase();priorCase=priorImport=null;caseChannel=1;busy=false;case3DViewer=null;caseStoreNote='';controls={};stored=new Map();writes=[];
 live=channelIds.map(channel=>({channel,count:24,available:true,effect:'off'}));session='A';transport='usb';
 fanLedInputDrafts.clear();channelDevices.clear();channelDrafts.clear();channelDevices.set(1,{channel:1,count:24,reverse:false,brightness:64,budget_ma:5000});
 requests=[];pending=null;drainHook=readHook=requestHook=null;wrongReply=null;actionError=channelSaveStatus='';
 gpioReadback={revision:'old'};gpioFeedback='';lightingDiagnostics={old:true};readbacks=new Map([['gpio',{}],['diagnostics',{}]]);
 espLayout=null;layoutReadyRevision=null;layoutNote='';renderFanLedControls();
}
reset();
`,ctx,{filename:'actual-fan-led-functions.js'});
const run=s=>vm.runInContext(s,ctx),val=s=>JSON.parse(run(`JSON.stringify(${s})`)),eq=(s,w,m)=>assert.deepEqual(val(s),w,m);
const tests=[],test=(name,body)=>tests.push({name,body});

test('optional object schema accepts legacy and boundary counts, rejects invalid sums',()=>{
 assert.equal(run('parseCase(defaultCase()).geometry.fans[0].led_counts===undefined'),true);
 for(const counts of [{ring:1,hub:0},{ring:0,hub:1},{ring:84,hub:86}]){
  run(`draft.geometry.fans[0].led_counts=${JSON.stringify(counts)}`);eq('parseCase(draft).geometry.fans[0].led_counts',counts);
 }
 for(const bad of ['null','[12,12]','{ring:0,hub:0}','{ring:170,hub:1}','{ring:-1,hub:2}','{ring:.5,hub:1}','{ring:NaN,hub:1}','{ring:12}','{ring:"12",hub:0}'])assert.throws(()=>run(`parseCase({...defaultCase(),geometry:{...defaultCase().geometry,fans:defaultCase().geometry.fans.map((f,i)=>i?f:{...f,led_counts:${bad}})}})`),/Некоректний формат/);
});
test('invalid partial inputs survive renders/busy toggles and never enter stored layout',()=>{
 for(const pair of [{ring:'',hub:'6'},{ring:'0',hub:'0'},{ring:'170',hub:'1'},{ring:'1.5',hub:'1'}]){
  run(`fanLedInputDrafts.set(1,${JSON.stringify(pair)});renderFanLedControls();busy=true;renderFanLedControls();busy=false;commitFanLedCounts(1);renderFanLedControls()`);
  eq('byId("case-led-ring").value',pair.ring);eq('byId("case-led-hub").value',pair.hub);
  assert.ok(run('fanLedInputState(1).error'));assert.equal(run('draft.geometry.fans[0].led_counts===undefined'),true);eq('writes.length',0);eq('byId("case-led-save").disabled',true);
 }
 run('caseChannel=2;renderFanLedControls();caseChannel=1;renderFanLedControls()');eq('byId("case-led-ring").value','1.5');
});
test('offline valid commit persists the split, uses all170 LEDs and leaves confirmed state absent',()=>{
 run('session=null;fanLedInputDrafts.set(1,{ring:"84",hub:"86"});commitFanLedCounts(1)');
 eq('draft.geometry.fans[0].led_counts',{ring:84,hub:86});eq('previewLength(1)',170);eq('previewSamples(1)',170);eq('stripPreviewReadback(1)',null);eq('byId("case-led-save").disabled',true);eq('writes.length',1);
 assert.equal(run('fanLedInputDrafts.has(1)'),false);assert.equal(run('JSON.parse(writes[0][1]).draft.geometry.fans[0].led_counts.hub'),86);
 eq('window.LightCase3D.fanLedPoint(83,170,"ring-hub",0,caseFanLedCounts(1)).hub',false);eq('window.LightCase3D.fanLedPoint(84,170,"ring-hub",0,caseFanLedCounts(1)).hub',true);
});
test('draft preview and confirmed ESP total remain distinct; strips ignore fan counts',()=>{
 run('fanLedInputDrafts.set(1,{ring:"18",hub:"12"});commitFanLedCounts(1)');
 eq('previewLength(1)',30);eq('stripPreviewReadback(1).count',24);eq('byId("case-led-total").textContent','Разом: 30 LED');eq('byId("case-led-esp").textContent','ESP: 24 LED');
 run('draft.geometry.strips[0]={xyz:[100,100,100],size:[200,12,5],rotation:[0,0,0]};renderFanLedControls()');eq('previewLength(1)',24);eq('byId("case-fan-leds").hidden',true);eq('byId("case-led-save").hidden',true);
});
test('count-only save preserves pending brightness/reverse and removes only matching count',async()=>{
 run('fanLedInputDrafts.set(1,{ring:"18",hub:"12"});channelDrafts.set(1,{count:30,brightness:120,reverse:true});saveFanLedCount()');await run('pending');
 eq('requests',[{url:'/api/lighting',body:{action:'channel_set',value:{channel:1,count:30}}}]);eq('channelDrafts.get(1)',{brightness:120,reverse:true});eq('channelDevices.get(1).count',30);eq('actionError','');
 eq('gpioReadback',null);eq('lightingDiagnostics',null);eq('readbacks.has("gpio")',false);eq('readbacks.has("diagnostics")',false);
 run('fanLedInputDrafts.set(1,{ring:"20",hub:"12"});channelDrafts.set(1,{count:40,brightness:120});saveFanLedCount()');await run('pending');eq('channelDrafts.get(1)',{count:40,brightness:120});
});
test('offline, LAN external, invalid and unchanged totals cannot write',()=>{
 for(const guard of ['session=null','transport="lan";live[0].effect="external"','busy=true']){
  run(`reset();fanLedInputDrafts.set(1,{ring:"20",hub:"12"});${guard};saveFanLedCount()`);eq('requests',[]);
 }
 run('reset();fanLedInputDrafts.set(1,{ring:"18",hub:"6"});saveFanLedCount()');eq('requests',[]);
 run('fanLedInputDrafts.set(1,{ring:"",hub:"12"});saveFanLedCount()');eq('requests',[]);
});
test('session change during drain blocks request; post-read change blocks stale confirmation',async()=>{
 run('fanLedInputDrafts.set(1,{ring:"20",hub:"12"});drainHook=()=>{session="B"};saveFanLedCount()');await run('pending');eq('requests',[]);assert.match(run('actionError'),/Ціль дії/);
 run('reset();fanLedInputDrafts.set(1,{ring:"20",hub:"12"});readHook=()=>{session="B"};saveFanLedCount()');await run('pending');eq('requests.length',1);eq('channelDevices.has(1)',false);eq('channelSaveStatus','');assert.match(run('actionError'),/Зв’язок або ціль змінилися/);
});
test('different channel selection cannot retarget an in-flight count write',async()=>{
 run('fanLedInputDrafts.set(1,{ring:"20",hub:"12"});requestHook=()=>{caseChannel=2;fanLedInputDrafts.set(2,{ring:"",hub:"7"})};saveFanLedCount()');await run('pending');
 eq('requests[0].body.value',{channel:1,count:32});eq('channelDevices.get(1).count',32);eq('fanLedInputDrafts.get(2)',{ring:'',hub:'7'});eq('caseChannel',2);
});
test('wrong echoed count raises an error without marking successful confirmed cache',async()=>{
 run('fanLedInputDrafts.set(1,{ring:"20",hub:"12"});wrongReply=31;saveFanLedCount()');await run('pending');assert.ok(run('actionError'));eq('channelDevices.has(1)',false);eq('channelSaveStatus','');eq('draft.geometry.fans[0].led_counts',{ring:20,hub:12});
});
test('ESP layout restore preserves local split and old layout defaults do not dirty storage',()=>{
 run('draft.geometry.fans[0].led_layout="ring-hub";renderFanLedControls()');eq('caseFanLedCounts(1)',{ring:18,hub:6});eq('writes',[]);assert.equal(run('draft.geometry.fans[0].led_counts===undefined'),true);
 run('fanLedInputDrafts.set(1,{ring:"8",hub:"16"});commitFanLedCounts(1);espLayout={revision:"a".repeat(64),layout:defaultCase()};useEspLayout()');eq('draft.geometry.fans[0].led_counts',{ring:8,hub:16});assert.equal(run('draft.geometry.fans[0].led_counts===priorCase.geometry.fans[0].led_counts'),false);
});

(async()=>{let passed=0,failed=0;for(const {name,body}of tests){run('reset()');try{await body();passed++;console.log('PASS '+name);}catch(e){failed++;console.error('FAIL '+name+'\n'+e.stack);}}console.log(`\n${passed} passed; ${failed} failed; app.js SHA256 ${crypto.createHash('sha256').update(source).digest('hex').slice(0,12)}`);if(failed)process.exitCode=1;})().catch(e=>{console.error(e.stack);process.exitCode=1;});

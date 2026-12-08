'use strict';
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const path = require('node:path');
const sourcePath = process.argv[2] || path.resolve(__dirname, '../../light/static/case-3d.js');
const source = fs.readFileSync(sourcePath,'utf8');
const context = vm.createContext({window:{},console});
vm.runInContext(source.replace('  window.LightCase3D = {',
  '  window.__test = {buildGeometry, Viewer};\n  window.LightCase3D = {'),context);
const {fanLedCounts,fanLedPoint}=context.window.LightCase3D;
const renderer=context.window.__test;
const json=value=>JSON.parse(JSON.stringify(value));
const near=(a,b,tolerance=2e-5)=>assert.ok(Math.abs(a-b)<tolerance,`${a} != ${b}`);
let passed=0;
function test(name,body){body();passed++;console.log(`PASS ${name}`);}
function makeScene(counts,samples=counts.ring+counts.hub,angle=45){
  return {dimensions:[391,205,325],appearance:'schematic',selected:0,view:'iso',route:[],components:[],grid:{enabled:false,step:10},
    zones:[{id:1,position:[180,100,150],basis:[[1,0,0],[0,1,0],[0,0,1]],half:[60,60,12.5],
      kind:'fan',ledLayout:'ring-hub',ledCounts:counts,samples,angle}]};
}
function centerOfRange(g,r){
  const min=[Infinity,Infinity,Infinity],max=[-Infinity,-Infinity,-Infinity];
  for(let i=r.start;i<r.end;i+=11)for(let j=0;j<3;j++){min[j]=Math.min(min[j],g.leds[i+j]);max[j]=Math.max(max[j],g.leds[i+j]);}
  return min.map((v,j)=>(v+max[j])/2);
}

test('explicit counts override legacy total/layout and support either empty partition',()=>{
  for(const counts of [{ring:0,hub:0},{ring:0,hub:170},{ring:170,hub:0},{ring:169,hub:1},{ring:1,hub:169},{ring:85,hub:85}])
    assert.deepEqual(json(fanLedCounts(32,'ring',counts)),counts);
  assert.deepEqual(json(fanLedCounts(24,'ring')),{ring:24,hub:0});
  assert.deepEqual(json(fanLedCounts(24,'hub')),{ring:0,hub:24});
  assert.deepEqual(json(fanLedCounts(24,'ring-hub')),{ring:18,hub:6});
  for(const bad of [{ring:-1,hub:2},{ring:170,hub:1},{ring:.5,hub:1},{ring:'2',hub:1}])
    assert.deepEqual(json(fanLedCounts(24,'ring',bad)),{ring:24,hub:0});
  assert.deepEqual(json(fanLedCounts(Infinity,'hub')),{ring:0,hub:0});
  assert.equal(fanLedPoint(0,0,'ring-hub',0,{ring:0,hub:0}),null);
  assert.equal(fanLedPoint(-1,10,'ring'),null);
  assert.equal(fanLedPoint(10,10,'ring'),null);
});

test('all actual LED indices are emitted once per face, including one hub LED out of 170',()=>{
  for(const counts of [{ring:0,hub:0},{ring:1,hub:0},{ring:0,hub:1},{ring:3,hub:2},{ring:169,hub:1},{ring:1,hub:169},{ring:85,hub:85},{ring:0,hub:170},{ring:170,hub:0}]){
    const total=counts.ring+counts.hub,g=renderer.buildGeometry(makeScene(counts,Math.min(32,total)),false);
    assert.equal(g.lightRanges.length,total*2);
    assert.ok(g.leds.every(Number.isFinite));
    const byIndex=new Map();
    for(const r of g.lightRanges)byIndex.set(r.sample,(byIndex.get(r.sample)||0)+1);
    assert.deepEqual([...byIndex.keys()],Array.from({length:total},(_,i)=>i));
    assert.ok([...byIndex.values()].every(count=>count===2));
    for(const range of g.lightRanges){
      const point=fanLedPoint(range.sample,total,'ring',45,counts),center=centerOfRange(g,range);
      assert.equal(point.hub,range.sample>=counts.ring);
      assert.equal(point.count,point.hub?counts.hub:counts.ring);
      near(center[0],180+60*point.x);near(center[1],100+60*point.y);
      near(Math.abs(center[2]-150),point.hub?7.2:13.2);
    }
  }
});

test('each partition begins at the same configured angle and has its exact count',()=>{
  const counts={ring:12,hub:5};
  for(const angle of [0,45,90,359]){
    const outer=fanLedPoint(0,17,'ring-hub',angle,counts),inner=fanLedPoint(12,17,'ring-hub',angle,counts);
    near(outer.x/.86,inner.x/.18);near(outer.y/.86,inner.y/.18);
    near(outer.x,Math.sin(angle*Math.PI/180)*.86);near(inner.y,Math.cos(angle*Math.PI/180)*.18);
    assert.equal(fanLedPoint(11,17,'ring-hub',angle,counts).hub,false);
    assert.equal(fanLedPoint(12,17,'ring-hub',angle,counts).hub,true);
  }
});

test('forward and reversed channel colors keep exact physical indices across the split',()=>{
  for(const counts of [{ring:3,hub:2},{ring:169,hub:1},{ring:0,hub:170}])for(const reverse of [false,true]){
    const total=counts.ring+counts.hub,g=renderer.buildGeometry(makeScene(counts),false);
    const colors=Array.from({length:total},(_,i)=>[(reverse?total-1-i:i)/Math.max(1,total-1),.25,.75]);
    renderer.Viewer.prototype.setLights.call({ready:true,geometry:g,software:true,invalidate(){}},{1:colors});
    for(const range of g.lightRanges)for(let offset=range.start;offset<range.end;offset+=11)
      colors[range.sample].forEach((color,k)=>near(g.leds[offset+6+k],color));
  }
});

test('strip samples ignore fan partition counts',()=>{
  const first=makeScene({ring:16,hub:0},16),second=makeScene({ring:169,hub:1},16);
  for(const scene of [first,second]){scene.zones[0].kind='strip';scene.zones[0].half=[100,6,2.5];}
  const a=renderer.buildGeometry(first,false),b=renderer.buildGeometry(second,false);
  assert.deepEqual(a.leds,b.leds);assert.equal(b.lightRanges.length,16);
});

console.log(`\n${passed} exact fan-count renderer checks passed.`);

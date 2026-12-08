'use strict';
// Actual app preview functions + actual renderer geometry; DOM/RAF and scene
// color generation are isolated so LED index mistakes are directly observable.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict'),path=require('node:path');
const dir=process.argv[2]||path.resolve(__dirname, '../../light/static');
const app=fs.readFileSync(path.join(dir,'app.js'),'utf8'),renderer=fs.readFileSync(path.join(dir,'case-3d.js'),'utf8');
function fn(name){const s=app.indexOf(`function ${name}(`);assert.notEqual(s,-1,name);return app.slice(s,app.indexOf('\n}',s)+2);}
function decl(name){const s=app.indexOf(`const ${name} =`);assert.notEqual(s,-1,name);return app.slice(s,app.indexOf(';',s)+1);}
const rc=vm.createContext({window:{}});
vm.runInContext(renderer.replace('  window.LightCase3D = {','  window.__previewTest = {buildGeometry};\n  window.LightCase3D = {'),rc);
const api=rc.window.LightCase3D;
const ctx=vm.createContext({window:{LightCase3D:api},structuredClone,buildGeometry:rc.window.__previewTest.buildGeometry});
const lengthStart=app.indexOf('const previewLength ='),lengthEnd=app.indexOf('const previewSamples =',lengthStart);
vm.runInContext(`
${['vingaDimensions','sizes','mounts','axes','channelIds','dot','cap','defaultEffectXY','vingaMounts','groupDefaults',
  'tau','illustrationCount','fanLedLayout','previewSamples','caseChannelShown'].map(decl).join('\n')}
${app.slice(lengthStart,lengthEnd)}
let draft,caseChannel=1,caseGroup=null,casePcId=null,case3DDrag=null,caseView='iso',caseAppearance='schematic',caseSnap=true,caseGridStep=10;
let casePreviewFrame=0,scope='all',sceneDTO,colors,geometry;
const previewMotion={matches:true},performance={now:()=>0};
const cancelAnimationFrame=()=>{},requestAnimationFrame=()=>{throw new Error('Unexpected animated frame');};
const reads=new Map(),nodes=new Map();
function Node(tag,attrs={}){
  this.tag=tag;this.attrs=attrs;this.children=[];this.dataset={};this.checked=false;this.validity={valid:false};this.value='';
  if(attrs['data-preview-channel'])this.dataset.previewChannel=String(attrs['data-preview-channel']);
  this.classList={toggle(){}};this.append=(...items)=>this.children.push(...items);
  this.replaceChildren=(...items)=>{this.children=items;};this.setAttribute=(key,value)=>{this.attrs[key]=value;};
}
const byId=id=>{if(!nodes.has(id))nodes.set(id,new Node('div'));return nodes.get(id);};
const svgNode=(tag,attrs)=>new Node(tag,attrs);
const document={hidden:false,querySelector:()=>({value:scope}),querySelectorAll:()=>byId('case-ring').children.filter(node=>node.attrs.class==='preview-leds')};
const paneOpen=()=>true,setUiStatus=()=>{},deviceSession=()=>true,channelAvailable=()=>true;
const liveChannels=()=>channelIds.map(channel=>({channel,on:true,color:'#334455',brightness:128,count:reads.get(channel)?.count??16}));
const stripPreviewReadback=ch=>reads.get(ch)??{count:16,reverse:false};
const caseComponents=()=>[],zoneTitle=ch=>'ARGB '+ch;
const validColor=value=>/^#[0-9a-f]{6}$/i.test(value),rgbArray=value=>value.slice(1).match(/../g).map(v=>parseInt(v,16));
const channelPreviewScene=()=>({mode:1,speed:3,bright:128,direction:0});
const previewPixel=(scene,index,length,tick)=>['#'+Math.round(index).toString(16).padStart(6,'0'),.65];
const readBrightness=()=>128;
let case3DViewer={
  update(scene){sceneDTO=scene;geometry=buildGeometry(scene,false);},
  setLights(value){colors=value;},cancelDrag(){},
};
${['defaultCase','rotateXYZ','caseObject','caseFanLedCounts','drawCase','paintCase3D','addPreviewLeds',
  'drawEffectPreview','spatialPreviewIndex','groupPixelPosition','previewPlans','restartCasePreview'].map(fn).join('\n\n')}
function setup(counts){
  draft=defaultCase();draft.argb_mask=3;caseChannel=1;caseGroup=null;scope='all';
  draft.geometry.fans[0].led_counts={...counts};draft.positions[0][2]=45;
  draft.geometry.strips[1]={xyz:[180,100,100],rotation:[0,0,0],size:[200,12,5]};
  // A pending local fan split can intentionally differ from its current ESP count.
  reads.set(1,{count:16,reverse:false});reads.set(2,{count:64,reverse:false});
  drawEffectPreview();drawCase();
}
`,ctx);
const run=code=>vm.runInContext(code,ctx),val=expr=>JSON.parse(run(`JSON.stringify(${expr})`));
const near=(a,b)=>assert.ok(Math.abs(a-b)<1e-5,`${a} != ${b}`);
const fillIndex=hex=>parseInt(hex.slice(1),16);
function colorIndex(rgb){return Math.round(rgb[0]/(.65*128/255)*255)*65536+Math.round(rgb[1]/(.65*128/255)*255)*256+Math.round(rgb[2]/(.65*128/255)*255);}
let passed=0;
function test(name,body){body();passed++;console.log(`PASS ${name}`);}
function verifySelected(expectedIndices){
  const selected=val('caseChannel'),circles=val("byId('case-ring').children[1].children"),rgb=val(`colors[${selected}]`);
  assert.equal(circles.length,expectedIndices.length);assert.equal(rgb.length,expectedIndices.length);
  circles.forEach((circle,i)=>{
    assert.equal(fillIndex(circle.attrs.fill),expectedIndices[i]);assert.equal(colorIndex(rgb[i]),expectedIndices[i]);
    near(circle.attrs['fill-opacity'],.65*128/255);
  });
}

// Physical reference coordinates are independent of both renderer helpers and
// the app's groupPixelPosition. A channel is wired outer first, then center.
function expectedFanPoint(counts,angle,reversed,led){
  const central=led>=counts.ring,quantity=central?counts.hub:counts.ring;
  const ordinal=led-(central?counts.ring:0),turn=Math.floor(angle*quantity/360);
  const shifted=(ordinal+turn)%quantity,position=reversed?quantity-1-shifted:shifted;
  const phase=position*2*Math.PI/quantity,radius=central?24*18/86:24;
  return [radius*Math.sin(phase),-radius*Math.cos(phase)];
}
function expectedSpatialIndex(layout,point,tick=0,direction=0){
  const [x,y]=point,width=555,height=493,dx=x-width/2,dy=y-height/2;
  const radius=Math.hypot(width/2,height/2),field=(direction?-1:1)*2*Math.PI*(tick%1024)/1024;
  const value={
    11:()=>x/width,
    12:()=>y/height,
    15:()=>Math.hypot(dx,dy)/radius,
    23:()=>Math.hypot(dx-width*.325*Math.cos(field),dy-height*.325*Math.sin(field))/(1.65*radius),
    24:()=>.5+(dx*Math.cos(field)+dy*Math.sin(field))/(2*radius),
  }[layout];
  assert.equal(typeof value,'function',`Missing independent spatial reference ${layout}`);
  return Math.max(0,Math.min(255,Math.round(value()*255)));
}
function configureSpatial(counts,{layout=11,angle=47,groupReverse=false,channelReverse=false,direction=0}={}){
  run(`setup(${JSON.stringify(counts)});draft.positions[0]=[278,246,${angle}];caseGroup=0;
    draft.groups[0]={...groupDefaults(),channels:[1],layout:${layout},mode:1,speed:3,bright:128,
      reverse:${groupReverse?1:0},direction:${direction}};
    reads.set(1,{count:16,reverse:${channelReverse}});drawEffectPreview();drawCase();`);
}
function expectedFanIndices(counts,{layout=11,angle=47,groupReverse=false,channelReverse=false,direction=0,tick=0}={}){
  const count=counts.ring+counts.hub;
  return Array.from({length:count},(_,physical)=>{
    const led=channelReverse?count-1-physical:physical;
    const [x,y]=expectedFanPoint(counts,angle,groupReverse,led);
    return expectedSpatialIndex(layout,[278+x,246+y],tick,direction);
  });
}
function planPositions(tick=0){
  return val(`(()=>{const plan=previewPlans(draft.groups[caseGroup]).get(1);
    return Array.from({length:plan.count},(_,led)=>plan.position(led,${tick}));})()`);
}

test('169 outer + 1 center produces 170 matching DTO, 2D, 3D and color positions',()=>{
  run('setup({ring:169,hub:1})');
  assert.equal(val('previewLength(1)'),170);assert.equal(val('previewSamples(1)'),170);
  assert.deepEqual(val('sceneDTO.zones[0].ledCounts'),{ring:169,hub:1});
  assert.equal(val('sceneDTO.zones[0].samples'),170);
  const circles=val("byId('case-ring').children[1].children"),zones=val('sceneDTO.zones');
  assert.equal(circles.length,170);assert.equal(zones[0].ledLayout,'ring-hub');
  for(let i=0;i<170;i++){
    const point=api.fanLedPoint(i,170,'ring-hub',45,{ring:169,hub:1});
    near(circles[i].attrs.cx,40+point.x*30.5/.86);near(circles[i].attrs.cy,40-point.y*30.5/.86);
    assert.equal(point.hub,i===169);
  }
  assert.equal(val('geometry.lightRanges.filter(r=>r.channel===1).length'),340);
  assert.equal(val('geometry.lightRanges.filter(r=>r.channel===1&&r.sample===169).length'),2);
  verifySelected(Array.from({length:170},(_,i)=>i));
});

test('0 outer + 170 center uses all center indices with identical 2D/3D reversal',()=>{
  run('setup({ring:0,hub:170})');
  assert.equal(val('sceneDTO.zones[0].ledLayout'),'hub');
  assert.equal(val('sceneDTO.zones[0].samples'),170);
  const circles=val("byId('case-ring').children[1].children");
  circles.forEach(circle=>near(Math.hypot(circle.attrs.cx-40,circle.attrs.cy-40),30.5/.86*.18));
  verifySelected(Array.from({length:170},(_,i)=>i));
  run('reads.set(1,{count:16,reverse:true});restartCasePreview()');
  verifySelected(Array.from({length:170},(_,i)=>169-i));
});

test('group index offsets, channel reverse and group reverse agree in both previews',()=>{
  run('setup({ring:169,hub:1});draft.positions[0][2]=draft.positions[1][2]=0;caseGroup=0;draft.groups[0]={...groupDefaults(),channels:[1,2],layout:0,gap:3,mode:1,bright:128,reverse:1};drawEffectPreview();drawCase();');
  verifySelected(Array.from({length:170},(_,i)=>169-i));
  run('reads.set(1,{count:16,reverse:true});restartCasePreview()');
  verifySelected(Array.from({length:170},(_,i)=>i));
  run('caseChannel=2;drawEffectPreview();drawCase()');
  verifySelected(Array.from({length:32},(_,i)=>173+Math.round(i*63/31)));
});

test('strips retain exactly 32 samples and original LED-index interpolation',()=>{
  run('setup({ring:169,hub:1});draft.geometry.fans[1].led_counts={ring:0,hub:170};caseChannel=2;drawEffectPreview();drawCase()');
  assert.equal(val('previewLength(2)'),64);assert.equal(val('previewSamples(2)'),32);
  assert.equal(val('sceneDTO.zones[1].samples'),32);assert.equal(run('sceneDTO.zones[1].ledCounts'),undefined);
  assert.equal(val('geometry.lightRanges.filter(r=>r.channel===2).length'),32);
  verifySelected(Array.from({length:32},(_,i)=>Math.round(i*63/31)));
  run('reads.set(2,{count:64,reverse:true});restartCasePreview()');
  verifySelected(Array.from({length:32},(_,i)=>63-Math.round(i*63/31)));
});

test('single-center LED and legacy split migration use the same helper end to end',()=>{
  run('setup({ring:0,hub:1})');verifySelected([0]);
  assert.equal(val('sceneDTO.zones[0].samples'),1);
  run('delete draft.geometry.fans[0].led_counts;draft.geometry.fans[0].led_layout="ring-hub";drawEffectPreview();drawCase()');
  assert.deepEqual(val('sceneDTO.zones[0].ledCounts'),{ring:12,hub:4});
  verifySelected(Array.from({length:16},(_,i)=>i));
});

test('spatial plans use independent outer/center angles and radii in both previews',()=>{
  const counts={ring:12,hub:6};
  for(const layout of [11,12,15])for(const groupReverse of [false,true])for(const channelReverse of [false,true]){
    // 47 degrees shifts the 12-LED rim by one LED and the 6-LED hub by zero.
    const options={layout,angle:47,groupReverse,channelReverse};
    configureSpatial(counts,options);
    assert.equal(val('previewPlans(draft.groups[0]).get(1).count'),18);
    assert.deepEqual(planPositions(),expectedFanIndices(counts,{...options,channelReverse:false}).map(index=>[index,256]));
    verifySelected(expectedFanIndices(counts,options));
    const circles=val("byId('case-ring').children[1].children");
    circles.forEach((circle,index)=>near(Math.hypot(circle.attrs.cx-40,circle.attrs.cy-40),
      index<12?30.5:30.5*18/86));
  }
});

test('spatial hub-only and single-center channels never use the outer radius',()=>{
  for(const counts of [{ring:0,hub:6},{ring:0,hub:1}])for(const layout of [11,12]){
    const options={layout,angle:359,groupReverse:true,channelReverse:true};
    configureSpatial(counts,options);
    assert.deepEqual(planPositions(),expectedFanIndices(counts,{...options,channelReverse:false}).map(index=>[index,256]));
    verifySelected(expectedFanIndices(counts,options));
  }
});

test('moving spatial fields retain partition coordinates and direction across ticks',()=>{
  const counts={ring:8,hub:4};
  for(const layout of [23,24])for(const direction of [0,1]){
    const options={layout,angle:90,groupReverse:true,direction};
    configureSpatial(counts,options);
    verifySelected(expectedFanIndices(counts,options));
    for(const tick of [75,510,1023,1098]){
      const expected=expectedFanIndices(counts,{...options,tick});
      assert.deepEqual(planPositions(tick),expected.map(index=>[index,256]));
      // Production 3D painting translates milliseconds into the same scene tick.
      run(`paintCase3D(${tick}*40/3,previewPlans(draft.groups[caseGroup]))`);
      assert.deepEqual(val('colors[1]').map(colorIndex),expected);
    }
  }
});

test('zero hub retains the historical full-ring spatial formula',()=>{
  const counts={ring:18,hub:0};
  for(const layout of [11,12,15,23,24])for(const angle of [0,47,359])for(const reversed of [false,true]){
    const options={layout,angle,groupReverse:reversed,direction:1};
    configureSpatial(counts,options);
    for(const tick of [0,511]){
      const expected=Array.from({length:18},(_,led)=>{
        const rotated=(led+Math.floor(angle*18/360))%18;
        const local=reversed?17-rotated:rotated,phase=local*2*Math.PI/18;
        return [expectedSpatialIndex(layout,[278+24*Math.sin(phase),246-24*Math.cos(phase)],tick,1),256];
      });
      assert.deepEqual(planPositions(tick),expected);
      if(tick===0)verifySelected(expected.map(([index])=>index));
    }
  }
});
console.log(`\n${passed} exact fan-count preview bridge checks passed. Source: ${dir}`);

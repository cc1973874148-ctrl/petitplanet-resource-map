// node benchmark.cjs <extracted program directory> [samples, default 36]
// Local synthetic pan benchmark. No server or game required. Use the same GPU mode for both runs.
'use strict';
const {chromium}=require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'), cp=require('node:child_process');
const root=path.resolve(process.argv[2]), samples=Number(process.argv[3]||36);
assert(Number.isSafeInteger(samples)&&samples>=10&&samples<=500);
const origin='http://localhost';
const html=fs.readFileSync(path.join(root,'snapshot_view.html'));
const three=fs.readFileSync(path.join(root,'map-assets/vendor/three.min.js'));
const W=208,H=184,types=Buffer.alloc(W*H),heights=Buffer.alloc(W*H), mats=Buffer.alloc(W*H*2);
const roads=process.env.BENCH_ROADS==='1';
const palette=fs.existsSync(path.join(root,'map-assets/road-palette.js'))?fs.readFileSync(path.join(root,'map-assets/road-palette.js')):Buffer.from('window.ROAD_PALETTE={};');
const b64=b=>b.toString('base64');
for(let y=0;y<H;y++)for(let x=0;x<W;x++){
  const i=y*W+x,d=Math.hypot((x-W/2)/100,(y-H/2)/86);
  types[i]=d>1?2:d>.95?4:d>.89?3:Math.abs(x-83-9*Math.sin(y/13))<2?1:0;
  heights[i]=d>.78?0:d>.60?1:2+Number(x>130&&y<90);
  if(roads&&!types[i]&&(x%24<3||y%32<3))mats[i*2]=5;
}
const meta={map_id:'offline',terrain_id:'island',grid_region:[0,0,W,H],island_bounds:[0,0,W-1,H-1],
  grid_types_b64:b64(types),grid_heights_b64:b64(heights),grid_overlay_b64:b64(Buffer.alloc(W*H)),grid_material_b64:b64(mats),
  names_by_config:{41001:'红鱼',41002:'蓝鱼',44061:'蚕蛾'}};
const entities=[],fish_groups=[];
for(let i=0;i<160;i++){
 const fish=i<48,a=i*2.39996323,r=fish?.965:.82*Math.sqrt((i-47)/112);
 const x=W/2+100*r*Math.cos(a),y=H/2+86*r*Math.sin(a),guid=String(3458764513820541000n+BigInt(i));
 entities.push({guid,category:'creature',asset_path:fish?'Entity/Creature/3_Fish/MediumShadow.prefab':'Entity/Creature/4_Insect/Moth.prefab',
    config_id:fish?2:44061,grid_xy:[x,y],world_xyz:[x,1,y],is_active:true,size_scale:1+i%96});
 if(fish)fish_groups.push({shadow_guids:[guid],shadow_grid:[x,y],shadow_config:2,shadow_count:1,matched:true,logical_fish_id:String(500+i),fish_config:41001+i%2,star:1+i%3});
}
const frame={frame:1,entities,fish_groups,summary:{with_transform:entities.length},player:{}};
const status={ok:true,monitoring:false,server_pid:14,on:false,phase:'off',interval:30};
const responses=new Map(Object.entries({'/api/snapshot/status':status,'/api/auto/status':status,'/api/theme':{theme:'light'},'/api/live':frame,
 '/api/terrain':meta,'/api/quality':{},'/api/quality-config':{41001:'purple',41002:'white',44061:'white'},'/api/stars':{41001:3,41002:3,44061:3},
 '/icons/manifest.json':{by_config:{41001:'red.svg',41002:'blue.svg',44061:'moth.svg'},by_stem:{}}}));
const colors={'/icons/red.svg':'#c21','/icons/blue.svg':'#29a','/icons/moth.svg':'#883'};
const summarize=arr=>{
 const a=arr.slice().sort((x,y)=>x-y),q=p=>Number(a[Math.ceil(a.length*p)-1].toFixed(2));
 return {median:q(.5),p95:q(.95)};
};
async function memory(cdp,pageCDP){
 await pageCDP.send('HeapProfiler.collectGarbage');
 const {usedSize}=await pageCDP.send('Runtime.getHeapUsage');
 const result={jsLiveMiB:+(usedSize/1048576).toFixed(2)};
 if(process.platform==='win32'){
   const ids=(await cdp.send('SystemInfo.getProcessInfo')).processInfo.map(p=>p.id).filter(n=>Number.isSafeInteger(n)&&n>0);
   if(ids.length){
    const script='$p=Get-Process -Id '+ids.join(',')+' -ErrorAction SilentlyContinue; [PSCustomObject]@{chromeProcesses=$p.Count;privateMiB=[Math]::Round(($p|Measure-Object PrivateMemorySize64 -Sum).Sum/1MB,1);workingSetMiB=[Math]::Round(($p|Measure-Object WorkingSet64 -Sum).Sum/1MB,1)}|ConvertTo-Json -Compress';
    Object.assign(result,JSON.parse(cp.execFileSync('powershell.exe',['-NoProfile','-NonInteractive','-Command',script],{windowsHide:true,encoding:'utf8',timeout:10000})));
   }
 }
 return result;
}
async function bench(browser){
 const page=await browser.newPage({viewport:{width:1440,height:900},deviceScaleFactor:1,serviceWorkers:'block'});
 const errors=[];
 page.on('pageerror',e=>errors.push(e.message));
 const cdp=await browser.newBrowserCDPSession(),pageCDP=await page.context().newCDPSession(page);
 await page.addInitScript(()=>{
   const orig=window.setInterval;
   window.setInterval=(fn,...a)=>['syncAutoStatus','syncThemeFromServer','paintAuto','initStars'].includes(fn.name)?900001:orig(fn,...a);
 });
 await page.route('**/*',r=>{
  const u=new URL(r.request().url()),p=u.pathname;
  if(u.origin!==origin||r.request().method()!=='GET'){errors.push('nonlocal or write request');return r.abort();}
  if(p==='/')return r.fulfill({body:html,contentType:'text/html; charset=utf-8'});
  if(p==='/map-assets/vendor/three.min.js')return r.fulfill({body:three,contentType:'application/javascript'});
  if(p==='/map-assets/road-palette.js')return r.fulfill({body:palette,contentType:'application/javascript'});
  if(process.env.VERIFY_RENDER==='1' && ['/map-assets/models-3d.json','/map-assets/textures/stone-path.png'].includes(p))
   return r.fulfill({path:path.join(root,p.slice(1))});
  if(responses.has(p))return r.fulfill({json:responses.get(p)});
  if(colors[p])return r.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="34" height="26"><ellipse cx="17" cy="13" rx="16" ry="12" fill="'+colors[p]+'"/></svg>'});
  return r.fulfill({status:404,body:''});
 });
 await page.goto(process.env.VERIFY_RENDER==='1'?origin+'/?extent=plan':origin);
 await page.waitForFunction(()=>state.data&&state.terrainReady&&state.iconManifest.by_config[41001]&&iconImageFor({config_id:41001})&&iconImageFor({config_id:44061}),null,{timeout:18000});
 if(html.includes("road-palette.js"))await page.waitForFunction(()=>roadReady);
 const desc=await page.evaluate(()=>{
  if(!terrainGL?.ready||terrainGL.renderer.getContext().isContextLost())throw Error('WebGL unavailable: cannot compare GPU terrain');
  const renderer=terrainGL.renderer,gl=renderer.getContext(),debug=gl.getExtension('WEBGL_debug_renderer_info');
  const key=debug?debug.UNMASKED_RENDERER_WEBGL:gl.RENDERER;
  const real=renderer.render.bind(renderer);
  window.terrainPasses=0;
  renderer.render=(...args)=>{const value=real(...args);window.terrainPasses++;return value;};
  return {renderer:gl.getParameter(key),version:gl.getParameter(gl.VERSION),visibleCells:terrainCells.length,entities:state.data.entities.length,
    groups:state.fishGroups.length,three:THREE.REVISION,angle:gl.getParameter(gl.VENDOR)};
 });
 console.log(JSON.stringify({browser:browser.version(),...desc,samples,roads}));
 assert.equal(desc.groups,48);
 if(process.env.VERIFY_RENDER==='1'){
  await page.waitForFunction(()=>roadReady && models3D?.ready);
  const result=await page.evaluate(()=>{
   if(getComputedStyle(document.getElementById('terrain3d')).display==='none')throw Error('hidden terrain');
   let error=0, samples=0;
   for(const extent of ['main','plan']){
    document.getElementById('extentSelect').value=extent;applyExtent();
    cam.panX+=17;cam.panY-=9;
    if(extent==='main')cam.yaw+=.83;
    redraw(true);
    for(const g of state.fishGroups){
     const [x,y]=state.byGuid.get(g.shadow_guids[0]).grid_xy;
     for(const h of [0,1,4]){
      const p=new THREE.Vector3(x,h,-y).project(terrainGL.camera);
      const [u,v]=projXZ(x,y,h);
      error=Math.max(error,Math.hypot((1+p.x)*VW/2-u,(1-p.y)*VH/2-v));
      samples++;
     }
    }
   }
   const camera=JSON.stringify(cam);
   const uv=()=>terrainGL.mesh.geometry.attributes.uv.array.slice();
   const before=uv(),meta=state.meta;
   const layer=new Uint8Array(materialGrid.data.length);
   const ids=Object.keys(ROAD_PALETTE).map(Number);
   const cells=terrainCells.filter(c=>c.t===0&&c.x>92&&c.x<121&&c.y>84&&c.y<105);
   cells.forEach((c,i)=>layer[2*(c.y*materialGrid.w+c.x)]=ids[i%ids.length]);
   const repaint=bytes=>{
    let s='';for(const b of bytes)s+=String.fromCharCode(b);
    applyTerrainMeta({...meta,terrain_id:state.terrainId+'-edited',grid_material_b64:btoa(s)});
    redraw(true);
   };
   repaint(layer);
   const changed=uv().some((v,i)=>v!==before[i]);
   const count=new Set(terrainCells.filter(c=>isRoadCell(c)).map(c=>c.material)).size;
   repaint(layer.fill(0));
   return {samples,error,count,changed,restored:uv().every((v,i)=>v===before[i]),
    camera:camera===JSON.stringify(cam),icons:state.hits.length,models:Object.keys(models3D.data).length};
  });
  console.log(result);
  assert(result.error<.01 && result.samples===288 && result.count===29 && result.changed && result.restored && result.camera && result.icons>0 && result.models>0);
  await page.evaluate(()=>{
   window.contextTest=terrainGL.renderer.getContext().getExtension('WEBGL_lose_context');
   window.contextTest.loseContext();
  });
  await page.waitForFunction(()=>!terrainGL.ready && ctx.getImageData(100,100,1,1).data[3]>0 && state.hits.length);
  await page.evaluate(()=>window.contextTest.restoreContext());
  await page.waitForFunction(()=>terrainGL.ready && ctx.getImageData(100,100,1,1).data[3]===0 && terrainGL.mesh && state.hits.length);
  assert.deepEqual(errors,[]);
  console.log('PASS terrain projection, paving and removal, fallback and WebGL restoration');
  return;
 }

 for(const mode of ['whole3D','plan','zoom3D']){
  await page.evaluate(([m,fixed])=>{
    document.getElementById('extentSelect').value=m==='plan'?'plan':'main';applyExtent();
    if(fixed)Object.assign(cam,{tx:104,tz:92,panX:-120,panY:0,dist:380,zoom:3.6,
      yaw:m==='plan'?0:32*Math.PI/180,pitch:m==='plan'?Math.PI/2:58*Math.PI/180});
    if(m==='zoom3D')cam.zoom*=2.4;
    window.basePan=[cam.panX,cam.panY];redraw(true);
  },[mode,process.env.FIXED_CAMERA==='1']);
  const run=n=>page.evaluate(async count=>{
   const terrain=terrainGL.renderer,gl=terrain.getContext(),pixel=new Uint8Array(4);
   const js=[],sync=[],g0=window.terrainPasses;
   for(let i=0;i<count;i++){
    await new Promise(requestAnimationFrame);
    cam.panX=window.basePan[0]+40*Math.sin(i*.22);cam.panY=window.basePan[1]+22*Math.cos(i*.22);
    const start=performance.now(),before=window.terrainPasses;
    redraw(true);
    const submitted=performance.now();
    if(window.terrainPasses!==before)gl.readPixels(Math.floor(gl.drawingBufferWidth/2),Math.floor(gl.drawingBufferHeight/2),1,1,gl.RGBA,gl.UNSIGNED_BYTE,pixel);
    else ctx.getImageData(720,450,1,1);
    entityCtx.getImageData(720,450,1,1);
    const done=performance.now();
    js.push(submitted-start);sync.push(done-start);
   }
   return {js,sync,passes:window.terrainPasses-g0,triangles:window.terrainPasses>g0?terrain.info.render.triangles:0,hits:state.hits.length,lost:gl.isContextLost()};
  },n);
  await run(8);
  const result=await run(samples);
  assert(!result.lost&&result.hits>0);
  if(mode!=='plan'||result.passes)assert(result.passes>=samples&&result.triangles>0);
  console.log(JSON.stringify({mode,fixed:process.env.FIXED_CAMERA==='1',redrawMs:summarize(result.js),withReadbackMs:summarize(result.sync),terrainDraws:result.passes,triangles:result.triangles,hits:result.hits,...await memory(cdp,pageCDP)}));
 }
 assert.deepEqual(errors,[]);
}
(async()=>{
 const args=['--disable-background-networking','--enable-gpu','--enable-precise-memory-info'];
 if(process.env.BENCH_ANGLE)args.push('--use-angle='+process.env.BENCH_ANGLE);
 const browser=await chromium.launch({channel:'chrome',headless:true,args});
 try{await bench(browser);}finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

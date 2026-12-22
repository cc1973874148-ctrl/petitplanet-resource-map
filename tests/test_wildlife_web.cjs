'use strict';

// Offline Chrome checks for the history dialog. No game, writes or live map.
// WILDLIFE_PREVIEW optionally saves screenshots of the synthetic fixture.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const file = process.env.SNAPSHOT_VIEW_PATH || path.resolve(__dirname, '../snapshot_view.html');
const three = process.env.THREE_JS_PATH || path.join(path.dirname(file), 'map-assets/vendor/three.min.js');
const icons = path.resolve(path.dirname(three), '../../icons');
const previews = process.env.WILDLIFE_PREVIEW;
const names = {41001:'三色锦鲤',41002:'草鱼',41003:'虹鳟',43001:'豆形拳蟹',43005:'锦绣龙虾',
  44052:'独角仙',44056:'兰花螳螂',44061:'蚕蛾',44107:'豹纹守宫'};
const fixture = [
  [41002,'white', 8,6,2,0], [44061,'white',4,4,2,0], [43001,'purple',3,1,1,0],
  [44052,'purple',1,3,2,1], [41003,'purple',3,2,3,0], [44056,'gold',1,1,1,0],
  [43005,'gold',1,0,1,0], [44107,'gold',0,0,1,0], [41001,'purple',2,3,2,1]
];
const counts = [];
for (const [config,quality,...stars] of fixture) {
  const kind = config < 43000 ? 'fish' : config < 44000 ? 'coast' : 'insect';
  stars.forEach((n,i) => {
    const item = {kind,config,quality,star:['1','2','3','rainbow'][i]};
    if (n > 0) counts.push({...item,n:1,fresh:0});
    if (n > 1) counts.push({...item,n:n-1,fresh:1});
  });
}
const sum = rows => rows.reduce((s,x)=>s+x.n,0);
const ticks = 1798008000;
function visit(id) {
  return {id, source:id===3?'match':'new', first_at:ticks+id*3600, last_at:ticks+id*3600+600,
    samples:21, visible:26, skipped:0};
}
async function test(browser) {
  const page = await browser.newPage({viewport:{width:1440,height:1320},serviceWorkers:'block'});
  page.setDefaultTimeout(7000);
  const errors = [], writes = [], reads = [];
  const houses=[{id:1,name:'我的岛',strong:1,visits:2},{id:2,name:'朋友的岛',strong:1,visits:1}];
  let version=7, status='ready', stale=false, hold=null;
  page.on('pageerror', e=>errors.push(e.message));
  await page.route('**/*', async route=>{
    const req=route.request(), u=new URL(req.url()), p=u.pathname;
    const send=json=>route.fulfill({json});
    if (u.origin!=='http://localhost') { errors.push('remote'); return route.abort(); }
    if (p==='/') return route.fulfill({path:file,contentType:'text/html'});
    if (p==='/map-assets/vendor/three.min.js') return route.fulfill({path:three,contentType:'application/javascript'});
    if (p.startsWith('/icons/')) {
      const source=path.join(icons,path.basename(p));
      if (fs.existsSync(source)) return route.fulfill({path:source});
    }
    if (p==='/api/auto/status' || p==='/api/snapshot/status')
      return send({ok:true,server_pid:42,interval:30,on:false,phase:'off',last_capture:null});
    if (p==='/api/live') return send({entities:[],player:{},frame:1});
    if (p==='/api/stars') return send({41002:1});
    if (p==='/api/theme') return send({theme:'light'});
    if (p==='/api/wildlife') {
      if (req.method()==='POST') {
        const payload=req.postDataJSON();
        writes.push(payload);
        if (req.headers()['x-petitplanet-server-pid']!=='42' ||
            req.headers()['x-petitplanet-action']!=='1') errors.push('bad write headers');
        if (stale || payload.revision!==String(version))
          return route.fulfill({status:409,json:{ok:false,error:'history_changed'}});
        if (payload.action==='rename') houses.find(h=>h.id===payload.island).name=payload.name;
        ++version;
        return send({ok:true,server_pid:42,island:payload.target||payload.island});
      }
      const params=Object.fromEntries(u.searchParams);
      reads.push(params);
      const island=Number(params.island)||1;
      const snapshot = {status,ok:true,server_pid:42,island,active_island:1,current:3,
        revision:String(version), islands:houses,visit:+params.visit,span:params.span,
        visits:island===1?[visit(3),visit(1)]:[visit(2)],
        counts:island===1?counts:[{config:43005,kind:'coast',star:'unknown',quality:'unknown',fresh:1,n:2}]};
      if (hold) {const h=hold;hold=null;h.ready();await h.promise;}
      return send(snapshot);
    }
    if (req.method()==='POST') errors.push('unexpected '+p);
    return route.fulfill({status:404,body:''});
  });
  const by=id=>page.locator('#'+id);
  const button=page.locator('#wildOpen:visible,.wild-compact:visible').first();
  const total=page.locator('[data-scope=all] strong');
  const ready=()=>page.locator('.wild-main:visible').waitFor();
  const open=async()=>{await button.click(); await ready();};
  const image=async label=>{
    if (previews) await by('wildDialog').screenshot({path:previews+label+'.png'});
  };
  await page.goto('http://localhost/');
  await page.waitForFunction(()=>state.data && state.starMap[41002]===1);
  await page.evaluate(n=>{state.namesByConfig=n;}, names);
  assert.equal(reads.length,0);
  await open();
  assert.equal(+await total.textContent(),sum(counts));
  assert.equal(await by('wildRows').locator('tr').count(),fixture.length);
  assert.match(await by('wildState').textContent(),/自动匹配/);
  assert.equal(+await page.locator('[data-scope=fresh] strong').textContent(),sum(counts.filter(r=>r.fresh)));
  for (const filter of ['#wildStars','#wildColors']) {
    assert.equal(await page.locator(filter+' .wild-key b').evaluateAll(bs=>bs.reduce((s,n)=>s+Number(n.textContent),0)), sum(counts));
  }
  await image('light');
  await page.locator('[data-scope=fresh]').click();
  await page.locator('[data-type=fish]').click();
  assert.equal(+await total.textContent(),sum(counts.filter(r=>r.kind==='fish')));
  await by('wildSearch').fill('三色');
  assert.equal(await by('wildRows').locator('tr').count(),1);
  assert.equal(+await by('wildRows').locator('td').nth(2).textContent(),sum(counts.filter(r=>r.config===41001&&r.fresh)));
  await by('wildSearch').fill('');
  await page.locator('[data-type=all]').click();
  await by('wildIsland').selectOption('2');
  await page.waitForFunction(()=>document.querySelector('[data-scope=all] strong')?.textContent==='2');
  assert.match(await by('wildState').textContent(),/历史/);
  assert.match(await by('wildColors').textContent(),/未知/);
  await by('wildSpan').selectOption('today');
  await ready();
  assert.equal(reads.at(-1).span,'today');
  await by('wildManage').click();
  await by('wildName').fill('<img src=x> 岛');
  await page.locator('#wildRename button').click();
  await page.waitForFunction(()=>document.querySelector('#wildIsland option:checked').textContent.includes('<img'));
  assert.equal(await by('wildIsland').locator('img').count(),0);
  assert.deepEqual(writes[0],{action:'rename',name:'<img src=x> 岛',island:2,revision:'7'});
  console.log('PASS independent totals, first/new, rainbow, filter, safe alias and date selection');

  await by('wildIsland').selectOption('1');
  await ready();
  await by('wildVisit').selectOption('1');
  await ready();
  await by('wildManage').click();
  await by('wildTransfer').selectOption('2');
  await page.locator('#wildMove button').click();
  await page.waitForFunction(()=>document.querySelector('#wildIsland').value==='2');
  assert.deepEqual(writes[1],{action:'move',visit:1,target:2,island:1,revision:'8'});
  stale=true;
  await by('wildManage').click();
  await page.locator('#wildRename button').click();
  await by('wildNotice').getByText(/未保存/).waitFor();
  await page.keyboard.press('Escape');
  await by('wildDialog').waitFor({state:'detached'});
  stale=false;
  console.log('PASS explicit visit reassignment, service binding, stale write and dismissal');

  await page.evaluate(()=>applyTheme('dark',false,false));
  await open();
  await image('dark');
  let release,start;
  const started=new Promise(r=>{start=r;});
  hold={ready:start,promise:new Promise(r=>{release=r;})};
  await page.evaluate(()=>{void state.reloadWildlife();});
  await started;
  await by('wildIsland').selectOption('2');
  await ready();
  release();
  await page.waitForTimeout(80);
  assert.equal(await by('wildIsland').inputValue(),'2');
  await by('wildClose').click();
  await by('wildDialog').waitFor({state:'detached'});
  await page.setViewportSize({width:390,height:780});
  await open();
  assert(await by('wildDialog').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
  await image('narrow');
  const sticky=await page.locator('.wild-table').evaluate(el=>{
    const first=el.querySelector('tbody td'), corner=el.querySelector('th');
    const x=first.getBoundingClientRect().left, y=corner.getBoundingClientRect().top;
    el.scrollLeft=el.scrollWidth;
    el.scrollTop=el.scrollHeight;
    return el.scrollLeft>0 && el.scrollTop>0 && Math.abs(first.getBoundingClientRect().left-x)<1 &&
      Math.abs(corner.getBoundingClientRect().left-x)<1 && Math.abs(corner.getBoundingClientRect().top-y)<1;
  });
  assert(sticky,'the species column and header must remain visible when scrolling');
  await by('wildDialog').evaluate(el=>{el.scrollTop=el.scrollHeight;});
  assert(await by('wildClose').evaluate(el=>el.getBoundingClientRect().y>0));
  status='uncertain';
  await page.evaluate(()=>{void state.reloadWildlife();});
  await by('wildNotice').getByText(/没能确认世界/).waitFor();
  assert(await page.locator('.wild-main').isHidden());
  await by('wildClose').click();
  await by('wildDialog').waitFor({state:'detached'});
  assert.deepEqual(errors,[]);
  console.log('PASS delayed reply, uncertain identity, narrow, light/dark and no unsolicited captures');
  await page.close();
}
(async()=>{
  const browser=await chromium.launch({channel:process.env.PLAYWRIGHT_CHANNEL||'chrome',headless:true});
  try { await test(browser); } finally { await browser.close(); }
})().catch(err=>{console.error(err);process.exitCode=1;});

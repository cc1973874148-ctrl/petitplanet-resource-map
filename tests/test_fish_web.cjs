'use strict';

// Offline regression, run like test_web.cjs. Only synthetic terrain, fish,
// icons and codex entries are used. FISH_SCREENSHOT optionally saves a PNG.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const view = process.env.SNAPSHOT_VIEW_PATH || path.resolve(__dirname, '../snapshot_view.html');
const html = fs.readFileSync(view);
const three = fs.readFileSync(process.env.THREE_JS_PATH || path.join(path.dirname(view), 'map-assets/vendor/three.min.js'));
const origin = 'http://localhost';
const id = n => String(3458764513820541000n + BigInt(n));
const shadow = (n, x = 40, y = 40, config = 2) => ({
  guid: id(n), config_id: config, grid_xy: [x, y], world_xyz: [x, 0, y],
  asset_path: 'Sim/Creature/3_Fish/' + ['','Small','Medium','Big'][config] + 'Shadow.prefab'
});
const group = (ns, species, star = 1, config = 2) => ({
  shadow_guids: ns.map(id), shadow_grid: [40, 40], shadow_config: config,
  shadow_count: ns.length, fish_config: species, matched: !!species, star
});
let frame = 0;
const snapshot = (entities, fish_groups) => ({
  frame: ++frame, entities, fish_groups, summary: { with_transform: entities.length }, player: {}
});
const pair = () => snapshot([shadow(1), shadow(2)], [group([1], 41001, 3), group([2], 41002)]);
const names = { 41001: '模拟红鲷', 41002: '模拟蓝鱼', 41003: '模拟银鱼' };
const byName = { 模拟红鲷: { quality: 'gold' }, 模拟蓝鱼: { quality: 'white' } };
const stars = { 41001: 0, 41002: 1, 41003: 3 };
const icons = { 41001: 'red.svg', 41002: 'blue.svg' };
const terrain = Buffer.alloc(80 * 80, 2);
for (let i = 0; i < terrain.length; ++i) {
  const d = Math.hypot(i % 80 - 26, Math.floor(i / 80) - 57);
  terrain[i] = d < 12 ? 0 : d < 15 ? 3 : d < 18 ? 4 : 2;
}
const meta = {
  map_id: 'test', terrain_id: 'sim', names_by_config: names, grid_region: [0, 0, 80, 80],
  island_bounds: [0, 0, 79, 79], grid_types_b64: terrain.toString('base64'),
  grid_heights_b64: Buffer.alloc(80 * 80).toString('base64')
};
const icon = color => '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="34">' +
  '<path fill="' + color + '" d="M1 3L14 13C32 -8 57 3 63 17C57 31 32 42 14 21L1 31Z"/>' +
  '<circle cx="51" cy="13" r="3" fill="white"/></svg>';
const overlaps = (a, b) => a.x0 < b.x1 && a.x1 > b.x0 && a.y0 < b.y1 && a.y1 > b.y0;

async function test(browser) {
  const page = await browser.newPage({ viewport: { width: 1360, height: 790 }, serviceWorkers: 'block' });
  const errors = [];
  let releaseIcon;
  const lateIcon = new Promise(resolve => { releaseIcon = resolve; });
  page.setDefaultTimeout(6000);
  page.on('pageerror', err => errors.push(err.stack));
  page.on('dialog', async dialog => { errors.push('unexpected dialog'); await dialog.dismiss(); });
  await page.addInitScript(() => {
    const real = window.setInterval;
    window.setInterval = (fn, ms, ...args) => ['syncAutoStatus', 'initStars', 'syncThemeFromServer', 'paintAuto'].includes(fn.name)
      ? 900001 : real(fn, ms, ...args);
  });
  await page.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url());
    if (url.origin !== origin || req.method() !== 'GET') {
      errors.push(req.method() + ' ' + req.url());
      return route.abort();
    }
    const respond = json => route.fulfill({ json });
    switch (url.pathname) {
      case '/': return route.fulfill({ contentType: 'text/html', body: html });
      case '/map-assets/vendor/three.min.js':
        return route.fulfill({ contentType: 'application/javascript', body: three });
      case '/api/theme': return respond({ theme: 'light' });
      case '/api/auto/status': return respond({ ok: true, server_pid: 42, on: false, interval: 30, phase: 'wait' });
      case '/api/snapshot/status': return respond({ ok: true, server_pid: 42, monitoring: false });
      case '/api/live': return respond(pair());
      case '/api/stars': return respond(stars);
      case '/api/terrain': return respond(meta);
      case '/api/quality': return respond(byName);
      case '/api/quality-config': return respond({ 41001: 'gold', 41002: 'white' });
      case '/icons/manifest.json': return respond({ by_config: icons, by_stem: {} });
      case '/icons/red.svg': return route.fulfill({ contentType: 'image/svg+xml', body: icon('#ee5038') });
      case '/icons/blue.svg': return route.fulfill({ contentType: 'image/svg+xml', body: icon('#1677cc') });
      case '/icons/late.svg':
        await lateIcon;
        return route.fulfill({ contentType: 'image/svg+xml', body: icon('#888888') });
      default: return route.fulfill({ status: 404, body: '' });
    }
  });
  await page.goto(origin);
  await page.waitForFunction(() => state.data && state.terrainReady && state.qualityByConfig[41001] &&
    state.qualityByName['模拟蓝鱼'] && state.starMap[41002] && iconImageFor({ config_id: 41001 }) && iconImageFor({ config_id: 41002 }));
  await page.evaluate(() => {
    Object.assign(cam, { tx: 40, tz: 40, zoom: 12, panX: 0, panY: 0 });
    redraw(true);
  });
  if (process.env.FISH_GPU === '1') {
    const renderer = await page.evaluate(() => {
      const gl = terrainGL.renderer.getContext();
      return gl.getParameter(gl.getExtension('WEBGL_debug_renderer_info').UNMASKED_RENDERER_WEBGL);
    });
    assert(renderer && !/SwiftShader|Basic Render Driver|WARP/i.test(renderer));
    console.log('GPU', renderer);
  }
  const read = () => page.evaluate(() => ({
    selected: state.selected,
    counts: bioCounts(), total: kindCounts().fish, shadows: fishShadowCounts(state.data.entities).groupCount,
    notices: Array.from(document.querySelectorAll('#noticeList .notice-name'), el => el.textContent),
    hits: state.hits.map(({ guid, x0, x1, y0, y1 }) => {
      const x = (x0 + x1) / 2, y = (y0 + y1) / 2;
      const e = state.byGuid.get(guid), info = state.fishInfoByGuid.get(guid);
      return { guid, x0, x1, y0, y1, x, y, anchor: projXZ(...e.grid_xy, .2).slice(0, 2),
        species: info?.fish_config, quality: bioQuality(e), rainbow: bioIsRainbow(e), hit: hitAtPoint(x, y)?.guid,
        rgb: [...entityCtx.getImageData(x * DPR, y * DPR, 1, 1).data].slice(0, 3) };
    })
  }));
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
  const initial = await read();
  if (process.env.FISH_SCREENSHOT) await page.screenshot({ path: process.env.FISH_SCREENSHOT });
  await page.evaluate(() => { state.qualityByConfig = {}; renderMap(); });
  const nameOnly = await read();
  assert.deepEqual(errors, []);
  assert.deepEqual(initial.notices, [names[41001]]);
  assert.equal(initial.hits.length, 2);
  if (process.env.FISH_BASELINE) {
    assert(overlaps(...initial.hits));
    assert.equal(initial.hits[0].hit, id(2));
    assert.equal(initial.shadows, 1);
    assert.equal(nameOnly.hits.length, 0);
    console.log('REPRO', JSON.stringify(initial), 'hits after name-based quality:', nameOnly.hits.length);
    return;
  }
  const apply = async data => {
    await page.evaluate(d => applySnapshot(d), data);
    return read();
  };
  const check = (result, count) => {
    assert.equal(result.hits.length, count);
    assert.equal(result.shadows, count);
    assert.equal(result.total, count);
    assert.equal(result.counts.types.fish, count);
    for (const [i, a] of result.hits.entries()) {
      assert.equal(a.hit, a.guid);
      for (const b of result.hits.slice(i + 1)) assert(!overlaps(a, b), 'overlapping ' + a.guid + ' and ' + b.guid);
    }
  };
  for (const result of [initial, nameOnly]) {
    check(result, 2);
    assert.equal(result.counts.qualities.gold, 1);
    assert.deepEqual(result.hits.map(h => h.rgb), [[238, 80, 56], [22, 119, 204]]);
    assert.deepEqual(result.hits.map(h => h.guid), [id(1), id(2)]);
    assert.deepEqual(result.hits[0].anchor, result.hits[1].anchor);
    assert(result.hits[0].x < result.hits[0].anchor[0] && result.hits[1].x > result.hits[1].anchor[0]);
  }
  // Each outline can be hidden independently without filtering the linked fish.
  const modes = await page.evaluate(() => {
    const fish = state.fishGroups.find(f => f.fish_config === 41001);
    const mode = () => fishOutlineMode({ ...fish, rainbow: true }, true);
    const results = [mode()];
    for (const index of [1, 2, 0]) {
      document.querySelector('#bioAltMode').children[index].click();
      results.push(mode());
    }
    return results;
  });
  assert.deepEqual(modes, ['rainbow', 'uncollected', 'gold', '']);
  check(await read(), 2);
  await page.evaluate(() => document.querySelector('#bioReset').click());
  assert.deepEqual(await page.evaluate(() => [state.altHideQuality, state.altHideRainbow,
    state.altHideUncollected]), [false, false, false]);
  const card = page.locator('#noticeList .notice').first();
  const pin = page.locator('#pin');
  for (const h of nameOnly.hits) {
    await page.mouse.move(h.x, h.y);
    assert.equal(await page.locator('#tip .tip-name').innerText(), names[h.species]);
    await page.mouse.click(h.x, h.y);
    assert.equal((await read()).selected, h.guid);
    await page.mouse.click(300, 510);
  }
  await card.click();
  assert.equal((await read()).selected, id(1));
  assert.equal(await pin.locator('.tip-name').innerText(), names[41001]);
  await page.evaluate(() => { cam.yaw += 1.4; cam.zoom = 4; renderMap(); });
  const turned = await read();
  check(turned, 2);
  const box = await pin.boundingBox();
  assert(Math.abs(box.x + box.width / 2 - turned.hits[0].x) < 2);
  assert(box.y + box.height < turned.hits[0].y0);
  await page.mouse.click(300, 510);
  assert.equal((await read()).selected, null);
  console.log('PASS 19-digit IDs, distinct pixels, name-based quality, hover, notice focus and pin after rotation');

  // First shadow is missing, another has a high GUID near world origin.
  const pack = [11, 12, 13, 14, 15].map(n => ({ ...shadow(n, 40, 40, 1), world_xyz: [0, 0, 0] }));
  const direct = { ...shadow(60, 10, 10), asset_path: 'Sim/Creature/3_Fish/Direct', config_id: 41002 };
  const clustered = snapshot([...pack, shadow(2, 40.1), shadow(3, 39.99), direct],
    [group([10, 11, 12, 13, 14, 15], 41001, 3, 1), group([2], 41002), group([3], 41002)]);
  const nearby = await apply(clustered);
  check(nearby, 4);
  assert.deepEqual(nearby.notices, [names[41001]]);
  assert.equal(nearby.hits.find(h => h.species === 41001).guid, id(11));
  const isolated = nearby.hits.find(h => h.guid === id(60));
  assert.equal(isolated.x, isolated.anchor[0]);
  assert.deepEqual(await page.evaluate(() => state.data.entities.map(e => e.grid_xy)), clustered.entities.map(e => e.grid_xy));
  await card.click();
  assert.equal((await read()).selected, id(11));
  await page.locator('#bioQualities .bio-chip').filter({ hasText: '金' }).click();
  assert(!(await read()).hits.some(h => h.guid === id(11)));
  await card.click();
  assert((await read()).hits.some(h => h.guid === id(11)));
  assert.equal(await page.evaluate(() => state.bioQualities.has('gold')), false);
  await page.mouse.click(300, 510);
  assert(!(await read()).hits.some(h => h.guid === id(11)));
  await page.locator('#bioReset').click();
  console.log('PASS surviving school member, origin false positive, adjacent fish, unmoved isolated marker and active filters');

  // No species inference from a nearby rainbow, from config 1/2/3, from a
  // stale group at the same coordinate, or from an explicit negative match.
  const school = [20, 21, 22, 23, 24, 25].map(n => shadow(n, 40, 40, 1));
  const unpaired = await apply(snapshot([...school, shadow(30), shadow(31, 40, 40, 3),
    { ...direct, grid_xy: [40, 40], color_id: 2 }, shadow(32, 40, 40, 2)],
    [group([999], 41001), { ...group([30], 41001), matched: false }, group([32], 41003, 99)]));
  check(unpaired, 5);
  if (process.env.FISH_FALLBACK_SCREENSHOT) await page.screenshot({ path: process.env.FISH_FALLBACK_SCREENSHOT });
  assert.equal(unpaired.hits.filter(h => h.species === null && !h.rainbow && !h.quality).length, 3);
  assert.deepEqual(unpaired.notices, [names[41002]]);
  assert.equal(unpaired.counts.qualities.white, 1);
  assert.equal(unpaired.counts.stars.rainbow, 1);
  const unknown = unpaired.hits.find(h => h.guid === id(30));
  await page.mouse.move(unknown.x, unknown.y);
  assert.match(await page.locator('#tip').innerText(), /未识别鱼影/);
  await page.locator('#bioStars .bio-chip').first().click();
  assert.deepEqual((await read()).hits.map(h => h.guid), [id(60)]);
  await page.locator('#bioReset').click();
  await page.locator('#bioQualities .bio-chip').first().click();
  assert.deepEqual((await read()).hits.map(h => h.guid), [id(60)]);
  await page.locator('#bioReset').click();
  console.log('PASS unresolved school, orphan shadows, direct fish, no inferred species, missing quality and stars');

  // The icon arrives after two further frames, with the same GUID reused.
  await page.evaluate(() => {
    state.iconManifest.by_config['41003'] = 'late.svg';
    state.starMap['41003'] = 0;
    window.labelsDrawn = [];
    const draw = entityCtx.fillText.bind(entityCtx);
    entityCtx.fillText = (text, ...args) => { labelsDrawn.push(text); return draw(text, ...args); };
  });
  const pending = await apply(snapshot([shadow(1)], [group([1], 41003, null)]));
  check(pending, 1);
  assert(await page.evaluate(() => labelsDrawn.includes('模拟银鱼')));
  await card.click();
  assert.equal((await read()).selected, id(1));
  await page.evaluate(m => applyTerrainMeta({ ...m, names_by_config: { ...m.names_by_config, 41003: '模拟银鱼二' } }), meta);
  assert.equal(await pin.locator('.tip-name').innerText(), '模拟银鱼二');
  assert.deepEqual((await read()).notices, ['模拟银鱼二']);
  const replaced = await apply(pair());
  assert.equal(replaced.selected, null);
  assert.deepEqual(replaced.notices, [names[41001]]);
  const fresh = snapshot([shadow(1)], [group([1], 41002)]);
  await apply(fresh);
  releaseIcon();
  await page.waitForFunction(() => iconImageFor({ config_id: 41003 }) && !iconRedrawTimer);
  const latest = await read();
  check(latest, 1);
  assert.deepEqual(latest.hits[0].rgb, [22, 119, 204]);
  assert.deepEqual(latest.notices, []);
  assert(await pin.isHidden());
  await apply(pair());
  await card.click();
  await page.evaluate(m => applyTerrainMeta({ ...m, map_id: 'another' }), meta);
  assert.equal((await read()).selected, null);
  await card.click();
  const empty = await apply(snapshot([], []));
  assert.equal(empty.selected, null);
  assert.equal(empty.hits.length, 0);
  assert(await pin.isHidden());
  assert.deepEqual(errors, []);
  console.log('PASS pending icon fallback, newest frame, same GUID replacement, change of world and disappearance');

  // A capture arrives first. Until the new terrain finishes loading, the
  // old boundary excludes one of two fish on the destination shoreline.
  const moving = snapshot([shadow(1, 40), shadow(2, 37)], [group([1], 41001, 3), group([2], 41002)]);
  await page.evaluate(m=>applyTerrainMeta({...m,map_id:'old',island_bounds:[0,0,18,79]}), meta);
  const travelling = await apply(moving);
  assert.equal(travelling.total, 1);
  await page.evaluate(m=>applyTerrainMeta({...m,map_id:'destination'}), meta);
  const arrived = await read();
  const coast = Buffer.alloc(80*80,2);
  for (let i=0;i<coast.length;i++){
    const d=Math.hypot(i%80-26,Math.floor(i/80)-26);
    coast[i]=d<12?0:d<15?3:d<18?4:2;
  }
  await apply(pair());
  await page.evaluate(m=>{applyTerrainMeta(m);resetView();},
    {...meta,map_id:'coast',terrain_id:'coast',grid_types_b64:coast.toString('base64')});
  const fitted=await read();
  const edge=await page.locator('.sidebar-cards').evaluate(el=>el.getBoundingClientRect().left);
  console.log('shoreline: after delayed terrain',arrived.total,'markers',fitted.hits.map(h=>Math.round(h.x1)),'sidebar',edge);
  assert.equal(arrived.total,2);
  assert.deepEqual(arrived.notices,[names[41001]]);
  check(fitted,2);
  for (const h of fitted.hits) assert(h.x1<edge && h.x0>=0,'fish under the sidebar');
  await page.evaluate(right=>{
    state.bioIconScale=1.25;
    cam.panX+=right-15-projXZ(40,40,.2)[0];
    redraw(true);
  },edge);
  const nearPanel=await read();
  check(nearPanel,2);
  for(const h of nearPanel.hits) assert(h.x1<edge && h.x0>=0,'enlarged marker moved under the sidebar');
  const view=()=>page.evaluate(()=>[cam.panX,cam.panY,cam.zoom,cam.yaw]);
  await page.evaluate(()=>{cam.panX-=60;cam.panY+=17;cam.zoom*=.85;redraw(true);});
  const manual=await view();
  await apply(pair());
  await page.evaluate(()=>applyTerrainMeta({...state.meta,island_bounds:[0,0,18,79]}));
  assert.equal((await read()).hits.length,0);
  await page.evaluate(()=>applyTerrainMeta({...state.meta,island_bounds:[0,0,79,79]}));
  assert.equal((await read()).total,2);
  assert.deepEqual(await view(),manual,'same-world boundary updates must preserve the user camera');
  await card.click();
  assert.equal((await read()).selected,id(1));
  assert.equal(await pin.locator('.tip-name').innerText(),names[41001]);
  assert.deepEqual(errors,[]);
  console.log('PASS delayed island boundary, visible shoreline, and matching notice after a world change');
  // A dense synthetic bank with unavailable icons needs off-axis slots.
  const bank = Array.from({length: 25}, (_, i) => shadow(300+i, 40+i%5, 40+Math.floor(i/5)));
  await page.evaluate(() => {
    Object.assign(cam,{tx:42,tz:42,zoom:3,panX:0,panY:0,yaw:.7});
    state.selected=null;
  });
  check(await apply(snapshot(bank,bank.map((e,i)=>group([300+i],41999)))),bank.length);
  assert.deepEqual(errors,[]);
  console.log('PASS dense rotated bank with individually clickable fallback markers');
}

(async () => {
  const browser = await chromium.launch({ headless: true, args: process.env.FISH_GPU === '1' ? ['--enable-gpu'] : ['--use-angle=swiftshader'], channel: process.env.PLAYWRIGHT_CHANNEL || 'chrome' });
  try { await test(browser); } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });

'use strict';

// Run with Node, Playwright and installed Chrome. Override PLAYWRIGHT_MODULE,
// PLAYWRIGHT_CHANNEL, SNAPSHOT_VIEW_PATH and THREE_JS_PATH for a standalone
// checkout. All routes and clipboard writes are intercepted. No live service.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const view = process.env.SNAPSHOT_VIEW_PATH || path.resolve(__dirname, '../snapshot_view.html');
const three = process.env.THREE_JS_PATH || path.join(path.dirname(view), 'map-assets/vendor/three.min.js');
const html = fs.readFileSync(view);
assert.doesNotMatch(html.toString('utf8'), /announce(?:ment|-)|检查更新|更新提醒|作者|赞助|推广|项目主页/i);
// The SVG namespace is an identifier, not a navigation or resource URL.
assert.doesNotMatch(html.toString('utf8'), /https?:\/\/(?!www\.w3\.org\/2000\/svg\b)|\b(?:href|src)\s*=\s*["']\/\//i);
const threeScript = fs.readFileSync(three);
const origin = 'http://localhost';
const summary = '本次抓取失败\n测试模拟的本地服务提示\n请确认已进入岛屿世界。';
const privateError = 'DO_NOT_EXPOSE_TEST_EXCEPTION';
const snapshot = n => ({ entities: [], player: { stamina: n, max_stamina: 10 }, frame: n });

// Hold a request until assertions on the pending state have finished.
function barrier() {
  let release, enter;
  const started = new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(Error('missing pending request')), 6000);
    enter = () => { clearTimeout(timeout); resolve(); };
  });
  const wait = new Promise(resolve => { release = resolve; });
  return { started, enter, wait, release };
}

async function test(browser) {
  const page = await browser.newPage({ viewport: { width: 1400, height: 750 }, serviceWorkers: 'block' });
  const errors = [], posts = [], unexpected = [], staleWrites = [];
  let auto = { ok: true, server_pid: 42, on: true, interval: 30, phase: 'wait', remaining: 21, duration: 30,
    last_error_id: 0, last_error_summary: '', last_capture: null };
  let manual = 'error', requests = 0, liveReads = 0;
  let holdStatus, holdChange, holdCapture, failChange = false, failLiveRead = false;
  let shutdownReply, shutdownCount = 0, expectStop = false, identify = true;
  page.setDefaultTimeout(6000);
  page.on('pageerror', error => errors.push(error.stack));
  page.on('dialog', async dialog => {
    if (expectStop && dialog.type() === 'confirm' && dialog.message().startsWith('停止本地资源地图服务')) {
      expectStop = false;
      return dialog.accept();
    }
    errors.push('Unexpected dialog');
    await dialog.dismiss();
  });
  await page.addInitScript(() => {
    const realInterval = window.setInterval;
    window.ticks = {};
    window.setInterval = (fn, ms, ...args) => {
      if (['syncAutoStatus', 'initStars', 'syncThemeFromServer', 'paintAuto'].includes(fn.name)) {
        ticks[fn.name] = { fn, ms };
        return 900001;
      }
      return realInterval(fn, ms, ...args);
    };
    window.clockMs = 10000;
    Object.defineProperty(performance, 'now', { value: () => window.clockMs });
    Object.defineProperty(navigator, 'clipboard', { value: {
      async writeText(text) {
        if (window.denyCopy) throw new Error('test denied');
        window.copied = text;
      }
    } });
  });
  await page.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url());
    const respond = json => route.fulfill({ json });
    if (url.origin !== origin) {
      unexpected.push(url.origin);
      return route.abort();
    }
    if (/update|upgrade|release/i.test(url.pathname)) unexpected.push(url.pathname);
    if (req.method() === 'POST') {
      if (req.headers()['x-petitplanet-action'] !== '1') unexpected.push('missing action header');
      const pid = req.headers()['x-petitplanet-server-pid'];
      if (pid !== String(auto.server_pid)) {
        staleWrites.push([url.pathname, pid]);
        return route.fulfill({ status: 409, json: { ok: false, error: 'service_changed' } });
      }
      if (url.pathname === '/api/shutdown') {
        if (req.headers()['x-petitplanet-stop'] !== '1') unexpected.push('missing stop header');
        ++shutdownCount;
        return shutdownReply ? route.fulfill(shutdownReply) : route.abort();
      }
      if (url.pathname === '/api/auto') {
        const body = req.postDataJSON();
        posts.push(body);
        if (holdChange) { holdChange.enter(); await holdChange.wait; }
        if (failChange) return route.abort();
        auto = { ...auto, ...body, phase: 'wait', remaining: body.interval, duration: body.interval };
        return respond(auto);
      }
      if (url.pathname === '/api/snapshot/capture') {
        ++requests;
        if (holdCapture) { holdCapture.enter(); await holdCapture.wait; }
        if (manual === 'offline') return route.abort();
        if (manual === 'busy') return respond({ ok: false, error: 'capture_in_progress' });
        if (manual === 'empty') return respond({ ok: false, error: privateError });
        if (manual === 'success') {
          auto = { ...auto, last_capture: 10, last_error_summary: '' };
          return respond({ ok: true, state: snapshot(8), last_capture: auto.last_capture });
        }
        auto = { ...auto, last_error_summary: summary, last_error_id: auto.last_error_id + 1,
          last_error_trigger: 'manual', last_error: privateError };
        return route.fulfill({ status: 500, json: { ok: false, error: privateError,
          error_summary: summary, error_id: auto.last_error_id, error_category: 'other' } });
      }
      unexpected.push('POST ' + url.pathname);
      return route.abort();
    }
    switch (url.pathname) {
      case '/': return route.fulfill({ contentType: 'text/html', body: html });
      case '/map-assets/vendor/three.min.js':
        return route.fulfill({ contentType: 'application/javascript', body: threeScript });
      case '/api/auto/status': {
        const sent = { ...auto, server_pid: identify ? auto.server_pid : undefined };
        if (holdStatus) { holdStatus.enter(); await holdStatus.wait; }
        return respond(sent);
      }
      case '/api/snapshot/status':
        return respond({ ok: true, server_pid: identify ? auto.server_pid : undefined, monitoring: false });
      case '/api/live':
        ++liveReads;
        return failLiveRead ? route.abort() : respond(snapshot(4));
      case '/api/theme': return respond({ theme: 'light' });
      case '/api/stars': return respond({ 100: 1, 200: 0 });
      default:
        if (url.pathname.includes('/capture')) unexpected.push(url.pathname);
        return route.fulfill({ status: 404, body: '' });
    }
  });

  const by = id => page.locator('#' + id);
  const btn = by('autoCaptureBtn'), sel = by('captureInterval'), toggle = by('mapBarToggle');
  const once = by('monitorBtn'), feedback = by('captureFeedback');
  const poll = () => page.evaluate(() => ticks.syncAutoStatus.fn());
  const ready = (expected = '30') => page.waitForFunction(interval => typeof state !== 'undefined' && state.data && state.starMap['100'] === 1 &&
    document.getElementById('captureInterval').value === interval, expected);
  const settled = () => page.waitForFunction(() => !document.getElementById('captureInterval').disabled &&
    !document.getElementById('monitorBtn').disabled);
  const capture = async mode => { manual = mode; await once.click(); await settled(); };
  const stop = async () => {
    expectStop = true;
    await by('stopServerBtn').click();
    assert.equal(expectStop, false);
  };

  await page.goto(origin);
  await ready();
  const version = 'v1.1.1.2 · yueying维护版';
  assert.equal(await page.title(), '星布谷地 · 资源地图 ' + version);
  assert.equal(await by('appTitleVersion').innerText(), version);
  assert.equal(await page.locator('dialog,[role="dialog"],[aria-modal="true"],main[inert],a[href]').count(), 0);
  assert(await by('map').isVisible());
  assert(await page.evaluate(() => !!document.elementFromPoint(innerWidth/2, innerHeight/2)?.closest('#stage')));
  assert(await feedback.isHidden() && await by('serviceNotice').isHidden());
  await page.keyboard.press('ArrowUp');
  assert.equal(await page.evaluate(() => viewLock?.dir), 'N');
  await by('viewUnlock').click();
  assert(await by('viewUnlock').isHidden());
  assert.deepEqual(posts, []);
  assert.equal(requests, 0);
  assert.equal(await sel.locator('option[selected]').getAttribute('value'), '10');
  assert.deepEqual(await sel.locator('option').evaluateAll(os => os.map(o => +o.value)),
    [5, 10, 15, 20, 25, 30, 45, 60, 90, 120]);

  await by('mouseModeToggle').click();
  assert.match(await by('mapBarHint').innerText(), /左键拖动平移/);
  await toggle.click();
  assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
  assert.equal(await by('mouseModeToggle').isVisible(), false);
  assert.equal(await by('mapBarTools').isVisible(), false);
  await page.keyboard.press('Tab');
  assert.equal(await page.evaluate(() => !!document.activeElement.closest('#mapBarTools,#mapBarMouse')), false);
  await page.reload();
  await ready();
  assert.equal(await by('mapBarTools').isVisible(), false);
  await toggle.click();
  assert.equal(await by('mouseModeToggle').getAttribute('aria-checked'), 'true');
  await by('mouseModeToggle').click();
  assert.match(await by('mapBarHint').innerText(), /左键拖动旋转/);
  const starsOnly = by('bioUncollected').getByText('星级未解锁', { exact: false });
  await starsOnly.click();
  assert.equal(await page.evaluate(() => state.bioStarUncollectedOnly), true);
  await by('bioReset').click();
  assert.equal(await page.evaluate(() => state.bioStarUncollectedOnly), false);
  console.log('PASS direct map access, keyboard, no startup writes or external links, folding, mouse mode, star filter');

  await page.evaluate(() => {
    if (ticks.syncAutoStatus.ms !== 1000 || ticks.initStars.ms !== 2000) throw Error('poll cadence changed');
    window.clockMs += 2000;
    ticks.paintAuto.fn();
  });
  assert.match(await btn.innerText(), /下次 19 秒/);
  assert(Math.abs(Number(await btn.evaluate(el => el.style.getPropertyValue('--done'))) - 11 / 30) < .001);
  await page.evaluate(() => { window.clockMs += 3000; ticks.paintAuto.fn(); });
  assert.match(await btn.innerText(), /等待同步/);
  for (const [data, label] of [
    [{ phase: 'startup' }, /等待游戏启动/],
    [{ capturing: true, elapsed: 1.5 }, /抓取中 1\.5 秒/],
    [{ capturing: false, phase: 'retry', remaining: 42, duration: 60 }, /重试 42 秒/],
    [{ phase: 'ready', remaining: 0 }, /准备中/]
  ]) {
    auto = { ...auto, ...data };
    await poll();
    assert.match(await btn.innerText(), label);
  }
  holdStatus = barrier();
  await page.evaluate(() => { window.oldPoll = ticks.syncAutoStatus.fn(); });
  await holdStatus.started;
  holdChange = barrier();
  await sel.selectOption('45');
  await holdChange.started;
  assert(await btn.isDisabled() && await sel.isDisabled());
  holdChange.release();
  await settled();
  holdChange = undefined;
  holdStatus.release();
  await page.evaluate(() => window.oldPoll);
  holdStatus = undefined;
  assert.equal(await sel.inputValue(), '45');
  for (const n of [5, 10, 15, 20, 25, 30, 60, 90, 120]) {
    await sel.selectOption(String(n));
    await settled();
    assert.equal(auto.interval, n);
    assert.equal(await btn.innerText(), '停止持续抓取 · 下次 ' + n + ' 秒');
  }
  await btn.click();
  await settled();
  assert.equal(await btn.innerText(), '持续抓取');
  await btn.click();
  await settled();
  assert.deepEqual(posts, [
    ...[45, 5, 10, 15, 20, 25, 30, 60, 90, 120].map(interval => ({ interval })),
    { interval: 120, on: false }, { interval: 120, on: true }
  ]);
  // The server paused after a resource failure. This tab still shows "on".
  auto = { ...auto, on: false, last_error_summary: summary, last_error_id: 1, last_error_trigger: 'auto' };
  await sel.selectOption('60');
  await settled();
  assert.deepEqual(posts.at(-1), { interval: 60 });
  assert.equal(auto.on, false);
  assert.equal(await btn.innerText(), '持续抓取');
  await poll();
  assert.match(await feedback.innerText(), /持续抓取失败/);
  // Simulate another tab starting, then stopping, between our status polls.
  for (const [on, interval] of [[true, 90], [false, 120]]) {
    auto = { ...auto, on, last_error_summary: '', last_error_id: 0 };
    await sel.selectOption(String(interval));
    await settled();
    assert.deepEqual(posts.at(-1), { interval });
    assert.equal(auto.on, on);
    assert.equal(await btn.evaluate(el => el.classList.contains('on')), on);
    await poll();
  }
  await btn.click();
  await settled();
  assert.deepEqual(posts.at(-1), { on: true, interval: 120 });
  failChange = true;
  await sel.selectOption('60');
  await settled();
  failChange = false;
  assert.equal(await sel.inputValue(), '120');
  assert.match(await feedback.innerText(), /设置未保存/);
  await by('feedbackClose').click();
  console.log('PASS timer, interval-only updates, resource pause, other tabs, stale response, rollback');

  holdCapture = barrier();
  await once.click();
  await holdCapture.started;
  assert(await once.isDisabled());
  await once.evaluate(el => el.click());
  holdCapture.release();
  await settled();
  holdCapture = undefined;
  assert.equal(requests, 1);
  assert.match(await feedback.innerText(), /单次抓取失败/);
  assert.equal(await by('captureSummary').textContent(), summary);
  await by('feedbackCopy').click();
  assert.equal(await page.evaluate(() => window.copied), summary);
  assert.equal(await by('feedbackCopyStatus').innerText(), '已复制');
  await poll();
  assert.equal(await by('feedbackCopyStatus').innerText(), '已复制');
  await page.evaluate(() => { window.denyCopy = true; });
  await by('feedbackCopy').click();
  assert.match(await by('feedbackCopyStatus').innerText(), /手动复制/);
  await by('feedbackClose').click();
  await poll();
  assert(await feedback.isHidden());
  await page.reload();
  await ready('120');
  assert(await feedback.isHidden(), 'dismissal persists on reload in the same service session');
  for (const [trigger, label] of [['auto', /持续抓取失败/], ['codex', /图鉴抓取失败/], ['hotkey', /快捷键抓取失败/]]) {
    auto = { ...auto, last_error_id: auto.last_error_id + 1, last_error_trigger: trigger };
    await poll();
    assert.match(await feedback.innerText(), label);
    assert.equal(await by('captureSummary').textContent(), summary);
    if (trigger === 'auto') {
      await by('feedbackClose').click();
      await poll();
      assert(await feedback.isHidden());
    }
  }

  for (const width of [1400, 1024, 790, 650, 375]) {
    await page.setViewportSize({ width, height: 750 });
    await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
    const issues = await page.evaluate(() => {
      const failures = [];
      for (const selector of ['#feedbackClose', '#feedbackCopy', '#monitorBtn', '#mapBarToggle',
        '#mouseModeToggle', '#resetView', '#autoCaptureBtn', '#captureInterval']) {
        const el = document.querySelector(selector), r = el.getBoundingClientRect();
        if (!r.width || r.left < 0 || r.right > innerWidth || r.top < 0 || r.bottom > innerHeight ||
          !el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2))) failures.push(selector);
      }
      return failures;
    });
    assert.deepEqual(issues, [], 'hidden or covered at ' + width + 'px: ' + issues);
    if (process.env.WEB_PREVIEW && [1400, 375].includes(width)) {
      await page.screenshot({ path: path.join(process.env.WEB_PREVIEW, 'map-' + width + '.png') });
    }
  }
  await page.setViewportSize({ width: 1400, height: 750 });
  await page.evaluate(() => applyTheme('dark', false, false));
  auto = { ...auto, last_error_id: auto.last_error_id + 1, last_error_summary: summary.repeat(6) };
  await poll();
  assert.equal(await by('captureSummary').textContent(), summary.repeat(6));
  assert(await by('captureSummary').evaluate(el => el.scrollHeight > el.clientHeight));
  await by('feedbackCopy').click();
  assert.equal(await page.evaluate(() => window.copied), summary.repeat(6));
  if (process.env.WEB_PREVIEW) {
    await page.screenshot({ path: path.join(process.env.WEB_PREVIEW, 'map-dark.png') });
  }
  await page.evaluate(() => applyTheme('light', false, false));
  failLiveRead = true;
  const previousReads = liveReads, previousCaptures = requests;
  auto = { ...auto, last_capture: 8, last_error_summary: '', last_error_id: null };
  await poll();
  assert.match(await feedback.innerText(), /地图未更新/);
  assert.equal(liveReads, previousReads + 1);
  failLiveRead = false;
  // No new capture arrives. The next poll must re-read the same saved version.
  await poll();
  assert(await feedback.isHidden());
  assert.equal(await page.evaluate(() => window.__lastSeenCapture), 8);
  await poll();
  assert.equal(liveReads, previousReads + 2);
  assert.equal(requests, previousCaptures);
  for (const [mode, message] of [['empty', /没有返回结果/], ['offline', /无法连接/], ['busy', /正在进行/]]) {
    await capture(mode);
    assert.match(await feedback.innerText(), message);
    assert(!(await feedback.innerText()).includes(privateError));
    await by('feedbackCopy').click();
    assert.equal(await page.evaluate(() => window.copied), await by('captureSummary').textContent());
    await poll();
    assert(await feedback.isVisible());
  }
  const reads = liveReads;
  auto = { ...auto, last_error_id: 99, last_error_summary: summary, last_error_trigger: 'auto' };
  holdStatus = barrier();
  await page.evaluate(() => { window.oldPoll = ticks.syncAutoStatus.fn(); });
  await holdStatus.started;
  await capture('success');
  holdStatus.release();
  await page.evaluate(() => window.oldPoll);
  holdStatus = undefined;
  assert(await feedback.isHidden(), 'a stale poll must not restore an old failure');
  await poll();
  assert(await feedback.isHidden());
  assert.equal(await by('playerStamina').innerText(), '8/10');
  assert.equal(liveReads, reads);
  assert.equal(requests, 5);
  console.log('PASS manual, automatic, codex and hotkey failures, copy, dismissal, responsive layout, recovery');

  // Keep these calls in one browser task so unrelated image loads and resize
  // timers do not contribute to the counters.
  const stats = await page.evaluate(async () => {
    const original = { renderMap, renderBioControls, renderNotices, fetch: window.fetch };
    let counts = [0, 0, 0], stars;
    const result = {};
    const record = key => { result[key] = counts; counts = [0, 0, 0]; };
    try {
      renderMap = (...args) => { ++counts[0]; return original.renderMap(...args); };
      renderBioControls = (...args) => { ++counts[1]; return original.renderBioControls(...args); };
      renderNotices = (...args) => { ++counts[2]; return original.renderNotices(...args); };
      window.fetch = (url, ...args) => url.startsWith('/api/stars?')
        ? Promise.resolve({ ok: true, json: async () => stars }) : original.fetch(url, ...args);
      stars = { 100: 1, 200: 0 };
      for (let i = 0; i < 15; ++i) await ticks.initStars.fn();
      record('unchanged');
      for (const [key, map] of Object.entries({
        changed: { 100: 2, 200: 0 }, replaced: { 100: 2, 300: 0 }, cleared: {}, stillEmpty: {}
      })) {
        stars = map;
        await ticks.initStars.fn();
        record(key);
      }
      const key = state.mapKey;
      applySnapshot({ entities: [], frame: 8, player: { stamina: 6, max_stamina: 10 } });
      result.sameKey = key === state.mapKey;
      record('freshSnapshot');
      const meta = { grid_region: [0, 0, 2, 2], grid_heights_b64: 'AAAAAA==', grid_types_b64: 'AAAAAA==',
        terrain_id: 'test', map_id: 'a' };
      applyTerrainMeta(meta);
      record('firstTerrain');
      applyTerrainMeta({ ...meta, map_id: 'b' });
      record('mapSwitch');
      applyTheme('dark', false, false);
      record('theme');
    } finally {
      renderMap = original.renderMap;
      renderBioControls = original.renderBioControls;
      renderNotices = original.renderNotices;
      window.fetch = original.fetch;
    }
    return result;
  });
  assert(stats.sameKey);
  for (const key of ['unchanged', 'stillEmpty']) assert.deepEqual(stats[key], [0, 0, 0], key);
  for (const key of ['changed', 'replaced', 'cleared', 'freshSnapshot', 'firstTerrain', 'mapSwitch', 'theme']) {
    assert.deepEqual(stats[key], [1, 1, 1], key);
  }
  console.log('PASS 15 unchanged star polls skipped, changes and snapshots refreshed, no external requests');

  // An old tab cannot adopt a new process, whether a POST or a status poll
  // discovers the change first. Reload is the only path back to the map.
  auto = { ...auto, last_capture: null, last_error_id: null, last_error_summary: '' };
  for (const endpoint of ['/api/snapshot/capture', '/api/auto', '/api/shutdown', 'poll']) {
    const oldPid = String(auto.server_pid);
    ++auto.server_pid;
    if (endpoint === 'poll') await poll();
    else if (endpoint === '/api/shutdown') await stop();
    else if (endpoint === '/api/auto') await btn.click();
    else await once.click();
    await by('reloadMap').waitFor({ state: 'visible' });
    assert.match(await by('serviceTitle').innerText(), /已更换/);
    assert.match(await by('serviceMessage').innerText(), /刷新页面/);
    assert.equal(await by('map').count(), 0);
    assert.equal(await page.evaluate(() => state.data), null);
    await poll();
    if (endpoint !== 'poll') assert.deepEqual(staleWrites.pop(), [endpoint, oldPid]);
    assert.deepEqual(staleWrites, []);
    assert.equal(shutdownCount, 0);
    assert.equal(await by('reloadMap').evaluate(el => getComputedStyle(el).cursor), 'pointer');
    await Promise.all([page.waitForEvent('domcontentloaded'), by('reloadMap').click()]);
    await ready('120');
    assert(await by('map').isVisible() && await by('serviceNotice').isHidden());
  }
  identify = false;
  await page.reload();
  await ready('120');
  await by('stopServerBtn').click();
  await once.click();
  await sel.selectOption('90');
  assert.equal(await sel.inputValue(), '120');
  assert.match(await feedback.innerText(), /尚未确认本地服务/);
  assert.equal(shutdownCount, 0);
  assert.deepEqual(staleWrites, []);
  identify = true;
  await poll();
  assert(await feedback.isHidden());

  for (shutdownReply of [
    null, { status: 500, json: { ok: true, stopping: true } },
    { status: 200, json: { ok: false, stopping: true, error: privateError } },
    { status: 200, json: { ok: true, stopping: false } }, { status: 200, body: 'invalid JSON' }
  ]) {
    await stop();
    await page.waitForFunction(() => !document.getElementById('stopServerBtn').disabled);
    assert.equal(await by('stopServerBtn').innerText(), '停止服务');
    assert.match(await feedback.innerText(), /未能确认停止服务/);
    assert(!(await feedback.innerText()).includes(privateError));
    assert(await by('serviceNotice').isHidden());
    assert(await by('map').isVisible());
    await by('feedbackClose').click();
  }
  shutdownReply = { status: 200, json: { ok: true, stopping: true } };
  await stop();
  await by('serviceNotice').waitFor({ state: 'visible' });
  assert.match(await by('serviceTitle').innerText(), /服务正在停止/);
  assert(await by('reloadMap').isHidden());
  assert.equal(shutdownCount, 6);
  assert.deepEqual(errors, []);
  assert.deepEqual(unexpected, []);
  console.log('PASS PID binding, stale tab cleanup, shutdown failures, confirmed shutdown');
}

(async () => {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || 'chrome', headless: true });
  try { await test(browser); } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });

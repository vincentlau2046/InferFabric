// P1b 请求工作台 + 共用窄屏壳浏览器门禁。真实拼装 HTML + 合成响应全拦截；
// 无网关/GPU/真实数据/凭证。4 视口 × 双主题，每组合独立 context。
// Run: [IFF_PLAYWRIGHT_MODULE=...] [IFF_CHROMIUM_BIN=...] [PYTHON=...] node tests/interactive/dashboard_workbench_p1b.cjs
'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { chromium } = require(process.env.IFF_PLAYWRIGHT_MODULE || 'playwright-core');
const root = path.join(__dirname, '../..');
const html = execFileSync(process.env.PYTHON || 'python3', ['-c', 'from inferfabric.dashboard import get_html; print(get_html())'], { cwd: root, encoding: 'utf8', maxBuffer: 8 * 1024 * 1024 });
const origin = 'http://dashboard-fixture.invalid';
// 合成样本：8 条日志（长模型名/长 agent/2xx+5xx 混合）+ 第二页（分页断言用）
const mklog = (id, i) => ({
  req_id: id, timestamp: 1700000000 + i * 60, status: i % 3 ? 200 : 500,
  model: 'family/common-long-model-name-instruct-' + (i + 1) + '-128k',
  agent: 'agent-long-name-' + i, tokens_in: 1200 + i, tokens_in_cached: 500,
  tokens_out: 300 + i, duration_ms: 800 + i * 17, route: 'local',
  pool: { name: 'web', route_kind: 'local', target_port: null, retry_count: 0, fallback_count: 0 },
  error: i % 3 ? '' : 'upstream 5xx',
});
const logsP1 = Array.from({ length: 8 }, (_, i) => mklog('iff-' + i, i));
const logsP2 = Array.from({ length: 4 }, (_, i) => mklog('pg2-' + i, i + 10));
function apiDefs() {
  return {
    '/api/snapshot': { ts: 1, status: { version: 'fixture', gpu_mode: 'idle', scenario_active: {} }, models: [], sleep_states: {}, services_info: {}, local_models: [] },
    '/api/anomalies': { events: [] },
    '/admin/cloud/providers': { providers: [], models: [] },
    '/admin/model-pools': { revision: 3, pools: {} },
    '/admin/model-pools/status': { revision: 3, pools: {} },
    '/admin/model-pools/runtime': { pools: {} },
    '/admin/model-pools/latency': { pools: {} },
    '/admin/model-pools/events': { pools: [] },
    '/admin/model-pools/catalog': { local: [], cloud: [] },
  };
}
(async () => {
  const extra = (process.env.IFF_CHROMIUM_ARGS || '').trim().split(/\s+/).filter(Boolean);
  const browser = await chromium.launch({ executablePath: process.env.IFF_CHROMIUM_BIN || undefined, headless: true, args: ['--disable-background-networking', ...extra] });
  try {
    for (const width of [1440, 1024, 768, 390]) for (const theme of ['light', 'dark']) {
      const ctx = await browser.newContext({ viewport: { width, height: 850 }, serviceWorkers: 'block' });
      try {
        const violations = [];
        await ctx.addInitScript((t) => { try { localStorage.setItem('iff_theme', t); } catch (e) {} }, theme);
        await ctx.route('**/*', async (r) => {
          const u = new URL(r.request().url());
          if (u.origin !== origin) { violations.push('unexpected origin'); return r.abort(); }
          if (r.request().method() !== 'GET') { violations.push('unexpected write'); return r.abort(); }
          if (u.pathname === '/') return r.fulfill({ contentType: 'text/html; charset=utf-8', body: html });
          if (u.pathname === '/api/request_log') {
            const off = Number(u.searchParams.get('offset') || 0);
            return r.fulfill({ json: { logs: off >= 50 ? logsP2 : logsP1, count: off >= 50 ? 4 : 8, total: 128412, failed_total: 37411, until: 1700000999 } });
          }
          const api = apiDefs();
          return r.fulfill({ json: api[u.pathname] || {} });
        });
        const p = await ctx.newPage();
        p.on('pageerror', (e) => violations.push(e.name));
        const tag = (w) => `${width}px ${theme} ${w || ''}`;
        // ── 请求工作台装载 ──
        await p.goto(origin + '/#/requests');
        await p.locator('tr[data-req-id]').first().waitFor({ state: 'visible' });
        // ── 1. 卡头几何：标题一行不竖排；工具栏是卡头的后继兄弟 ──
        const g = await p.evaluate(() => {
          const hdr = document.querySelector('#tab-requests .if-card-hdr');
          const title = hdr && hdr.querySelector('.if-card-title');
          const tb = document.getElementById('reqToolbar');
          const r = (el) => (el ? el.getBoundingClientRect() : { width: 0, height: 0 });
          return {
            titleW: Math.round(r(title).width), titleH: Math.round(r(title).height),
            hdrH: Math.round(r(hdr).height),
            toolbarIsSibling: !!(tb && hdr && tb.parentElement === hdr.parentElement && tb.previousElementSibling === hdr),
            countInHdr: !!(hdr && hdr.querySelector('#reqCountLine')),
          };
        });
        assert.ok(g.toolbarIsSibling, 'toolbar must be sibling after header: ' + tag());
        assert.ok(g.countInHdr, 'count line stays in header: ' + tag());
        assert.ok(g.titleW >= 48, 'title squeezed: ' + tag() + ' w=' + g.titleW);
        assert.ok(g.titleH <= 30, 'title stacked vertically: ' + tag() + ' h=' + g.titleH);
        assert.ok(g.hdrH <= 40, 'header must stay one line: ' + tag() + ' h=' + g.hdrH);
        // ── 2. 窄屏列优先级：≤720 藏 tokens/dur/cache/agent；详情行兜底全量值 ──
        const thState = await p.evaluate(() => {
          const out = {};
          for (const c of ['time', 'status', 'model', 'agent', 'tokens', 'dur', 'cache']) {
            const th = document.querySelector('.req-tbl th[data-col="' + c + '"]');
            out[c] = th ? getComputedStyle(th).display : 'missing';
          }
          return out;
        });
        if (width <= 720) {
          // 终审 I1 后窄屏在渲染层即只出优先级列（secondary 不存在于 DOM）
          for (const c of ['tokens', 'dur', 'cache', 'agent'])
            assert.equal(thState[c], 'missing', `narrow must not render ${c}: ` + tag());
          for (const c of ['time', 'status', 'model'])
            assert.notEqual(thState[c], 'none', `narrow must keep ${c}: ` + tag());
          assert.ok(!thState.time || thState.time !== 'missing', 'narrow keeps time: ' + tag());
        } else {
          for (const c of ['tokens', 'dur', 'cache', 'agent'])
            assert.notEqual(thState[c], 'none', `wide must keep ${c}: ` + tag());
        }
        await p.locator('tr[data-req-id="iff-0"]').click();   // 展开首行（详情行兜底）
        const detail = await p.locator('tr.req-detail td').first().textContent();
        assert.ok(detail.includes(logsP1[0].model), 'detail carries full model: ' + tag());
        assert.ok(detail.includes('Tokens') && detail.includes('1,200 / 300'), 'detail carries tokens: ' + tag());
        assert.ok(detail.includes('800ms'), 'detail carries duration: ' + tag());
        assert.ok(/\d+\.\d%/.test(detail), 'detail carries cache rate: ' + tag());
        // ── 2b. 终审 I2：详情展开态下真实滚动器不横滚（.cp-table-wrap，非外层）──
        if (width <= 720) {
          const dOver = await p.evaluate(() => {
            const w = document.querySelector('#reqTable .cp-table-wrap');
            return w ? w.scrollWidth - w.clientWidth : -1;
          });
          assert.ok(dOver >= 0 && dOver <= 1, 'expanded detail must not scroll horizontally: ' + tag() + ' delta=' + dOver);
        }
        await p.locator('tr[data-req-id="iff-0"]').click();   // 收起（后续断言不受详情行影响）
        // ── 3. 用户选列契约（终审 I1 后仅宽屏可见集随选列变化；窄屏恒显优先级列）──
        if (width > 720) {
          await p.locator('#reqColsBtn').click();
          await p.locator('#reqCol-model').click();
          assert.equal(await p.locator('.req-tbl th[data-col="model"]').count(), 0, 'user column choice applies: ' + tag());
          await p.locator('#reqCol-model').click();
          assert.equal(await p.locator('.req-tbl th[data-col="model"]').count(), 1, 'column restored: ' + tag());
        } else {
          // 窄屏：菜单勾选态可切换，但可见列恒为优先级集（不写回契约由单测钉住）
          await p.locator('#reqColsBtn').click();
          await p.locator('#reqCol-model').click();
          assert.equal(await p.locator('.req-tbl th[data-col="model"]').count(), 1, 'narrow keeps model column regardless: ' + tag());
          await p.locator('#reqCol-model').click();
        }
        await p.keyboard.press('Escape');   // 菜单无 Esc 语义则无影响
        // ── 4. 键盘展开 + Live/refresh 重建后焦点保持同 req_id（F 期契约浏览器钉）──
        const rowSel = 'tr[data-req-id="iff-1"]';
        await p.locator(rowSel).focus();
        await p.keyboard.press('Enter');
        assert.equal(await p.locator('tr.req-detail').count(), 1, 'Enter expands row: ' + tag());
        // 终审 I8：等响应完成再断言（refresh 不返回 Promise，固定等待会在
        // 慢响应时读到旧 DOM 假绿）
        const respP = p.waitForResponse((r) => r.url().includes('/api/request_log'), { timeout: 8000 });
        await p.evaluate(() => window.ifRequests.refresh());
        await respP;
        await p.waitForTimeout(120);
        const focused = await p.evaluate(() => {
          const ae = document.activeElement;
          return ae && ae.getAttribute ? ae.getAttribute('data-req-id') : null;
        });
        assert.equal(focused, 'iff-1', 'focus preserved across Live re-render: ' + tag());
        assert.equal(await p.locator('tr.req-detail').count(), 1, 'expansion survives re-render: ' + tag());
        // ── 5. 固定窗口翻页：下一页换页内容 ──
        await p.locator('#reqNext').click();
        await p.locator('tr[data-req-id="pg2-0"]').waitFor({ state: 'visible' });
        const pageInfo = await p.locator('#reqPageInfo').textContent();
        assert.ok(/2/.test(pageInfo), 'pager advanced: ' + tag() + ' ' + pageInfo);
        const titleH2 = await p.evaluate(() => Math.round(document.querySelector('#tab-requests .if-card-title').getBoundingClientRect().height));
        assert.ok(titleH2 <= 30, 'title keeps one line on deep page (big counts): ' + tag() + ' h=' + titleH2);
        // ── 5b. 终审 I7：Live 重建后表格滚动位置保持（仅可滚容器）──
        const sOver = await p.evaluate(() => {
          const w = document.querySelector('#reqTable .cp-table-wrap');
          return w ? w.scrollWidth - w.clientWidth : 0;
        });
        if (sOver > 1) {
          await p.evaluate(() => { const w = document.querySelector('#reqTable .cp-table-wrap'); w.scrollLeft = w.scrollWidth; });
          const before2 = await p.evaluate(() => document.querySelector('#reqTable .cp-table-wrap').scrollLeft);
          const respP2 = p.waitForResponse((r) => r.url().includes('/api/request_log'), { timeout: 8000 });
          await p.evaluate(() => window.ifRequests.refresh());
          await respP2;
          await p.waitForTimeout(120);
          const after2 = await p.evaluate(() => { const w = document.querySelector('#reqTable .cp-table-wrap'); return w ? w.scrollLeft : -1; });
          assert.ok(Math.abs(after2 - before2) <= 2, 'scroll position survives re-render: ' + tag() + ' ' + before2 + '->' + after2);
        }
        await p.locator('#reqPrev').click();
        await p.locator('tr[data-req-id="iff-0"]').waitFor({ state: 'visible' });
        // ── 6. 共享壳：六区页面级不横滚（topbar 修复回归钉）──
        for (const tab of ['status', 'requests', 'usage', 'routing', 'models', 'config']) {
          await p.evaluate((t) => window.ifRouter.navigate(t), tab);
          await p.waitForTimeout(200);
          const sw = await p.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
          assert.ok(sw <= 1, `page horizontal overflow on ${tab}: ` + tag() + ' delta=' + sw);
        }
        // ── 6b. 终审 I5/I6：顶栏控件可视可点（overflow:hidden 不得裁掉焦点目标）──
        const top = await p.evaluate(() => {
          const vw = window.innerWidth;
          const meta = document.getElementById('syncMeta');
          const r = (el) => el.getBoundingClientRect();
          const controls = [...document.querySelectorAll('.if-topbar-right .if-icon-btn, .if-topbar-right .if-apilink')];
          const clipped = controls.filter((el) => { const b = r(el); return b.left < 0 || b.right > vw + 1; }).length;
          return { metaVisible: !!(meta && r(meta).width > 0), clipped };
        });
        assert.equal(top.clipped, 0, 'topbar controls must stay inside viewport: ' + tag());
        if (width > 360) assert.ok(top.metaVisible, 'sync meta visible ≥361px (I5): ' + tag());
        // ── 7. ≤720 表格容器不再横滚（三列天然适配）──
        if (width <= 720) {
          await p.evaluate(() => window.ifRouter.navigate('requests'));
          await p.locator('tr[data-req-id]').first().waitFor({ state: 'visible' });
          const tw = await p.evaluate(() => {
            const t = document.getElementById('reqTable');
            return t.scrollWidth - t.clientWidth;
          });
          assert.ok(tw <= 1, 'req table must fit narrow viewport: ' + tag() + ' delta=' + tw);
        }
        // ── 8. 切换历史/异常子页共用 .if-empty 空态（不合并语义，仅钉样式族）──
        await p.evaluate(() => window.ifRouter.navigate('requests', 'switches'));
        await p.waitForTimeout(250);
        const switchesEmpty = await p.evaluate(() => {
          const host = document.getElementById('monHistTable');
          return !!(host && (host.querySelector('.if-empty') || host.querySelector('.skeleton') || host.querySelector('table')));
        });
        assert.ok(switchesEmpty, 'switches subpage renders known state container: ' + tag());
        assert.deepEqual(violations, []);
        console.log(`PASS ${tag('workbench geometry, narrow columns, detail fallback, col menu, keyboard focus, pager, shell overflow')}`);
      } finally { await ctx.close(); }
    }
    // ── 专项：195px = 390px @ 200% 缩放等效（终审 I6）──
    {
      const ctx = await browser.newContext({ viewport: { width: 195, height: 850 }, serviceWorkers: 'block' });
      try {
        const violations = [];
        await ctx.route('**/*', (r) => {
          const u = new URL(r.request().url());
          if (u.origin !== origin) { violations.push('unexpected origin'); return r.abort(); }
          if (r.request().method() !== 'GET') { violations.push('unexpected write'); return r.abort(); }
          if (u.pathname === '/') return r.fulfill({ contentType: 'text/html; charset=utf-8', body: html });
          if (u.pathname === '/api/request_log') return r.fulfill({ json: { logs: logsP1, count: 8, total: 128412, failed_total: 37411, until: 1700000999 } });
          const api = apiDefs();
          return r.fulfill({ json: api[u.pathname] || {} });
        });
        const p = await ctx.newPage();
        await p.goto(origin + '/#/requests');
        await p.locator('tr[data-req-id]').first().waitFor({ state: 'visible' });
        const zoomCheck = await p.evaluate(() => {
          const vw = window.innerWidth;
          const controls = [...document.querySelectorAll('.if-topbar-right .if-icon-btn, .if-topbar-right .if-apilink')];
          const clipped = controls.filter((el) => { const b = el.getBoundingClientRect(); return b.left < 0 || b.right > vw + 1; }).length;
          return { clipped, sw: document.documentElement.scrollWidth - vw };
        });
        assert.equal(zoomCheck.clipped, 0, 'topbar controls clipped at 195px (390@200%): ' + zoomCheck.clipped);
        assert.ok(zoomCheck.sw <= 1, 'page overflow at 195px (390@200%): ' + zoomCheck.sw);
        assert.deepEqual(violations, []);
        console.log('PASS 195px (390@200%) topbar controls reachable, no page overflow');
      } finally { await ctx.close(); }
    }
  } finally { await browser.close(); }
})().catch((e) => { console.error(e.message); process.exitCode = 1; });

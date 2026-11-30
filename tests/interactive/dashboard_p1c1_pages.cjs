// P1c-1 四页布局断裂修复浏览器门禁。真实拼装 HTML + 合成响应全拦截；
// 无网关/GPU/真实数据/凭证。4 视口 × 双主题 + 195px（390@200%）专项。
// Run: [IFF_PLAYWRIGHT_MODULE=...] [IFF_CHROMIUM_BIN=...] [PYTHON=...] node tests/interactive/dashboard_p1c1_pages.cjs
'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {chromium} = require(process.env.IFF_PLAYWRIGHT_MODULE || 'playwright-core');
const root = path.join(__dirname, '../..');
const html = execFileSync(process.env.PYTHON || 'python3', ['-c', 'from inferfabric.dashboard import get_html; print(get_html())'], {cwd:root, encoding:'utf8', maxBuffer:8*1024*1024});
const origin = 'http://dashboard-fixture.invalid';

// ── 合成夹具 ──
const models = [
 {name:'ninfer-a', mode:'exclusive', active:true,  type:'ninfer', quantization:'NVFP4'},
 {name:'vllm-b',   mode:'exclusive', active:false, type:'vllm',   quantization:'NVFP4'},
];
const cand = (id, kind, t, pri) => ({id, kind, priority:pri, target:t, features:[], evidence:{openai:'declared',anthropic:'declared'}});
const LONG_TARGET = 'lab-a/family/model-long-name-instruct-' + 'x'.repeat(20) + '-128k';
const pools = {fast: {enabled:true, strategy:'priority_failover', candidates:[
  cand('c1', 'local', 'ninfer-a', 1),
  cand('c2', 'cloud', LONG_TARGET, 2),
  cand('c3', 'local', 'family/local-alias', 3),
]}};
const clients = [
  {client:'claude-code', state:'managed',   target:'gateway', revision:3},
  {client:'codex',       state:'unmanaged', target:'direct',  revision:1},
];
const anomEvents = Array.from({length:6}, (_, i) => ({
  type:'request_failed', category:'upstream_error', severity: i % 2 ? 'warning' : 'critical',
  ts: 1700000000 + i * 30, model:'m1', status_code:502,
  message:'upstream connect error: ' + 'refused while connecting to long target '.repeat(3) + i,
}));
function apiDefs () {
  return {
    '/api/snapshot': { ts:1, status:{version:'fixture', gpu_mode:'idle', scenario_active:{}},
      models, sleep_states:{}, services_info:{}, local_models:[],
      device: { snapshot: { memory_used_mb: 4096, memory_total_mb: 8192, memory_kind: 'vram' },
                capabilities: { memory: true } } },
    '/api/anomalies': { events: anomEvents },
    '/api/engine_metrics': { sleep_state: 0 },
    '/admin/connect/status': { clients },
    '/admin/security/status': {},
    '/admin/model-pools': { revision: 3, pools },
    '/admin/model-pools/status': { revision: 3, pools: {} },
    '/admin/model-pools/runtime': { pools: {} },
    '/admin/model-pools/latency': { pools: {} },
    '/admin/model-pools/events': { pools: [] },
    '/admin/model-pools/catalog': { local: [], cloud: [] },
    '/admin/cloud/providers': { providers: [], models: [] },
    '/api/request_log': { logs: [], count: 0, total: 0, failed_total: 0, until: 1700000999 },
  };
}
(async()=>{
 const extra=(process.env.IFF_CHROMIUM_ARGS||'').trim().split(/\s+/).filter(Boolean);
 const browser=await chromium.launch({executablePath:process.env.IFF_CHROMIUM_BIN||undefined,headless:true,args:['--disable-background-networking',...extra]});
 try {
 for(const nominalWidth of [1440,1024,768,390]) for(const theme of ['light','dark']) for(const scale of [1,2]) {
  // 200% reflow equivalent: half the CSS viewport and twice the raster scale.
  const width=nominalWidth/scale;
  const ctx=await browser.newContext({viewport:{width,height:850/scale},deviceScaleFactor:scale,serviceWorkers:'block'});
  try {
   const violations=[];
   await ctx.addInitScript(t=>{try{localStorage.setItem('iff_theme',t);}catch{}},theme);
   await ctx.route('**/*',async r=>{
    const u=new URL(r.request().url());
    if(u.origin!==origin){violations.push('unexpected origin');return r.abort();}
    if(r.request().method()!=='GET'){violations.push('unexpected write');return r.abort();}
    if(u.pathname==='/')return r.fulfill({contentType:'text/html; charset=utf-8',body:html});
    const api=apiDefs();
    return r.fulfill({json:api[u.pathname]||{}});
   });
   const p=await ctx.newPage();p.on('pageerror',e=>violations.push(e.message));
   p.setDefaultTimeout(8000);
   const tag=w=>`${nominalWidth}px ${theme} ${scale*100}% (${width} CSS px) ${w||''}`;
   await p.goto(origin+'/#/status');
   await p.waitForFunction(()=>window.store?.get('version')==='fixture');
   // ── 1. 状态页：rail 按可见段收缩（仅 memory 声明 → 1 轨）+ 活跃卡空态 ──
   await p.locator('#ovAnomTop .ov-anom tbody tr').first().waitFor({state:'visible'});
   const rail = await p.evaluate(()=>{
     const rail=document.getElementById('telemetryRail');
     const visible=['trSegMem','trSegUtil','trSegPwr','trSegTemp','trSegClock']
       .filter(id=>{const e=document.getElementById(id);return e&&getComputedStyle(e).display!=='none';}).length;
     return {cols: getComputedStyle(rail).gridTemplateColumns, display: getComputedStyle(rail).display, visible};
   });
   assert.equal(rail.visible, 1, 'only memory segment visible: '+tag());
   assert.equal(rail.cols.split(' ').length, 1, 'rail tracks follow visible segs: '+tag()+' cols='+rail.cols);
   assert.notEqual(rail.display, 'none', 'rail visible with one seg: '+tag());
   const act = await p.evaluate(()=>{
     const card=document.getElementById('ovActiveCard');
     const col=card.parentElement;
     const neighbor=col.nextElementSibling;
     const sameRow=Math.abs(col.offsetTop-neighbor.offsetTop)<=1;
     const before=card.getBoundingClientRect().height;
     const probe=document.createElement('div');
     probe.style.height='400px';
     neighbor.appendChild(probe);
     try {
       return {cls:card.classList.contains('ov-active-empty'), before, sameRow,
               after:card.getBoundingClientRect().height, colH:col.getBoundingClientRect().height};
     } finally { probe.remove(); }
   });
   assert.ok(act.cls, 'active empty state class: '+tag());
   assert.ok(act.after <= act.before + 2, 'active card does not stretch when neighbor grows: '+tag()+' '+act.before+'->'+act.after);
   if (act.sameRow) assert.ok(act.after < act.colH - 8, 'card shorter than stretched col: '+tag()+' '+act.after+'/'+act.colH);
   // ── 2. 异常表 390 无横滚（消息列换行）──
   await p.evaluate(()=>window.ifRouter.navigate('requests','anomalies'));
   await p.locator('#anomTable .anom-row').first().waitFor({state:'visible'});
   if (width <= 720) {
     const aov = await p.locator('#anomCard .cp-table-wrap').evaluate(el=>el.scrollWidth-el.clientWidth);
     assert.ok(aov <= 1, 'anomaly table scroller must fit narrow: '+tag()+' delta='+aov);
   }
   const pageSw = await p.evaluate(()=>document.documentElement.scrollWidth-window.innerWidth);
   assert.ok(pageSw <= 1, 'no page scroll on anomalies: '+tag()+' '+pageSw);
   // ── 3. 接入页：行标签宽度（非 1/12 窄轨）+ 卡头窄屏纵排 + 按钮可点 ──
   await p.evaluate(()=>window.ifRouter.navigate('config','connect'));
   await p.locator('#connStatus .conn-row').first().waitFor({state:'visible'});
   const conn = await p.evaluate(()=>{
     const row=document.querySelector('#connStatus .conn-row');
     const label=row.querySelector('.conn-row-label');
     const title=document.querySelector('#connStatusCard .if-card-title');
     const sub=document.querySelector('#connStatusCard .if-card-sub');
     const btn=row.querySelector('[data-action^="conn-"]');
     const r=e=>e.getBoundingClientRect();
     return {rowW:row.clientWidth, labelW:r(label).width, titleW:r(title).width,
             headerW:title.parentElement.clientWidth,
             titleH: Math.round(r(title).height),
             subBelow: Math.round(r(sub).top) >= Math.round(r(title).bottom)-2 || getComputedStyle(sub).display==='none',
             btnW: Math.round(r(btn).width)};
   });
   assert.ok(conn.labelW >= Math.min(160,conn.rowW*.65), 'connect row label not squeezed to 1/12 track: '+tag()+' w='+conn.labelW);
   assert.ok(conn.titleW >= Math.min(100,conn.headerW*.85), 'connect header has room for title: '+tag()+' w='+conn.titleW);
   assert.ok(conn.titleH <= (width<250 ? 50 : 30), 'connect title does not stack character by character: '+tag()+' h='+conn.titleH);
   if (width <= 720) assert.ok(conn.subBelow, 'connect description stacks below title narrow: '+tag());
   assert.ok(conn.btnW > 0, 'connect action visible: '+tag());
   await p.locator('[data-action="conn-rollback"]').click();
   await p.locator('#connModal [data-action="conn-confirm"]').click({trial:true});
   await p.locator('#connModal [data-action="conn-cancel"]').click();
   // ── 4. 路由页：单池全宽 + 候选两段式 + 操作行底对齐 + 完整目标可达 ──
   await p.evaluate(()=>window.ifRouter.navigate('routing'));
   await p.locator('#mp-cand-fast-c2').waitFor({state:'visible',timeout:20000}).catch(async e=>{
     throw new Error(`${tag('routing fixture')} ${e.message}\n${await p.locator('#mpPools').textContent().catch(()=> '')}`);
   });
   const rout = await p.evaluate(()=>{
     const cards=document.getElementById('mpCards');
     const pool=cards.querySelector('.pg-panel:not([hidden]) .mp-pool');
     const cands=[...pool.querySelectorAll('.mp-cand-card')];
     const target=cands[1].querySelector('.mp-cand-target');
     const prov=target.querySelector('.mp-cand-prov');
     const name=target.querySelector('.mp-cand-name');
     const grid=cands[1].parentElement;
     const top=c=>c.getBoundingClientRect().top;
     const bottom=c=>c.querySelector('.mp-cand-ops').getBoundingClientRect().bottom;
     const peers=cands.slice(1).filter(c=>Math.abs(top(c)-top(cands[0]))<=1);
     return {cardsW: cards.clientWidth, poolW: pool.getBoundingClientRect().width,
             gridW: grid.clientWidth, peers: peers.length,
             modelText: target.textContent, targetW: target.clientWidth,
             targetOverflow: target.scrollWidth-target.clientWidth,
             localSplit: !!cands[2].querySelector('.mp-cand-prov'),
             provText: prov ? prov.textContent : '', nameText: name ? name.textContent : '',
             opsDelta: Math.max(0,...peers.map(c=>Math.abs(bottom(c)-bottom(cands[0]))))};
   });
   assert.ok(rout.poolW >= rout.cardsW - 2, 'single pool card full width: '+tag()+' '+rout.poolW+'/'+rout.cardsW);
   assert.equal(rout.provText,'lab-a/','provider segment: '+tag());
   assert.equal(rout.nameText,LONG_TARGET.slice('lab-a/'.length),'exact model segment: '+tag());
   assert.equal(rout.modelText,LONG_TARGET,'exact composite identity: '+tag());
   assert.equal(rout.localSplit,false,'local slash is not a provider separator: '+tag());
   assert.ok(rout.targetW>=48 && rout.targetOverflow<=1,'name has its own readable row: '+tag());
   if (rout.gridW >= 540) assert.ok(rout.peers>0,'alignment exercised on same row: '+tag());
   assert.ok(rout.opsDelta<=1,'side-by-side candidate ops bottom-aligned: '+tag()+' delta='+rout.opsDelta);
   for (const op of await p.locator('#mp-cand-fast-c2 .mp-cand-op:not([disabled])').all()) await op.click({trial:true});
   const full = p.locator('#mp-full-fast-c2');
   await full.focus();
   await p.keyboard.press('Enter');
   const fullValue = p.locator('#mp-cand-fast-c2 .mp-cand-full[open] code');
   await fullValue.waitFor({state:'visible'});
   assert.equal(await fullValue.textContent(), LONG_TARGET, 'full target reachable via keyboard: '+tag());
   await full.click();
   assert.equal(await fullValue.count(),0,'disclosure can close with pointer: '+tag());
   // ── 5. 模型页：面板头去重（云端头在）+ 部署细行 + KPI 紧凑空态 ──
   await p.evaluate(()=>window.ifRouter.navigate('models'));
   await p.locator('#modelsTabsWrap .pg-tab').first().waitFor({state:'visible'});
   // active_services = []：与状态页共用空闲快照；等到有文案的空态，不等引擎 GET。
   await p.locator('#monKpis .if-empty, #monKpis .mon-kpi-grid').waitFor({state:'visible',timeout:8000});
   const mdl = await p.evaluate(()=>{
     const engHdrs=document.querySelectorAll('#modelsEngPanels .inf-group-hdr').length;
     const cloudHdrs=document.querySelectorAll('#infCloudGroup .inf-group-hdr').length;
     const dep=document.getElementById('infDeployCard');
     const btn=dep && dep.querySelector('[data-action="goto-deploy"]');
     const kpis=document.getElementById('monKpis');
     return {engHdrs, cloudHdrs,
             depRow: !!(dep && dep.classList.contains('if-row')),
             depH: dep ? Math.round(dep.getBoundingClientRect().height) : -1,
             btnW: btn ? Math.round(btn.getBoundingClientRect().width) : 0,
             kpiCompact: !!(kpis && kpis.querySelector('.mon-kpi-empty')),
             kpiGrid: !!(kpis && kpis.querySelector('.mon-kpi-grid')),
             kpiH: kpis ? Math.round(kpis.getBoundingClientRect().height) : -1};
   });
   assert.equal(mdl.engHdrs, 0, 'engine panel headers deduped: '+tag());
   assert.equal(mdl.cloudHdrs, 1, 'cloud static header kept: '+tag());
   assert.ok(mdl.depRow && mdl.depH <= 60, 'deploy entry is a thin row: '+tag()+' h='+mdl.depH);
   assert.ok(mdl.btnW > 0, 'deploy action visible: '+tag());
   await p.locator('#infDeployCard [data-action="goto-deploy"]').click({trial:true});
   assert.ok(mdl.kpiCompact && !mdl.kpiGrid, 'KPI no-data compact state: '+tag());
   assert.ok(mdl.kpiH <= 80, 'KPI compact height: '+tag()+' h='+mdl.kpiH);
   // ── 6. 六区页面级不横滚（回归钉）──
   for (const tab of ['status','requests','usage','routing','models','config']) {
     await p.evaluate(t=>window.ifRouter.navigate(t), tab);
     await p.waitForTimeout(150);
     const sw = await p.evaluate(()=>document.documentElement.scrollWidth-window.innerWidth);
     assert.ok(sw <= 1, `page horizontal overflow on ${tab}: `+tag()+' delta='+sw);
   }
   assert.deepEqual(violations,[]);
   console.log(`PASS ${tag('connect rows/header, routing full-width/two-seg/ops-align/full-target, models dedupe/deploy/kpi, status rail/active-empty, anomaly wrap, shell overflow')}`);
  }finally{await ctx.close();}
 }
 // ── 专项：195px = 390@200% 缩放等效；全段隐藏时 rail 整带隐藏 ──
 {
  const ctx=await browser.newContext({viewport:{width:195,height:850},serviceWorkers:'block'});
  try {
   await ctx.route('**/*',async r=>{
    const u=new URL(r.request().url());
    if(u.origin!==origin)return r.abort();
    if(r.request().method()!=='GET')return r.abort();
    if(u.pathname==='/')return r.fulfill({contentType:'text/html; charset=utf-8',body:html});
    const api=apiDefs();
    if(u.pathname==='/api/snapshot') api['/api/snapshot'].device.capabilities={};
    return r.fulfill({json:api[u.pathname]||{}});
   });
   const p=await ctx.newPage();
   await p.goto(origin+'/#/status');
   await p.waitForFunction(()=>window.store?.get('version')==='fixture');
   await p.waitForTimeout(200);
   const z=await p.evaluate(()=>{
     const rail=document.getElementById('telemetryRail');
     return {railHidden: getComputedStyle(rail).display==='none',
             sw: document.documentElement.scrollWidth-window.innerWidth};
   });
   assert.ok(z.railHidden, 'rail hides when no segments capable (195px)');
   assert.ok(z.sw <= 1, 'no page overflow at 195px: '+z.sw);
   console.log('PASS 195px (390@200%) rail all-hidden honest, no page overflow');
  }finally{await ctx.close();}
 }
 } finally { await browser.close(); }
})().catch(e=>{console.error(e.message);process.exitCode=1;});
// P1c-2 UI acceptance with assembled HTML and intercepted synthetic responses only.
// 200% = reflow-equivalent CSS viewport at twice the raster scale.
'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {chromium} = require(process.env.IFF_PLAYWRIGHT_MODULE || 'playwright-core');
const html = execFileSync(process.env.PYTHON || 'python3', ['-c', 'from inferfabric.dashboard import get_html; print(get_html())'], {cwd:path.join(__dirname,'../..'), encoding:'utf8', maxBuffer:8*1024*1024});
const origin = 'http://dashboard-fixture.invalid';
const ids = Array.from({length:12}, (_, i) => `family/very-long-model-id-${i}/` + 'chunk'.repeat(10));
const specId = 'manual-family/' + 'long-'.repeat(12) + 'custom';
const provider = {name:'lab-a', enabled:true, key_env_set:true, openai_base:'https://upstream.invalid/v1', anthropic_base:'https://upstream.invalid', discovery_enabled:true, candidates:ids, enabled_models:[ids[0]], routable_count:2, routable_caps:{[ids[0]]:{supports_vision:true}}, model_specs:[{id:specId,manual:true}], aliases:{'call-me':ids[0]}};
const usageReport = {
  collected_at:1700000600, coverage:{rows_scanned:12},
  totals:{requests:12, tokens_in:6000, tokens_out:120, cache_share:.1, tokens_in_cached:600, cost_estimate:0,cost_coverage:'partial'},
  series:[{bucket_start:1700000000, local:{requests:7},cloud:{requests:4},unknown:{requests:1,tokens_in:12}}],
  models:[{model:ids[0], location:'cloud', provider:'lab-a', tokens_in:100,requests:4,cost_estimate:null},
          {model:'local-example',location:'local',tokens_in:200,requests:7,cost_estimate:0},
          {model:'unresolved-logical-target',location:'unknown',tokens_in:12,requests:1}],
};
const fixtures = {
  '/api/snapshot':{ts:1,status:{version:'fixture',active_services:[]}, models:[], device:{snapshot:{memory_kind:'vram',memory_used_mb:1024,memory_total_mb:8192},capabilities:{memory:true}}},
  '/admin/cloud/providers':{providers:[provider],models:[]}, '/api/monitor-report':usageReport,
  '/api/anomalies':{events:[]}, '/admin/model-pools':{revision:1,pools:{}},
  '/admin/packs/status':{packs:[
    {pack_id:'fixture-failed',status:'failed',stage:'failed',error:'Synthetic download failure',kind:'download',action:'重试下载'},
    {pack_id:'fixture-progress',status:'verifying',stage:'verifying'},
    {pack_id:'fixture-installed',status:'installed',stage:'installed',install_path:'/fixture/'+'very-long/path/'.repeat(12)},
    {pack_id:'fixture-degraded',status:'degraded',stage:'degraded'},
  ]},
  '/admin/packs/catalog':{packs:[]}, '/admin/connect/status':{clients:[]},
};

async function withinPage(page) {
  const size = await page.evaluate(()=>[document.documentElement.scrollWidth,window.innerWidth]);
  assert.ok(size[0]<=size[1]+1, `page overflows (${size[0]} > ${size[1]})`);
}

async function verifyCuration(page) {
  await page.goto(origin+'/#/config/cloud');
  const modelButton = page.locator('#provTbody [data-action="provider-models"]');
  await modelButton.click();
  const open = page.locator('.cpm[data-provider="lab-a"]');
  await open.waitFor({state:'visible'});
  const geo = await open.evaluate(el=>{
    const names = [...el.querySelectorAll('.cpm-item .cpm-id')];
    return {width:el.clientWidth,widthOverflow:el.scrollWidth-el.clientWidth,
            names:names.map(n=>({text:n.textContent,width:n.getBoundingClientRect().width,spill:n.scrollWidth-n.clientWidth})),
            protocols:el.querySelectorAll('.cpm-chips').length,
            embedded:!!el.closest('table'),
            order:!!(document.getElementById('cpProvCard').compareDocumentPosition(document.getElementById('cpPresetCard')) & Node.DOCUMENT_POSITION_FOLLOWING)};
  });
  assert.ok(geo.order && !geo.embedded, 'provider overview first; management has its own width');
  assert.deepEqual(geo.names.map(n=>n.text), [...ids,specId]);
  assert.ok(geo.names.every(n=>n.width>=32&&n.spill<=1),'every discovery and declared identity occupies readable space');
  assert.ok(geo.widthOverflow<=1,'management panel does not overflow');
  assert.equal(geo.protocols,1,'provider-wide protocol evidence shown once');
  await open.locator('.cpm-item .cpm-check').first().click({trial:true});
  await open.locator('[data-action="cpm-remove"]').click({trial:true});
  await open.locator('button[data-action="cpm-add"]').click({trial:true});
  await page.evaluate(()=>{
    window.fixtureToggles=[];
    window.doCpmToggle=(...args)=>window.fixtureToggles.push(args);
  });
  await open.locator('.cpm-identity .cpm-id').first().tap();
  assert.deepEqual(await page.evaluate(()=>window.fixtureToggles), [['lab-a',ids[0],false]], 'one touch on name only toggles its own model once');
  await open.getByRole('button',{name:'关闭',exact:true}).click();
  assert.equal(await modelButton.getAttribute('aria-expanded'),'false');
  assert.ok(await modelButton.evaluate(el=>el===document.activeElement), 'closing the panel returns focus to its button');
  await withinPage(page);
}

async function verifyUsage(page) {
  await page.goto(origin+'/#/usage');
  const models=page.locator('#useModelTable tbody tr');
  await models.first().waitFor({state:'visible'});
  assert.equal(await page.locator('#useKpis > div').count(),4);
  assert.equal(await models.count(),2,'unknown target excluded only from decomposition');
  const name=models.first().locator('.use-model-name');
  assert.equal(await name.textContent(),ids[0]);
  assert.ok(await name.evaluate(el=>el.clientWidth>=36 && el.scrollWidth<=el.clientWidth+1));
  assert.match(await models.first().textContent(),/云端 · lab-a.*未计价/);
  assert.match(await models.last().textContent(),/¥0/);
  assert.match(await page.locator('#useKpiCost').textContent(),/下界/);
  assert.match(await page.locator('#useTrendNote').textContent(),/另有 1 请求/);
  const details=page.locator('#useTrendValues summary');
  await details.focus();
  await page.keyboard.press('Enter');
  await page.locator('#useTrendValues[open] tbody').waitFor({state:'visible'});
  assert.deepEqual(await page.locator('#useTrendRows td').allTextContents(),['7','4','1']);
  await withinPage(page);
}

async function verifyStatusAndConnect(page) {
  await page.goto(origin+'/#/status');
  const maintenance=page.locator('#sysOpsCard');
  const reset=maintenance.getByRole('button',{name:'强制重置'});
  assert.equal(await reset.isVisible(),false);
  await maintenance.locator('summary').press('Enter');
  await reset.click({trial:true});
  await withinPage(page);
  await page.evaluate(()=>window.ifRouter.navigate('config','connect'));
  await page.locator('#connExamples').waitFor({state:'visible'});
  await page.evaluate(()=>Object.defineProperty(navigator,'clipboard',{
    configurable:true,value:{writeText:async t=>{window.fixtureClipboard=t;}}
  }));
  await page.locator('[data-copy="connOpenaiExample"]').tap();
  assert.equal(await page.evaluate(()=>window.fixtureClipboard),origin+'/v1');
  await page.locator('[data-copy="connAnthropicExample"]').tap();
  assert.equal(await page.evaluate(()=>window.fixtureClipboard),origin);
  await withinPage(page);
  await page.evaluate(()=>window.ifRouter.navigate('config','packs'));
  const states=page.locator('#pkStatus .pk-status-item');
  await states.first().waitFor({state:'visible'});
  assert.match(await states.nth(0).textContent(),/失败.*Synthetic download failure/);
  assert.match(await states.nth(1).textContent(),/安装中 · 校验中/);
  assert.match(await states.nth(2).textContent(),/已安装/);
  assert.match(await states.nth(3).textContent(),/降级运行/,'degraded 终态须中文标签');
  assert.match(await states.nth(3).locator('.badge').getAttribute('class'),/warn/,'degraded 属失败邻接，徽章须 warn');
  await states.nth(0).getByRole('button',{name:'重试'}).click({trial:true});
  await withinPage(page);
}

(async()=>{
  const extra=(process.env.IFF_CHROMIUM_ARGS||'').trim().split(/\s+/).filter(Boolean);
  const browser=await chromium.launch({executablePath:process.env.IFF_CHROMIUM_BIN||undefined,headless:true,args:['--disable-background-networking',...extra]});
  try {
    for (const outer of [390,768,1024,1440]) for (const theme of ['light','dark']) for (const scale of [1,2]) {
      const ctx=await browser.newContext({viewport:{width:outer/scale,height:850/scale},deviceScaleFactor:scale,serviceWorkers:'block',hasTouch:true});
      const violations=[];
      try {
        await ctx.addInitScript(t=>localStorage.setItem('iff_theme',t),theme);
        await ctx.route('**/*',r=>{
          const u=new URL(r.request().url());
          if (u.origin!==origin || r.request().method()!=='GET') {violations.push('unexpected network request');return r.abort();}
          return u.pathname==='/' ? r.fulfill({body:html,contentType:'text/html; charset=utf-8'}) : r.fulfill({json:fixtures[u.pathname]||{}});
        });
        const page=await ctx.newPage();
        page.setDefaultTimeout(7000);
        page.on('pageerror',e=>violations.push(e.message));
        await verifyCuration(page);
        await verifyUsage(page);
        await verifyStatusAndConnect(page);
        assert.deepEqual(violations,[]);
        console.log(`PASS ${outer}px ${theme} ${scale*100}% curation, usage, status, connect and packs`);
      } catch(e) {
        throw new Error(`${outer}px ${theme} ${scale*100}%: ${e.message}`);
      } finally { await ctx.close(); }
    }
  } finally { await browser.close(); }
})().catch(e=>{console.error(e.message);process.exitCode=1;});

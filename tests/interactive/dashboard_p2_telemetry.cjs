// P2 platform telemetry gate: assembled dashboard, synthetic HTTP responses only.
// 200% = reflow-equivalent CSS viewport at twice the raster scale.
'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {chromium} = require(process.env.IFF_PLAYWRIGHT_MODULE || 'playwright-core');
const html = execFileSync(process.env.PYTHON || 'python3', ['-c', 'from inferfabric.dashboard import get_html; print(get_html())'], {cwd:path.join(__dirname,'../..'),encoding:'utf8',maxBuffer:8*1024*1024});
const origin = 'http://telemetry-fixture.invalid';
const base = {platform:'darwin',accelerator:'apple_silicon',memory_kind:'unified',memory_used_mb:16384,memory_total_mb:32768,memory_budget_mb:24576,utilization_pct:null,power_w:null,temperature_c:null,clock_mhz:null,pressure_level:1,timestamp:1700000000,sources:{}};
const appleCaps = {memory:true,pressure:true,utilization:false,power:false,temperature:false,clock:false};
const nvidiaCaps = {memory:true,pressure:false,utilization:true,power:true,temperature:true,clock:true};
const fixtures = {
  apple:{ts:2,system:{cpu_percent:null,cpu_cores:4},device:{snapshot:base,capabilities:appleCaps}},
  nvidia:{ts:3,system:{cpu_percent:150,cpu_cores:4},device:{snapshot:{...base,platform:'linux',accelerator:'nvidia',memory_kind:'vram',memory_used_mb:0,utilization_pct:0,power_w:0,temperature_c:0,clock_mhz:2500},capabilities:nvidiaCaps}},
  missing:{ts:4,system:{cpu_percent:null,cpu_cores:4},device:{snapshot:{...base,pressure_level:null,power_w:null},capabilities:{...appleCaps,power:true}}},
  over:{ts:6,system:{cpu_percent:25,cpu_cores:4},device:{snapshot:{...base,memory_used_mb:8192,memory_total_mb:16384,memory_budget_mb:24576},capabilities:appleCaps}},
  none:{ts:5,system:{cpu_percent:null,cpu_cores:4},device:{snapshot:{...base,memory_used_mb:null,memory_total_mb:null,memory_budget_mb:null,pressure_level:null},capabilities:{memory:false,pressure:false}}},
};
for (const f of Object.values(fixtures)) Object.assign(f,{status:{active_services:[]},models:[]});
const windowState={snapshot:fixtures.apple,age:'2'};

async function verifyApple(page) {
  await page.goto(origin+'/#/status');
  await page.locator('#ovTeleBody .ov-stat').first().waitFor({state:'visible'});
  await page.waitForFunction(()=>document.getElementById('trVram')?.textContent==='16.0').catch(async e=>{
    const evidence=await page.evaluate(()=>({vram:document.getElementById('trVram')?.textContent,tele:document.getElementById('ovTeleBody')?.textContent,device:window.store?.get('device'),error:window.store?.get('api_error')}));
    throw new Error(e.message+' evidence='+JSON.stringify(evidence));
  });
  await page.waitForFunction(()=>{const f=document.getElementById('trVramFill');return f.getAnimations().every(a=>a.playState!=='running');});
  const state = await page.evaluate(()=>{
    const bar=document.querySelector('.tr-memory-bar'),fill=document.getElementById('trVramFill'),mark=document.getElementById('trMemBudget');
    return {text:document.getElementById('ovTeleBody').textContent,total:document.querySelector('#trSegMem .tr-unit').textContent,
      fill:fill.getBoundingClientRect().width/bar.getBoundingClientRect().width*100,
      fillStyle:fill.style.width,computedFill:getComputedStyle(fill).width,barWidth:getComputedStyle(bar).width,
      marker:parseFloat(mark.style.left),visible:['trSegMem','trSegUtil','trSegPwr','trSegTemp','trSegClock'].filter(id=>getComputedStyle(document.getElementById(id)).display!=='none')};
  });
  assert.match(state.text,/1 分钟负载（按核归一）[\s\S]*?不可用/);
  assert.match(state.text,/16\.0 \/ 32\.0[\s\S]*?推理预算[\s\S]*?24\.0[\s\S]*?内存压力[\s\S]*?正常/);
  assert.equal(state.total.trim(),'/ 32.0');
  assert.ok(Math.abs(state.fill-50)<1,`Apple used/physical fill is 50%, got ${state.fill} (${JSON.stringify(state)})`);
  assert.equal(state.marker,75);
  assert.deepEqual(state.visible,['trSegMem']);
}
async function update(page, fixture, age) {
  windowState.snapshot=fixture;windowState.age=age;
  await page.evaluate(async ()=>{await window.store.fetchSnapshot(true);});
}
async function verifyNvidia(page) {
  await update(page,fixtures.nvidia,'5');
  await page.waitForFunction(()=>document.getElementById('trPwr')?.textContent==='0');
  const state=await page.evaluate(()=>({text:document.getElementById('ovTeleBody').textContent,power:document.getElementById('trPwr').textContent,fill:document.getElementById('trVramFill').style.width,visible:['trSegMem','trSegUtil','trSegPwr','trSegTemp','trSegClock'].filter(id=>getComputedStyle(document.getElementById(id)).display!=='none')}));
  assert.equal(state.power,'0');
  assert.equal(state.fill,'0%');
  assert.deepEqual(state.visible,['trSegMem','trSegUtil','trSegPwr','trSegTemp','trSegClock']);
  assert.match(state.text,/1 分钟负载（按核归一）[\s\S]*?150%/);
  assert.equal(await page.locator('#ovTeleFresh').textContent(),'采样 5s 前');
}
async function verifyMissing(page) {
  await update(page,fixtures.missing,'42');
  const state=await page.evaluate(()=>({text:document.getElementById('ovTeleBody').textContent,clock:getComputedStyle(document.getElementById('trSegClock')).display,power:getComputedStyle(document.getElementById('trSegPwr')).display,age:document.getElementById('ovTeleFresh').textContent}));
  assert.equal(state.power,'none');assert.equal(state.clock,'none');
  assert.match(state.text,/内存压力[\s\S]*?暂不可用/);
  assert.match(state.text,/功耗[\s\S]*?暂不可用/,'supported-but-missing reading remains explained in detail');
  assert.match(state.age,/读数已过期 42s/);
}
async function verifyNone(page) {
  await update(page,fixtures.none,null);
  const state=await page.evaluate(()=>({rail:getComputedStyle(document.getElementById('telemetryRail')).display,text:document.getElementById('ovTeleBody').textContent,age:document.getElementById('ovTeleFresh').textContent}));
  assert.equal(state.rail,'none');assert.match(state.text,/未声明可采集的指标/);assert.match(state.age,/新鲜度未确认/);
}
async function verifyOverBudget(page) {
  await update(page,fixtures.over,'3');
  await page.waitForFunction(()=>document.getElementById('trVram')?.textContent==='8.0');
  const state=await page.evaluate(()=>{const m=document.getElementById('trMemBudget');return {left:m.style.left,cls:m.className,title:m.title,text:document.getElementById('ovTeleBody').textContent};});
  assert.equal(state.left,'100%');
  assert.ok(state.cls.includes('over'),`over-budget marker must be visually distinct: ${JSON.stringify(state)}`);
  assert.match(state.title,/超出物理总量/);
  assert.match(state.text,/8\.0 \/ 16\.0[\s\S]*?24\.0/,'detail row keeps honest values on one physical scale');
}
(async()=>{
  const extra=(process.env.IFF_CHROMIUM_ARGS||'').trim().split(/\s+/).filter(Boolean);
  const browser=await chromium.launch({executablePath:process.env.IFF_CHROMIUM_BIN||undefined,headless:true,args:['--disable-background-networking',...extra]});
  try {
    for(const outer of [390,768,1024,1440]) for(const theme of ['light','dark']) for(const scale of [1,2]) {
      const ctx=await browser.newContext({viewport:{width:outer/scale,height:850/scale},deviceScaleFactor:scale,serviceWorkers:'block'});
      const violations=[];
      windowState.snapshot=fixtures.apple;windowState.age='2';
      try {
        await ctx.addInitScript(t=>localStorage.setItem('iff_theme',t),theme);
        await ctx.route('**/*',async r=>{
          const u=new URL(r.request().url());
          if(u.origin!==origin||r.request().method()!=='GET'){violations.push('unexpected network or write');return r.abort();}
          if(u.pathname==='/')return r.fulfill({body:html,contentType:'text/html; charset=utf-8'});
          if(u.pathname==='/api/snapshot'){
            return r.fulfill({json:windowState.snapshot,headers:{'X-IFF-Device-Sample-Age':windowState.age}});
          }
          if(u.pathname==='/api/anomalies')return r.fulfill({json:{events:[]}});
          return r.fulfill({json:{}});
        });
        const page=await ctx.newPage();page.setDefaultTimeout(7000);page.on('pageerror',e=>violations.push(e.stack));
        await verifyApple(page);
        // Every case travels through the same production store/renderers; only fixture values change.
        await verifyNvidia(page);await verifyMissing(page);await verifyNone(page);await verifyOverBudget(page);
        assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1),'no horizontal page overflow');
        assert.deepEqual(violations,[]);
        console.log(`PASS ${outer}px ${theme} ${scale*100}% Apple/NVIDIA/missing/unsupported telemetry`);
      }catch(e){throw new Error(`${outer}px ${theme} ${scale*100}%: ${e.stack}`);}finally{await ctx.close();}
    }
  }finally{await browser.close();}
})().catch(e=>{console.error(e.message);process.exitCode=1;});

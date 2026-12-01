// P1a 页内 Tab 浏览器门禁。Uses the real assembled dashboard; no gateway, GPU,
// real client data or credentials. All browser HTTP requests are intercepted.
// Per-combo browser context (kickoff ruling 2: isolated localStorage).
// Run: [IFF_PLAYWRIGHT_MODULE=...] [IFF_CHROMIUM_BIN=...] [PYTHON=...] node tests/interactive/dashboard_tabs_p1a.cjs
'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {chromium} = require(process.env.IFF_PLAYWRIGHT_MODULE || 'playwright-core');
const root = path.join(__dirname, '../..');
const html = execFileSync(process.env.PYTHON || 'python3', ['-c', 'from inferfabric.dashboard import get_html; print(get_html())'], {cwd:root,encoding:'utf8',maxBuffer:8*1024*1024});
const origin = 'http://dashboard-fixture.invalid';
// 样本：3 引擎 × 多模式（ninfer 运行 / vllm 停止 / ollama 共享运行）+ 云端
//   + 能力包托管本地模型（内部名 pack-*，served_name = 有效路由名）
//   + #107 三类真实 type（tts_server/asr_server/ollama_daemon）
const models = [
 {name:'ninfer-a', mode:'exclusive', active:true,  type:'ninfer', quantization:'NVFP4'},
 {name:'vllm-b',   mode:'exclusive', active:false, type:'vllm',   quantization:'NVFP4'},
 {name:'ollama-c', mode:'shared',    active:true,  type:'ollama'},
 {name:'pack-llm-bge-m3-1-0-0', mode:'shared', active:false, type:'llama_cpp', served_name:'bge-m3'},
 {name:'tts-qwen3',     mode:'none', active:false, type:'tts_server'},
 {name:'asr-sensevoice',mode:'none', active:false, type:'asr_server'},
 {name:'ollama-daemon', mode:'none', active:false, type:'ollama_daemon'},
];
// 样本：3 池（fast/max 配置，lite 走 ROLE_ORDER 未配置位）
const cand=(id,t)=>({id,kind:'local',priority:1,target:t,features:[],evidence:{openai:'declared'}});
const poolsA={fast:{enabled:true,strategy:'priority_failover',candidates:[cand('l1','ninfer-a'),cand('l2','vllm-b')]},
              max:{enabled:true,strategy:'first_only',candidates:[cand('l1','ollama-c')]}};
const poolsB={alpha:{enabled:true,strategy:'first_only',candidates:[cand('l1','ninfer-a')]}};
// 样本：2 厂商（云端 chips）
const ids=Array.from({length:4},(_,i)=>'family/common-long-model-name-instruct-'+(i+1)+'-128k');
const cmodels=ids.map((id,i)=>({provider:i<2?'lab-a':'lab-b',model_id:id,openai_available:true,anthropic_available:true}));
const cproviders=['lab-a','lab-b'].map(name=>({name,enabled:true,key_env_set:true,enabled_models:cmodels.filter(m=>m.provider===name).map(m=>m.model_id)}));
let defsB=false;   // 首次加载后翻面：池删除场景（max 消失 → 选中回退）
function apiDefs(){return {'/api/snapshot':{ts:1,status:{version:'fixture',gpu_mode:'idle',scenario_active:{}},models,sleep_states:{},services_info:{},local_models:{}},
 '/admin/cloud/providers':{providers:cproviders,models:cmodels},
 '/admin/model-pools':{revision:defsB?5:3,pools:defsB?poolsB:poolsA},
 '/admin/model-pools/status':{revision:defsB?5:3,pools:{}},
 '/admin/model-pools/runtime':{pools:{}},
 '/admin/model-pools/latency':{pools:{}},
 '/admin/model-pools/events':{pools:[]},
 '/admin/model-pools/catalog':{local:[],cloud:[]}};}
// aria 链路审计：每 tablist 恰一个 aria-selected；aria-controls 可解析；
// panel aria-labelledby 回指 tab id。
function ariaAudit(){
 const bad=[];
 for(const list of document.querySelectorAll('[role="tablist"]')){
  const tabs=[...list.querySelectorAll('[role="tab"]')];
  if(!tabs.length) continue;
  if(tabs.filter(t=>t.getAttribute('aria-selected')==='true').length!==1) bad.push('sel:'+list.id);
  for(const t of tabs){
   const p=t.getAttribute('aria-controls')&&document.getElementById(t.getAttribute('aria-controls'));
   if(!p||p.getAttribute('aria-labelledby')!==t.id) bad.push('idref:'+t.id);
  }
 }
 return bad;
}
(async()=>{
 const extra=(process.env.IFF_CHROMIUM_ARGS||'').trim().split(/\s+/).filter(Boolean);
 const browser=await chromium.launch({executablePath:process.env.IFF_CHROMIUM_BIN||undefined,headless:true,args:['--disable-background-networking',...extra]});
 try {
 for(const width of [1440,1024,768,390]) for(const theme of ['light','dark']) {
  const ctx=await browser.newContext({viewport:{width,height:850},serviceWorkers:'block'});
  try {
   let reqs=0;let catReqs=0;const violations=[];
   await ctx.addInitScript(t=>{try{localStorage.setItem('iff_theme',t);}catch{}},theme);
   await ctx.route('**/*',async r=>{
    const u=new URL(r.request().url());
    if(u.origin!==origin){violations.push('unexpected origin');return r.abort();}
    if(r.request().method()!=='GET'){violations.push('unexpected write');return r.abort();}
    reqs++;
    if(u.pathname==='/admin/model-pools/catalog')catReqs++;   // 目录预热专表（轮询不取 catalog）
    // 每请求现算：池删除场景靠 defsB 翻面（闭包内预求值会冻结旧 defs）
    const api=apiDefs();
    return u.pathname==='/'?r.fulfill({contentType:'text/html; charset=utf-8',body:html}):r.fulfill({json:api[u.pathname]||{}});
   });
   const p=await ctx.newPage();p.on('pageerror',e=>violations.push(e.name));
   const tag=w=>`${width}px ${theme} ${w||''}`;
   // ── 模型页：默认选中运行中引擎（ninfer 固定序首个含运行模型）──
   await p.goto(origin+'/#/status');await p.waitForFunction(()=>window.store?.get('version')==='fixture');
   await p.evaluate(()=>window.ifRouter.navigate('models'));
   await p.locator('#modelstab-tab-ninfer').waitFor({state:'visible'});
   assert.equal(await p.getAttribute('#modelstab-tab-ninfer','aria-selected'),'true','default engine tab: '+tag());
   assert.equal(await p.locator('#modelstab-panel-ninfer').isVisible(),true,'running engine panel visible: '+tag());
   assert.equal(await p.locator('#modelstab-panel-vllm').isVisible(),false,'stopped engine panel hidden: '+tag());
   // pack 托管模型主名 = 有效路由名（7.12.34 生产反馈：不显示 pack- 前缀）
   const packPanel=await p.locator('#modelstab-panel-llama_cpp').textContent();
   assert.ok(packPanel.includes('bge-m3'),'pack-managed card shows effective name: '+tag());
   assert.ok(!/pack-llm/.test(packPanel),'visible text must not show pack- internal name: '+tag());
   // #107：tts_server/asr_server/ollama_daemon 归一 —— Tab 显示 TTS/ASR，
   // ollama_daemon 并入 ollama 组，页面任何位置不出现 Capitalize 原始名
   const tabsText=await p.locator('#modelsTabsWrap').textContent();
   assert.ok(tabsText.includes('TTS')&&tabsText.includes('ASR'),'TTS/ASR labels present: '+tag());
   for(const raw of ['Tts_server','Asr_server','Ollama_daemon'])
     assert.ok(!tabsText.includes(raw),`raw type name ${raw} must not appear: `+tag());
   assert.equal(await p.locator('#modelstab-tab-ollama_daemon').count(),0,'ollama_daemon must not be its own tab: '+tag());
   const ollamaPanel=await p.locator('#modelstab-panel-ollama').textContent();
   assert.ok(ollamaPanel.includes('ollama-c')&&ollamaPanel.includes('ollama-daemon'),'both ollama forms land in one panel: '+tag());
   // ── 键盘：ArrowRight 切 Tab 且 focus 跟随；Home 回首 ──
   await p.locator('#modelstab-tab-ninfer').focus();
   await p.keyboard.press('ArrowRight');
   assert.equal(await p.getAttribute('#modelstab-tab-vllm','aria-selected'),'true','ArrowRight switches: '+tag());
   assert.equal(await p.evaluate(()=>document.activeElement.id),'modelstab-tab-vllm','focus follows roving tab: '+tag());
   // 7.12.34 生产实证：aria 翻转但 .on 高亮停在初始 tab —— 视觉高亮必须跟随
   const vis=await p.evaluate(()=>{const tabs=[...document.querySelectorAll('#modelsTabsWrap .pg-tab')];
     return {on:tabs.filter(t=>t.classList.contains('on')).map(t=>t.getAttribute('data-tab-id')),
             sel:tabs.filter(t=>t.getAttribute('aria-selected')==='true').map(t=>t.getAttribute('data-tab-id'))};});
   assert.deepEqual(vis.on,vis.sel,'visual highlight == aria selection: '+tag());
   assert.equal(vis.on.length,1,'exactly one highlighted tab: '+tag());
   await p.keyboard.press('Home');
   assert.equal(await p.getAttribute('#modelstab-tab-ninfer','aria-selected'),'true','Home returns to first: '+tag());
   await p.keyboard.press('ArrowRight');   // → vllm（落盘 iff_models_tab）
   // ── 持久化跨刷新（裁决 2 第二步：先默认后读回）──
   await p.goto(origin+'/#/models');
   await p.locator('#modelstab-tab-vllm').waitFor({state:'visible'});
   assert.equal(await p.getAttribute('#modelstab-tab-vllm','aria-selected'),'true','selection persists across reload: '+tag());
   // ── 切 Tab 零取数（等过一次快照轮询再计量，窗口内无轮询边界）──
   await p.waitForResponse(r=>r.url().includes('/api/snapshot'),{timeout:8000});
   const before=reqs;
   await p.locator('#modelstab-tab-cloud').click();
   await p.locator('#modelstab-tab-ninfer').click();
   await p.waitForTimeout(120);
   assert.equal(reqs,before,'tab switch must fetch nothing: '+tag());
   // ── 轮询重建后选中态/焦点保持 ──
   await p.locator('#modelstab-tab-ninfer').focus();
   await p.evaluate(()=>window.tabRenderers['tab-inference']());
   await p.waitForTimeout(50);
   assert.equal(await p.getAttribute('#modelstab-tab-ninfer','aria-selected'),'true','selection survives rebuild: '+tag());
   assert.equal(await p.evaluate(()=>document.activeElement.id),'modelstab-tab-ninfer','focus survives rebuild: '+tag());
   // ── 云端厂商 chips：默认首厂商；点击切换零取数；跨刷新读回 ──
   await p.locator('#modelstab-tab-cloud').click();
   await p.locator('#cloudProvChips').waitFor({state:'visible'});
   assert.equal(await p.getAttribute('#cloudProvChips [data-tab-id="lab-a"]','aria-selected'),'true','first provider chip selected: '+tag());
   const cBefore=reqs;
   await p.locator('#cloudProvChips [data-tab-id="lab-b"]').click();
   await p.waitForTimeout(80);
   assert.equal(reqs,cBefore,'provider chip switch must fetch nothing: '+tag());
   assert.equal(await p.locator('[data-provider-grp="lab-a"]').isVisible(),false,'unselected provider card hidden: '+tag());
   assert.equal(await p.locator('[data-provider-grp="lab-b"]').isVisible(),true,'selected provider card visible: '+tag());
   // 厂商 chips 视觉高亮同步（7.12.34 生产实证：点 atlaswork 时高亮停在 opencodex）
   const chipVis=await p.evaluate(()=>{const tabs=[...document.querySelectorAll('#cloudProvChips [role="tab"]')];
     return {on:tabs.filter(t=>t.classList.contains('on')).map(t=>t.getAttribute('data-tab-id')),
             sel:tabs.filter(t=>t.getAttribute('aria-selected')==='true').map(t=>t.getAttribute('data-tab-id'))};});
   assert.deepEqual(chipVis.on,['lab-b'],'chip highlight follows click: '+tag());
   assert.deepEqual(chipVis.on,chipVis.sel,'chip highlight == aria selection: '+tag());
   await p.goto(origin+'/#/models');
   await p.locator('#cloudProvChips [data-tab-id="lab-b"]').waitFor({state:'visible'});
   assert.equal(await p.getAttribute('#cloudProvChips [data-tab-id="lab-b"]','aria-selected'),'true','provider chip persists: '+tag());
   // ── 终审 M1：chips 键盘 roving（bind 复用 —— 无 handler 时 Home 不动 = RED）──
   await p.locator('#cloudProvChips [data-tab-id="lab-b"]').focus();
   await p.keyboard.press('ArrowRight');   // 末位不绕回
   assert.equal(await p.getAttribute('#cloudProvChips [data-tab-id="lab-b"]','aria-selected'),'true','chip ArrowRight no-wrap: '+tag());
   await p.keyboard.press('Home');
   assert.equal(await p.getAttribute('#cloudProvChips [data-tab-id="lab-a"]','aria-selected'),'true','chip Home moves selection: '+tag());
   assert.equal(await p.evaluate(()=>document.activeElement.getAttribute('data-tab-id')),'lab-a','chip focus follows roving: '+tag());
   // ── 路由页：默认 = 首个启用且有候选的池（max；flash 未配置位在前）──
   await p.evaluate(()=>window.ifRouter.navigate('routing'));
   await p.locator('#routingTabs').waitFor({state:'visible'});
   assert.equal(await p.getAttribute('#rpool-tab-max','aria-selected'),'true','default pool tab: '+tag());
   assert.equal(await p.locator('#mppanel-flash').isVisible(),false,'unconfigured pool panel hidden: '+tag());
   // ── 终审 I3：路由页 tab 手势零取数（tab 手势不得触发目录预热 GET）。
   //    catalog 专表计量（轮询/首渲染不取 catalog，免疫取数边界）；用键盘
   //    roving 隔离手势 —— 指针 click 的移动路径会掠过面板其他元素，那些
   //    mouseover 预热属 A2 设计内行为，不是 tab 手势取数 ──
   await p.mouse.move(60, 400);   // 指针挪出 #mpPools（侧栏）—— 面板切换的
   await p.waitForTimeout(300);   // 布局变化不在指针下产生合成 mouseover
   const catBefore=catReqs;
   await p.locator('#rpool-tab-flash').focus();
   await p.keyboard.press('ArrowRight');
   await p.waitForTimeout(150);
   assert.equal(catReqs,catBefore,'routing tab gesture must not prefetch catalog: '+tag());
   // 未配置位带「未配置」badge（Tab 上，非卡内）
   assert.equal(await p.locator('#rpool-tab-flash .pg-tab-badge').textContent(),'未配置','unconfigured badge on tab: '+tag());
   // 选中 fast（追加池）落盘 → 服务端删池后刷新：回退默认（首个启用且有候选
   // = alpha；ROLE_ORDER 未配置位常驻不消失，删追加池才会真正移除 Tab）
   await p.locator('#rpool-tab-fast').click();
   // 路由池 Tab 视觉高亮同步（7.12.34 生产实证：点 fabric-max 时高亮停在 flash）
   const poolVis=await p.evaluate(()=>{const tabs=[...document.querySelectorAll('#routingTabs .pg-tab')];
     return {on:tabs.filter(t=>t.classList.contains('on')).map(t=>t.getAttribute('data-tab-id')),
             sel:tabs.filter(t=>t.getAttribute('aria-selected')==='true').map(t=>t.getAttribute('data-tab-id'))};});
   assert.deepEqual(poolVis.on,['fast'],'pool tab highlight follows click: '+tag());
   assert.deepEqual(poolVis.on,poolVis.sel,'pool highlight == aria selection: '+tag());
   defsB=true;
   await p.goto(origin+'/#/routing');
   await p.locator('#routingTabs').waitFor({state:'visible'});
   assert.equal(await p.getAttribute('#rpool-tab-alpha','aria-selected'),'true','removed pool falls back to default: '+tag());
   assert.equal(await p.locator('#mppanel-alpha').isVisible(),true,'fallback pool panel visible: '+tag());
   assert.equal(await p.locator('#rpool-tab-fast').count(),0,'removed pool tab gone: '+tag());
   // ── aria 链路：唯一 aria-selected + tab↔panel idref 闭合 ──
   assert.deepEqual(await p.evaluate(ariaAudit),[],'aria chain broken: '+tag());
   await p.evaluate(()=>window.ifRouter.navigate('models'));
   await p.locator('#modelsTabsWrap').waitFor({state:'visible'});
   assert.deepEqual(await p.evaluate(ariaAudit),[],'aria chain broken (models): '+tag());
   // ── 窄屏：Tab 行可横滚（overflow-x:auto），页面/面板不横滚 ──
   const rowOx=await p.evaluate(()=>getComputedStyle(document.querySelector('#modelsTabsWrap .pg-tabs')).overflowX);
   assert.ok(['auto','scroll'].includes(rowOx),'tab row not scrollable: '+tag());
   const bodyOv=await p.evaluate(()=>['#tab-models','#mpCardsView'].map(s=>{const e=document.querySelector(s);return e.scrollWidth-e.clientWidth;}));
   assert.ok(bodyOv.every(d=>d<=1),'panel/page horizontal overflow: '+tag()+' '+JSON.stringify(bodyOv));
   assert.deepEqual(violations,[]); console.log(`PASS ${tag('engine/pool/cloud tabs, keyboard, persistence, zero-fetch, aria, overflow')}`);
  }finally{await ctx.close(); defsB=false;}
 }
 }finally{await browser.close();}
})().catch(e=>{console.error(e.message);process.exitCode=1;});

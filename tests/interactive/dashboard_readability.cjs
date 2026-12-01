// PR #103 release check. Uses the real assembled dashboard; no gateway, GPU,
// real client data or credentials. All browser HTTP requests are intercepted.
// Run: [IFF_PLAYWRIGHT_MODULE=...] [IFF_CHROMIUM_BIN=...] [PYTHON=...] node tests/interactive/dashboard_readability.cjs
'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {chromium} = require(process.env.IFF_PLAYWRIGHT_MODULE || 'playwright-core');
const root = path.join(__dirname, '../..');
const html = execFileSync(process.env.PYTHON || 'python3', ['-c', 'from inferfabric.dashboard import get_html; print(get_html())'], {cwd:root,encoding:'utf8',maxBuffer:8*1024*1024});
const origin = 'http://dashboard-fixture.invalid';
const ids = Array.from({length:11}, (_,i)=>'family/common-long-model-name-instruct-'+(i+1)+'-128k');
const models = ids.map((id,i)=>({provider:i<7?'lab-a':'lab-b',model_id:id,openai_available:true,anthropic_available:true}));
const providers = ['lab-a','lab-b'].map(name=>({name,enabled:true,key_env_set:true,enabled_models:models.filter(m=>m.provider===name).map(m=>m.model_id)}));
const candidates = ids.slice(0,2).map((id,i)=>({id:'c'+i,kind:'cloud',priority:10*(i+1),target:'lab-a/'+id,evidence:{openai:'declared',anthropic:'declared'}}));
const pool = {enabled:true,allowed_locations:['cloud'],candidates};
const api = {'/api/snapshot':{ts:1,status:{version:'fixture'},models:[]},'/admin/cloud/providers':{providers,models},'/admin/model-pools':{revision:1,pools:{flash:pool,max:pool,lite:pool}},'/admin/model-pools/status':{pools:{flash:{protocols:{openai:{chosen:'c0'}}}}},'/admin/model-pools/runtime':{pools:{}},'/admin/model-pools/catalog':{local:[],cloud:[]}};
// Compare real bounding boxes, not CSS declarations. Check contents as well as
// cells: with 7.12.26 the cells are disjoint but their text paints next door.
function measure(el, view) {
 const box=n=>n.getBoundingClientRect(), cs=getComputedStyle;
 const list=el.querySelector(view==='routing'?'#mp-card-flash .mp-cands':'#cloudModelsList .cpm-list');
 const rows=[...list.children], first=rows[0], second=rows[1];
 const target=first.querySelector(view==='routing'?'.mp-cand-target':'.cp-model-id');
 const bounds=box(first), next=box(second), id=box(target);
 const controls=[...first.querySelectorAll('button,select,input,summary')].filter(x=>x.offsetWidth && !x.disabled);
 const within=(x,min,max)=>x>=min-1 && x<=max+1;
 const clean=controls.every(x=>within(box(x).left,bounds.left,bounds.right)&&within(box(x).right,bounds.left,bounds.right));
 const sameRow=Math.abs(bounds.top-next.top)<2;
 return {idWidth:Math.round(id.width),inline:id.height<=parseFloat(cs(target).lineHeight||'22')*1.6,
  idUnclipped:view==='models'||target.scrollWidth<=target.clientWidth+1,
  idInside:within(id.left,bounds.left,bounds.right)&&within(id.right,bounds.left,bounds.right),
  contentsFit:list.scrollWidth<=list.clientWidth+1, controlsInside:clean, sameRow,
  distinct:!sameRow||bounds.right<=next.left+1};
}
(async()=>{
 const extra=(process.env.IFF_CHROMIUM_ARGS||'').trim().split(/\s+/).filter(Boolean);
 const browser=await chromium.launch({executablePath:process.env.IFF_CHROMIUM_BIN||undefined,headless:true,args:['--disable-background-networking',...extra]});
 try {
 for(const width of [1440,1024,768,390]) for(const theme of ['light','dark']) {
  const ctx=await browser.newContext({viewport:{width,height:850},serviceWorkers:'block'});
  try {
   let writes=0;const violations=[];
   await ctx.addInitScript(t=>{try{localStorage.setItem('iff_theme',t);}catch{}},theme);
   await ctx.route('**/*',async r=>{
    const u=new URL(r.request().url());
    if(u.origin!==origin){violations.push('unexpected origin');return r.abort();}
    if(r.request().method()!=='GET'){
     if(u.pathname==='/admin/cloud/provider-models'){writes++;return r.fulfill({json:{status:'ok'}});}
     violations.push('unexpected write');return r.abort();
    }
    return u.pathname==='/'?r.fulfill({contentType:'text/html; charset=utf-8',body:html}):r.fulfill({json:api[u.pathname]||{}});
   });
   const p=await ctx.newPage();p.on('pageerror',e=>violations.push(e.name));
   await p.goto(origin+'/#/status');await p.waitForFunction(()=>window.store?.get('version')==='fixture');
   for(const view of ['routing','models']){
    await p.evaluate(v=>window.ifRouter.navigate(v),view);
    const el=p.locator('#tab-'+view);const row=el.locator(view==='routing'?'#mp-card-flash .mp-cand-card':'#cloudModelsList .cpm-list > *').first();
    await row.waitFor({state:'visible'});
    const m=await el.evaluate(measure,view),tag=`${view} ${width}px ${theme} ${JSON.stringify(m)}`;
    // 门禁语义：路由目标 = 换行且不裁切；模型页 = 单行省略号 + 详情展开兜底。
    // （曾写成恒真：models 恒过 idUnclipped 且不查 inline → 换行回归会被放过）
    assert.ok(m.idWidth>=96 && (view==='models' ? m.inline : m.idUnclipped) && m.idInside, 'identity hidden, clipped or outside its card: '+tag);
    assert.ok(m.contentsFit && m.controlsInside && m.distinct,'overlap or clipped controls: '+tag);
    if(width===1440) assert.ok(m.sameRow,'wide list did not use horizontal space: '+tag);
    if(view==='routing'){
      // 目录惰性预热会在首次 focusin 时重建面板；先按用户悬停行为预热，
      // 再验证键盘路径（避免把「首次预热重建」与 disclosure 行为混在一起）。
      const primed=p.waitForResponse(u=>u.url().includes('/admin/model-pools/catalog'),{timeout:5000});
      await el.locator('#mpPools').dispatchEvent('mouseover');
      await primed;
      // 目录到达会做一次结构重建（cat 进入签名）；等它落定再走键盘/指针
      await p.waitForTimeout(150);
    }
    const disclosure=row.locator('details').first(), summary=disclosure.locator('summary');
    await summary.focus(); await p.keyboard.press('Enter');
    await disclosure.locator('code').waitFor({state:'visible'});
    assert.equal(await disclosure.locator('code').textContent(),'lab-a/'+ids[0],'full value must be reachable: '+tag);
    assert.equal(writes,0,'reading identity changed routing');
    // 视口滚动到中部，避免目标正落在吸顶栏下（用户会自然微滚）
    await summary.evaluate(x=>x.scrollIntoView({block:'center'}));
    await p.waitForTimeout(100);
    await summary.click(); await p.waitForTimeout(120);
    assert.equal(await disclosure.evaluate(d=>d.open),false,'details must close by pointer: '+tag);
   }
   const label=p.locator('#cloudModelsList label[data-action="cpm-toggle"]').first();
   await label.locator('.cp-model-id').click();await p.waitForFunction(()=>true);
   await p.waitForLoadState('networkidle'); assert.equal(writes,1,'one label gesture must post once');
   assert.deepEqual(violations,[]); console.log(`PASS ${width}px ${theme}: model and route identities, disclosure, controls and toggle`);
  }finally{await ctx.close();}
 }
 }finally{await browser.close();}
})().catch(e=>{console.error(e.message);process.exitCode=1;});

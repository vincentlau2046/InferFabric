/* InferFabric Console — Inference tab (v2, Task 6)
 * 模型卡片网格（独占 / 共享 / 空闲 三组）。E2：网关控制卡（LRU 缓存/自动切换/
 * 速率限制）已迁设置页（settings.js renderGateway），本模块不再持有。
 *
 * 数据源：
 *   - window.store  /api/snapshot 轮询结果
 *       models         — 全量模型清单（name/mode/type/active/quantization/context_window）
 *       sleep_states   — { name: sleep_label }（L2 休眠中的模型）
 *       services_info  — { name: { mode, type, port } }（活跃模型端口等）
 *       services_health— { name: health_str }
 *       local_models   — { configured, discovered, rate_limit, auto_switch }
 *                          （E2：网关卡数据源已迁 settings.js，本模块不再读取）
 *   - POST /switch | /stop | /sleep | /wake  — 模型生命周期操作（admin header）
 *   - GET  /admin/tune/scenarios?model=      — 场景选择集 + 当前生效（D5：后端直读应用层文件）
 *   - GET  /admin/tune/preview?model=&preset=— 场景差异预览（diff + 超卖/MTP 告警）
 *   - POST /admin/tune {model,preset,restart}— 应用场景并重启（失败自动回滚）
 *       场景徽标（卡内「场景」stat）数据源 = snapshot.status.scenario_active
 *       （manager.status() 直读应用层文件，所有模型卡可见，≡ 容器实际值）；
 *       应用后本地立即刷新该字段，服务端 15s snapshot TTL 内同步且值一致
 *
 * 设计纪律：
 *   - 事件委托（无 inline onclick）；数字等宽 tabular-nums；零 emoji（SVG 图标）
 *   - 破坏性操作（stop）UI.confirm danger；switch/sleep/wake UI.confirm 写明后果
 *   - switch 依赖 store 既有的 switch_target → #switchOverlay 机制（overlay 自动出现）
 *   - cacheHits / rlMeta 等网关卡展示纪律随卡片迁往 settings.js（方案 A 计数器、
 *     R11b 只读指示契约不变，见 settings.js renderGateway 注释）。
 *     刻意不做开关：无按钮/无 action/无 admin 端点——配置在 iff.yaml rate_limit
 *     段，改动需重启 proxy（无热加载），徽章 title 提示这一点
 *   - autoSwitchMeta 展示自动切换来源（R-AS）：env 锁定 / iff.yaml / 默认；
 *     切换经 POST /admin/auto-switch/toggle 立即生效（无需重启 proxy），
 *     env 锁定时 toast 附 hint 提示重启后回到 env 值
 *
 * 暴露：
 *   - window.tabRenderers['tab-inference'] = renderInference
 *   - window.doModelAction(name, action)   — action ∈ switch/stop/sleep/wake
 */
(function () {
  'use strict';

  var UI = window.UI;
  var store = window.store;
  if (!UI || !store) {
    console.warn('[inference] UI/store not ready — deferring');
    return;
  }

  var $ = function (id) { return document.getElementById(id); };

  /* ── 客户端会话级 uptime（同 overview.js：后端未暴露进程启动时间，
   *    此值为"本次页面会话观察到的运行时长"，刷新后归零）。── */
  var _startedAt = {};

  var ENGINE_LABEL = {
    vllm: 'vLLM', sglang: 'SGLang', ninfer: 'NInfer',
    ollama: 'Ollama', llama_cpp: 'llama.cpp', comfyui: 'ComfyUI',
    tts_server: 'TTS', asr_server: 'ASR',
  };

  function engineLabel(type) {
    return ENGINE_LABEL[type] || (type ? type.charAt(0).toUpperCase() + type.slice(1) : '—');
  }

  function escHtml(s) {
    if (s == null) return '';
    return String(s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function escAttr(s) {
    return escHtml(s);
  }

  function isVllm(type) { return type === 'vllm'; }

  /* ── 分组 ──
   * mode: 'exclusive' → 独占 / 'shared' → 共享 / 'none' → 空闲（CPU-only） */
  function groupModels(models) {
    var excl = [], shrd = [], free = [];
    if (!models) return { exclusive: excl, shared: shrd, none: free };
    for (var i = 0; i < models.length; i++) {
      var m = models[i];
      if (!m) continue;
      var mode = m.mode || 'exclusive';
      if (mode === 'shared') shrd.push(m);
      else if (mode === 'none') free.push(m);
      else excl.push(m);
    }
    return { exclusive: excl, shared: shrd, none: free };
  }

  /* ── 单张模型卡 ──
   * 主色纪律（2026-11-20 评审 P2）：整页至多一张卡携带红色主按钮 ——
   * 仅当 GPU 空闲（gpu_mode=idle）时，独占组第一张停止卡为「建议启动」
   * （btn-pri + 建议 徽标）；其余停止卡一律中性 btn-sec。红色归还给
   * "唯一行动"与运行卡的危险操作。
   * 停止卡卡体塌缩：4 个 meta 槽位（端口/uptime/精度/场景）对停止态是
   * 四列死 "—"（评审 P2），改为两槽摘要（模式/精度）；等高不受影响 ——
   * 对齐是结构保证（inf-card-grid 拉伸 + .if-card-actions margin-top:auto
   * 钉底，见 style.css:489 注释），不依赖槽位数一致。 */
  var MODE_LABEL = { exclusive: '独占', shared: '共享', none: '空闲' };

  function modelCard(m, info, sleepState, scenarioActive, isRecommended) {
    var name = m.name || '';
    var type = (info && info.type) || m.type || '';
    var port = info && info.port ? info.port : null;
    var sleeping = !!sleepState;
    var active = !!m.active && !sleeping;
    var stopped = !active && !sleeping;

    // 场景徽标（D5：数据源 = snapshot.status.scenario_active，直读应用层文件 ≡ 容器值）
    // default（= 模型 YAML 当前值）灰显；非 default 场景琥珀色
    var scn = scenarioActive || 'default';
    var scnCls = scn === 'default' ? '' : ' warn';

    // 客户端 uptime
    var now = Date.now();
    if (!sleeping && active) {
      if (!_startedAt[name]) _startedAt[name] = now;
    } else {
      delete _startedAt[name];
    }
    var upSecs = _startedAt[name] ? Math.max(0, Math.floor((now - _startedAt[name]) / 1000)) : 0;

    // 状态点 + 文本
    var dotCls, stateTxt;
    if (active) { dotCls = 'ok'; stateTxt = 'running'; }
    else if (sleeping) { dotCls = 'warn'; stateTxt = 'sleeping ' + String(sleepState).toUpperCase(); }
    else { dotCls = ''; stateTxt = 'stopped'; }

    // 操作按钮（按状态可用性显隐）
    var actions = '';
    var nm = escAttr(name);
    if (active) {
      actions += '<button type="button" class="btn btn-danger btn-sm" data-action="stop" data-model="' + nm + '">' +
        UI.icon('stop', 14) + 'Stop</button>';
      if (isVllm(type)) {
        actions += '<button type="button" class="btn btn-sec btn-sm" data-action="sleep" data-model="' + nm + '">' +
          UI.icon('sleep', 14) + 'Sleep</button>';
      }
    } else if (sleeping) {
      actions += '<button type="button" class="btn btn-sec btn-sm" data-action="wake" data-model="' + nm + '">' +
        UI.icon('wake', 14) + 'Wake</button>';
      actions += '<button type="button" class="btn btn-danger btn-sm" data-action="stop" data-model="' + nm + '">' +
        UI.icon('stop', 14) + 'Stop</button>';
    } else {
      var startCls = isRecommended ? 'btn-pri' : 'btn-sec';
      var startTitle = isRecommended ? ' title="GPU 空闲，建议启动"' : '';
      actions += '<button type="button" class="btn ' + startCls + ' btn-sm" data-action="switch" data-model="' + nm + '"' +
        startTitle + '>' + UI.icon('play', 14) + '启动</button>';
    }
    // 场景控件：所有卡可见（default 也是合法目标——手改 YAML 后重启生效；
    // 无预设的模型打开弹窗只有 default 一项，引擎不支持时预览会明确报错）
    actions += '<button type="button" class="btn btn-sec btn-sm" data-action="scenario" data-model="' + nm + '">' +
      UI.icon('gear', 14) + '场景</button>';

    // 在池提示（E2-B1）：该模型出现在哪些池的哪一优先级（chip 双编码）+ 跳转路由页。
    // 无在池关系的卡零池 UI（避免「不在池 = 异常」的误读）。
    var pl = _poolIndex[name] || null;
    var poolChips = '';
    if (pl && pl.length) {
      for (var pi = 0; pi < pl.length; pi++) {
        poolChips += '<span class="badge mp-chip" title="在池 ' + escHtml(pl[pi].pool) +
          ' · 优先级 P' + escHtml(String(pl[pi].priority)) + '">池 ' + escHtml(pl[pi].pool) +
          ' · P' + escHtml(String(pl[pi].priority)) + '</span>';
      }
      actions += '<button type="button" class="btn btn-sec btn-sm" data-action="goto-pool"' +
        ' title="查看模型池与优先级">在池 ' + pl.length + ' →</button>';
    }

    // 建议启动徽标（仅推荐卡）
    var recBadge = (stopped && isRecommended)
      ? '<span class="badge warn" title="GPU 空闲，独占组首个停止模型">建议</span>'
      : '';

    // 卡体：运行/休眠卡保留 4 槽位（端口/uptime/精度/场景）；
    // 停止卡塌缩为 2 槽摘要（模式/精度）——端口与 uptime 对停止态无意义。
    var quantVal = m.quantization ? escHtml(m.quantization) : '—';
    var scnTitle = escHtml(scn === 'default' ? 'default（= 模型 YAML 当前值）' : '已应用场景 ' + scn);
    var bodyHtml;
    if (stopped) {
      var modeVal = escHtml(MODE_LABEL[m.mode] || '独占');
      bodyHtml =
          '<dl class="inf-stats">' +
            '<div class="inf-stat"><dt>模式</dt><dd class="mono">' + modeVal + '</dd></div>' +
            '<div class="inf-stat"><dt>精度</dt><dd class="mono">' + quantVal + '</dd></div>' +
          '</dl>';
    } else {
      var portVal = (port != null && active) ? ':' + escHtml(port) : '—';
      var upVal = active ? UI.fmtDur(upSecs) : '—';
      bodyHtml =
          '<dl class="inf-stats">' +
            '<div class="inf-stat"><dt>端口</dt><dd class="mono">' + portVal + '</dd></div>' +
            '<div class="inf-stat"><dt>uptime</dt><dd class="mono">' + upVal + '</dd></div>' +
            '<div class="inf-stat"><dt>精度</dt><dd class="mono">' + quantVal + '</dd></div>' +
            '<div class="inf-stat"><dt>场景</dt><dd class="mono inf-scenario' + scnCls + '" title="' +
              scnTitle + '">' + escHtml(scn) + '</dd></div>' +
          '</dl>';
    }

    // 主名 = 有效路由名（served_name）；内部名（能力包托管为 pack-*）只进
    // title 提示 —— 用户裁决：界面直接显示有效模型名称，不加 pack 前缀。
    var dispName = (m.served_name && m.served_name !== name) ? m.served_name : name;
    var nameTitle = (dispName !== name) ? ' title="' + escAttr(name) + '"' : '';

    return '' +
      '<div class="if-card inf-card">' +
        '<div class="if-card-hdr">' +
          '<span class="status-dot ' + dotCls + '" title="' + escHtml(stateTxt) + '"></span>' +
          '<span class="if-card-title"' + nameTitle + '>' + escHtml(dispName) + '</span>' +
          '<span class="badge">' + escHtml(engineLabel(type)) + '</span>' +
          recBadge +
          poolChips +
        '</div>' +
        '<div class="if-card-body">' + bodyHtml + '</div>' +
        '<div class="if-card-actions">' + actions + '</div>' +
      '</div>';
  }

  /* ── 渲染一个分组 ── */
  function renderGroup(groupEl, countEl, listEl, models, sleepStates, servicesInfo, scenarioActive, recommendedName) {
    if (!groupEl || !listEl || !countEl) return;

    if (models === undefined) {
      // 快照未到达 → skeleton
      countEl.textContent = '—';
      listEl.innerHTML = '<div class="skeleton"><div class="skeleton-row"></div><div class="skeleton-row"></div></div>';
      groupEl.style.display = '';
      return;
    }

    countEl.textContent = String(models.length);

    if (!models.length) {
      // 空态：隐藏整组（DOM 保留供测试 / 后续填充）
      groupEl.style.display = 'none';
      listEl.innerHTML = '';
      return;
    }

    groupEl.style.display = '';
    var html = '';
    for (var i = 0; i < models.length; i++) {
      var m = models[i];
      var info = (servicesInfo && servicesInfo[m.name]) || null;
      var sleep = (sleepStates && sleepStates[m.name]) || null;
      var scn = scenarioActive && scenarioActive[m.name];
      var rec = recommendedName && m.name === recommendedName;
      html += modelCard(m, info, sleep, scn || 'default', rec);
    }
    listEl.innerHTML = html;
  }

  /* ── 页内 Tab（P1a）：引擎分类 + 云端 ──
   * 契约（plan Task 2 + 开工回执裁决）：
   * - Tab 序 = 固定引擎序 → 未知引擎（字母序）→ other → cloud（恒在末位）；
   * - 默认选中 = 固定序中第一个含运行/休眠模型的引擎 → 第一个存在引擎 → cloud；
   * - 持久化 iff_models_tab；分类消失回退默认；单一分类隐藏 Tab 栏；
   * - 切换零取数（bind 只翻 DOM + 持久化）。 */
  // #107：固定序用真实注册 type 的组键（config._ENGINE_ATTR 归组后全集，
  // 防再漂移的断言见 test_models_page_tabs.py）。tts_server/asr_server 是
  // models.d 实际 type（'tts'/'asr' 是不存在的死键）；ollama_daemon 归组
  // 到 ollama（用户裁决 2026-12-01：合并方案，双形态不分裂）。
  var ENGINE_ORDER = ['ninfer', 'vllm', 'sglang', 'llama_cpp', 'ollama',
                      'comfyui', 'tts_server', 'asr_server'];
  var _activeTab = null;   // 模块态：轮询重建的恢复源（优先于存储）

  function engineGroupKey(type) {
    return type === 'ollama_daemon' ? 'ollama' : type;
  }

  function modelEngine(m, servicesInfo) {
    var info = servicesInfo && servicesInfo[m.name];
    var t = (info && info.type) || m.type || '';
    return engineGroupKey(t || 'other');
  }

  function engineSort(a, b) {
    var ia = ENGINE_ORDER.indexOf(a), ib = ENGINE_ORDER.indexOf(b);
    if (ia !== -1 || ib !== -1) {
      if (ia === -1) return 1;
      if (ib === -1) return -1;
      return ia - ib;
    }
    if (a === 'other') return 1;
    if (b === 'other') return -1;
    return a < b ? -1 : (a > b ? 1 : 0);
  }

  function stateRank(m, sleepStates) {
    if (m.active && !(sleepStates && sleepStates[m.name])) return 0;   // 运行
    if (sleepStates && sleepStates[m.name]) return 1;                  // 休眠
    return 2;                                                          // 停止
  }

  function renderEngineTabs(models, sleepStates, servicesInfo, scenarioActive, recommendedName) {
    var tabsWrap = $('modelsTabsWrap');
    var host = $('modelsEngPanels');
    if (!tabsWrap || !host || !window.UITabs) return;
    var root = $('tab-inference');
    var T = window.UITabs;

    // 按引擎归组（组内：运行 → 休眠 → 停止，稳定保持输入序）
    var byEng = {};
    (models || []).forEach(function (m) {
      if (!m) return;
      var e = modelEngine(m, servicesInfo);
      (byEng[e] = byEng[e] || []).push(m);
    });
    var engines = Object.keys(byEng).sort(engineSort);

    // Tab 集（云端恒在末位 —— 其空态承载「前往连接」引导）
    var tabs = engines.map(function (e) {
      return { id: e, label: engineLabel(e), badge: byEng[e].length };
    });
    tabs.push({ id: 'cloud', label: '云端', panel: 'infCloudGroup' });

    // 默认选中：固定序首个含运行/休眠的引擎 → 第一个存在引擎 → cloud
    var def = null;
    for (var i = 0; i < engines.length && def === null; i++) {
      var list = byEng[engines[i]];
      for (var j = 0; j < list.length; j++) {
        if (stateRank(list[j], sleepStates) < 2) { def = engines[i]; break; }
      }
    }
    if (def === null) def = engines.length ? engines[0] : 'cloud';
    // 存储值命中 → 沿用；消失（引擎下线等）→ 回退默认决胜，而非首 Tab
    var stored = _activeTab || T.read('iff_models_tab') || '';
    var hit = false;
    for (var k = 0; k < tabs.length; k++) {
      if (tabs[k].id === stored) { hit = true; break; }
    }
    var sel = hit ? stored : def;
    _activeTab = sel;

    // 焦点跨重建保留（目录预热/轮询重建都会重写 tabsWrap）
    var focusId = null;
    try {
      var ae = document.activeElement;
      if (ae && tabsWrap.contains(ae) && ae.id) focusId = ae.id;
    } catch (e1) { /* 焦点读取失败不阻塞渲染 */ }

    tabsWrap.innerHTML = tabs.length > 1
      ? T.render('modelsTabs', '模型分类', tabs, sel, 'modelstab') : '';

    var html = '';
    engines.forEach(function (e) {
      var list = byEng[e].slice().sort(function (a, b) {
        return stateRank(a, sleepStates) - stateRank(b, sleepStates);
      });
      var cards = '';
      list.forEach(function (m) {
        var info = servicesInfo[m.name] || null;
        var sleep = sleepStates[m.name] || null;
        var scn = scenarioActive && scenarioActive[m.name];
        cards += modelCard(m, info, sleep, scn || 'default',
                           recommendedName && m.name === recommendedName);
      });
      html += '<section class="inf-group pg-panel" role="tabpanel" ' +
        'id="modelstab-panel-' + escAttr(e) + '" data-tab-id="' + escAttr(e) + '"' +
        ' aria-labelledby="modelstab-tab-' + escAttr(e) + '"' +
        (sel === e ? '' : ' hidden') + '>' +
        // P1c-1：面板内组标题删除 —— Tab（label+计数 badge）已承载同一信息；
        // 云端静态头（#infCloudGroup）不在此处、保留（携带模型总数）
        '<div class="inf-card-grid">' + cards + '</div>' +
      '</section>';
    });
    host.innerHTML = html;

    if (focusId) {
      try {
        var refocus = document.getElementById(focusId);
        if (refocus && typeof refocus.focus === 'function') refocus.focus();
      } catch (e2) { /* 元素已消失则放弃 */ }
    }
    if (root) T.apply(root, sel);
    if (!_tabsApi) {
      _tabsApi = T.bind(tabsWrap, {
        storageKey: 'iff_models_tab',
        tabs: tabs,
        active: sel,
        applyRoot: root,
        onPick: function (id) {
          _activeTab = id;
          // apply 以 root 为根会翻转云端 chips 的选中态 —— 恢复
          if (typeof window.cloudSyncProvChips === 'function') window.cloudSyncProvChips();
        },
      });
    } else {
      _tabsApi.sync(sel);   // 重建后对齐内部状态（DOM 已写好）
    }
    // 云端面板可见时恢复厂商 chips 选中态（apply 把 [role=tab] 全置未选）
    if (typeof window.cloudSyncProvChips === 'function') window.cloudSyncProvChips();
  }

  var _tabsApi = null;
  function pruneUptime(models) {
    if (!models) return;
    var live = {};
    for (var i = 0; i < models.length; i++) {
      if (models[i]) live[models[i].name] = true;
    }
    for (var k in _startedAt) {
      if (!live[k]) delete _startedAt[k];
    }
  }

  /* ── 渲染入口 ── */
  function renderInference() {
    var models = store.get('models');
    var sleepStates = store.get('sleep_states') || {};
    var servicesInfo = store.get('services_info') || {};
    // D5：场景徽标数据源 = snapshot.status.scenario_active（后端直读应用层文件）
    var status = store.get('status') || {};
    var scenarioActive = status.scenario_active || {};

    pruneUptime(models);

    var g = groupModels(models);

    /* 建议启动（主色纪律）：仅当 GPU 明确空闲时推荐独占组第一张停止卡——
       独占启动需要 GPU=idle，共享/空闲组不参与推荐；整页唯一 btn-pri。
       status 缺失/异常时按非空闲处理（宁可少推荐，不可忙 GPU 上误推荐）。 */
    var recommendedName = null;
    if (status.gpu_mode === 'idle') {
      for (var i = 0; i < g.exclusive.length; i++) {
        var m = g.exclusive[i];
        if (m && !m.active && !(sleepStates && sleepStates[m.name])) {
          recommendedName = m.name;
          break;
        }
      }
    }

    // P1a：角色分组（独占/共享/空闲）退役为卡内信息 —— 面板按引擎装配
    renderEngineTabs(models, sleepStates, servicesInfo, scenarioActive, recommendedName);
  }

  window.renderInference = renderInference;
  window.tabRenderers['tab-inference'] = function () {
    renderInference();
    refreshPoolIndex();  // 每次进入模型页重取池索引（路由页改动即时反映）
  };

  /* ── 在池索引（E2-B1：模型卡「在池」提示的数据源） ──
   * GET /admin/model-pools → pools{name → candidates[{kind,target,priority}]}；
   * 本地候选 target=model_name。索引 local 名 → [{pool, priority}]。
   * 云端候选 target=provider/model_id，不进本索引（绝不落到本地卡）。
   * 取数失败静默（提示性 UI，不影响主清单渲染）。 */
  var _poolIndex = {};

  function buildPoolIndex(def) {
    var idx = {};
    var pools = (def && def.pools) || {};
    Object.keys(pools).forEach(function (pname) {
      (((pools[pname] || {}).candidates) || []).forEach(function (c) {
        if (!c || c.kind !== 'local' || !c.target) return;
        (idx[c.target] = idx[c.target] || []).push(
          { pool: pname, priority: (c.priority == null ? '—' : c.priority) });
      });
    });
    return idx;
  }

  function refreshPoolIndex() {
    fetch('/admin/model-pools', { headers: UI.adminHeaders() })
      .then(function (res) { return res.ok ? res.json() : null; })
      .then(function (def) {
        _poolIndex = def ? buildPoolIndex(def) : {};
        renderInference();  // 索引落地后重渲染卡片（提示性 UI，重渲染幂等且廉价）
      })
      .catch(function () { _poolIndex = {}; });
  }

  /* ── 订阅：snapshot 到达时刷新（仅推理页可见时） ── */
  function isInferenceActive() {
    // A2：视图组合判断（模型页 = 本内容组）；store 无该能力时退回旧 DOM 判断
    if (store && typeof store.isGroupActive === 'function') {
      return store.isGroupActive('tab-inference');
    }
    var el = $('tab-inference');
    return !!(el && el.classList.contains('active'));
  }

  store.on('sync_meta', function () { if (isInferenceActive()) renderInference(); });
  store.on('tab_active', function (tab) {
    var on = (store && typeof store.isGroupActive === 'function')
      ? store.isGroupActive('tab-inference') : (tab === 'tab-inference');
    if (on) {
      renderInference();
      refreshPoolIndex();  // 每次进入模型页重取池索引（路由页改动即时反映）
    }
  });

  /* ── 模型操作：switch / stop / sleep / wake ── */
  // F11: 上游诊断原文截断后进 toast（去换行、限长），不整段透出
  function trimMsg(m) {
    var s = String(m == null ? '' : m).replace(/\s+/g, ' ').trim();
    return s.length > 120 ? s.slice(0, 117) + '…' : s;
  }

  window.doModelAction = async function (name, action) {
    if (!name) { UI.toast('缺少模型名', 'error'); return; }

    var OPS = {
      switch: {
        url: '/switch',
        confirm: {
          title: '切换模型',
          body: '将切换到 ' + name + '。这是一项重型操作，可能需要数十秒加载权重。确定？',
        },
        ok: name + ' 已切换',
      },
      stop: {
        url: '/stop',
        confirm: {
          title: '停止模型',
          body: '将停止 ' + name + '，进程立即终止。确定？',
          danger: true,
        },
        ok: name + ' 已停止',
      },
      sleep: {
        url: '/sleep',
        confirm: {
          title: '休眠模型',
          body: '将休眠 ' + name + '（L2：丢弃 vLLM 权重释放显存，唤醒需 3-6s 重新加载）。确定？',
        },
        ok: name + ' 休眠中',
      },
      wake: {
        url: '/wake',
        confirm: {
          title: '唤醒模型',
          body: '将唤醒 ' + name + '（需 3-6s 重新加载权重）。确定？',
        },
        ok: name + ' 唤醒中',
      },
    };

    var op = OPS[action];
    if (!op) { UI.toast('未知操作: ' + action, 'error'); return; }

    var run = async function () {
      try {
        var res = await fetch(op.url, {
          method: 'POST',
          headers: UI.adminHeaders(),
          body: JSON.stringify({ model: name }),
        });
        if (!res.ok) {
          var msg = 'HTTP ' + res.status;
          try {
            var j = await res.json();
            if (j) msg = j.error || j.message || msg;
          } catch (_) {}
          throw new Error(msg);
        }
        var message = op.ok;
        if (action === 'switch') {
          var result = await res.json();
          var status = result && result.status;
          if (status !== 'switched' && status !== 'already_active') {
            // issue #49：受管闸拒绝自解释 — hint（人话）优先于 message
            // （英文原文），action 是下一步建议；旧载荷形态不变
            var r = result || {};
            var em = r.hint || r.error || r.message || '切换结果无效，请刷新状态确认';
            if (r.action) em += '。下一步：' + r.action;
            throw new Error(em);
          }
          if (result.rollback === 'succeeded') {
            store.forceRefresh();
            throw new Error('切换到 ' + name + ' 失败，已恢复 ' + (result.model || '原模型'));
          }
          if (result.model && result.model !== name) {
            store.forceRefresh();
            throw new Error('切换未完成：当前模型为 ' + result.model);
          }
          if (status === 'already_active') message = name + ' 已在运行';
        } else {
          // C 期契约 §C3：stop/sleep/wake 200 中的 status:error 不能报成功
          // F8: 200 但响应体不可解析 = 结果无法确认 → 不报成功
          var body = null;
          try { body = await res.json(); } catch (_) {}
          if (body == null) {
            throw new Error('操作结果无法确认，请刷新状态核对');
          }
          if (body.status === 'error') {
            throw new Error(body.message || body.error || '操作未成功，请刷新状态确认');
          }
        }
        UI.toast(message, 'ok');
        store.forceRefresh();
      } catch (e) {
        UI.toast('操作失败: ' + trimMsg(e && e.message ? e.message : e), 'error');
      }
    };

    if (op.confirm) {
      UI.confirm({
        title: op.confirm.title,
        body: op.confirm.body,
        danger: !!op.confirm.danger,
        onOk: run,
      });
    } else {
      run();
    }
  };

  /* ── 场景控件：选择 → 差异预览 → 应用并重启（POST /admin/tune） ──
   * D4：场景变更走进程内 API（写应用层 + 触发重启由 proxy 编排），CLI 侧
   * 写同一应用层文件、经文件锁互斥。应用后直接刷新本地 scenario_active
   *（服务端 snapshot 15s TTL 内同步，值一致无闪烁）。
   * D5：选择集/当前值来自 /admin/tune/scenarios（后端直读应用层文件）。
   */
  function fmtVal(v) {
    if (v === true) return 'on';
    if (v === false) return 'off';
    return v == null ? '—' : String(v);
  }

  function openScenarioModal(name) {
    var host = document.createElement('div');
    host.className = 'scn-modal-host';
    host.innerHTML =
      '<div class="if-modal-backdrop">' +
        '<div class="if-modal scn-modal" role="dialog" aria-modal="true">' +
          '<div class="if-modal-title"></div>' +
          '<div class="scn-select-row">' +
            '<select class="if-field-select scn-select" disabled></select>' +
            '<button type="button" class="btn btn-pri btn-sm scn-preview-btn" disabled>预览差异</button>' +
          '</div>' +
          '<div class="scn-preview" hidden></div>' +
          '<div class="if-modal-actions">' +
            '<button type="button" class="btn btn-sec btn-sm scn-cancel">取消</button>' +
            '<button type="button" class="btn btn-pri btn-sm scn-apply" hidden>应用并重启</button>' +
          '</div>' +
        '</div>' +
      '</div>';
    document.body.appendChild(host);

    var sel = host.querySelector('.scn-select');
    var previewBtn = host.querySelector('.scn-preview-btn');
    var previewBox = host.querySelector('.scn-preview');
    var applyBtn = host.querySelector('.scn-apply');
    host.querySelector('.if-modal-title').textContent = '场景预设 · ' + name;

    function close() {
      document.removeEventListener('keydown', onKey);
      host.remove();
    }
    function onKey(ev) { if (ev.key === 'Escape') close(); }

    function adminGet(url) {
      return fetch(url, { headers: UI.adminHeaders() })
        .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, status: r.status, j: j }; }); });
    }

    /* 阶段 1：场景选择集 + 当前生效（D5：后端直读应用层文件） */
    adminGet('/admin/tune/scenarios?model=' + encodeURIComponent(name))
      .then(function (res) {
        if (!res.ok) {
          UI.toast('获取场景列表失败: ' + (res.j && res.j.error ? res.j.error : 'HTTP ' + res.status), 'error');
          close();
          return;
        }
        var j = res.j || {};
        var choices = j.choices || [];
        sel.innerHTML = choices.map(function (c) {
          var label = c === 'default' ? 'default (= model.yaml)' : c;
          return '<option value="' + escAttr(c) + '"' + (c === j.active ? ' selected' : '') + '>' +
            escHtml(label) + '</option>';
        }).join('');
        sel.disabled = false;
        previewBtn.disabled = false;
      })
      .catch(function (e) {
        UI.toast('获取场景列表失败: ' + (e && e.message ? e.message : e), 'error');
        close();
      });

    /* 阶段 2：差异预览（diff + 超卖/MTP 告警） */
    function showPreview() {
      var preset = sel.value;
      if (!preset) return;
      previewBox.innerHTML = '<div class="scn-issue">加载预览中…</div>';
      previewBox.hidden = false;
      applyBtn.hidden = true;
      adminGet('/admin/tune/preview?model=' + encodeURIComponent(name) +
               '&preset=' + encodeURIComponent(preset))
        .then(function (res) {
          if (!res.ok) {
            previewBox.innerHTML = '<div class="scn-issue">预览失败: ' +
              escHtml(res.j && res.j.error ? res.j.error : 'HTTP ' + res.status) + '</div>';
            return;
          }
          var p = res.j || {};
          var html = '';
          var after = p.after || {};
          var before = p.before || {};
          for (var k in after) {
            var b = before[k], a = after[k];
            var changed = String(b) !== String(a);
            html += '<div class="scn-diff-row' + (changed ? '' : ' unchanged') + '">' +
              '<span class="scn-diff-k">' + escHtml(k) + '</span>' +
              '<span>' + escHtml(fmtVal(b)) + (changed ? ' → ' + escHtml(fmtVal(a)) : '') + '</span>' +
            '</div>';
          }
          (p.issues || []).forEach(function (i) {
            html += '<div class="scn-issue">' + escHtml(i) + '</div>';
          });
          (p.clamp_notes || []).forEach(function (n) {
            html += '<div class="scn-issue">⚙ ' + escHtml(n) + '</div>';
          });
          html += '<div class="scn-warn">应用将重启 ' + escHtml(name) + '（NInfer 约 3-6s），' +
            '在途请求短暂 503；启动失败自动回滚到上一状态。</div>';
          previewBox.innerHTML = html;
          applyBtn.hidden = false;
        })
        .catch(function (e) {
          previewBox.innerHTML = '<div class="scn-issue">预览失败: ' + escHtml(e && e.message ? e.message : e) + '</div>';
        });
    }

    /* 阶段 3：应用并重启（POST /admin/tune，失败自动回滚由后端完成） */
    function applyScenario() {
      var preset = sel.value;
      if (!preset) return;
      applyBtn.disabled = true;
      fetch('/admin/tune', {
        method: 'POST',
        headers: UI.adminHeaders(),
        body: JSON.stringify({ model: name, preset: preset, restart: true }),
      })
        .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, status: r.status, j: j }; }); })
        .then(function (res) {
          var j = res.j || {};
          if (res.ok) {
            // 本地徽标立即刷新（响应含最终 active_preset；服务端 15s 内同步且值一致）
            var st = store.get('status') || {};
            st.scenario_active = st.scenario_active || {};
            st.scenario_active[name] = j.active_preset || 'default';
            store.set('status', st);
            var msgs = {
              applied: name + ' 场景 ' + preset + ' 已应用并重启',
              restarted: name + ' 已重启到 default（= 模型 YAML 当前值）',
              rolled_back: name + ' 已回滚到 default（= 模型 YAML 值）',
              already_default: '当前已在 default（= 模型 YAML 值），无需操作',
              applied_restart_pending: '场景 ' + preset + ' 已写入应用层，重启后生效',
              rolled_back_pending: '已回滚到模型 YAML 值，重启后生效',
              failed_rolled_back: '重启失败，已回滚到上一状态' + (j.error ? '：' + j.error : ''),
              failed_rollback_failed: '重启失败且回滚也失败，请人工检查' + (j.error ? '：' + j.error : ''),
              failed_rollback_error: '回滚出错' + (j.error ? '：' + j.error : ''),
            };
            var bad = /^failed/.test(j.status);
            UI.toast(msgs[j.status] || ('未知状态: ' + j.status), bad ? 'error' : (j.status === 'already_default' ? 'info' : 'ok'));
            close();
            store.forceRefresh();
          } else {
            UI.toast('应用失败: ' + (j.error ? j.error : 'HTTP ' + res.status), 'error');
            applyBtn.disabled = false;
          }
        })
        .catch(function (e) {
          UI.toast('应用失败: ' + (e && e.message ? e.message : e), 'error');
          applyBtn.disabled = false;
        });
    }

    previewBtn.addEventListener('click', showPreview);
    applyBtn.addEventListener('click', applyScenario);
    host.querySelector('.scn-cancel').addEventListener('click', close);
    host.querySelector('.if-modal-backdrop').addEventListener('click', function (ev) {
      if (ev.target === ev.currentTarget) close();
    });
    document.addEventListener('keydown', onKey);
  }

  /* ── 事件委托（无 inline onclick） ── */
  var root = $('tab-inference');
  if (root) {
    root.addEventListener('click', function (ev) {
      var btn = ev.target.closest('[data-action]');
      if (!btn || !root.contains(btn) || btn.disabled) return;
      var act = btn.getAttribute('data-action');

      if (act === 'goto-deploy') {
        // E2-B1：部署入口 → 配置区·能力包（router 为唯一导航入口）。
        // 部署已并入能力包页「扩展 · 部署」段（2026-11-24 起收进 details 折叠）：
        // 切过去、先展开折叠段再滚动（评审 F1：closed details 内容不渲染，直接滚会落空）
        if (window.ifRouter) window.ifRouter.navigate('config', 'packs');
        var det = document.querySelector('.pack-ext-details');
        if (det) det.open = true;
        var sec = document.getElementById('deploySection');
        if (sec) setTimeout(function () { sec.scrollIntoView({ behavior: 'smooth', block: 'start' }); }, 60);
        return;
      }
      if (act === 'goto-pool') {
        // 在池提示跳转：路由页（模型池独立导航项，2026-11-27 三轮裁决）
        if (window.ifRouter) window.ifRouter.navigate('routing', null);
        return;
      }
      if (act === 'goto-cloud-connect') {
        // 云端模型组 → 厂商连接与密钥（E2-B2：模型页只管"模型"，配置区只管"连接"）
        if (window.ifRouter) window.ifRouter.navigate('config', 'cloud');
        return;
      }
      if (act === 'cpm-toggle') {
        // 云端模型行可路由开关（E2-B2）：复用 cloud.js 的 doCpmToggle
        //（POST /admin/cloud/provider-models enable|disable + 重取渲染）。
        // label 双触发守卫（E 终审 Important）：点击行文本/池 chip 的首次 click
        // 先于 checkbox 翻转冒泡至此（读到旧值），浏览器随后对 checkbox 合成
        // 第二次 click——只认 checkbox 自身的 click，恰一次 POST；
        // 键盘 Space/Enter 激活的 click target 同为 checkbox，不受影响。
        var cpv = btn.getAttribute('data-provider');
        var ckc = btn.querySelector ? btn.querySelector('input') : null;
        if (cpv && ckc && ev.target === ckc && window.doCpmToggle) {
          window.doCpmToggle(cpv, btn.getAttribute('data-model'), !!ckc.checked);
        }
        return;
      }
      // 场景控件：所有模型卡可见（default 也是合法目标）
      if (act === 'scenario') {
        var scnModel = btn.getAttribute('data-model');
        if (scnModel) openScenarioModal(scnModel);
        return;
      }
      // 模型操作：switch / stop / sleep / wake
      var model = btn.getAttribute('data-model');
      if (model && window.doModelAction) {
        window.doModelAction(model, act);
      }
    });
  }
})();

/* InferFabric Console — 遥测残段（F3 清理后存留面）
 * D2 用量页整页换新后，本模块只剩三条活线（M6 裁决，F3 静态钉住
 * tests/unit/dashboard/test_monitor_dormant_cleanup.py）：
 *   1) 切换历史表 renderHistTable（requests/switches 子页 #monHistTable，
 *      tabRenderers['tab-monitor.hist']）
 *   2) 引擎 KPI renderKpis（模型页 #monKpis，tabRenderers['tab-monitor.kpis']，
 *      GET /api/engine_metrics 15s TTL）
 *   3) 客户端认领流全链：document 委托 data-claim（usage.js 客户端分解按钮）→
 *      getAgentStats（按需取 unassigned 样本）→ openClaimModal（宿主
 *      #confirmModal 在 base.html）→ submitClaim（agents 保存，admin 保护）→
 *      iff-agents-changed 派发（usage.js 订阅重取报告）
 * 功耗/Token/延迟/Agent 卡渲染与总装入口（tab-monitor 组）注册已随宿主 DOM
 * 退役删除（D2/M6）；用量页整页由 usage.js 驱动（一个窗口报告 + 设备功耗，
 * 取数来源见 usage.js 头注）。
 */
(function () {
  'use strict';

  var UI = window.UI;
  var store = window.store;
  if (!UI || !store) {
    console.warn('[monitor] UI/store not ready — deferring');
    return;
  }

  var $ = function (id) { return document.getElementById(id); };

  /* ── 状态 ── */

  /* ── 客户端 / Agent 认领（v6.5 存留：认领流；Agent 卡渲染已随宿主退役） ──
   * 数据源 GET /api/agent-stats；5min TTL + inflight guard；不随 3s snapshot。
   * 认领：POST /api/agents（adminHeaders）。 */
  var _AGENT_TTL = 300000;        // 5min——四卡统一口径（fetch + 重绘均 5min，图不闪）
  var _agentCache = null, _agentLast = 0, _agentInflight = false;
  var _agentCfg = { gran: 'hour', scope: 'all' };
  var _claimSample = '';


  // 引擎指标节流（避免每 3s 轮询都打 /api/engine_metrics）
  var _engineCache = null;
  var _engineModel = null;
  var _lastEngineFetch = 0;
  var _engineInflight = new Set(); // 模型间各自跟踪在途请求，不相互清除。
  var ENGINE_TTL = 15000;        // 15s


  /* ── 小工具 ── */
  function escHtml(s) {
    if (s == null) return '';
    return String(s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function shortName(m) {
    if (!m) return '—';
    return String(m).split('/').pop();
  }

  /* A2 修复轮：monitor 内容按六区分三个内容节（store VIEW_GROUPS 伪组）——
   log = 请求工作台（B2 起 requests.js 渲染，monitor 不再注册）；
   hist = 切换历史（请求页 switches 子页）；usage = 功耗/Token/Agent/延迟（用量页）；
   kpis = 引擎指标（模型页）。隐藏节不渲染、不拉数（cross-review Important 4）。 */
  function groupActive(g) {
    if (store && typeof store.isGroupActive === 'function') {
      return store.isGroupActive(g);
    }
    return true;   // 无视图组合能力（旧桩/降级）：保持旧「全渲染」兜底
  }
  function histActive() { return groupActive('tab-monitor.hist'); }
  function kpisActive() { return groupActive('tab-monitor.kpis'); }

  function kpiTile(label, val, tip) {
    return '<div class="kpi" title="' + escHtml(tip) + '">' +
      '<span class="kpi-label">' + escHtml(label) + '</span>' +
      '<span class="kpi-val mono">' + escHtml(val) + '</span>' +
    '</div>';
  }

  function drawKpis(data) {
    var el = $('monKpis');
    if (!el) return;
    if (!data) {
      el.innerHTML = '<div class="if-empty mon-kpi-empty">引擎指标暂不可用</div>';
      return;
    }
    // 休眠模型或无指标数据（running_batch 存在 = 引擎存活，即便 0 也不算休眠）
    if (data.sleep_state === 0 && data.kv_cache_usage_perc == null &&
        data.seq_length == null && data.throughput == null &&
        data.ttft_seconds == null && data.tpot_seconds == null &&
        data.running_batch == null) {
      el.innerHTML = '<div class="if-empty mon-kpi-empty">模型休眠中，无实时指标 — 到推理 TAB 唤醒</div>';
      return;
    }

    var kv = data.kv_cache_usage_perc;
    var batch = data.running_batch;        // live 在途并发（引擎实时 running 数，idle 时为 0）
    var maxBatch = data.max_batch;         // 引擎上限 max_concurrency / max_num_seqs
    var seq = data.seq_length;
    var tpot = data.tpot_seconds;
    var ttft = data.ttft_seconds;
    var thr = data.throughput;

    // v6.1: 新增 3 卡来自 request_log 聚合器（metrics_24h 随 3s 快照灌入 store，
    // 无需新端点）；键 = active 模型名（与 engine_metrics 同源），缺键/无数据 → "—"。
    // 与引擎 6 卡数据源解耦：引擎卡走 _engineCache TTL，新 3 卡随快照刷新。
    var m24 = (store.get('metrics_24h') || {}).models || {};
    var mm = m24[_engineModel] || {};
    var e2e = mm.e2e_tps_p50;      // E2E tok/s（P50）
    var rps = mm.rps;              // 24h 窗口请求速率
    var avgOut = mm.avg_out_len;   // 单请求平均输出长度

    // 单位统一：TPOT → ms（2 位小数）；TTFT → 秒 s（2 位小数）。
    // Batch Size = 引擎实时在途并发请求数（live running gauge，idle 时为 0；上限 max_batch），
    // 非累计完成数。KV / Batch / Throughput 均取自引擎 /metrics（经 VllmMetricsCollector）。
    el.innerHTML =
      '<div class="mon-kpi-grid">' +
        kpiTile('KV Cache', kv != null ? Number(kv).toFixed(1) + '%' : '—',
          'KV 缓存占用率（来自引擎 /metrics）') +
        kpiTile('Batch Size',
          batch != null ? (maxBatch ? batch + ' / ' + maxBatch : String(batch)) : '—',
          '在途并发请求数（live，引擎实时 running 数；上限 max_concurrency）') +
        kpiTile('Seq Length', seq != null ? UI.fmtNum(seq) : '—',
          '平均请求序列长度（prompt + generation tokens）') +
        kpiTile('TPOT', tpot && tpot.mean != null ? (tpot.mean * 1000).toFixed(2) + 'ms' : '—',
          'Time Per Output Token — 每输出 token 生成耗时（ms，保留 2 位）') +
        kpiTile('TTFT', ttft && ttft.mean != null ? ttft.mean.toFixed(2) + 's' : '—',
          'Time To First Token — 首 token 延迟（秒，保留 2 位）') +
        kpiTile('Throughput', thr != null ? UI.fmtNum(Math.round(thr)) + ' tok/s' : '—',
          'EMA 平滑吞吐（tokens/s）') +
        kpiTile('E2E tok/s', e2e != null ? Number(e2e).toFixed(1) : '—',
          '端到端速率 P50 = 输出 tokens ÷ 请求总时长（24h 窗口；不依赖 TTFT，流式/非流式通用）') +
        kpiTile('Req Rate', rps != null ? Number(rps).toFixed(4) + ' req/s' : '—',
          '请求速率 RPS = 24h 窗口请求数 ÷ 窗口秒数') +
        kpiTile('Avg Out Len', avgOut != null ? UI.fmtNum(avgOut) + ' tok' : '—',
          '单请求平均输出长度（tokens，24h 窗口）') +
      '</div>';
  }

  function activeKpiModel() {
    return (store.get('active_services') || [])[0];
  }

  function renderKpis() {
    var el = $('monKpis');
    if (!el) return;
    var model = activeKpiModel();
    var mLabel = $('monKpiModel');
    // 能力包托管模型内部名是 pack-* —— 卡头显示有效路由名（served_name）
    var disp = model;
    if (model) {
      var ms = store.get('models') || [];
      for (var mi = 0; mi < ms.length; mi++) {
        if (ms[mi] && ms[mi].name === model && ms[mi].served_name) { disp = ms[mi].served_name; break; }
      }
    }
    if (mLabel) mLabel.textContent = model ? shortName(disp) : '';
    if (!model) {
      _engineCache = null;
      _engineModel = null;
      el.innerHTML = '<div class="if-empty mon-kpi-empty">无活跃模型 · 模型页启动</div>';
      return;
    }

    if (_engineModel === model && _engineCache && Date.now() - _lastEngineFetch < ENGINE_TTL) {
      drawKpis(_engineCache);
      return;
    }

    if (_engineInflight.has(model)) return;
    _engineInflight.add(model);
    UI.skeleton(el, 3);
    // GET only — no method specified = GET (read-only constraint)
    fetch('/api/engine_metrics?model=' + encodeURIComponent(model), {
      cache: 'no-store',
    })
      .then(function (res) {
        if (!res.ok) throw new Error('HTTP ' + res.status);
        return res.json();
      })
      .then(function (data) {
        if (activeKpiModel() !== model) return;
        _engineCache = data;
        _engineModel = model;
        _lastEngineFetch = Date.now();
        if (kpisActive()) drawKpis(data);
      })
      .catch(function () {
        if (activeKpiModel() === model && kpisActive()) drawKpis(null);
      })
      .finally(function () { _engineInflight.delete(model); });
  }

  /* ── 5. 请求日志表（B2 移除：请求工作台接管 → requests.js + /api/request_log
   *       window 模式。快照内 request_log 字段保留但不再有消费方。） ── */

  /* ── 6. 切换历史表 ── */
  function renderHistTable() {
    var el = $('monHistTable');
    if (!el) return;
    var hist = store.get('history') || [];
    if (!hist.length) {
      el.innerHTML = '<div class="if-empty">暂无切换历史 — 切换模型后在此记录</div>';
      return;
    }
    var rows = '';
    for (var i = 0; i < hist.length; i++) {
      var h = hist[i] || {};
      // history.timestamp 来自 SQLite CURRENT_TIMESTAMP 字符串（'YYYY-MM-DD HH:MM:SS'），
      // 非 epoch 数字 → 不能 *1000（NaN→Invalid Date）。兼容两种格式。
      var ts = h.timestamp
        ? new Date(typeof h.timestamp === 'number' ? h.timestamp * 1000 : h.timestamp)
            .toLocaleString('zh-CN',
              { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
        : '—';
      var from = shortName(h.from);
      var to = shortName(h.to);
      var dur = h.duration != null ? UI.fmtDur(h.duration) : '—';
      var st = h.status || '';
      var stCls = st === 'ok' ? 'ok' : (st === 'error' || st === 'fail' ? 'crit' : 'info');
      rows += '<tr>' +
        '<td class="mono">' + escHtml(ts) + '</td>' +
        '<td>' + escHtml(from) + '</td>' +
        '<td>' + escHtml(to) + '</td>' +
        '<td class="mono">' + escHtml(dur) + '</td>' +
        '<td>' + (st ? '<span class="badge ' + stCls + '">' + escHtml(st) + '</span>' : '—') + '</td>' +
      '</tr>';
    }
    el.innerHTML =
      '<div class="cp-table-wrap">' +
      '<table class="if-table mon-tbl">' +
        '<thead><tr><th>时间</th><th>From</th><th>To</th><th>耗时</th><th>状态</th></tr></thead>' +
        '<tbody>' + rows + '</tbody>' +
      '</table>' +
      '</div>';
  }

  /* ── 7. （v6.4 删除：费用概览卡）──
   * 滚动 24h 费用无参考价值（用户 2026-09-25 拍板删除）。费用改由 Token 双卡的
   * 云端「累计费用 ¥」折线覆盖（随粒度：小时=24h / 天=30d / 周=90d，可看趋势）。
   * 本地无价格（只花电费，已在 功耗/电费 卡）。 */

  /* ── 客户端 / Agent 用量卡函数（v6.5，布局 A：图左表右） ── */
  function getAgentStats(done) {
    // 热缓存 → 数据没变，跳过重绘；done 回调供认领弹窗按需取数（I3：
    // 旧卡退役后不再随 tab 轮询预取，但认领样本 UA 仍依赖本响应）。
    var fin = function () { if (typeof done === 'function') done(); };
    if (_agentCache && Date.now() - _agentLast < _AGENT_TTL) { fin(); return; }
    if (_agentInflight) {
      // 在途：落地后再回调（不并发重复请求）
      if (typeof done === 'function') {
        setTimeout(function () { getAgentStats(done); }, 150);
      }
      return;
    }
    _agentInflight = true;
    fetch('/api/agent-stats?granularity=' + _agentCfg.gran + '&scope=' + _agentCfg.scope,
          { cache: 'no-store' })
      .then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(function (d) { _agentCache = d; _agentLast = Date.now(); })
      .catch(function (e) { console.warn('[monitor] /api/agent-stats failed:', e); })
      .then(function () { _agentInflight = false; fin(); });
  }

  function _agentPatternFromUA(ua) {
    ua = ua || '';
    var pre = (ua.match(/^[A-Za-z0-9]+/) || [''])[0];
    return pre ? ('^' + pre) : '.*';
  }

  function bindAgentEvents() {
    document.addEventListener('click', function (ev) {
      var btn = ev.target.closest ? ev.target.closest('[data-claim], [data-claim-ua]') : null;
      if (!btn) return;
      ev.preventDefault();
      if (btn.hasAttribute('data-claim-ua')) { openClaimModal(btn.getAttribute('data-claim-ua')); return; }
      if (btn.hasAttribute('data-claim')) {
        // data-claim 带 agent id（observed 残留如 smoke-tmp）或 'unknown'。
        // 取 unassigned 首个 UA 预填；observed 残留无 unassigned 条目时用 agent id 当样本。
        // I3：旧卡退役后无 tab 预取——缓存缺失时先按需取一次再开弹窗
        //（空样本会使 pattern 预填 `.*`，绝不能这样开认领）
        var claimAgent = btn.getAttribute('data-claim') || 'unknown';
        var open = function () {
          var sampleUa = (_agentCache && _agentCache.unassigned && _agentCache.unassigned[0])
            ? _agentCache.unassigned[0].ua : '';
          if (!sampleUa && claimAgent !== 'unknown') sampleUa = claimAgent;
          if (!sampleUa) {
            // 无真样本时绝不能开弹窗：pattern 会预填 `.*`（命中一切 UA），
            // 保存即创建 match-all 规则。agent-stats 失败或窗口内无未识别
            // 记录（如 7d/30d 报告 vs hour 粒度 unassigned）都走这里。
            if (UI && typeof UI.toast === 'function') {
              UI.toast('暂无可认领样本（未识别记录不在当前统计窗口），请稍后重试', 'error');
            }
            return;
          }
          openClaimModal(sampleUa);
        };
        if (_agentCache) { open(); return; }
        getAgentStats(open);
        return;
      }
    });
  }

  function openClaimModal(ua) {
    _claimSample = ua || '';
    var rid = _agentPatternFromUA(_claimSample);
    var base = (rid.length > 1 ? rid.slice(1) : 'agent').toLowerCase()
        .replace(/[^a-z0-9-]+/g, '-').replace(/^-+|-+$/g, '') || 'agent';
    // 归入已有 Agent 的候选列表（排除 unknown）
    var opts = '';
    if (_agentCache && _agentCache.totals) {
      for (var i = 0; i < _agentCache.totals.length; i++) {
        var t = _agentCache.totals[i];
        if (t.agent === 'unknown') continue;
        if (t.source === 'observed') continue;  // 无 def 的历史残留，不可归入
        opts += '<option value="' + escHtml(t.agent) + '">' + escHtml(t.name) + '</option>';
      }
    }
    var holder = $('confirmModal');
    holder.innerHTML =
      '<div class="if-modal-backdrop">' +
        '<div class="if-modal" role="dialog" aria-modal="true">' +
          '<div class="if-modal-title" id="claimTitle">识别客户端</div>' +
          '<div class="if-modal-body if-agent-claim">' +
            '<div class="agent-claim-sample mono">样本: ' + escHtml(_claimSample || '—') + '</div>' +
            '<label>归属 <select id="claimMode">' +
              '<option value="new">新建独立 Agent</option>' +
              '<option value="alias"' + (opts ? '' : ' disabled') + '>归入已有 Agent（子工具）</option>' +
            '</select></label>' +
            '<div id="claimNewFields">' +
              '<label>名称 <input type="text" id="claimName" value="' + escHtml(base) + '" maxlength="40"></label>' +
              '<label>标识 id <input type="text" id="claimId" value="' + escHtml(base) + '" placeholder="小写字母数字连字符" pattern="[a-z0-9-]{1,64}"></label>' +
            '</div>' +
            '<div id="claimAliasFields" style="display:none">' +
              '<label>归入 <select id="claimParent">' + opts + '</select></label>' +
              '<div class="agent-claim-hint">该 UA 将作为子工具归入选定 Agent，命中即计入其用量。</div>' +
            '</div>' +
            '<label>匹配来源 <select id="claimHeader">' +
              '<option value="user-agent">User-Agent</option>' +
              '<option value="x-app">x-app</option></select></label>' +
            '<label>匹配规则 <input type="text" id="claimPattern" value="' + escHtml(rid) + '"></label>' +
            '<div class="agent-claim-preview" id="claimPreview"></div>' +
          '</div>' +
          '<div class="if-modal-actions">' +
            '<button type="button" class="btn btn-sec" id="claimCancel">取消</button>' +
            '<button type="button" class="btn btn-pri" id="claimSave">创建并生效</button>' +
          '</div>' +
        '</div>' +
      '</div>';
    holder.style.display = 'block';
    bindClaimEvents();
    updateClaimPreview();
  }

  function updateClaimPreview() {
    var pat = $('claimPattern'), pre = $('claimPreview');
    if (!pat || !pre) return;
    var msg, ok = false;
    try {
      ok = new RegExp(pat.value).test(_claimSample || '');
      msg = '实时预览: 「' + (_claimSample || '—') + '」 ' + (ok ? '→ ✓ 命中' : '→ ✗ 不命中');
    } catch (e) { msg = '实时预览: regex 无法编译'; }
    pre.textContent = msg;
    pre.style.color = ok ? 'var(--ok)' : 'var(--crit)';
  }

  function bindClaimEvents() {
    var c = $('claimCancel'), s = $('claimSave');
    if (c) c.addEventListener('click', closeClaimModal);
    if (s) s.addEventListener('click', submitClaim);
    var pat = $('claimPattern');
    if (pat) pat.addEventListener('input', updateClaimPreview);
    // 归属模式切换：新建 vs 归入已有（alias）
    var mode = $('claimMode');
    if (mode) mode.addEventListener('change', function () {
      var isAlias = mode.value === 'alias';
      var nf = $('claimNewFields'), af = $('claimAliasFields');
      var title = $('claimTitle'), save = $('claimSave');
      if (nf) nf.style.display = isAlias ? 'none' : '';
      if (af) af.style.display = isAlias ? '' : 'none';
      if (title) title.textContent = isAlias ? '归入已有 Agent' : '识别为新 Agent';
      if (save) save.textContent = isAlias ? '归入并生效' : '创建并生效';
    });
    var idInput = $('claimId');
    if (idInput) idInput.addEventListener('input', function () { idInput.dataset.touched = '1'; });
    var nameInput = $('claimName');
    if (nameInput) nameInput.addEventListener('input', function () {
      var ipt = $('claimId');
      if (ipt && !ipt.dataset.touched) {
        ipt.value = nameInput.value.toLowerCase()
          .replace(/[^a-z0-9-]+/g, '-').replace(/^-+|-+$/g, '') || 'agent';
      }
    });
  }

  function closeClaimModal() {
    var holder = $('confirmModal');
    if (holder) { holder.innerHTML = ''; holder.style.display = 'none'; }
    _claimSample = '';
  }

  function submitClaim() {
    var header = $('claimHeader').value, pattern = $('claimPattern').value;
    var mode = $('claimMode');
    var isAlias = mode && mode.value === 'alias';
    var body;
    if (isAlias) {
      var parent = $('claimParent').value;
      body = { parent_id: parent, header: header, pattern: pattern };
    } else {
      body = { id: $('claimId').value, name: $('claimName').value,
               header: header, pattern: pattern, color: '#94a3b8' };
    }
    fetch('/api/agents', {
      method: 'POST',
      headers: Object.assign({ 'Content-Type': 'application/json' }, UI.adminHeaders()),
      body: JSON.stringify(body),
    })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        if (!res.ok) { UI.toast(res.d.error || '认领失败', 'error'); return; }
        // 后端已在响应前完成 reclassify（handler._handle_post_agents），
        // 这里立即 _agentCache=null 刷新读到的是重分类后的新数据，
        // 不会被 _AGENT_TTL(5min) 锁住旧面板。toast 带回重分类行数作反馈。
        var re = res.d.reclassified;
        var extra = (typeof re === 'number' && re > 0) ? ('，重分类 ' + re + ' 行') : '';
        UI.toast(isAlias ? ('已归入 ' + body.parent_id + '，热重载已生效' + extra)
                        : ('已创建 Agent ' + body.id + '，热重载已生效' + extra), 'ok');
        closeClaimModal();
        _agentCache = null; getAgentStats();
        // D2：用量页（usage.js）订阅此事件重取报告（裁决见 ledger——
        // 2 行增量，无监听者时为 no-op）
        try { window.dispatchEvent(new CustomEvent('iff-agents-changed')); }
        catch (e) { /* 旧环境无 CustomEvent 降级 */ }
      });
  }

  /* A2 修复轮：按内容节注册（store.forceRefresh 迭代 activeGroups 的伪组键）。
   * B2：tab-monitor.log 归请求工作台（requests.js 注册）；monitor 只留 hist。 */
  window.tabRenderers['tab-monitor.hist'] = renderHistTable;
  /* 用量页渲染注册归 usage.js（D2 整页换新；I3：旧卡函数不再代持） */
  window.tabRenderers['tab-monitor.kpis'] = renderKpis;

  /* ── 订阅：sync_meta → 仅 monitor tab 活跃时刷新 ──
   * 功耗采样在服务端（PowerSampler 60s，页面关着历史也连续），前端零积累——
   * 不再有 GPU ring buffer 采样 push。 */
  store.on('sync_meta', function () {
    if (histActive()) renderHistTable();
    if (kpisActive()) renderKpis();
    // 用量页无轮询（D2 契约）：数据刷新入口 = usage.js 激活/切窗/全局刷新
  });

  store.on('tab_active', function () {
    // 进入视图/换子页：按可见内容节立即渲染（charts 可能需要 init）
    if (histActive()) renderHistTable();
    // 用量页由 usage.js 自身订阅 tab_active 取数（I3：此处不再预取旧卡数据）
    if (kpisActive()) renderKpis();
  });

  bindAgentEvents();
})();

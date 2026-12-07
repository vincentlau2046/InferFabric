/* InferFabric Console — Cloud TAB (v2.1, 模型策展)
 * 预设厂商网格（9 项，点击展开内联 API Key 表单）+ Provider 表
 * （行内 测试/发现/模型/删除，模型 = 行下内联策展面板）
 * + 手动配置表单。
 * E2-B2：可路由模型清单迁模型页·云端模型组（cloudRenderModels 按厂商分组渲染，
 * 数据源不变；本页只管"连接"，模型页只管"模型"）。
 *
 * 策展语义（v6.1 Phase 1 白名单制；L2b 能力打标）：
 *   - 发现候选 = 上游 /models 快照，默认不勾、不路由 → 注销不路由
 *   - 勾选 = 可路由；取消 = 隐藏；手填 = 新增（恒可路由）
 *   - 能力打标（视觉/工具）：上游 /models 不提供能力元数据，人工声明写
 *     model_specs → 注册表 → catalog features，池模态路由据此选路。
 *     添加时勾选、行内 chips 点击切换；未入注册表的候选不给打标入口
 *     （打标即声明，会让模型恒可路由）
 *   - 操作即生效：勾选/移除/添加/打标即时 POST，无「保存」按钮
 *
 * 数据源（全部 /admin/cloud/*，UI.adminHeaders()）：
 *   - GET    /admin/cloud/presets    — {presets:[…]}
 *   - GET    /admin/cloud/providers  — {providers:[{name,enabled,openai_base,anthropic_base,
 *            discovery_enabled,discovery_interval,enabled_models,
 *            model_specs:[{id,manual,supports_vision,supports_tools}],
 *            routable_caps:{<mid>:{supports_vision,supports_tools}},
 *            candidates,routable_count,key_env_var,key_env_set,preset_id}], models:[…],
 *            total_cloud_models, last_discovery}
 *   - POST   /admin/cloud/providers  — 预设 {preset, api_key}；手动 {name, api_key, openai_base, anthropic_base}
 *   - POST   /admin/cloud/provider-models — {provider, action: enable|disable|add|remove|tag, model,
 *            supports_vision?, supports_tools?}
 *   - DELETE /admin/cloud/providers  — {name}
 *   - POST   /admin/cloud/test       — {url(base 去尾斜杠, 不拼 /models), api_key, protocol, probe_model?}
 *                                       → {status, pass, message, ...}（pass = 可添加门禁）
 *   - POST   /admin/cloud/provider-test — {provider, probe_model?}（用服务端已存 key 测已注册 provider）
 *   - POST   /admin/cloud/discover   — 全部 {}；单个 {provider}
 *   - POST   /admin/cloud/reload     — {}
 *
 * 设计纪律（R13 / spec §4.5 §7 / v2 token 延伸）：
 *   - 零 emoji；状态全部 SVG 图标 + 文本标签双编码，绝不单独用颜色
 *   - 数字等宽 tabular-nums；无 inline onclick；无自制伪 checkbox（原生控件）
 *   - 面板为行下内联展开（非模态）：curate 对象是高亮的 provider 行，上下文不丢
 *   - 空态给动作指路，不空悲叹
 *
 * 暴露：
 *   - window.tabRenderers['tab-cloud'] = renderCloud；window.renderCloud
 *   - window.doCloudAdd() / doCloudAddPreset() / doCloudTest(opts) / doCloudDiscover() / doCloudDelete() / doCloudReload()
 *       doCloudTest(opts)：opts={base,key,protocol,probeModel}，返回 Promise<{ok,pass,data,error}>
 *   - window.doCpmToggle() / doCpmAdd() / doCpmRemove() / doCpmRefresh() / doCpmTag()
 */
(function () {
  'use strict';

  var UI = window.UI;
  var store = window.store;
  if (!UI || !store) {
    console.warn('[cloud] UI/store not ready — deferring');
    return;
  }

  var $ = function (id) { return document.getElementById(id); };

  // #73: 复制调用名 —— writeText 的 promise 结果必须消费（成功/失败 toast
  // 由结果驱动，旧形态先 toast 成功再丢弃 promise）；clipboard API 不可用
  // （局域网 http 非安全上下文）走 execCommand 回退，仍失败给失败提示。
  function legacyCopyText(text) {
    try {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      var ok = document.execCommand('copy');
      document.body.removeChild(ta);
      return ok;
    } catch (e) {
      return false;
    }
  }

  function copyTextToClipboard(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).then(
        function () { return true; },
        function () { return legacyCopyText(text); });
    }
    return Promise.resolve(legacyCopyText(text));
  }

  var _presets = [];          // 预设缓存（GET /admin/cloud/presets）
  var _selectedPreset = null; // 当前选中预设
  var _providers = [];        // provider 缓存（行内 测试 需查 openai_base）
  var _openProvider = null;   // 当前展开策展面板的 provider 名（一次只开一个）
  var _manualTestOk = false;  // 手动表单测试通过门禁（R1/R2：通过才放行"添加"）
  var _presetTestOk = false;  // 预设表单测试通过门禁
  // R3：发现后自动展开策展面板。'first' = 首个有候选的 provider；provider 名 = 该行有候选才展开。
  // 由刷新后的候选数据判定（发现响应的 cloud_models 是可路由注册表计数，≠ 候选数，不能作门控）。
  var _autoOpen = null;
  // 行内"测试"列状态（R4）：provider 名 → {pass, warn, ts, msg}；sessionStorage 持久化（刷新不丢）
  var _testStatus = (function () {
    try { var s = sessionStorage.getItem('iff.cloud.teststatus'); return s ? JSON.parse(s) : {}; }
    catch (e) { return {}; }
  })();
  function saveTestStatus() {
    try { sessionStorage.setItem('iff.cloud.teststatus', JSON.stringify(_testStatus)); } catch (e) {}
  }
  function fmtTime(ts) {
    var d = new Date(ts), p = function (n) { return (n < 10 ? '0' : '') + n; };
    return p(d.getHours()) + ':' + p(d.getMinutes());
  }

  /* ── XSS-safe 转义（与 inference.js escHtml 一致） ── */
  function esc(s) {
    if (s == null) return '';
    return String(s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  /* ── 预设 monogram（R13：icon 字段是 emoji 不渲染；
   *    拉丁名取前 2 字符大写，CJK 名取首字符） ── */
  function monogram(displayName) {
    var n = String(displayName || '').trim();
    if (!n) return '·';
    if (n.charCodeAt(0) < 128) return n.slice(0, 2).toUpperCase();
    return n.charAt(0);
  }

  function icon(name) { return UI.icon(name, 12); }

  /* ── 按钮 busy 态（provider 行按钮按 data-provider 精确定位） ──
   *   provider 为用户输入（手动 provider 名），不得拼进 CSS 选择器——
   *   名字含 " / [ / \ 会使 querySelectorAll 抛错（review fix#1）。
   *   改为按 data-action 取候选（action 为代码内固定字面量，安全），
   *   再 getAttribute 比较 data-provider，彻底避免注入。 */
  function setBtnBusy(action, busy, provider) {
    var els = document.querySelectorAll('[data-action="' + action + '"]');
    for (var i = 0; i < els.length; i++) {
      if (provider && els[i].getAttribute('data-provider') !== provider) continue;
      els[i].disabled = busy;
    }
  }

  /* ══ 预设：GET /admin/cloud/presets → #presetGrid ══ */
  async function cloudLoadPresets() {
    var grid = $('presetGrid');
    if (!grid) return;
    // 首次加载（无缓存）→ skeleton（spec §5 全 TAB 骨架；重取不闪）
    if (!_presets.length) UI.skeleton(grid, 3);
    try {
      var res = await fetch('/admin/cloud/presets', { headers: UI.adminHeaders() });
      var d = null;
      try { d = await res.json(); } catch (_) {}
      if (!res.ok || !d || d.error) {
        grid.innerHTML = '<div class="if-empty">加载失败 · ' +
          esc((d && d.error) || ('HTTP ' + res.status)) + '</div>';
        return;
      }
      _presets = d.presets || [];
      if (!_presets.length) {
        grid.innerHTML = '<div class="if-empty">无预设 — 用下方手动配置添加 Provider</div>';
        return;
      }
      var html = '';
      _presets.forEach(function (p) {
        // R13：预设的 icon 字段是 emoji，不渲染 → 文本 monogram 徽章
        var proto = [];
        if (p.openai_base) proto.push('OpenAI');
        if (p.anthropic_base) proto.push('Anthropic');
        var meta = proto.join(' · ');
        if (p.model_count != null) meta += (meta ? ' · ' : '') + p.model_count + ' 模型';
        var sel = _selectedPreset && _selectedPreset.id === p.id;
        html +=
          '<div class="cp-preset' + (sel ? ' selected' : '') + '" role="button" tabindex="0" ' +
            'aria-pressed="' + (sel ? 'true' : 'false') + '" ' +
            'data-action="preset-select" data-preset="' + esc(p.id) + '">' +
            '<span class="cp-mono" aria-hidden="true">' + esc(monogram(p.display_name)) + '</span>' +
            '<span class="cp-preset-body">' +
              '<span class="cp-preset-name">' + esc(p.display_name) + '</span>' +
              '<span class="cp-preset-meta">' + esc(meta) + '</span>' +
            '</span>' +
          '</div>';
      });
      grid.innerHTML = html;
    } catch (e) {
      grid.innerHTML = '<div class="if-empty">加载失败 · ' + esc(e.message || e) + '</div>';
    }
  }

  function cloudSelectPreset(id) {
    var p = null;
    for (var i = 0; i < _presets.length; i++) {
      if (_presets[i].id === id) { p = _presets[i]; break; }
    }
    if (!p) return;
    _selectedPreset = p;
    var grid = $('presetGrid');
    if (grid) {
      grid.querySelectorAll('.cp-preset').forEach(function (c) {
        var isSel = c.getAttribute('data-preset') === id;
        c.classList.toggle('selected', isSel);
        c.setAttribute('aria-pressed', isSel ? 'true' : 'false');
      });
    }
    var form = $('presetForm');
    if (form) form.style.display = '';
    var label = $('presetSelected');
    if (label) label.textContent = p.display_name || p.id;
    var key = $('cpPresetApiKey');
    if (key) { key.value = ''; key.focus(); }
    var hint = $('presetEnvHint');
    if (hint) {
      var env = p.env_var || ('IFF_' + String(p.id).toUpperCase().replace(/-/g, '_') + '_KEY');
      hint.textContent = 'Key 将存为 ' + env + '，写入 ~/.inferfabric/secrets.env';
    }
    // 换预设 = 未测试：重置门禁 + 结果条
    _presetTestOk = false;
    setBtnBusy('preset-add', true);
    resetTestResult('cpPresetTestResult', '先点「测试」验证 Key 与连接，通过后方可添加');
  }

  function cloudDeselectPreset() {
    _selectedPreset = null;
    var grid = $('presetGrid');
    if (grid) {
      grid.querySelectorAll('.cp-preset').forEach(function (c) {
        c.classList.remove('selected');
        c.setAttribute('aria-pressed', 'false');
      });
    }
    var form = $('presetForm');
    if (form) form.style.display = 'none';
    _presetTestOk = false;
    setBtnBusy('preset-add', true);
    resetTestResult('cpPresetTestResult', '先点「测试」验证 Key 与连接，通过后方可添加');
  }

  /* ══ 预设添加：POST /admin/cloud/providers {preset, api_key} ══ */
  window.doCloudAddPreset = async function () {
    if (!_selectedPreset) { UI.toast('请先选择预设', 'error'); return; }
    var keyEl = $('cpPresetApiKey');
    var apiKey = keyEl ? keyEl.value.trim() : '';
    if (!apiKey) {
      UI.toast('请填写 API Key', 'error');
      if (keyEl) keyEl.focus();
      return;
    }
    if (!_presetTestOk) {
      UI.toast('请先点「测试」验证连接与 Key，通过后方可添加', 'error');
      return;
    }
    var preset = _selectedPreset;
    try {
      var res = await fetch('/admin/cloud/providers', {
        method: 'POST',
        headers: UI.adminHeaders(),
        body: JSON.stringify({ preset: preset.id, api_key: apiKey }),
      });
      var d = null;
      try { d = await res.json(); } catch (_) {}
      if (!res.ok || !d || d.error) {
        UI.toast((d && d.error) || ('添加失败 · HTTP ' + res.status), 'error');
        return;
      }
      UI.toast('Provider ' + (preset.display_name || preset.id) + ' 已添加', 'success');
      if (preset.discovery) {
        // doCloudDiscover 内部 finally 会刷新 Provider 表（无论发现成败，review fix#2）
        await window.doCloudDiscover(preset.id);
      } else {
        await cloudLoadProviders();
      }
      cloudDeselectPreset();
    } catch (e) {
      UI.toast('添加失败: ' + (e.message || e), 'error');
    }
  };

  /* ── Provider 表加载骨架（UI.skeleton 同款 .skeleton/.skeleton-row，逐行占位；
   *    与 anomaly.js showSkeleton 同模式：detached div 生成后取 innerHTML 入 <tr>） ── */
  function providerSkeleton() {
    var tbody = $('provTbody');
    if (!tbody) return;
    var html = '';
    for (var i = 0; i < 3; i++) {
      var cell = document.createElement('div');
      UI.skeleton(cell, 1);
      html += '<tr class="cp-skel"><td colspan="7">' + cell.innerHTML + '</td></tr>';
    }
    tbody.innerHTML = html;
  }

  /* ══ Provider 表：GET /admin/cloud/providers → #provTable + #cloudModels ══ */
  function providerRow(p) {
    var stOn = !!p.enabled;
    // 状态：SVG 图标 + 文本标签双编码（spec §7：不得仅用颜色）
    var stHtml = stOn
      ? '<span class="cp-st on">' + icon('check') + '已启用</span>'
      : '<span class="cp-st off">' + icon('xmark') + '已禁用</span>';
    var oi = !!p.openai_base;
    var ai = !!p.anthropic_base;
    var protoHtml =
      '<span class="cp-chips">' +
        '<span class="cp-chip ' + (oi ? 'on' : 'off') + '">' + icon(oi ? 'check' : 'xmark') + 'OpenAI</span>' +
        '<span class="cp-chip ' + (ai ? 'on' : 'off') + '">' + icon(ai ? 'check' : 'xmark') + 'Anthropic</span>' +
      '</span>';
    // 可路由数 + 候选/发现状态（数字等宽 tabular-nums）
    var sub = p.discovery_enabled
      ? '<span class="cp-sub">候选 ' + UI.fmtNum((p.candidates || []).length) + '</span>'
      : '<span class="cp-sub">发现关闭</span>';
    var countHtml =
      '<div class="cp-cell"><span class="cp-num mono">' + UI.fmtNum(p.routable_count || 0) + '</span>' +
      sub + '</div>';
    // Key 状态：icon + 已设置/未设置 + 变量名
    var keyOn = !!p.key_env_set;
    var keyHtml =
      '<div class="cp-cell">' +
        '<span class="cp-key ' + (keyOn ? 'on' : 'off') + '">' + icon('key') + (keyOn ? '已设置' : '未设置') + '</span>' +
        (p.key_env_var ? '<span class="cp-sub">' + esc(p.key_env_var) + '</span>' : '') +
      '</div>';
    var nameAttr = esc(p.name);
    // "测试"列（R4）：读 _testStatus；未测试(灰点) / 通过(check+时间) / 警告(alert) / 失败(xmark+短msg)
    var tst = _testStatus[p.name];
    var testHtml;
    if (!tst) {
      testHtml = '<div class="cp-cell"><span class="cp-test untested">· 未测试</span></div>';
    } else if (tst.warn) {
      testHtml = '<div class="cp-cell"><span class="cp-test warn">' + icon('alert') + '警告</span>' +
        (tst.msg ? '<span class="cp-sub">' + esc(tst.msg) + '</span>' : '') +
        (tst.ts ? '<span class="cp-sub">' + fmtTime(tst.ts) + '</span>' : '') + '</div>';
    } else if (tst.pass) {
      testHtml = '<div class="cp-cell"><span class="cp-test ok">' + icon('check') + '通过</span>' +
        (tst.ts ? '<span class="cp-sub">' + fmtTime(tst.ts) + '</span>' : '') + '</div>';
    } else {
      testHtml = '<div class="cp-cell"><span class="cp-test fail">' + icon('xmark') + '失败</span>' +
        (tst.msg ? '<span class="cp-sub">' + esc(tst.msg) + '</span>' : '') +
        (tst.ts ? '<span class="cp-sub">' + fmtTime(tst.ts) + '</span>' : '') + '</div>';
    }
    var canTest = !!(p.openai_base || p.anthropic_base);
    var isOpen = _openProvider === p.name;
    var modelsBtn =
      '<button type="button" class="btn btn-sec btn-sm" data-action="provider-models" data-provider="' + nameAttr + '"' +
        ' aria-controls="cpModelPanel" aria-expanded="' + (isOpen ? 'true' : 'false') + '">模型</button>';
    var opsHtml =
      '<div class="cp-ops">' +
        '<button type="button" class="btn btn-sec btn-sm" data-action="provider-test" data-provider="' + nameAttr + '"' +
          (canTest ? '' : ' disabled title="该 Provider 无 Base URL"') + '>测试</button>' +
        '<button type="button" class="btn btn-sec btn-sm" data-action="provider-discover" data-provider="' + nameAttr + '">发现</button>' +
        modelsBtn +
        '<button type="button" class="btn btn-sec btn-sm" data-action="provider-edit" data-provider="' + nameAttr + '">编辑</button>' +
        '<button type="button" class="btn btn-danger btn-sm" data-action="provider-delete" data-provider="' + nameAttr + '">删除</button>' +
      '</div>';
    return '<tr>' +
      '<td><div class="cp-cell">' +
        '<span class="cp-name-txt">' + esc(p.name) + '</span>' +
        (p.display_name ? '<span class="cp-sub">' + esc(p.display_name) + '</span>' : '') +
        (p.preset_id ? '<span class="cp-sub">预设 ' + esc(p.preset_id) + '</span>' : '') +
      '</div></td>' +
      '<td>' + stHtml + '</td>' +
      '<td>' + protoHtml + '</td>' +
      '<td class="num">' + countHtml + '</td>' +
      '<td>' + keyHtml + '</td>' +
      '<td>' + testHtml + '</td>' +
      '<td>' + opsHtml + '</td>' +
      '</tr>';
  }

  async function cloudLoadProviders() {
    var tbody = $('provTbody');
    if (!tbody) return;
    function fail(msg) {
      tbody.innerHTML = '<tr class="cp-row-loading"><td colspan="7">' +
        '<div class="if-empty">加载失败 · ' + esc(msg) + '</div></td></tr>';
      // 刷新失败：表格外的策展面板不得带着旧清单继续可写（勾选/打标/移除
      // 都会基于过期数据发 POST）。收起并清空，下一次成功刷新后可再展开。
      _openProvider = null;
      renderOpenModelPanel();
    }
    // 首次加载（无缓存）→ skeleton（spec §5 全 TAB 骨架；重取不闪）
    if (!_providers.length) providerSkeleton();
    try {
      var res = await fetch('/admin/cloud/providers', { headers: UI.adminHeaders() });
      var d = null;
      try { d = await res.json(); } catch (_) {}
      if (!res.ok || !d || d.error) {
        fail((d && d.error) || ('HTTP ' + res.status));
        return;
      }
      _providers = d.providers || [];
      // R3：发现后自动展开策展面板——按刷新后的候选数据判定（"发现全部"不再是死胡同）
      if (_autoOpen) {
        var _openTarget = null;
        if (_autoOpen === 'first') {
          for (var i = 0; i < _providers.length; i++) {
            if ((_providers[i].candidates || []).length > 0) { _openTarget = _providers[i].name; break; }
          }
        } else {
          for (var j = 0; j < _providers.length; j++) {
            if (_providers[j].name === _autoOpen && (_providers[j].candidates || []).length > 0) {
              _openTarget = _providers[j].name; break;
            }
          }
        }
        if (_openTarget) _openProvider = _openTarget;
        _autoOpen = null;
      }
      ensureOpenProviderAlive();
      if (!_providers.length) {
        tbody.innerHTML = '<tr class="cp-row-loading"><td colspan="7">' +
          '<div class="if-empty">暂无 Provider — 使用预设或手动配置添加</div></td></tr>';
        _openProvider = null;
      } else {
        tbody.innerHTML = _providers.map(providerRow).join('');
      }
      renderOpenModelPanel();
      // E2-B2：已入池提示数据源（与 provider 数据同轮取；失败静默 → 空索引）
      try {
        var pres = await fetch('/admin/model-pools', { headers: UI.adminHeaders() });
        _cloudPoolIndex = pres.ok ? buildCloudPoolIndex(await pres.json()) : {};
      } catch (_pe) { _cloudPoolIndex = {}; }
      cloudRenderModels(d);
    } catch (e) {
      fail(e.message || e);
    }
  }

  /* [data-provider] 命中的 provider 不存在（已删除）时复位打开态 */
  function ensureOpenProviderAlive() {
    if (_openProvider &&
        !_providers.some(function (p) { return p.name === _openProvider; })) {
      _openProvider = null;
    }
  }

  function renderOpenModelPanel() {
    var host = $('cpModelPanel');
    if (!host) return;
    var p = _openProvider ? findProvider(_openProvider) : null;
    host.innerHTML = p ? renderModelPanel(p) : '';
    host.hidden = !p;
  }

  /* ══ 模型策展面板（表格外全宽，一次只开一个） ══
   * 三段：发现候选（checkbox 勾选=可路由）/ 已声明（spec 可移除）/ 添加模型。
   * footer 诚实注脚：未勾选的候选 → 显式 404 不兜底。 */
  function renderModelPanel(p) {
    var nameAttr = esc(p.name);
    var cands = p.candidates || [];
    var enabled = (p.enabled_models || []).slice();
    var enableSet = Object.create(null);
    enabled.forEach(function (m) { enableSet[m] = true; });
    var specs = p.model_specs || [];

    // ── PR2: 调用别名 —— 行内徽标 + 复制 + 入口（仅可路由行给）──
    var aliases = p.aliases || {};
    var aliasByModel = {};
    Object.keys(aliases).forEach(function (a) { aliasByModel[aliases[a]] = a; });
    function aliasEntry(mid) {
      var alias = aliasByModel[mid] || '';
      var badge = alias
        ? '<span class="cpm-alias-badge mono" title="调用别名 — 客户端 model 传此名精确命中该模型（目标不可用时不回退）">' + esc(alias) + '</span>' +
          '<button type="button" class="btn btn-sec btn-xs" data-action="cpm-alias-copy" data-alias="' + esc(alias) + '" title="复制调用名（客户端 model 字段值）">复制</button>'
        : '';
      return badge +
        '<button type="button" class="btn btn-sec btn-xs" data-action="cpm-alias" data-provider="' + nameAttr + '" data-model="' + esc(mid) + '" title="设置/修改/移除调用别名">别名</button>';
    }

    // ── 发现候选段 ──
    var candHtml = '';
    if (!p.discovery_enabled) {
      candHtml = '<div class="if-empty">该 Provider 发现已关闭 — 在上方「发现」手动拉取候选，或直接用右栏手填模型名</div>';
    } else if (!cands.length) {
      // 千帆类厂商无 /models 列表端点（404）→ 发现永远拉不到候选，不再让用户重复点「发现」
      candHtml = '<div class="if-empty">该厂商未提供 /models 列表（或上游未返回模型）— 在下方「已声明」添加模型名（恒可路由）</div>';
    } else {
      var rcaps = p.routable_caps || {};
      candHtml = cands.map(function (mid) {
        var checked = Object.prototype.hasOwnProperty.call(enableSet, mid);
        // 已入注册表（可路由）的候选才给打标入口 — 打标即声明（创建 spec，
        // 恒可路由），未勾选候选不给，避免「只是想标注」意外放行路由
        // provider 传原始名 — _capChip 内只 esc 一次（nameAttr 已 esc，
        // 再传会双转义，含 HTML 特殊字符的厂商名打标后变 AT&amp;T → 404）
        var capBtns = rcaps[mid] ? capChips(p.name, mid,
          rcaps[mid].supports_vision) : '';
        // 属性入口（M2-T4）：仅可路由候选 — 与打标入口同界（未路由候选不给）
        var attrsBtn = rcaps[mid]
          ? '<button type="button" class="btn btn-sec btn-xs" data-action="cpm-attrs"' +
            ' data-provider="' + nameAttr + '" data-model="' + esc(mid) + '"' +
            ' title="编辑模型属性（上下文 / 输出上限 / 价格 / 视觉声明）">属性</button>'
          : '';
        var aliasBtn = rcaps[mid] ? aliasEntry(mid) : '';
        return '<div class="cpm-item">' +
          '<label class="cpm-identity" data-action="cpm-toggle" data-provider="' + nameAttr + '" data-model="' + esc(mid) + '">' +
            '<input type="checkbox" class="cpm-check" ' + (checked ? 'checked' : '') + ' aria-label="' + esc(mid) + '">' +
            '<span class="cpm-id mono">' + esc(mid) + '</span>' +
          '</label>' +
          (capBtns || attrsBtn || aliasBtn ? '<div class="cpm-ops">' + capBtns + attrsBtn + aliasBtn + '</div>' : '') +
        '</div>';
      }).join('');
    }

    // ── 已声明段（spec：配置声明 / 手填） ──
    var specHtml = '';
    if (!specs.length) {
      specHtml = '<div class="if-empty">没有已声明模型 — 手动添加的模型名在这里列出，恒可路由</div>';
    } else {
      specHtml = specs.map(function (s) {
        var label = s.manual ? '手填' : '配置声明';
        return '<div class="cpm-item">' +
          '<span class="cpm-id mono">' + esc(s.id) + '</span>' +
          '<div class="cpm-ops">' +
            '<span class="cpm-src">' + label + '</span>' +
            capChips(p.name, s.id, s.supports_vision) +
            '<button type="button" class="btn btn-sec btn-xs" data-action="cpm-attrs" data-provider="' + nameAttr + '" data-model="' + esc(s.id) + '">属性</button>' +
            aliasEntry(s.id) +
            '<button type="button" class="btn btn-danger btn-xs" data-action="cpm-remove" data-provider="' + nameAttr + '" data-model="' + esc(s.id) + '">移除</button>' +
          '</div>' +
        '</div>';
      }).join('');
    }

    var refreshBtn = p.discovery_enabled
      ? '<button type="button" class="btn btn-sec btn-sm" data-action="cpm-refresh" data-provider="' + nameAttr + '">刷新发现</button>'
      : '';

    return '' +
      '<div class="cpm" data-provider="' + nameAttr + '">' +
        '<div class="cpm-hdr">' +
          '<span class="cpm-title" tabindex="-1">模型管理：' + nameAttr + '</span>' +
          '<span class="cpm-status">可路由 <b class="num">' + UI.fmtNum(p.routable_count || 0) + '</b>' +
            ' · 候选 <b class="num">' + UI.fmtNum(cands.length) + '</b></span>' +
          refreshBtn +
          '<button type="button" class="btn btn-sec btn-sm" data-action="provider-models" data-provider="' + nameAttr + '">关闭</button>' +
        '</div>' +
        '<div class="cpm-cols">' +
          '<section class="cpm-sec">' +
            '<div class="cpm-sec-hdr">发现候选 <span class="cpm-hint">勾选后可路由</span>' +
              availabilityChips(p) + '</div>' +
            '<div class="cpm-list">' + candHtml + '</div>' +
          '</section>' +
          '<section class="cpm-sec">' +
            '<div class="cpm-sec-hdr">已声明 <span class="cpm-hint">手动添加 / 预设模型，恒可路由</span></div>' +
            '<div class="cpm-list">' + specHtml + '</div>' +
            '<div class="cpm-add">' +
              '<input type="text" class="if-field-input mono cpm-add-input" placeholder="模型名，如 my-glm" ' +
                'autocomplete="off" spellcheck="false" data-action="cpm-add" data-provider="' + nameAttr + '" aria-label="添加模型名">' +
              '<label class="cpm-cap" title="声明该模型支持图像输入 — 7.9.0 视觉声明通道：点亮即带图请求可路由（可在模型管理中随时改）">' +
                '<input type="checkbox" class="cpm-cap-vision">视觉</label>' +
              '<button type="button" class="btn btn-pri btn-sm" data-action="cpm-add" data-provider="' + nameAttr + '">添加</button>' +
            '</div>' +
          '</section>' +
        '</div>' +
        '<div class="cpm-foot">路由只认「已启用」 — 未勾选的候选按未知模型返回 404，不静默兜底</div>' +
      '</div>';
  }

  // 能力打标 chips（候选/已声明行内，点击切换 → tag 动作）。
  // 按钮在 <label class="cpm-item"> 内：交互后代上的点击 label 不转发给
  // 关联 checkbox（HTML label 激活规则），勾选态不受影响。
  // 7.9.0：唯一能力 chip = 视觉声明（supports_tools chip 退役 — 字段保留
  // 格式兼容，不再有面板入口/路由语义）。点亮 = 声明该云模型能看图 →
  // 进池候选自动带视觉（catalog vision=true，带图请求可路由）；
  // 点灭 = 解除回未声明（该模型不接带图请求）。false（7.8.0 遗留显式
  // 排除）与 null 同态渲染 — .x 排除态随约束语义一起退役。
  var _CAP_LABELS = { supports_vision: '视觉' };

  function capChips(provider, mid, vision) {
    return '<span class="cpm-cap-chips">' +
      _capChip(provider, mid, 'supports_vision', vision) +
      '</span>';
  }

  function _capChip(provider, mid, cap, state) {
    var label = _CAP_LABELS[cap] || cap;
    var on = state === true;   // false（遗留）与 null 同态 = 未声明
    var cls = 'cpm-cap-chip' + (on ? ' on' : '');
    var title = on
      ? '已声明「' + label + '」— 该模型能看图，进池候选自动带视觉；点击解除（回未声明）'
      : '未声明视觉 — 该模型不接带图请求；点击声明「' + label + '」';
    return '<button type="button" class="' + cls +
      '" data-action="cpm-tag" data-provider="' + esc(provider) +
      '" data-model="' + esc(mid) + '" data-cap="' + cap +
      '" data-val="' + (on ? '1' : '0') + '" aria-pressed="' + (on ? 'true' : 'false') +
      '" title="' + title + '">' + label + '</button>';
  }

  // 协议可用徽标（面板行内用，OpenAI/Anthropic 双编码）
  function availabilityChips(p) {
    var oi = !!p.openai_base;
    var ai = !!p.anthropic_base;
    var chips = '';
    if (oi) chips += '<span class="cp-chip on">' + icon('check') + 'OpenAI</span>';
    if (ai) chips += '<span class="cp-chip on">' + icon('check') + 'Anthropic</span>';
    return chips ? '<span class="cp-chips cpm-chips">' + chips + '</span>' : '';
  }

  /* ══ 面板开关：provider-models 按钮 ══ */
  function cloudToggleModels(provider) {
    if (!provider || !findProvider(provider)) return;
    _openProvider = (_openProvider === provider) ? null : provider;
    renderOpenModelPanel();
    var tbody = $('provTbody');
    var controls = tbody ? tbody.querySelectorAll('[data-action="provider-models"]') : [];
    var trigger = null;
    for (var i = 0; i < controls.length; i++) {
      var key = controls[i].getAttribute('data-provider');
      controls[i].setAttribute('aria-expanded', key === _openProvider ? 'true' : 'false');
      if (key === provider) trigger = controls[i];
    }
    var panel = $('cpModelPanel');
    var dest = _openProvider ? panel && panel.querySelector('.cpm-title') : trigger;
    if (dest) dest.focus();
  }

  /* ══ 策展动作：POST /admin/cloud/provider-models ══ */
  async function callProviderModels(provider, action, model, extra) {
    var body = { provider: provider, action: action, model: model };
    if (extra) {
      Object.keys(extra).forEach(function (k) { body[k] = extra[k]; });
    }
    var res = await fetch('/admin/cloud/provider-models', {
      method: 'POST',
      headers: UI.adminHeaders(),
      body: JSON.stringify(body),
    });
    var d = null;
    try { d = await res.json(); } catch (_) {}
    return { ok: res.ok, data: d, status: res.status };
  }

  window.doCpmToggle = async function (provider, model, checked) {
    var action = checked ? 'enable' : 'disable';
    try {
      var r = await callProviderModels(provider, action, model);
      if (!r.ok || !r.data || r.data.error) {
        UI.toast((r.data && r.data.error) || ('操作失败 · HTTP ' + r.status), 'error');
        return;
      }
      UI.toast(checked ? model + ' 已加入可路由' : model + ' 已隐藏', 'success');
      await cloudLoadProviders();
    } catch (e) {
      UI.toast('操作失败: ' + (e.message || e), 'error');
    }
  };

  window.doCpmAdd = async function (provider, inputEl) {
    var model = (inputEl ? inputEl.value : '').trim();
    if (!model) { UI.toast('请填写模型名', 'error'); return; }
    // 添加时即声明能力（选择框）：只传勾选项 — 未勾 = 不写键
    // （未声明视觉 = 不接带图请求；7.9.0 唯一声明的能力是视觉）
    var wrap = inputEl && inputEl.closest ? inputEl.closest('.cpm-add') : null;
    var visEl = wrap ? wrap.querySelector('.cpm-cap-vision') : null;
    var caps = {};
    if (visEl && visEl.checked) caps.supports_vision = true;
    try {
      var r = await callProviderModels(provider, 'add', model, caps);
      if (!r.ok || !r.data || r.data.error) {
        UI.toast((r.data && r.data.error) || ('添加失败 · HTTP ' + r.status), 'error');
        return;
      }
      var capTxt = caps.supports_vision ? ' · 视觉' : '';
      UI.toast(model + ' 已添加（恒可路由' + capTxt + '）', 'success');
      if (inputEl) inputEl.value = '';
      if (visEl) visEl.checked = false;
      await cloudLoadProviders();
    } catch (e) {
      UI.toast('添加失败: ' + (e.message || e), 'error');
    }
  };

  window.doCpmTag = async function (provider, model, cap, nextVal) {
    if (!provider || !model || !cap) { UI.toast('缺少打标参数', 'error'); return; }
    var extra = {};
    extra[cap] = !!nextVal;
    try {
      var r = await callProviderModels(provider, 'tag', model, extra);
      if (!r.ok || !r.data || r.data.error) {
        UI.toast((r.data && r.data.error) || ('打标失败 · HTTP ' + r.status), 'error');
        return;
      }
      UI.toast(model + '「' + (_CAP_LABELS[cap] || cap) + '」' +
               (nextVal ? '已声明 — 带图请求可路由到该模型'
                        : '已解除声明（回未声明 — 不再接带图请求）'),
               'success');
      await cloudLoadProviders();
    } catch (e) {
      UI.toast('打标失败: ' + (e.message || e), 'error');
    }
  };

  window.doCpmRemove = function (provider, model) {
    if (!provider || !model) { UI.toast('缺少模型名称', 'error'); return; }
    UI.confirm({
      title: '移除模型',
      body: '从 "已声明" 移除 "' + model + '"？它将不再可路由。',
      danger: true,
      onOk: async function () {
        try {
          var r = await callProviderModels(provider, 'remove', model);
          if (!r.ok || !r.data || r.data.error) {
            UI.toast((r.data && r.data.error) || ('移除失败 · HTTP ' + r.status), 'error');
            return;
          }
          UI.toast(model + ' 已移除', 'success');
          await cloudLoadProviders();
        } catch (e) {
          UI.toast('移除失败: ' + (e.message || e), 'error');
        }
      },
    });
  };

  window.doCpmRefresh = function (provider) {
    if (!provider) return;
    window.doCloudDiscover(provider);
  };

  /* ══ 属性浮窗（M2-T4）：模型属性编辑，tag 动作只发变更字段 ══
   * 回填源：GET /admin/cloud/providers 的 model_specs 原始声明（无 spec = 全未设置）。
   * 提交语义（= update_model_spec，缺省即保留）：
   *   - 能力：回填仅 true 视为已声明；false（显式排除）与 null 同渲染为未声明，
   *     不改动即不提交 —— UI 不新增写显式排除的途径（false 只作解除打标发出）；
   *   - 数值：输入清空 + 原值存在 → 显式 null（清除属性）；0 按数字 0 提交
   *     （空串判定在前，0 ≠ 未设置）；token 数为整数、价格为有限数字；
   *   - 无变更保存不发 POST；取消 / Esc / 点击遮罩均不提交；
   *   - 保存失败浮窗内联报错、输入保留可更正，不宣称保存成功。 */
  var _attrsModal = null;   // { provider, model, spec, onKey }

  var _ATTRS_INT_KEYS = ['context_window', 'max_output_tokens'];
  var _ATTRS_PRICE_KEYS = ['price_input', 'price_output', 'price_cache_hit'];
  var _ATTRS_LABELS = {
    context_window: '上下文窗口（tokens，整数）',
    max_output_tokens: '最大输出 tokens（整数）',
    price_input: '输入价格（/M tokens）',
    price_output: '输出价格（/M tokens）',
    price_cache_hit: '缓存命中价格（/M tokens）',
  };

  function findSpec(providerName, mid) {
    for (var i = 0; i < _providers.length; i++) {
      if (_providers[i].name !== providerName) continue;
      var specs = _providers[i].model_specs || [];
      for (var j = 0; j < specs.length; j++) {
        if (specs[j].id === mid) return specs[j];
      }
      break;
    }
    return null;
  }

  function closeAttrsModal() {
    if (!_attrsModal) return;
    document.removeEventListener('keydown', _attrsModal.onKey);
    var holder = document.getElementById('cpAttrsModal');
    if (holder) { holder.innerHTML = ''; holder.style.display = 'none'; }
    _attrsModal = null;
  }

  function openAttrsModal(providerName, mid) {
    if (!providerName || !mid) return;
    closeAttrsModal();
    var spec = findSpec(providerName, mid) || {};
    var holder = document.getElementById('cpAttrsModal');
    if (!holder) {
      holder = document.createElement('div');
      holder.id = 'cpAttrsModal';
      document.body.appendChild(holder);
    }
    var visionOn = spec.supports_vision === true;   // false（显式排除）与 null 同渲染
    var visionExcluded = spec.supports_vision === false;
    var anthOn = !(spec && spec.anthropic === false);   // Anthropic 接入：缺省开；显式 false 关
    var rows = _ATTRS_INT_KEYS.concat(_ATTRS_PRICE_KEYS).map(function (k) {
      var v = spec[k];
      return '<div class="if-form-row">' +
        '<label class="if-field-label" for="cpAttrs-' + k + '">' + _ATTRS_LABELS[k] + '</label>' +
        '<input class="if-field-input mono" id="cpAttrs-' + k + '" type="text" inputmode="decimal"' +
          ' value="' + esc(v == null ? '' : String(v)) + '" autocomplete="off" spellcheck="false">' +
        '</div>';
    }).join('');
    holder.innerHTML =
      '<div class="if-modal-backdrop">' +
        '<div class="if-modal" role="dialog" aria-modal="true" aria-label="模型属性">' +
          '<div class="if-modal-title">模型属性 — ' + esc(mid) + '</div>' +
          '<div class="if-modal-body">' +
            '<p class="if-field-hint">留空且原值存在 = 保存时清除该属性；0 按数字 0 保存。只提交有变更的字段，其余保留。</p>' +
            '<label class="cpm-cap"><input type="checkbox" id="cpAttrs-vision"' + (visionOn ? ' checked' : '') + '> 视觉（supports_vision）</label>' +
            '<label class="cpm-cap"><input type="checkbox" id="cpAttrs-anthropic"' + (anthOn ? ' checked' : '') + '> Anthropic 接入（Claude Code，缺省开）</label>' +
            (visionExcluded
              ? '<p class="if-field-hint">该模型有显式排除约束（手编 YAML 设置）— 不改动则保留</p>'
              : '') +
            rows +
            '<p class="if-field-hint" id="cpAttrsErr" style="display:none"></p>' +
          '</div>' +
          '<div class="if-modal-actions">' +
            '<button type="button" class="btn btn-sec" data-act="attrs-cancel">取消</button>' +
            '<button type="button" class="btn btn-pri" data-act="attrs-save">保存</button>' +
          '</div>' +
        '</div>' +
      '</div>';
    holder.style.display = '';
    var st = { provider: providerName, model: mid, spec: spec, onKey: null };
    st.onKey = function (e) { if (e.key === 'Escape') closeAttrsModal(); };
    document.addEventListener('keydown', st.onKey);
    _attrsModal = st;
    var backdrop = holder.querySelector('.if-modal-backdrop');
    if (backdrop) {
      backdrop.addEventListener('click', function (e) {
        var act = e.target.getAttribute && e.target.getAttribute('data-act');
        if (act === 'attrs-save') saveAttrs();
        else if (act === 'attrs-cancel' || e.target === backdrop) closeAttrsModal();
      });
    }
    var saveBtn = holder.querySelector('[data-act="attrs-save"]');
    if (saveBtn) saveBtn.focus();
  }

  /* 只发变更字段；非法输入抛错（内联显示，输入保留可更正） */
  function buildAttrsChanges(spec) {
    var changes = {};
    var visEl = document.getElementById('cpAttrs-vision');
    var origVision = !!(spec && spec.supports_vision === true);
    if (visEl && !!visEl.checked !== origVision) {
      changes.supports_vision = !!visEl.checked;   // true=打标 / false=解除打标
    }
    var anthEl = document.getElementById('cpAttrs-anthropic');
    var origAnth = !(spec && spec.anthropic === false);
    if (anthEl && !!anthEl.checked !== origAnth) {
      changes.anthropic = !!anthEl.checked;   // true=回缺省（后端删键）/ false=持久关闭
    }
    _ATTRS_INT_KEYS.concat(_ATTRS_PRICE_KEYS).forEach(function (k) {
      var el = document.getElementById('cpAttrs-' + k);
      if (!el) return;
      var raw = el.value;
      var orig = spec ? spec[k] : null;
      if (raw.trim() === '') {
        if (orig != null) changes[k] = null;   // 显式清除（原值存在 + 输入清空）
        return;
      }
      var num = Number(raw.trim());
      var isInt = _ATTRS_INT_KEYS.indexOf(k) >= 0;
      if (isInt ? !Number.isInteger(num) : !isFinite(num)) {
        throw new Error(_ATTRS_LABELS[k] + '：请输入合法' + (isInt ? '整数' : '数字'));
      }
      if (orig != null && num === orig) return;   // 未变更不提交
      changes[k] = num;
    });
    return changes;
  }

  async function saveAttrs() {
    var st = _attrsModal;
    if (!st) return;
    var errEl = document.getElementById('cpAttrsErr');
    function showErr(msg) {
      if (errEl) { errEl.textContent = msg; errEl.style.display = ''; }
    }
    var changes;
    try {
      changes = buildAttrsChanges(st.spec);
    } catch (e) {
      showErr(e.message || String(e));
      return;
    }
    if (!Object.keys(changes).length) {
      closeAttrsModal();
      UI.toast('无变更 — 未发送请求', 'info');
      return;
    }
    try {
      var r = await callProviderModels(st.provider, 'tag', st.model, changes);
      if (!r.ok || !r.data || r.data.error) {
        showErr('保存失败：' + ((r.data && r.data.error) || ('HTTP ' + r.status)) +
                ' — 输入已保留，可更正后重试');
        return;   // 浮窗保持打开、输入不动；不宣称保存成功
      }
      closeAttrsModal();
      UI.toast(st.model + ' 属性已保存', 'success');
      await cloudLoadProviders();   // 保存成功回读该 provider
    } catch (e) {
      showErr('保存失败：' + (e.message || e) + ' — 输入已保留，可更正后重试');
    }
  }

  /* ══ 调用别名浮窗（PR2）：设置/修改/移除，指纹 CAS ══
   * 契约（spec §3 PR2）：别名是显式意图，修改/移除时提示旧调用名受影响；
   * 留空提交 = 移除（幂等）；409 config_conflict → 提示刷新；
   * alias_conflict / model_not_routable → 内联显示后端 detail；
   * 失败保留输入，不宣称保存成功。 */
  var _aliasModal = null;

  function closeAliasModal() {
    if (!_aliasModal) return;
    document.removeEventListener('keydown', _aliasModal.onKey);
    var holder = document.getElementById('cpAliasModal');
    if (holder) holder.style.display = 'none';
    _aliasModal = null;
  }

  function openAliasModal(providerName, mid) {
    if (!providerName || !mid) return;
    closeAliasModal();
    var p = findProvider(providerName);
    if (!p) return;
    var current = aliasOf(p, mid);
    var holder = document.getElementById('cpAliasModal');
    if (!holder) {
      holder = document.createElement('div');
      holder.id = 'cpAliasModal';
      document.body.appendChild(holder);
    }
    holder.innerHTML =
      '<div class="if-modal-backdrop">' +
        '<div class="if-modal" role="dialog" aria-modal="true" aria-label="调用别名">' +
          '<div class="if-modal-title">调用别名 — ' + esc(mid) + '</div>' +
          '<div class="if-modal-body">' +
            '<p class="if-field-hint">客户端 model 传此别名即精确调用该模型（上游收到原始模型 ID；目标停用/撤销时明确失败，不回退）。' +
            (current ? '旧别名 <b class="mono">' + esc(current) + '</b> 将被替换，引用它的客户端会受影响。' : '') + '</p>' +
            '<div class="if-form-row">' +
              '<label class="if-field-label" for="cpAliasInput">别名</label>' +
              '<input class="if-field-input mono" id="cpAliasInput" type="text" value="' + esc(current) + '" ' +
                'placeholder="如 glm-5-b；留空提交 = 移除别名" autocomplete="off" spellcheck="false">' +
            '</div>' +
            '<p class="if-field-hint" id="cpAliasErr" style="display:none"></p>' +
          '</div>' +
          '<div class="if-modal-actions">' +
            '<button type="button" class="btn btn-sec" data-act="alias-cancel">取消</button>' +
            '<button type="button" class="btn btn-pri" data-act="alias-save">保存</button>' +
          '</div>' +
        '</div>' +
      '</div>';
    holder.style.display = '';
    var st = { provider: providerName, model: mid, onKey: null };
    st.onKey = function (e) { if (e.key === 'Escape') closeAliasModal(); };
    document.addEventListener('keydown', st.onKey);
    _aliasModal = st;
    var backdrop = holder.querySelector('.if-modal-backdrop');
    if (backdrop) {
      backdrop.addEventListener('click', function (e) {
        var act = e.target.getAttribute && e.target.getAttribute('data-act');
        if (act === 'alias-save') saveAlias();
        else if (act === 'alias-cancel' || e.target === backdrop) closeAliasModal();
      });
    }
    var input = document.getElementById('cpAliasInput');
    if (input) input.focus();
  }

  function aliasOf(p, mid) {
    var aliases = p.aliases || {};
    for (var a in aliases) { if (aliases[a] === mid) return a; }
    return '';
  }

  async function saveAlias() {
    var st = _aliasModal;
    if (!st) return;
    var errEl = document.getElementById('cpAliasErr');
    function showErr(msg) {
      if (errEl) { errEl.textContent = msg; errEl.style.display = ''; }
    }
    var input = document.getElementById('cpAliasInput');
    var aliasVal = ((input && input.value) || '').trim();
    var p = findProvider(st.provider);
    if (!p) { showErr('提供方已不可用 — 刷新后重试'); return; }
    try {
      var res = await fetch('/admin/cloud/provider-alias', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          provider: st.provider,
          model_id: st.model,
          alias: aliasVal,
          expected_config_fingerprint: p.config_fingerprint || ''
        })
      });
      var data = null;
      try { data = await res.json(); } catch (_e) { data = null; }
      if (res.status === 409 && data && data.error === 'config_conflict') {
        showErr('配置已被其他修改更新 — 列表将刷新，请重试');
        await cloudLoadProviders();
        return;
      }
      if (!res.ok || (data && data.error)) {
        var why = (data && (data.detail || data.error)) || ('HTTP ' + res.status);
        showErr('保存失败：' + why + ' — 输入已保留，可更正后重试');
        return;   // 浮窗保持打开、输入不动；不宣称保存成功
      }
      closeAliasModal();
      UI.toast(aliasVal ? ('调用别名 ' + aliasVal + ' 已保存')
                        : ('已移除 ' + st.model + ' 的调用别名'), 'success');
      await cloudLoadProviders();   // 保存成功回读（徽标/指纹同步）
    } catch (e) {
      showErr('保存失败：' + (e.message || e) + ' — 输入已保留，可更正后重试');
    }
  }

  /* ══ 编辑连接（PR1）：原地编辑提供方，指纹 CAS + 服务端真实探针门禁 ══
   * 契约（spec §2）：
   *   - 提供方 ID 不变；显示名仅展示不影响路由；
   *   - Key 留空不改；非空 = replace；勾选「移除凭证」= none（显式无凭证）；
   *   - key_source=external 的 Key 输入禁用并标注外部托管（不可在 UI 覆盖）；
   *   - 换 Key/地址提交前 UI.confirm（服务端将用拟变更值发真实 1-token 探针，
   *     通过才应用；旧 Key 绝不自动发往新域）；
   *   - 409 config_conflict → 提示刷新；probe_failed/destination_key_unconfirmed
   *     → 浮窗内联显示后端 detail；失败保留输入，不宣称保存成功。 */
  var _editModal = null;

  function findProvider(name) {
    for (var i = 0; i < _providers.length; i++) {
      if (_providers[i].name === name) return _providers[i];
    }
    return null;
  }

  function closeEditModal() {
    if (!_editModal) return;
    document.removeEventListener('keydown', _editModal.onKey);
    var holder = document.getElementById('cpEditModal');
    if (holder) { holder.innerHTML = ''; holder.style.display = 'none'; }
    _editModal = null;
  }

  function openEditModal(providerName) {
    if (!providerName) return;
    var p = findProvider(providerName);
    if (!p) return;
    closeEditModal();
    var holder = document.getElementById('cpEditModal');
    if (!holder) {
      holder = document.createElement('div');
      holder.id = 'cpEditModal';
      document.body.appendChild(holder);
    }
    var externalKey = p.key_source === 'external';
    var keyOn = !!p.key_env_set;
    var keyField =
      '<div class="if-form-row">' +
        '<label class="if-field-label" for="cpEdit-key">上游 API Key</label>' +
        '<input class="if-field-input mono" id="cpEdit-key" type="password" autocomplete="new-password"' +
          ' placeholder="留空不改"' + (externalKey ? ' disabled' : '') + '>' +
        (externalKey
          ? '<p class="if-field-hint">外部托管（' + esc(p.key_env_var) + '）— 不可在此覆盖，请在环境中更换</p>'
          : (keyOn ? '<p class="if-field-hint">已设置（' + esc(p.key_env_var) + '）— 留空不改</p>' : '')) +
        '<label class="cpm-cap"><input type="checkbox" id="cpEdit-keynone"' +
          ((externalKey || !keyOn) ? ' disabled' : '') + '> 移除凭证（改为无 Key 访问）</label>' +
      '</div>';
    holder.innerHTML =
      '<div class="if-modal-backdrop">' +
        '<div class="if-modal" role="dialog" aria-modal="true" aria-label="编辑连接">' +
          '<div class="if-modal-title">编辑连接 — ' + esc(p.name) + '</div>' +
          '<div class="if-modal-body">' +
            '<p class="if-field-hint">提供方 ID「' + esc(p.name) + '」不变；显示名仅用于展示，不影响路由。已启用模型、池引用与客户端配置不受编辑影响。</p>' +
            '<p class="if-field-hint" id="cpEditErr" style="display:none"></p>' +
            '<div class="if-form-row">' +
              '<label class="if-field-label" for="cpEdit-display">显示名</label>' +
              '<input class="if-field-input" id="cpEdit-display" type="text" value="' + esc(p.display_name || '') + '" autocomplete="off">' +
            '</div>' +
            keyField +
            '<div class="if-form-row">' +
              '<label class="if-field-label" for="cpEdit-openai">OpenAI 兼容地址</label>' +
              '<input class="if-field-input mono" id="cpEdit-openai" type="text" value="' + esc(p.openai_base || '') + '" autocomplete="off" spellcheck="false">' +
            '</div>' +
            '<div class="if-form-row">' +
              '<label class="if-field-label" for="cpEdit-anthropic">Anthropic 地址</label>' +
              '<input class="if-field-input mono" id="cpEdit-anthropic" type="text" value="' + esc(p.anthropic_base || '') + '" autocomplete="off" spellcheck="false">' +
            '</div>' +
            '<label class="cpm-cap"><input type="checkbox" id="cpEdit-enabled"' + (p.enabled ? ' checked' : '') + '> 启用该提供方</label>' +
            '<details><summary>高级（发现与超时）</summary>' +
              '<label class="cpm-cap"><input type="checkbox" id="cpEdit-disc"' + (p.discovery_enabled ? ' checked' : '') + '> 自动发现</label>' +
              '<div class="if-form-row">' +
                '<label class="if-field-label" for="cpEdit-interval">发现间隔（秒）</label>' +
                '<input class="if-field-input mono" id="cpEdit-interval" type="text" inputmode="numeric" value="' + esc(String(p.discovery_interval || 3600)) + '">' +
              '</div>' +
              '<div class="if-form-row">' +
                '<label class="if-field-label" for="cpEdit-pattern">发现过滤（include_pattern）</label>' +
                '<input class="if-field-input mono" id="cpEdit-pattern" type="text" value="' + esc(p.include_pattern || '') + '" autocomplete="off" spellcheck="false">' +
              '</div>' +
              '<div class="if-form-row">' +
                '<label class="if-field-label" for="cpEdit-timeout">上游超时（秒）</label>' +
                '<input class="if-field-input mono" id="cpEdit-timeout" type="text" inputmode="numeric" value="' + esc(String(p.timeout || 600)) + '">' +
              '</div>' +
            '</details>' +
          '</div>' +
          '<div class="if-modal-actions">' +
            '<button type="button" class="btn btn-sec" data-act="edit-cancel">取消</button>' +
            '<button type="button" class="btn btn-pri" data-act="edit-save">保存</button>' +
          '</div>' +
        '</div>' +
      '</div>';
    holder.style.display = '';
    var st = { provider: providerName, p: p, onKey: null };
    st.onKey = function (e) { if (e.key === 'Escape') closeEditModal(); };
    document.addEventListener('keydown', st.onKey);
    _editModal = st;
    var backdrop = holder.querySelector('.if-modal-backdrop');
    if (backdrop) {
      backdrop.addEventListener('click', function (e) {
        var act = e.target.getAttribute && e.target.getAttribute('data-act');
        if (act === 'edit-save') saveEdit();
        else if (act === 'edit-cancel' || e.target === backdrop) closeEditModal();
      });
    }
    var saveBtn = holder.querySelector('[data-act="edit-save"]');
    if (saveBtn) saveBtn.focus();
  }

  /* 只发变更字段；凭证：留空不改 / 非空 replace / 勾选 none。非法输入抛错。 */
  function _editDiff(p) {
    var changes = {};
    var disp = document.getElementById('cpEdit-display');
    if (disp && disp.value !== (p.display_name || '')) changes.display_name = disp.value;
    var keyEl = document.getElementById('cpEdit-key');
    var noneEl = document.getElementById('cpEdit-keynone');
    if (noneEl && noneEl.checked) {
      changes.key_action = 'none';
    } else if (keyEl && !keyEl.disabled && keyEl.value.trim() !== '') {
      changes.key_action = 'replace';
      changes.api_key = keyEl.value.trim();
    }
    var oai = document.getElementById('cpEdit-openai');
    if (oai && oai.value.trim() !== (p.openai_base || '')) changes.openai_base = oai.value.trim();
    var ant = document.getElementById('cpEdit-anthropic');
    if (ant && ant.value.trim() !== (p.anthropic_base || '')) changes.anthropic_base = ant.value.trim();
    var en = document.getElementById('cpEdit-enabled');
    if (en && !!en.checked !== !!p.enabled) changes.enabled = !!en.checked;
    var disc = document.getElementById('cpEdit-disc');
    if (disc && !!disc.checked !== !!p.discovery_enabled) changes.discovery_enabled = !!disc.checked;
    var iv = document.getElementById('cpEdit-interval');
    if (iv && iv.value.trim() !== String(p.discovery_interval || 3600)) {
      var n = Number(iv.value.trim());
      if (!Number.isInteger(n) || n <= 0) throw new Error('发现间隔：请输入正整数');
      changes.discovery_interval = n;
    }
    var pat = document.getElementById('cpEdit-pattern');
    if (pat && pat.value !== (p.include_pattern || '')) changes.include_pattern = pat.value;
    var to = document.getElementById('cpEdit-timeout');
    if (to && to.value.trim() !== String(p.timeout || 600)) {
      var t = Number(to.value.trim());
      if (!Number.isInteger(t) || t <= 0) throw new Error('上游超时：请输入正整数');
      changes.timeout = t;
    }
    return changes;
  }

  async function saveEdit() {
    var st = _editModal;
    if (!st) return;
    var errEl = document.getElementById('cpEditErr');
    function showErr(msg) {
      if (errEl) { errEl.textContent = msg; errEl.style.display = ''; }
    }
    var changes;
    try {
      changes = _editDiff(st.p);
    } catch (e) {
      showErr(e.message || String(e));
      return;
    }
    if (!changes || !Object.keys(changes).length) {
      closeEditModal();
      UI.toast('无变更 — 未发送请求', 'info');
      return;
    }
    var touchesConn = !!(changes.api_key || changes.key_action === 'none' ||
                          changes.openai_base !== undefined || changes.anthropic_base !== undefined);
    var doSend = async function () {
      changes.name = st.provider;
      changes.expected_config_fingerprint = st.p.config_fingerprint || '';
      try {
        var res = await fetch('/admin/cloud/provider-update', {
          method: 'POST',
          headers: UI.adminHeaders(),
          body: JSON.stringify(changes),
        });
        var d = null;
        try { d = await res.json(); } catch (_) {}
        if (res.status === 409 || (d && d.error === 'config_conflict')) {
          showErr('配置已被外部修改（手改 YAML 或另一处编辑）— 请关闭后刷新列表重试');
          await cloudLoadProviders();   // 背景刷新，供下次编辑取新指纹
          return;
        }
        if (d && (d.error === 'probe_failed' || d.error === 'destination_key_unconfirmed' ||
                  d.error === 'external_key_managed' || d.error === 'probe_target_missing' ||
                  d.error === 'api_key_required')) {
          showErr((d.detail || d.error) + ' — 输入已保留，可更正后重试');
          return;   // 浮窗保持打开、输入不动；不宣称保存成功
        }
        if (!res.ok || !d || d.error) {
          showErr('保存失败：' + ((d && (d.detail || d.error)) || ('HTTP ' + res.status)) +
                  ' — 输入已保留，可更正后重试');
          return;
        }
        closeEditModal();
        UI.toast('Provider ' + st.provider + ' 已更新', 'success');
        await cloudLoadProviders();
      } catch (e) {
        showErr('保存失败：' + (e.message || e) + ' — 输入已保留，可更正后重试');
      }
    };
    if (touchesConn) {
      UI.confirm({
        title: '应用连接变更',
        body: '将用拟变更的值向上游发起真实生成探针（验证鉴权），通过后立即应用。旧凭证不会发送到新地址。',
        onOk: doSend,
      });
    } else {
      await doSend();
    }
  }

  /* ── 云端模型区（E2-B2：自配置区·云端迁模型页 — 模型页只管"模型"） ──
   * 按厂商分组卡（已连接 pill = key_env_set），每行 = 可路由开关（复用
   * cpm-toggle → doCpmToggle）+ 已入池提示（join /admin/model-pools 云端候选，
   * target = provider/model_id）。行集 = enabled_models ∪ model_specs ∪ 注册表，
   * 勾选态 = 是否在可路由注册表（勾选即路由，与策展语义一致）。 */
  var _cloudPoolIndex = {};   // 'provider/model_id' → [{pool, priority}]
  var _cloudProvSel = null;   // P1a：当前选中厂商（chips 选中态，持久化 iff_cloud_provider）
  var _cloudProvNames = [];   // P1a：当前出卡厂商集（chips 点击的语义域）

  function buildCloudPoolIndex(def) {
    var idx = {};
    var pools = (def && def.pools) || {};
    Object.keys(pools).forEach(function (pname) {
      (((pools[pname] || {}).candidates) || []).forEach(function (c) {
        if (!c || c.kind !== 'cloud' || !c.target) return;
        (idx[c.target] = idx[c.target] || []).push(
          { pool: pname, priority: (c.priority == null ? '—' : c.priority) });
      });
    });
    return idx;
  }

  function cloudRenderModels(data) {
    var models = (data && data.models) || [];
    var count = $('cloudModelCount');
    if (count) count.textContent = UI.fmtNum(models.length) + ' 个可路由';
    var list = $('cloudModelsList');
    if (!list) return;
    if (!_providers.length) {
      list.innerHTML = '<div class="if-empty">暂无云端模型 — 到「连接与密钥」添加 Provider 并勾选模型' +
        '<div style="margin-top:8px">' +
        '<button type="button" class="btn btn-sec btn-sm" data-action="goto-cloud-connect">前往连接与密钥</button>' +
        '</div></div>';
      return;
    }
    // 可路由注册表：'provider/model_id' → 注册表行（协议可用性 chips 数据源）
    var reg = {};
    models.forEach(function (m) {
      reg[(m.provider || '') + '/' + (m.model_id || m.id || '')] = m;
    });
    var groups = [];
    _providers.forEach(function (p) {
      // 行集 = 发现候选 ∪ 手填/声明 specs ∪ 注册表内该厂商模型（并集去重）
      var ids = [];
      var seen = {};
      (p.enabled_models || []).forEach(function (id) {
        if (id && !seen[id]) { seen[id] = 1; ids.push(id); }
      });
      (p.model_specs || []).forEach(function (s) {
        var id = (s && s.id) || s;
        if (id && !seen[id]) { seen[id] = 1; ids.push(id); }
      });
      Object.keys(reg).forEach(function (k) {
        var prefix = p.name + '/';
        if (k.indexOf(prefix) === 0) {
          var id = k.slice(prefix.length);
          if (id && !seen[id]) { seen[id] = 1; ids.push(id); }
        }
      });
      if (!ids.length) return;  // 无模型行 → 不出厂商空卡
      var connected = !!p.key_env_set;
      var rows = '';
      ids.forEach(function (id) {
        var key = p.name + '/' + id;
        var inReg = !!reg[key];
        var m = reg[key];
        var chips = '';
        if (m && m.openai_available) chips += '<span class="cp-chip on">' + icon('check') + 'OpenAI</span>';
        if (m && m.anthropic_available) chips += '<span class="cp-chip on">' + icon('check') + 'Anthropic</span>';
        var poolChips = '';
        var pl = _cloudPoolIndex[key] || [];
        for (var i = 0; i < pl.length; i++) {
          poolChips += '<span class="badge mp-chip" title="在池 ' + esc(pl[i].pool) +
            ' · 优先级 P' + pl[i].priority + '">池 ' + esc(pl[i].pool) +
            ' · P' + pl[i].priority + '</span>';
        }
        // #103：身份（模型 ID）只放名称行；池归属/协议证据降级为可展开
        // 详情（details 原生键盘可达，读屏不丢完整值）。名称不再被
        // 池/协议 chip 挤出可视区（2026-11-29 实测 ID 274px 落在 124px 格内）。
        var meta = poolChips + chips;
        rows +=
          '<div class="cp-model-line' + (inReg ? '' : ' cpm-off') + '">' +
            '<label class="cpm-item cp-model-name" data-action="cpm-toggle"' +
              ' data-provider="' + esc(p.name) + '" data-model="' + esc(id) + '">' +
              '<input type="checkbox"' + (inReg ? ' checked' : '') + '>' +
              '<span class="cp-model-id mono">' + esc(id) + '</span>' +
            '</label>' +
            ((meta || (typeof id === 'string' && id.length > 24))
              ? '<details class="cp-model-meta"><summary>详情</summary>' +
                  '<div class="cp-model-stack"><code class="mono">' + esc(p.name) + '/' + esc(id) + '</code>' + meta + '</div>' +
                '</details>'
              : '') +
          '</div>';
      });
      groups.push({ name: p.name, connected: connected, rows: rows });
    });
    if (!groups.length) {
      list.innerHTML = '<div class="if-empty">云端 Provider 尚未勾选任何模型 — 到「连接与密钥」的 Provider 行点「模型」勾选候选</div>';
      return;
    }
    // P1a：厂商 chips —— >1 厂商才出现；选中态持久化 iff_cloud_provider，
    // 未选中厂商卡 hidden。chips 复用 UITabs（role=tab + roving tabindex）。
    var UT = window.UITabs || null;
    _cloudProvNames = groups.map(function (g) { return g.name; });
    var provTabs = _cloudProvNames.map(function (n) { return { id: n, label: n }; });
    _cloudProvSel = UT
      ? UT.resolve(provTabs, _cloudProvSel || UT.read('iff_cloud_provider'))
      : _cloudProvNames[0];
    var provChips = (UT && groups.length > 1)
      ? UT.render('cloudProvChips', '云端厂商', provTabs, _cloudProvSel, 'cloudprov') : '';
    var html = provChips;
    groups.forEach(function (g) {
      html +=
        '<div' + (g.name === _cloudProvSel ? '' : ' hidden') +
          ' data-provider-grp="' + esc(g.name) + '"' +
          ' id="cloudprov-panel-' + esc(g.name) + '"' +
          ' aria-labelledby="cloudprov-tab-' + esc(g.name) + '">' +
          '<div class="if-card cp-cloud-grp">' +
            '<div class="if-card-hdr">' +
              '<span class="if-card-title">' + esc(g.name) + '</span>' +
              '<span class="badge ' + (g.connected ? 'ok' : 'warn') + '">' + (g.connected ? '已连接' : '未连接') + '</span>' +
              '<span style="margin-left:auto">' +
                '<button type="button" class="btn btn-sec btn-sm" data-action="goto-cloud-connect">连接与密钥</button>' +
              '</span>' +
            '</div>' +
            '<div class="if-card-body"><div class="cpm-list">' + g.rows + '</div></div>' +
          '</div>' +
        '</div>';
    });
    list.innerHTML = html;
    // 终审 I2/M1：重建后对齐 bind 内部态（chips 的 aria 已按 _cloudProvSel
    // 写好，只同步不落 DOM —— 否则锚点式回退后首击被去重早退丢弃）
    if (_chipsApi) _chipsApi.sync(_cloudProvSel);
  }

  /* ── P1a：厂商 chips 交互（零取数页内切换） ──
   * 终审 M1：chips 是 role=tablist —— 交互统一走 UITabs.bind（点击 + 方向键
   * /Home/End roving + 焦点跟随），替代只认 click 的手写委托。
   * bind 挂稳定根 #cloudModelsList（chips 每次重建重写 innerHTML）；filter
   * 允许名单只认 _cloudProvNames 内的 data-tab-id —— 行内其它 data-tab-id
   * 祖先（#infCloudGroup="cloud"）不误触。
   * 切换 = 写 iff_cloud_provider + 翻转 chips aria 与厂商卡 hidden，不 fetch。 */
  function swapProvGroups(list, id) {
    var grps = list.querySelectorAll('[data-provider-grp]');
    for (var i = 0; i < grps.length; i++) {
      grps[i].hidden = grps[i].getAttribute('data-provider-grp') !== id;
    }
  }

  function applyCloudProvSel(list, id) {
    if (window.UITabs) window.UITabs.apply(list, id);
    swapProvGroups(list, id);
  }

  // 引擎 Tab 的 apply 以 #tab-inference 为根，会把本行 chips 一并置为未选；
  // 云端面板可见时由 inference.js 调此钩子恢复（幂等、零取数）。
  window.cloudSyncProvChips = function () {
    var list = $('cloudModelsList');
    if (list && _cloudProvSel) applyCloudProvSel(list, _cloudProvSel);
  };

  var _chipsApi = null;
  (function registerCloudProvChips() {
    var list = $('cloudModelsList');
    if (!list || !window.UITabs) return;
    _chipsApi = window.UITabs.bind(list, {
      storageKey: 'iff_cloud_provider',
      tabs: [],
      active: null,
      applyRoot: list,
      filter: function (id) { return _cloudProvNames.indexOf(id) >= 0; },
      onPick: function (id) {
        _cloudProvSel = id;
        swapProvGroups(list, id);
      },
    });
  })();

  /* ══ 手动添加：POST /admin/cloud/providers {name, api_key, openai_base, anthropic_base} ══ */
  window.doCloudAdd = async function () {
    var name = ($('cpName') || {}).value ? $('cpName').value.trim() : '';
    var apiKey = ($('cpApiKey') || {}).value ? $('cpApiKey').value.trim() : '';
    var openaiBase = ($('cpOpenaiBase') || {}).value ? $('cpOpenaiBase').value.trim() : '';
    var anthropicBase = ($('cpAnthropicBase') || {}).value ? $('cpAnthropicBase').value.trim() : '';
    if (!name) { UI.toast('请填写 Provider 名称', 'error'); return; }
    if (!openaiBase && !anthropicBase) { UI.toast('至少填写一个 Base URL', 'error'); return; }
    if (!_manualTestOk) {
      UI.toast('请先测试连接并通过', 'error');
      return;
    }
    setBtnBusy('manual-add', true);
    try {
      var res = await fetch('/admin/cloud/providers', {
        method: 'POST',
        headers: UI.adminHeaders(),
        body: JSON.stringify({
          name: name,
          api_key: apiKey,
          openai_base: openaiBase,
          anthropic_base: anthropicBase,
        }),
      });
      var d = null;
      try { d = await res.json(); } catch (_) {}
      if (!res.ok || !d || d.error) {
        UI.toast((d && d.error) || ('添加失败 · HTTP ' + res.status), 'error');
        return;
      }
      UI.toast('Provider ' + name + ' 已添加', 'success');
      await window.doCloudDiscover(name);  // 发现单个 + 刷新 Provider 表
      ['cpName', 'cpApiKey', 'cpOpenaiBase', 'cpAnthropicBase', 'cpProbeModel'].forEach(function (id) {
        var el = $(id);
        if (el) el.value = '';
      });
      _manualTestOk = false;
      setBtnBusy('manual-add', true);
      resetTestResult('cpManualTestResult', '先点「测试连接」，通过后方可添加');
    } catch (e) {
      UI.toast('添加失败: ' + (e.message || e), 'error');
    } finally {
      setBtnBusy('manual-add', false);
    }
  };

  /* ══ 测试连接：POST /admin/cloud/test（v6.6 重做，允许未注册）
   * doCloudTest(opts)：opts={base, key, protocol, probeModel}。
   *   base 传去尾斜杠的 base（后端不再拼 /models）；probeModel 有则发 1-token 真实生成。
   * 返回 Promise<{ok, pass, data, error}>：ok=请求成功，pass=可添加门禁（后端 CLOUD_TEST_PASS_STATUSES）。
   * key 留空时后端不带鉴权头（公开端点可测）。 */
  window.doCloudTest = async function (opts) {
    opts = opts || {};
    var base = String(opts.base || '').replace(/\/+$/, '');
    if (!base) {
      return { ok: false, pass: false, error: '请填写 Base URL' };
    }
    var body = { url: base, api_key: opts.key ? String(opts.key) : '', protocol: opts.protocol || 'openai' };
    if (opts.probeModel) body.probe_model = String(opts.probeModel);
    try {
      var res = await fetch('/admin/cloud/test', {
        method: 'POST',
        headers: UI.adminHeaders(),
        body: JSON.stringify(body),
      });
      var d = null;
      try { d = await res.json(); } catch (_) {}
      if (!res.ok || !d || d.error) {
        return { ok: false, pass: false, error: (d && d.error) || ('HTTP ' + res.status), data: d };
      }
      return { ok: true, pass: !!d.pass, data: d };
    } catch (e) {
      return { ok: false, pass: false, error: e.message || String(e) };
    }
  };

  /* ── 测试结果条（ok/warn/fail：图标 + 文本双编码）。
   * r = doCloudTest 返回值；model_unavailable 归为"警告"（连接与鉴权正常，仅该模型不在套餐）。 ── */
  function renderTestResult(containerId, r) {
    var el = $(containerId);
    if (!el) return;
    el.style.display = '';
    if (!r || !r.ok) {
      el.className = 'cp-test-result fail';
      el.innerHTML = icon('xmark') + esc((r && r.error) || '连接失败');
      return;
    }
    var st = (r.data && r.data.status) || '';
    if (r.pass) {
      el.className = 'cp-test-result ok';
      el.innerHTML = icon('check') + esc((r.data && r.data.message) || '连接正常');
    } else if (st === 'model_unavailable') {
      el.className = 'cp-test-result warn';
      el.innerHTML = icon('alert') + esc((r.data && r.data.message) || '探测模型不在套餐内（连接与鉴权正常）');
    } else {
      el.className = 'cp-test-result fail';
      el.innerHTML = icon('xmark') + esc((r.data && r.data.message) || '连接失败');
    }
  }

  function resetTestResult(containerId, msg) {
    var el = $(containerId);
    if (!el) return;
    el.className = 'cp-test-result stale';
    el.innerHTML = esc(msg || '');
    el.style.display = '';
  }

  /* ══ 模型发现：POST /admin/cloud/discover {} | {provider} ══ */
  window.doCloudDiscover = async function (name) {
    var provider = name && String(name).trim() ? String(name).trim() : null;
    var opts = { method: 'POST', headers: UI.adminHeaders() };
    if (provider) opts.body = JSON.stringify({ provider: provider });
    setBtnBusy('provider-discover', true, provider);
    try {
      var res = await fetch('/admin/cloud/discover', opts);
      var d = null;
      try { d = await res.json(); } catch (_) {}
      if (!res.ok || !d || d.error) {
        UI.toast((d && d.error) || ('发现失败 · HTTP ' + res.status), 'error');
        return;
      }
      // R3：自动打开策展面板让用户勾选，不再是"toast 一下完事"的死胡同。
      // 注意：响应里的 cloud_models 是可路由注册表计数（≠ 候选数），不能据此判断候选；
      // 面板开不开由刷新后的候选数据判定（cloudLoadProviders 里的 _autoOpen 扫描）。
      var n = d.cloud_models || 0;
      if (provider) {
        _autoOpen = provider;
        UI.toast('Provider ' + provider + ' 发现完成' + (n ? ' · 可路由 ' + n + ' 个模型' : '') + ' · 有候选则自动打开勾选面板', 'success');
      } else {
        _autoOpen = 'first';
        UI.toast('模型发现完成' + (n ? ' · 可路由 ' + n + ' 个模型' : '') + ' · 有候选则自动打开勾选面板', 'success');
      }
    } catch (e) {
      UI.toast('发现失败: ' + (e.message || e), 'error');
    } finally {
      setBtnBusy('provider-discover', false, provider);
      await cloudLoadProviders();  // review fix#2：无论发现成败都刷新（provider 可能已添加但发现失败）
    }
  };

  /* ══ 删除：DELETE /admin/cloud/providers {name}（R13：UI.confirm danger） ══ */
  window.doCloudDelete = function (name) {
    if (!name) { UI.toast('缺少 Provider 名称', 'error'); return; }
    UI.confirm({
      title: '删除 Provider',
      body: '确定删除 Provider "' + name + '"？其发现的模型将一并移除。',
      danger: true,
      onOk: async function () {
        setBtnBusy('provider-delete', true, name);
        try {
          var res = await fetch('/admin/cloud/providers', {
            method: 'DELETE',
            headers: UI.adminHeaders(),
            body: JSON.stringify({ name: name }),
          });
          var d = null;
          try { d = await res.json(); } catch (_) {}
          if (!res.ok || !d || d.error) {
            UI.toast((d && d.error) || ('删除失败 · HTTP ' + res.status), 'error');
            return;
          }
          UI.toast('Provider ' + name + ' 已删除', 'success');
          if (_openProvider === name) _openProvider = null;
          await cloudLoadProviders();
        } catch (e) {
          UI.toast('删除失败: ' + (e.message || e), 'error');
        } finally {
          setBtnBusy('provider-delete', false, name);
        }
      },
    });
  };

  /* ══ 重载配置：POST /admin/cloud/reload ══ */
  window.doCloudReload = async function () {
    setBtnBusy('reload', true);
    try {
      var res = await fetch('/admin/cloud/reload', {
        method: 'POST',
        headers: UI.adminHeaders(),
      });
      var d = null;
      try { d = await res.json(); } catch (_) {}
      if (!res.ok || !d || d.error) {
        UI.toast((d && d.error) || ('重载失败 · HTTP ' + res.status), 'error');
        return;
      }
      UI.toast('已重新加载: ' + (d.providers || 0) + ' 个 provider, ' + (d.cloud_models || 0) + ' 个可路由模型', 'success');
      await cloudLoadProviders();
    } catch (e) {
      UI.toast('重载失败: ' + (e.message || e), 'error');
    } finally {
      setBtnBusy('reload', false);
    }
  };

  /* ── 渲染入口：tab_active 刷新（tabRenderers 契约，forceRefresh 亦复用） ── */
  function renderCloud() {
    cloudLoadPresets();
    cloudLoadProviders();
  }
  window.renderCloud = renderCloud;
  window.tabRenderers['tab-cloud'] = renderCloud;

  store.on('tab_active', function (tab) {
    var on = (store && typeof store.isGroupActive === 'function')
      ? store.isGroupActive('tab-cloud') : (tab === 'tab-cloud');
    if (on) renderCloud();
    // E2-B2：模型页含云端模型组 — 激活时也要取数（无需 presets，仅 provider 数据）
    var onModels = (store && typeof store.isGroupActive === 'function')
      ? store.isGroupActive('tab-inference') : (tab === 'tab-models');
    if (onModels) cloudLoadProviders();
  });

  /* ── 事件委托（无 inline onclick） ──
   * #tab-cloud 点击：[data-action] + [data-provider]。
   * checkbox 的动作挂 label：点击文本/控件都能命中（closest 上溯到 label），
   * label 原生切换 checkbox → 读 checked 得新状态。
   * 预设卡 / 添加输入为 div/input → keydown Enter/Space 亦触发。 */
  async function handleAction(el, ev) {
    var act = el.getAttribute('data-action');
    if (!act || el.disabled) return;
    var provider = el.getAttribute('data-provider');
    switch (act) {
      case 'preset-select': {
        var pid = el.getAttribute('data-preset');
        if (!pid) return;
        // 再次点击已选卡 → 取消（spec §4.5）
        if (_selectedPreset && _selectedPreset.id === pid) cloudDeselectPreset();
        else cloudSelectPreset(pid);
        break;
      }
      case 'preset-cancel':
        cloudDeselectPreset();
        break;
      case 'preset-add':
        window.doCloudAddPreset();
        break;
      case 'manual-test': {
        var ob = ($('cpOpenaiBase') ? $('cpOpenaiBase').value.trim() : '');
        var ab = ($('cpAnthropicBase') ? $('cpAnthropicBase').value.trim() : '');
        var key = ($('cpApiKey') ? $('cpApiKey').value.trim() : '');
        var pm = ($('cpProbeModel') ? $('cpProbeModel').value.trim() : '');
        // protocol 取填了 base 的那个；两个都填 → 默认 openai（primary signal）
        var protocol, base;
        if (ob && !ab) { protocol = 'openai'; base = ob; }
        else if (!ob && ab) { protocol = 'anthropic'; base = ab; }
        else if (ob && ab) { protocol = 'openai'; base = ob; }
        if (!base) { UI.toast('请填写至少一个 Base URL', 'error'); return; }
        setBtnBusy('manual-test', true);
        var r = await window.doCloudTest({ base: base, key: key, protocol: protocol, probeModel: pm });
        setBtnBusy('manual-test', false);
        renderTestResult('cpManualTestResult', r);
        if (r.pass) { _manualTestOk = true; setBtnBusy('manual-add', false); }
        else { _manualTestOk = false; setBtnBusy('manual-add', true); }
        break;
      }
      case 'manual-add':
        window.doCloudAdd();
        break;
      case 'preset-test': {
        if (!_selectedPreset) { UI.toast('请先选择预设', 'error'); return; }
        var pp = _selectedPreset;
        var pkey = ($('cpPresetApiKey') ? $('cpPresetApiKey').value.trim() : '');
        if (!pkey) { UI.toast('请填写 API Key', 'error'); return; }
        var pproto, pbase;
        if (pp.openai_base && !pp.anthropic_base) { pproto = 'openai'; pbase = pp.openai_base; }
        else if (!pp.openai_base && pp.anthropic_base) { pproto = 'anthropic'; pbase = pp.anthropic_base; }
        else if (pp.openai_base && pp.anthropic_base) { pproto = 'openai'; pbase = pp.openai_base; }
        if (!pbase) { UI.toast('该预设未配置 Base URL', 'error'); return; }
        setBtnBusy('preset-test', true);
        var pr = await window.doCloudTest({ base: pbase, key: pkey, protocol: pproto });
        setBtnBusy('preset-test', false);
        renderTestResult('cpPresetTestResult', pr);
        if (pr.pass) { _presetTestOk = true; setBtnBusy('preset-add', false); }
        else { _presetTestOk = false; setBtnBusy('preset-add', true); }
        break;
      }
      case 'reload':
        window.doCloudReload();
        break;
      case 'provider-discover':
        window.doCloudDiscover(provider || '');
        break;
      case 'provider-models':
        cloudToggleModels(provider);
        break;
      case 'cpm-refresh':
        window.doCpmRefresh(provider);
        break;
      case 'cpm-toggle': {
        if (!provider) return;
        // label 双触发守卫（E 终审 Important，与 inference.js 接线同款）：
        // 只认 checkbox 自身的 click——行文本/chip 首击先于翻转冒泡（读旧值，
        // 忽略），浏览器合成的 input click 恰命中一次。
        var ck = el.querySelector ? el.querySelector('input') : null;
        if (!ck || ev.target !== ck) return;
        window.doCpmToggle(provider, el.getAttribute('data-model'), !!ck.checked);
        break;
      }
      case 'cpm-add': {
        if (!provider) return;
        var wrap = el.closest ? el.closest('.cpm-add') : null;
        var input = wrap ? wrap.querySelector('.cpm-add-input') : null;
        if (!input) { UI.toast('找不到输入框', 'error'); return; }
        window.doCpmAdd(provider, input);
        break;
      }
      case 'cpm-remove':
        if (provider) window.doCpmRemove(provider, el.getAttribute('data-model'));
        break;
      case 'cpm-tag': {
        // chips 是 <label class="cpm-item"> 内的交互后代 — label 不转发激活，
        // 但显式 preventDefault 兜底（浏览器实现差异），确保勾选态零扰动
        if (ev && ev.preventDefault) ev.preventDefault();
        if (!provider) return;
        window.doCpmTag(provider, el.getAttribute('data-model'),
                        el.getAttribute('data-cap'),
                        el.getAttribute('data-val') === '1' ? false : true);
        break;
      }
      case 'cpm-attrs':
        // 属性按钮在 <label class="cpm-item"> 内 — label 不转发激活，
        // preventDefault 兜底（与 cpm-tag 同理），勾选态零扰动
        if (ev && ev.preventDefault) ev.preventDefault();
        if (provider) openAttrsModal(provider, el.getAttribute('data-model'));
        break;
      case 'cpm-alias':
        // 别名按钮同在 label 内 — preventDefault 兜底，勾选态零扰动
        if (ev && ev.preventDefault) ev.preventDefault();
        if (provider) openAliasModal(provider, el.getAttribute('data-model'));
        break;
      case 'cpm-alias-copy': {
        if (ev && ev.preventDefault) ev.preventDefault();
        var copyAlias = el.getAttribute('data-alias') || '';
        if (!copyAlias) break;
        copyTextToClipboard(copyAlias).then(function (ok) {
          if (ok) UI.toast('已复制调用名：' + copyAlias, 'success');
          else UI.toast('复制失败，请手动复制：' + copyAlias, 'error');
        });
        break;
      }
      case 'provider-test': {
        if (!provider) return;
        var p = null;
        for (var i = 0; i < _providers.length; i++) {
          if (_providers[i].name === provider) { p = _providers[i]; break; }
        }
        if (!p || (!p.openai_base && !p.anthropic_base)) {
          UI.toast('该 Provider 未配置 Base URL', 'error');
          return;
        }
        // R4：服务端用已存 key 测该 provider 全部 base（前端不传/不回显 key）
        setBtnBusy('provider-test', true, provider);
        try {
          var res = await fetch('/admin/cloud/provider-test', {
            method: 'POST',
            headers: UI.adminHeaders(),
            body: JSON.stringify({ provider: provider }),
          });
          var d = null;
          try { d = await res.json(); } catch (_) {}
          if (!res.ok || !d || d.error) {
            UI.toast((d && d.error) || ('测试失败 · HTTP ' + res.status), 'error');
          } else {
            var statuses = (d.results || []).map(function (r) { return r.status; });
            var anyFail = statuses.some(function (s) { return s === 'auth_failed' || s === 'error'; });
            var anyWarn = statuses.some(function (s) { return s === 'model_unavailable'; });
            var ok = !!d.ok;
            var firstBad = (d.results || []).filter(function (r) { return !r.pass; })[0];
            _testStatus[provider] = {
              pass: ok,
              warn: (!ok && anyWarn && !anyFail),
              ts: Date.now(),
              msg: ok ? (d.key_set ? '' : 'Key 未设置（未带鉴权）')
                   : (firstBad ? (firstBad.message || '') : ''),
            };
            saveTestStatus();
            if (!d.key_set) UI.toast('Key 未设置 — 本次测试未带鉴权', 'warn');
            UI.toast(ok ? ('Provider ' + provider + ' 测试通过')
                       : ('Provider ' + provider + ' 测试未通过'), ok ? 'success' : 'error');
            await cloudLoadProviders();  // 重渲染"测试"列（读 _testStatus）
          }
        } catch (e) {
          UI.toast('测试失败: ' + (e.message || e), 'error');
        } finally {
          setBtnBusy('provider-test', false, provider);
        }
        break;
      }
      case 'provider-edit':
        if (provider) openEditModal(provider);
        break;
      case 'provider-delete':
        if (provider) window.doCloudDelete(provider);
        break;
    }
  }

  var root = $('tab-cloud');
  if (root) {
    root.addEventListener('click', function (ev) {
      var el = ev.target.closest ? ev.target.closest('[data-action]') : null;
      if (!el || !root.contains(el)) return;
      handleAction(el, ev);
    });    root.addEventListener('keydown', function (ev) {
      var t = ev.target;
      var typing = t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA');
      // 输入框内：空格正常输入；仅 Enter 提交
      if (typing && ev.key !== 'Enter') return;
      if (ev.key !== 'Enter' && ev.key !== ' ') return;
      var el = t.closest ? t.closest('[data-action]') : null;
      if (!el || !root.contains(el) || el.tagName === 'BUTTON') return;
      ev.preventDefault();
      handleAction(el, ev);
    });

    // R1/R2 失效规则：已通过的测试，任一表单字段 change → 重新禁用"添加" + 结果条提示
    ['cpName', 'cpApiKey', 'cpOpenaiBase', 'cpAnthropicBase', 'cpProbeModel'].forEach(function (id) {
      var el = $(id);
      if (!el) return;
      el.addEventListener('change', function () {
        if (_manualTestOk) {
          _manualTestOk = false;
          setBtnBusy('manual-add', true);
          resetTestResult('cpManualTestResult', '配置已变更，请重新测试');
        }
      });
    });
    var pkeyEl = $('cpPresetApiKey');
    if (pkeyEl) pkeyEl.addEventListener('change', function () {
      if (_presetTestOk) {
        _presetTestOk = false;
        setBtnBusy('preset-add', true);
        resetTestResult('cpPresetTestResult', '配置已变更，请重新测试');
      }
    });
  }

  // E2-C②（终审 deferred 收口）：浏览器后退/前进（hashchange）关闭全部云模态。
  // 模态挂在 body、与路由无关联 — hash 变化即视为用户离开当前交互；
  // 三个 close 均幂等（无打开态 no-op），全部调用无副作用。
  window.addEventListener('hashchange', function () {
    closeAliasModal();
    closeAttrsModal();
    closeEditModal();
  });
})();
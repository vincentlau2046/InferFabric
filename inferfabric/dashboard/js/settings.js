/* InferFabric Console — Settings TAB（PR3 WS4 授权设置）
 *
 * 数据源：
 *   - GET  /admin/security/status           → {active,policy,enforced,key_count,keys[],password_set}
 *   - POST /admin/security/enable           {enforce}（成功响应可能含一次性明文 key）
 *   - POST /admin/security/console-password {new_password}（首次设密 — 本机零凭证）
 *   - POST /admin/keys/login                {password}（改密第一跳 — 当前密码换会话 + CSRF）
 *   - POST /admin/keys/password             {current_password,new_password}（改密第二跳 — X-CSRF-Token）
 *
 * 行为契约（PR3 WS4 / Review Focus 4）：
 *   - 本机零门槛边界：设置页不设登录；开关只影响推理 API 客户端与 Key 敏感操作。
 *   - 推理鉴权开/关写前 UI.confirm（开=客户端将 401；关=仅迁移宽限，key 全保留）。
 *   - Key 保护密码只保护 API Key 敏感操作（PR4 reveal 等），不是控制台登录。
 *   - 首设走 console-password（本机零凭证）；改密走会话两跳（login → password）。
 *   - 密码值只进 login/console-password/keys-password 三个请求体 — 绝不进 GET、
 *     innerHTML、toast 文案、浏览器存储；一次性 key 明文只经 textContent + 代次守卫。
 */
(function () {
  'use strict';

  var UI = window.UI;
  if (!UI) { console.warn('[settings] UI missing — deferring'); return; }
  var store = window.store;

  var URL_STATUS = '/admin/security/status';
  var URL_ENABLE = '/admin/security/enable';
  var URL_CONSOLE_PW = '/admin/security/console-password';
  var URL_LOGIN = '/admin/keys/login';
  var URL_PW_CHANGE = '/admin/keys/password';

  var _status = null;
  var _loadError = null;   // 状态加载失败信息（两卡渲染错误态而非骨架）
  var _gen = 0;            // 回显代次：清空/切页即自增，迟到响应按代次丢弃

  function $(id) { return document.getElementById(id); }
  function escHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function pwBytes(s) {
    /* 后端口令规则是 12–1024 UTF-8 字节 — 前端按同一度量校验
     * （review F8：String.length 是 UTF-16 码元数，4 个汉字会被误拒） */
    try { return new TextEncoder().encode(s).length; } catch (e) { return s.length; }
  }

  /* ── 请求（统一错误形态；额外头部与 adminHeaders 合并 — CSRF/首设凭证） ── */
  function _fetch(url, opts, cb) {
    opts = opts || {};
    opts.headers = Object.assign(UI.adminHeaders(), opts.headers || {});
    if (opts.body && typeof opts.body !== 'string') opts.body = JSON.stringify(opts.body);
    fetch(url, opts).then(function (res) {
      var unauthorized = res.status === 401;
      res.json().then(function (j) {
        if (!res.ok) {
          // 401 必须可感知（review F7）：否则严格模式下状态卡停在骨架、
          // 确认过的开关看起来「点了没反应」。no401Toast：调用方有更准的
          // 401 语义（如改密第一跳 = 当前密码错误）时自行提示
          if (unauthorized && !opts.no401Toast) {
            UI.toast('401：请求被拒绝 — 请刷新页面后重试', 'error');
          }
          cb({ unauthorized: unauthorized,
               message: (j && (j.error || j.message)) || ('HTTP ' + res.status) }, j, res.status);
        } else {
          cb(null, j, res.status);
        }
      }, function () {
        cb({ message: 'HTTP ' + res.status + '（非 JSON 响应）' }, null, res.status);
      });
    }, function (e) {
      cb({ message: '网络错误：' + e.message });
    });
  }

  /* ── 一次性明文回显（textContent；代次守卫丢弃迟到响应） ── */
  function showReveal(token, gen) {
    if (gen !== _gen) return;   // 迟到响应：期间发生过清空/切页 → 直接丢弃
    var box = $('stReveal'), el = $('stRevealToken');
    if (!box || !el) return;
    el.textContent = token;     // 明文只经 textContent，不进 innerHTML/全局状态
    box.style.display = '';
    el.focus();
  }
  function clearReveal() {
    _gen++;
    var box = $('stReveal'), el = $('stRevealToken');
    if (el) el.textContent = '';
    if (box) box.style.display = 'none';
  }
  // 回显可见期间 Esc 也清空（关闭路径之一；迟到响应由代次守卫拦下）
  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape') clearReveal();
  });

  /* ── 推理 API 鉴权卡（三态分立：active / policy / enforced；按钮按 policy 渲染） ── */
  function renderInferenceAuth() {
    var el = $('setBody');
    if (!el) return;
    if (_loadError) {
      el.innerHTML = '<p class="if-field-hint">状态加载失败：' + escHtml(_loadError)
        + '（请刷新页面重试；或在本机用 CLI 管理）</p>';
      return;
    }
    if (!_status) { el.innerHTML = '<p class="if-field-hint">加载中…</p>'; return; }
    var s = _status;
    // 本机零门槛边界（每次渲染重申 — 设置页不是登录页）
    var html = '<p class="if-field-hint">本机控制台不设登录 — 能力包安装、部署、切换模型、'
             + '打开本页均不需要密码。以下开关只影响推理 API 客户端与 Key 敏感操作，'
             + '不改变本机零门槛。</p>';
    if (!s.active) {
      html += '<p>密钥存储尚未初始化。开启鉴权将初始化密钥库并生成首个 API key'
           +  '（明文仅回显一次）。开启后所有客户端请求需携带 API key，未携带将 401。</p>'
           +  '<span class="badge warn">实际鉴权：未生效</span>'
           +  '<div class="if-row" style="margin-top:12px">'
           +  '<button type="button" class="btn btn-pri btn-sm" data-action="st-enable">开启鉴权</button></div>';
    } else {
      var policyBadge = s.policy === 'all'
        ? '<span class="badge ok">all — 新策略拦截全部请求</span>'
        : s.policy === 'off'
          ? '<span class="badge warn">off — 迁移宽限（不等于免鉴权）</span>'
          : '<span class="badge info">pools — 仅池化模型要求 key</span>';
      // 实际鉴权徽标按 policy 区分全局/部分（review F3：pools ≠ 未生效）
      var enforcedBadge;
      if (s.policy === 'all') {
        enforcedBadge = '<span class="badge ok">实际鉴权：全部请求生效</span>';
      } else if (s.policy === 'pools') {
        enforcedBadge = '<span class="badge info">实际鉴权：部分生效（仅池化模型要求 key）</span>';
      } else {
        enforcedBadge = s.enforced
          ? '<span class="badge ok">实际鉴权：生效（legacy 鉴权在拦）</span>'
          : '<span class="badge warn">实际鉴权：未生效</span>';
      }
      html += policyBadge + ' ' + enforcedBadge
           +  '<p class="if-field-hint">有效密钥：' + s.key_count + ' 把 — 在「鉴权」页管理</p>';
      // 动作按钮按 policy 渲染（review F3：off 态必须能再开启）
      var buttons = '';
      if (s.policy !== 'all') {
        buttons += '<button type="button" class="btn btn-pri btn-sm" data-action="st-enable">开启鉴权</button> ';
      }
      if (s.policy !== 'off') {
        buttons += '<button type="button" class="btn btn-sec btn-sm" data-action="st-disable">关闭新策略</button>';
      }
      html += '<div class="if-row" style="margin-top:12px">' + buttons + '</div>';
      if (s.policy !== 'all') {
        html += '<p class="if-field-hint">开启后所有客户端请求需携带 API key（未携带将 401）。'
             +  (s.key_count === 0 ? '当前没有有效 key — 请先在「鉴权」页创建替换 key。' : '')
             +  '</p>';
      }
      if (s.policy !== 'off') {
        html += '<p class="if-field-hint">关闭仅回到迁移宽限，保留全部已建 key；可随时再开启。</p>';
      }
    }
    el.innerHTML = html;
  }

  /* ── Key 保护密码卡（未设 → 首设表单；已设 → 会话改密表单） ── */
  function renderPasswordCard() {
    var el = $('pwBody');
    if (!el) return;
    if (_loadError) {
      el.innerHTML = '<p class="if-field-hint">状态加载失败：' + escHtml(_loadError)
        + '（请刷新页面重试。恢复路径：健康库在网关本机运行'
        + ' "iff keys set-password"（保留全部 API key）；仅库损坏才 "iff keys recover"）</p>';
      return;
    }
    if (!_status) { el.innerHTML = '<p class="if-field-hint">加载中…</p>'; return; }
    var html = '';
    if (!_status.password_set) {
      html += '<p class="if-field-hint">本机设置无需任何凭证（issue #47 零门槛）。'
           +  '忘记密码可在网关本机运行 "iff keys set-password"（保留全部 API key）。</p>'
           +  '<div class="if-row" style="margin-top:8px">'
           +  '<input type="password" class="if-input" id="stNewPw" placeholder="新密码（至少 12 字符）"'
           +  ' autocomplete="new-password" style="max-width:320px;flex:1 1 200px">'
           +  '<input type="password" class="if-input" id="stNewPw2" placeholder="再输入一次"'
           +  ' autocomplete="new-password" style="max-width:320px;flex:1 1 200px">'
           +  '<button type="button" class="btn btn-pri btn-sm" data-action="st-set-pw">设置密码</button></div>';
    } else {
      html += '<p class="if-field-hint">修改需控制台会话 — 提交时先用当前密码换取会话，再携 CSRF 提交。'
           +  '忘记密码：网关本机运行 "iff keys set-password"（保留全部 API key）。</p>'
           +  '<div class="if-row" style="margin-top:8px">'
           +  '<input type="password" class="if-input" id="pwCurrent" placeholder="当前密码"'
           +  ' autocomplete="current-password" style="max-width:320px"></div>'
           +  '<div class="if-row" style="margin-top:8px">'
           +  '<input type="password" class="if-input" id="pwNew" placeholder="新密码（至少 12 字符）"'
           +  ' autocomplete="new-password" style="max-width:320px;flex:1 1 200px">'
           +  '<input type="password" class="if-input" id="pwNew2" placeholder="再输入一次"'
           +  ' autocomplete="new-password" style="max-width:320px;flex:1 1 200px">'
           +  '<button type="button" class="btn btn-pri btn-sm" data-action="st-pw-change">修改密码</button></div>';
    }
    el.innerHTML = html;
  }

  function loadStatus() {
    _fetch(URL_STATUS, {}, function (err, j) {
      if (err) {
        if (!err.unauthorized) UI.toast('状态加载失败：' + err.message, 'error');
        _loadError = err.message;   // 两卡渲染错误态（review F7：不留骨架）
        renderInferenceAuth();
        renderPasswordCard();
        return;
      }
      _status = j;
      _loadError = null;
      renderInferenceAuth();
      renderPasswordCard();
    });
  }

  /* ── 动作（window 导出：事件委托与面板测试共用同一入口） ── */
  function doEnable(enforce) {
    // 全吊销 ≠ 首次启用（security.js 同款守卫）：库在但无有效 key 时，
    // 开启会拒绝全体客户端 — 先引导建替换 key
    if (enforce && _status && _status.active && _status.key_count === 0) {
      UI.toast('密钥库已初始化但没有有效 key — 请先在「鉴权」页创建替换 key，再开启鉴权', 'error');
      return;
    }
    var gen = _gen;
    UI.confirm({
      title: enforce ? '开启推理 API 鉴权' : '关闭推理 API 鉴权',
      body: enforce
        ? '开启后所有客户端请求需携带 API key，未携带将 401。首次开启会自动生成一个 key（明文仅回显一次）。'
        : '关闭后新策略进入迁移宽限（不等于免鉴权）；已建 key 全部保留，可随时再开启。',
      danger: false,
      onOk: function () {
        _fetch(URL_ENABLE, { method: 'POST', body: { enforce: enforce } }, function (err, j) {
          if (err) { if (!err.unauthorized) UI.toast('操作失败：' + err.message, 'error'); return; }
          if (j && j.key) showReveal(j.key, gen);   // 首建 key 明文仅本次回显
          loadStatus();                             // 实际鉴权以重读的 status 为准
        });
      },
    });
  }

  function doConsoleSet() {
    var p1El = $('stNewPw'), p2El = $('stNewPw2');
    var p1 = p1El ? p1El.value : '';
    var p2 = p2El ? p2El.value : '';
    if (p1 !== p2) { UI.toast('两次输入的密码不一致', 'error'); return; }
    if (pwBytes(p1) < 12 || pwBytes(p1) > 1024) {
      UI.toast('密码需 12–1024 个 UTF-8 字节（约 12 个字母或 4 个汉字）', 'error');
      return;
    }
    // 首设零凭证（issue #47）：密码只进本请求体，不落任何存储。
    _fetch(URL_CONSOLE_PW, { method: 'POST', body: { new_password: p1 },
                             no401Toast: true }, function (err) {
      if (err) { UI.toast('设置失败：' + err.message, 'error'); return; }
      UI.toast('Key 保护密码已设置', 'ok');
      loadStatus();
    });
  }

  function doPasswordChange() {
    var curEl = $('pwCurrent');
    var p1El = $('pwNew'), p2El = $('pwNew2');
    var cur = curEl ? curEl.value : '';
    var p1 = p1El ? p1El.value : '';
    var p2 = p2El ? p2El.value : '';
    if (p1 !== p2) { UI.toast('两次输入的密码不一致', 'error'); return; }
    if (pwBytes(p1) < 12 || pwBytes(p1) > 1024) {
      UI.toast('密码需 12–1024 个 UTF-8 字节（约 12 个字母或 4 个汉字）', 'error');
      return;
    }
    // 两跳：login（当前密码换会话 + CSRF）→ password（X-CSRF-Token + 新旧密码）
    _fetch(URL_LOGIN, { method: 'POST', body: { password: cur }, no401Toast: true },
           function (err, j) {
      if (err) { UI.toast('当前密码验证失败：' + err.message, 'error'); return; }
      var csrf = j && j.csrf;
      _fetch(URL_PW_CHANGE, { method: 'POST',
                              body: { current_password: cur, new_password: p1 },
                              headers: { 'X-CSRF-Token': csrf } }, function (err2) {
        if (err2) { UI.toast('修改失败：' + err2.message, 'error'); return; }
        UI.toast('Key 保护密码已修改', 'ok');
        loadStatus();
      });
    });
  }

  /* ── 网关控制卡 + 关于卡（E2 自 inference.js 迁入：数据源/行为不变，位置改设置页） ── */
  var CACHE_MAXSIZE = 500;

  function renderGateway() {
    var lm = store.get('local_models') || {};
    var cacheOn = !!lm.cache_enabled;

    // #cacheHits — LRU 生效可见性（方案 A）：真计数器来自 snapshot
    // local_models.cache_stats（ResponseCache.stats()：命中次数 / 在用条目
    // / 上限）。缓存关闭或字段缺失时回退「状态 + 上限」信息性标签。
    var stats = (lm.cache_stats && typeof lm.cache_stats === 'object') ? lm.cache_stats : null;
    var cacheLabel = $('cacheHits');
    if (cacheLabel) {
      if (cacheOn && stats) {
        cacheLabel.textContent = 'LRU 缓存 · 开 · 命中 ' + UI.fmtNum(stats.hits || 0) +
          ' 次 · 在用 ' + (stats.size || 0) + '/' + (stats.max || CACHE_MAXSIZE) + ' 条';
      } else {
        cacheLabel.textContent = 'LRU 缓存 · ' + (cacheOn ? '开' : '关') + ' · 上限 ' + CACHE_MAXSIZE + ' 条';
      }
    }

    // #cacheToggle — 按钮文本随状态翻转
    var tog = $('cacheToggle');
    if (tog) {
      tog.textContent = cacheOn ? '关闭' : '开启';
      tog.setAttribute('aria-pressed', String(cacheOn));
      tog.classList.toggle('btn-pri', !cacheOn);
      tog.classList.toggle('btn-sec', cacheOn);
    }

    // #autoSwitchMeta / #autoSwitchToggle — R-AS 自动切换（snapshot local_models.auto_switch）
    // source: env=环境变量锁定（重启后回到 env 值）/ file=iff.yaml / default=默认开
    var as = (lm.auto_switch && typeof lm.auto_switch === 'object') ? lm.auto_switch : null;
    var asOn = !!(as && as.enabled);
    var asSrcLabel = { env: 'env 锁定', file: 'iff.yaml', default: '默认' }[as ? as.source : ''] || '默认';
    var asMeta = $('autoSwitchMeta');
    if (asMeta) {
      asMeta.textContent = '自动切换 · ' + (asOn ? '开' : '关') + ' · 来源 ' + asSrcLabel;
    }
    var asTog = $('autoSwitchToggle');
    if (asTog) {
      asTog.textContent = asOn ? '关闭' : '开启';
      asTog.setAttribute('aria-pressed', String(asOn));
      asTog.classList.toggle('btn-pri', !asOn);
      asTog.classList.toggle('btn-sec', asOn);
    }

    // #rlMeta/#rlBadge — R11b：速率限制只读指示器（snapshot local_models.rate_limit）
    // 徽章：observe=warn「观察中」（超限只记日志）/ reject=ok「生效中」（超限 429）；
    // 副标题：实际生效的并发排队上限 + RPM 门状态。字段缺失（旧 proxy/异常）→ 回退
    // 静态标签「配置见 iff.yaml」。刻意无按钮/action：配置改动走 iff.yaml + 重启。
    var rlData = (lm.rate_limit && typeof lm.rate_limit === 'object') ? lm.rate_limit : null;
    var rlMeta = $('rlMeta');
    var rlBadge = $('rlBadge');
    var rlBadgeText = $('rlBadgeText');
    if (!rlData) {
      // 字段缺失（旧 proxy / 异常）→ 回退静态标签（不白屏）
      if (rlMeta) rlMeta.textContent = '配置见 iff.yaml';
      if (rlBadge) rlBadge.className = 'badge';
      if (rlBadgeText) rlBadgeText.textContent = '—';
    } else {
      // RPM 门：server_rpm 优先（整站门）；=0 时看 model_rpm_default（每模型门）；都 0 → 关
      // （global_max_concurrent 为 describe() 预留契约字段，当前 UI 不渲染，勿误删）
      var rpmText = rlData.server_rpm > 0 ? '每分钟限流 ≤ ' + rlData.server_rpm + ' 次'
        : (rlData.model_rpm_default > 0 ? '每分钟限流 ≤ ' + rlData.model_rpm_default + ' 次（每模型）'
                                        : '每分钟限流 关');
      var concText = (rlData.max_concurrent > 0) ? '并发排队 ' + rlData.max_concurrent + ' 路' : '并发排队 关';
      if (rlMeta) rlMeta.textContent = concText + ' · ' + rpmText;
      var isReject = rlData.mode === 'reject';
      if (rlBadge) rlBadge.className = 'badge ' + (isReject ? 'ok' : 'warn');
      if (rlBadgeText) rlBadgeText.textContent = isReject ? '生效中' : '观察中';
    }
  }

  /* 关于卡：版本（store 顶层 version 键 —— fetchSnapshot 把 /api/snapshot
   * 归一化为顶层 version，#navVer 同源；snap.system 拆解后不入库，无 'system'
   * 键）+ 快照 rev（sync_meta.rev，etag 前 8 位）。
   * 字段缺失 → 「—」占位，不白屏。 */
  function renderAbout() {
    var v = store.get('version');
    var ver = $('aboutVersion');
    if (ver) ver.textContent = v ? 'v' + v : '—';
    var sm = store.get('sync_meta') || {};
    var rev = $('aboutRev');
    if (rev) rev.textContent = sm.rev || '—';
  }

  function renderGatewayAbout() {
    renderGateway();
    renderAbout();
  }

  /* ── 缓存开关切换 ── */
  async function toggleCache() {
    try {
      var res = await fetch('/admin/cache/toggle', {
        method: 'POST',
        headers: UI.adminHeaders(),
      });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      var j = await res.json();
      UI.toast(j && j.cache_enabled ? '缓存已开启' : '缓存已关闭', 'ok');
      store.forceRefresh();
    } catch (e) {
      UI.toast('缓存切换失败: ' + (e && e.message ? e.message : e), 'error');
    }
  }

  /* ── 自动切换开关（R-AS：立即生效，无需重启 proxy） ── */
  async function toggleAutoSwitch() {
    try {
      var res = await fetch('/admin/auto-switch/toggle', {
        method: 'POST',
        headers: UI.adminHeaders(),
      });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      var j = await res.json();
      var msg = j && j.auto_switch ? '自动切换已开启' : '自动切换已关闭';
      if (j && j.hint) UI.toast(msg + '（' + j.hint + '）', 'info');
      else UI.toast(msg, 'ok');
      store.forceRefresh();
    } catch (e) {
      UI.toast('自动切换切换失败: ' + (e && e.message ? e.message : e), 'error');
    }
  }

  /* ── 事件委托（无 inline onclick） ── */
  function onClick(ev) {
    var btn = ev.target.closest('[data-action]');
    if (!btn || btn.disabled) return;
    var act = btn.getAttribute('data-action');
    if (act === 'st-enable') doEnable(true);
    else if (act === 'st-disable') doEnable(false);
    else if (act === 'st-set-pw') doConsoleSet();
    else if (act === 'st-pw-change') doPasswordChange();
    else if (act === 'cache-toggle') toggleCache();
    else if (act === 'auto-switch-toggle') toggleAutoSwitch();
    else if (act === 'st-copy-key') {
      var el = $('stRevealToken');
      if (el && el.textContent) {
        navigator.clipboard.writeText(el.textContent).then(function () {
          UI.toast('已复制到剪贴板（明文仍在页面上，保存后请关闭）', 'ok');
        }, function () {
          UI.toast('复制失败 — 请手动选择文本复制', 'error');
        });
      }
    }
    else if (act === 'st-dismiss-key') clearReveal();
  }

  /* ── 注册 ── */
  window.tabRenderers = window.tabRenderers || {};
  window.tabRenderers['tab-settings'] = function () {
    clearReveal();          // 每次进入先清空（迟到响应由代次守卫丢弃）
    loadStatus();
    renderGatewayAbout();   // 网关控制卡 + 关于卡（E2 迁入）
  };
  if (store && store.on) {
    store.on('tab_active', function (tab) {
      var on = (store && typeof store.isGroupActive === 'function')
        ? store.isGroupActive('tab-settings') : (tab === 'tab-settings');
      if (on) {
        clearReveal();
        loadStatus();
        renderGatewayAbout();
      } else {
        clearReveal();   // 切页不留明文
      }
    });
    // snapshot 到达时刷新网关控制卡（cache_stats 命中数等实时字段）
    store.on('sync_meta', function () {
      var on = (store && typeof store.isGroupActive === 'function')
        ? store.isGroupActive('tab-settings') : false;
      if (on) renderGatewayAbout();
    });
  }
  document.addEventListener('click', function (ev) {
    if (ev.target && ev.target.closest && ev.target.closest('#tab-settings')) onClick(ev);
  });
  window.doEnable = doEnable;
  window.doConsoleSet = doConsoleSet;
  window.doPasswordChange = doPasswordChange;
  window.toggleCache = toggleCache;
  window.toggleAutoSwitch = toggleAutoSwitch;
})();

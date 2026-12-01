/* InferFabric Console — UI helpers (v2)
 * window.UI: toast / confirm / skeleton / 格式化 / icon / adminHeaders
 * 零 emoji（SVG 图标）、数字等宽 tabular-nums。
 * 依赖：base.html 提供 #toast、#confirmModal 容器与 SVG symbol defs。
 */
(function () {
  'use strict';

  var TOAST_KEY = 'toast';
  var _toastTimer = null;

  /* ── Toast（DOM 与旧 showToast 一致：#toast，2.8s 自动消失） ── */
  function toast(msg, kind) {
    var el = document.getElementById(TOAST_KEY);
    if (!el) return;
    el.textContent = msg;
    var cls = kind || 'info';
    if (cls === 'success') cls = 'ok';   // 别名归一
    el.className = 'toast-banner ' + cls + ' show';
    if (_toastTimer) clearTimeout(_toastTimer);
    _toastTimer = setTimeout(function () {
      el.classList.remove('show');
    }, 2800);
  }

  /* ── 确认弹窗（渲染进 #confirmModal，danger → 红色主按钮） ── */
  function confirm(opts) {
    opts = opts || {};
    var holder = document.getElementById('confirmModal');
    if (!holder) { // 无容器兜底：原生确认
      var ok = window.confirm(opts.title + (opts.body ? '\n' + opts.body : ''));
      if (ok && typeof opts.onOk === 'function') opts.onOk();
      return;
    }
    var danger = !!opts.danger;
    holder.innerHTML =
      '<div class="if-modal-backdrop">' +
        '<div class="if-modal" role="dialog" aria-modal="true">' +
          '<div class="if-modal-title"></div>' +
          '<div class="if-modal-body"></div>' +
          '<div class="if-modal-actions">' +
            '<button class="btn btn-sec" data-act="cancel">取消</button>' +
            '<button class="btn ' + (danger ? 'btn-danger' : 'btn-pri') + '" data-act="ok">' +
              (danger ? '确认执行' : '确认') +
            '</button>' +
          '</div>' +
        '</div>' +
      '</div>';
    holder.style.display = '';
    holder.querySelector('.if-modal-title').textContent = opts.title || '确认操作';
    holder.querySelector('.if-modal-body').textContent = opts.body || '';
    if (danger) holder.querySelector('.if-modal-title').style.color = 'var(--crit)';

    function close() {
      holder.style.display = 'none';
      holder.innerHTML = '';
      document.removeEventListener('keydown', onKey);
    }
    function onKey(e) {
      if (e.key === 'Escape') close();
      if (e.key === 'Enter') { close(); if (typeof opts.onOk === 'function') opts.onOk(); }
    }
    // Click listener attaches to the backdrop child (destroyed by holder.innerHTML=''
    // in close()), NOT the persistent holder — otherwise each confirm() accumulates
    // a listener on #confirmModal and stale onOk closures re-fire on later confirms.
    var backdrop = holder.querySelector('.if-modal-backdrop');
    function onBackdropClick(e) {
      var act = e.target.getAttribute && e.target.getAttribute('data-act');
      if (act === 'ok') { close(); if (typeof opts.onOk === 'function') opts.onOk(); }
      else if (act === 'cancel') { close(); }
      else if (e.target === backdrop) { close(); }
    }
    if (backdrop) backdrop.addEventListener('click', onBackdropClick);
    document.addEventListener('keydown', onKey);
    var okBtn = holder.querySelector('[data-act="ok"]');
    if (okBtn) okBtn.focus();
  }

  /* ── Skeleton（shimmer 占位：rows 行） ── */
  function skeleton(el, rows) {
    if (!el) return;
    var n = rows || 3;
    var html = '<div class="skeleton">';
    for (var i = 0; i < n; i++) html += '<div class="skeleton-row"></div>';
    html += '</div>';
    el.innerHTML = html;
  }

  /* ── 格式化 helper ── */
  function fmtGB(mb) {
    if (mb == null || isNaN(mb)) return '—';
    return (Number(mb) / 1024).toFixed(1);
  }

  // = 旧 ovFormatUptime（行为不变）
  function fmtDur(sec) {
    if (sec == null || sec === undefined) return '—';
    var d = Math.floor(sec / 86400),
        h = Math.floor((sec % 86400) / 3600),
        m = Math.floor((sec % 3600) / 60),
        s = Math.floor(sec % 60);
    var out = '';
    if (d) out += d + 'd ';
    if (h) out += h + 'h ';
    out += m + 'm ' + s + 's';
    return out;
  }

  function fmtNum(n) {
    if (n == null || n === '' || isNaN(n)) return '—';
    return Number(n).toLocaleString();
  }

  /* ── 内联 SVG 图标（<svg><use href="#s-...">） ── */
  function icon(name, size) {
    size = size || 16;
    return '<svg width="' + size + '" height="' + size + '"><use href="#s-' + name + '"/></svg>';
  }

  /* ── adminHeaders（issue #47：控制面零凭证 — 只带 Content-Type；
   * 凭证头/#凭证输入框概念已删除，所有面板统一经此取请求头） ── */
  function adminHeaders() {
    return { 'Content-Type': 'application/json' };
  }

  window.UI = {
    toast: toast,
    confirm: confirm,
    skeleton: skeleton,
    fmtGB: fmtGB,
    fmtDur: fmtDur,
    fmtNum: fmtNum,
    icon: icon,
    adminHeaders: adminHeaders,
  };

  /* ── HTML 转义（供 UITabs.render 等字符串装配复用） ── */
  function escHtml(s) {
    if (s == null) return '';
    return String(s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  /* ── 页内 Tab 助手（P1a）：role=tablist + roving tabindex + localStorage ──
   * 契约（docs/superpowers/plans/2026-11-30-dashboard-p1a-tabs.md Task 1）：
   * render 出 aria 结构；bind 挂 click/键盘（移动即选中，不绕回）；切换只
   * 翻 DOM/持久化，调用方负责面板显隐之外的取数（本助手零 fetch）。 */
  var UITabs = {
    // render(listId, label, tabs, active, prefix[, panelPrefix])
    // panelPrefix：面板 id 前缀与 tab 前缀不同构时使用（如路由页 tab=rpool-*、
    // panel=mppanel-*）；单个 tab 亦可用 t.panel 整体覆盖 aria-controls。
    render: function (listId, label, tabs, active, prefix, panelPrefix) {
      var pp = panelPrefix || prefix;
      var html = '<div class="pg-tabs" role="tablist" id="' + escHtml(listId) +
        '" aria-label="' + escHtml(label) + '">';
      for (var i = 0; i < tabs.length; i++) {
        var t = tabs[i];
        var sel = t.id === active;
        html += '<button type="button" class="pg-tab' + (sel ? ' on' : '') +
          '" role="tab" id="' + escHtml(prefix) + '-tab-' + escHtml(t.id) +
          '" aria-controls="' + escHtml(t.panel || (pp + '-panel-' + t.id)) +
          '" aria-selected="' + (sel ? 'true' : 'false') +
          '" tabindex="' + (sel ? '0' : '-1') +
          '" data-tab-id="' + escHtml(t.id) + '"' +
          (t.title ? ' title="' + escHtml(t.title) + '"' : '') + '>' +
          escHtml(t.label) +
          (t.badge != null ? ' <span class="pg-tab-badge">' + escHtml(t.badge) + '</span>' : '') +
          '</button>';
      }
      return html + '</div>';
    },
    resolve: function (tabs, wanted) {
      if (!tabs || !tabs.length) return null;
      if (wanted) {
        for (var i = 0; i < tabs.length; i++) if (tabs[i].id === wanted) return wanted;
      }
      return tabs[0].id;
    },
    read: function (key) {
      try { return localStorage.getItem(key); } catch (e) { return null; }
    },
    write: function (key, value) {
      try { localStorage.setItem(key, String(value)); } catch (e) { /* 存储禁用不致命 */ }
    },
    apply: function (root, activeId) {
      var tabs = root.querySelectorAll('[role="tab"]');
      for (var i = 0; i < tabs.length; i++) {
        var sel = tabs[i].getAttribute('data-tab-id') === activeId;
        tabs[i].setAttribute('aria-selected', sel ? 'true' : 'false');
        tabs[i].setAttribute('tabindex', sel ? '0' : '-1');
        // 高亮随选择移动（7.12.34 生产实证：只翻 aria 时 .on 停在初始 tab，
        // 池 Tab/引擎 Tab/厂商 chips 高亮与已切内容分离）
        tabs[i].classList.toggle('on', sel);
      }
      var panels = root.querySelectorAll('[role="tabpanel"]');
      for (var j = 0; j < panels.length; j++) {
        panels[j].hidden = panels[j].getAttribute('data-tab-id') !== activeId;
      }
    },
    bind: function (container, opts) {
      // applyRoot：面板在容器外时的应用根（如 tabsWrap 在上、panels 在下）
      var applyRoot = opts.applyRoot || container;
      var state = { active: UITabs.resolve(opts.tabs, opts.active) };
      function setActive(id, focusIt) {
        if (!id || id === state.active) return;
        // filter 允许名单（终审 M1）：容器内有外来 data-tab-id 祖先时
        // （chips 委托在 #cloudModelsList，祖先 #infCloudGroup="cloud"），
        // 只认调用方声明的 id 集
        if (typeof opts.filter === 'function' && !opts.filter(id)) return;
        state.active = id;
        UITabs.apply(applyRoot, id);
        if (opts.storageKey) UITabs.write(opts.storageKey, id);
        if (focusIt) {
          var tabs = container.querySelectorAll('[role="tab"]');
          for (var i = 0; i < tabs.length; i++) {
            if (tabs[i].getAttribute('data-tab-id') === id) { tabs[i].focus(); break; }
          }
        }
        if (typeof opts.onPick === 'function') opts.onPick(id);
      }
      container.addEventListener('click', function (ev) {
        // 终审 I1：tab 按钮内 badge span 是真实热区 —— 爬 closest 命中所属
        // tab，不做 closest 的合成 target 回落 getAttribute（测试 harness 兼容）
        var t = ev.target;
        var from = (t && typeof t.closest === 'function')
          ? t.closest('[data-tab-id]') : null;
        var id = from ? from.getAttribute('data-tab-id')
          : (t && t.getAttribute && t.getAttribute('data-tab-id'));
        if (id) setActive(id, false);
      });
      container.addEventListener('keydown', function (ev) {
        var key = ev && ev.key;
        if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].indexOf(key) < 0) return;
        var id = ev.target && ev.target.getAttribute && ev.target.getAttribute('data-tab-id');
        if (!id) return;
        var ids = container.querySelectorAll('[role="tab"]');
        var order = [];
        for (var i = 0; i < ids.length; i++) order.push(ids[i].getAttribute('data-tab-id'));
        var cur = order.indexOf(id);
        if (cur < 0) return;
        var next = cur;
        if (key === 'ArrowRight') next = Math.min(cur + 1, order.length - 1);
        else if (key === 'ArrowLeft') next = Math.max(cur - 1, 0);
        else if (key === 'Home') next = 0;
        else if (key === 'End') next = order.length - 1;
        if (ev.preventDefault) ev.preventDefault();
        if (next !== cur) setActive(order[next], true);
      });
      return {
        active: function () { return state.active; },
        set: setActive,
        // sync：重建后对齐内部状态（DOM 已由渲染方写好，只同步不落 DOM）
        sync: function (id) { if (id) state.active = id; },
      };
    },
  };
  window.UITabs = UITabs;

  // 兼容别名：旧 showToast 调用点（legacy 调用方兼容）
  window.showToast = toast;
})();

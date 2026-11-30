"""dashboard UX v3 B2 — 请求日志工作台行为契约（node vm，无网络/DOM）。

规格：docs/superpowers/plans/2026-11-27-dashboard-ux-v3-impl.md B2 +
specs/dashboard-ux-v3/interface-contract.md §B。
被测对象：inferfabric/dashboard/js/requests.js（与真实 store.js/router.js 同装，
harness 结构对齐 test_router.py 的 _STORE_ROUTER_HARNESS：readyState='loading'
推迟 store 轮询，router 在脚本加载时即 boot，requests.js 靠 store.on 回放取数）。

契约要点（B1 window 端点消费方）：
- 深链过滤参数 → 控件态 + 恰一次取数；URL 与 store.route_params 单源
- 红色失败计数（total/failed_total）；列选择 iff_req_cols 持久化；协议列取消
- 分页用首次响应固定 until；Live 仅在可见+开启+第一页时轮询；离页停止
- 迟到响应按序失效（切筛选/离页不被覆盖）；加载/空/失败三态
- 池/非池展开（安全投影「—」）；异常关联标注「按模型/时间推断」
"""

import json
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[3]
JS = ROOT / "inferfabric" / "dashboard" / "js"
REQUESTS_JS = JS / "requests.js"
STORE_JS = JS / "store.js"
ROUTER_JS = JS / "router.js"

_HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));

// ── localStorage / location / hashchange 桩（与 test_router.py 组合 harness 同款）──
function makeStorage(opts) {
  const map = Object.assign({}, (opts && opts.data) || {});
  return {
    getItem: (k) => (Object.prototype.hasOwnProperty.call(map, k) ? map[k] : null),
    setItem: (k, v) => { map[k] = String(v); },
    removeItem: (k) => { delete map[k]; },
    _map: map,
  };
}
const storage = makeStorage(input.storage);
let hashValue = input.hash || '';
let hashListener = null;
const location = {
  get hash() { return hashValue; },
  set hash(v) { if (v === hashValue) return; hashValue = v; if (hashListener) hashListener(); },
  replace(url) { const i = url.indexOf('#'); hashValue = i >= 0 ? url.slice(i) : ''; },
};

// ── 元素桩：已知壳节点 + 未知 id 自动补建（requests.js 工作台控件） ──
function makeEl(id, attrs) {
  const classes = new Set();
  const listeners = {};
  const attribs = Object.assign({}, attrs || {});
  const el = {
    id, _classes: classes, _attrs: attribs,
    value: '', disabled: false, hidden: false, title: '', checked: false,
    innerHTML: '', textContent: '',
    classList: {
      add: (...cs) => cs.forEach((c) => classes.add(c)),
      remove: (...cs) => cs.forEach((c) => classes.delete(c)),
      toggle: (c, on = !classes.has(c)) => { if (on) classes.add(c); else classes.delete(c); },
      contains: (c) => classes.has(c),
    },
    addEventListener: (t, fn) => { (listeners[t] = listeners[t] || []).push(fn); },
    removeEventListener: () => {},
    setAttribute: (k, v) => { attribs[k] = v; },
    removeAttribute: (k) => { delete attribs[k]; },
    getAttribute: (k) => (k in attribs ? attribs[k] : null),
    querySelector: () => null,
    querySelectorAll: (sel) => {
      // I1 保焦查找：requests.js 渲染后在 reqTable 内查 tr[data-req-id]——
      // 桩按 innerHTML 中的 req_id 合成行 stub（focus 落 focusLog）
      if (String(sel).indexOf('data-req-id') >= 0 && el.innerHTML) {
        const ids = [...el.innerHTML.matchAll(/data-req-id="([^"]+)"/g)].map((m) => m[1]);
        return ids.map((rid) => { const r = makeEl('row-' + rid); r._attrs['data-req-id'] = rid; return r; });
      }
      return [];
    },
    // F2：委托命中桩——行 stub 需 closest('tr[data-req-id]') 命中自身
    closest: (sel) => (attribs['data-req-id'] != null &&
                       String(sel).indexOf('data-req-id') >= 0) ? el : null,
    contains: () => true,   // 行 stub 按表内构造（I1 守卫 el.contains(activeElement) 为真）
    focus: () => { focusLog.push(id); }, appendChild: () => {},
    _fire(type, ev) { (listeners[type] || []).forEach((fn) => fn(ev || { target: el })); },
    _listeners: listeners,
    style: {}, options: [],
  };
  return el;
}
const elCache = {};
const focusLog = [];           // F 期终审 I1：focus() 调用记录（元素 id 序列）
const el = (id) => { if (!elCache[id]) elCache[id] = makeEl(id); return elCache[id]; };

const panels = {};
for (const v of ['status', 'requests', 'usage', 'routing', 'models', 'config']) {
  panels['tab-' + v] = makeEl('tab-' + v);
}
const configSections = ['cloud', 'auth'].map((s) => makeEl('sub-' + s, { 'data-sub': s }));
panels['tab-config'].querySelectorAll = (sel) => sel === '[data-sub]' ? configSections : [];
const btnStatus = makeEl('nav-status', { 'data-tab': 'tab-status' });
const btnRequests = makeEl('nav-requests', { 'data-tab': 'tab-requests' });
const navButtons = [btnStatus, btnRequests];
const els = {
  'modeBadge': makeEl('modeBadge'), 'syncMeta': makeEl('syncMeta'), 'navVer': makeEl('navVer'),
  'apiErrorBanner': makeEl('apiErrorBanner'), 'switchOverlay': makeEl('switchOverlay'),
  'switchOverlayMsg': makeEl('switchOverlayMsg'), 'sidebarStatusDot': makeEl('sidebarStatusDot'),
  'sidebarSyncTxt': makeEl('sidebarSyncTxt'), 'themeToggle': makeEl('themeToggle'),
};
const document = {
  readyState: 'loading',   // 推迟 store 自身 boot 与轮询（避免定时器干扰）
  activeElement: null,     // F 期终审 I1：聚焦行跨渲染保焦的被测源
  documentElement: { getAttribute: () => null, setAttribute: () => {}, removeAttribute: () => {} },
  getElementById: (id) => panels[id] || els[id] || el(id),
  querySelectorAll: (sel) => {
    if (sel === '.tab-content') return Object.values(panels);
    if (sel === '.if-nav-item') return navButtons;
    return [];
  },
  querySelector: (sel) => {
    const m = /data-tab="([^"]+)"/.exec(sel);
    return m ? (navButtons.find((b) => b._attrs['data-tab'] === m[1]) || null) : null;
  },
  addEventListener: () => {}, removeEventListener: () => {},
  body: { classList: { toggle: () => {} }, appendChild: () => {} },
};
const window = {
  addEventListener: (ev, fn) => { if (ev === 'hashchange') hashListener = fn; },
  // 终审 I1：窄屏有效列集（matchMedia 桩；未设 = 宽屏语义）
  matchMedia: input.narrow ? () => ({ matches: true, addEventListener: () => {} }) : undefined,
};

// ── 可编程 fetch：/api/request_log 走脚本队列，/api/anomalies 独立脚本，
// 其余（snapshot）计数放行 ──
const requests = [];
let snapshotFetches = 0;
let anomaliesFetches = 0;
let keyPd = 0;                 // F2：keydown preventDefault 计数
const pending = [];            // {resolve, spec}
const queue = (input.responses || []).slice();
function respond(spec) {
  if (spec.error) return Promise.reject(new Error('fetch fail'));
  return Promise.resolve({ ok: true, status: 200, json: async () => spec.json });
}
const fetch = (url) => {
  const u = String(url);
  if (u.indexOf('/api/anomalies') === 0) {
    anomaliesFetches += 1;
    return respond({ json: input.anomaliesJson || { events: [] } });
  }
  if (u.indexOf('/api/request_log') !== 0) {
    snapshotFetches += 1;
    return respond({ json: input.snapshotJson || {} });
  }
  requests.push(u);
  const spec = queue.shift();
  if (!spec) return Promise.reject(new Error('no scripted response'));
  if (spec.wait) return new Promise((res) => pending.push({ resolve: res, spec }));
  return respond(spec);
};

const intervals = [];
const ctx = {
  window, document, location, localStorage: storage, console,
  setTimeout: () => 0, clearTimeout: () => {},
  setInterval: (fn, ms) => { intervals.push({ fn, ms }); return intervals.length; },
  clearInterval: (id) => { if (intervals[id - 1]) intervals[id - 1].dead = true; },
  fetch,
};
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);   // store.js
vm.runInNewContext(fs.readFileSync(process.argv[3], 'utf8'), ctx);   // router.js（加载即 boot）
assert.ok(window.store && window.ifRouter, 'store and router must load');
if (!fs.existsSync(process.argv[4])) { console.error('requests.js missing'); process.exit(3); }
vm.runInNewContext(fs.readFileSync(process.argv[4], 'utf8'), ctx);   // requests.js
assert.ok(window.ifRequests, 'requests.js must expose window.ifRequests');

const drain = async (n = 6) => { for (let i = 0; i < n; i++) await new Promise((r) => setImmediate(r)); };

async function run() {
await drain();   // 先泵掉装载期取数（浏览器语义：用户点击必发生在首渲之后）
for (const step of (input.steps || [])) {
  if (step.hashChange) { hashValue = step.hashChange; if (hashListener) hashListener(); }
  if (step.seedStore) for (const [k, v] of Object.entries(step.seedStore)) window.store.set(k, v);
  if (step.setValue) { el(step.setValue[0]).value = step.setValue[1]; el(step.setValue[0])._fire('change'); }
  if (step.fire) el(step.fire[0])._fire(step.fire[1]);
  if (step.click) el(step.click)._fire('click');
  if (step.expand) window.ifRequests.expand(step.expand);
  if (step.focusRow) {
    // I1：把行 stub 设为 document.activeElement（键盘用户 Tab 聚焦行的语义）
    const row = makeEl('focused-' + step.focusRow);
    row._attrs['data-req-id'] = step.focusRow;
    document.activeElement = row;
  }
  if (step.key) {
    // F2：行 keydown（委托到 reqTable；行 stub 带 data-req-id，closest 命中自身）
    const row = makeEl('kd-row');
    row._attrs['data-req-id'] = step.key.reqId;
    el('reqTable')._fire('keydown', {
      key: step.key.key, target: row,
      preventDefault: () => { keyPd += 1; },
    });
  }
  if (step.flush !== undefined) {
    const idx = step.flush;
    assert.ok(pending[idx], 'no pending fetch #' + idx);
    pending[idx].done = true;
    pending[idx].resolve({ ok: true, status: 200, json: async () => pending[idx].spec.json });
  }
  if (step.advanceTimers) {
    for (let i = 0; i < step.advanceTimers; i++)
      for (const t of intervals) if (!t.dead && t.ms === (step.timerMs || 5000)) t.fn();
  }
  if (step.forceRefresh) { window.store.forceRefresh(); }
  await drain();   // 每步后泵微任务（auto-resolve fetch / 状态落地）
}
await drain();       // 无 steps 场景同样泵到位再取快照
const reqTable = el('reqTable');
const out = {
  requests, snapshotFetches, anomaliesFetches,
  pendingCount: pending.filter((p) => !p.done).length,
  tableHTML: reqTable.innerHTML,
  countHTML: el('reqCountLine').innerHTML,
  pageInfo: el('reqPageInfo').textContent,
  prevDisabled: el('reqPrev').disabled, nextDisabled: el('reqNext').disabled,
  liveOn: el('reqLiveBtn').classList.contains('on'),
  windowOn: ['1h', '24h', '7d'].filter((w) => el('reqWin-' + w).classList.contains('on')),
  statusValue: el('reqStatus').value, modelValue: el('reqModel').value,
  agentValue: el('reqAgent') ? el('reqAgent').value : null,
  searchValue: el('reqSearch').value,
  colsChecked: Object.fromEntries(['time', 'status', 'model', 'agent', 'tokens', 'dur', 'cache']
    .map((k) => [k, el('reqCol-' + k).checked])),
  modelOptions: (el('reqModel').innerHTML.match(/<option value="([^"]*)"/g) || [])
    .map((s) => /<option value="([^"]*)"/.exec(s)[1]),
  colsMenuHTML: el('reqColsMenu').innerHTML,
  cols: (() => { try { return JSON.parse(storage.getItem('iff_req_cols')); } catch (e) { return null; } })(),
  hash: hashValue,
  liveMs: intervals.filter((t) => !t.dead).map((t) => t.ms),
  keydownPd: keyPd,
  focusLog: focusLog.slice(),
  consoleErrors: [],
};
console.log(JSON.stringify(out));
}
run().catch((e) => { console.error(e && e.stack || e); process.exitCode = 1; });
"""


def _run_harness(tmp_path, payload):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    for p in (STORE_JS, ROUTER_JS):
        if not p.exists():
            pytest.fail(f"{p.name} missing")
    if not REQUESTS_JS.exists():
        pytest.fail("requests.js missing (B2 not implemented)")
    harness = tmp_path / "requests_panel_harness.js"
    harness.write_text(_HARNESS, encoding="utf-8")
    proc = subprocess.run(
        [node, str(harness), str(STORE_JS), str(ROUTER_JS), str(REQUESTS_JS)],
        input=json.dumps(payload).encode(), capture_output=True, timeout=60)
    if proc.returncode != 0:
        raise AssertionError(
            f"harness failed rc={proc.returncode}\nSTDERR:{proc.stderr.decode()[-2000:]}")
    return json.loads(proc.stdout.decode())


def _log_row(req_id, ts, model="m1", status=200, pool=None, agent="claude-code"):
    return {"req_id": req_id, "timestamp": ts, "model": model, "status": status,
            "tokens_in": 100, "tokens_in_cached": 50, "tokens_out": 20,
            "ttft_ms": 120.0, "duration_ms": 900.0, "route": "local",
            "key_name": "k",
            "error": "" if (status is None or status < 400) else "upstream 5xx",
            "agent": agent, "ua": "ua/1", "pool": pool}


_RESP_OK = {"json": {"logs": [
    _log_row("iff-1", 1700000000.0, pool={
        "name": "web", "route_kind": "local", "target_port": None,
        "retry_count": 2, "fallback_count": 1}),
    _log_row("iff-2", 1699999900.0, model="m2", status=503, pool=None)],
    "count": 2, "total": 1284, "failed_total": 37, "until": 1000.0}}


# ── 深链与控件态 ─────────────────────────────────────────────────

def test_deep_link_filters_applied_once(tmp_path):
    out = _run_harness(tmp_path, {
        "hash": "#/requests?window=1h&status=4xx&model=m1",
        "responses": [_RESP_OK],
        "steps": [{"seedStore": {"local_models": ["m1", "m2"]}}],
    })
    assert len(out["requests"]) == 1, out["requests"]
    from urllib.parse import urlparse, parse_qs
    q = parse_qs(urlparse(out["requests"][0]).query)
    assert q["window"] == ["1h"] and q["status"] == ["4xx"] and q["model"] == ["m1"]
    assert q["limit"] == ["50"] and q["offset"] == ["0"]
    assert out["windowOn"] == ["1h"]
    assert out["statusValue"] == "4xx" and out["modelValue"] == "m1"
    assert "m1" in out["modelOptions"] and "m2" in out["modelOptions"]
    assert "1,284" in out["countHTML"] and "37" in out["countHTML"]


# ── 计数、三态与迟到响应 ─────────────────────────────────────────

def test_failed_counter_and_three_states(tmp_path):
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [{"wait": True, "json": {"logs": [], "count": 0,
                                               "total": 0, "failed_total": 0,
                                               "until": 5.0}}],
        "steps": [],
    })
    assert "skeleton" in out["tableHTML"] or "加载" in out["tableHTML"]   # 加载态
    out2 = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [{"json": {"logs": [], "count": 0, "total": 0,
                                "failed_total": 0, "until": 5.0}}],
        "steps": [],
    })
    assert "暂无" in out2["tableHTML"]                                    # 空态
    out3 = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [{"error": True}],
        "steps": [],
    })
    assert "读取失败" in out3["tableHTML"]                                # 失败态


def test_late_response_discarded_on_filter_change(tmp_path):
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [
            {"wait": True, "json": {"logs": [_log_row("stale-1", 1.0, model="old")],
                                    "count": 1, "total": 1, "failed_total": 0,
                                    "until": 1.0}},
            {"wait": True, "json": {"logs": [_log_row("fresh-1", 2.0, model="new")],
                                    "count": 1, "total": 1, "failed_total": 0,
                                    "until": 2.0}},
        ],
        "steps": [
            {"setValue": ["reqStatus", "2xx"]},   # 触发新取数（#1 在途）
            {"flush": 0},                          # 旧响应迟到 → 不得覆盖
            {"flush": 1},                          # 新响应落地
        ],
    })
    assert len(out["requests"]) == 2
    assert "stale-1" not in out["tableHTML"]
    assert "fresh-1" in out["tableHTML"]


# ── 分页与固定 until ─────────────────────────────────────────────

def test_pagination_uses_fixed_until(tmp_path):
    logs = [_log_row(f"p{i}", 1700000000.0 - i) for i in range(50)]
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [
            {"json": {"logs": logs, "count": 50, "total": 120,
                      "failed_total": 5, "until": 1000.0}},
            {"json": {"logs": logs, "count": 50, "total": 120,
                      "failed_total": 5, "until": 1000.0}},
            {"json": {"logs": logs[:20], "count": 20, "total": 120,
                      "failed_total": 5, "until": 1000.0}},
        ],
        "steps": [{"click": "reqNext"}, {"click": "reqNext"}],
    })
    assert "until=1000" in out["requests"][1]      # 固定 until，不是服务端当前时刻
    assert "offset=50" in out["requests"][1]
    assert "offset=100" in out["requests"][2]
    assert "until=1000" in out["requests"][2]      # 深页继续沿用同一锚
    assert "3 / 3" in out["pageInfo"]
    assert out["prevDisabled"] is False
    assert out["nextDisabled"] is True             # 第 3/3 页 → 下一页禁用


def test_red_failed_counter_marked(tmp_path):
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [_RESP_OK],
        "steps": [],
    })
    assert "37" in out["countHTML"]
    assert ("bad" in out["countHTML"]) or ("crit" in out["countHTML"])


# ── 列选择 ───────────────────────────────────────────────────────

def test_column_toggle_persists_no_protocol_column(tmp_path):
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [_RESP_OK],
        "steps": [{"click": "reqColsBtn"},
                  {"fire": ["reqCol-cache", "click"]}],
    })
    assert "协议" not in out["tableHTML"]
    for col in ("时间", "状态", "模型", "客户端", "Tokens"):
        assert col in out["tableHTML"]
    assert out["cols"] is not None and "cache" not in out["cols"]
    assert "缓存" not in out["tableHTML"].split("<tbody>")[0]


def test_columns_persist_across_boot(tmp_path):
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "storage": {"data": {"iff_req_cols": json.dumps(["time", "status", "model"])}},
        "responses": [_RESP_OK],
        "steps": [],
    })
    head = out["tableHTML"].split("<tbody>")[0]
    assert "时间" in head and "缓存" not in head and "客户端" not in head


# ── 池展开与异常关联 ─────────────────────────────────────────────

def test_pool_and_nonpool_expansion(tmp_path):
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [_RESP_OK],
        "steps": [{"expand": "iff-1"}],
    })
    assert "web" in out["tableHTML"] and "重试" in out["tableHTML"]
    assert "—" in out["tableHTML"]                      # target_port 「—」
    out2 = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [_RESP_OK],
        "steps": [{"expand": "iff-2"}],
    })
    assert "iff-2" in out2["tableHTML"]


def test_anomaly_correlation_labeled(tmp_path):
    """修复轮：关联数据源是 /api/anomalies 端点（生产无 store 种子）——
    工作台激活时拉取有界环，事件按 模型+状态码+300s 匹配。"""
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [_RESP_OK],
        "anomaliesJson": {"events": [
            {"id": "a1", "ts": 1699999900.0, "model": "m2", "status_code": 503,
             "severity": "error", "message": "上游 503：引擎过载",
             "category": "cloud", "possible_cause": "x", "detail": "y"}]},
        "steps": [{"expand": "iff-2"}],
    })
    assert out["anomaliesFetches"] >= 1            # 数据源是真实端点
    assert "按模型/时间推断" in out["tableHTML"]
    assert "上游 503" in out["tableHTML"]          # 仅展示 message/category 安全字段


# ── 修复轮（fresh-context review #90）────────────────────────────

def test_back_with_pending_filter_discards_stale_write(tmp_path):
    """浏览器后退到已加载数据的筛选态：同键去重命中也必须使在途旧筛选响应
    失效（seq 提升），否则迟到的 4xx 结果覆盖「全部」数据。"""
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [
            {"json": {"logs": [_log_row("all-1", 3.0)], "count": 1, "total": 1,
                      "failed_total": 0, "until": 3.0}},               # 初载
            {"wait": True, "json": {"logs": [_log_row("f-1", 2.0)],
                                    "count": 1, "total": 1,
                                    "failed_total": 0, "until": 2.0}},  # 4xx 在途
        ],
        "steps": [
            {"setValue": ["reqStatus", "4xx"]},
            {"hashChange": "#/requests"},          # 后退（同键去重命中）
            {"flush": 0},                          # 4xx 响应迟到
        ],
    })
    assert out["pendingCount"] == 0
    assert "f-1" not in out["tableHTML"]           # 迟到的旧筛选结果不得覆盖
    assert "all-1" in out["tableHTML"]             # 当前（全部）数据保持


def test_live_tick_skips_while_inflight(tmp_path):
    """Live 单飞：前一取数在途时 tick 跳过（计划全局约束 3：不并发放大）。"""
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [
            {"wait": True, "json": {"logs": [_log_row("a", 1.0)], "count": 1,
                                    "total": 1, "failed_total": 0, "until": 1.0}},
        ],
        "steps": [{"advanceTimers": 2}],           # 两个 tick 落在在途窗口内
    })
    assert len(out["requests"]) == 1               # 不并发
    assert out["pendingCount"] == 1


def test_live_enable_from_deep_page_returns_page1(tmp_path):
    """深页开 Live：即回第一页滚动取数（契约「Live 回到第一页」），
    而非停在无轮询的深页。"""
    logs = [_log_row(f"p{i}", 1.0 + i) for i in range(50)]
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "storage": {"data": {"iff_req_live": "0"}},
        "responses": [
            {"json": {"logs": logs, "count": 50, "total": 120,
                      "failed_total": 0, "until": 9.0}},
            {"json": {"logs": logs, "count": 50, "total": 120,
                      "failed_total": 0, "until": 9.0}},             # 第 2 页
            {"json": {"logs": [_log_row("live-1", 5.0)], "count": 1,
                      "total": 1, "failed_total": 0, "until": 5.0}},  # 回第一页
        ],
        "steps": [
            {"click": "reqNext"},
            {"click": "reqLiveBtn"},               # 开 Live
            {"advanceTimers": 1},
        ],
    })
    assert len(out["requests"]) >= 3
    assert "offset=0" in out["requests"][2]
    assert "until=" not in out["requests"][2]      # 滚动窗取数（不带 until）


def test_agent_filter_end_to_end(tmp_path):
    """design §3.2 过滤行含「客户端」：agent 参数端到端（深链 → 查询串 → 控件态）。"""
    out = _run_harness(tmp_path, {
        "hash": "#/requests?agent=claude-code",
        "responses": [_RESP_OK],
        "steps": [{"seedStore": {"local_models": ["m1", "m2"]}}],
    })
    assert "agent=claude-code" in out["requests"][0]
    assert out["agentValue"] == "claude-code"


def test_selected_model_absent_from_catalog_stays_visible(tmp_path):
    """选中的模型不在当前目录（退役/云端书签）时注入 option，控件不得显示为空。"""
    out = _run_harness(tmp_path, {
        "hash": "#/requests?model=retired-m",
        "responses": [_RESP_OK],
        "steps": [{"seedStore": {"local_models": ["m1", "m2"]}}],
    })
    assert "retired-m" in out["modelOptions"]
    assert out["modelValue"] == "retired-m"


def test_column_toggle_syncs_checked_state(tmp_path):
    """列开关同步原生 checked（真实 DOM 显示状态跟随偏好，非仅样式类）。"""
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [_RESP_OK],
        "steps": [{"click": "reqColsBtn"},
                  {"fire": ["reqCol-cache", "click"]}],
    })
    assert out["colsChecked"]["cache"] is False
    assert out["colsChecked"]["time"] is True


def test_stored_columns_deduped(tmp_path):
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "storage": {"data": {"iff_req_cols": json.dumps(["time", "time", "status"])}},
        "responses": [_RESP_OK],
        "steps": [],
    })
    head = out["tableHTML"].split("<tbody>")[0]
    assert head.count("时间") == 1                 # 渲染层去重（损坏偏好不产生重复表头）
    assert "状态" in head and "客户端" not in head


def test_global_refresh_refreshes_workbench(tmp_path):
    """全局刷新按钮触达工作台（tabRenderers['tab-monitor.log'] 注册）。"""
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [_RESP_OK,
                      {"json": {"logs": [_log_row("new-1", 9.0)], "count": 1,
                                "total": 1, "failed_total": 0, "until": 9.0}}],
        "steps": [{"click": "reqLiveBtn"},         # 关 Live（排除轮询干扰）
                  {"forceRefresh": True}],
    })
    assert len(out["requests"]) == 2


def test_null_status_neutral_badge(tmp_path):
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [{"json": {"logs": [_log_row("ns-1", 1.0, status=None)],
                                "count": 1, "total": 1, "failed_total": 0,
                                "until": 1.0}}],
        "steps": [],
    })
    assert '<span class="badge">—</span>' in out["tableHTML"]   # 非成功绿


# ── Live 门控与离页 ──────────────────────────────────────────────

def test_live_polling_gated_by_visibility_and_toggle(tmp_path):
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [_RESP_OK,
                      {"json": {"logs": [], "count": 0, "total": 0,
                                "failed_total": 0, "until": 1.0}},
                      {"json": {"logs": [], "count": 0, "total": 0,
                                "failed_total": 0, "until": 1.0}}],
        "steps": [{"advanceTimers": 1},          # Live 开 + 可见 + 第一页 → 轮询
                  {"click": "reqLiveBtn"},       # 关 Live
                  {"advanceTimers": 1},          # 不取数
                  {"click": "reqLiveBtn"},       # 再开
                  {"advanceTimers": 1}],         # 恢复轮询
    })
    assert out["liveMs"] == [5000]
    assert len(out["requests"]) == 3, out["requests"]
    assert out["liveOn"] is True
    # 深页不轮询（Live 只服务第一页；深页保持固定 until）
    out2 = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [
            {"json": {"logs": [_log_row(f"p{i}", 1.0 + i) for i in range(50)],
                      "count": 50, "total": 120, "failed_total": 0, "until": 9.0}},
            {"json": {"logs": [_log_row(f"q{i}", 1.0 + i) for i in range(50)],
                      "count": 50, "total": 120, "failed_total": 0, "until": 9.0}},
        ],
        "steps": [{"click": "reqNext"}, {"advanceTimers": 1}],
    })
    assert len(out2["requests"]) == 2               # tick 未加新请求


def test_leaving_page_stops_log_requests(tmp_path):
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [_RESP_OK],
        "steps": [{"hashChange": "#/status"},
                  {"advanceTimers": 1}],
    })
    assert len(out["requests"]) == 1                 # 离开请求页 → 不再轮询
    assert out["liveMs"] == []                       # 工作台定时器已停


def test_switches_subpage_stops_workbench_polling(tmp_path):
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [_RESP_OK],
        "steps": [{"hashChange": "#/requests/switches"},
                  {"advanceTimers": 1}],
    })
    assert len(out["requests"]) == 1                 # 离开请求主子页 → 不再轮询


def test_late_response_discarded_after_leaving(tmp_path):
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [{"wait": True, "json": _RESP_OK["json"]}],
        "steps": [{"hashChange": "#/status"}, {"flush": 0}],
    })
    assert out["pendingCount"] == 0                  # 在途请求已消费但…
    assert "iff-1" not in out["tableHTML"]           # …迟到响应不得写入已离开页


def test_leave_and_return_while_inflight_response_still_renders(tmp_path):
    """离页→回页与在途首载重叠：同键在途请求保留其有效性，响应落地后正常渲染。

    7.12.17 回归：回页 dedup 入口把 ``_seq`` 前移使在途首载失效但既不重发也
    不清理 ``_inflightKey``，工作台永久卡 skeleton（交叉复核已用 harness 复现）。
    """
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [{"wait": True, "json": {"logs": [_log_row("k1", 2.0)],
                                              "count": 1, "total": 1,
                                              "failed_total": 0, "until": 2.0}}],
        "steps": [
            {"hashChange": "#/status"},            # 离页（首载仍在途）
            {"hashChange": "#/requests"},          # 回页：同键 dedup 入口
            {"flush": 0},                          # 在途首载响应落地
        ],
    })
    assert out["pendingCount"] == 0
    assert "k1" in out["tableHTML"]                # 保留的在途响应正常渲染
    assert len(out["requests"]) == 1               # 保留而非重发（无重复取数）


def test_leave_and_return_while_inflight_live_resumes(tmp_path):
    """同场景下 Live 轮询恢复：``_inflightKey`` 必须被清，tick 不得被永久堵死。"""
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [
            {"wait": True, "json": {"logs": [_log_row("k1", 2.0)], "count": 1,
                                    "total": 1, "failed_total": 0, "until": 2.0}},
            {"json": {"logs": [_log_row("tick-1", 5.0)], "count": 1,
                      "total": 1, "failed_total": 0, "until": 5.0}},
        ],
        "steps": [
            {"hashChange": "#/status"},
            {"hashChange": "#/requests"},
            {"flush": 0},
            {"advanceTimers": 1},                  # Live tick → 必须恢复轮询
        ],
    })
    assert out["pendingCount"] == 0
    assert len(out["requests"]) == 2               # 首载 + 1 次 Live tick
    assert "tick-1" in out["tableHTML"]            # tick 数据已渲染


def test_leave_settle_away_return_reissues_and_renders(tmp_path):
    """离页期间首载落地（被 ``!isActive`` 丢弃）→ 回页必须重发并渲染。

    丢弃路径此前不清自己登记的 ``_inflightKey``：回页 dedup 命中残留标记 →
    既不重发也不渲染、tick 永堵（7.12.16 起既有的楔死兄弟时序，交叉复核复现）。
    """
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [
            {"wait": True, "json": {"logs": [_log_row("k1", 2.0)], "count": 1,
                                    "total": 1, "failed_total": 0, "until": 2.0}},
            {"json": {"logs": [_log_row("k1", 2.0)], "count": 1,
                      "total": 1, "failed_total": 0, "until": 2.0}},   # 回页重发
            {"json": {"logs": [_log_row("tick-1", 5.0)], "count": 1,
                      "total": 1, "failed_total": 0, "until": 5.0}},   # Live tick
        ],
        "steps": [
            {"hashChange": "#/status"},            # 离页
            {"flush": 0},                          # 首载在离页期间落地 → 丢弃
            {"hashChange": "#/requests"},          # 回页：必须重发
            {"advanceTimers": 1},                  # Live tick 也须恢复
        ],
    })
    assert out["pendingCount"] == 0
    assert len(out["requests"]) == 3               # 首载 + 回页重发 + 1 tick
    assert "tick-1" in out["tableHTML"]


# ── F2 行展开键盘可达（B 期 deferred → F 期 a11y）───────────────────
# 契约：req-row 可聚焦（tabindex=0）+ aria-expanded 反映展开态；
# Enter/Space 经 reqTable 委托翻转聚焦行展开，Space 阻止默认滚动，
# 其余按键不翻转、不 preventDefault。

def test_rows_render_focusable_with_aria_expanded(tmp_path):
    out = _run_harness(tmp_path, {"hash": "#/requests", "responses": [_RESP_OK]})
    assert ('<tr data-req-id="iff-1" class="req-row" tabindex="0"'
            ' aria-expanded="false">') in out["tableHTML"]
    assert 'tabindex="0"' in out["tableHTML"]


def test_row_keydown_enter_toggles_expansion(tmp_path):
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [_RESP_OK],
        "steps": [{"key": {"key": "Enter", "reqId": "iff-1"}}],
    })
    assert ('<tr data-req-id="iff-1" class="req-row expanded" tabindex="0"'
            ' aria-expanded="true">') in out["tableHTML"]


def test_row_keydown_space_toggles_and_prevents_scroll(tmp_path):
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [_RESP_OK],
        "steps": [{"key": {"key": " ", "reqId": "iff-2"}}],
    })
    assert 'data-req-id="iff-2" class="req-row expanded"' in out["tableHTML"]
    assert out["keydownPd"] == 1


def test_row_keydown_other_keys_ignored(tmp_path):
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [_RESP_OK],
        "steps": [{"key": {"key": "a", "reqId": "iff-1"}}],
    })
    assert 'class="req-row expanded"' not in out["tableHTML"]
    assert out["keydownPd"] == 0


# ── F 期终审 I1：整表重渲保焦（Enter 展开后焦点不得落 body）────────────

def test_row_expand_keeps_focus_across_rerender(tmp_path):
    """键盘用户 Tab 聚焦行 → Enter 展开：renderTable 重建 innerHTML 摧毁原行，
    焦点会落 body，后续 Space 滚动页面而非操作行。契约：渲染前捕获聚焦行
    req_id，渲染后同 req_id 行仍存在则原样聚焦（Live 刷新重渲同理）。"""
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [_RESP_OK],
        "steps": [
            {"focusRow": "iff-1"},
            {"key": {"key": "Enter", "reqId": "iff-1"}},
        ],
    })
    assert out["focusLog"].count("row-iff-1") >= 1, out["focusLog"]


def test_row_expand_refocus_not_fired_without_focused_row(tmp_path):
    """无聚焦行时渲染不触发任何 focus()（不偷焦点）。"""
    out = _run_harness(tmp_path, {
        "hash": "#/requests",
        "responses": [_RESP_OK],
        "steps": [{"key": {"key": "Enter", "reqId": "iff-1"}}],
    })
    assert not any(rid.startswith("row-") for rid in out["focusLog"]), out["focusLog"]


# ── P1b Task 2：窄屏列优先级标注 + 详情行补全 ──────────────────
# 规格：docs/superpowers/plans/2026-11-30-dashboard-p1b-workbench.md Task 2。
# 窄屏（≤720px）CSS 按 data-col 隐藏 tokens/dur/cache/agent —— 标注是前提；
# 被隐藏列的值由详情行兜底（详情行恒含完整模型名 + Tokens/耗时/缓存）。

class TestColumnPriorityP1b:
    def test_th_td_carry_data_col(self, tmp_path):
        out = _run_harness(tmp_path, {"hash": "#/requests",
                                      "responses": [_RESP_OK], "steps": []})
        html = out["tableHTML"]
        for col in ("time", "status", "model", "agent", "tokens", "dur", "cache"):
            assert f'<th data-col="{col}">' in html, f"表头缺 data-col={col}"
            assert f'data-col="{col}"' in html.split("<tbody>")[1], \
                f"行单元格缺 data-col={col}"

    def test_detail_row_carries_full_identity_and_metrics(self, tmp_path):
        out = _run_harness(tmp_path, {
            "hash": "#/requests", "responses": [_RESP_OK],
            "steps": [{"expand": "iff-1"}],
        })
        html = out["tableHTML"]
        assert "req-detail" in html, "展开后应有详情行"
        # 完整模型名（截断列的唯一完整值去处）
        assert "模型 <b>m1</b>" in html
        # 耗时 / Tokens / 缓存（_log_row: in=100 out=20 cached=50 dur=900ms）
        assert "900ms" in html
        assert "100 / 20" in html
        assert "50.0%" in html

    def test_user_column_choice_not_rewritten_by_narrow_css(self, tmp_path):
        """用户选列契约不动：取消勾选 tokens 只改 _cols（JS 渲染层），
        CSS 窄屏隐藏不写回 localStorage（harness 无 CSS，验证 JS 侧语义）。"""
        out = _run_harness(tmp_path, {
            "hash": "#/requests", "responses": [_RESP_OK],
            "steps": [{"fire": ["reqCol-tokens", "click"]}],
        })
        assert out["colsChecked"]["tokens"] is False
        assert "tokens" not in (out["cols"] or []), "选列持久化语义不变"


# ── P1b 终审 I1：窄屏有效列集（render 层，非仅 CSS）─────────────────
# 终审发现：用户宽屏只保留 secondary 列后缩到 390px，CSS 把所选列全隐藏
# → 空表且行无可见可点区域。修复 = 窄屏（matchMedia ≤720）恒渲染优先级
# 三列（时间/状态/模型 —— 需求矩阵「窄屏保留时间、模型、结果」）。

class TestNarrowEffectiveColumns:
    def test_narrow_renders_priority_columns_despite_secondary_only_selection(self, tmp_path):
        out = _run_harness(tmp_path, {
            "hash": "#/requests", "responses": [_RESP_OK], "narrow": True,
            "storage": {"data": {"iff_req_cols": json.dumps(["tokens"])}},
            "steps": [],
        })
        html = out["tableHTML"]
        assert 'data-col="time"' in html
        assert 'data-col="status"' in html
        assert 'data-col="model"' in html
        assert 'data-col="tokens"' not in html, "窄屏不得渲染 secondary 列（I1）"

    def test_wide_still_uses_user_selection(self, tmp_path):
        out = _run_harness(tmp_path, {
            "hash": "#/requests", "responses": [_RESP_OK],
            "storage": {"data": {"iff_req_cols": json.dumps(["tokens", "dur"])}},
            "steps": [],
        })
        html = out["tableHTML"]
        assert 'data-col="tokens"' in html and 'data-col="dur"' in html
        assert 'data-col="time"' not in html, "宽屏用户选列语义不变"

"""模型池面板：运行真实 model-pools.js，不访问网络（Node VM 模式）。

契约（Task 9，只读 + 开关）：
- 渲染池列表：池名 / enabled 开关 / revision / 候选卡
- 双协议路由态：在役候选卡上标记（mp-cand-active + 调用中 pill）；
  决策块（「当前选择」行 + 排除:reason 行）已整块删除（2026-11-04）
- 开关走 POST /admin/model-pools/toggle（服务端原子翻转，携带 expected_revision）
- 409 冲突 → 提示刷新并重新拉取；成功 → toast + 重新渲染
"""

import json
import re
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[3]
PANEL_JS = ROOT / "inferfabric" / "dashboard" / "js" / "model-pools.js"
DASHBOARD_DIR = ROOT / "inferfabric" / "dashboard"

_POOLS_BODY = {
    "revision": 3,
    "pools": {
        "fast": {
            "enabled": True,
            "strategy": "priority_failover",
            "allowed_locations": ["local", "cloud"],
            "accept_declared": True,
            "allow_cross_location": False,
            "max_attempts": 2,
            "deadline_ms": 60000,
            "issues": [],
            "candidates": [
                {"id": "loc", "priority": 1, "kind": "local",
                 "target": "qwen-small", "features": ["tools"],
                 "evidence": {"openai": "declared"}},
                {"id": "cld", "priority": 2, "kind": "cloud",
                 "target": "prov/cloud-m", "features": [],
                 "evidence": {"openai": "declared"}},
            ],
        },
    },
}

_STATUS_BODY = {
    "revision": 3,
    "pools": {
        "fast": {
            "enabled": True,
            "issues": [],
            "protocols": {
                "openai": {"chosen": "loc", "error": None,
                           "decisions": [
                               {"id": "loc", "included": True, "reason": "ok"},
                               {"id": "cld", "included": True, "reason": "ok"}]},
                "anthropic": {"chosen": None, "error": "no_evidence",
                              "decisions": [
                                  {"id": "loc", "included": False,
                                   "reason": "no_evidence"},
                                  {"id": "cld", "included": False,
                                   "reason": "no_evidence"}]},
            },
        },
    },
}

# 渲染后应出现在面板里的契约片段
_RENDER_MUST_CONTAIN = [
    "fast",                 # 池名
    "qwen-small",           # 候选目标
    "prov/cloud-m",
    "openai",
    "anthropic",
    'type="checkbox"',      # 原生开关（无自制伪 checkbox）
    'data-mp-params-toggle="fast"',  # 高级（池参数）入口（卡片内展开）
    'data-mp-snippet="fast"',  # 接入片段入口（卡片 → 复制即用代码）
]

_HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const toasts = [];
const elements = {};
const writeCounts = {};
const attrOps = [];   // 池 bug #2 加法：setAttribute/removeAttribute 记录
                      // （扁平 mock 无真实属性 — 预览点亮应用钮在此可断言）
function el(id) {
  if (!elements[id]) {
    const e = {
      id: id, textContent: '', className: '',
      style: {setProperty: function (k, v) { this[k] = v; }},
      addEventListener: function () {}, classList: {add(){}, remove(){}},
      setAttribute: function (k, v) { attrOps.push({id: id, op: 'set',
                                                    k: k, v: v}); },
      removeAttribute: function (k) { attrOps.push({id: id, op: 'remove',
                                                    k: k}); },
    };
    let _html = '';
    Object.defineProperty(e, 'innerHTML', {
      get: () => _html,
      set: (v) => { _html = v; writeCounts[id] = (writeCounts[id] || 0) + 1; },
    });
    elements[id] = e;
  }
  return elements[id];
}
const window = {
  tabRenderers: {},
  UI: {
    toast: (message, kind) => toasts.push({message, kind}),
    adminHeaders: () => ({'Content-Type': 'application/json'}),
  },
  store: {
    on: () => {},
    get: (k) => (input.storeState || {})[k],
  },
};
const clipboardWrites = [];
const timers = [];
const navigator = {
  clipboard: {writeText: async (t) => { clipboardWrites.push(t); }},
};
const docListeners = {};   // P2 Task 4：document 级监听捕获（fireKey 派发用）
const calls = [];
const results = [];         // 大手术 T2 加法：动作返回值捕获
const fetchSnapshots = [];   // P2 Task 2 加法：captureAtFetch — 每次请求
                             // 瞬间快照指定元素 className（乐观态在途断言）
const seen = {};
let fakeNow = 0;
const timeStepMs = input.timeStepMs || 1000;
const fetch = async (url, options) => {
  options = options || {};
  calls.push({url, method: options.method || 'GET',
              body: options.body ? JSON.parse(options.body) : null});
  if (input.captureAtFetch && input.captureAtFetch.length) {
    const cls = {};
    for (const id of input.captureAtFetch) cls[id] = el(id).className;
    fetchSnapshots.push({url, method: options.method || 'GET', cls});
  }
  const method = options.method || 'GET';
  const mkey = method + ' ' + url;
  seen[mkey] = (seen[mkey] || 0) + 1;
  const route = input.routes[mkey] || input.routes[url];
  let r;
  if (typeof route === 'function') {
    r = route(seen[mkey]);           // 第 N 次命中该 METHOD+URL
  } else if (route && Array.isArray(route.bodies)) {
    // 时序路由：按命中次序取 body（越界取最后一个）
    r = {status: route.status || 200,
         statuses: route.statuses,   // P1 Task 3 加法：保留时序 status
         // 终审 C1 加法：可控微任务拍随 body 时序透传
         yieldTicks: route.yieldTicks,
         yieldTicksSeq: route.yieldTicksSeq,
         body: route.bodies[Math.min(seen[mkey] - 1, route.bodies.length - 1)]};
  } else if (route) {
    r = route;
  } else {
    // P3 Task 8：未 mock 的路由 → 404（真实浏览器语义；面板 best-effort
    // 降级路径依赖 fetch 不抛异常）
    r = {status: 404, body: null};
  }
  // P1 Task 3 加法：statuses 时序（按命中次序取 status，越界取最后一个）
  const status = Array.isArray(r.statuses)
    ? r.statuses[Math.min(seen[mkey] - 1, r.statuses.length - 1)]
    : r.status;
  // 终审 C1 加法：yieldTicks(常量)/yieldTicksSeq(按命中次序，越界取最后)
  // — 响应前让出 N 个微任务拍，确定性交错两条并发链（noAwait 动作）。
  // 默认 0 拍 = 立即响应，既有用例行为不变。
  const yt = Array.isArray(r.yieldTicksSeq)
    ? r.yieldTicksSeq[Math.min(seen[mkey] - 1, r.yieldTicksSeq.length - 1)]
    : (r.yieldTicks || 0);
  for (let i = 0; i < yt; i++) await Promise.resolve();
  return {
    ok: status >= 200 && status < 300,
    status: status,
    json: async () => r.body,
  };
};
const documentMock = {
  getElementById: el,
  hidden: !!input.documentHidden,
  // P2 Task 4 加法：捕获 document 级监听（keydown）
  addEventListener: (type, fn) => {
    (docListeners[type] = docListeners[type] || []).push(fn);
  },
};
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), {
  window,
  document: documentMock,
  fetch,
  navigator,
  location: input.location || {protocol: 'http:', hostname: '127.0.0.1'},
  setInterval: (fn, ms) => { timers.push({fn, ms}); return timers.length; },
  // 修复 pass 加法：可控时钟（倒计时按真实流逝时间锚定的测试用）
  Date: {now: () => fakeNow},
  console,
});
// P2 Task 4 加法：fireKey — 派发 keydown 到已注册 document 监听。
// attrs 给 mock 元素播种 getAttribute/closest（扁平 mock 无 DOM 树，
// closest 只近似自匹配）；tagName 模拟表单控件聚焦。
window.fireKey = async (key, targetId, attrs, tagName) => {
  const t = targetId ? el(targetId) : null;
  if (t) {
    if (tagName) t.tagName = tagName;
    if (attrs) {
      t._attrs = Object.assign(t._attrs || {}, attrs);
      t.getAttribute = (k) => (k in t._attrs ? t._attrs[k] : null);
      t.closest = (sel) => (String(sel).indexOf('data-mp-card') >= 0
        && t._attrs['data-mp-card'] !== undefined ? t : null);
    }
  }
  documentMock.activeElement = t;
  // 等待监听器返回的 promise（onKeyDown 透传 doMpInlineCancel/doMpParamsToggle
  // 的 promise — 与 pollTick 返回渲染 promise 同模式，供调用方等待）
  const rs = (docListeners['keydown'] || []).map((fn) => fn({key, target: t}));
  await Promise.all(rs);
};
(async () => {
  assert.ok(window.tabRenderers['tab-model-pools'],
            'must register tabRenderers["tab-model-pools"]');
  await window.renderModelPools();
  const html = elements['mpPools'] ? elements['mpPools'].innerHTML : '';
  if (input.toggle) {
    await window.doMpToggle(input.toggle.pool, input.toggle.enable);
  }
  // v7.1.0 编辑器：任意 window 函数动作序列（模拟用户在模态内的操作流）。
  // noAwait: true → 不等待完成（模拟慢网络下并发开第二个编辑会话）
  for (const act of (input.actions || [])) {
    // 终审 C1 加法：_drain — 让出 N 个微任务拍（等 noAwait 起动的并发
    // 链确定性收尾后再取终态；无此原语则 harness 尾段自己的 await 数量
    // 决定在途链是否跑完，测试会假绿）
    if (act.fn === '_drain') {
      const n = (act.args && act.args[0]) || 200;
      for (let i = 0; i < n; i++) await Promise.resolve();
      results.push(null);
      continue;
    }
    const fn = window[act.fn];
    if (typeof fn !== 'function') {
      throw new Error('unknown action: ' + act.fn);
    }
    const p = fn.apply(window, act.args || []);
    // 大手术 T2 加法：捕获动作返回值（linkState/treeHtml 等纯函数经
    // window 导出后可被用例直接断言；noAwait 语义不变 — 不等待不捕获）
    results.push(act.noAwait ? null : await p);
  }
  // 模拟 5s 轮询滴答（每次滴答触发全部已注册 interval；
  // 每个计时器触发前推进 timeStepMs 毫秒 —— 模拟真实流逝）
  for (let i = 0; i < (input.pollTicks || 0); i++) {
    for (const t of timers) { fakeNow += timeStepMs; await t.fn(); }
  }
  const modalHtml = elements['mpModal'] ? elements['mpModal'].innerHTML : '';
  const previewHtml = elements['mpPreview'] ? elements['mpPreview'].innerHTML : '';
  // UI/UX P1：末态池 html（动作/轮询后）+ innerHTML 写计数 + 动态元素快照
  const htmlFinal = elements['mpPools'] ? elements['mpPools'].innerHTML : '';
  const dyn = {};
  for (const [id, e] of Object.entries(elements)) {
    // P3 Task 8 加法：innerHTML — by-id 定点更新（spark/时间线）的内容断言
    dyn[id] = {textContent: e.textContent, className: e.className,
               style: e.style, innerHTML: e.innerHTML};
  }
  console.log(JSON.stringify({html, modalHtml, previewHtml, toasts, calls,
                              fetchSnapshots, clipboardWrites, htmlFinal,
                              writeCounts, attrOps, dyn, results}));
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
"""


@pytest.fixture
def run_panel(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    harness = tmp_path / "model_pools_harness.js"
    harness.write_text(_HARNESS, encoding="utf-8")

    def run(routes, toggle=None, actions=None, location=None,
            poll_ticks=0, store_state=None, document_hidden=False,
            time_step_ms=None, capture_at_fetch=None):
        proc = subprocess.run(
            [node, str(harness), str(PANEL_JS)],
            input=json.dumps({"routes": routes, "toggle": toggle,
                              "actions": actions,
                              "location": location,
                              "pollTicks": poll_ticks,
                              "storeState": store_state,
                              "documentHidden": document_hidden,
                              "timeStepMs": time_step_ms,
                              "captureAtFetch": capture_at_fetch}),
            capture_output=True, text=True, timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    return run


def _routes(toggle_status=200, toggle_body=None):
    return {
        "/admin/model-pools": {"status": 200, "body": _POOLS_BODY},
        "/admin/model-pools/status": {"status": 200, "body": _STATUS_BODY},
        # v7.1.0：面板合并拉取三端点（runtime 缺失时旧后端会 404 → 面板容忍；
        # 测试契约按新后端给 200 空运行态）
        "/admin/model-pools/runtime": {"status": 200,
                                       "body": {"revision": 3, "pools": {}}},
        "/admin/model-pools/toggle": {
            "status": toggle_status,
            "body": toggle_body or {"status": "updated", "revision": 4,
                                    "pool": "fast", "enabled": False},
        },
        # WS2：回退路由开关默认成功路由（409 用例单独覆写）
        "/admin/model-pools/strategy": {
            "status": 200,
            "body": {"status": "updated", "revision": 4,
                     "pool": "fast", "strategy": "priority_failover"},
        },
    }


class TestRender:
    def test_renders_pool_list_and_candidates(self, run_panel):
        out = run_panel(_routes())
        for fragment in _RENDER_MUST_CONTAIN:
            assert fragment in out["html"], f"missing in panel: {fragment}"
        # 池启用 → 开关选中态
        assert "checked" in out["html"]

    def test_renders_both_protocol_explanations(self, run_panel):
        out = run_panel(_routes())
        # 双协议路由态可见性：两协议徽标都渲染（在役态由卡标记承载）
        assert "openai" in out["html"]
        assert "anthropic" in out["html"]

    def test_decisions_block_deleted(self, run_panel):
        # 决策块整块删除（2026-11-04 用户裁决二次）：「当前选择：X」行与
        # 排除:reason 行都不再渲染 — 路由态由在役候选卡标记
        # （mp-cand-active + 调用中 pill）+ 头部协议健康灯承载。
        out = run_panel(_routes())
        html = out["html"]
        assert "纳入" not in html             # 纳入行全删
        assert "排除：" not in html           # 排除行全删（二次裁决）
        assert "no_evidence" not in html      # decisions 不再有渲染面
        assert "当前选择：" not in html        # 文字行已删（2026-11-04）
        assert 'class="mp-decisions"' not in html  # 决策块容器已删
        # openai chosen=loc → loc 卡高亮 + 调用中 pill；cld 卡无标记
        loc_m = re.search(r'<div class="mp-cand-card[^"]*"[^>]*'
                          r'data-mp-cand-card="loc"[^>]*>', html)
        assert loc_m and "mp-cand-active" in loc_m.group(0), loc_m
        assert 'data-mp-inuse="loc"' in html   # pill 在 loc 卡行1
        cld_m = re.search(r'<div class="mp-cand-card[^"]*"[^>]*'
                          r'data-mp-cand-card="cld"[^>]*>', html)
        assert cld_m and "mp-cand-active" not in cld_m.group(0), cld_m

    def test_disabled_pool_renders_unchecked(self, run_panel):
        pools = json.loads(json.dumps(_POOLS_BODY))
        pools["pools"]["fast"]["enabled"] = False
        routes = _routes()
        routes["/admin/model-pools"] = {"status": 200, "body": pools}
        out = run_panel(routes)
        # 启用开关未选中（回退开关选中态独立，不在此断言范围 — WS2）
        seg = out["html"].split('data-mp-pool="fast"')[1][:60]
        assert "checked" not in seg


class TestToggle:
    def test_toggle_sends_expected_revision_and_refreshes(self, run_panel):
        out = run_panel(_routes(), toggle={"pool": "fast", "enable": False})

        posts = [c for c in out["calls"]
                 if c["url"] == "/admin/model-pools/toggle"]
        assert len(posts) == 1
        assert posts[0]["method"] == "POST"
        assert posts[0]["body"] == {"pool": "fast", "enabled": False,
                                    "expected_revision": 3}
        # 成功 → toast + 重新拉取渲染
        assert any(t["kind"] == "ok" for t in out["toasts"])
        gets = [c for c in out["calls"]
                if c["url"] == "/admin/model-pools" and c["method"] == "GET"]
        assert len(gets) == 2                       # 初次渲染 + 开关后刷新

    def test_toggle_conflict_409_prompts_refresh(self, run_panel):
        routes = _routes(toggle_status=409,
                         toggle_body={"error": "revision conflict",
                                      "status": "revision_conflict",
                                      "current_revision": 9})
        out = run_panel(routes, toggle={"pool": "fast", "enable": False})

        assert any("刷新" in t["message"] or "冲突" in t["message"]
                   for t in out["toasts"]), out["toasts"]
        # 冲突后仍重新拉取（让用户看到最新状态）
        gets = [c for c in out["calls"]
                if c["url"] == "/admin/model-pools" and c["method"] == "GET"]
        assert len(gets) == 2

    def test_toggle_error_toasts_failure(self, run_panel):
        routes = _routes(toggle_status=500,
                         toggle_body={"error": "boom"})
        out = run_panel(routes, toggle={"pool": "fast", "enable": False})
        assert any(t["kind"] == "error" for t in out["toasts"])


class TestStrategyToggle:
    """WS2（2026-11-24）：组级回退路由开关 UI — data-mp-strategy 复选框。

    checked = 回退开（priority_failover，默认）；unchecked = first_only。
    tooltip 必须明示后果（ISSUE-02）：关闭后仅使用第一优先级候选。
    """

    def test_strategy_switch_renders_with_tooltip(self, run_panel):
        out = run_panel(_routes())
        assert 'data-mp-strategy="fast"' in out["html"]
        assert "回退" in out["html"]
        assert "仅使用第一优先级候选" in out["html"]
        # 默认（视图无 strategy 字段 / priority_failover）→ 回退开 → 选中
        seg = out["html"].split('data-mp-strategy="fast"')[1][:60]
        assert "checked" in seg

    def test_strategy_switch_unchecked_when_first_only(self, run_panel):
        pools = json.loads(json.dumps(_POOLS_BODY))
        pools["pools"]["fast"]["strategy"] = "first_only"
        routes = _routes()
        routes["/admin/model-pools"] = {"status": 200, "body": pools}
        out = run_panel(routes)
        assert 'data-mp-strategy="fast"' in out["html"]
        seg = out["html"].split('data-mp-strategy="fast"')[1][:60]
        assert "checked" not in seg

    def test_strategy_off_sends_first_only_and_refreshes(self, run_panel):
        out = run_panel(_routes(), actions=[
            {"fn": "doMpStrategyToggle", "args": ["fast", False]}])
        posts = [c for c in out["calls"]
                 if c["url"] == "/admin/model-pools/strategy"]
        assert len(posts) == 1
        assert posts[0]["method"] == "POST"
        assert posts[0]["body"] == {"pool": "fast", "strategy": "first_only",
                                    "expected_revision": 3}
        assert any(t["kind"] == "ok" for t in out["toasts"])
        gets = [c for c in out["calls"]
                if c["url"] == "/admin/model-pools" and c["method"] == "GET"]
        assert len(gets) == 2                       # 初次渲染 + 开关后刷新

    def test_strategy_on_sends_priority_failover(self, run_panel):
        out = run_panel(_routes(), actions=[
            {"fn": "doMpStrategyToggle", "args": ["fast", True]}])
        posts = [c for c in out["calls"]
                 if c["url"] == "/admin/model-pools/strategy"]
        assert posts[0]["body"]["strategy"] == "priority_failover"

    def test_strategy_conflict_409_prompts_refresh(self, run_panel):
        routes = _routes()
        routes["/admin/model-pools/strategy"] = {
            "status": 409,
            "body": {"error": "revision conflict", "status": "revision_conflict",
                     "current_revision": 9}}
        out = run_panel(routes, actions=[
            {"fn": "doMpStrategyToggle", "args": ["fast", False]}])
        assert any("冲突" in t["message"] for t in out["toasts"]), out["toasts"]
        gets = [c for c in out["calls"]
                if c["url"] == "/admin/model-pools" and c["method"] == "GET"]
        assert len(gets) == 2


class TestReviewFixes:
    """#45 fresh-context 评审修复钉（3 important + nit 补钉）。"""

    def test_new_pool_skeleton_uses_valid_strategy_source_pin(self):
        # R1：骨架旧值 'priority' 会被 7.12.1 严格枚举拒载 — 控制台建池
        # 死路 + 存量 YAML 升级后整份拒载（后端已加 legacy 别名归一化，
        # 但写入侧必须产出现行合法值）
        src = PANEL_JS.read_text(encoding="utf-8")
        assert "strategy: 'priority_failover'" in src
        assert "strategy: 'priority'," not in src

    def test_strategy_change_forces_rebuild(self, run_panel):
        # R2：strategy 出 structSig — 跨端翻转必须触发整块重建
        #（开关态 applyDynamic 不更新，缺签名项会让复选框永久陈旧）
        pools2 = json.loads(json.dumps(_POOLS_BODY))
        pools2["pools"]["fast"]["strategy"] = "first_only"
        routes = _ops_routes()
        routes["/admin/model-pools"] = {"status": 200, "bodies": [
            _POOLS_BODY, pools2]}
        out = run_panel(routes, poll_ticks=1,
                        store_state={"tab_active": "tab-model-pools"})
        assert out["writeCounts"].get("mpPools") == 2
        seg = out["htmlFinal"].split('data-mp-strategy="fast"')[1][:60]
        assert "checked" not in seg

    def test_first_only_suppresses_degrade_banner(self, run_panel):
        # R3：first_only 下「服务经回退候选提供」态不存在（chosen 恒为
        # 首选本身或空）— 降级横幅不得在半开窗口误报
        pools = json.loads(json.dumps(_POOLS_BODY))
        pools["pools"]["fast"]["strategy"] = "first_only"
        out = run_panel(_ops_routes(pools_body=pools))
        assert "首选已降级" not in out["htmlFinal"]

    def test_fallback_disabled_down_banner(self, run_panel):
        # R3 / spec ISSUE-02：first_only 且首选不可用 → 状态面必须有
        #「回退路由已关闭」解释（API 错误码 fallback_disabled 的渲染面）
        status = json.loads(json.dumps(_STATUS_BODY))
        status["pools"]["fast"]["protocols"]["openai"]["error"] = "fallback_disabled"
        status["pools"]["fast"]["protocols"]["openai"]["chosen"] = None
        out = run_panel(_ops_routes(status_body=status))
        assert "回退路由已关闭" in out["htmlFinal"]
        assert 'data-mp-degrade-dismiss="fast"' in out["htmlFinal"]

    def test_no_fallback_disabled_banner_when_error_absent(self, run_panel):
        # 默认夹具（无 fallback_disabled 错误）不出横幅 — 防误报
        out = run_panel(_ops_routes())
        assert "回退路由已关闭" not in out["htmlFinal"]


# ── Phase 1 Task 5+：运营视图（健康灯 / 候选链运行态 / 三态空态）──

_RUNTIME_BODY = {
    "revision": 3,
    "pools": {
        "fast": {"candidates": [
            {"id": "loc", "kind": "local", "target": "qwen-small",
             "fingerprint": "local|qwen-small||qwen-small", "active": True,
             "cooling": {"remaining_s": 42.0, "reason": "cooldown_401",
                         "probing": False},
             "last_attempt": {"ok": False, "status": 503, "age_s": 187.0}},
            {"id": "cld", "kind": "cloud", "target": "prov/cloud-m",
             "fingerprint": "cloud|prov|https://b/v1|cloud-m", "active": False,
             "cooling": None, "last_attempt": None},
        ]},
    },
}


def _ops_routes(pools_body=None, status_body=None, runtime_body=None):
    return {
        "/admin/model-pools": {"status": 200, "body": pools_body or _POOLS_BODY},
        "/admin/model-pools/status": {"status": 200, "body": status_body or _STATUS_BODY},
        "/admin/model-pools/runtime": {"status": 200,
                                       "body": runtime_body or _RUNTIME_BODY},
    }


class TestOpsRender:
    def test_runtime_states_rendered(self, run_panel):
        out = run_panel(_ops_routes())
        html = out["html"]
        # 候选 loc：冷却徽标 + 原因 + 最近失败
        assert "冷却" in html
        assert "cooldown_401" in html
        assert "HTTP 503" in html

    def test_health_lamp_ok_when_first_choice_serving(self, run_panel):
        # openai chosen=loc（priority 1）→ mp-lamp-ok
        out = run_panel(_ops_routes())
        assert "mp-lamp-ok" in out["html"]

    def test_health_lamp_warn_on_fallback(self, run_panel):
        # openai chosen=cld（priority 2 → 回退中）；anthropic 无候选 → err
        status = json.loads(json.dumps(_STATUS_BODY))
        status["pools"]["fast"]["protocols"]["openai"]["chosen"] = "cld"
        out = run_panel(_ops_routes(status_body=status))
        assert "mp-lamp-warn" in out["html"]
        assert "mp-lamp-err" in out["html"]

    def test_zero_pools_renders_four_unconfigured_cards(self, run_panel):
        # 大手术：零池不再是「暂无/尚未配置」空态 — 四张未配置卡常驻
        pools = json.loads(json.dumps(_POOLS_BODY))
        pools["pools"] = {}
        pools["configured"] = False
        pools["load_error"] = None
        pools["raw"] = None
        out = run_panel(_ops_routes(pools_body=pools))
        html = out["html"]
        assert "尚未配置" not in html      # 一次性引导文案已死
        assert html.count("data-mp-config-pool=") == 4
        assert "未配置" in html

    def test_load_error_banner(self, run_panel):
        pools = json.loads(json.dumps(_POOLS_BODY))
        pools["pools"] = {}
        pools["configured"] = False
        pools["load_error"] = "model_pools.yaml invalid: bad things"
        pools["raw"] = None
        out = run_panel(_ops_routes(pools_body=pools))
        assert "model_pools.yaml invalid: bad things" in out["html"]
        assert "mp-error-banner" in out["html"]
        # 坏文件：不出候选表
        assert "qwen-small" not in out["html"]
        # 大手术：横幅 + 同布局降级（四张未配置卡，不再是裸横幅）
        assert "mp-unconfigured" in out["html"]

    def test_load_error_appearing_after_initial_render_rebuilds(self,
                                                                run_panel):
        # 终审 I2：load_error 不进结构签名 → 首渲染正常、轮询才拉到的
        # 加载失败不重建（池形未变即跳过）→ 横幅永远不出现。签名必须
        # 计入 load_error（出现/清除两个方向都是重建事件）
        zero = json.loads(json.dumps(_POOLS_BODY))
        zero["pools"] = {}
        zero["configured"] = False
        zero["load_error"] = None
        zero["raw"] = None
        broken = json.loads(json.dumps(zero))
        broken["load_error"] = "model_pools.yaml invalid: late break"
        routes = _ops_routes()
        routes["/admin/model-pools"] = {"status": 200,
                                        "bodies": [zero, broken]}
        out = run_panel(routes, poll_ticks=1,
                        store_state={"tab_active": "tab-model-pools"})
        assert "mp-error-banner" in out["htmlFinal"], \
            "轮询拉到的 load_error 未重建出横幅"
        assert "late break" in out["htmlFinal"]

    def test_active_badge_local_vs_cloud(self, run_panel):
        out = run_panel(_ops_routes())
        html = out["html"]
        # loc 本地 active=True → 服务中；cld 云 active=False → 未发现
        assert "服务中" in html
        assert "未发现" in html


# ── UI/UX P1 Task 2：候选体检卡（表格 → 横向卡片）──
# 契约：
# - 候选行 = mp-cand-card（data-mp-cand-card），不再是 if-table 表格行
# - 状态灯 mp-dot 五态（用户拍板 #3）：
#     probe（半开探测，快脉冲）> cool（冷却/隔离，暗态+环形倒计时）
#     > flow（last_attempt.ok 且 age_s<30 —— 真实数据交换，呼吸流动）
#     > ok（routable 空闲静默）> off（未启动/未发现，unroutable）
# - 协议徽章（declared_protocols ‖ evidence 键）+ 视觉小标（catalog vision）
# - 运行态语义文本令牌沿用（服务中/已发现/冷却 …）— TestOpsRender 是契约


class TestP1CandidateCards:
    def test_cards_replace_table_markup(self, run_panel):
        out = run_panel(_ops_routes())
        html = out["html"]
        assert 'data-mp-cand-card="loc"' in html
        assert 'class="mp-cand-card' in html
        # 旧候选表格不再出现在池卡片（编辑模态已退役，cp-table 无承载面）
        assert "候选</th>" not in html

    def test_dot_cooling_and_off_states(self, run_panel):
        # loc: cooling(cooldown_401, 非探测) → mp-dot-cool
        # cld: 云未发现 → mp-dot-off
        out = run_panel(_ops_routes())
        html = out["html"]
        assert "mp-dot-cool" in html
        assert "mp-dot-off" in html

    def test_dot_flow_on_recent_real_traffic(self, run_panel):
        # 真实数据交换（last_attempt.ok 且 age_s<30）→ 流动态（拍板 #3）
        rt = json.loads(json.dumps(_RUNTIME_BODY))
        c = rt["pools"]["fast"]["candidates"][0]
        c["cooling"] = None
        c["last_attempt"] = {"ok": True, "status": 200, "age_s": 5.0}
        out = run_panel(_ops_routes(runtime_body=rt))
        assert "mp-dot-flow" in out["html"]

    def test_dot_flow_not_for_stale_success(self, run_panel):
        # 成功但久远（age_s>30）→ 空闲静默，不流动
        rt = json.loads(json.dumps(_RUNTIME_BODY))
        c = rt["pools"]["fast"]["candidates"][0]
        c["cooling"] = None
        c["last_attempt"] = {"ok": True, "status": 200, "age_s": 300.0}
        out = run_panel(_ops_routes(runtime_body=rt))
        assert "mp-dot-flow" not in out["html"]
        assert "mp-dot-ok" in out["html"]     # active 本地 → routable 静默

    def test_dot_probe_while_half_open(self, run_panel):
        rt = json.loads(json.dumps(_RUNTIME_BODY))
        rt["pools"]["fast"]["candidates"][0]["cooling"] = {
            "remaining_s": 3.0, "reason": "cooldown_401", "probing": True}
        out = run_panel(_ops_routes(runtime_body=rt))
        assert "mp-dot-probe" in out["html"]

    def test_protocol_badges_from_evidence(self, run_panel):
        out = run_panel(_ops_routes())
        html = out["html"]
        # 候选 loc evidence {openai: declared} → openai 协议徽章 + declared 态
        assert "mp-proto-badge" in html
        assert "openai" in html

    def test_feature_chips_retired(self, run_panel):
        # 7.9.0：候选 features 退役 — 卡片不再渲染约束 chips/全能力徽章
        # （能力归模型；视觉小标走 catalog，见 TestVisionBadge）
        out = run_panel(_ops_routes())
        assert "mp-feat-all" not in out["html"]
        assert '<span class="mp-feat">' not in out["html"]

    def test_ring_countdown_on_cooling(self, run_panel):
        out = run_panel(_ops_routes())
        html = out["html"]
        # 冷却候选带环形倒计时元素（--p 百分比由局部渲染任务驱动）
        assert "data-mp-ring" in html
        assert "0:42" in html                  # fmtRemaining(42.0)


# ── Task 6：三段式编辑器（编辑 → 预览 → 应用/回滚）──
# 契约：
# - 编辑基底 = _state.def.raw（GET 视图有损，经视图重建丢数据 — spec §4.3）
# - 替换候选 = 直接替换并继承优先级（D4：宁可丢回退，不做优先级重排）
# - 预览：validate 不通过 → 阻止 dry-run 与应用；通过 → dry-run×2 携带编辑态 config
# - 应用：POST /admin/model-pools {...work, expected_revision}（CAS）
# - 409 → 冲突 toast + 重新拉取（回滚机制已删 — 裁决 4：单动作小影响面）
# - 从未配置（raw=null）→ 空基底 + 新建池骨架，expected_revision=0

_EDITOR_RAW = {
    "schema_version": 1,
    "revision": 3,
    "pools": {
        "fast": {
            "enabled": True,
            "strategy": "priority_failover",
            "allowed_locations": ["local", "cloud"],
            "accept_declared": True,
            "allow_cross_location": False,
            "max_attempts": 2,
            "deadline_ms": 60000,
            "candidates": [
                {"id": "loc", "priority": 1, "kind": "local",
                 "model_name": "qwen-small",
                 "declared_protocols": ["openai", "anthropic"],
                 "features": ["tools"]},
                # 悬空候选：视图剔除、raw 保留 — 编辑必须原样带回
                {"id": "dang", "priority": 2, "kind": "local",
                 "model_name": "gone-model",
                 "declared_protocols": ["openai"], "features": []},
            ],
        }
    },
}

# v7.1.2 候选目录 — schema 来自 build_catalog 契约测试的输出快照
# （禁止发明字段：上一版云目录就是 fixture 发明了 providers[].models
#   导致前端解析静默断掉而测试全绿）
_CATALOG_BODY = {
    "local": [
        {"name": "qwen3-4b", "active": True, "engine": "vllm",
         "modality": "text", "context_window": 32768,
         "protocols": ["openai", "anthropic"], "vision": False},
        {"name": "NI-Qwen38-27B", "active": False, "engine": "ninfer",
         "modality": "text", "context_window": 262144,
         "protocols": ["openai"], "vision": False},
    ],
    "cloud": [
        {"provider": "tathr-glm", "model_id": "glm-5",
         "protocols": ["openai", "anthropic"], "vision": True,
         "active": True, "context_window": None},
        {"provider": "Qianfan-Token", "model_id": "deepseek-v4.1-flash",
         "protocols": ["openai", "anthropic"], "vision": False,
         "active": True, "context_window": None},
    ],
}

_CATALOG_LOCAL_ONLY_CLOUD = {
    "local": [],
    "cloud": [
        {"provider": "tathr-glm", "model_id": "glm-5",
         "protocols": ["openai", "anthropic"], "vision": True,
         "active": True, "context_window": None},
    ],
}


# ── UI/UX P1（v7.2.0）：Motion/Depth 令牌 + 体检卡 + 错误即导航 + 局部渲染 ──


class TestMotionTokens:
    """Task 1：动效令牌集中定义 + reduced-motion 全局降级。"""

    def test_motion_tokens_defined_in_root(self):
        css = (DASHBOARD_DIR / "fragments" / "style.css").read_text(
            encoding="utf-8")
        for token in ("--dur-fast", "--dur", "--dur-slow", "--ease"):
            assert token + ":" in css, token
        # macOS 质感缓动曲线
        assert "cubic-bezier(0.2, 0, 0, 1)" in css

    def test_reduced_motion_global_kill_switch(self):
        css = (DASHBOARD_DIR / "fragments" / "style.css").read_text(
            encoding="utf-8")
        assert "prefers-reduced-motion: reduce" in css
        # 降级块内全局关停动画与过渡（一刀切，无零散例外）
        m = re.search(r"prefers-reduced-motion:\s*reduce\)\s*\{(.*?)\n\}",
                      css, re.S)
        assert m, "reduced-motion block missing"
        block = m.group(1)
        assert "animation: none" in block
        assert "transition: none" in block


# ── 方案 A：调用树行共享六列网格（2026-11-02 对齐裁决）──────────────
# 契约：.mp-tree 是六显式轨道 grid（端口|链a|角色|链b|候选链|态徽标）；
# 树行以 subgrid 继承同一组共享轨道 → 端口列、角色列、候选链起点跨行
# 对齐（flex 时代链路 flex:1 吸收剩余空间，角色文本长度差 → 链路宽度
# 差 → 角色/候选起点错位）；时间线行落在候选列起点；候选链内部自然
# 排布不变；无 subgrid 的内核回退旧 flex 布局。


class TestTreeGridAlignment:
    def _block(self, css: str, selector: str) -> str:
        m = re.search(re.escape(selector) + r"\s*\{(.*?)\n\}", css, re.S)
        assert m, selector + " block missing"
        return m.group(1)

    def _css(self) -> str:
        return (DASHBOARD_DIR / "fragments" / "style.css").read_text(
            encoding="utf-8")

    def test_tree_container_is_six_track_grid(self):
        block = self._block(self._css(), ".mp-tree")
        assert "display: grid" in block
        cols = re.search(r"grid-template-columns:\s*([^;]+);", block).group(1)
        # 括号感知分割：minmax(12px, 24px) 内部空格不算轨道边界
        tracks = re.split(r"\s+(?![^(]*\))", cols.strip())
        assert len(tracks) == 6, tracks

    def test_row_inherits_shared_tracks_via_subgrid(self):
        block = self._block(self._css(), ".mp-tree-row")
        assert "grid-template-columns: subgrid" in block
        assert "grid-column: 1 / -1" in block

    def test_timeline_row_starts_at_candidate_column(self):
        block = self._block(self._css(), ".mp-tree-tl")
        assert "grid-column: 5" in block

    def test_no_subgrid_fallback_keeps_flex_rows(self):
        css = self._css()
        m = re.search(
            r"@supports not \(grid-template-columns: subgrid\)\s*\{(.*?)\n\}",
            css, re.S)
        assert m, "subgrid fallback missing"
        assert "display: flex" in m.group(1)


# ── UI/UX P1 Task 3：A3 错误即导航（常驻 banner + 行动入口）──
# 契约：
# - doMpToggle 409/非 409 失败、inline 应用失败 →
#   mp-action-banner（原因 + data-mp-banner-action 行动按钮 +
#   data-mp-banner-dismiss 关闭）；toast 保留（即时反馈）
# - 成功操作清除 banner（常驻但非永久）
# - doMpBannerAction 重试原操作；doMpBannerDismiss 清除 + 重渲染


class TestP1ErrorBanner:
    def test_toggle_409_renders_action_banner(self, run_panel):
        routes = _routes(toggle_status=409, toggle_body={
            "error": "revision conflict", "status": "revision_conflict",
            "current_revision": 9})
        out = run_panel(routes, toggle={"pool": "fast", "enable": False})
        html = out["htmlFinal"]
        assert "mp-action-banner" in html
        assert "data-mp-banner-action" in html
        assert "data-mp-banner-dismiss" in html
        assert "冲突" in html
        # toast 保留（即时反馈），banner 承担常驻
        assert any("冲突" in t["message"] for t in out["toasts"])

    def test_toggle_500_renders_action_banner(self, run_panel):
        out = run_panel(_routes(toggle_status=500, toggle_body={"error": "boom"}),
                        toggle={"pool": "fast", "enable": False})
        assert "mp-action-banner" in out["htmlFinal"]

    def test_banner_action_retries_and_success_clears(self, run_panel):
        routes = _routes()
        # 首次 409、重试成功：statuses 按命中次序取（harness Task 3 加法）
        routes["/admin/model-pools/toggle"] = {
            "statuses": [409, 200],
            "bodies": [{"error": "revision conflict",
                        "status": "revision_conflict"},
                       {"status": "updated", "revision": 4,
                        "pool": "fast", "enabled": False}]}
        out = run_panel(routes, toggle={"pool": "fast", "enable": False},
                        actions=[{"fn": "doMpBannerAction"}])
        posts = [c for c in out["calls"]
                 if c["url"] == "/admin/model-pools/toggle"]
        assert len(posts) == 2          # 原操作 + banner 重试
        assert any(t["kind"] == "ok" for t in out["toasts"])
        # 成功 → banner 清除
        assert "mp-action-banner" not in out["htmlFinal"]

    def test_banner_dismiss_clears_banner(self, run_panel):
        routes = _routes(toggle_status=500, toggle_body={"error": "boom"})
        out = run_panel(routes, toggle={"pool": "fast", "enable": False},
                        actions=[{"fn": "doMpBannerDismiss"}])
        assert "mp-action-banner" not in out["htmlFinal"]


# ── UI/UX P1 Task 4：B1 局部渲染 + 本地倒计时 ──
# 契约：
# - 结构签名（池名 + 每池候选 id 序列 + enabled + issues 数）不变 → 不重写
#   mpPools.innerHTML（轮询零闪烁），只走 applyDynamic 按 id 定点更新
# - applyDynamic 定点更新：mp-lamp-<pool>-<proto>（className）、mp-dot-*、
#   mp-rt-*（textContent）、mp-cand-<pool>-<id>（在役标记类翻转）、revision
# - 本地倒计时：1s interval 以 runtime 拉取时刻为锚本地递减 remaining_s，
#   更新 mp-rt-* 与环形 --p，不发出任何 fetch


def _pools_body_without_cld():
    body = json.loads(json.dumps(_POOLS_BODY))
    body["pools"]["fast"]["candidates"] = [
        c for c in body["pools"]["fast"]["candidates"] if c["id"] != "cld"]
    return body


class TestP1PartialRender:
    def test_structure_unchanged_skips_innerhtml_rewrite(self, run_panel):
        out = run_panel(_ops_routes(), poll_ticks=2,
                        store_state={"tab_active": "tab-model-pools"})
        # 仅首屏重建一次；轮询结构未变 → applyDynamic 定点更新，不重写 innerHTML
        assert out["writeCounts"].get("mpPools") == 1

    def test_structure_change_triggers_rebuild(self, run_panel):
        routes = _ops_routes()
        routes["/admin/model-pools"] = {"status": 200, "bodies": [
            _POOLS_BODY, _pools_body_without_cld()]}
        out = run_panel(routes, poll_ticks=1,
                        store_state={"tab_active": "tab-model-pools"})
        # 候选移除 → 签名变 → 整块重建
        assert out["writeCounts"].get("mpPools") == 2
        assert "prov/cloud-m" not in out["htmlFinal"]

    def test_apply_dynamic_updates_lamp_and_chosen_by_id(self, run_panel):
        # openai chosen: loc → cld（回退）→ lamp warn + 在役标记摘旧挂新
        #（loc 卡摘 mp-cand-active、cld 卡挂上），结构未变（不重写 innerHTML）
        status2 = json.loads(json.dumps(_STATUS_BODY))
        status2["pools"]["fast"]["protocols"]["openai"]["chosen"] = "cld"
        routes = _ops_routes()
        routes["/admin/model-pools/status"] = {"status": 200, "bodies": [
            _STATUS_BODY, status2]}
        out = run_panel(routes, poll_ticks=1,
                        store_state={"tab_active": "tab-model-pools"})
        assert out["writeCounts"].get("mpPools") == 1
        dyn = out["dyn"]
        assert dyn["mp-lamp-fast-openai"]["className"] == "mp-lamp mp-lamp-warn"
        # 首屏渲染 chosen=loc → loc 卡 active；轮询翻转到 cld → 摘旧挂新
        assert "mp-cand-active" not in dyn["mp-cand-fast-loc"]["className"]
        assert "mp-cand-active" in dyn["mp-cand-fast-cld"]["className"]

    def test_local_countdown_decrements_without_fetch(self, run_panel):
        out = run_panel(_ops_routes(), poll_ticks=1,
                        store_state={"tab_active": "tab-model-pools"})
        dyn = out["dyn"]
        # 冷却 loc：remaining 42 → 1 次本地滴答后 0:41
        assert "0:41" in dyn["mp-rt-fast-loc"]["textContent"], \
            dyn["mp-rt-fast-loc"]["textContent"]
        # 环形 --p = 41/42 ≈ 98（首见锚定总时长，客户端递减）
        assert int(dyn["mp-ring-fast-loc"]["style"]["--p"]) == 98
        # 倒计时不发出任何 fetch：初次渲染 5 GET（latency/events best-effort）
        # + 1 次 poll tick 5 GET（P3 Task 9 起 events 为第 5 个常规拉取）
        gets = [c for c in out["calls"] if c["method"] == "GET"]
        assert len(gets) == 10


# ── UI/UX P1 修复 pass（交叉评审 glm-5.3-flash tathr/gpt-6.1-sol 发现，逐条 RED→GREEN）──
# Important 8 条：ring 被 textContent 删除 / 冷却转换不增删环与降级样式 /
# sig 不含 target 等字段 / decisions 不在 sig / 失败路径不失效 _lastSig /
# banner 内容变化不重建 / 倒计时未按真实时间锚定 / 冷却重锚 + 除零。
# Minor 2 条缓期（undo catch 会话校验、harness 子节点保真度）。


class TestP1FixPass:
    def test_ring_is_sibling_of_runtime_text(self, run_panel):
        # I1：mp-rt textContent 更新不得删除 mp-ring —— 环必须是兄弟节点
        out = run_panel(_ops_routes())
        m = re.search(r'id="mp-rt-fast-loc">[^<]*</span>\s*'
                      r'(?:<span class="mp-spark-wrap"[^>]*>[^<]*'
                      r'(?:<svg.*?</svg>)?[^<]*</span>\s*)?'
                      r'<span class="mp-ring" id="mp-ring-fast-loc"',
                      out["html"])
        assert m, "ring must be a sibling after the closing mp-rt span"

    def test_cooling_start_adds_ring_and_degraded(self, run_panel):
        # I2：冷却开始（运行态变化）→ 重建：出现环 + 虚线降级
        rt2 = json.loads(json.dumps(_RUNTIME_BODY))
        for rc in rt2["pools"]["fast"]["candidates"]:
            rc["cooling"] = None
        routes = _ops_routes()
        routes["/admin/model-pools/runtime"] = {"status": 200, "bodies": [
            {"revision": 3, "pools": {"fast": {"candidates": [
                {"id": "loc", "kind": "local", "target": "qwen-small",
                 "active": True, "cooling": None, "last_attempt": None},
                {"id": "cld", "kind": "cloud", "target": "prov/cloud-m",
                 "active": False, "cooling": None, "last_attempt": None}]}}},
            _RUNTIME_BODY]}
        out = run_panel(routes, poll_ticks=1,
                        store_state={"tab_active": "tab-model-pools"})
        assert "mp-ring-fast-loc" in out["htmlFinal"]
        assert "mp-cand-degraded" in out["htmlFinal"]

    def test_cooling_end_removes_ring_and_degraded(self, run_panel):
        # I2：冷却结束 → 环与虚线降级消失
        rt_none = json.loads(json.dumps(_RUNTIME_BODY))
        for rc in rt_none["pools"]["fast"]["candidates"]:
            rc["cooling"] = None
        routes = _ops_routes()
        routes["/admin/model-pools/runtime"] = {"status": 200, "bodies": [
            _RUNTIME_BODY, rt_none]}
        out = run_panel(routes, poll_ticks=1,
                        store_state={"tab_active": "tab-model-pools"})
        assert "mp-ring-fast-loc" not in out["htmlFinal"]
        assert "mp-cand-degraded" not in out["htmlFinal"]

    def test_candidate_target_change_rebuilds(self, run_panel):
        # I3：sig 不含 target → 外部改目标后刷新仍显示旧目标
        p2 = json.loads(json.dumps(_POOLS_BODY))
        p2["pools"]["fast"]["candidates"][0]["target"] = "qwen-big"
        routes = _ops_routes()
        routes["/admin/model-pools"] = {"status": 200, "bodies": [
            _POOLS_BODY, p2]}
        out = run_panel(routes, poll_ticks=1,
                        store_state={"tab_active": "tab-model-pools"})
        assert "qwen-big" in out["htmlFinal"]

    def test_fetch_error_invalidates_sig(self, run_panel):
        # I5：失败路径写 innerHTML 后必须失效 _lastSig，否则恢复后停留错误页
        routes = _ops_routes()
        routes["/admin/model-pools"] = {"statuses": [200, 500, 200],
                                        "bodies": [_POOLS_BODY, {}, _POOLS_BODY]}
        out = run_panel(routes, poll_ticks=2,
                        store_state={"tab_active": "tab-model-pools"})
        assert "qwen-small" in out["htmlFinal"]
        assert "mp-action-banner" not in out["htmlFinal"]

    def test_banner_message_change_rebuilds(self, run_panel):
        # I6：banner 内容变化 → 重建（否则旧原因 + 新行动闭包不一致）
        routes = _routes()
        routes["/admin/model-pools/toggle"] = {
            "statuses": [500, 500],
            "bodies": [{"error": "boom A"}, {"error": "boom B"}]}
        out = run_panel(routes, toggle={"pool": "fast", "enable": False},
                        actions=[{"fn": "doMpBannerAction"}])
        assert "boom B" in out["htmlFinal"]
        assert "boom A" not in out["htmlFinal"]

    def test_countdown_anchored_to_real_elapsed_time(self, run_panel):
        # I7：以 runtime 拉取时刻为锚按真实流逝递减（每计时器 +5s）
        out = run_panel(_ops_routes(), poll_ticks=1, time_step_ms=5000,
                        store_state={"tab_active": "tab-model-pools"})
        assert "0:37" in out["dyn"]["mp-rt-fast-loc"]["textContent"], \
            out["dyn"]["mp-rt-fast-loc"]["textContent"]
        assert int(out["dyn"]["mp-ring-fast-loc"]["style"]["--p"]) == 88

    def test_cooling_reanchor_on_longer_cycle(self, run_panel):
        # I8a：新一轮更长冷却 → 重锚总时长（--p 不超 100）
        rt2 = json.loads(json.dumps(_RUNTIME_BODY))
        rt2["pools"]["fast"]["candidates"][0]["cooling"]["remaining_s"] = 50.0
        routes = _ops_routes()
        routes["/admin/model-pools/runtime"] = {"status": 200, "bodies": [
            _RUNTIME_BODY, rt2]}
        out = run_panel(routes, poll_ticks=1,
                        store_state={"tab_active": "tab-model-pools"})
        assert int(out["dyn"]["mp-ring-fast-loc"]["style"]["--p"]) == 98  # 49/50

    def test_cooling_zero_remaining_no_nan(self, run_panel):
        # I8b：remaining_s=0 → --p 为 0 而非 NaN（除零防护）
        rt0 = json.loads(json.dumps(_RUNTIME_BODY))
        rt0["pools"]["fast"]["candidates"][0]["cooling"]["remaining_s"] = 0.0
        routes = _ops_routes()
        routes["/admin/model-pools/runtime"] = {"status": 200, "body": rt0}
        out = run_panel(routes, poll_ticks=1,
                        store_state={"tab_active": "tab-model-pools"})
        assert out["dyn"]["mp-ring-fast-loc"]["style"]["--p"] == "0"


# ── UI/UX P2 Task 1：A2 行内 diff 编辑（两步换模，不离开列表）──
# 契约：
# - 每张候选卡内嵌「替换为…」下拉（目录手势惰性预热：普通渲染/轮询零目录
#   请求 — Task 1 裁决，保既有 GET 计数契约；预热失败 → 禁用 + 提示）
# - 选中 → 候选卡下方出 mp-inline-diff 条（旧→新 红/绿）+ 自动预览
#   （validate + dry-run×2 携带替换后 work — 三段式门禁不放松）
# - 应用：CAS POST（基点=选中时刻 revision）；成功 → 清条 +
#   刷新目录；409 → A3 横幅（重新选择）+ 条保留
# - 预览未通过 → 应用按钮禁用，不 POST


class TestP2InlineEdit:
    def _inline_routes(self, **kw):
        routes = _editor_routes(**kw)
        routes["/admin/model-pools/catalog"] = {"status": 200,
                                                "body": _CATALOG_BODY}
        return routes

    def test_inline_select_present_with_catalog_options(self, run_panel):
        # 手势预热（box mouseover/focusin → primeInline）后下拉出目录选项；
        # 普通渲染期不产生目录请求（既有轮询 GET 计数契约）
        out = run_panel(self._inline_routes(),
                        actions=[{"fn": "mpPrimeInline"}])
        # 每张候选卡内嵌「替换为…」下拉（行内编辑入口）
        assert 'data-mp-inline-replace="fast|loc"' in out["htmlFinal"]
        assert 'value="local:qwen3-4b"' in out["htmlFinal"]
        assert 'value="cloud:tathr-glm/glm-5"' in out["htmlFinal"]

    def test_inline_select_disabled_without_catalog(self, run_panel):
        # 预热失败（路由缺失 → 拉取失败）→ 下拉禁用 + 明示，不出可选项
        out = run_panel(_editor_routes(),
                        actions=[{"fn": "mpPrimeInline"}])
        assert "目录不可用" in out["htmlFinal"]
        assert 'value="local:' not in out["htmlFinal"]

    def test_prime_throttled_after_catalog_failure(self, run_panel):
        # 终审 I3：目录不可用时 high-frequency 手势（mouseover 风暴）不得
        # 逐次重放 fetch+render — 5s 冷却内至多 1 次目录请求；
        # 失败后的禁用态仍须当轮渲染（契约不变）
        out = run_panel(_editor_routes(),
                        actions=[{"fn": "mpPrimeInline"}] * 5)
        cat_gets = [c for c in out["calls"]
                    if c["url"] == "/admin/model-pools/catalog"]
        assert len(cat_gets) == 1
        assert "目录不可用" in out["htmlFinal"]

    def test_inline_select_shows_diff_bar_with_auto_preview(self, run_panel):
        actions = [{"fn": "doMpInlineSelect",
                    "args": ["fast", "loc", "local:qwen3-4b"]}]
        out = run_panel(self._inline_routes(), actions=actions)
        h = out["htmlFinal"]
        assert "mp-inline-diff" in h
        assert "mp-diff-old" in h and "qwen-small" in h   # 旧目标（红）
        assert "mp-diff-new" in h and "qwen3-4b" in h     # 新目标（绿）
        assert 'data-mp-inline-apply="fast|loc"' in h
        assert 'data-mp-inline-cancel' in h
        # 自动预览：dry-run×2 携带替换后的 work（三段式门禁）
        drys = [c for c in out["calls"]
                if c["url"] == "/admin/model-pools/dry-run"]
        assert len(drys) == 2
        for c in drys:
            assert c["body"]["config"]["pools"]["fast"]["candidates"][0] \
                ["model_name"] == "qwen3-4b"

    def test_inline_apply_posts_replaced_candidate_with_cas(self, run_panel):
        actions = [
            {"fn": "doMpInlineSelect",
             "args": ["fast", "loc", "local:qwen3-4b"]},
            {"fn": "doMpInlineApply"},
            {"fn": "mpPrimeInline"},   # 应用后目录失效 → 下次手势重取
        ]
        out = run_panel(self._inline_routes(), actions=actions)
        body = _last_update_post(out)[-1]["body"]
        cands = body["pools"]["fast"]["candidates"]
        new = next(c for c in cands if c["id"] == "loc")
        assert new["model_name"] == "qwen3-4b"
        assert new["priority"] == 1                    # D4：继承原优先级
        assert new["declared_protocols"] == ["openai", "anthropic"]
        assert "dang" in [c["id"] for c in cands]      # raw 基底防丢数据
        assert body["expected_revision"] == 3          # 选中时刻 CAS 基点
        # 成功：条清空 + toast；目录缓存失效（下次手势重取）
        assert "mp-inline-diff" not in out["htmlFinal"]
        assert any("已更新 fabric-fast" in t["message"] for t in out["toasts"])
        cat_gets = [c for c in out["calls"]
                    if c["url"] == "/admin/model-pools/catalog"]
        assert len(cat_gets) >= 2

    def test_inline_apply_blocked_when_preview_fails(self, run_panel):
        routes = self._inline_routes()
        routes["POST /admin/model-pools/dry-run"] = {
            "status": 200,
            "body": {"chosen": None, "error": "no_compatible_target",
                     "decisions": [], "pool": "fast", "protocol": "openai"}}
        actions = [
            {"fn": "doMpInlineSelect",
             "args": ["fast", "loc", "local:qwen3-4b"]},
            {"fn": "doMpInlineApply"},
        ]
        out = run_panel(routes, actions=actions)
        assert not [c for c in out["calls"]
                    if c["url"] == "/admin/model-pools"
                    and c["method"] == "POST"]
        # 应用按钮禁用（属性级）+ 阻止原因在条内可见
        m = re.search(r'data-mp-inline-apply="fast\|loc"[^>]*>',
                      out["htmlFinal"])
        assert m and "disabled" in m.group(0)
        assert "无可用候选" in out["htmlFinal"]

    def test_inline_apply_409_shows_banner_keeps_bar(self, run_panel):
        routes = self._inline_routes(
            apply_status=409,
            apply_body={"status": "revision_conflict", "current_revision": 5})
        actions = [
            {"fn": "doMpInlineSelect",
             "args": ["fast", "loc", "local:qwen3-4b"]},
            {"fn": "doMpInlineApply"},
        ]
        out = run_panel(routes, actions=actions)
        assert "mp-action-banner" in out["htmlFinal"]   # A3 横幅
        assert 'data-mp-banner-action' in out["htmlFinal"]
        assert "mp-inline-diff" in out["htmlFinal"]     # 条保留（可重新选择）

    def test_inline_cancel_clears_bar(self, run_panel):
        actions = [
            {"fn": "doMpInlineSelect",
             "args": ["fast", "loc", "local:qwen3-4b"]},
            {"fn": "doMpInlineCancel"},
        ]
        out = run_panel(self._inline_routes(), actions=actions)
        assert "mp-inline-diff" not in out["htmlFinal"]

    def test_inline_apply_pins_select_time_revision(self, run_panel):
        # Review Focus #1：选中后后台轮询推进 revision → apply 仍用选中时
        # 基点（不得借新 revision 让陈旧 work 覆盖他人修改）
        pools_bodies = [_editor_pools_body(), _editor_pools_body(revision=4)]
        routes = self._inline_routes()
        routes["/admin/model-pools"] = {"status": 200, "bodies": pools_bodies}
        actions = [
            {"fn": "doMpInlineSelect",
             "args": ["fast", "loc", "local:qwen3-4b"]},
            {"fn": "renderModelPools", "args": []},   # 模拟后台刷新 rev=4
            {"fn": "doMpInlineApply"},
        ]
        out = run_panel(routes, actions=actions)
        body = _last_update_post(out)[-1]["body"]
        assert body["expected_revision"] == 3


# ── 卡片单动作内联编辑（2026-11-03 用户裁决：模态 → 卡片）──────────────
# 契约：
# - 每张候选卡有 [↑][↓][删除] 动作行（首候选 ↑ 禁用 / 末候选 ↓ 禁用）
# - 候选列表下方有「+ 新增候选…」目录下拉（data-mp-inline-add）
# - 上移/下移 = 交换相邻候选并交换 priority（承旧 mpEditMove 语义）
# - 新增 = 链尾 push，priority = maxP+1（承旧 mpEditAddCandidate 语义）
# - 删除 = splice 移除（validate 拦 0 候选 — 门禁兜底）
# - 每动作独立走 beginInline 会话：diff 条 + 自动预览 + CAS 应用
# - move/delete 不需要目录（ruling 2）；add 需要


class TestCardInlineOps:
    def _ops_routes(self, **kw):
        routes = _editor_routes(**kw)
        routes["/admin/model-pools/catalog"] = {"status": 200,
                                                "body": _CATALOG_BODY}
        return routes

    def test_card_ops_row_renders_with_edge_disable(self, run_panel):
        out = run_panel(self._ops_routes())
        h = out["htmlFinal"]
        # 两候选各有 up/down/del 动作钮
        assert h.count('data-mp-cand-op="up"') == 2
        assert h.count('data-mp-cand-op="down"') == 2
        assert h.count('data-mp-cand-op="del"') == 2
        # 首候选（loc，视图序第一）↑ 禁用；末候选 ↓ 禁用
        m = re.search(r'data-mp-cand-op="up"[^>]*data-mp-cand="loc"', h) \
            or re.search(r'data-mp-cand-op="up"[^>]*disabled[^>]*>', h)
        assert m, "up button missing"
        assert 'disabled' in re.search(
            r'<button[^>]*data-mp-cand-op="up"[^>]*data-mp-cand="loc"[^>]*>',
            h).group(0)
        # 视图末候选 = cld（dang 是 raw-only 悬空候选，不渲染卡片）
        assert 'disabled' in re.search(
            r'<button[^>]*data-mp-cand-op="down"[^>]*data-mp-cand="cld"[^>]*>',
            h).group(0)

    def test_add_row_renders_with_catalog_options(self, run_panel):
        out = run_panel(self._ops_routes(),
                        actions=[{"fn": "mpPrimeInline"}])
        h = out["htmlFinal"]
        assert 'data-mp-inline-add="fast"' in h
        assert 'value="cloud:tathr-glm/glm-5"' in h   # 新增用同一目录

    def test_inline_move_down_swaps_priorities(self, run_panel):
        # loc(P1) ↓ → 与 dang(P2) 交换：loc=P2, dang=P1
        actions = [
            {"fn": "doMpInlineMove", "args": ["fast", "loc", "down"]},
            {"fn": "doMpInlineApply"},
        ]
        out = run_panel(self._ops_routes(), actions=actions)
        h = out["htmlFinal"]
        assert "mp-inline-diff" in h or "已更新" in \
            [t["message"] for t in out["toasts"]].__str__()
        body = _last_update_post(out)[-1]["body"]
        cands = {c["id"]: c["priority"]
                 for c in body["pools"]["fast"]["candidates"]}
        assert cands["loc"] == 2
        assert cands["dang"] == 1
        assert body["expected_revision"] == 3

    def test_inline_add_appends_at_chain_tail(self, run_panel):
        # raw 链尾 = dang(P2) → 新候选 priority 3
        actions = [
            {"fn": "doMpInlineAdd", "args": ["fast", "local:qwen3-4b"]},
            {"fn": "doMpInlineApply"},
        ]
        out = run_panel(self._ops_routes(), actions=actions)
        h = out["htmlFinal"]
        msgs = str([t["message"] for t in out["toasts"]])
        # 应用成功后 diff 条被清除 → 条/成功 toast 二选一
        assert "mp-inline-diff" in h or "已更新" in msgs
        assert "新增候选" in h or "已更新" in msgs
        body = _last_update_post(out)[-1]["body"]
        cands = body["pools"]["fast"]["candidates"]
        added = [c for c in cands if c["id"] not in ("loc", "dang")]
        assert len(added) == 1
        assert added[0]["model_name"] == "qwen3-4b"
        assert added[0]["priority"] == 3    # maxP+1（链尾）
        assert added[0]["id"].startswith("cand-")
        assert "dang" in [c["id"] for c in cands]   # raw 基底防丢数据

    def test_inline_delete_removes_candidate(self, run_panel):
        # 删 loc（视图+raw 双可见；dang 是 raw-only，UI 上无删除入口）
        actions = [
            {"fn": "doMpInlineDelete", "args": ["fast", "loc"]},
            {"fn": "doMpInlineApply"},
        ]
        out = run_panel(self._ops_routes(), actions=actions)
        h = out["htmlFinal"]
        msgs = str([t["message"] for t in out["toasts"]])
        assert "mp-inline-diff" in h or "已更新" in msgs
        assert "删除候选" in h or "已更新" in msgs
        body = _last_update_post(out)[-1]["body"]
        ids = [c["id"] for c in body["pools"]["fast"]["candidates"]]
        assert "loc" not in ids
        assert "dang" in ids   # raw 基底防丢数据
        assert body["expected_revision"] == 3

    def test_inline_delete_last_candidate_blocked_by_gate(self, run_panel):
        # cross-review I1：末候选删除的兜底不是 validate — 后端对 0 候选
        # 不报 issue（config.py 只静默 enabled=false），validate 仍 valid:true；
        # 真正拦下的是 dry-run 双协议 chosen=null → previewWork
        # code=none_chosen「已阻止应用」+ 应用钮禁用（ruling 1 的实际机制）
        body = _editor_pools_body()
        body["pools"]["fast"]["candidates"] = [
            c for c in body["pools"]["fast"]["candidates"]
            if c["id"] != "dang"]
        body["raw"]["pools"]["fast"]["candidates"] = [
            c for c in body["raw"]["pools"]["fast"]["candidates"]
            if c["id"] != "dang"]
        routes = self._ops_routes()
        routes["/admin/model-pools"] = {"status": 200, "body": body}
        routes["POST /admin/model-pools/validate"] = {
            "status": 200, "body": {"valid": True, "issues": []}}   # 后端放行
        routes["POST /admin/model-pools/dry-run"] = {
            "status": 200,
            "body": {"chosen": None, "error": None, "decisions": [],
                     "pool": "fast", "protocol": "openai"}}
        out = run_panel(routes, actions=[
            {"fn": "doMpInlineDelete", "args": ["fast", "loc"]}])
        h = out["htmlFinal"]
        assert "已阻止应用" in h, "末候选删除必须被 none_chosen 门禁拦下"
        assert "两个协议均无可用候选" in h, h
        m = re.search(r'<button[^>]*data-mp-inline-apply="fast\|loc"[^>]*>',
                      h)
        assert m and "disabled" in m.group(0), "应用钮必须保持禁用"
        # 门禁兜底：配置未落盘（无 update POST）
        posts = [c for c in out["calls"]
                 if c["url"] == "/admin/model-pools" and c["method"] == "POST"]
        assert not posts, "被拦的会话不得 POST 配置更新"

    def test_validate_http_error_surfaces_real_error_not_fake_invalid(
            self, run_panel):
        # 2026-11-04 用户报障：只读预览挡 POST /admin/model-pools/validate
        # → 403 {"error":"read-only preview…"}（无 valid 字段）。previewWork
        # 旧实现只读 d.valid（undefined→!valid）→ 误走「校验未通过」+ 空
        # issues 列表，真实原因（HTTP 403）被完全吞掉。修复：validate 检查
        # res.ok，非 2xx → code=http_fail，展示真实 HTTP 状态 + 服务器 error
        # 文本，绝不冒充空「校验未通过」；应用钮保持禁用、不 POST 配置。
        routes = self._ops_routes()
        routes["POST /admin/model-pools/validate"] = {
            "status": 403,
            "body": {"error": "read-only preview - mutating action blocked"}}
        actions = [{"fn": "doMpInlineMove", "args": ["fast", "loc", "down"]}]
        out = run_panel(routes, actions=actions)
        h = out["htmlFinal"]
        # 不再误报「校验未通过」（该文案只属于 valid:false + 有 issues）
        assert "校验未通过" not in h, \
            "非 2xx 的 validate 不得渲染为空的『校验未通过』: " + h
        # 展示真实原因：HTTP 状态 + 服务器 error 文本
        assert "403" in h, h
        assert "read-only preview" in h, h
        # 门禁语义不变：应用钮禁用（validated=false）
        m = re.search(r'<button[^>]*data-mp-inline-apply="fast\|loc"[^>]*>',
                      h)
        assert m and "disabled" in m.group(0), "预览失败应用钮必须保持禁用"
        # 不得落盘（无 update POST）
        posts = [c for c in out["calls"]
                 if c["url"] == "/admin/model-pools" and c["method"] == "POST"]
        assert not posts, "预览 HTTP 失败的会话不得 POST 配置更新"

    def test_move_and_delete_work_without_catalog(self, run_panel):
        # ruling 2：move/delete 不依赖目录就绪（目录拉取失败也不挡）
        routes = _editor_routes()   # 无 catalog 路由 → 拉取失败
        # loc 在链首：↑ 是正确静默 no-op；用 ↓（与 dang 交换）
        actions = [{"fn": "doMpInlineMove", "args": ["fast", "loc", "down"]}]
        out = run_panel(routes, actions=actions)
        assert "mp-inline-diff" in out["htmlFinal"]
        routes2 = _editor_routes()
        actions2 = [{"fn": "doMpInlineDelete", "args": ["fast", "loc"]}]
        out2 = run_panel(routes2, actions=actions2)
        assert "mp-inline-diff" in out2["htmlFinal"]

    def test_add_requires_catalog(self, run_panel):
        routes = _editor_routes()   # 无 catalog
        actions = [{"fn": "doMpInlineAdd", "args": ["fast", "local:qwen3-4b"]}]
        out = run_panel(routes, actions=actions)
        assert any(t["kind"] == "error" for t in out["toasts"])
        assert "mp-inline-diff" not in out["htmlFinal"]
        assert not [c for c in out["calls"]
                    if c["url"] == "/admin/model-pools"
                    and c["method"] == "POST"]


class TestParamsPanel:
    """Task 4：池参数 = 卡内『高级』展开（2026-11-03 裁决 2 — 无模态）。

    契约：
    - 池头/未配置卡头按钮 = data-mp-params-toggle『高级』（编辑模态入口移除）
    - 展开 → 卡内 .mp-params：max_attempts/deadline_ms 数字框（初值取 raw def）
      + accept_declared 勾选 + 预览钮；展开态进 structSig（开合即重建）
    - 预览（doMpInlineParams）→ param 会话（anchor=null → diff 条池底）
      summary 列变更项 旧→新；应用走同一 CAS 门禁
    - Esc 二级：收起高级面板（一级仍是行内 diff 条）
    """

    def _routes(self, **kw):
        routes = _editor_routes(**kw)
        routes["/admin/model-pools/catalog"] = {"status": 200,
                                                "body": _CATALOG_BODY}
        return routes

    def test_header_button_is_advanced_toggle(self, run_panel):
        out = run_panel(self._routes())
        h = out["htmlFinal"]
        assert 'data-mp-params-toggle="fast"' in h
        assert ">高级</button>" in h
        # 池头不再有模态编辑入口（编辑 → 高级）
        assert 'data-mp-edit="fast"' not in h
        # Ruling（Task 5）：高级面板只在已配置池 — 池参数属已存在的池，
        # 未配置池先建池（无 raw 基底，param 会话无从谈起）
        assert 'data-mp-params-toggle="small"' not in h
        assert "高级配置" not in h

    def test_toggle_expands_panel_with_prefilled_inputs(self, run_panel):
        out = run_panel(self._routes(),
                        actions=[{"fn": "doMpParamsToggle", "args": ["fast"]}])
        h = out["htmlFinal"]
        assert 'data-mp-params="fast"' in h          # 面板（区别于 toggle 钮）
        assert 'data-mp-param="max_attempts"' in h
        assert 'value="2"' in h                      # raw 初值
        assert 'data-mp-param="deadline_ms"' in h
        assert 'value="60000"' in h
        assert 'data-mp-param="accept_declared"' in h
        assert 'data-mp-params-preview="fast"' in h

    def test_params_open_state_in_sig_no_flicker(self, run_panel):
        # 对位 test_timeline_open_state_in_sig_no_flicker（计划 M6）：
        # 展开 = 开合进 sig → 重建一次；之后轮询数据不变 → mpPools 零整写
        # （面板输入框是结构，开合必须重建；无关轮询不闪烁）
        out = run_panel(self._routes(), poll_ticks=1,
                        store_state={"tab_active": "tab-model-pools"},
                        actions=[{"fn": "doMpParamsToggle", "args": ["fast"]}])
        wc = out["writeCounts"]
        assert wc.get("mpPools") == 2, wc   # 首屏 + 展开重建；轮询零整写
        assert 'data-mp-params="fast"' in out["htmlFinal"]

    def test_toggle_off_collapses(self, run_panel):
        actions = [{"fn": "doMpParamsToggle", "args": ["fast"]}]
        out = run_panel(self._routes(), actions=actions)
        assert 'data-mp-params="fast"' in out["htmlFinal"]
        out2 = run_panel(self._routes(), actions=actions * 2)
        assert 'data-mp-params="fast"' not in out2["htmlFinal"]

    def test_params_preview_builds_session_and_apply_posts(self, run_panel):
        actions = [
            {"fn": "doMpParamsToggle", "args": ["fast"]},
            # overrides 直驱（harness 元素 mock 无 querySelector —
            # DOM 读取路径由交互测试真实浏览器覆盖）
            {"fn": "doMpInlineParams", "args": ["fast", {"deadline_ms": 120000}]},
        ]
        out = run_panel(self._routes(), actions=actions)
        h = out["htmlFinal"]
        assert "mp-inline-diff" in h
        assert "池参数" in h and "120000" in h       # summary 列变更项 旧→新
        out2 = run_panel(self._routes(),
                         actions=actions + [{"fn": "doMpInlineApply"}])
        body = _last_update_post(out2)[-1]["body"]
        fp = body["pools"]["fast"]
        assert fp["deadline_ms"] == 120000
        assert fp["max_attempts"] == 2               # 未改字段原样保留
        assert fp["accept_declared"] is True
        assert body["expected_revision"] == 3

    def test_params_checkbox_flips(self, run_panel):
        actions = [
            {"fn": "doMpParamsToggle", "args": ["fast"]},
            {"fn": "doMpInlineParams",
             "args": ["fast", {"accept_declared": False}]},
            {"fn": "doMpInlineApply"},
        ]
        out = run_panel(self._routes(), actions=actions)
        body = _last_update_post(out)[-1]["body"]
        assert body["pools"]["fast"]["accept_declared"] is False

    def test_esc_collapses_params_panel(self, run_panel):
        # Esc 分级：无行内会话时 → 收起高级面板
        out = run_panel(self._routes(), store_state={
            "tab_active": "tab-model-pools"}, actions=[
            {"fn": "doMpParamsToggle", "args": ["fast"]},
            {"fn": "fireKey", "args": ["Escape"]},
            {"fn": "_drain"}])   # 收起重建是异步渲染 — 微任务拍后取终态
        assert 'data-mp-params="fast"' not in out["htmlFinal"]


class TestP2Optimistic:
    """B2 乐观 UI + 切换中骨架态：请求瞬间即反馈（灯/骨架），完成回真值。

    契约（captureAtFetch — 每次请求瞬间快照元素 className）：
    - toggle 发请求前：池卡进入 mp-busy 骨架态；协议灯直写乐观目标类
      （启用→mp-lamp-ok / 停用→mp-lamp-warn，与 lampForProtocol 同词表）
    - 响应完成（无论成败）：乐观态清除（fetch 段 finally），重渲染回真值
    - 行内应用（A2 apply）同样在途 markBusy、完成清除
    """

    def _cat_routes(self, **kw):
        routes = _editor_routes(**kw)
        routes["/admin/model-pools/catalog"] = {"status": 200,
                                                "body": _CATALOG_BODY}
        return routes

    def test_toggle_shows_optimistic_lamp_and_busy_during_post(self, run_panel):
        out = run_panel(_routes(), toggle={"pool": "fast", "enable": True},
                        capture_at_fetch=["mp-lamp-fast-openai",
                                          "mp-card-fast"])
        # POST 在途瞬间：灯已是乐观目标类、卡带骨架 busy
        post = [s for s in out["fetchSnapshots"]
                if s["method"] == "POST"
                and s["url"] == "/admin/model-pools/toggle"]
        assert len(post) == 1
        assert "mp-lamp-ok" in post[0]["cls"]["mp-lamp-fast-openai"]
        assert "mp-busy" in post[0]["cls"]["mp-card-fast"]
        # 响应完成后：重拉渲染，乐观态清除回服务端真值
        gets = [s for s in out["fetchSnapshots"]
                if s["method"] == "GET" and s["url"] == "/admin/model-pools"]
        assert gets
        assert "mp-busy" not in gets[-1]["cls"]["mp-card-fast"]
        assert "mp-lamp-ok" not in gets[-1]["cls"]["mp-lamp-fast-openai"]

    def test_toggle_failure_reverts_optimistic_state(self, run_panel):
        routes = _routes(toggle_status=500, toggle_body={"error": "boom"})
        out = run_panel(routes, toggle={"pool": "fast", "enable": False},
                        capture_at_fetch=["mp-lamp-fast-anthropic",
                                          "mp-card-fast"])
        post = [s for s in out["fetchSnapshots"]
                if s["method"] == "POST"
                and s["url"] == "/admin/model-pools/toggle"]
        assert "mp-lamp-warn" in post[0]["cls"]["mp-lamp-fast-anthropic"]
        assert "mp-busy" in post[0]["cls"]["mp-card-fast"]
        # 失败：回滚乐观态 + A3 横幅 + busy 清除
        assert "mp-action-banner" in out["htmlFinal"]
        gets = [s for s in out["fetchSnapshots"]
                if s["method"] == "GET" and s["url"] == "/admin/model-pools"]
        assert gets
        assert "mp-busy" not in gets[-1]["cls"]["mp-card-fast"]
        assert "mp-lamp-warn" not in gets[-1]["cls"]["mp-lamp-fast-anthropic"]
        assert "mp-busy" not in out["htmlFinal"]

    def test_inline_apply_marks_pool_busy(self, run_panel):
        actions = [
            {"fn": "doMpInlineSelect", "args": ["fast", "loc", "local:qwen3-4b"]},
            {"fn": "doMpInlineApply"},
        ]
        out = run_panel(self._cat_routes(), actions=actions,
                        capture_at_fetch=["mp-card-fast"])
        post = [s for s in out["fetchSnapshots"]
                if s["method"] == "POST" and s["url"] == "/admin/model-pools"]
        assert len(post) == 1
        assert "mp-busy" in post[0]["cls"]["mp-card-fast"]
        # 成功后重拉：busy 清除
        gets = [s for s in out["fetchSnapshots"]
                if s["method"] == "GET" and s["url"] == "/admin/model-pools"]
        assert gets
        assert "mp-busy" not in gets[-1]["cls"]["mp-card-fast"]



class TestP2Keyboard:
    """B4 键盘流：E 展开高级面板 / Esc 分级退出；表单控件内不劫持输入。

    契约（harness fireKey — 派发 keydown 到 document 监听）：
    - E：焦点元素归属 data-mp-card 池 → doMpParamsToggle(pool)；INPUT/
      SELECT/TEXTAREA 聚焦时忽略（不劫持输入）；仅本 tab 激活时生效
    - Esc 一级取消行内 diff 条；二级收起高级面板（编辑器模态已退役）
    - 未过预览的应用按钮（行内条）disabled + title 原因
    """

    def _kb_routes(self):
        routes = _editor_routes()
        routes["/admin/model-pools/catalog"] = {"status": 200,
                                                "body": _CATALOG_BODY}
        return routes

    def test_key_e_opens_editor_for_focused_pool(self, run_panel):
        # E = 聚焦池展开/收起『高级』面板（承旧「E 进编辑」语义）
        actions = [{"fn": "fireKey",
                    "args": ["e", "mp-card-fast", {"data-mp-card": "fast"}]}]
        out = run_panel(_routes(), actions=actions,
                        store_state={"tab_active": "tab-model-pools"})
        assert 'data-mp-params="fast"' in out["htmlFinal"]

    def test_key_e_ignored_in_form_controls(self, run_panel):
        state = {"tab_active": "tab-model-pools"}
        # SELECT/INPUT 聚焦 → E 被忽略（不劫持输入）
        out = run_panel(_routes(),
                        actions=[{"fn": "fireKey",
                                  "args": ["e", "mp-any-sel", None, "SELECT"]},
                                 {"fn": "fireKey",
                                  "args": ["e", "mp-any-in", None, "INPUT"]}],
                        store_state=state)
        assert 'data-mp-params=' not in out["htmlFinal"]
        # 对照组：非表单控件同键 → 展开（证明忽略是针对性的而非功能缺失）
        out2 = run_panel(_routes(),
                         actions=[{"fn": "fireKey",
                                   "args": ["e", "mp-card-fast",
                                            {"data-mp-card": "fast"}]}],
                         store_state=state)
        assert 'data-mp-params="fast"' in out2["htmlFinal"]

    def test_esc_closes_inline_bar_first_then_modal(self, run_panel):
        # Esc 分级：一级关行内 diff 条（高级面板不动）；二级收起高级面板
        routes = self._kb_routes()
        state = {"tab_active": "tab-model-pools"}
        base = [
            {"fn": "doMpInlineSelect",
             "args": ["fast", "loc", "local:qwen3-4b"]},
            {"fn": "doMpParamsToggle", "args": ["fast"]},
        ]
        out1 = run_panel(routes, actions=base + [{"fn": "fireKey",
                                                  "args": ["Escape"]}],
                         store_state=state)
        assert "mp-inline-diff" not in out1["htmlFinal"]
        assert 'data-mp-params="fast"' in out1["htmlFinal"]
        out2 = run_panel(routes, actions=base + [
            {"fn": "fireKey", "args": ["Escape"]},
            {"fn": "fireKey", "args": ["Escape"]},
            {"fn": "_drain"}],   # 二级收起重建异步 — 拍后取终态
            store_state=state)
        assert 'data-mp-params="fast"' not in out2["htmlFinal"]

    def test_apply_button_disabled_has_reason_title(self, run_panel):
        # 行内条：未通过预览 → 应用 disabled + title 原因（模态版已退役）
        routes = self._kb_routes()
        routes["POST /admin/model-pools/dry-run"] = {
            "status": 200,
            "body": {"chosen": None, "error": "no_compatible_target",
                     "decisions": [], "pool": "fast", "protocol": "openai"}}
        out = run_panel(routes, actions=[
            {"fn": "doMpInlineSelect",
             "args": ["fast", "loc", "local:qwen3-4b"]}])
        m = re.search(r'data-mp-inline-apply="fast\|loc"[^>]*>',
                      out["htmlFinal"])
        assert m and "disabled" in m.group(0)
        assert m and "预览" in m.group(0)


    def test_inline_cloud_options_from_catalog(self, run_panel):
        routes = _editor_routes()
        routes["/admin/model-pools/catalog"] = {"status": 200,
                                                "body": _CATALOG_BODY}
        out = run_panel(routes, actions=[{"fn": "mpPrimeInline"}])
        # 云候选出现在行内替换/新增下拉（上一版刮错字段 → 恒空）
        assert "cloud:tathr-glm/glm-5" in out["htmlFinal"]
        assert "cloud:Qianfan-Token/deepseek-v4.1-flash" in out["htmlFinal"]

    def test_single_catalog_source_no_legacy_scraping(self, run_panel):
        # 架构契约：目录只来自 catalog 端点 — 不得再刮 /models 与
        # /admin/cloud/providers（字段属别的域，逆向猜 schema 会再断）
        routes = _editor_routes()
        routes["/admin/model-pools/catalog"] = {"status": 200,
                                                "body": _CATALOG_BODY}
        out = run_panel(routes, actions=[{"fn": "mpPrimeInline"}])
        urls = {c["url"] for c in out["calls"]}
        assert "/admin/model-pools/catalog" in urls
        assert "/admin/cloud/providers" not in urls
        assert "/models" not in urls

    def test_non_routable_alias_never_offered(self, run_panel):
        # routable-only（用户决策）：目录只含 cloud_models（可路由集），
        # glm-5-failover 这类手动回退别名不在其中 — 面板不得出现它
        routes = _editor_routes()
        routes["/admin/model-pools/catalog"] = {"status": 200,
                                                "body": _CATALOG_BODY}
        out = run_panel(routes, actions=[{"fn": "mpPrimeInline"}])
        assert "failover" not in out["htmlFinal"]

    def test_catalog_fetch_failure_degrades_without_blocking(
            self, run_panel):
        # catalog 端点故障 → 下拉禁用 + 明示，页面不崩
        routes = _editor_routes()
        routes["/admin/model-pools/catalog"] = {"status": 500, "body": {}}
        out = run_panel(routes, actions=[{"fn": "mpPrimeInline"}])
        assert "目录不可用" in out["htmlFinal"]



_NEW_CAND = {"id": "newloc", "kind": "local", "model_name": "qwen3-32b",
             "declared_protocols": ["openai", "anthropic"],
             "features": ["tools"]}


def _editor_pools_body(revision=3):
    body = json.loads(json.dumps(_POOLS_BODY))
    body["revision"] = revision
    body["configured"] = True
    body["load_error"] = None
    body["raw"] = json.loads(json.dumps(_EDITOR_RAW))
    return body


def _editor_routes(pools_body=None, pools_bodies=None, validate=None,
                   apply_status=200, apply_body=None, status_body=None):
    """编辑器路由。pools_bodies：时序路由（GET 第 N 次返回第 N 个 body）。"""
    pools_route = ({"status": 200, "bodies": pools_bodies}
                   if pools_bodies else None)
    return {
        "/admin/model-pools": pools_route or {
            "status": 200, "body": pools_body or _editor_pools_body()},
        "/admin/model-pools/status": {
            "status": 200, "body": status_body or {"revision": 3, "pools": {}}},
        "/admin/model-pools/runtime": {"status": 200,
                                       "body": {"revision": 3, "pools": {}}},
        "POST /admin/model-pools/validate": {
            "status": 200,
            "body": validate or {"valid": True, "issues": []}},
        "POST /admin/model-pools/dry-run": {
            "status": 200,
            "body": {"chosen": "newloc", "error": None, "decisions": [],
                     "pool": "fast", "protocol": "openai"}},
        "POST /admin/model-pools": {
            "status": apply_status,
            "body": apply_body or {"status": "updated", "revision": 4}},
    }


def _last_update_post(out):
    posts = [c for c in out["calls"]
             if c["url"] == "/admin/model-pools" and c["method"] == "POST"]
    assert posts, "editor must POST /admin/model-pools"
    return posts



# ── Task 7：空态初始化向导（从未配置 → 四角色引导创建）──
# 契约：
# - configured=false + raw=null（从未配置）→ 向导：fast/premium/small/classifier
#   四张角色卡（可移除可恢复），每卡候选下拉带预填启发式
#   （fast=活跃小模型 / premium=大上下文本地或云 / small=最小 / classifier=活跃）
# - 提交：CAS POST expected_revision=0；无候选的角色跳过
# - 文件损坏（load_error≠null）→ 横幅 + 同布局降级渲染

# 零池起步态（从未配置）：单一形态渲染 — 四张未配置卡（大手术 v7.5.0）
def _zero_pool_routes(catalog=None):
    routes = {
        "/admin/model-pools": {"status": 200,
                               "body": {"revision": 0, "pools": {},
                                        "configured": False,
                                        "load_error": None, "raw": None}},
        "/admin/model-pools/status": {"status": 200,
                                      "body": {"revision": 0,
                                               "pools": {}}},
        "/admin/model-pools/runtime": {"status": 200,
                                       "body": {"revision": 0,
                                                "pools": {}}},
    }
    if catalog is not None:
        routes["/admin/model-pools/catalog"] = {"status": 200,
                                                "body": catalog}
    return routes


# ── Task 8：接入片段（客户端复制即用代码）──
# 契约：
# - doMpSnippet(pool)：#mpModal 内 OpenAI + Anthropic 两段可复制代码，
#   base_url 用 location.hostname（缺省 127.0.0.1）+ 8999
# - OpenAI base_url 带 /v1；Anthropic 用裸端口（再加会叠成 /v1/v1）
# - ACL 提示：API key 若配了 models ACL，需含 fabric-<pool> 否则 401
# - doMpSnippetCopy(proto) → navigator.clipboard.writeText

class TestSnippet:
    def test_snippet_renders_both_protocols(self, run_panel):
        out = run_panel(_routes(), actions=[{"fn": "doMpSnippet",
                                             "args": ["flash"]}])
        m = out["modalHtml"]
        assert "fabric-flash" in m
        assert "127.0.0.1:8999/v1" in m             # OpenAI base_url 带 /v1
        assert "from anthropic import Anthropic" in m
        assert "from openai import OpenAI" in m
        assert "models ACL" in m                    # ACL 提示
        assert "/v1/v1" in m                        # 双 /v1 警告

    def test_snippet_copy_uses_clipboard(self, run_panel):
        actions = [
            {"fn": "doMpSnippet", "args": ["flash"]},
            {"fn": "doMpSnippetCopy", "args": ["openai"]},
            {"fn": "doMpSnippetCopy", "args": ["anthropic"]},
        ]
        out = run_panel(_routes(), actions=actions)
        assert len(out["clipboardWrites"]) == 2
        assert "fabric-flash" in out["clipboardWrites"][0]
        assert 'base_url="http://127.0.0.1:8999/v1"' in out["clipboardWrites"][0]
        assert 'base_url="http://127.0.0.1:8999"' in out["clipboardWrites"][1]
        assert any("复制" in t["message"] for t in out["toasts"])

    def test_snippet_pool_name_is_safe_literal(self, run_panel):
        # 敌意池名（含引号/分号/换行类负载）不得逃逸出 model 字面量 —
        # 复制的 Python 代码必须仍是单个完整字符串参数（安全评审）。
        # 注：hostile 只是注入负载字符串（永不执行；测试进程无 shell 调用），
        # 用于断言片段生成端 JSON 转义后它仍是纯数据。
        hostile = 'flash", max_tokens=1); import os; os.system("echo pwn'
        actions = [
            {"fn": "doMpSnippet", "args": [hostile]},
            {"fn": "doMpSnippetCopy", "args": ["openai"]},
            {"fn": "doMpSnippetCopy", "args": ["anthropic"]},
        ]
        out = run_panel(_routes(), actions=actions)
        assert len(out["clipboardWrites"]) == 2
        for text in out["clipboardWrites"]:
            m = re.search(r'^\s*model=(.*),?\s*$', text, re.M)
            assert m, "snippet missing model arg"
            lit = m.group(1).rstrip(",")
            # JSON 字符串字面量（Python 兼容转义）round-trip 回原名 → 无法注入
            assert json.loads(lit) == "fabric-" + hostile

    def test_snippet_scheme_follows_dashboard_origin(self, run_panel):
        # dashboard 经 https 提供时（反代终结 TLS），片段不得降级成 http
        out = run_panel(_routes(),
                        actions=[{"fn": "doMpSnippet", "args": ["fast"]}],
                        location={"protocol": "https:",
                                  "hostname": "iff.example.com"})
        assert "https://iff.example.com:8999" in out["modalHtml"]
        assert "http://" not in out["modalHtml"].replace("https://", "")


# ── 终审修复 pass（评审 f94744b..2e36fdd 后的重要发现，逐条 RED→GREEN）──


class TestInlineGateHttp:
    """dry-run 请求 HTTP 失败 ≠ 预览通过 — 行内门禁不得置 validated
    （模态版随编辑器退役；行内路径同纪律，previewWork code=error）。"""

    def test_inline_dryrun_http_error_blocks_apply(self, run_panel):
        routes = _editor_routes()
        routes["/admin/model-pools/catalog"] = {"status": 200,
                                                "body": _CATALOG_BODY}
        routes["POST /admin/model-pools/dry-run"] = {"status": 500, "body": {}}
        actions = [
            {"fn": "doMpInlineSelect",
             "args": ["fast", "loc", "local:qwen3-4b"]},
            {"fn": "doMpInlineApply"},
        ]
        out = run_panel(routes, actions=actions)
        assert not [c for c in out["calls"]
                    if c["url"] == "/admin/model-pools" and c["method"] == "POST"]
        assert "预览请求失败" in out["htmlFinal"]
        assert "已阻止应用" in out["htmlFinal"]



class TestFixPassRuntimePolling:
    """I5 base.html 缺 <!-- JS:model-pools --> 占位符 + spec §6 5s 轮询。"""

    def test_all_js_modules_have_placeholders(self):
        # JS_MODULES 列出的模块必须在 base.html 有对应占位符，否则
        # get_html 静默不内联（本次 model-pools 即漏 — 功能整页不可用）
        import re as _re
        from inferfabric.dashboard import JS_MODULES
        base = (DASHBOARD_DIR / "base.html").read_text(encoding="utf-8")
        for name in JS_MODULES:
            assert _re.search(
                r"<!--\s*JS:" + _re.escape(name) + r"\s*-->", base), \
                f"base.html missing <!-- JS:{name} --> placeholder"

    def test_runtime_polling_refreshes_when_tab_active(self, run_panel):
        out = run_panel(_routes(), poll_ticks=2,
                        store_state={"tab_active": "tab-model-pools"})
        gets = [c for c in out["calls"]
                if c["url"] == "/admin/model-pools/runtime"]
        assert len(gets) == 3   # 首屏 1 + 2 次滴答

    def test_runtime_polling_skips_other_tabs(self, run_panel):
        out = run_panel(_routes(), poll_ticks=2,
                        store_state={"tab_active": "tab-overview"})
        gets = [c for c in out["calls"]
                if c["url"] == "/admin/model-pools/runtime"]
        assert len(gets) == 1   # 仅首屏

    def test_runtime_polling_skips_when_document_hidden(self, run_panel):
        out = run_panel(_routes(), poll_ticks=2, document_hidden=True,
                        store_state={"tab_active": "tab-model-pools"})
        gets = [c for c in out["calls"]
                if c["url"] == "/admin/model-pools/runtime"]
        assert len(gets) == 1   # 页面隐藏 → 暂停（spec §6）

# ── UI/UX P2 Task 5：B3 状态过渡 + reduced-motion 收录 ──────────
# 契约：
# - .mp-dot/.mp-lamp/.mp-cand-card/.mp-cand-inuse 状态切换（绿/黄/红、
#   选中态、劣化态）有 var(--dur)/var(--ease) 过渡，杜绝硬切；
# - .mp-cand-degraded（冷却中虚线）有过渡声明；
# - 全部 P2 动效/过渡类出现在 prefers-reduced-motion 降级块内。


def _css_rule(selector):
    css = (DASHBOARD_DIR / "fragments" / "style.css").read_text(
        encoding="utf-8")
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert m, "rule {} missing".format(selector)
    return m.group(1)


class TestP2Transitions:
    def test_state_transition_rules_present(self):
        for sel in (".mp-dot", ".mp-lamp", ".mp-cand-card", ".mp-cand-inuse"):
            rule = _css_rule(sel)
            assert "transition:" in rule, sel
            assert "var(--dur)" in rule, sel
            assert "var(--ease)" in rule, sel
        # 劣化态（虚线 + 半透明）单独声明过渡
        assert "transition:" in _css_rule(".mp-cand-degraded")

    def test_all_p2_motion_classes_in_reduced_motion_block(self):
        css = (DASHBOARD_DIR / "fragments" / "style.css").read_text(
            encoding="utf-8")
        blocks = re.findall(
            r"prefers-reduced-motion:\s*reduce\)\s*\{(.*?)\n\}", css, re.S)
        assert blocks, "reduced-motion block missing"
        joined = "\n".join(blocks)
        # 动效类（B2 骨架扫光、调用树流动光点 — 大手术后向导类已删）
        for cls in ("mp-busy", "mp-link-flowing"):
            assert cls in joined, cls
        # B3 过渡类 — 显式收录（全局一刀切之外的逐类声明，可审计）
        for cls in ("mp-dot", "mp-lamp", "mp-cand-card", "mp-cand-inuse",
                    "mp-cand-degraded"):
            assert cls in joined, cls


class TestP2InlineDiffCss:
    """A2 行内 diff 预览条 CSS（P2 Task 1 终审补漏）：spec 要求
    「旧→新，红/绿」双编码 — 规则缺失时 diff 条渲染为无样式默认色文本。"""

    def test_diff_bar_rules_present(self):
        for sel in (".mp-inline-diff", ".mp-diff-old", ".mp-diff-new",
                    ".mp-inline-sel"):
            _css_rule(sel)   # 内部 assert 规则存在

    def test_diff_old_red_new_green_dual_encoding(self):
        # 双编码契约：旧目标红（--crit）/ 新目标绿（--ok）
        assert "var(--crit)" in _css_rule(".mp-diff-old")
        assert "var(--ok)" in _css_rule(".mp-diff-new")
        # 预览结果文案为辅助信息（次级色）
        assert "var(--ink-2)" in _css_rule(".mp-inline-preview")


# ── UI/UX P3 Task 8：C1 延迟心跳迷你图 ──────────────────────────
# 契约：
# - renderModelPools 第 4 个 best-effort fetch（latency；失败 → null 降级）
# - 卡内 id="mp-spark-<pool>-<candId>" 容器常驻；有数据才出 SVG
# - sparkSvg：60×24、polyline stroke var(--accent) + 末点圆、
#   TTFT 反演（越低越高位）
# - latency 数据不进 structSig → 轮询 by-id 更新，mpPools 零整写


def _lat_body(points, pool="fast", cand="loc"):
    return {"pools": {pool: {cand: points}}}


_LAT3 = [
    {"age_s": 30.0, "wall_ts": 1000.0, "ttft_ms": 200.0, "total_ms": 900.0},
    {"age_s": 20.0, "wall_ts": 1010.0, "ttft_ms": 100.0, "total_ms": 800.0},
    {"age_s": 10.0, "wall_ts": 1020.0, "ttft_ms": 300.0, "total_ms": 950.0},
]


class TestP3Spark:
    def _routes(self, latency_body=None, **kw):
        routes = _ops_routes(**kw)
        if latency_body is not None:
            routes["/admin/model-pools/latency"] = {
                "status": 200, "body": latency_body}
        return routes

    def test_spark_renders_polyline_from_latency_data(self, run_panel):
        out = run_panel(self._routes(latency_body=_lat_body(_LAT3)))
        html = out["htmlFinal"]
        assert 'id="mp-spark-fast-loc"' in html
        m = re.search(r'<polyline points="([^"]*)"', html)
        assert m, "polyline missing"
        assert len(m.group(1).split()) == 3      # 3 点
        assert "stroke:var(--accent)" in html
        assert "<circle" in html                 # 末点圆

    def test_spark_updates_by_id_without_rebuild(self, run_panel):
        lat4 = _LAT3 + [{"age_s": 1.0, "wall_ts": 1029.0,
                         "ttft_ms": 150.0, "total_ms": 700.0}]
        routes = self._routes()
        routes["/admin/model-pools/latency"] = {"status": 200, "bodies": [
            _lat_body(_LAT3), _lat_body(lat4)]}
        out = run_panel(routes, poll_ticks=1,
                        store_state={"tab_active": "tab-model-pools"})
        wc = out["writeCounts"]
        assert wc.get("mpPools") == 1            # 结构不变 → 零整写
        assert wc.get("mp-spark-fast-loc", 0) >= 1   # by-id 定点更新
        # 末态内容 = 第 4 点后的 4 点折线
        m = re.search(r'<polyline points="([^"]*)"',
                      out["dyn"]["mp-spark-fast-loc"]["innerHTML"])
        assert m and len(m.group(1).split()) == 4

    def test_spark_hidden_without_data(self, run_panel):
        # 无该候选 latency 数据（端点 200 空池）→ 容器常驻但无 SVG
        out = run_panel(self._routes(latency_body={"pools": {}}))
        html = out["htmlFinal"]
        assert 'id="mp-spark-fast-loc"' in html
        assert "<svg" not in html and "<polyline" not in html

    def test_latency_fetch_failure_degrades(self, run_panel):
        # latency 404 → 面板正常渲染，无 spark SVG（best-effort）
        routes = self._routes()
        routes["/admin/model-pools/latency"] = {"status": 404, "body": None}
        out = run_panel(routes)
        html = out["htmlFinal"]
        assert "fabric-fast" in html             # 池列表照常（额外池追加行）
        assert "<svg" not in html
        lat_gets = [c for c in out["calls"]
                    if c["url"] == "/admin/model-pools/latency"]
        assert len(lat_gets) == 1                # fetch 确实发生且被降级


# ── UI/UX P3 Task 9：C2 失败时间线 ──────────────────────────────
# 契约：
# - 第 5 个 best-effort fetch（events；失败 → null 降级）
# - 池有事件 → 尾部「故障时间线 · N」toggle（默认折叠）；展开 → 横向轴
#   （mp-tl-dot 按事件、left% 最近 30min 窗口、title 含 reason、
#   mp-tl-cooldown/mp-tl-quarantine 着色）
# - 展开态进 structSig（开合是结构）；事件数据不进 sig → by-id 更新


def _events_body(events, pool="fast"):
    return {"pools": {pool: events}}


_EV2 = [
    {"age_s": 1500.0, "wall_ts": 1000.0, "type": "cooldown",
     "candidate_id": "loc", "target": "qwen-small", "reason": "cooldown_401"},
    {"age_s": 300.0, "wall_ts": 2200.0, "type": "quarantine",
     "candidate_id": "cld", "target": "prov/cloud-m", "reason": "quarantine_404"},
]


class TestP3Timeline:
    def _routes(self, events_body=None, **kw):
        routes = _ops_routes(**kw)
        routes["/admin/model-pools/events"] = {
            "status": 200, "body": events_body or {"pools": {}}}
        return routes

    def test_timeline_toggle_collapsed_by_default(self, run_panel):
        out = run_panel(self._routes(events_body=_events_body(_EV2)))
        html = out["htmlFinal"]
        # 默认折叠：按钮在、轴不在
        assert 'data-mp-tl-toggle="fast"' in html
        assert "故障时间线 · 2" in html
        assert 'id="mp-tl-fast"' not in html
        assert 'id="mp-tree-tl-fast"' not in html
        # 展开 → 轴出现：事件点数 = 2、着色、title 含 reason、left% 在 0–100
        out2 = run_panel(self._routes(events_body=_events_body(_EV2)),
                         actions=[{"fn": "doMpTimelineToggle",
                                   "args": ["fast"]}])
        h2 = out2["htmlFinal"]
        assert 'id="mp-tl-fast"' in h2
        # 大手术 T5：展开是状态 — 卡片区与树行下双渲染，各 2 点
        assert 'id="mp-tree-tl-fast"' in h2
        assert h2.count("mp-tl-dot") == 4
        assert "mp-tl-cooldown" in h2 and "mp-tl-quarantine" in h2
        assert "cooldown_401" in h2 and "quarantine_404" in h2
        for m in re.finditer(r'left:([\d.]+)%', h2):
            assert 0.0 <= float(m.group(1)) <= 100.0

    def test_timeline_open_state_in_sig_no_flicker(self, run_panel):
        # 展开 → 重建一次；之后轮询 events 数据变（2→3 条）→ 轴 by-id 更新，
        # mpPools 零整写；toggle 计数文本 by-id 更新
        ev3 = _EV2 + [{"age_s": 60.0, "wall_ts": 2440.0, "type": "probe_fail",
                       "candidate_id": "loc", "target": "qwen-small",
                       "reason": "cooldown_401"}]
        routes = self._routes()
        routes["/admin/model-pools/events"] = {"status": 200, "bodies": [
            _events_body(_EV2), _events_body(_EV2), _events_body(ev3)]}
        out = run_panel(routes, poll_ticks=1,
                        store_state={"tab_active": "tab-model-pools"},
                        actions=[{"fn": "doMpTimelineToggle",
                                  "args": ["fast"]}])
        wc = out["writeCounts"]
        assert wc.get("mpPools") == 2          # 首屏 + 展开重建；轮询零整写
        assert wc.get("mp-tl-fast", 0) == 1    # 轮询 by-id 轴更新
        assert out["dyn"]["mp-tl-fast"]["innerHTML"].count("mp-tl-dot") == 3
        assert out["dyn"]["mp-tl-toggle-fast"]["textContent"] == "故障时间线 · 3"

    def test_timeline_hidden_without_events(self, run_panel):
        out = run_panel(self._routes(events_body={"pools": {}}))
        assert "data-mp-tl-toggle" not in out["htmlFinal"]
        assert "mp-tl-dot" not in out["htmlFinal"]
        ev_gets = [c for c in out["calls"]
                   if c["url"] == "/admin/model-pools/events"]
        assert len(ev_gets) == 1                # fetch 发生且空池 → 无 toggle


# ── UI/UX P3 Task 10：C3 活体光带 + C4 劣化提示 ─────────────────
# 契约：
# - 池卡顶 mp-beam 三态纯函数 beamClass：候选 last_attempt.ok 且 <30s →
#   flow（流动动画）；无新鲜交换但有 chosen → idle；全协议无 chosen →
#   dark（虚线暗态）；applyDynamic by-id className 更新
# - isDegraded 纯函数：首候选 cooling && 任一协议 chosen → 池卡引导条
#   「首选已降级」+ 查看回退链（卡加 mp-highlight）+ × 关闭
#   （_degradeDismissed；劣化解除清键重新武装）
# - 引导条在否 + dismiss 态进 sig；动效进 reduced-motion 降级块


def _rt_with_last_attempt(cand_idx, ok, age_s):
    rt = json.loads(json.dumps(_RUNTIME_BODY))
    rt["pools"]["fast"]["candidates"][cand_idx]["last_attempt"] = {
        "ok": ok, "status": 200 if ok else 503, "age_s": age_s}
    return rt


def _status_no_chosen():
    st = json.loads(json.dumps(_STATUS_BODY))
    st["pools"]["fast"]["protocols"]["openai"] = {
        "chosen": None, "error": "无可用候选", "decisions": []}
    return st


class TestP3Beam:
    def test_beam_flows_only_on_recent_exchange(self, run_panel):
        # cld 新鲜交换（age 5s）→ flow
        out = run_panel(_ops_routes(
            runtime_body=_rt_with_last_attempt(1, True, 5.0)))
        assert 'id="mp-beam-fast"' in out["htmlFinal"]
        assert "mp-beam-flow" in out["htmlFinal"]
        # 交换太旧（120s）→ idle（有 chosen）
        out = run_panel(_ops_routes(
            runtime_body=_rt_with_last_attempt(1, True, 120.0)))
        assert "mp-beam-idle" in out["htmlFinal"]
        # 全协议无 chosen → dark（虚线暗态）
        out = run_panel(_ops_routes(
            status_body=_status_no_chosen(),
            runtime_body=_rt_with_last_attempt(1, True, 5.0)))
        assert "mp-beam-dark" in out["htmlFinal"]

    def test_beam_class_updates_by_id(self, run_panel):
        # 轮询中 last_attempt 变新鲜 → beam className by-id 更新，零整写
        routes = _ops_routes()
        routes["/admin/model-pools/runtime"] = {"status": 200, "bodies": [
            _RUNTIME_BODY, _rt_with_last_attempt(1, True, 5.0)]}
        out = run_panel(routes, poll_ticks=1,
                        store_state={"tab_active": "tab-model-pools"})
        assert out["writeCounts"].get("mpPools") == 1
        assert out["dyn"]["mp-beam-fast"]["className"] \
            == "mp-beam mp-beam-flow"


class TestP3Degrade:
    def test_degrade_hint_when_first_candidate_cooling_with_chosen(
            self, run_panel):
        # 默认夹具：loc 冷却（首候选）+ openai chosen=loc → 引导条
        out = run_panel(_ops_routes())
        html = out["htmlFinal"]
        assert "mp-degrade" in html
        assert "首选已降级" in html
        assert 'data-mp-degrade-view="fast"' in html
        assert 'data-mp-degrade-dismiss="fast"' in html
        # 首候选健康 → 不出
        rt_ok = json.loads(json.dumps(_RUNTIME_BODY))
        rt_ok["pools"]["fast"]["candidates"][0]["cooling"] = None
        out = run_panel(_ops_routes(runtime_body=rt_ok))
        assert "mp-degrade" not in out["htmlFinal"]
        # 无 chosen → 不出（劣化无服务对象）
        out = run_panel(_ops_routes(status_body=_status_no_chosen()))
        assert "mp-degrade" not in out["htmlFinal"]

    def test_degrade_view_highlights_decisions(self, run_panel):
        out = run_panel(_ops_routes(),
                        actions=[{"fn": "doMpDegradeView", "args": ["fast"]}])
        assert "mp-highlight" in out["dyn"]["mp-card-fast"]["className"]

    def test_degrade_dismiss_until_state_changes(self, run_panel):
        # 关闭 → 同态轮询不重现
        routes = _ops_routes()
        routes["/admin/model-pools/runtime"] = {"status": 200, "bodies": [
            _RUNTIME_BODY, _RUNTIME_BODY, _RUNTIME_BODY]}
        out = run_panel(routes, poll_ticks=1,
                        store_state={"tab_active": "tab-model-pools"},
                        actions=[{"fn": "doMpDegradeDismiss",
                                  "args": ["fast"]}])
        assert "mp-degrade" not in out["htmlFinal"]
        # 劣化解除（轮询见健康态清 dismiss 键）→ 再劣化 → 重现（重新武装）
        rt_ok = json.loads(json.dumps(_RUNTIME_BODY))
        rt_ok["pools"]["fast"]["candidates"][0]["cooling"] = None
        routes = _ops_routes()
        routes["/admin/model-pools/runtime"] = {"status": 200, "bodies": [
            _RUNTIME_BODY, rt_ok, _RUNTIME_BODY]}
        out = run_panel(routes, poll_ticks=2,
                        store_state={"tab_active": "tab-model-pools"},
                        actions=[{"fn": "doMpDegradeDismiss",
                                  "args": ["fast"]}])
        assert "mp-degrade" in out["htmlFinal"]

    def test_p3_motion_in_reduced_motion_block(self):
        css = (DASHBOARD_DIR / "fragments" / "style.css").read_text(
            encoding="utf-8")
        blocks = re.findall(
            r"prefers-reduced-motion:\s*reduce\)\s*\{(.*?)\n\}", css, re.S)
        joined = "\n".join(blocks)
        assert "mp-beam-flow" in joined
        assert "mp-highlight" in joined


class TestCallTree:
    """大手术 T2：linkState 五态纯函数 + treeHtml 四行调用树。

    树契约（用户 2026-10-25）：顶部「:8999 → fabric-<角色> → 模型」四行；
    绿色+数据流动 = 正在被调用（真实 ok 交换，非轮询探测）；断链 = 故障；
    缺失组灰虚线 + 「未配置」不消失；四角色固定序 flash/max/lite/classifier
    （池 v2 规范名，用户可见名 fabric-*），四角色之外的额外池追加其后（R3）。
    """

    # ── linkState 纯函数 ──────────────────────────────────────

    def _link(self, run_panel, defn=None, rt=None):
        out = run_panel(_routes(), actions=[
            {"fn": "mpLinkState", "args": [defn, rt]},
        ])
        return out["results"][0]

    def test_link_state_unconfigured(self, run_panel):
        # 无 def（YAML 未配置该组）→ unconfigured — 缺失组在树上不消失
        assert self._link(run_panel)["cls"] == "unconfigured"

    def test_link_state_flowing(self, run_panel):
        out = self._link(run_panel, defn={"issues": []},
                         rt={"candidates": [
                             {"id": "a", "last_attempt": {"ok": True,
                                                          "age_s": 10}}]})
        assert out["cls"] == "flowing"

    def test_link_state_flowing_window_60(self, run_panel):
        # 流动窗 FLOW_WINDOW_S=60（树口径比卡片光带 30s 宽 — 树答"近期
        # 有被调用"）；45s 仍流动，75s 退回 idle（两边界分钉窗口值）
        assert self._link(run_panel, defn={"issues": []},
                          rt={"candidates": [
                              {"id": "a", "last_attempt": {"ok": True,
                                                           "age_s": 45}}]}
                          )["cls"] == "flowing"
        assert self._link(run_panel, defn={"issues": []},
                          rt={"candidates": [
                              {"id": "a", "last_attempt": {"ok": True,
                                                           "age_s": 75}}]}
                          )["cls"] == "idle"

    def test_link_state_idle(self, run_panel):
        # active、无 cooling、无近期 attempt → idle（可路由但静默）
        out = self._link(run_panel, defn={"issues": []},
                         rt={"candidates": [
                             {"id": "a", "active": True,
                              "last_attempt": {"ok": True, "age_s": 300}}]})
        assert out["cls"] == "idle"

    def test_link_state_cooldown(self, run_panel):
        out = self._link(run_panel, defn={"issues": []},
                         rt={"candidates": [
                             {"id": "a", "cooling": {"remaining_s": 120}}]})
        assert out["cls"] == "cooldown"

    def test_link_state_fail_on_issues(self, run_panel):
        out = self._link(run_panel, defn={"issues": ["no_candidate"]}, rt={})
        assert out["cls"] == "fail"

    def test_link_state_fail_on_recent_failed_attempt(self, run_panel):
        # 近窗真实尝试失败且窗内无成功交换 → 断链（红），
        # 陈旧失败（>窗）不算 — 历史故障归 C2 时间线
        assert self._link(run_panel, defn={"issues": []},
                          rt={"candidates": [
                              {"id": "a", "last_attempt": {"ok": False,
                                                           "age_s": 5}}]}
                          )["cls"] == "fail"
        assert self._link(run_panel, defn={"issues": []},
                          rt={"candidates": [
                              {"id": "a", "last_attempt": {"ok": False,
                                                           "age_s": 90}}]}
                          )["cls"] == "idle"

    def test_link_state_flowing_beats_cooldown(self, run_panel):
        # 首候选冷却但回退候选窗内有真实成功交换 → flowing（数据在流动，
        # 降级细节归 C4 提示，树不降级显示）
        out = self._link(run_panel, defn={"issues": []},
                         rt={"candidates": [
                             {"id": "a", "cooling": {"remaining_s": 60}},
                             {"id": "b", "last_attempt": {"ok": True,
                                                          "age_s": 8}}]})
        assert out["cls"] == "flowing"

    # ── treeHtml 渲染 ─────────────────────────────────────────

    _TREE_DEFS = {"revision": 1, "pools": {
        "lite": {"enabled": True, "issues": [],
                 "candidates": [{"id": "m1", "priority": 1, "kind": "local",
                                 "target": "Qwen38-27B-TXT"}]},
    }}

    def _tree(self, run_panel, defs, rt=None):
        out = run_panel(_routes(), actions=[
            {"fn": "mpTreeHtml", "args": [defs, rt or {"pools": {}}]},
        ])
        return out["results"][0]

    def test_tree_four_rows_fixed_order(self, run_panel):
        html = self._tree(run_panel, json.loads(json.dumps(self._TREE_DEFS)))
        pos = {r: html.find('data-mp-tree-pool="%s"' % r)
               for r in ("flash", "max", "lite", "classifier")}
        assert all(p >= 0 for p in pos.values()), "四角色行必须俱在"
        assert (pos["flash"] < pos["max"] < pos["lite"]
                < pos["classifier"]), "固定序 flash,max,lite,classifier"
        assert html.count("未配置") == 3, "缺失组（flash/max/classifier）灰显未配置"
        assert "mp-link-unconfigured" in html, "未配置链路段走灰虚线态"

    def test_tree_extra_pool_appended(self, run_panel):
        defs = json.loads(json.dumps(self._TREE_DEFS))
        defs["pools"]["custom-x"] = {
            "enabled": True, "issues": [],
            "candidates": [{"id": "cx", "priority": 1, "kind": "cloud",
                            "target": "prov/x-m"}]}
        html = self._tree(run_panel, defs)
        assert html.find('data-mp-tree-pool="custom-x"') \
            > html.find('data-mp-tree-pool="classifier"'), \
            "额外池必须追加四角色之后（R3 不隐藏）"
        assert "fabric-custom-x" in html

    def test_tree_row_structure(self, run_panel):
        html = self._tree(run_panel, json.loads(json.dumps(self._TREE_DEFS)))
        i = html.find('data-mp-tree-pool="lite"')
        assert i >= 0
        row = html[i:html.find("</div>", i)]
        # 行契约：端口 → 角色 → 模型叶 + 链路段类
        assert ":8999" in row
        assert "fabric-lite" in row
        assert "Qwen38-27B-TXT" in row
        assert "mp-link mp-link-idle" in row, "配置且静默 → 实线 idle 链路段"

    def test_tree_link_state_wired_from_runtime(self, run_panel):
        # 树行链路态由 runtime 喂给 linkState — 真实交换 → flowing 链路
        rt = {"pools": {"lite": {"candidates": [
            {"id": "m1", "last_attempt": {"ok": True, "age_s": 8}}]}}}
        html = self._tree(run_panel,
                          json.loads(json.dumps(self._TREE_DEFS)), rt)
        assert "mp-link-flowing" in html
        assert "调用中" in html


class TestPersistentCards:
    """大手术 T3：四组常驻配置卡 — 面板只有一种形态，配置界面不再消失。

    契约（用户 2026-10-25）：flash/max/lite/classifier 四卡永远在屏
    （池 v2 规范角色名，用户可见名 fabric-*）；
    未配置卡同形态 + 「未配置」徽标 + 预填下拉（cardDefault 启发式）+
    data-mp-config-pool（首次 apply 建池，Task 5 接线）；已配置卡保留
    poolCard 全部动作；额外池追加四角色后。
    """

    _CARDS_DEFS = {"revision": 1, "pools": {
        "lite": {"enabled": True, "issues": [],
                 "candidates": [{"id": "m1", "priority": 1, "kind": "local",
                                 "target": "Qwen38-27B-TXT",
                                 "features": ["tools"],
                                 "evidence": {"openai": "declared"}}]},
        "custom-x": {"enabled": True, "issues": [],
                     "candidates": [{"id": "cx", "priority": 1, "kind": "cloud",
                                     "target": "prov/x-m"}]},
    }}

    _CARDS_ST = {"revision": 1, "pools": {
        "lite": {"enabled": True, "issues": [], "protocols": {
            "openai": {"chosen": "m1", "error": None,
                       "decisions": [{"id": "m1", "included": True,
                                      "reason": "ok"}]},
            "anthropic": {"chosen": None, "error": "no_evidence",
                          "decisions": []},
        }},
    }}

    @staticmethod
    def _catalog():
        # fetchCatalog 完整形态（含 active/context_window — cardDefault
        # 启发式消费；fetchCandidateCatalog 的裁剪形态不够，builder 裁定）
        return {
            "local": [
                {"name": "qwen-turbo", "active": True,
                 "context_window": 32000, "protocols": ["openai"],
                 "vision": False},
                # 活跃大模型：premium（最大活跃）应选它而非下方不活跃的 VL
                {"name": "qwen-max", "active": True,
                 "context_window": 128000, "protocols": ["openai"],
                 "vision": False},
                # 独占 VL：平时不激活、需 iff switch；上下文最大。
                # premium 若仍按全量上下文选会落到它 — L2a 后回归的根因。
                # 目录里可见（可选），但非文本池默认建议
                {"name": "qwen-vl", "active": False,
                 "context_window": 204800, "protocols": ["openai"],
                 "vision": True},
            ],
            "cloud": [{"provider": "prov", "model_id": "cloud-m",
                       "protocols": ["openai"], "vision": False}],
            "localValues": ["local:qwen-turbo", "local:qwen-max",
                            "local:qwen-vl"],
            "cloudValues": ["cloud:prov/cloud-m"],
            "index": {},
        }

    def _cards(self, run_panel, defs, st=None, rt=None, catalog=None):
        out = run_panel(_routes(), actions=[
            {"fn": "mpCardsHtml",
             "args": [defs, st or {"pools": {}}, rt or {"pools": {}},
                      catalog]},
        ])
        return out["results"][0]

    def test_cards_fixed_four_plus_extras(self, run_panel):
        html = self._cards(run_panel,
                           json.loads(json.dumps(self._CARDS_DEFS)),
                           json.loads(json.dumps(self._CARDS_ST)),
                           catalog=self._catalog())
        pos = {n: html.find('data-mp-card="%s"' % n)
               for n in ("flash", "max", "lite", "classifier", "custom-x")}
        assert all(p >= 0 for p in pos.values()), "四角色 + 额外池卡俱在"
        assert (pos["flash"] < pos["max"] < pos["lite"]
                < pos["classifier"] < pos["custom-x"]), \
            "固定序四角色在前，额外池追加其后（R3 不隐藏）"

    def test_unconfigured_card_badge_and_prefill(self, run_panel):
        html = self._cards(run_panel, {"revision": 0, "pools": {}},
                           catalog=self._catalog())
        assert "mp-unconfigured" in html, "未配置卡有徽标类"
        assert html.count("未配置") >= 4, "四卡各带「未配置」徽标"
        assert 'data-mp-config-pool="flash"' in html
        # 未配置卡无『高级』入口（Task 5 ruling：池参数属已配置池）
        assert 'data-mp-params-toggle' not in html
        # 预填 = cardDefault 启发式（active 优先）：flash→活跃最小
        # local:qwen-turbo
        i = html.find('data-mp-config-pool="flash"')
        seg = html[i:html.find("</select>", i)]
        assert 'value="local:qwen-turbo" selected' in seg, \
            "flash 卡下拉预填活跃最小模型"
        # max→最大「活跃」上下文 qwen-max（128k），非不活跃的 VL
        # qwen-vl（204k，独占需 switch）— active 优先让文本池默认不落到
        # 需切 GPU 的 VL 模型；按角色分异（max≠flash），非同一默认
        j = html.find('data-mp-config-pool="max"')
        segp = html[j:html.find("</select>", j)]
        assert 'value="local:qwen-max" selected' in segp
        assert 'local:qwen-vl' not in segp or \
            'value="local:qwen-vl" selected' not in segp, \
            "max 不得默认选中不活跃的 VL 模型"
        # 未配置卡无『高级』直通（Task 5 ruling：先建池，池参数后置）
        assert 'data-mp-params-toggle="flash"' not in html

    def test_configured_card_keeps_actions(self, run_panel):
        html = self._cards(run_panel,
                           json.loads(json.dumps(self._CARDS_DEFS)),
                           json.loads(json.dumps(self._CARDS_ST)),
                           catalog=self._catalog())
        assert 'data-mp-params-toggle="lite"' in html, "高级入口保留"
        assert 'data-mp-snippet="lite"' in html, "接入片段入口保留"
        assert 'data-mp-pool="lite"' in html, "启用开关保留"
        assert 'data-mp-inline-replace="lite|m1"' in html, "替换为…保留"
        assert "轻量任务 — 分类/抽取/批量任务" in html, "角色描述进卡头"

    def test_unconfigured_config_select_present(self, run_panel):
        html = self._cards(run_panel, {"revision": 0, "pools": {}},
                           catalog=self._catalog())
        for role in ("flash", "max", "lite", "classifier"):
            assert 'data-mp-config-pool="%s"' % role in html
        assert "本地 · qwen-turbo" in html, "选项来自目录本地条目"
        assert "云 · prov/cloud-m" in html, "选项来自目录云条目"

    def test_unconfigured_card_catalog_states(self, run_panel):
        # Review Focus #1 + 终审 I4：目录四态 — False=拉取失败（禁用+明示
        # 去编辑器）；None=未预热（可选占位，box 手势即拉取，轮询重建补
        # 选项）；空目录=拉取成功但零条目（禁用+「目录为空」，不得渲染
        # 只剩占位的沉默死下拉）
        html = self._cards(run_panel, {"revision": 0, "pools": {}},
                           catalog=False)
        assert html.count("mp-unconfigured") >= 4, "目录失败四卡仍渲染"
        assert "目录不可用 — 稍后重试" in html
        assert 'disabled' in html
        html2 = self._cards(run_panel, {"revision": 0, "pools": {}},
                            catalog=None)
        assert "选择模型…（加载中）" in html2
        assert 'disabled' not in html2
        empty = {"local": [], "cloud": [], "localValues": [],
                 "cloudValues": [], "index": {}}
        html3 = self._cards(run_panel, {"revision": 0, "pools": {}},
                            catalog=empty)
        assert "目录为空 — 无可建池模型" in html3, \
            "空目录必须是明示禁用态，不是沉默死下拉"
        assert 'disabled' in html3

    # ── Task 5：未配置卡交互（选模型即建池 / 高级直通）──

    def _create_routes(self, pools_body=None, pools_bodies=None):
        """未配置建池路由：验证/预演/更新 + 目录（TestPersistentCards 目录）。"""
        routes = _editor_routes(pools_body=pools_body,
                                pools_bodies=pools_bodies)
        routes["/admin/model-pools/catalog"] = {"status": 200,
                                                "body": self._catalog()}
        return routes

    def test_unconfigured_select_starts_create_session(self, run_panel):
        # 选模型 → 骨架+首候选会话（id=<pool>-1、priority=1、协议来自
        # 目录；7.9.0 候选不再携带 features — 能力归模型），走同一 A2
        # 预览→应用链：diff 条「（未配置）→ 新目标」+ 验证 POST + 预演×2
        zero = {"revision": 0, "pools": {}, "configured": False,
                "load_error": None, "raw": None}
        routes = self._create_routes(pools_body=zero)
        out = run_panel(routes, actions=[{"fn": "doMpConfigSelect",
                                          "args": ["flash",
                                                   "local:qwen-turbo"]}])
        h = out["htmlFinal"]
        assert 'data-mp-inline-bar="flash|flash-1"' in h
        assert "（未配置）" in h and "qwen-turbo" in h
        assert 'data-mp-inline-apply="flash|flash-1"' in h
        assert 'disabled title="需先通过预览"' not in h, "预演通过 → 应用可用"
        val = next(c for c in out["calls"]
                   if c["url"] == "/admin/model-pools/validate")
        sk = val["body"]["pools"]["flash"]
        assert sk["strategy"] == "priority_failover" and sk["max_attempts"] == 2
        assert sk["candidates"][0] == {"id": "flash-1", "kind": "local",
                                       "model_name": "qwen-turbo",
                                       "declared_protocols": ["openai"],
                                       "priority": 1}
        drys = [c for c in out["calls"]
                if c["url"] == "/admin/model-pools/dry-run"]
        assert len(drys) == 2
        assert all(c["body"]["config"]["pools"]["flash"]["candidates"][0]
                   ["model_name"] == "qwen-turbo" for c in drys)

    def test_unconfigured_apply_creates_pool_with_cas_base(self, run_panel):
        # 用户实况：lite 已配置（revision 3）、flash 缺失 → 未配置卡建 flash。
        # POST = raw 基底 + 新池（lite 防丢）；CAS 基点 = 当前 revision
        # （同编辑器语义 — 非旧向导整体替换的硬编码 expected_revision=0）
        lite_view = {"enabled": True, "issues": [], "candidates": [
            {"id": "m1", "priority": 1, "kind": "local",
             "target": "Qwen38-27B-TXT", "features": [],
             "evidence": {"openai": "declared"}}]}
        lite_raw = {"enabled": True, "strategy": "priority_failover",
                    "allowed_locations": ["local", "cloud"],
                    "accept_declared": True, "allow_cross_location": False,
                    "max_attempts": 2, "deadline_ms": 60000,
                    "candidates": [{"id": "m1", "kind": "local",
                                    "model_name": "Qwen38-27B-TXT",
                                    "declared_protocols": ["openai"],
                                    "features": [], "priority": 1}]}
        flash_view = {"enabled": True, "issues": [], "candidates": [
            {"id": "flash-1", "priority": 1, "kind": "local",
             "target": "qwen-turbo", "features": [],
             "evidence": {"openai": "declared"}}]}
        flash_raw = {"enabled": True, "strategy": "priority_failover",
                     "allowed_locations": ["local", "cloud"],
                     "accept_declared": True, "allow_cross_location": False,
                     "max_attempts": 2, "deadline_ms": 60000,
                     "candidates": [{"id": "flash-1", "kind": "local",
                                     "model_name": "qwen-turbo",
                                     "declared_protocols": ["openai"],
                                     "features": [], "priority": 1}]}

        def base(rev):
            return {"revision": rev, "configured": True, "load_error": None,
                    "pools": {"lite": lite_view},
                    "raw": {"schema_version": 1,
                            "pools": {"lite": lite_raw}}}

        after = {"revision": 4, "configured": True, "load_error": None,
                 "pools": {"flash": flash_view, "lite": lite_view},
                 "raw": {"schema_version": 1,
                         "pools": {"flash": flash_raw, "lite": lite_raw}}}
        routes = self._create_routes(
            pools_bodies=[base(3), base(3), base(3), after])
        actions = [{"fn": "doMpConfigSelect",
                    "args": ["flash", "local:qwen-turbo"]},
                   {"fn": "doMpInlineApply"}]
        out = run_panel(routes, actions=actions)
        posts = [c for c in out["calls"]
                 if c["url"] == "/admin/model-pools" and c["method"] == "POST"]
        body = posts[-1]["body"]
        assert body["expected_revision"] == 3, "CAS 基点 = 当前 revision"
        assert body["pools"]["lite"] == lite_raw, "raw 基底防丢既有池"
        fc = body["pools"]["flash"]["candidates"][0]
        assert fc["id"] == "flash-1" and fc["model_name"] == "qwen-turbo"
        assert fc["priority"] == 1
        assert body["pools"]["flash"]["strategy"] == "priority_failover"
        h = out["htmlFinal"]
        assert 'data-mp-pool="flash"' in h, "卡转已配置"
        assert 'data-mp-config-pool="flash"' not in h
        assert h.count("mp-tree-state-unconfigured") == 2, \
            "树仅剩 max/classifier 未配置"
        assert any("已更新 fabric-flash" in t["message"]
                   for t in out["toasts"])

    def test_live_prime_prefills_unconfigured_by_role(self, run_panel):
        # 终审 I1：活路径（mpPrimeInline → ensureCatalog → _catalog → 渲染）
        # 的预填必须走角色启发式。fetchCandidateCatalog 曾只回
        # localValues/cloudValues/index（丢 local 完整条目）→ cardDefault
        # 的 cat.local 恒空 → 四卡预填全部塌到「首个云」而非角色本地模型。
        zero = {"revision": 0, "pools": {}, "configured": False,
                "load_error": None, "raw": None}
        routes = self._create_routes(pools_body=zero)
        out = run_panel(routes, actions=[{"fn": "mpPrimeInline",
                                          "args": []}])
        h = out["htmlFinal"]

        def sel_seg(role):
            i = h.find('data-mp-config-pool="%s"' % role)
            return h[i:h.find("</select>", i)]

        # active 优先启发式（目录：qwen-turbo 活跃 32k、qwen-max 活跃
        # 128k、qwen-vl 不活跃 204k 独占 VL）：
        # flash=活跃最小 / max=最大「活跃」上下文 / lite=活跃最小 /
        # classifier=首个活跃。max 不得默认选中不活跃的 VL（204k）
        assert 'value="local:qwen-turbo" selected' in sel_seg("flash"), \
            "flash 预填非活跃最小本地模型"
        assert 'value="local:qwen-max" selected' in sel_seg("max"), \
            "max 预填非最大活跃上下文本地模型"
        assert 'value="local:qwen-vl" selected' not in sel_seg("max"), \
            "max 不得默认选中不活跃的独占 VL 模型"
        assert 'value="local:qwen-turbo" selected' in sel_seg("lite")
        assert 'value="local:qwen-turbo" selected' in sel_seg("classifier")


class TestInlineSessionRace:
    """终审 C1：并发行内会话 — 迟到预演不得写入当前会话。

    doMpConfigSelect 曾在首个 await（renderModelPools）之后才捕获会话
    令牌：A 预演在途时用户再选一次（B 已同步接管 _inline），A 恢复时
    令牌成了 B → A 的迟到结果写进 B（validated/previewHtml 与 work 错
    位）→ 三段门禁被绕过（B 的 work 借 A 的验证状态上应用）。
    确定性交错：A 的 validate 路由让 60 拍（慢网络）；dry-run 时序路由
    前两拍给 B（有选择、通过）、后两拍给 A（无候选、已阻止）→ A 必然
    晚于 B 完成。修复（令牌同步捕获）后 A 在身份校验处丢弃，B 的通过
    态保持到终态。
    """

    def test_late_preview_of_first_select_discarded(self, run_panel):
        zero = {"revision": 0, "pools": {}, "configured": False,
                "load_error": None, "raw": None}
        routes = _editor_routes(pools_body=zero)
        routes["/admin/model-pools/catalog"] = {
            "status": 200, "body": TestPersistentCards._catalog()}
        routes["POST /admin/model-pools/validate"] = {
            "status": 200, "body": {"valid": True, "issues": []},
            # 实测交错：B（第二个 select）的 validate 先发（A 的首渲染
            # fetch 在途拖住了 A 的预演起点）→ 命 1=B、命 2=A；给 A 慢
            # 60 拍 → A 的结果必然晚于 B 写回
            "yieldTicksSeq": [0, 60]}
        routes["POST /admin/model-pools/dry-run"] = {
            "status": 200,
            "bodies": [
                {"chosen": "max-1", "error": None, "decisions": [],
                 "pool": "max", "protocol": "openai"},          # B（即时）
                {"chosen": "max-1", "error": None, "decisions": [],
                 "pool": "max", "protocol": "anthropic"},       # B（即时）
                {"chosen": None, "error": "no_ready_target", "decisions": [],
                 "pool": "max", "protocol": "openai"},          # A 迟到
                {"chosen": None, "error": "no_ready_target", "decisions": [],
                 "pool": "max", "protocol": "anthropic"},       # A 迟到
            ]}
        actions = [
            {"fn": "doMpConfigSelect", "args": ["max", "local:qwen-turbo"],
             "noAwait": True},   # A：在途（并发开第二个会话）
            {"fn": "doMpConfigSelect", "args": ["max", "local:qwen-max"]},
            {"fn": "_drain", "args": [300]},   # A 链确定性收尾后取终态
        ]
        out = run_panel(routes, actions=actions)
        # 交错自证：两会话都走完整三段；B 先发 validate（qwen-max）、A 后
        # 发（qwen-turbo）。若任一链没跑（如被守卫早退）这两个断言直接
        # 失败 — 测试不会假绿
        vals = [c for c in out["calls"]
                if c["url"] == "/admin/model-pools/validate"]
        drys = [c for c in out["calls"]
                if c["url"] == "/admin/model-pools/dry-run"]
        assert len(vals) == 2 and len(drys) == 4, (len(vals), len(drys))
        assert vals[0]["body"]["pools"]["max"]["candidates"][0] \
            ["model_name"] == "qwen-max"
        assert vals[1]["body"]["pools"]["max"]["candidates"][0] \
            ["model_name"] == "qwen-turbo"
        # 终态 = 后选会话 B：diff 条在、预演通过、应用可用
        h = out["htmlFinal"]
        assert 'data-mp-inline-bar="max|max-1"' in h
        assert 'data-mp-inline-apply="max|max-1"' in h
        assert "已阻止应用" not in h, "A 的迟到「已阻止」写进了 B 会话（C1）"
        assert 'disabled title="需先通过预览"' not in h, \
            "A 的迟到结果禁用了 B 的应用按钮（C1）"


class TestSingleFormRender:
    """大手术 T4：renderModelPools 单一形态 — 树 + 四组常驻卡，向导全删。

    面板只有一种形态：零池 = 四张未配置卡（不再有一次性向导/空态分支）；
    向导全套符号（函数/状态/DOM 属性/CSS）从源码清零；
    现有 YAML（lite/classifier）在新布局下无损渲染。
    """

    def test_fragment_contains_modal_container(self):
        frag = (ROOT / "inferfabric" / "dashboard" / "fragments"
                / "routing.html").read_text(encoding="utf-8")
        assert 'id="mpModal"' in frag   # 接入片段模态容器（doMpSnippet 复制钮）

    def test_render_unconfigured_four_cards_no_wizard(self, run_panel):
        # 从未配置（零池 defs）→ 树四行全未配置 + 四张未配置卡；
        # 一次性引导流已死 — 不出「创建这些池」
        out = run_panel(_zero_pool_routes())
        html = out["html"]
        assert html.count("data-mp-config-pool=") == 4
        assert html.count("data-mp-tree-pool=") == 4
        assert "创建这些池" not in html
        assert "mp-wizard" not in html
        assert "尚未配置" not in html

    def test_render_configured_tree_and_cards(self, run_panel):
        # lite/classifier 已配置 → 树两行配置（实线 idle）+ 两行未配置；
        # 卡区两配置卡 + 两未配置卡 — 树/卡对缺失组都不消失
        out = run_panel(self._sc_routes())
        html = out["html"]
        assert html.count("mp-link-idle") == 4, "两配置行 ×2 段链路"
        assert html.count("mp-link-unconfigured") == 4
        for role in ("flash", "max", "lite", "classifier"):
            assert 'data-mp-tree-pool="%s"' % role in html, role
        assert html.count("Qwen38-27B-TXT") >= 2, "树模型叶 ×2"
        assert 'data-mp-pool="lite"' in html, "配置卡带启用开关"
        assert 'data-mp-config-pool="flash"' in html
        assert 'data-mp-config-pool="max"' in html

    def test_existing_yaml_rendered_lossless(self, run_panel):
        # Review Focus #4：现有 lite/classifier YAML 在新布局下候选链/
        # 替换为…/编辑/接入片段/双协议视图无损
        out = run_panel(self._sc_routes())
        html = out["html"]
        for frag in ('data-mp-inline-replace="lite|m1"',
                     'data-mp-snippet="lite"',
                     'data-mp-params-toggle="lite"',
                     'data-mp-inuse="m1"', "轻量任务 — 分类/抽取/批量任务"):
            assert frag in html, frag
        # 2026-11-04：chosen=m1 → m1 卡高亮（在役标记取代文字行）
        m = re.search(r'<div class="mp-cand-card[^"]*"[^>]*'
                      r'data-mp-cand-card="m1"[^>]*>', html)
        assert m and "mp-cand-active" in m.group(0), m

    def test_tree_link_state_updates_by_id(self, run_panel):
        # 轮询中 last_attempt 变新鲜 → 树链路态 by-id 翻转（idle→flowing），
        # 零整写 — 与 C3 光带同哲学（类翻转非结构变化）
        routes = self._sc_routes()
        rt_fresh = {"revision": 5, "pools": {"lite": {"candidates": [
            {"id": "m1", "last_attempt": {"ok": True, "age_s": 5.0}}]}}}
        routes["/admin/model-pools/runtime"] = {"status": 200, "bodies": [
            {"revision": 5, "pools": {}}, rt_fresh]}
        out = run_panel(routes, poll_ticks=1,
                        store_state={"tab_active": "tab-model-pools"})
        assert out["writeCounts"].get("mpPools") == 1, "链路态翻转零重建"
        assert out["dyn"]["mp-tlink-a-lite"]["className"] \
            == "mp-link mp-link-flowing"
        assert out["dyn"]["mp-tstate-lite"]["textContent"] == "调用中"

    def test_source_has_no_wizard_symbols(self):
        # 向导全套符号清零（函数/状态/DOM 属性/CSS）— 含注释、大小写不敏感
        # （builder 裁定：防未列名站点复活）
        js = PANEL_JS.read_text(encoding="utf-8")
        css = (DASHBOARD_DIR / "fragments" / "style.css").read_text(
            encoding="utf-8")
        assert "wizard" not in js.lower()
        assert "wizard" not in css.lower()
        assert "_prefill" not in js

    @staticmethod
    def _sc_routes():
        defs = {"revision": 5, "pools": {
            "lite": {"enabled": True, "issues": [],
                     "candidates": [{"id": "m1", "priority": 1,
                                     "kind": "local",
                                     "target": "Qwen38-27B-TXT"}]},
            "classifier": {"enabled": True, "issues": [],
                           "candidates": [{"id": "c1", "priority": 1,
                                           "kind": "local",
                                           "target": "Qwen38-27B-TXT"}]},
        }}
        status = {"revision": 5, "pools": {
            "lite": {"protocols": {
                "openai": {"chosen": "m1", "error": None, "decisions": []},
                "anthropic": {"chosen": None, "error": "no_evidence",
                              "decisions": []}}},
            "classifier": {"protocols": {
                "openai": {"chosen": "c1", "error": None, "decisions": []},
                "anthropic": {"chosen": None, "error": "no_evidence",
                              "decisions": []}}},
        }}
        return {
            "/admin/model-pools": {"status": 200, "body": defs},
            "/admin/model-pools/status": {"status": 200, "body": status},
            "/admin/model-pools/runtime": {"status": 200,
                                           "body": {"revision": 5,
                                                    "pools": {}}},
        }


# ── 大手术 Task 5：树交互 — 点击行内诊断（C2 时间线下放树行）──────────

class TestTreeInteractions:
    """树行点击 → C2 时间线行内展开（复用 events 渲染，不跳转卡片区）。

    契约：有事件的行（fail/cooldown 必有事件；idle/flowing 有历史也可查）
    标记可点态（mp-tree-row-diag — CSS cursor 挂此类）；点击 = 同一
    _timelineOpen 状态键 → 树行下展开轴；再点收起；无事件行点击不动。
    """

    def _routes_with_events(self, pools_body=None):
        routes = _routes()
        routes["/admin/model-pools"] = {"status": 200,
                                        "body": pools_body or _POOLS_BODY}
        routes["/admin/model-pools/events"] = {"status": 200, "body": {
            "pools": {"fast": [{"type": "cooldown", "target": "loc",
                                "reason": "unhealthy", "age_s": 120}]}}}
        return routes

    def test_tree_fail_click_expands_timeline(self, run_panel):
        # fail 行（issues 非空 → 断链态）点击 → 树行下展开时间线轴
        pools = json.loads(json.dumps(_POOLS_BODY))
        pools["pools"]["fast"]["issues"] = ["候选 loc 不可达"]
        routes = self._routes_with_events(pools)
        out = run_panel(routes, actions=[{"fn": "doMpTreeDiag",
                                          "args": ["fast"]}])
        assert 'id="mp-tree-tl-fast"' in out["htmlFinal"], "树行下展开时间线"
        assert "mp-tl-dot" in out["htmlFinal"]
        assert "mp-tl-cooldown" in out["htmlFinal"]
        assert "mp-tree-row-diag" in out["htmlFinal"], "可点态标记在行上"

    def test_tree_click_without_events_noop(self, run_panel):
        # 无事件行 → 点击不展开（无可诊断），也不标可点态
        out = run_panel(_routes(), actions=[{"fn": "doMpTreeDiag",
                                             "args": ["fast"]}])
        assert "mp-tree-tl" not in out["htmlFinal"]
        assert "mp-tree-row-diag" not in out["htmlFinal"]

    def test_tree_timeline_click_again_collapses(self, run_panel):
        routes = self._routes_with_events()
        actions = [{"fn": "doMpTreeDiag", "args": ["fast"]}] * 2
        out = run_panel(routes, actions=actions)
        assert "mp-tree-tl-fast" not in out["htmlFinal"], "再点收起"


# ── 7.9.0 能力归模型：编辑器能力列删除；候选卡视觉小标（catalog）──

class TestCapabilityRetired:
    """7.8.0 池候选能力约束机制整体退役：池 = 纯路由表（模型引用 + 优先级），
    能力归模型（本地 models.d model_type=vl / 云 supports_vision=true）。
    声明入口在模型侧（云面板视觉 chip / models.d），不在池编辑器。"""

    def test_card_no_capability_chips_or_full_badge(self, run_panel):
        # features 字段退役：卡片不渲染约束 chips，也不渲染「全能力」徽章
        out = run_panel(_ops_routes())
        assert "全能力" not in out["html"]
        assert "mp-feat-all" not in out["html"]
        assert '<span class="mp-feat">tools</span>' not in out["html"]

    def test_tree_candidate_no_capability_title(self, run_panel):
        # 树叶节点不再携带能力约束 title
        out = run_panel(_ops_routes())
        assert "能力约束" not in out["html"]

    def test_inline_apply_preserves_legacy_features(self, run_panel):
        # 零手工迁移：遗留 features（raw 里 loc=["tools"]）读时容忍，
        # 行内会话（无变更 param 会话）应用时原样透传（清理由后端兜底）
        actions = [
            {"fn": "doMpParamsToggle", "args": ["fast"]},
            {"fn": "doMpInlineParams", "args": ["fast"]},   # 无变更
            {"fn": "doMpInlineApply"},
        ]
        out = run_panel(_editor_routes(), actions=actions)
        body = _last_update_post(out)[-1]["body"]
        loc = next(c for c in body["pools"]["fast"]["candidates"]
                   if c["id"] == "loc")
        assert loc["features"] == ["tools"]

class TestVisionBadge:
    """候选卡「视觉」小标 = 只读展示，数据源 runtime 端点每候选
    vision bool（本地 model_type=vl / 云 supports_vision=true —
    判定源同 selector，随轮询自动更新，不依赖目录预热）。"""

    @staticmethod
    def _runtime_routes(vision_local=False, vision_cloud=False):
        rt = json.loads(json.dumps(_RUNTIME_BODY))
        rt["pools"]["fast"]["candidates"][0]["vision"] = vision_local
        rt["pools"]["fast"]["candidates"][1]["vision"] = vision_cloud
        return _ops_routes(runtime_body=rt)

    def test_card_shows_vision_badge_for_declared_candidate(self, run_panel):
        # 云候选声明视觉 → 卡片出「视觉」小标（首渲染即有）
        out = run_panel(self._runtime_routes(vision_cloud=True))
        assert "mp-feat-vision" in out["html"]
        assert "视觉" in out["html"]
        # 未声明的本地候选（vision=False）不带小标
        assert 'data-mp-cand-card="loc"' in out["html"]

    def test_card_no_vision_badge_without_declaration(self, run_panel):
        # 双候选均未声明 → 无小标
        out = run_panel(self._runtime_routes())
        assert "mp-feat-vision" not in out["html"]

    def test_runtime_without_vision_field_renders_no_badge(self, run_panel):
        # 旧后端 runtime 无 vision 字段 → 无小标，面板照常（向后兼容）
        out = run_panel(_ops_routes())
        assert "mp-feat-vision" not in out["html"]
        assert 'data-mp-cand-card="loc"' in out["html"]

    def test_vision_change_rebuilds_cards(self, run_panel):
        # 结构签名含 vision：声明变更（轮询拉到新 runtime）必须重建
        # 卡片出新小标，不得停在 applyDynamic 定点更新路径
        routes = self._runtime_routes()
        routes["/admin/model-pools/runtime"] = {"status": 200, "bodies": [
            json.loads(json.dumps(_RUNTIME_BODY)),
            self._runtime_body_with(vision_cloud=True),
        ]}
        out = run_panel(routes, poll_ticks=1,
                        store_state={"tab_active": "tab-model-pools"})
        assert "mp-feat-vision" in out["htmlFinal"]

    @staticmethod
    def _runtime_body_with(vision_cloud=False):
        rt = json.loads(json.dumps(_RUNTIME_BODY))
        rt["pools"]["fast"]["candidates"][1]["vision"] = vision_cloud
        return rt


class TestViewToggle:
    """E1（design.md 路由节「视图切换」）：卡片视图 / 链路树两视图切换。
    默认卡片视图（树藏）；切换只翻可见性不改数据、不重建面板；
    轮询重建后保持所选视图（模块态进渲染装配）；aria-pressed 表达当前视图。"""

    def test_view_seg_default_cards_hides_tree(self, run_panel):
        out = run_panel(_routes())
        html = out["html"]
        assert 'id="mp-view-cards"' in html and 'id="mp-view-tree"' in html
        # 默认：卡片可见（无 hidden 类），树藏
        assert 'id="mpCardsView"' in html
        assert 'id="mpTreeView" class="mp-view-hidden"' in html
        assert 'id="mpCardsView" class' not in html
        # aria-pressed 表达默认视图
        cards_seg = html.split('id="mp-view-cards"')[1][:80]
        tree_seg = html.split('id="mp-view-tree"')[1][:80]
        assert 'aria-pressed="true"' in cards_seg
        assert 'aria-pressed="false"' in tree_seg

    def test_view_toggle_to_tree_persists_across_rebuild(self, run_panel):
        out = run_panel(_routes(), poll_ticks=1,
                        actions=[{"fn": "mpSetView", "args": ["tree"]}])
        # 切换后（含一次轮询重建）：树可见、卡藏、按钮态随动
        assert "mp-view-hidden" not in out["dyn"]["mpTreeView"]["className"]
        assert "mp-view-hidden" in out["dyn"]["mpCardsView"]["className"]
        assert "on" in out["dyn"]["mp-view-tree"]["className"].split()
        assert "on" not in out["dyn"]["mp-view-cards"]["className"].split()

    def test_view_toggle_back_to_cards(self, run_panel):
        out = run_panel(_routes(), actions=[
            {"fn": "mpSetView", "args": ["tree"]},
            {"fn": "mpSetView", "args": ["cards"]}])
        assert "mp-view-hidden" in out["dyn"]["mpTreeView"]["className"]
        assert "mp-view-hidden" not in out["dyn"]["mpCardsView"]["className"]

    def test_view_toggle_ignores_invalid_mode(self, run_panel):
        out = run_panel(_routes(), actions=[
            {"fn": "mpSetView", "args": ["bogus"]}])
        # 非法模式不翻视图：渲染产物仍是默认卡片可见（树带 hidden 类）
        assert 'id="mpTreeView" class="mp-view-hidden"' in out["htmlFinal"]
        assert 'id="mpCardsView" class' not in out["htmlFinal"]

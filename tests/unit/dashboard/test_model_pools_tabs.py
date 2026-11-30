"""路由页池名页内 Tab（P1a Task 3）。

需求：docs/superpowers/plans/2026-11-30-dashboard-p1a-tabs.md Task 3。
契约：
- 卡片视图 Tab 与池一一对应（tab id = 池名，label fabric-<名>；未配置池带
  「未配置」badge）；每池卡包 mppanel-<pool> role=tabpanel，选中池唯一可见；
- 持久化 iff_routing_pool；默认 = 首个启用且有候选的池，否则首个存在池；
  存储值消失（池删除）回退默认；
- 池增删后 Tab 重建不崩，选中态按解析规则落位；
- _inline 会话锚点卡在未选中池时自动切到该池（恢复操作上下文）；
- 切 Tab 零 fetch（签名不含 Tab 态 — 点击不重建）；链路树视图维持全量列表
  （卡片视图整体隐藏，Tab 栏随之隐藏）。
"""

import json
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[3]
UI_JS = ROOT / "inferfabric" / "dashboard" / "js" / "ui.js"
POOLS_JS = ROOT / "inferfabric" / "dashboard" / "js" / "model-pools.js"

_HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));

const els = {};
const fetchCalls = [];
const hits = {};
function el(id) {
  if (!els[id]) {
    els[id] = {
      id, textContent: '', className: '', style: {}, _lis: {}, _attrs: {},
      addEventListener(t, f) { (this._lis[t] = this._lis[t] || []).push(f); },
      removeEventListener() {},
      setAttribute(k, v) { this._attrs[k] = String(v); },
      getAttribute(k) { return (k in this._attrs) ? this._attrs[k] : null; },
      contains() { return false; },
      closest() { return null; },
      querySelector() { return null; }, querySelectorAll() { return []; },
      classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
      focus() {},
    };
  }
  return els[id];
}
const storage = Object.assign({}, input.storageData || {});
const window = {
  tabRenderers: {},
  UI: { toast: () => {}, adminHeaders: () => ({'Content-Type': 'application/json'}) },
  store: { on: () => {}, get: () => null, isGroupActive: () => true, forceRefresh() {} },
};
const documentMock = {
  getElementById: el,
  addEventListener() {}, removeEventListener() {},
  activeElement: null,
  createElement: () => el('_ce'),
  body: { appendChild() {} },
};
const timers = [];
const fetchMock = async (url, options) => {
  fetchCalls.push(url);
  const method = (options && options.method) || 'GET';
  const key = method + ' ' + url;
  hits[key] = (hits[key] || 0) + 1;
  const r = (input.routes && (input.routes[key] || input.routes[url]))
    || {status: 404, body: null};
  const body = Array.isArray(r.bodies)
    ? r.bodies[Math.min(hits[key] - 1, r.bodies.length - 1)]
    : r.body;
  return { ok: (r.status || 200) >= 200 && (r.status || 200) < 300,
           status: r.status || 200, json: async () => body };
};
const ctx = {
  window, document: documentMock, fetch: fetchMock,
  localStorage: { getItem: (k) => (k in storage ? storage[k] : null),
                  setItem(k, v) { storage[k] = String(v); } },
  location: {protocol: 'http:', hostname: '127.0.0.1'},
  setInterval: (fn) => { timers.push(fn); return timers.length; },
  setTimeout: () => 0, clearTimeout() {},
  Date: {now: () => 0},
  navigator: {clipboard: {writeText: async () => {}}},
  console,
};
vm.runInNewContext(fs.readFileSync(process.argv[3], 'utf8'), ctx);   // ui.js
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);   // model-pools.js
(async () => {
  await window.renderModelPools();
  let clickOut = null;
  if (input.clickTab) {
    const box = els['mpPools'];
    assert.ok(box && box._lis && box._lis.click, 'mpPools must delegate clicks');
    const tab = { getAttribute: (k) => (k === 'data-tab-id' ? input.clickTab : null),
                  closest: () => null };
    const before = fetchCalls.length;
    for (const f of box._lis.click) f({ target: tab });
    clickOut = { fetchesDelta: fetchCalls.length - before };
  }
  for (const act of (input.actions || [])) {
    const fn = window[act.fn];
    if (typeof fn !== 'function') throw new Error('unknown action: ' + act.fn);
    await fn.apply(window, act.args || []);
  }
  let postClickOut = null;
  if (input.postClick) {
    const box = els['mpPools'];
    const tab = { getAttribute: (k) => (k === 'data-tab-id' ? input.postClick : null),
                  closest: () => null };
    const before = fetchCalls.length;
    for (const f of box._lis.click) f({ target: tab });
    postClickOut = { fetchesDelta: fetchCalls.length - before };
  }
  for (const act of (input.postActions || [])) {
    const fn = window[act.fn];
    if (typeof fn !== 'function') throw new Error('unknown action: ' + act.fn);
    await fn.apply(window, act.args || []);
  }
  let focusProbeOut = null;
  if (input.focusProbe) {
    // 终审 I3：tab 手势（点按/键盘 roving 的 focusin）不得触发目录预热
    const box = els['mpPools'];
    assert.ok(box && box._lis && box._lis.focusin && box._lis.focusin.length,
              'mpPools must delegate focusin');
    const tabTarget = { closest: (s) => (s === '[role="tab"]'
                          ? { getAttribute: (k) => (k === 'data-tab-id' ? 'fast' : null) }
                          : null),
                        getAttribute: () => null };
    const before = fetchCalls.length;
    for (const f of box._lis.focusin) f({ target: tabTarget });
    for (let i = 0; i < 200; i++) await Promise.resolve();
    const afterTab = fetchCalls.length;
    // 对照：面板内非 tab 目标的 focusin 仍预热目录（不得一刀切禁掉）
    for (const f of box._lis.focusin) f({ target: { closest: () => null, getAttribute: () => null } });
    for (let i = 0; i < 200; i++) await Promise.resolve();
    focusProbeOut = { tabDelta: afterTab - before,
                      panelDelta: fetchCalls.length - afterTab };
  }
  if (input.rerender) await window.renderModelPools();
  console.log(JSON.stringify({
    html: els['mpPools'] ? els['mpPools'].innerHTML : '',
    cardsViewClass: els['mpCardsView'] ? els['mpCardsView'].className : '',
    treeViewClass: els['mpTreeView'] ? els['mpTreeView'].className : '',
    clickOut, postClickOut, focusProbeOut, storage,
  }));
})().catch(e => { console.error(e); process.exitCode = 1; });
"""


def _pool(name, enabled=True, cands=(("l1", "qwen-small"),)):
    return {
        "enabled": enabled,
        "strategy": "priority_failover",
        "candidates": [
            {"id": cid, "priority": i + 1, "kind": "local", "target": t,
             "features": [], "evidence": {"openai": "declared"}}
            for i, (cid, t) in enumerate(cands)
        ],
    }


_DEFS_FAST = {"revision": 3, "pools": {"fast": _pool("fast")}}
_DEFS_FAST_ALPHA = {"revision": 4, "pools": {
    "fast": _pool("fast", enabled=False),
    "alpha": _pool("alpha"),
}}
_DEFS_FAST_DISABLED = {"revision": 5, "pools": {"fast": _pool("fast", enabled=False)}}

_ROUTES = {
    "/admin/model-pools": {"status": 200, "body": _DEFS_FAST},
    "/admin/model-pools/status": {"status": 200, "body": {"revision": 3, "pools": {}}},
    "/admin/model-pools/runtime": {"status": 200, "body": {"revision": 3, "pools": {}}},
}

_CATALOG = {
    "local": [{"name": "qwen3-4b", "active": True, "engine": "vllm",
               "modality": "text", "context_window": 32768,
               "protocols": ["openai", "anthropic"], "vision": False}],
    "cloud": [],
}


@pytest.fixture
def run_tabs(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    harness = tmp_path / "model_pools_tabs_harness.js"
    harness.write_text(_HARNESS, encoding="utf-8")

    def run(routes=None, storage_data=None, click_tab=None, actions=None,
            rerender=False, post_click=None, focus_probe=False,
            post_actions=None):
        proc = subprocess.run(
            [node, str(harness), str(POOLS_JS), str(UI_JS)],
            input=json.dumps({"routes": routes or _ROUTES,
                              "storageData": storage_data or {},
                              "clickTab": click_tab,
                              "actions": actions or [],
                              "postClick": post_click,
                              "postActions": post_actions or [],
                              "focusProbe": focus_probe,
                              "rerender": rerender}),
            capture_output=True, text=True, timeout=30,
        )
        assert proc.returncode == 0, (
            f"node harness failed:\nstdout:{proc.stdout}\nstderr:{proc.stderr}"
        )
        return json.loads(proc.stdout)

    return run


def _panel_open(html, name):
    """取 mppanel-<name> 的开标签（div 起始到 '>'）。"""
    marker = 'id="mppanel-%s"' % name
    start = html.find(marker)
    assert start >= 0, f"panel missing: {name}"
    open_start = html.rfind("<div", 0, start)
    return html[open_start:html.find(">", start) + 1]


# 额外池（ROLE_ORDER 之外）与四个常驻未配置角色位
_EXPECTED_TABS = ["flash", "max", "lite", "classifier", "fast"]


class TestRoutingTabsStructure:
    def test_tabs_match_pools_with_unconfigured_badge(self, run_tabs):
        out = run_tabs()
        html = out["html"]
        assert 'id="routingTabs"' in html
        pos = [html.find('data-tab-id="%s"' % n) for n in _EXPECTED_TABS]
        assert all(p >= 0 for p in pos), pos
        assert pos == sorted(pos), "Tab 序 = ROLE_ORDER + 追加池"
        # 未配置位带「未配置」badge；已配置池无（badge 在按钮内 label 之后 —
        # 窗口 = 自身 id 起至 </button>，不回看避免卷入邻 Tab 的 badge）
        for n in ("flash", "max", "lite", "classifier"):
            p0 = html.find('id="rpool-tab-%s"' % n)
            tab_open = html[p0:html.find("</button>", p0)]
            assert "未配置" in tab_open, n
        p0 = html.find('id="rpool-tab-fast"')
        fast_open = html[p0:html.find("</button>", p0)]
        assert "未配置" not in fast_open
        # Tab label = fabric-<池名>（按钮内文本；树视图也有 fabric-<名> 行 —
        # 用「label 紧跟按钮闭合」限定在 Tab 按钮内）
        assert ">fabric-fast</button>" in html

    def test_each_pool_has_tabpanel_selected_unique(self, run_tabs):
        out = run_tabs()
        html = out["html"]
        for n in _EXPECTED_TABS:
            tag = _panel_open(html, n)
            assert 'role="tabpanel"' in tag, n
            assert 'data-tab-id="%s"' % n in tag, n
        assert " hidden" not in _panel_open(html, "fast"), "选中池可见"
        for n in ("flash", "max", "lite", "classifier"):
            assert " hidden" in _panel_open(html, n), n


class TestSelectionRules:
    def test_default_first_enabled_with_candidates(self, run_tabs):
        routes = dict(_ROUTES)
        routes["/admin/model-pools"] = {"status": 200, "body": _DEFS_FAST_ALPHA}
        out = run_tabs(routes)
        # fast 停用 → 首个启用且有候选 = alpha
        assert " hidden" not in _panel_open(out["html"], "alpha")
        assert " hidden" in _panel_open(out["html"], "fast")

    def test_default_falls_back_to_first_existing(self, run_tabs):
        routes = dict(_ROUTES)
        routes["/admin/model-pools"] = {"status": 200, "body": _DEFS_FAST_DISABLED}
        out = run_tabs(routes)
        # 无启用且有候选的池 → 首个存在池 fast（停用也出卡）
        assert " hidden" not in _panel_open(out["html"], "fast")

    def test_stored_respected(self, run_tabs):
        out = run_tabs(storage_data={"iff_routing_pool": "max"})
        assert " hidden" not in _panel_open(out["html"], "max")
        assert " hidden" in _panel_open(out["html"], "fast")

    def test_stored_missing_falls_back_to_default(self, run_tabs):
        out = run_tabs(storage_data={"iff_routing_pool": "ghost"})
        assert " hidden" not in _panel_open(out["html"], "fast")


class TestTabSwitch:
    def test_click_persists_zero_fetch_and_survives_rebuild(self, run_tabs):
        # 二次渲染必须真重建（bodies 给出签名变化）才能证「重建后选中保持」；
        # 同数据二次渲染走 applyDynamic 定点路径（innerHTML 不重写，属既有序）
        routes = dict(_ROUTES)
        routes["/admin/model-pools"] = {"status": 200, "bodies": [
            _DEFS_FAST,
            {"revision": 4, "pools": {"fast": _pool("fast", cands=(
                ("l1", "qwen-small"), ("l2", "qwen3-4b")))}}]}
        out = run_tabs(routes=routes, click_tab="max", rerender=True)
        assert out["storage"].get("iff_routing_pool") == "max"
        assert out["clickOut"]["fetchesDelta"] == 0, "切 Tab 不得触发任何取数"
        assert " hidden" not in _panel_open(out["html"], "max")
        assert " hidden" in _panel_open(out["html"], "fast")


class TestPoolAddRemove:
    def test_pool_added_tab_rebuild_keeps_selection(self, run_tabs):
        routes = dict(_ROUTES)
        routes["/admin/model-pools"] = {
            "status": 200,
            "bodies": [_DEFS_FAST, {"revision": 4, "pools": {
                "fast": _pool("fast"), "alpha": _pool("alpha")}}],
        }
        out = run_tabs(routes=routes, rerender=True)
        html = out["html"]
        assert 'data-tab-id="alpha"' in html
        assert 'id="mppanel-alpha"' in html
        # 快照内选中态保持 fast（追加池不夺选）
        assert " hidden" not in _panel_open(html, "fast")
        assert " hidden" in _panel_open(html, "alpha")

    def test_pool_removed_selection_falls_back(self, run_tabs):
        routes = dict(_ROUTES)
        routes["/admin/model-pools"] = {
            "status": 200,
            "bodies": [
                {"revision": 4, "pools": {"fast": _pool("fast"),
                                          "alpha": _pool("alpha")}},
                {"revision": 5, "pools": {"alpha": _pool("alpha")}},
            ],
        }
        out = run_tabs(routes=routes, storage_data={"iff_routing_pool": "fast"},
                       rerender=True)
        html = out["html"]
        assert 'data-tab-id="fast"' not in html, "删除池的 Tab 不残留"
        # 存储值消失 → 回退默认（首个启用且有候选 = alpha）
        assert " hidden" not in _panel_open(html, "alpha")


class TestInlineAnchorSwitch:
    def test_inline_session_switches_to_its_pool(self, run_tabs):
        defs = dict(_DEFS_FAST_ALPHA, raw=json.loads(json.dumps(_DEFS_FAST_ALPHA)))
        routes = dict(_ROUTES)
        routes["/admin/model-pools"] = {"status": 200, "body": defs}
        routes["/admin/model-pools/catalog"] = {"status": 200, "body": _CATALOG}
        routes["/admin/model-pools/validate"] = {"status": 200,
                                                 "body": {"valid": True,
                                                          "issues": []}}
        routes["/admin/model-pools/dry-run"] = {"status": 200,
                                                "body": {"ok": True}}
        # 默认选中 fast；行内会话开在 alpha → 重建后锚点池获得可见性
        out = run_tabs(routes, actions=[
            {"fn": "doMpInlineSelect", "args": ["alpha", "l1", "local:qwen3-4b"]}])
        html = out["html"]
        assert "mp-inline-diff" in html, "行内会话已建立"
        assert " hidden" not in _panel_open(html, "alpha"), "锚点池自动切中"
        assert " hidden" in _panel_open(html, "fast")


class TestAnchorThenSwitchBack:
    def test_click_back_to_pre_anchor_pool_after_inline_rebuild(self, run_tabs):
        """终审 I2：行内锚点重建后 bind 内部态必须 sync —— 否则点回原池首击失效。"""
        defs = dict(_DEFS_FAST_ALPHA, raw=json.loads(json.dumps(_DEFS_FAST_ALPHA)))
        routes = dict(_ROUTES)
        # bodies 计时：初始 rev4 → 行内动作后拉到 rev5（真重建）→ 尾部 rerender
        # 再拉 rev6（再重建，html 才反映 postClick 后的选中）
        routes["/admin/model-pools"] = {"status": 200, "bodies": [
            defs,
            dict(_DEFS_FAST_ALPHA, revision=5, raw=json.loads(json.dumps(_DEFS_FAST_ALPHA))),
            dict(_DEFS_FAST_ALPHA, revision=6, raw=json.loads(json.dumps(_DEFS_FAST_ALPHA))),
        ]}
        routes["/admin/model-pools/catalog"] = {"status": 200, "body": _CATALOG}
        routes["/admin/model-pools/validate"] = {"status": 200,
                                                 "body": {"valid": True, "issues": []}}
        routes["/admin/model-pools/dry-run"] = {"status": 200, "body": {"ok": True}}
        out = run_tabs(routes, click_tab="fast", rerender=True, post_click="fast",
                       actions=[{"fn": "doMpInlineSelect",
                                 "args": ["alpha", "l1", "local:qwen3-4b"]}],
                       post_actions=[{"fn": "doMpInlineCancel", "args": []}])
        html = out["html"]
        assert out["storage"].get("iff_routing_pool") == "fast"
        # 锚点重建把视图带到 alpha；用户点回 fast 必须立即生效
        assert " hidden" not in _panel_open(html, "fast"), \
            "锚点重建后点回原池首次点击必须生效（bind 态与 DOM 脱钩 = 首击丢弃）"
        assert " hidden" in _panel_open(html, "alpha")


class TestTabGestureNoFetch:
    def test_focusin_on_tab_does_not_prime_catalog(self, run_tabs):
        """终审 I3：切 Tab 手势零网络请求（读也不发）—— focusin 落在 tab 上
        不得触发目录预热；面板内非 tab 目标仍预热（对照）。"""
        out = run_tabs(focus_probe=True)
        probe = out["focusProbeOut"]
        assert probe["tabDelta"] == 0, "tab 上的 focusin 不得发目录 GET"
        assert probe["panelDelta"] >= 1, "非 tab 目标仍预热（目录惰性预览契约不变）"


class TestTreeView:
    def test_tree_view_hides_cards_view_with_tabs(self, run_tabs):
        out = run_tabs(actions=[{"fn": "mpSetView", "args": ["tree"]}])
        assert "mp-view-hidden" in out["cardsViewClass"]
        assert "mp-view-hidden" not in out["treeViewClass"]
        # 树视图全量列表不受 Tab 选择影响（树容器在卡片视图外）
        assert 'id="mpTreeView"' in out["html"] or out["treeViewClass"] == ""

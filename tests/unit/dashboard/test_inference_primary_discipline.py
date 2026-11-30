"""推理页主色纪律 + 停止卡塌缩（2026-11-20 impeccable 评审 P2 修复）。

运行真实 inference.js（node vm，无网络/GPU）：
  - GPU=idle 时整页至多一张「建议启动」卡（独占组首个停止模型，btn-pri）；
    GPU 非 idle 时零推荐。
  - 停止卡卡体 = 2 槽摘要（模式/精度），无 端口/uptime 死列；
    运行卡保留 4 槽（端口/uptime/精度/场景）。
  - 侧栏 nav 4 组标题 + 9 项 + aria-current（IA v3.1，2026-11-24；base.html / store.js）。
"""

import json
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[3]
INFERENCE_JS = ROOT / "inferfabric" / "dashboard" / "js" / "inference.js"
UI_JS = ROOT / "inferfabric" / "dashboard" / "js" / "ui.js"
BASE_HTML = ROOT / "inferfabric" / "dashboard" / "base.html"
STORE_JS = ROOT / "inferfabric" / "dashboard" / "js" / "store.js"

_HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));

function el() {
  return {
    textContent: '',
    innerHTML: '',
    style: {},
    disabled: false,
    className: '',
    attrs: {},
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return (k in this.attrs) ? this.attrs[k] : null; },
    addEventListener(t, f) { (this._lis = this._lis || {})[t] = f; },
    removeEventListener: () => {},
    querySelector: () => null,
    querySelectorAll: () => [],
    contains() { return true; },
    scrollIntoView: () => {},
    classList: { toggle: () => {}, add: () => {}, remove: () => {} },
  };
}
const els = {};
const cpmCalls = [];
const window = {
  tabRenderers: {},
  doCpmToggle: (p, m, c) => { cpmCalls.push({ provider: p, model: m, checked: c }); },
  UI: {
    toast: () => {},
    adminHeaders: () => ({}),
    confirm: () => {},
    icon: (name) => '[icon:' + name + ']',
    fmtDur: (s) => s + 's',
    fmtNum: (n) => String(n),
  },
  store: {
    on: () => {},
    forceRefresh: () => {},
    get: (key) => input.snapshot[key],
    set: () => {},
  },
};
const document = {
  getElementById: (id) => (els[id] = els[id] || el()),
  querySelectorAll: () => [],
  querySelector: () => null,
  addEventListener: () => {},
  removeEventListener: () => {},
  createElement: () => el(),
  body: { appendChild: () => {} },
};
const ctx = {
  window, document,
  localStorage: { getItem: () => (input.storageData || {})['iff_models_tab'] ?? null,
                  setItem(k, v) { (input.storageData = input.storageData || {})[k] = String(v); } },
  fetch: async (url) => ({ ok: true, status: 200,
                           json: async () => (input.routes && input.routes[url]) || {} }),
  console,
};
vm.runInNewContext(fs.readFileSync(process.argv[3], 'utf8'), ctx);   // ui.js（UITabs）
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);   // inference.js
(async () => {
  window.tabRenderers['tab-inference']();
  // 在池索引等异步取数落地后再读终态（微任务排空，同 settings harness 语义）
  for (let i = 0; i < 500; i++) await Promise.resolve();
  // cpm-toggle 委托守卫场景（E 终审 Important）：只认 checkbox 自身 click
  let clickOut = null;
  if (input.click) {
    const rootEl = els['tab-inference'];
    const lst = rootEl && rootEl._lis && rootEl._lis.click;
    assert.ok(lst, 'root click listener must be registered');
    const ckc = el(); ckc.checked = true;
    const labelEl = el();
    labelEl.attrs = { 'data-action': 'cpm-toggle', 'data-provider': 'deepseek',
                      'data-model': 'deepseek-chat' };
    labelEl.querySelector = (s) => (s === 'input' ? ckc : null);
    ckc.closest = () => labelEl;
    // 行文本点击（target=span，closest 命中 label）：读旧值，守卫必须忽略
    lst({ target: { closest: () => labelEl } });
    for (let i = 0; i < 50; i++) await Promise.resolve();
    const spanCalls = cpmCalls.length;
    cpmCalls.length = 0;
    // checkbox 自身 click（浏览器合成/直点同型）：恰一次
    lst({ target: ckc });
    for (let i = 0; i < 50; i++) await Promise.resolve();
    clickOut = { spanCalls, inputCalls: cpmCalls.length, lastCall: cpmCalls[0] || null };
  }
  console.log(JSON.stringify({
    panels: els['modelsEngPanels'] ? els['modelsEngPanels'].innerHTML : '',
    tabs: els['modelsTabsWrap'] ? els['modelsTabsWrap'].innerHTML : '',
    cpmSpanCalls: clickOut ? clickOut.spanCalls : null,
    cpmInputCalls: clickOut ? clickOut.inputCalls : null,
    cpmCall: clickOut ? clickOut.lastCall : null,
  }));
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
"""


@pytest.fixture
def render_inference(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    harness = tmp_path / "inference_discipline_harness.js"
    harness.write_text(_HARNESS, encoding="utf-8")

    def run(snapshot, routes=None, click=False):
        proc = subprocess.run(
            [node, str(harness), str(INFERENCE_JS), str(UI_JS)],
            input=json.dumps({"snapshot": snapshot, "routes": routes or {},
                              "click": click}),
            capture_output=True, text=True, timeout=15,
        )
        assert proc.returncode == 0, (
            f"node harness failed:\nstdout:{proc.stdout}\nstderr:{proc.stderr}"
        )
        return json.loads(proc.stdout)

    return run


def _snapshot(gpu_mode):
    return {
        "models": [
            {"name": "model-a", "mode": "exclusive", "active": True,
             "type": "vllm", "quantization": "NVFP4"},
            {"name": "model-b", "mode": "exclusive", "active": False,
             "type": "vllm", "quantization": "NVFP4"},
            {"name": "model-c", "mode": "exclusive", "active": False,
             "quantization": None},
            {"name": "shared-1", "mode": "shared", "active": False, "type": "ollama"},
        ],
        "sleep_states": {},
        "services_info": {"model-a": {"mode": "exclusive", "type": "vllm", "port": 8001}},
        "status": {"gpu_mode": gpu_mode, "scenario_active": {}},
        "local_models": {},
    }


def test_gpu_idle_recommends_exactly_one_start(render_inference):
    out = render_inference(_snapshot("idle"))
    # 整页唯一 btn-pri；建议徽标唯一（P1a：#modelsEngPanels 聚合各引擎面板）
    assert out["panels"].count("btn btn-pri") == 1
    assert out["panels"].count(">建议</span>") == 1
    # 推荐落在独占模型里第一个停止者（model-a active，model-b 首个停止）
    b_pos = out["panels"].find("model-b")
    assert b_pos != -1
    assert out["panels"].find("btn btn-pri") > b_pos


def test_gpu_busy_no_recommendation(render_inference):
    out = render_inference(_snapshot("exclusive"))
    assert out["panels"].count("btn btn-pri") == 0
    assert "建议" not in out["panels"]


def test_sleeping_exclusive_excluded_from_recommendation(render_inference):
    # model-b 停止但处于 L2 sleep → 推荐跳到 model-c（非 sleeping 的首个停止卡）
    snap = _snapshot("idle")
    snap["sleep_states"] = {"model-b": {"state": "sleeping"}}
    out = render_inference(snap)
    assert out["panels"].count("btn btn-pri") == 1
    assert out["panels"].count(">建议</span>") == 1
    c_pos = out["panels"].find("model-c")
    assert c_pos != -1
    assert out["panels"].find("btn btn-pri") > c_pos


def test_missing_status_never_recommends(render_inference):
    # cross-review nit4：status 缺失/异常（无 gpu_mode）按非空闲处理，不推荐
    snap = _snapshot("exclusive")
    snap["status"] = {}
    out = render_inference(snap)
    assert out["panels"].count("btn btn-pri") == 0
    assert "建议" not in out["panels"]


def test_stopped_card_collapses_to_two_slots(render_inference):
    out = render_inference(_snapshot("idle"))
    # 运行卡（model-a）保留 4 槽；停止卡不再有 端口/uptime 死列
    assert out["panels"].count("<dt>端口</dt>") == 1
    assert out["panels"].count("<dt>uptime</dt>") == 1
    assert out["panels"].count("<dt>模式</dt>") == 3  # model-b + model-c + shared-1（停止卡槽）
    assert out["panels"].count("<dt>精度</dt>") == 4  # 3 停止卡 + 运行卡（model-a）各 1
    # 精度缺失的停止卡显式占位 —（不回退裸空）
    assert "<dd class=\"mono\">—</dd>" in out["panels"]


def test_nav_grouped_ia_and_aria_current():
    html = BASE_HTML.read_text(encoding="utf-8")
    # UX v3 六区导航（2026-11-27 三轮裁决）：状态/请求/用量/路由/模型/配置，
    # 无分组标题；旧 4 组 10 项结构移除（A2）
    assert 'class="nav-cap"' not in html
    assert html.count('class="if-nav-item') == 6
    order = ["tab-status", "tab-requests", "tab-usage", "tab-routing", "tab-models", "tab-config"]
    positions = [html.find('data-tab="%s"' % t) for t in order]
    assert all(p > 0 for p in positions), positions
    assert positions == sorted(positions), "六区导航顺序不符"
    # deploy 不是独立 nav tab（并入配置·能力包子页）
    assert 'data-tab="tab-deploy"' not in html
    # DOM 应用唯一在 store.js applyTab（A1 起）；nav onclick 经 store.switchTab → router
    store = STORE_JS.read_text(encoding="utf-8")
    assert "aria-current" in store
    assert "setAttribute('aria-current', 'page')" in store
    assert "removeAttribute('aria-current')" in store
    # 旧 localStorage 'tab-deploy' 迁移到能力包（否则全 tab 失活）；
    # A1 起迁移表唯一在 router.js LEGACY_TAB_ROUTE（store.restoreTab 仅兜底）
    router = (ROOT / "inferfabric" / "dashboard" / "js" / "router.js").read_text(encoding="utf-8")
    assert "'tab-deploy'" in router and "'tab-packs'" in router

    packs = (ROOT / "inferfabric" / "dashboard" / "fragments" / "packs.html").read_text(encoding="utf-8")
    assert 'id="deploySection"' in packs


# ── E2-B1：模型卡「在池」关联提示 + 跳转路由页（design §3.2 模型页） ──

def _pool_defs():
    return {
        "revision": 7,
        "pools": {
            "flash": {"enabled": True, "strategy": "priority_failover",
                      "candidates": [
                          {"kind": "local", "target": "model-b", "priority": 1},
                          {"kind": "cloud", "target": "deepseek/deepseek-chat",
                           "priority": 2},
                      ]},
            "max": {"enabled": True, "strategy": "first_only",
                    "candidates": [
                        {"kind": "local", "target": "model-a", "priority": 1},
                    ]},
        },
    }


class TestPoolHints:
    def test_pooled_local_models_show_chips_and_jump(self, render_inference):
        out = render_inference(_snapshot("idle"), routes={
            "/admin/model-pools": _pool_defs()})
        # model-b 在池 flash P1（独占组）；chip = 池名 + 优先级双编码
        assert "池 flash" in out["panels"]
        assert "P1" in out["panels"]
        # model-a 在池 max P1
        assert "池 max" in out["panels"]
        # 跳转路由页入口（有在池关系的卡才有）
        assert 'data-action="goto-pool"' in out["panels"]
        assert out["panels"].count('data-action="goto-pool"') == 2

    def test_cloud_candidate_never_labels_local_card(self, render_inference):
        out = render_inference(_snapshot("idle"), routes={
            "/admin/model-pools": _pool_defs()})
        # 云端候选按 target=provider/model_id join，绝不落到本地卡
        assert "deepseek" not in out["panels"]

    def test_unpooled_model_has_no_pool_ui(self, render_inference):
        out = render_inference(_snapshot("idle"), routes={
            "/admin/model-pools": {"revision": 1, "pools": {}}})
        assert 'data-action="goto-pool"' not in out["panels"]
        assert "池 " not in out["panels"]

    def test_shared_group_cards_get_hints_too(self, render_inference):
        snap = _snapshot("idle")
        snap["models"].append({"name": "model-b2", "mode": "shared",
                               "active": False, "type": "vllm"})
        defs = _pool_defs()
        defs["pools"]["flash"]["candidates"].append(
            {"kind": "local", "target": "model-b2", "priority": 3})
        out = render_inference(snap, routes={"/admin/model-pools": defs})
        assert "池 flash" in out["panels"]
        assert 'data-action="goto-pool"' in out["panels"]


class TestPoolNavWiring:
    """跳转接线（源码断言，同 test_cloud_* 风格）：委托根在 #tab-inference。"""

    def test_goto_pool_navigates_routing_view(self):
        js = INFERENCE_JS.read_text(encoding="utf-8")
        assert "'goto-pool'" in js
        assert "navigate('routing'" in js

    def test_goto_deploy_navigates_config_packs(self):
        js = INFERENCE_JS.read_text(encoding="utf-8")
        assert "navigate('config', 'packs')" in js or \
               "navigate('config','packs')" in js
        # 旧 switchTab('tab-packs') 直跳已废弃（router 为唯一导航入口）
        assert "switchTab('tab-packs')" not in js


class TestCpmToggleGuard:
    """inference.js 云端行开关接线的同款守卫（E 终审 Important）：模型页云端组
    在 #tab-inference 委托根内，label 双触发面与 cloud.js 一致——只认
    checkbox 自身的 click，恰一次 doCpmToggle。"""

    def test_label_text_click_ignored(self, render_inference):
        out = render_inference(_snapshot("idle"), click=True)
        assert out["cpmSpanCalls"] == 0, "行文本点击不得触发开关（读到旧值）"

    def test_checkbox_click_toggles_once(self, render_inference):
        out = render_inference(_snapshot("idle"), click=True)
        assert out["cpmInputCalls"] == 1
        assert out["cpmCall"] == {"provider": "deepseek", "model": "deepseek-chat",
                                  "checked": True}

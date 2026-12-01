"""模型页引擎/厂商页内 Tab（P1a Task 2）。

需求：docs/superpowers/plans/2026-11-30-dashboard-p1a-tabs.md Task 2 +
开工回执裁决（默认决胜序 = 固定引擎序中第一个含运行/休眠模型的引擎）。
契约：
- 引擎 Tab 序 = ninfer→vllm→sglang→llama_cpp→ollama→comfyui→tts→asr，
  未知引擎按字母序排后，无 type → other（不消失、不崩溃）；「云端」恒在末位；
- 默认选中：固定序首个含运行/休眠模型的引擎 → 第一个存在引擎 → cloud；
- 持久化 iff_models_tab，存储值消失回退默认；单一分类时 Tab 栏整体隐藏；
- 切 Tab 零取数（fetch 计数不变）、零写请求；轮询重建后选中态保持；
- 云端面板内厂商 chips：>1 厂商才出现，iff_cloud_provider 持久化，
  未选中厂商卡 hidden，切换零 fetch。
"""

import json
import re
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[3]
UI_JS = ROOT / "inferfabric" / "dashboard" / "js" / "ui.js"
INFERENCE_JS = ROOT / "inferfabric" / "dashboard" / "js" / "inference.js"
CLOUD_JS = ROOT / "inferfabric" / "dashboard" / "js" / "cloud.js"

_ENGINE_HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));

function el() {
  return {
    textContent: '', innerHTML: '', style: {}, disabled: false, className: '', attrs: {},
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return (k in this.attrs) ? this.attrs[k] : null; },
    addEventListener(t, f) { (this._lis = this._lis || {})[t] = f; },
    removeEventListener: () => {}, querySelector: () => null, querySelectorAll: () => [],
    contains() { return true; }, scrollIntoView: () => {},
    classList: { toggle: () => {}, add: () => {}, remove: () => {} },
  };
}
const els = {};
const fetchCalls = [];
const window = {
  tabRenderers: {},
  doCpmToggle: () => {},
  UI: {
    toast: () => {}, adminHeaders: () => ({}), confirm: () => {},
    icon: (name) => '[icon:' + name + ']', fmtDur: (s) => s + 's', fmtNum: (n) => String(n),
  },
  store: {
    on: () => {}, forceRefresh: () => {},
    get: (key) => input.snapshot[key],
    set: () => {},
    isGroupActive: () => true,
  },
};
const storage = Object.assign({}, input.storageData || {});
const document = {
  getElementById: (id) => (els[id] = els[id] || el()),
  querySelectorAll: () => [], querySelector: () => null,
  addEventListener: () => {}, removeEventListener: () => {},
  createElement: () => el(), body: { appendChild: () => {} },
  activeElement: null,
};
const ctx = {
  window, document,
  localStorage: { getItem: (k) => (k in storage ? storage[k] : null),
                  setItem(k, v) { storage[k] = String(v); } },
  fetch: async (url) => { fetchCalls.push(url);
    return { ok: true, status: 200,
             json: async () => (input.routes && input.routes[url]) || {} }; },
  console,
};
vm.runInNewContext(fs.readFileSync(process.argv[3], 'utf8'), ctx);   // ui.js（UITabs）
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);   // inference.js
(async () => {
  window.tabRenderers['tab-inference']();
  for (let i = 0; i < 500; i++) await Promise.resolve();
  let clickOut = null;
  if (input.clickTab) {
    const wrap = els['modelsTabsWrap'];
    assert.ok(wrap && wrap._lis && wrap._lis.click, 'modelsTabsWrap must delegate clicks');
    const before = fetchCalls.length;
    wrap._lis.click({ target: { getAttribute: () => input.clickTab } });
    clickOut = { fetchesDelta: fetchCalls.length - before };
    window.tabRenderers['tab-inference']();   // 重建后选中态应读回
    for (let i = 0; i < 500; i++) await Promise.resolve();
  }
  console.log(JSON.stringify({
    tabsHtml: els['modelsTabsWrap'] ? els['modelsTabsWrap'].innerHTML : '',
    panelsHtml: els['modelsEngPanels'] ? els['modelsEngPanels'].innerHTML : '',
    tabsAfterClick: clickOut ? els['modelsTabsWrap'].innerHTML : null,
    clickOut, storage,
  }));
})().catch(e => { console.error(e); process.exitCode = 1; });
"""


def _snapshot(models, gpu_mode="idle"):
    return {
        "models": models,
        "sleep_states": {},
        "services_info": {},
        "status": {"gpu_mode": gpu_mode, "scenario_active": {}},
        "local_models": {},
    }


_MULTI = [
    {"name": "m-oll", "mode": "shared", "active": True, "type": "ollama"},
    {"name": "m-nin", "mode": "exclusive", "active": False, "type": "ninfer"},
    {"name": "m-llc", "mode": "none", "active": False, "type": "llama_cpp"},
    {"name": "m-zzz", "mode": "exclusive", "active": False, "type": "zzz"},
    {"name": "m-non", "mode": "exclusive", "active": False},
]


@pytest.fixture
def run_engine_tabs(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    harness = tmp_path / "engine_tabs_harness.js"
    harness.write_text(_ENGINE_HARNESS, encoding="utf-8")

    def run(snapshot, storage_data=None, click_tab=None, routes=None):
        proc = subprocess.run(
            [node, str(harness), str(INFERENCE_JS), str(UI_JS)],
            input=json.dumps({"snapshot": snapshot, "routes": routes or {},
                              "storageData": storage_data or {},
                              "clickTab": click_tab}),
            capture_output=True, text=True, timeout=30,
        )
        assert proc.returncode == 0, (
            f"node harness failed:\nstdout:{proc.stdout}\nstderr:{proc.stderr}"
        )
        return json.loads(proc.stdout)

    return run


class TestPackManagedDisplayName:
    """能力包托管模型：内部名 pack-<short>-<version>（卸载定位用），
    有效路由名 = served_name（manifest.model_id）。用户裁决（7.12.34 生产反馈）：
    界面主名直接显示有效模型名称，不加 pack- 前缀；控制面动作仍走内部名。"""

    def test_card_title_shows_effective_name_not_pack_prefix(self, run_engine_tabs):
        models = [{"name": "pack-llm-bge-m3-1-0-0", "mode": "shared",
                   "active": False, "type": "llama_cpp",
                   "served_name": "bge-m3"}]
        out = run_engine_tabs(_snapshot(models))
        html = out["panelsHtml"]
        assert re.search(r'if-card-title"[^>]*>bge-m3<', html), html[:800]
        assert not re.search(r'if-card-title"[^>]*>pack-', html), "主名不得带 pack- 前缀"
        assert 'title="pack-llm-bge-m3-1-0-0"' in html, "内部名留 title 提示"
        # 控制面动作仍锚定内部名（switch/stop 需要 models.d 注册名）
        assert 'data-model="pack-llm-bge-m3-1-0-0"' in html, "动作仍用内部名"

    def test_non_pack_models_unchanged(self, run_engine_tabs):
        """served_name 与内部名一致（或缺失）的模型显示不变。"""
        models = [{"name": "qwen-local", "mode": "shared", "active": False,
                   "type": "vllm", "served_name": "qwen-local"}]
        out = run_engine_tabs(_snapshot(models))
        assert 'if-card-title">qwen-local<' in out["panelsHtml"]


class TestEngineTabGrouping:
    def test_tab_order_and_unknown_types(self, run_engine_tabs):
        out = run_engine_tabs(_snapshot(_MULTI))
        tabs = out["tabsHtml"]
        order = [tabs.find('data-tab-id="ninfer"'), tabs.find('data-tab-id="llama_cpp"'),
                 tabs.find('data-tab-id="ollama"'), tabs.find('data-tab-id="zzz"'),
                 tabs.find('data-tab-id="other"'), tabs.find('data-tab-id="cloud"')]
        assert all(p >= 0 for p in order), tabs
        assert order == sorted(order), "引擎 Tab 序不符（固定序 + 未知引擎 + other + cloud）"
        # 面板与模型归属
        panels = out["panelsHtml"]
        for eng in ("ninfer", "ollama", "llama_cpp", "zzz", "other"):
            assert 'id="modelstab-panel-%s"' % eng in panels
            assert 'role="tabpanel"' in panels

    def test_models_land_in_own_engine_panel(self, run_engine_tabs):
        out = run_engine_tabs(_snapshot(_MULTI))
        panels = out["panelsHtml"]
        def panel_span(eng):
            start = panels.find('id="modelstab-panel-%s"' % eng)
            assert start >= 0, eng
            nxt = panels.find('id="modelstab-panel-', start + 1)
            return panels[start:nxt if nxt >= 0 else len(panels)]
        assert "m-oll" in panel_span("ollama")
        assert "m-nin" in panel_span("ninfer")
        assert "m-non" in panel_span("other"), "无 type 模型归入 other，不消失"

    def test_tts_asr_ollama_daemon_labels_normalized(self, run_engine_tabs):
        """#107：tts_server/asr_server/ollama_daemon 是 models.d 实际 type ——
        Tab 标签归一（TTS/ASR），不出现 Capitalize 原始名。"""
        models = [
            {"name": "tts-qwen3", "mode": "none", "active": False, "type": "tts_server"},
            {"name": "asr-sensevoice", "mode": "none", "active": False, "type": "asr_server"},
        ]
        out = run_engine_tabs(_snapshot(models))
        tabs = out["tabsHtml"]
        # 标签后跟 badge span（"TTS <span…"），故断言 ">TTS " 形态
        assert 'data-tab-id="tts_server"' in tabs and ">TTS " in tabs, tabs[:600]
        assert 'data-tab-id="asr_server"' in tabs and ">ASR " in tabs
        for raw in ("Tts_server", "Asr_server"):
            assert raw not in tabs, f"原始类型名 {raw} 不得出现在 Tab 上"

    def test_ollama_daemon_merges_into_ollama_group(self, run_engine_tabs):
        """#107 归属裁决（用户 2026-12-01 批合并方案）：ollama 与 ollama_daemon
        同组同 Tab（组键 ollama），badge 计数合并，不出现双形态分裂。"""
        models = [
            {"name": "ollama-c", "mode": "shared", "active": True, "type": "ollama"},
            {"name": "ollama-daemon", "mode": "none", "active": False, "type": "ollama_daemon"},
        ]
        out = run_engine_tabs(_snapshot(models))
        tabs = out["tabsHtml"]
        assert tabs.count('data-tab-id="ollama"') >= 1
        assert 'data-tab-id="ollama_daemon"' not in tabs, "不得单独出 Ollama Daemon Tab"
        assert "Ollama_daemon" not in tabs, "原始类型名不得出现"
        panels = out["panelsHtml"]
        ollama_panel = panels[panels.find('id="modelstab-panel-ollama"'):
                              panels.find('id="modelstab-panel-', panels.find('id="modelstab-panel-ollama"') + 1)]
        assert "ollama-c" in ollama_panel and "ollama-daemon" in ollama_panel, \
            "两种形态的模型须落同一面板"

    def test_default_selection_includes_ollama_daemon_running(self, run_engine_tabs):
        """#107：仅 ollama_daemon 运行 → 默认选中其组（ollama），
        不得落入未知引擎字母序区。"""
        models = [{"name": "ollama-daemon", "mode": "shared", "active": True,
                   "type": "ollama_daemon"}]
        out = run_engine_tabs(_snapshot(models))
        assert 'aria-selected="true" tabindex="0" data-tab-id="ollama"' in out["tabsHtml"], \
            out["tabsHtml"][:600]

    def test_engine_order_covers_registered_types(self, run_engine_tabs):
        """#107 防再漂移：ENGINE_ORDER 组键集合 ⊇ config._ENGINE_ATTR 全部
        注册 type 归组后的集合（ollama_daemon → ollama 组）；死亡键
        'tts'/'asr'（对应注册 type 实为 tts_server/asr_server）不得残留。"""
        from inferfabric.config import ModelConfig
        group_keys = {"ollama" if k == "ollama_daemon" else k
                      for k in ModelConfig._ENGINE_ATTR}
        src = INFERENCE_JS.read_text(encoding="utf-8")
        m = __import__("re").search(r"var ENGINE_ORDER = \[([^\]]+)\]", src)
        assert m, "ENGINE_ORDER 定义未找到"
        order_keys = {s.strip().strip("'\"") for s in m.group(1).split(",")}
        assert group_keys <= order_keys, f"固定序缺注册组键: {group_keys - order_keys}"
        assert "tts" not in order_keys and "asr" not in order_keys, \
            "ENGINE_ORDER 残留不存在的 'tts'/'asr' 死键"


class TestDefaultSelection:
    def test_running_engine_wins_over_first(self, run_engine_tabs):
        out = run_engine_tabs(_snapshot(_MULTI))  # 运行中的是 ollama
        assert 'aria-selected="true" tabindex="0" data-tab-id="ollama"' in out["tabsHtml"]

    def test_none_running_picks_first_present(self, run_engine_tabs):
        models = [dict(m, active=False) for m in _MULTI]
        out = run_engine_tabs(_snapshot(models))
        assert 'aria-selected="true" tabindex="0" data-tab-id="ninfer"' in out["tabsHtml"]

    def test_stored_respected(self, run_engine_tabs):
        out = run_engine_tabs(_snapshot(_MULTI), storage_data={"iff_models_tab": "ninfer"})
        assert 'aria-selected="true" tabindex="0" data-tab-id="ninfer"' in out["tabsHtml"]

    def test_stored_missing_falls_back(self, run_engine_tabs):
        out = run_engine_tabs(_snapshot(_MULTI), storage_data={"iff_models_tab": "ghost"})
        assert 'aria-selected="true" tabindex="0" data-tab-id="ollama"' in out["tabsHtml"]

    def test_single_category_hides_bar(self, run_engine_tabs):
        # 无本地模型 → 仅云端一个分类 → Tab 栏整体隐藏，不画无意义单 Tab
        out = run_engine_tabs(_snapshot([]))
        assert out["tabsHtml"] == ""


class TestTabSwitch:
    def test_click_persists_no_fetch_and_survives_rerender(self, run_engine_tabs):
        # 点非默认 Tab（ollama 是默认选中，幂等 no-op 不落盘）→ ninfer 落盘
        out = run_engine_tabs(_snapshot(_MULTI), click_tab="ninfer")
        assert out["storage"].get("iff_models_tab") == "ninfer"
        assert out["clickOut"]["fetchesDelta"] == 0, "切 Tab 不得触发任何取数"
        assert 'aria-selected="true" tabindex="0" data-tab-id="ninfer"' in out["tabsAfterClick"]


_CLOUD_HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));

function el(id) {
  return {
    id, textContent: '', innerHTML: '', className: '', value: '', checked: false,
    style: {}, disabled: false, attrs: {},
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return (k in this.attrs) ? this.attrs[k] : null; },
    addEventListener(t, f) { (this._lis = this._lis || {})[t] = f; }, removeEventListener() {},
    appendChild() {}, focus() { this.focusCount = (this.focusCount || 0) + 1; },
    select() {}, scrollIntoView() {},
    closest() { return null; }, contains() { return true; },
    querySelector() { return null; }, querySelectorAll() { return []; },
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
  };
}
const els = {};
const fetchCalls = [];
const storage = Object.assign({}, input.storageData || {});
const doc = {
  getElementById: (id) => (els[id] = els[id] || el(id)),
  createElement: (tag) => el('_' + tag),
  addEventListener() {}, removeEventListener() {},
  querySelector() { return null; }, querySelectorAll() { return []; },
  body: { appendChild() {}, removeChild() {} }, execCommand() { return false; },
  activeElement: null,
};
const window = {
  tabRenderers: {},
  doCpmToggle: () => {},
  addEventListener() {}, removeEventListener() {},
  UI: {
    toast: () => {}, adminHeaders: () => ({'Content-Type': 'application/json'}),
    confirm: () => {}, icon: (n) => '[icon:' + n + ']', fmtNum: (n) => String(n),
    fmtDur: (s) => s + 's', skeleton: () => {},
  },
  store: { on() {}, get: () => null, isGroupActive: () => false, forceRefresh() {} },
};
const fetchMock = async (url, options) => {
  fetchCalls.push(url);
  const key = (options && options.method || 'GET') + ' ' + url;
  const r = (input.routes && (input.routes[key] || input.routes[url])) || {};
  return { ok: r.status ? r.status < 300 : true, status: r.status || 200,
           json: async () => r.body || {} };
};
const ctx = {
  window, document: doc, fetch: fetchMock,
  localStorage: { getItem: (k) => (k in storage ? storage[k] : null),
                  setItem(k, v) { storage[k] = String(v); } },
  navigator: {clipboard: {writeText: async () => {}}},
  sessionStorage: {getItem: () => null, setItem() {}, removeItem() {}},
  location: {protocol: 'http:', hostname: '127.0.0.1'},
  setTimeout, clearTimeout, console,
};
vm.runInNewContext(fs.readFileSync(process.argv[3], 'utf8'), ctx);   // ui.js
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);   // cloud.js
(async () => {
  await window.renderCloud();
  for (let i = 0; i < 500; i++) await Promise.resolve();
  let clickOut = null;
  if (input.clickProvider) {
    const host = els['cloudModelsList'];
    assert.ok(host && host._lis && host._lis.click, 'cloudModelsList must delegate chip clicks');
    const chip = el('chip');
    chip.attrs = { 'data-tab-id': input.clickProvider };
    const before = fetchCalls.length;
    host._lis.click({ target: { getAttribute: () => null,
                                closest: () => chip } });
    clickOut = { fetchesDelta: fetchCalls.length - before };
  }
  let kbOut = null;
  if (input.keyboardProbe) {
    // 终审 M1：chips 是 role=tablist —— 方向键必须移动选中（键盘可达性）
    const host = els['cloudModelsList'];
    assert.ok(host && host._lis && host._lis.keydown, 'cloudModelsList must handle chip keyboard');
    const chipA = el('chipA'); chipA.attrs = { 'data-tab-id': 'lab-a', 'aria-selected': 'true', tabindex: '0' };
    const chipB = el('chipB'); chipB.attrs = { 'data-tab-id': 'lab-b', 'aria-selected': 'false', tabindex: '-1' };
    const grpA = el('grpA'); grpA.attrs = { 'data-provider-grp': 'lab-a' }; grpA.hidden = false;
    const grpB = el('grpB'); grpB.attrs = { 'data-provider-grp': 'lab-b' }; grpB.hidden = true;
    host.querySelectorAll = (sel) => {
      if (sel === '[role="tab"]') return [chipA, chipB];
      if (sel === '[data-provider-grp]') return [grpA, grpB];
      return [];
    };
    const before = fetchCalls.length;
    host._lis.keydown({ key: 'ArrowRight', target: chipA, preventDefault() {} });
    for (let i = 0; i < 100; i++) await Promise.resolve();
    kbOut = { fetchesDelta: fetchCalls.length - before,
              focusB: chipB.focusCount,
              ariaA: chipA.attrs['aria-selected'], ariaB: chipB.attrs['aria-selected'],
              grpAHidden: grpA.hidden === true, grpBHidden: grpB.hidden === true };
  }
  console.log(JSON.stringify({
    cloudHtml: els['cloudModelsList'] ? els['cloudModelsList'].innerHTML : '',
    clickOut, kbOut, storage,
  }));
})().catch(e => { console.error(e); process.exitCode = 1; });
"""


def _cloud_routes(providers, models):
    return {
        "/admin/cloud/providers": {"status": 200,
                                   "body": {"providers": providers, "models": models}},
        "/admin/model-pools": {"status": 200, "body": {"revision": 1, "pools": {}}},
        "GET /admin/cloud/presets": {"status": 200, "body": {"presets": []}},
    }


def _provider(name, models):
    return {"name": name, "enabled": True, "key_env_set": True,
            "openai_base": "https://api.example.com/v1",
            "enabled_models": models, "model_specs": [], "candidates": []}


@pytest.fixture
def run_cloud_chips(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    harness = tmp_path / "cloud_chips_harness.js"
    harness.write_text(_CLOUD_HARNESS, encoding="utf-8")

    def run(providers, models, storage_data=None, click_provider=None,
            keyboard_probe=False):
        proc = subprocess.run(
            [node, str(harness), str(CLOUD_JS), str(UI_JS)],
            input=json.dumps({"routes": _cloud_routes(providers, models),
                              "storageData": storage_data or {},
                              "clickProvider": click_provider,
                              "keyboardProbe": keyboard_probe}),
            capture_output=True, text=True, timeout=30,
        )
        assert proc.returncode == 0, (
            f"node harness failed:\nstdout:{proc.stdout}\nstderr:{proc.stderr}"
        )
        return json.loads(proc.stdout)

    return run


class TestCloudProviderChips:
    def test_two_providers_show_chips_and_hide_others(self, run_cloud_chips):
        out = run_cloud_chips(
            [_provider("lab-a", ["m-1"]), _provider("lab-b", ["m-2"])],
            [{"provider": "lab-a", "model_id": "m-1"},
             {"provider": "lab-b", "model_id": "m-2"}])
        html = out["cloudHtml"]
        assert 'id="cloudProvChips"' in html
        assert 'data-tab-id="lab-a"' in html and 'data-tab-id="lab-b"' in html
        # 默认选中首个厂商；lab-b 卡 hidden
        assert 'aria-selected="true" tabindex="0" data-tab-id="lab-a"' in html
        assert 'data-provider-grp="lab-b" hidden' in html or \
               'hidden data-provider-grp="lab-b"' in html
        assert 'data-provider-grp="lab-a"' in html

    def test_single_provider_hides_chips(self, run_cloud_chips):
        out = run_cloud_chips(
            [_provider("lab-a", ["m-1"])],
            [{"provider": "lab-a", "model_id": "m-1"}])
        html = out["cloudHtml"]
        assert 'id="cloudProvChips"' not in html, "单厂商不出无意义 chips"
        assert "lab-a" in html

    def test_chip_click_persists_no_fetch(self, run_cloud_chips):
        out = run_cloud_chips(
            [_provider("lab-a", ["m-1"]), _provider("lab-b", ["m-2"])],
            [], storage_data=None, click_provider="lab-b")
        assert out["storage"].get("iff_cloud_provider") == "lab-b"
        assert out["clickOut"]["fetchesDelta"] == 0, "切厂商 chip 零取数"

    def test_stored_provider_respected(self, run_cloud_chips):
        out = run_cloud_chips(
            [_provider("lab-a", ["m-1"]), _provider("lab-b", ["m-2"])],
            [], storage_data={"iff_cloud_provider": "lab-b"})
        html = out["cloudHtml"]
        assert 'aria-selected="true" tabindex="0" data-tab-id="lab-b"' in html

    def test_chip_keyboard_arrow_switches_provider(self, run_cloud_chips):
        """终审 M1：chips 是 tablist —— 方向键移动选中（roving tabindex 下
        非选中 chip tabindex=-1，无方向键处理 = 键盘用户无法切厂商）。"""
        out = run_cloud_chips(
            [_provider("lab-a", ["m-1"]), _provider("lab-b", ["m-2"])],
            [], keyboard_probe=True)
        kb = out["kbOut"]
        assert kb["fetchesDelta"] == 0, "键盘切厂商零取数"
        assert out["storage"].get("iff_cloud_provider") == "lab-b"
        assert kb["focusB"] == 1, "焦点跟随选中移动"
        assert kb["ariaA"] == "false" and kb["ariaB"] == "true"
        assert kb["grpAHidden"] is True and kb["grpBHidden"] is False

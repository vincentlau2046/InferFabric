"""云端模型区迁模型页（E2-B2）：按厂商分组卡 + 可路由开关 + 已入池提示。

design §3.2 模型页（2026-11-27 三轮裁决）：「模型页只管"模型"，配置区只管"连接"」—
  * 云端模型按厂商分组卡（已连接 pill），每模型行 = 可路由开关 + 已入池提示；
  * 厂商连接与密钥管理留在 配置区·云端（可路由模型清单整体迁出 cloud.html）。
  * 已入池提示 join /admin/model-pools 云端候选（target = provider/model_id）；
  * 可路由开关复用 doCpmToggle（POST /admin/cloud/provider-models enable|disable）。
"""

import json
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[3]
DASHBOARD = ROOT / "inferfabric" / "dashboard"
CLOUD_JS = DASHBOARD / "js" / "cloud.js"
INFERENCE_JS = DASHBOARD / "js" / "inference.js"

_HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const toasts = [];
const calls = [];
function el(id) {
  return {
    id, textContent: '', innerHTML: '', className: '', value: '', checked: false,
    style: {}, disabled: false, attrs: {},
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return (k in this.attrs) ? this.attrs[k] : null; },
    addEventListener() {}, removeEventListener() {},
    appendChild() {}, focus() {}, select() {},
    scrollIntoView() {},
    closest() { return null; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
  };
}
const els = {};
const doc = {
  getElementById: (id) => (els[id] = els[id] || el(id)),
  createElement: (tag) => el('_' + tag),
  addEventListener() {}, removeEventListener() {},
  querySelector() { return null; },
  querySelectorAll() { return []; },
  body: { appendChild() {}, removeChild() {} },
  execCommand() { return false; },
};
const window = {
  tabRenderers: {},
  addEventListener() {}, removeEventListener() {},
  UI: {
    toast: (m, k) => toasts.push({m, k}),
    adminHeaders: () => ({'Content-Type': 'application/json'}),
    confirm: () => {},
    icon: (n) => '[icon:' + n + ']',
    fmtNum: (n) => String(n),
    fmtDur: (s) => s + 's',
    skeleton: () => {},
  },
  store: { on() {}, get: () => null, isGroupActive: () => false, forceRefresh() {} },
};
const fetchMock = async (url, options) => {
  options = options || {};
  const key = (options.method || 'GET') + ' ' + url;
  const r = (input.routes && (input.routes[key] || input.routes[url])) || {};
  calls.push({url, method: options.method || 'GET'});
  return { ok: r.status ? r.status < 300 : true, status: r.status || 200,
           json: async () => r.body || {} };
};
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), {
  window, document: doc, fetch: fetchMock,
  navigator: {clipboard: {writeText: async () => {}}},
  sessionStorage: {getItem: () => null, setItem() {}, removeItem() {}},
  location: {protocol: 'http:', hostname: '127.0.0.1'},
  setTimeout, clearTimeout, console,
});
(async () => {
  assert.ok(window.renderCloud, 'cloud.js must expose window.renderCloud');
  await window.renderCloud();
  for (let i = 0; i < 500; i++) await Promise.resolve();
  console.log(JSON.stringify({
    modelsHtml: els['cloudModelsList'] ? els['cloudModelsList'].innerHTML : null,
    count: els['cloudModelCount'] ? els['cloudModelCount'].textContent : null,
    calls,
  }));
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
"""


@pytest.fixture
def run_cloud(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    harness = tmp_path / "cloud_models_harness.js"
    harness.write_text(_HARNESS, encoding="utf-8")

    def run(routes):
        proc = subprocess.run(
            [node, str(harness), str(CLOUD_JS)],
            input=json.dumps({"routes": routes}),
            capture_output=True, text=True, timeout=30,
        )
        assert proc.returncode == 0, (
            f"node harness failed:\nstdout:{proc.stdout}\nstderr:{proc.stderr}"
        )
        return json.loads(proc.stdout)

    return run


def _routes(providers, models, pools=None):
    return {
        "GET /admin/cloud/presets": {"status": 200, "body": {"presets": []}},
        "GET /admin/cloud/providers": {"status": 200,
                                       "body": {"providers": providers,
                                                "models": models}},
        "GET /admin/model-pools": {"status": 200,
                                   "body": pools or {"revision": 1, "pools": {}}},
    }


_DEEPSEEK = {"name": "deepseek", "enabled": True, "key_env_set": True,
             "openai_base": "https://api.deepseek.com/v1",
             "enabled_models": ["deepseek-chat", "deepseek-reasoner"],
             "model_specs": [], "candidates": [
                 {"kind": "cloud", "target": "deepseek/deepseek-chat"}]}


class TestFragmentPlacement:
    def test_models_fragment_hosts_cloud_group(self):
        html = (DASHBOARD / "fragments" / "models.html").read_text(encoding="utf-8")
        for el_id in ("infCloudGroup", "cloudModelsList", "cloudModelCount"):
            assert 'id="%s"' % el_id in html, \
                "models.html missing cloud group id: %s" % el_id
        # 云端组位于推理内容区内（inference.js 委托根覆盖其动作）
        assert html.find('id="infCloudGroup"') > html.find('id="tab-inference"')

    def test_cloud_fragment_no_longer_hosts_model_list(self):
        html = (DASHBOARD / "fragments" / "cloud.html").read_text(encoding="utf-8")
        # 可路由模型清单整体迁出（连接与密钥管理保留）
        assert 'id="cloudModelsList"' not in html
        assert 'id="cloudModelCount"' not in html
        for card in ("cpPresetCard", "cpProvCard", "cpManualCard"):
            assert 'id="%s"' % card in html, \
                "cloud.html must keep connection management card: %s" % card


class TestCloudModelsRender:
    def test_provider_grouped_cards_with_registry_state(self, run_cloud):
        out = run_cloud(_routes(
            [_DEEPSEEK],
            [{"provider": "deepseek", "model_id": "deepseek-chat",
              "openai_available": True, "anthropic_available": False}]))
        html = out["modelsHtml"]
        # 厂商分组卡：标题 + 已连接 pill + 连接与密钥跳转
        assert 'if-card-title">deepseek' in html
        assert "已连接" in html
        assert 'data-action="goto-cloud-connect"' in html
        # 注册表内模型勾选（可路由）；候选未勾（默认不路由）
        assert "deepseek-chat" in html and "deepseek-reasoner" in html
        checked = html.count("<input type=\"checkbox\" checked>")
        unchecked = html.count("<input type=\"checkbox\">")
        assert checked == 1 and unchecked == 1
        # 行开关走既有 cpm-toggle 委托（复用 doCpmToggle）
        assert 'data-action="cpm-toggle"' in html
        assert 'data-provider="deepseek"' in html
        assert 'data-model="deepseek-reasoner"' in html
        # 协议可用性 chips 双编码（icon + 文本）
        assert "OpenAI" in html
        # 计数 = 注册表可路由数
        assert out["count"] == "1 个可路由"

    def test_pool_hints_join_cloud_candidates(self, run_cloud):
        pools = {"revision": 3, "pools": {
            "flash": {"enabled": True, "candidates": [
                {"kind": "cloud", "target": "deepseek/deepseek-chat",
                 "priority": 2}]}}}
        out = run_cloud(_routes(
            [_DEEPSEEK],
            [{"provider": "deepseek", "model_id": "deepseek-chat"}],
            pools=pools))
        assert "池 flash" in out["modelsHtml"]
        assert "P2" in out["modelsHtml"]

    def test_unconnected_provider_warn_pill(self, run_cloud):
        p = dict(_DEEPSEEK, key_env_set=False)
        out = run_cloud(_routes(p and [p], []))
        assert "未连接" in out["modelsHtml"]

    def test_empty_providers_point_to_connect(self, run_cloud):
        out = run_cloud(_routes([], []))
        assert "连接与密钥" in out["modelsHtml"]
        assert 'data-action="goto-cloud-connect"' in out["modelsHtml"]

    def test_provider_without_models_skipped(self, run_cloud):
        p = dict(_DEEPSEEK)
        p["enabled_models"] = []
        out = run_cloud(_routes([p], []))
        # 该厂商无任何模型行 → 不出厂商卡（避免一排空卡）
        assert 'if-card-title">deepseek' not in out["modelsHtml"]


class TestWiring:
    def test_cloud_js_joins_pool_index(self):
        js = CLOUD_JS.read_text(encoding="utf-8")
        assert "/admin/model-pools" in js, \
            "cloud.js must fetch pool index for 已入池 hints"
        assert "kind !== 'cloud'" in js or "c.kind === 'cloud'" in js, \
            "cloud pool index must join cloud candidates only"

    def test_cloud_js_refreshes_on_models_view(self):
        js = CLOUD_JS.read_text(encoding="utf-8")
        # 模型页激活也要取数（云端组数据源）
        assert "isGroupActive('tab-inference')" in js or \
               "isGroupActive('tab-models')" in js

    def test_inference_delegation_handles_cloud_rows(self):
        js = INFERENCE_JS.read_text(encoding="utf-8")
        assert "'cpm-toggle'" in js, \
            "inference.js delegation must route cpm-toggle to doCpmToggle"
        assert "'goto-cloud-connect'" in js
        assert "navigate('config', 'cloud')" in js or \
               "navigate('config','cloud')" in js


class TestModalHashclose:
    def test_hashchange_closes_cloud_modals(self):
        """E2-C②：浏览器后退/前进（hashchange）关闭全部云模态（终审 deferred）。

        模态挂在 body、与路由无关联 — hash 变化即视为用户离开当前交互；
        三个 close 均幂等（无打开态时 no-op），全部调用无副作用。"""
        js = CLOUD_JS.read_text(encoding="utf-8")
        assert "addEventListener('hashchange'" in js
        for fn in ("closeAliasModal()", "closeAttrsModal()", "closeEditModal()"):
            assert fn in js

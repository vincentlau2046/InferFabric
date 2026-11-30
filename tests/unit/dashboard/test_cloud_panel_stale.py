"""策展面板陈旧数据契约：provider 刷新失败时不得保留可操作旧面板。

评审 2026-11-30（独立终审）：loadProviders 失败只改表格行；已展开的
#cpModelPanel（表格外）保留旧 innerHTML 且 hidden=false —— 用户可对
过期的启用状态/模型清单继续勾选、打标、移除（写操作基于陈旧数据）。
契约：任何一次 provider 列表刷新失败 → 策展面板收起并清空（只读失败
不得呈现为可写旧态）；下一次成功刷新后可重新展开。
"""

import json
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[3]
DASHBOARD = ROOT / "inferfabric" / "dashboard"
CLOUD_JS = DASHBOARD / "js" / "cloud.js"

_HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function el(id) {
  return {
    id, textContent: '', innerHTML: '', className: '', value: '', checked: false,
    hidden: false, style: {}, disabled: false, attrs: {},
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return (k in this.attrs) ? this.attrs[k] : null; },
    addEventListener(t, f) { (this._lis = this._lis || {})[t] = f; }, removeEventListener() {},
    appendChild() {}, focus() {}, select() {}, scrollIntoView() {},
    closest() { return null; }, contains() { return true; },
    querySelector() { return null; }, querySelectorAll() { return []; },
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
  };
}
const els = {};
const doc = {
  getElementById: (id) => (els[id] = els[id] || el(id)),
  createElement: (tag) => el('_' + tag),
  addEventListener() {}, removeEventListener() {},
  querySelector() { return null; }, querySelectorAll() { return []; },
  body: { appendChild() {}, removeChild() {} },
  execCommand() { return false; },
};
let providersMustFail = false;
let providerGets = 0;
const provider = {
  name: 'lab-a', enabled: true, key_env_set: true,
  openai_base: 'https://upstream.invalid/v1', anthropic_base: 'https://upstream.invalid',
  discovery_enabled: false, candidates: [], enabled_models: [],
  routable_count: 0, routable_caps: {}, model_specs: [], aliases: {},
};
const window = {
  tabRenderers: {},
  doCpmToggle: () => {},
  addEventListener() {}, removeEventListener() {},
  UI: {
    toast: () => {}, adminHeaders: () => ({}), confirm: () => {},
    icon: (n) => '[icon:' + n + ']', fmtNum: (n) => String(n),
    fmtDur: (s) => s + 's', skeleton: () => {},
  },
  store: { on() {}, get: () => null, isGroupActive: () => false, forceRefresh() {} },
};
const fetchMock = async (url) => {
  const u = String(url);
  if (u.indexOf('/admin/cloud/providers') === 0) {
    providerGets += 1;
    if (providersMustFail) return { ok: false, status: 500, json: async () => ({ error: 'boom' }) };
    return { ok: true, status: 200, json: async () => ({ providers: [provider], models: [] }) };
  }
  if (u.indexOf('/admin/model-pools') === 0) {
    return { ok: true, status: 200, json: async () => ({ revision: 1, pools: {} }) };
  }
  return { ok: true, status: 200, json: async () => ({}) };
};
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), {
  window, document: doc, fetch: fetchMock,
  navigator: {clipboard: {writeText: async () => {}}},
  sessionStorage: {getItem: () => null, setItem() {}, removeItem() {}},
  location: {protocol: 'http:', hostname: '127.0.0.1'},
  setTimeout, clearTimeout, console,
});
const drain = async () => { for (let i = 0; i < 200; i++) await Promise.resolve(); };
(async () => {
  assert.ok(window.renderCloud, 'renderCloud must expose');
  window.renderCloud();
  await drain();
  assert.equal(providersMustFail, false);

  // 打开策展面板（点击委托 → provider-models）
  const btn = el('pmBtn');
  btn.attrs = { 'data-action': 'provider-models', 'data-provider': 'lab-a' };
  const target = el('pmTarget');
  target.closest = (sel) => (sel.indexOf('data-action') >= 0 ? btn : null);
  const rootList = els['tab-cloud']._lis.click;
  rootList({ target });
  await drain();
  const host = els['cpModelPanel'];
  const opened = { hidden: host.hidden, html: host.innerHTML };

  // 下一次刷新失败：旧面板不得继续可写
  providersMustFail = true;
  window.renderCloud();
  await drain();
  const failed = { hidden: host.hidden, html: host.innerHTML };

  // 恢复后可重新展开
  providersMustFail = false;
  window.renderCloud();
  await drain();
  rootList({ target });
  await drain();
  const reopened = { hidden: host.hidden, html: host.innerHTML };

  console.log(JSON.stringify({opened, failed, reopened, providerGets}));
})().catch(e => { console.error(e && e.stack || e); process.exitCode = 1; });
"""


def _run(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest = None
        raise RuntimeError("node not available")
    harness = tmp_path / "cloud_stale_harness.js"
    harness.write_text(_HARNESS, encoding="utf-8")
    proc = subprocess.run([node, str(harness), str(CLOUD_JS)], capture_output=True, timeout=60)
    if proc.returncode != 0:
        raise AssertionError(f"harness failed rc={proc.returncode}\n{proc.stderr.decode()[-2000:]}")
    return json.loads(proc.stdout.decode())


def test_provider_refresh_failure_retracts_stale_curation_panel(tmp_path):
    out = _run(tmp_path)
    assert out["opened"]["hidden"] is False, "panel must open for the fixture: %r" % (out["opened"],)
    assert "cpm" in out["opened"]["html"], out["opened"]["html"][:200]
    assert out["failed"]["hidden"] is True, "stale panel must be retracted after failed refresh: %r" % (out["failed"],)
    assert out["failed"]["html"] == "", "stale panel content must not stay actionable: %r" % (out["failed"],)
    assert out["reopened"]["hidden"] is False, "panel must reopen after a successful refresh: %r" % (out["reopened"],)
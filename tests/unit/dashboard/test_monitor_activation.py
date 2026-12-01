"""Exercise shipped monitor renderers with a controlled response order, without GPU."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

MONITOR_JS = Path(__file__).resolve().parents[3] / "inferfabric/dashboard/js/monitor.js"
HARNESS = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const scenario = process.argv[3];
const callbacks = {};
const requests = [];
const drawings = {};
let powerDraws = 0;
let active = null;
let models = [];
let modelEntries = [];
const els = Object.fromEntries(['monPowerCost', 'monPowerMeta', 'monPowerEmpty',
  'monKpis', 'monKpiModel', 'confirmModal', 'claimPattern', 'claimTitle',
  'claimSample'].map(id => [id, {innerHTML: '', textContent: '', style: {}}]));
const docHandlers = {click: []};
const document = {
  getElementById: id => els[id] || null,
  querySelectorAll: () => [],
  addEventListener: (t, fn) => { (docHandlers[t] = docHandlers[t] || []).push(fn); },
};
const toasts = [];
const window = {
  UI: { skeleton: el => { el.innerHTML = 'loading'; }, fmtNum: String,
        toast: (msg, kind) => toasts.push({msg, kind}) },
  CustomEvent: class { constructor(t, o) { this.type = t; this.detail = o && o.detail; } },
  IFCharts: {
    create: id => id,
    update: (id, opts) => {
      if (id === 'monPowerChart') powerDraws += 1;
      drawings[id] = opts.series?.[0]?.data || [];
    },
  },
  tabRenderers: {},
  store: {
    get: field => field === 'active_services' ? models
      : (field === 'models' ? modelEntries : undefined),
    on: (event, cb) => { callbacks[event] = cb; },
    isGroupActive: key => key === active,
  },
};
const fetch = url => new Promise((resolve, reject) => requests.push({url, resolve, reject}));
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), {window, document, fetch, console});
const tick = () => new Promise(resolve => setImmediate(resolve));
async function run() {
  if (scenario === 'usage-no-poll') {
    // D 期终审 I3：旧卡退役后 monitor.js 不得再为用量页取数/轮询
    active = 'tab-monitor.usage';
    callbacks.tab_active();
    callbacks.sync_meta();
    callbacks.sync_meta();
    await tick();
    return {
      powerCalls: requests.filter(r => r.url.indexOf('/api/device_power?') === 0).length,
      agentCalls: requests.filter(r => r.url.indexOf('/api/agent-stats?') === 0).length,
      latencyCalls: requests.filter(r => r.url.indexOf('/api/latency') === 0).length,
      tokenCalls: requests.filter(r => r.url.indexOf('/api/token_stats') === 0).length,
    };
  }
  if (scenario === 'claim-no-sample-reject' || scenario === 'claim-no-sample-empty') {
    active = 'tab-monitor.usage';
    const btn = { hasAttribute: k => k === 'data-claim', getAttribute: () => 'unknown',
                  // F3 后 data-del 委托已撤（Agent 卡渲染退役），选择器收窄为
                  // '[data-claim], [data-claim-ua]'——桩按 data-claim 语义命中
                  closest: (sel) => String(sel).indexOf('data-claim') >= 0 ? btn : null };
    for (const fn of docHandlers.click || []) {
      fn({ target: btn, preventDefault() {} });
    }
    const pending = requests.find(r => r.url.indexOf('/api/agent-stats?') === 0);
    if (scenario === 'claim-no-sample-reject') pending.reject(new Error('boom'));
    else pending.resolve({ ok: true, json: async () => ({ unassigned: [], totals: [] }) });
    for (let i = 0; i < 8; i++) await tick();
    return { modal: els.confirmModal.style.display || '',
             pattern: (els.claimPattern.value || ''),
             toasts: toasts.slice() };
  }
  if (scenario === 'kpi-effective-name') {
    // 能力包托管模型：KPI 卡头须显示有效路由名（served_name），不加 pack- 前缀
    active = 'tab-monitor.kpis';
    modelEntries = [{name: 'pack-llm-bge-m3-1-0-0', served_name: 'bge-m3', type: 'llama_cpp'}];
    models = ['pack-llm-bge-m3-1-0-0'];
    callbacks.tab_active();
    await tick();
    const pending = requests.find(r => r.url.indexOf('/api/engine_metrics') === 0);
    if (pending) pending.resolve({ok: true, json: async () => ({})});
    await tick();
    return { label: els.monKpiModel.textContent };
  }
  active = 'tab-monitor.kpis';
  models = ['model-a']; callbacks.tab_active();
  models = ['model-b']; callbacks.sync_meta();
  const a = requests[0], b = requests[1];
  if (scenario === 'stale-kpi-error') a.reject(new Error('synthetic failure'));
  else a.resolve({ok: true, json: async () => ({kv_cache_usage_perc: 17})});
  await tick();
  const bPending = els.monKpis.innerHTML;
  callbacks.sync_meta();
  b.resolve({ok: true, json: async () => ({kv_cache_usage_perc: 42})});
  await tick();
  return {urls: requests.map(r => r.url), bPending, kpis: els.monKpis.innerHTML,
    label: els.monKpiModel.textContent};
}
run().then(out => console.log(JSON.stringify(out))).catch(e => {
  console.error(e); process.exitCode = 1;
});
"""


@pytest.fixture
def monitor(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    harness = tmp_path / "monitor-activation.js"
    harness.write_text(HARNESS, encoding="utf-8")

    def run(scenario):
        p = subprocess.run([node, str(harness), str(MONITOR_JS), scenario],
                           capture_output=True, text=True, timeout=10)
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout)

    return run


def test_kpi_label_uses_effective_served_name(monitor):
    """KPI 卡头显示有效模型名（bge-m3），不显示 pack- 内部名。"""
    out = monitor('kpi-effective-name')
    assert out["label"] == 'bge-m3', out["label"]
    assert not out["label"].startswith('pack-')


def test_usage_tab_no_legacy_polling(monitor):
    """I3：usage 页由 usage.js 驱动（一个窗口 /api/monitor-report +
    /api/device_power），monitor.js 旧卡函数不得在 tab 激活或 3s
    sync_meta 时取数（旧 DOM 已退役，纯浪费网络）。"""
    out = monitor("usage-no-poll")
    assert out["powerCalls"] == 0, out
    assert out["agentCalls"] == 0, out
    assert out["latencyCalls"] == 0, out
    assert out["tokenCalls"] == 0, out


@pytest.mark.parametrize("scenario", ["claim-no-sample-reject", "claim-no-sample-empty"])
def test_claim_without_real_sample_never_opens_match_all(monitor, scenario):
    """I3/Important：按需取数失败或无未识别样本时不得开认领弹窗——
    空样本会让 pattern 预填 `.*`（命中一切 UA），保存即 match-all 规则。"""
    out = monitor(scenario)
    assert out["modal"] != "block", out
    assert out["pattern"] != ".*", out
    assert out["toasts"] and out["toasts"][-1]["kind"] == "error", out


@pytest.mark.parametrize("scenario", ["stale-kpi-error", "stale-kpi-success"])
def test_stale_engine_response_does_not_end_new_models_request(monitor, scenario):
    out = monitor(scenario)
    assert out["bPending"] == "loading"
    assert out["urls"] == ["/api/engine_metrics?model=model-a", "/api/engine_metrics?model=model-b"]
    assert out["label"] == "model-b" and "42.0%" in out["kpis"]

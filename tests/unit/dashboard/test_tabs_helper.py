"""UITabs 页内 Tab 助手（P1a Task 1）：aria 结构 / 键盘导航 / 持久化 / 重建恢复。

需求：docs/superpowers/plans/2026-11-30-dashboard-p1a-tabs.md Task 1。
- render：role=tablist/tab/tabpanel idref 关联、aria-selected 唯一、roving tabindex；
- bind：click/Enter/Space 选中，Arrow/Home/End 移动即选中且 focus 跟随，
  重复选择不触发回调（零网络的前提：事件面不发额外动作）；
- read/write：localStorage try/catch（存储禁用不致命）；
- apply：重建后按 active 恢复 aria-selected/tabindex/panel hidden。
"""

import json
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[3]
UI_JS = ROOT / "inferfabric" / "dashboard" / "js" / "ui.js"

_HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));

/* ── 假元素：UITabs 只需 attrs/角色查询/焦点计数/hidden ── */
function fakeEl(tag, attrs) {
  const classes = new Set(String((attrs && attrs.class) || '').split(/\s+/).filter(Boolean));
  return {
    tag, attrs: Object.assign({}, attrs), hidden: false, focusCount: 0,
    classList: {
      add: (...cs) => cs.forEach((c) => classes.add(c)),
      remove: (...cs) => cs.forEach((c) => classes.delete(c)),
      toggle: (c, on = !classes.has(c)) => { if (on) classes.add(c); else classes.delete(c); },
      contains: (c) => classes.has(c),
    },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return (k in this.attrs) ? this.attrs[k] : null; },
    focus() { this.focusCount++; },
    contains() { return true; },
  };
}
function fakeContainer(tabs, panels) {
  return {
    _lis: {},
    addEventListener(t, f) { this._lis[t] = f; },
    querySelectorAll(sel) {
      if (sel === '[role="tab"]') return tabs;
      if (sel === '[role="tabpanel"]') return panels;
      return [];
    },
  };
}
const storageData = input.storageData || {};
const storeCalls = { set: [], getErr: false };
const localStorageStub = {
  getItem(k) { if (input.storageThrows) { storeCalls.getErr = true; throw new Error('denied'); } return (k in storageData) ? storageData[k] : null; },
  setItem(k, v) { if (input.storageThrows) { storeCalls.set.push([k, 'THROW']); return; } storeCalls.set.push([k, v]); storageData[k] = String(v); },
};

const window = {};
const document = { getElementById: () => null, addEventListener() {}, removeEventListener() {} };
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), {
  window, document, localStorage: localStorageStub,
  setTimeout, clearTimeout, console,
});

const out = { case: input.case };
const T = window.UITabs;

if (input.case === 'render') {
  out.html = T.render('modelsTabs', '模型分类', input.tabs, input.active, 'mp');
} else if (input.case === 'resolve') {
  out.got = T.resolve(input.tabs, input.wanted);
} else if (input.case === 'storage') {
  T.write('k1', 'v1');
  out.readBack = T.read('k1');
  out.readMissing = T.read('nope');
  out.storeCalls = storeCalls;
} else if (input.case === 'storage_throws') {
  out.readThrow = T.read('k1');
  T.write('k2', 'v2');
  out.storeCalls = storeCalls;
} else if (input.case === 'bind_keyboard') {
  const tabs = ['a', 'b', 'c'].map(id => fakeEl('button', { 'data-tab-id': id, role: 'tab' }));
  const panels = ['a', 'b', 'c'].map(id => fakeEl('div', { role: 'tabpanel', 'data-tab-id': id }));
  const c = fakeContainer(tabs, panels);
  const picks = [];
  const api = T.bind(c, { storageKey: 'iff_t', tabs: [{id:'a'},{id:'b'},{id:'c'}], active: 'a',
    onPick: (id) => picks.push(id) });
  const kd = c._lis.keydown;
  assert.ok(kd, 'bind must register keydown');
  function press(key, idx) { kd({ key, target: tabs[idx], preventDefault() {} }); }
  press('ArrowRight', 0);
  press('ArrowRight', 1);
  press('End', 1);
  press('ArrowRight', 2);          // 末位不绕回
  press('Home', 2);
  press('ArrowLeft', 0);           // 首位不绕回
  out.activeSeq = picks;
  out.focusOrder = ['a','b','c'].map((id,i)=>({id, focusCount: tabs[i].focusCount}));
  out.finalActive = api.active();
  out.aria = tabs.map(t => ({id: t.attrs['data-tab-id'], selected: t.attrs['aria-selected'], tabindex: t.attrs.tabindex}));
  out.panelsHidden = panels.map(p => p.hidden);
  out.wrote = storeCalls.set.filter(([k]) => k === 'iff_t');
} else if (input.case === 'bind_click') {
  const tabs = ['a', 'b'].map((id, i) => fakeEl('button', { 'data-tab-id': id, role: 'tab',
    class: i === 0 ? 'pg-tab on' : 'pg-tab' }));
  const panels = ['a', 'b'].map(id => fakeEl('div', { role: 'tabpanel', 'data-tab-id': id }));
  const c = fakeContainer(tabs, panels);
  const picks = [];
  T.bind(c, { storageKey: 'iff_t', tabs: [{id:'a'},{id:'b'}], active: 'a', onPick: id => picks.push(id) });
  const clk = c._lis.click;
  assert.ok(clk, 'bind must register click');
  clk({ target: tabs[0] });        // 点当前：无回调
  clk({ target: tabs[1] });        // 点其他：一次
  clk({ target: tabs[1] });        // 再点同一位：仍一次
  clk({ target: { getAttribute: () => null } });  // 空白区：忽略
  out.picks = picks;
  out.aria = tabs.map(t => ({id: t.attrs['data-tab-id'], selected: t.attrs['aria-selected']}));
  out.onCls = tabs.map(t => t.classList.contains('on'));
} else if (input.case === 'bind_click_badge') {
  // 终审 I1：tab 按钮内 badge span 是真实点击热区 —— 委托必须爬 DOM
  const tabs = ['a', 'b'].map(id => fakeEl('button', { 'data-tab-id': id, role: 'tab' }));
  const panels = ['a', 'b'].map(id => fakeEl('div', { role: 'tabpanel', 'data-tab-id': id }));
  const c = fakeContainer(tabs, panels);
  const picks = [];
  T.bind(c, { storageKey: 'iff_t', tabs: [{id:'a'},{id:'b'}], active: 'a', onPick: id => picks.push(id) });
  const clk = c._lis.click;
  // badge 子元素：自身无 data-tab-id，closest 爬到所属 tab 按钮
  const badge = { closest: (s) => (s === '[data-tab-id]' ? tabs[1] : null),
                  getAttribute: () => null };
  clk({ target: badge });
  // 真空白区：closest 与 getAttribute 都落空 → 忽略
  clk({ target: { closest: () => null, getAttribute: () => null } });
  out.picks = picks;
  out.aria = tabs.map(t => ({id: t.attrs['data-tab-id'], selected: t.attrs['aria-selected']}));
} else if (input.case === 'bind_filter') {
  // 终审 M1（chips bind 复用）：filter 允许名单 —— 外来 data-tab-id（如
  // 祖先 #infCloudGroup="cloud"）不得触发选中
  const tabs = ['a', 'b', 'c'].map(id => fakeEl('button', { 'data-tab-id': id, role: 'tab' }));
  const panels = ['a', 'b', 'c'].map(id => fakeEl('div', { role: 'tabpanel', 'data-tab-id': id }));
  const c = fakeContainer(tabs, panels);
  const picks = [];
  T.bind(c, { storageKey: 'iff_f', tabs: [{id:'a'},{id:'b'}], active: 'a',
    filter: (id) => id === 'a' || id === 'b', onPick: id => picks.push(id) });
  const clk = c._lis.click;
  clk({ target: tabs[2] });   // 外来 id c：过滤
  clk({ target: tabs[1] });   // 合法 b：选中
  out.picks = picks;
  out.wrote = storeCalls.set.filter(([k]) => k === 'iff_f');
  out.aria = tabs.map(t => ({id: t.attrs['data-tab-id'], selected: t.attrs['aria-selected']}));
} else if (input.case === 'apply_restore') {
  const tabs = ['a', 'b'].map(id => fakeEl('button', { 'data-tab-id': id, role: 'tab',
    'aria-selected': id === 'a' ? 'true' : 'false', tabindex: id === 'a' ? '0' : '-1',
    class: id === 'a' ? 'pg-tab on' : 'pg-tab' }));
  const panels = ['a', 'b'].map(id => fakeEl('div', { role: 'tabpanel', 'data-tab-id': id }));
  const c = fakeContainer(tabs, panels);
  T.apply(c, 'b');
  out.aria = tabs.map(t => ({id: t.attrs['data-tab-id'], selected: t.attrs['aria-selected'], tabindex: t.attrs.tabindex}));
  out.panelsHidden = panels.map(p => p.hidden);
  out.onCls = tabs.map(t => t.classList.contains('on'));
} else {
  throw new Error('unknown case: ' + input.case);
}
console.log(JSON.stringify(out));
"""


@pytest.fixture
def run_tabs(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    harness = tmp_path / "tabs_harness.js"
    harness.write_text(_HARNESS, encoding="utf-8")

    def run(case, **kw):
        payload = {"case": case}
        payload.update(kw)
        proc = subprocess.run(
            [node, str(harness), str(UI_JS)],
            input=json.dumps(payload),
            capture_output=True, text=True, timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    return run


class TestRender:
    def test_aria_structure(self, run_tabs):
        out = run_tabs("render", tabs=[
            {"id": "ninfer", "label": "NInfer"},
            {"id": "vllm", "label": "vLLM", "badge": 3},
        ], active="vllm")
        html = out["html"]
        assert 'id="modelsTabs"' in html
        assert 'role="tablist"' in html
        assert 'aria-label="模型分类"' in html
        # 两个 tab，id/controls 关联
        assert 'id="mp-tab-ninfer"' in html and 'aria-controls="mp-panel-ninfer"' in html
        assert 'id="mp-tab-vllm"' in html and 'aria-controls="mp-panel-vllm"' in html
        # aria-selected 唯一 true；roving tabindex
        assert html.count('aria-selected="true"') == 1
        assert 'aria-selected="true" tabindex="0"' in html
        assert 'aria-selected="false" tabindex="-1"' in html
        # badge 渲染
        assert 'pg-tab-badge">3<' in html


class TestResolve:
    def test_stored_hit(self, run_tabs):
        assert run_tabs("resolve", tabs=[{"id": "a"}, {"id": "b"}], wanted="b")["got"] == "b"

    def test_stored_missing_falls_back_to_first(self, run_tabs):
        assert run_tabs("resolve", tabs=[{"id": "a"}, {"id": "b"}], wanted="zz")["got"] == "a"

    def test_no_wanted_uses_first(self, run_tabs):
        assert run_tabs("resolve", tabs=[{"id": "a"}], wanted=None)["got"] == "a"

    def test_empty_tabs_give_null(self, run_tabs):
        assert run_tabs("resolve", tabs=[], wanted="a")["got"] is None


class TestStorage:
    def test_round_trip(self, run_tabs):
        out = run_tabs("storage")
        assert out["readBack"] == "v1"
        assert out["readMissing"] is None
        assert ["k1", "v1"] in out["storeCalls"]["set"]

    def test_storage_disabled_is_silent(self, run_tabs):
        out = run_tabs("storage_throws", storageThrows=True)
        assert out["readThrow"] is None
        # 写失败静默（不抛出到页面）
        assert out["storeCalls"]["set"] == [["k2", "THROW"]]


class TestBindKeyboard:
    def test_arrow_home_end_with_focus_and_no_wrap(self, run_tabs):
        out = run_tabs("bind_keyboard")
        # 右右 → c；End 在 b → c；末位右 = 不变；Home → a；首位左 = 不变
        assert out["activeSeq"] == ["b", "c", "a"]
        assert out["finalActive"] == "a"
        # 焦点跟随选中移动
        focus = {f["id"]: f["focusCount"] for f in out["focusOrder"]}
        assert focus["b"] == 1 and focus["c"] == 1 and focus["a"] == 1
        # 终态 aria/tabindex 与面板显隐一致
        aria = {t["id"]: t for t in out["aria"]}
        assert aria["a"]["selected"] == "true" and aria["a"]["tabindex"] == "0"
        assert aria["b"]["selected"] == "false" and aria["c"]["tabindex"] == "-1"
        assert out["panelsHidden"] == [False, True, True]
        # 每次变化持久化
        assert [v for _, v in out["wrote"]] == ["b", "c", "a"]


class TestBindClick:
    def test_click_idempotent(self, run_tabs):
        out = run_tabs("bind_click")
        assert out["picks"] == ["b"]
        aria = {t["id"]: t["selected"] for t in out["aria"]}
        assert aria == {"a": "false", "b": "true"}

    def test_click_moves_visual_highlight(self, run_tabs):
        """生产实证（7.12.34 截图）：apply 只翻 aria/hidden 不动 .on ——
        高亮永久停在初始选中 tab，与已切内容分离。"""
        out = run_tabs("bind_click")
        assert out["onCls"] == [False, True], "可视高亮必须跟随选择"

    def test_click_on_badge_child_targets_tab(self, run_tabs):
        """终审 I1：点 badge span 不丢击 —— 委托爬 closest('[data-tab-id]')。"""
        out = run_tabs("bind_click_badge")
        assert out["picks"] == ["b"], "badge 子元素点击必须命中所属 tab"
        aria = {t["id"]: t["selected"] for t in out["aria"]}
        assert aria == {"a": "false", "b": "true"}


class TestBindFilter:
    def test_filter_blocks_foreign_tab_ids(self, run_tabs):
        """终审 M1 基建：filter 允许名单挡外来 data-tab-id（chips 复用 bind 的前提）。"""
        out = run_tabs("bind_filter")
        assert out["picks"] == ["b"], "外来 id 必须被 filter 拦下"
        assert out["wrote"] == [["iff_f", "b"]], "被过滤的 id 不落存储"
        aria = {t["id"]: t["selected"] for t in out["aria"]}
        assert aria == {"a": "false", "b": "true", "c": "false"}


class TestApplyRestore:
    def test_apply_flips_selection_and_panels(self, run_tabs):
        out = run_tabs("apply_restore")
        aria = {t["id"]: t for t in out["aria"]}
        assert aria["b"]["selected"] == "true" and aria["b"]["tabindex"] == "0"
        assert aria["a"]["selected"] == "false" and aria["a"]["tabindex"] == "-1"
        assert out["panelsHidden"] == [True, False]
        assert out["onCls"] == [False, True], "apply 也必须翻转可视高亮 .on"

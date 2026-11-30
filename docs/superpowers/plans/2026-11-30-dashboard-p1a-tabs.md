# P1a 实施计划：模型页引擎/厂商 Tab + 路由页池名 Tab

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans（本会话内联执行）。步骤用 checkbox 追踪。

**Goal:** 模型页与路由页从纵向长列表改为页内 Tab 聚类：一次只展示一个分类，选中态/焦点在轮询重建中保持，切分类零网络写请求。

**Architecture:** 纯前端展示层。一个共用 Tab 助手（`ui.js`：aria 标记 + 键盘导航 + localStorage 持久化 + 重建恢复），两个页面各自把已有分组挂进 Tab 面板。六区路由/轮询/签名机制不变；数据源不变；PR-14 转发核心零改动。

**Tech Stack:** 无依赖（原生 details 之外的自定义 Tab 用 button+role=tab）；既有 node-vm 单测与 `dashboard_readability.cjs` 风格的真实浏览器门禁。

**Spec:** [需求与验收矩阵](./2026-11-29-ux-polish-requirements.md)（P1a 行；含 Linux 回执 N4 键盘契约）；进度 [specs/dashboard-polish/STATUS.md](../../specs/dashboard-polish/STATUS.md)。

## Global Constraints

- 六区导航与 hash 路由（`ifRouter`）不变；页内 Tab 只作展示态，不进 URL（与 `iff_view` 语义分离）。
- Tab 持久化键：`iff_models_tab`（引擎名或 `cloud`）、`iff_routing_pool`（池名）、`iff_cloud_provider`（厂商名）；非法/消失的键回退到确定存在的第一个分类；分类消失时不得抛错。
- 切 Tab 零网络请求（读/写都不发）；轮询重建后恢复选中态与焦点；不在签名机制里加 Tab 状态。
- aria：`role=tablist/tab/tabpanel`，`aria-selected`、`aria-controls`/`id` 关联；方向键左右、Home/End；焦点留在 Tab 上。
- 既有契约不动：池编辑草稿/内联会话、卡片/链路树视图切换（`mp-view-seg`）、零闪烁签名、`cpm-toggle` 守卫、单主色纪律。
- 版本：7.12.28（patch 自升，README 版本行）。
- 门禁：受影响的 unit 全绿 + 全量 unit+integration；新浏览器门禁 `tests/interactive/dashboard_tabs_p1a.cjs` 修前 RED；双主题 × 4 视口。
- 双端：Linux 同 SHA 验收（targeted + 全量对 B1 基线 + 几何/Tab 门禁）后才合并；合并后不部署、不重启，直到 P1b 前评估（本轮部署窗口另行裁决）。

## Review Focus

1. 模型无 `type`（老注册表行）→ 归入 `other`（标「其他」），不得消失或崩溃。
2. 存储的 Tab 值在分类消失后（模型下线/池删除）→ 回退第一个存在分类，且不写回坏值覆盖用户此前选择（回退值可写回）。
3. 池/引擎列表在轮询中变化（新增/删除）→ Tab 栏重建，选中态合法则保留。
4. 云端厂商只有一个时不出无意义的厂商 chips；本地引擎全空但云端有模型时 Tab 只有「云端」。
5. 路由页卡片视图隐藏未选中池卡时，其内联编辑会话（`_inline`）与 diff 预览条必须随选中池恢复，且不丢 `work` 基底。

---

### Task 1: Tab 助手（ui.js）+ 单测

**Files:**
- Modify: `inferfabric/dashboard/js/ui.js`
- Modify: `inferfabric/dashboard/fragments/style.css`（`.pg-tabs` 样式）
- Test: `tests/unit/dashboard/test_tabs_helper.py`（node-vm harness，参照 test_cloud_models_page.py 结构）

**Interfaces:**
- Produces:
  - `window.UITabs.render(tablistId, label, tabs, active, idPrefix) -> html`：`tabs=[{id,label,title?,badge?}]`；输出 `role=tablist`，每 tab `<button role="tab" id="<prefix>-tab-<id>" aria-controls="<prefix>-panel-<id>" aria-selected="true|false" tabindex="0|-1" data-tab-id=...>`；`badge` 渲染为 `<span class="pg-tab-badge">`。
  - `window.UITabs.bind(container, {onPick(id), onChange(id)})`：click/Enter/Space 选中；ArrowLeft/Right/Home/End 键盘导航（roving tabindex，移动即选中并 focus）；`onChange` 仅在 id 变化时触发。
  - `window.UITabs.read(key)` / `UITabs.write(key, id)`：localStorage 读/写（try/catch，写失败静默）。
  - `window.UITabs.apply(container, activeId)`：按 `data-tab-id` 翻转 `aria-selected`/`tabindex` 与 `[role=tabpanel]` 的 `hidden`。
  - `window.UITabs.resolve(tabs, wanted)`：`tabs` 含 `stored` 则用之，否则第一个 `tabs[0].id`；`tabs` 空 → `null`。
- CSS：`.pg-tabs`（沿用 `.mp-view-seg` 视觉：surface-2 胶囊行、radius 8、选中 `.on`=accent/accent-ink、focus-visible 外框）、`.pg-panel[hidden]{display:none}`、`.pg-tab-badge`（ink-3 计数）。

- [ ] **Step 1: 写失败测试**（vm harness）：render 输出 aria 结构（tablist/tab/tabpanel 计数、aria-selected 唯一 true、tabindex roving）；resolve 的存储命中/非法回退/空集；bind 的键盘序（右→下一位、End→末位、Home→首位、change 只在变化时触发、不产生重复 onPick）；apply 翻转选中与 panel hidden。
- [ ] **Step 2:** 运行确认 RED（`window.UITabs` 未定义/断言失败）。
- [ ] **Step 3:** 在 ui.js 实现 `UITabs`（icon/esc 复用本文件 escHtml；无新依赖）+ style.css `.pg-*`。
- [ ] **Step 4:** 测试转绿。
- [ ] **Step 5: 提交** `feat(dashboard): 页内 Tab 助手（aria/键盘/持久化）`。

### Task 2: 模型页引擎/厂商 Tab

**Files:**
- Modify: `inferfabric/dashboard/js/inference.js`（Tab 装配 + 组重排 + 选中恢复）
- Modify: `inferfabric/dashboard/js/cloud.js`（云端面板内厂商 chips：单厂商不出 chips；选中厂商持久化 `iff_cloud_provider`）
- Modify: `inferfabric/dashboard/fragments/models.html`（Tab 容器 `<div class="pg-tabs" id="modelsTabs">` 置于 `tab-inference` 内四组之上；云端组面板容器）
- Modify: `inferfabric/dashboard/fragments/style.css`
- Test: `tests/unit/dashboard/test_models_page_tabs.py`

**Interfaces:**
- Consumes: Task 1 的 `UITabs.*`；`store.get('models')` 行含 `mode`/`type`；`store.isGroupActive('tab-inference')`。
- Produces: `#modelsTabs`（引擎 tab id = type 原值或 `other`；`cloud`）；引擎 tab 面板内仍用现有 `.inf-card-grid` 承载该引擎全部模型卡（排序：运行中 → 休眠 → 停止 → 其余；角色以既有 badge 显示）；云端 tab 面板 = 现有 `#cloudModelsList`（其内厂商 chips 行 `#cloudProvChips`，单厂商隐藏；选中厂商控制 `.cp-cloud-grp` 显隐，写入 `iff_cloud_provider`）。
- 默认选中（开工回执裁决 1）：候选 = 固定引擎序 `ninfer → vllm → sglang → llama_cpp → ollama → comfyui → tts → asr`（未知引擎按字母序排在后）中**第一个含运行/休眠模型的引擎**；无运行/休眠 → 第一个存在引擎；再否则 `cloud`（若有厂商）。多引擎同时活跃时按此序取首个，无歧义。Tab 切换不写 `store`，不触发渲染器取数。

- [ ] **Step 1:** vm harness 失败用例：Tab 按引擎分组且含 cloud；未知 type → other；默认选运行中引擎；选中持久化读回；分类消失回退；厂商 chips 单厂商隐藏；Tab 切换零 fetch。
- [ ] **Step 2:** RED 确认。
- [ ] **Step 3:** 实现（inference.js `renderInference` 末尾装配 Tab；组 DOM 复用现有 section，按 `data-engine` 分配面板；cloud.js `cloudRenderModels` 增 chips）。
- [ ] **Step 4:** 转绿 + `test_cloud_models_page.py` / `test_model_pools_panel.py` 不回退。
- [ ] **Step 5: 提交** `feat(dashboard): 模型页引擎/厂商页内 Tab`。

### Task 3: 路由页池名 Tab

**Files:**
- Modify: `inferfabric/dashboard/js/model-pools.js`（cardsHtml → Tab 装配；`_viewMode==='cards'` 时生效；tree 视图 Tab 栏隐藏）
- Modify: `inferfabric/dashboard/fragments/style.css`
- Test: `tests/unit/dashboard/test_model_pools_tabs.py`

**Interfaces:**
- Consumes: `UITabs.*`；`_ROLE_ORDER` + 动态池；`_POOLS_BODY`/def/st/rt。
- Produces：卡片视图内 `.mp-cards` 之前插入 `#routingTabs`（tab id = 池名；label `fabric-<名>`；未配置池带 `未配置` badge）；每池卡包 `<div class="pg-panel" id="mppanel-<pool>" role="tabpanel">`；选中池唯一可见；`iff_routing_pool` 持久化；默认 = 首个启用且有候选的池，否则首个存在池。结构签名排除 Tab 态；重建后 `UITabs.apply` 恢复。`_inline` 会话锚点卡在未选中池时自动切到该池（恢复操作上下文）。

- [ ] **Step 1:** 失败用例：Tab 与池一一对应（含未配置 badge）；选中池唯一可见；持久化/回退；池增删后 Tab 重建不崩；内联会话锚点切换池；切 Tab 零 fetch。
- [ ] **Step 2:** RED 确认。
- [ ] **Step 3:** 实现（cardsHtml 返回 tablist+panels；tree 视图维持全量）。
- [ ] **Step 4:** 转绿 + 既有面板用例不回退。
- [ ] **Step 5: 提交** `feat(dashboard): 路由页池名页内 Tab`。

### Task 4: 浏览器门禁 `tests/interactive/dashboard_tabs_p1a.cjs`

**Files:**
- Create: `tests/interactive/dashboard_tabs_p1a.cjs`（复用 readability 门禁的拦截式 harness；样本含 3 引擎 × 多模式、3 池（1 未配置）、2 厂商）

**Interfaces:** 与 `dashboard_readability.cjs` 相同（env：IFF_PLAYWRIGHT_MODULE/IFF_CHROMIUM_BIN/IFF_CHROMIUM_ARGS/PYTHON；零外网零写）。

- [ ] **Step 1:** 修前先跑（对无 Tab 的合并树）确认 RED。
- [ ] **Step 2:** 门禁项（开工回执裁决 2：每组合新建 browser context——隔离 localStorage；持久化断言分两步：先验默认选中，再验跨刷新读回）：模型页默认选中运行中引擎；键盘 ArrowRight/Home 切 Tab 且 focus 跟随；选中持久化跨刷新；池增删后回退；切 Tab 期间 `fetch` 计数不变（零取数）且 POST=0；轮询重建后选中态/焦点保持；aria 属性链路（tab↔panel idref、唯一 aria-selected）；390px 下 Tab 行可横滚且面板不横滚。
- [ ] **Step 3:** 8 组合（4 视口 × 双主题）PASS。RED 证据由 Mac 端在修复前合并树跑一次并附日志（开工回执裁决 3：Linux 只对 ready SHA 做 GREEN + 基线对账）。
- [ ] **Step 4: 提交** `test(dashboard): 页内 Tab 浏览器门禁（P1a）`。

### Task 5: 版本/文档/门禁收尾

**Files:**
- Modify: `inferfabric/__init__.py`（7.12.28）、`README.md` 版本行、`specs/dashboard-polish/STATUS.md`（P1a 状态）、`docs/superpowers/plans/2026-11-29-ux-polish-requirements.md`（P1a 完成引用）

- [ ] **Step 1:** 全量 `tests/unit/ + tests/integration/`（Mac 目标 3254+新增全绿；不注入 IFF_STATE_DIR）。
- [ ] **Step 2:** README 版本行 + STATUS + 文档回链；dashboard 目录测试 + 两个门禁各跑一遍。
- [ ] **Step 3: 提交** `chore(release): 7.12.28` + 推送 → PR 转 ready → Linux 同 SHA 验收请求（沿用 B1 基线规则）。
- [ ] **Step 4:** 验收 PASS 后合并；部署与否单独裁决（P1 阶段默认不打 tag 不部署）。

## Self-Review 记录

- Spec 覆盖：P1a（模型引擎/厂商 Tab、路由池 Tab、键盘/aria、持久化/回退、零写请求、重建恢复）→ Task 1–4 全覆盖；P1b/P1c/P2 不在本计划。
- 步骤粒度：每步一个动作；测试用例给出断言名级细节。
- 类型一致：UITabs 五接口在 Task 1 定义，Task 2/3 只消费。
- Review Focus 五项均分配到任务：1/2/3 → Task 2/3 单测 + Task 4 门禁；4 → Task 2 单测；5 → Task 3 单测。

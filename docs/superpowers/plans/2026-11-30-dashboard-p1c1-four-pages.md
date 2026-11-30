# P1c-1：四页布局断裂修复 — 实施计划

> 执行方式：inline（executing-plans）。计划做完思考，逐步 RED→GREEN，ledger 记账。
> 需求源：`docs/superpowers/plans/2026-11-29-ux-polish-requirements.md` P1c「四页布局断裂修复」子条（用户裁决 2026-11-30 并入本线）+ 统一验收。
> 参考：并行会话 `fix/dashboard-polish-p2@5cfd2ef`（未推送；仅 `git show` 对照，不 cherry-pick；其门禁草稿不作发布证据）。对端自述未完工项（390 卡头标题纵排、候选完整值可达性、三卡操作行对齐）在本计划补齐。

## 背景（实测/代码取证）

- **接入页**（connect.js:106/169）：行布局用 `.if-grid`（12 列页面栅格）包裸 div → 两个子元素各落 1/12 窄轨（文本三字一换行）；390px 卡头标题+长说明挤在一行（标题一字一行）。
- **路由/模型池**：`.mp-cards` 固定 2 列（单池视图右半永久空白）；候选卡 `.mp-cands` auto-fit 并排时，长名使 idline 换行 → 同排卡片操作行底边不齐；候选目标名整串截断（provider 段与模型段同权重）。
- **模型页**：引擎面板内 `.inf-group-hdr`（inference.js:350）与 Tab（label+计数 badge）完全重复；部署入口整卡（models.html `col-8`）只装一句话+一按钮；`#monKpis` 无数据时 9 瓦片网格空置（"引擎指标暂不可用"仅一行但整卡视觉重）。
- **状态页**：`.if-telemetry` 是固定 5 轨栅格（base.html 全局壳），能力门控 `display:none` 后空轨露容器底色；`#ovActiveCard` 空态被邻卡等高拉伸（中部大空洞）；异常表（#anomTable）390px 消息列 nowrap → 容器横滚。
- 既有钉：`.if-empty` 全局规则（text-align:center）**保持不动** —— 空态紧凑按页面域限定（对端全局收紧不采用，遵「别全局改变请求工作台」）。

## 设计决策（本计划裁决）

1. **`.if-row` flex 工具类**引入，与 `.if-grid`（页面级栅格）语义分离；接入页行/确认行、设置页密码/动作行、模型页部署行改用它。
2. **面板组标题 JS 层去重**：`renderEngineTabs` 不再输出引擎面板内 `.inf-group-hdr`（Tab 已有 label+badge）；**云端静态头保留**（携带模型总数，Tab 无此信息）——不采用对端的兄弟选择器 CSS（会连带隐藏云端头）。
3. **候选操作行底对齐**：`.mp-cand-card` 改 flex 纵向 + `.mp-cand-ops { margin-top:auto }`（网格行内卡片天然等高 → 操作行底边对齐）；长目标完整值沿用既有「完整目标」details（P0 #103 已建，键盘/触屏可达——门禁钉住）。
4. **候选两段式**：云目标 `provider/model` 拆 provider 段（弱化小字）+ 模型段（主行）；本地/无斜杠原样单段。纯展示拆分，esc 语义不变。
5. **引擎指标紧凑态**：`#monKpis` 空/休眠/不可用三态在模型页卡内以紧凑单行呈现（页面域 CSS），不渲染空 KPI 瓦片。
6. **遥测轨按可见段收缩**：renderRail 每次按 `display:none` 后的可见段数写 `grid-template-columns`；全段隐藏 → 整带隐藏（比空壳诚实）。
7. **异常表窄屏**：≤720px 定表宽，时间/严重度/类别和消息均可按列宽换行；检查真实滚动容器。实测 195 CSS px 需减小单元格横向内边距，不通过隐藏溢出来制造合格结果。
8. **空态紧凑（页面域限定）**：`#tab-connect / #tab-routing / #tab-models / #tab-status` 域内 `.if-empty` 紧凑左对齐；全局 `.if-empty` 与请求工作台不变。
9. **行为保留**：池页签/链路树/行内事务/轮询保焦点（P1a/P1b 门禁回归）；路由语义、API、取数路径零变化。

## Global Constraints

- PR-14 红线三文件零改动；仅 dashboard 展示层；零新运行时依赖；innerHTML 插值全部过 esc/escHtml。
- 版本：patch 自主（本轮 **7.12.32**，当前 main 7.12.31）；**不部署、不打 tag**（用户指示：后面统一合入生产）。
- 保留既有三门禁（workbench/tabs/readability）全绿 + 新增本计划门禁。

## Task 1：接入页行布局 + 窄屏卡头纵排

1. RED（新测试文件 `tests/unit/dashboard/test_dashboard_p1c1_pages.py`，静态/结构断言）：
   - style.css 存在 `.if-row` / `.conn-row` / `.conn-row-label` 规则（flex、wrap、min-width:0）；
   - connect.js 行渲染不再含 `class="if-grid"`（rowFor 与确认行改 conn-row/if-row）；
   - settings.js 密码/动作行不再含 `class="if-grid"`；
   - 390 卡头纵排：`#connStatusCard .if-card-hdr { flex-wrap: wrap }` + `#connStatusCard .if-card-sub` 窄屏整行（媒体查询内 flex-basis 100%）。
2. 实施：style.css 工具类 + 媒体查询；connect.js / settings.js 改类名（含 `conn-row-label` 包裹）。
3. GREEN：新断言 + dashboard 目录全绿。
4. Commit: `feat(dashboard): 接入/设置行布局改 flex 工具类 + 接入卡头窄屏纵排（P1c-1 T1）`

## Task 2：路由池单列全宽 + 候选两段式 + 操作行底对齐

1. RED（同上测试文件）：
   - `.mp-cards { grid-template-columns: 1fr }`（单列，移除 900px 折叠块）；
   - `.mp-cand-card` flex 纵向 + `.mp-cand-ops { margin-top: auto }`；
   - model-pools.js `candTargetHtml()`：含斜杠目标拆 `mp-cand-prov`+`mp-cand-name` 两段、无斜杠单段（节点 harness：给两候选渲染卡片断言两段 span 与底对齐类结构）；
   - `.mp-beam` height 2px + 渐变 `color-mix(accent 55%)`。
2. 实施（JS + CSS）。
3. GREEN + `test_model_pools_tabs.py` / `test_model_pools_panel.py` 回归全绿（池页签/树/行内/保焦契约不变）。
4. Commit: `feat(dashboard): 路由池单列全宽 + 候选两段式/操作行底对齐（P1c-1 T2）`

## Task 3：模型页 — 面板组标题去重 + 部署细行 + 指标紧凑态

1. RED：
   - harness 跑 `renderEngineTabs`（mock UITabs 或载 ui.js）：引擎面板 HTML 不含 `inf-group-hdr`；`#infCloudGroup` 静态头保留（fragment 断言）；
   - models.html：`#infDeployCard` 为 `.if-row.deploy-hint` 细行、保留 `data-action="goto-deploy"` 按钮、不再包 if-card；
   - `#monKpis` 无数据时渲染紧凑标记（如 `mon-kpi-empty` 类）且不含 `mon-kpi-grid`。
2. 实施：inference.js 面板头删除（带注释）；models.html 部署行；monitor.js 空态加紧凑类；style.css `.deploy-hint` 与页面域紧凑规则。
3. GREEN + `test_models_page_tabs.py` 回归（面板结构断言若含 inf-group-hdr 需逐条改写并在 ledger 说明）。
4. Commit: `feat(dashboard): 模型页面板头去重 + 部署细行 + 引擎指标紧凑态（P1c-1 T3）`

## Task 4：状态页 — 遥测轨收缩 + 活跃卡空态 + 异常表换行 + 页面域空态紧凑

1. RED：
   - overview.js renderRail 按可见段写 `grid-template-columns`（harness/结构断言：含 `repeat(` + 可见计数逻辑标记）；全隐 → rail.style.display='none'；
   - `#ovActiveCard` 空态加 `ov-active-empty` 类、加载/有空态移除；CSS `.ov-active-empty { height:auto; align-self:start }`；
   - 异常表 ≤720：`#anomTable .anom-msg { white-space: normal; overflow-wrap: anywhere }`（+ cell 域）；
   - 页面域 `.if-empty` 紧凑规则仅命中四页选择器，全局 `.if-empty` 规则不变（钉住 text-align:center 仍在）。
2. 实施。
3. GREEN + `test_overview*`/`test_requests_panel`/`test_dashboard_f_polish` 回归。
4. Commit: `feat(dashboard): 状态页遥测轨收缩/活跃卡空态/异常表换行 + 页面域空态紧凑（P1c-1 T4）`

## Task 5：门禁 + 版本 + 文档 + 终审 + 双端验收 + 合并

1. 新浏览器门禁 `tests/interactive/dashboard_p1c1_pages.cjs`（4 视口 × 双主题 + 195px 专项）：
   - 接入：行标签宽 ≥160px（390 下非 1/12 窄轨）；卡头标题宽 ≥48 且说明在标题下方独立行；确认按钮矩形可点；
   - 路由：单池卡宽 ≥ 容器 90%；并排候选操作行底边 y 对齐（±1px）；长目标「完整目标」summary 键盘聚焦可展开见完整值；两段式 span 存在；390 无横滚；
   - 模型：引擎面板无 inf-group-hdr、云端头在；部署细行高 ≤60 且按钮可点；KPI 空态高 ≤60；
   - 状态：rail 轨数 = 可见段数、全隐门控下 rail 隐藏；活跃卡空态高 < 邻卡（不被拉伸）；异常表 390 无横滚；
   - 六区 390/195 页面级不横滚（回归钉）。
   RED：对 pre-fix main（5662674）跑门禁 → 失败；修后 8/8 + 195 专项。
2. 版本 7.12.32；README 行；STATUS 行；需求矩阵 P1c-1 ✅ 子条。Mac 全量 + 三门禁回归 + 新门禁。
3. 整分支终审（fresh-context）→ Critical/Important 一轮修复。
4. 用户已授权集中集成：保留本段阶段提交（Mac 矩阵扩为四宽 × 双主题 × 100/200% 等效重排，另测全无能力；dashboard 583/0），与 P1c-2/P2 在同一 sandbox 完成后一起终审并走 Linux 同 SHA 验收。阶段间不改生产检出、不打 tag、不部署。
5. 分支管理：确认实际收编并保留可恢复引用后再清理参考分支 `fix/dashboard-polish-p2`；仅删除确认无独有工作的已合并分支，不动其他检出。

## Review Focus

1. `.if-grid`→`.if-row` 迁移是否遗漏其它行内误用点（全仓 grep 裸 `class="if-grid"` 于 JS 字符串）。
2. 候选两段式拆分对 `.mp-cand-target` 既有 ellipsis/`完整目标` 触发条件（>24 字符）的影响（拆分后 textContent 仍为完整 target）。
3. 面板头删除对 aria/读屏（aria-labelledby 指向 tab）与单引擎/零引擎边界（tabs.length>1 判定）的影响。
4. 遥测轨 inline style 与 720px 媒体查询（2 列）叠加：写死 track 数后媒体查询是否被覆盖（grid-template-columns inline 优先 → 窄屏也可接受按段数收缩或需优先级处理）。
5. 页面域空态紧凑选择器特异性是否误伤请求工作台（#tab-requests 域外）。
6. 异常表消息列换行后行高与 40px 行高契约的交互（消息列可能多行）。

## 验收基线

- Mac 全量基线：3332/0（P1b 合并后）。Linux B1：4 例环境族。
- 门禁基线：workbench/tabs/readability 各 8/8 + workbench 195 专项。
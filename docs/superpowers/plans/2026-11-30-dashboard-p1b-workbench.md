# P1b：请求工作台 + 共用窄屏壳 — 实施计划

> 执行方式：inline（executing-plans）。计划做完思考，逐步 RED→GREEN，ledger 记账。
> 需求源（已裁决）：`docs/superpowers/plans/2026-11-29-ux-polish-requirements.md` P1b 行 + 统一验收。
> Spec 层进度：`specs/dashboard-polish/STATUS.md`。

## 背景与实测基线（2026-11-30，P1a 合并后 main @ 4e5cc66）

P1a 已交付页内 Tab（7.12.29，#105 已合并未部署）。P1b 修请求页与共享壳，实测取证（真实拼装 HTML + 合成响应全拦截 + headless Chromium）：

- **请求页卡头挤压**（`.if-card-hdr` 不折行 + 筛选带挤在同一行）：
  - 1024/768px：标题 `.if-card-title` 实测 **16px 宽 × 96px 高**（逐字竖排），卡头高 105px；
  - 390px：筛选带高 **136px**，卡头 145px。
- **表格横滚**：`.if-table` 全 `nowrap`，7 列自然宽 824px；1024px 容器仅 758px、390px 仅 268px。`.if-main { overflow-y: auto }` 使 x 轴隐式转 auto → **区域级横滚**（页面级 scrollW 不超标，但用户必须横滚才能看到缓存列）。
- **共享壳 390px 溢出**：唯一元凶 `.if-topbar`（scrollW **418** > 390；六区全中）。成分：brand + mode pill + 版本号 + 同步时间 + 3 图标钮 + 分隔符，无折行无收窄。
- 请求页数据源：`/api/request_log`（window 模式）、`/api/anomalies`；列定义 `_cols` = time/status/model/agent/tokens/dur/cache，用户选列存 localStorage（`loadCols/saveCols`），详情行 `detailHtml`（req_id/池/错误/异常关联）。

## 目标（需求矩阵原文对齐）

- 请求页首先回答「这次调用了谁、成没成功、慢在哪」：**标题/计数一行，时间窗与筛选独立工具栏**；窄屏保留时间、模型、结果和展开入口，耗时/Token/缓存在详情查看。
- **保留**：用户选列（localStorage 不回写覆盖）、固定窗口翻页、Live、按键展开后的焦点（F 期已钉）、切换历史与异常共用间距与空态（不合并语义）。
- 共用窄屏壳：**整页不横滚**（六区 390px scrollW ≤ innerWidth+1）；不更换导航结构。
- 首屏突出最常用动作，其余（选列/过滤/详情）键盘与触屏可达。

## 设计决策（本计划裁决，执行中不再摇摆）

1. **工具栏独立成行**：`#reqToolbar` 从 `.if-card-hdr` 移到卡头之下（卡片内、表格之上）；卡头只留标题 + `#reqCountLine`（计数同行）。所有控件 id 不变（requests.js 绑定零改动），仅 DOM 位置 + CSS 变化。
2. **窄屏列优先级 ≤720px**：CSS 媒体查询隐藏 `tokens/dur/cache/agent` 四列（th/td 补 `data-col` 标注）；时间/状态/模型保留。**用户选列不被覆盖**：CSS 隐藏是视口响应式，不写 localStorage；用户宽屏选列选择原样保留（窄屏恒为优先级集 — 需求矩阵原文「窄屏保留…」）。详情行 `detailHtml` **恒含**完整模型名 + tokens/dur/cache（窄屏下这些值的唯一去处；宽屏展开亦可核对）。
3. **721–1100px 过渡带**：全列保留；`#reqTable` 容器 `overflow-x:auto`（局部表格滚动，需求矩阵允许「仅在有必要时保留」）；模型/客户端单元格 `max-width + ellipsis` 收敛自然宽，完整值经详情行可达（键盘 Enter/触屏点按均可展开 — 满足 P0「截断值可键盘与触屏查看」）。
4. **顶栏收窄（共享壳）**：≤720px 隐藏 `#syncMeta` 与 `.if-ver`；≤480px brand 字标隐藏只留 logo；`.if-topbar` 加 `min-width:0`/`overflow:hidden` 护栏，任何子项永不再把页面顶宽。
5. **不改**：六区 hash 路由、请求 API/查询参数、requests.js 取数/翻页/Live/焦点逻辑、切换历史与异常子页渲染器（仅门禁验证其空态间距共用 `.if-empty`）。

## Global Constraints

- PR-14 红线：`proxy/chat_handlers.py`、`forwarder.py`、`proxy/response_cache.py` 零改动（本计划纯 dashboard）。
- 零新运行时依赖；CSS/JS 均为原生。
- innerHTML 插值全部过 `escHtml`（既有约定）。
- 切页/筛选/选列的既有行为契约不回退（`tests/unit/dashboard/test_requests_panel.py` 等现有用例必须全绿，结构变化允许的断言改写须逐条说明）。
- 浏览器门禁 RED 先行：先对 main 跑出门禁失败证据，再实现。
- 版本：patch 位自主（7.12.30）；**P1 阶段不打 tag、不部署**（部署窗口用户另行裁决）。

## Task 1：请求页结构重构（工具栏独立成行）

**产出**：`fragments/requests.html`（`#reqToolbar` 移出卡头）+ `style.css`（工具栏行样式、卡头防挤压）。

1. RED（python 结构断言，放 `tests/unit/dashboard/test_fragment_integrity.py` 同族新文件 `test_requests_workbench_layout.py`）：
   - requests.html 中 `.if-card-hdr` 只含 `.if-card-title` + `#reqCountLine`；`#reqToolbar` 是 `.if-card-hdr` 的**后继兄弟**而非后代；
   - `#reqCountLine` 从 `.req-filter-row` 内移到卡头；
   - 所有控件 id 集合不变（reqWindowSeg/reqStatus/reqModel/reqAgent/reqSearch/reqColsBtn/reqColsMenu/reqLiveBtn/reqTable/reqPager…）。
   - Expected: 对现结构 FAIL。
2. 实施：requests.html 重排；CSS：`.if-card-hdr` 对请求页卡 `flex-wrap:nowrap` 保持（标题不再被挤压因筛选带已移出）；`.req-toolbar { display:flex; flex-wrap:wrap; gap: var(--sp-1) var(--sp-2); align-items:center }`；标题 `min-width` 保护。
3. GREEN：新断言过；`pytest tests/unit/dashboard/` 全绿（既有面板用例不回退）。
4. Commit: `feat(dashboard): 请求页工具栏独立成行 — 标题/计数一行（P1b T1）`

## Task 2：窄屏列优先级 + 详情行补全

**产出**：`requests.js`（th/td 补 `data-col`；detailHtml 恒含完整模型名 + tokens/dur/cache）+ `style.css`（≤720px 隐藏四列；模型/客户端 ellipsis；`#reqTable` 容器 overflow-x:auto）。

1. RED（node harness 新文件 `tests/unit/dashboard/test_requests_columns.py`，参照 test_models_page_tabs.py harness 风格，载入 ui.js 不需要 — requests.js 独立）：
   - 渲染行内 th/td 携带 `data-col`；
   - 详情行含完整模型名、`fmtNum(tokens_in/tokens_out)`、耗时 ms、缓存 %；
   - 列菜单取消勾选仍只改 `_cols`（用户选列契约不变）。
   - Expected: data-col 缺失 / 详情行缺 tokens 等 → FAIL。
2. 实施：cellHtml/thead 补 `data-col`；detailHtml 追加 `模型 <b>…</b> · 耗时 … · Tokens in/out · 缓存 …%`；CSS `@media (max-width:720px)` 隐藏 `[data-col="tokens"|"dur"|"cache"|"agent"]`；`.req-tbl [data-col="model"],[data-col="agent"] { max-width: 220px; overflow:hidden; text-overflow:ellipsis }`（模型 220、agent 140）；`#reqTable { overflow-x:auto }`。
3. GREEN：新用例过 + dashboard 目录全绿。
4. Commit: `feat(dashboard): 请求表窄屏列优先级 + 详情行补全耗时/Tokens/缓存（P1b T2）`

## Task 3：共享壳顶栏收窄（390px 溢出根修）

**产出**：`style.css` 顶栏媒体查询 + 护栏。

1. RED（CSS 断言进 `test_requests_workbench_layout.py` 或新 `test_shell_narrow_css.py`）：style.css 存在 `@media (max-width: 720px)` 块内 `#syncMeta/.if-ver { display:none }`；`@media (max-width:480px)` 块内 `.if-brand-mark` 字标隐藏；`.if-topbar { min-width:0; overflow:hidden }`（或等效护栏）。Expected: 现状 FAIL。
2. 实施 CSS。注意不碰 `.if-topbar-right` 图标钮的可点击性。
3. GREEN + dashboard 目录全绿。
4. Commit: `fix(dashboard): 顶栏窄屏收窄 — 390px 页面横滚根修（P1b T3）`

## Task 4：浏览器门禁 `tests/interactive/dashboard_workbench_p1b.cjs`

镜像 readability/tabs 门禁骨架（真实拼装 HTML、全拦截、4 视口 × 双主题、每组合独立 context）。合成样本：8 条请求日志（长模型名/长 agent/2xx+5xx 混合）+ anomalies 空。

断言（每组合）：
1. 请求页：标题宽 ≥48px 且高 ≤30px（不再竖排）；`#reqToolbar` 存在且是卡头的后继兄弟；筛选带高度 ≤64px（390px 不再 136）。
2. ≤720 组合：表头无 tokens/dur/cache/agent 列；展开首行详情含完整模型名 + Tokens + 耗时 + 缓存文本；≥721 组合：七列全在。
3. 用户选列不动契约：宽屏取消勾选「模型」→ 该列消失（JS 层，非 CSS 层）。
4. 键盘：行 Enter 展开 + Live 刷新后焦点保持在同 req_id 行（复用 F 期契约的浏览器级钉）。
5. 分页：下一页按钮可点、pageInfo 变化（合成第二页）。
6. 共享壳：六个 tab（status/requests/usage/routing/models/config）`documentElement.scrollWidth ≤ innerWidth+1`（390/768/1024 全测；topbar 修复的六区回归钉）。
7. 表格容器 `#reqTable` scrollWidth ≤ clientWidth+1（≤720 三列天然适配；721+ 允许局部滚动 — 断言页面级不横滚即可，容器滚动为允许项）。
8. 切换历史/异常子页：空态使用 `.if-empty`（共用空态钉，不合并语义）。

RED：先对 main（4e5cc66）跑 → 标题/溢出/列优先级断言失败（步骤 1/2/6）；GREEN：修复后 8/8。
Commit: `test(dashboard): P1b 请求工作台 + 窄屏壳浏览器门禁（pre-fix RED）`

## Task 5：版本 + 文档 + 终审 + 双端验收 + 合并

1. `__version__` → 7.12.30；README 版本表行；STATUS P1b 行更新；需求矩阵 P1b 加 ✅ 子条。
2. Mac 全量 unit+integration 绿 + 两旧门禁（tabs/readability）回归 + 新门禁 8/8。
3. 整分支 fresh-context 终审（Review Focus 见下）→ Critical/Important 一轮 RED→GREEN。
4. Linux 同 SHA 验收（B1 基线规则 + 三门禁）。
5. 合并 PR（**不打 tag、不部署**）；删除本计划 SDD 工作区；汇报。

## Review Focus（终审必读 — 测试未覆盖的输入类/失效模式）

1. **工具栏迁移的事件绑定完整性**：requests.js 全部按 id 绑定 — 移动 DOM 后是否存在依赖「卡头后代」的 CSS 选择器或 JS closest() 断链（如 `.if-card-hdr .req-filter-row` 残留样式/脚本）。
2. **CSS 列隐藏 vs 用户选列的交互**：窄屏 CSS `display:none` 与 JS 选列（`_cols` 驱动渲染）叠加 — 用户在窄屏勾选 tokens 列是否产生「勾了但看不见」的认知断点；colspan（详情行 `colspan=_cols.length`）在 CSS 隐藏列后是否错位（colspan 是 DOM 列数，与可视列数无关 — 确认浏览器行为）。
3. **顶栏隐藏项的信息可达性**：`#syncMeta`（同步时间）在窄屏隐藏后是否仍可从状态页读到（不丢失信息，只收纳入页内）。
4. **Live 刷新 + 窄屏 + 展开行**：Live 重渲染时展开行/焦点/滚动位置是否保持（F 期契约在窄屏列隐藏下不回归）。
5. **触控**：390px 下工具栏控件可点面积（select/按钮 ≥ 可用触控目标）、详情行展开点按不依赖 hover。

## 验收基线

- Mac 全量基线：3292/0（P1a 后）。
- 门禁基线：tabs 8/8、readability 8/8（P1a 后），本计划新增 workbench 8/8。
- Linux B1 基线：4 例环境族失败（3×codex/tomlkit + 1×/bin/zsh），签收 = 基线外新增失败 0。

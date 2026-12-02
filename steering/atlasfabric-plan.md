# AtlasFabric 产品线规划（需求—特性—端到端）

状态：**草案 v1（2026-12-02）**，待用户逐条裁决后定稿。命名与版本规则已获用户裁定并经 npm 实证；
技术栈等 D 项待批（见 §7 台账）。定稿后本文件为 AtlasFabric 线的 product steering 文档。

---

## 1. 定位与背景

**两线品牌**（2026-12-02 用户确认）：

| 线 | 载体 | 版本规则 | 发布面 |
|---|---|---|---|
| **InferFabric** | 本仓（Python 网关/平台） | 7.12.x，patch-per-round | 部署到双机生产（ff + kickstart + 金丝雀） |
| **AtlasFabric** | **独立仓 `atlasfabric`（公开，2026-12-02 用户裁决 D8）**：workdir `/Users/Apple/Projects/atlasfabric`，`github.com/vincentlau2046/atlasfabric` | **0.1.x 只升 patch**（家族惯例，实证 atlascode 0.1.140） | npmjs 公网 `@atlaswork/atlasfabric` |

Atlas 系命名实证（npm registry）：`atlascode`（Coding Agent，Ascend NPU + 国产 LLM）、
`atlasweb`（Atlas 系产品统一 Web 平台）、规划中 atlasoffice 等。**atlasfabric = Atlas 家族的
AI 推理底座前端产品线**，词根 fabric 直接承接 InferFabric 定位。与 atlasweb 的关系：不并入、
不反向依赖；将来 atlasweb 可单向依赖 `@atlaswork/atlasfabric`。

**启动动因**（痛点账，2026-11 至 12-01 六轮 Dashboard 返工的 bug 归类）：

1. `innerHTML` 全量重建 + 手工状态回填（125+ 处）→ 高亮不跟随（aria/.on 双状态漂移）、
   chip 双触发 POST、KPI 旧数据挂新窗口、轮询重建丢焦点/选列/翻页——「手工响应式」固有 bug 类；
2. 窄屏/断点挤压反复返工（1024/768 标题竖排、390px 横滚等），根修后靠门禁钉住；
3. 测试基建自研税：6 个 `.cjs` 浏览器门禁（手搓 Playwright）+ 30+ 个 py 文件（手搓 vm harness）。

**约束变化**（用户 2026-12-02 裁决）：开发维护全程由 agent 承担 → 原「零工具链」约束解除；
npm 生态依赖可用；npm 发布流程已有 token（`~/.ssh/npmjs-atlas-token.txt`，双端同路径，
org `atlaswork` = owner，账号 vincentlau2026）。

**立项落地（2026-12-02，D8 = 独立仓，推翻「先包后仓」推荐）**：workdir
`/Users/Apple/Projects/atlasfabric`，公开仓 `github.com/vincentlau2046/atlasfabric`
（main 已建，Apache-2.0，README/CLAUDE.md 就位）。**InferFabric 侧联动机制**：
atlasfabric 打 tag → CI 构建 console dist → 自动开 **dist-sync PR** 进本仓 →
合入后走既有部署门禁（ff + 金丝雀）。治理：新仓 feature-branch + PR（不强制
InferFabric 的 sandbox-first），TDD/双机交接清单照用。

## 2. 用户与场景

- **人**：用户本人，双机交替（Mac darwin-arm / vince-pc Linux + RTX 5090D）。
- **场景**：本地网关控制台（:8999，离线内网优先），监控推理/路由/请求/用量/异常，管理模型与引擎。
- **硬场景约束**：
  - 生产部署门禁必须原样兼容：**ff + kickstart + `iff-post-restart-check.sh` 金丝雀**；
  - **生产机运行时零 Node**（构建产物入库，见 D2）；
  - 双端 Node 已就绪（Mac v22 LTS / vince-pc v24），CI（GitHub Actions 已启用）承担构建；
  - agent 是主要开发者 → 选型取 agent 语料最大、出错率最低的主流栈。

## 3. 需求清单

### 3.1 功能需求 = 现状冻结基线（迁移 ≠ 新功能）

六区导航（router.js `VIEWS`）：`status / requests / usage / routing / models / config`。
13 个页面 fragment，12 页 + 向导。迁移期**功能冻结**：只换实现，不加能力、不改交互契约。

| 分区 | 页面（fragment） | 现有模块（行数） | 主要能力 | 六轮返工已知痛点 |
|---|---|---|---|---|
| 状态 | status.html | overview.js(884) monitor.js(462) | GPU/引擎指标、遥测带（统一内存 vs NVIDIA）、维护操作渐进披露、平台监控 | 空态/真零/缺测轨语义；负载 1min 按核归一 |
| 请求 | requests.html | requests.js(669) | 请求工作台：筛选、表格、详情行、agent 归因、翻页、选列 | 窄屏列优先级、长标识截断、焦点跨重建 |
| 用量 | usage.html | usage.js(540) | KPI、趋势、电费/云费、计价证据、同源文本表 | KPI 旧数据挂新窗口、取数失败语义 |
| 路由 | routing.html | model-pools.js(2227) | 池/候选、卡片/链路树双视图、策略、冷却事件/延迟环 | 最大巨兽；Tab 高亮漂移发源页 |
| 模型 | models.html | inference.js(836) | 模型卡、在池提示、云端模型组、启停控制 | chip 双触发 POST、云端区挤压 |
| 配置 | config.html settings.html | settings.js(462) cloud.js | 网关控制卡、速率徽章、云端 provider/计价/别名/策展 | 配置路由收拢（E2）刚完成，契约多 |
| — | security.html | security.js(260) | API key 管理、安全状态 | **最小页 → 迁移试点** |
| — | anomaly.html packs.html connect.html wizard.html | anomaly/(—) packs.js(398) connect.js wizard.js(458) deploy.js(193) | 异常流、能力包、接入、部署向导 | 向导步骤态复杂 |
| 共享 | — | store.js(611) router.js(315) ui.js(262) charts.js | 快照轮询、hash 路由、主题、echarts(vendored) | 手工同步层 = bug 根类所在 |

### 3.2 非功能需求（NFR）

- **N1 实时性**：轮询快照语义不降级（现有轮询间隔/契约不变，由 TanStack Query 承接）；
- **N2 主题**：亮/暗双主题，token 驱动（保留现有 CSS token 体系，D4）；
- **N3 响应式**：现有断点行为全部保持（6 视口门禁为验收基准，不回退）；
- **N4 无障碍/键盘**：现有键盘契约（Enter 展开、焦点跨重建等）保持并改由框架管理；
- **N5 离线**：零 CDN、零运行时外呼（构建产物自足；echarts 走 npm 依赖打包）；
- **N6 安全**：无密钥明文进前端；npm token 只在 CI secret 与本地 600 文件；
- **N7 部署**：dist 入库 → 生产 ff 即生效，金丝雀门禁不变；
- **N8 可测性**：单测 Vitest + e2e Playwright（现有 .cjs 门禁语义升级迁移）。

### 3.3 明确不做（Non-goals）

- 迁移期**不加新功能、不改 API 契约**（openapi 不动）；
- 不碰转发核心（PR-14 红线照旧）；
- 不引入 Tailwind/CSS-in-JS（现有 token 体系是资产）；
- 不做 SSR/多租户/权限体系（单用户本地控制台）；
- 不动 InferFabric 平台命名与 Python 侧结构。

## 4. 特性拆解

**AtlasFabric 包特性**（`packages/atlasfabric`，发 npm）：

- **F1 设计 token**：亮/暗双主题 CSS token + 断点常量（自 dashboard/style.css 沉淀）；
- **F2 基础组件**：按钮/卡片/徽章/表格壳/模态/Toast（自 ui.js + 各页重复件提炼）；
- **F3 数据层**：typed API client（自 openapi.yaml 生成）+ TanStack Query hooks（快照/轮询/失效）；
- **F4 布局壳**：六区导航 + 顶栏 + 窄屏壳（自 router.js + 布局 CSS 提炼）；
- **F5 图表封装**：echarts React 封装（浅 API，保持现有图表语义）；
- **F6 发布件**：入口导出、类型、README、CHANGELOG、npm provenance。

**控制台 app 特性**（`packages/app`，不发 npm，网关伺服）：

- **A1 页面迁移**：12 页按 §5 顺序逐页切换（每页一 PR，行为钉随迁）；
- **A2 门禁现代化**：6 个 .cjs → Playwright 正式化（4 视口 × 双主题几何断言语义不变）；
- **A3 构建接入**：Vite 构建 dist → `inferfabric/dashboard/dist/`（CI 提交，见 D2）；
- **A4 退役清理**：末页切换后删 17 个 vanilla 模块 + vm harness；
- **A5 深链兼容**：hash 路由 URL 形态不变（`#/status?...` 等），书签/历史可续用。

## 5. 规划（P0–P4，strangler 新旧并存，每页可回退）

| 阶段 | 内容 | PR 数 | 验收门禁 |
|---|---|---|---|
| **P0 脚手架** | 新仓内：npm workspaces（packages/atlasfabric + packages/console）+ Vite + React19 + TS + ESLint + Vitest + CI（构建 dist + 空 dist-sync PR 机制打通）；InferFabric 侧 6 门禁照跑 | 1 | atlasfabric CI 绿；dist-sync PR 机制验证；InferFabric 金丝雀 PASS |
| **P1 共享层 + 试点** | F1–F5 骨架 + **security 页**（D5）全链路（含其 py vm 测试映射 Vitest） | 2 | security 页双主题/键盘/窄屏门禁过；hash 深链等价 |
| **P2 页面迁移** | 由小到大：anomaly → packs → connect → settings → usage → monitor/status → requests → models → wizard/deploy → **routing(model-pools 最后)**；每页 1 PR | 10 | 每页对应门禁语义迁移并绿；功能契约逐条核对 |
| **P3 抽包发布** | 组件沉淀入 atlasfabric 包；README/CHANGELOG；`npm publish --dry-run` → tag → CI publish **0.1.0** | 1–2 | npmjs 可装；provenance；包内容白名单干净 |
| **P4 退役** | 删 vanilla 模块 + vm harness + 冗余 fragments；文档收口 | 1 | 全量测试绿；金丝雀 PASS；生产 7.12.x+dist 正常 |

**节奏**：与主仓一致——每 PR 一轮、patch-per-round 不适用于 npm 包（包版本只在 P3 起按发布打点，
app 内嵌时用 workspace `*` 引用，无版本漂移）。

## 6. 风险与回退

| 风险 | 缓解 |
|---|---|
| 迁移期行为回归 | strangler 单页切换、旧页随时可用；每页行为钉先行映射（RED→GREEN 不豁免） |
| dist 入库冲突/体积 | CI 独立提交 dist（机器人式提交）；.gitignore node_modules；包体积门禁（可选 size-limit） |
| 双机 Node 版本差（v22/v24） | CI pin Node 22（LTS）；两端本地只跑 dev/单测，构建以 CI 为准 |
| model-pools 巨兽迁移失控 | 排最后；迁前先做其 vm 测试全量映射清单；必要时拆两轮 |
| 门禁双跑成本（新旧并存） | P2 期间旧 .cjs 只跑未迁页；迁完即从旧门禁摘除 |
| npm 发布事故 | 首发 dry-run；provenance；token 只在 CI secret；撤包预案（npm unpublish 窗口） |

## 7. 决策台账

**已定**（用户裁决）：命名 `@atlaswork/atlasfabric`｜npmjs 公网｜**0.1.x 只升 patch**｜
token 双端就绪｜家族命名对齐｜与 atlasweb 不并入、单向依赖。

**待裁决**（2026-12-02 提出，一次可过）：

| # | 决策 | 推荐 |
|---|---|---|
| D1 | 框架 | React 19 + TypeScript |
| D2 | 构建产物 | CI 构建 dist 入库，生产零 Node |
| D4 | 样式 | 保留现有 CSS token 体系，不上 Tailwind |
| D5 | 试点页 | security（260 行最小） |
| D6 | 排期 | P0 先行（与挂账项无冲突）——立项已完成，待技术栈 D 项批后即开 |
| D7 | 发布机制 | 轻量手动：PR bump 0.1.x + CHANGELOG → 合入 → tag → CI publish（不上 changesets） |
| ~~D8~~ | ~~立项形态~~ | **已裁决（2026-12-02）：独立仓** `atlasfabric`（公开），推翻「先包后仓」推荐；联动 = dist-sync PR |

## 8. 治理对齐

- sandbox-first / 一切经 PR / main 直推禁止 / 双机协同约定：**全部照旧适用**；
- 每页迁移走 TDD RED→GREEN（行为钉先映射再迁移）；机制文档改动附契约测试；
- 发布流红线：token 不入库不打印（见全局 CLAUDE.md token 段 + 项目记忆 npm-publish-atlaswork）；
- 本文档定稿后：§5 规划细化到每 PR 的 spec（specs/atlasfabric-p0/ 等），STATUS.md 跟踪。

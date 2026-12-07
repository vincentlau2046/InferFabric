# AtlasFabric 产品线规划（需求—特性—端到端）

状态：**定稿 v1.1（2026-12-02）**——经 fabric-reviewer 两轮评审（4B/7I/8M/6 反问 → 4 残留）全部闭合；
§7 台账 D 项 2026-12-02 用户全数裁决通过。本文件为 AtlasFabric 线的 product steering 文档。

---

## 1. 定位与背景

**两线品牌**（2026-12-02 用户确认）：

| 线 | 载体 | 版本规则 | 发布面 |
|---|---|---|---|
| **InferFabric** | 本仓（Python 网关/平台） | 7.12.x，patch-per-round | 部署到双机生产（部署 tag + ff-only 合入 + 网关重启 + `scripts/iff-post-restart-check.sh` 金丝雀，constitution 方案 B） |
| **AtlasFabric** | **独立仓 `atlasfabric`（公开，2026-12-02 用户裁决 D8）**：workdir `/Users/Apple/Projects/atlasfabric`，`github.com/vincentlau2046/atlasfabric` | **0.1.x 只升 patch**（家族惯例，实证 `@atlaswork/atlascode` 0.1.140） | npmjs 公网 `@atlaswork/atlasfabric` |

**0.1.x patch-only 的边界义务**（v1.1 补，I3）：`^0.1.x` 语义下 breaking 变更会对所有 range
消费者静默生效，故约定三条——①家族消费者（atlasweb 将来接入）用**精确版本 pin**；
②CHANGELOG 顶格 `BREAKING` 标记约定；③CI 校验 git tag == package.json version。

Atlas 系命名实证（npm registry，**家族包只发 scoped 名**——unscoped `atlascode` 已被他人
0.0.1-security 占位）：`@atlaswork/atlascode`（0.1.140，Coding Agent，Ascend NPU + 国产 LLM）、
`@atlaswork/atlasweb`（0.1.5，Atlas 系产品统一 Web 平台）、规划中 atlasoffice 等。
**atlasfabric = Atlas 家族的 AI 推理底座前端产品线**，词根 fabric 直接承接 InferFabric 定位。
与 atlasweb 的关系：不并入、不反向依赖；将来 atlasweb 可单向依赖 `@atlaswork/atlasfabric`。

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
atlasfabric 打 console tag → CI 构建 dist → **dist-sync PR** 进本仓（机制规格见 §5.2，
凭证不出公开仓）→ 合入后走既有部署门禁。治理：分仓适用矩阵见 §8。

## 2. 用户与场景

- **人**：用户本人，双机交替（Mac darwin-arm / vince-pc Linux + RTX 5090D）。
- **场景**：本地网关控制台（:8999，离线内网优先），监控推理/路由/请求/用量/异常，管理模型与引擎。
- **硬场景约束**：
  - 生产部署门禁必须原样兼容：**部署 tag + ff-only 合入 + 网关重启 + `scripts/iff-post-restart-check.sh` 金丝雀**（constitution 方案 B）；
  - **生产机运行时零 Node**（构建产物入库，见 D2）；
  - 双端 Node 已就绪（Mac v22.23.4 LTS / vince-pc v24.22.1），CI（GitHub Actions 已启用）承担构建；
  - agent 是主要开发者 → 选型取 agent 语料最大、出错率最低的主流栈。

**端口分配表（2026-12-02 用户裁决 D9 + 同日修订 D12：默认端口全数换出公认默认值；新平台最终生产口另立，
新旧平台可共存安装，稳定后旧平台下线）**：

| 端口 | 用途 | 说明 |
|---|---|---|
| 8999 | 旧平台生产口（InferFabric 现行） | 过渡期共存不动；新平台稳定后**下线**（D12） |
| **9200** | **新平台最终生产口**（AtlasFabric 控制台时代，D12） | 终局切换：生产实例改绑 9200，API 客户端配置随切（清单见 §5.3） |
| **9173** | console dev server（Vite） | 替代默认 5173；`strictPort: true`，占用即报错不静默漂移 |
| **9174** | vite preview | 替代默认 4173 |
| **9180–9189** | 平台版本切换/验收隔离段 | 候选版本网关 `EDGE_PROXY_PORT=9180` 起步，新 dist 先在此过金丝雀语义，毕业后切 9200 生产口 |
| 避开 | 7890 系统代理 · 8007 NInfer · 24678 HMR 默认 · 3000/5173/4173/8080 常见默认 | 排查于 2026-12-02 |

## 3. 需求清单

### 3.1 功能需求 = 现状冻结基线（迁移 ≠ 新功能）

六区导航（router.js `VIEWS`，router.js:21）：`status / requests / usage / routing / models / config`；
config 视图挂 5 个子 tab（router.js:28 `[null, 'packs', 'auth', 'connect', 'sys', 'cloud']`）。
**13 个页面 fragment** = 6 view（config 域含 packs/auth/connect/sys/cloud）+ anomaly + wizard。
迁移期**功能冻结**：只换实现，不加能力、不改交互契约。

| 分区 | 页面（fragment） | 现有模块（行数） | 主要能力 | 六轮返工已知痛点 |
|---|---|---|---|---|
| 状态 | status.html | overview.js(884) monitor.js(462) | GPU/引擎指标、遥测带（统一内存 vs NVIDIA）、维护操作渐进披露、平台监控 | 空态/真零/缺测轨语义；负载 1min 按核归一 |
| 请求 | requests.html | requests.js(669) | 请求工作台：筛选、表格、详情行、agent 归因、翻页、选列 | 窄屏列优先级、长标识截断、焦点跨重建 |
| 用量 | usage.html | usage.js(540) | KPI、趋势、电费/云费、计价证据、同源文本表 | KPI 旧数据挂新窗口、取数失败语义 |
| 路由 | routing.html | model-pools.js(2227) | 池/候选、卡片/链路树双视图、策略、冷却事件/延迟环 | **最大巨兽**；Tab 高亮漂移发源页 |
| 模型 | models.html | inference.js(836) | 模型卡、在池提示、云端模型组、启停控制 | chip 双触发 POST、云端区挤压 |
| 配置·主/sys tab | config.html settings.html | settings.js(462) | 网关控制卡、速率徽章 | 配置路由收拢（E2）刚完成，契约多 |
| 配置·cloud tab | cloud.html | cloud.js(**1827**) | 云端 provider/计价/别名/策展 | **第二大模块（v1.1 补行）**；不得并入 settings 槽 |
| —·auth tab | security.html | security.js(260) | API key 管理、安全状态 | **最小页 → 迁移试点（兼接缝首例，见 §5.1）** |
| — | anomaly.html packs.html connect.html wizard.html | anomaly.js(243) packs.js(398) connect.js(283) wizard.js(458) deploy.js(193) | 异常流、能力包、接入、部署向导 | 向导步骤态复杂 |
| 共享 | — | store.js(611) router.js(315) ui.js(262) charts.js(368) | 快照轮询、hash 路由、主题、echarts(vendored) | 手工同步层 = bug 根类所在 |

（js 模块合计 **18 个**——上表 14 个页面模块 + 共享 4 个。）

### 3.2 非功能需求（NFR）

- **N1 实时性**：轮询快照语义不降级（现有轮询间隔/契约不变，由 TanStack Query 承接）；
- **N2 主题**：亮/暗双主题，token 驱动（保留现有 CSS token 体系，D4）；
- **N3 响应式**：现有断点行为全部保持（**4 视口 × 2 主题**——1440/1024/768/390 × light/dark，
  e2e 乘 2 档 scale reflow——门禁为验收基准，不回退）；
- **N4 无障碍/键盘**：现有键盘契约（Enter 展开、焦点跨重建等）保持并改由框架管理；
- **N5 离线**：零 CDN、零运行时外呼（构建产物自足；echarts 走 npm 依赖打包）；
- **N6 安全**：无密钥明文进前端；npm token 只在 CI secret 与本地 600 文件；
- **N7 部署**：dist 入库 → **随下次网关重启生效**（get_html() 启动缓存进内存，
  dashboard/__init__.py:58），金丝雀门禁不变；
- **N8 可测性**：单测 Vitest + e2e Playwright（现有 .cjs 门禁语义升级迁移）。

### 3.3 明确不做（Non-goals）

- 迁移期**不加新功能、不改 API 契约**（openapi 不动）；
- 不碰转发核心（PR-14 红线照旧）；
- 不引入 Tailwind/CSS-in-JS（现有 token 体系是资产）；
- 不做 SSR/多租户/权限体系（单用户本地控制台）；
- 不动 InferFabric 平台命名与 Python 侧结构。

## 4. 特性拆解

**AtlasFabric 包特性**（`packages/atlasfabric`，发 npm）：

- **F1 设计 token**：亮/暗双主题 CSS token + 断点常量（自 dashboard/style.css 沉淀；
  迁移期单源规则见 D4 附则）；
- **F2 基础组件**：按钮/卡片/徽章/表格壳/模态/Toast（自 ui.js + 各页重复件提炼）；
- **F3 数据层**：typed API client（**openapi-typescript 自 openapi.yaml 生成**）+ TanStack Query
  hooks（快照/轮询/失效）；**快照聚合端点保持单一轮询源**；ETag（If-None-Match）+ 乱序守卫
  （`_reqSeq` 语义，store.js:130-137）为 typed client **必实现项**（防 hooks 按资源拆分改变轮询契约）；
- **F4 布局壳**：六区导航 + 顶栏 + 窄屏壳（自 router.js + 布局 CSS 提炼）；
- **F5 图表封装**：echarts React 封装（浅 API，保持现有图表语义）；
- **F6 发布件**：入口导出、类型、README、CHANGELOG、npm provenance。

**控制台 app 特性**（`packages/console`，不发 npm，网关伺服）：

- **A1 页面迁移**：**12 个 PR**（11 页 + 导航壳收尾槽，§5 P2；security 已在 P1；wizard+deploy 同页合并）；
- **A2 门禁现代化**：6 个 .cjs → Playwright 正式化（4 视口 × 双主题几何断言语义不变）；
- **A3 构建接入**：Vite 构建 dist → `inferfabric/dashboard/dist/`（dist-sync 机制见 §5.2）；
- **A4 退役清理**：末页切换后删 **18 个** vanilla 模块（JS_MODULES 全量口径；router.js 由新
  路由接管后一并退役）+ vm harness；
- **A5 深链兼容**：hash 路由 URL 形态不变（`#/status?...` 等），书签/历史可续用。

## 5. 规划（P0–P4，strangler 新旧并存，每页可回退）

| 阶段 | 内容 | PR 数 | 验收门禁 |
|---|---|---|---|
| **P0 脚手架** | 新仓内：npm workspaces（packages/atlasfabric + packages/console）+ Vite + React19 + TS + ESLint + Vitest + CI（构建 dist + dist-sync 机制打通，规格 §5.2）；**packages/console 自 P0 起持独立 0.1.x 版本行**（tag `console-vX.Y.Z` = dist-sync 触发源，迁移期不依赖 npm 包版本）；InferFabric 侧 6 门禁照跑 | 1 | atlasfabric CI 绿；**dist-sync PR 在 9180 隔离网关实例（EDGE_PROXY_PORT=9180）伺服验证——不为空 dist 单独重启生产**（v1.1，答反问4）；InferFabric 金丝雀照常 |
| **P1 共享层 + 试点** | F1–F5 骨架 + **security 页**（D5，兼接缝首例 §5.1）全链路（含其 py vm 测试映射 Vitest）；架构定型按 §5.4 清单执行 | 2 | security 页双主题/键盘/窄屏门禁过；hash 深链等价 |
| **P1.5 对冲 spike** | **model-pools 不合并 spike**（隔离分支：验证 React 渲染 2227 行域——卡片/链路树性能、虚拟列表必要性；结论回写 P2 spec，**不进 main**） | 0（spike） | 风险对冲（v1.1，答反问6） |
| **P2 页面迁移** | 由小到大（按页内最大模块行数）：anomaly(243) → connect(283) → packs(398) → wizard+deploy(458/193) → settings(462) → usage(540) → requests(669) → models(836) → status(884/462) → **cloud(1827，单列)** → routing(model-pools 2227) → **导航壳收尾（F4：base.html 壳/router.js → React 路由——第 12 槽承接 A4 退役）**；每页 1 PR | **12** | 每页对应门禁语义迁移并绿；功能契约逐条核对 |
| **P3 抽包发布** | 组件沉淀入 atlasfabric 包；README/CHANGELOG；`npm publish --dry-run` → tag → CI publish **0.1.0** | 1–2 | npmjs 可装；provenance；包内容白名单干净 |
| **P4 退役** | 删 vanilla 模块 + vm harness + 冗余 fragments；文档收口 | 1 | 全量测试绿；金丝雀 PASS；生产 7.12.x+dist 正常 |

**节奏**：与主仓一致——每 PR 一轮。npm 包（`@atlaswork/atlasfabric`）版本只在 P3 起按发布打点；
packages/console 自 P0 起持独立 0.1.x 版本行（不发布，仅作 dist-sync tag 源）；
app 内嵌时用 workspace `*` 引用，无版本漂移。

### 5.1 strangler 接缝规格（v1.1 新增，B1）

宿主实态（已核实）：base.html 单页 tab 壳；JS_MODULES **18 模块**启动急加载；store.js 单源
`/api/snapshot` 3s 轮询（手工 ETag store.js:48 + 乱序守卫 ：130-137，10+ 模块消费）；
get_html() 启动缓存 HTML（dashboard/__init__.py:58）。接缝四定：

1. **挂载点与导航壳归属**：base.html tab 壳与 router.js **保留为宿主导航**，React island 挂到
   各 fragment 的内容容器；hash 路由契约不变（A5）。导航壳的 React 化（F4）= **P2 第 12 槽**
   （routing 之后、A4 退役之前），不与首批岛耦合。
2. **双轮询共存**：迁移页由 TanStack Query 自取 `/api/snapshot`（typed client），宿主 store.js
   对已迁模块**停发订阅**（按模块摘除）；并存期内双拉成本由 ETag 304 化解；
   typed client 必实现 ETag + 乱序守卫等价语义（F3）。
3. **InferFabric 侧伺服接线**：归 **P0 的 InferFabric-side PR**（本仓工作项，非新仓）——
   get_html()/_serve_dashboard 支持 dist 优先、fragments 回退的路由开关；该 PR 先行合入，
   9180 隔离实例验证（不为空 dist 单独重启生产，答反问4）。
4. **接缝首例 = security 页**：security 挂在 config 壳内（router.js:40
   `'tab-security' → { view: 'config', sub: 'auth' }`），即 React island 嵌旧 config 壳的
   真实形态——P1 试点同时验证接缝规格本身。

### 5.2 dist-sync 机制规格（v1.1 新增，B4）

| 维度 | 规格 |
|---|---|
| 触发 | P0–P2：本地脚本 `scripts/dist-sync.sh`（atlasfabric 仓内，用本机 gh 凭证开 PR 进 InferFabric）——凭证不出家门；P3+ 演进：InferFabric 侧 `repository_dispatch` 触发。**公开仓永不存 InferFabric 写凭证**（公开仓 workflow 可被 PR 改写，存写 token = pwn 面） |
| 幂等 | 固定分支 `dist-sync/auto`，force-update 滚动更新；同分支复用同一 PR；连发 tag 取最新 |
| 版本可见 | console footer 构建时注入 dist 版本 + tag（人眼可辨静默陈旧）；CI 失败不开 PR |
| 依赖纪律 | lockfile 提交；Actions 按 SHA pin（atlasfabric 仓 sha_pinning_required 当前 false → 列入 repo settings 项）；size-limit 正式门禁 |
| dist 全量替换 | 每次同步先删 `inferfabric/dashboard/dist/` 旧文件再放新（无孤儿 chunk）；git 历史线性增长已承认并接受（echarts 哈希 chunk ~1MB 级/次，构建频率受 tag 节流） |
| repo settings 项（不可经 PR，M3） | NPM_TOKEN secret（P3 前）、branch protection（D10）、actions SHA pin 开关；InferFabric 侧无需新增 secret |

### 5.3 止损出口（v1.1 新增，I7）

- **冻结态**：迁移停滞于第 k 页时——已迁页冻结在最后绿 dist，未迁页继续旧实现（strangler 本身保证）；
- **双运行体维护上限 1 个月**：超期由用户裁决「推进或整体回退」（revert 对应 dist-sync PR 即回旧 UI）；
- **宣布停工**：只有用户可宣布；停工不删代码，dist 回退至上个绿版本；
- **终局切换（D12，2026-12-02 用户裁决）**：新平台稳定后，生产实例改绑 **9200**、8999 下线——
  安装期 8999（旧平台）与 9200（新平台）按端口共存互不冲突；切换清单含 API 客户端
  （本地 agents `:8999/v1/...`）配置迁移 + `iff-post-restart-check.sh --port` 默认值更新；
  切换与 8999 下线时机由用户裁决。

### 5.4 P1 架构定型清单（2026-12-02 用户批准；security 试点 = 定型点）

五个 P1+ 架构决策点的工作默认（推荐即裁决），security 试点逐项试用后结论回写本节，
试点通过才批量迁移（P2）：

| # | 决策点 | 工作默认 |
|---|---|---|
| **K1** | 客户端状态边界 | 页面局部 state + 必要时局部 Context；**不引全局 store**（Redux/zustand 不上）——旧 bug 根类即全局手工同步，不再造；服务端状态一律 TanStack Query |
| **K2** | 目录规范 | **feature-sliced-lite**：`src/features/{page}/`（组件 + hooks + api 同域内聚），跨页共享件入 `src/components/`、`src/lib/`——「一页一 PR」域内聚的结构基础 |
| **K3** | 图表封装边界（F5） | echarts 实例生命周期/主题切换/resize 归 `<EChart>` 封装层，页面只见声明式 props（option + data） |
| **K4** | React 侧路由 | **不引 react-router**：宿主 router.js 扛 hash 契约到 P2 第 12 槽（§5.1.1）；岛内轻量 sub 状态自管，避免双路由打架；深链契约（A5）由宿主继续扛 |
| **K5** | CSS 架构 | token 单一源（D4 附则：新增 token 只进包内、改值双写例外）+ 普通 CSS + BEM-lite；不引 CSS-in-JS / CSS Modules（token 体系是资产） |

**刻意不做的优化（YAGNI）**：不上 Redux/zustand 全局状态、不做 SSR、不做微前端、
不做权限/多租户——单用户本地控制台，这些是负资产；前端优化不外溢到平台后端。

## 6. 风险与回退

| 风险 | 缓解 |
|---|---|
| 迁移期行为回归 | strangler 单页切换、旧页随时可用；每页行为钉先行映射（RED→GREEN 不豁免） |
| dist 入库冲突/体积 | CI 独立提交 dist（机器人式提交）；.gitignore node_modules；**size-limit 正式门禁**；全量替换无孤儿 chunk（§5.2） |
| 双机 Node 版本差（v22.23.4 / v24.22.1） | engines `>=22` + .nvmrc 22 双钉；构建以 CI 为准，两端本地只跑 dev/单测 |
| model-pools 巨兽迁移失控 | 排最后；P1.5 spike 对冲模式固化风险；迁前 vm 测试全量映射清单；必要时拆「卡片 / 链路树」两轮 |
| 门禁双跑成本（新旧并存） | P2 期间旧 .cjs 只跑未迁页；迁完即从旧门禁摘除 |
| npm 发布事故 | 首发 dry-run；provenance；token 只在 CI secret；撤包预案（npm unpublish 窗口） |

**「哪端跑什么、证据留哪」矩阵（v1.1，I5）**：Vitest 单测双端各跑（PR 内留双端输出）；
Playwright 门禁 Mac 端跑（Node 22 + 本地浏览器），证据入 atlasfabric `reports/`；
CI（公开仓 Actions 免费，非配额约束）定位 = 公开证据 + 回归网，**合并门禁 = 双端本地验收**
（与本仓「合并即取消 CI run、绿证据走双端本地」既成习惯一致；D10 保护亦不 require checks）。
本仓 tests.yml 现为纯 python（ubuntu + macos-14 实证）——Node 门禁全部落新仓 CI，不扩本仓 workflow。

## 7. 决策台账

**已定**（用户裁决）：命名 `@atlaswork/atlasfabric`｜npmjs 公网｜**0.1.x 只升 patch**（边界义务
三条见 §1）｜token 双端就绪｜家族命名对齐｜**家族包只发 scoped 名**｜与 atlasweb 不并入、单向依赖｜
**D9 端口分配表（9173/9174/9180–9189，strictPort）**｜**D8 独立仓**（atlasfabric，公开，dist-sync PR 联动）｜
**console 独立版本行触发 dist-sync**（P0 起）｜**D12 生产端口换代（2026-12-02）：新平台最终生产口
9200，8999 降为旧平台过渡口、稳定后下线**。

**已裁决**（2026-12-02 用户逐条批准，推荐即裁决；D1 备选记录保留供溯源）：

| # | 决策 | 推荐 |
|---|---|---|
| D1 | 框架 | **React 19 + TypeScript**。备选（I1）：①Vue 3.5 + TS——语料次之、模板心智近 vanilla DOM，但数据层/类型生态薄；②Svelte 5 + TS——产物最小，语料与组件库面窄；③vanilla 增强型响应式——零迁移风险但不解 bug 根类（被痛点账否决）。React 胜因：agent 语料最大 + TanStack Query 与轮询快照域契合 + 组件生态最全 |
| D2 | 构建产物 | CI 构建 dist 入库，生产零 Node |
| D3 | — | 编号空缺（v0 草案迭代中并入其他项；保留跳号防外部引用错位）（M7） |
| D4 | 样式 | 保留现有 CSS token 体系，不上 Tailwind。**附则（答反问5 + 复核补充）**：迁移期**新增** token 只进包内单一源；**改既有 token/断点值 = 双写例外**（包内与旧 style.css 同步改，该值所属页迁移完成时删旧）——六轮根修常改值，一刀切冻结会逼出绕过；页面迁移时该页切包内源；不做双写 lint |
| D5 | 试点页 | security（260 行最小，兼接缝首例 §5.1） |
| D6 | 排期 | P0 先行（与挂账项无冲突）——立项已完成，待技术栈 D 项批后即开 |
| D7 | 发布机制 | 轻量手动：PR bump 0.1.x + CHANGELOG → 合入 → tag → CI publish（不上 changesets） |
| ~~D8~~ | ~~立项形态~~ | **已裁决（2026-12-02）：独立仓** `atlasfabric`（公开），推翻「先包后仓」推荐；联动 = dist-sync PR |
| D10 | 分支保护 | 两仓 main 开 protection：require PR、**不 require CI checks**（兼容取消习惯）。备选：不开（B3 降级为文档写明 + 审计提示）。实证：两仓 main 当前均无保护——公开仓 + npm publish + 无保护 = 无机械阻拦的直推发布路径 |
| D11 | 0.1.x 大改出口 | 届时**单次破例升 minor 须用户明示裁决**（换包名方案不推荐——家族搜索面碎片化） |

## 8. 治理对齐

**分仓适用矩阵（v1.1，B3）**：

| 规则 | InferFabric（本仓） | atlasfabric（新仓） |
|---|---|---|
| sandbox-first | 照旧强制 | **不强制**（零存量风险；PR + fresh-context 评审覆盖；dist 走机器人分支） |
| 一切经 PR / main 直推禁止 | 照旧（机械保护待 D10） | 照旧（机械保护待 D10） |
| fresh-context cross-review | constitution 照旧 | **移植**（dual-machine-collaboration.md §4 惯例）：方案由 fabric-reviewer 评，重大 PR fresh-context subagent 交叉（I4） |
| 双机开工/收工交接 | 照旧 | 照旧 |
| TDD RED→GREEN | 照旧 | 照旧 |

- **fixture 脱敏红线（v1.1，M5）**：公开仓 fixture 不夹带真实模型名/价格/provider 组合/密钥
  （延续既有卫生基线：usage.js 电费为估算、connect.js key 即用即清）；
- 每页迁移走 TDD RED→GREEN（行为钉先映射再迁移）；机制文档改动附契约测试；
- 发布流红线：token 不入库不打印（见全局 CLAUDE.md token 段 + 项目记忆 npm-publish-atlaswork）；
- 本文档定稿后：§5 规划细化到每 PR 的 spec（specs/atlasfabric-p0/ 等），STATUS.md 跟踪。

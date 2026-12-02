# AtlasFabric P0 — 脚手架与 dist-sync 机制

来源：[steering/atlasfabric-plan.md](../../steering/atlasfabric-plan.md) §5 P0 行 + §5.1 接缝规格 + §5.2 dist-sync 规格（v1.1 定稿，D1/D2/D4/D5/D6/D7/D10/D11 已裁决 2026-12-02）。

## 范围（三个工作面）

### 1. atlasfabric 仓：脚手架（PR：atlasfabric/feat/p0-scaffold）

- npm workspaces：`packages/atlasfabric`（0.1.0，可复用包壳）+ `packages/console`（0.1.0，private，控制台 app）；
- Vite + React 19 + TypeScript + ESLint + Vitest；dev **9173**（strictPort）/ preview **9174**（D9）；
- **vite-plugin-singlefile**：dist 输出为单文件 index.html——对齐 InferFabric 现有
  「单 HTML 全内联」伺服模型与 `</head>` token 注入契约（§5.1 接缝）；
- **packages/console 独立 0.1.x 版本行**：tag `console-vX.Y.Z` = dist-sync 触发源；
- CI：node 22 + npm ci + lint + vitest + build；actions 按 SHA pin（§5.2 依赖纪律）；
- `engines >=22` + `.nvmrc` 22 双钉（Mac v22.23.4 / vince-pc v24.22.1 实证）；
- `scripts/dist-sync.sh`：本地 gh 凭证开 PR 进 InferFabric，固定分支
  `dist-sync/auto` force-update 幂等，dist 全量替换（先删后放，§5.2）；
- CHANGELOG.md + footer 构建注入版本（`__APP_VERSION__`）。

### 2. InferFabric 仓：伺服接线（本 PR）

- `dashboard/__init__.py`：`get_html()` dist 优先——`inferfabric/dashboard/dist/index.html`
  存在即整页伺服（启动缓存语义不变），缺失走 fragments 装配（strangler 回退面）；
- token 注入契约不变：dist 为单文件构建，`_serve_dashboard` 的 `</head>` 注入照常；
- TDD：`tests/unit/dashboard/test_dist_serving.py` 4 契约（优先/缓存/回退/热重载失效）。

### 3. E2E：dist-sync 打通 + 9180 验收

- tag `console-v0.1.0` → `scripts/dist-sync.sh` → InferFabric `dist-sync/auto` PR → 合入；
- **9180 隔离实例验收**（D9/D12 + §5.1#3）：`EDGE_PROXY_PORT=9180` +
  独立 `IFF_STATE_DIR`（不触碰生产 8999 与其状态库）伺服新 dist，HTTP 200 +
  dist HTML + 版本 footer；不为空 dist 重启生产（答反问4）。

## 验收门禁

| 门禁 | 证据 |
|---|---|
| atlasfabric CI 绿（lint/test/build） | CI run + 双端本地 vitest/build 输出 |
| InferFabric dashboard 单测全绿 | `pytest tests/unit/dashboard/` 610 passed（含新 4 契约） |
| dist-sync PR 落 main | `dist-sync/auto` PR merged，dist 文件树全量替换 |
| 9180 伺服验收 PASS | curl 证据（HTTP 200 + dist 标识 + 版本），STATUS.md 记录 |

## 明确不做（P0 边界）

- 不删任何 vanilla 模块/fragments（P4）；不迁移任何页面（P1 起）；
- 生产 8999 不重启、不绑定 9200（终局切换另议，§5.3）；
- NPM_TOKEN secret、actions SHA pin 的 repo settings 开关：P3 前落，不阻塞 P0；
- size-limit 正式门禁：P1 起有真实 bundle 后引入。

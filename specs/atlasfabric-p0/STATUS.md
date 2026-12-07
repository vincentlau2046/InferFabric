# AtlasFabric P0 — STATUS

| 项 | 状态 | 证据/备注 |
|---|---|---|
| InferFabric 伺服接线（get_html dist 优先） | ✅ | PR #144 merged；TDD RED→GREEN：test_dist_serving 4 契约；tests/unit/dashboard 610 passed |
| P0 spec 落盘 | ✅ | SPEC.md（随 #144） |
| atlasfabric 脚手架 | ✅ | atlasfabric PR #2 merged（4e5ad33）：workspaces + Vite/React19/TS + CI(SHA pin) + engines/.nvmrc 双钉 + lockfile；本地 2 测试套全绿 + typecheck/lint/build 全过，dist/index.html 223.07 kB 单文件 |
| dist-sync E2E（tag console-v0.1.0 → PR → 合入） | ✅ | tag `console-v0.1.0` → scripts/dist-sync.sh → InferFabric PR #145 merged（5b5d38d，dist-sync/auto 固定分支幂等，+20/-0 全量替换） |
| 9180 隔离实例伺服验收 | ✅ | 2026-12-02：独立 IFF_STATE_DIR + EDGE_PROXY_PORT=9180，HTTP 200 / 236,880 B（= dist 223 KB + token 注入 ~14 KB）；「InferFabric Console」「dist-version」「0.1.0」三标记命中；telemetryRail 0 处（dist 优先生效，fragments 回退未走）；实例已停，生产 8999 未触碰 |

## P0 收口

- **P0 全部完成（2026-12-02）**。下一阶段 P1：F1–F5 共享层骨架 + security 页试点（接缝首例，§5.1#4）；
- 未尽事项（按 spec 边界，不阻塞）：NPM_TOKEN secret 与 actions SHA pin 的 repo settings 开关 P3 前落；
  size-limit 门禁 P1 起引入；生产 8999 未重启、9200 终局切换另议（§5.3 D12）；
- 2026-12-02 补记：**v7.12.48 已部署 Mac 生产**（tag v7.12.48 → PR #148 → kickstart → 金丝雀 PASS；8999 验证 legacy 控制台完好、dist 骨架未接管——IFF_DASHBOARD_DIST 缺省关 #147）；vince-pc 待训练窗口后同流程重启；dist 上线条件 = P1 真页就绪后置 `IFF_DASHBOARD_DIST=1` 重启。
- vince-pc 端待同步：atlasfabric 仓 fetch 对齐 main + tag（下次收开工交接）。

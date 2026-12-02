# AtlasFabric P0 — STATUS

| 项 | 状态 | 证据/备注 |
|---|---|---|
| InferFabric 伺服接线（get_html dist 优先） | ✅ 本 PR | TDD RED→GREEN：test_dist_serving 4 契约；tests/unit/dashboard 610 passed |
| P0 spec 落盘 | ✅ 本 PR | SPEC.md |
| atlasfabric 脚手架 | ⏳ 进行中 | atlasfabric 仓 feat/p0-scaffold |
| dist-sync E2E（tag console-v0.1.0 → PR → 合入） | ⏳ 待脚手架 | scripts/dist-sync.sh |
| 9180 隔离实例伺服验收 | ⏳ 待 dist 入库 | 独立 IFF_STATE_DIR，不触碰生产 |

- 2026-12-02：规划 v1.1 定稿（PR #142/#143），D1/D2/D4/D5/D6/D7/D10/D11 用户裁决通过；
  两仓 main 分支保护开启（D10：require PR、0 approvals、enforce admins、不 require checks）。

# release/7.12.48（huawei-api + anthropic 接入转换）— STATUS

| 项 | 状态 | 证据/备注 |
|---|---|---|
| 裁决落盘（用户 2026-12-07） | ✅ | 旧 48 作废；新 48 = 47 + 本 spec；release 分支手术；Mac-only 测试；公开仓不入私有配置 |
| worktree + 分支 | ✅ | `sandbox/rel-7.12.48`，branch `release/7.12.48` ← v7.12.47（288758a） |
| Spec 批准 | ✅ | 2026-12-07 用户「开工吧，生产合入前确认」 |
| cherry-pick #141（86dbff5） | ✅ | anthropic_sanitize 模块 + forwarder 7 行接线；基线 tests/unit/proxy 655 passed |
| F1 预设 + 推荐模版 | ✅ | cee4358；预设契约 2 测试 + docs 模版（全占位符） |
| F2 接入开关 + 云端转换桥 | ✅ | 12b656d / 905ae04 / 1210dd2 / 59a5123；开关 9 测试 + 桥 7 测试 + 三分叉 4 测试 + 端点/UI 契约 |
| 版本行 7.12.48 + README 48 行 | ✅ | 2b76bc2；import smoke 7.12.48 |
| Mac 全量测试（unit+integration） | ✅ | 3472 passed / 0 failed（.venv，147s；2 例旧语义断言按新契约更新 + 补显式关启动测试） |
| 9180 隔离实例冒烟（真实 huawei 上游） | ✅ | 2026-12-07：独立 IFF_STATE_DIR（仅 huawei-api，key 引用不落盘）；/v1/messages 非流式 200（anthropic 形，usage 回译）+ 流式 SSE 事件机全（message_start/content_block/thinking_delta，OpenAI reasoning_content→thinking）+ /v1/chat/completions 回归 200；实例已停（端口 refused），生产 8999 未触碰 |
| fresh-context 跨评审 | ⏳ | Task 9 |
| tag 强移 v7.12.48 + push（报备后） | ⏳ | 含删 origin/chore/release-7.12.49 |
| 后续独立 PR：main 让位 7.12.49 / release→main 合并 | ⏳ | cloud.js fragment 冲突重放 |

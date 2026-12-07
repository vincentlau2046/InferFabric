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
| Mac 全量测试（unit+integration） | ✅ | 修复轮前 3472 passed；修复轮后 **3506 passed / 0 failed**（.venv，154s，新增 34 例） |
| 9180 隔离实例冒烟（真实 huawei 上游） | ✅ | 2026-12-07：独立 IFF_STATE_DIR（仅 huawei-api，key 引用不落盘）；/v1/messages 非流式 200（anthropic 形，usage 回译）+ 流式 SSE 事件机全（message_start/content_block/thinking_delta，OpenAI reasoning_content→thinking）+ /v1/chat/completions 回归 200；实例已停（端口 refused），生产 8999 未触碰 |
| fresh-context 跨评审（终审） | ✅ | opus fresh reviewer 全分支评审：**No → 修复后通过**；4 Critical + 8 Important 全部经 RED→GREEN 修复（见修复轮行）；2 Minor 递延记账 |
| 终审修复轮（唯一一轮，逐项 TDD） | ✅ | 71b3e35 配置完整性+拒绝强制执行（C1/C2/I1/I6）；13ca7dc 工具对话合法流（I5）；43b2b25 桥传输层重写（C3/C4/I2/I3/I8）；5e125d9 池 native-only+载荷一致（I4/I7）；模版 I6a。release 双门：真实往返门禁 9 例 + loopback 真上游流式门 11 例（含「上游未结束客户端先收事件」缓冲回归钉） |
| tool-use 往返冒烟（真实 huawei 上游） | ✅ | 2026-12-07：round1 → stop_reason=tool_use（thinking+tool_use 块，get_weather）；round2 tool_result 回传 → stop_reason=end_turn + 最终文本引用结果（usage 369/33）；实例已停 |
| 泄漏扫描 | ✅ | 新增行零真泄漏（命中仅扫描模式自身）；apigateway/volceapi 全树 0 命中；全树其余命中均为 v7.12.47 基线既有（公开域名/测试夹具/sk- 词内误报） |
| tag 强移 v7.12.48 + push | ✅ | 2026-12-07 用户确认：tag c8f69e9（3bec38d 强移，origin 已更新）；origin/chore/release-7.12.49 已删 |
| 后续独立 PR：main 让位 7.12.49 / release→main 合并 | ⏳ | cloud.js fragment 冲突重放；provider-models 写契约全量 OpenAPI 入档（修复轮 Ruling 顺延） |

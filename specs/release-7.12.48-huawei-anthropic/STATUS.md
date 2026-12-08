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
| main 并入 release（冲突预解） | ✅ | 20eda4e：merge-base = main head（8c9f490），P2 岛迁移线零冲突吸收；sanitize/README 冲突取本线（I5a 修复版；README 旧 48 行作废删除）；合并后全量 **3546 passed / 0 failed** |
| provider-models 写契约全量 OpenAPI 入档 | ✅ | 779bf26（兑现修复轮 Ruling「顺延至 release→main 合并 PR」）：ProviderModelsRequest 增 anthropic 三态属性 + 修正生效通道 add/tag/enable + add 通道落盘差异 |
| Mac 生产上线 + 关键功能验证 | ✅ | 2026-12-07 用户指令：deploy 树 288758a→20eda4e；launchd bootout+bootstrap（kickstart 不换载旧定义，cwd 已证 deploy 树，新 PID 49368）；/api/metrics+dashboard 200；/v1/models 15/15 云条目带 anthropic 双标志；huawei 真实上游 /v1/messages 转换 live 200（thinking+text，usage 16/77，end_turn）；/v1/chat/completions 回归 200；全短名复测（同 key 同端点，间隔 1h+ 两轮）：4 模型中 3 个全链路 200，1 个持续上游 429 credit_quota_exceeded（Token Plan Person monthly）——模型级权益/配额绑定，非网关/非账户额度问题，网关如实包装透传；后续处置（用户指示）：该模型已从配置移除（specs+enabled 白名单），复验 huawei 全部可调用 id 均 200，429 不再出现；GPU idle 未扰动；鉴权走 security.db——进程内临时验证键（verify-71248-temp）创建→验证→revoke 硬删，token 全程不打印/落盘，剩余行数 0 |
| 池桥修复（用户生产实测发现） | ✅ | e18e443：Claude Code → fabric-flash 池 → 400 no_evidence——终审 I4 把池协议宣告限定为原生端点，而转换桥只接在 /v1/messages 直连入口，池路由的 anthropic 请求到不了桥（openai-only 上游池层恒 no_evidence）。修复（不动 forwarder 冻结核心）：dispatch 接桥（openai-only→转换桥，快照键切 openai_base）+ 桥加 suppress/timeout 契约 + catalog 声明按 anthropic_available + registry 云候选声明实时自愈（存量 openai-only 免迁移）。新 13 例 RED→GREEN，全量 **3559 passed / 0 failed**；生产部署 e18e443（PID 57354）后 Claude Code 同构请求实测：/v1/messages model=fabric-flash → 池 1 号候选 huawei-api/kimi-k3 → 转换桥 → **200**（thinking+text，usage 89/75，end_turn）；证据快照自愈为 {openai: declared, anthropic: declared} |
| 桥折叠修复（用户报多嵌套调用失败，查明与嵌套无关） | ✅ | 2026-12-08：日志实证路由/池/桥/转发全对（嵌套 id `dashscope/kimi-k3.1-pro` 正常解析归属），失败点是上游 Kimi K3 400 `tool messages need a resolvable tool name`。live probe 二分：透传路径（不经翻译）S/A/B/C 全 200（含无 name tool 消息——上游可按 id/序匹配）；桥路径逐形状二分：CC 主线形态（assistant `[text, tool_use]`）必现 400，其余形状全 200——根因=翻译把 assistant 文本拆成第二条 assistant 消息垫在 tool_calls 与 tool 结果之间。修复（TDD，5 例 RED→GREEN）：`_convert_messages` 折叠为单条 `assistant(content+tool_calls)`，空白文本回退 None；全量 **3564 passed** |
| 升版 7.12.50 终版 + tag | ✅ | 2026-12-08 用户裁决「全部统一走 50，50 后不再迭代」：release 分支 `__version__`→7.12.50，tag v7.12.50 锚定修复头；生产同步升版验证；版本线收束——release 48+49+50 全部内容经 #168 并 main，#170（让位 50）关闭，main 不再让位 |
| 升版 7.12.49 + tag 锚定 | ✅ | 2026-12-07 用户裁决「将这个版本升级到49」：本发布线（48 + 池桥修复轮 + OpenAPI 入档）升版 7.12.49，tag v7.12.49 锚定（48 = c8f69e9 评审版保持不动）；生产 deploy 树同步升版重启；连带 #169 让位 PR 由 49 改为 7.12.50（release 已占 49） |
| release→main 合并 PR | ✅ | **PR #168**（MERGEABLE 零冲突，合并权在用户）；遗留 minor 顺延两项（openapi 预设清单 9→10 计数、cloud.js Anthropic 标签区分） |
| 后续独立 PR：main 让位 7.12.49 | ✅ | **PR #169**（chore/main-yield-7.12.49，基于 fe6c7e2 stacked——先合 #168 再合 #169）：__version__→7.12.49 + README 让位占位行；import smoke 7.12.49 + infra 150 passed。原计划「cloud.js fragment 冲突重放」已由预合并 20eda4e 消化（#168 实测零冲突），无残留 |

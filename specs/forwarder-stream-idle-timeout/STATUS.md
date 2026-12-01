# forwarder committed 流超时解耦 — STATUS（7.11.4）

| 项 | 状态 | 备注 |
|---|---|---|
| 事故诊断 | ✅ 2026-11-24 | peer 会话（host-website-13）定位 + 本会话独立复核：池路径把 deadline 剩余预算当 urlopen/HTTPConnection timeout 下发——该参数是 socket 级「任意两次 recv 的最大静默间隔」，非总时长。tathr headers 秒回 → committed=True（§6.4 不可重放）→ 大请求（compact 20 万 token）prefill/长推理静默 > remaining → resp.read() TimeoutError → 流截断。request_log 实证：11-20 起 90 条 error=upstream_http_200+tokens_in=0，62 条落 55–95s 时长窗，69 条集中 pool:max/cloud:tathr/gpt-6.2-sol |
| 实现方案 | ✅ | peer B 方案（用户授权）：committed（headers 已到、即将转发客户端）后 socket 超时重置为独立 idle timeout——云端 = provider_cfg.timeout（tathr 600s），本地 Anthropic = 既有非池路径 300s；committed 前的 connect/headers 阶段仍用剩余预算（排队堆积防线不变）；§6.4 语义零变化。timeout=None（非池路径）行为原样（PR-14 其余部分仍冻结）。方案 A（改生产 YAML deadline_ms）不采纳——用户裁决「修复不得绑定配置迁移」 |
| TDD | ✅ | `tests/unit/proxy/test_forwarder_stream_idle_timeout.py` 2 例，真实本地 HTTP server（headers 即发 + body 静默 2.5s > 剩余 1.0s、< idle 8s）：云端/本地两路径旧行为 RED（upstream_stream_failed_after_commit / local_stream_failed_after_commit——正是生产错误串）→ GREEN |
| PR | ⏳ | 离线分支 `fix/7.11.4-forwarder-stream-idle-timeout`，**不合入生产**；Mac 端实施/评审（用户 2026-11-24 指派），合入仍统一 Linux 端 |
| 明确不做 | ✅ | Retry-After 透传（Responses 桥接）；Responses wire-call 独立预算；准入后剩余时间重算——均为最终评审裁决缓办项 |

## 执行记录

- RED→GREEN 于 sandbox 分支；`_relax_post_commit_timeout` helper（CPython 内部结构拿不到时静默退回旧行为）

## #42 轮（7.12.42，2026-12-01）：relax 覆盖本地 OpenAI 池路径 + #41 审查遗留收口

| 项 | 状态 | 备注 |
|---|---|---|
| 本地 OpenAI 池 post-commit relax | ✅ | `_forward_request_ex`（chat_handlers.py）在 upstream headers 已到、body 读取前放宽 sock 超时（PR-14 例外范畴内，用户 2026-11-24 授权 forwarder idle 相关路径；#42 工单明确）。流式与非流式共用单一插入点——非流式的客户端 header 在 body 读完才发，只在 headers_sent 后放宽仍会截断。suppress 未提交分支的错误体 drain 仍受剩余预算约束（快速失败语义不变）；非池路径 timeout=None 行为原样 |
| idle 取值统一 | ✅ | 新增 `forwarder._effective_post_commit_idle(idle, remaining)` = `max(remaining, idle)`：deadline 更长时不得被常量/provider timeout 静默收紧（#41 nit）。云端 = max(remaining, provider_cfg.timeout)、本地 Anthropic = max(remaining, 常量)、本地 OpenAI 池 = max(remaining, 常量) |
| 300 双处漂移收敛 | ✅ | `forwarder.LOCAL_STREAM_IDLE_TIMEOUT = 300` 单一常量：make_conn 非池缺省、本地 Anthropic relax、chat_handlers relax 三处共用；monkeypatch 常量即改全部生效值 |
| relax 静默失效补日志 | ✅ | 探针失败（拿不到 fp.raw._sock）→ debug；settimeout 失败 → debug；idle_timeout=None → warning + 回退常量（不再 float(None) TypeError 被 except 吞掉） |
| 回归测试 | ✅ | `tests/unit/proxy/test_forward_request_ex_post_commit_relax.py` 6 例（工单规定用例名）：流式放宽 / 非流式放宽 / 不低于 remaining / 单一常量 monkeypatch / 探针失败有日志 / None 不抛 TypeError。纯 fake conn/resp/sock，不建真 socket |
| 测试分层 | ✅ | `test_forwarder_stream_idle_timeout.py`（真实 localhost + sleep）挪至 `tests/integration/`，`pytest tests/unit/` 不再运行；finally 补 `server_close()` 释放监听 socket |
| 并发闸持有代价（记录） | ✅ | 已提交流在 relax 窗口内可持物理目标并发闸最长达 max(remaining, idle)（600s/300s 量级），期间同目标其他请求排队/被限流——这是「不截断已提交推理」换来的代价；同目标容量紧张时应优先调大池 deadline 或拆分目标，而非调小 idle。缓解因子：本地引擎（vLLM/llama.cpp）正常生成是持续吐流，idle 窗口只在长 prefill/思考期被消费 |
| PR-14 例外文档 | ✅ | CLAUDE.md Technical constraints 补记（2026-11-24 用户授权 forwarder idle 相关路径 + 本轮 chat_handlers._forward_request_ex 同范畴） |
| 生产侧证据 | ⏳ | 修复前基线：request_log 中 `error=upstream_http_200 + tokens_in=0` 的 committed 行数（部署后取数）；修复后同口径窗口为 0 才关 issue —— 需用户授权部署重启后取数 |

验证：unit+integration 全量（Mac）；Linux CPU-only 同 SHA 验收随 PR 执行。

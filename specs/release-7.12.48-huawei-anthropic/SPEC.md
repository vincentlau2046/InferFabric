# SPEC — release/7.12.48：huawei-api 预设 + Anthropic 接入协议转换

## 0. 裁决与边界（2026-12-07 用户）

- 旧 v7.12.48（AtlasFabric P0 接缝轮）作废；新 **v7.12.48 = v7.12.47 + 本 spec 全部内容**，tag 强移覆盖。
- 本轮只在 **Mac 端测试**；vince-pc 不进入（生产树红线）。
- **公开仓红线**：任何私有端点、密钥、个人启用模型清单不入仓；仓库只提供通用预设壳 + 占位符推荐模版。

## 1. 目标

- **F1** huawei-api 云厂商预设（通用元数据）+ 推荐配置模版（全占位符）。
- **F2** Anthropic 接入语义改造：per-model 接入开关（默认开）；上游 openai-only → 网关协议转换；上游双协议 → 直连（现状）；开关关 → 显式 501。
- **F3** 版本手术：release/7.12.48 分支（← v7.12.47）+ cherry-pick #141 + 版本行/README + 测试全绿后 tag 强移（推 origin 前再报备）。

## 2. 非目标

- forwarder 冻结核心零新增改动（唯一例外：cherry-pick #141 自带的 7 行 anthropic 云路径 sanitize 接线——该改动已在 main 经评审合入，非新造）。
- 本地路径（`anthropic_native` / `anthropic_bridge`）不动。
- 云端转换桥首版不做网关侧重试（客户端自重试）；不做 prompt caching / metadata 映射（translate 层既有边界）。
- main 侧版本让位（→ 7.12.49）与 release→main 合并：后续独立 PR，不在本 spec 范围。

## 3. 现状基线（v7.12.47）

- `/v1/messages` 云路径：`forwarder.forward_to_cloud(protocol="anthropic")`；`CloudModel.anthropic_available = bool(provider.anthropic_base)` 派生（cloud_discovery 三处）；openai-only provider → 501 + hint（forwarder.py B1 路径）。
- 可复用：`anthropic_translate.py`（Anthropic↔OpenAI 双向 + 流式 SSE 事件机）、`proxy/anthropic_bridge.py`（本地旁路样例）、outbound_credentials 出站键选择。
- 47 缺 #141：`proxy/anthropic_sanitize.py` 不存在 → cherry-pick 86dbff5 带入（模块 123 行 + forwarder 接线 7 行 + 测试 334 行）。

## 4. 设计

### F1 预设 + 模版

- `inferfabric/cloud_presets.yaml` 新增预设 `huawei-api`：`display_name 华为云 MaaS` / `icon` / `env_var IFF_HUAWEI_API_KEY` / `openai_base` **空** / `discovery: false` / **无 models**（端点与模型属用户配置，不入仓）。
- `docs/cloud-provider-template-huawei-api.md`：推荐配置模版，全占位符——base URL 形如 `https://<your-apig-endpoint>/v1`、短名→model_id 映射示例、`anthropic` 接入开关用法、discovery 说明。

### F2 接入开关 + 云端转换桥

- `CloudModel` 新增 `anthropic_access: bool = True`（状态配置 per-model 字段；缺省 True 向后兼容存量）；`anthropic_available` 派生改为 `access && (anthropic_base or openai_base)`，语义 = 「网关可接受 /v1/messages（接入侧）」。
- handler `/v1/messages` 云分支三分叉：
  1. access ∧ 有 anthropic_base → `forward_to_cloud(protocol="anthropic")`（现状直连）；
  2. access ∧ 无 anthropic_base ∧ 有 openai_base → **anthropic_cloud_bridge**（新）；
  3. 其余 → 501 + hint（现状）。
- `inferfabric/proxy/anthropic_cloud_bridge.py`（新，旁路，不碰 forwarder 核心）：
  sanitize（#141）→ `anthropic_to_openai_request` → POST `{openai_base}/chat/completions`（Bearer = outbound_credentials 出站键；timeout 取 provider 配置）→ 响应回译（非流式 `openai_to_anthropic_response`；流式 `SseToAnthropic` 事件机）→ `CloudResult`（供 RequestLog：route=cloud:\<provider\>、usage、ttft、duration）。
  请求 `model` 字段写云端真实 model_id（短名→model_id 映射沿用 cloud_discovery 解析）。
- Dashboard（cloud.js + 导入对话框）：模型行「Anthropic 接入」勾选（默认开）；provider 卡 Anthropic 徽标保持 = 上游协议能力，语义标注与「接入」徽标区分。
- API：模型启用/导入端点接受可选 `anthropic` 字段（缺省 true）；models 列表 API `anthropic_available` 语义随派生更新；api-spec 契约入库。

## 5. 测试计划（Mac-only）

- 单测（47 基线 + 新增）：translate 回归；bridge 三分叉路由（mock 上游）；`anthropic_access` 缺省/显式/关；预设解析（空 base 合法）；导入 API 字段。
- 全量：`.venv/bin/python -m pytest tests/unit tests/integration`（worktree CWD）全绿 + `import inferfabric` smoke。
- 运行冒烟：9180 隔离实例（独立 `IFF_STATE_DIR`；`_deps` 符号链接进 worktree）：真实 huawei-api 上游（配置从用户状态拷贝，不落仓）→ `/v1/messages` 流式 + 非流式 200 + 工具往返；`/v1/chat/completions` 回归 200。
- 门禁：constitution 四项（pytest 全绿 / import smoke / runtime smoke / fresh-context LLM 跨评审）。
- CC 端到端实测由用户执行（Claude Code 指向网关验证 huawei 模型）。

## 6. 交付序（TDD）

1. cherry-pick 86dbff5 → 基线全绿确认；
2. F1 预设 + 模版（含预设解析测试）；
3. F2 开关语义（RED→GREEN）→ 转换桥（RED→GREEN）→ handler 分叉 → API/UI；
4. 版本行 7.12.48 + README 48 行（47 基内容描述）；
5. 全量测试 + 9180 冒烟 + 跨评审 → 证据落 STATUS；
6. 报备用户 → `tag -f v7.12.48` → `push -f origin`（含删 origin/chore/release-7.12.49）；
7. 后续独立 PR：main 让位 7.12.49；release→main 合并（cloud.js fragment 冲突重放）。

## 7. 风险

- release→main 合并冲突面（cloud.js 已在 main fragment 化）→ 独立 PR 专门处理；
- 公开仓泄露面：spec/模版/测试全占位符，跨评审专项检查；
- translate 层「不映射」清单（caching/metadata）对云端上游同样适用 → 模版文档明示。

# release/7.12.48（huawei-api + Anthropic 接入转换）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 v7.12.47 基线上交付 huawei-api 预设（通用壳 + 占位模版）与 Anthropic 接入协议转换（openai-only 云上游可被 Claude Code 访问），发布为新 v7.12.48。

**Architecture:** handler `/v1/messages` 云分支三分叉（直连/转换桥/501）；转换桥为独立旁路模块 `proxy/anthropic_cloud_bridge.py`，复用 `anthropic_translate` + #141 sanitize，不碰 forwarder 冻结核心；per-model `anthropic` 接入开关存于 provider model_specs，缺省 True。

**Tech Stack:** Python 3.10 标准库（urllib/http.client）、yaml、aiohttp（vendored `_deps/`）、原生命令行测试（pytest via .venv）。

**Spec:** `specs/release-7.12.48-huawei-anthropic/SPEC.md`（本计划以其裁决与边界为准）

## Global Constraints

- 公开仓：任何真实端点、密钥、个人启用模型清单不得出现在任何 diff（预设/模版/测试全占位符）。
- forwarder.py 冻结核心零改动；唯一例外 = Task 1 cherry-pick #141 自带 7 行（main 已评审合入的既有改动）。
- Python 3.10+；不新增第三方依赖。
- 全部命令在 worktree 根执行；pytest 用 `/Users/Apple/Projects/InferFabric/.venv/bin/python -m pytest`。
- 提交信息：`feat(scope)/chore/...` 中文摘要，结尾 `Co-Authored-By: Claude Code <noreply@anthropic.com>`。
- 测试仅 Mac 端；不运行 operational 套件；不触碰 vince-pc。
- 版本行落点：`inferfabric/__init__.py` `__version__ = "7.12.48"`（Task 7 之前保持 7.12.47）。

## Review Focus

1. **带斜杠 model_id**（如 `vendor/model`）必须原样到达上游 `body["model"]`，且注册表短名/前缀键双键可达 → Task 4 (e)、Task 3 回归。
2. **接入关（anthropic=false）的模型绝不能静默走转换**：必须 501 + hint → Task 5。
3. **存量状态文件无 `anthropic` 键**：加载后必须等价于 True（CC 即插即用），保存回合不丢用户其它字段 → Task 3。
4. **上游 SSE 畸形帧/半帧**：必须跳过或缓冲，不得让网关抛异常断流 → Task 4 (d)。
5. **公开仓泄露面**：合并前对全 diff 做 `apigateway|volceapi|atlaswork|sk-[A-Za-z0-9]` 扫描，命中即阻断 → Task 9。

---

### Task 1: cherry-pick #141 + 基线确认

**Files:**
- Modify: `inferfabric/proxy/anthropic_sanitize.py`（新入，123 行）、`inferfabric/forwarder.py`（+7 行）、`tests/unit/proxy/test_anthropic_sanitize{,_forward}.py`（新入）

**Interfaces:**
- Produces: `sanitize_anthropic_body(body: dict) -> dict`（`inferfabric/proxy/anthropic_sanitize.py:45`，Task 4 消费）；forwarder anthropic 云路径 CC tool_addition 剥离 + tools 合并。

- [ ] **Step 1**: `git cherry-pick 86dbff5`（预期干净；冲突则停下报告）
- [ ] **Step 2**: 验证落位：`grep -n "def sanitize_anthropic_body" inferfabric/proxy/anthropic_sanitize.py` 且 `git show --stat HEAD | grep forwarder` 显示 +7
- [ ] **Step 3**: 基线绿：`.venv python -m pytest tests/unit/proxy -q` 全过
- [ ] **Step 4**: 无新提交（cherry-pick 自带提交）

### Task 2: F1 huawei-api 预设 + 推荐配置模版

**Files:**
- Modify: `inferfabric/cloud_presets.yaml`
- Create: `docs/cloud-provider-template-huawei-api.md`、`tests/unit/test_cloud_preset_huawei.py`

**Interfaces:**
- Produces: presets 键 `huawei-api`（display_name=`华为云 MaaS`、icon=🔴、env_var=`IFF_HUAWEI_API_KEY`、openai_base 空、discovery false、无 models）。

- [ ] **Step 1**: RED：`tests/unit/test_cloud_preset_huawei.py` — 用 cloud_discovery 的预设加载入口（grep `cloud_presets` 定位加载函数）断言上述五点 + 空串 base 合法解析
- [ ] **Step 2**: 跑测试确认 FAIL
- [ ] **Step 3**: cloud_presets.yaml 加预设块（置于 `anthropic` 预设后）
- [ ] **Step 4**: GREEN + 既有预设测试回归
- [ ] **Step 5**: 写模版文档：全占位符（`https://<your-apig-endpoint>/v1`、短名→model_id 映射示例 `vendor/<model>`、`anthropic` 开关说明、discovery 说明、「配置留在本机不入仓」提示）
- [ ] **Step 6**: `git commit -m "feat(cloud): huawei-api 预设壳 + 推荐配置模版（占位符，不入私有配置）"`

### Task 3: F2a `anthropic_access` 开关 + 派生语义 + 持久化

**Files:**
- Modify: `inferfabric/cloud_discovery.py`（CloudModel 字段、spec 合并/注册/发现四处构造、序列化）
- Test: `tests/unit/test_cloud_anthropic_access.py`（新）

**Interfaces:**
- Produces: `CloudModel.anthropic_access: bool = True`；注册表不变式——provider model_specs 含 `anthropic: false` 的模型，无论发现/白名单/spec-only 来源，注册表条目 `anthropic_access` 必为 False，且 `anthropic_available == access and bool(cfg.anthropic_base or cfg.openai_base)`。Task 5/6 消费。

- [ ] **Step 1**: RED：① 缺省 True（无 spec 键的 CloudModel）；② spec `anthropic: false` → 注册表（短名与前缀键）access=False、available=False（即便 provider 有 openai_base）；③ openai-only + access True → available=True（语义翻转点）；④ save_config→重载回合：false 保留、缺席=True、spec 其余字段不丢
- [ ] **Step 2**: FAIL 确认
- [ ] **Step 3**: 实现：字段 + `_merge_model_spec` 写入 + spec-only/白名单/发现构造点派生修正 + 序列化仅落 false（缺席即 True，状态文件不膨胀）
- [ ] **Step 4**: GREEN + `tests/unit` cloud 相关回归
- [ ] **Step 5**: `git commit -m "feat(cloud): per-model anthropic 接入开关（默认开）——可用性与上游端点解耦"`

### Task 4: F2b 云端转换桥 `anthropic_cloud_bridge.py`

**Files:**
- Create: `inferfabric/proxy/anthropic_cloud_bridge.py`
- Test: `tests/unit/proxy/test_anthropic_cloud_bridge.py`（新）

**Interfaces:**
- Consumes: `sanitize_anthropic_body`（Task 1）、`anthropic_to_openai_request/openai_to_anthropic_response/SseToAnthropic/sse_event_bytes`（`anthropic_translate.py`）、`select_outbound_api_key`（`outbound_credentials.py:18`）、`_CLOUD_UA`（`cloud_discovery.py:38`）。
- Produces: `forward_anthropic_via_cloud_openai(handler, data, provider_cfg, cloud_model, original_model=None) -> CloudResult`（Task 5 消费）。

- [ ] **Step 1**: RED（假 handler + monkeypatch 模块内 `urllib.request.urlopen`）：(a) 非流式 200：`body["model"] == cloud_model.model_id`（带斜杠原样）、Bearer=出站键、URL=`openai_base+/chat/completions`、anthropic 形响应经 `_send_json`、CloudResult.usage 映射 normalize 口径；(b) 流式：上游 SSE → Anthropic SSE chunked 帧、`message_stop` 收尾；(c) 上游 500：anthropic error 形透传、`CloudResult(status=500, committed=True)`；(d) 畸形 SSE 帧跳过不断流
- [ ] **Step 2**: FAIL 确认
- [ ] **Step 3**: 实现（镜像 `anthropic_bridge.py` 的 write_frame/分路径结构；sanitize → translate → POST → 回译；ttft 取首字节；异常路径 502 anthropic error 形）
- [ ] **Step 4**: GREEN
- [ ] **Step 5**: `git commit -m "feat(proxy): anthropic→openai 云端转换桥（旁路，不碰 forwarder 核心）"`

### Task 5: F2c handler `/v1/messages` 云分支三分叉

**Files:**
- Modify: `inferfabric/proxy/handler.py:1028-1041`（cloud 转发分叉点）
- Test: `tests/unit/proxy/test_anthropic_cloud_dispatch.py`（新）

**Interfaces:**
- Consumes: Task 3 `cloud_model.anthropic_access`、Task 4 桥函数、既有 `forwarder.forward_to_cloud`。
- Produces: 三分叉路由——access∧anthropic_base→直连；access∧openai_base→桥；否则 501+hint（RequestLog 均记 route=cloud:\<provider\>）。

- [ ] **Step 1**: RED（monkeypatch `forwarder.forward_to_cloud` 与桥函数）：① access+anthropic_base→直连被调、桥未被调；② access+仅 openai→桥被调；③ access=false（双端点齐备）→501、两者皆未调；④ 双端点皆无→501
- [ ] **Step 2**: FAIL 确认
- [ ] **Step 3**: 实现 handler 分叉（501 文案含「在提供方设置开启 Anthropic 接入」hint）
- [ ] **Step 4**: GREEN + `tests/unit/proxy` 回归
- [ ] **Step 5**: `git commit -m "feat(proxy): /v1/messages 云路由三分叉——直连/转换/显式 501"`

### Task 6: F2d API 载荷 + Dashboard 开关 + api-spec

**Files:**
- Modify: `inferfabric/proxy/handler.py`（models 列表 2895 区、provider/model 明细 3622/3684/3964 区、模型 spec attrs 更新端点——grep `supports_vision` 定位）
- Modify: `inferfabric/dashboard/js/cloud.js`（模型 attrs 面板 ~783 区加「Anthropic 接入」checkbox，走既有 attrs 端点）、`api-spec/openapi.yaml`
- Test: 扩展 `tests/unit/test_dashboard_cloud_attrs.py`

**Interfaces:**
- Consumes: Task 3 字段。
- Produces: models API 载荷含 `anthropic`（access）与 `anthropic_available`（派生）；attrs 端点接受可选 `anthropic`；UI 可按模型开关。

- [ ] **Step 1**: RED：attrs 端点接受 `anthropic` 并持久化；models API 双键齐备
- [ ] **Step 2**: FAIL 确认
- [ ] **Step 3**: 实现 handler 载荷 + cloud.js checkbox（复用 `cpm-cap`/`cpAttrs` 原生 checkbox 模式，无自制伪控件）
- [ ] **Step 4**: api-spec：模型 attrs/models 列表字段 + `/v1/messages` 501 语义注记
- [ ] **Step 5**: GREEN + dashboard 单测回归
- [ ] **Step 6**: `git commit -m "feat(dashboard): 模型级 Anthropic 接入开关 UI + API 载荷 + 契约入库"`

### Task 7: F3 版本行 + README 48 行

**Files:**
- Modify: `inferfabric/__init__.py:6`（→ `"7.12.48"`）、`README.md`（版本历史表补 48 行）

- [ ] **Step 1**: 版本行改 7.12.48
- [ ] **Step 2**: README 48 行：47 基内容（huawei-api 预设壳 + 模版、anthropic 接入语义 + 云端转换桥、#141 随迁），含门禁证据占位（Task 8 后回填）
- [ ] **Step 3**: `git commit -m "chore(release): 版本 7.12.48 + 版本史行"`

### Task 8: 全量验证 + 9180 冒烟

**Files:**
- Modify: `specs/release-7.12.48-huawei-anthropic/STATUS.md`（证据回填）

- [ ] **Step 1**: `.venv python -m pytest tests/unit tests/integration -q` 全绿（记录用例数）
- [ ] **Step 2**: `python -c "import inferfabric"` smoke
- [ ] **Step 3**: 9180 隔离实例：`ln -s` 主仓 `_deps`；临时 `IFF_STATE_DIR`（用 venv yaml 从用户真实状态仅提取 huawei-api provider 条目落盘，键值不打印）；网关鉴权按 `proxy/auth.py` 引导方式取本机 key；后台起 `EDGE_PROXY_PORT=9180`
- [ ] **Step 4**: 冒烟：`/v1/messages` 非流式+流式（anthropic 体，短名与带斜杠名各一）→ 200 且 anthropic 形；`/v1/chat/completions` 回归 200；停实例
- [ ] **Step 5**: 证据落 STATUS，`git commit -m "docs(spec): release/7.12.48 STATUS 证据回填"`

### Task 9: 跨评审 + 泄露扫描 + 收口（STOP 于生产合入前）

- [ ] **Step 1**: 全 diff `grep -nE "apigateway|volceapi|atlaswork|sk-[A-Za-z0-9]{8}"`（vs v7.12.47）零命中
- [ ] **Step 2**: fresh-context subagent 评审（constitution 门禁；按 [[subagent-routes-via-local-gateway]] 两次失败转自审并标注）；处置意见
- [ ] **Step 3**: 修复 + STATUS 收口 + push `release/7.12.48` 分支到 origin（tag 不动）
- [ ] **Step 4**: **停下向用户报备**：证据汇总 → 等确认后才 `tag -f v7.12.48` + `push -f origin v7.12.48` + 删 `origin/chore/release-7.12.49`

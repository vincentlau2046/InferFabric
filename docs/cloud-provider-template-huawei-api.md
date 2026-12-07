# 华为云 MaaS（huawei-api）推荐配置模版

> 本模版全部为**占位符示例**。实际端点、密钥、模型清单属于用户配置，保存在本机
> `~/.inferfabric/cloud_provider.yaml`，**不入 InferFabric 仓库**（公开仓红线）。

## 1. 预设说明

随 IFF 发布的 `huawei-api` 预设（`inferfabric/cloud_presets.yaml`）只含通用元数据：
名称「华为云 MaaS」、图标、密钥环境变量名 `IFF_HUAWEI_API_KEY`。端点与模型由用户按本模版在本机配置。

## 2. 推荐配置（占位符）

```yaml
# ~/.inferfabric/cloud_provider.yaml （节选，全部为占位符）
providers:
  huawei-api:
    openai_base: "https://<your-apig-endpoint>/v1"   # 你的 MaaS 网关端点（控制台获取）
    api_key: "${IFF_HUAWEI_API_KEY}"                 # ${VAR} 引用（推荐）：env 缺失时
                                                     # 空key 401 语义、引用留档，env 后补
                                                     # 重启即生效；密钥值永不入仓
    discovery:                                       # 手填清单则显式关（缺省开）
      enabled: false
    enabled_models:
      - "<short-name>"                               # 注册表短名（网关内调用名）
    models:
      "<short-name>":
        model_id: "<vendor>/<model>"                 # 上游真实模型 ID（可带厂商前缀）
        supports_vision: false
```

说明：

- `models` 的键是**注册表短名**（调用名），`model_id` 是**上游真实 ID**（转发时由网关覆写请求 `model` 字段）；二者不同时按此映射。
- `api_key` 推荐写 `${IFF_HUAWEI_API_KEY}` 引用而非裸值：加载时 env 缺失 → 运行期空 key（既有 401 语义）且引用在 save 往返中保留；env 补齐后重启生效。
- 端点若实现 OpenAI `GET /models`，可打开「自动发现」代替手填清单；手填清单请显式写 `discovery: {enabled: false}`（嵌套键，关闭状态 save 往返保持）。

## 3. Anthropic 接入（Claude Code 等接入端）

- 你的端点为 OpenAI 协议 only 时：网关自动做 **Anthropic → OpenAI 协议转换**（请求翻译 + 响应/SSE 回译），接入端无需感知上游协议。
- 按模型开关：提供方 → 模型 → 「Anthropic 接入」勾选（**默认开**）；关闭后该模型对 `/v1/messages` 显式 501。
- 若端点同时提供 Anthropic 协议端点，填 `anthropic_base` 即**直连转发**（不做转换）。
- 转换层边界（与本地路径一致）：不映射 prompt caching / metadata；工具往返（tool_use / tool_result）与流式 SSE 均支持。

## 4. 安全提示

- 密钥走 `IFF_HUAWEI_API_KEY` 环境变量或本机状态文件，永不写入任何仓库、日志或会话输出。
- 任何真实端点 / 密钥 / 个人启用模型清单不得提交进公开仓。

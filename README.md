# InferFabric — Blackwell 本地 AI 工作站的推理平台与统一 Gateway

> **为 NVIDIA RTX 5090 等 Blackwell 系列显卡的本地 AI 工作站设计——把单卡 GPU 变成一台统一推理服务器：推理平台 + 统一 Gateway，模型即插件，本地+云端统一，一个 API 管所有。**
>
> NVIDIA Blackwell（RTX 5090 / 5090D · NVFP4）· 推理平台 + 统一 Gateway · 模型即插件 · 三态 GPU 状态机 · 9 引擎适配器 · macOS Dashboard · 9 云端预设 · 双协议路由
>
> **产品主页**：[atlaswork.cn/inferfabric](https://www.atlaswork.cn/inferfabric/) · InferFabric 是 [AtlasWork](https://www.atlaswork.cn/)（Atlas 全栈 AI 工作站）产品家族的**本地推理底座**

---

## 定位

**InferFabric 是专为 NVIDIA RTX 5090 等 Blackwell 系列显卡的本地 AI 工作站设计的推理平台与统一 Gateway 平台。**

> **产品家族**：InferFabric 是 [AtlasWork · Atlas 全栈 AI 工作站](https://www.atlaswork.cn/)（`atlaswork.cn`）的**本地推理底座**。Atlas 平台自下而上打通算力、推理、技能、引擎与产品——产品（AtlasCode / AtlasOffice / AtlasComic）共享 AtlasHarness 引擎，向下由 **InferFabric 统一供给本地推理**。产品主页：[atlaswork.cn/inferfabric](https://www.atlaswork.cn/inferfabric/)。

这里的 Gateway 是有状态网关——不同于无状态转发代理，它管理模型进程生命周期（启动/停止/切换/睡眠/唤醒），不是 vLLM 包装器（多引擎适配器抽象），也不只是本地推理工具（统一管理本地+云端+多模态）。它把你的 GPU 从零散的推理环境变成一个**可编程的统一推理服务**，OpenAI + Anthropic 双协议统一入口 `:8999`。

**Blackwell 针对性**：NInfer 引擎的 NVFP4 权重 + NVFP4 KV cache 是 Blackwell 专属加速路径（SM 12.x）——RTX 5090 32GB 可跑 27B NVFP4 大模型（峰值显存 ~30.5GB）+ 600K+ token 级 KV 池 + MTP 投机解码；非 Blackwell 显卡可走 vLLM / SGLang / Ollama 路径（INT8/FP8 KV）。

核心差异化：

| 维度 | InferFabric | 替代方案 |
|---|---|---|
| 单卡多模型 | 三态 GPU 状态机（idle/exclusive/shared），自动切换，永不 OOM | 手动停旧启新，或一个模型占死 GPU |
| API 入口 | OpenAI + Anthropic 双协议同一端口 `:8999` | 每个引擎一个端口、一种格式 |
| 模型定义 | 一个 YAML = 一个模型（零代码） | 写启动脚本、配 conda env |
| 推理引擎 | 9 种适配器：vLLM/NInfer/SGLang/Ollama/Llama.cpp/ComfyUI/TTS/ASR/OllamaDaemon | 一种引擎一套工具链 |
| 云端代理 | 9 个预设 + 自动发现 + 同一 API 路由 | 每个云商一套 SDK/Key 管理 |
| 治理 | 重试/熔断/缓存/限流/超时/负载均衡/异常采集/全链路日志 | 无（直连引擎） |
| 管理界面 | macOS 风格 Dashboard（监控/切换/部署/OpenAPI 阅览） | 终端 curl 或 YAML 编辑 |

**设计哲学**：吃自己的狗粮。InferFabric 把本地模型暴露为 Anthropic 兼容 API——你可以把 `ANTHROPIC_BASE_URL` 指回本地 `localhost:8999`，用 Claude Code 驱动开发同时验证推理网关的兼容性和性能。反馈闭环即产品验证。**自 5.8.0 起是一条命令加 `--async` 即可启用生产级 aiohttp 异步引擎。**

---

## What It Solves

**The Problem**: Running multiple LLM models on a single GPU is painful. Model switching is manual. Cloud API keys are scattered in config files. Each client needs its own backend configuration.

**InferFabric solves this**:
- **Model switching without OOM** — Three-state GPU (idle/exclusive/shared) with safe transitions and health checks
- **One API, any model** — Every model—local vLLM/NInfer, local llama.cpp, or cloud OpenAI/Anthropic—is accessed through the same `/v1/chat/completions` or `/v1/messages` endpoint
- **API keys never in plaintext** — `${ENV_VAR}` auto-conversion, secrets stored in `chmod 600` file
- **Dashboard, not YAML editing** — macOS sidebar dashboard for model switching, monitoring, chat testing, and cloud provider management
- **Dual-mode proxy** — Threaded (stdlib, default) or async (aiohttp, `--async`), both with zero forwarding-core change

---

## Architecture

### 分层架构

```
┌─────────────────────────────────────────────────────────────────┐
│  CLI (./iff)                     Dashboard (:8999/)             │
├─────────────────────────────────────────────────────────────────┤
│  Proxy (:8999) — OpenAI + Anthropic 双协议                       │
│  ├─ 线程模式 (http.server, 默认)                                  │
│  └─ 异步模式 (aiohttp, --async, v5.8.0+ PR-19)                  │
│  ├─ Auth      → API key 验证                                    │
│  ├─ Cache     → temperature=0 响应缓存 (cachetools LRU)          │
│  ├─ RateLimit → DualGateLimiter (RPM + 并发)                     │
│  ├─ Anomaly   → AnomalyCollector 环形缓冲 (R9)                   │
│  ├─ Telemetry → RequestLog + Prometheus /metrics (R6)           │
│  └─ Replicas  → ReplicaSelector least_busy/round_robin (R7)    │
├─────────────────────────────────────────────────────────────────┤
│  Engine Adapter Layer — 模型类型无关的启动/停止/健康检查           │
│  ┌────────┬──────┬────────┬──────┬──────┬──────┬─────┬─────┐   │
│  │ vLLM   │NInfer│ SGLang │Ollama│ cpp  │Comfy │ TTS │ ASR │   │
│  └────────┴──────┴────────┴──────┴──────┴──────┴─────┴─────┘   │
├─────────────────────────────────────────────────────────────────┤
│  Process Managers — Docker / conda / subprocess 生命周期         │
├─────────────────────────────────────────────────────────────────┤
│  GPU 状态机 — idle → exclusive/shared → idle                    │
│  HealthMonitor — 去耦合健康检查 + 状态修正                       │
│  Watchdog — 模型异常自动重启                                     │
└─────────────────────────────────────────────────────────────────┘
```

### 引擎适配器（Engine Adapter）

每个 `type` 映射一个 `engine_adapter/*.py`，在 `__init__.py` 中注册：

| 引擎类型 | 适配器 | 启动方式 | 典型用途 |
|---------|--------|---------|----------|
| `vllm` | `vllm.py` | conda env + subprocess | 大模型推理（LLM/VL） |
| `ninfer` | `ninfer.py` | Docker container | NInfer 优化推理（NVFP4） |
| `sglang` | `sglang.py` | Docker/conda | SGLang 推理（RadixAttention） |
| `ollama` | `ollama.py` | HTTP to Ollama daemon | Ollama 模型 |
| `llama_cpp` | `llama_cpp.py` | subprocess (GGUF) | CPU 嵌入/重排序 |
| `comfyui` | `comfyui.py` | conda env + subprocess | 图像生成 |
| `tts_server` | `tts.py` | conda env + subprocess | TTS 语音合成 |
| `asr_server` | `asr.py` | subprocess | ASR 语音识别 |

每个适配器实现 `EngineAdapter` 接口（`base.py`）：
```python
def start(self, model: ModelConfig) -> int: ...
def stop(self, model: ModelConfig) -> bool: ...
def health_check(self, model: ModelConfig) -> bool: ...
def validate(self, config: dict) -> list[str]: ...
```

### 三态 GPU 状态机

```
idle ─→ exclusive   (one heavy model, full GPU)
  │
  └──→ shared       (many small models, coexist)
         │
         └──→ idle   (return to idle anytime)
```

Local models operate in one of three GPU modes. The gateway enforces safe transitions—you can't accidentally start two exclusive models.

The state machine is computed from actual service processes rather than a persisted flag, so **state never drifts**. HealthMonitor decoupled from state reconciliation eliminates race conditions.

### 代理路由链

所有请求到达 `:8999` 后经过统一的路由链：

1. **Auth** — API key 验证（YAML 密钥文件）
2. **Pool routing**（v7.0.0）— `iff/<pool>` 逻辑名 → 池选择（协议过滤 + 优先级回退，见[逻辑模型池](#逻辑模型池logical-model-poolsv700)）；无 `model_pools.yaml` 时直通
3. **Cache** — ResponseCache 精确匹配（`temperature=0` 且非流式）
4. **SWITCHING Guard** — 切换中模型 → 503 + Retry-After
5. **Local routing** — `find_model_by_served_name()` → 活跃模型直接转发，非活跃 auto-switch
6. **Multi-replica** — ReplicaSelector (`least_busy` / `round_robin`)
7. **Cloud routing** — CloudDiscovery → 零协议透明代理
8. **Unknown model** — 显式 404 + AnomalyEvent（无静默回退）

上游路径归一化（v5.8.0+，由 YAML `type` 字段自动驱动）：

| 入站路径 | 归一化目标 | 说明 |
|---------|-----------|------|
| `/v1/chat/completions` | `/v1/chat/completions` | OpenAI 标准 |
| `/v1/completions` | → `/v1/chat/completions` | 别名 |
| `/api/chat` | → `/v1/chat/completions` | Ollama 兼容别名 |
| `/api/generate` | → `/v1/chat/completions` | Ollama 兼容别名 |
| `/v1/messages` | `/v1/messages` | Anthropic 标准 |

### 双引擎模式（v5.8.0+）

| | 线程模式（默认） | 异步模式（`--async`） |
|---|---|---|
| 底层 | `http.server.ThreadedHTTPServer` | aiohttp 3.14.3 (`_deps/`) |
| 并发模型 | 每请求一线程 | 事件循环 + ThreadPoolExecutor(32) |
| 流式 SSE | 手工 chunked 分帧 | StreamResponse 原生分帧 |
| Connection | `Connection: close` | keep-alive（aiohttp 自管） |
| 回退 | — | 不传 `--async` 即回退线程版 |

---

## 模型即插件（YAML 插件系统）

添加模型 = 在 `models.d/` 放一个 YAML 文件。零代码。零配置键。

> 📖 **权威模型配置文档 → `[docs 指针] [models.d/README.md](models.d/README.md)`**
> 这里维护：字段/YAML 模板规范、**端口登记表（唯一权威）**、ninfer/vllm 等各类型字段说明、**「新增/删除/修改 YAML 必须同步更新 README」的强制规则**。配置 `models.d/*.yaml` 前请先查阅。
> ⚠️ 模型配置或其文档一旦更改，必须同步 `models.d/README.md`，否则视为配置漂移。

### 通用字段

```yaml
name: my-model               # ✅ 必填，必须与文件名（不含扩展名）一致
description: "..."           # 可选，人类可读描述
type: vllm                   # ✅ 必填，引擎类型（见下表）
gpu_role: exclusive          # exclusive | shared | none
model_type: llm              # llm | vl | omni | ocr | aigc | embedding | rerank | infra | tts | asr
quantization: NVFP4          # 量化格式字符串
peak_vram_mb: 30000          # 峰值显存，用于 OOM 保护
typical_vram_pct: 0          # 典型显存占比（0-100，comfyui 用）
modality: text-vision        # 可选，推导自 model_type
replicas: []                 # R7: 多副本端口列表
startup_timeout: 300         # 启动超时秒数
```

### 引擎类型 YAML 参考

#### vLLM

```yaml
type: vllm
gpu_role: exclusive
vllm:
  model_dir: my-model-name       # models/ 下的目录名
  served_name: my-model          # API 路由用的模型名
  port: 8005                     # 监听端口
  conda_env: my-conda-env        # conda 环境名
  gpu_memory_utilization: 0.92   # GPU 显存利用率
  max_model_len: 131072          # 最大上下文长度
  max_num_seqs: 4                # 并行请求数
  kv_cache_dtype: fp8            # KV 缓存精度
  kv_offloading_size: 0          # KV offload 大小（GB）
  extra_flags: >-                # 额外 vLLM 参数
    --enable-prefix-caching
    --enable-chunked-prefill
  extra_env:                     # 额外环境变量
    FLASHINFER_DISABLE_VERSION_CHECK: "1"
  model_id: my-model             # Docker multi-model 时的模型 ID
```

#### NInfer

```yaml
type: ninfer
gpu_role: exclusive
ninfer:
  served_name: Qwen38-27B-TXT
  weight_path: ~/models/ninfer-nvfp4/model.ninfer  # 权重路径
  docker_image: ninfer:accept-map-v2                 # Docker 镜像（当前部署线：接受并映射 disable_parallel_tool_use + thinking.display=updates）
  port: 8007
  container_name: iff-ninfer-my-model
  max_context: 204800           # 最大上下文
  kv_capacity: 0                # KV 容量（0 = auto）
  kv_dtype: nvfp4               # KV 缓存精度
  weight_precision: NVFP4       # 权重精度
  max_concurrency: 4            # 最大并发
  default_max_tokens: 32000     # 默认最大输出 Token
  prefill_chunk: 4096           # Prefill 分块大小
  pending_timeout_ms: 600000    # 请求排队超时
  enable_mtp: true              # MTP 投机解码
  draft_tokens: 4               # 草案 Token 数
  enable_lm_head_draft: false   # LM Head Draft
  startup_timeout: 120
```

#### SGLang

```yaml
type: sglang
gpu_role: exclusive
sglang:
  model_dir: Muse-Glimmer-NVFP4
  served_name: muse-glimmer
  port: 8006
  conda_env: ""                 # 空 = 用 Docker
  docker_image: lmsysorg/sglang:dev-muse-glimmer
  mem_fraction: 0.90            # GPU 显存比例
  context_length: 163840        # 最大上下文
  max_running_requests: 8       # 最大并行请求
  cpu_offload_gb: 16            # CPU offload
  enable_lmcache: true          # 启用 LMCache
  extra_env:
    SGLANG_DISABLE_CUDA_GRAPH: "0"
```

#### Ollama

```yaml
type: ollama
gpu_role: shared
ollama:
  model_name: llama3.2          # Ollama 模型名
  port: 11434                   # Ollama 守护进程端口
```

> Ollama 需要先启动 `ollama_daemon` 基础设施服务。

#### Llama.cpp

```yaml
type: llama_cpp
gpu_role: none                  # CPU-only
llama_cpp:
  model_path: ~/models/gguf/model.gguf  # GGUF 文件路径
  port: 11441
  threads: 8
  context_size: 8192
  gpu_layers: 0                 # GPU 层数（0 = 纯 CPU）
```

#### ComfyUI

```yaml
type: comfyui
gpu_role: shared
conda_env: comfyui              # 引擎通用字段
port: 8188
working_dir: ~/ComfyUI
health_url: http://localhost:8188/system_stats
health_check_timeout: 180
extra_flags: --enable-manager
```

> ComfyUI 不使用嵌套的 engine-specific 字典，字段在顶层。

#### TTS Server

```yaml
type: tts_server
gpu_role: shared
tts_server:
  conda_env: qwen3-tts
  port: 8880
  working_dir: ~/services/TTS-Server
  health_url: http://localhost:8880/health
  health_check_timeout: 180
  start_cmd: python -m api.main
  extra_env:
    TTS_BACKEND: official
    TTS_LOAD_ALL_MODELS: "true"
```

#### ASR Server

```yaml
type: asr_server
gpu_role: shared
asr_server:
  conda_env: sensevoice
  port: 8881
  working_dir: ~/services/funasr-asr
  health_url: http://localhost:8881/health
  health_check_timeout: 120
  start_cmd: funasr-server --model sensevoice --device cuda --port 8881
  extra_env:
    MODELSCOPE_CACHE: ~/models/funasr
```

#### Ollama Daemon（基础设施）

```yaml
type: ollama_daemon
gpu_role: none
ollama_daemon:
  port: 11434
  health_url: http://localhost:11434
  data_dir: ~/.ollama
```

> 这是一个基础设施服务，不消耗 GPU 资源，为 `type: ollama` 模型提供后端。

---

## 场景预设调优（iff tune）

为模型定义「场景」——命名的一组引擎参数预设，运行时一条命令（或 Dashboard 一次点击）切换。三层架构保证**模型 YAML 永不被改**：

```
models.d/<model>.yaml              ← 第 1 层：启动真相（default = 此值；对 tune 只读）
models.d/scenarios.yaml            ← 第 2 层：场景定义侧车（单一真相源，进 git）
~/.inferfabric/active_scenarios.yaml ← 第 3 层：应用层（机器本地，只由 tune 写入，带文件锁）
```

- **default 一等化**：default ≡ 模型 YAML 当前值。无应用条目 = default；`iff tune <model> default` 无条目且模型未运行 = no-op；有漂移（手改 YAML 后）= 清条目 + 重启使新值进容器。
- **启动即读**：`switch()` 部署非活跃模型前重读磁盘「YAML + 应用层」——长驻代理的内存不会启动旧场景。
- **展示读磁盘**：CLI / Dashboard / API 的「当前场景」一律直读应用层文件（`status().scenario_active`），不读代理内存。
- **单写者 + 文件锁**：应用层只由 `tune.apply` 写入（`fcntl.flock` 排他锁覆盖写文件 + 重启临界区），并发写者串行化；其余工具链只读。
- **kv_capacity 是场景可选字段**（ninfer 白名单含它，v6.1.1+）：场景写它即覆盖模型 YAML 固定池，不写=沿用。**TXT/VL 全场景一律 0（auto，v7.10.2 起）**：v3 引擎新规划器带 1GiB headroom 策略，显式 kv 稍超预算即启动 FATAL（qwen3.8-27b NVFP4 KV 实测 ≈23.8KiB/token），auto 由引擎按剩余显存自取池顶（TXT ≈583K / VL ≈388K tokens）。场景 C×W 池顶超出即「超卖」——预期行为（满载由引擎 preempt 兜底），`iff tune` 仅 ⚠ 提示、不阻塞。
- **draft>1 自动冒烟**：`draft_tokens > 1` 的场景应用后自动跑一条短请求冒烟，失败自动还原上一次配置。
- **场景变更事件日志**：每次生效的 apply（写应用层/重启/回滚，含失败路径）发一行 JSON 结构化事件 `[tune-event]`（from→to 场景、关键参数、池顶/超卖、MTP 冒烟、状态）——CLI 跑走 stdout、Dashboard 走 systemd journal；可按时间戳与 `/api/request_log`、指标日志 join，做「场景参数 × 指标」关联分析，持续优化部署参数。

### 当前场景定义（NInfer 双模型；TXT 2026-10-09 重校准，VL 2026-11-03 big-batch 调 C5·256K；TXT/VL 2026-11-04 起 kv 全场景 0=auto）

| 场景（使用档位） | Qwen38-27B-TXT（kv auto≈583K） | Qwen38-27B-VL（kv auto≈388K） |
|------|------|------|
| **short-ctx** 低延迟 | C6 · 131072 · MTP draft=2 · 超卖 25.0% | C5 · 131072 · MTP draft=3 · 超卖 ~68% |
| **small-batch** 顶窗批处理 | C3 · 262144 · MTP draft=3 · 超卖 18.0% | C2 · 262144 · MTP draft=3 · 超卖 ~34% |
| **big-batch** 长窗批处理 | C5 · 168000 · MTP draft=1 · 超卖 27.1% | C5 · 262144 · MTP draft=3 · 超卖 ~236% |

> 场景名 = 使用档位（并发/用途），**不代表窗口大小**（small-batch 反而是顶窗长档）。
> VL 2026-11-03: 仅 big-batch 调 C5 · 262144（池顶 1310720，超卖 ~236%），short-ctx/small-batch/default 维持原值；default = 模型 YAML 当前值：TXT C4 · 155000 · draft=1；VL C3 · 262144 · draft=3。kv_capacity 全场景 0（auto）——v3 引擎显式 kv 受 1GiB headroom 预算约束，稍超即启动 FATAL，故一律交引擎自取池顶。
> 场景字段白名单（ninfer）：`max_concurrency / max_context / default_max_tokens / prefill_chunk / enable_mtp / draft_tokens / kv_capacity`（越界自动钳制）。

### 用法

```bash
./iff tune                            # 列出所有模型及其场景
./iff tune Qwen38-27B-TXT             # 该模型场景清单 + 当前 live 值
./iff tune Qwen38-27B-TXT short-ctx   # 预览 diff → 确认 → 自动重启（~3-6s，在途请求 503 + Retry-After）
./iff tune Qwen38-27B-TXT big-batch --dry   # 只预览（不写盘、不重启）
./iff tune Qwen38-27B-TXT default     # 回到 YAML 基线（有漂移则重启生效）
```

Dashboard 推理页模型卡有 **⚙ 场景** 按钮：三阶段模态框（选场景 → diff/告警预览 → 应用），全走 `POST /admin/tune`（进程内，与 CLI 同一临界区），不直接改文件。

> ⚠️ VL 模型（Qwen38-27B-VL）的场景切换不会主动执行——按约定需先申请、由用户切换（见 `CLAUDE.md`）。

---

## 逻辑模型池（Logical Model Pools，v7.0.0）

`models_pools.yaml`（`IFF_DATA_DIR` 下，热加载）定义逻辑名 `iff/<pool>`，把一个逻辑模型映射到一组按优先级排序的本地/云端候选。客户端只依赖逻辑名——物理模型升级、故障回退对客户端完全透明；OpenAI `/v1/chat/completions` 与 Anthropic `/v1/messages` 同一逻辑名入口。

**核心性质**：

- **默认惰性**：不创建 `model_pools.yaml` 时全部新代码路径零激活（`iff/` 前缀检查 + 空快照直通），`/v1/models` 与直连行为与旧版完全一致
- **协议兼容过滤**：候选按声明协议（`declared_protocols`）+ 探测证据（PROBED）筛选；网关不解析会话负载（历史块是否被目标模型接受由模型/provider 自身处理）
- **VL 软优先**：带图请求把 vision-capable 候选（本地 `model_type: vl` / 云 `supports_vision: true`）排到尝试链前面，其余候选仍按优先级参与 — 没配置 VL / 无可用 VL 时纯优先级正常调用。注：池内唯一 VL 候选在云侧时（`allowed_locations` 含 cloud），带图请求的 home 位置随偏好移到云 — 图像会合法出网到该 VL 候选
- **本地候选只用已启动端口**——池调度**绝不自动启动本地模型**
- **跨本地/云回退默认关闭**：逐池显式 `allowed_locations: [local, cloud]` 才开启
- **物理目标容量门**：同一物理目标跨池/跨直连共享 DualGateLimiter 并发预算（`acquire_target`），不重复计费
- **已提交不重放**：响应向客户端提交任何字节后永不重试/切换（`committed` 信号贯穿传输层）
- **错误信封固定文案**：上游错误体/凭证只进日志，客户端只见统一错误码（如 `upstream_http_503`）
- **热加载**：`SIGHUP` / `POST /reload-config`；文件损坏/不可读时保留上一份好快照（三态重载）

### 故障回退（固定错误动作表，spec §6.2）

| 上游结果 | 动作 |
|---|---|
| 200 | 成功；RequestLog 记录**物理**模型（本地 served_name / 云端 model_id）+ cloud_provider |
| 连接失败 / DNS / 不可达 | 立即切下一候选（受预算约束） |
| 429 | 尊重 Retry-After（支持秒数与 RFC 7231 HTTP-date）重试原目标——同目标重试**不占回退槽位**（每候选全程 1 次）；等待 >30s、超 deadline 剩余或已重试过 → 切下一候选，**绝不按截断值提前重试** |
| 5xx（未提交） | 最多重试原目标 1 次，之后切下一候选 |
| 401 / 403 | 端点冷却 60s（按 endpoint_fingerprint，双协议共享——凭证级故障）+ 切下一候选 |
| 400 / 404 / 422 / 内容安全 / 501 | **终止，不回退**（确定性错误，换候选也无解）；404 额外隔离端点 30 分钟 |
| 400 `parallel_tool_use_not_supported`（v7.10.4） | 例外：判定候选**引擎能力不匹配** → 切下一候选（如云端候选接受该字段），不冷却端点（引擎只拒这一请求形状）；全部候选不兼容 → 干净 503 `pool_unavailable` 信封 |
| 已提交任何字节 | 永不重试/切换；流中断上报截断遥测 |

统一预算（7.11.3 起）：`max_attempts` 计**不同候选的首试**（回退槽位）；同目标重试（429 等待 / 5xx 一次）不占槽位，由每候选全程 1 次的上限约束——槽位用尽后的同目标重试仍被允许（对齐动作表本意，旧版被预算截断不发生）。每请求的循环尝试总数 ≤ 2×`max_attempts`（Responses 桥接的native+翻译双 POST 属单次尝试内的物理请求，不在此计数）。`deadline_ms` 是尝试循环的预算判定（限流排队、Retry-After 等待与已耗时均计入）；单次传输超时按准入时剩余时间下发，个别尝试可在 deadline 后收尾（既有传输层行为）。准入失败（容量门超时/候选冷却中）**不消耗**槽位。冷却期过半后以**半开单飞探测**恢复（同一端点并发只放一个探测请求）。`max_attempts` < 候选数的配置在解析层**自动扩展**有效槽位至全覆盖并告警——部署零配置变更（用户裁决 2026-11-24），YAML 对齐为可选整理。

### 配置示例

```yaml
schema_version: 1
revision: 7                     # registry 管理，勿手改
pools:
  fast:
    enabled: true
    allowed_locations: [local]  # 跨本地/云回退默认关闭：显式加 cloud 才开
    accept_declared: true       # 显式接受管理员声明证据
    max_attempts: 2             # 回退槽位下限（不同候选首试；同目标重试不占槽位；低于候选数时解析层自动扩展并告警）
    deadline_ms: 60000
    candidates:
      - id: qwen-small
        priority: 1
        kind: local
        model_name: qwen-small
        declared_protocols: [openai, anthropic]
        # features 字段已退役（7.10.0）：读时容忍，不构成任何路由行为
      # 跨云回退示例（需 allowed_locations 含 cloud）：
      # - id: ds-flash
      #   priority: 2
      #   kind: cloud
      #   provider: baidu-codingplan
      #   model_id: deepseek-v4-flash
      #   declared_protocols: [openai]
```

### 管理

管理面端点见 [Model Pools (admin)](#model-pools-admin)；Dashboard「模型池」TAB 可视化同一能力（截图见 [Dashboard](#dashboard-v7104)）：顶部已配置调用树 + 四组常驻池卡，卡片单动作内联编辑（替换/上移/下移/删除/新增候选/高级池参数，每动作独立 preview→apply CAS 门禁）、候选链运行态（服务中/未启动/冷却/隔离倒计时/最近失败）、延迟心跳与故障时间线、接入片段（OpenAI/Anthropic 复制即用代码）。`/v1/models` 列出启用池为 `{"id":"iff/fast","owned_by":"iff-pool"}`。

---

## Cloud Provider Presets

9 pre-configured cloud providers with one-click setup:

| Provider | Discovery | Protocol |
|----------|-----------|----------|
| 百度千帆 Coding Plan | Spec | OpenAI + Anthropic |
| 火山方舟 | Auto | OpenAI |
| 阿里百炼 | Auto | OpenAI |
| DeepSeek | Auto | OpenAI |
| 智谱AI | Auto | OpenAI |
| Moonshot (Kimi) | Auto | OpenAI |
| OpenAI | Auto | OpenAI |
| Anthropic | Spec | Anthropic |
| Custom Relay | Manual | OpenAI + Anthropic |

API Keys are never stored in plaintext—automatically converted to `${ENV_VAR}` references and persisted in a `chmod 600` secrets file.

---

## Dashboard (v7.10.4)

A macOS-inspired sidebar dashboard for model management, monitoring, and multi-engine inference:

| | |
|:---:|:---:|
| **Overview — GPU metrics + model cards** | **Inference — model lifecycle & engine metrics** |
| ![Dashboard Overview](docs/screenshots/00-dashboard-overview.png) | ![Inference](docs/screenshots/03-inference.png) |
| **Monitor — 统一时间档位三卡（功耗/Token/延迟）** | **Model Pools — 调用树 + 候选卡片内联编辑** |
| ![Metrics](docs/screenshots/04-metrics.png) | ![Model Pools](docs/screenshots/06-model-pools.png) |
| **Cloud providers management** | **Anomaly detection** |
| ![Cloud Providers](docs/screenshots/02-cloud-providers.png) | ![Anomaly](docs/screenshots/05-anomaly.png) |

**Features**:
- Sidebar navigation（总览/推理/监控/部署/云端/异常）
- Live status rail: GPU memory · GPU load · GPU temp · VRAM · System memory · CPU
- Overview: model card grid with macOS-icon-box layout, status badges, start/stop controls, live snapshot freshness (ETag / 304 + TTL single-flight cache)
- Monitor: **6-KPI 2×3 panel**（KV Cache · Batch Size · Seq Length · TPOT ms · TTFT s · Throughput）, GPU time-series ring buffer (3s sampling)
- **统一时间单位语义（分钟/小时/天/周，整体弃用 月）**：三张带档位卡按钮同词同序——功耗/电费 小时/天/周（周 = 近 90 天 · 7 天周桶，双轴单网格：左 W 固定 0–600 + 右温度 nice 步长，累计电量/电费逐点直连）；Token 用量 分钟/小时/天/周（60min·12×5min / 24h·24×1h / 30d·30×1d / 90d·13×1周）；模型延迟趋势 分钟/小时/天（60min·12×5min / 24h·24×1h / 30d·30×1d，严格定值桶数）
- Monitor 三卡：功耗/电费（上）、Token 用量 = 本地/云端双 scope 并排 + Cache Hit Rate 徽标（统一走 `/api/token-curve`）、模型延迟趋势 = TTFT/TPOT 逐桶分位（P50 / P50+P95）双卡，桶内空 → connectNulls
- **Engine-agnostic token stats**: DB-sourced instead of engine Prometheus counters — works across vLLM / sglang / ninfer; `/api/engine_metrics` route exposes per-model KV cache, batch size, sequence length, latency & throughput
- **Two-scope token charts**: local engine vs. cloud provider consumption split side-by-side
- Inference model card **⚙ 场景** control: three-phase modal — pick scenario (`GET /admin/tune/scenarios`) → diff/warning preview (`/admin/tune/preview`) → apply (`POST /admin/tune`, in-process + file lock); card badge shows the live scenario read straight from the applied-layer file
- Cloud provider management: CRUD, auto-discover, connection test, API key masked-then-expanded forwarding
- 模型池 TAB（v7.5.0 运营视图重构 → v7.10.3 卡片内联）：顶部已配置调用树（五态徽标 + 双链路着色 + 行共享 subgrid 跨行对齐 + 故障时间线展开）；四组常驻池卡，**卡片单动作内联编辑**——替换/上移/下移/删除/新增候选/高级池参数（max_attempts/deadline_ms/accept_declared）全部收进候选卡，每动作独立走 preview→apply 门禁（validate + dry-run + CAS expected_revision，409 冲突横幅）；接入片段（OpenAI/Anthropic 复制即用，含 ACL 与 /v1 提示）；单池 enabled 原子开关（CAS 冲突 409 → 提示刷新）；双主题对比度 ≥4.5:1 真实浏览器门禁
- Anomaly detection: top-N anomalies with severity classification
- Dual-protocol routing: local vLLM/sglang + cloud OpenAI-compatible, unified via YAML engine-type aliases
- Dark mode (default) + light mode, typography hierarchy, WCAG AA contrast
- OpenAPI 3.1.0 spec viewer（📖 link in top bar, 37 endpoints）

---

## 安装

### 依赖

InferFabric 是单文件 Python 应用，运行时依赖 `aiohttp` + `cachetools`（及 aiohttp 生态的传递依赖）。`requirements.txt` 已 pin 全部版本。

```bash
git clone https://github.com/vincentlau2046/InferFabric.git
cd InferFabric
pip install -r requirements.txt
```

> **本地开发（vendored 依赖）：** 仓库根目录的 `_deps/`（未提交到 git）是 vendored 依赖快照。若存在，`proxy_manager` 启动时会优先把它插到 `sys.path` 前面，**无需 pip install**。克隆获取不到 `_deps/`，请用上面的 `pip install -r requirements.txt`。

### Python 与 GPU 环境

- **Python 3.10+**
- **vLLM 0.24**（不要升级——适配器针对此版本调优）
- NVIDIA GPU + CUDA（推理引擎自身依赖，非 InferFabric 直接依赖；Blackwell RTX 50 系列可获得 NVFP4 专属加速，其他代显卡可用 vLLM/SGLang/Ollama 路径）
- 各引擎按需安装：vLLM / NInfer / SGLang / Ollama / ComfyUI 等

### 启动

```bash
./iff status                                    # CLI（线程模式，stdlib http.server）
python3 -m inferfabric.proxy.handler --async    # 生产异步引擎（aiohttp, :8999）
# Dashboard: http://localhost:8999
```

---

## Quick Start

```bash
# View all models
iff status

# Switch to a model (auto-start if stopped)
iff switch gemma4-31b-vl

# Return to idle
iff switch idle

# Dashboard at http://localhost:8999

# Start with async engine (v5.8.0+)
python3 -m inferfabric.proxy.handler --async
```

---

## API Endpoints

### Core

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/` | macOS Dashboard |
| `GET` | `/health` | Simple health `{"status":"ok"}` |
| `GET` | `/status` | GPU state, active services, health |
| `GET` | `/models` | All configured models |
| `GET` | `/v1/models` | OpenAI-compatible model list |
| `GET` | `/system` | System info (CPU, RAM, uptime) |
| `GET` | `/api/snapshot` | Full state snapshot (state + models + history + token stats) |
| `GET` | `/api/metrics` | Aggregated request metrics (JSON, 24h window) |
| `GET` | `/metrics` | Prometheus text format (R6) |
| `GET` | `/api/request_log` | Request log history (R1) |
| `GET` | `/api/token-stats` | Historical token usage |
| `GET` | `/api/token-curve` | Token curve data（`?granularity=minute\|hour\|day\|week`，双 scope local/cloud） |
| `GET` | `/api/power` | GPU 功耗/电费（`?gran=hour\|day\|week`，双轴 W/温度） |
| `GET` | `/api/latency` | 模型延迟趋势（`?window=minute\|hour\|day`，TTFT/TPOT 逐桶分位） |
| `GET` | `/api/anomalies` | Structured anomaly events (R9) |
| `GET` | `/engine_metrics` | Engine-level metrics (with `?model=`) |
| `GET` | `/watchdog_status` | Watchdog fail counts + running state |
| `GET` | `/history` | Switch history (last 30) |
| `GET` | `/api/openapi.json` | OpenAPI 3.1 specification |
| `GET` | `/vllm_metrics` | vLLM-specific metrics |

### Inference

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/v1/chat/completions` | OpenAI-compatible chat |
| `POST` | `/v1/completions` | → alias for `/v1/chat/completions` |
| `POST` | `/v1/messages` | Anthropic-compatible messages |
| `POST` | `/api/chat` | → alias for `/v1/chat/completions` |
| `POST` | `/api/generate` | → alias for `/v1/chat/completions` |
| `POST` | `/v1/embeddings` | Embedding requests |
| `POST` | `/v1/rerank` | Reranking requests |

### Control（本机零凭证 — issue #47 单人工作台）

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/switch` | Switch model `{"model":"gemma4-31b-vl"}` |
| `POST` | `/stop` | Stop a shared service |
| `POST` | `/reset` | Force reset to idle |
| `POST` | `/reconcile` | Fix state.db vs reality |
| `POST` | `/reload-config` | SIGHUP hot-reload (config + cloud) |
| `POST` | `/sleep` | L2 sleep: discard weights, rapid wake |
| `POST` | `/wake` | Wake a sleeping model |
| `POST` | `/deploy` | Deploy a new model |
| `POST` | `/pull` | Pull a remote model |
| `POST` | `/admin/cache/toggle` | Toggle response cache on/off |
| `POST` | `/admin/gpu-clear` | Clear GPU CUDA state |
| `GET` | `/admin/tune/preview` | Scenario preset diff preview `?model=&preset=` |
| `POST` | `/admin/tune` | Apply scenario preset `{"model","preset","restart"}` (in-process, file-locked) |
| `GET` | `/admin/tune/scenarios` | Model scenario list + current active `?model=` (reads applied layer) |

### Model Pools (admin)

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/admin/model-pools` | 池定义 + revision + 证据态 + 校验问题 + 三态运行状态（`configured`/`load_error`）+ `raw`（编辑器读-改-写基底，防丢数据） |
| `POST` | `/admin/model-pools` | 原子更新（CAS，body 携带 `expected_revision`） |
| `POST` | `/admin/model-pools/validate` | 静态校验（零出网、零副作用） |
| `GET` | `/admin/model-pools/status` | 每池双协议当前选择视图（含排除原因） |
| `GET` | `/admin/model-pools/runtime` | 每池每候选运行态：active（本地=已启动/云=已发现）、cooling（冷却/隔离剩余与原因、半开探测）、last_attempt（v7.1.0） |
| `POST` | `/admin/model-pools/dry-run` | 给定协议/能力 → 候选选择/排除原因（零副作用）；v7.1.0 起支持 `config` 参数预览编辑态而非已发布快照 |
| `POST` | `/admin/model-pools/toggle` | 服务端原子翻转单池 `enabled`（CAS） |

### Cloud Admin (admin)

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/admin/cloud/presets` | Provider presets list |
| `GET` | `/admin/cloud/providers` | List providers |
| `POST` | `/admin/cloud/providers` | Add provider |
| `DELETE` | `/admin/cloud/providers` | Remove provider |
| `POST` | `/admin/cloud/reload` | Reload cloud config from disk |
| `POST` | `/admin/cloud/discover` | Run discovery now |
| `POST` | `/admin/cloud/test` | Test provider connection |

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `EDGE_PROXY_HOST` | `127.0.0.1` | Proxy bind address |
| `EDGE_PROXY_PORT` | `8999` | Proxy listen port |
| `EDGE_AUTO_SWITCH` | `1` | Auto-switch on request (v6.0 默认开)。优先级：显式 env > `iff.yaml` 的 `auto_switch.enabled` > 默认开。推理 tab 网关控制卡的"自动切换"开关可即时翻转（`POST /admin/auto-switch/toggle`，免重启）并持久化到 iff.yaml；env 显式设置时 UI 提示重启后回到 env 值 |
| `EDGE_HEALTH_CHECK` | `60` | Health check interval (seconds) |
| `EDGE_ASYNC_WORKERS` | `32` | Async mode executor threads (PR-19) |
| `IFF_CACHE_ENABLED` | (YAML) | Override cache enabled (via env) |
| `IFF_STATE_DIR` | `~/.inferfabric` | Data directory (state.db, logs, secrets, cloud_provider.yaml)；解析序 `IFF_STATE_DIR` > `MACFABRIC_STATE_DIR`(旧名) > `~/.inferfabric` |
| `IFF_DASHBOARD_DIST` | (关) | **AtlasFabric dist 优先伺服开关**（P0 接缝，缺省关）：置 `1` 且 `inferfabric/dashboard/dist/index.html` 存在时，`/` 整页伺服 AtlasFabric 构建产物（单文件，token 注入契约不变），否则走 fragments 装配（legacy 控制台）。dist 经 atlasfabric 仓 `scripts/dist-sync.sh` 入库，随下次网关重启生效；strangler「旧页随时可用」——P1 真页就绪前生产保持缺省关 |
| `IFF_DASHBOARD_ISLANDS` | (关) | **AtlasFabric island 接缝开关**（P1b，缺省关）：置 `1` 时 legacy 控制台壳不变，`ISLANDS` 注册表内已入库岛 bundle（`dashboard/dist/islands/<name>.js`，dist-sync 来源）的对应 fragment 换为「挂载点 + 外链 module script」，legacy 该页 JS 不再内联；bundle 缺失逐岛回退 legacy。岛静态资源路由 `GET /dist/islands/<file>`（仅顶层 .js/.css，穿越拒绝）与开关无关常开 |
| `IFF_OPERATIONAL_CONFIRM` | (关) | Unlocks operational tests (real GPU) |
| `NOTIFY_SOCKET` | — | systemd sd_notify socket path |
| `CLOUD_PROVIDER_KEY_*` | — | Per-provider API key env vars (auto-detected) |

---

## Port Map（当前部署）

> 📖 **端口唯一权威登记 → `[models.d/README.md](models.d/README.md)`（端口登记表）**
> 下表仅为概览，可能滞后；**端口分配/冲突排查一律以 `models.d/README.md` 端口登记表为准**。新增/删除/改端口时必须同步更新 models.d 文档（强制规则）。

| Port | Service | Engine | GPU Role |
|------|---------|--------|----------|
| 8003 | qwen3-vl-4b | vLLM | shared |
| 8004 | ovis-ocr2 | vLLM | shared |
| 8005 | gemma4-31b-vl | vLLM | exclusive |
| 8006 | muse-glimmer-vl | SGLang | exclusive |
| 8007 | Qwen38-27B-TXT | NInfer | exclusive |
| 8008 | qwen36-35b-vl | vLLM | exclusive |
| 8009 | Qwen38-27B-VL | NInfer | exclusive |
| 8188 | comfyui | ComfyUI | shared |
| 8880 | tts-qwen3 | TTS | shared |
| 8881 | asr-sensevoice | ASR | shared |
| 11434 | ollama-daemon | Ollama | none |
| 11441 | bge-m3 | Llama.cpp | none |
| 11442 | bge-reranker-v2-m3 | Llama.cpp | none |
| **8999** | **Proxy** | **HTTP** | **—** |

---

## CLI Commands

```bash
./iff status              # GPU state + active services
./iff models              # List all models in models.d/
./iff switch <model|idle> # Switch model (auto-starts if stopped)
./iff stop <model>        # Stop a shared service
./iff reset               # Force reset to idle
./iff reconcile           # Fix state.db vs reality
./iff history             # Switch history
./iff pull <url>          # Pre-download model
./iff list-downloaded     # List downloaded models
./iff sleep <model>       # L2 sleep: discard weights, wake in ~3-6s
./iff wake <model>        # Wake a sleeping model
./iff tune [model] [preset]   # Scenario preset tuning: list / preview / apply (auto-restart)
```

---

## Recovery

```bash
./iff reset                          # Force to idle
./iff reconcile                      # Fix state.db
bash scripts/iff-recovery.sh --full  # Nuclear: SIGKILL all + nvidia-smi -gpu-reset
```

---

## Version History

| Version | Date | Highlights |
|----------|------|------------|
| **v7.12.49** | **2026-12-02** | **#141 kimi 400 修复（#153）+ AtlasFabric P1b/P2 岛接缝（#151/#154/#156/#157）**。① `fix(proxy)`：anthropic 云路由发上游前净化 body——CC ≥2.1.333 内联的 `tool_addition` 块剥离、`tool.definition` 并入顶层 `tools`（按 name 去重、同名仅移除块）、空 content 丢消息、相邻同角色合并、顶层无 tools 自动新建；无 `tool_addition` 时恒等返回（外发体逐字节不变）；纯函数 `inferfabric/proxy/anthropic_sanitize.py` + forwarder 接线 +7 行（OpenAI 路径与 PR-14 冻结核心不动，PR #152 重复实现已收敛关闭）。Mac 端 E2E：fabric-max → kimi 长上下文连续 200，当日 400 归零。② **P1b 岛接缝**：`ISLANDS` 注册表（security:auth）+ `_island_snippet`（挂载点 + 外链 module script，router 壳契约 K4 不变）+ `IFF_DASHBOARD_ISLANDS` 开关缺省关 + bundle 缺失逐岛回退 legacy；`GET /dist/islands/<file>` 静态路由（containment：仅顶层 .js/.css、穿越 404、与开关无关常开）；`/admin/security/*` 4 op + 8 schema 契约入库（三态分立 active/policy/enforced、一次性明文 key 仅创建响应返回）。③ **P2 槽位1**：`ISLANDS` += anomaly（data-sub=anomalies，单岛缺失独立回退——多岛 strangler 语义）+ `GET /api/anomalies` 契约入库（since/limit 封顶 500/category/severity，AnomalyEvent 9 字段与 handler/anomaly_collector 实现逐项核对）。④ **P2 槽位2**（#156）：`ISLANDS` += connect（data-sub=connect，三岛装配/独立回退）+ `/admin/connect/{status,apply,rollback}` 契约入库（`expected_revision` CAS 乐观锁 409 不自动重试、`confirmed:true` 显式确认、`key_id`+一次性 `api_key` 且 invalid_key 统一 400 不回显、untrusted peer/host/origin 三门禁 403，与 connect_handlers.py/platform/clients.py 逐项核对；:9180 活端点实证 body 形状符合契约）。⑤ **P2 槽位3**（#157）：`ISLANDS` += packs（data-sub=packs，四岛装配/独立回退）+ `/admin/packs/*` 7 路径 13 schema 契约入库（`_admin` 零凭证门禁仅 403——untrusted host/origin；uninstall 409 仅 {affected_pools} 载荷豁免；status 进行中条目 affected_pools 补键+回归钉；custom capability 服务端白名单 llm/vl/embedding 为有意 delta；无下载字节数/百分比契约明示，UI 不得伪造进度）。门禁：岛接缝单测 14 契约 RED→GREEN；vince-pc 9180 隔离实例真实 HTTP 三相 13/13 + 单岛独立性 7/7 + 三岛 6/6；各 PR CI ubuntu ×2 SUCCESS；岛开关缺省关，生产行为不变（随下次网关重启生效）。(+ #150 规划 §5.4 P1 架构定型清单 K1–K5 docs) |
| **v7.12.48** | **2026-12-02** | **AtlasFabric P0 接缝落地：dist 优先伺服 + 环境开关（缺省关）**。InferFabric 侧承接 AtlasFabric 前端线（独立仓 atlasfabric，规划 steering/atlasfabric-plan.md v1.1 定稿）：① `dashboard.get_html()` 支持 dist 优先——`inferfabric/dashboard/dist/index.html` 存在（经 atlasfabric 仓 `scripts/dist-sync.sh` 入库，console-v0.1.0 首批 +20 行骨架）即整页伺服，缺失走 fragments 装配（strangler 回退面，行为不变）；② **`IFF_DASHBOARD_DIST` 开关缺省关**（#147）——P0 骨架不得接管生产控制台，P1 真页就绪后部署环境显式置位再切，生产 8999 保持 legacy 控制台；③ 启动缓存 / `/reload-config` invalidate / `_serve_dashboard` token 注入（`__TOKEN_STATS__`）契约对 dist 不变（单文件构建恰好一个 `</head>`）；④ README 环境表勘误（数据目录 env 实为 `IFF_STATE_DIR`）+ 补 `IFF_DASHBOARD_DIST`/`IFF_OPERATIONAL_CONFIRM` 行。门禁：TDD `test_dist_serving.py` 5 契约（优先/缓存/回退/热重载失效/开关缺省关）RED→GREEN，tests/unit/dashboard **611 passed**；9180 隔离实例验收 PASS（独立 IFF_STATE_DIR，HTTP 200 / 236,880 B / dist 三标记命中 / legacy 壳 0 处），生产 8999 未触碰；specs/atlasfabric-p0/ SPEC+STATUS 落盘（#144/#146）。 |
| **v7.12.47** | **2026-12-02** | **#74 CI 兜底首跑收口（fresh-VM 时钟锚定）**：CI 首跑暴露两个环境耦合 RED——① 裸 `pytest` 不带 `python3 -m` 前缀时 CWD 不入 sys.path，3 个 config 测试模块收集即 ModuleNotFoundError → pyproject `[tool.pytest.ini_options]` 加 `pythonpath = ["."]` 声明式兜底（随 #136 合入，7.12.45）；② 全新 CI VM 的 `time.monotonic()` 基点接近 VM 启动（读数 71.86s），model-pool 事件测试以绝对小值 now=100..154 注入 CooldownStore → `age_s = 71.86 − 154 = −82.14` RED（开发机 uptime ≫ 注入值故双端从未暴露）→ 注入钟改锚定 `time.monotonic()` 相对偏移（base−200+i），事件恒在快照钟过去侧，断言语义（age_s ≥ 0、环封顶 50、fp 映射）不变。本 PR = ②单独入 main（#136 于 17:00 合入，未含 17:06 的修复提交）。证据：补丁钟 monotonic≡71.0 复刻 CI RED(−83.0)→GREEN；Mac 全套 unit 3275 passed；vince-pc 同 SHA unit+integration 3427 passed（仅已知 zsh 基线 1 例）。 |
| **v7.12.35** | **2026-12-01** | **7.12.34 生产反馈修复（hotfix）**：① 二级 Tab 高亮不跟随选择 —— `UITabs.apply` 只翻 aria-selected/hidden 不动 `.on` 类，池 Tab/引擎 Tab/厂商 chips 高亮永久停在初始选中（门禁此前只验 aria 漏掉视觉层）；修复 + 三类 tab 组高亮断言入门禁。② 能力包托管本地模型名称显示 pack- 内部名 —— 快照模型条目补顶层 `served_name`，模型页卡片/状态页活跃卡/引擎指标卡头/空闲快捷项主名一律显示有效路由名（内部名留 title 提示，控制面动作仍锚定内部名）；`list_models` 顶层字段回归测试钉住。RED→GREEN 全程；dashboard 602 全绿；全量与浏览器门禁见 PR。 |
| **v7.12.34** | **2026-12-01** | **#112 独立终审 Minor 修复（6 项中 5 项落地，1 项为署名规范今后执行）**：① 推理预算超物理总量时刻线钉右端但改虚线 warn 样式 + 提示「超出物理总量」（此前与「预算=总量」无法区分）；② 可读性门禁恢复模型页单行断言（路由目标换行不裁切、模型页省略号+详情兜底分工）；③ 能力包 degraded/removed/available 终态中文标签，degraded 属失败邻接给 warn 徽章（不再裸显英文原文）；④ 引擎指标空闲空态恢复「模型页启动」指引，195px 紧凑空态横向内边距收窄保持 ≤80px；⑤ 清理死 CSS（`.cpm-check-ph`、`.use-kpi-val .use-kpi-sub`）。RED→GREEN 钉测试 + 探针证明门禁能抓回归；全量 3370/0；未部署。 |
| **v7.12.33** | **2026-11-30** | **Dashboard P1c-2 / P2**：配置策展模型名完整换行且单次触控只切换对应模型，厂商管理脱离窄表格；用量趋势补同源文本表，真实模型与厂商归属可读，空值费用不冒充零；状态页维护操作渐进披露，接入 Base URL 可复制，能力包显示安装中/失败/已安装与同卡重试。主机负载使用一分钟 loadavg 按核归一，采集失败为 null 而非 0；Apple 统一内存按物理总量画条、预算同尺标记，压力与 NVIDIA 真零照实展示，缺测轨隐藏并在详情保留不可用说明。新门禁 `dashboard_p2_telemetry.cjs` 16/16；P1c-2 16/16；转发核心零改动、未部署。 |
| **v7.12.32** | **2026-11-30** | **Dashboard 四页布局（P1c-1）**：接入/设置行不再占 12 列栅格的一格；路由池全宽、候选名称独立换行、同行操作底边对齐；模型去重复标题，保留云端计数，指标无数据呈紧凑状态；遥测带按可见段分列，空闲卡不随邻卡拉伸，异常消息可换行。`dashboard_p1c1_pages.cjs` 基线 RED、Mac 16 组与全隐专项通过。未部署。 |
| **v7.12.31** | **2026-11-30** | **Dashboard 请求工作台 + 共用窄屏壳（P1b）**。请求页：筛选带移出卡头为独立 `#reqToolbar` 行（1024/768px 标题被压成 16px 逐字竖排的根修；标题/计数一行）；表格 th/td 补 `data-col`，≤720px 窄屏列优先级（时间/状态/模型保留，tokens/dur/cache/agent 隐藏 —— 纯 CSS 视口响应，不写回用户选列）；详情行恒含完整模型名 + 客户端 + 耗时/Tokens/缓存（被隐藏/截断列的唯一完整值去处，键盘 Enter 与触屏点按均可达）；模型/客户端单元格 max-width + ellipsis，`#reqTable` 局部滚动护栏（721–1100px 过渡带页面不横滚）。共享壳：`.if-topbar` 加 min-width/overflow 护栏，≤720px 隐藏同步时间/版本号、≤480px brand 只留 logo —— 390px 六区页面级横滚（实测 scrollW 418>390，唯一元凶 topbar）根修。保留契约：用户选列 localStorage、固定窗口翻页、Live、键盘展开焦点跨重建（F 期）、切换历史/异常共用空态。门禁：新增 `dashboard_workbench_p1b.cjs`（4 视口 × 双主题 + 195px=390@200% 专项：几何/窄屏列/详情兜底/选列契约/键盘焦点/翻页/六区不横滚）对 pre-fix main RED、修后 8/8+专项 PASS。整分支终审（0C/8I/2M）修复轮：窄屏渲染层列优先级（I1，跨断点 matchMedia 重渲）、详情换行 + 窄屏 table-layout:fixed + 单一滚动器（I2）、列/Live 入卡头保工具栏 ≤64px 两行（I3）、标题防挤压 + 计数省略号（I4）、同步时间省略号保留非隐藏（I5）、≤360 顶栏紧凑保控件可视可点（I6）、表格滚动位置跨重建保持（I7）、门禁响应同步（I8）；tabs/readability 门禁回归 8/8；dashboard 单测 568 全绿（+17）；全量 unit+integration 3309/0；转发核心零改动、无迁移。 |
| **v7.12.30** | **2026-11-30** | **云端模型缓存命中价格（price_cache_hit）**。三价口径补全：输入/输出/缓存命中。① `cost_of_row` 缓存感知计价：`(tin−cached)×price_input + cached×price_cache_hit + tout×price_output`，`price_cache_hit ≤ 0 = 未配置 → 命中部分按输入价保守计费`（公式精确退化为旧口径，账目不漂移；0 不表示缓存免费——高命中路线按 0 计会系统性少算）；异常行 `cached > tin` 钳零防负成本；② MetricsAggregator 实时样本补记 `tokens_in_cached`，`/api/token-curve` 云端桶费用与 monitor_report 同走 `cost_of_row`（消灭双计价口径）；③ spec 全链路：`update_model_spec`（float/清除）→ `_serialize_providers` 落盘（0 合法值）→ GET providers 回填 → `_merge_model_spec` 合并 → `to_api_dict` caps 暴露；④ `_prices_fingerprint` 含缓存价（改价即作废报告缓存）；⑤ 面板属性弹窗增「缓存命中价格」输入（数据驱动两行改动）。数据链路复用既有 `normalize_usage` 双协议归一（OpenAI cached_tokens ⊆ prompt_tokens；Anthropic cache_read 单列），零新解析。20 例 RED→GREEN 回归钉死；转发核心零改动、无迁移。 |
| **v7.12.29** | **2026-11-30** | **P1a 终审修复（#105 内）**。三处 Important + 一处复级 Important 修复，全部 RED→GREEN 钉测试：① `UITabs.bind` 点击委托爬 `closest('[data-tab-id]')` —— 点 tab 内计数徽标不再丢击（合成 target 回落 getAttribute 兼容）；② 路由页重建后 `_poolTabsApi.sync(_poolSel)` 对齐 bind 内部态 —— 行内锚点切换后「点回原池」首击不再被去重早退丢弃；③ 目录惰性预热排除 tab 手势（`primeGesture` 检查 `closest('[role="tab"]')`）—— 点按/键盘 roving 聚焦 tab 不再触发 catalog GET，切 Tab 零网络请求契约成立（面板其他区域的手势预热维持 A2 设计）；④ 云端厂商 chips 复用 `UITabs.bind`（新增 `opts.filter` 允许名单挡外来 data-tab-id）—— 方向键/Home/End roving + 焦点跟随可用，替换只认 click 的手写委托。门禁 `dashboard_tabs_p1a.cjs` 补两盲区：chips 键盘 roving 步骤（修前 RED）+ 路由页 tab 手势零取数（catalog 专表计量 + 键盘隔离指针路径，修前 RED）；tabs 门禁 8/8、readability 门禁 8/8、dashboard 单测 551 全绿（+5）、全量 unit+integration 3292/0；转发核心零改动、无迁移。 |
| **v7.12.28** | **2026-11-30** | **Dashboard 页内 Tab（P1a，#105）**。模型页引擎/厂商 Tab：纵向「独占/共享/空闲」三分组退役为页内 Tab（引擎固定序 ninfer→vllm→sglang→llama_cpp→ollama→comfyui→tts→asr，未知引擎字母序 + `other` 兜底，云端恒末位；默认选中 = 固定序首个含运行/休眠模型的引擎 → 首个存在引擎 → cloud；角色信息保留在模型卡）。路由页池名 Tab：每池卡包 `mppanel-<pool>` tabpanel（tab=池名、label `fabric-<名>`、未配置位带「未配置」badge；默认 = 首个启用且有候选的池 → 首个存在池；存储值消失回退默认；`_inline` 行内会话锚点池自动切中恢复操作上下文；链路树视图维持全量）。云端厂商 chips（>1 厂商才出现，`iff_cloud_provider` 持久化，未选中厂商卡 hidden）。共享基建：`UITabs` 助手（aria tablist + roving tabindex 键盘导航 + localStorage 持久化/回退 + `applyRoot`/`sync` 重建协同）。契约：切 Tab/切厂商零取数零写请求（结构签名不含 Tab 态）；轮询重建后选中态与焦点保持；tab↔panel aria idref 闭合。门禁：新增 `tests/interactive/dashboard_tabs_p1a.cjs` 浏览器门禁（模型默认选中/键盘跟随/跨刷新持久化/池删除回退/零取数/重建保持/aria 链路/390px 横滚不溢出）修前 pre-Tab main RED / 修后 4 视口 × 双主题 8/8 PASS；dashboard 单测 546 全绿（+23）；全量 unit+integration 见 STATUS；转发核心零改动、无迁移。 |
| **v7.12.27** | **2026-11-30** | **Dashboard 可读性修正（#103，7.12.26 发布前补验阻塞项收口）**。真实拼装 HTML + 全拦截合成样本（11 个命名空间长 ID、双协议、多池）在 4 视口 × 双主题补验：7.12.26 路由候选两列时目标名被挤到 **0px**（7.12.25 CSS 对照 277px）、云模型 ID 274px 落 124px 单元格跨列互压。修正：① 候选卡名称独占行、标签/优先级/协议下沉副行、操作独立末行，两列改由容器宽度 `auto-fit` 决定（内宽不足两张 260px 自动单列）；② 云厂商卡全宽、模型行 = 勾选+名称（省略）+「详情」展开（完整 `provider/model_id`、池归属、协议证据，`details` 键盘可达）；长 ID 的完整值不再仅靠 hover；③ 目录惰性预热触发的面板重建按 id 保焦点（此前键盘用户一进面板即丢焦点）。门禁：新增 `tests/interactive/dashboard_readability.cjs` 浏览器几何门禁（名称实宽 >0、控件不出卡、邻格不相交、1440 横排、键盘开/指针关、一次手势恰一次写、零越界请求）修前 RED / 修后 8/8 PASS；受影响 171 例全绿；全量 3254 passed / 0 failed；转发核心零改动。Linux 回执 B1 基线清单、B2 回归契约、N1–N4 处置落 STATUS/需求文档；P0 通过前不打 v7.12.26 tag。 |
| **v7.12.26** | **2026-11-29** | **Dashboard UX 优化轮（视觉精修 P0，方案 A 三项）**。① 模型页云端模型聚类横放：`.cpm-list` 改 grid 两列固定（`repeat(2, minmax(0,1fr))`）+ chip 收缩约束（`max-width: fit-content`、`.cpm-item` nowrap、`.cpm-id` max-width 160px）——11 个可路由模型不再纵向列表挤压；② 路由页池名独占首行：`.mp-pool .if-card-hdr` flex-wrap + `.if-card-title` `flex: 1 1 100%; order: -1`——池名/状态灯/操作组分行，池名不再换行；③ 用量页模型分解只呈现真实模型：`monitor_report.model_identity` 解析 route 真实目标（`pool:<池>/cloud:<provider>/<model>` → 真实模型，命名空间斜杠 `split("/",1)` 保留；`pool:<池>/local:<model>` → 本地模型；裸 local + `fabric-*` 池逻辑名归 unknown），`usage.js` 前端过滤 unknown——池逻辑名（fabric-lite/max/flash）不进模型分解（现场证据：池逻辑名行全为 503/401 失败、route=local 裸写、0 tokens）。门禁：回归 4 例 TestModelIdentityPoolSemantics、targeted 545 全绿、全量 3250 passed / 4 failed（均为既有环境基线族：tomlkit 缺失 ×3 + 本机无 /bin/zsh ×1，分支改动不涉）、隔离实例（7.12.25 生产库副本）截图验证两处布局、vince-pc 签收 PASS（SHA 对位 + PR-14 零字节）、转发核心零改动。 |
| **v7.12.24** | **2026-11-29** | **Dashboard UX v3 · F 期（收官）：视觉与可达性打磨 + 休眠代码清理 + 文档收口**。F1 视觉打磨：新增 `--accent-ink` 双主题令牌（dark `#241309` 配品牌铜 `#d98e6e` 实算 ≈6.86:1，light `#fff` 配 `#b45a3c` 4.70:1，均达 WCAG AA ≥4.5:1——旧 `#fff` 在 dark 铜底仅 ≈2.6:1），5 处 accent 底前景改引令牌（::selection/.btn-pri/.cp-preset.selected + routing/usage 内联分段回退链）；`--radius-card: 10px` 卡片圆角统一令牌；`.if-table` 行高 40px（B2 行展开点击热区）；系统操作「Reconcile→对账」术语中文化。F2 可达性（B 期 deferred 收口）：请求行展开键盘可达——`req-row` tabindex=0 + aria-expanded 反映展开态，reqTable keydown 委托 Enter/Space 翻转聚焦行（Space preventDefault 防滚动，其余键忽略）。F3 休眠清理（D 期 M6 deferred 收口）：monitor.js 1399→约 470 行——功耗卡/Token 图/延迟卡/Agent 卡渲染与 renderMonitor 总装注册全删（宿主 DOM 已于 D2 退役；「DOM 无宿主 + 端点无其他消费方」双证据裁决），认领流全链/切换历史/引擎 KPI 三条活线保留（usage.js data-claim→getAgentStats→openClaimModal→iff-agents-changed 原样）；/api/device_power 前端消费方收敛至 usage.js（/api/token-curve、/api/latency 保留服务端路由，面板已无消费方）。F4 文档收口（B 期 deferred 收口）：openapi `/api/request_log` 两态文档（legacy + B1 window 模式全参数/400 语义/安全投影/错误恒 null）+ CLAUDE.md 数据目录环境变量勘误（实为 IFF_STATE_DIR，解析序 IFF_STATE_DIR > MACFABRIC_STATE_DIR 旧名 > ~/.inferfabric）。终审修复轮（同发布内）：I1 请求行跨渲染保焦（Enter 展开后焦点不落 body）；I2 着色底选中态/状态徽章文字达 AA（`--accent-strong`/`--ok-ink`/`--warn-ink`/`--crit-ink` 双主题令牌，对比度引擎扩展 color-mix 背景实算）；I3–I6 openapi 两态边界/校验语义分述 + OpenAPI 3.1 可空并集统一 + 凭证表述对码。门禁：F1 对比度引擎测试（三 :root 令牌层合并解析 + accent 底前景对全扫 ≥4.5:1 双主题 + 6 例 RED→GREEN）；F2 4 例 vm（harness 增 closest 命中桩/keydown 步骤/preventDefault 计数）；F3 2 例静态钉（死线不回流+活线不误删）+ activation 3 行为测全绿 + v2 时代 7 钉按存留契约改写；全量 3246 passed；浏览器门禁 50 检查两连绿零 console error（F 增：accent-ink 双主题实算对比度、行键盘展开+跨渲保焦（sqlite 种子真行）、40px 行高、10px 卡圆角、monitor 死注册缺席+死数据源行程内零取数、着色底选中导航 AA、对账术语）；转发核心零改动、无迁移无写入。 |
| **v7.12.25** | **2026-11-29** | **修复 #97：含 `/` 的 model_id 注册表键字符串解析误判收口**。两处只读视图改以 `CloudModel.provider/.model_id` 对象属性为准、不做键字符串拆分/过滤：① 池目录 `_cloud_entries()` 仅认前缀键（`key == f"{cm.provider}/{cm.model_id}"`）——opencodex 类上游的命名空间模型（`kimi/k3.1-pro`、`atlaswork/gpt-6.2-sol`）短键曾被 `partition("/")` 拆出幽灵 provider 条目（provider=kimi）与真实 provider 名下幽灵模型（atlaswork/gpt-6.2-sol，进池后运行期上游 404），用户池编辑器选中幽灵候选被 `_compile` 剔除表现为「添加模型不生效」；② GET `/admin/cloud/providers` 全局 models 数组改按 `(provider, model_id)` 对象属性去重——旧 `"/" in mid: continue` 过滤把 kimi 整类模型从可路由列表漏报（同接口 per-provider 字段 #72 口径本已正确，自相矛盾）。discovery 双键注册与 dispatch/selector 查表不动（/v1/models 短名调用面兼容）。门禁：issue 验收 3 条 + 处理重复 1 条 RED→GREEN（test_catalog TestCloudSlashModelId 3 例 + test_provider_models 1 例）、既有 model_pool/provider 470 全绿、全量 3250 passed、隔离实例对 opencodex 真上游实测（catalog 幽灵 provider 全灭：providers 仅 {atlaswork, opencodex}、atlaswork/gpt-6.2-sol 幽灵消失、opencodex/kimi/k3.1-pro 在位；全局 models 5→11 回收 kimi/k3、k3-256k、k3.1-pro、k3[1m]、kimi-for-coding、atlaswork/gpt-6.2-sol 且无重复；与 :8999 运行实例修复前后对照取证）；转发核心零改动。 |
| **v7.12.23** | **2026-11-29** | **Dashboard UX v3 · E 期：路由页视图切换 + 配置路由收拢（E1+E2）**。E1 模型池面板补设计缺口——卡片/链路树双视图切换（`.mp-view-seg` 分段控件，视图态存模块内、轮询重建保持所选视图，无效模式静默忽略；154 项既有测试映射 RED 清单后仅此一项为真实缺口）。E2 配置路由收拢三块：**(A) 网关控制卡迁设置页**（LRU 缓存/自动切换开关 + 速率限制只读徽章自模型页迁 #/config/sys，ids 与 data-action 不变；新增关于卡=版本/快照 rev/OpenAPI 链接；模型页旧位撤除零重复操作位；v2 时代 5 个钉旧位用例改钉新位）；**(B) 模型页在池提示 + 云端模型区**（本地模型卡 join `GET /admin/model-pools` 本地候选出「池名·优先级」chip + 「在池 N →」跳 #/routing，云端候选绝不落本地卡；可路由模型清单自配置区·云端迁模型页·云端模型组——按厂商分组卡（已连接 pill=key_env_set）+ 行级可路由开关（复用 doCpmToggle）+ 已入池提示（join 云端候选 target=provider/model_id），「模型页只管模型、配置区只管连接」；goto-deploy 改走 router.navigate('config','packs')，router 为唯一导航入口）；**(C) 终审 deferred 三项收口**（嵌套 fragment 缺失降级改 `section.view-sub.on` 可见占位；cloud.js hashchange 关全部云模态（浏览器后退不残留）；store.restoreTab 兜底校验旧键对应元素存在——LOW-1 白屏守卫）。门禁：E1 +4（TestViewToggle）；E2-A 新 test_config_routes.py 14 例 RED→GREEN（fragment 位置 3 + settings.js 行为 9 + 标题 2）+ settings harness 扩展（attrs/snapshot 读源/forceRefresh，向后兼容）；E2-B 新 test_cloud_models_page.py 11 例（首个 cloud.js vm harness）+ primary_discipline harness 路由化 +6 例；E2-C +4（fragment_integrity 2 / cloud_models_page 1 / router 1）；E 浏览器门禁（隔离实例 + headless Chrome，31 检查 · console 零 error）抓出关于卡版本读不存在的 'system' 键（真实 store 只有 fetchSnapshot 归一化的顶层 version，#navVer 同源）→ renderAbout 改读顶层键 + 测试种子对齐真实 store 形状；终审修复轮：cpm-toggle label 双触发两处守卫（行文本首击读旧值＋合成 input click 双 POST → 只认 checkbox 自身 click，4 例 vm + 门禁 models.cpmSinglePost）+ 终审 Critical 误报反证钉门禁（models.cloudJsRendered）；全量 3216 passed；转发核心零改动。 |
| **v7.12.22** | **2026-11-29** | **Dashboard UX v3 · D 期合并态补验收口：路由身份 B1 + 计价/加载态/轮询 I1–I3 + 缓存与首屏 M1/M2/M4**。B1（Blocking）：`model_identity` 只认 `local:` 前缀，而本地直连主路径写裸 `route="local"`（chat_handlers/handler/request_logger 默认值；生产库 30d 13,329 行，含 9,712 条 200）——series.local 全 0、本地模型显示「未知路由」、scope=local 近似空、页面「未知路由」计数实为本地。现裸 local 与 `local:<model>` 同归 local（provider 空串），scope=local/分解表随同修正。I1 部分计价：已计价云行 + 未计价云行并存 → `totals.cost_coverage="partial"`（金额是下界），KPI 与云费卡披露「部分未计价 · 下界」，不再以下界冒充全量。I2 切窗在途：`setWindow` 先清旧数画加载态（KPI —、表格 skeleton、meta「正在读取…」），新窗两路落定才出数，30d 慢构建时旧窗口数字不再挂新标签。I3 旧卡退役收口：monitor.js 不再在 usage 激活/3s `sync_meta` 时取 device_power/agent-stats/latency（死 DOM 上纯浪费网络）；认领弹窗改为缓存缺失时按需取一次 agent-stats（防空样本预填 `.*`）；用量图表主题重注入由 usage.js 自行订阅。M1 同窗口在途取数去重（装载回放/离页回页不重复 HTTP；认领成功事件强制刷新不被去重吞掉）。M2 报告缓存键含价格指纹（改价后 15s TTL 内不再复用旧价报告；键排序 `key=str` 防混合键 TypeError）。M4 首报未到前 meta/趋势/电费卡呈加载态，不呈「0 行 / 暂无请求 / 功耗不可用」假空。交叉评审 Important 收口：认领弹窗无可认领真样本时不开窗（空样本会预填 `.*` 命中一切 UA → match-all 规则），模型/客户端级 partial 成本同样标「（下界）」。门禁：+12 回归 RED→GREEN（裸 local 身份/scope、partial 总量与行级覆盖、价格键、在途切换加载态、同窗去重、首屏加载、usage 零旧轮询、认领无样本拒开）；全量 3184 passed + 1 已知基线（`/bin/zsh`）；顺手修测试隔离：`test_health_local_bypass` 的死代理用例污染 urllib 全局缓存 opener（同进程后续 urlopen 经死端口 → restart_smoke 假 Connection refused，基线可复现），模块级 autouse 重置。PR-14 转发核心零改动、无迁移无写入。M3（电费 hero 窗口口径贴数）/M5（agents p50/p95 展示）随下轮与 Mac 端 UI 对齐。 |
| **v7.12.21** | **2026-11-29** | **Dashboard UX v3 · D 期修复轮：fresh-context 终审 No-with-fixes（5 Important + 6 Minor）一轮 RED→GREEN（[#93](https://github.com/vincentlau2046/InferFabric/pull/93)）**。I1 认领路径对准生产键：agent `unknown`（分类器未命中，agent_stats 保留语义）→「未识别·待认领」+ `data-claim="unknown"`（monitor.js 专用分支预填 unassigned 真 UA），agent 空串历史行 →「未识别·历史」不出按钮——此前按钮绑 `unidentified` 键会预填 `^unidentified` 假匹配规则且对现网真实未识别客户端无认领入口（功能回退）；服务端补 unknown 透传钉住。I2 报告取数失败 → 旧窗口数据整体失效（KPI/趋势/电费/云费不再把上一窗口金额挂到新窗口名下；成功抵达的功耗响应同样不展示——半新半旧错标比空更伤信任）。I3 30d 趋势 x 轴改日期标签 MM-DD（原 30 桶全部同一 HH:00 不可读）。I4 计价证据 = cloud_provider 非空且 model ∈ prices（与 `cost_of_row` 同判据、按行原始 model）：已配价但 token 全 0 的云端行 → cost 0.0/priced，不再误标「未计价」。I5 电费卡披露实际覆盖区间（hour=近 24h / day=近 30 天 / week=近 91 天 / month=自最早采样）并明示 ≠ 所选窗口。M1 series 三路子桶剥离内部 cost/priced 键（对外恰为契约五键，unpriced 桶形状一致）；M3 首屏报告未落定 KPI 显示 —（不画假 0/假「未计价」）；M4 契约 docstring 补 D1 增量结构注记（additive 不 bump 版本）。门禁：+3 D1 +5 面板新测试 RED→GREEN（认领用例按生产键改写一分为二），全量 3163 passed（=3155+8 账目吻合）；顺手修 `_drow` 夹具 tout 死参、两个趋势用例此前依赖「取数失败保留旧图」改补脚本响应；Mac 隔离实例浏览器门禁 29/29 幂等两连跑（新增 unknown 组透传与 `data-claim="unknown"` 精确断言）零控制台错误。终审 Minor M2（深链首取双发）/M5（agents 分位样本无人消费）/M6（monitor.js 休眠取数，F 期清理）/M7（新旧版本错配提示）登账缓办。 |
| **v7.12.20** | **2026-11-28** | **Dashboard UX v3 · D 期：用量页功能重组（[#93](https://github.com/vincentlau2046/InferFabric/pull/93)）**。D1 同快照聚合增量：`/api/monitor-report` 单遍键集扫描输出 `tokens_in_cached`/`cache_share`（分母无数据→null 不冒认 0）、模型级 `cost_estimate`（`cost_of_row` 唯一入口，未配价→null）、`agents[]` 按客户端 ID 汇总（空→unidentified 分组保留）、`series[]` 每桶 local/cloud/unknown 三路统计（三路合计==桶总量），既有字段与桶边界不变（兼容钉住）。D2 用量页整页换新：撤除 A2 临时驻留的旧监控卡（功耗双轴/Token 双卡/TTFT/TPOT），一个窗口（1h/24h/7d/30d）驱动四 KPI（请求/Tokens/估算成本/KV 前缀缓存命中 token 份额，卡上明示非响应缓存命中率）+ 趋势堆叠图（本地蓝 #2563eb/云琥珀 #b45309，7d 用 28×6h 报告桶等分合成日图，unknown 另作覆盖说明不入图）+ 模型分解（份额/tokens/请求/成本/p50/p95）+ 客户端分解（未识别分组保留认领路径，认领弹窗复用 monitor.js 全局委托，认领成功经 iff-agents-changed 事件重取报告）+ 电费卡（设备功耗估算非整机电费，缺测/覆盖不足如实标注，云费与电费单列来源不求和）；旧窗口响应晚到 seq 失效，报告端点不挂周期轮询。门禁：D1 11 + D2 17 新测试 RED→GREEN，全量 3155 passed（=3127+11+17 账目吻合）；v2 时代 4 个钉旧用量页 DOM 的用例按 D2 契约改写；Mac 隔离实例 :8993 浏览器门禁 27/27 幂等两连跑（含四档窗口快速切换、认领弹窗、未计价/功耗覆盖不足状态）零控制台错误；PR-14 转发核心零改动、无迁移无写入。 |
| **v7.12.20** | **2026-11-28** | **Dashboard C 期合并态补验修复：ETag 假绿收口 + 乱序 304/stale 守卫（#91 补验）**。F-A（Important）：`/api/snapshot` 内容哈希排除纯钟/负载字段——`system.uptime_seconds`（/proc/uptime 每秒 +1）与 `cpu_percent` 小数抖动曾让 ≥1s 间隔轮询恒得新 ETag、3s 轮询下 304 端到端不可达（dashboard 每轮重传整包，且 uptime 根本不渲染）；现 uptime 不入哈希、cpu 按整数量化，payload 保真不变，补真实 `_system_info` 两轮 304 集成回归（不桩、跨 1s）。F-B：乱序丢弃响应不再置 `sync_meta.stale`（顶栏/侧点不再假报「已断线」）、lastOk 刷新。F-C：迟到旧 304 不得重锚采样年龄（新鲜度徽章不回退），但被取代的 304 仍刷新在线元数据（持续 >3s 迟延不假报「已断线」——终审 Important 收口）。F-E：rail 内存段按 `capabilities.memory` 门控、used 无 total 时带 GB 单位。F-F：态势卡警告数 15s TTL + 在途去重 + 缓存先回填（不再每 3s 拉 /api/anomalies、不闪「—」）+ 30s 在途接管（请求挂死不永久冻结）+ 连续失败 2 次标记陈旧。门禁：11 新回归 RED→GREEN（含真实 `_system_info` 两轮跨 1s 304、仅冻结 loadavg/meminfo 仪表源消除并发噪声）+ 全量 3136 passed + 1 已知基线；fresh-context 终审 PASS-with-findings 一轮收口；转发核心/采集器/migrations 零 diff。 |
| **v7.12.19** | **2026-11-28** | **Dashboard UX v3 · C 期修复轮：fresh-context 终审 No-with-fixes（10 Important + 3 Minor）一轮 RED→GREEN（[#91](https://github.com/vincentlau2046/InferFabric/pull/91)）**。F1 空闲快捷项读真实 history 行 `{from,to}`（db.py）、状态须显式成功且模型仍在目录、快捷按钮接通点击委托→推理页；F2 乱序迟到 200 被丢弃时不再改写显示中样本的 ETag/采样年龄（防 If-None-Match 指向被丢弃响应与读数倒退）；F3 采样年龄服务端按发送时刻计算（组装耗时不再低估）、客户端锚间单调累加（墙钟回拨不回退、新锚合法重置）；F4 新鲜度徽章 1s 本地走表（轮询挂起不冻结）；F5 遥测带真值：device 快照优先（统一内存=物理总量而非推理预算、used 缺失显示「— / 总量」）、未声明能力段不占位（旧响应保持全段兼容）；F6 已保留警告 limit=500 取环形全量 + 回调重取节点；F7 `switch_target` 每轮以 state 即时值覆盖（15s 缓存不再吞掉切换开始/结束）；F8 200 但响应体不可解析→「操作结果无法确认」不报成功、release 白名单无 `j&&j.status` 逃逸、释放确认文案如实覆盖共享模式（inference.js stop/sleep/wake 同守卫）；F9 最近五条 status 原文转义进徽章；F10 OpenAPI device 示例迁至 `DeviceSnapshotEnvelope`（合法片段）+ Apple 压力源更正 sysctl；F11 错误 toast 截断上游诊断原文（去换行限长）；F12 数值强制按数累加（字符串 "3"+4≠"34"）+ spark 尾点非今日不写「今日」；F13 最近请求空态注明 1 小时口径。门禁：22+5 新测试 RED→GREEN，全量 3124 passed（=3097+22+5 账目吻合）；Mac 浏览器门禁 27/27 幂等两连跑（新增遥测带三检查：统一内存标签/物理总量/能力段隐藏）零控制台错误；未改采集器与转发核心（PR-14 零 diff）。 |
| **v7.12.18** | **2026-11-28** | **Dashboard UX v3 · B 期合并后修复：请求工作台在途去重楔死（[#92](https://github.com/vincentlau2046/InferFabric/pull/92)）**。`requests.js` fetchPage 生命周期两处收口：① `_seq++` 从同键去重判据之前移后——同键在途请求即当前数据请求，dedup 入口保留其有效性，仅非本请求的在途响应按序失效（修复「进请求页→首载在途时切走→切回」永久卡 skeleton + Live 静默死亡，7.12.17 修订引入的回归）；② 在途请求所有权标记 `_inflightToken`——响应被丢弃（离页落地/被更新请求取代）或「已加载命中」不重发路径，只由仍持有登记的所有者清理 `_inflightKey`（补全「离页期间落地→回页」同根兄弟时序，7.12.16 起既有；不回清晚到请求的标记）。新增 3 例行为回归（回页首载渲染 / Live tick 恢复 / 离页落地回页重发；修复前均 RED，fresh-context 复核用仓内 node harness 复现并经两轮复核）。门禁：dashboard 368、全量 3062 passed / 3 已知环境+flake；RED→GREEN 双验证。未改转发核心或采集接口。 |
| **v7.12.18** | **2026-11-28** | **Dashboard UX v3 · C 期：状态页遥测接口与按能力消费（[#91](https://github.com/vincentlau2046/InferFabric/pull/91)）**。C1：snapshot `200/304` 均带 `X-IFF-Device-Sample-Age`（对同一份 15s 缓存采样计算的非负整数秒，未来时间戳截 0，无可信时间戳省略头→前端标「新鲜度未确认」）；钉住 device ETag 语义（值/能力变化失效、仅采样时间变化可 304）；OpenAPI 补 `SnapshotResponse.device`（旧响应可缺）+ DeviceSnapshot/DeviceCapabilities schema + Apple/NVIDIA 双样例。C2：状态页设备遥测卡按 `device.snapshot/capabilities` 消费（memory_kind 决定标签、capabilities 门控行卡、真 0 照实显示、null「暂不可用」、未声明能力不占默认卡、不按 OS 名写死版式）；采样年龄徽章（>30s 读数已过期、无头未确认、不由轮询频率反推）；态势卡（UTC 当天请求数桶缺失=真 0、已保留警告、最近五条不冒充总数、空闲快捷项取 history 成功到达最近三个去重、切换中指示）；契约 §C3 诚实化（移除浏览器会话 uptime 冒充模型运行时长、sys.uptime_seconds 不挂网关运行时长、doSystemOps 严格结果判定：200 `status:error` 不报成功/释放 GPU 白名单 switched\|already_active/reload `failed`→部分失败；inference.js stop/sleep/wake 同判定）。遵守 C 期补充裁决：平台适配层供数、UI 按能力消费、不新增 Mac GPU 探针。门禁：C1 3 RED（钉住 4 即过）→44 targeted；C2 26 RED→dashboard 391→全量 3097 passed（=3063+8+26 账目吻合）；Mac 隔离实例 :8993 浏览器门禁 25/25 幂等两连跑零控制台错误，跨检对照 sysctl hw.memsize 精确一致、vm_stat 水位 ±126MiB、kern.memorystatus_vm_pressure_level 一致、304 仍带头；未改采集器/设备控制路径与转发核心。 |
| **v7.12.17** | **2026-11-28** | **Dashboard UX v3 · B 期修复轮（[#90](https://github.com/vincentlau2046/InferFabric/pull/90) fresh-context review）**。window 模式 `error` 恒 None（上游错误原文/内部文案不进响应，legacy 逐字不变）；池摘要损坏形态硬化（attempts 非数组/admitted 非布尔/负数计数 → 字段退化 None，单行损坏不 500）；`window=` 空白值属显式模式 → 400、offset 超 int64 → 400；router 参数发布改对「消费方已应用参数」比对（boot 深链参数计入，清空必须发布）+ paramsKey URI 编码（q 含字面 `&`/`=` 不与他参数同键）；工作台取数入口一律使在途响应失效 + 簿记移到守卫后（浏览器后退同键去重不再被迟到旧筛选覆盖）；Live 单飞（在途跳过 tick）+ 深页开 Live 即回第一页滚动取数；异常关联数据源改为 `/api/anomalies` 端点（生产无 store 种子）；客户端（agent）过滤端到端（design §3.2）+ 选中模型不在目录时注入 option；列开关同步原生 checked、损坏列偏好去重、列菜单 hidden 压过 display；失败计数 `.bad` 真实红色 + 状态 NULL 中性徽章；全局刷新触达工作台。门禁：16 RED→targeted 397→全量 3063 passed；隔离实例 headless Chrome CDP 冒烟 27/27（幂等三连跑）零控制台错误；未改转发核心。 |
| **v7.12.16** | **2026-11-28** | **Dashboard UX v3 · B 期：请求日志工作台 + 窗口模式（[#90](https://github.com/vincentlau2046/InferFabric/pull/90)）**。B1 读侧：`db.py`/`telemetry.py` 新增 `query_request_log_window`（window=1h/24h/7d + status/model/agent/q/limit/offset/until，过滤先于 LIMIT 的同快照计数 [since,until)，同秒 (ts,id) DESC 偏移翻页，q 为 instr() 字面子串），`/api/request_log` window 模式行只增 `req_id`+安全池投影 `pool{name,route_kind,target_port,retry_count,fallback_count}`（不透出 metadata/attempts/上游原文），非法参数 400 不回显，旧参数模式逐字不变。B2 前端：新增 `requests.js` 请求工作台接管请求页主子页（深链过滤参数⇄URL 单源、红色失败计数、列选择 iff_req_cols 持久化且协议列取消、分页固定首响应 until、Live 仅第一页 5s 轮询且离页/切子页即停、迟到响应按序失效、加载/空/失败三态、池展开「—」投影、异常关联按模型+状态+300s 标注「按模型/时间推断」）；router 参数进应用键（同页改参数重渲染、toHash 丢 null/undefined、boot 不发布 route_params）；store VIEW_GROUPS 拆组（requests→工作台、switches→tab-monitor.hist）；monitor.js 移除 renderLogTable；浏览器冒烟实测修复子页往返丢筛选（navigate 参数缺省沿用同视图参数）。门禁：B1 19 RED→75 targeted→全量 3028；B2 18 RED→dashboard 353→全量 3047 passed；隔离实例 headless Chrome CDP 冒烟 18/18 零控制台错误；未改转发核心。 |
| **v7.12.15** | **2026-11-28** | **Dashboard UX v3 · A 期导航与渲染修复（[#89](https://github.com/vincentlau2046/InferFabric/pull/89)）**。切换结束后用完整快照恢复浏览器目标页；规范化异常地址并兼容旧锚点及空值参数；禁用本地存储时仍可导航。仅可见区域读取数据，配置默认子页不重复拉取；模型指标按模型去重并忽略过期响应，离开用量页期间到达的功耗读数返回后正常绘制。未改转发核心或采集接口。 |
| **v7.12.14** | **2026-11-27** | **dashboard UX v3 · A 期：六区导航骨架 + hash 路由**（计划 [PR #86](https://github.com/vincentlau2046/InferFabric/pull/86)）。导航 10 → 6（状态/请求/用量/路由/模型/配置），200px 文字侧栏去分组标题；新增 `router.js`：`#/view[/sub]` 唯一路由源，hash > `iff_view` > 旧 `iff_active_tab`（含 tab-deploy→config/packs 迁移）> status，前进后退/刷新保持位置，切换锁期间不导航，未知地址规范不回环；`iff_view` 只存 view/sub 不存过滤参数。`switchTab` 双定义合并单源（store 兼容入口 → router），DOM 应用收敛 store.applyTab。六区壳 fragments/{status,requests,usage,routing,models,config}.html 按 design §3.3 平移存量内容：请求三子页（日志/切换历史/异常）、配置五子页（云端/鉴权/接入/能力包/系统，A 期临时页内入口）、引擎 KPI 驻模型、功耗双轴临时驻用量（D 撤除）；旧平铺 fragment 并入后删除，嵌套装配顺序契约化（config→五子页、packs→wizard、requests→anomaly）。store 增 VIEW_GROUPS/isGroupActive 视图组合（模块渲染守卫零业务改动）、forceRefresh 按内容组逐组调用；charts.js 增 `resizeAll`（隐藏壳 0 尺寸图表在切视图后重算）；轮询收敛：packs 2s→3s、wizard 1.5s→2s。门禁：新增 `test_fragment_integrity.py`（注册表/占位符唯一/装配唯一 id/六区导航/子页入口）+ `test_router.py` 20 例；Mac 全量 2992 passed；隔离实例 :8991 + headless Chromium 冒烟 46/46（六区 hash/壳/aria、子页、深链+刷新、切换锁、配置入口），端口清退无残留。 |
| **v7.12.13** | **2026-11-27** | **#80/#81 request_log 老库补迁移热修 + #82 别名/云路由缺陷修复轮（#66–#73）**。db：新增 v012 幂等补齐 request_log `cost`/`metadata` 两列——v4.x 老库的表本无这两列，v5.0 迁移框架的 v002（CREATE TABLE IF NOT EXISTS）对其是 no-op 且 v006/v008/v010 只加各自新列，老库 `insert_request_log` 每次 flush 绑定 `:metadata` 即触发 `no column named metadata`、遥测整批丢失；合并后 cross-review 勘误根因表述（v002 自 65f564c 建表即含两列，非"事后补列"）并补 `test_migration_v012.py` 5 例回归（uv=11 案例走真实 flush 路径断言）。别名/云路由 8 项：#66 Responses 兜底三形态解析统一走 `resolve_cloud_model`（上游恒收注册表原始 model_id）、#67 退役别名先于一切回退 + `explain_unknown`「已删除」可达、#68 撞名校验并入本地模型 name、#69 加载路径复用 `validate_alias` 全规则、#70 别名写侧持 `_models_lock` + 整体重绑（dict-mutation 500 根除）、#71 DELETE provider 落盘失败逆序恢复、#72 routable_caps/count 按 provider 内 id 归一、#73 别名复制按钮消费剪贴板结果 + `execCommand` 回退。门禁：vince-pc 干净 worktree 全量复验（#81：2932 passed 零新增失败；#82 @2e47cbb：6 failed 全为环境基线同 ID + 2955 passed）+ fresh-context cross-review（#81 无阻塞；#83 spec 评审另发 2 Blocking + 1 Nits）；合并顺序 #81→#82（#82 顺序约束）；重启门禁：tag v7.12.13 → `inferfabric-proxy` 重启 → `iff-post-restart-check.sh` PASS。 |
| **v7.12.12** | **2026-11-26** | **#64 引擎端口回环收紧 + 发版门禁补强（方案 B）**。安全：vLLM/SGLang docker 发布端口改 `-p 127.0.0.1:{port}:{port}`（容器内 `--host 0.0.0.0` 保留——docker 端口转发必需），conda 路线 `--host 127.0.0.1`，NInfer legacy 发布 `127.0.0.1:{port}:8080`；模型推理端口不再对局域网暴露，仅网关可访问（comfyui 浏览器 UI 与 llama_cpp 非托管路线不在本期范围）。门禁补强（#78 事故复盘，2026-11-26 用户批准）：新增 `scripts/iff-post-restart-check.sh` 重启后金丝雀（/health 版本一致 + 模型注册表非空 + 重启窗口内云端 discovery 成功行 + 可选 `IFF_SMOKE_KEY_FILE` 微云请求；journalctl/日志文件双源）；constitution 质量门禁新增「测试/出站卫生」（集成/子进程测试显式 no_proxy、云端出站禁用 urllib 默认 opener 一律 `egress.NO_PROXY_OPENER`、出站回归须覆盖代理中途失效场景）与「重启门禁」（重启前打 vX.Y.Z annotated tag 并推送、重启后金丝雀 PASS 才算上线、不 PASS 不离场）两条；方案 C（显式出站代理开关）经用户裁定为伪诉求关闭，出站恒直连为终态设计。门禁：新增 `tests/unit/engine/test_loopback_publish.py` 4 例；Mac unit+integration 全量 2937 passed；Ubuntu 6 failed 与基线逐条同 ID + 2931 passed（引擎三件套 102/102）。 |
| **v7.12.11** | **2026-11-26** | **#78 — 云端出站不再继承系统代理**。云转发、Responses 原生及 chat 兜底、云模型发现使用共享的直连 opener，避免系统代理退出后网关仍拨旧地址导致云候选池不可用。若部署依赖 `HTTP_PROXY` / `HTTPS_PROXY` 或系统代理，这些链路现在改为直连；显式出站代理开关经用户裁定不做（见 7.12.12）。不改变入站反向代理或隧道。 |
| **v7.12.10** | **2026-11-25** | **PR2 — 同名模型区分与调用别名（显式单目标、不回退）**。背景：多家云提供方常有同名模型，裸短名 first-wins 无法精确选定上游（spec：2026-11-25 云提供方接入设计 §3）。① 存储：`ProviderConfig.aliases`（YAML provider 段 `aliases: {调用别名: 上游 model_id}`，显式意图、无凭证、重启/重载/再发现保留）；坏条目（非字符串/空值）走既有 corrupt 保注册表路径；删除 provider 时别名移入顶层 `retired_aliases`（未激活、不可路由、不列出；重建同名连接不自动复活，显式重设恢复）。② 校验与端点：`validate_alias`（非空/无斜杠空白/`[A-Za-z0-9._:@-]`/保留前缀 `fabric-` 拒绝/与本地名·池逻辑名·云短名·其他别名撞名拒绝且不写入）；`POST /admin/cloud/provider-alias`（指纹 CAS 同 PR1；`model_id` 须在可路由 floor 否则 400 model_not_routable；`alias:""` 按 (provider, model_id) 行幂等移除；显式重设 unretire）。③ 路由：`resolve_route` 别名命中先于短名查表——目标激活→精确解析到目标 provider 的注册表条目，上游收到原始 model_id（forward_to_cloud 既有 override，转发核心零改动）；目标未激活（停用/撤销/删除）→ 404 + `explain_unknown` 上下文（chat/messages/responses 三处未知模型分支接线），绝不回退到本地/另一 provider/池。④ 发现面：`/v1/models` 公布当前可调用的显式别名（`owned_by: iff-alias`，与本地/云/池撞名不重复公布，不可调用不宣称可用）；Responses 直连候选经别名解析为原始 ID + `_probe_native` 查表改 `resolve_cloud_model`（键 ∪ model_id 双匹配）。⑤ Dashboard：模型策展面板可路由行「别名」入口（浮窗设置/修改/移除，留空=移除，修改提示旧调用名受影响；409 刷新提示、冲突/校验拒绝内联显示后端 detail；已设别名行显示徽标 + 复制调用名）；GET providers 暴露 aliases。门禁：新增 33 例（存储/退役 5 + 校验 6 + 端点 7 + 路由 6 + dashboard 契约 6 + GET 暴露 1 + 缺陷修复回归 2）；unit+integration 全量绿（Mac 2929；Ubuntu 2923+6，与基线逐条同 ID 零回归）；缺陷修复两处：`_register_spec_only_models` 跨 provider 短名碰撞整条跳过（含前缀键）致手填模型静默不可达——对齐白名单/发现路径碰撞契约（82bebc1）；`resolve_cloud_model` 别名翻译后 `stripped` 残留致字面同名条目劫持二段解析——翻译后同步（8ce25c4）；Mac/Ubuntu 双端隔离网关（:8990）+ 双 mock 上游端到端验收（同名双行、双协议命中、含 `/` 的 model_id、重启/重载/再发现不丢绑定、撞名拒绝、停用不串路由、受限 Key 权限不扩大、删除退役/重建不复活/显式重设激活）。 |
| **v7.12.9** | **2026-11-25** | **PR1 — 云提供方原地编辑（指纹 CAS + 服务端真实探针门禁）**。背景：云提供方接入后除模型外全部不可改，换 Key/地址只能删除重加，模型与池引用承受不必要变更（spec：2026-11-25 云提供方接入设计）。① 配置指纹 `CloudDiscovery.config_fingerprint()`（文件字节 sha256 前 16 位，_load_config/save_config 末尾刷新）作为编辑 CAS 基础；`ProviderConfig.display_name`（显示名非路由名，非空才写 YAML）；`SecretsManager.has()`；GET /admin/cloud/providers 每项新增 display_name/config_fingerprint/key_source（managed=secrets.env 托管｜external=仅环境注入｜unset）。② `POST /admin/cloud/provider-update`：display_name/timeout/discovery_*/include_pattern/openai_base/anthropic_base/enabled 缺省不改；指纹不符 409 config_conflict（带当前指纹）；save 失败 500 内存 deepcopy 回滚+env 还原。③ 凭证门禁：换域+keep → 400 destination_key_unconfirmed（旧 Key 绝不自动发往新域，联网前拒绝）；外部托管 Key 不可覆盖（external_key_managed）；api_key/任一 base 变更 → 对每个配置 base 且启用的协议以拟应用值发真实 1-token 生成探针（60s 超时，公共 /models 200 不算鉴权，403+模型不在套餐=已验证鉴权）；任一失败 400 probe_failed 零写入；放行后 save 成功才写 secrets.env(600) 并覆盖 env setdefault 注入残留（受管优先，出站值真实变化）。④ enabled 切换不触探针，变更后 CloudDiscovery.reload() 按 7.9.1 严格重建 floor（停用即时撤销注册表、启用即时恢复，旧发现任务不复活停用项目）。⑤ `GET /admin/cloud/provider-impact?name=` 影响预览（池引用按 provider 归并 + routable_count）。⑥ Dashboard：Provider 行「编辑」入口 + 编辑模态（Key 留空不改、external 禁用标注外部托管、显式移除凭证、换连接前 UI.confirm、409 提示刷新、probe 失败内联显示 detail）。门禁：新增 33 例（指纹/display_name/key_source 4 + update CAS 4 + 探针门禁 7 + impact/enabled 3 + dashboard 契约 5，含真实 mock 上游记录出站 header）；unit+integration 全量绿；Mac 本端隔离网关（scripts/iff-acceptance.sh :8990）+ 本地 mock 上游端到端验收（换 Key/换地址后新请求携带新 Bearer、重启读回一致、旧 host 零请求）。 |
| **v7.12.8** | **2026-11-25** | **issue #50 — 验收/临时实例孤儿进程防护 + 实例身份标识**。背景：11-20 的验收网关在启动它的 job 结束后作为孤儿存活 5 天占用 8990，与生产 8999 形成双面板。三层防护：① 新增 `inferfabric/parent_watch.py` —— `IFF_PARENT_WATCH=1` 显式 opt-in 后守护线程轮询 `getppid()`（启动时读一次 initial），父进程消亡（reparent）即 `os._exit(0)`；生产 launchd 不设该 env，行为零影响；macOS 无 prctl(PDEATHSIG)，轮询是唯一可靠方案。② `scripts/iff-acceptance.sh` 验收专用启动器 —— HOME/数据目录/模型目录三级隔离（`IFF_MODELS_DIR` 空目录，防跨实例健康检查串扰）+ `no_proxy=localhost` belt-and-braces + trap EXIT/INT/TERM 兜底 kill。③ 实例身份标识 —— 非 8999 端口启动打「非生产实例」横幅；`/health` 携带 `version/port/data_dir/parent_watch`（parent_watch 报防护线程**实况** `is_armed()` 而非 env 快照，装配缺陷必须能从 /health 看出）。接线覆盖线程版 main() 与 `--async` start_async() 两条启动路径（async 路径在 ProxyManager/reconcile 慢启动**之前**武装，启动挂起期间父死也能自退）。门禁：新增 9 例单测（gate/轮询语义/横幅/is_armed）+ 孤儿 e2e 1 例（真实进程链 zsh→gateway，SIGKILL 父进程 → 网关 20s 内自退）+ handler /health 1 例；全量回归 2861 passed。 |
| **v7.12.7** | **2026-11-25** | **issue #56 — 本机健康检查禁用系统代理（FlClash 劫持事故修复）**。根因：macOS 系统代理（FlClash/NSCloud :7890）开启且 bypass 列表不含 localhost 时，`urllib.request.urlopen("http://localhost:<port>")` 被转发到远端代理节点——死模型健康检查 3s×3 全超时（实测 localhost 经代理 2.98s vs 127.0.0.1 直连拒绝 0.01s），`/api/snapshot` 冷路径 16.8→27.9s、dashboard 周期性卡死。修复：`health.py` 新增 `_is_local_url()`（loopback 判定：localhost/127.0.0.1/::1）+ `_local_opener()`（`ProxyHandler({})` 无代理单例），`check_http_status` 与 `wait_http` 对本机目标一律直连，非本机 URL 代理语义不变。门禁：新增 11 例（loopback 判定 8 + 死代理复现器 2 + 非本机仍走代理判别 1）。 |
| **v7.12.6** | **2026-11-25** | **issue #49 — 安装/部署失败报错自解释：reason 枚举 + 人话 + 建议动作**。新增统一错误分类目录 `inferfabric/packs/error_classify.py`（单一事实源，覆盖三面 reason 源：安装准入 `admission.evaluate_pack` 8 个 reason_code、安装 stage 失败前缀 `installer.fail()` 8 个错误码、启动准入 `PackRuntimeError` 5 个 reason_code；kind ∈ admission/download/runtime/conflict/not_found/unknown，未知前缀回退 unknown 并保留原文，绝不吞错）。接线：① 安装 422 拒绝与 404 未知包载荷带 `reason/kind/message/action`（此前 422 只有 "admission rejected (install)"，用户两次误读为「没权限」）；② `/admin/packs/status` failed 行带分类字段（由错误串前缀查目录）；③ `manager.switch` 受管闸拒绝 dict 附 `kind/hint/action`（原文 message 保留）。前端：packs.js 安装失败按 kind 分类 toast（人话+下一步），failed 行内渲染「原因/下一步」，download 类失败给「重试」按钮；inference.js 切换被拒 toast 用 hint（人话）替代英文原文并附下一步。门禁：新增 classify 目录 25 例 + handler 接线 3 例 + manager 接线 1 例 + JS harness 9 例（真实 packs.js/inference.js in node vm）；全量回归通过。 |
| **v7.12.5** | **2026-11-25** | **issue #51 — PackRecord 'ownership' 卸载 attach 崩溃：根因确认 + 防回归钉死**（无生产代码变更，纯测试加固）。根因：2026-11-21 17:01 生产告警 `PackRecord.__init__() got an unexpected keyword argument 'ownership'` 为版本漂移过渡态——磁盘 state.json 已含 ownership 段（新代码写入）而该次网关进程的 store 代码/字节码为旧 schema，`attach_pack_uninstaller → PackManager 构造 → reconcile_on_boot → store.all() → PackRecord(**d)` 硬失败（fail-closed：卸载 API 诚实 404，网关其余功能不受影响），仅出现 1 次、后续重启无复发；当前代码字段齐备（cd36f41 11-20 加字段、0cc4b02 11-21 加调用点，均已在 main）。本次加固：① `test_packs_store` 3 例新 pin——ownership 受管/None 双形态 roundtrip、Task 3 前无 ownership 键的旧记录向后兼容加载、未知字段 TypeError fail-closed（显式漂移告警，防读取端吞字段的静默丢数据）；② `test_packs_wiring` 真实 attach 路径回归——预置含 ownership 的持久化 state.json + 真实 PackManager 构造 + attach + preview_uninstall 全链（复现 11-21 现场，非 mock-only）。变异验证：临时删除 ownership 字段 → 2 例 pin 红灯；还原 → 全绿。全量回归 2804 passed 3 deselected（#44 既有失败不在改动面）。 |
| **v7.12.4** | **2026-11-25** | **issue #48 — API key 只保留有效：吊销即硬删** — ① `KeyStore.revoke_key` 由置 `revoked_at` 改为**物理删除行**（名字 UNIQUE 随之释放，可重建同名 key）；② 打开库时幂等清除存量 revoked 行（升级迁移）：7.12.3 及以前积累的已吊销 key 在升级后首个进程打开时全部消失；③ `GET /admin/security/status` 与 `/admin/keys` 列表只含有效 key，status 载荷不再有 `revoked` 字段，`key_count` 与列表长度一致；④ 前端「鉴权」页移除「已吊销」徽标分支，「未吊销密钥」措辞统一为「有效密钥」，吊销 toast 改「已吊销并移除」；⑤ 语义推论（测试钉住）：硬删后吊销 token 不再被识别（`key_status` → `unknown`），`off` 宽限策略下与「从未存在」一致放行，`pools/all` 下吊销即时拒绝不变。门禁：新增 3 例（硬删/迁移/未知 id）+ 契约改写 4 例，security+dashboard 371 passed，全量回归通过。 |
| **v7.12.3** | **2026-11-25** | **issue #47 — 删除 admin token 概念（单人工作台零凭证）** — ① 控制面零凭证：`_admin_gate`/`_check_admin` 只保留 Host/Origin 浏览器安全校验，X-Admin-Token 头不再有任何语义（携带任意值均放行）；② born-token 引导整体删除（`_ensure_admin_token`/`bootstrap_admin_token`/`_validate_admin_token_safety`/`_ADMIN_TOKEN`），secrets.env 不再写入/读取 IFF_ADMIN_TOKEN；`IFF_ADMIN_TOKEN`/`IFF_ADMIN_REQUIRED`/`MACFABRIC_ADMIN_REQUIRED` 环境变量全部失效（严格模式概念删除，非回环 bind 也不再强制凭证）；③ Connect 门禁同步零凭证（对端/Host/Origin 三重校验保留，原「无 token 一律 401」废除）；④ CLI 侧 `purge_pool_candidates` 不再读取/发送 token；⑤ 前端：顶栏 admin token 输入框移除，`UI.adminHeaders()` 只带 Content-Type，6 处面板 401 文案不再提 token；设置页首设 Key 保护密码**零凭证**直接可设（原管理员凭证恒校验废除），忘记密码出路不变（`iff keys set-password`）；⑥ API Key 敏感操作的会话+CSRF+密码体系原样保留（/admin/keys/*）。门禁：新增/改写 25 例契约测试（概念删除 pin + Host/Origin 保留 pin + 零凭证 roundtrip），全量回归通过。 |
| **v7.12.2** | **2026-11-25** | **控制台易用性批次 PR3 — 授权设置页（设置 tab + Key 保护密码）** — ① 新增「设置」nav 项（网关策略组、鉴权旁，9→10 项）；设置页 = 授权设置三卡：本机控制台零门槛边界说明（装包/部署/切模型不过密码是默认且不变的行为，不新增全站锁）+ 推理 API 鉴权卡（status 三态分立展示，开/关写前 `UI.confirm`——开=客户端将 401、关=迁移宽限且 key 全保留）+ Key 保护密码卡（仅保护 API Key 敏感操作如重看明文，**不是控制台登录**）；② `GET /admin/security/status` 增 `password_set` 字段（向后兼容）；③ `POST /admin/security/console-password` 首次网页设密 — 管理员凭证（X-Admin-Token）**恒校验**（回环零摩擦不豁免设密），库缺失按 `iff keys init` 语义初始化（不置 policy、不建 key），已设置 409、口令 <12B 400 且拒绝路径零落盘；④ `POST /admin/keys/password` 控制台会话内改密 — `ConsoleAuth.verify_current` 旧密码逐次验证（不计登录限流窗、不建会话）+ CSRF，成功后旧会话随口令记录自动失效，错旧密码 400 带「iff keys set-password（保留全部 key）」恢复指引；⑤ 一次性明文 key 回显沿用 textContent + 代次守卫（切页/Esc 即清）；密码值只进 login/console-password/keys-password 三个请求体，不进 GET/innerHTML/浏览器存储。门禁：53 例 RED→GREEN（36 实现 + 17 评审修复）；fresh-context 评审 2 critical + 7 important 全部修入（改密路由表可达性、热接保留在役 legacy 鉴权与 reloader 身份、设置页按 policy 渲染动作、async 启动 born-token 引导、origins 同源校验先于落盘、设密/改密条件写入竞态守卫、401 可感知与 token 仅覆盖、UTF-8 字节校验、JSON null 体 400）；全量 2816 passed（3 例 #44 既有失败不在改动面）。 |
| **v7.12.1** | **2026-11-24** | **控制台易用性批次 PR2 — 组级回退路由开关（WS2）** — 模型池页每池新增「回退」开关（启用开关旁，tooltip 明示关闭后果）：① `strategy` 字段激活并严格枚举校验（`priority_failover` 默认=现行为 / `first_only` 仅第一优先级候选），未知值/类型错拒载（与 enabled 同一严格纪律，防「回退已关」静默变回「全程回退」）；② selector first_only 在确定性排序后截断尝试链（vision 软偏好仍生效，「首选」=排序后首位），决策 reason 语义不动；③ 新错误码 `fallback_disabled`（双协议 503+Retry-After，与 no_ready_target 可区分，排障明示「回退路由已关闭，首选不可用」，UX 审视 ISSUE-02）；④ `POST /admin/model-pools/strategy` CAS 字段级原子翻转（registry `_flip_pool_field` 共享路径，toggle 重构复用，无效值 400 不落半份配置）；⑤ 控制台状态面：first_only 下降级横幅不再误报（该态下「服务经回退候选提供」不存在），新增 fallback_disabled 专用横幅「回退路由已关闭 — 首选候选不可用」。升级注意：7.12.1 前控制台建池骨架写入的旧值 `strategy: priority` 由解析层自动归一化为 `priority_failover` 并告警（旧 runtime 本就忽略该字段，语义零变化）；其余未知值严格拒载。边界不变：logical gate 429 无回退。门禁：fresh-context 评审 3 important 修入；23 例 RED→GREEN + 全量 2766 passed。 |
| **v7.12.0** | **2026-11-24** | **控制台易用性批次 PR1 — Dashboard IA v3.1** — ① 部署向导自模型池页迁入能力包页，成为主装载入口；legacy「扩展·部署」表单收进 details 折叠并标注旧版（入口层级，UX 审视 ISSUE-03）；② 导航重组：监控并入状态组（总览/监控/异常），可观测组取消——监控为最常用入口（用户裁决），异常随迁；③ wizard 打开滚动定位 / goto-deploy 深链先展开折叠 / packs-catalog 深链滚到目录（fresh-context 评审 2 important + 4 nit 修入）。批次后续：PR2 组级回退开关、PR3 设置页+控制台密码、PR4 key 重看+吊销硬删（specs/console-ux-batch/）。 |
| **v7.11.4** | **2026-11-24** | **forwarder committed 流超时与池剩余预算解耦（大请求流截断根因，PR 离线待 Mac 端实施）** — 池路径把 deadline 剩余预算当 urlopen/HTTPConnection 的 timeout 下发，该参数是 socket 级「任意两次 recv 的最大静默间隔」而非总时长：上游 headers 秒回（committed=True，§6.4 不可重放）后，大请求 prefill/长推理期流静默 > 剩余预算 → `resp.read()` TimeoutError → committed 流截断（客户端 Connection lost mid-response；request_log 90 条 upstream_http_200+tokens_in=0 实证，69 条集中 pool:max/cloud:tathr）。修复：headers 已到（即将转发客户端）后把 socket 超时重置为独立 idle timeout（云端 = provider timeout，本地 Anthropic = 既有 300s）；committed 前的 connect/headers 阶段仍由剩余预算保护；§6.4 语义零变化；非池路径（timeout=None）行为原样。TDD：真实本地 HTTP server 双路径 RED（复现两种生产截断错误串）→ GREEN。 |
| **v7.11.3** | **2026-11-24** | **池回退预算修复（fabric-max 事故根因）** — ① `run_attempts` 预算语义重定义：`max_attempts` 只计不同候选的首试（fallback 槽位），同目标重试（429 等待/5xx 一次）不计入预算，由 retried 集限每候选全程 1 次 + deadline 预算判定（循环尝试总数 ≤ 2×max_attempts，candidate attempts 口径）；修复「主选 5xx 同目标重试耗尽 max_attempts=2 预算 → 候选 2/3 从未尝试」的结构性回退不可达（journal 930 条 attempt 链实证，候选 3 同窗为他池服务 1379 次成功而触达 0 次）。② 回退可达性：`max_attempts` < 候选数的配置在解析层**自动扩展**有效槽位至全覆盖并告警——**部署零配置变更**（用户裁决：修复不得绑定配置迁移），YAML 对齐为可选整理。行为变化：`max_attempts=1` 池的主选同目标重试由「被预算截断」变为「执行一次」。门禁：新钉 12 例 RED→GREEN + 全量 2739 passed。附带修复：包卸载校验闸前移（purge 拒绝 → 零删除副作用 + 可操作 400）、legacy 卸载响应新增 pool_purge_error。 |
| **v7.11.2** | **2026-11-20** | **Dashboard IA 重构批次 A（impeccable 评审 26/40 驱动）** — ① 侧栏 10 平铺 tab → 5 组导航（状态/推理与池/网关策略/可观测/接入，`.nav-cap` 组标题）；② 推理页主色纪律：整页至多一张「建议启动」卡（GPU=idle 时独占组首个停止模型，btn-pri + 建议 徽标），其余停止卡中性 btn-sec；③ 停止卡卡体塌缩：4 槽死 "—" → 2 槽摘要（模式/精度），等高由 grid 拉伸 + actions margin-top:auto 结构保证；④ nav `aria-current="page"`（store.js + base.html fallback 双路）；⑤ 生产部署差距 P1 消除（F7/F4/F1/F9/F10 五批上线，10 tab 全可见）。 |
| **v7.11.1** | **2026-11-19** | **池旧名别名移除（用户裁决：客户端已全部迁移 fabric-\*）** — 移除 `POOL_ALIASES`/`canonical_pool_name`（fabric-fast→flash、fabric-small→lite、fabric-premium→max 只读入站别名），请求名即池键，旧名按 unknown_pool 404；活 registry CAS 删除 legacy 池键 small/fast/premium（rev 71→72，备份 `model_pools.yaml.bak-before-legacy-removal`）；`_resolve_pool_snap` 简化为单查（别名移除后原短名回落为死代码）；`iff models` 池配置语义不变。行为变化：`fabric-fast/small/premium` 不再路由（7.11.0 部署当天已把所有客户端配置迁到 fabric-classifier/lite/flash/max，无存量依赖）。门禁：unit+dashboard+proxy 999 全绿 + 全量回归 + 端到端验证（4 个正名 200、3 个旧名 404）。 |
| **v7.11.0** | **2026-11-19** | **平台抽象层 + 设备遥测 + 卸载 CLI + 池 v2（PR #1–#12 批次，25 commits）** — ① 平台抽象层 `inferfabric/platform/`（detect/probe/resource/procguard/engines，`IFF_FORCE_PLATFORM` 覆盖，`IFF_*`/`MACFABRIC_*` 双读别名，ledger_mode on_demand/resident）；② DeviceTelemetry 统一设备观测/控制层（Apple unified memory + NVIDIA nvidia-smi 双后端；unavailable=null 非 0、观测 fail-open/控制 fail-closed、memory_kind 语义；v011 迁移：`gpu_power_samples`→平台中立 `device_power_samples`，历史行一次性拷贝+兼容视图，重启自动执行）；`iff gpu-clear` 阈值 1024→2048MB + force 感知门；③ 模型池 v2：priority 重建、CAS 写回（expected_revision）、结构化传输、legacy 池键反查兜底（`_resolve_pool_snap`）；④ 镜像管理 L3b：容器 `com.inferfabric.managed` label + `ManagedImageLedger`（digest 键台账）+ scoped prune（永不全局 prune，identity 门）；⑤ 卸载 CLI `iff remove <model\|env\|image>`：引擎 refcount 门 + dry-run + 活 registry CAS purge（PUT→POST 修复，同步 server 仅路由 GET/POST）+ llama_cpp 权重路径预览；⑥ 场景侧车漂移检测（`find_scenario_drift`，config-name-only 基线，report-only，`iff models` 尾部警告块，fail-open）；⑦ docker 启动 fail-fast：`ensure_image_pulled` 失败即中止启动（带 stderr 摘要+重试指引），不再落入 docker run 无超时隐式重拉（busybox 实测显式 pull 9.3s vs run 自动拉 9.7s，无系统性翻倍；失败路径 30GB 镜像才是真实 stall）；⑧ docker-first 隔离硬化：vllm/sglang/ninfer 权重挂载 `:ro`；⑨ 云路由加固：resolve_route 全名优先 + resolve_cloud_model 三态解析 + 云发现后台单飞；qwen36-35b-vl (vLLM 版) 归档（NInfer 版 qwen36-35b-ninfer 在位）。门禁：每 PR 独立评审（Blocking/Nits）+ 干净 worktree 全量回归（2262 passed）+ `import inferfabric` 冒烟；部署回归全量 + v011 迁移验证。 |
| **v7.10.5** | **2026-11-05** | **命名修正：`ollama_cpp` 引擎统一更名为 `llama_cpp`（底层实为 llama.cpp 的 llama-server，与 Ollama 无关）** — 该引擎自 v5.0 起误标为 `ollama_cpp`，但其启动的进程是 `~/llama-cpp/build{,-cuda}/bin/llama-server`（OpenAI 兼容 API，GGUF 权重），与仓库里真正的 Ollama（`ollama_daemon` / `run_ollama` / `OllamaModelConfig`）是两套东西。本次彻底重命名（用户裁决「彻底改名」）：engine type `ollama_cpp`→`llama_cpp`、YAML 配置块 `ollama_cpp:`→`llama_cpp:`、类 `OllamaCppConfig`/`OllamaCppAdapter`/`OllamaCppProcessManager`→`LlamaCpp*`、方法 `start_ollama_cpp`/`stop_ollama_cpp`/`is_ollama_cpp`→`llama_cpp`、属性 `ModelConfig.ollama_cpp`→`llama_cpp`、文件 `engine_adapter/ollama_cpp.py`+`process_manager/ollama_cpp.py`→`llama_cpp.py`（git mv 保历史）、文档 `docs/ollama-cpp-routing-plan.md`→`llama-cpp-routing-plan.md`、表述 `ollama.cpp`/`Ollama.cpp`→`llama.cpp`、dashboard 显示标签 `Ollama (GGUF)`/`OllamaCpp`→`llama.cpp`；同步更新 73 个文件（含历史基准快照/审计/specs 里的 `framework: ollama_cpp` 字样一并正名）。真实 Ollama token（`ollama_daemon`/`run_ollama`/`OLLAMA_NUM_GPU`/`type: ollama`）不含 `cpp`，替换零误伤。无兼容别名——客户端按模型名（`bge-m3`/`bge-reranker-v2-m3`）路由、从不依赖 type 字符串，type 亦不入库。门禁：unit 1865 全绿 + integration 118 全绿 + `import inferfabric` 冒烟 + 活配置 `load_models()` 验证（bge-m3/bge-reranker type=llama_cpp 解析正确、ollama-daemon 仍为 ollama_daemon）。 |
| v4.0 | 2026-06 | Model plugin architecture, three-state GPU |
| v4.6 | 2026-07 | Cloud discovery, provider management, Dashboard |
| v5.4.0 | 2026-08 | macOS Dashboard: sidebar, chat, 12 SVG icons, dark mode |
| v5.5.0 | 2026-08 | GPU state computed property (no drift), HealthMonitor decoupled, SIGHUP ConfigReloader |
| v5.5.1 | 2026-08 | OpenAPI 3.1.0 specification (37 endpoints, shared schemas) |
| v5.6.7 | 2026-09 | R0: `ensure_service` cooldown fix |
| v5.6.8 | 2026-09 | **Gateway Hardening**: R1-R10, Prometheus /metrics, AnomalyCollector, silent fallback removal |
| **v5.8.0** | **2026-09** | **PR-19: Production-grade aiohttp async edge (`--async`)** — hybrid executor model, 7 stream routes with incremental SSE pump, 30+ buffered routes with full header propagation, chunked request body support, 100MB client_max_size, EADDRINUSE retry, systemd sd_notify, C extension wheel rebuild (2.7x perf), dead route cleanup, **path normalization fix**: `/v1/completions`/`/api/chat`/`/api/generate` aliased to `/v1/chat/completions` (engine-type-driven via YAML). |
| **v6.0.0** | **2026-09** | **Dashboard data-chain engine-agnostic + two-scope** — token stats DB-sourced (no longer vLLM Prometheus-only, works across vLLM/sglang/ninfer); local vs. cloud two-scope token charts; `/api/engine_metrics` route (KV cache / batch size / seq length / TPOT / TTFT / throughput); **6-KPI 2×3 panel** with Batch Size + unified TPOT(ms, 2dp)/TTFT(s, 2dp) units; 30-day standardized bar charts; live snapshot freshness (ETag/304 + TTL single-flight cache); AnomalyCollector tab. |
| **v6.0.1** | **2026-09** | **统一 Monitor 三卡时间档位单位语义（分钟/小时/天/周，整体弃用 月）** — 功耗/电费 小时/天/周（周 = 近 90 天 · 7 天周桶，双轴单网格 W 0–600 + 温度 nice 刻度）；Token 用量 分钟/小时/天/周（60min·12×5min / 24h·24×1h / 30d·30×1d / 90d·13×1周，双 scope + Cache Hit Rate）；模型延迟趋势 分钟/小时/天（相对年龄对齐、严格 12/24/30 桶）；`/api/token-curve` 档位重定义，`/api/latency`、`/api/power` 端点就位。 |
| **v7.10.4** | **2026-11-04** | **池故障转移：引擎能力不匹配候选自动切换（parallel_tool_use_not_supported）** — Claude Code 新 session 首条请求带 `tool_choice.disable_parallel_tool_use=true` + 73 tools，NInfer 引擎硬编码拒绝（400 parallel_tool_use_not_supported）→ 每次 session 首轮必挂。修复（方案 A，池层止血；引擎侧方案 B 另行换镜像）：① forwarder suppress 分支在丢弃 body 前提取上游 `error.code` → `CloudResult.upstream_code`（解析失败一律 None，默认转发路径逐字节不变，PR-14 边界保持）；② pool_forward 新增 `incompatible` 传输信号 → 该候选切下一候选（云 glm-5 接受该字段）、不冷却端点（引擎只拒这个请求形状）、半开探测撞上按探测通过处理、状态守卫（仅 400，429/5xx 绝不被绕过）、固定错误动作表对无信号结果零变化；③ dispatch 把 code=parallel_tool_use_not_supported 映射为候选不兼容，其余 400 维持「终止不回退」，全部候选不兼容 → 客户端收干净 503 pool_unavailable 信封；OpenAI 本地路径无此机制的不对称已文档化。门禁：14 条新测试 RED→GREEN（forwarder 4 / pool_forward 7 / dispatch 3 含端到端 503）+ 全量 1981 绿 + cross-review SAFE TO MERGE（3 minor 全处置：探测中立/状态守卫/不对称文档化）。 |
| **v7.10.3** | **2026-11-04** | **Dashboard 整洁批次 + 模型池卡片内联（纯前端，零后端）** — ① 模型池编辑模态 → 卡片单动作内联：替换/上移/下移/删除/新增候选/池参数（高级面板）全部收进候选卡，每动作独立走 preview→apply 门禁（validate/dry-run/update CAS + expected_revision，409 冲突横幅）；回滚按钮与 `_undo` 机制删除（用户裁决）。② 决策块整块删除（用户二次裁决 2026-11-04）：「当前选择：X」行与「排除：reason」行都不再渲染，路由态改由在役候选卡标记（绿边框 mp-cand-active + 调用中 pill，applyDynamic 按 id 摘旧挂新翻转，chosen 不进 structSig 零闪烁契约保持）+ 头部协议健康灯承载；structSig 同步摘除 protocols 键（无渲染面数据不再触发整块重建）。③ 整洁/对齐批次（本批一并合入）：P0 卡片等高/操作行钉底/meta 列 4 槽定宽、P1 双主题设计令牌（暖炭黑 dark + 暖瓷白 light 一等公民）、异常页严重度摘要 tiles（点击应用服务端过滤）、推理页 4 槽位卡片解剖统一 + 切换结果真实校验、监控 th.num 右对齐、概览页 GPU tr-bars 实时填充、长度无关对齐（卡片等高 + margin-top:auto 钉底）。④ validate 非 2xx 显示真实 HTTP 错误（403/挡写环境不再误报空「校验未通过」）。门禁：单测 144（test_decisions_block_deleted / applyDynamic 翻转 / 内联动作全流）+ 真实浏览器 15/15（含双主题对比度 ≥4.5:1）+ cross-review APPROVE（2 条注释 minor 已修，1 条 2xx 非 JSON 兜底挂起）。 |
| **v7.10.2** | **2026-11-03** | **kv_capacity=0 auto 哨兵修复 + VL big-batch C5·256K 校准** — 修复：`engine_caps` 曾给 kv_capacity 定 min=1，`_clamp` 把 0（auto 哨兵）抬成 1（场景预览显示 "kv_capacity 0 → 1"），`validate_scenario` 随之误报 ❌ kv 1 < 窗口 → `apply()` TuneError——VL 场景（kv 一律 0）全部无法应用。改动：kv_capacity min 1→0（0=auto 不钳制，显式值仍 ≥1）；kv<窗口 硬校验跳过 kv=0（auto 时引擎自取池顶必然 ≥ 窗口）；回归测试 ×2（preview 不钳制/无 ❌ + apply(dry) 不被拦）。场景校准（用户裁决）：VL 仅 big-batch 调 C5·262144·kv auto（池顶 1310720，超卖 ~236%，preempt 兜底为预期），short-ctx/small-batch/default 维持原值；README 场景表 + 字段白名单（补 kv_capacity）同步。环境注记：系统 Python 3.12→3.14.4 后 pytest 重建（user-site pip 26.2.2 + pytest 9.2.0，vendored cp313 abi3 依赖兼容 3.14），unit 1876 全绿；integration `test_restart_smoke` 2 例为 py3.14 环境性失败（干净树复现，另行处理）。 |
| **v7.10.1** | **2026-11-02** | **模型池调用树方案 A 网格对齐 — 行共享六列 subgrid，端口/角色列与候选链起点跨行对齐（用户批准方案 A）** — flex 时代链路段 `flex:1` 吸收剩余空间，角色文本长度差 → 链路宽度差 → 角色列/候选链起点逐行错位（实测角色列 x 坐标差 16.9px）。改动：`.mp-tree` 升级为六显式轨道 grid（端口\|链a\|角色\|链b\|候选链\|态徽标），树行 `grid-template-columns: subgrid` 继承共享轨道 → 三列起点跨行恒定，候选链内部自然排布与零闪烁纪律（applyDynamic by-id、structSig）不变；时间线行 `grid-column: 5/-1` 落候选列起点（替代 34px 魔法缩进）；无 subgrid 内核 `@supports` 回退旧 flex。DOM 结构与 treeHtml 输出零变化。TDD：单测 TestTreeGridAlignment×4（CSS 契约）+ 浏览器门禁 test_05d（真实 chromium 坐标断言 ±1px），全量单测 1966 过（其中 dashboard 面板单测 143）、浏览器 11/11。 |
| **v7.10.0** | **2026-11-02** | **PR-27：模型池路由简化 — 删「不可迁移历史」守卫 + vision 降为排序偏好（用户裁决 2026-11-02）** — 事故：coding agent 会话经 `iff/fast` 报 400 "carries non-migratable history (thinking signatures / tool results) … refusing to migrate it"——守卫在候选选择**之前**粗粒度解析会话历史（凡多候选池 + 带工具/thinking 历史即拒），既不看历史来源模型（fast p1 就是会话的 glm-5），也与真实客户端行为不符（Claude/coding agent 中途换模型不会被拒）。用户裁决：网关不解析会话负载，是否支持由模型/provider 自身处理。**改动**：① 整体删除 `_has_non_migratable_history` + OpenAI/Anthropic 双守卫（多候选池照常按优先级转发，会话亲和需求一并撤销）；② vision 从排除维度降为**软优先排序**：带图请求把 vision-capable 候选排前（`(not vision_pref, priority, id)` 键），其余候选仍按优先级参与同一尝试链 — 没配置 VL / 无可用 VL 时纯优先级正常调用（不再 400 `no_compatible_target`）；`feature_unsupported` 理由与 `CandidateDecision.detail` 字段删除，`_vision_capable` 三态保留（None=未知=无偏好）；③ `no_ready_target` 503 语义不变。浏览器门禁 test_08 重写为直通 200 契约（真实 chromium）。④ 顺带补齐直连/池链路差异（链路梳理裁决）：池 OpenAI 路径流式请求透明注入 `stream_options.include_usage=true`（对齐直连 PR-G2）— 此前池流式流量 RequestLog token 记 0、dashboard 统计失真；setdefault 不覆盖客户端显式选择，注入先于选路（本地/云候选同享）；Anthropic 路径无对应缺口（其流恒带 usage，message_start/message_delta 由 SSE 旁路提取）。 |
| **v7.9.1** | **2026-11-01** | **PR-26：云模型注册表 floor 语义 — 白名单/spec 模型不再被发现的瞬时失败静默驱逐（P0 事故修复）** — 事故：tathr-glm `/models` 整点轮询 600s SSL 超时被当作「该 provider 0 模型」，`discover_all()` 全量重建注册表把白名单模型 glm-5 静默逐出 → 下游 404 `Unknown model: glm-5`，直到用户手点「模型发现」才恢复。修复：核心不变量 = 每 enabled provider 的注册表条目恰为 floor(P) = specs ∪ whitelist，上游 `/models` 只丰富元数据（新抓取条目 → 旧注册表条目 → 裸 CloudModel 三级回退）**从不缩减 floor**；`_discover_provider` 三态化（`None`=抓取失败 / `list`=成功，失败与「上游 0 模型」可区分）；`__init__` 启动即注册白名单（消灭重启后 ~1h 的 404 空窗）；策展重建去 `_candidates` 快照依赖（重启后策展动作不再丢白名单）；`reload()` 调和注册表（删/禁 provider 清残留、新 provider floor 就位）+ 末尾幂等 `start_polling()`（SIGHUP 后轮询不再永久停摆）。移除唯一途径 = 显式用户动作（取消勾选/移除/删/禁 provider，用户裁决「白名单赢」）；缺席成功抓取的白名单模型按状态迁移 WARNING 一次（"kept routable — whitelist wins"），不整点刷屏。**安全加固**（评审 2×MEDIUM）：reload 严格 per-provider floor（YAML 取消勾选即时生效）+ `discover_all` 发布临界区对账（堵并发 reload 双向竞态）。已知残留（记录在案）：`stop_polling` join 超时可致短暂双轮询（自限，两线程收敛同一 floor；加固 = 线程代际 token，follow-up）。 |
| **v7.9.0** | **2026-10-31** | **模型池能力归模型 / 池归优先级（PR-25）：vision 是唯一请求感知维度** — 能力声明从池候选移回模型本体（业界 LiteLLM Router / OpenRouter 模式）：本地 `models.d` `model_type: vl`、云 `cloud_provider.yaml` `supports_vision: true`（云面板「视觉」chip 点亮即声明）；池退化为纯路由表（model ref + priority），候选 `features` 字段退役（读时容忍不参与路由），tools/stream/structured 不建模恒放行。路由语义：带图请求只在 vision-capable 候选中按优先级选；无图请求纯优先级、**无「跳过 VL」规则**（VL 排最前就全接，用户裁决）；池内无视觉候选 + 带图 → 400 自解释（候选 id + `feature_unsupported` + `request requires vision` + 固定码 `no_compatible_target` + 模型侧声明指引）。7.8.0 的编辑器能力列/全能力徽章、云面板 supports_tools chip、`.x` 排除态全部退役。**安全加固**：`local_vision` 三态化（`frozenset | None`）— 元数据源不可用（mgr 缺入口/列举异常）≠ 确认无视觉，堵住 `allow_cross_location` 下元数据故障把带图请求 fail-open 改道云端的路径（评审修复 c2368fa）。前端候选卡新增「视觉」小标（数据源 runtime 端点 5s 轮询，同 selector 判定源）。部署后一次性运维：3 个云视觉模型（cand-1a18c915094s/p、cand-mvs52l4h）在云面板点亮视觉声明。 |
| **v7.8.0** | **2026-10-31** | **模型池能力默认语义反转（PR-24）：空声明 = 全能力，仅显式声明构成约束** — deepseek harness 带 `tools` 调 `iff/premium` 全候选 `feature_unsupported` 400（旧语义把「没声明」当「仅纯文本」，拦死 agent 调用基础；纯 `stream` 请求同被拦）。反转后单一规则：`features` 空（候选配置或证据）= 无约束放行一切需求；非空 = 严格 `required ⊆ allowed`。400 自解释：候选 id + `missing=/declared=` 明细 + 面板解除指引；请求日志错误码仍为固定码 `no_compatible_target`。显式约束两通道：面板编辑器逐候选「能力」控件（4 复选框草稿、全勾存空声明、空草稿拒绝）+ `cloud_provider.yaml` 三态能力标签（仅显式 `false` 约束）。catalog 本地 features 恒空（modality 仅展示）、云三态推导。**顺带修复**：`_forward_request` 池路径 `conn.settimeout` AttributeError（本地池候选转发必 unreachable，浏览器门禁 test_08 实锤）→ timeout 走 `make_conn` 构造参数，非池路径字节不变（PR-14 冻结面不动）。存量零迁移：空声明经反转自动解封，4 个遗留 `[vision]` 显式约束保留可在新 UI 解除。 |
| **v7.7.2** | **2026-10-30** | **Dashboard 候选 id 生成加随机后缀（Minor #3）** — 7.7.1 起候选 id 跨池全局唯一，编辑器新增候选的 id 生成从纯 `Date.now()` 改为 `cand-<ts36>-<rand6>`：同毫秒批量/程序化添加不再可碰撞跨池（碰撞概率 ~1/2.2e9，服务端 `load_pools_dict` 全局唯一校验兜底）。真浏览器端到端验证：模态添加 ×2 互异 → 预览 → 应用 → 服务端接受。 |
| **v7.7.1** | **2026-10-30** | **模型池候选 id 跨池全局唯一（内部不变量）** — 候选 `id` 是决策/事件/日志引用的稳定标签；此前静态校验仅池内唯一，同一 id 可落在两个池（会让按 id 的引用归属歧义）。`load_pools_dict` 新增跨池全局唯一校验：同一 id 落在 >1 个不同池即拒绝并报出涉事各池（sorted），池内重复仍由 `_parse_pool` 兜底、不重复报错。fail-closed：update/flip 返回 400、reload 保留末次良快照 + 错误横幅、validate 端点/编辑器保存前即提示。纯校验加固、零路由行为变更；生产配置（无跨池重复）不受影响。全套 1894 绿 + fresh-context 评审（无 Critical/Important；Minor：补池内-不触发跨池消息的测试 pin、注释改准确的防御性表述）。 |
| **v7.7.0** | **2026-10-30** | **模型池层模态路由（纯配置、不加深架构）** — 让模型池感知请求模态、自动选路到对应模态模型：① catalog 纳入 VL 模型（`features` 由 modality 推导，selector 建库时快照，据此做模态选路）；② 云端能力打标端到端（人工声明 `supports_vision`/`supports_tools`，UI 选择框 + chips 而非手编 YAML；修复序列化契约 — caps 显式写盘 True/False，此前 toggle-off 静默丢键）；③ 调用树完整候选链（每池全部候选按优先级显示，每候选五态灯 + 名，`off` 灰点 + 文字降暗；by-id 类翻转零闪烁）。路由规则实证：视觉请求经 `dispatch.extract_requirements`（OpenAI `image_url`/Anthropic `image` 块 → `vision=true`）→ selector 以 `feature_unsupported` 排除纯文本候选，绝不打到不认图的模型。颜色规格：挂了/耗尽（`off`/`cool`）统一灰，`probe` 保留黄色呼吸（恢复中），`ok`/`flow` 绿。评审修复：chips 双重转义（含 HTML 特殊字符厂商名打标 404）、`premium`/`small` 预填改 active-first（避免默认建议到需 `iff switch` 的独占 VL 模型）。全套 1892 绿 + 真实浏览器门禁（模态选路/五态灯/打标持久化）。 |
| **v7.6.4** | **2026-10-30** | **PR-23a 语义修正（Option A）：off 迁移宽限** — `policy=off` 时未注册/过期 KEY 放行并记 warning（消除激活瞬间打挂带占位 KEY 客户端的 2026-10-30 事故）；吊销与 scope 边界在 off 下仍生效，pools/all 行为不变。 |
| **v7.6.3** | **2026-10** | **PR-23a：API KEY 安全后端** — 256-bit 随机 KEY、SHA-256 摘要存储、生成时只展示一次；off/pools/all 渐进鉴权（保留旧 KEY 权限）；scrypt 管理密码、15 分钟 HttpOnly 会话、Host/Origin/CSRF 防护；管理 API + `iff keys init/set-password/recover/policy`（recover 受控重建丢失/损坏存储，重建后默认 all 强制、绝不静默退回匿名）。默认不初始化、不启用生产强制；独立「密钥」页面另由 PR-23b 交付。 |
| **v7.6.2** | **2026-10** | **PR-22A: NInfer 引擎 detached 化 — 修复引擎随网关停机陪葬（PR-20 收养前提证伪的兑现）** — 21:12 生产重启实证：attached `docker run` 客户端是 proxy 子进程（同 systemd cgroup），`KillMode=control-group` 停机 SIGTERM 经 docker sig-proxy 转发进容器 → 引擎优雅退出 + `--rm` 销毁（docker events: kill signal=15 → die exitCode=0 → destroy）→ PR-20 三态收养从未有对象（评审「attached 容器可幸存」实验客户端不在被停 unit 的 cgroup，结论证伪）。修复：`docker run -d`（客户端即退、cgroup 内无长驻子进程）+ `--log-opt max-size=50m --log-opt max-file=3` 日志旋转（json-file 驱动实证接受）+ 容器名 6 轮存活探测（`--rm` 容器退出即移除 → inspect rc≠0 判立即退出，附 `docker logs` 诊断尾）+ 引擎日志源改 `docker logs --tail`（PM 错误信息与 adapter `fetch_engine_metrics` 同源，替代 attached 客户端流式落盘 log_file；5000 行 ≈ 原 500KB 窗口行数等价）+ pid 恒 None（与收养同构，gpu_state/facade 全消费方已容忍 falsy pid）。沙箱 systemd 实弹冒烟（假引擎镜像 + `KillMode=control-group` 单元）：4s 健康 → unit stop 整 cgroup kill → 容器 Running=true 仍服务 200 → 二次启动 `NInfer adopt — reusing (no cold start)` 收养首次有对象。全量 1813 绿；PR-14 转发核心零触碰。spec：`specs/pr22-engine-detached/`。 |
| **v7.6.1** | **2026-10** | **PR-21: 模型池双修复** — ①本地模型双协议识别失效：catalog 只给 vllm 声明 anthropic → ninfer 候选存盘 `declared_protocols` 钉死 openai-only → anthropic 证据恒 UNKNOWN（selector `no_evidence`，dry-run `no_compatible_target`）。本地 anthropic 路由是零翻译直通（`forward_anthropic_local` → 引擎原生 `/v1/messages`），NInfer 7 天线上 10098 次实证。修复：`_LOCAL_PROTOCOLS` 增 ninfer/sglang 双协议（sglang 为用户确认「本地框架默认双协议」）+ `PoolRegistry(local_protocols=)` 回调按引擎实时映射重铸 DECLARED 基线（存量配置免迁移自愈；store 实测条目仍覆盖；收窄方向同样生效）+ proxy_manager 接线。②模态预览通过后应用钮灰死：renderEditor 把 disabled 烘进 DOM，mpEditPreview 成功只改 JS 态不重渲染（重渲染会抹掉预演结果）→ 应用钮加 `id=mpEditApply`，预览通过外科移除 disabled/title；`mpEditPoolParam` 失效补 renderEditor（唯一漏重烘的编辑操作）。测试：单测/VM/浏览器三层，浏览器硬门禁新增 test_05c 全链路（建池→编辑器→预览双协议均选择→应用→revision+1），全部先 RED 后 GREEN；全量 1807 绿；浏览器门禁 9/9。spec：`specs/pr21-model-pool-fixes/`。 |
| **v7.6.0** | **2026-10** | **PR-20: 重启零中断 P1** — P0 解剖：91.7s 拒连（vendored aiohttp 双花 shutdown_timeout + 非守护 executor join 拖到 systemd 默认 90s SIGKILL）+ ~15min 引擎冷启（无条件 pre-stop docker stop 杀健康容器 + 垂死 reconcile 毒写 state.db）。四项：① SIGTERM 有界排空（`EDGE_SHUTDOWN_DRAIN` 默认 30s；`asyncio.wait` 总 deadline 兜底 vendored aiohttp 双窗口）→ 请求日志有界终刷（`flush_blocking`：RLock 串行化所有 flush + 有界 join，只刷不关）→ `os._exit(0)` 硬退出跳过非守护线程 join；② `start_ninfer` 三态收养（健康→收养零成本 / 年轻未就绪→按龄等待 grace / 年老不健康·镜像不匹配→重建）+ `container_exists` 身份探针（docker inspect，running+镜像串匹配，非变异）+ lifecycle 守卫前现实识别（引擎在场跳过新分配 VRAM/CUDA 守卫 — 杜绝存活引擎自食 30GB 显存被拒）；③ StateDB 封印（SIGTERM 第一时间 seal，垂死进程禁写状态，新进程从现实推导；写屏障 RLock 贯穿提交 + 有界 acquire 防 SIGTERM 关键路径挂死）+ `ProxyManager.begin_shutdown` + watchdog 重启 worker 关停围栏（check+mutate 原子 + worker 排空）；④ 面板热失效实证（隔离子进程真实 HTTP + SIGHUP，发版零重启）。质量门：独立 fresh-context 评审 7 发现全闭环（修复 5 + cgroup 归属实验解决[attached/detached 容器均不随 user unit 死，默认 KillMode=control-group 足够] + 同名镜像契约收窄[重启网关≠重配引擎，升级需显式 iff stop]），重审无 Critical/Important（7 Minor 存档 REVIEW.md），全量 1803 绿 × 双树（sandbox + 干净提交树）；转发核心路径零改动（PR-14）。生产验收：拒连 9.77s（P0 基线 91.7s）。部署：systemd `TimeoutStopSec=75`。 |
| **v7.5.0** | **2026-10** | **模型池面板重构（大手术）：调用树 + 四组常驻配置 + 对比度地基 + 浏览器交互门禁** — v7.2–7.4 设计判失败（配置入口=一次性向导，用后即消失）→ 重构为「顶部已配置调用树 + 底部四组常驻模型组卡」：①调用树：每池一行 `:8999 ── iff/<角色> ── <模型叶>`（fast/premium/small/classifier 固定序 + YAML 手工组追加），态徽标五态（未配置/空闲/调用中/冷却中/故障）+ 双链路段着色（flowing 绿=真实数据交换），类翻转走 applyDynamic by-id（mp-tlink-a/b、mp-tstate）零闪烁，有事件行 cursor+点击展开故障时间线（与卡片共享 _timelineOpen）；②四组常驻卡：未配置卡 = 角色说明 + 目录下拉（手势预热）选模型即建池，走 A2 三段预览→应用链（validate + 双协议 dry-run，两协议均无可用候选才拦），CAS 基点 = 当前 revision（非旧向导硬编码 0，raw 基底防丢既有池）；已配置卡保留高级配置/接入片段/启用开关 — 四组任何时刻都可配置，配置界面不再消失；③对比度地基：`:root`/`[data-theme="light"]` color-scheme 双主题（原生 select 弹层配色跟随）、select/option 显式背景景、幽灵 token（`var(--line,#e2e8f0)` 等）全灭；④向导全删（mp-wizard 零残留）；⑤浏览器交互硬门禁 `tests/interactive/test_model_pools_browser.py`（真实 chromium + scratch 代理 HOME 隔离 + 假云 provider 静态注册换模靶，零后端改动）：零池四卡+树 / 在跑模型建池翻转 / 未就绪目标被门禁拦 / 换模树叶更新 / 模态 Esc / 双主题 computed contrast ≥4.5:1（15 选择器全词汇含活会话 diff 条）+ colorScheme 钉位 / console 零 error；负向验证：抽查注释 color-scheme → RED；未重构树 745acd7 跑同一门禁 6/7 FAIL（布局契约拦截）。纯前端 + 测试，零转发行为变化。 |
| **v7.4.0** | **2026-10** | **模型池 UI/UX P3：延迟心跳 + 失败时间线 + 活体光带 + 劣化提示（运营可观测层）** — 数据底盘：CooldownStore 事件环（deque 256：cooldown/quarantine/probe_start/probe_pass/probe_fail，新在后）+ `model_pool/history.py` PoolHistory 延迟环（每候选 40，只记成功且有 TTFT；run_attempts 可选旁录，缺省零变化）；两个只读端点 `GET /admin/model-pools/latency`（每候选最近 20 点）+ `GET /admin/model-pools/events`（fp→池/候选映射，孤儿指纹丢弃，每池最近 50，未配置 200 空）；前端 C1 延迟心跳迷你图（60×24 SVG by-id 更新零闪烁）+ C2 失败时间线（「故障时间线 · N」toggle 展开 30min 横向轴，事件点着色 + 原生 title，展开态进 sig）+ C3 活体光带（池顶三态：flow 真实数据交换 30s 窗口流动 / idle 可路由静默 / dark 不可路由虚线；不可路由优先）+ C4 劣化提示（首候选冷却而服务由回退候选提供 → 引导条 + 查看回退链高亮 + × 关闭同态不重现、劣化解除重新武装）；全部动效进 reduced-motion 降级块。后端零转发行为变化（旁录 + 只读端点）。 |
| **v7.3.0** | **2026-10** | **模型池 UI/UX P2：行内 diff 编辑 + 乐观 UI + 向导成果卡 + 键盘流 + 状态过渡** — A2 行内 diff 两步换模（池卡片原地展开选择条「替换为…」→ diff 预览（增删行/协议/能力变化）→ 应用，免进模态；候选目录手势预热 primeInline：mouseover/focusin 预取一次，纯渲染/轮询零目录 fetch，目录不可用降级提示用编辑器）；B2 乐观 UI（开关 POST 期间 mp-busy 骨架扫光 + 状态灯先置目标态，成功接真值、失败回滚 + 常驻 banner）；A4 向导成果卡（创建成功 → 出口卡：已创建 N 池 + 逐池复制 OpenAI/Anthropic 接入片段 + 完成返回列表，展示期间轮询暂停）；B4 键盘流（e 进编辑器、Esc 两级退出：行内条 → 模态；输入控件聚焦时不抢键；未过预览 apply 禁用 + title 告知原因）；B3 状态过渡（mp-dot/mp-lamp/mp-chosen 色彩过渡统一 var(--dur)/var(--ease) 杜绝硬切，reduced-motion 降级块逐类显式收录）。纯前端展示层，零后端改动。 |
| **v7.2.0** | **2026-10** | **模型池 UI/UX P1：动效令牌 + 候选体检卡 + 错误即导航 + 局部渲染** — Motion/Depth 令牌集中定义（`--dur-fast/--dur/--dur-slow/--ease` macOS 质感缓动）+ `prefers-reduced-motion` 全局降级一刀切；候选行表格 → 横向体检卡（状态灯五态 mp-dot：probe 脉冲 > cool 暗态+环形倒计时 > flow 真实数据交换呼吸（last_attempt.ok 且 <30s，用户拍板）> ok routable 静默 > off unroutable；协议徽章 declared‖evidence + tools/vision 能力点；冷却/隔离环形倒计时 --p 首见锚定总时长客户端递减）；A3 错误即导航（mp-action-banner 常驻行动横幅：开关/创建/回滚失败置横幅带重试入口，成功清除，toast 保留即时反馈）；B1 局部渲染（结构签名不变 → 不重写 innerHTML 只走 applyDynamic 按 id 定点更新，轮询零闪烁）+ 本地倒计时（1s interval 懒启动，以 runtime 拉取时刻为锚本地递减，零 fetch）。纯前端展示层，零后端改动。 |
| **v7.1.2** | **2026-10** | **池候选目录（后端权威单一元数据总线）** — 新增 `GET /admin/model-pools/catalog`（`model_pool/catalog.py`）：本地 = models.d 中 model_type==llm 模型（条目名 = served_name，TTS/ASR/embedding 不进 chat 池），云 = cloud_models 可路由集合（与 runtime_view 同源，provider.candidates 非 routable 别名按构造不进目录，「目录里 ⇔ dispatch 能路由」）；条目携带 protocols（云来自发现结果，本地按引擎映射 declared 态）与 tools/vision 能力。前端向导/编辑器不再刮 `/models` 与 `/admin/cloud/providers` 逆向猜 schema（上一版云目录因前端读不存在的 pv.models 静默恒空）— 选择键 `local:<name>`/`cloud:<provider>/<model_id>` 不变，候选声明协议/能力改由目录条目供给。目录失败时编辑器降级提示、向导可手填。 |
| **v7.1.1** | **2026-10** | **模型池终审修复收尾** — `GET /admin/model-pools` revision 与 raw 单锁原子读取（消除穿插 update 导致的旧基点 POST 反复 409）；CooldownStore 最近尝试记录加上限（512，超限淘汰最旧，防指纹演变单调增长）。 |
| **v7.1.0** | **2026-10** | **模型池运营视图（Dashboard ops）** — 三态配置视图（已配置/从未配置→初始化向导/文件损坏→错误横幅且保留最后有效快照）；每池双协议健康灯（首选服务中/回退中/无可用候选）；候选链实时运行态（服务中/未启动/冷却与隔离倒计时+原因、半开探测中、最近一次尝试结果）；三段式编辑器（raw 基底防丢数据、一键换模=直接替换并继承优先级、validate+dry-run 编辑态预览门禁、CAS 应用基点固定为打开时 revision 堵后台刷新旁路、会话内一键回滚）；空态四角色向导（fast/premium/small/classifier 预填启发式，CAS expected_revision=0）；接入片段（OpenAI/Anthropic 复制即用，含 ACL/`/v1` 陷阱提示）。新增 `GET /admin/model-pools/runtime`；dry-run 支持 `config` 编辑态预览。 |
| **v7.0.0** | **2026-10** | **逻辑模型池（iff/ 统一逻辑名 + P2 预算内故障回退）** — OpenAI/Anthropic 双协议同一逻辑名 `iff/<pool>` 调度（协议兼容矩阵过滤，零协议转换）；热映射 registry（不可变快照 + revision CAS + SIGHUP 三态重载）；P2 固定错误动作表回退（max_attempts/deadline 统一预算、429 Retry-After 预算内等待、401/403 端点冷却、404 隔离、半开单飞探测、提交后永不重放）；物理目标容量门 `acquire_target`（跨池/本地直连共享，不双扣 RPM/全局）；跨位置回退默认关闭逐池显式开启，本地候选 ready_only 绝不自动启动模型；RequestLog 按物理模型归属费用 + attempt 失败只进进程日志；dashboard 池面板 + admin API + dry-run；`/v1/models` 逻辑名 owned_by=iff-pool。无 `model_pools.yaml` 时全惰性，行为与现状一致。单元+集成 1543 例全绿（提交树 1502），终审（独立上下文）20 项发现全部闭环。 |
| **v6.1.2** | **2026-09** | **四卡统一墙钟对齐固定窗分桶 + Chart 5min 节流** — Dashboard 四张统计卡统一按墙钟对齐固定窗口分桶；图表数据 5 分钟节流刷新。 |
| **v6.1.6** | **2026-10** | **Cloud tab 发现计数去重 + 空态文案修正** — `/admin/cloud/discover` 与 `/admin/cloud/reload` 的 `cloud_models` 只数短名键（双键注册表此前把 4 个模型报成 8，toast 与行内"可路由"计数矛盾）；models 数组同步去重；策展面板"发现候选"空态文案不再让用户重复点「发现」（千帆类厂商无 `/models` 端点 → 永远无候选，改为指向"已声明"手填路径）。unit 1177 全绿。 |
| **v6.1.5** | **2026-10** | **云 Provider 测试门禁（Cloud tab UX 重做）** — 添加门禁：预设/手动 Provider 必须先测试通过才可添加（R1/R2，手动表单支持可选探测模型 1-token 真实生成验证）；`POST /admin/cloud/test` 重做（允许未注册 URL，内网中转站 http/私有网放行，仅云元数据 169.254.169.254 硬拦，删"已注册主机"白名单）；新增 `POST /admin/cloud/provider-test`（服务端用已存 key 测全部 base，前端不传不回显 key）；探测 403 + not-supported → `model_unavailable`（百炼"模型不在套餐"语义）；Provider 表新增"测试"状态列（未测试/通过/警告/失败+时间，sessionStorage 持久）；"发现全部/单个"发现后自动打开有候选的策展面板（R3，不再是死胡同 toast）。空 key 不发空鉴权头；转发核心路径未动（PR-14）。unit 1176 + integration 109 全绿。 |
| **v6.1.4** | **2026-10** | **健壮性审计 5 项代码修复 + 仓库卫生** — H2 多副本端口竞态（副本改用请求局部 `dataclasses.replace`，不再改写共享 `model_obj.port`）；M1/M2 forwarder socket 泄漏（`conn.close()` 下沉 `finally` 三路径统一关闭 + header 发送段 try/except 早断关上游 `resp`）；M3 proxy_manager `switch` 异常时清空 `switching_target` 防 503 卡死至 reconcile；M7 gpu_state 孤儿存活探测 `os.killpg`→`os.kill`（fuser 恢复的非 leader 活 PID 不再误判 dead）。`.gitignore` 补 `_deps/`·`.playwright-mcp/`·`vault/`·`/*.png`；`scenarios.yaml` 去注释化 + kv_capacity 重校准。unit 1154 + integration 109 全绿。 |
| **v6.1.3** | **2026-10** | **R5 响应缓存排除空内容** — `choices[0].message.content` 空 / 纯 thinking（无 tool_calls）的响应不写缓存；HIT 命中陈旧空条目时按 MISS 处理并移除（记 replayed-empty 日志）；Anthropic 形 content blocks（thinking-only 不缓存，text/tool_use 缓存）同一判据；新增 13 个空内容排除用例。agents 委派后 reclassify 提前到响应前（前端刷新不再读到旧状态）。 |
| **v6.1.1** | **2026-09** | **KV 池场景化 + VL 统一 NInfer** — `kv_capacity` 成为场景可选字段（per-scenario KV 池，场景写它即覆盖模型 YAML 固定池，不写=沿用）；引擎硬约束校验（kv ≥ 窗口否则 ❌ 拦截启动失败）；KV C 联动防 OOM（高并发档降 KV）；NInfer 超卖%按场景 kv 数值化展示；Qwen38-27B-VL 统一为 NInfer 版（vllm 版归档备份）；修复误入库的 SQLite 运行态文件并补 gitignore。 |
| **v6.1.0** | **2026-09** | **场景预设调优（iff tune）** — 三层架构（模型 YAML 只读 / `scenarios.yaml` 侧车 / 机器本地应用层），default 一等化、启动即读、展示读磁盘、`fcntl.flock` 文件锁；NInfer 双模型统一 3 场景（short-ctx / small-batch / big-batch，MTP draft 按档位启用 2/3，应用后自动冒烟）；Dashboard 场景控件（三阶段模态框）；`/admin/tune*` 端点。 |

---

## Hardware

- **目标硬件**: NVIDIA Blackwell RTX 50 系列（RTX 5090 / 5090D / 5080 / 5070 Ti）——NVFP4 加速路径（NInfer 引擎）为 Blackwell 专属
- **验证环境**: NVIDIA GeForce RTX 5090D, 32 GB GDDR7, 512-bit, 1792 GB/s, Blackwell (SM 12.0)
- **RAM**: 64 GB DDR5
- **OS**: Ubuntu 25.04, Python 3.12+

## License

[Apache License 2.0](LICENSE) —— 含显式专利授权条款，对推理/网关类基础设施更稳妥；贡献即按同许可授权。

---

**[InferFabric](https://github.com/vincentlau2046/InferFabric)** · [产品主页 atlaswork.cn/inferfabric](https://www.atlaswork.cn/inferfabric/) · [AtlasWork 全栈 AI 工作站](https://www.atlaswork.cn/) · [Apache License 2.0](LICENSE)
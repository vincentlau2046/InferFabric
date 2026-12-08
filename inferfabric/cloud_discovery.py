"""云端 Provider 自动发现与配置管理

从 cloud_provider.yaml 加载 provider 配置，
通过 GET <openai_base>/models 自动发现可用模型，
构建 CloudModel 注册表供路由决策使用。

v4.6.0: 模型能力属性 (context_window, max_output_tokens 等)
  - cloud_provider.yaml 的 models: 段可手动指定
  - 自动发现结果与手动配置合并（手动优先）
"""

import hashlib
import logging
import math
import os
import re
import time
import threading
import json as _json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Optional

import yaml
import urllib.request
import urllib.error

from inferfabric.egress import NO_PROXY_OPENER

log = logging.getLogger("inferfabric.cloud_discovery")

# 同 forwarder.py：provider 发现请求禁止走环境系统代理（一次性快照、代理
# 客户端退出后全量 ECONNREFUSED），一律直连。
urlopen = NO_PROXY_OPENER.open

# 发现请求显式 User-Agent：urllib 默认 "Python-urllib/3.x" 会被 Cloudflare
# 返回 403 error code 1010（浏览器签名封禁）→ 候选列表恒为空。
_CLOUD_UA = "inferfabric/6.1.6"

# 云模型能力标签键（L2b 打标唯一接受的键）：上游 /models 不提供能力元数据，
# 人工声明存 model_specs，经 _merge_model_spec 注入注册表。
_CAPABILITY_KEYS = ("supports_vision", "supports_tools")

# Attribute-edit (App modal) extension keys: int context/output caps +
# float prices (¥/1M tokens). Accepted alongside _CAPABILITY_KEYS by
# update_model_spec and persisted into model_specs.
_SPEC_INT_KEYS = ("context_window", "max_output_tokens")
_SPEC_FLOAT_KEYS = ("price_input", "price_output", "price_cache_hit")
_SPEC_ALL_KEYS = _CAPABILITY_KEYS + _SPEC_INT_KEYS + _SPEC_FLOAT_KEYS

# PR2: 调用别名命名空间 — 与本地调用名、池逻辑名、云短名、其他别名隔离。
# 保留前缀 fabric-（模型池命名空间）不可占用。
_ALIAS_RE = re.compile(r"^[A-Za-z0-9._:@-]+$")


def validate_alias(alias: str, provider: str, model_id: str, *,
                   local_names, registry_short_names, other_aliases) -> "tuple[bool, str]":
    """调用别名合法性校验 → (ok, 拒绝原因)。

    规则（spec §3 PR2）：非空；不含 '/' 与空白；仅允许 [A-Za-z0-9._:@-]；
    保留前缀 fabric- 拒绝；与本地名/池逻辑名（由调用方并入 local_names）、
    任一云短名、其他别名撞名拒绝。冲突拒绝且不写入。
    """
    if not alias or not alias.strip():
        return False, "别名不能为空"
    if "/" in alias:
        return False, f"别名不能包含 '/': {alias}"
    if any(c.isspace() for c in alias):
        return False, f"别名不能包含空白: {alias}"
    if not _ALIAS_RE.match(alias):
        return False, f"别名仅允许字母、数字与 . _ : @ -: {alias}"
    if alias.startswith("fabric-"):
        return False, f"保留前缀 fabric- 不可用作别名: {alias}"
    if alias in local_names:
        return False, f"与本地模型/池调用名冲突: {alias}"
    if alias in registry_short_names:
        return False, f"与云模型调用名冲突: {alias}"
    if alias in other_aliases:
        return False, f"与其他调用别名冲突: {alias}"
    return True, ""


@dataclass
class CloudModel:
    """云端模型条目。"""
    model_id: str
    provider: str
    openai_available: bool = True
    anthropic_available: bool = False
    # release/7.12.48: Anthropic 接入开关（接入侧，如 Claude Code）。
    # 缺省 True（存量状态无 anthropic 键 = 开，向后兼容）；spec 显式
    # anthropic: false 才关闭。anthropic_available 派生 =
    # access ∧ (anthropic_base ∨ openai_base) —— 可用性与上游端点解耦：
    # openai-only 上游由 anthropic_cloud_bridge 转换接管。
    anthropic_access: bool = True
    discovered_at: float = 0.0
    # v4.6.0: 模型能力属性 — 对齐 OpenClaw model spec
    name: str = ""                   # 人类可读名称, e.g. "DeepSeek V4 Flash"
    context_window: int | None = None       # 模型理论最大上下文
    max_output_tokens: int | None = None    # 模型理论最大输出
    contextWindow: int | None = None        # 实际可用上下文 (考虑流控)
    maxTokens: int | None = None            # 实际建议最大输出 (考虑流控)
    input: list[str] = field(default_factory=lambda: ["text"])  # 输入模态
    reasoning: bool = False           # 是否支持思考模式
    # 7.8.0 三态能力标志：None=未设置（默认全能力，不构成信息）/
    # True=确认支持 / False=显式约束（catalog 据此出 features 约束快照）
    supports_vision: bool | None = None
    supports_tools: bool | None = None
    # G-2: 价格字段 (¥/1M tokens)
    price_input: float = 0.0
    price_output: float = 0.0
    # 缓存命中价格（¥/1M tokens）：normalize_usage 口径下 tokens_in 已含
    # 缓存命中部分，计价时命中部分按本价、其余输入按 price_input；
    # ≤0 = 未配置 → cost_of_row 命中部分按 price_input 保守计费
    price_cache_hit: float = 0.0
    # 自定义扩展字段 (YAML 中的额外 key-value)
    extra: dict = field(default_factory=dict)

    def to_api_dict(self) -> dict:
        """转换为 OpenAI /v1/models 响应格式的 dict。
        
        字段对齐 OpenClaw openclaw.json model spec:
        - contextWindow / maxTokens: 实际可用值 (考虑流控)
        - context_window / max_output_tokens: 模型理论最大值
        """
        d = {
            "id": self.model_id,
            "object": "model",
            "owned_by": f"cloud:{self.provider}",
            "permission": [],
        }
        # release/7.12.48 终审 I7：/v1/models 与 admin 发现面一致暴露
        # 接入开关与派生可用性（消费方可预判 /v1/messages 是直连、转换
        # 还是 501，而非试错）
        d["anthropic_access"] = self.anthropic_access
        d["anthropic_available"] = self.anthropic_available
        if self.name:
            d["name"] = self.name
        # 填充能力属性
        caps = {}
        # 实际可用值 (client 优先使用)
        if self.contextWindow is not None:
            caps["contextWindow"] = self.contextWindow
        if self.maxTokens is not None:
            caps["maxTokens"] = self.maxTokens
        # 模型理论最大值
        if self.context_window is not None:
            caps["context_window"] = self.context_window
        if self.max_output_tokens is not None:
            caps["max_output_tokens"] = self.max_output_tokens
        # 模态与能力
        if self.input:
            caps["input"] = self.input
        caps["reasoning"] = self.reasoning
        caps["supports_vision"] = self.supports_vision
        caps["supports_tools"] = self.supports_tools
        # 自定义扩展
        if self.extra:
            caps.update(self.extra)
        # G-2: 价格字段（is not None 门 — 0 是合法值，truthy 门曾把 0 价丢掉；
        # 与 _serialize_providers 同语义，#18 评审 N2）
        if self.price_input is not None:
            caps["price_input"] = self.price_input
        if self.price_output is not None:
            caps["price_output"] = self.price_output
        if self.price_cache_hit is not None:
            caps["price_cache_hit"] = self.price_cache_hit
        d["capabilities"] = caps
        return d


@dataclass
class ProviderConfig:
    """单个 cloud provider 的配置。"""
    name: str
    api_key: str = ""
    openai_base: str = ""
    anthropic_base: str = ""
    timeout: int = 600
    enabled: bool = True
    # Discovery
    discovery_enabled: bool = True
    discovery_endpoint: str = "/models"
    discovery_interval: int = 3600
    include_pattern: str = ""
    # Routing
    routing_default: str = "cloud_only"
    # v6.1 Phase 1: 发现模型白名单（勾选才可路由；未列出的发现候选仅作候选，不路由）
    enabled_models: list[str] = field(default_factory=list)
    # v4.7.0: ENV-based key management
    key_env_var: str = ""           # API Key 对应的 ENV 变量名
    # release/7.12.48 终审 I6b：加载时 env 缺失的 ${VAR} 引用留档（运行期
    # api_key 置空走既有空 key 401 语义），save_config 原样回写 —— env 后补
    # 重启即生效，引用不再被文本级展开静默吞掉
    api_key_ref: str = ""
    preset_id: str = ""            # 来源预设 ID（可选）
    # PR1: 控制台显示名（仅供人读，非路由名；空 = 未设置）
    display_name: str = ""
    # PR2: 显式调用别名 {调用别名: 上游 model_id} — YAML 中的显式意图，
    # 无凭证；绑定来源身份，重启/重载/再发现均保留（发现不替用户改别名）
    aliases: dict[str, str] = field(default_factory=dict)
    # v4.6.0: 模型能力属性手动覆盖
    model_specs: dict[str, dict] = field(default_factory=dict)


@dataclass
class CloudPreset:
    """v4.7.0: 云厂商预设模板。"""
    id: str
    display_name: str = ""
    icon: str = "📦"
    openai_base: str = ""
    anthropic_base: str = ""
    env_var: str = ""
    discovery: bool = True
    timeout: int = 60
    models: dict = field(default_factory=dict)  # 预置模型规格


class SecretsManager:
    """v4.7.0: 管理 ~/.inferfabric/secrets.env — API Key 安全存储。"""

    def __init__(self, path: Path | None = None):
        self._path = path or (Path.home() / ".inferfabric" / "secrets.env")
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def ensure_file(self):
        """创建 secrets.env（如不存在）并设置权限 600。"""
        if not self._path.exists():
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                self._path.write_text("# IFF Cloud Provider API Keys — auto-generated\n# Do not commit to git!\n")
                self._path.chmod(0o600)
                log.info("Created secrets.env at %s", self._path)
            except OSError as e:
                log.error("Failed to create secrets.env: %s", e)
                raise

    def load(self) -> dict[str, str]:
        """读取所有 key=value 对。"""
        result = {}
        if not self._path.exists():
            return result
        try:
            for line in self._path.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, _, v = line.partition("=")
                    result[k.strip()] = v.strip()
        except OSError as e:
            log.error("Failed to read secrets.env: %s", e)
        return result

    def write(self, key: str, value: str):
        """追加或更新单条 key=value（线程安全）。"""
        with self._lock:
            self.ensure_file()
            existing = self.load()
            existing[key] = value
            lines = ["# IFF Cloud Provider API Keys — auto-generated", "# Do not commit to git!"]
            for k, v in existing.items():
                lines.append(f"{k}={v}")
            try:
                self._path.write_text("\n".join(lines) + "\n")
                self._path.chmod(0o600)
            except OSError as e:
                log.error("Failed to write secrets.env: %s", e)
                raise

    def env_set(self, var_name: str) -> bool:
        """检查 ENV 变量是否已设置且非空。"""
        return bool(os.environ.get(var_name, ""))

    def has(self, var_name: str) -> bool:
        """PR1: secrets.env 中是否已存在该变量（非空值）— key_source=managed 判定。"""
        return bool(self.load().get(var_name, ""))


class CloudDiscovery:
    """云端模型发现引擎。

    用法：
        cd = CloudDiscovery(Path("cloud_provider.yaml"))
        models = cd.discover_all()   # dict[str, CloudModel]
    """

    def __init__(self, config_path: Path | None = None):
        self._providers: dict[str, ProviderConfig] = {}
        self._cloud_models: dict[str, CloudModel] = {}
        # v6.1 Phase 1: 发现候选快照（白名单过滤前的上游 /models 结果，供面板勾选；
        # 不持久化 —— 重启后「刷新发现」/轮询自动补回）
        self._candidates: dict[str, list[CloudModel]] = {}
        # 7.9.1: 白名单模型缺席成功 /models 的「已告警」集合（每转态单次告警，
        # 模型回归即清除；仅 discover_all 读写，无锁需要）
        self._known_absent: dict[str, set[str]] = {}
        self._models_lock = threading.RLock()  # protects _cloud_models + _providers reads/writes
        # 锁序约定: _save_lock → _models_lock (reload 嵌套时)。handler add/delete: _models_lock → save_config(_save_lock)，不嵌套。
        # G-2: price config cached for metrics_aggregator
        self._price_config: dict[str, tuple[float, float]] = {}
        self._last_discovery: float = 0.0
        self._poll_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._config_path: Path | None = config_path
        self._save_lock = threading.Lock()
        self._config_corrupt = False
        # PR2: 已删除 provider 的退役别名 {provider: {alias: model_id}} —
        # 未激活、不可路由、不在 /v1/models 列出；重建同名 provider 不读它
        # （不自动复活），仅 provider-alias 端点显式重设时移除
        self._retired_aliases: dict[str, dict[str, str]] = {}
        # PR1: 配置指纹缓存（文件字节 sha256 前 16 位；缺失/未配置 = "none"）
        self._config_fingerprint = "none"
        if config_path:
            self._load_config(config_path)
            # Register spec-only models on startup so they're visible before first discover
            self._register_spec_only_models(self._cloud_models)
            # 7.9.1: 白名单模型同样启动即注册（floor）— 消灭重启后到首次发现前的 404 空窗
            self._register_whitelist_models(self._cloud_models)

    @property
    def providers(self) -> dict[str, ProviderConfig]:
        return self._providers

    @property
    def cloud_models(self) -> dict[str, CloudModel]:
        with self._models_lock:
            return dict(self._cloud_models)  # return snapshot, not mutable reference

    # ── v4.7.0: Preset Management ──────────────────────────────────

    @staticmethod
    def load_presets(presets_path: Path | None = None) -> dict[str, CloudPreset]:
        """加载预设模板库。"""
        if presets_path is None:
            presets_path = Path.home() / ".inferfabric" / "cloud_presets.yaml"
        # Fallback to bundled presets
        if not presets_path.exists():
            bundled = Path(__file__).parent / "cloud_presets.yaml"
            if bundled.exists():
                presets_path = bundled
            else:
                return {}
        try:
            with open(presets_path) as f:
                cfg = yaml.safe_load(f)
        except Exception as e:
            log.error("Failed to load cloud_presets.yaml: %s", e)
            return {}
        if not cfg or "presets" not in cfg:
            return {}
        result = {}
        for pid, pdata in cfg["presets"].items():
            if not isinstance(pdata, dict):
                continue
            result[pid] = CloudPreset(
                id=pid,
                display_name=pdata.get("display_name", pid),
                icon=pdata.get("icon", "📦"),
                openai_base=pdata.get("openai_base", ""),
                anthropic_base=pdata.get("anthropic_base", ""),
                env_var=pdata.get("env_var", ""),
                discovery=pdata.get("discovery", True),
                timeout=pdata.get("timeout", 600),
                models=pdata.get("models", {}),
            )
        return result

    @staticmethod
    def _env_key_for_provider(name: str) -> str:
        """根据 provider name 生成 ENV 变量名。"""
        return f"IFF_{name.upper().replace('-', '_')}_KEY"

    @staticmethod
    def _inject_secrets_env(secrets_path: Path | None = None):
        """v4.7.0: 从 secrets.env 注入环境变量（不覆盖已有）。"""
        sp = secrets_path or (Path.home() / ".inferfabric" / "secrets.env")
        if not sp.exists():
            return
        try:
            for line in sp.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, _, v = line.partition("=")
                    k, v = k.strip(), v.strip()
                    if k:
                        os.environ.setdefault(k, v)
        except Exception as e:
            log.warning("Failed to inject secrets.env: %s", e)

    # ── Secrets Manager ────────────────────────────────────────────

    @property
    def secrets(self) -> SecretsManager:
        if not hasattr(self, '_secrets_mgr'):
            self._secrets_mgr = SecretsManager()
        return self._secrets_mgr

    def discover_all(self) -> dict[str, CloudModel]:
        """对所有 enabled provider 执行模型发现。返回合并后的模型注册表（= 可路由集）。

        v6.1 Phase 1 白名单制：上游 /models 结果先进 candidates 快照（面板勾选用），
        只有 model_id 在 cfg.enabled_models 里的**才进注册表**（可路由）。specs
        恒进（含手填）。未勾选的发现模型 → None（404），不静默兜底。

        7.9.1 floor 语义（P0 修复）：每个 enabled provider 的可路由集 = floor =
        specs ∪ enabled_models。上游抓取只丰富元数据 + 刷新候选快照，**从不缩减
        floor** — 单一 provider 抓取失败（None）不等于「该 provider 0 模型」，
        绝不静默逐出用户显式勾选的模型。白名单模型离开路由的唯一途径是显式
        用户动作（取消勾选/移除/删 provider/禁用 provider）。
        """
        # 锁内快照旧注册表：floor 兜底时复用旧元数据（如 discovered_at），
        # 同时避免与并发策展 rebuild 的竞态。网络抓取保持在锁外。
        with self._models_lock:
            old = dict(self._cloud_models)
        merged: dict[str, CloudModel] = {}
        for name, cfg in self._providers.items():
            if not cfg.enabled or not cfg.discovery_enabled:
                continue
            try:
                models = self._discover_provider(cfg)
                if models is None:
                    # 抓取失败 ≠ 上游 0 模型：floor 兜底（循环后统一注册）
                    log.warning(
                        "Provider %s discovery fetch failed — keeping floor routable "
                        "(%d whitelisted, %d spec models)",
                        name, len(cfg.enabled_models), len(cfg.model_specs))
                    continue
                # 候选快照（网络抖动时保留旧候选，不覆盖为空）
                if models:
                    self._candidates[name] = list(models)
                enabled_set = set(cfg.enabled_models)
                routed = 0
                for m in models:
                    if m.model_id not in enabled_set:
                        continue  # 非白名单：只作候选，不进可路由注册表
                    routed += 1
                    # 合并手动 model_specs
                    m = self._merge_model_spec(m, cfg)
                    # 同一 model_id 多 provider 时：短名 key 指向首个，
                    # 同时存 <provider>/<model_id> 形式的带前缀 key
                    if m.model_id not in merged:
                        merged[m.model_id] = m
                    merged[f"{m.provider}/{m.model_id}"] = m
                # 白名单模型缺席成功 /models：保留（白名单赢）+ 每转态单次告警。
                # cross-review M-3：无 openai_base 的 provider 根本不抓取
                # /models（_discover_provider 返回 []），其白名单模型缺席是
                # 永久配置状态而非转态 — 不发误导性「absent from /models」告警。
                if cfg.openai_base:
                    fresh_ids = {m.model_id for m in models}
                    absent = self._known_absent.setdefault(name, set())
                    for mid in cfg.enabled_models:
                        if mid in fresh_ids:
                            absent.discard(mid)
                        elif mid not in absent:
                            log.warning(
                                "Provider %s: whitelisted model '%s' absent from /models "
                                "— kept routable (whitelist wins; uncheck in panel to remove)",
                                name, mid)
                            absent.add(mid)
                log.info("Provider %s: discovered %d models (%d routed)", name, len(models), routed)
            except Exception as e:
                log.warning("Provider %s discovery failed: %s", name, e)
        with self._models_lock:
            # 发布前对账当前配置（安全加固，闭合与 reload 的并发竞态）：
            # 抓取在锁外、耗时可达分钟级 — 期间配置可能已变。发布时
            # ① 不复活已删/禁 provider 的条目；② 重跑 floor（补注册
            # reload 期间新增/启用 provider 的 specs ∪ 白名单）。
            merged = {
                k: v for k, v in merged.items()
                if (pcfg := self._providers.get(v.provider)) is not None
                and pcfg.enabled
                # cross-review I-2：per-model 对账 — 抓取按 OLD 白名单过滤、
                # 耗时可达分钟级，期间用户可能已取消勾选/删 spec + reload。
                # 发布只查 provider 级会让显式撤销延迟一轮轮询（≤1h）生效。
                and (v.model_id in pcfg.enabled_models
                     or v.model_id in {(spec or {}).get("model_id") or mk
                                       for mk, spec in pcfg.model_specs.items()}
                     or k in pcfg.model_specs)
            }
            # floor 注册：specs ∪ 白名单（短键 first-wins；白名单兜底复用旧条目元数据）
            self._register_spec_only_models(merged)
            self._register_whitelist_models(merged, old=old)
            if not merged:
                if not self._providers:
                    # reload 进行中的瞬态（providers 已清空未重载）— 保留旧注册表
                    log.warning("Discovery yielded 0 models (config reload in "
                                "progress?) — keeping previous %d models",
                                len(self._cloud_models))
                    return dict(self._cloud_models)
                # 严格 floor：当前配置的 floor 为空（全部撤销/禁用）→ 如实发布
                # 空集，不复活已撤销条目
                if self._cloud_models:
                    log.warning("Discovery yielded 0 models and no floor "
                                "configured — publishing empty registry "
                                "(%d previous models dropped)",
                                len(self._cloud_models))
                    self._cloud_models = {}
                self._last_discovery = time.time()
                return {}
            self._cloud_models = merged
        self._last_discovery = time.time()
        return merged

    def start_polling(self):
        """启动后台轮询（非阻塞）。"""
        if self._poll_thread and self._poll_thread.is_alive():
            return
        intervals = [cfg.discovery_interval for cfg in self._providers.values()
                     if cfg.enabled and cfg.discovery_enabled and cfg.discovery_interval > 0]
        if not intervals:
            return
        interval = min(intervals)
        self._stop_event.clear()
        self._poll_thread = threading.Thread(target=self._poll_loop, args=(interval,), daemon=True)
        self._poll_thread.start()
        log.info("Cloud discovery polling started, interval=%ds", interval)

    def stop_polling(self):
        """停止后台轮询。"""
        self._stop_event.set()
        if self._poll_thread:
            self._poll_thread.join(timeout=10)
            self._poll_thread = None
        log.info("Cloud discovery polling stopped")

    # ── v6.1 Phase 1: 模型策展（勾选=可路由，取消=隐藏，手填=新增） ─────
    # 调用方（handler）负责 save_config() 持久化。

    def get_candidates(self, provider: str) -> list[CloudModel]:
        """发现候选快照（白名单过滤前的上游 /models 结果）。"""
        with self._models_lock:
            return list(self._candidates.get(provider, []))

    def enable_model(self, provider: str, model_id: str,
                     caps: dict | None = None) -> int:
        """勾选发现候选 → 进白名单 + 注册表（可路由）。

        caps（终审 C2）：可选策展键，先应用后发布 —— 此前 enable 端点收下
        anthropic 却不落地，显式拒绝被吞。
        """
        with self._models_lock:
            cfg = self._providers.get(provider)
            if cfg is None:
                raise KeyError(provider)
            if caps:
                spec = cfg.model_specs.setdefault(model_id, {})
                self._apply_spec_keys(spec, caps)
            if model_id not in cfg.enabled_models:
                cfg.enabled_models.append(model_id)
            self._rebuild_provider_registry(provider, cfg)
        return self._routable_count(provider)

    def disable_model(self, provider: str, model_id: str) -> int:
        """取消勾选 → 移出白名单 + 注册表（spec/manual 同名仍在 spec 侧）。"""
        with self._models_lock:
            cfg = self._providers.get(provider)
            if cfg is None:
                raise KeyError(provider)
            if model_id in cfg.enabled_models:
                cfg.enabled_models.remove(model_id)
            self._rebuild_provider_registry(provider, cfg)
        return self._routable_count(provider)

    @staticmethod
    def _apply_spec_keys(spec: dict, caps: dict) -> None:
        """策展键写入 spec 的统一语义（add/tag/enable 共用，终审 C2）。

        bool 能力（supports_vision/supports_tools）：False = 解除打标（键移除，
        不持久化 false）；int/float 属性：None/"" = 清除（键移除），NaN/Inf 拒绝；
        anthropic 接入开关（release/7.12.48）：非能力三态 —— False 是持久约束
        必须落盘，True = 回缺省（删键不落盘）。未知键防御性丢弃。
        """
        for k, v in caps.items():
            if k in _CAPABILITY_KEYS:
                if v is False:
                    spec.pop(k, None)   # 解除打标 → None（无约束）
                else:
                    spec[k] = v
            elif k in _SPEC_INT_KEYS:
                if v is None or v == "":
                    spec.pop(k, None)   # 清空 = 移除属性
                else:
                    spec[k] = int(v)
            elif k in _SPEC_FLOAT_KEYS:
                if v is None or v == "":
                    spec.pop(k, None)
                else:
                    fv = float(v)
                    if not math.isfinite(fv):
                        # #109 N-2 兜底：绕过 handler 的直调也挡 NaN/Inf
                        raise ValueError(f"{k} must be finite, got {v!r}")
                    spec[k] = fv
            elif k == "anthropic":
                # 接入开关（release/7.12.48）—— false 是持久约束必须落盘；
                # True = 回缺省（删键不落盘）。
                if v:
                    spec.pop(k, None)
                else:
                    spec[k] = False

    def add_manual_model(self, provider: str, model_id: str,
                         caps: dict | None = None) -> int:
        """手填模型 → 空 spec 进 model_specs（复用现有管道，spec 恒可路由）。

        caps: 可选策展键（能力标签/属性/anthropic 接入开关）—— 添加时即声明，
        先应用后发布（终审 C2：此前 anthropic 被能力过滤集丢弃，显式拒绝被吞）。
        """
        with self._models_lock:
            cfg = self._providers.get(provider)
            if cfg is None:
                raise KeyError(provider)
            spec = cfg.model_specs.setdefault(model_id, {})
            if caps:
                # add 语义：能力标签原样落盘（显式 false 是池候选活跃约束，
                # 面板 add 表单直传 —— 与 update/tag 的「False=解除打标」三态
                # 语义不同，不可统一）；其余键（anthropic 接入开关/属性键）
                # 走 _apply_spec_keys 统一语义（终审 C2：anthropic 不再被吞）
                spec.update({k: v for k, v in caps.items()
                             if k in _CAPABILITY_KEYS})
                rest = {k: v for k, v in caps.items()
                        if k not in _CAPABILITY_KEYS}
                if rest:
                    self._apply_spec_keys(spec, rest)
            self._rebuild_provider_registry(provider, cfg)
        return self._routable_count(provider)

    def update_model_spec(self, provider: str, model_id: str, caps: dict) -> int:
        """能力打标（L2b）：写 model_specs → 重建注册表（catalog 据此出 features）。

        云模型能力上游 /models 不提供（发现只取 id），model_specs 是唯一
        注入点。spec 不存在则创建 —— 打标即声明，语义与手填/配置声明一致。
        只接受 _SPEC_ALL_KEYS（bool 能力 + int 上下文/输出上限 + float 价格）。

        7.8.0（cross-review I-1）：能力键值 False = **解除打标**（键移除，回三态
        None/无约束），不持久化 false —— 显式 false 自 7.8.0 起是池候选
        活跃约束（catalog 排除词表），面板 chip「关闭」若写 false 会一步
        造出约束且 UI 无回路。显式排除（false）的唯一入口是手编
        cloud_provider.yaml（刻意的摩擦，约束须是明确决定）。
        属性键（int/float）：None = 清除该属性（从 spec 移除）；否则强转
        （int 抛 ValueError → 400 由 handler 兜）。
        键语义统一走 _apply_spec_keys（与 add/enable 共用，终审 C2）。
        """
        with self._models_lock:
            cfg = self._providers.get(provider)
            if cfg is None:
                raise KeyError(provider)
            spec = cfg.model_specs.setdefault(model_id, {})
            self._apply_spec_keys(spec, caps)
            self._rebuild_provider_registry(provider, cfg)
        return self._routable_count(provider)

    def remove_manual_model(self, provider: str, model_id: str) -> int:
        """移除手填模型（不存在 → KeyError，handler 映射 404）。"""
        with self._models_lock:
            cfg = self._providers.get(provider)
            if cfg is None:
                raise KeyError(provider)
            if cfg.model_specs.pop(model_id, None) is None:
                raise KeyError(model_id)
            self._rebuild_provider_registry(provider, cfg)
        return self._routable_count(provider)

    def drop_provider(self, provider: str):
        """删除 provider：移除配置 + 注册表模型 + 候选快照。"""
        with self._models_lock:
            if provider not in self._providers:
                raise KeyError(provider)
            del self._providers[provider]
            self._cloud_models = {
                k: v for k, v in self._cloud_models.items()
                if v.provider != provider
            }
            self._candidates.pop(provider, None)

    def restore_provider(self, name: str, cfg: "ProviderConfig",
                         aliases: dict, entries: dict, candidates: list,
                         retired: dict):
        """#71: DELETE 落盘失败时逆序恢复 drop 前状态。

        cfg 回插 _providers、aliases 重绑回 cfg、注册表条目回插（并集重绑，
        保留 drop 后其他 provider 的新条目）、候选回插、退役表整体重绑回
        快照。调用方传 drop 前快照；本方法持锁整体重绑。
        """
        with self._models_lock:
            self._providers[name] = cfg
            cfg.aliases = dict(aliases)
            self._cloud_models = {**self._cloud_models, **entries}
            if candidates:
                self._candidates[name] = list(candidates)
            else:
                self._candidates.pop(name, None)
            self._retired_aliases = {p: dict(v) for p, v in retired.items()}

    def alias_target(self, alias: str) -> "tuple[str, str] | None":
        """显式调用别名 → (provider, 上游 model_id)；未命中返回 None。

        只查内存 providers 的 aliases（save/load 后随之刷新）；retired
        别名不参与 —— 退役即未激活，不可路由也不可调用。
        """
        with self._models_lock:
            for name, cfg in self._providers.items():
                mid = cfg.aliases.get(alias)
                if mid:
                    return (name, mid)
        return None

    def retire_provider_aliases(self, provider: str):
        """删除 provider 时把其 aliases 移入 _retired_aliases（handler DELETE 调用）。

        退役别名未激活、不可路由、不在 /v1/models 列出；同名 (alias,
        model_id) 显式重设时经 unretire_alias 移除。provider 不存在时
        no-op（drop_provider 的 KeyError 语义不受影响）。
        """
        with self._models_lock:
            cfg = self._providers.get(provider)
            if cfg is None or not cfg.aliases:
                return
            self._retired_aliases.setdefault(provider, {}).update(cfg.aliases)
            cfg.aliases = {}

    def unretire_alias(self, provider: str, alias: str):
        """显式重设同名别名后从 retired 移除（provider-alias 端点调用）。

        显式设置即用户确认恢复 —— 不校验 model_id 是否与退役时一致
        （新意图覆盖旧退役条目）。provider 无退役条目时 no-op。
        """
        with self._models_lock:
            slot = self._retired_aliases.get(provider)
            if slot is None:
                return
            slot.pop(alias, None)
            if not slot:
                del self._retired_aliases[provider]

    def retired_alias_owner(self, alias: str) -> "str | None":
        """别名退役归属提供方（#67）：alias 在任一退役表中即返回该 provider
        名，否则 None。锁内读。"""
        with self._models_lock:
            for provider, slot in self._retired_aliases.items():
                if alias in slot:
                    return provider
        return None

    def _rebuild_provider_registry(self, provider: str, cfg: ProviderConfig):
        """按 floor = (候选∩白名单) ∪ 白名单 ∪ model_specs 重建 provider 的注册表条目。

        7.9.1：_candidates 不持久化 — 重启后（或首次成功发现前）为空，白名单
        模型不再依赖候选快照，按 旧条目（保元数据）→ 裸 CloudModel 兜底。
        """
        # 1. 留档旧条目（floor 兜底复用元数据），再清掉本 provider 的条目
        #    （短名 + provider/ 前缀双键）
        old = dict(self._cloud_models)
        self._cloud_models = {
            k: v for k, v in self._cloud_models.items()
            if v.provider != provider
        }
        # 2. 勾选的发现候选（合并 spec 属性）
        enabled_set = set(cfg.enabled_models)
        for cand in self._candidates.get(provider, []):
            if cand.model_id in enabled_set:
                m = self._merge_model_spec(cand, cfg)
                self._cloud_models.setdefault(m.model_id, m)
                self._cloud_models[f"{provider}/{m.model_id}"] = m
        # 3. model_specs（含手填空 spec）恒注册 —— _register_spec_only_models 对
        #    已注册短名幂等跳过，直接重跑全量即可
        self._register_spec_only_models(self._cloud_models)
        # 4. 7.9.1 白名单 floor：候选快照未覆盖的白名单模型兜底。
        #    （其他 provider 的条目未被清除，short-key first-wins 跳过不受影响）
        self._register_whitelist_models(self._cloud_models, old=old)

    def routable_entries(self, provider: str) -> "dict[str, CloudModel]":
        """该 provider 的可路由条目，键 = provider 内 id（#72）。

        注册表双键（短名 + provider/ 前缀）与带 / 的 model_id 短键统一
        归一到 provider 内 id 去重 —— 此前 `" /" not in k` 过滤把带 /
        的 model_id（如 org/x）整类漏计，且跨 provider 短名碰撞时仅有
        前缀键的 provider 被计为 0。
        """
        prefix = provider + "/"
        out: dict[str, CloudModel] = {}
        with self._models_lock:
            for k, m in self._cloud_models.items():
                if m.provider != provider:
                    continue
                internal = k[len(prefix):] if k.startswith(prefix) else k
                out.setdefault(internal, m)
        return out

    def _routable_count(self, provider: str) -> int:
        """该 provider 可路由模型数（provider 内 id 去重，#72 口径）。"""
        return len(self.routable_entries(provider))

    def resolve_route(self, model_name: str, local_models: set[str]) -> Optional[str]:
        """路由决策：给定模型名，返回 "local" / "cloud:<provider>" / None。"""
        # #67: 已退役别名先于一切回退判定 —— 删除承诺字面语义「绝不回退到
        # 本地/另一 provider/池」。命中退役名即显式 None（explain_unknown
        # 给删除语义）。别名命名空间不含 "/"，model_name 即调用名形态。
        if self.retired_alias_owner(model_name) is not None:
            return None
        short_name = model_name.split("/")[-1] if "/" in model_name else model_name
        if short_name in local_models or model_name in local_models:
            return "local"
        with self._models_lock:
            # PR2: 别名命中先于短名查表 —— 别名是隔离命名空间（撞名在设置时
            # 拒绝），显式别名必须精确解析到目标提供方。目标未激活（停用/
            # 撤销/删除）→ 显式失败返回 None（explain_unknown 可解释），
            # 绝不回退到本地/其他提供方/池（spec §3：不可调用的别名不宣称可用）。
            target = self.alias_target(model_name)
            if target is not None:
                provider_name, mid = target
                cfg = self._providers.get(provider_name)
                if cfg is not None and cfg.enabled \
                        and self.resolve_cloud_model(provider_name, mid) is not None:
                    return f"cloud:{provider_name}"
                return None
            # Full name (with "provider/" prefix) takes priority over short
            # name — short names are ambiguous first-wins keys when multiple
            # providers serve the same model id; an explicit prefixed request
            # must not be hijacked by them.
            cm = self._cloud_models.get(model_name) or self._cloud_models.get(short_name)
        if cm:
            return f"cloud:{cm.provider}"
        return None

    def resolve_cloud_model(self, provider_name: str, model_name: str) -> "CloudModel | None":
        """Resolve a registry entry precisely by provider + model name.

        Second-stage lookup after resolve_route() hits. model_name may take
        three legal forms: short name ("glm-5"), slash-bearing model_id
        ("kimi/k3.1-pro"), or provider-prefixed full name
        ("atlaswork/kimi/k3.1-pro"). Call sites historically did
        split("/")[-1] and rebuilt the key — both keys come out wrong for
        slash-bearing model ids, guaranteeing 404; compare against entries
        directly instead.
        """
        prefix = f"{provider_name}/"
        stripped = model_name[len(prefix):] if model_name.startswith(prefix) else model_name
        # PR2: 别名识别 —— 别名绑 (provider, model_id)，调用名是本提供方的
        # 别名时先翻译为上游 model_id 再查表；绑其他提供方的别名不翻译
        #（不串路由）。翻译后 stripped 同步为上游 id：stripped 是翻译前的
        # 别名/前缀剥离值，若残留参与匹配，同 provider 后续出现与别名同名
        # 的字面条目（发现/勾选/手填）会劫持二段解析 → 静默错路由（终审
        # Important，82bebc1 后补）。
        target = self.alias_target(model_name)
        if target is not None and target[0] == provider_name:
            model_name = target[1]
            stripped = model_name
        with self._models_lock:
            for k, v in self._cloud_models.items():
                if v.provider != provider_name:
                    continue
                if model_name in (k, v.model_id) or stripped in (k, v.model_id):
                    return v
        return None

    def get_provider_config(self, provider_name: str) -> ProviderConfig | None:
        return self._providers.get(provider_name)

    def explain_unknown(self, model_name: str) -> "str | None":
        """未知模型名解释：别名存在但目标未激活时返回 404 上下文；否则 None。

        供既有「未知模型」错误分支接线 —— 已声明的别名在目标不可用时必须
        明确失败且可解释，绝不静默回退（spec §3 PR2）。激活别名/非别名
        一律 None（通用 unknown 文案足够）。
        """
        target = self.alias_target(model_name)
        if target is None:
            # #67: 退役别名（提供方已删除）——既有「已删除」分支由此可达
            owner = self.retired_alias_owner(model_name)
            if owner is not None:
                return f"别名 '{model_name}' 的目标提供方 {owner} 已删除"
            return None
        provider_name, mid = target
        cfg = self._providers.get(provider_name)
        if cfg is None:
            return f"别名 '{model_name}' 的目标提供方 {provider_name} 已删除"
        if not cfg.enabled:
            return f"别名 '{model_name}' 指向 {provider_name}/{mid}，但该提供方已停用"
        if self.resolve_cloud_model(provider_name, mid) is None:
            return f"别名 '{model_name}' 指向 {provider_name}/{mid}，但该模型已撤销或不可路由"
        return None

    def reload(self, config_path: Path | None = None):
        """热加载配置。

        config_path 缺省时回退到构造时的 self._config_path —— SIGHUP /
        /reload-config 的无参 reload() 因此能重载实例自身的配置文件，
        而非抛 TypeError 被吞（B2）。
        """
        path = Path(config_path) if config_path else self._config_path
        if path is None:
            log.warning("CloudDiscovery.reload: no config path (ctor 未提供且未传参) — skipped")
            return
        self.stop_polling()
        with self._save_lock:
            self._config_path = path
        with self._models_lock:
            self._providers = {}
        self._load_config(path)
        # 7.9.1 调和：注册表严格重建为新配置的 floor（specs ∪ 白名单，逐
        # enabled provider）— 旧元数据仅在条目仍属 floor 时复用；YAML 取消
        # 勾选/删 spec 即时撤销（不等下一轮轮询）。锁序保持 _save_lock →
        # _models_lock（_save_lock 已释放，无新嵌套）。
        if self._config_corrupt or not path.exists():
            # cross-review I-1 / 安复评：载入失败（解析失败/文件缺失）是意外
            # 状态而非显式用户移除 — 不破坏性清空注册表（与 discover_all 的
            # 瞬态守卫对齐）。事故类防线：corrupt SIGHUP 不得把全部云模型
            # 打成 404。
            log.warning("CloudDiscovery.reload: config corrupt or missing "
                        "— keeping previous %d models", len(self._cloud_models))
        else:
            with self._models_lock:
                for name in list(self._candidates):
                    if name not in self._providers:
                        self._candidates.pop(name, None)
                for name in list(self._known_absent):
                    pcfg = self._providers.get(name)
                    if pcfg is None or not pcfg.enabled:
                        # 删除/禁用 provider：absent 状态随之失效（重新启用后
                        # 首轮发现按新转态重新告警）
                        self._known_absent.pop(name, None)
                    else:
                        # cross-review M-4：白名单缩减同步收敛 absent — 否则
                        # 取消勾选再重新勾选后，新一轮缺席转态被陈旧集合吞掉
                        self._known_absent[name] = (
                            self._known_absent[name] & set(pcfg.enabled_models))
                reconciled: dict[str, CloudModel] = {}
                for name, cfg in self._providers.items():
                    if not cfg.enabled:
                        continue
                    spec_ids = {(spec or {}).get("model_id") or mid
                                for mid, spec in cfg.model_specs.items()}
                    for k, v in self._cloud_models.items():
                        if v.provider != name:
                            continue
                        if (v.model_id in cfg.enabled_models
                                or v.model_id in spec_ids
                                or k in cfg.model_specs):
                            # 终审 C2：重放当前 spec（非变异合并）—— config
                            # anthropic:false 必须反映到 live 注册表，不得保留
                            # 旧对象旧派生值
                            reconciled[k] = self._merge_model_spec(v, cfg)
                if not self._providers and self._cloud_models:
                    # valid-empty（用户显式删光所有 provider）≠ corrupt：
                    # 显式移除即时生效 — 如实发布空注册表（安复评细分）
                    log.warning("CloudDiscovery.reload: all providers removed — "
                                "publishing empty registry (%d previous models dropped)",
                                len(self._cloud_models))
                self._cloud_models = reconciled
                self._register_spec_only_models(self._cloud_models)
                self._register_whitelist_models(self._cloud_models)
        # 7.9.1 轮询自愈：reload 已先 stop_polling — 末尾以新 interval 重启
        # （幂等：线程存活即返回）。SIGHUP 路径（config_reloader 只调 reload()）
        # 由此自动恢复轮询；handler 的显式 start_polling() 成为 no-op。
        self.start_polling()

    # ── internal ──

    # ── PR1: 配置指纹（原地编辑 CAS 的基础）──────────────────────

    def config_fingerprint(self) -> str:
        """当前配置文件的指纹：文件字节 sha256 前 16 位；文件缺失 = "none"。

        缓存值在 _load_config / save_config 末尾刷新；编辑端点以此做
        CAS 防覆盖（外部手改 YAML 或并发编辑使视图失效）。
        """
        return self._config_fingerprint

    def disk_fingerprint(self) -> str:
        """磁盘现算指纹（绕过缓存）。

        终审 C3：缓存在两次 load/save 之间对外部手改全盲 —— 管理端点
        以本值做 CAS 判定与视图自愈（缓存≠磁盘时 reload 拉入外部修改），
        不以旧内存视图覆盖磁盘上的新设置（spec §2）。
        """
        return self._compute_fingerprint()

    def _compute_fingerprint(self) -> str:
        if not self._config_path or not self._config_path.exists():
            return "none"
        return hashlib.sha256(self._config_path.read_bytes()).hexdigest()[:16]

    def save_config(self):
        """原子写入当前 providers 到 cloud_provider.yaml

        流程: write-to-temp → 校验 → os.replace (POSIX 原子)
        """
        if not self._config_path:
            log.warning("No config path set, cannot save")
            return
        with self._save_lock:
            try:
                tmp = self._config_path.with_suffix('.yaml.tmp')
                data = self._serialize_providers()
                with open(tmp, 'w') as f:
                    yaml.dump(data, f, default_flow_style=False, allow_unicode=True)
                    f.flush()
                    os.fsync(f.fileno())
                # 校验：读回确认可解析
                with open(tmp) as f:
                    yaml.safe_load(f)
                # 原子替换
                os.replace(tmp, self._config_path)
                log.info("Saved cloud provider config to %s", self._config_path)
                self._config_corrupt = False  # 成功保存后重置
                self._config_fingerprint = self._compute_fingerprint()  # PR1: 保存后刷新指纹
            except Exception as e:
                log.error("Failed to save cloud provider config: %s", e)
                # 清理 tmp
                if tmp.exists():
                    tmp.unlink(missing_ok=True)
                raise

    def _serialize_providers(self) -> dict:
        """序列化当前 providers 为 YAML-compatible dict

        v4.7.0: 明文 api_key 自动转为 ${ENV_VAR} 引用，明文写入 secrets.env。
        """
        result = {"providers": {}}
        # #12: Snapshot to avoid dict mutation during iteration
        for name, p in list(self._providers.items()):
            # ── API Key ENV 转换 ──
            api_key = p.api_key or ""
            env_var = p.key_env_var or self._env_key_for_provider(name)
            ref = p.api_key_ref or ""
            if ref:
                # 终审 I6b：未解析 ${VAR} 引用原样留档（运行期空 key 401 语义，
                # env 后补重启生效）；不写 secrets、不改写
                pd_api_key = ref
            else:
                if api_key and not api_key.startswith("${"):
                    # 明文 key → 写入 secrets.env，YAML 存引用
                    self.secrets.write(env_var, api_key)
                    api_key = f"${{{env_var}}}"
                pd_api_key = api_key

            pd = {
                "openai_base": p.openai_base or "",
                "api_key": pd_api_key,
            }
            # v4.7.0: 持久化 key_env_var 和 preset_id
            if p.key_env_var:
                pd["key_env_var"] = p.key_env_var
            if p.preset_id:
                pd["preset_id"] = p.preset_id
            # PR1: 显示名（非空才写 — 保持存量 YAML 最小差异）
            if p.display_name:
                pd["display_name"] = p.display_name
            # PR2: 调用别名（非空才写；显式意图，无凭证，不经 ${VAR} 展开）
            if p.aliases:
                pd["aliases"] = dict(p.aliases)
            if p.anthropic_base:
                pd["anthropic_base"] = p.anthropic_base
            if p.timeout and p.timeout != 60:
                pd["timeout"] = p.timeout
            if not p.enabled:
                pd["enabled"] = False
            if not p.discovery_enabled:
                # 终审 I6c：写加载端实际读取的嵌套键（旧平键 discovery_enabled
                # 从未被读取，关闭状态一次 save 往返即蒸发）；加载端对旧平键
                # 保留兼容读
                pd["discovery"] = {"enabled": False}
            if p.discovery_endpoint and p.discovery_endpoint != "/models":
                pd["discovery_endpoint"] = p.discovery_endpoint
            if p.discovery_interval and p.discovery_interval != 3600:
                pd["discovery_interval"] = p.discovery_interval
            if p.include_pattern:
                pd["include_pattern"] = p.include_pattern
            # v6.1 Phase 1: 白名单（勾选的发现候选；非空才写）
            if p.enabled_models:
                pd["enabled_models"] = list(p.enabled_models)
            if p.routing_default:
                pd["routing_default"] = p.routing_default
            # 序列化 models
            if p.model_specs:
                models = {}
                for mid, spec in p.model_specs.items():
                    # 终审 C1：spec 全量拷贝落盘 —— 此前 md["model_id"] 先用
                    # 注册表键占位（spec 显式 model_id 被 k-not-in-md 门挡掉）、
                    # known 排除集漏写 name/contextWindow/reasoning，手写短名
                    # 配置经任一 save 往返即毁上游映射/丢显示属性。
                    if not isinstance(spec, dict):
                        spec = {}
                    md = dict(spec)
                    if mid and not md.get("model_id"):
                        md["model_id"] = mid      # spec 未显式声明 → 注册表键兜底
                    if md:
                        # key 用 short name
                        key = mid.split("/")[-1] if "/" in mid else mid
                        models[key] = md
                if models:
                    pd["models"] = models
            result["providers"][name] = pd
        # PR2: 退役别名顶层落盘（仅非空时写 — 未激活意图仍要留档，
        # 供审计与显式恢复）
        retired = {p: dict(a) for p, a in self._retired_aliases.items() if a}
        if retired:
            result["retired_aliases"] = retired
        return result

    @staticmethod
    def _merge_model_spec(model: CloudModel, cfg: ProviderConfig,
                          spec_key: str | None = None) -> CloudModel:
        """将 ProviderConfig.model_specs 中的手动属性合并到 CloudModel。

        手动配置优先：如果 model_specs 中有该模型，覆盖/补充其能力属性。

        spec_key: 显式指定 model_specs 的查找键。spec 别名场景下注册表 key 是
                  短名（如 "k3"）而 model.model_id 是上游全名（如 "kimi/k3"），
                  二者不一致，必须显式传入，否则 spec 属性会被漏合并。
        """
        spec = cfg.model_specs.get(spec_key or model.model_id)
        if spec is None:
            # 落盘后 spec key 是短名（_serialize_providers 对含斜杠 model_id
            # 取 split("/")[-1]）— 按 model_id 查不到时兜底短名键，
            # 否则重启后打标属性对斜杠模型全部漏合并
            spec = cfg.model_specs.get(model.model_id.split("/")[-1])
        # 终审 I1：入参可能是共享发现候选（_candidates 缓存）—— 拷贝后改，
        # 绝不原地污染；否则 disable 的合并结果滞留在候选对象上，re-enable
        # 拿到的就是坏对象（available 回不来）。
        model = replace(model)
        # 终审 C2：access/available 恒由「当前 spec + provider 端点」重算，
        # 不携带入参旧值 —— reload 重放（config false → live false）、
        # re-enable 恢复（spec 键移除 → 回缺省开）都依赖这一点。
        # Anthropic 接入开关（release/7.12.48）：缺省开；显式 false 才关闭。
        # 可用性派生 = access ∧ (anthropic_base ∨ openai_base)。
        model.anthropic_access = bool((spec or {}).get("anthropic", True))
        model.anthropic_available = model.anthropic_access and bool(
            cfg.anthropic_base or cfg.openai_base)
        if not spec:
            return model
        # 新字段
        if spec.get("name"):
            model.name = spec["name"]
        if spec.get("contextWindow") is not None:
            model.contextWindow = spec["contextWindow"]
        if spec.get("maxTokens") is not None:
            model.maxTokens = spec["maxTokens"]
        if spec.get("input") is not None:
            model.input = list(spec["input"])
        if spec.get("reasoning") is not None:
            model.reasoning = bool(spec["reasoning"])
        # 原有字段
        if spec.get("context_window") is not None:
            model.context_window = spec["context_window"]
        if spec.get("max_output_tokens") is not None:
            model.max_output_tokens = spec["max_output_tokens"]
        if spec.get("supports_vision") is not None:
            model.supports_vision = bool(spec["supports_vision"])
        if spec.get("supports_tools") is not None:
            model.supports_tools = bool(spec["supports_tools"])
        # G-2: 价格字段
        if spec.get("price_input") is not None:
            model.price_input = float(spec["price_input"])
        if spec.get("price_output") is not None:
            model.price_output = float(spec["price_output"])
        if spec.get("price_cache_hit") is not None:
            model.price_cache_hit = float(spec["price_cache_hit"])
        # 收集非标准字段到 extra
        known = {"name", "contextWindow", "maxTokens", "input", "reasoning",
                 "context_window", "max_output_tokens", "supports_vision", "supports_tools",
                 "price_input", "price_output", "price_cache_hit"}
        for k, v in spec.items():
            if k not in known:
                model.extra[k] = v
        return model

    def _register_spec_only_models(self, merged: dict[str, CloudModel]):
        """注册仅有 model_specs 但未被 /models 发现的模型。

        场景：模型暂时下线但配置已知，仍需在注册表中保留。
        """
        for name, cfg in self._providers.items():
            if not cfg.enabled:
                continue
            for mid, spec in cfg.model_specs.items():
                if mid in merged:
                    # 短键已被占用：本 provider 自己的条目（发现/先前的 spec
                    # 注册）→ 完全跳过；跨 provider 短名碰撞 → 仅注册前缀键
                    # （对齐 _register_whitelist_models 与发现路径的碰撞契约 —
                    # spec-only 手填模型在限定名/别名下必须可达，验收 step 10）。
                    own = merged.get(f"{name}/{mid}")
                    if own is not None and own.provider == name:
                        continue
                    upstream_id = (spec or {}).get("model_id") or mid
                    m = CloudModel(
                        model_id=upstream_id,
                        provider=name,
                        openai_available=bool(cfg.openai_base),
                        anthropic_available=bool(cfg.anthropic_base or cfg.openai_base),
                        discovered_at=0.0,  # 0 表示未实际发现，仅配置
                    )
                    m = self._merge_model_spec(m, cfg, spec_key=mid)
                    merged[f"{name}/{mid}"] = m
                    log.debug("Registered spec-only model (prefixed, short key "
                              "taken): %s/%s (upstream %s)", name, mid, upstream_id)
                    continue
                # v6.6：spec 的 key 是注册表短名（routing 按 split("/")[-1] 查表），
                # spec["model_id"] 才是上游真实模型 id —— _serialize_providers 保存时
                # 正是 key=短名 / model_id=全名。二者不同时：注册表 key 用短名，
                # CloudModel.model_id 用全名，转发时由 forward_to_cloud 覆盖 data["model"]。
                upstream_id = (spec or {}).get("model_id") or mid
                # 仅 spec 注册，协议信息从 provider 配置推断
                m = CloudModel(
                    model_id=upstream_id,
                    provider=name,
                    openai_available=bool(cfg.openai_base),
                    anthropic_available=bool(cfg.anthropic_base or cfg.openai_base),
                    discovered_at=0.0,  # 0 表示未实际发现，仅配置
                )
                m = self._merge_model_spec(m, cfg, spec_key=mid)
                merged[mid] = m
                merged[f"{name}/{mid}"] = m
                log.debug("Registered spec-only model: %s/%s (upstream %s)",
                          name, mid, upstream_id)

    @staticmethod
    def _bare_whitelist_model(mid: str, name: str, cfg: ProviderConfig) -> CloudModel:
        """白名单兜底条目：仅凭用户勾选声明构建（无上游发现数据）。"""
        return CloudModel(
            model_id=mid,
            provider=name,
            openai_available=bool(cfg.openai_base),
            anthropic_available=bool(cfg.anthropic_base or cfg.openai_base),
            discovered_at=0.0,  # 0 表示未实际发现，仅白名单声明
        )

    def _register_whitelist_models(self, merged: dict[str, CloudModel],
                                   old: dict[str, CloudModel] | None = None):
        """7.9.1 floor：注册 enabled provider 的白名单（enabled_models）模型。

        白名单 = 用户显式勾选（声明），是可路由 floor 的一部分：上游 /models
        抓取失败或列表缺失都不得缩减。短键 first-wins（与发现路径
        ``if m.model_id not in merged`` 及 spec 路径 ``if mid in merged: continue``
        一致 — 配置序首 provider 赢短键，前缀键恒全）。

        元数据优先级：旧注册表条目（保 discovered_at 等发现元数据）→ 裸
        CloudModel；同名 spec 由 _merge_model_spec 并入。键用 enabled_models
        中存储的原始 mid（与发现路径按 m.model_id 键一致，含 "/" 的 id 不 split）。
        """
        for name, cfg in self._providers.items():
            if not cfg.enabled:
                continue
            for mid in cfg.enabled_models:
                if mid in merged:
                    # 短键已被占用（发现/spec/配置序更早的 provider — first-wins）。
                    # 本 provider 自己的发现条目已带前缀键 → 完全跳过；否则
                    # （跨 provider 短名碰撞）仅注册前缀键 — 对齐发现路径
                    # (:334-336 前缀键无条件写) 的碰撞契约。
                    own = merged.get(f"{name}/{mid}")
                    if own is not None and own.provider == name:
                        continue
                    m = self._whitelist_entry(mid, name, cfg, old)
                    merged[f"{name}/{mid}"] = m
                    continue
                m = self._whitelist_entry(mid, name, cfg, old)
                merged[mid] = m
                merged[f"{name}/{mid}"] = m
                log.debug("Registered whitelisted model: %s/%s (source: %s)",
                          name, mid, "old" if m.discovered_at else "bare")

    def _whitelist_entry(self, mid: str, name: str, cfg: ProviderConfig,
                         old: dict[str, CloudModel] | None) -> CloudModel:
        """白名单条目构建：旧注册表条目（保元数据）→ 裸 CloudModel + spec 合并。"""
        m = None
        if old:
            for v in old.values():
                if v.provider == name and v.model_id == mid:
                    m = v
                    break
        if m is None:
            m = self._bare_whitelist_model(mid, name, cfg)
        return self._merge_model_spec(m, cfg, spec_key=mid)

    def _load_config(self, config_path: Path):
        # v4.7.0: Inject secrets.env before expanding ${VAR}
        self._inject_secrets_env()

        if not config_path.exists():
            log.info("cloud_provider.yaml not found — cloud discovery disabled")
            return
        try:
            with open(config_path) as f:
                raw = f.read()
            # Expand environment variables (${VAR} syntax)
            import re as _re
            def _env_replace(m):
                var = m.group(1)
                val = os.environ.get(var)
                if not val:
                    # 终审 I6b：未解析引用原样保留（此前替换为空串，引用一经
                    # load→save 往返即被静默吞掉）；api_key 路径在 provider
                    # 循环里对残留引用做 空key+留档 处理
                    log.warning("cloud_provider.yaml: env var $%s not set — "
                                "reference kept", var)
                    return m.group(0)
                return val
            expanded = _re.sub(r"\$\{(\w+)\}", _env_replace, raw)
            cfg = yaml.safe_load(expanded)
            # PR2: 别名条目严格校验 — 键/值都必须非空字符串。坏条目抛错
            # 走既有 corrupt 保注册表路径（在 provider 循环之前整体校验，
            # 不部分应用）；校验放 try 内以复用同一异常出口。
            # #69: 非空之上复用 validate_alias 全规则（命名/保留前缀/撞名）
            # —— 端点设置路径有校验而加载路径没有 = 手改 YAML 绕过全部
            # 不变量。加载路径撞名集合（无 mgr，取配置可推导集）：全部
            # provider 的 enabled_models ∪ model_specs 键（注册表短名来源）
            # + 其他 provider 的别名 + 退役名（跨 provider 抢声明拒绝；
            # 同 provider 重声明 = 显式重设，见下方 unretire）。
            _alias_rows = []       # (provider, alias, model_id)
            _all_spec_ids = set()  # 注册表短名的配置可推导集
            for _pname, _pcfg in (cfg.get("providers") or {}).items():
                _pcfg = _pcfg or {}
                _all_spec_ids |= set(_pcfg.get("enabled_models") or [])
                _all_spec_ids |= set(_pcfg.get("models") or {})
                _aliases = _pcfg.get("aliases")
                if _aliases is None:
                    continue
                if not isinstance(_aliases, dict):
                    raise ValueError(
                        f"provider '{_pname}': aliases must be a mapping")
                for _a, _m in _aliases.items():
                    if (not isinstance(_a, str) or not _a
                            or not isinstance(_m, str) or not _m):
                        raise ValueError(
                            f"provider '{_pname}': invalid alias entry "
                            f"{_a!r}: {_m!r} (alias 与 model_id 均须非空字符串)")
                    _alias_rows.append((_pname, _a, _m))
            _retired_raw = cfg.get("retired_aliases") or {}
            for _pname, _a, _m in _alias_rows:
                _others = {a2 for (p2, a2, _m2) in _alias_rows if p2 != _pname}
                _others |= {a2 for p2, slot in _retired_raw.items()
                            if isinstance(slot, dict) and p2 != _pname
                            for a2 in slot}
                _ok, _why = validate_alias(
                    _a, _pname, _m,
                    local_names=set(),
                    registry_short_names=_all_spec_ids,
                    other_aliases=_others)
                if not _ok:
                    raise ValueError(
                        f"provider '{_pname}': alias '{_a}' 校验失败: {_why}")
        except Exception as e:
            log.error("Failed to load cloud_provider.yaml: %s", e)
            self._config_corrupt = True
            return
        if not cfg:
            return

        for name, pcfg in (cfg.get("providers") or {}).items():
            if not isinstance(pcfg, dict):
                continue
            discovery = pcfg.get("discovery") or {}
            routing = pcfg.get("routing") or {}
            # v4.6.0: Parse model specs
            model_specs = {}
            for mid, mspec in (pcfg.get("models") or {}).items():
                if isinstance(mspec, dict):
                    model_specs[mid] = mspec
            # v4.7.0: Derive key_env_var from raw api_key if it's a ${VAR} reference
            raw_api_key = pcfg.get("api_key") or ""
            key_env_var = pcfg.get("key_env_var", "")
            if not key_env_var and raw_api_key.startswith("${") and raw_api_key.endswith("}"):
                key_env_var = raw_api_key[2:-1]
            if not key_env_var:
                key_env_var = self._env_key_for_provider(name)

            # 终审 I6b：文本级展开未命中的 ${VAR} 引用（env 缺失）—— 运行期
            # api_key 置空（既有空 key 401 语义，内存不发模板串），引用留档
            # api_key_ref 供 save_config 原样回写
            api_key_ref = ""
            if raw_api_key.startswith("${") and raw_api_key.endswith("}"):
                api_key_ref = raw_api_key
                raw_api_key = ""

            provider = ProviderConfig(
                name=name,
                # api_key 已在上方文本级 ${VAR} 展开为明文（env 缺失时引用
                # 留档 api_key_ref、内存置空）—— 内存恒为可直发的真实值，
                # 与 POST add 路径契约一致
                api_key=raw_api_key,
                api_key_ref=api_key_ref,
                openai_base=pcfg.get("openai_base", ""),
                anthropic_base=pcfg.get("anthropic_base", ""),
                timeout=pcfg.get("timeout", 600),
                enabled=pcfg.get("enabled", True),
                discovery_enabled=discovery.get(
                    "enabled", pcfg.get("discovery_enabled", True)),
                discovery_endpoint=discovery.get("endpoint", "/models"),
                discovery_interval=discovery.get("interval", 3600),
                include_pattern=discovery.get("filter", {}).get("include_pattern", ""),
                routing_default=routing.get("default", "cloud_only"),
                # v6.1 Phase 1: 白名单
                enabled_models=list(pcfg.get("enabled_models") or []),
                model_specs=model_specs,
                key_env_var=key_env_var,
                preset_id=pcfg.get("preset_id", ""),
                display_name=pcfg.get("display_name", ""),
                aliases=dict(pcfg.get("aliases") or {}),
            )
            self._providers[name] = provider

        # PR2: 顶层 retired_aliases（删除 provider 时退役的别名）— 宽松解析：
        # 非 dict 值跳过（retired 本身不可路由，坏行不值得拖垮整份配置）。
        # #69: 同 provider 重声明的退役别名 = 显式重设 → 摘除（对齐端点
        # unretire 语义）；跨 provider 抢声明已在加载校验中 corrupt。
        _redeclared = {(p, a) for (p, a, _m) in _alias_rows}
        self._retired_aliases = {
            p: {a: mid for a, mid in dict(slot).items() if (p, a) not in _redeclared}
            for p, slot in (cfg.get("retired_aliases") or {}).items()
            if isinstance(slot, dict)
        }
        self._retired_aliases = {
            p: s for p, s in self._retired_aliases.items() if s
        }

        log.info("Cloud config loaded: %d providers, %d model specs",
                 len(self._providers),
                 sum(len(p.model_specs) for p in self._providers.values()))
        self._config_corrupt = False  # 成功加载后重置 corrupt 标志
        self._config_fingerprint = self._compute_fingerprint()  # PR1: 加载后刷新指纹

    def _discover_provider(self, cfg: ProviderConfig) -> "list[CloudModel] | None":
        """对单个 provider 执行 GET /models。

        返回契约（7.9.1 floor 前置）：
          - None  = 抓取失败（HTTP 错误/网络异常/超时/解析失败）——调用方据此
                    保留该 provider 的 floor（specs ∪ 白名单），不视为「0 模型」。
          - list  = 抓取成功（可为空 = 上游确实无模型）。
          - 无 openai_base → []（永久配置状态，非瞬时失败，不刷告警）。
        """
        if not cfg.openai_base:
            return []

        url = f"{cfg.openai_base.rstrip('/')}{cfg.discovery_endpoint}"
        log.debug("Discovering models from %s: %s", cfg.name, url)

        req = urllib.request.Request(url)
        req.add_header("User-Agent", _CLOUD_UA)
        if cfg.api_key:
            req.add_header("Authorization", f"Bearer {cfg.api_key}")
        req.add_header("Content-Type", "application/json")

        try:
            with urlopen(req, timeout=cfg.timeout) as resp:
                body = _json.loads(resp.read().decode('utf-8')) or {}
        except urllib.error.HTTPError as e:
            log.warning("Provider %s returned HTTP %d", cfg.name, e.code)
            return None
        except Exception as e:
            log.warning("Provider %s request failed: %s", cfg.name, e)
            return None

        raw_models = body.get("data") or []
        pattern = re.compile(cfg.include_pattern) if cfg.include_pattern else None
        can_serve_anthropic = bool(cfg.anthropic_base or cfg.openai_base)

        results = []
        for m in raw_models:
            mid = m.get("id", "")
            if not mid:
                continue
            if pattern and not pattern.match(mid):
                continue
            results.append(CloudModel(
                model_id=mid,
                provider=cfg.name,
                openai_available=True,
                anthropic_available=can_serve_anthropic,
                discovered_at=time.time(),
            ))

        return results

    def _poll_loop(self, interval: int):
        """后台轮询循环。"""
        while not self._stop_event.wait(timeout=interval):
            try:
                self.discover_all()
            except Exception as e:
                log.warning("Polling discovery error: %s", e)

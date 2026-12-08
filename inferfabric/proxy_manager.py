"""
inferfabric/proxy_manager.py — Model switching, health check, and request routing.

Extracted from proxy.py for modularity.
"""

import itertools
import json as _json
import math
import uuid
import logging
import os
import threading
import time
from http.client import HTTPConnection
from typing import Optional

import yaml as _yaml

from inferfabric.manager import ModelManager
from inferfabric.state import GPUMode
from inferfabric.config import MODELS_DIR, ConfigError
from inferfabric.security.auth_facade import SecurityAuth, build_auth
from inferfabric.agent_registry import AgentRegistry
from inferfabric.cloud_discovery import CloudDiscovery, CloudModel
from inferfabric.ratelimit import DualGateLimiter, RateLimiterV2
from inferfabric.metrics_aggregator import CloudModelPrice

# R5: 添加 _deps 到路径（cachetools 等额外依赖）
_deps_path = os.path.join(os.path.dirname(__file__), "..", "_deps")
if os.path.isdir(_deps_path):
    import sys as _sys
    _sys.path.insert(0, _deps_path)
from pathlib import Path as _Path

# IFF data directory (consistent with config.py / token_stats.py)
from inferfabric.config import IFF_DATA_DIR

log = logging.getLogger("inferfabric.proxy_manager")


# ─── Config ──────────────────────────────────────────────────────

PROXY_HOST = os.environ.get("EDGE_PROXY_HOST", "127.0.0.1")
PROXY_PORT = int(os.environ.get("EDGE_PROXY_PORT", "8999"))
# Default ON (v6.0.0): request-driven auto-switching is the expected UX for a
# personal single-GPU inference OS — a request to a known-but-inactive model
# should auto-start it. Set EDGE_AUTO_SWITCH=0 to disable (e.g. to prevent a
# stray request from displacing the active exclusive model).
AUTO_SWITCH = os.environ.get("EDGE_AUTO_SWITCH", "1") == "1"
HEALTH_CHECK_INTERVAL = int(os.environ.get("EDGE_HEALTH_CHECK", "60"))
WATCHDOG_INTERVAL = 20


def console_origins():
    """Console origins for SecurityAdmin — shared by startup wiring and web
    first-set (PR3 review I5: 首设必须先过与启动同源的校验，再落任何盘).

    Default covers loopback (127.0.0.1 / localhost / [::1]); remote binds
    require explicit all-HTTPS IFF_CONSOLE_ORIGINS — same rule the startup
    path enforces (raises ValueError, startup aborts / first-set replies 400).
    """
    configured = os.environ.get("IFF_CONSOLE_ORIGINS", "")
    origins = ([o.strip() for o in configured.split(",") if o.strip()] if configured else [
        f"http://127.0.0.1:{PROXY_PORT}", f"http://localhost:{PROXY_PORT}",
        f"http://[::1]:{PROXY_PORT}",
    ])
    if PROXY_HOST not in ("127.0.0.1", "localhost", "::1") and (
            not configured or any(not o.startswith("https://") for o in origins)):
        raise ValueError("Remote console requires explicit HTTPS IFF_CONSOLE_ORIGINS")
    return origins


def _finite_or_zero(v) -> float:
    """#109 N-2 兜底：非有限价格（手编 YAML .nan/.inf）压为未配置（0）。

    NaN 流入 cost_of_row 会污染全部成本字段并永久作废 monitor_report
    缓存（NaN != NaN → 指纹不稳）。写路径（handler/update_model_spec）
    已挡，本层防直编 YAML。模块级函数：_load_price_config 的既有测试
    以 SimpleNamespace 直调，不做实例方法查找。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    return f if math.isfinite(f) else 0.0


class ProxyManager:
    """Manages model switching + request routing (v4.0: model-plugin)."""

    def __init__(self, mgr: Optional["ModelManager"] = None, models_dir: str | None = None):
        self.mgr = mgr if mgr is not None else ModelManager(models_dir or str(MODELS_DIR))
        self._last_switch = 0.0
        self._shutdown_begun = False  # PR-20 ①③：begin_shutdown 幂等标志
        self._cooldown = 10
        self._switch_lock = threading.Lock()
        # PR-A: Auth manager
        self.auth = build_auth(IFF_DATA_DIR)
        self.security_admin = None
        if isinstance(self.auth, SecurityAuth):
            from inferfabric.security.admin import SecurityAdmin
            origins = console_origins()
            self.security_admin = SecurityAdmin(self.auth.store, origins=origins)
        # v6.5: 客户端 Agent 识别引擎（agents.d 双目录；用户目录 ~/.inferfabric/agents.d）
        self.agent_registry = AgentRegistry(
            builtin_dir=_Path(__file__).parent / "agents.d",
            user_dir=IFF_DATA_DIR / "agents.d",
        )
        # PR-D: Cloud discovery (must init before aggregator for price config)
        self.cloud = CloudDiscovery(IFF_DATA_DIR / "cloud_provider.yaml")
        self._cloud_discovered = False
        # 后台发现单飞 — 池路径的冷请求只确保一个发现线程，
        # 不阻塞请求关键路径
        self._discovery_lock = threading.Lock()
        self._discovery_thread: threading.Thread | None = None
        # v4.6.2: Runtime config (iff.yaml overrides)
        self._runtime_config = self._load_runtime_config()
        # v4.6.3: DualGateLimiter — 可配置流控 (PR-G4/G1/G3)
        rate_cfg = self._runtime_config.get("rate_limit", {})
        rate_mode = rate_cfg.get("mode", "observe")
        server_rpm = rate_cfg.get("server_rpm", 0)
        model_rpm_default = rate_cfg.get("model_rpm_default", 0)
        rate_timeout = rate_cfg.get("timeout", 5)
        max_concurrent_cfg = rate_cfg.get("max_concurrent", "auto")
        if max_concurrent_cfg == "auto":
            max_concurrent = self._compute_max_concurrent()
        else:
            max_concurrent = int(max_concurrent_cfg)
        global_max_concurrent = int(rate_cfg.get("global_max_concurrent", 0))
        self.dual_gate = DualGateLimiter(
            rpm_limiter=RateLimiterV2(
                server_rpm=server_rpm,
                model_rpm_default=model_rpm_default,
                timeout=rate_timeout,
            ),
            max_concurrent=max_concurrent,
            mode=rate_mode,
            timeout=rate_timeout,
            global_max_concurrent=global_max_concurrent,
        )
        log.info(
            "Rate limit: mode=%s server_rpm=%s model_rpm_default=%s max_concurrent=%d global_max=%d timeout=%ds",
            rate_mode, server_rpm, model_rpm_default, max_concurrent, global_max_concurrent, rate_timeout,
        )
        # v5.2: HealthMonitor — delegated health checking
        from inferfabric.health_monitor import HealthMonitor
        self.health_monitor = HealthMonitor(self.mgr, self.mgr.state)
        self.health_monitor.start()
        from inferfabric.telemetry import TelemetryHub
        self.telemetry = TelemetryHub(IFF_DATA_DIR, self._runtime_config)
        self.logger = self.telemetry.logger
        self.metrics = self.telemetry.metrics
        # R9: AnomalyCollector — 结构化异常事件（线程安全环形缓冲）
        from inferfabric.anomaly_collector import AnomalyCollector
        self.anomalies = AnomalyCollector()
        # 逻辑模型池（iff/*）：配置缺失/损坏 = 功能关闭，不阻塞代理启动
        from inferfabric.model_pool.registry import PoolRegistry
        self.pool_registry = PoolRegistry(
            IFF_DATA_DIR / "model_pools.yaml",
            IFF_DATA_DIR / "model_pool_evidence.json",
            known_local=lambda: {m.served_name for m in self.mgr._models.values()
                                 if m.served_name},
            known_providers=lambda: set(self.cloud.providers or ()),
            provider_route=self._provider_route_urls,
            local_protocols=self._local_protocols,
            cloud_protocols=self._cloud_protocols,
        )
        self.pool_registry.load()
        # P2：上游凭证错误（401/403）的端点冷却（内存，进程内；
        # 键 = endpoint_fingerprint，选择期排除 reason=cooldown）
        from inferfabric.model_pool.pool_forward import CooldownStore
        self.pool_cooldowns = CooldownStore()
        # P3 数据底盘：每池每候选延迟环（run_attempts 成功路径旁录，
        # 只读端点 /admin/model-pools/latency 消费）
        from inferfabric.model_pool.history import PoolHistory
        self.pool_history = PoolHistory()
        # R5: ResponseCache — 精确匹配响应缓存（IFF_CACHE_ENABLED 环境变量可覆盖 YAML）
        _cache_env = os.environ.get("IFF_CACHE_ENABLED")
        if _cache_env is not None:
            _cache_enabled = _cache_env.lower() in ("1", "true", "yes")
        else:
            _cache_enabled = self._runtime_config.get("cache", {}).get("enabled", True)
        if _cache_enabled:
            from inferfabric.proxy.response_cache import ResponseCache
            self.response_cache = ResponseCache(maxsize=self._runtime_config.get("cache", {}).get("max_entries", 500))
        else:
            self.response_cache = None
        # R-AS: Auto Switch 实例态 — 读取优先级: 显式 env > iff.yaml > 默认开
        self.auto_switch, self._auto_switch_source = self._resolve_auto_switch(self._runtime_config)
        # D-2: Build served_name → friendly_name mapping for dashboard
        self._metrics_name_map = {}
        for m in self.mgr._models.values():
            sn = m.served_name
            if sn and sn != m.name:
                self._metrics_name_map[sn] = m.name
        self.telemetry.update_metrics_name_map(self._metrics_name_map)
        # PR-B: Helper to create request context
        self._req_counter = itertools.count()
        # R7: 多副本选择器缓存
        self._selectors: dict = {}

    def _provider_route_urls(self, provider_name: str) -> dict[str, str]:
        """池路由快照/端点指纹用：provider 双协议 base URL（终审 #5/#6）。

        编译期捕获进 ResolvedCandidate.route（mid-flight 请求不受 provider
        热更新影响）；指纹覆盖双端点 — 任一协议 base 变化即失效旧证据。
        """
        cfg = self.cloud.get_provider_config(provider_name)
        if cfg is None:
            return {"openai_base": "", "anthropic_base": ""}
        return {"openai_base": getattr(cfg, "openai_base", "") or "",
                "anthropic_base": getattr(cfg, "anthropic_base", "") or ""}

    def _local_protocols(self, served_name: str) -> "list[str] | None":
        """registry 存量自愈回调（池 bug #1）：served_name → 该模型引擎的
        本地协议声明。与目录（build_catalog）同源同映射 — 目录给新建候选
        存正确声明，这里让目录修正前的存量配置免迁移自愈。"""
        from inferfabric.model_pool.catalog import local_protocols_for_engine
        for m in self.mgr._models.values():
            if m.served_name == served_name:
                return local_protocols_for_engine(m.type)
        return None

    def _cloud_protocols(self, provider: str, model_id: str) -> "list[str] | None":
        """registry 存量自愈回调（7.12.48 池桥修复）：云候选 (provider,
        model_id) → 实时协议声明。与目录同源（catalog.cloud_protocols_for，
        anthropic 按模型 anthropic_available —— 含转换桥派生），让转换桥
        上线前的存量 openai-only 声明免迁移自愈；接入关 → 收窄。"""
        from inferfabric.model_pool.catalog import cloud_protocols_for
        return cloud_protocols_for(self.cloud, provider, model_id)

    def new_request_id(self) -> str:
        """Generate a unique, thread-safe request ID for logging.

        Format: {8-hex-counter}-{8-hex-uuid} (e.g. ``00000001-a3b4f2c1``).
        The atomic counter guarantees uniqueness across threads; the random
        suffix further eliminates any risk of collision across process restarts.
        """
        return f"{next(self._req_counter):08x}-{uuid.uuid4().hex[:8]}"

    def ensure_cloud_discovered(self, background: bool = False):
        """首次请求时触发云端模型发现（懒加载）+ 启动后台轮询。

        background=False（默认）：同步发现，既有行为逐字节不变。
        background=True（池路径）：发现移出请求关键路径 — 已发现/无
        provider 则立即返回；否则确保单个后台线程执行发现 + 轮询衔接 +
        价格刷新。发现失败不置位（下次请求可重试）；并发调用单飞
        （同一时刻至多一个发现线程）。
        """
        if self._cloud_discovered or not self.cloud.providers:
            return
        if not background:
            self._discover_and_start_polling()
            return
        with self._discovery_lock:
            if self._cloud_discovered or self._discovery_thread is not None:
                return
            t = threading.Thread(target=self._discover_and_start_polling,
                                 daemon=True, name="cloud-discovery")
            self._discovery_thread = t
            t.start()

    def _discover_and_start_polling(self):
        """发现 + 轮询/价格衔接（同步路径直呼；后台线程经此执行）。

        失败：记日志、不置 _cloud_discovered、清理线程句柄 — 下次请求
        可重试。发现使用启动已有 specs/enabled_models floor（discover_all
        既有语义），不唤醒本地、不扩大本地白名单。
        """
        try:
            self.cloud.discover_all()
            self._cloud_discovered = True
            log.info("Cloud discovery completed: %d models", len(self.cloud.cloud_models))
            # Start background polling for model updates
            self.cloud.start_polling()
            # G-2: Update price config now that cloud models are available
            self.metrics.update_prices(self._load_price_config())
        except Exception as e:
            log.warning("cloud discovery failed (%s) — retryable on next "
                        "request", e)
        finally:
            with self._discovery_lock:
                self._discovery_thread = None

    @staticmethod
    def _resolve_auto_switch(runtime_config: dict) -> tuple:
        """R-AS: 解析 auto_switch → (value, source)。

        优先级: 显式 env EDGE_AUTO_SWITCH > iff.yaml auto_switch.enabled > 默认开。
        source ∈ {"env", "file", "default"} 供 UI snapshot 展示来源。
        """
        _as_env = os.environ.get("EDGE_AUTO_SWITCH")
        if _as_env is not None:
            return _as_env == "1", "env"
        _as_cfg = (runtime_config or {}).get("auto_switch", {})
        if isinstance(_as_cfg, dict) and "enabled" in _as_cfg:
            return bool(_as_cfg["enabled"]), "file"
        return True, "default"

    def set_auto_switch(self, enabled: bool) -> dict:
        """R-AS: 切换自动切换（立即生效，无需重启 proxy）。

        读取优先级: 显式 env > iff.yaml > 默认开。本写入:
          1. 实例态 auto_switch（handler/chat_handlers 的活读点）
          2. 模块级 AUTO_SWITCH 镜像（保住函数作用域 import 读点的正确性）
          3. iff.yaml auto_switch.enabled 持久化（重启后无 env 锁时按此恢复）
        env 显式设置（env_locked）时本次写入只作用于当前进程生命周期，
        重启后回到 env 值 —— hint 返回给 UI 提示。env_locked 按调用时实时
        env 判定（非 import 期冻结值），避免 systemd/环境变化后语义漂移。
        """
        enabled = bool(enabled)
        env_locked = os.environ.get("EDGE_AUTO_SWITCH") is not None
        self.auto_switch = enabled
        import inferfabric.proxy_manager as _self_mod
        _self_mod.AUTO_SWITCH = enabled
        self._persist_auto_switch(enabled)
        log.info("Auto switch → %s (source=%s, env_locked=%s)",
                 enabled, self._auto_switch_source, env_locked)
        return {
            "auto_switch": enabled,
            "source": self._auto_switch_source,
            "env_locked": env_locked,
            "hint": ("环境变量 EDGE_AUTO_SWITCH 已显式设置，重启 proxy 后将回到 env 值"
                     if env_locked else None),
        }

    def _persist_auto_switch(self, enabled: bool):
        """把 auto_switch.enabled 写入 iff.yaml（文本级合并，保留注释与其他键；幂等）。"""
        import re
        path = IFF_DATA_DIR / "iff.yaml"
        text = path.read_text() if path.exists() else ""
        block = "auto_switch:\n  enabled: %s\n" % str(bool(enabled)).lower()
        if re.search(r"^auto_switch:\s*$", text, re.M):
            # 替换已有块: 从 'auto_switch:' 行到下一个顶层行（非空白开头）或文件尾
            pattern = re.compile(r"^auto_switch:.*?(?=^\S|\Z)", re.M | re.S)
            text = pattern.sub(block, text, count=1)
        else:
            text = text.rstrip("\n")
            if text:
                text += "\n"
            text += ("\n# R-AS: 自动切换（推理 tab UI 开关；优先级: 显式 env > 本文件 > 默认开）\n"
                    + block)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        except Exception:
            log.error("Failed to persist auto_switch into iff.yaml", exc_info=True)

    def _compute_max_concurrent(self) -> int:
        """从 vLLM 模型配置中取 max_num_seqs 最大值作为并发上限。

        确保 IFF 的并发限制不低于 vLLM 的处理能力，避免人为瓶颈。
        仅考虑本地 vLLM 模型（cloud 模型不走本地并发门）。
        """
        max_seqs = 4  # 保守默认
        for model in self.mgr._models.values():
            if model.is_vllm and model.vllm:
                max_seqs = max(max_seqs, model.vllm.max_num_seqs)
        log.debug("Computed max_concurrent=%d from vLLM configs", max_seqs)
        return max_seqs

    def _validate_runtime_config(self, config: dict):
        """Validate iff.yaml schema. Raises ConfigError on invalid values.

        Required fields and constraints:
          - rate_limit.mode: "observe" or "reject"
          - rate_limit.timeout: int > 0
          - rate_limit.server_rpm: int >= 0
          - rate_limit.model_rpm_default: int >= 0
          - rate_limit.max_concurrent: "auto" or int > 0
          - access_log_jsonl: bool
          - request_log_retention_days: int > 0
          - tts.enabled: bool (optional)
          - tts.port: int > 0 (optional)
          - asr.enabled: bool (optional)
          - asr.port: int > 0 (optional)
        """
        from inferfabric.config import ConfigError

        rate_cfg = config.get("rate_limit", {})
        if not isinstance(rate_cfg, dict):
            raise ConfigError("rate_limit must be a mapping")

        mode = rate_cfg.get("mode", "observe")
        if mode not in ("observe", "reject"):
            raise ConfigError(f"rate_limit.mode must be 'observe' or 'reject', got {mode!r}")

        timeout = rate_cfg.get("timeout", 5)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
            raise ConfigError(f"rate_limit.timeout must be int > 0, got {timeout!r}")

        server_rpm = rate_cfg.get("server_rpm", 0)
        if isinstance(server_rpm, bool) or not isinstance(server_rpm, int) or server_rpm < 0:
            raise ConfigError(f"rate_limit.server_rpm must be int >= 0, got {server_rpm!r}")

        model_rpm_default = rate_cfg.get("model_rpm_default", 0)
        if isinstance(model_rpm_default, bool) or not isinstance(model_rpm_default, int) or model_rpm_default < 0:
            raise ConfigError(f"rate_limit.model_rpm_default must be int >= 0, got {model_rpm_default!r}")

        max_concurrent = rate_cfg.get("max_concurrent", "auto")
        if isinstance(max_concurrent, bool):
            raise ConfigError(f"rate_limit.max_concurrent must be 'auto' or int > 0, got {max_concurrent!r}")
        elif isinstance(max_concurrent, str):
            if max_concurrent != "auto":
                raise ConfigError(f"rate_limit.max_concurrent must be 'auto' or int > 0, got {max_concurrent!r}")
        elif isinstance(max_concurrent, int):
            if max_concurrent <= 0:
                raise ConfigError(f"rate_limit.max_concurrent must be int > 0, got {max_concurrent}")
        else:
            raise ConfigError(f"rate_limit.max_concurrent must be 'auto' or int, got {type(max_concurrent).__name__}")

        if "access_log_jsonl" in config:
            if not isinstance(config["access_log_jsonl"], bool):
                raise ConfigError(f"access_log_jsonl must be bool, got {config['access_log_jsonl']!r}")

        if "request_log_retention_days" in config:
            rd = config["request_log_retention_days"]
            if isinstance(rd, bool) or not isinstance(rd, int) or rd <= 0:
                raise ConfigError(f"request_log_retention_days must be int > 0, got {rd!r}")

        # Validate asr/tts local service config
        for svc_name in ("asr", "tts"):
            svc_cfg = config.get(svc_name)
            if svc_cfg is None:
                continue
            if not isinstance(svc_cfg, dict):
                raise ConfigError(f"{svc_name} must be a mapping, got {type(svc_cfg).__name__}")
            if "enabled" in svc_cfg and not isinstance(svc_cfg["enabled"], bool):
                raise ConfigError(f"{svc_name}.enabled must be bool, got {svc_cfg['enabled']!r}")
            if "port" in svc_cfg:
                p = svc_cfg["port"]
                if isinstance(p, bool) or not isinstance(p, int) or p <= 0:
                    raise ConfigError(f"{svc_name}.port must be int > 0, got {p!r}")

        # R-AS: auto_switch.enabled: bool (optional, 默认开)
        as_cfg = config.get("auto_switch")
        if as_cfg is not None:
            if not isinstance(as_cfg, dict):
                raise ConfigError(f"auto_switch must be a mapping, got {type(as_cfg).__name__}")
            if "enabled" in as_cfg and not isinstance(as_cfg["enabled"], bool):
                raise ConfigError(f"auto_switch.enabled must be bool, got {as_cfg['enabled']!r}")

    def _load_runtime_config(self) -> dict:
        """从 iff.yaml 加载运行时配置，不存在时返回空 dict。

        支持的配置项:
          - access_log_jsonl: bool (默认 True)
          - request_log_retention_days: int (默认 90)
          - rate_limit.mode: "observe" | "reject" (默认 observe)
          - rate_limit.server_rpm: int (默认 0=不限流)
          - rate_limit.model_rpm_default: int (默认 0=不限流)
          - rate_limit.max_concurrent: "auto" | int (默认 auto)
          - rate_limit.timeout: int (默认 5)
          - auto_switch.enabled: bool (默认 True; 优先级低于显式 env EDGE_AUTO_SWITCH)
        """
        config_path = IFF_DATA_DIR / "iff.yaml"
        if not config_path.exists():
            return {}
        try:
            with open(config_path) as f:
                cfg = _yaml.safe_load(f)
            if not cfg or not isinstance(cfg, dict):
                return {}
            self._validate_runtime_config(cfg)
            return cfg
        except ConfigError as e:
            log.warning("Invalid iff.yaml configuration: %s — using defaults", e)
            return {}
        except Exception:
            log.warning("Failed to load iff.yaml — using defaults", exc_info=True)
            return {}

    def refresh_metrics_prices(self) -> bool:
        """注册表重建后刷新计费价格表（#118：改价/发现/重载即时生效）。

        此前全仓唯一刷新点在启动 discovery，tag 改价 / 手动 discover /
        SIGHUP reload 均不触达 → /api/metrics 与 monitor_report 按旧价
        计费至下次重启。本方法为三条路径共用的同步点；失败不致命
        （下一次成功刷新自愈），返回 False 供调用方诚实上报。
        """
        try:
            self.metrics.update_prices(self._load_price_config())
            return True
        except Exception as e:
            log.warning("Failed to refresh metrics prices: %s", e)
            return False

    def _load_price_config(self) -> dict[str, CloudModelPrice]:
        """从 cloud_provider.yaml 加载价格配置（cloud_models + provider model_specs）"""
        prices = {}
        try:
            if hasattr(self, 'cloud') and self.cloud:
                # 优先从 CloudModel 实例读取（含 spec-only 注册模型）。
                # #100：按 (provider, model_id) 去重后，注册表任一键拼写
                # （短键 / provider 前缀键）+ model_id 属性都登记为可查键
                # —— 请求日志的 model 是客户端调用拼写（实测含 namespaced
                # 上游 id），键空间不齐则该行静默 unpriced
                seen = set()
                for key, model in self.cloud.cloud_models.items():
                    sig = (model.provider, model.model_id)
                    pi = _finite_or_zero(model.price_input)
                    po = _finite_or_zero(model.price_output)
                    pch = _finite_or_zero(model.price_cache_hit)
                    if not (pi > 0 or po > 0 or pch > 0):
                        continue
                    price = CloudModelPrice(price_input=pi, price_output=po,
                                            price_cache_hit=pch)
                    if sig not in seen:
                        seen.add(sig)
                        prices.setdefault(model.model_id, price)
                    prices.setdefault(key, price)
                # 回退：从 provider model_specs 补充（尚未注册为 CloudModel 的）
                for _pname, pcfg in self.cloud._providers.items():
                    for mid, spec in pcfg.model_specs.items():
                        if mid in prices:
                            continue
                        pi = _finite_or_zero(spec.get("price_input", 0))
                        po = _finite_or_zero(spec.get("price_output", 0))
                        pch = _finite_or_zero(spec.get("price_cache_hit", 0))
                        if pi > 0 or po > 0 or pch > 0:
                            prices[mid] = CloudModelPrice(
                                price_input=pi,
                                price_output=po,
                                price_cache_hit=pch,
                            )
        except Exception as e:
            log.warning("Failed to load price config: %s", e)
        return prices

    @property
    def current(self) -> str:
        """Current active service or 'idle'."""
        return self.mgr.current_service

    def model_to_service(self, model_name: str):
        """Map served_model_name to model config name."""
        m = self.mgr.find_model_by_served_name(model_name)
        if m:
            log.debug("model_to_service: %s → %s", model_name, m.name)
            return m.name
        return None

    def _wait_healthy(self, target: str, timeout: float = 180) -> bool:
        """Wait for a model to become healthy after switch."""
        model = self.mgr.get_model(target)
        if not model:
            return False
        port = model.port
        if not port:
            return False
        deadline = time.time() + timeout
        while time.time() < deadline:
            conn = None
            try:
                conn = HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/health")
                resp = conn.getresponse()
                resp.read()
                if resp.status == 200:
                    conn.close()
                    log.info("Model %s healthy on :%d", target, port)
                    return True
                resp.close()
            except Exception:
                pass
            finally:
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass
            time.sleep(2)
        log.warning("Model %s not healthy after %.0fs", target, timeout)
        return False

    def ensure_service(self, target: str) -> bool:
        """Ensure a model is running, auto-switch if needed.

        Uses _switch_lock only for switch initiation (seconds), not health
        wait (up to 500s).  manager.switch() owns the authoritative
        switching_target gate; this method only has a same-target fast-path
        that waits for the already-in-progress switch to complete.
        """
        if target in self.mgr.active_services:
            return True
        if self.mgr.state.is_manually_stopped(target):
            log.info("Auto-switch to %s blocked: manually stopped by user", target)
            return False

        # -- Fast-path: already switching to the same target → wait --
        switching = self.mgr.state.get("switching_target") or ""
        if switching == target:
            log.info("Auto-switch to %s -- already switching, waiting", target)
            return self._wait_healthy(target)

        # -- Core: hold _switch_lock only for switch initiation --
        # (manager.switch() enforces the authoritative switching_target gate)
        if not self._switch_lock.acquire(timeout=0):
            log.warning("Switch already in progress, rejecting")
            return None
        try:
            if time.time() - self._last_switch < self._cooldown:
                log.warning("Switch cooldown active, skipping")
                return False
            log.info("Auto-switch → %s", target)
            self.mgr.state.set("switching_target", target)
            try:
                result = self.mgr.switch(target)
            except Exception:
                # M3: mgr.switch raised → clear switching_target so other
                # auto-switches aren't 503-blocked until a reconcile. Re-raise
                # to preserve the original exception-propagation semantics.
                log.warning("Auto-switch to %s raised; clearing switching_target", target)
                self.mgr.state.set("switching_target", "")
                raise
            ok = result["status"] == "switched"
            if ok:
                self._last_switch = time.time()
            else:
                # R0: a FAILED switch also arms the cooldown, so the next
                # ensure_service call skips (returns False) instead of retrying
                # an in-flight/failed switch forever (infinite 503 storm).
                self._last_switch = time.time()
                self.mgr.state.set("switching_target", "")
                return result["status"] in ("switched", "already_active")
        finally:
            self._switch_lock.release()

        # -- Health wait OUTSIDE lock (up to 500s) --
        healthy = self._wait_healthy(target)
        self.mgr.state.set("switching_target", "")
        return healthy

    def get_target_port(self, model_name: str):
        """Get port for a served_model_name (R7: uses ReplicaSelector if replicas configured)."""
        m = self.mgr.find_model_by_served_name(model_name)
        if not m:
            return None
        port = getattr(m, 'port', None)
        replicas = getattr(m, 'replicas', None)
        if isinstance(replicas, (list, tuple)) and replicas:
            selector = self._get_selector(m.name)
            if selector:
                return selector.select()
        return port

    def release_port(self, model_name: str, port: int):
        """释放副本并发计数（R7）。"""
        selector = self._selectors.get(model_name)
        if selector:
            selector.release(port)

    def _get_selector(self, model_name: str):
        """懒创建 ReplicaSelector。"""
        from inferfabric.proxy.replica_selector import ReplicaInfo, ReplicaSelector
        if model_name not in self._selectors:
            m = self.mgr.get_model(model_name)
            replicas = getattr(m, 'replicas', None) if m else None
            if not isinstance(replicas, (list, tuple)) or not replicas:
                return None
            strategy = self._runtime_config.get("load_balance", {}).get("strategy", "least_busy")
            self._selectors[model_name] = ReplicaSelector(
                [ReplicaInfo(port=p) for p in replicas], strategy)
        return self._selectors.get(model_name)

    def make_conn(self, port: int, timeout: int = 300) -> HTTPConnection:
        """Create new HTTP connection per request — no pool (thread-safe).

        Each thread gets its own connection to vLLM, avoiding race conditions.
        vLLM handles concurrent connections natively.
        """
        return HTTPConnection("127.0.0.1", port, timeout=timeout)

    def health_check(self):
        return self.health_monitor.health_check()

    def begin_shutdown(self, reason: str = "proxy shutdown") -> None:
        """PR-20 ①③：有序关停第一步 — 封印 StateDB + 停后台状态写入者。

        SIGTERM 第一时间调用（先于 site.stop / 排空）：
        - 封印后本进程任何组件不得再持久化状态（下一个进程从现实推导），
          根因是 P0 实测的垂死 reconcile 毒写（gpu_state.py reconcile 把
          idle + 清空 services 写进 state.db 交给下一个进程）；
        - 停 health_monitor（60s 周期 reconcile = 毒写源头）；
        - 停 telemetry 采集线程（token_collector / power_sampler）。
        幂等；单点失败只告警不阻断关停。watchdog / health_loop 由
        async_server 关停序列单独停。
        """
        if self._shutdown_begun:
            return
        self._shutdown_begun = True
        log.info("ProxyManager.begin_shutdown: %s", reason)
        try:
            self.mgr.state.seal(reason)
        except Exception as e:
            log.exception("StateDB seal failed — continuing shutdown: %s", e)
        for label, stop in (
            ("health_monitor", lambda: self.health_monitor.stop(timeout=3)),
            ("token_collector", lambda: self.telemetry.token_collector.stop()),
            ("power_sampler", lambda: self.telemetry.power_sampler.stop()),
        ):
            try:
                stop()
            except Exception as e:
                log.warning("begin_shutdown: %s stop failed: %s", label, e)

    def _clean_manual_stops(self):
        self.health_monitor._clean_manual_stops()

"""
inferfabric/proxy/handler.py — ProxyHandler, ThreadedHTTPServer, main.

Core HTTP handler with routing, dashboard, and delegation to:
  chat_handlers.py — chat completions
  metrics.py — vLLM Prometheus metrics

Extracted from proxy.py (v4.1 P3 split).
"""

import copy
import errno
import re
import sys
import os
import signal
import socket
import logging
import json
import hashlib
import math
import ipaddress
import http.server
import socketserver
import tempfile
import threading
import time
import yaml
from pathlib import Path
from urllib.parse import urlparse
from http.client import HTTPConnection
from concurrent.futures import ThreadPoolExecutor, as_completed
import dataclasses
import sqlite3

from inferfabric.state import GPUMode
from inferfabric.agent_registry import request_protocol
from inferfabric.agent_stats import AGENT_GRAN, aggregate_agent_stats
from inferfabric.metrics_aggregator import cost_of_row
from inferfabric.monitor_report import MonitorReportCache
from inferfabric.jobs import JobRegistry

# 控制面长任务注册表（mac prod 上游化，批 4 TOP3b）：长任务任务化共用
# 底座（discover/switch 任务化的 infra + REST；生产者接入为后续项）
_JOB_REGISTRY = JobRegistry()


def dispatch_cloud_anthropic(handler, data, provider_cfg, cloud_model,
                             original_model=None):
    """/v1/messages 云路由三分叉（release/7.12.48 F2c，SPEC §4-F2）。

    - 接入开 ∧ provider.anthropic_base → forward_to_cloud 直连（现状透传）；
    - 接入开 ∧ 仅 openai_base → anthropic_cloud_bridge 协议转换（openai-only 上游）；
    - 其余（接入关 / 无上游端点）→ 显式 501 + hint，绝不静默转换或回退。

    返回 CloudResult 供 RequestLog（route=cloud:<provider> 由调用方记）。
    """
    if cloud_model.anthropic_access and provider_cfg.anthropic_base:
        return forwarder.forward_to_cloud(
            handler, data, provider_cfg, cloud_model,
            protocol="anthropic", original_model=original_model)
    if cloud_model.anthropic_access and provider_cfg.openai_base:
        from inferfabric.proxy.anthropic_cloud_bridge import (
            forward_anthropic_via_cloud_openai)
        return forward_anthropic_via_cloud_openai(
            handler, data, provider_cfg, cloud_model,
            original_model=original_model)
    if provider_cfg.anthropic_base or provider_cfg.openai_base:
        err = (f"Anthropic access disabled for "
               f"{provider_cfg.name}/{cloud_model.model_id}")
        hint = ("该模型已关闭 Anthropic 接入；如需 Claude Code 接入，"
                "请在提供方模型设置中开启「Anthropic 接入」")
    else:
        err = f"Provider {provider_cfg.name} has no endpoint configured"
        hint = "该 provider 未配置任何上游端点（openai_base / anthropic_base）"
    handler._send_json({"error": err, "hint": hint}, 501)
    # committed=False 对齐 forward_to_cloud 501 既有约定（非上游交付）
    return forwarder.CloudResult(status=501, error=err, committed=False)


def _job_route(h, pm):
    """GET /admin/jobs/{job_id} — 单任务状态查询（动态段）。"""
    from urllib.parse import urlparse
    path = urlparse(h.path).path
    job_id = path.rsplit("/", 1)[-1]
    job = _JOB_REGISTRY.get(job_id)
    if job is None:
        h._send_json({"error": "unknown job"}, 404)
    else:
        h._send_json(job)
from inferfabric.proxy.request_logger import RequestLog
from inferfabric.anomaly_collector import AnomalyEvent
from inferfabric.proxy import pack_handlers
from inferfabric.proxy import deploy_wizard as dw
from inferfabric.proxy import deploy_download as dd

# Issue #47（2026-11-25 用户裁决）：单人本机工作台，admin token 概念整体删除。
# 控制面不再有任何凭证要求；防浏览器跨站的 Host/Origin 校验保留（_admin_gate）。
# API Key 敏感操作的保护由控制台会话+密码承担（security/admin.py）。


def _host_hostname(netloc):
    """Hostname from a Host/Origin netloc, bracket-aware (review PR#15 N1).

    "[::1]:8999" → "::1"; the previous ``split(":")[0]`` turned it into "[",
    403-ing every admin route for IPv6 loopback deployments (fail-closed but
    unusable).
    """
    if netloc.startswith("["):
        return netloc[1:].split("]")[0]
    return netloc.split(":")[0]


def _admin_gate(handler, expected_host, write=False):
    """Unified control-plane gate (issue #47: 凭证概念已删除).

    Semantics: 本机工作台零凭证 — 不再校验任何凭证头。保留
    Host/Origin 校验（浏览器跨站/DNS rebinding 防护，无条件生效）；
    这属于浏览器安全边界，不是对用户设门槛。API Key 敏感操作的门槛在
    控制台会话+密码（security/admin.py），与本门无关。
    """
    loopback = ("127.0.0.1", "localhost", "::1")
    host = handler.headers.get("Host", "")
    origin = handler.headers.get("Origin")
    host_ok = (not host) or host == expected_host or _host_hostname(host) in loopback
    origin_ok = origin is None or (
        origin in (f"http://{expected_host}", f"https://{expected_host}")
        or _host_hostname(origin.split("//")[-1].split("/")[0]) in loopback)
    if not host_ok:
        handler._send_json({"error": "untrusted host"}, 403)
        return False
    if write or origin is not None:
        if not origin_ok:
            handler._send_json({"error": "untrusted origin"}, 403)
            return False
    return True
from inferfabric.proxy_manager import (
    ProxyManager, PROXY_HOST, PROXY_PORT, IFF_DATA_DIR,
    HEALTH_CHECK_INTERVAL, WATCHDOG_INTERVAL, console_origins,
)
from inferfabric import forwarder, __version__
from inferfabric.proxy.chat_handlers import handle_chat, handle_ollama_native
from inferfabric.proxy.connect_handlers import (
    handle_connect_apply, handle_connect_rollback, handle_connect_status,
)
from inferfabric.proxy.metrics import handle_vllm_metrics
from inferfabric.engine_adapter import get_adapter
from inferfabric.watchdog import ModelWatchdog

log = logging.getLogger("inferfabric.proxy")

# C2: 昂贵采集（mgr.status 健康探测 + metrics 24h 扫描）的 TTL 缓存窗口（秒）。
# 窗口内 304 命中 / 200 都复用缓存 → 昂贵工作最多每 SNAPSHOT_EXP_TTL 秒跑一次，
# 避免 3s 轮询把 100k 样本扫描 + 3×3s 健康探测打到与 chat 转发共享的 32 线程池上。
SNAPSHOT_EXP_TTL = 15.0


def _snapshot_etag(payload: dict) -> str:
    """C1: snapshot etag = 全 payload 字段组内容哈希（排除 ts/rev/etag 易变元数据）。

    覆盖 status/system/models/history/token_stats/request_log/metrics_24h/
    local_models，任意一组变化即失效 etag → dashboard 重取，杜绝稳态冻结
    （recent requests / 24h 指标 / GPU 温度被吞掉）。
    """
    content = {k: v for k, v in payload.items() if k not in ("ts", "rev", "etag")}
    # DeviceTelemetry T5: the device sampling timestamp is volatile-only in
    # the hash — actual values, sources and capabilities still invalidate.
    for holder_key in ("device", "system"):
        holder = content.get(holder_key)
        if not isinstance(holder, dict):
            continue
        if holder_key == "device":
            env = holder
        else:
            env = holder.get("device")
        if isinstance(env, dict) and isinstance(env.get("snapshot"), dict):
            env = dict(env)
            env["snapshot"] = {k: v for k, v in env["snapshot"].items()
                               if k != "timestamp"}
            if holder_key == "device":
                content["device"] = env
            else:
                content["system"] = {**holder, "device": env}
    # C1 fix (7.12.20): system 顶层有每请求重算的纯钟/负载仪表字段——
    # uptime_seconds（读 /proc/uptime，每秒 +1）、cpu_percent（1 分钟
    # loadavg，0.1 位抖动）、ram_used_gb（0.1GB 分辨率，活跃机常跨格）。
    # 它们进哈希会让 ≥1s 间隔的轮询恒得新 ETag → 304 在 3s 轮询节奏下
    # 端到端不可达（ETag 机制空转），而 dashboard 并不渲染 uptime。
    # 哈希口径排除纯钟字段、仪表值按整数量化；payload 保真不变（响应体
    # 仍是原始精度）。
    sys_holder = content.get("system")
    if isinstance(sys_holder, dict):
        sys_norm = dict(sys_holder)
        sys_norm.pop("uptime_seconds", None)
        for gauge in ("cpu_percent", "ram_used_gb"):
            v = sys_norm.get(gauge)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                sys_norm[gauge] = int(round(v))
        content["system"] = sys_norm
    raw = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _device_sample_age(dev_snap, now: float):
    """C 期契约 §C2：发送时对该份采样计算的非负整数秒。

    dev_snap 是 TelemetryHub 15s 缓存的同一份读数（200/304 同源）；
    timestamp 不可信（缺失/非数值）→ None，头省略（前端标「新鲜度未确认」，
    不假定 304 即新采样）。未来时间戳（时钟偏斜）截断为 0。
    """
    try:
        ts = getattr(dev_snap, "timestamp", None)
        if not isinstance(ts, (int, float)) or isinstance(ts, bool):
            return None
        return max(0, int(now - float(ts)))
    except Exception:
        return None


class _ExpensiveCache:
    """C2: 昂贵采集（mgr.status 健康探测 + metrics 24h 扫描）的 TTL 单飞缓存。

    - TTL 内复用缓存 → 昂贵工作最多每 ttl 秒跑一次。
    - 单飞 (single-flight)：同一时刻至多一个线程重算；慢重算（GPU 驱动挂起时
      健康探测 3×3s）期间，并发调用方拿旧值而非排队 → 不会堆叠占满 32 线程池。
    """

    def __init__(self, ttl: float):
        self._ttl = ttl
        self._lock = threading.Lock()      # 保护 _entry
        self._relock = threading.Lock()    # 保护"重算进行中"（单飞）
        self._entry = None                 # (value_dict, at)

    def get_or_refresh(self, compute):
        """返回昂贵采集结果；缓存新鲜则复用，过期则单飞重算。

        compute: 无参可调用，返回 dict（昂贵采集结果）。
        """
        now = time.time()
        with self._lock:
            e = self._entry
            if e is not None and now - e[1] <= self._ttl:
                return e[0]
        # 缓存过期或为空 → 尝试成为唯一的重算线程
        if self._relock.acquire(blocking=False):
            try:
                value = compute()
                with self._lock:
                    self._entry = (value, time.time())
                return value
            finally:
                self._relock.release()
        # 已有线程在重算：拿旧值（有界陈旧 = 一次重算时长），不触发第二次慢采集
        with self._lock:
            e = self._entry
            if e is not None:
                return e[0]
        # 竞态首调（尚无 entry 且重算进行中）：自行重算（罕见，仅启动瞬间）
        return compute()


def parse_monitor_params(query: str) -> tuple[str, str]:
    """GET /api/monitor-report 查询串 → (window, scope)（mac prod 上游化）。

    缺省 (24h, all)（旧 API 无参行为保留）；非法 window/scope 抛
    ValueError（路由层转 400），不静默回退默认值掩盖调用方错误。
    """
    from urllib.parse import parse_qs
    from inferfabric.monitor_report import DEFAULT_WINDOW, VALID_SCOPES, VALID_WINDOWS
    qs = parse_qs(query or "")
    window = (qs.get("window", [DEFAULT_WINDOW])[0] or DEFAULT_WINDOW).strip()
    scope = (qs.get("scope", ["all"])[0] or "all").strip()
    if window not in VALID_WINDOWS:
        raise ValueError(
            f"unknown window {window!r} (expected one of {sorted(VALID_WINDOWS)})")
    if scope not in VALID_SCOPES:
        raise ValueError(
            f"unknown scope {scope!r} (expected one of {sorted(VALID_SCOPES)})")
    return window, scope


# 报告短 TTL 单飞缓存（进程级，mac prod 上游化）：TTL 内数字/表/图同源；
# 大扫描只发生在报告端点，绝不接入 3s 全局轮询路径
_MONITOR_REPORT_CACHE = MonitorReportCache()


def _metrics_axis(pm) -> list[tuple[str, str]]:
    """v6.0: 指标图 x 轴（配置驱动）— (model_name, source) 列表。

    local = models.d 友好名（ModelConfig.name）；cloud = 启用云预设的模型短名
    （CloudDiscovery.cloud_models 键）。同名 local 优先、去重保序。
    构建失败返回 []（降级为数据驱动轴，不拖垮指标采集）。"""
    axis: list[tuple[str, str]] = []
    try:
        for m in pm.mgr._models.values():
            axis.append((m.name, "local"))
    except Exception:
        pass
    try:
        for model_id in pm.cloud.cloud_models:
            axis.append((model_id, "cloud"))
    except Exception:
        pass
    seen = set()
    out: list[tuple[str, str]] = []
    for name, src in axis:
        if name and name not in seen:
            seen.add(name)
            out.append((name, src))
    return out


# 延迟趋势档位（单位语义统一：分钟/小时/天，月/周不做——数据仅 30d 回放）：
#   minute = 近 60min · 12×5min  桶宽 5min（请求级 1min 太碎，5min 对齐一次请求量级）
#   hour   = 近 24h  · 24×1h
#   day    = 近 30 天 · 30×1d（deque 回放 720h=30d，天档恰在数据边界）
_LAT_BUCKET_MS = {"minute": 5 * 60 * 1000, "hour": 3600 * 1000, "day": 86400 * 1000}
_LAT_CACHE_TTL = {"minute": 300.0, "hour": 300.0, "day": 300.0}   # 5min——延迟趋势历史值无需秒级刷新
# 单飞 TTL 缓存：重扫描（deque + 分位）不随 3s 轮询重算；按 window 各一个实例。
_lat_series_cache = {w: _ExpensiveCache(ttl=_LAT_CACHE_TTL[w]) for w in _LAT_CACHE_TTL}

# v6.2 功耗/电费：档位 小时/天/周 各一实例 TTL 缓存（5min——功耗历史无需秒级刷新）。
# month 保留键（端点只读无害），UI 不再提供「月」；week = 近~90 天 · 13×7d 周桶。
_POWER_CACHE_TTL_GRANS = ("hour", "day", "week", "month")
_power_series_cache = {g: _ExpensiveCache(ttl=300.0) for g in _POWER_CACHE_TTL_GRANS}
# DeviceTelemetry T4: /api/device_power 独立缓存（不能与 /api/power 共用，
# 两个端点读不同流，共享 key 会互相返回对方的流）。
_device_power_series_cache = {g: _ExpensiveCache(ttl=300.0) for g in _POWER_CACHE_TTL_GRANS}


def _compute_expensive(pm) -> dict:
    """C2: 采集昂贵字段组（mgr.status 健康探测 + metrics 24h 扫描）。
    各组独立兜底（单组失败不拖垮另一组）。"""
    exp = {}
    try:
        # DeviceTelemetry T5: skeleton only — gpu_* fields are refilled from
        # the shared cached reading so one probe feeds device/system/status.
        exp["status"] = pm.mgr.status(include_device=False)
    except Exception:
        exp["status"] = {}
    try:
        exp["metrics_24h"] = pm.metrics.get_metrics(
            "24h", axis_models=_metrics_axis(pm))
    except Exception:
        exp["metrics_24h"] = {}
    return exp


# ═══ v5.2 Route Tables ═══════════════════════════════════════

def _admin(fn):
    """Admin guard: checks _check_admin before executing handler."""
    def wrapper(handler, pm):
        if not handler._check_admin():
            return
        fn(handler, pm)
    return wrapper


def _serve_api_spec(handler, pm):
    """GET /api/openapi.json — OpenAPI 规范。"""
    from inferfabric.api_spec import get_openapi_spec
    handler._send_json(get_openapi_spec())


def _dedup_cloud_registry(models: dict) -> list:
    """双键云注册表（短名 + provider/ 前缀）→ 按 (provider, model_id) 对象
    属性去重，保持注册表序（#72 routable_entries 同源口径）。

    此前各消费方自行 `"/" not in k` 过滤 —— 上游 namespaced id（kimi/k3.1-pro
    等真实 /models 拼写）短键与前缀键都含 /，整类被漏计/漏列（#100）。
    """
    seen: set = set()
    out: list = []
    for m in models.values():
        sig = (getattr(m, "provider", None), getattr(m, "model_id", None))
        if sig in seen:
            continue
        seen.add(sig)
        out.append(m)
    return out


def _parent_watch_armed() -> bool:
    """issue #50：/health 报告防护线程实况（非 env 快照）。"""
    from inferfabric.parent_watch import is_armed
    return is_armed()


# 逻辑模型池管理接口（admin 路由表引用；零协议转换、零出网校验）
from inferfabric.model_pool import admin as mp_admin  # noqa: E402
from inferfabric.security import admin as key_admin  # noqa: E402
from inferfabric.security.auth_facade import SecurityAuth, build_auth  # noqa: E402
from inferfabric.security.console_auth import (  # noqa: E402
    _password_bytes, password_set, set_password)
from inferfabric.security.key_store import KeyStore  # noqa: E402

_GET_ROUTES = {
    "/":                        lambda h, pm: h._serve_dashboard(pm),
    "/health": lambda h, pm: h._send_json({
        "status": "ok", "gpu_mode": pm.mgr.gpu_mode,
        # issue #50 身份标识：版本 + 端口 + 数据目录 + 孤儿防护状态
        "version": __version__, "port": PROXY_PORT,
        "data_dir": str(IFF_DATA_DIR),
        "parent_watch": _parent_watch_armed()}),
    "/status":                  lambda h, pm: h._send_json(pm.mgr.status()),
    "/models":                  lambda h, pm: h._send_json(pm.mgr.list_models()),
    "/profiles":                lambda h, pm: (log.warning("/profiles is deprecated"), h._send_json(pm.mgr.list_models()))[1],
    "/local-models":            lambda h, pm: h._send_json({"discovered": [], "configured": list(pm.mgr._models.keys())}),
    "/v1/models":               lambda h, pm: h._handle_v1_models(pm),
    "/system":                  lambda h, pm: h._send_json(
        h._system_info(pm.telemetry.get_device_snapshot())),
    "/api/metrics":             lambda h, pm: h._handle_api_metrics(pm),
    "/api/monitor-report":      lambda h, pm: h._handle_monitor_report(pm),
    "/api/latency":           lambda h, pm: h._handle_api_latency(pm),
    "/api/power":             lambda h, pm: h._handle_api_power(pm),
    "/api/device_metrics":    lambda h, pm: h._handle_api_device_metrics(pm),
    "/api/device_power":      lambda h, pm: h._handle_api_device_power(pm),
    "/api/request_log":         lambda h, pm: h._handle_request_log(pm),
    "/api/token-stats":         lambda h, pm: h._handle_token_stats(pm),
    "/api/token-curve":         lambda h, pm: h._handle_token_curve(pm),
    "/api/snapshot":            lambda h, pm: h._handle_snapshot(pm),
    "/api/agent-stats":         lambda h, pm: h._handle_agent_stats(pm),
    "/api/agents":              lambda h, pm: h._handle_agents(pm),
    "/api/anomalies":           lambda h, pm: h._handle_anomalies(pm),
    "/metrics":                 lambda h, pm: h._handle_metrics(pm),
    "/history":                 lambda h, pm: h._send_json(pm.mgr.state.get_history(limit=30)),
    "/vllm_metrics":            lambda h, pm: h._handle_vllm_metrics(pm),
    "/engine_metrics":         lambda h, pm: h._handle_engine_metrics(pm),
    # monitor.js 实际 fetch /api/engine_metrics（与其它 /api/* 路由一致）；
    # 旧 /engine_metrics 保留做向后兼容。
    "/api/engine_metrics":     lambda h, pm: h._handle_engine_metrics(pm),
    "/watchdog_status":         lambda h, pm: _handle_watchdog_status(h),
    "/admin/packs/download-status": _admin(lambda h, pm: h._send_json(_pack_downloads_snapshot())),
    # Capability packs Catalog/transactions — install accepts Catalog pack_id only
    "/admin/packs/catalog":    _admin(lambda h, pm: h._handle_pack_catalog(pm)),
    "/admin/packs/status":     _admin(lambda h, pm: h._handle_pack_status(pm)),
    "/admin/packs/policy":     _admin(lambda h, pm: h._handle_pack_policy_get(pm)),
    "/admin/packs/uninstall-preview": _admin(lambda h, pm: h._handle_pack_uninstall_preview(pm)),
    "/admin/security/status":  _admin(lambda h, pm: h._handle_security_status(pm)),
    "/admin/connect/status":    lambda h, pm: handle_connect_status(h, pm),
    "/admin/cloud/providers":   _admin(lambda h, pm: h._handle_cloud_providers(pm)),
    "/admin/cloud/provider-impact": _admin(lambda h, pm: h._handle_cloud_provider_impact(pm)),
    "/admin/cloud/presets":     _admin(lambda h, pm: h._handle_cloud_presets(pm)),
    "/admin/tune/preview":      _admin(lambda h, pm: h._handle_tune_preview(pm)),
    "/admin/tune/scenarios":    _admin(lambda h, pm: h._handle_tune_scenarios(pm)),
    # 部署向导：能力×引擎×平台收窄选项（Task 2，纯只读）
    "/admin/deploy/options":    _admin(lambda h, pm: h._send_json(dw.deploy_options())),
    # 部署向导：ModelScope 搜索代理（Task 3，只读、不回显凭据、no-store）
    "/admin/deploy/search":     _admin(dw.handle_deploy_search),
    # 部署向导：ModelScope GGUF 下载器状态轮询（Task 3b，GET 只读）
    "/admin/deploy/download/status": _admin(dd.handle_deploy_download_status),
    # ─── Admin: Logical Model Pools ─────────────────────────────────
    "/admin/model-pools":       _admin(lambda h, pm: mp_admin.handle_get_model_pools(h, pm)),
    "/admin/model-pools/status": _admin(lambda h, pm: mp_admin.handle_get_model_pools_status(h, pm)),
    "/admin/model-pools/runtime": _admin(lambda h, pm: mp_admin.handle_get_model_pools_runtime(h, pm)),
    "/admin/model-pools/catalog":   _admin(lambda h, pm: mp_admin.handle_get_model_pools_catalog(h, pm)),
    "/admin/model-pools/latency":   _admin(lambda h, pm: mp_admin.handle_get_model_pools_latency(h, pm)),
    "/admin/model-pools/events":    _admin(lambda h, pm: mp_admin.handle_get_model_pools_events(h, pm)),
    "/api/openapi.json":        _serve_api_spec,
    "/admin/keys":              _admin(lambda h, pm: key_admin.handle(h, pm, "list")),
}

_POST_ROUTES = {
    # 部署向导：ModelScope GGUF 下载器启动（Task 3b，用户裁决 B）
    "/admin/deploy/download":        _admin(dd.handle_deploy_download),
    "/admin/keys/login":        _admin(lambda h, pm: key_admin.handle(h, pm, "login")),
    "/admin/keys/logout":       _admin(lambda h, pm: key_admin.handle(h, pm, "logout")),
    "/admin/keys":              _admin(lambda h, pm: key_admin.handle(h, pm, "create")),
    "/admin/keys/revoke":       _admin(lambda h, pm: key_admin.handle(h, pm, "revoke")),
    "/admin/keys/policy":       _admin(lambda h, pm: key_admin.handle(h, pm, "policy")),
    "/admin/keys/password":     _admin(lambda h, pm: key_admin.handle(h, pm, "password")),
    "/v1/chat/completions":     lambda h, pm: h._handle_chat(pm),
    "/v1/completions":          lambda h, pm: h._handle_chat(pm),
    "/v1/messages":             lambda h, pm: h._handle_messages(pm),
    "/v1/responses":            lambda h, pm: h._handle_responses(pm),
    "/switch":                  _admin(lambda h, pm: h._handle_switch(pm)),
    "/stop":                    _admin(lambda h, pm: h._handle_stop(pm)),
    "/sleep":                   _admin(lambda h, pm: h._handle_sleep(pm)),
    "/wake":                    _admin(lambda h, pm: h._handle_wake(pm)),
    "/api/chat":                lambda h, pm: h._handle_chat(pm),
    "/api/generate":            lambda h, pm: h._handle_chat(pm),
    "/reset":                   _admin(lambda h, pm: h._handle_reset(pm)),
    "/reconcile":               _admin(lambda h, pm: h._handle_reconcile(pm)),
    "/deploy":                  _admin(lambda h, pm: h._handle_deploy(pm)),
    "/pull":                    _admin(lambda h, pm: h._handle_pull(pm)),
    "/reload-config":          _admin(lambda h, pm: h._handle_reload_config(pm)),
    "/admin/cache/toggle":     _admin(lambda h, pm: h._handle_cache_toggle(pm)),
    "/admin/auto-switch/toggle": _admin(lambda h, pm: h._handle_auto_switch_toggle(pm)),
    "/admin/models/set-autostart": _admin(lambda h, pm: h._handle_set_autostart(pm)),
    "/admin/gpu-clear":        _admin(lambda h, pm: h._handle_gpu_clear(pm)),
    "/api/agents":             _admin(lambda h, pm: h._handle_post_agents(pm)),
    "/api/agents/reclassify":  _admin(lambda h, pm: h._handle_reclassify(pm)),

    # ─── Admin: Cloud Provider Management (PR-D) ─────────────────
    "/admin/cloud/reload":      _admin(lambda h, pm: h._handle_cloud_reload(pm)),
    "/admin/cloud/discover":    _admin(lambda h, pm: h._handle_cloud_discover(pm)),
    "/admin/cloud/test":        _admin(lambda h, pm: h._handle_cloud_test(pm)),
    "/admin/cloud/providers":   _admin(lambda h, pm: h._handle_cloud_providers(pm)),
    "/admin/cloud/provider-models": _admin(lambda h, pm: h._handle_cloud_provider_models(pm)),
    "/admin/cloud/provider-test": _admin(lambda h, pm: h._handle_cloud_provider_test(pm)),
    "/admin/cloud/provider-update": _admin(lambda h, pm: h._handle_cloud_provider_update(pm)),
    "/admin/cloud/provider-alias": _admin(lambda h, pm: h._handle_cloud_provider_alias(pm)),
    "/admin/tune":              _admin(lambda h, pm: h._handle_tune(pm)),
    # ─── Admin: Logical Model Pools ─────────────────────────────────
    # 更新用 POST（同步 server 仅路由 GET/POST；body 携带 expected_revision）
    "/admin/model-pools":       _admin(lambda h, pm: mp_admin.handle_put_model_pools(h, pm)),
    "/admin/model-pools/validate": _admin(lambda h, pm: mp_admin.handle_validate_model_pools(h, pm)),
    "/admin/model-pools/dry-run": _admin(lambda h, pm: mp_admin.handle_post_model_pools_dry_run(h, pm)),
    # 单池 enabled 原子开关（服务端字段级修改，CAS；非客户端读-改-写）
    "/admin/model-pools/toggle": _admin(lambda h, pm: mp_admin.handle_post_model_pools_toggle(h, pm)),
    "/admin/model-pools/strategy": _admin(lambda h, pm: mp_admin.handle_post_model_pools_strategy(h, pm)),
    "/v1/embeddings":           lambda h, pm: h._handle_embeddings(pm),
    "/v1/rerank":               lambda h, pm: h._handle_rerank(pm),
    # ─── Admin: Capability Packs (F4) ─────────────────────────────
    "/admin/packs/install":    _admin(lambda h, pm: h._handle_pack_install(pm)),
    "/admin/packs/uninstall":  _admin(lambda h, pm: h._handle_pack_uninstall(pm)),
    "/admin/packs/custom":     _admin(lambda h, pm: h._handle_pack_custom(pm)),
    # Legacy /admin/packs/download kept as-is (user-imported model path).
    "/admin/packs/download":        _admin(lambda h, pm: h._handle_pack_download(pm)),
    "/admin/packs/policy":          _admin(lambda h, pm: h._handle_pack_policy_post(pm)),
    "/admin/security/enable":       _admin(lambda h, pm: h._handle_security_enable(pm)),
    "/admin/security/console-password": _admin(
        lambda h, pm: h._handle_security_console_password(pm)),
    "/admin/security/keys":         _admin(lambda h, pm: h._handle_security_create_key(pm)),
    "/admin/security/keys/revoke":  _admin(lambda h, pm: h._handle_security_revoke_key(pm)),
    # Connect（F10）：自带门禁（回环对端 + 精确 authority + 同源 Origin，
    # 零凭证 — issue #47），不走 _admin 包装 — 见 connect_handlers._gate。
    "/admin/connect/apply":     lambda h, pm: handle_connect_apply(h, pm),
    "/admin/connect/rollback":  lambda h, pm: handle_connect_rollback(h, pm),
}

_DELETE_ROUTES = {
    "/admin/cloud/providers":   _admin(lambda h, pm: h._handle_cloud_providers(pm)),
    "/api/agents":             _admin(lambda h, pm: h._handle_delete_agent(pm)),
}

# ─── Legacy pack download state (user-imported model path) ────────

_PACK_DOWNLOADS: dict = {}
_PACK_DL_LOCK = threading.Lock()

# Zero system installs; uninstalls go through _handle_pack_uninstall's engine-unit
# refcount teardown.

_REPO_ROOT = Path(__file__).resolve().parents[3]
_WHISPER_SRC = _REPO_ROOT / "engines/whisper/whisper.cpp"
_WHISPER_BIN = _WHISPER_SRC / "build/bin/whisper-server"
_WHISPER_CMAKE = (_REPO_ROOT / "engines/_tools/cmake-3.31.6-macos10.10-universal/"
                  "CMake.app/Contents/bin/cmake")


def _ensure_whisper_engine(st: dict) -> tuple[bool, str]:
    """Skip if the whisper-server binary exists; otherwise build in background
    (progress written to st.detail/log_tail)."""
    if _WHISPER_BIN.exists():
        return True, "cached"
    if not _WHISPER_SRC.exists():
        return False, f"whisper.cpp source missing: {_WHISPER_SRC}"
    import subprocess as _sp
    env = dict(os.environ)
    env["PATH"] = str(_WHISPER_CMAKE.parent) + ":" + env.get("PATH", "")
    for label, argv in (
            ("cmake 配置…", [str(_WHISPER_CMAKE), "-B", "build",
                             "-DWHISPER_BUILD_EXAMPLES=ON", "-DWHISPER_BUILD_TESTS=OFF",
                             "-DGGML_METAL=ON"]),
            ("编译中…", [str(_WHISPER_CMAKE), "--build", "build",
                         "--config", "Release", "-j", "8",
                         "--target", "whisper-server"])):
        st["detail"] = label
        proc = _sp.run(argv, cwd=str(_WHISPER_SRC), env=env,
                       capture_output=True, text=True, timeout=1800)
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "")[-2000:]
            st["log_tail"] = tail
            return False, f"{label} exit={proc.returncode}: {tail[-300:]}"
    if not _WHISPER_BIN.exists():
        return False, "build finished but whisper-server not found"
    return True, "built"


def _install_whisper_pack(pm, name: str, model_file: Path) -> dict:
    """Write asr_server yaml (Metal whisper-server, OpenAI-compatible
    /v1/audio/transcriptions) + hot reload. Explicit absolute paths
    (isolation rule: never probe conda)."""
    yaml_path = Path(pm.mgr.models_dir) / f"{name}.yaml"
    if name in pm.mgr._models:
        return {"status": "already_configured", "message": name}
    content = f"""name: {name}
description: "whisper.cpp ASR (Metal, OpenAI-compatible /v1/audio/transcriptions)"
type: asr_server
gpu_role: none
model_type: asr
ledger_mode: on_demand
asr_server:
  conda_env: whisper            # python_bin declared explicitly → no conda probe (isolation)
  python_bin: {_WHISPER_BIN}
  port: 8881
  working_dir: {_WHISPER_SRC / "build/bin"}
  health_url: "http://127.0.0.1:8881/health"
  health_check_timeout: 180
  start_cmd: "{_WHISPER_BIN} --model {model_file} --host 127.0.0.1 --port 8881 --inference-path /v1/audio/transcriptions"
"""
    yaml_path.write_text(content, encoding="utf-8")
    pm.mgr.reload_models()
    return {"status": "installed", "message": f"{name} installed (not started)"}


def _pack_download_state(name: str) -> dict:
    with _PACK_DL_LOCK:
        return _PACK_DOWNLOADS.setdefault(name, {})

def _pack_downloads_snapshot() -> dict:
    with _PACK_DL_LOCK:
        return {k: dict(v) for k, v in _PACK_DOWNLOADS.items()}


def _collect_engine_refs(model) -> tuple[str | None, list]:
    """Collect engine units and file paths referenced by a model config
    (containerized uninstall decision).

    Returns: (engine_unit_name | None, [absolute paths]).
    engine_unit = first-level dir name under <repo>/engines/; absolute and
    relative paths both collected (relative resolved against the repo root
    first, cwd as fallback).
    """
    from dataclasses import fields, is_dataclass
    repo_root = Path(__file__).resolve().parents[3]
    engines_root = (repo_root / "engines").resolve()
    candidates: list[Path] = []

    def _walk(obj):
        if not is_dataclass(obj):
            return
        for f in fields(obj):
            try:
                v = getattr(obj, f.name)
            except Exception:
                continue
            if isinstance(v, (str, Path)) and str(v):
                sv = str(v)
                if sv.startswith("/"):
                    candidates.append(Path(sv))
                elif not sv.startswith("~") and "/" in sv or sv.endswith((".gguf", ".onnx", ".bin")):
                    # Relative path: resolve against repo root (cwd=repo root convention)
                    candidates.append(repo_root / sv)
            elif is_dataclass(v):
                _walk(v)

    _walk(model)
    engine_unit = None
    resolved: list[Path] = []
    for p in candidates:
        try:
            rp = p.resolve()
        except OSError:
            continue
        resolved.append(rp)
        if engines_root in rp.parents:
            rel = rp.relative_to(engines_root)
            unit = rel.parts[0] if rel.parts else None
            if unit and engine_unit is None:
                engine_unit = unit
    return engine_unit, resolved

# Helper for watchdog route
def _handle_watchdog_status(handler):
    wd = getattr(handler.server, "watchdog", None)
    if wd:
        handler._send_json({"fail_counts": wd.fail_counts, "running": wd.running})
    else:
        handler._send_json({"error": "watchdog not initialized"}, 503)

# ═══════════════════════════════════════════════════════════════


class ProxyHandler(http.server.BaseHTTPRequestHandler):
    # 修复:HTTP/1.0 下发送 Transfer-Encoding: chunked 会导致 HTTP 客户端
    # (reqwest/atomcode v5)解析失败 "unexpected transfer-encoding parsed"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        log.debug("[proxy] " + fmt, *args)

    @property
    def proxy(self):
        return self.server.proxy_mgr

    def _safe_write(self, data: bytes):
        try:
            self.wfile.write(data)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    # ─── HTTP methods ─────────────────────────────────────────────

    def do_OPTIONS(self):
        try:
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()
        except Exception:
            pass

    def do_GET(self):
        pm = self.proxy
        try:
            from urllib.parse import urlparse
            path = urlparse(self.path).path
            if path not in _GET_ROUTES:
                # 控制面长任务动态段（mac prod 上游化）：GET /admin/jobs/{job_id}
                if path.startswith("/admin/jobs/"):
                    _admin(_job_route)(self, pm)
                    return
                # AtlasFabric island 静态资源（P1b 接缝）：GET /dist/islands/<file>
                if path.startswith("/dist/islands/"):
                    self._serve_island(path)
                    return
                self._send_json({"error": "not found"}, 404)
                return
            _GET_ROUTES[path](self, pm)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            log.error("GET %s error: %s", self.path, e)

    def do_POST(self):
        pm = self.proxy
        try:
            from urllib.parse import urlparse
            path = urlparse(self.path).path
            if path not in _POST_ROUTES:
                # 控制面长任务取消（mac prod 上游化）：POST /admin/jobs/{id}/cancel
                if path.startswith("/admin/jobs/") and path.endswith("/cancel"):
                    _admin(lambda h, pm2: h._handle_job_cancel(pm2))(self, pm)
                    return
                self._send_json({"error": "not found"}, 404)
                return
            _POST_ROUTES[path](self, pm)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            log.error("POST %s error: %s", self.path, e)

    def do_DELETE(self):
        pm = self.proxy
        try:
            from urllib.parse import urlparse
            path = urlparse(self.path).path
            if path not in _DELETE_ROUTES:
                self._send_json({"error": "not found"}, 404)
                return
            _DELETE_ROUTES[path](self, pm)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            log.error("DELETE %s error: %s", self.path, e)

    # ─── Dashboard ────────────────────────────────────────────────

    def _serve_dashboard(self, pm):
        body = None
        try:
            from inferfabric.dashboard import get_html
            html = get_html()
            # Inject token stats. 用 pm.telemetry 上的 collector（带 db，DB 驱动、
            # 引擎无关、双 scope local/cloud），而非裸 TokenStatsCollector()（无 db，
            # 只能读本地 vllm/sglang 文件 → ninfer 数据缺失，按天数据卡住的根因）。
            # JS 端 filter by window。
            try:
                stats_json = json.dumps(pm.telemetry.token_collector._load_full_state())
                # 防御 </script> 注入：json.dumps 已转义 </script>，额外移除
                stats_json = stats_json.replace('</', '<\\/')
                html = html.replace(
                    '</head>',
                    '<script>window.__TOKEN_STATS__ = ' + stats_json + ';</script></head>'
                )
            except Exception as e:
                log.warning("Failed to inject token stats: %s", e)
            body = html.encode("utf-8")
        except ImportError:
            pass
        if body is None:
            body = (
                "<!DOCTYPE html><html><head><title>InferFabric</title>"
                "<style>body{font-family:sans-serif;background:#0f1117;color:#e2e8f0;padding:24px}"
                "h1{color:#3b82f6}</style></head><body>"
                "<h1>InferFabric</h1><p>Dashboard unavailable. Use <code>iff status</code></p>"
                "</body></html>"
            ).encode("utf-8")

        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'")
        self.end_headers()
        self._safe_write(body)

    def _serve_island(self, path: str) -> None:
        """GET /dist/islands/<file> — AtlasFabric island 静态资源（P1b 接缝）。

        数据面（containment/类型判定）在 dashboard.read_island_asset；
        这里只做发送。命中 200（js→application/javascript, css→text/css），
        未命中/穿越 → 404。
        """
        from inferfabric.dashboard import read_island_asset
        asset = read_island_asset(path[len("/dist/islands/"):])
        if asset is None:
            self._send_json({"error": "not found"}, 404)
            return
        body, ctype = asset
        self._send_text(body, 200, content_type=ctype)

    # ─── Chat ─────────────────────────────────────────────────────

    def _handle_chat(self, pm):
        data = self._read_body()
        if data is None:
            return
        handle_chat(self, pm, data)

    # ─── OpenAI Responses API handler（Issue #1，codex CLI 兼容） ──

    def _handle_responses(self, pm):
        from inferfabric.proxy.responses_bridge import (
            handle_pool_responses, handle_responses_direct,
        )
        data = self._read_body()
        if data is None:
            return
        model = data.get("model", "")
        if handle_pool_responses(self, pm, data, model):
            return
        handle_responses_direct(self, pm, data, model)

    # ─── Anthropic Messages handler ───────────────────────────────

    def _handle_messages(self, pm):
        """Handle Anthropic Messages API requests with model-name routing.

        Routing priority (PR-2a):
          1. If profile_state == SWITCHING → 503 + Retry-After
          2. Parse `model` field → find_model_by_served_name()
             a. Model is active → route to its port
             b. Model is not active → auto-switch or fallback to first active LLM
          3. Cloud Discovery resolve_route() match → cloud provider
          4. No match → fallback to first active LLM, then 503
        """
        data = self._read_body()
        if data is None:
            return

        original_model = data.get("model", "")
        auth_header = self.headers.get("Authorization", "") or self.headers.get("x-api-key", "")

        # PR-B: Request context for logging
        req_id = pm.new_request_id()
        req_start = time.monotonic()
        key_name = pm.auth.key_name(auth_header) if pm.auth.enabled else "anonymous"
        # v6.5: 客户端 Agent 分类（每请求一次，缓存到 handler 供所有 RequestLog 站点取值）。
        # 生产必挂 pm.agent_registry；getattr 兜底仅为单测裸 fake（无 path/headers/registry）冷启动。
        _reg = getattr(pm, "agent_registry", None)
        if _reg is not None:
            self._agent_hit = _reg.classify(
                request_protocol(getattr(self, "path", "")),
                getattr(self, "headers", {}))
        # G-1b: 挂到 handler 上，供 _forward_local / forwarder 写 RequestLog
        self._req_id = req_id
        self._req_start = req_start
        self._key_name = key_name
        self._usage = {"prompt_tokens": 0, "prompt_tokens_cached": 0,
                       "completion_tokens": 0}
        req_model = data.get("model", "")
        req_status = 200
        req_error = None
        req_route = "local"
        req_cloud_provider = None

        # 逻辑模型池（iff/*）：完整名鉴权 + 池选择，先于直连鉴权/缓存/
        # SWITCHING guard（池调度不切换本地模型，guard 不适用；spec §13）
        # 函数内 import 避免 handler ↔ model_pool.dispatch 循环依赖
        if req_model.startswith("fabric-") and getattr(pm, "pool_registry", None) is not None:
            from inferfabric.model_pool.dispatch import handle_pool_messages
            if handle_pool_messages(self, pm, data, req_model):
                return

        # PR-A: Auth check
        if pm.auth.enabled:
            requested_model_for_auth = req_model
            if "/" in requested_model_for_auth:
                requested_model_for_auth = requested_model_for_auth.split("/")[-1]
            auth_ok, auth_reason = pm.auth.check(auth_header, requested_model_for_auth)
            if not auth_ok:
                req_status = 401
                req_error = auth_reason
                pm.logger.log(RequestLog(
                    req_id=req_id, key_name=key_name, model=req_model,
                    status=req_status, error=req_error,
                    agent=self._agent_hit.agent if hasattr(self, "_agent_hit") else "",
                    ua=self._agent_hit.ua if hasattr(self, "_agent_hit") else "",
                    x_app=getattr(self, "_agent_hit", None) and self._agent_hit.x_app or "",
                    duration_ms=(time.monotonic()-req_start)*1000,
                ))
                self._send_json({"error": auth_reason, "status": "unauthorized"}, 401)
                return

        # PK4 T1: pack uninstall in flight → 503 pack_uninstalling
        # （评审 PR#17 N1：移到 auth 之后——未鉴权客户端不得探测卸载状态）
        _pack_pm = getattr(pm, "pack_manager", None)
        if _pack_pm is not None and original_model and \
                _pack_pm.is_model_disabled(original_model):
            self._send_json(
                {"error": "pack_uninstalling",
                 "status": "pack_uninstalling"}, 503)
            return

        # R5: 响应缓存查找（stream=false + temperature=0 的请求）
        cache_enabled = getattr(pm, '_runtime_config', {}).get("cache", {}).get("enabled", True)
        if cache_enabled and not data.get("stream", False) and data.get("temperature", 0) in (0, None):
            response_cache = getattr(pm, 'response_cache', None)
            cached = response_cache.get(original_model, data) if response_cache is not None else None
            if cached is not None:
                # 缓存命中不记 RequestLog（方案 A）：回放的是历史响应，
                # 未发生推理 —— 落库会让 token 统计/费用重复计数，日志表
                # 出现「1ms 却带数万 tokens」的假完成行。LRU 生效由
                # ResponseCache.stats()（snapshot local_models.cache_stats）
                # 与 journal 的 cache HIT 行反映。
                log.info("/v1/messages → cache HIT for %s", original_model)
                self._send_json(cached["body"], 200)
                return

        log.info("/v1/messages body: max_tokens=%s, model=%s, messages_count=%d, tools_count=%d, body_size=%d",
                 data.get("max_tokens"), data.get("model"),
                 len(data.get("messages", [])),
                 len(data.get("tools", [])),
                 len(json.dumps(data)))

        # PR-6e/PR-2b: SWITCHING guard — only 503 if request is NOT for the switching target
        from inferfabric.state import ServiceState
        profile_state = pm.mgr.state.get("profile_state", "")
        requested_model = data.get("model", "")
        if profile_state == ServiceState.SWITCHING:
            switching_target = pm.mgr.state.get("switching_target") or ""
            target_model = pm.mgr.find_model_by_served_name(requested_model) if requested_model else None
            if target_model and target_model.name == switching_target:
                # Request is for the switching target → let it proceed (will route once active)
                log.info("/v1/messages → target %s is switching, proceeding", switching_target)
            else:
                # Not the switching target → 503
                log.info("/v1/messages → 503 (switching to %s, not %s)", switching_target, requested_model)
                elapsed = (time.monotonic() - req_start) * 1000
                pm.logger.log(RequestLog(
                    req_id=req_id, key_name=key_name, model=original_model,
                    status=503, error="model_switching",
                    agent=self._agent_hit.agent if hasattr(self, "_agent_hit") else "",
                    ua=self._agent_hit.ua if hasattr(self, "_agent_hit") else "",
                    x_app=getattr(self, "_agent_hit", None) and self._agent_hit.x_app or "",
                    duration_ms=elapsed,
                ))
                pm.anomalies.record(AnomalyEvent(
                    category="routing", severity="warning", model=original_model,
                    status_code=503,
                    message=f"Model switching to {switching_target}, request for {original_model} rejected",
                    possible_cause="本地模型正在切换中，请求的是另一个本地模型。等待切换完成或换一个模型。",
                ))
                self._send_json(
                    {"error": "Model is switching, please retry", "status": "switching", "retry_after": 30},
                    503,
                    extra_headers={"Retry-After": "30"},
                )
                return

        # PR-2a: Model-name routing
        # (target_model already resolved above if SWITCHING; re-resolve only if not)
        if profile_state != ServiceState.SWITCHING:
            target_model = pm.mgr.find_model_by_served_name(requested_model) if requested_model else None

        if target_model and target_model.port and target_model.name in pm.mgr.active_services:
            # Requested model is active → route directly
            log.info("/v1/messages → LOCAL %s (port %d) [matched by model=%s]",
                     target_model.name, target_model.port, requested_model)
            self._forward_local(pm, data, auth_header, target_model, original_model)
            return

        # PR-2b: Auto-switch on demand — if model is known but not active
        if target_model and target_model.port and target_model.name not in pm.mgr.active_services:
            if pm.auto_switch:
                log.info("/v1/messages → auto-switch to %s [model=%s not active]",
                         target_model.name, requested_model)
                switched = pm.ensure_service(target_model.name)
                if switched is None:
                    elapsed = (time.monotonic() - req_start) * 1000
                    pm.logger.log(RequestLog(
                        req_id=req_id, key_name=key_name, model=original_model,
                        status=409, error="switch_in_progress",
                        agent=self._agent_hit.agent if hasattr(self, "_agent_hit") else "",
                        ua=self._agent_hit.ua if hasattr(self, "_agent_hit") else "",
                    x_app=getattr(self, "_agent_hit", None) and self._agent_hit.x_app or "",
                        duration_ms=elapsed,
                    ))
                    pm.anomalies.record(AnomalyEvent(
                        category="routing", severity="info", model=target_model.name,
                        status_code=409,
                        message=f"Auto-switch to {target_model.name} conflict: switch already in progress",
                        possible_cause="另一请求正在发起同模型切换，线程锁被占用。立即重试通常可恢复。",
                    ))
                    self._send_json({"error": "switch already in progress", "status": "conflict"}, 409)
                    return
                if switched:
                    # Switch succeeded (ensure_service already verified healthy)
                    log.info("/v1/messages → LOCAL %s (port %d) [after auto-switch]",
                             target_model.name, target_model.port)
                    self._forward_local(pm, data, auth_header, target_model, original_model)
                    return
                else:
                    # Switch failed or model not healthy → 503
                    log.warning("/v1/messages → 503 auto-switch to %s failed", target_model.name)
                    elapsed = (time.monotonic() - req_start) * 1000
                    pm.logger.log(RequestLog(
                        req_id=req_id, key_name=key_name, model=original_model,
                        status=503, error="auto_switch_failed",
                        agent=self._agent_hit.agent if hasattr(self, "_agent_hit") else "",
                        ua=self._agent_hit.ua if hasattr(self, "_agent_hit") else "",
                    x_app=getattr(self, "_agent_hit", None) and self._agent_hit.x_app or "",
                        duration_ms=elapsed,
                    ))
                    pm.anomalies.record(AnomalyEvent(
                        category="model", severity="error", model=target_model.name,
                        status_code=503,
                        message=f"Auto-switch to {target_model.name} failed",
                        possible_cause="vLLM 启动失败 / OOM / 配置错误 / 模型文件损坏。检查 vLLM 日志。",
                    ))
                    self._send_json(
                        {"error": f"Auto-switch to {target_model.name} failed, retry later",
                         "status": "switch_failed", "retry_after": 10},
                        503,
                        extra_headers={"Retry-After": "10"},  # R0: match ensure_service cooldown
                    )
                    return
            else:
                log.info("/v1/messages → model %s known but not active, AUTO_SWITCH=off",
                         target_model.name)
                elapsed = (time.monotonic() - req_start) * 1000
                pm.logger.log(RequestLog(
                    req_id=req_id, key_name=key_name, model=original_model,
                    status=503, error="model_not_active",
                    agent=self._agent_hit.agent if hasattr(self, "_agent_hit") else "",
                    ua=self._agent_hit.ua if hasattr(self, "_agent_hit") else "",
                    x_app=getattr(self, "_agent_hit", None) and self._agent_hit.x_app or "",
                    duration_ms=elapsed,
                ))
                pm.anomalies.record(AnomalyEvent(
                    category="config", severity="warning", model=target_model.name,
                    status_code=503,
                    message=f"Model {target_model.name} not active and AUTO_SWITCH=off",
                    possible_cause="模型在配置中但未启动，且 auto_switch 被禁用。手动 /switch 或启用 AUTO_SWITCH。",
                ))
                self._send_json(
                    {"error": f"Model {target_model.name} not active, auto-switch disabled",
                     "status": "not_active", "retry_after": 10},
                    503,
                    extra_headers={"Retry-After": "10"},
                )
                return

        # Step 2 (PR-D): Unified cloud routing via CloudDiscovery
        if requested_model:
            pm.ensure_cloud_discovered()
            local_model_names = {m.served_name for m in pm.mgr._models.values() if m.served_name}
            route = pm.cloud.resolve_route(requested_model, local_model_names)
            if route and route.startswith("cloud:"):
                provider_name = route.split(":", 1)[1]
                provider_cfg = pm.cloud.get_provider_config(provider_name)
                cloud_model = pm.cloud.resolve_cloud_model(provider_name, requested_model)
                if provider_cfg and cloud_model:
                    log.info("/v1/messages → CLOUD %s [%s] [model=%s]",
                             provider_name, "anthropic", requested_model)
                    result = dispatch_cloud_anthropic(
                        self, data, provider_cfg, cloud_model,
                        original_model=original_model,
                    )
                    pm.logger.log(RequestLog(
                        model=original_model or requested_model, status=result.status, route=f"cloud:{provider_name}",
                        key_name=key_name, req_id=req_id,
                        cloud_provider=provider_name,
                        agent=self._agent_hit.agent if hasattr(self, "_agent_hit") else "",
                        ua=self._agent_hit.ua if hasattr(self, "_agent_hit") else "",
                    x_app=getattr(self, "_agent_hit", None) and self._agent_hit.x_app or "",
                        tokens_in=result.usage.get("prompt_tokens", 0),
                        tokens_in_cached=result.usage.get("prompt_tokens_cached", 0),
                        tokens_out=result.usage.get("completion_tokens", 0),
                        ttft_ms=result.ttft_ms,
                        duration_ms=result.duration_ms,
                        error=result.error,
                    ))
                    return
                else:
                    log.warning("/v1/messages → cloud route matched but config missing: %s", route)

        # Step 3 (R8): Unknown model name — 404 + anomaly + RequestLog
        # (Former Step 6 fallback to first active LLM + Step 7 cloud fallback
        #  were removed — they silently routed unrecognized model names, in
        #  violation of the transparent-gateway architecture boundary.)
        elapsed = (time.monotonic() - req_start) * 1000
        log.warning("/v1/messages → rejecting unknown model: %s", requested_model)
        pm.logger.log(RequestLog(
            req_id=req_id, key_name=key_name, model=original_model,
            status=404, error="unknown_model",
            agent=self._agent_hit.agent if hasattr(self, "_agent_hit") else "",
            ua=self._agent_hit.ua if hasattr(self, "_agent_hit") else "",
                    x_app=getattr(self, "_agent_hit", None) and self._agent_hit.x_app or "",
            duration_ms=elapsed,
        ))
        pm.anomalies.record(AnomalyEvent(
            category="routing", severity="warning", model=requested_model,
            status_code=404,
            message=f"Unknown model '{requested_model}' — rejected: no match in local served_names or cloud_models",
            possible_cause="1. 客户端传了不存在的模型名；2. cloud_provider.yaml 缺少对应 model_id；"
                           "3. models.d/*.yaml 的 served_name 配置未覆盖此模型名",
        ))
        self._send_json({"error": f"Unknown model: {requested_model}"
                                  + (f" — {_explain}" if (_explain := pm.cloud.explain_unknown(requested_model or "")) else "")}, 404)

    def _forward_local(self, pm, data, auth_header, model_obj, original_model):
        """Forward request to a local model with rate limiting."""
        model_name = data.get("model", "")
        gate = pm.dual_gate.acquire(model_name, timeout=30)
        if not gate.ok:
            self._send_json(
                {"error": f"Rate limited: {gate.reason}", "status": "rate_limit"},
                429,
            )
            return

        # R7: 多副本端口选择 — 用 dataclasses.replace 生成请求局部副本，
        # 不再改写共享 model_obj.port（并发请求交错覆盖会串端口，且 finally
        # 恢复救不了已在途的请求）。model_obj 是 ModelConfig dataclass。
        _selected_port = None
        _replicas = getattr(model_obj, 'replicas', None)
        if isinstance(_replicas, (list, tuple)) and _replicas:
            _selected_port = pm.get_target_port(model_name)
            if _selected_port:
                model_obj = dataclasses.replace(model_obj, port=_selected_port)

        # MACFABRIC P1: 无原生 /v1/messages 的引擎走翻译桥（Anthropic→OpenAI）。
        if not getattr(model_obj, "anthropic_native", False):
            from inferfabric.proxy.anthropic_bridge import forward_anthropic_via_openai
            status = forward_anthropic_via_openai(
                self, pm, data, auth_header, model_obj, original_model
            )
        else:
            status = forwarder.forward_anthropic_local(
                self, pm, data, auth_header, model_obj, original_model
            )
        try:
            if status is not None:
                usage = getattr(self, '_usage', {}) or {}
                pm.logger.log(RequestLog(
                    req_id=getattr(self, '_req_id', ''),
                    key_name=getattr(self, '_key_name', 'anonymous'),
                    model=original_model or model_name,
                    status=200 if status == 200 else 502,
                    ttft_ms=getattr(self, '_ttft_ms', None),
                    route="local",
                    agent=self._agent_hit.agent if hasattr(self, "_agent_hit") else "",
                    ua=self._agent_hit.ua if hasattr(self, "_agent_hit") else "",
                    x_app=getattr(self, "_agent_hit", None) and self._agent_hit.x_app or "",
                    tokens_in=int(usage.get("prompt_tokens") or 0),
                    tokens_in_cached=int(usage.get("prompt_tokens_cached") or 0),
                    tokens_out=int(usage.get("completion_tokens") or 0),
                    duration_ms=(time.monotonic() - getattr(self, '_req_start', time.monotonic())) * 1000,
                ))
        finally:
            gate.release()
            if _selected_port:
                # 副本并发计数仍需释放；model_obj 现在是请求局部副本，
                # 无需恢复共享对象的 port（H2：不再改写共享状态）
                pm.release_port(model_obj.name, _selected_port)

    # ─── v1 Models ────────────────────────────────────────────────

    def _handle_v1_models(self, pm):
        """Forward /v1/models — merge local + cloud models."""
        active = list(pm.mgr.active_services)

        def _fetch_models(svc, port):
            try:
                conn = HTTPConnection("127.0.0.1", port, timeout=10)
                conn.request("GET", "/v1/models")
                resp = conn.getresponse()
                body = resp.read()
                if resp.status == 200:
                    data = json.loads(body)
                    return data.get("data", [])
                return []
            except Exception as e:
                log.warning("/v1/models fetch failed for %s (port %d): %s", svc, port, e)
                return []
            finally:
                try:
                    conn.close()
                except Exception:
                    pass

        # Local models from active vLLM services (skip ollama/embedding ports)
        all_models = []
        if active:
            model_ports = {}
            for svc in active:
                m = pm.mgr.get_model(svc)
                # Only query vLLM services (not llama_cpp embedding models)
                if m and m.port and m.type == "vllm":
                    model_ports[svc] = m.port
            if model_ports:
                with ThreadPoolExecutor(max_workers=len(model_ports)) as executor:
                    futures = {executor.submit(_fetch_models, svc, port): svc
                               for svc, port in model_ports.items()}
                    for fut in as_completed(futures):
                        all_models.extend(fut.result())
            # Add ollama/embedding models from config (they don't have /v1/models)
            for svc in active:
                m = pm.mgr.get_model(svc)
                if m and m.type != "vllm":
                    all_models.append({"id": m.served_name or m.name, "object": "model",
                                       "owned_by": "local", "type": m.type})
        else:
            # No active services — return configured model list
            for m in pm.mgr._models.values():
                if m.type != "ollama_daemon":
                    all_models.append({"id": m.served_name or m.name, "object": "model",
                                       "owned_by": "local", "type": m.type})

        # PR-D: Merge cloud models (with capabilities from v4.6.0)
        # #100: 双键注册表（短名 + provider/ 前缀）按 (provider, model_id)
        # 对象属性去重 —— 此前 `"/" in model_id` 整类跳过，上游 namespaced
        # id（kimi/k3.1-pro 等）短键与前缀键都含 / 被双双漏掉
        pm.ensure_cloud_discovered()
        seen_cloud = set()
        existing_ids = {m.get("id") for m in all_models}
        for cm in _dedup_cloud_registry(pm.cloud.cloud_models):
            sig = (cm.provider, cm.model_id)
            if sig in seen_cloud:
                continue
            seen_cloud.add(sig)
            # 仅对本地 id 让位（本地/云撞名不重复列）；跨 provider 短名
            # 碰撞（两个 glm-5）各自列出，owned_by 区分（#72 口径）
            if cm.model_id in existing_ids:
                continue
            all_models.append(cm.to_api_dict())

        # 逻辑模型池：启用且有可解析候选的池以逻辑名列出（Task 10）。
        # 不合并候选能力（无 capability union）— 池是路由目标，非能力聚合。
        pool_reg = getattr(pm, "pool_registry", None)
        if pool_reg is not None:
            snap = pool_reg.snapshot()
            existing_ids = {m.get("id") for m in all_models}
            for name, ps in snap.pools.items():
                logical = f"fabric-{name}"
                if (ps.pool.enabled and ps.candidates
                        and logical not in existing_ids):
                    all_models.append({"id": logical, "object": "model",
                                       "owned_by": "iff-pool"})

        # PR2: 显式调用别名 —— 仅列出当前可调用的（提供方启用且目标在注册表
        # 可解析）；与本地/云/池 id 撞名的别名不重复公布。停用或撤销后目标
        # 不可调用，别名即不宣称可用（spec §3 PR2）。
        existing_ids = {m.get("id") for m in all_models}
        # #70: 读侧快照 —— 别名写线程整体重绑，providers/aliases 迭代取
        # list() 防 dict-mutation-during-iteration（旧原地变异会 500）
        for pname, pcfg in list(pm.cloud.providers.items()):
            if not pcfg.enabled:
                continue
            for alias_name, mid in list(pcfg.aliases.items()):
                if alias_name in existing_ids:
                    continue
                if pm.cloud.resolve_cloud_model(pname, mid) is None:
                    continue
                all_models.append({"id": alias_name, "object": "model",
                                   "owned_by": "iff-alias"})
                existing_ids.add(alias_name)

        if all_models:
            self._send_json({"object": "list", "data": all_models})
        else:
            self._send_json({"error": "no upstream available"}, 503)

    # ─── vLLM Metrics ────────────────────────────────────────────

    def _handle_job_cancel(self, pm):
        """POST /admin/jobs/{job_id}/cancel — 协作式取消（mac prod 上游化）。"""
        from urllib.parse import urlparse
        path = urlparse(self.path).path
        job_id = path[len("/admin/jobs/"):-len("/cancel")]
        if not job_id:
            self._send_json({"error": "job_id required"}, 400)
            return
        payload, code = _JOB_REGISTRY.request_cancel(job_id)
        self._send_json(payload, code)

    def _handle_monitor_report(self, pm):
        """GET /api/monitor-report?window=1h|24h|7d|30d&scope=all|local|cloud
        （mac prod 上游化，2026-11-22）

        同快照报告：键分页全量扫描，短 TTL 单飞缓存；统计口径在
        monitor_report.py，此处只做参数解析与错误映射（不在 handler
        堆 SQL）。"""
        from urllib.parse import urlparse
        try:
            window, scope = parse_monitor_params(urlparse(self.path).query)
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
            return
        try:
            report = _MONITOR_REPORT_CACHE.get_or_build(
                pm.telemetry, window=window, until=time.time(), scope=scope,
                prices=getattr(pm.metrics, "price_config", None))
            self._send_json(report, 200)
        except Exception as e:
            log.error("/api/monitor-report failed: %s", e)
            self._send_json({"error": "monitor report unavailable"}, 500)

    def _handle_api_metrics(self, pm):
        """返回聚合指标 (G-2 MetricsAggregator)"""
        try:
            from urllib.parse import urlparse, parse_qs
            qs = parse_qs(urlparse(self.path).query)
            window = qs.get("window", ["24h"])[0]
            if window not in ("1h", "24h", "7d", "all"):
                window = "24h"
            data = pm.metrics.get_metrics(window, axis_models=_metrics_axis(pm))
            self._send_json(data, 200)
        except Exception as e:
            log.error("/api/metrics failed: %s", e)
            self._send_json({"error": "metrics unavailable"}, 500)

    def _handle_api_latency(self, pm):
        """GET /api/latency?window=minute|hour|day — 模型延迟趋势（时间分桶 × 逐模型分位）。"""
        from urllib.parse import urlparse, parse_qs
        try:
            qs = parse_qs(urlparse(self.path).query)
            window = qs.get("window", ["hour"])[0]
            if window not in ("minute", "hour", "day"):
                window = "hour"
            source_of = {name: src for name, src in _metrics_axis(pm)}
            data = _lat_series_cache[window].get_or_refresh(
                lambda: pm.metrics.get_latency_series(
                    window, bucket_ms=_LAT_BUCKET_MS[window], top_n=5,
                    percentiles=(0.50, 0.95), source_of=source_of))
            self._send_json(data, 200)
        except Exception as e:
            log.error("/api/latency failed: %s", e)
            self._send_json({"error": "latency series unavailable"}, 500)

    def _handle_api_power(self, pm):
        """GET /api/power?gran=hour|day|week|month — 功耗/电费分桶序列（v6.2）。

        每桶 {t, avg_w, kwh, cum_kwh, cum_yuan}；口径：GPU 板卡功耗、¥1/度。
        5min TTL 单飞缓存（采样 60s + 前端 5min 刷新，窗外无需秒级重算）。
        """
        from urllib.parse import urlparse, parse_qs
        try:
            qs = parse_qs(urlparse(self.path).query)
            gran = qs.get("gran", ["hour"])[0]
            if gran not in _POWER_CACHE_TTL_GRANS:
                gran = "hour"
            data = _power_series_cache[gran].get_or_refresh(
                lambda: pm.telemetry.get_power_series(gran))
            self._send_json(data, 200)
        except Exception as e:
            log.error("/api/power failed: %s", e)
            self._send_json({"error": "power series unavailable"}, 500)

    def _handle_api_device_power(self, pm):
        """GET /api/device_power?gran=hour|day|week|month — 当前聚合流序列。

        DeviceTelemetry T4：与 /api/power 同 shape，但只读 v011
        device_power_samples 的 aggregate 流（legacy 流留在 /api/power）。
        5min TTL 单飞缓存与 /api/power 相同。
        """
        from urllib.parse import urlparse, parse_qs
        try:
            qs = parse_qs(urlparse(self.path).query)
            gran = qs.get("gran", ["hour"])[0]
            if gran not in _POWER_CACHE_TTL_GRANS:
                gran = "hour"
            data = _device_power_series_cache[gran].get_or_refresh(
                lambda: pm.telemetry.get_device_power_series(gran))
            self._send_json(data, 200)
        except Exception as e:
            log.error("/api/device_power failed: %s", e)
            self._send_json({"error": "device power series unavailable"}, 500)

    def _handle_vllm_metrics(self, pm):
        from urllib.parse import urlparse, parse_qs
        qs = parse_qs(urlparse(self.path).query)
        try:
            port = int(qs.get("port", ["8000"])[0])
        except (ValueError, IndexError):
            self._send_json({"error": "invalid port"}, 400)
            return
        try:
            result, status = handle_vllm_metrics(f"port={port}")
        except RuntimeError as e:
            self._send_json({"error": str(e)}, 502)
            return
        self._send_json(result, status)

    def _handle_engine_metrics(self, pm):
        from urllib.parse import urlparse, parse_qs
        qs = parse_qs(urlparse(self.path).query)
        name = (qs.get("model") or [None])[0]
        if not name or name not in pm.mgr._models:
            self._send_json({"error": "unknown model"}, 404)
            return
        model = pm.mgr._models[name]
        try:
            adapter = get_adapter(model.type)
            result = adapter.fetch_engine_metrics(model)
            if result is None:
                self._send_json({"sleep_state": 0}, 200)
                return
            self._send_json(result, 200)
        except Exception as e:
            log.error("engine_metrics failed for %s: %s", name, e)
            self._send_json({"error": str(e)}, 502)

    def _tune_model(self, pm, name: str):
        """tune 处理器共用的模型查找（D1：磁盘为启动参数真相源）。

        长驻代理的内存注册表可能落后于别处（CLI/另一标签页）的 tune apply，
        所以每次 tune 请求前重读「YAML + 应用层」并同步内存注册表；
        重读失败（或测试桩无 models_dir）时回退内存注册表。
        """
        models_dir = getattr(pm.mgr, "models_dir", None)
        if models_dir:
            from inferfabric.config import load_models
            try:
                pm.mgr._models = load_models(models_dir)
            except Exception as e:
                log.warning("tune: 重读模型注册表失败（沿用内存）: %s", e)
        return pm.mgr._models.get(name)

    def _handle_tune_preview(self, pm):
        """GET /admin/tune/preview?model=X&preset=Y — 场景 diff 预览（不写盘）。"""
        from urllib.parse import urlparse, parse_qs
        from inferfabric import tune
        qs = parse_qs(urlparse(self.path).query)
        name = (qs.get("model") or [None])[0]
        preset = (qs.get("preset") or [None])[0]
        if not name or not preset:
            self._send_json({"error": "Missing model/preset"}, 400)
            return
        model = self._tune_model(pm, name)
        if model is None:
            self._send_json({"error": f"unknown model: {name}"}, 404)
            return
        try:
            self._send_json(tune.preview(model, preset), 200)
        except tune.TuneError as e:
            self._send_json({"error": str(e)}, 400)

    def _handle_tune_scenarios(self, pm):
        """GET /admin/tune/scenarios?model=X — 场景选择集 + 当前生效场景。

        D5：active 直读应用层文件（≡ 容器实际值），不读代理内存；
        choices = ["default"] + 已定义场景（default = 模型 YAML 当前值，永远存在）。
        """
        from urllib.parse import urlparse, parse_qs
        from inferfabric import tune
        qs = parse_qs(urlparse(self.path).query)
        name = (qs.get("model") or [None])[0]
        if not name:
            self._send_json({"error": "Missing model"}, 400)
            return
        model = self._tune_model(pm, name)
        if model is None:
            self._send_json({"error": f"unknown model: {name}"}, 404)
            return
        self._send_json({
            "model": name,
            "choices": tune.scenario_choices(model),
            "active": tune.current_active(name),
        }, 200)

    def _handle_tune(self, pm):
        """POST /admin/tune {model, preset, restart?} — 应用场景并重启（默认）。"""
        from inferfabric import tune
        data = self._read_body()
        if data is None:
            return
        name = data.get("model")
        preset = data.get("preset")
        if not name or not preset:
            self._send_json({"error": "Missing model/preset"}, 400)
            return
        model = self._tune_model(pm, name)
        if model is None:
            self._send_json({"error": f"unknown model: {name}"}, 404)
            return
        restart = data.get("restart", True)
        try:
            r = tune.apply(model, preset, dry=False, restart=restart, mgr=pm.mgr)
            ok = r["status"].startswith(("applied", "rolled")) or \
                r["status"] in ("already_default", "restarted")
            self._send_json(r, 200 if ok else 500)
        except tune.TuneError as e:
            self._send_json({"error": str(e)}, 400)

    # ── B1: /api/request_log window 模式（只读查询扩展） ──────────

    _REQ_LOG_WINDOWS = {"1h": 3600, "24h": 86400, "7d": 604800}
    _REQ_LOG_STATUS = ("all", "2xx", "4xx", "5xx")

    def _handle_request_log(self, pm):
        """返回最近请求日志 (D-1)；显式 window 参数进入过滤分页模式 (B1)。"""
        try:
            from urllib.parse import urlparse, parse_qs
            import time
            raw_q = urlparse(self.path).query
            qs = parse_qs(raw_q)
            # 显式 window 模式检测用原文（parse_qs 默认丢空白值，window=
            # 会静默落 legacy —— 修复轮裁决：空白模式选择器属显式调用，400）
            explicit_window = any(p.split("=", 1)[0] == "window"
                                  for p in raw_q.split("&") if p)
            if explicit_window or qs.get("window", [None])[0] is not None:
                self._handle_request_log_window(
                    pm, parse_qs(raw_q, keep_blank_values=True))
                return
            limit = min(int(qs.get("limit", ["50"])[0]), 500)
            since = float(qs.get("since", ["0"])[0])
            rows = pm.telemetry.query_request_log(since=since, limit=limit)
            logs = [self._base_log_row(r) for r in rows]
            self._send_json({"logs": logs, "count": len(logs)}, 200)
        except Exception as e:
            log.error("/api/request_log failed: %s", e)
            self._send_json({"error": "request log unavailable"}, 500)

    def _base_log_row(self, r):
        """日志行的既有白名单字段（旧模式与 window 模式共用，形状不变）。"""
        return {
            "timestamp": r["timestamp"],
            "model": r["model"],
            "status": r["status"],
            "tokens_in": r["tokens_in"],
            "tokens_in_cached": int(r.get("tokens_in_cached") or 0),
            "tokens_out": r["tokens_out"],
            "ttft_ms": round(r["ttft_ms"], 1) if r["ttft_ms"] else None,
            "duration_ms": round(r["duration_ms"], 1) if r["duration_ms"] else None,
            "route": r["route"],
            "key_name": r.get("key_name", ""),
            "error": r.get("error", ""),
            "agent": r.get("agent", ""),
            "ua": r.get("ua", ""),
        }

    def _handle_request_log_window(self, pm, qs):
        """GET /api/request_log?window=1h|24h|7d（B1）。

        过滤、分页、同快照计数；非法参数一律 400 且不回显原值；until
        缺省取服务端当前时刻，只接受有限且非未来值；空过滤参数视为
        未提供（空白 window 值本身属非法模式 → 400）。行仅新增安全
        req_id 与白名单池摘要（_safe_pool_projection），不透出全量
        metadata、错误原文（error 恒 None）、上游原文或凭证。
        """
        import math
        import time
        win = self._REQ_LOG_WINDOWS.get(qs.get("window", [""])[0])
        if win is None:
            return self._send_json({"error": "invalid window"}, 400)
        until_s = qs.get("until", [None])[0] or None
        if until_s is None:
            until = time.time()
        else:
            try:
                until = float(until_s)
            except ValueError:
                return self._send_json({"error": "invalid filter"}, 400)
            if not math.isfinite(until) or until > time.time():
                return self._send_json({"error": "invalid filter"}, 400)
        status = qs.get("status", [None])[0] or "all"
        if status not in self._REQ_LOG_STATUS:
            return self._send_json({"error": "invalid filter"}, 400)
        q = qs.get("q", [None])[0]
        if q is not None and len(q) > 64:
            return self._send_json({"error": "invalid filter"}, 400)
        try:
            limit = int(qs.get("limit", ["50"])[0])
            offset = int(qs.get("offset", ["0"])[0])
        except ValueError:
            return self._send_json({"error": "invalid filter"}, 400)
        # offset 上界 = SQLite int64（超界绑定 OverflowError → 500，修复轮收口）
        if not 1 <= limit <= 500 or not 0 <= offset <= 2 ** 63 - 1:
            return self._send_json({"error": "invalid filter"}, 400)
        res = pm.telemetry.query_request_log_window(
            since=until - win, until=until,
            model=qs.get("model", [None])[0] or None,
            agent=qs.get("agent", [None])[0] or None,
            status_class=None if status == "all" else status,
            q=q or None, limit=limit, offset=offset)
        logs = [{**self._base_log_row(r),
                 "error": None,   # 修复轮：错误原文（上游体/内部文案）不进响应
                 "req_id": r.get("req_id", ""),
                 "pool": self._safe_pool_projection(r.get("metadata"))}
                for r in res["logs"]]
        self._send_json({"logs": logs, "count": len(logs),
                         "total": res["total"],
                         "failed_total": res["failed_total"],
                         "until": until}, 200)

    @staticmethod
    def _parse_pool_route_kind(route):
        """pool:<name>/local:<model> → local；pool:<name>/cloud:<p>/<m> → cloud。"""
        if not isinstance(route, str) or not route.startswith("pool:"):
            return None
        if "/local:" in route:
            return "local"
        if "/cloud:" in route:
            return "cloud"
        return None

    def _safe_pool_projection(self, metadata):
        """metadata.pool_summary → 安全池摘要（接口契约 §B）。

        严格五键 {name, route_kind, target_port, retry_count, fallback_count}
        或 None。仅投影 v==1 且池名为非空、不含 '/' 的字符串（config 侧
        禁 '/'；读侧防御）。route_kind 取最后一次 admitted attempt 的
        route；无 admitted → None（不冒认）。retry/fallback 是独立计数
        （attempts 是数组不是次数）。当前 pool_summary 不记录端口：
        target_port 恒 None（展示「—」），不用当前配置反推历史。
        """
        s = metadata.get("pool_summary") if isinstance(metadata, dict) else None
        if not isinstance(s, dict) or s.get("v") != 1:
            return None
        name = s.get("pool")
        if not isinstance(name, str) or not name or "/" in name:
            return None
        # 修复轮硬化：attempts 必须是数组；admitted 必须是真布尔（truthy
        # 字符串/数字不冒认）；单行损坏（任意异常）→ 投影 None，整页可读
        route_kind = None
        attempts = s.get("attempts")
        if isinstance(attempts, list):
            for attempt in reversed(attempts):
                if isinstance(attempt, dict) and attempt.get("admitted") is True:
                    route_kind = self._parse_pool_route_kind(attempt.get("route"))
                    break

        def _count(v):
            return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None

        return {"name": name, "route_kind": route_kind, "target_port": None,
                "retry_count": _count(s.get("retry_count")),
                "fallback_count": _count(s.get("fallback_count"))}

    def _handle_anomalies(self, pm):
        """GET /api/anomalies — 返回异常事件 (R9)。"""
        try:
            from urllib.parse import urlparse, parse_qs
            qs = parse_qs(urlparse(self.path).query)
            since = float(qs.get("since", ["0"])[0])
            limit = min(int(qs.get("limit", ["100"])[0]), 500)
            category = qs.get("category", [None])[0]
            severity = qs.get("severity", [None])[0]
            events = pm.anomalies.query(since=since, limit=limit,
                                         category=category, severity=severity)
            self._send_json({
                "events": [{
                    "id": e.id,
                    "ts": e.ts,
                    "category": e.category,
                    "severity": e.severity,
                    "model": e.model,
                    "message": e.message,
                    "status_code": e.status_code,
                    "possible_cause": e.possible_cause,
                    "detail": e.detail,
                } for e in events],
                "count": len(events),
            })
        except Exception as e:
            log.error("/api/anomalies failed: %s", e)
            self._send_json({"error": "anomalies unavailable"}, 500)

    def _handle_metrics(self, pm):
        """GET /metrics — Prometheus 文本格式 (R6)。"""
        try:
            from inferfabric.proxy.metrics_exporter import generate_metrics
            text = generate_metrics(pm.telemetry, pm.anomalies)
            self._send_text(text, 200, content_type="text/plain; version=0.0.4; charset=utf-8")
        except Exception as e:
            log.error("/metrics failed: %s", e)
            self._send_text("metrics error", 500)

    def _send_text(self, text: str, status: int = 200, content_type: str = "text/plain; charset=utf-8"):
        """发送纯文本响应。"""
        body = text.encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _handle_token_stats(self, pm):
        """返回 token 用量统计 (v5.x: API endpoint for live polling)"""
        try:
            stats = pm.telemetry.token_collector._load_full_state()
            self._send_json(stats, 200)
        except Exception as e:
            log.error("/api/token-stats failed: %s", e)
            self._send_json({"error": "token stats unavailable"}, 500)

    def _handle_token_curve(self, pm):
        """GET /api/token-curve — 模型 Token 使用曲线 (v5.7)。

        统一单位语义（分钟/小时/天/周，月整体弃用；标签 = 分桶单位）：
          minute : 近 60min  → 12×5min  桶      （原 hour；桶宽 1min→5min）
          hour   : 近 24h    → 24×1h    桶      （原 day）
          day    : 近 30 天  → 30×1d    桶      （原 month；31→30）
          week   : 近 90 天  → 13×7d    周桶    （新增）
        墙钟对齐固定窗分桶（bucketing.wallclock_slots）：桶边界钉死整 5 分钟 /
        整点 / 本地零点 / 本地周一，不随 now 滚动——历史桶闭合后值固定，仅含 now
        的末桶随新请求增长（与功耗卡同口径；取代旧「相对年龄」划窗式）。
        Y 轴 = tokens_in + tokens_out 总和；dual-scope {local, cloud}。
        每桶 cost 字段（¥，4 位小数）：云端请求按价格表（¥/1M tokens，
        MetricsAggregator.price_config）逐请求累加，未配价模型计 0；本地桶恒 0。
        数据源 = 监控 TAB Token 双卡的「云端窗口累计费用」折线。
        """
        from urllib.parse import urlparse, parse_qs
        from inferfabric.bucketing import wallclock_slots, bucket_index, WALL

        try:
            qs = parse_qs(urlparse(self.path).query or "")
            g = (qs.get("granularity", ["hour"])[0]).lower()
            if g not in WALL:
                self._send_json({"error": f"invalid granularity: {g}"}, 400)
                return
            spec = WALL[g]
            now_ts = time.time()
            slots = wallclock_slots(g, now_ts)
            n = spec["n"]
            # SQL 窗口剪枝：只取窗口内的行（since = 末桶起点）。桶边界由 slots 决定，
            # 非此 since——since 仅收窄行集，不决定归属。
            since = int(slots[0][0])
            rows = pm.telemetry.query_request_log(since=since, limit=100000)

            # 价格表（¥/1M tokens）：云端桶 cost 字段数据源（启动时由
            # ProxyManager._load_price_config 注入 MetricsAggregator，只读视图
            # 见其 price_config property）。本地桶无价格，cost 恒 0。
            prices = pm.metrics.price_config

            # 每桶含 prompt/completion 拆分（供 Prompt/Completion 堆叠条图表用）；
            # tokens 保留（= prompt+completion，向后兼容已有消费者）；
            # cached = 缓存命中 token 数（供缓存命中率 = cached/prompt）；
            # t = 桶起点 epoch 秒（前端格式化 x 轴标签，取代裸下标 x）；
            # cost = 桶费用（¥）——云端请求按 (in/1M×价入 + out/1M×价出) 逐请求累加，
            # 云端卡「窗口累计费用」折线数据源；本地无价格恒 0（本地只花电费，
            # 电费在 功耗/电费 卡）
            def _empty():
                return [{"x": i, "t": int(slots[i][0]), "tokens": 0, "prompt": 0,
                         "completion": 0, "cached": 0, "requests": 0, "cost": 0.0}
                        for i in range(n)]
            local_b = _empty()
            cloud_b = _empty()

            for r in rows:
                ts = r.get("timestamp")
                if ts is None:
                    continue
                # 墙钟分桶：左闭右开 start<=ts<end。窗外（早于首桶起点）→ -1 丢弃。
                idx = bucket_index(slots, ts)
                if idx < 0:
                    continue
                try:
                    tokens_in = int(r.get("tokens_in") or 0)
                    tokens_out = int(r.get("tokens_out") or 0)
                    cached = int(r.get("tokens_in_cached") or 0)
                except (ValueError, TypeError):
                    continue
                tokens = tokens_in + tokens_out
                target = cloud_b if r.get("cloud_provider") else local_b
                target[idx]["tokens"] += tokens
                target[idx]["prompt"] += tokens_in
                target[idx]["completion"] += tokens_out
                target[idx]["cached"] += cached
                target[idx]["requests"] += 1
                # 云端计费：与 agent-stats 共用 cost_of_row 唯一计价入口（口径防漂移）
                if r.get("cloud_provider"):
                    target[idx]["cost"] += cost_of_row(prices, r)

            # cost 输出保留 4 位小数（与 metrics cost_yuan 同口径），避免浮点长尾
            for b in local_b + cloud_b:
                b["cost"] = round(b["cost"], 4)

            self._send_json({
                "granularity": g,
                "local": local_b,
                "cloud": cloud_b,
            }, 200)
        except Exception as e:
            log.error("/api/token-curve failed: %s", e)
            self._send_json({"error": "token curve unavailable"}, 500)

    def _handle_agent_stats(self, pm):
        """GET /api/agent-stats?granularity=minute|hour|day|week&scope=all|local|cloud

        客户端 Agent 用量分桶（v6.5）。数据源 = request_log（SQLite），
        费用经 cost_of_row 与 /api/token-curve 同口径。"""
        from urllib.parse import urlparse, parse_qs
        try:
            qs = parse_qs(urlparse(self.path).query or "")
            g = (qs.get("granularity", ["hour"])[0]).lower()
            if g not in AGENT_GRAN:
                self._send_json({"error": f"invalid granularity: {g}"}, 400)
                return
            scope = (qs.get("scope", ["all"])[0]).lower()
            if scope not in ("all", "local", "cloud"):
                self._send_json({"error": f"invalid scope: {scope}"}, 400)
                return
            spec = AGENT_GRAN[g]
            since = int(time.time() - spec["since"])
            rows = pm.telemetry.query_request_log(since=since, limit=100000)
            meta = {d.id: {"name": d.name, "color": d.color, "source": d.source}
                    for d in pm.agent_registry.all()}
            res = aggregate_agent_stats(rows, g, scope, pm.metrics.price_config, meta)
            res["granularity"] = g
            self._send_json(res, 200)
        except Exception as e:
            log.error("/api/agent-stats failed: %s", e)
            self._send_json({"error": "agent stats unavailable"}, 500)

    def _handle_agents(self, pm):
        """GET /api/agents — 已知 Agent 清单（dashboard 图例/管理）。"""
        self._send_json({"agents": [{
            "id": d.id, "name": d.name, "color": d.color, "source": d.source,
            "rules": [{"header": r.header, "value": r.value, "regex": r.regex,
                       "protocol": r.protocol} for r in d.rules],
        } for d in pm.agent_registry.all()]}, 200)

    def _handle_post_agents(self, pm):
        """POST /api/agents — 一键认领（admin-token 保护）。

        两种语义（body 有 parent_id 分流）：
          - 新建独立 Agent: {id, name, header, pattern, color}
          - 归入已有 Agent: {parent_id, header, pattern}  （子进程工具归属）
        """
        try:
            data = self._read_body()
            if not isinstance(data, dict):
                self._send_json({"error": "body required"}, 400)
                return
            if data.get("parent_id"):
                d = pm.agent_registry.add_alias(
                    str(data.get("parent_id")),
                    str(data.get("header") or "user-agent"),
                    str(data.get("pattern") or ""),
                )
            else:
                d = pm.agent_registry.add_from_ui(
                    str(data.get("id") or ""), str(data.get("name") or ""),
                    str(data.get("header") or "user-agent"),
                    str(data.get("pattern") or ""),
                    str(data.get("color") or "#94a3b8"),
                )
            # 认领后自动 reclassify：映射层变了，用新规则重新分类无 def 的历史行
            # （unknown + observed 残留；事实层 ua/x_app 不变）。
            # 必须在响应前完成——前端拿到 200 即刷新 agent-stats，若 reclassify
            # 在响应后异步进行，首次刷新会读到重分类前的旧状态，且被 5min TTL
            # 锁住，「识别」看起来不生效（2026-10-04 线上排查根因）。
            reclassified = 0
            try:
                known = {x.id for x in pm.agent_registry.all()}
                reclassified = pm.telemetry.reclassify_request_log(
                    pm.agent_registry.classify, known)
            except Exception as e:
                log.warning("post-claim reclassify failed (non-fatal): %s", e)
            self._send_json({"agent": {
                "id": d.id, "name": d.name, "color": d.color, "source": d.source,
            }, "reclassified": reclassified}, 200)
        except KeyError:
            self._send_json({"error": "agent id already exists"}, 409)
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
        except Exception as e:
            log.error("/api/agents POST failed: %s", e)
            self._send_json({"error": "claim failed"}, 500)

    def _handle_delete_agent(self, pm):
        """DELETE /api/agents?id=<id> — 管理模式删除（仅用户目录文件）。"""
        from urllib.parse import urlparse, parse_qs
        qs = parse_qs(urlparse(self.path).query)
        aid = (qs.get("id") or [""])[0]
        try:
            pm.agent_registry.remove(aid)
            self._send_json({"ok": True}, 200)
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
        except Exception as e:
            log.error("/api/agents DELETE failed: %s", e)
            self._send_json({"error": "delete failed"}, 500)

    def _handle_reclassify(self, pm):
        """POST /api/agents/reclassify — 认领后重新分类无 def 的历史行。

        事实层（ua/x_app）不变，用当前 registry 映射层重新 classify。
        处理 unknown 聚合桶 + observed 残留（agent id 无对应 def）。
        返回更新行数。认领后自动调用——unassigned 立即清空。
        """
        try:
            reg = pm.agent_registry
            known = {d.id for d in reg.all()}
            n = pm.telemetry.reclassify_request_log(reg.classify, known)
            self._send_json({"reclassified": n, "ok": True}, 200)
        except Exception as e:
            log.error("/api/agents/reclassify failed: %s", e)
            self._send_json({"error": "reclassify failed"}, 500)

    def _handle_snapshot(self, pm):
        """GET /api/snapshot — single consistent control-plane snapshot.

        Consolidates /status + /system + /models + /history + token stats +
        recent request logs + 24h metrics into ONE response so the dashboard
        polls a single endpoint (eliminates cross-panel state gaps).

        Change detection: response carries `etag` (content hash over ALL payload
        field groups, excluding volatile meta) and `rev` (first 8 chars). The
        dashboard sends the previous etag as `If-None-Match` and gets a cheap
        `304 Not Modified` when unchanged.

        C1: etag covers every field group (not just status+models), so any change
        (request_log / metrics / GPU temp) invalidates it and the dashboard
        refetches instead of freezing on a stale value.
        C2: the expensive collectors (mgr.status health probes + metrics 24h scan)
        are served from a per-process TTL single-flight cache (_ExpensiveCache);
        a matching If-None-Match with a fresh cache serves 304 without re-running
        them, and a slow health-probe burst cannot pile up across the 32-thread
        pool that chat forwarding shares.
        """
        now = time.time()

        # C2: 昂贵采集（status 健康探测 + metrics 24h 扫描）走 TTL 单飞缓存，
        # 窗口内复用 → 昂贵工作最多每 SNAPSHOT_EXP_TTL 秒跑一次。
        exp_cache = getattr(pm, "_snap_exp_cache", None)
        if exp_cache is None:
            exp_cache = _ExpensiveCache(ttl=float(getattr(pm, "_snap_exp_ttl", SNAPSHOT_EXP_TTL)))
            pm._snap_exp_cache = exp_cache
        exp = exp_cache.get_or_refresh(lambda: _compute_expensive(pm))
        # copy: the cached dict must not be mutated by the refill below
        status = dict(exp.get("status") or {})
        # F7: 在途切换指示的实时性 —— status 出自 15s 昂贵缓存，switch_target
        # 须每轮以 state 即时值覆盖（切换开始/结束最迟下一轮轮询可见）。
        try:
            status["switch_target"] = pm.mgr.state.get("switching_target") or None
        except Exception:
            pass
        metrics_24h = exp.get("metrics_24h") or {}

        # DeviceTelemetry T5: ONE cached reading (15s TTL, one probe per
        # expiry) feeds device + system + status.gpu_* — one timestamp
        # everywhere. Observation cache only; admission/control paths use
        # the raw provider.
        from inferfabric.platform.telemetry import (
            capabilities_to_dict, legacy_gpu_fields, snapshot_to_dict,
        )
        dev_tel = pm.telemetry.device_telemetry
        dev_snap = pm.telemetry.get_device_snapshot()
        device_env = {"snapshot": snapshot_to_dict(dev_snap),
                      "capabilities": capabilities_to_dict(dev_tel.capabilities())}
        legacy = legacy_gpu_fields(dev_snap)
        status.update({"gpu_used_mb": legacy["gpu_used_mb"],
                       "gpu_total_mb": legacy["gpu_total_mb"],
                       "gpu_util_pct": legacy["gpu_util_pct"]})

        # 便宜字段每次轮询都重取（保证 request_log / GPU 温度等实时性，C1）
        # 传原始 caps 对象 —— _system_info 内部做 dict 转换，传已转换的
        # dict 会二次转换崩溃（'dict' has no .memory）。
        system = self._system_info(dev_snap, dev_tel.capabilities())
        models = pm.mgr.list_models()
        try:
            history = pm.mgr.state.get_history(30)
        except Exception:
            history = []
        try:
            token_stats = pm.telemetry.token_collector._load_full_state()
        except Exception:
            token_stats = {}
        try:
            rows = pm.telemetry.query_request_log(since=int(now - 3600), limit=50)
            request_log = [
                {"timestamp": r["timestamp"], "model": r["model"], "status": r["status"],
                 "tokens_in": r["tokens_in"],
                 "tokens_in_cached": int(r.get("tokens_in_cached") or 0),
                 "tokens_out": r["tokens_out"],
                 "ttft_ms": round(r["ttft_ms"], 1) if r["ttft_ms"] else None,
                 "duration_ms": round(r["duration_ms"], 1) if r["duration_ms"] else None,
                 "route": r["route"], "key_name": r.get("key_name", ""), "error": r.get("error", ""),
                 "agent": r.get("agent", ""), "ua": r.get("ua", "")}
                for r in rows
            ]
        except Exception:
            request_log = []

        # R11b: 速率限制只读指示器 — 数据源 = DualGateLimiter.describe()
        # （pm 无 dual_gate 时 → None，前端回退静态标签「配置见 iff.yaml」）
        _dg = getattr(pm, 'dual_gate', None)
        # C1: etag 覆盖全部 payload 字段组（内容哈希，排除 ts/rev/etag）
        content = {
            "status": status, "system": system, "models": models,
            "device": device_env,
            "history": history, "token_stats": token_stats or {},
            "request_log": request_log, "metrics_24h": metrics_24h or {},
            "local_models": {"discovered": [], "configured": list(pm.mgr._models.keys()),
             "cache_enabled": getattr(pm, 'response_cache', None) is not None,
             "cache_stats": (getattr(pm, 'response_cache', None).stats()
                             if getattr(pm, 'response_cache', None) is not None else None),
             "auto_switch": {"enabled": bool(getattr(pm, 'auto_switch', True)),
                             "source": getattr(pm, '_auto_switch_source', 'default')},
             "rate_limit": (_dg.describe() if _dg is not None else None)},
        }
        etag_raw = _snapshot_etag(content)
        etag = f'"{etag_raw}"'

        payload = {"ts": now, "rev": etag_raw[:8], "etag": etag, **content}

        # C 期契约 §C2：200/304 均带采样年龄头（同一份 15s 缓存采样）；
        # 无可信时间戳 → 头省略，前端标「新鲜度未确认」。
        # F3: 年龄按发送时刻计算（handler 起点的 now 早于组装完成，
        # 组装耗时不得低估年龄）。
        sample_age = _device_sample_age(dev_snap, time.time())

        inm = self.headers.get("If-None-Match", "")
        if inm:
            parts = [p.strip() for p in inm.split(",")]
            if etag in parts or etag_raw in parts:
                self.send_response(304)
                self.send_header("ETag", etag)
                if sample_age is not None:
                    self.send_header("X-IFF-Device-Sample-Age", str(sample_age))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                return

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", etag)
        if sample_age is not None:
            self.send_header("X-IFF-Device-Sample-Age", str(sample_age))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self._safe_write(body)

    # ─── System Info ─────────────────────────────────────────────

    def _system_info(self, snapshot=None, capabilities=None):
        """System info; device values come from the shared telemetry snapshot.

        DeviceTelemetry T5: no GPU subprocess here — the snapshot is taken
        once by the caller (TelemetryHub 15s cache) and projected. Device
        fields are None when unavailable (never 0).
        """
        info = {"cpu_percent": None, "cpu_cores": os.cpu_count() or 1,
                "ram_total_gb": 0, "ram_used_gb": 0, "uptime_seconds": 0,
                "gpu_util_pct": None, "gpu_clock_mhz": None,
                "gpu_power_w": None, "gpu_temp_c": None}
        try:
            with open("/proc/meminfo") as f:
                mem = f.read()
            total_kb = int([l for l in mem.splitlines() if l.startswith("MemTotal")][0].split()[1])
            avail_kb = int([l for l in mem.splitlines() if l.startswith("MemAvailable")][0].split()[1])
            info["ram_total_gb"] = round(total_kb / 1024**2, 1)
            info["ram_used_gb"] = round((total_kb - avail_kb) / 1024**2, 1)
        except Exception:
            pass
        try:
            with open("/proc/loadavg") as f:
                load = float(f.read().split()[0])
        except Exception:
            try:
                load = float(os.getloadavg()[0])
            except Exception:
                load = None
        if load is not None and math.isfinite(load) and load >= 0:
            info["cpu_percent"] = round(load / info["cpu_cores"] * 100, 1)
        try:
            with open("/proc/uptime") as f:
                info["uptime_seconds"] = int(float(f.read().split()[0]))
        except Exception:
            pass
        if snapshot is not None:
            from inferfabric.platform.telemetry import (
                capabilities_to_dict, snapshot_to_dict,
            )
            # system.gpu_* = device utilization semantics (spec §14.2);
            # legacy VRAM occupancy lives in status.gpu_util_pct.
            info["gpu_util_pct"] = snapshot.utilization_pct
            info["gpu_clock_mhz"] = snapshot.clock_mhz
            info["gpu_power_w"] = snapshot.power_w
            info["gpu_temp_c"] = snapshot.temperature_c
            info["device"] = {"snapshot": snapshot_to_dict(snapshot)}
            if capabilities is not None:
                info["device"]["capabilities"] = capabilities_to_dict(capabilities)
        info["version"] = __version__
        return info

    def _handle_api_device_metrics(self, pm):
        """GET /api/device_metrics — platform-neutral device reading.

        {snapshot, capabilities}; snapshot carries timestamp + sources.
        JSON null = unavailable (never 0). Served from the hub's 15s
        observation cache — the same envelope /api/snapshot.device uses.
        """
        try:
            dev_tel = pm.telemetry.device_telemetry
            snap = pm.telemetry.get_device_snapshot()
            from inferfabric.platform.telemetry import (
                capabilities_to_dict, snapshot_to_dict,
            )
            self._send_json({
                "snapshot": snapshot_to_dict(snap),
                "capabilities": capabilities_to_dict(dev_tel.capabilities()),
            }, 200)
        except Exception as e:
            log.error("/api/device_metrics failed: %s", e)
            self._send_json({"error": "device metrics unavailable"}, 500)

    # ─── Control helpers ─────────────────────────────────────────

    def _read_body(self):
        return forwarder.read_body(self)

    def _send_json(self, data, status=200, extra_headers=None):
        forwarder.send_json(self, data, status, extra_headers=extra_headers)

    # ─── Admin Auth ─────────────────────────────────────────────

    def _check_admin(self) -> bool:
        """Control-plane gate for /admin routes (issue #47: 零凭证).

        Host/Origin 浏览器安全校验；Returns True if allowed, False if denied
        (403 sent)."""
        # Bracket IPv6 binds (review PR#15 N1): Host for "::1" is "[::1]:8999".
        expected = (f"[{PROXY_HOST}]:{PROXY_PORT}" if ":" in PROXY_HOST
                    else f"{PROXY_HOST}:{PROXY_PORT}")
        return _admin_gate(self, expected,
                           write=self.command not in ("GET", "HEAD", "OPTIONS"))

    def _handle_pack_catalog(self, pm):
        self._send_json(pack_handlers.get_pack_manager().catalog_payload())

    def _handle_pack_status(self, pm):
        self._send_json(pack_handlers.get_pack_manager().status_payload())

    def _handle_pack_policy_get(self, pm):
        code, payload = pack_handlers.get_pack_manager().policy_get()
        self._send_json(payload, code)

    def _handle_pack_policy_post(self, pm):
        data = self._read_body()
        code, payload = pack_handlers.get_pack_manager().policy_put(data or {})
        self._send_json(payload, code)

    # ─── Capability pack uninstall preview (F2) ──────────────────────
    def _handle_pack_uninstall_preview(self, pm):
        from urllib.parse import parse_qs
        qs = parse_qs(urlparse(self.path).query)
        pack_id = (qs.get("pack_id") or [""])[0]
        code, payload = pack_handlers.get_pack_manager().preview_uninstall(pack_id)
        self._send_json(payload, code)

    def _handle_pack_custom(self, pm):
        """POST /admin/packs/custom — user-extended capability pack
        (unified-architecture ruling 2026-11-16).

        body: {name, url, capability, sha256?}; validation chain runs in a
        background thread; progress/result surface through the existing
        /admin/packs/status state machine.
        """
        data = self._read_body()
        code, payload = pack_handlers.get_pack_manager().start_custom_install(
            data)
        self._send_json(payload, code)

    def _handle_pack_uninstall(self, pm):
        """Uninstall entry split: body with ``pack_id`` → capability pack
        state machine; otherwise legacy flow (user model / discovery artifact
        cleanup, kept as-is)."""
        data = self._read_body()
        if data and data.get("pack_id"):
            code, payload = pack_handlers.get_pack_manager().uninstall(
                str(data["pack_id"]), bool(data.get("confirmed")))
            self._send_json(payload, code)
            return
        self._handle_pack_uninstall_legacy(pm)

    def _handle_pack_uninstall_legacy(self, pm):
        """Legacy uninstall — end-to-end "containerized" cleanup:

        stop service → delete models.d/<name>.yaml → hot reload
        → model file cleanup (project models/ only; ~/models user data untouched)
        → engine unit refcount hitting zero removes the whole directory
        (isolated env torn down entirely, zero system residue)
        → pool linkage: purge local candidates referencing the model.
        """
        data = self._read_body()
        if data is None:
            return
        name = data.get("name", "")
        if not name:
            self._send_json({"error": "Missing name"}, 400)
            return
        model = pm.mgr._models.get(name)
        if model is None:
            self._send_json({"error": f"Unknown model: {name}"}, 404)
            return
        # Collect paths referenced by the model (engine unit + model files)
        engine_unit, owned_files = _collect_engine_refs(model)
        # Stop if running (shared/independent both go through stop_service)
        stopped = None
        if name in pm.mgr.active_services:
            stopped = pm.mgr.stop_service(name)
        yaml_path = getattr(model, "yaml_path", None)
        if not yaml_path or not Path(yaml_path).exists():
            self._send_json({"error": f"YAML not found: {yaml_path}"}, 404)
            return
        try:
            Path(yaml_path).unlink()
        except Exception as e:
            self._send_json({"error": f"Delete failed: {e}"}, 500)
            return
        # D1: next switch re-reads models.d; reload here so the list takes
        # effect immediately (must go through mgr.reload_models: syncs
        # _gpu_state/_lifecycle references)
        pm.mgr.reload_models()

        # Model file cleanup: only files under the project models/ dir
        removed_files = []
        repo_root = Path(__file__).resolve().parents[3]
        project_models = repo_root / "models"
        for f in owned_files:
            try:
                rp = f.resolve()
                if project_models == rp or project_models in rp.parents:
                    if rp.is_file():
                        rp.unlink()
                        removed_files.append(str(rp))
            except OSError:
                continue

        # Engine unit teardown: after reload, no remaining model references
        # engines/<unit>/ → remove the whole directory
        removed_engine = None
        if engine_unit is not None:
            still_used = False
            for m in pm.mgr._models.values():
                try:
                    u, _ = _collect_engine_refs(m)
                    if u == engine_unit:
                        still_used = True
                        break
                except Exception:
                    continue
            target = repo_root / "engines" / engine_unit
            if not still_used and target.is_dir() and target.parent.name == "engines" \
                    and target.parent.resolve() == (repo_root / "engines").resolve():
                import shutil
                shutil.rmtree(target, ignore_errors=True)
                removed_engine = str(target)

        # Pool linkage: purge local candidates referencing the model
        # (source module deleted → pools auto-sync). 失败不静默：响应带
        # pool_purge_error（7.11.3 strict 整份校验可拒绝，操作者需清理陈旧引用）
        purged, pool_rev = 0, None
        pool_purge_error = None
        try:
            purged, pool_rev = pm.pool_registry.purge_candidates(
                lambda c: c.get("kind") == "local" and c.get("model_name") == name)
        except Exception as e:
            log.warning("pool purge after uninstall %s failed: %s", name, e)
            pool_purge_error = str(e)

        log.info("Pack uninstalled: %s (stopped=%s, files=%d, engine=%s, pool_purged=%d)",
                 name, bool(stopped), len(removed_files), removed_engine, purged)
        self._send_json({"status": "uninstalled", "model": name,
                         "stopped": bool(stopped),
                         "removed_model_files": removed_files,
                         "removed_engine_dir": removed_engine,
                         "pool_candidates_purged": purged,
                         "pool_purge_error": pool_purge_error})

    def _handle_pack_download(self, pm):
        """POST /admin/packs/download {name, url, filename, model_type_label?}

        One-click pack install (legacy path):
        1. models.d/<name>.yaml exists → already_configured
        2. model file already at <repo>/models/<filename> → skip download
        3. otherwise background streaming download (.part → atomic rename),
           GET /admin/packs/download-status for progress; auto install_model
           on completion (writes YAML only, does not start).
        """
        import threading as _threading
        import urllib.request as _ureq
        data = self._read_body()
        name = ((data or {}).get("name") or "").strip()
        url = ((data or {}).get("url") or "").strip()
        filename = ((data or {}).get("filename") or "").strip()
        label = ((data or {}).get("model_type_label") or "").strip()
        engine = ((data or {}).get("engine") or "").strip()   # "whisper" → build engine first
        if not name or not url or not filename:
            self._send_json({"error": "name/url/filename required"}, 400)
            return
        if "/" in filename or ".." in filename:
            self._send_json({"error": "invalid filename"}, 400)
            return
        if not self._validate_cloud_test_url(url, pm)[0] and not url.startswith("https://"):
            self._send_json({"error": "invalid url"}, 400)
            return
        if name in pm.mgr._models:
            self._send_json({"status": "already_configured", "model": name})
            return
        dest_dir = Path(self._pack_models_dir(pm))
        dest = dest_dir / filename
        if engine != "whisper" and dest.exists() and dest.stat().st_size > 0:
            result = pm.mgr.install_model(name, "llama_cpp", model_type_label=label)
            self._send_json(result)
            return
        if _pack_download_state(name).get("status") == "downloading":
            self._send_json({"status": "already_downloading", "model": name})
            return
        dest_dir.mkdir(parents=True, exist_ok=True)

        def _worker():
            _pack_download_state(name).update(status="downloading", downloaded=0, total=0,
                                              error="", started=time.time())
            try:
                # ── Engine stage (ASR end-to-end): in-project whisper-server build (Metal) ──
                if engine == "whisper":
                    st = _pack_download_state(name)
                    st.update(status="building", detail="检查引擎…", error="")
                    ok, msg = _ensure_whisper_engine(st)
                    if not ok:
                        st.update(status="error", error=f"引擎构建失败: {msg[:300]}")
                        return
                    if not dest.exists() or dest.stat().st_size == 0:
                        st.update(status="downloading", detail="下载模型…")
                        req = _ureq.Request(url, headers={"User-Agent": "InferFabric/1.0"})
                        with _ureq.urlopen(req, timeout=60) as resp:
                            total = int(resp.headers.get("Content-Length") or 0)
                            st["total"] = total
                            tmp = dest.with_suffix(".part")
                            done = 0
                            with open(tmp, "wb") as f:
                                while True:
                                    chunk = resp.read(1024 * 1024)
                                    if not chunk:
                                        break
                                    f.write(chunk)
                                    done += len(chunk)
                                    st["downloaded"] = done
                            tmp.rename(dest)
                    st.update(status="installing", detail="写配置…")
                    result = _install_whisper_pack(pm, name, dest)
                    st["status"] = ("installed" if result.get("status") in
                                    ("installed", "already_configured") else "error")
                    st["error"] = result.get("message", "")
                    log.info("ASR pack install %s: %s", name, result)
                    return
                req = _ureq.Request(url, headers={"User-Agent": "InferFabric/1.0"})
                with _ureq.urlopen(req, timeout=60) as resp:
                    total = int(resp.headers.get("Content-Length") or 0)
                    _pack_download_state(name)["total"] = total
                    tmp = dest.with_suffix(".part")
                    done = 0
                    with open(tmp, "wb") as f:
                        while True:
                            chunk = resp.read(1024 * 1024)
                            if not chunk:
                                break
                            f.write(chunk)
                            done += len(chunk)
                            _pack_download_state(name)["downloaded"] = done
                    tmp.rename(dest)
                _pack_download_state(name)["status"] = "installing"
                result = pm.mgr.install_model(name, "llama_cpp", model_type_label=label)
                _pack_download_state(name)["status"] = (
                    "installed" if result.get("status") in ("installed", "already_configured")
                    else "error")
                _pack_download_state(name)["error"] = result.get("message", "")
                log.info("Pack download+install %s: %s", name, result)
            except Exception as e:
                log.error("Pack download %s failed: %s", name, e)
                _pack_download_state(name).update(status="error", error=str(e)[:300])
                dest.with_suffix(".part").unlink(missing_ok=True)

        _threading.Thread(target=_worker, daemon=True, name=f"pack-dl-{name}").start()
        self._send_json({"status": "download_started", "model": name})

    def _pack_models_dir(self, pm) -> str:
        models_dir = Path(pm.mgr.models_dir)
        try:
            return str(models_dir.parents[1] / "models")
        except IndexError:
            return str(Path.home() / "models")

    def _handle_pack_install(self, pm):
        """Install entry split (spec §6.1 ruling):

        - body with ``pack_id`` → capability pack transaction (Catalog-only,
          URL/hash provided by the backend)
        - otherwise legacy flow: local discovery artifact writes models.d YAML
          (user-imported model path, kept as-is)
        """
        data = self._read_body()
        if data and data.get("pack_id"):
            # 终审 F6：可选设备域（安装事务持久化为所有权段；YAML 不可提权）
            gpu_devices = data.get("gpu_devices")
            code, payload = pack_handlers.get_pack_manager().start_install(
                str(data["pack_id"]),
                gpu_devices=str(gpu_devices) if gpu_devices is not None
                else None)
            self._send_json(payload, code)
            return
        name = ((data or {}).get("name") or "").strip()
        model_type = ((data or {}).get("type") or "llama_cpp").strip()
        if not name:
            self._send_json({"error": "Missing name"}, 400)
            return
        result = pm.mgr.install_model(name, model_type)
        code = 200 if result.get("status") in ("installed", "already_configured") else 400
        self._send_json(result, code)

    # ── App 设置页鉴权开关（/admin/security/*，F9-T2；thin handlers 包装
    #    上游 KeyStore，语义与 fork security.js 消费契约一致） ──────────

    def _handle_security_status(self, pm):
        """GET /admin/security/status — App 设置页鉴权开关状态 + 密钥清单（无明文）。"""
        auth = pm.auth
        if isinstance(auth, SecurityAuth):
            policy = auth.store.get_policy()
            enforced = policy == "all" or auth.legacy.enabled
            # issue #48：吊销即硬删 — 列表只含有效 key（无 revoked 字段）
            keys = [{"id": k.get("id"), "name": k.get("name"),
                     "created_at": k.get("created_at")}
                    for k in auth.store.list_keys()]
            self._send_json({"active": True, "policy": policy, "enforced": enforced,
                             "key_count": len(keys),
                             "password_set": password_set(auth.store),
                             "keys": keys})
        else:
            self._send_json({"active": False, "policy": None, "enforced": auth.enabled,
                             "key_count": 0, "password_set": False, "keys": []})

    def _handle_security_create_key(self, pm):
        """POST /admin/security/keys {name?} — 新建 API key（明文仅本次回显一次）。"""
        data = self._read_body() or {}
        name = (data.get("name") or "inferfabric-app").strip()[:64] or "inferfabric-app"
        auth = pm.auth
        if not isinstance(auth, SecurityAuth):
            self._send_json({"error": "鉴权未启用 — 先开启 API Key 鉴权"}, 400)
            return
        try:
            entry, token = auth.store.create_key(name, None, None)
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
            return
        except sqlite3.IntegrityError:
            # 同名冲突（UNIQUE(name) 含已吊销行）：400 让用户改名，而非
            # 落入 do_POST 的吞异常路径（连接无响应关闭，浏览器侧表现为挂起）
            self._send_json({"error": f"同名 key 已存在（含已吊销）— 请换一个名称：{name}"}, 400)
            return
        log.info("API key created via app settings: name=%s id=%s", name, entry.get("id"))
        # no-store：明文 key 仅本次回显，绝不进共享缓存（M2-T2）
        self._send_json({"status": "ok", "key": token, "name": name,
                         "note": "明文仅本次返回 — 请立即复制保存"},
                        extra_headers={"Cache-Control": "no-store"})

    def _handle_security_revoke_key(self, pm):
        """POST /admin/security/keys/revoke {id} — 撤销指定 key。"""
        data = self._read_body() or {}
        kid = data.get("id")
        auth = pm.auth
        if not isinstance(auth, SecurityAuth):
            self._send_json({"error": "鉴权未启用"}, 400)
            return
        if not isinstance(kid, str) or not kid:
            self._send_json({"error": "id (string) required"}, 400)
            return
        try:
            auth.store.revoke_key(kid)
        except KeyError:
            self._send_json({"error": f"key {kid} 不存在"}, 404)
            return
        log.info("API key revoked via app settings: id=%s", kid)
        self._send_json({"status": "ok"})

    def _handle_security_enable(self, pm):
        """POST /admin/security/enable {enforce: bool, key_name?: str}

        App 设置页一键鉴权：
        - enforce=true：security.db/marker 缺失时按启动同源路径初始化并热替换
          pm.auth / pm.security_admin（与 proxy_manager 构造一致）；policy → 'all'
          （全部客户端请求需带 key）；无任何 key 时自动生成首个（明文 token
          仅本次响应返回一次，库内只存摘要）。
        - enforce=false：policy → 'off'（迁移宽限语义，不删除已建 key）。
        """
        data = self._read_body()
        if data is None:
            return
        enforce = bool(data.get("enforce"))
        key_name = (data.get("key_name") or "inferfabric-app").strip()[:64]
        try:
            if enforce:
                if not isinstance(pm.auth, SecurityAuth):
                    # build_auth 内部 KeyStore(path) 不带 provision — 首次启用时
                    # DB 尚不存在会直接 [Errno 2]；与启动同源：DB 缺失先按
                    # provision=True 建库（iff keys init 语义）。
                    # 标记（security.enabled）不在此预写：build_auth 成功路径
                    # 自行落标记 — 预写会在 build_auth 抛异常时残留，重启后
                    # 状态页误报 active（#18 评审 N3）。
                    db_path = IFF_DATA_DIR / "security.db"
                    if not (db_path.exists() or db_path.is_symlink()):
                        from inferfabric.security.key_store import KeyStore
                        KeyStore(db_path, provision=True)
                    pm.auth = build_auth(IFF_DATA_DIR)
                    if not isinstance(pm.auth, SecurityAuth):
                        self._send_json({"error": "security init failed"}, 500)
                        return
                    from inferfabric.security.admin import SecurityAdmin
                    configured = os.environ.get("IFF_CONSOLE_ORIGINS", "")
                    origins = ([o.strip() for o in configured.split(",") if o.strip()]
                               if configured else
                               [f"http://127.0.0.1:{PROXY_PORT}",
                                f"http://localhost:{PROXY_PORT}"])
                    pm.security_admin = SecurityAdmin(pm.auth.store, origins=origins)
                    log.info("Security store initialized from app settings toggle")
                pm.auth.store.set_policy("all")
                token = None
                if not pm.auth.store.list_keys():
                    entry, token = pm.auth.store.create_key(key_name, None, None)
                    log.info("API key created from app settings: name=%s", key_name)
                # no-store：本响应可能携带一次性明文 key（M2-T2）
                self._send_json({"status": "ok", "policy": "all", "enforced": True,
                                 "key": token,
                                 "note": None if token else "已有密钥 — 在 /admin/keys 列表管理（明文不再回显）"},
                                extra_headers={"Cache-Control": "no-store"})
            else:
                if isinstance(pm.auth, SecurityAuth):
                    pm.auth.store.set_policy("off")
                    self._send_json({"status": "ok", "policy": "off", "enforced": False},
                                    extra_headers={"Cache-Control": "no-store"})
                else:
                    self._send_json({"status": "ok", "policy": None, "enforced": False,
                                     "note": "鉴权从未启用"},
                                    extra_headers={"Cache-Control": "no-store"})
        except (OSError, ValueError, sqlite3.Error) as e:
            log.error("security enable failed: %s", e)
            self._send_json({"error": f"security toggle failed: {e}"}, 500)

    def _handle_security_console_password(self, pm):
        """POST /admin/security/console-password {new_password} — 首次网页设密。

        设置保护 API Key 敏感操作（PR4 reveal 等）的控制台口令。
        Issue #47（零门槛工作台）：不再校验管理员凭证 — 本机页面可直接设密；
        Host/Origin 浏览器安全校验由 _check_admin 路由包装承担。

        失败路径次序（fresh-context 评审 2026-11-25；#47 后无 401 分支）：
        - 400 体非 JSON 对象 / 口令 <12B → 任何落盘之前；
        - 400 origins 与启动同源校验不过（非回环需显式 HTTPS）→ 任何落盘之前；
        - SecurityAdmin 先于口令落库构建（其失败仅留一个空 provision 库，可重试）；
        - 热接保留在役 legacy manager（enforced 态 + ConfigReloader 身份不变，
          build_auth 自落 security.enabled 标记）；
        - 口令条件写入（expect='unset'）：竞态下后写不得静默覆盖（rowcount=0
          → 409）。已设口令 → 409；不置 policy、不建 key — 鉴权开关
          （/admin/security/enable）仍是用户主动的独立动作。
        """
        data = self._read_body()
        if data is None:
            return   # read_body 已回复（413 / JSON 语法 400）
        if not isinstance(data, dict):
            self._send_json({"error": "请求体需为 JSON 对象"}, 400)
            return
        new_password = data.get("new_password")
        was_active = isinstance(pm.auth, SecurityAuth)
        db_path = IFF_DATA_DIR / "security.db"
        try:
            # 口令合法性先于任何落盘：拒绝的设密不创建 store
            _password_bytes(new_password)
            # origins 与启动同源校验（含 [::1] 默认与非回环 HTTPS 强制）
            origins = console_origins()
            store = pm.auth.store if was_active else KeyStore(db_path, provision=True)
            if password_set(store):
                self._send_json({"error": "控制台口令已设置 — 更改请在设置页走会话改密，"
                                          "或本机运行 \"iff keys set-password\""
                                          "（保留全部 API key）"}, 409)
                return
            from inferfabric.security.admin import SecurityAdmin
            security_admin = SecurityAdmin(store, origins=origins)
            if not was_active:
                # 与启动同源热接；build_auth 自落 security.enabled 标记。
                # 保留在役 legacy manager：enforced 态不被静默降级，且
                # ConfigReloader 持有的旧对象 reload 后仍作用于在役 facade。
                auth = build_auth(IFF_DATA_DIR)
                if not isinstance(auth, SecurityAuth):
                    self._send_json({"error": "security init failed"}, 500)
                    return
                pm.security_admin = security_admin
                pm.auth = SecurityAuth(pm.auth, auth.store)
                log.info("Security store initialized from app settings console-password")
            else:
                pm.security_admin = security_admin
            # 条件写入：竞态下后写不得静默覆盖（review I6）
            if not set_password(store, new_password, expect="unset"):
                self._send_json({"error": "控制台口令已被并发设置 — 请刷新设置页后重试"}, 409)
                return
            self._send_json({"status": "ok", "provisioned": not was_active},
                            extra_headers={"Cache-Control": "no-store"})
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
        except (OSError, sqlite3.Error) as e:
            log.error("console password set failed: %s", e)
            self._send_json({"error": f"security store unavailable: {e}"}, 503)

    def _handle_switch(self, pm):
        data = self._read_body()
        if data is None:
            return
        target = data.get("model") or data.get("profile")
        if not target:
            self._send_json({"error": "Missing model"}, 400)
            return

        # Gate: respect switching_target (idle is always allowed as escape hatch)
        switching = pm.mgr.state.get("switching_target") or ""
        if switching and switching != target and target != "idle":
            self._send_json(
                {"status": "error", "message": "GPU switch in progress (%s)" % switching},
                409,
            )
            return

        if target == "idle":
            for svc in list(pm.mgr.active_services):
                pm.mgr.state.record_manual_stop(svc)
        elif target != "idle":
            pm.mgr.state.clear_manual_stop(target)
        result = pm.mgr.switch(target)
        pm.mgr.state.set("switching_target", "")
        self._send_json(result)

    def _handle_stop(self, pm):
        data = self._read_body()
        if data is None:
            return
        target = data.get("model")
        if not target:
            self._send_json({"error": "Missing model"}, 400)
            return
        result = pm.mgr.stop_service(target)
        if result.get("status") in ("stopped", "already_stopped"):
            pm.mgr.state.record_manual_stop(target)
            self._send_json(result, 200)
        else:
            # genuine error（未运行/未知模型/锁占用/GPU 未释放等）——4xx，
            # 前端 doModelAction 显示 message。注：exclusive 模型经 stop_service
            # 转走 _switch_to_idle，成功返回 stopped → 200（不再走此分支）。
            self._send_json(result, 400)

    def _handle_reset(self, pm):
        for svc in list(pm.mgr.active_services):
            pm.mgr.state.record_manual_stop(svc)
        pm.mgr.force_reset()
        self._send_json({"status": "reset", "gpu_mode": GPUMode.IDLE})

    def _handle_sleep(self, pm):
        data = self._read_body()
        if data is None:
            return
        target = data.get("model")
        if not target:
            self._send_json({"error": "Missing model"}, 400)
            return
        result = pm.mgr.sleep_model(target)
        self._send_json(result)

    def _handle_wake(self, pm):
        data = self._read_body()
        if data is None:
            return
        target = data.get("model")
        if not target:
            self._send_json({"error": "Missing model"}, 400)
            return
        result = pm.mgr.wake_model(target)
        self._send_json(result)

    def _handle_reconcile(self, pm):
        result = pm.mgr.reconcile()
        self._send_json(result)

    def _handle_reload_config(self, pm):
        """POST /reload-config — 热加载 models.d/*.yaml 并刷新 dashboard 缓存。"""
        if hasattr(pm, 'config_reloader') and pm.config_reloader:
            # 池重载已并入 reload_all（依赖域 models/auth/cloud 之后执行，
            # 评审 #20）；失败域如实回报（B2）
            failed = pm.config_reloader.reload_all() or []
            body = {"status": "reloaded"}
            if failed:
                body["failed"] = failed
            self._send_json(body)
        else:
            # Fallback: direct reload if ConfigReloader not available
            pm.mgr.reload_models()
            # 池重载在依赖（models）之后（评审 #20）
            pool_reload_note = None
            if hasattr(pm, 'pool_registry') and pm.pool_registry is not None:
                try:
                    pm.pool_registry.reload_from_disk()
                except Exception as e:
                    pool_reload_note = f"model_pools reload failed: {e}"
            try:
                from inferfabric.dashboard import invalidate_cache
                invalidate_cache()
            except Exception:
                pass
            body = {"status": "reloaded"}
            if pool_reload_note:
                body.setdefault("failed", []).append(pool_reload_note)
            self._send_json(body)

    def _handle_deploy(self, pm):
        data = self._read_body()
        if data is None:
            return
        name = data.get("name")
        model_type = data.get("type", "vllm")
        if not name:
            self._send_json({"error": "Missing name"}, 400)
            return
        result = pm.mgr.auto_deploy(name, model_type)
        # already_configured means YAML exists; still attempt switch
        if result.get("status") == "already_configured":
            result = pm.mgr.switch(name)
        self._send_json(result)

    def _handle_pull(self, pm):
        data = self._read_body()
        if data is None:
            return
        name = data.get("name")
        framework = data.get("framework", "")
        if not name:
            self._send_json({"error": "Missing name"}, 400)
            return
        result = pm.mgr.pull_model(name, framework)
        self._send_json(result)

    def _handle_set_autostart(self, pm):
        """POST /admin/models/set-autostart {name, enabled} — 改 models.d YAML
        autostart 字段 + 热重载（F9/T3，fork 移植）。

        行级编辑保持 YAML 可读性（注释/键序不动）；autostart 缺失时插到
        首个顶级 name: 之后。评审 PR#19 修复：B1 原子写（读-改-写持全局锁
        + 同目录 tmp 0600 + safe_load 写前验证 + os.replace——上游
        load_models 无 per-file 容错，原地截断重写遇重启/断电损坏单文件
        即全网关崩溃循环）；N1 enabled 严格 bool（缺 key/"false" 字符串
        一律 400）；N2 写前验证 flag 落位（无可插 name: 行时不再静默
        no-op 报 ok）；N3 响应带 reload 状态。"""
        data = self._read_body() or {}
        name = (data.get("name") or "").strip()
        if not name or not isinstance(data.get("enabled"), bool):
            self._send_json({"error": "name (str) and enabled (bool) are required"}, 400)
            return
        enabled = data["enabled"]
        model = pm.mgr._models.get(name)
        if model is None:
            self._send_json({"error": "Unknown model: " + name}, 404)
            return
        yaml_path = getattr(model, "yaml_path", None)
        if not yaml_path or not Path(yaml_path).exists():
            self._send_json({"error": "YAML not found: " + str(yaml_path)}, 404)
            return
        flag_line = "autostart: " + ("true" if enabled else "false")
        try:
            # B1：读-改-写全程持锁，防并发 set-autostart 交错丢更新
            with _AUTOSTART_YAML_LOCK:
                text = Path(yaml_path).read_text()
                lines = text.split("\n")
                replaced = False
                out = []
                for ln in lines:
                    if ln.startswith("autostart:"):
                        out.append(flag_line)
                        replaced = True
                    else:
                        out.append(ln)
                if not replaced:
                    for i, ln in enumerate(out):
                        if ln.startswith("name:"):
                            out.insert(i + 1, flag_line)
                            break
                new_text = "\n".join(out)
                # 写前验证：新全文可解析 + N2 flag 确实落位。验证失败时
                # 原文件分毫未动——不存在"验证前已损坏"窗口。
                parsed = yaml.safe_load(new_text)
                if not isinstance(parsed, dict) or parsed.get("autostart") is not enabled:
                    self._send_json(
                        {"error": "YAML update verification failed (autostart flag not landed)"}, 500)
                    return
                # 同目录 tmp（0600）+ os.replace 原子落盘；异常时清 tmp
                fd, tmp = tempfile.mkstemp(
                    dir=str(Path(yaml_path).parent),
                    prefix=".autostart-", suffix=".yaml.tmp")
                try:
                    os.fchmod(fd, 0o600)
                    with os.fdopen(fd, "w") as f:
                        f.write(new_text)
                    os.replace(tmp, yaml_path)
                except BaseException:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
                    raise
        except Exception as e:
            self._send_json({"error": "YAML update failed: " + str(e)}, 500)
            return
        # N3：热重载结果进响应——config_reloader（连带 dashboard 缓存
        # 失效）优先，裸 fake pm（单测）回落 mgr 直调。
        reload_status = "skipped"
        reloader = getattr(pm, "config_reloader", None)
        if reloader is not None:
            try:
                reloader.reload_models()
                reload_status = "ok"
            except Exception as e:
                reload_status = "failed: " + str(e)
        elif hasattr(pm.mgr, "reload_models"):
            try:
                pm.mgr.reload_models()
                reload_status = "ok"
            except Exception as e:
                reload_status = "failed: " + str(e)
        log.info("Autostart %s -> %s (reload: %s)", name, enabled, reload_status)
        self._send_json({"status": "ok", "model": name, "autostart": enabled,
                         "reload": reload_status})

    def _handle_cache_toggle(self, pm):
        """POST /admin/cache/toggle — 切换响应缓存开关。"""
        from inferfabric.proxy.response_cache import ResponseCache
        enabled = getattr(pm, 'response_cache', None) is not None
        if enabled:
            pm.response_cache = None
        else:
            pm.response_cache = ResponseCache(maxsize=getattr(pm, '_runtime_config', {}).get("cache", {}).get("max_entries", 500))
        new_state = pm.response_cache is not None
        log.info("Cache toggled: %s → %s", enabled, new_state)
        self._send_json({"cache_enabled": new_state})

    def _handle_auto_switch_toggle(self, pm):
        """POST /admin/auto-switch/toggle — 切换自动切换（立即生效，无需重启 proxy）。

        返回 { auto_switch, source, env_locked, hint }：
          source: env | file | default — 启动时 auto_switch 的取值来源
          env_locked: 显式 env EDGE_AUTO_SWITCH 存在时为 True，此时 UI 写入
            只作用于当前进程，重启后回到 env 值（hint 非 null）。
        """
        result = pm.set_auto_switch(not pm.auto_switch)
        log.info("Auto switch toggled → %s (source=%s)", result["auto_switch"], result["source"])
        self._send_json(result)

    def _handle_gpu_clear(self, pm):
        """POST /admin/gpu-clear — 清理 GPU CUDA 状态（修复显存碎片）。"""
        try:
            result = pm.mgr._proc.clear_gpu_cuda_state(gpu_index=0, force=True)
            self._send_json({
                "status": result.get("status", "unknown"),
                "before_mb": result.get("before_mb"),
                "after_mb": result.get("after_mb"),
                "method": result.get("method"),
            })
        except Exception as e:
            log.error("gpu-clear failed: %s", e)
            self._send_json({"status": "error", "message": str(e)}, 500)

    # ─── Admin: Cloud Provider Management (PR-D) ─────────────────

    def _handle_cloud_reload(self, pm):
        """POST /admin/cloud/reload — 热加载 cloud_provider.yaml。"""
        # 无参 reload() 回退实例构造路径（proxy_manager:110 传入的同一
        # cloud_provider.yaml）—— 此前硬编码 IFF_DATA_DIR，非默认路径构造
        # 的实例会重载错文件，单测也会读到真实生产配置（#100 修复中发现）
        pm.cloud.reload()
        models = pm.cloud.discover_all()
        pm._cloud_discovered = True
        # Restart polling after reload (reload stops the old polling thread)
        pm.cloud.start_polling()
        # #118：热加载后同步计费价格表 —— 手编 YAML 改价走此入口，
        # 不刷新则 /api/metrics 按旧价计到重启
        pm.refresh_metrics_prices()
        # #123：重编译池快照 —— provider 变更（手编 YAML 增删）立即反映
        # 到路由；否则运行中的快照仍选中已删 provider 的候选（401/429 →
        # 503）。三态：False=文件损坏保留旧快照，None=无变化，均不阻断
        pool_registry = getattr(pm, "pool_registry", None)
        if pool_registry is not None:
            try:
                pool_registry.reload_from_disk()
            except Exception as e:
                log.warning("pool snapshot recompile after cloud reload "
                            "failed: %s", e)
        # 双键注册表按 (provider, model_id) 去重计数（#100："/" 过滤整类
        # 漏计 namespaced id，如 kimi/k3.1-pro）
        unique = len(_dedup_cloud_registry(models))
        self._send_json({
            "status": "reloaded",
            "providers": len(pm.cloud.providers),
            "cloud_models": unique,
        })

    def _handle_cloud_discover(self, pm):
        """POST /admin/cloud/discover — 手动触发模型发现。"""
        models = pm.cloud.discover_all()
        pm._cloud_discovered = True
        # #118：发现重建注册表后同步计费价格表（手动刷新入口）
        pm.refresh_metrics_prices()
        # 注册表是双键（短名 + provider/ 前缀）——按 (provider, model_id)
        # 对象属性去重：既防双键计数膨胀，也不再整类漏计含 / 的
        # namespaced id（#100，原 `"/" not in k` 过滤）
        unique = _dedup_cloud_registry(models)
        self._send_json({
            "status": "discovered",
            "cloud_models": len(unique),
            "models": [
                {
                    "id": m.model_id,
                    "provider": m.provider,
                    "openai": m.openai_available,
                    "anthropic": m.anthropic_available,
                    "anthropic_access": m.anthropic_access,
                    "discovered_at": m.discovered_at,
                }
                for m in unique
            ],
        })

    def _validate_cloud_test_url(self, url: str, pm) -> tuple:
        """Validate a cloud provider test URL (v6.6 relaxed policy).

        Returns (is_valid: bool, reason: str, resolved_ips: list[str]).
        The resolved_ips list is returned on success so the caller can
        connect directly to the verified IP (TOCTOU mitigation — prevents
        DNS rebinding between validation and connection).

        Policy (admin-only endpoint; the whole point is to validate a
        provider BEFORE it is registered, so no registry whitelist):
          - scheme must be http or https (http for intranet relay stations)
          - host must be an IP literal or resolve via DNS
          - cloud metadata address 169.254.169.254 is still rejected
          - private / LAN / loopback targets are ALLOWED (intranet relay
            scenario) and logged — the endpoint is localhost/admin-gated,
            so an attacker with dashboard access can already operate this box.
        """
        try:
            parsed = urlparse(url)
        except Exception:
            return False, "invalid URL", []

        if parsed.scheme not in ("http", "https"):
            return False, "only http/https URLs are allowed", []

        hostname = parsed.hostname
        if not hostname:
            return False, "missing hostname in URL", []

        _METADATA_IP = "169.254.169.254"

        def _ip_kind(ip_str: str) -> str:
            """'metadata' | 'ok'."""
            try:
                ip = ipaddress.ip_address(ip_str)
            except ValueError:
                return "ok"
            check_ip = ip.ipv4_mapped if ip.version == 6 and ip.ipv4_mapped else ip
            if check_ip == ipaddress.ip_address(_METADATA_IP):
                return "metadata"
            return "ok"

        # IP literal host (intranet relay: http://192.168.x.x:3000/v1) — no DNS
        try:
            ipaddress.ip_address(hostname)
            if _ip_kind(hostname) == "metadata":
                return False, "cloud metadata address not allowed", []
            log.warning("Cloud test → IP literal %s (admin-initiated)", hostname)
            return True, "ok (ip literal)", [hostname]
        except ValueError:
            pass

        safe_ips = []
        try:
            resolved = socket.getaddrinfo(hostname, None)
            for family, _type, _proto, _canonname, sockaddr in resolved:
                ip_str = sockaddr[0]
                if _ip_kind(ip_str) == "metadata":
                    continue
                try:
                    ip = ipaddress.ip_address(ip_str)
                    check_ip = ip.ipv4_mapped if ip.version == 6 and ip.ipv4_mapped else ip
                    if check_ip.is_private or check_ip.is_loopback or check_ip.is_link_local:
                        log.warning(
                            "Cloud test → private/LAN address %s (%s) — "
                            "admin-initiated intranet relay test", hostname, ip_str)
                except ValueError:
                    pass
                safe_ips.append(ip_str)
        except socket.gaierror:
            return False, f"DNS resolution failed for {hostname}", []

        if not safe_ips:
            return False, "no valid IPs resolved", []

        if parsed.scheme == "http":
            log.warning("Cloud test → plain http endpoint %s (intranet relay)", url)

        return True, "ok", safe_ips

    def _make_pinned_conn(self, host: str, port: int, resolved_ip: str,
                          use_tls: bool, timeout: int = 15):
        """Build an HTTP connection to a verified IP (TOCTOU mitigation).

        TCP-connects to resolved_ip, optionally wraps TLS with
        server_hostname=host (SNI + cert validation). Tests patch this
        factory to inject canned connections.
        """
        import http.client
        conn = http.client.HTTPConnection(resolved_ip, port, timeout=timeout)
        conn.connect()
        if use_tls:
            import ssl
            ctx = ssl.create_default_context()
            sock = ctx.wrap_socket(conn.sock, server_hostname=host)
            conn.sock = sock
        conn._http_vsn_str = 'HTTP/1.1'
        return conn

    def _probe_cloud_endpoint(self, base_url: str, api_key: str, protocol: str,
                              probe_model: str, resolved_ip: str,
                              probe_timeout: int = 15) -> dict:
        """Probe one provider base URL; classify the result.

        Returns {"status", "protocol", "url", "http_status", "model_count",
        "message"} where status is one of:
        ok | ok_no_listing | rate_limited | auth_failed | model_unavailable | error

        - probe_model set  -> real 1-token completion (strongest signal)
        - otherwise        -> GET {base}/models listing
        Anthropic bases accept both "https://host/.../v1" and bare-base forms.
        """
        parsed = urlparse(base_url)
        scheme = parsed.scheme or "https"
        host = parsed.hostname or ""
        port = parsed.port or (443 if scheme == "https" else 80)
        use_tls = scheme == "https"
        base = base_url.rstrip("/")

        if protocol == "anthropic":
            if base.endswith("/v1"):
                list_paths = [base + "/models"]
                msg_paths = [base + "/messages"]
            else:
                list_paths = [base + "/v1/models", base + "/models"]
                msg_paths = [base + "/v1/messages", base + "/messages"]
        else:
            list_paths = [base + "/models"]
            msg_paths = [base + "/chat/completions"]

        def _auth_headers() -> dict:
            h = {"Content-Type": "application/json"}
            h["Host"] = host if not parsed.port else f"{host}:{parsed.port}"
            if protocol == "anthropic":
                # 空 key = 公开端点裸测：不发空 x-api-key（§3.3-A）；协议头恒发
                if api_key:
                    h["x-api-key"] = api_key
                h["anthropic-version"] = "2023-06-01"
            elif api_key:
                h["Authorization"] = f"Bearer {api_key}"
            return h

        def _read_body(resp, limit=2000) -> str:
            try:
                return resp.read(limit).decode("utf-8", "replace")
            except Exception:
                return ""

        def _detail_from(raw: str) -> str:
            """Short human-readable error detail from an upstream error body."""
            if not raw:
                return ""
            try:
                obj = json.loads(raw)
                err = obj.get("error") if isinstance(obj, dict) else None
                if isinstance(err, dict) and err.get("message"):
                    return str(err["message"])[:160]
                if isinstance(err, str):
                    return err[:160]
                if isinstance(obj, dict) and obj.get("detail"):
                    return str(obj["detail"])[:160]
            except Exception:
                pass
            return raw[:160].strip()

        paths = msg_paths if probe_model else list_paths
        last = {"status": "error", "http_status": 0, "model_count": 0, "message": "no response"}
        for path_url in paths:
            path = path_url[len(base):] or "/"
            try:
                conn = self._make_pinned_conn(host, port, resolved_ip, use_tls,
                                              timeout=probe_timeout)
            except Exception as e:
                return {"status": "error", "protocol": protocol, "url": base_url,
                        "http_status": 0, "model_count": 0,
                        "message": f"connect failed: {e}"}
            try:
                if probe_model:
                    body = json.dumps({"model": probe_model, "max_tokens": 1,
                                       "messages": [{"role": "user", "content": "ping"}]})
                    conn.request("POST", path, body=body, headers=_auth_headers())
                    resp = conn.getresponse()
                    raw = _read_body(resp)
                    code = resp.status
                    if 200 <= code < 300:
                        last = {"status": "ok", "http_status": code, "model_count": 1,
                                "message": f"探测模型 '{probe_model}' 可用（真实生成 1 token 验证）"}
                    elif code in (401, 403):
                        detail = _detail_from(raw)
                        # §3.4：百炼 key 正常、模型不在套餐也回 403（detail 含 not_supported）
                        # → 归为 model_unavailable（连接与鉴权正常，仅该模型不可用）
                        unsupported = bool(re.search(
                            r'not.?supported|unsupported.?model|model.?(not|un)?found',
                            detail, re.IGNORECASE))
                        if code == 403 and unsupported:
                            last = {"status": "model_unavailable", "http_status": code, "model_count": 0,
                                    "message": f"探测模型 '{probe_model}' 不在套餐 (HTTP {code}): {detail or '上游未返回详情'}"}
                        else:
                            last = {"status": "auth_failed", "http_status": code, "model_count": 0,
                                    "message": f"鉴权失败 (HTTP {code}): {detail or 'API Key 无效或无权限'}"}
                    else:
                        last = {"status": "model_unavailable", "http_status": code, "model_count": 0,
                                "message": f"模型 '{probe_model}' 不可用 (HTTP {code}): {_detail_from(raw) or '上游未返回详情'}"}
                else:
                    conn.request("GET", path, headers=_auth_headers())
                    resp = conn.getresponse()
                    raw = _read_body(resp)
                    code = resp.status
                    if 200 <= code < 300:
                        try:
                            mc = len((json.loads(raw) or {}).get("data", []))
                        except Exception:
                            mc = -1
                        last = {"status": "ok", "http_status": code, "model_count": mc,
                                "message": "连接正常" + (f"，上游列出 {mc} 个模型" if mc >= 0 else "")}
                    elif code in (401, 403):
                        last = {"status": "auth_failed", "http_status": code, "model_count": 0,
                                "message": f"鉴权失败 (HTTP {code}): {_detail_from(raw) or 'API Key 无效或无权限'}"}
                    elif code == 429:
                        last = {"status": "rate_limited", "http_status": code, "model_count": 0,
                                "message": f"可达但限流 (HTTP 429): {_detail_from(raw) or '上游未返回详情'}"}
                    else:
                        # 404 on /models: reachable but no listing (e.g. Baidu
                        # qianfan) — connection OK, model list unknown.
                        last = {"status": "ok_no_listing", "http_status": code, "model_count": 0,
                                "message": f"可达但无模型列表 (HTTP {code}) — 可填探测模型进一步验证"}
                if last["status"] != "error":
                    return {"status": last["status"], "protocol": protocol, "url": base_url,
                            "http_status": last["http_status"], "model_count": last["model_count"],
                            "message": last["message"]}
            except Exception as e:
                last = {"status": "error", "http_status": 0, "model_count": 0,
                        "message": f"request failed: {e}"}
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
        return {"status": last["status"], "protocol": protocol, "url": base_url,
                "http_status": last.get("http_status", 0), "model_count": 0,
                "message": last.get("message", "no response")}

    #: probe 结果中视为『通过』的状态（UI 添加门禁用）
    CLOUD_TEST_PASS_STATUSES = ("ok", "ok_no_listing", "rate_limited")

    def _handle_cloud_test(self, pm):
        """POST /admin/cloud/test — 探测单个 provider base URL（允许未注册）。

        body: {url: base_url, api_key, protocol: openai|anthropic, probe_model?}
        返回 {status, protocol, url, http_status, model_count, message, pass}
        """
        data = self._read_body()
        if not data:
            self._send_json({"error": "No body"}, 400)
            return
        base_url = data.get("url", "")
        api_key = data.get("api_key", "")
        protocol = data.get("protocol", "openai")
        probe_model = (data.get("probe_model") or "").strip()
        if not base_url:
            self._send_json({"error": "Missing url"}, 400)
            return
        if protocol not in ("openai", "anthropic"):
            self._send_json({"error": "Invalid protocol"}, 400)
            return

        valid, reason, safe_ips = self._validate_cloud_test_url(base_url, pm)
        if not valid:
            log.warning("Cloud test URL rejected: %s — reason: %s", base_url, reason)
            self._send_json({"error": f"URL check failed: {reason}"}, 400)
            return

        resolved_ip = safe_ips[0]
        result = self._probe_cloud_endpoint(base_url, api_key, protocol, probe_model, resolved_ip)
        result["pass"] = result["status"] in self.CLOUD_TEST_PASS_STATUSES
        self._send_json(result)

    def _handle_cloud_provider_test(self, pm):
        """POST /admin/cloud/provider-test — 用已存 key 测试已注册 provider 的全部 base。

        body: {provider, probe_model?}
        返回 {provider, key_set, results: [...], ok: bool}
        """
        data = self._read_body()
        name = ((data or {}).get("provider") or "").strip()
        probe_model = ((data or {}).get("probe_model") or "").strip()
        if not name:
            self._send_json({"error": "Missing provider"}, 400)
            return
        cfg = pm.cloud.providers.get(name)
        if cfg is None:
            self._send_json({"error": f"Provider '{name}' not found"}, 404)
            return

        key_set = bool(cfg.api_key)
        targets = []
        if cfg.openai_base:
            targets.append(("openai", cfg.openai_base))
        if cfg.anthropic_base:
            targets.append(("anthropic", cfg.anthropic_base))
        if not targets:
            self._send_json({"provider": name, "key_set": key_set, "results": [],
                             "ok": False, "message": "该 Provider 未配置任何 Base URL"}, 400)
            return

        results = []
        for protocol, base_url in targets:
            try:
                valid, reason, safe_ips = self._validate_cloud_test_url(base_url, pm)
                if not valid:
                    results.append({"status": "error", "protocol": protocol, "url": base_url,
                                    "http_status": 0, "model_count": 0,
                                    "message": f"URL check failed: {reason}"})
                    continue
                results.append(self._probe_cloud_endpoint(
                    base_url, cfg.api_key, protocol, probe_model, safe_ips[0]))
            except Exception as e:
                results.append({"status": "error", "protocol": protocol, "url": base_url,
                                "http_status": 0, "model_count": 0, "message": str(e)})
        for r in results:
            r["pass"] = r["status"] in self.CLOUD_TEST_PASS_STATUSES
        ok = all(r["pass"] for r in results)
        self._send_json({"provider": name, "key_set": key_set, "results": results, "ok": ok})

    def _handle_cloud_provider_impact(self, pm):
        """GET /admin/cloud/provider-impact?name= — 停用/关闭提供方的影响预览。

        返回 {name, models: [{model_id, pools: [...]}], routable_count}：
        models 按 provider 归并池引用（编辑前端在关闭/换址前展示受影响面）。
        """
        from urllib.parse import parse_qs
        qs = parse_qs(urlparse(self.path).query)
        name = (qs.get("name") or [""])[0].strip()
        if pm.cloud.providers.get(name) is None:
            self._send_json({"error": "provider_not_found"}, status=404)
            return
        pools_by_model = {}
        for pool_name, ps in pm.pool_registry.snapshot().pools.items():
            for rc in ps.candidates:
                cand = rc.candidate
                if cand.kind == "cloud" and cand.provider == name:
                    pools_by_model.setdefault(cand.model_id, set()).add(pool_name)
        # #100：provider 内 id 去重口径（#72 routable_entries）—— 原
        # `"/" not in k` 过滤把 namespaced id（kimi/k3.1-pro）整类漏计，
        # 该 provider 影响预览恒报 0
        routable = len(pm.cloud.routable_entries(name))
        self._send_json({
            "name": name,
            "models": [{"model_id": mid, "pools": sorted(pools)}
                       for mid, pools in sorted(pools_by_model.items())],
            "routable_count": routable,
        })

    def _handle_cloud_provider_update(self, pm):
        """POST /admin/cloud/provider-update — 原地编辑（指纹 CAS + 凭证门禁）。

        body: {name, expected_config_fingerprint, display_name?, timeout?,
               discovery_enabled?, discovery_interval?, include_pattern?,
               openai_base?, anthropic_base?, api_key?, key_action?, probe_model?}
        缺省 = 不改。key_action: keep（默认）｜replace（需 api_key 非空）｜none（置空）。
        门禁：换域 + keep → 400 destination_key_unconfirmed（旧 Key 绝不自动发往
        新域）；外部托管 Key 不可覆盖（external_key_managed）；api_key 或任一 base
        变更 → 对每个仍配置 base 且 provider 启用的协议，用拟应用值发 1-token 真
        实生成探针（公共 /models 200 不算鉴权通过；探针超时 60s）；任一失败 →
        400 probe_failed，零写入。放行后 save_config() 成功才写 secrets.env 并
        覆盖 env 注入残留（受管优先，出站值真实变化）。
        失败语义：404 未知提供方；409 指纹冲突（带当前指纹供刷新重试）；
        500 落盘失败（内存以编辑前快照回滚，env 同步还原）。
        """
        body = self._read_body() or {}
        name = body.get("name") or ""
        # ── CAS 对磁盘现算指纹（终审 C3）：缓存在两次 load/save 之间对外部
        # 手改全盲。缓存≠磁盘先 reload 拉入外部修改，再以磁盘值判定 ——
        # 绝不以旧内存视图覆盖磁盘上的新设置（spec §2）。
        disk_fp = pm.cloud.disk_fingerprint()
        if pm.cloud.config_fingerprint() != disk_fp:
            pm.cloud.reload()
        if (body.get("expected_config_fingerprint") or "") != disk_fp:
            self._send_json({"error": "config_conflict",
                             "config_fingerprint": disk_fp}, status=409)
            return
        cfg = pm.cloud.providers.get(name)
        if cfg is None:
            self._send_json({"error": "provider_not_found"}, status=404)
            return

        # ── 凭证/端点意图解析 ─────────────────────────────────────
        key_action = (body.get("key_action") or "keep").strip()
        new_api_key = (body.get("api_key") or "").strip()
        if key_action not in ("keep", "replace", "none"):
            self._send_json({"error": "invalid_key_action"}, status=400)
            return
        if key_action == "replace" and not new_api_key:
            self._send_json({"error": "api_key_required",
                             "detail": "key_action=replace 需要 api_key 非空"}, status=400)
            return
        if new_api_key and key_action != "replace":
            self._send_json({"error": "api_key_required",
                             "detail": "api_key 仅可随 key_action=replace 提交"}, status=400)
            return

        # ── 字段校验前置（终审 I2）：类型错误 400 字段级，不落进 apply 的
        # 500 save_failed 兜底；布尔只收 JSON 布尔，拒字符串/数字 ──
        new_timeout = new_interval = None
        if body.get("timeout") is not None:
            try:
                new_timeout = int(body["timeout"])
            except (TypeError, ValueError):
                self._send_json({"error": "invalid_field", "field": "timeout",
                                 "detail": "timeout 须为整数（秒）"}, status=400)
                return
        if body.get("discovery_interval") is not None:
            try:
                new_interval = int(body["discovery_interval"])
            except (TypeError, ValueError):
                self._send_json({"error": "invalid_field", "field": "discovery_interval",
                                 "detail": "discovery_interval 须为整数（秒）"}, status=400)
                return
        for _flag in ("enabled", "discovery_enabled"):
            if body.get(_flag) is not None and not isinstance(body[_flag], bool):
                self._send_json({"error": "invalid_field", "field": _flag,
                                 "detail": f"{_flag} 须为布尔值"}, status=400)
                return

        def _dest(url: str):
            u = urlparse(url or "")
            scheme = u.scheme or "https"
            return (scheme, (u.hostname or "").lower(),
                    u.port or (443 if scheme == "https" else 80))

        new_openai = str(body["openai_base"]).strip() \
            if body.get("openai_base") is not None else (cfg.openai_base or "")
        new_anthropic = str(body["anthropic_base"]).strip() \
            if body.get("anthropic_base") is not None else (cfg.anthropic_base or "")
        changed_dests = []
        changed_bases = []
        for proto, old_b, new_b in (("openai", cfg.openai_base, new_openai),
                                    ("anthropic", cfg.anthropic_base, new_anthropic)):
            if new_b and new_b != (old_b or ""):
                # I1: 任意 base 变化（含仅路径）都须探针 —— 打错路径不该静默上线
                changed_bases.append(proto)
            if new_b and _dest(new_b) != _dest(old_b):
                changed_dests.append(proto)

        if changed_dests and key_action == "keep":
            # 旧 Key 绝不自动发往新域 — 换域须显式 replace 或显式 none
            self._send_json({"error": "destination_key_unconfirmed",
                             "protocols": changed_dests,
                             "detail": "更换端点须显式确认凭证：key_action=replace（新 Key）或 none（无凭证）"},
                            status=400)
            return

        if key_action == "replace" and cfg.key_env_var \
                and not pm.cloud.secrets.has(cfg.key_env_var) \
                and os.environ.get(cfg.key_env_var):
            # 外部环境托管的凭证不可在管理面覆盖：env 外部值会在下轮注入覆盖，
            # 覆写只会造成「看似成功、重启回滚」的半套状态
            self._send_json({"error": "external_key_managed",
                             "detail": "该 Key 由外部环境变量托管，请在环境中更换"}, status=400)
            return

        # ── 探针门禁（零变更不联网；改动先探测后落盘）─────────────
        cred_changed = key_action == "replace" or (key_action == "none" and bool(cfg.api_key))
        # C2: 门禁看拟应用 enabled —— 停用提供方「启用+换Key」同样必须探针；
        # 当前已启用（即使本次请求同时停用）仍探，验证通过的新值留档待复用
        proposed_enabled = bool(body["enabled"]) if body.get("enabled") is not None \
            else cfg.enabled
        probe_active = proposed_enabled or cfg.enabled
        if (cred_changed or changed_bases) and probe_active:
            probe_model = (body.get("probe_model") or "").strip() \
                or (cfg.enabled_models[0] if cfg.enabled_models else "")
            if not probe_model:
                self._send_json({"error": "probe_target_missing",
                                 "detail": "请传 probe_model，或先为该提供方启用至少一个模型"},
                                status=400)
                return
            cur_key = cfg.api_key
            if cur_key.startswith("${") and cur_key.endswith("}"):
                cur_key = os.environ.get(cur_key[2:-1], "")
            for proto in ("openai", "anthropic"):
                new_b = new_openai if proto == "openai" else new_anthropic
                if not new_b:
                    continue  # 未配置该协议 → 不探
                key_for_probe = new_api_key if key_action == "replace" \
                    else ("" if key_action == "none" else cur_key)
                valid, reason, safe_ips = self._validate_cloud_test_url(new_b, pm)
                if not valid:
                    self._send_json({"error": "probe_failed", "protocol": proto,
                                     "detail": f"URL check failed: {reason}"}, status=400)
                    return
                r = self._probe_cloud_endpoint(new_b, key_for_probe, proto,
                                               probe_model, safe_ips[0], probe_timeout=60)
                # 放行证据 = 真实 1-token 生成（ok）或已验证鉴权（403+模型不在套餐）
                passed = r.get("status") == "ok" or (
                    r.get("status") == "model_unavailable" and r.get("http_status") == 403)
                if not passed:
                    self._send_json({"error": "probe_failed", "protocol": proto,
                                     "detail": r.get("message", ""),
                                     "probe_status": r.get("status")}, status=400)
                    return

        # ── 应用（全部通过才落盘；save 成功才写 secrets/env）──────
        backup = copy.deepcopy(cfg)
        touched_env = {}
        env_var = cfg.key_env_var or pm.cloud._env_key_for_provider(name)
        try:
            if body.get("display_name") is not None:
                cfg.display_name = str(body["display_name"])
            if body.get("timeout") is not None:
                cfg.timeout = new_timeout
            if body.get("discovery_enabled") is not None:
                cfg.discovery_enabled = body["discovery_enabled"]
            if body.get("discovery_interval") is not None:
                cfg.discovery_interval = new_interval
            if body.get("include_pattern") is not None:
                cfg.include_pattern = str(body["include_pattern"])
            if body.get("openai_base") is not None:
                cfg.openai_base = str(body["openai_base"]).strip()
            if body.get("anthropic_base") is not None:
                cfg.anthropic_base = str(body["anthropic_base"]).strip()
            enabled_changed = False
            if body.get("enabled") is not None:
                new_enabled = bool(body["enabled"])
                enabled_changed = new_enabled != cfg.enabled
                cfg.enabled = new_enabled
            if key_action == "replace":
                cfg.api_key = f"${{{env_var}}}"   # YAML 只存引用，明文只进 secrets.env
                cfg.key_env_var = env_var
            elif key_action == "none":
                cfg.api_key = ""
            pm.cloud.save_config()
            if key_action == "replace":
                # env 覆盖 setdefault 注入残留（受管优先）— 否则「改了文件」
                # 不等于「出站换了 Key」
                pm.cloud.secrets.write(env_var, new_api_key)
                touched_env[env_var] = os.environ.get(env_var)
                os.environ[env_var] = new_api_key
                # 内存=已解析明文（与 POST add 路径契约一致，验收发现：
                # 引用字面量会让 forward 发出 Bearer ${VAR}）
                cfg.api_key = new_api_key
            if enabled_changed:
                # 停用/启用即时生效（不触探针）：reload 按 7.9.1 严格重建
                # floor —— disabled provider 的注册表条目即时撤销；重新启用
                # 即时恢复 specs ∪ 白名单。旧发现任务不复活停用项目（spec §2）。
                # 终审 C1：reload 必须在 env 覆盖之后 —— 重建对象经 ${VAR}
                # 文本展开取 env，先 reload 会把旧 Key 展开进 live 内存，
                # 而明文只写到被 reload 抛弃的旧对象上。
                pm.cloud.reload()
        except Exception as e:
            pm.cloud.providers[name] = backup  # 内存回滚（磁盘未动）
            for var, old in touched_env.items():
                if old is None:
                    os.environ.pop(var, None)
                else:
                    os.environ[var] = old
            self._send_json({"error": "save_failed", "detail": str(e)}, status=500)
            return
        self._send_json({"status": "updated",
                         "config_fingerprint": pm.cloud.config_fingerprint()})

    def _handle_cloud_provider_alias(self, pm):
        """POST /admin/cloud/provider-alias — 模型调用别名设置/移除（指纹 CAS）。

        body: {provider, model_id, alias, expected_config_fingerprint}
        alias 非空 = 设置（该 (provider, model_id) 行至多一个别名，重设即让位）；
        alias 为空字符串 = 移除该 model_id 的别名（幂等）。model_id 必须在
        提供方可路由 floor（enabled_models ∪ model_specs）内，否则 400
        model_not_routable。命名规则见 validate_alias —— 与本地名/池逻辑名/
        云短名/其他别名撞名拒绝且不写入。显式重设与退役条目同名时从
        retired_aliases 移除（重建同名连接不自动复活，须显式确认恢复）。
        失败语义：404 未知提供方；409 指纹冲突（带当前指纹）；400 校验拒绝；
        500 落盘失败（内存以编辑前快照回滚）。
        """
        from inferfabric.cloud_discovery import validate_alias
        body = self._read_body() or {}
        # CAS 同 provider-update（终审 C3）：对磁盘现算指纹，缓存≠磁盘先 reload
        disk_fp = pm.cloud.disk_fingerprint()
        if pm.cloud.config_fingerprint() != disk_fp:
            pm.cloud.reload()
        if (body.get("expected_config_fingerprint") or "") != disk_fp:
            self._send_json({"error": "config_conflict",
                             "config_fingerprint": disk_fp}, status=409)
            return
        name = body.get("provider") or ""
        cfg = pm.cloud.providers.get(name)
        if cfg is None:
            self._send_json({"error": "provider_not_found"}, status=404)
            return
        alias = str(body.get("alias") or "").strip()
        model_id = str(body.get("model_id") or "").strip()
        if not model_id:
            self._send_json({"error": "invalid_field", "field": "model_id",
                             "detail": "model_id 必填"}, status=400)
            return

        if alias:
            # ── 设置：model_id 必须在可路由 floor 内（不 Routable 不宣称可调用）──
            floor = set(cfg.enabled_models) | set(cfg.model_specs)
            floor |= {s.get("model_id") for s in cfg.model_specs.values()
                      if isinstance(s, dict) and s.get("model_id")}
            if model_id not in floor:
                self._send_json({"error": "model_not_routable",
                                 "detail": f"{model_id} 不在提供方 {name} 的"
                                           "可路由集（enabled_models ∪ model_specs）内"},
                                status=400)
                return
            # 撞名集合：本地名 ∪ 池逻辑名 / 云短名 / 其他别名（幂等重设除外）
            local_names = set()
            mgr = getattr(pm, "mgr", None)
            if mgr is not None:
                local_names = {m.served_name for m in mgr._models.values()
                               if getattr(m, "served_name", None)}
                # #68: find_model_by_served_name 第二段按 name 匹配（先于
                # resolve_route）—— 本地模型 name 同样占用调用名命名空间，
                # 仅并 served_name 会漏掉「name ≠ served_name」的模型
                local_names |= {m.name for m in mgr._models.values()
                                if getattr(m, "name", None)}
            pool_reg = getattr(pm, "pool_registry", None)
            if pool_reg is not None:
                try:
                    local_names |= set(pool_reg.snapshot().pools.keys())
                except Exception as e:
                    log.warning("pool registry snapshot failed: %s", e)
            # #100：撞名空间取注册表全键 —— namespaced id（kimi/k3.1-pro）
            # 与 provider/ 前缀键此前被 "/" 过滤排除。主防线是 validate_alias
            # 的 "/" 禁令（别名本就无法等于它们）；全键入集为纵深防御，
            # 过度包含是保守方向（宁可拒绝，不静默遮蔽）
            registry_short_names = set(pm.cloud.cloud_models)
            other_aliases = set()
            # #70: 读侧快照 —— providers / aliases 可能被并发写线程重绑
            for pname, pc in list(pm.cloud.providers.items()):
                for a, mid in list(pc.aliases.items()):
                    if pname == name and a == alias and mid == model_id:
                        continue  # 幂等重设不与自己撞
                    other_aliases.add(a)
            # #67: 退役名并入撞名集合 —— 跨 provider 抢设已删除提供方的
            # 别名拒绝；同 provider 显式重设放行（unretire 语义）。
            for rp, rslot in pm.cloud._retired_aliases.items():
                if rp != name:
                    other_aliases |= set(rslot)
            ok, why = validate_alias(alias, name, model_id,
                                     local_names=local_names,
                                     registry_short_names=registry_short_names,
                                     other_aliases=other_aliases)
            if not ok:
                self._send_json({"error": "alias_conflict", "detail": why},
                                status=400)
                return
            backup_aliases = dict(cfg.aliases)
            backup_retired = {p: dict(v)
                              for p, v in pm.cloud._retired_aliases.items()}
            # #70: 写侧持 _models_lock（RLock，可重入）+ 整体重绑 —— 读侧
            # 迭代中换绑原子，dict-mutation-during-iteration 从根上消除。
            with pm.cloud._models_lock:
                new_aliases = dict(cfg.aliases)
                # 同行旧别名让位（每行至多一个）；显式重设即确认恢复退役条目
                for a, mid in list(new_aliases.items()):
                    if mid == model_id and a != alias:
                        del new_aliases[a]
                new_aliases[alias] = model_id
                cfg.aliases = new_aliases
                pm.cloud.unretire_alias(name, alias)
            action = "updated"
        else:
            # ── 移除：按 (provider, model_id) 行清别名（幂等）──
            backup_aliases = dict(cfg.aliases)
            backup_retired = {p: dict(v)
                              for p, v in pm.cloud._retired_aliases.items()}
            with pm.cloud._models_lock:
                removed = [a for a, mid in cfg.aliases.items()
                           if mid == model_id]
                if removed:
                    drop = set(removed)
                    cfg.aliases = {a: mid for a, mid in cfg.aliases.items()
                                   if a not in drop}
            action = "removed" if removed else "not_set"

        try:
            pm.cloud.save_config()
        except Exception as e:
            # #70: 回滚同样整体重绑（原地 clear+update 有同样的并发窗口）
            with pm.cloud._models_lock:
                cfg.aliases = backup_aliases
                pm.cloud._retired_aliases = backup_retired
            log.error("Failed to persist alias change: %s", e)
            self._send_json({"error": "save_failed", "detail": str(e)}, status=500)
            return
        self._send_json({"status": action, "provider": name,
                         "model_id": model_id,
                         "config_fingerprint": pm.cloud.config_fingerprint()})

    def _handle_cloud_providers(self, pm):
        """GET/POST/DELETE /admin/cloud/providers — 列出、添加或删除 provider。"""
        if self.command == "GET":
            # 终审 C3: GET 以磁盘现算指纹自愈 —— 缓存落后（外部手改）即
            # reload，否则仪表盘 409 刷新流会拿回同样的陈旧指纹而死循环
            _disk_fp = pm.cloud.disk_fingerprint()
            if pm.cloud.config_fingerprint() != _disk_fp:
                pm.cloud.reload()
            config_fingerprint = pm.cloud.disk_fingerprint()  # PR1: 编辑 CAS 基础
            providers = []
            # #70: providers 迭代快照（并发 add/delete provider 时防 RuntimeError）
            for name, cfg in list(pm.cloud.providers.items()):
                env_set = bool(os.environ.get(cfg.key_env_var, "")) if cfg.key_env_var else False
                # PR1: key_source 三态 — managed（secrets.env 托管）/
                # external（仅外部环境注入）/ unset（两者皆无）
                if cfg.key_env_var and pm.cloud.secrets.has(cfg.key_env_var):
                    key_source = "managed"
                elif env_set:
                    key_source = "external"
                else:
                    key_source = "unset"
                # v6.1 Phase 1: 可路由数 = provider 内 id 去重（#72：仅看短键
                # 会把前缀键-only 的 provider 与带 / 的 model_id 整类漏计）
                _routables = pm.cloud.routable_entries(name)
                routable = len(_routables)
                providers.append({
                    "name": name,
                    "enabled": cfg.enabled,
                    "openai_base": cfg.openai_base,
                    "anthropic_base": cfg.anthropic_base,
                    "discovery_enabled": cfg.discovery_enabled,
                    "discovery_interval": cfg.discovery_interval,
                    "include_pattern": cfg.include_pattern,
                    "enabled_models": list(cfg.enabled_models),
                    # model_specs: [{id, manual, supports_vision, supports_tools,
                    #   context_window, max_output_tokens, price_input,
                    #   price_output, price_cache_hit}]
                    # — manual=true 表示空 spec 手填模型；能力标签三态透传
                    # （未声明 = None/null，显式 false = 排除约束 — 7.8.0
                    # cross-review I-1：bool() 塌缩会让前端无法区分两者）
                    "model_specs": [
                        {"id": mid, "manual": not bool(spec),
                         # Anthropic 接入开关（release/7.12.48）：回填源恒 bool
                         # （缺省开；显式 false 才关）—— 属性浮窗 checkbox 源
                         "anthropic": bool((spec or {}).get("anthropic", True)),
                         "supports_vision": (spec or {}).get("supports_vision"),
                         "supports_tools": (spec or {}).get("supports_tools"),
                         # 属性四键三态透传（None=未设置）：属性浮窗 openAttrsModal
                         # 的 findSpec()+spec[k] 以本序列化为回填源 — 缺键即
                         # 「存得进、读不回」（#18 评审 B1）
                         "context_window": (spec or {}).get("context_window"),
                         "max_output_tokens": (spec or {}).get("max_output_tokens"),
                         "price_input": (spec or {}).get("price_input"),
                         "price_output": (spec or {}).get("price_output"),
                         "price_cache_hit": (spec or {}).get("price_cache_hit")}
                        for mid, spec in cfg.model_specs.items()
                    ],
                    "candidates": [c.model_id for c in pm.cloud.get_candidates(name)],
                    # 可路由模型的能力快照（短名 → caps）— 候选行 chips 状态源；
                    # 三态透传（None=未声明/false=显式排除，7.8.0 I-1）；
                    # 未入注册表的候选不在 map（不给未路由候选渲染打标入口）
                    "routable_caps": {
                        k: {"supports_vision": m.supports_vision,
                            "supports_tools": m.supports_tools}
                        for k, m in _routables.items()
                    },
                    "routable_count": routable,
                    "model_count": routable,  # 兼容旧字段：语义对齐可路由数
                    "key_env_var": cfg.key_env_var,
                    "key_env_set": env_set,
                    "display_name": cfg.display_name,
                    # PR2: 调用别名 {别名: 上游 model_id} — 仪表盘别名徽标/
                    # 复制调用名的数据源；不可路由的别名不在此列出不宣称可用
                    "aliases": dict(cfg.aliases),
                    "config_fingerprint": config_fingerprint,
                    "key_source": key_source,
                    "preset_id": cfg.preset_id,
                })
            # Include cloud models with capabilities. Dual-key registry:
            # short name + "provider/model_id" prefix key (same object).
            # #97: dedup by (provider, model_id) object attributes — a "/"
            # in the key does not distinguish them (slash-containing
            # model_ids like opencodex's kimi/k3.1-pro would be dropped
            # entirely by key-string filtering).
            models = []
            seen_pairs = set()
            for mid, cm in pm.cloud.cloud_models.items():
                pair = (cm.provider, cm.model_id)
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                d = cm.to_api_dict()
                d["provider"] = cm.provider
                d["openai_available"] = cm.openai_available
                d["anthropic_available"] = cm.anthropic_available
                d["anthropic_access"] = cm.anthropic_access
                d["discovered_at"] = cm.discovered_at
                models.append(d)
            self._send_json({
                "providers": providers,
                "models": models,
                "total_cloud_models": len(pm.cloud.cloud_models),
                "last_discovery": pm.cloud._last_discovery,
            })
        elif self.command == "DELETE":
            data = self._read_body()
            name = (data or {}).get("name", "")
            # #71: drop 前快照（retire 会原地搬走 cfg.aliases，必须先拍）——
            # save 失败逆序恢复，否则 provider 从内存消失且不可逆
            _snap_cfg = pm.cloud.get_provider_config(name)
            _snap_aliases = dict(_snap_cfg.aliases) if _snap_cfg else {}
            with pm.cloud._models_lock:
                _snap_entries = {k: m for k, m in pm.cloud._cloud_models.items()
                                 if m.provider == name}
                _snap_cands = list(pm.cloud._candidates.get(name) or [])
                _snap_retired = {p: dict(v)
                                 for p, v in pm.cloud._retired_aliases.items()}
            # PR2: 删除前退役别名 → 顶层 retired_aliases（未激活、不自动复活；
            # provider 不存在时 no-op，不改变 drop 的 KeyError 语义）
            pm.cloud.retire_provider_aliases(name)
            try:
                pm.cloud.drop_provider(name)
            except KeyError:
                self._send_json({"error": f"Provider '{name}' not found"}, 404)
                return
            except Exception as e:
                log.error("Failed to drop provider '%s': %s", name, e)
                if _snap_cfg is not None:
                    pm.cloud.restore_provider(name, _snap_cfg, _snap_aliases,
                                              _snap_entries, _snap_cands,
                                              _snap_retired)
                self._send_json({"error": f"Failed to delete provider: {e}"}, 500)
                return
            try:
                pm.cloud.save_config()
            except Exception as e:
                log.error("Failed to persist provider deletion: %s", e)
                if _snap_cfg is not None:
                    pm.cloud.restore_provider(name, _snap_cfg, _snap_aliases,
                                              _snap_entries, _snap_cands,
                                              _snap_retired)
                self._send_json({"error": "Failed to save config", "detail": str(e)}, 500)
                return
            # #123：级联清理模型池中引用该 provider 的 cloud 候选（对齐
            # 模型卸载路径的 purge 契约）——否则 raw 残留幽灵候选，编辑器
            # 读-改-写反复持久化；失败不静默（provider 已删不回滚，池清理
            # 由操作者按 pool_purge_error 后补）
            purged, pool_rev, pool_purge_error = 0, None, None
            try:
                purged, pool_rev = pm.pool_registry.purge_candidates(
                    lambda c: c.get("kind") == "cloud"
                    and c.get("provider") == name)
            except Exception as e:
                log.warning("pool purge after provider delete %s failed: %s",
                            name, e)
                pool_purge_error = str(e)
            self._send_json({"status": "deleted", "provider": name,
                             "pool_candidates_purged": purged,
                             "pool_revision": pool_rev,
                             "pool_purge_error": pool_purge_error})
        elif self.command == "POST":
            data = self._read_body()
            if data is None:
                return

            # v4.7.0: Support preset-based addition
            preset_id = data.get("preset")
            if preset_id:
                presets = pm.cloud.load_presets()
                preset = presets.get(preset_id)
                if not preset:
                    self._send_json({"error": f"Unknown preset: {preset_id}"}, 400)
                    return
                name = data.get("name", preset_id)
                env_var = preset.env_var or pm.cloud._env_key_for_provider(name)
                # Build model_specs from preset models
                model_specs = {}
                for mid, mspec in preset.models.items():
                    if isinstance(mspec, dict):
                        model_specs[mid] = mspec
            else:
                # Manual mode (backward compatible)
                name = data.get("name")
                if not name:
                    self._send_json({"error": "Missing provider name"}, 400)
                    return
                env_var = pm.cloud._env_key_for_provider(name)

            # #7: Duplicate provider name check
            if name in pm.cloud._providers:
                self._send_json({"error": f"Provider '{name}' already exists"}, 400)
                return

            # #5: Write API key to secrets.env FIRST, before in-memory config
            api_key = data.get("api_key", "")
            if api_key and not api_key.startswith("${"):
                try:
                    pm.cloud.secrets.write(env_var, api_key)
                except Exception as e:
                    log.error("Failed to write secrets.env: %s", e)
                    self._send_json({"error": "Failed to save API key", "detail": str(e)}, 500)
                    return
                # B1: 明文 key → 内存持有真实值（与 _load_config 解析前展开 ${VAR} 的行为一致）；
                # 持久化时 _serialize_providers 依 key_env_var 重新导出 ${REF}，YAML 只存引用。
                api_key_mem = api_key
            else:
                # 传入的即 ${REF}（或空）：注入 env 后按引用解析为真实值
                api_key_mem = api_key

            # Inject secrets.env so newly written / referenced keys are available immediately
            pm.cloud._inject_secrets_env()

            # B1: 将 ${REF} 解析为真实值，保证 POST 后立即转发不再发字面量 ${VAR}（否则云端 401）
            if api_key_mem.startswith("${") and api_key_mem.endswith("}"):
                api_key_mem = os.environ.get(api_key_mem[2:-1], "")

            from inferfabric.cloud_discovery import ProviderConfig
            if preset_id:
                cfg = ProviderConfig(
                    name=name,
                    api_key=api_key_mem,
                    openai_base=preset.openai_base,
                    anthropic_base=preset.anthropic_base,
                    timeout=preset.timeout,
                    enabled=True,
                    discovery_enabled=preset.discovery,
                    key_env_var=env_var,
                    preset_id=preset_id,
                    model_specs=model_specs,
                )
            else:
                cfg = ProviderConfig(
                    name=name,
                    api_key=api_key_mem,
                    openai_base=data.get("openai_base", ""),
                    anthropic_base=data.get("anthropic_base", ""),
                    timeout=data.get("timeout", 60),
                    enabled=data.get("enabled", True),
                    discovery_enabled=data.get("discovery_enabled", True),
                    discovery_endpoint=data.get("discovery_endpoint", "/models"),
                    discovery_interval=data.get("discovery_interval", 3600),
                    include_pattern=data.get("include_pattern", ""),
                    key_env_var=env_var,
                )

            with pm.cloud._models_lock:
                pm.cloud._providers[name] = cfg
                # Register spec-only models from new provider
                pm.cloud._register_spec_only_models(pm.cloud._cloud_models)
            try:
                pm.cloud.save_config()
            except Exception as e:
                log.error("Failed to persist provider addition: %s", e)
                self._send_json({"error": "Failed to save config", "detail": str(e)}, 500)
                return
            self._send_json({"status": "added", "provider": name})

    def _handle_cloud_provider_models(self, pm):
        """POST /admin/cloud/provider-models — 模型策展（v6.1 Phase 1；L2b 打标）。

        body: {provider, action: enable|disable|add|remove|tag, model,
               supports_vision?, supports_tools?}
        - enable:  勾选发现候选 → 白名单 + 可路由
        - disable: 取消勾选 → 隐藏（spec/manual 同名仍在 spec 侧）
        - add:     手填模型名 → 空 spec 复用 model_specs 管道（恒可路由）；
                   可带能力标签（面板「视觉/工具调用」选择框）
        - remove:  移除手填模型（不存在 → 404）
        - tag:     能力打标 — 写 model_specs → 重建注册表（catalog 出 features，
                   池候选据此做模态路由）；spec 不存在则创建（打标即声明）
        每次操作后 save_config() 持久化 + 刷新内存注册表。
        """
        data = self._read_body()
        if data is None:
            return
        provider = (data.get("provider") or "").strip()
        action = (data.get("action") or "").strip()
        model = (data.get("model") or "").strip()
        valid_actions = {"enable", "disable", "add", "remove", "tag"}
        if not provider or not action or not model:
            self._send_json({"error": "Missing provider/action/model"}, 400)
            return
        if action not in valid_actions:
            self._send_json({"error": f"Invalid action '{action}' — expected "
                                      f"{'/'.join(sorted(valid_actions))}"}, 400)
            return
        # 能力标签：bool；属性编辑：context_window/max_output_tokens 取 int、
        # price_input/price_output/price_cache_hit 取数值
        # （None/空 = 清除属性，update_model_spec 语义）。
        # tag 必须至少带一个可接受键（否则为空操作）。
        caps: dict = {}
        for key in ("supports_vision", "supports_tools"):
            if key in data:
                val = data[key]
                if not isinstance(val, bool):
                    self._send_json({"error": f"'{key}' must be a boolean"}, 400)
                    return
                caps[key] = val
        # Anthropic 接入开关（release/7.12.48）：bool；False 持久化关闭，
        # True 回缺省（update_model_spec 删键语义）—— 非能力三态
        if "anthropic" in data:
            val = data["anthropic"]
            if not isinstance(val, bool):
                self._send_json({"error": "'anthropic' must be a boolean"}, 400)
                return
            caps["anthropic"] = val
        for key in ("context_window", "max_output_tokens"):
            if key in data:
                val = data[key]
                if val is None or val == "":
                    caps[key] = None
                elif isinstance(val, bool) or not isinstance(val, int):
                    self._send_json({"error": f"'{key}' must be an integer"}, 400)
                    return
                else:
                    caps[key] = val
        for key in ("price_input", "price_output", "price_cache_hit"):
            if key in data:
                val = data[key]
                if val is None or val == "":
                    caps[key] = None
                elif isinstance(val, bool) or not isinstance(val, (int, float)):
                    self._send_json({"error": f"'{key}' must be a number"}, 400)
                    return
                elif not math.isfinite(float(val)):
                    # #109 N-2：json.loads 接受裸 NaN/Infinity —— 非有限价格
                    # 流入 cost_of_row 会污染全部成本字段并永久作废报告缓存
                    self._send_json({"error": f"'{key}' must be finite"}, 400)
                    return
                else:
                    caps[key] = float(val)
        if action == "tag" and not caps:
            self._send_json({"error": "tag requires at least one key: anthropic/"
                                      "supports_vision/supports_tools/context_window/"
                                      "max_output_tokens/price_input/price_output/"
                                      "price_cache_hit"}, 400)
            return
        try:
            if action == "enable":
                count = pm.cloud.enable_model(provider, model,
                                              caps=caps or None)
            elif action == "disable":
                count = pm.cloud.disable_model(provider, model)
            elif action == "add":
                count = pm.cloud.add_manual_model(provider, model, caps=caps or None)
            elif action == "tag":
                count = pm.cloud.update_model_spec(provider, model, caps)
            else:  # remove
                count = pm.cloud.remove_manual_model(provider, model)
        except KeyError as e:
            # 策展方法抛 KeyError：参数是 provider 名 → 404 provider；否则 → 404 model
            what = e.args[0] if e.args else provider
            if what == provider:
                self._send_json({"error": f"Provider '{provider}' not found"}, 404)
            else:
                self._send_json({"error": f"Model '{what}' not found for provider "
                                          f"'{provider}'"}, 404)
            return
        except Exception as e:
            log.error("provider-models %s %s/%s failed: %s", action, provider, model, e)
            self._send_json({"error": f"Failed to {action}: {e}"}, 500)
            return
        try:
            pm.cloud.save_config()
        except Exception as e:
            log.error("Failed to persist provider-models %s %s/%s: %s",
                      action, provider, model, e)
            self._send_json({"error": "Failed to save config", "detail": str(e)}, 500)
            return
        # #118：注册表重建后同步计费价格表 —— 此前唯一刷新点在启动 discovery，
        # 改价后 /api/metrics 与 monitor_report 按旧价计费直至重启
        pm.refresh_metrics_prices()
        self._send_json({"status": "ok", "provider": provider, "model": model,
                         "action": action, "routable_count": count})

    def _handle_cloud_presets(self, pm):
        """GET /admin/cloud/presets — 返回预设厂商列表。"""
        from inferfabric.cloud_discovery import CloudDiscovery
        presets = CloudDiscovery.load_presets()
        result = []
        for pid, p in presets.items():
            result.append({
                "id": p.id,
                "display_name": p.display_name,
                "icon": p.icon,
                "openai_base": p.openai_base,
                "anthropic_base": p.anthropic_base,
                "env_var": p.env_var,
                "discovery": p.discovery,
                "model_count": len(p.models),
            })
        self._send_json({"presets": result})

    def _pipeline_guard(self, pm, model_name: str, data: dict, model_type: str) -> dict:
        """Shared security pipeline for /v1/embeddings and /v1/rerank (A1/A7).

        Applies, in the same order as the chat path:
          1. model resolution (404)
          2. auth (401)
          3. switch guard (503 when SWITCHING and not the switching target)
          4. model-type / port validation (400 / 500)
          5. AUTO_SWITCH respect (503 when model inactive and AUTO_SWITCH=off, A7)
          6. dual_gate rate limit (429)

        Every blocking outcome writes a RequestLog entry (R1) and returns:
          {"blocked": True, "status": int, "body": dict, "headers": dict|None}
        On pass returns:
          {"blocked": False, "gate": <gate>, "ctx": {
               "req_id","req_start","key_name","svc_name","model_obj","port"}}
        The caller forwards and records the terminal outcome, releasing gate.
        """
        from inferfabric.state import ServiceState

        req_id = pm.new_request_id()
        req_start = time.monotonic()
        auth_header = self.headers.get("Authorization", "") or self.headers.get("x-api-key", "")
        key_name = pm.auth.key_name(auth_header) if pm.auth.enabled else "anonymous"
        # v6.5: 客户端 Agent 分类（缓存到 handler，embeddings/rerank 站点取值）
        _reg = getattr(pm, "agent_registry", None)
        if _reg is not None:
            self._agent_hit = _reg.classify(
                request_protocol(getattr(self, "path", "")),
                getattr(self, "headers", {}))

        def _block(status, body, error, headers=None):
            pm.logger.log(RequestLog(
                req_id=req_id, key_name=key_name, model=model_name,
                status=status, error=error,
                agent=self._agent_hit.agent if hasattr(self, "_agent_hit") else "",
                ua=self._agent_hit.ua if hasattr(self, "_agent_hit") else "",
                    x_app=getattr(self, "_agent_hit", None) and self._agent_hit.x_app or "",
                duration_ms=(time.monotonic() - req_start) * 1000,
            ))
            return {"blocked": True, "status": status, "body": body, "headers": headers}

        # 1. Model resolution
        svc_name = pm.model_to_service(model_name)
        if not svc_name:
            pm.anomalies.record(AnomalyEvent(
                category="routing", severity="warning", model=model_name,
                status_code=404,
                message=f"Unknown model '{model_name}' (embeddings/rerank)",
                possible_cause="Model not configured in models.d or not a matching endpoint type",
            ))
            return _block(404, {"error": f"Unknown model: {model_name}"}, "unknown_model")

        # 2. Auth
        if pm.auth.enabled:
            model_for_auth = model_name.split("/")[-1] if "/" in model_name else model_name
            auth_ok, auth_reason = pm.auth.check(auth_header, model_for_auth)
            if not auth_ok:
                return _block(401, {"error": auth_reason, "status": "unauthorized"}, auth_reason)

        # 3. Switch guard
        profile_state = pm.mgr.state.get("profile_state", "")
        if profile_state == ServiceState.SWITCHING:
            switching_target = pm.mgr.state.get("switching_target") or ""
            if svc_name != switching_target:
                pm.anomalies.record(AnomalyEvent(
                    category="routing", severity="warning", model=model_name,
                    status_code=503,
                    message=f"Model switching to {switching_target}, {model_name} request rejected",
                    possible_cause="本地模型正在切换中，请求的是另一个模型。",
                ))
                return _block(
                    503,
                    {"error": "Model is switching, please retry", "status": "switching", "retry_after": 30},
                    "model_switching",
                    headers={"Retry-After": "30"},
                )

        # 4. Model-type / port validation
        model_obj = pm.mgr.get_model(svc_name)
        if not model_obj or model_obj.model_type != model_type:
            return _block(400, {"error": f"Model '{model_name}' is not a {model_type} model"}, "model_type_mismatch")
        port = model_obj.port
        if not port:
            return _block(500, {"error": f"No port configured for model '{model_name}'"}, "no_port")

        # 5. AUTO_SWITCH respect (A7): inactive + auto_switch=off → 503, do NOT switch
        if svc_name not in pm.mgr.active_services:
            if not pm.auto_switch:
                pm.anomalies.record(AnomalyEvent(
                    category="routing", severity="warning", model=model_name,
                    status_code=503,
                    message=f"Model {svc_name} not active and AUTO_SWITCH=off",
                    possible_cause="模型在配置中但未启动，且 auto_switch 被禁用。手动 /switch 或启用 AUTO_SWITCH。",
                ))
                return _block(
                    503,
                    {"error": f"Model {svc_name} not active, auto-switch disabled",
                     "status": "not_active", "retry_after": 10},
                    "auto_switch_disabled",
                    headers={"Retry-After": "10"},
                )
            # AUTO_SWITCH on: caller will auto-start

        # 6. Rate limit
        gate = pm.dual_gate.acquire(model_name, timeout=30)
        if not gate.ok:
            return _block(429, {"error": f"Rate limited: {gate.reason}", "status": "rate_limit"}, gate.reason)

        return {
            "blocked": False,
            "gate": gate,
            "ctx": {
                "req_id": req_id, "req_start": req_start, "key_name": key_name,
                "svc_name": svc_name, "model_obj": model_obj, "port": port,
            },
        }

    def _handle_embeddings(self, pm):
        """Handle OpenAI-compatible /v1/embeddings requests."""
        data = self._read_body()
        if data is None:
            return

        model_name = data.get("model", "")
        if not model_name:
            self._send_json({"error": "model field is required"}, 400)
            return

        # A1/A7: security pipeline (auth → switch guard → AUTO_SWITCH → rate limit)
        guard = self._pipeline_guard(pm, model_name, data, "embedding")
        if guard["blocked"]:
            self._send_json(guard["body"], guard["status"], extra_headers=guard.get("headers"))
            return

        gate = guard["gate"]
        ctx = guard["ctx"]
        svc_name = ctx["svc_name"]
        port = ctx["port"]
        status = 503
        try:
            # Auto-start if not running (guard only passes when AUTO_SWITCH=on)
            if svc_name not in pm.mgr.active_services:
                log.info("Embedding model %s not running — auto-starting", svc_name)
                result = pm.mgr.switch(svc_name)
                if result.get("status") != "switched":
                    msg = result.get("message", "unknown error")
                    log.error("Failed to start embedding model %s: %s", svc_name, msg)
                    self._send_json({"error": f"Failed to start embedding model: {msg}"}, 503)
                    return
                if not pm._wait_healthy(svc_name, timeout=30):
                    self._send_json({"error": f"Embedding model '{svc_name}' failed health check within 30s"}, 503)
                    return
            elif not pm._wait_healthy(svc_name, timeout=10):
                log.warning("Embedding model %s not healthy, attempting restart", svc_name)
                pm.mgr.stop_independent(svc_name)
                result = pm.mgr.switch(svc_name)
                if result.get("status") != "switched" or not pm._wait_healthy(svc_name, timeout=30):
                    self._send_json({"error": f"Embedding model '{svc_name}' failed to restart"}, 503)
                    return

            body = json.dumps(data).encode("utf-8")
            conn = pm.make_conn(port, timeout=30)
            try:
                conn.request("POST", "/v1/embeddings", body=body,
                             headers={"Content-Type": "application/json"})
                resp = conn.getresponse()
                resp_body = resp.read()
                status = resp.status
                self.send_response(status)
                for k, v in resp.getheaders():
                    self.send_header(k, v)
                self.end_headers()
                self._safe_write(resp_body)
            except Exception as e:
                log.error("Embedding request failed: %s", e)
                self._send_json({"error": "Upstream unavailable", "detail": str(e)}, 503)
            finally:
                conn.close()
        finally:
            pm.logger.log(RequestLog(
                req_id=ctx["req_id"], key_name=ctx["key_name"], model=model_name,
                status=status, route="local",
                agent=self._agent_hit.agent if hasattr(self, "_agent_hit") else "",
                ua=self._agent_hit.ua if hasattr(self, "_agent_hit") else "",
                    x_app=getattr(self, "_agent_hit", None) and self._agent_hit.x_app or "",
                duration_ms=(time.monotonic() - ctx["req_start"]) * 1000,
            ))
            gate.release()

    def _handle_rerank(self, pm):
        """Handle /v1/rerank requests — direct port, same pattern as embeddings."""
        data = self._read_body()
        if data is None:
            return

        model_name = data.get("model", "")
        if not model_name:
            self._send_json({"error": "model field is required"}, 400)
            return

        # A1/A7: security pipeline (auth → switch guard → AUTO_SWITCH → rate limit)
        guard = self._pipeline_guard(pm, model_name, data, "rerank")
        if guard["blocked"]:
            self._send_json(guard["body"], guard["status"], extra_headers=guard.get("headers"))
            return

        gate = guard["gate"]
        ctx = guard["ctx"]
        svc_name = ctx["svc_name"]
        port = ctx["port"]
        status = 503
        try:
            # Auto-start if not running (guard only passes when AUTO_SWITCH=on)
            if svc_name not in pm.mgr.active_services:
                log.info("Rerank model %s not running — auto-starting", svc_name)
                result = pm.mgr.switch(svc_name)
                if result.get("status") != "switched":
                    msg = result.get("message", "unknown error")
                    log.error("Failed to start rerank model %s: %s", svc_name, msg)
                    self._send_json({"error": f"Failed to start rerank model: {msg}"}, 503)
                    return
                if not pm._wait_healthy(svc_name, timeout=30):
                    self._send_json({"error": f"Rerank model '{svc_name}' failed health check within 30s"}, 503)
                    return
            elif not pm._wait_healthy(svc_name, timeout=10):
                log.warning("Rerank model %s not healthy, attempting restart", svc_name)
                pm.mgr.stop_independent(svc_name)
                result = pm.mgr.switch(svc_name)
                if result.get("status") != "switched" or not pm._wait_healthy(svc_name, timeout=30):
                    self._send_json({"error": f"Rerank model '{svc_name}' failed to restart"}, 503)
                    return

            body = json.dumps(data).encode("utf-8")
            conn = pm.make_conn(port, timeout=30)
            try:
                conn.request("POST", "/v1/rerank", body=body,
                             headers={"Content-Type": "application/json"})
                resp = conn.getresponse()
                resp_body = resp.read()
                status = resp.status
                self.send_response(status)
                for k, v in resp.getheaders():
                    self.send_header(k, v)
                self.end_headers()
                self._safe_write(resp_body)
            except Exception as e:
                log.error("Rerank request failed: %s", e)
                self._send_json({"error": "Upstream unavailable", "detail": str(e)}, 503)
            finally:
                conn.close()
        finally:
            pm.logger.log(RequestLog(
                req_id=ctx["req_id"], key_name=ctx["key_name"], model=model_name,
                status=status, route="local",
                agent=self._agent_hit.agent if hasattr(self, "_agent_hit") else "",
                ua=self._agent_hit.ua if hasattr(self, "_agent_hit") else "",
                    x_app=getattr(self, "_agent_hit", None) and self._agent_hit.x_app or "",
                duration_ms=(time.monotonic() - ctx["req_start"]) * 1000,
            ))
            gate.release()


# ─── Threaded HTTP Server ────────────────────────────────────────

class ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


# ─── Main ─────────────────────────────────────────────────────────
# Issue #47：admin token 校验/引导（_validate_admin_token_safety /
# bootstrap_admin_token）随凭证概念一并删除；控制面保护=Host/Origin。

def _create_server(retries: int = 5, retry_delay: float = 2.0):
    """Create the HTTP server, retrying on EADDRINUSE (stale proxy holding the port).

    A previously-started proxy may still own PROXY_PORT (e.g. after a crash
    without clean shutdown). Bounded retry lets the old process exit and frees
    the port, instead of dying immediately and letting systemd restart-loop
    (Restart=always + RestartSec=5 → crash-restart every 5s, replaying 42k rows
    each time). If the port is still held after `retries`, re-raise OSError
    so the caller can exit non-zero.
    """
    for attempt in range(retries):
        try:
            return ThreadedHTTPServer((PROXY_HOST, PROXY_PORT), ProxyHandler)
        except OSError as e:
            if e.errno == errno.EADDRINUSE and attempt < retries - 1:
                log.warning(
                    "Port %d in use (stale proxy still bound?) — retry %d/%d in %.0fs",
                    PROXY_PORT, attempt + 1, retries, retry_delay,
                )
                time.sleep(retry_delay)
            else:
                log.error("Cannot bind %s:%d: %s", PROXY_HOST, PROXY_PORT, e)
                raise
    raise RuntimeError("unreachable")



# F9/T3：set-autostart 的读-改-写全局锁（评审 PR#19 B1：防并发交错丢更新）。
_AUTOSTART_YAML_LOCK = threading.Lock()


def _run_autostart(mgr):
    """F9/T3（unification，fork 移植）：autostart 模型开机拉起线程体。

    默认 False——不自动启动是安全缺省。评审 PR#19 修复：
    - B2：不做 active_services 预检——SQLite 持久态脏关机后可能陈旧，
      盲信会静默空转；switch() 自带 already_active 健康检查 + GPU 占用/
      port 属主现实校验，交由它裁决，这里只记日志。
    - N4：exclusive 互斥预检——两个 exclusive autostart 反复互踢会白付
      两次 vLLM 全量加载，只启动先到者，其余告警跳过。
    - N5：失败（异常 / switch 拒绝）补 AnomalyEvent，不再只有 INFO 日志。
    - N6：模块级函数 + 按 name 排序确定性顺序，可测。
    """
    time.sleep(2)  # 等服务端口就绪
    models = sorted(getattr(mgr.mgr, "_models", {}).values(), key=lambda m: m.name)
    anomalies = getattr(mgr, "anomalies", None)
    exclusive_taken = None
    for m in models:
        if not getattr(m, "autostart", False):
            continue
        name = m.name
        if getattr(m, "is_exclusive", False) and exclusive_taken is not None:
            log.warning("Autostart %s skipped: exclusive GPU slot taken by %s",
                        name, exclusive_taken)
            if anomalies is not None:
                anomalies.record(AnomalyEvent(
                    category="model", severity="warning", model=name,
                    message=f"Autostart skipped: exclusive GPU slot taken by {exclusive_taken}",
                    possible_cause="多个 exclusive 模型同时设 autostart——只保留先到者，"
                                   "其余改 shared 或去掉 autostart",
                ))
            continue
        log.info("Autostart: launching %s (autostart: true)", name)
        try:
            result = mgr.mgr.switch(name)
        except Exception as e:
            log.error("Autostart %s failed: %s", name, e)
            if anomalies is not None:
                anomalies.record(AnomalyEvent(
                    category="model", severity="error", model=name,
                    message=f"Autostart {name} failed: {e}",
                    possible_cause="vLLM 启动失败 / OOM / 配置错误 / 模型文件损坏。检查网关日志。",
                ))
            continue
        status = (result or {}).get("status")
        if status == "ok":
            log.info("Autostart %s -> ok", name)
        elif status == "already_active":
            # B2：真已驻留（或 DB 陈旧但现实校验通过）——记录即可，不视为失败
            log.info("Autostart %s skipped: already active (verified by switch)", name)
        else:
            log.warning("Autostart %s -> %s: %s", name, status,
                        (result or {}).get("message", ""))
            if anomalies is not None:
                anomalies.record(AnomalyEvent(
                    category="model", severity="error", model=name,
                    message=f"Autostart {name} -> {status}: {(result or {}).get('message', '')}",
                    possible_cause="switch 被拒（GPU 占用 / 内存不足 / 切换中）。"
                                   "检查网关日志或 iff status。",
                ))
        if status in ("ok", "already_active") and getattr(m, "is_exclusive", False):
            exclusive_taken = name


def main():
    # R7: --async flag → aiohttp async server
    if "--async" in sys.argv:
        from inferfabric.proxy.async_server import start_async
        start_async()
        return

    import traceback

    def _global_excepthook(exc_type, exc_value, exc_tb):
        logging.critical('Unhandled exception (%s): %s', exc_type.__name__, exc_value)
        traceback.print_exception(exc_type, exc_value, exc_tb)
    sys.excepthook = _global_excepthook

    def _thread_excepthook(args):
        logging.critical('Unhandled thread exception: %s', args.exc_value)
    threading.excepthook = _thread_excepthook

    # Purge stale .pyc to prevent version-desync (INF-001649)
    import shutil
    pkg_dir = Path(__file__).resolve().parent.parent
    pycache = pkg_dir / "__pycache__"
    if pycache.is_dir():
        shutil.rmtree(pycache, ignore_errors=True)
        logging.getLogger("inferfabric").debug("Purged stale __pycache__: %s", pycache)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s %(message)s",
    )
    log_dir = Path.home() / ".inferfabric" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    from logging.handlers import RotatingFileHandler
    fh = RotatingFileHandler(log_dir / "proxy.log", maxBytes=10_000_000, backupCount=3)
    fh.setFormatter(logging.Formatter("%(asctime)s [%(name)s] %(levelname)s %(message)s"))
    logging.getLogger("inferfabric").addHandler(fh)

    # Issue #47：无控制面凭证引导 — 直接进入服务初始化。

    # Issue #50：验收实例孤儿防护 — IFF_PARENT_WATCH=1 时父进程消亡自退；
    # 生产 launchd 网关不设该 env，此处为空操作。非生产端口打身份横幅。
    from inferfabric.parent_watch import start_parent_watch, instance_banner
    start_parent_watch()
    banner = instance_banner(PROXY_PORT)
    if banner:
        logging.getLogger("inferfabric").warning("%s", banner)

    mgr = ProxyManager()
    shutdown_event = threading.Event()

    # Start runtime health watchdog
    watchdog = ModelWatchdog(mgr.mgr, check_interval=30, auto_restart=True)
    watchdog.start()

    server = _create_server()
    server.proxy_mgr = mgr
    server.watchdog = watchdog
    # PK4 T1: pack uninstall production wiring (real callback injection +
    # pm.pack_manager mount)
    from inferfabric.proxy.pack_handlers import attach_pack_uninstaller
    try:
        attach_pack_uninstaller(mgr)
    except Exception as exc:   # wiring failure must not block gateway start; uninstall API will honestly 404
        logging.getLogger("inferfabric.packs").warning(
            "pack uninstaller attach failed: %s", exc)

    _notify_socket = os.environ.get('NOTIFY_SOCKET')
    _notify_enabled = bool(_notify_socket)

    def sd_notify(message: str):
        if not _notify_socket:
            return
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            sock.connect(_notify_socket)
            sock.sendall(message.encode())
            sock.close()
        except Exception:
            pass

    def handle_signal(signum, frame):
        log.info("Received signal %s, initiating shutdown", signum)
        shutdown_event.set()

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    # v5.2: Unified hot-reload via ConfigReloader
    from inferfabric.config_reloader import build_config_reloader
    config_reloader = build_config_reloader(mgr, auth=mgr.auth, cloud=mgr.cloud)
    mgr.config_reloader = config_reloader
    config_reloader.setup()

    # F9/T3：autostart 模型开机拉起（daemon 线程，失败不阻断启动）。
    # 线程体为模块级 _run_autostart（评审 PR#19 N6：可测）。
    threading.Thread(target=_run_autostart, args=(mgr,), daemon=True,
                     name="inferfabric-autostart").start()

    def watchdog_loop():
        while not shutdown_event.is_set():
            shutdown_event.wait(WATCHDOG_INTERVAL)
            if not shutdown_event.is_set():
                sd_notify("WATCHDOG=1")

    if _notify_enabled:
        threading.Thread(target=watchdog_loop, daemon=True, name="watchdog").start()

    def health_loop():
        while not shutdown_event.is_set():
            shutdown_event.wait(HEALTH_CHECK_INTERVAL)
            if not shutdown_event.is_set():
                mgr.health_check()

    try:
        rec = mgr.mgr.reconcile()
        if rec.get("actions"):
            log.info("Startup reconcile: %s", rec["actions"])
    except Exception as e:
        log.warning("Startup reconcile failed: %s", e)

    threading.Thread(target=health_loop, daemon=True, name="health").start()

    # Start token stats collector (5 min interval). 用 TelemetryHub 里带 db 的
    # collector（DB 驱动、引擎无关、双 scope），而非裸 db-less collector。
    mgr.telemetry.start_token_collector(lambda: mgr.mgr)

    sd_notify("READY=1")
    log.info("InferFabric Proxy: %s:%d (auto_switch=%s, threaded, v%s)",
             PROXY_HOST, PROXY_PORT, mgr.auto_switch, __version__)
    log.info("Dashboard: http://%s:%d/", PROXY_HOST, PROXY_PORT)
    log.info("GPU mode: %s | Services: %s", mgr.mgr.gpu_mode, mgr.mgr.active_services)

    try:
        while not shutdown_event.is_set():
            # handle_request() blocks indefinitely when no connections arrive,
            # preventing shutdown_event from being checked.
            # Use select with timeout to make the loop responsive to SIGTERM.
            import select as _select
            readable, _, _ = _select.select([server.socket], [], [], 1.0)
            if readable:
                server.handle_request()
            # If no readable sockets, loop back and check shutdown_event
    except KeyboardInterrupt:
        pass
    finally:
        log.info("Closing server...")
        watchdog.stop()
        mgr.telemetry.token_collector.stop()
        try:
            server.server_close()
        except Exception:
            pass
        log.info("Shutdown complete")
        sd_notify("STOPPING=1")
        log.info("Shutdown complete")


if __name__ == "__main__":
    main()

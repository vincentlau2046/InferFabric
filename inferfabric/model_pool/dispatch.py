"""inferfabric/model_pool/dispatch.py — OpenAI/Anthropic 入口的 fabric- 池调度。

在既有入口（handle_chat / _handle_messages）的鉴权段之前调用：
- `fabric-` 前缀检查（非池请求原样放行，返回 False）
- 完整逻辑名鉴权（不做 split("/")[-1]，guest 白名单不自动扩权）
- 捕获不可变快照 → select() → run_attempts 预算内回退（P2，spec §6.2–§6.4）
- 池请求跳过响应缓存（GET/PUT 均不触碰）
- 本地候选 ready_only：绝不调用 ensure_service / 任何启动切换逻辑
- 错误契约（spec §12）按入站协议生成对应信封；已提交响应不写第二份信封
"""

import copy
import json
import logging
import time

from inferfabric import forwarder
from inferfabric.proxy.anthropic_cloud_bridge import (
    forward_anthropic_via_cloud_openai,
)
from inferfabric.model_pool.pool_forward import (
    AttemptResult,
    run_attempts,
)
from inferfabric.model_pool.selector import (
    RequestRequirements,
    RuntimeView,
    select,
)
from inferfabric.proxy.chat_handlers import (
    _ENGINE_API_PATHS,
    _forward_request_ex,
    _normalize_tools_for_openai,
    handle_ollama_native,
)
from inferfabric.proxy.request_logger import RequestLog

log = logging.getLogger("inferfabric.model_pool.dispatch")

POOL_PREFIX = "fabric-"   # 硬切 fabric-（用户裁决 2026-11-16：slash 命名客户端兼容差，不留别名）

# 池名 v2（用户裁决 2026-11-17）：对外逻辑名与池键为 flash/lite/max/classifier。
# 旧名 fast/small/premium 别名已移除（用户 2026-11-19：所有客户端已迁移到
# fabric-* 新名）——请求名即池键，无映射层。

# 错误码 → (HTTP status, 是否带 Retry-After)
_ERROR_CONTRACT = {
    "unknown_pool": (404, False),
    "no_compatible_target": (400, False),
    "pool_disabled": (503, True),
    "no_ready_target": (503, True),
    # WS2（2026-11-24）：组级回退路由关闭且首选不可用 — 与 no_ready_target
    # 同为 503+Retry-After，但错误码可区分（排障/客户端提示语不同）
    "fallback_disabled": (503, True),
    "pool_unavailable": (503, True),
}

_RETRY_AFTER_S = 10

# 上游错误码 → 「候选能力不匹配本请求」（2026-11-04）：本地引擎不支持请求
# 中的某个 API 选项，换候选（云）可解。真实畸形请求（其他 code / 无 code）
# 不在此列 — 维持「终止不回退」既有语义（spec §6.2 不回退类不动）。
_INCOMPATIBLE_UPSTREAM_CODES = frozenset({"parallel_tool_use_not_supported"})


def is_pool_name(model: str) -> bool:
    return isinstance(model, str) and model.startswith(POOL_PREFIX)


def pool_name_of(model: str) -> str:
    return model[len(POOL_PREFIX):]


def _resolve_pool_snap(snapshot, model):
    """池快照解析：请求名即池键（别名层已移除，用户裁决 2026-11-19）。"""
    if snapshot is None:
        return None
    return snapshot.pools.get(pool_name_of(model))


# ── 请求能力提取 ──

def _has_vision_openai(data: dict) -> bool:
    for msg in data.get("messages") or []:
        content = msg.get("content") if isinstance(msg, dict) else None
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "image_url":
                    return True
    return False


def _has_vision_anthropic(data: dict) -> bool:
    for msg in data.get("messages") or []:
        content = msg.get("content") if isinstance(msg, dict) else None
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "image":
                    return True
    return False


def extract_requirements(protocol: str, data: dict) -> RequestRequirements:
    """从请求体提取本次必要能力。7.9.0：vision 是唯一请求感知维度 —
    tools/stream/structured 不建模（池准入原则：无 tools 不进池 → 恒真）。"""
    if protocol == "anthropic":
        vision = _has_vision_anthropic(data)
    else:
        vision = _has_vision_openai(data)
    return RequestRequirements(protocol=protocol, vision=vision)


# ── 公共视图/日志辅助 ──

def runtime_view(pm) -> RuntimeView:
    cooldowns = getattr(pm, "pool_cooldowns", None)
    # 就绪集合用 served_name（候选引用的是 served_name；active_services
    # 存内部 name — name≠served_name 的模型此前永远不 ready，评审 #15）
    active: set = set()
    get_model = getattr(pm.mgr, "get_model", None)
    for name in set(pm.mgr.active_services):
        model_obj = None
        if get_model is not None:
            try:
                model_obj = get_model(name)
            except Exception:
                model_obj = None
        if model_obj is not None:
            active.add(getattr(model_obj, "served_name", None) or name)
        active.add(name)
    # 7.9.0：vision-capable 本地模型 served_name 集 — 能力归模型，
    # 判定源 = models.d model_type=vl（mgr.list_models 同 catalog 数据源）。
    # 元数据源不可用（mgr 无入口 / 列举异常）→ None = 全部未知，选择器
    # 不做静态视觉判定 — 降级为空集会把所有本地候选判成「确认无视觉」，
    # allow_cross_location 下带图请求被元数据故障改道到云（fail-open，
    # 安全评审）。列表读得出来但无 vl 模型 → 空集（确认无视觉，正常 400）
    local_vision: set | None = None
    list_models = getattr(pm.mgr, "list_models", None)
    if list_models is not None:
        try:
            local_vision = set()
            for m in list_models() or []:
                if not isinstance(m, dict) or m.get("model_type") != "vl":
                    continue
                name = m.get("name")
                if not name:
                    continue
                served = name
                if get_model is not None:
                    try:
                        model_obj = get_model(name)
                        served = (getattr(model_obj, "served_name", None) or name) \
                            if model_obj is not None else name
                    except Exception:
                        served = name
                local_vision.add(served)
                # 双收 name+served_name（同 active_services 策略）：手写
                # YAML 可用内部 name 引用候选 — 只收 served 会让带图请求
                # 拿不到该 VL 候选的视觉偏好（cross-review M-2 语义延续）
                if served != name:
                    local_vision.add(name)
        except Exception:
            local_vision = None
    return RuntimeView(
        active_services=active,
        cloud_models=dict(getattr(pm.cloud, "cloud_models", None) or {}),
        # P2：冷却端点在选择期排除（reason=cooldown）
        cooling_fingerprints=(cooldowns.cooling_fingerprints()
                              if cooldowns is not None else frozenset()),
        local_vision=(frozenset(local_vision)
                      if local_vision is not None else None),
    )


def _pool_has_cloud_candidates(pool_snap) -> bool:
    return any(c.candidate.kind == "cloud" for c in pool_snap.candidates)


def _ensure_cloud_discovered(pm, pool_snap) -> None:
    """池含云候选时确保云发现（Task 5：后台单飞，不阻塞请求关键路径）。

    发现失败/未完成时云候选按 last-known 状态路由；无 last-known 的
    云候选在 select/transport 层快速明确失败，不等待发现。pm 只提供
    旧签名（无 background 参数）时退回同步调用（兼容）。"""
    ecd = getattr(pm, "ensure_cloud_discovered", None)
    if ecd is None or not _pool_has_cloud_candidates(pool_snap):
        return
    try:
        try:
            ecd(background=True)
        except TypeError:
            ecd()
    except Exception as e:
        log.warning("cloud discovery dispatch failed (%s) — "
                    "cloud candidates use last known state", type(e).__name__)


def _agent_kwargs(handler) -> dict:
    hit = getattr(handler, "_agent_hit", None)
    return {
        "agent": hit.agent if hit else "",
        "ua": hit.ua if hit else "",
        "x_app": (hit.x_app if hit else "") or "",
    }


def _sanitize_error(err) -> str | None:
    """日志安全：上游错误串压平换行并截断，防止大段响应内容/凭证进日志。"""
    if err is None:
        return None
    flat = " ".join(str(err).split())
    return flat[:300]


def _log(pm, handler, *, req_id, key_name, model, status, error=None,
         route=None, cloud_provider=None, usage=None, ttft_ms=None,
         metadata=None):
    usage = usage or {}
    pm.logger.log(RequestLog(
        req_id=req_id, key_name=key_name, model=model,
        status=status, error=_sanitize_error(error), route=route,
        cloud_provider=cloud_provider,
        metadata=metadata or {},
        tokens_in=usage.get("prompt_tokens", 0),
        tokens_in_cached=usage.get("prompt_tokens_cached", 0),
        tokens_out=usage.get("completion_tokens", 0),
        ttft_ms=ttft_ms,
        duration_ms=(time.monotonic() - getattr(handler, "_req_start", time.monotonic())) * 1000,
        **_agent_kwargs(handler),
    ))




def _error_summary(pool_name, protocol, revision, requested_model,
                   outcome_code) -> dict:
    """未到达上游的错误路径 → pool_summary v1 骨架（Task 2 契约：
    attempt 计数为 0、目标为明确 null，outcome 标注失败类别）。"""
    return {"v": 1, "pool": pool_name, "protocol": protocol,
            "config_revision": revision,
            "requested_model": requested_model,
            "first_attempted": None, "final_target": None,
            "attempt_count": 0, "retry_count": 0, "fallback_count": 0,
            "outcome": outcome_code, "attempts": []}


# ── OpenAI 入口 ──

def _send_pool_error_openai(handler, pm, *, req_id, key_name, model, code, message,
                            route=None, metadata=None):
    status, retry = _ERROR_CONTRACT.get(code, (503, True))
    extra = {"Retry-After": str(_RETRY_AFTER_S)} if retry else None
    _log(pm, handler, req_id=req_id, key_name=key_name, model=model,
         status=status, error=code, route=route, metadata=metadata)
    handler._send_json({"error": message, "status": code}, status,
                       extra_headers=extra)


def _no_eligible_message(model: str, sel) -> str:
    """no eligible target 的自解释消息（OpenAI/Anthropic 共用）。

    逐候选列出排除理由；7.10.0 起视觉不再是排除维度，消息只含
    位置/协议/就绪类理由。
    """
    parts = []
    for d in sel.decisions:
        if d.included:
            continue
        parts.append(f"{d.candidate_id}: {d.reason}")
    return (f"No eligible target for {model} "
            f"({', '.join(parts) or 'no candidates'})")


def handle_pool_chat(handler, pm, data, model) -> bool:
    """OpenAI /v1/chat/completions 的 fabric- 池分支。

    Returns:
        True  — 请求已完整处理（含错误响应已发）
        False — 不是池请求，调用方继续原路径
    """
    if not is_pool_name(model):
        return False

    req_id = pm.new_request_id()
    handler._req_start = getattr(handler, "_req_start", None) or time.monotonic()
    auth_header = handler.headers.get("Authorization", "") or handler.headers.get("x-api-key", "")
    key_name = pm.auth.key_name(auth_header) if pm.auth.enabled else "anonymous"

    # 完整逻辑名鉴权 — 不 strip（spec §9.1：不自动扩权，不按短名放行）
    if pm.auth.enabled:
        auth_ok, auth_reason = pm.auth.check(auth_header, model)
        if not auth_ok:
            _log(pm, handler, req_id=req_id, key_name=key_name, model=model,
                 status=401, error=auth_reason)
            handler._send_json({"error": auth_reason, "status": "unauthorized"}, 401)
            return True

    registry = getattr(pm, "pool_registry", None)
    snapshot = registry.snapshot() if registry is not None else None
    pool_snap = _resolve_pool_snap(snapshot, model)
    if pool_snap is None:
        _send_pool_error_openai(
            handler, pm, req_id=req_id, key_name=key_name, model=model,
            code="unknown_pool",
            message=f"Unknown logical model: {model}")
        return True

    _ensure_cloud_discovered(pm, pool_snap)

    sel = select(pool_snap, extract_requirements("openai", data), runtime_view(pm))
    if sel.chosen is None:
        _send_pool_error_openai(
            handler, pm, req_id=req_id, key_name=key_name, model=model,
            code=sel.error or "no_compatible_target",
            message=_no_eligible_message(model, sel))
        return True

    # 7.10.0：用户裁决 — 网关不解析会话历史（不可迁移历史守卫已删）。
    # 历史块是否被目标模型接受由模型/provider 自身处理。

    # 与直连路径对齐（chat_handlers PR-G2）：流式请求透明注入
    # stream_options.include_usage=true — OpenAI SSE 默认不回 usage，
    # 不注入则池流式流量 RequestLog token 记 0。setdefault 语义不覆盖
    # 客户端显式选择；注入先于选路，本地/云候选同享（直连路径同序）。
    # Anthropic 入口无对应缺口：其流恒带 usage（message_start/message_delta）。
    if data.get("stream", False):
        if "stream_options" not in data:
            data["stream_options"] = {}
        data["stream_options"].setdefault("include_usage", True)

    # 统一限流：gate 以逻辑名为键、覆盖所有转发分支（local/ollama/cloud），
    # 避免任何分支绕过 RPM/并发限制（安全审查 2026-10-23 #1）
    budget_start = time.monotonic()   # 排队等待计入预算（§6.3，评审 #7）
    # Task 4：逻辑 gate 等待受池预算约束（不超 deadline，上限仍 30s）—
    # OpenAI 路径此前无 timeout（无界排队可绕过硬截止）
    logical_gate_timeout = _gate_timeout(pool_snap.pool.deadline_ms / 1000.0)
    gate = pm.dual_gate.acquire(model, timeout=logical_gate_timeout)
    if not gate.ok:
        _log(pm, handler, req_id=req_id, key_name=key_name, model=model,
             status=429, error=gate.reason, route=f"pool:{pool_snap.pool.name}")
        handler._send_json(
            {"error": f"Rate limited: {gate.reason}", "status": "rate_limit"}, 429)
        return True
    try:
        pool_name = pool_snap.pool.name

        def transport(cand, remaining):
            if cand.candidate.kind == "local":
                return _attempt_local_openai(handler, pm, data, model=model,
                                             pool=pool_name, cand=cand,
                                             remaining=remaining)
            return _attempt_cloud(handler, pm, data, protocol="openai",
                                  model=model, pool=pool_name, cand=cand,
                                  remaining=remaining)

        # P2：预算内回退循环（统一 max_attempts/deadline，spec §6.2–§6.4）
        outcome = run_attempts(pool_snap.pool, sel.ordered, transport,
                               cooldowns=getattr(pm, "pool_cooldowns", None),
                               deadline_start=budget_start,
                               history=getattr(pm, "pool_history", None))
        _log_failed_attempts(pm, handler, outcome, req_id=req_id,
                             key_name=key_name, model=model)
    finally:
        gate.release()
    _finish_outcome_openai(handler, pm, outcome, req_id=req_id,
                           key_name=key_name, model=model)
    return True


# ── Anthropic 入口 ──

# IFF 错误码 → (HTTP status, Anthropic error type, 是否带 Retry-After)
_ANTHROPIC_CONTRACT = {
    "unknown_pool": (404, "not_found_error", False),
    "no_compatible_target": (400, "invalid_request_error", False),
    "pool_disabled": (503, "overloaded_error", True),
    "no_ready_target": (503, "overloaded_error", True),
    "fallback_disabled": (503, "overloaded_error", True),   # WS2：同上
    "pool_unavailable": (503, "overloaded_error", True),
}


def _send_pool_error_anthropic(handler, pm, *, req_id, key_name, model, code, message,
                               route=None, metadata=None):
    status, err_type, retry = _ANTHROPIC_CONTRACT.get(code, (503, "overloaded_error", True))
    extra = {"Retry-After": str(_RETRY_AFTER_S)} if retry else None
    _log(pm, handler, req_id=req_id, key_name=key_name, model=model,
         status=status, error=code, route=route, metadata=metadata)
    handler._send_json(
        {"type": "error", "error": {"type": err_type, "message": message}},
        status, extra_headers=extra)


def handle_pool_messages(handler, pm, data, model) -> bool:
    """Anthropic /v1/messages 的 fabric- 池分支。

    Returns:
        True  — 请求已完整处理（含错误响应已发）
        False — 不是池请求，调用方继续原路径
    """
    if not is_pool_name(model):
        return False

    req_id = pm.new_request_id()
    handler._req_start = getattr(handler, "_req_start", None) or time.monotonic()
    auth_header = handler.headers.get("Authorization", "") or handler.headers.get("x-api-key", "")
    key_name = pm.auth.key_name(auth_header) if pm.auth.enabled else "anonymous"

    if pm.auth.enabled:
        auth_ok, auth_reason = pm.auth.check(auth_header, model)
        if not auth_ok:
            # 鉴权失败走标准 401 信封（authentication_error）
            _log(pm, handler, req_id=req_id, key_name=key_name, model=model,
                 status=401, error=auth_reason)
            handler._send_json(
                {"type": "error",
                 "error": {"type": "authentication_error", "message": auth_reason}},
                401)
            return True

    registry = getattr(pm, "pool_registry", None)
    snapshot = registry.snapshot() if registry is not None else None
    pool_snap = _resolve_pool_snap(snapshot, model)
    if pool_snap is None:
        _send_pool_error_anthropic(
            handler, pm, req_id=req_id, key_name=key_name, model=model,
            code="unknown_pool",
            message=f"Unknown logical model: {model}")
        return True

    _ensure_cloud_discovered(pm, pool_snap)

    sel = select(pool_snap, extract_requirements("anthropic", data), runtime_view(pm))
    if sel.chosen is None:
        _send_pool_error_anthropic(
            handler, pm, req_id=req_id, key_name=key_name, model=model,
            code=sel.error or "no_compatible_target",
            message=_no_eligible_message(model, sel))
        return True

    # 7.10.0：用户裁决 — 网关不解析会话历史（不可迁移历史守卫已删）。

    # 统一限流（同 OpenAI 路径；Anthropic 直连路径带 30s 等待语义，保持一致）
    budget_start = time.monotonic()   # 排队等待计入预算（§6.3，评审 #7）
    # Task 4：逻辑 gate 等待受池预算约束（Anthropic 路径原固定 30s）
    gate = pm.dual_gate.acquire(
        model, timeout=_gate_timeout(pool_snap.pool.deadline_ms / 1000.0))
    if not gate.ok:
        _log(pm, handler, req_id=req_id, key_name=key_name, model=model,
             status=429, error=gate.reason, route=f"pool:{pool_snap.pool.name}")
        handler._send_json(
            {"type": "error",
             "error": {"type": "rate_limit_error",
                       "message": f"Rate limited: {gate.reason}"}},
            429)
        return True
    try:
        pool_name = pool_snap.pool.name

        def transport(cand, remaining):
            if cand.candidate.kind == "local":
                return _attempt_local_anthropic(handler, pm, data, model=model,
                                                pool=pool_name, cand=cand,
                                                auth_header=auth_header,
                                                remaining=remaining)
            return _attempt_cloud(handler, pm, data, protocol="anthropic",
                                  model=model, pool=pool_name, cand=cand,
                                  remaining=remaining)

        outcome = run_attempts(pool_snap.pool, sel.ordered, transport,
                               cooldowns=getattr(pm, "pool_cooldowns", None),
                               deadline_start=budget_start,
                               history=getattr(pm, "pool_history", None))
        _log_failed_attempts(pm, handler, outcome, req_id=req_id,
                             key_name=key_name, model=model)
    finally:
        gate.release()
    _finish_outcome_anthropic(handler, pm, outcome, req_id=req_id,
                              key_name=key_name, model=model)
    return True


# ── P2 单候选传输（返回 AttemptResult；客户端写只发生在成功/已提交路径） ──

def _log_failed_attempts(pm, handler, outcome, *, req_id, key_name, model):
    """spec §9.2：逐 attempt 结构化观测 — 失败尝试进进程日志。

    不写 RequestLog（终审 #15）：attempt 行会污染请求计数与费用归属
    （metrics 按行聚合，一次池请求的失败尝试不是独立请求）。
    req_id 把进程日志与最终那条 RequestLog 行关联起来。
    """
    for rec in getattr(outcome, "attempts", None) or ():
        if rec.ok:
            continue
        log.warning("pool attempt failed: req=%s pool_model=%s ordinal=%d "
                    "target=%s status=%s committed=%s admitted=%s "
                    "retry_after=%s error=%s route=%s",
                    req_id, model, rec.ordinal, rec.candidate_id,
                    rec.status, rec.committed, rec.admitted,
                    rec.retry_after, rec.error, rec.route)


def _gate_timeout(remaining: float | None) -> float:
    """物理/逻辑门等待上限：受剩余预算约束（终审 #7 + Task 4 绝对截止）。

    剩余耗尽 → 0（立即失败，不再保底 1s — 那会让每段等待超出总预算）；
    remaining=None（非池路径）保持 30s 兼容默认。"""
    if remaining is None:
        return 30.0
    return max(0.0, min(30.0, float(remaining)))


def _attempt_local_openai(handler, pm, data, *, model, pool, cand,
                          remaining=None) -> AttemptResult:
    """本地候选（OpenAI 入站）：ready_only，绝不调用 ensure_service。

    suppress 模式（终审 I6）：动作表状态（401/403/429/5xx，501 除外）不
    直发客户端，未提交携带真实状态返回 → run_attempts 冷却/等待/回退；
    非回退类（400/404/413/422/501）保留 PR-14 直发 committed 语义（终止
    不回退）。ollama 引擎走同一 OpenAI 兼容端点（/v1/chat/completions，
    终审 #13）— 不再调 handle_ollama_native（该路径无返回信号）。

    已知不对称（cross-review 2026-11-04，文档化不改码）：OpenAI 本地候选
    没有 parallel_tool_use_not_supported 故障转移 — 引擎 400 直发客户端并
    记为成功提交（PR-14 冻结）；不兼容信号机制仅存在于 Anthropic 本地路径
    （forward_anthropic_local suppress 契约）。
    """
    route = f"pool:{pool}/local:{cand.candidate.model_name}"
    c = cand.candidate
    model_obj = pm.mgr.find_model_by_served_name(c.model_name)
    if model_obj is None or model_obj.name not in pm.mgr.active_services:
        # select 后的竞态窗口（模型刚好被停）— 不自动启动；未提交、零上游调用
        return AttemptResult(status=None, route=route,
                             error=f"local target '{c.model_name}' is no longer active")

    data["model"] = model_obj.served_name or c.model_name
    stream = bool(data.get("stream", False))

    # 物理目标容量门（spec §8，评审 #16）：同一物理目标跨池/跨直连共享并发
    # 预算 — 键 = served_name（与直连路由一致）。acquire_target 只占
    # per-model 并发，不双扣外层已计费的 RPM/全局并发（终审 #8）。
    # 门先于端口预留（终审 #14）：失败时不占用副本端口。
    # 评审 nit 1：门等待最多 min(30, remaining)，转发 timeout 必须用门后
    # 重算的剩余——用门前 stale 值最坏 ≈2×remaining，突破池总预算。
    deadline_at = (time.monotonic() + remaining) if remaining is not None else None
    gate = pm.dual_gate.acquire_target(c.model_name, timeout=_gate_timeout(remaining))
    if not gate.ok:
        return AttemptResult(admitted=False, route=route,
                             error=f"physical target '{c.model_name}' rate "
                                   f"limited: {gate.reason}")
    if deadline_at is not None:
        remaining = max(0.0, deadline_at - time.monotonic())
    try:
        target_port = pm.get_target_port(c.model_name)
        if not target_port:
            return AttemptResult(status=None, route=route,
                                 error=f"local target '{c.model_name}' has no available port")

        _normalize_tools_for_openai(data)
        body = json.dumps(data).encode("utf-8")
        upstream_path = _ENGINE_API_PATHS.get(model_obj.type, "/v1/chat/completions")

        # 池请求不写响应缓存（映射变化后旧答案不可复用，spec §9.3）。
        # model_name 必须是真实模型名 — _forward_request 以它释放副本配额。
        # Task 3：结构化结果 — 布尔"已交付"不再等同 ok（非 2xx 直发/流中断
        # 如实分类），真实状态/流分类保留给动作表。
        # 终审 I6：suppress 模式 — 动作表状态（401/403/429/5xx-except-501）
        # 不直发客户端，未提交返回交动作表冷却/等待/回退；与云候选及
        # Anthropic 本地路径契约对齐。PR-14 非回退类直发语义不变。
        fx = _forward_request_ex(handler, pm, target_port, body, stream,
                                 model_name=model_obj.name,
                                 upstream_path=upstream_path,
                                 cache_body=None, timeout=remaining,
                                 suppress_client_errors=True)
        if not fx["committed"]:
            if fx["status"] is not None:
                # 动作表状态被抑制：携带真实状态/Retry-After 供回退决策
                return AttemptResult(ok=False, committed=False,
                                     status=fx["status"], route=route,
                                     error=fx["error"],
                                     retry_after=fx.get("retry_after"))
            return AttemptResult(status=None, route=route, error=fx["error"])
        if fx["ok"]:
            return AttemptResult(ok=True, status=fx["status"], committed=True,
                                 route=route, usage=fx["usage"] or {},
                                 ttft_ms=fx["ttft_ms"],
                                 stream_state=fx["stream_state"])
        # 已提交失败（非 2xx 直发/流中断）→ 终止不回退，不写第二信封
        return AttemptResult(ok=False, committed=True, status=fx["status"],
                             route=route,
                             error=fx["error"] or "upstream_error",
                             usage=fx["usage"] or {}, ttft_ms=fx["ttft_ms"],
                             stream_state=fx["stream_state"])
    finally:
        gate.release()


def _attempt_local_anthropic(handler, pm, data, *, model, pool, cand,
                             auth_header, remaining=None) -> AttemptResult:
    """本地候选（Anthropic 入站）：ready_only，suppress 模式取 CloudResult 信号。

    forward_anthropic_local(suppress_client_errors=True) 返回 CloudResult：
    - committed=False → 未写客户端（连接失败/可重试状态）→ 切下一候选
    - committed=True + status=200 → 已交付
    - committed=True + 其他状态 → 已直发（committed → 终止）
    """
    route = f"pool:{pool}/local:{cand.candidate.model_name}"
    c = cand.candidate
    model_obj = pm.mgr.find_model_by_served_name(c.model_name)
    if model_obj is None or model_obj.name not in pm.mgr.active_services:
        return AttemptResult(status=None, route=route,
                             error=f"local target '{c.model_name}' is no longer active")

    data["model"] = model_obj.served_name or c.model_name

    # 物理目标容量门（同 OpenAI 本地候选，spec §8；终审 #8/#14）
    gate = pm.dual_gate.acquire_target(c.model_name, timeout=_gate_timeout(remaining))
    if not gate.ok:
        return AttemptResult(admitted=False, route=route,
                             error=f"physical target '{c.model_name}' rate "
                                   f"limited: {gate.reason}")
    try:
        result = forwarder.forward_anthropic_local(
            handler, pm, data, auth_header, model_obj, model,
            suppress_client_errors=True, timeout=remaining)
    finally:
        gate.release()
    committed = getattr(result, "committed", False)
    status = getattr(result, "status", None)
    upstream_code = getattr(result, "upstream_code", None)
    if (not committed and status == 400
            and upstream_code in _INCOMPATIBLE_UPSTREAM_CODES):
        # 引擎能力不匹配（如 disable_parallel_tool_use 被拒）→ 本候选对
        # 本请求不可服务，标记不兼容切下一候选（pool_forward 动作表外信号，
        # 不冷却端点）。真实状态/错误保留供 _log_failed_attempts 观测。
        return AttemptResult(ok=False, committed=False, status=status,
                             incompatible=True, route=route,
                             error=getattr(result, "error", None),
                             retry_after=getattr(result, "retry_after", None))
    if committed and status == 200 and not getattr(result, "error", None):
        return AttemptResult(ok=True, status=200, committed=True, route=route,
                             usage=getattr(handler, "_usage", {}) or {},
                             ttft_ms=getattr(handler, "_ttft_ms", None))
    if committed:
        return AttemptResult(ok=False, committed=True, status=status, route=route,
                             error=getattr(result, "error", None))
    # 未提交失败：保留状态/Retry-After 供回退决策（429 等待、5xx 重试）
    return AttemptResult(ok=False, committed=False, status=status, route=route,
                         error=getattr(result, "error", None),
                         retry_after=getattr(result, "retry_after", None))


def _attempt_cloud(handler, pm, data, *, protocol, model, pool, cand,
                   remaining=None) -> AttemptResult:
    """云候选：suppress 模式取真实状态码/Retry-After，失败不写客户端。"""
    c = cand.candidate
    route = f"pool:{pool}/cloud:{c.provider}/{c.model_id}"
    provider_cfg = pm.cloud.get_provider_config(c.provider)
    cloud_model = pm.cloud.cloud_models.get(f"{c.provider}/{c.model_id}")
    if provider_cfg is None or cloud_model is None:
        return AttemptResult(
            status=None, route=route,
            error=f"cloud target '{c.provider}/{c.model_id}' unavailable")

    # 快照路由（终审 #5）：mid-flight 请求用编译期捕获的端点，不读 live
    # provider 配置 — provider 热更新不得改变已选中候选的目标。
    # 7.12.48 池桥修复：openai-only 上游（无 anthropic_base）的 anthropic
    # 请求经转换桥执行（与 /v1/messages 直连三分叉同语义）—— 桥的物理
    # 端点是 openai_base，快照键随之切到 openai_base。
    use_bridge = (
        protocol == "anthropic"
        and not provider_cfg.anthropic_base
        and bool(provider_cfg.openai_base)
        and bool(getattr(cloud_model, "anthropic_available", False)))
    snap_key = "openai_base" if use_bridge else f"{protocol}_base"
    snap_base = (cand.route or {}).get(snap_key) if cand.route else None
    if snap_base:
        provider_cfg = copy.copy(provider_cfg)
        setattr(provider_cfg, snap_key, snap_base)

    data["model"] = c.model_id

    # 物理目标容量门（spec §8）：键 = provider/model_id（与云直连一致；
    # 终审 #8 acquire_target / 终审 #7 等待受剩余预算约束）。评审 nit 1：
    # 门后重算剩余再作转发 timeout，同本地路径。
    deadline_at = (time.monotonic() + remaining) if remaining is not None else None
    gate = pm.dual_gate.acquire_target(f"{c.provider}/{c.model_id}",
                                       timeout=_gate_timeout(remaining))
    if not gate.ok:
        return AttemptResult(admitted=False, route=route,
                             error=f"cloud target '{c.provider}/{c.model_id}' "
                                   f"rate limited: {gate.reason}")
    if deadline_at is not None:
        remaining = max(0.0, deadline_at - time.monotonic())
    try:
        if use_bridge:
            # 桥执行（suppress/timeout 契约与 forward_to_cloud 对齐：
            # 失败不写客户端，CloudResult 带状态/Retry-After 供池层决策）
            result = forward_anthropic_via_cloud_openai(
                handler, data, provider_cfg, cloud_model,
                original_model=model, suppress_client_errors=True,
                timeout=remaining)
        else:
            result = forwarder.forward_to_cloud(
                handler, data, provider_cfg, cloud_model,
                protocol=protocol, original_model=model,
                suppress_client_errors=True, timeout=remaining)
    finally:
        gate.release()
    committed = getattr(result, "committed", True)
    if committed and (result.status or 0) == 200 and not result.error:
        return AttemptResult(ok=True, status=200, committed=True, route=route,
                             usage=result.usage or {},
                             ttft_ms=result.ttft_ms)
    return AttemptResult(ok=False, committed=committed, status=result.status,
                         error=result.error, route=route,
                         retry_after=getattr(result, "retry_after", None),
                         usage=result.usage or {}, ttft_ms=result.ttft_ms)


# ── 结果处理（记日志 + 按入站协议发信封；已提交不写第二份信封） ──

def _finish_outcome_openai(handler, pm, outcome, *, req_id, key_name, model,
                           pool_summary=None):
    # 物理身份（终审 #15）：成功/已提交行的 model/cloud_provider 按实际目标
    # 填写（local=served_name / cloud=model_id）— 费用归因按物理模型计价；
    # 逻辑名只出现在 route。pool_unavailable 走 _send_pool_error_*（逻辑名）。
    phys = outcome.physical_model or model
    prov = outcome.cloud_provider
    meta = {"pool_summary": pool_summary} if pool_summary else None
    if outcome.ok:
        _log(pm, handler, req_id=req_id, key_name=key_name, model=phys,
             status=200, route=outcome.route, usage=outcome.usage,
             ttft_ms=outcome.ttft_ms, cloud_provider=prov, metadata=meta)
    elif outcome.committed:
        # 响应已提交（含流中断/上游错误已直发）→ 只记日志（spec §6.4）。
        # error 用固定错误码（终审 #16）：上游错误体可能含敏感内容，明细只
        # 进进程日志（_log_failed_attempts），不入 RequestLog
        _log(pm, handler, req_id=req_id, key_name=key_name, model=phys,
             status=outcome.status or 502,
             error=f"upstream_http_{outcome.status or 502}",
             route=outcome.route, cloud_provider=prov, metadata=meta)
    elif outcome.status is not None:
        # 非回退类上游错误（400/404/422 等）→ 按上游状态返回明确错误。
        # 信封与日志都用固定文案/错误码（评审 #10、终审 #16）：上游错误体
        # 只进进程日志，不回传客户端、不入 RequestLog
        _log(pm, handler, req_id=req_id, key_name=key_name, model=phys,
             status=outcome.status,
             error=f"upstream_http_{outcome.status}",
             route=outcome.route, cloud_provider=prov, metadata=meta)
        handler._send_json(
            {"error": f"upstream returned HTTP {outcome.status}",
             "status": "upstream_error"}, outcome.status)
    else:
        _send_pool_error_openai(
            handler, pm, req_id=req_id, key_name=key_name, model=model,
            code="pool_unavailable",
            message=f"All targets failed for {model}",
            route=f"pool:{pool_summary['pool']}" if pool_summary else None,
            metadata=meta)


# 上游 HTTP 状态 → Anthropic error type（非回退类终止错误的信封）
_ANTHROPIC_STATUS_TYPE = {
    400: "invalid_request_error",
    404: "invalid_request_error",
    413: "request_too_large",
    422: "invalid_request_error",
    429: "rate_limit_error",
}


def _finish_outcome_anthropic(handler, pm, outcome, *, req_id, key_name, model,
                              pool_summary=None):
    # 物理身份 + 固定错误码 — 同 _finish_outcome_openai（终审 #15/#16）
    phys = outcome.physical_model or model
    prov = outcome.cloud_provider
    meta = {"pool_summary": pool_summary} if pool_summary else None
    if outcome.ok:
        _log(pm, handler, req_id=req_id, key_name=key_name, model=phys,
             status=200, route=outcome.route, usage=outcome.usage,
             ttft_ms=outcome.ttft_ms, cloud_provider=prov, metadata=meta)
    elif outcome.committed:
        _log(pm, handler, req_id=req_id, key_name=key_name, model=phys,
             status=outcome.status or 502,
             error=f"upstream_http_{outcome.status or 502}",
             route=outcome.route, cloud_provider=prov, metadata=meta)
    elif outcome.status is not None:
        # 固定文案回客户端（评审 #10）：上游错误体只进进程日志，
        # 不入信封、不入 RequestLog（终审 #16）
        _log(pm, handler, req_id=req_id, key_name=key_name, model=phys,
             status=outcome.status,
             error=f"upstream_http_{outcome.status}",
             route=outcome.route, cloud_provider=prov, metadata=meta)
        err_type = _ANTHROPIC_STATUS_TYPE.get(outcome.status, "api_error")
        handler._send_json(
            {"type": "error",
             "error": {"type": err_type,
                       "message": f"upstream returned HTTP {outcome.status}"}},
            outcome.status)
    else:
        _send_pool_error_anthropic(
            handler, pm, req_id=req_id, key_name=key_name, model=model,
            code="pool_unavailable",
            message=f"All targets failed for {model}",
            route=f"pool:{pool_summary['pool']}" if pool_summary else None,
            metadata=meta)

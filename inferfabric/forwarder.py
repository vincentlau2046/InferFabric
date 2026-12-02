"""
inferfabric/forwarder.py — Forwarding logic extracted from ProxyHandler.

All functions accept a `handler` parameter (ProxyHandler instance) and
use its HTTP response methods (send_response, send_header, end_headers,
wfile.write, wfile.flush) to send data to the client.
"""

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPConnection
from urllib.request import Request
from urllib.error import HTTPError as _HTTPError

from inferfabric.config import (
    UPSTREAM_LOCAL_RETRIES,
    exponential_backoff,
    should_retry_on_status,
)
from inferfabric import outbound_credentials
from inferfabric.egress import NO_PROXY_OPENER
from inferfabric.proxy.sse_buffer import SSELineBuffer, first_token_ttft_cb
from inferfabric.proxy.usage import normalize_usage

# Keep this transport injectable without changing Python's global opener (#78).
urlopen = NO_PROXY_OPENER.open

# 云端转发显式 User-Agent：urllib 默认的 "Python-urllib/3.x" 会被
# Cloudflare 判为封禁签名 → 403 error code 1010（实测：不带头/curl UA/自定义 UA 均 200）。
# 仅作用于云分支（本地转发路径不受影响）。
_CLOUD_UA = "inferfabric/6.1.6"


@dataclass
class CloudResult:
    """cloud 路由请求结果 — 供 RequestLog 补全"""
    status: int | None = 200
    # {prompt_tokens, prompt_tokens_cached, completion_tokens}（normalize_usage 口径）
    usage: dict = field(default_factory=dict)
    ttft_ms: float | None = None
    duration_ms: float = 0.0
    error: str | None = None
    # P2（model_pool）：suppress 模式下失败未写客户端 → committed=False；
    # 成功路径（send_json/流式）已交付 → True。默认 True 不影响既有调用方。
    committed: bool = True
    # 429 时上游 Retry-After 秒数（suppress 模式读取，供池层预算内等待）
    retry_after: float | None = None
    # suppress 模式下上游 4xx body 的 error.code（如 NInfer 的
    # parallel_tool_use_not_supported）— 供池层区分「候选能力不匹配」与
    # 「请求畸形」（前者可切候选，后者终止不回退）。None = 未解析到 code
    upstream_code: str | None = None

log = logging.getLogger("inferfabric.forwarder")


def _upstream_error_code(raw: bytes) -> str | None:
    """从上游错误响应 body 提取 error.code（Anthropic 错误信封形状）。

    suppress 模式专用：body 在丢弃前解析一次，供池层区分「候选能力不匹配」
    （如 NInfer parallel_tool_use_not_supported → 切候选）与「请求畸形」
    （终止不回退）。任何解析失败 → None（契约：无 code 不改变池层行为）。
    """
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except Exception:
        return None
    err = parsed.get("error") if isinstance(parsed, dict) else None
    if isinstance(err, dict):
        code = err.get("code")
        if isinstance(code, str) and code:
            return code
    return None


def _retry_after_seconds(headers) -> float | None:
    """从响应头解析 Retry-After 秒数；缺失/非法/超长 → None（调用方用默认值）。

    支持 RFC 7231 两种格式：延迟秒数（"120"）与 HTTP-date（终审 #12 —
    部分 provider 返回日期形式，float() 解析会静默丢弃 → 池层拿不到
    等待时长）。HTTP-date 取 (date - now) 秒数；过去/超 1h → None。
    """
    if not headers:
        return None
    try:
        raw = headers.get("Retry-After") if hasattr(headers, "get") else None
        if raw is None:
            return None
        try:
            val = float(raw)
        except (TypeError, ValueError):
            # HTTP-date 形式
            dt = parsedate_to_datetime(str(raw))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            val = (dt - datetime.now(timezone.utc)).total_seconds()
        return val if 0 <= val <= 3600 else None
    except (TypeError, ValueError, OverflowError):
        return None


# ── Local model type filter ──

LOCAL_LLM_TYPES = {"llm", "vl", "omni"}


# ── Response helpers ──


def send_json(handler, body_d, status=200, extra_headers=None):
    """Send JSON response with CORS headers."""
    body = json.dumps(body_d, ensure_ascii=False).encode()
    try:
        handler.send_response(status)
        if extra_headers:
            for k, v in extra_headers.items():
                if v is None:
                    continue
                handler.send_header(k, str(v))
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Connection", "close")
        handler.send_header("Access-Control-Allow-Origin", "*")
        handler.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        handler.send_header("Access-Control-Allow-Headers", "Content-Type")
        handler.end_headers()
        handler.wfile.write(body)
        handler.wfile.flush()
        # Connect（F10）单响应守卫用：body 已发出，路由层不再重发第二个响应
        try:
            handler._responded = True
        except AttributeError:
            pass  # 个别假 handler 用 __slots__；守卫层 getattr 默认即 False
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass


def _parsed_or_400(handler, parsed):
    """Shared null-body guard (PR3 review I9): a parsed JSON ``null`` used to
    return None WITHOUT any reply — threaded dispatch then closed the
    connection silently and every handler's ``if data is None: return``
    contract silently swallowed the request. Reply 400 once, keep the
    None-means-replied contract intact."""
    if parsed is None:
        send_json(handler, {"error": "Invalid JSON: body must be a JSON object"}, 400,
                  extra_headers={"Cache-Control": "no-store"})
        return None
    return parsed


def read_body(handler):
    """Read and parse JSON request body. Returns dict or None on error (a
    reply has always been sent when None returns)."""
    try:
        cl = handler.headers.get("Content-Length")
        if cl is None:
            # No Content-Length (e.g. chunked transfer encoding) — read all
            raw = handler.rfile.read()
            return _parsed_or_400(handler, json.loads(raw)) if raw else {}
        size = int(cl)
        if size == 0:
            return {}
        if size > 100 * 1024 * 1024:  # 100MB limit (matches engine capability)
            send_json(handler, {"error": "payload too large (max 100MB)"}, 413,
                      extra_headers={"Cache-Control": "no-store"})
            return None
        raw = handler.rfile.read(size)
        return _parsed_or_400(handler, json.loads(raw))
    except (json.JSONDecodeError, ValueError) as e:
        send_json(handler, {"error": f"Invalid JSON: {e}"}, 400,
                  extra_headers={"Cache-Control": "no-store"})
        return None


# ── Stream forwarding ──


# #42：提交后 socket idle 的本地默认（原双处硬编码 300 收敛为单一常量）——
# forwarder 两处（make_conn 非池缺省 / 本地 Anthropic relax）与
# chat_handlers._forward_request_ex 共用；monkeypatch 本常量即改全部生效值
LOCAL_STREAM_IDLE_TIMEOUT = 300


def _effective_post_commit_idle(idle_timeout, remaining=None):
    """committed 后 socket idle 超时的统一取值。

    = max(remaining, idle_timeout)：deadline 更长时不得被 idle 常量或
    provider timeout 静默收紧（#41 审查 nit：原实现云端取 provider_cfg.timeout、
    本地硬编码 300，deadline 更长时反向缩短保护窗）。idle_timeout 未配置
    （None，如云端 provider 未设 timeout）→ 本地默认 + warning —— 此前
    float(None) TypeError 被 except 吞掉，relax 静默失效（#42）。
    """
    if idle_timeout is None:
        log.warning("post-commit idle timeout not configured — falling back "
                    "to LOCAL_STREAM_IDLE_TIMEOUT=%ss", LOCAL_STREAM_IDLE_TIMEOUT)
        idle_timeout = LOCAL_STREAM_IDLE_TIMEOUT
    if remaining is not None:
        return max(remaining, idle_timeout)
    return idle_timeout


def _relax_post_commit_timeout(resp, idle_timeout, sock=None) -> None:
    """committed 流读取与池剩余预算解耦（2026-11-24 流截断根因）。

    urlopen/HTTPConnection 的 timeout 是 socket 级**任意两次 recv 的最大
    静默间隔**：池路径把它设成「deadline 剩余预算」后，上游 headers 秒回
    （committed=True，§6.4 不可重放）+ 大请求 prefill/长推理期流静默 > 剩余
    → resp.read() TimeoutError → committed 流截断（客户端 Connection lost
    mid-response；request_log 90 条 upstream_http_200+tokens_in=0 实证）。

    headers 已到（即将转发客户端）后把 socket 超时重置为独立 idle timeout
    （经 _effective_post_commit_idle：max(remaining, idle)，未配置回退本地
    默认）；committed 前的 connect/headers 阶段仍由剩余预算保护（排队堆积
    防线，语义不变）。CPython 内部结构拿不到时记 debug 并保留原超时
    （退回旧行为，不阻断转发）—— #42：不再静默。
    """
    target = sock
    if target is None:
        try:
            target = resp.fp.raw._sock    # urllib HTTPResponse: fp → SocketIO._sock
        except Exception:
            log.debug("post-commit relax: cannot reach upstream socket "
                      "(non-standard response object) — keeping original timeout")
            return
    try:
        if idle_timeout is None:
            log.warning("post-commit relax: idle_timeout is None — falling "
                        "back to LOCAL_STREAM_IDLE_TIMEOUT=%ss",
                        LOCAL_STREAM_IDLE_TIMEOUT)
            idle_timeout = LOCAL_STREAM_IDLE_TIMEOUT
        target.settimeout(float(idle_timeout))
    except Exception as e:
        log.debug("post-commit relax failed (keeping original timeout): %s", e)


def pipe_stream_response(handler, resp, sse_buf=None):
    """Pipe SSE stream response to client (CCR-style streaming).

    sse_buf (optional): SSELineBuffer 旁路观察器 — 每个 chunk 写入客户端后
    喂入 buffer 提取 usage；finally 里 flush。不传 sse_buf 时行为与原来完全一致
    （本地 Anthropic 路径不受影响）。
    """
    try:
        handler.send_response(resp.status)
        for h in ("content-type", "cache-control", "x-request-id"):
            val = resp.getheader(h)
            if val:
                handler.send_header(h, val)
        # CORS — required for browser-based clients
        handler.send_header("Access-Control-Allow-Origin", "*")
        handler.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        handler.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, x-api-key, anthropic-version")
        # HTTP/1.1 keep-alive 下，响应体必须自带结束信号：发送
        # Transfer-Encoding: chunked 并按 chunked 分帧写出，否则客户端
        # (Claude/reqwest) 会一直等待 body 结束 → "wait api" 卡住
        handler.send_header("Transfer-Encoding", "chunked")
        handler.end_headers()
    except (BrokenPipeError, ConnectionResetError, OSError):
        # 客户端在 header 阶段就断开 — 关闭上游 resp 避免 socket 泄漏，直接返回
        log.info("Client disconnected before stream headers; closing upstream response")
        resp.close()
        return
    # PR-B: TTFT — 仅在 handler 携带 _req_start 时记录（本地路径）
    # v6.1: sse_buf 挂有首 token 回调时，ttft 以回调为准（首个内容 delta 时刻，
    # 精确到 token）；首 chunk 记录仅作无回调时的兜底（避免在 role / message_start
    # 前言 chunk 上提前记）
    use_token_ttft = (sse_buf is not None
                      and getattr(sse_buf, "_on_first_token", None) is not None)
    ttft_recorded = False
    try:
        while True:
            chunk = resp.read(8192)
            if not chunk:
                break
            try:
                if not ttft_recorded and not use_token_ttft:
                    ttft_recorded = True
                    if hasattr(handler, '_req_start'):
                        handler._ttft_ms = (time.monotonic() - handler._req_start) * 1000
                # chunked 分帧：hex 尺寸前缀 + 数据 + CRLF
                handler.wfile.write(f"{len(chunk):x}\r\n".encode("ascii"))
                handler.wfile.write(chunk)
                handler.wfile.write(b"\r\n")
                handler.wfile.flush()
                # G-1b: 旁路观察 — 零延迟透传不变，喂入 buffer 提取 usage
                if sse_buf is not None:
                    sse_buf.feed(chunk)
            except (BrokenPipeError, ConnectionResetError):
                log.info("Client disconnected during stream forwarding")
                break
        # 终止块 0 大小 chunk：HTTP/1.1 keep-alive 下通知客户端 body 结束
        try:
            handler.wfile.write(b"0\r\n\r\n")
            handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
    finally:
        if sse_buf is not None:
            sse_buf.flush()
        resp.close()


# ── JSON response handling ──


def handle_json_response(handler, resp, model_obj, original_model, data, auth_header, response_cache=None):
    """Handle non-streaming JSON response; caches on success (R5)."""
    resp_status = resp.status
    resp_body = resp.read()
    if resp_status != 200:
        log.warning("Local %s returned %d (non-streaming)",
                    model_obj.name, resp_status)
        data["model"] = original_model
        resp.close()
        send_json(handler, {"error": f"Local model returned {resp_status}"}, 502)
        return
    try:
        result = json.loads(resp_body)
        usage = result.get("usage")
        if usage and isinstance(usage, dict):
            # 双协议归一化（含缓存命中拆分），口径统一见 proxy/usage.py
            handler._usage = normalize_usage(usage)
        send_json(handler, result)
        # R5: 缓存成功的非流式响应
        if response_cache is not None and resp_status == 200:
            try:
                cached_model = original_model or data.get("model", "")
                response_cache.put(cached_model, data, result, handler._usage or {})
            except Exception:
                log.debug("Cache put failed (non-critical)")
    except json.JSONDecodeError:
        send_json(handler, {"error": "invalid response from local model"}, 502)


# ── Cloud provider forwarding (PR-D) ──


def _is_mergeable_tool_addition(block) -> bool:
    """tool_addition 块是否形状合法、可无损合并。

    缺 tool/definition/name 的残缺块无法归位顶层 tools → 视为不可转换，
    原样保留（可无损性纪律：宁可不转换，不产出错误语义）。
    """
    if not isinstance(block, dict) or block.get("type") != "tool_addition":
        return False
    tool = block.get("tool")
    if not isinstance(tool, dict):
        return False
    definition = tool.get("definition")
    if not isinstance(definition, dict):
        return False
    return isinstance(definition.get("name"), str) and bool(definition["name"])


def _content_blocks(msg: dict) -> list:
    """消息 content 归一为块列表（同角色合并用；str → 单 text 块）。"""
    content = msg.get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return list(content)
    return []


def sanitize_anthropic_body(data):
    """剥离 anthropic 请求体中的 tool_addition 块，工具定义无损合并进顶层 tools。

    背景（#141）：Claude Code ≥2.1.333 的「消息内工具声明」把动态添加的工具以
    {"type":"tool_addition","tool":{"type":"tool_definition","definition":…}}
    块内联在 messages[*].content 里；部分上游（如 kimi）的 Anthropic 兼容层
    不认该块类型，回笼统 400 invalid_request_error。转发前做无损等价转换：

    - tool_addition.tool.definition 合并进顶层 tools（按 name 去重，first-wins：
      tools 已有同名定义 → 只移除块，不覆盖既有定义）；
    - 从 content 移除 tool_addition 块；移除后 content 为空 → 丢弃该整条消息；
      由此造成的相邻同角色消息 → 合并 content（Anthropic 要求 user/assistant 交替）；
    - 顶层无 tools 且确有 definition 需合并 → 新建数组。

    纯函数契约：
    - body 不含可处理的 tool_addition → **原对象返回**，json.dumps 逐字节不变；
    - 发生转换时构建新结构返回，不修改传入的 data；
    - 残缺 tool_addition 与其他未知块类型一律原样保留（不可转换不硬转）。
    """
    if not isinstance(data, dict):
        return data
    messages = data.get("messages")
    if not isinstance(messages, list) or not messages:
        return data

    # 快路径：无任何可处理块 → 原样返回（调用方 json.dumps 逐字节不变）
    if not any(
        _is_mergeable_tool_addition(block)
        for msg in messages
        if isinstance(msg, dict) and isinstance(msg.get("content"), list)
        for block in msg["content"]
    ):
        return data

    # 慢路径：收集 definition、重建 messages（不改传入结构）
    existing_tools = data.get("tools")
    new_tools: list = list(existing_tools) if isinstance(existing_tools, list) else []
    merged_names = {
        t.get("name") for t in new_tools
        if isinstance(t, dict) and isinstance(t.get("name"), str)
    }

    new_messages: list = []
    for msg in messages:
        if not isinstance(msg, dict):
            new_messages.append(msg)  # 非法形状原样保留
            continue
        content = msg.get("content")
        if not isinstance(content, list):
            new_messages.append(msg)  # str/None content 不携带块，原样保留
            continue
        kept: list = []
        changed = False
        for block in content:
            if _is_mergeable_tool_addition(block):
                changed = True
                definition = block["tool"]["definition"]
                if definition["name"] not in merged_names:
                    merged_names.add(definition["name"])
                    new_tools.append(definition)
                # 同名已存在 → 只移除块（不覆盖既有定义）
            else:
                kept.append(block)
        if not kept:
            continue  # 移除后 content 为空 → 丢弃整条消息
        new_messages.append(msg if not changed else {**msg, "content": kept})

    # 丢弃消息可能造成相邻同角色 → 合并 content（Anthropic 要求交替）
    alternated: list = []
    for msg in new_messages:
        if (alternated and isinstance(msg, dict)
                and isinstance(alternated[-1], dict)
                and msg.get("role") == alternated[-1].get("role")):
            alternated[-1] = {
                **alternated[-1],
                "content": _content_blocks(alternated[-1]) + _content_blocks(msg),
            }
        else:
            alternated.append(msg)

    return {**data, "messages": alternated, "tools": new_tools}


def forward_to_cloud(handler, data, provider_cfg, cloud_model, protocol="openai", original_model=None,
                     suppress_client_errors: bool = False, timeout: float | None = None):
    """双协议透传：OpenAI → cloud OpenAI endpoint, Anthropic → cloud Anthropic endpoint。

    IFF 不做协议转换，客户端用什么协议发，就往对应的云端端点转发。
    IFF 持有云端凭证，客户端只需 IFF key。

    suppress_client_errors=True（P2 model_pool 传输边界）：单次尝试、失败不写
    客户端、不内层重试，失败装入 CloudResult(committed=False)；成功路径行为
    不变（send_json/流式直发，committed=True）。默认 False 时与本函数历史
    行为逐字节一致（既有 forwarder 测试即回归证明）。

    Returns CloudResult for request logging (G-1a).
    """
    start = time.monotonic()

    # B1: 协议不匹配 501 附 hint —— 引导客户端改打该 provider 支持的协议端点
    # （只读错误路径，不改请求体/转发核心；单协议 provider 无法透传时给可执行指引）。
    if protocol == "anthropic":
        if not cloud_model.anthropic_available:
            err = f"Provider {provider_cfg.name} does not support Anthropic protocol"
            hint = "该 provider 仅支持 OpenAI 协议，请改用 POST /v1/chat/completions"
            if not suppress_client_errors:
                send_json(handler, {"error": err, "hint": hint}, 501)
            return CloudResult(status=501, error=err, committed=False)
        if not provider_cfg.anthropic_base:
            err = f"Provider {provider_cfg.name} has no Anthropic base configured"
            hint = "该 provider 未配置 Anthropic 端点（anthropic_base），无法以 Anthropic 协议访问"
            if not suppress_client_errors:
                send_json(handler, {"error": err, "hint": hint}, 501)
            return CloudResult(status=501, error=err, committed=False)
        # 双约定兼容（与 _probe_cloud_endpoint 同逻辑）：base 尾带 /v1（预设惯例）
        # → 拼 /messages；裸 base（用户照抄厂商文档）→ 拼 /v1/messages
        #（Anthropic SDK 行业惯例）
        _ab = provider_cfg.anthropic_base.rstrip('/')
        url = (_ab + "/messages") if _ab.endswith("/v1") else (_ab + "/v1/messages")
        # F6 出站账号选择（M3 T5 占位）：能力/端点校验通过后、组装鉴权前
        # 调用一次；默认恒等透传，重试沿用同值（headers 在重试循环外组装）。
        _outbound_key = outbound_credentials.select_outbound_api_key(
            provider_name=provider_cfg.name,
            configured_api_key=provider_cfg.api_key)
        # #141：Claude Code ≥2.1.333 的消息内工具声明（tool_addition 块）会被
        # 部分上游（kimi）的 Anthropic 兼容层拒以笼统 400 —— 转发前剥离内联块、
        # 工具定义无损合并进顶层 tools；无 tool_addition 时逐字节不变。
        data = sanitize_anthropic_body(data)
        headers = {
            "Content-Type": "application/json",
            "x-api-key": _outbound_key,
            "User-Agent": _CLOUD_UA,
        }
    else:  # openai
        if not cloud_model.openai_available:
            err = f"Provider {provider_cfg.name} does not support OpenAI protocol"
            hint = "该 provider 仅支持 Anthropic 协议，请改用 POST /v1/messages"
            if not suppress_client_errors:
                send_json(handler, {"error": err, "hint": hint}, 501)
            return CloudResult(status=501, error=err, committed=False)
        if not provider_cfg.openai_base:
            err = f"Provider {provider_cfg.name} has no OpenAI base configured"
            hint = "该 provider 未配置 OpenAI 端点（openai_base），无法以 OpenAI 协议访问"
            if not suppress_client_errors:
                send_json(handler, {"error": err, "hint": hint}, 501)
            return CloudResult(status=501, error=err, committed=False)
        url = f"{provider_cfg.openai_base.rstrip('/')}/chat/completions"
        # F6 出站账号选择（M3 T5 占位）：同上，单次调用、重试沿用。
        _outbound_key = outbound_credentials.select_outbound_api_key(
            provider_name=provider_cfg.name,
            configured_api_key=provider_cfg.api_key)
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {_outbound_key}",
            "User-Agent": _CLOUD_UA,
        }

    # Override model with cloud model_id
    if original_model and data.get("model") != cloud_model.model_id:
        data["model"] = cloud_model.model_id

    was_stream = data.get("stream", False)
    body = json.dumps(data).encode("utf-8")

    # R2: 云端转发退避重试（3 次尝试，0.5s/1s/2s 指数退避）
    # P2 suppress 模式：单次尝试，退避/重试交由池层统一预算（spec §6.3）
    max_retries = 1 if suppress_client_errors else 3
    last_error = None
    # P2 安全边界：客户端响应是否已开始输出（headers/首块已写）。
    # committed 后的任何失败都不可重放/不可再写第二信封（spec §6.4）。
    committed = False
    for attempt in range(max_retries):
        try:
            req = Request(url, data=body, headers=headers, method="POST")
            # timeout = 池路径剩余预算（终审 #7）；None = provider 默认（PR-14 原行为）
            resp = urlopen(req, timeout=timeout if timeout is not None else provider_cfg.timeout)

            # suppress 模式：可重试状态（429/5xx）不内层重试、不写客户端，
            # 原样装进结果交池层按动作表处理（429 携带 Retry-After）
            if suppress_client_errors and should_retry_on_status(resp.status):
                retry_after = (_retry_after_seconds(resp.headers)
                               if resp.status == 429 else None)
                try:
                    resp.read()
                except Exception:
                    pass
                resp.close()
                return CloudResult(
                    status=resp.status,
                    error=f"Cloud provider returned HTTP {resp.status}",
                    committed=False,
                    retry_after=retry_after,
                    duration_ms=(time.monotonic() - start) * 1000,
                )

            # Retryable status (429/5xx) → close and backoff
            if should_retry_on_status(resp.status) and attempt < max_retries - 1:
                log.warning(
                    "Cloud %s returned HTTP %d (attempt %d/%d), retrying in %.1fs...",
                    provider_cfg.name, resp.status, attempt + 1, max_retries,
                    exponential_backoff(attempt),
                )
                resp.close()
                time.sleep(exponential_backoff(attempt))
                continue

            if was_stream:
                # v6.1: TTFT = 首个内容 token（回调记 handler._ttft_ms），
                # 不再用 HTTP header 到达时刻（header 早于 prefill 完成，语义错误）
                committed = True   # headers 即将发出 — 此后失败不可重放（§6.4）
                if timeout is not None:
                    # committed 后流读取解耦剩余预算（2026-11-24 截断根因）；
                    # timeout=None（非池路径）保持 PR-14 原行为。
                    # #42：idle = max(remaining, provider timeout) —— deadline
                    # 更长时不得被 provider timeout 收紧；未配置（None）→
                    # 本地默认 + 日志（不再 float(None) 静默失效）
                    _relax_post_commit_timeout(
                        resp, _effective_post_commit_idle(provider_cfg.timeout,
                                                          remaining=timeout))
                sse_buf = SSELineBuffer(first_token_ttft_cb(handler))
                pipe_stream_response(handler, resp, sse_buf)
                return CloudResult(
                    status=200,
                    usage=dict(sse_buf.usage),
                    ttft_ms=getattr(handler, "_ttft_ms", None),
                    duration_ms=(time.monotonic() - start) * 1000,
                )
            else:
                resp_body = resp.read()
                result = json.loads(resp_body)
                resp.close()
                committed = True   # send_json 原子交付客户端
                send_json(handler, result)
                # 双协议归一化（含缓存命中拆分）— CloudResult.usage 携带
                # prompt_tokens / prompt_tokens_cached / completion_tokens
                usage = normalize_usage(result.get("usage", {}))
                # v6.1: 非流式无「首 token」语义（header 到达 ≈ 总耗时），
                # 保持 ttft None（→ 请求日志 ttft_ms NULL，与本地非流式路径一致）
                return CloudResult(
                    status=200,
                    usage=usage,
                    ttft_ms=None,
                    duration_ms=(time.monotonic() - start) * 1000,
                )
        except _HTTPError as e:
            if suppress_client_errors:
                # suppress（池路径）：错误体读取本身可能断连（截断的 5xx）→
                # 空体降级，不让 IncompleteRead 逃逸取代可分类的状态码
                # （评审 #11）。单次尝试：真实状态码原样上交（池层按
                # 401/403/429/4xx/5xx 分类），不写客户端
                try:
                    error_body = e.read().decode("utf-8", errors="replace")
                except Exception:
                    error_body = ""
                try:
                    e.close()
                except Exception:
                    pass
                return CloudResult(
                    status=e.code,
                    error=f"Cloud provider error ({e.code}): {error_body[:500]}",
                    committed=False,
                    retry_after=(_retry_after_seconds(getattr(e, "headers", None))
                                 if e.code == 429 else None),
                    duration_ms=(time.monotonic() - start) * 1000,
                )
            # 默认路径：PR-14 冻结 — 与基线逐字节一致（终审 #1）
            error_body = e.read().decode("utf-8", errors="replace")
            e.close()
            if should_retry_on_status(e.code) and attempt < max_retries - 1:
                log.warning(
                    "Cloud %s HTTP %d (attempt %d/%d), retrying in %.1fs...",
                    provider_cfg.name, e.code, attempt + 1, max_retries,
                    exponential_backoff(attempt),
                )
                time.sleep(exponential_backoff(attempt))
                continue
            # Non-retryable HTTP error → surface to client
            log.error("Cloud %s returned HTTP %d: %s", provider_cfg.name, e.code, error_body[:200])
            status = e.code if 400 <= e.code < 500 else 502
            err_msg = f"Cloud provider error ({e.code}): {error_body[:500]}"
            send_json(handler, {"error": err_msg}, status)
            return CloudResult(
                status=status,
                error=err_msg,
                duration_ms=(time.monotonic() - start) * 1000,
            )
        except Exception as e:
            if suppress_client_errors and committed:
                # 已开始输出后上游中断 → committed 失败：
                # 不重放、不切候选、不写第二信封（§6.4，安全审查 2026-10-23 #2）。
                # 不插值 str(e)（可携带上游响应片段）— 固定错误码 + 异常类名
                # （安全审查 2026-10-23 #3）
                log.error("Cloud %s stream failed after commit (%s) — truncated",
                          provider_cfg.name, type(e).__name__)
                return CloudResult(
                    status=200,
                    error="upstream_stream_failed_after_commit",
                    committed=True,
                    duration_ms=(time.monotonic() - start) * 1000,
                )
            if attempt < max_retries - 1:
                log.warning(
                    "Cloud %s request failed (attempt %d/%d), retrying in %.1fs...",
                    provider_cfg.name, attempt + 1, max_retries,
                    exponential_backoff(attempt),
                )
                time.sleep(exponential_backoff(attempt))
                continue
            last_error = e

    # All retries exhausted
    log.error("Cloud %s request failed after %d attempts: %s",
              provider_cfg.name, max_retries, last_error)
    err_msg = f"Cloud provider unreachable: {last_error}"
    if suppress_client_errors:
        if committed:
            # 防御兜底：异常路径已在上文返回，此处不应到达；仍按 committed 处理
            return CloudResult(
                status=200, error=err_msg, committed=True,
                duration_ms=(time.monotonic() - start) * 1000,
            )
        # status=None = 连接层失败（池层按「立即切下一候选」处理，不做同目标重试）
        return CloudResult(
            status=None,
            error=err_msg,
            committed=False,
            duration_ms=(time.monotonic() - start) * 1000,
        )
    send_json(handler, {"error": err_msg}, 503)
    return CloudResult(
        status=503,
        error=err_msg,
        duration_ms=(time.monotonic() - start) * 1000,
    )


# ── Local forward with retry chain ──


def forward_anthropic_local(handler, pm, data, auth_header, model_obj, original_model,
                            suppress_client_errors: bool = False, timeout: float | None = None):
    """CCR-style retry chain: local vLLM + exponential backoff → error on exhaustion.

    Returns the upstream HTTP status code once the response is sent to the
    client (200 → success; non-retryable error is surfaced to the client as
    502 by handle_json_response). Returns None when all retries are
    exhausted. The caller (ProxyHandler._forward_local) uses the return
    value to write a RequestLog for the usage statistics.

    suppress_client_errors=True（P2 model_pool 传输边界，终审 #10 契约）：单次
    尝试，返回 CloudResult 而非 int/None —
      - 可重试状态（429/5xx）/非重试 4xx/连接失败 → committed=False、不写
        客户端（429 携带 Retry-After）；终止信封由 dispatch 统一发，杜绝
        「传输层写了一半、池层再写一封」的双信封风险
      - 200 流式 → committed-at-headers（§6.4）；200 非流式 → 先读 body
        再 committed（读取失败 = 未提交，可安全切候选）
    默认 False 行为不变（返回 int 状态码 / None）。
    """
    was_stream = data.get("stream", False)
    data["model"] = model_obj.served_name or "vllm_qwen27b"
    body = json.dumps(data).encode("utf-8")

    last_error = None
    # P2 安全边界：已交付客户端的上游状态（None = 未提交）。
    # committed 后的失败返回该状态而非 None — 池层不重放（spec §6.4）。
    committed_status = None
    for attempt in range(1 if suppress_client_errors else UPSTREAM_LOCAL_RETRIES + 1):
        conn = None
        try:
            # timeout = 池路径剩余预算（终审 #7）；None = 既有 300s（PR-14 原行为，
            # #42 收敛为 LOCAL_STREAM_IDLE_TIMEOUT 单一常量）
            conn = HTTPConnection("127.0.0.1", model_obj.port,
                                  timeout=(timeout if timeout is not None
                                           else LOCAL_STREAM_IDLE_TIMEOUT))
            conn.request("POST", "/v1/messages", body=body,
                         headers={"Content-Type": "application/json"})
            resp = conn.getresponse()

            if suppress_client_errors and should_retry_on_status(resp.status):
                # 未提交失败（429/5xx）→ 不写客户端、不退避，状态原样上交
                # 池层按动作表处理（终审 #10：429/503 语义不再丢失）
                raw = b""
                try:
                    raw = resp.read()
                except Exception:
                    pass
                resp.close()
                return CloudResult(
                    status=resp.status,
                    error=f"Local upstream returned HTTP {resp.status}",
                    committed=False,
                    retry_after=(_retry_after_seconds(resp.headers)
                                 if resp.status == 429 else None),
                    upstream_code=_upstream_error_code(raw))

            if should_retry_on_status(resp.status) and attempt < UPSTREAM_LOCAL_RETRIES:
                try:
                    resp.read()
                except Exception:
                    pass
                resp.close()
                delay_s = exponential_backoff(attempt)
                log.warning("Local %s returned %d, retry #%d in %.1fs",
                            model_obj.name, resp.status, attempt, delay_s)
                time.sleep(delay_s)
                continue

            if suppress_client_errors and resp.status != 200:
                # 非重试 4xx（400/404/422/501…）→ 同样不写客户端：
                # committed=False + 真实状态，池层按「终止不回退」处理并由
                # dispatch 发唯一信封（终审 #10）。body 丢弃前提取 error.code
                # — 候选能力不匹配类（parallel_tool_use_not_supported）由
                # dispatch 转为「不兼容」信号切下一候选
                raw = b""
                try:
                    raw = resp.read()
                except Exception:
                    pass
                resp.close()
                return CloudResult(
                    status=resp.status,
                    error=f"Local upstream returned HTTP {resp.status}",
                    committed=False,
                    upstream_code=_upstream_error_code(raw))

            if was_stream:
                # G-1b: 旁路观察 Anthropic SSE 事件提取 usage（message_start 的
                # message.usage.input_tokens + message_delta 的 usage.output_tokens）
                # v6.1: 首 token 回调 — TTFT 记首个 content_block_delta 时刻
                # （message_start 是 metadata 前言，不算 token）
                committed_status = resp.status   # headers 即将发出（§6.4）
                if timeout is not None:
                    # committed 后流读取解耦剩余预算（2026-11-24 截断根因）；
                    # None 保持 PR-14 原行为。#42：max(remaining, idle 常量)
                    _relax_post_commit_timeout(
                        resp,
                        _effective_post_commit_idle(LOCAL_STREAM_IDLE_TIMEOUT,
                                                    remaining=timeout),
                        sock=conn.sock)
                sse_buf = SSELineBuffer(first_token_ttft_cb(handler))
                pipe_stream_response(handler, resp, sse_buf)
                handler._usage = dict(sse_buf.usage)
                if suppress_client_errors:
                    return CloudResult(status=resp.status, committed=True)
            elif suppress_client_errors:
                # 终审 #10：committed 先于 body 读取 — 读取失败 = 未提交、
                # 未写客户端，池层可安全切候选；成功才 send_json。
                # （池路径不写响应缓存，spec §9.3）
                resp_body = resp.read()
                resp.close()
                result = json.loads(resp_body)
                usage = result.get("usage")
                if usage and isinstance(usage, dict):
                    handler._usage = normalize_usage(usage)
                committed_status = resp.status
                send_json(handler, result)
                return CloudResult(status=resp.status, committed=True)
            else:
                # committed 先于写客户端（评审 #9）：handle_json_response 中途
                # 写失败时按「已提交」上报，池层不重放（§6.4）。
                committed_status = resp.status
                handle_json_response(handler, resp, model_obj, original_model, data, auth_header,
                                     response_cache=getattr(pm, 'response_cache', None))
            return resp.status

        except (ConnectionRefusedError, ConnectionResetError, OSError, BrokenPipeError) as e:
            last_error = e
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass
            if suppress_client_errors:
                # 终审 #10 契约：committed（流中断）→ CloudResult(status,
                # committed=True)；未提交 → status=None 可切候选
                if committed_status is not None:
                    return CloudResult(status=committed_status, committed=True,
                                       error="local_stream_failed_after_commit")
                return CloudResult(status=None, committed=False,
                                   error=f"Local model unreachable: {e}")
            if attempt < UPSTREAM_LOCAL_RETRIES:
                delay_s = exponential_backoff(attempt)
                log.warning("Local %s connection failed (attempt %d/%d): %s — retry in %.1fs",
                            model_obj.name, attempt + 1, UPSTREAM_LOCAL_RETRIES + 1, e, delay_s)
                time.sleep(delay_s)
                continue
            log.error("Local %s failed after %d attempts: %s",
                       model_obj.name, UPSTREAM_LOCAL_RETRIES + 1, e)

        except Exception as e:
            log.error("Local %s unexpected error: %s", model_obj.name, e)
            if suppress_client_errors:
                # committed 流中断 → 不重放；未提交（含 200 body 读取失败，
                # 终审 #10）→ status=None 未提交
                if committed_status is not None:
                    return CloudResult(status=committed_status, committed=True,
                                       error="local_stream_failed_after_commit")
                return CloudResult(status=None, committed=False,
                                   error=f"Local model unexpected error: {type(e).__name__}")
            break
        finally:
            # M1: 统一在此关闭 conn — 成功返回、可重试状态分支、异常路径都经过
            # 此 finally（此前成功/重试分支不关 socket，近似每请求泄漏一个连接）
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass

    log.error("Local model failed after all retries: %s", last_error)
    if suppress_client_errors:
        # 单次尝试不会走到这里（异常路径已返回）；防御兜底保持契约
        if committed_status is not None:
            return CloudResult(status=committed_status, committed=True)
        return CloudResult(status=None, committed=False,
                           error=f"Local model unreachable: {last_error}")
    send_json(handler, {"error": f"Local model unreachable: {last_error}"}, 503)
    return None

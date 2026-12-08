"""
inferfabric/proxy/anthropic_cloud_bridge.py — Anthropic 入口 → 云端 OpenAI 上游转换桥。

release/7.12.48 F2b：模型 anthropic 接入开 + provider 无 anthropic_base
（openai-only 上游）时，/v1/messages 云路由走本旁路：

    #141 sanitize → anthropic_translate 请求翻译
    → POST {openai_base}/chat/completions（出站键 outbound_credentials、
      超时取 provider 配置）
    → 响应（JSON / SSE）回译为 Anthropic 协议写回客户端。

不碰 forwarder 冻结核心；有 anthropic_base 的直连路径仍走
forwarder.forward_to_cloud。转换边界与本地 anthropic_bridge 一致：
不映射 prompt caching / metadata。

终审修复轮（release/7.12.48）：
- C3/C4/I2/I3/I8 传输层重写 —— SSE 行驱动增量解码（CRLF / 无空格 data:
  / [DONE] 终结 / 截断不成伪成功）、egress 直连 opener + 带凭证重定向
  策略、提交后必收尾（error 事件 + chunked 终止符）、非流 200 形状守卫
  与 body 上限、HTTPError 保留 Retry-After、流式 usage 走统一 normalize 口径。
"""
from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from inferfabric.anthropic_translate import (
    SseToAnthropic,
    anthropic_to_openai_request,
    openai_to_anthropic_response,
    sse_event_bytes,
)
from inferfabric.cloud_discovery import _CLOUD_UA
from inferfabric.forwarder import CloudResult
from inferfabric.outbound_credentials import select_outbound_api_key
from inferfabric.proxy.anthropic_sanitize import sanitize_anthropic_body
from inferfabric.proxy.usage import normalize_usage

log = logging.getLogger("inferfabric")

# 终审 I3：非流/错误 body 上限（32 MiB 足够任何合法补全，防上游异常巨包）
_MAX_BODY_BYTES = 32 << 20
# 终审 C3：单个 SSE 帧缓冲上限（1 MiB —— 正常帧远小于此）
_MAX_FRAME_BYTES = 1 << 20


class _NoCredRedirectHandler(HTTPRedirectHandler):
    """带凭证请求禁止跨源/HTTPS 降级重定向（终审 C4）。

    返回 None → urllib 把 3xx 当错误抛出（HTTPError），走既有错误透传路径
    返回客户端 —— 上游配置不当的跳转不会静默跟随，更不会把 Authorization
    带去别的源。无凭证请求维持 urllib 默认行为。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if req.headers.get("Authorization"):
            origin = urllib.parse.urlsplit(req.full_url)
            target = urllib.parse.urlsplit(newurl)
            cross = (origin.scheme, origin.netloc) != (target.scheme, target.netloc)
            downgrade = origin.scheme == "https" and target.scheme != "https"
            if cross or downgrade:
                log.warning("anthropic_cloud_bridge: blocked %s redirect to %s "
                            "(credentials present)", code, newurl)
                return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# egress 直连策略（#78）：独立 opener 不继承环境代理 —— 默认 urlopen 首次
# 使用即固化 ambient proxy map，停掉的代理会拖垮 provider 调用直到进程重启。
# 同时挂载带凭证重定向策略（终审 C4）。
_EGRESS_OPENER = build_opener(ProxyHandler({}), _NoCredRedirectHandler())


def _post_cloud_openai(url: str, body: dict, headers: dict, timeout: float):
    """上游 POST（模块级 seam：单元测试整体替换，不发真实网络）。"""
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers=dict(headers), method="POST")
    return _EGRESS_OPENER.open(req, timeout=timeout)


class _ClientGone(Exception):
    """客户端断开（写失败）—— 与上游断开区分（终审 I2）。"""


def _anthropic_error(handler, status: int, message: str) -> None:
    handler._send_json({"type": "error",
                        "error": {"type": "api_error", "message": message}}, status)


def _usage_of(oai: dict) -> dict:
    """OpenAI usage → RequestLog normalize 口径（proxy.usage 共享助手，
    终审 I8：与非流/流式/本地桥同一口径，cached_tokens 不丢）。"""
    return normalize_usage(oai.get("usage") if isinstance(oai, dict) else None)


def _iter_sse_payloads(resp):
    """增量 SSE 解码（终审 C3/I2）：行驱动（readline，不凑大块）、CRLF/LF
    兼容、`data:` 带不带空格都认、帧缓冲有界。

    产出 (payload_bytes, frame_complete)：
    - 空行结束一帧；帧内所有 data: 行按 SSE 规则以 \\n 连接为一个 payload
    - EOF 残留非空帧 → frame_complete=False（上游截断信号，调用方据此
      报错收尾，绝不伪造成完整回合）
    """
    frame = b""
    while True:
        raw = resp.readline()
        if not raw:
            break
        if len(frame) + len(raw) > _MAX_FRAME_BYTES:
            raise ValueError("upstream SSE frame exceeds size limit")
        if raw in (b"\n", b"\r\n"):
            if frame:
                yield from _frame_payloads(frame, True)
                frame = b""
            continue
        frame += raw
    if frame:
        yield from _frame_payloads(frame, False)


def _frame_payloads(frame: bytes, complete: bool):
    payloads = []
    for line in frame.split(b"\n"):
        line = line.rstrip(b"\r")
        if line.startswith(b"data:"):
            payloads.append(line[5:].strip())
    if payloads:
        yield b"\n".join(payloads), complete


def forward_anthropic_via_cloud_openai(handler, data, provider_cfg, cloud_model,
                                       original_model=None,
                                       suppress_client_errors: bool = False,
                                       timeout: float | None = None) -> CloudResult:
    """Anthropic 体 → 云端 openai_base 转换旁路。响应已写回 handler，
    返回 CloudResult 供 RequestLog（route=cloud:<provider>）。

    7.12.48 池桥修复：``suppress_client_errors``（镜像 forward_to_cloud
    「失败不写客户端」契约）—— 池分发复用桥时，失败候选不得预写错误
    信封（池层统一发一次信封）；CloudResult 照常携带 status/error/
    retry_after 供池层决策。``timeout``（秒）覆盖 provider_cfg.timeout，
    传导池层剩余预算；None = 沿用 provider 配置。"""
    start = time.monotonic()
    display_model = original_model or data.get("model", "")

    def _result(status: int, **kw) -> CloudResult:
        return CloudResult(status=status, committed=True,
                           duration_ms=(time.monotonic() - start) * 1000, **kw)

    def _client_error(status: int, message: str) -> None:
        """提交前错误写回（suppress 模式静默 —— 池层统一写信封）。"""
        if not suppress_client_errors:
            _anthropic_error(handler, status, message)

    try:
        openai_body = anthropic_to_openai_request(sanitize_anthropic_body(data))
    except Exception as e:
        log.warning("anthropic_cloud_bridge translate failed: %s", e)
        _client_error(400, f"bad anthropic request: {e}")
        return _result(400, error=f"bad anthropic request: {e}")

    # 上游真实模型 id（短名→model_id 映射由注册表解析，斜杠前缀原样透传）
    openai_body["model"] = cloud_model.model_id
    streaming = bool(openai_body.get("stream"))
    url = provider_cfg.openai_base.rstrip("/") + "/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + select_outbound_api_key(
            provider_name=provider_cfg.name,
            configured_api_key=provider_cfg.api_key),
        "User-Agent": _CLOUD_UA,
    }
    if timeout is None:
        timeout = provider_cfg.timeout or 600

    try:
        resp = _post_cloud_openai(url, openai_body, headers, timeout)
    except urllib.error.HTTPError as e:
        resp = e        # HTTPError 即响应对象（status/read/close），走统一错误透传
    except Exception as e:
        log.warning("anthropic_cloud_bridge upstream connect failed (%s): %s",
                    provider_cfg.name, e)
        _client_error(502, f"upstream unreachable: {e}")
        return _result(502, error=f"upstream unreachable: {e}")

    if resp.status != 200:
        # 终审 I3：body 读取有上限；Retry-After 保留给调用方（池层预算）
        try:
            err_body = resp.read(_MAX_BODY_BYTES)[:2000].decode("utf-8", "replace")
        except Exception:
            err_body = ""
        retry_after = None
        try:
            ra = resp.headers.get("Retry-After") if resp.headers else None
            if ra is not None:
                retry_after = float(ra)
        except (ValueError, TypeError, AttributeError):
            retry_after = None
        finally:
            resp.close()
        log.warning("anthropic_cloud_bridge upstream %s: %s",
                    resp.status, err_body[:200])
        msg = f"upstream {resp.status}: {err_body[:500]}"
        _client_error(resp.status, msg)
        return _result(resp.status, error=msg, retry_after=retry_after)

    if not streaming:
        try:
            raw = resp.read(_MAX_BODY_BYTES + 1)
        except Exception as e:
            resp.close()
            msg = f"upstream read failed: {e}"
            _client_error(502, msg)
            return _result(502, error=msg)
        finally:
            try:
                resp.close()
            except Exception:
                pass
        if len(raw) > _MAX_BODY_BYTES:
            _client_error(502, "upstream body too large")
            return _result(502, error="upstream body too large")
        try:
            oai = json.loads(raw)
        except Exception:
            _client_error(502, "bad upstream JSON")
            return _result(502, error="bad upstream JSON")
        # 终审 I3：200 必须是补全形状 —— JSON 数组/错误对象/空 choices
        # 一律 502，绝不译成空成功消息
        if not isinstance(oai, dict) or not oai.get("choices"):
            if isinstance(oai, dict) and oai.get("error"):
                err = oai["error"]
                detail = err.get("message") if isinstance(err, dict) else str(err)
                msg = f"upstream 200 with error object: {detail}"
            else:
                msg = "upstream returned non-completion payload"
            _client_error(502, msg)
            return _result(502, error=msg)
        anth = openai_to_anthropic_response(oai, model=display_model)
        handler._send_json(anth, 200)
        return _result(200, usage=_usage_of(oai))

    # 流式：OpenAI SSE → Anthropic SSE，chunked 写回（镜像本地 anthropic_bridge）
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Cache-Control", "no-cache")
    handler.send_header("Transfer-Encoding", "chunked")
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.end_headers()

    ttft = None

    def write_frame(b: bytes):
        nonlocal ttft
        if ttft is None:
            ttft = (time.monotonic() - start) * 1000
        handler.wfile.write(f"{len(b):x}\r\n".encode("ascii"))
        handler.wfile.write(b)
        handler.wfile.write(b"\r\n")
        handler.wfile.flush()

    client_gone = False

    def write_frame_guarded(b: bytes):
        nonlocal client_gone
        try:
            write_frame(b)
        except (BrokenPipeError, ConnectionResetError):
            client_gone = True
            raise _ClientGone

    error_sent = False

    def emit_error_event(message: str):
        nonlocal error_sent
        if error_sent or client_gone:
            return
        error_sent = True
        try:
            write_frame_guarded(sse_event_bytes(("error", {
                "type": "error",
                "error": {"type": "api_error", "message": message}})))
        except _ClientGone:
            pass

    # 终审 I5b：deferred 模式 —— 交错并行 tool_calls 缓冲到 finish() 成块输出
    translator = SseToAnthropic(model=display_model, deferred_tools=True)
    upstream_usage = None
    saw_done = False
    error_msg = None
    status = 200
    try:
        for payload_bytes, complete in _iter_sse_payloads(resp):
            payload = payload_bytes.strip()
            if not payload:
                continue
            if payload == b"[DONE]":
                saw_done = True
                break
            if not complete:
                # 帧未终结即 EOF —— 截断，不喂翻译器
                break
            try:
                oai_chunk = json.loads(payload)
            except (json.JSONDecodeError, UnicodeDecodeError,
                    ValueError, TypeError):
                continue    # 畸形帧跳过，不断流
            if not isinstance(oai_chunk, dict):
                continue
            if oai_chunk.get("error"):
                err = oai_chunk["error"]
                detail = err.get("message") if isinstance(err, dict) else str(err)
                error_msg = f"upstream stream error: {detail}"
                emit_error_event(error_msg)
                status = 502
                break
            if oai_chunk.get("usage"):
                upstream_usage = oai_chunk["usage"]
            for ev in translator.feed(oai_chunk):
                write_frame_guarded(sse_event_bytes(ev))
        if saw_done:
            for ev in translator.finish():
                write_frame_guarded(sse_event_bytes(ev))
        elif not client_gone and status == 200:
            # EOF/截断未见 [DONE]：不得伪造成完整回合（终审 C3）
            error_msg = "upstream stream ended before [DONE] (truncated)"
            emit_error_event(error_msg)
            status = 502
    except _ClientGone:
        status = 200      # 客户端断开非网关故障
    except TimeoutError as e:
        error_msg = f"upstream stream timeout: {e}"
        emit_error_event(error_msg)
        status = 502
    except (json.JSONDecodeError, ValueError, TypeError, UnicodeDecodeError) as e:
        error_msg = f"upstream stream decode failed: {e}"
        emit_error_event(error_msg)
        status = 502
    except OSError as e:
        # 上游连接层断（reset 等）—— 与客户端断开区分（终审 I2）
        error_msg = f"upstream connection lost: {e}"
        emit_error_event(error_msg)
        status = 502
    except Exception as e:
        error_msg = f"upstream stream failed: {e}"
        emit_error_event(error_msg)
        status = 502
    finally:
        try:
            resp.close()
        except Exception:
            pass
        # 终审 I2：提交后的每条路径必须收尾 —— chunked 终止符，客户端绝不悬挂
        if not client_gone:
            try:
                handler.wfile.write(b"0\r\n\r\n")
                handler.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
    if upstream_usage is not None:
        usage = normalize_usage(upstream_usage)
    else:
        usage = ({"prompt_tokens": translator._usage.get("prompt_tokens", 0),
                  "completion_tokens": translator._usage.get("completion_tokens", 0)}
                 if translator._usage else {})
    return _result(status, usage=usage, ttft_ms=ttft, error=error_msg)

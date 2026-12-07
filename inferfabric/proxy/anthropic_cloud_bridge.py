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
"""
from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request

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

log = logging.getLogger("inferfabric")


def _post_cloud_openai(url: str, body: dict, headers: dict, timeout: float):
    """上游 POST（模块级 seam：单元测试整体替换，不发真实网络）。"""
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers=dict(headers), method="POST")
    return urllib.request.urlopen(req, timeout=timeout)


def _anthropic_error(handler, status: int, message: str) -> None:
    handler._send_json({"type": "error",
                        "error": {"type": "api_error", "message": message}}, status)


def _usage_of(oai: dict) -> dict:
    """OpenAI usage → RequestLog normalize 口径（{prompt_tokens,
    prompt_tokens_cached?, completion_tokens}）。"""
    u = oai.get("usage") or {}
    out: dict = {}
    if u.get("prompt_tokens") is not None:
        out["prompt_tokens"] = u.get("prompt_tokens", 0)
    cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens")
    if cached is not None:
        out["prompt_tokens_cached"] = cached
    if u.get("completion_tokens") is not None:
        out["completion_tokens"] = u.get("completion_tokens", 0)
    return out


def forward_anthropic_via_cloud_openai(handler, data, provider_cfg, cloud_model,
                                       original_model=None) -> CloudResult:
    """Anthropic 体 → 云端 openai_base 转换旁路。响应已写回 handler，
    返回 CloudResult 供 RequestLog（route=cloud:<provider>）。"""
    start = time.monotonic()
    display_model = original_model or data.get("model", "")

    def _result(status: int, **kw) -> CloudResult:
        return CloudResult(status=status, committed=True,
                           duration_ms=(time.monotonic() - start) * 1000, **kw)

    try:
        openai_body = anthropic_to_openai_request(sanitize_anthropic_body(data))
    except Exception as e:
        log.warning("anthropic_cloud_bridge translate failed: %s", e)
        _anthropic_error(handler, 400, f"bad anthropic request: {e}")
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
    timeout = provider_cfg.timeout or 600

    try:
        resp = _post_cloud_openai(url, openai_body, headers, timeout)
    except urllib.error.HTTPError as e:
        resp = e        # HTTPError 即响应对象（status/read/close），走统一错误透传
    except Exception as e:
        log.warning("anthropic_cloud_bridge upstream connect failed (%s): %s",
                    provider_cfg.name, e)
        _anthropic_error(handler, 502, f"upstream unreachable: {e}")
        return _result(502, error=f"upstream unreachable: {e}")

    if resp.status != 200:
        try:
            err_body = resp.read()[:2000].decode("utf-8", "replace")
        except Exception:
            err_body = ""
        finally:
            resp.close()
        log.warning("anthropic_cloud_bridge upstream %s: %s",
                    resp.status, err_body[:200])
        msg = f"upstream {resp.status}: {err_body[:500]}"
        _anthropic_error(handler, resp.status, msg)
        return _result(resp.status, error=msg)

    if not streaming:
        try:
            raw = resp.read()
            oai = json.loads(raw)
        except Exception:
            resp.close()
            _anthropic_error(handler, 502, "bad upstream JSON")
            return _result(502, error="bad upstream JSON")
        resp.close()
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

    def write_frame(b: bytes):
        handler.wfile.write(f"{len(b):x}\r\n".encode("ascii"))
        handler.wfile.write(b)
        handler.wfile.write(b"\r\n")
        handler.wfile.flush()

    translator = SseToAnthropic(model=display_model)
    buf = b""
    ttft = None
    first = True
    status = 200
    try:
        while True:
            chunk = resp.read(8192)
            if not chunk:
                break
            if first:
                ttft = (time.monotonic() - start) * 1000
                first = False
            buf += chunk
            while b"\n\n" in buf:
                frame, buf = buf.split(b"\n\n", 1)
                for line in frame.split(b"\n"):
                    if not line.startswith(b"data: "):
                        continue
                    payload = line[len(b"data: "):].strip()
                    if payload in (b"", b"[DONE]"):
                        continue
                    try:
                        oai_chunk = json.loads(payload)
                    except json.JSONDecodeError:
                        continue    # 畸形帧跳过，不断流
                    for ev in translator.feed(oai_chunk):
                        write_frame(sse_event_bytes(ev))
        for ev in translator.finish():
            write_frame(sse_event_bytes(ev))
        handler.wfile.write(b"0\r\n\r\n")
        handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError):
        log.info("anthropic_cloud_bridge: client disconnected during stream")
        status = 200
    finally:
        resp.close()
    usage = ({"prompt_tokens": translator._usage.get("prompt_tokens", 0),
              "completion_tokens": translator._usage.get("completion_tokens", 0)}
             if translator._usage else {})
    return _result(status, usage=usage, ttft_ms=ttft)

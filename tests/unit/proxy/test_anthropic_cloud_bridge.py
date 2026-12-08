"""云端 Anthropic→OpenAI 转换桥（release/7.12.48 F2b）。

seam：模块级 _post_cloud_openai —— 测试以记录器整体替换（不发真实网络请求）。
覆盖：非流式回译 + model_id 原样透传 + 出站鉴权头、流式 SSE 事件机回译、
上游错误透传、畸形 SSE 帧跳过不断流、上游不可达 502。
"""
import io
import json
import threading
import urllib.error

import inferfabric.proxy.anthropic_cloud_bridge as bridge
from inferfabric.cloud_discovery import CloudModel, ProviderConfig


class FakeHandler:
    def __init__(self):
        self.json_writes = []
        self.wfile = io.BytesIO()
        self.resp_headers = []
        self.status = None

    def send_response(self, code):
        self.status = code

    def send_header(self, k, v):
        self.resp_headers.append((k, v))

    def end_headers(self):
        pass

    def _send_json(self, payload, status, extra_headers=None):
        self.json_writes.append((payload, status))


class FakeResp:
    def __init__(self, status=200, body=b"", chunks=None):
        self.status = status
        self._body = body
        self._chunks = chunks
        self.closed = False
        self._buf = b""

    def read(self, n=-1):
        if self._chunks is not None:
            return self._chunks.pop(0) if self._chunks else b""
        return self._body

    def readline(self, size=-1):
        # 仿真 HTTPResponse.readline（桥的增量 SSE 解码走行驱动）。
        # chunks 逐块出；body 模式一次性耗尽，避免旧 read() 语义死循环。
        while b"\n" not in self._buf:
            if self._chunks is not None:
                chunk = self._chunks.pop(0) if self._chunks else b""
            else:
                chunk, self._body = self._body, b""
            if not chunk:
                line, self._buf = self._buf, b""
                return line
            self._buf += chunk
        line, rest = self._buf.split(b"\n", 1)
        self._buf = rest
        return line + b"\n"

    def close(self):
        self.closed = True


def _provider(**kw):
    kw.setdefault("name", "prov")
    kw.setdefault("openai_base", "https://up.example/v1")
    kw.setdefault("api_key", "cfg-key")
    return ProviderConfig(**kw)


def _cm(model_id="vendor/m1"):
    return CloudModel(model_id=model_id, provider="prov")


def _patch(monkeypatch, resp):
    calls = {}

    def seam(url, body, headers, timeout):
        calls.update(url=url, body=body, headers=headers, timeout=timeout)
        return resp

    monkeypatch.setattr(bridge, "_post_cloud_openai", seam)
    return calls


OPENAI_OK = {
    "id": "chatcmpl-1", "object": "chat.completion", "model": "vendor/m1",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"},
                 "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 5, "completion_tokens": 2},
}


# ── 非流式 ────────────────────────────────────────────────────────────

def test_nonstream_translate_and_model_id_passthrough(monkeypatch):
    calls = _patch(monkeypatch, FakeResp(body=json.dumps(OPENAI_OK).encode()))
    h = FakeHandler()
    data = {"model": "m1", "max_tokens": 64, "messages": [{"role": "user", "content": "yo"}]}
    result = bridge.forward_anthropic_via_cloud_openai(
        h, data, _provider(), _cm(), original_model="m1")

    assert calls["url"] == "https://up.example/v1/chat/completions"
    assert calls["body"]["model"] == "vendor/m1"          # 上游真实 id，斜杠原样
    assert calls["body"]["messages"][0]["role"] == "user"  # anthropic→openai 翻译发生
    assert calls["headers"]["Authorization"] == "Bearer cfg-key"
    payload, status = h.json_writes[0]
    assert status == 200
    assert payload["role"] == "assistant"
    assert result.status == 200 and result.committed is True
    assert result.usage.get("prompt_tokens") == 5
    assert result.usage.get("completion_tokens") == 2


def test_nonstream_no_usage_field(monkeypatch):
    body = dict(OPENAI_OK)
    body.pop("usage")
    _patch(monkeypatch, FakeResp(body=json.dumps(body).encode()))
    h = FakeHandler()
    result = bridge.forward_anthropic_via_cloud_openai(
        h, {"model": "m1", "messages": []}, _provider(), _cm())
    assert result.status == 200
    # 终审 I8：usage 走 proxy.usage.normalize 统一口径（无 usage → 全零字典）
    assert result.usage == {"prompt_tokens": 0, "prompt_tokens_cached": 0,
                            "completion_tokens": 0}


# ── 流式 ──────────────────────────────────────────────────────────────

def _sse(*frames):
    return [b"data: " + json.dumps(f).encode() + b"\n\n" for f in frames]


def test_stream_translate_events(monkeypatch):
    chunks = _sse({"choices": [{"delta": {"role": "assistant"}}]},
                  {"choices": [{"delta": {"content": "He"}}]},
                  {"choices": [{"delta": {"content": "llo"}}]},
                  {"choices": [{"delta": {}, "finish_reason": "stop"}]})
    chunks.append(b"data: [DONE]\n\n")
    _patch(monkeypatch, FakeResp(chunks=chunks))
    h = FakeHandler()
    data = {"model": "m1", "max_tokens": 64, "stream": True,
            "messages": [{"role": "user", "content": "yo"}]}
    result = bridge.forward_anthropic_via_cloud_openai(
        h, data, _provider(), _cm(), original_model="m1")

    assert result.status == 200 and result.committed is True
    assert ("Content-Type", "text/event-stream") in h.resp_headers
    out = h.wfile.getvalue()
    assert b"event: message_start" in out
    assert b"event: content_block_delta" in out
    assert b"He" in out and b"llo" in out
    assert b"event: message_stop" in out


def test_stream_malformed_frame_skipped(monkeypatch):
    chunks = [b"data: not-json\n\n"]
    chunks += _sse({"choices": [{"delta": {"content": "ok"}}]},
                   {"choices": [{"delta": {}, "finish_reason": "stop"}]})
    chunks.append(b"data: [DONE]\n\n")
    _patch(monkeypatch, FakeResp(chunks=chunks))
    h = FakeHandler()
    result = bridge.forward_anthropic_via_cloud_openai(
        h, {"model": "m1", "stream": True, "messages": []}, _provider(), _cm())
    out = h.wfile.getvalue()
    assert result.status == 200
    assert b"event: message_stop" in out            # 坏帧跳过，消息仍正常收尾
    assert b"event: message_start" in out


# ── 错误路径 ──────────────────────────────────────────────────────────

def test_upstream_error_status_passthrough(monkeypatch):
    _patch(monkeypatch, FakeResp(status=500, body=b'{"error":{"message":"boom"}}'))
    h = FakeHandler()
    result = bridge.forward_anthropic_via_cloud_openai(
        h, {"model": "m1", "messages": []}, _provider(), _cm())
    payload, status = h.json_writes[0]
    assert status == 500
    assert payload["type"] == "error"
    assert result.status == 500 and result.committed is True
    assert "boom" in (result.error or "")


def test_upstream_httperror_passthrough(monkeypatch):
    # 生产语义：urlopen 对 4xx/5xx 抛 HTTPError（响应对象）——状态码透传不降级 502
    def seam(url, body, headers, timeout):
        raise urllib.error.HTTPError(
            url, 429, "Too Many Requests", {},
            io.BytesIO(b'{"error":{"message":"rate limited"}}'))

    monkeypatch.setattr(bridge, "_post_cloud_openai", seam)
    h = FakeHandler()
    result = bridge.forward_anthropic_via_cloud_openai(
        h, {"model": "m1", "messages": []}, _provider(), _cm())
    payload, status = h.json_writes[0]
    assert status == 429
    assert payload["type"] == "error"
    assert result.status == 429
    assert "rate limited" in (result.error or "")


def test_upstream_unreachable_502(monkeypatch):
    def seam(url, body, headers, timeout):
        raise urllib.error.URLError("conn refused")

    monkeypatch.setattr(bridge, "_post_cloud_openai", seam)
    h = FakeHandler()
    result = bridge.forward_anthropic_via_cloud_openai(
        h, {"model": "m1", "messages": []}, _provider(), _cm())
    payload, status = h.json_writes[0]
    assert status == 502
    assert payload["type"] == "error"
    assert result.status == 502 and result.committed is True


class TestBridgeSuppress:
    """7.12.48 池桥修复：suppress_client_errors 契约（镜像 forward_to_cloud
    「失败不写客户端」）—— 池分发复用桥时，失败候选不得预写错误信封；
    CloudResult 照常携带状态/Retry-After 供池层决策。timeout 参数对齐
    forward_to_cloud 的剩余预算传导。"""

    def test_suppress_silences_upstream_httperror(self, monkeypatch):
        def seam(url, body, headers, timeout):
            raise urllib.error.HTTPError(
                url, 429, "Too Many Requests", {"Retry-After": "5"},
                io.BytesIO(b'{"error":{"message":"rate limited"}}'))
        monkeypatch.setattr(bridge, "_post_cloud_openai", seam)
        h = FakeHandler()
        result = bridge.forward_anthropic_via_cloud_openai(
            h, {"model": "m1", "messages": []}, _provider(), _cm(),
            suppress_client_errors=True)
        assert h.json_writes == [], "suppress 模式不得写客户端错误信封"
        assert result.status == 429
        assert result.retry_after == 5.0
        assert "rate limited" in (result.error or "")

    def test_suppress_silences_translate_400(self, monkeypatch):
        h = FakeHandler()
        result = bridge.forward_anthropic_via_cloud_openai(
            h, {"model": "m1", "messages": 42}, _provider(), _cm(),
            suppress_client_errors=True)
        assert h.json_writes == []
        assert result.status == 400
        assert result.error

    def test_suppress_silences_unreachable_502(self, monkeypatch):
        def seam(url, body, headers, timeout):
            raise urllib.error.URLError("conn refused")
        monkeypatch.setattr(bridge, "_post_cloud_openai", seam)
        h = FakeHandler()
        result = bridge.forward_anthropic_via_cloud_openai(
            h, {"model": "m1", "messages": []}, _provider(), _cm(),
            suppress_client_errors=True)
        assert h.json_writes == []
        assert result.status == 502

    def test_suppress_silences_bad_upstream_json(self, monkeypatch):
        _patch(monkeypatch, FakeResp(status=200, body=b"not json"))
        h = FakeHandler()
        result = bridge.forward_anthropic_via_cloud_openai(
            h, {"model": "m1", "messages": []}, _provider(), _cm(),
            suppress_client_errors=True)
        assert h.json_writes == []
        assert result.status == 502

    def test_timeout_param_overrides_provider(self, monkeypatch):
        calls = _patch(monkeypatch, FakeResp(
            status=200, body=json.dumps(
                {"choices": [{"message": {"role": "assistant", "content": "ok"},
                              "finish_reason": "stop"}]}).encode()))
        h = FakeHandler()
        bridge.forward_anthropic_via_cloud_openai(
            h, {"model": "m1", "messages": []}, _provider(), _cm(),
            timeout=12.5)
        assert calls["timeout"] == 12.5

    def test_default_no_suppress_writes_client(self, monkeypatch):
        def seam(url, body, headers, timeout):
            raise urllib.error.URLError("conn refused")
        monkeypatch.setattr(bridge, "_post_cloud_openai", seam)
        h = FakeHandler()
        result = bridge.forward_anthropic_via_cloud_openai(
            h, {"model": "m1", "messages": []}, _provider(), _cm())
        assert len(h.json_writes) == 1, "缺省（直连路径）保持错误直写客户端"
        assert result.status == 502

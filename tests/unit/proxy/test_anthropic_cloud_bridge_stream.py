"""unit/proxy/test_anthropic_cloud_bridge_stream.py — 转换桥传输层（终审 C3/C4/I2/I3/I8）。

终审两道 release 门之二：loopback HTTP 真上游（socket 级行为，非 FakeResp）
驱动流式断言 —— 先发小帧、停顿、再完成/失败，断言客户端在上游结束**之前**
就收到事件（旧 read(8192) 缓冲读法在此必挂）。另盖：
- C3 SSE 解码：CRLF 帧 / "data:" 无空格 / [DONE] 终结 / 截断不成伪成功 /
  上游错误帧浮出 / 超大帧拒绝
- C4 重定向策略：带凭证禁止跨源与 HTTPS 降级；egress 直连 opener
- I2 提交后必收尾：error 事件 + chunked 终止符，客户端绝不悬挂；
  上游断开与客户端断开区分
- I3 非流守卫：JSON 数组/错误对象 200 → 502；超大 body 上限；
  HTTPError 保留 Retry-After
- I8 流式 usage 与非流同口径（cached_tokens 不丢）
"""
import io
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from email.message import Message
from http.server import HTTPServer, BaseHTTPRequestHandler

import pytest

import inferfabric.proxy.anthropic_cloud_bridge as bridge
from inferfabric.cloud_discovery import CloudModel, ProviderConfig
from inferfabric.forwarder import CloudResult


# ── 夹具 ─────────────────────────────────────────────────────────────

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


def _provider(port=None, **kw):
    kw.setdefault("name", "prov")
    if port is not None:
        kw["openai_base"] = f"http://127.0.0.1:{port}"
    kw.setdefault("openai_base", "https://up.example/v1")
    kw.setdefault("api_key", "cfg-key")
    return ProviderConfig(**kw)


def _cm(model_id="vendor/m1"):
    return CloudModel(model_id=model_id, provider="prov")


def _anth_request(**kw):
    body = {"model": "m", "max_tokens": 64,
            "messages": [{"role": "user", "content": "hi"}]}
    body.update(kw)
    return body


def _decode_chunked(buf: bytes) -> bytes:
    out = b""
    i = 0
    while True:
        j = buf.find(b"\r\n", i)
        if j < 0:
            break
        try:
            size = int(buf[i:j], 16)
        except ValueError:
            return buf          # 非 chunked —— 原样
        if size == 0:
            break
        out += buf[j + 2: j + 2 + size]
        i = j + 2 + size + 2
    return out


def _sse_events(buf: bytes):
    events = []
    for frame in _decode_chunked(buf).split(b"\n\n"):
        name = None
        data = None
        for line in frame.split(b"\n"):
            if line.startswith(b"event: "):
                name = line[7:].decode("utf-8", "replace").strip()
            elif line.startswith(b"data: "):
                try:
                    data = json.loads(line[6:])
                except Exception:
                    data = None
        if name:
            events.append((name, data))
    return events


class _SSEUpstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    script = []     # [("frame", bytes) | ("sleep", s) | ("close",)]

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0) or 0))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for step in type(self).script:
                if step[0] == "frame":
                    self.wfile.write(step[1])
                    self.wfile.flush()
                elif step[0] == "sleep":
                    time.sleep(step[1])
                elif step[0] == "close":
                    try:
                        self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    self.connection.close()
                    return
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def log_message(self, format, *args):
        pass


@pytest.fixture()
def upstream():
    srv_box = {}

    def _start(script):
        _SSEUpstream.script = script
        srv = HTTPServer(("127.0.0.1", 0), _SSEUpstream)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        srv_box["srv"] = srv
        return srv.server_address[1]

    yield _start
    srv = srv_box.get("srv")
    if srv:
        srv.shutdown()


def _oai_delta(text=None, **extra):
    d = {}
    if text is not None:
        d["content"] = text
    d.update(extra)
    return {"choices": [{"index": 0, "delta": d}]}


def _frame(payload: bytes, eol=b"\r\n") -> bytes:
    # SSE 事件 = data 行 + 帧空行（真实上游形态）
    return b"data: " + payload + eol + eol


def _run_bridge(handler, provider, cm, data):
    return bridge.forward_anthropic_via_cloud_openai(
        handler, data, provider, cm, original_model="m")


# ── C3: SSE 解码契约 ─────────────────────────────────────────────────

def test_crlf_and_nospace_data_frames_deliver_content(upstream):
    port = upstream([
        ("frame", _frame(json.dumps(_oai_delta("A")).encode(), b"\r\n")),
        ("frame", b"data:" + json.dumps(_oai_delta("B")).encode() + b"\r\n\r\n"),
        ("frame", b"data: [DONE]\r\n"),
        ("frame", b"\r\n"),
    ])
    h = FakeHandler()
    result = _run_bridge(h, _provider(port), _cm(), _anth_request(stream=True))
    events = _sse_events(h.wfile.getvalue())
    texts = "".join(d["delta"]["text"] for n, d in events
                    if n == "content_block_delta" and d["delta"]["type"] == "text_delta")
    assert texts == "AB", f"CRLF/无空格 data 行丢内容: {events}"
    assert events[-1][0] == "message_stop"


def test_truncated_stream_yields_error_not_clean_stop(upstream):
    port = upstream([
        ("frame", _frame(json.dumps(_oai_delta("partial")).encode())),
        ("frame", b'data: {"choices":[{"delta":{"content":"cut"'),
        ("close",),
    ])
    h = FakeHandler()
    result = _run_bridge(h, _provider(port), _cm(), _anth_request(stream=True))
    events = _sse_events(h.wfile.getvalue())
    names = [n for n, _ in events]
    assert "error" in names, f"截断流未报错: {names}"
    assert "message_stop" not in names, "截断流被伪造成完整回合（终审 C3）"
    assert result.error, "CloudResult 未记录截断"
    # 终止符必须写（客户端不悬挂）
    assert h.wfile.getvalue().endswith(b"0\r\n\r\n")


def test_upstream_error_frame_mid_stream_surfaces_error(upstream):
    port = upstream([
        ("frame", _frame(json.dumps(_oai_delta("A")).encode())),
        ("frame", _frame(json.dumps({"error": {"message": "boom"}}).encode())),
        ("close",),
    ])
    h = FakeHandler()
    result = _run_bridge(h, _provider(port), _cm(), _anth_request(stream=True))
    events = _sse_events(h.wfile.getvalue())
    errs = [d for n, d in events if n == "error"]
    assert errs and "boom" in errs[0]["error"]["message"]
    assert [n for n, _ in events][-1] != "message_stop"


def test_done_terminates_without_waiting_for_upstream_eof(upstream):
    port = upstream([
        ("frame", _frame(json.dumps(_oai_delta("A")).encode())),
        ("frame", b"data: [DONE]\r\n"),
        ("frame", b"\r\n"),
        ("sleep", 1.2),          # DONE 之后上游还挂着 —— 桥不得等它
        ("frame", _frame(json.dumps(_oai_delta("LATE")).encode())),
    ])
    h = FakeHandler()
    t0 = time.monotonic()
    result = _run_bridge(h, _provider(port), _cm(), _anth_request(stream=True))
    elapsed = time.monotonic() - t0
    assert elapsed < 0.9, f"[DONE] 后仍等上游 EOF（{elapsed:.2f}s）"
    events = _sse_events(h.wfile.getvalue())
    texts = "".join(d["delta"]["text"] for n, d in events
                    if n == "content_block_delta" and d["delta"]["type"] == "text_delta")
    assert texts == "A"          # DONE 之后的 LATE 不进回合
    assert events[-1][0] == "message_stop"


def test_client_sees_first_event_before_upstream_finishes(upstream):
    # 终审 release 门：小帧 → 停顿 → 完成。旧 read(8192) 缓冲读法在
    # 上游结束前交不出任何字节，此断言必挂。
    port = upstream([
        ("frame", _frame(json.dumps(_oai_delta("A")).encode())),
        ("sleep", 1.5),
        ("frame", b"data: [DONE]\r\n"),
        ("frame", b"\r\n"),
    ])
    h = FakeHandler()
    box = {}

    def run():
        box["result"] = _run_bridge(h, _provider(port), _cm(),
                                    _anth_request(stream=True))

    th = threading.Thread(target=run, daemon=True)
    th.start()
    deadline = time.monotonic() + 0.9
    saw = False
    while time.monotonic() < deadline:
        if b"message_start" in _decode_chunked(h.wfile.getvalue()):
            saw = True
            break
        time.sleep(0.02)
    assert saw, "上游未结束客户端就收不到首个事件（缓冲读回归）"
    th.join(timeout=5)
    assert not th.is_alive()
    assert b"0\r\n\r\n" in h.wfile.getvalue()[-8:]


def test_stream_read_timeout_after_headers_is_contained(upstream):
    port = upstream([
        ("frame", _frame(json.dumps(_oai_delta("A")).encode())),
        ("sleep", 1.5),
    ])
    h = FakeHandler()
    result = _run_bridge(h, _provider(port, timeout=1), _cm(),
                         _anth_request(stream=True))
    events = _sse_events(h.wfile.getvalue())
    assert "error" in [n for n, _ in events]
    assert h.wfile.getvalue().endswith(b"0\r\n\r\n"), "超时后客户端悬挂（终审 I2）"
    assert result.error


def test_interleaved_tool_calls_end_to_end_valid_order(upstream):
    # I5b 端到端：桥必须以 deferred 模式建翻译器
    port = upstream([
        ("frame", _frame(json.dumps({"choices": [{"index": 0, "delta": {
            "tool_calls": [{"index": 0, "id": "c0", "function": {"name": "f0", "arguments": "{\"a\":"}}]}}]}).encode())),
        ("frame", _frame(json.dumps({"choices": [{"index": 0, "delta": {
            "tool_calls": [{"index": 1, "id": "c1", "function": {"name": "f1", "arguments": "{\"b\":"}}]}}]}).encode())),
        ("frame", _frame(json.dumps({"choices": [{"index": 0, "delta": {
            "tool_calls": [{"index": 0, "function": {"arguments": "1}"}}]}}]}).encode())),
        ("frame", b"data: [DONE]\r\n"),
        ("frame", b"\r\n"),
    ])
    h = FakeHandler()
    _run_bridge(h, _provider(port), _cm(), _anth_request(stream=True))
    events = _sse_events(h.wfile.getvalue())
    state = {}
    for name, d in events:
        if name == "content_block_start":
            assert d["index"] not in state
            state[d["index"]] = "open"
        elif name == "content_block_delta":
            assert state.get(d["index"]) == "open", (name, d)
        elif name == "content_block_stop":
            assert state.get(d["index"]) == "open"
            state[d["index"]] = "closed"
    tools = [d["content_block"]["name"] for n, d in events
             if n == "content_block_start" and d["content_block"]["type"] == "tool_use"]
    assert tools == ["f0", "f1"]


def test_streaming_usage_parity_with_nonstream(upstream):
    port = upstream([
        ("frame", _frame(json.dumps(_oai_delta("A")).encode())),
        ("frame", _frame(json.dumps({"choices": [], "usage": {
            "prompt_tokens": 9, "completion_tokens": 3,
            "prompt_tokens_details": {"cached_tokens": 4}}}).encode())),
        ("frame", b"data: [DONE]\r\n"),
        ("frame", b"\r\n"),
    ])
    h = FakeHandler()
    result = _run_bridge(h, _provider(port), _cm(), _anth_request(stream=True))
    # I8：流式与非流同口径 —— cached_tokens 不丢（RequestLog 计费一致性）
    assert result.usage.get("prompt_tokens") == 9
    assert result.usage.get("prompt_tokens_cached") == 4
    assert result.usage.get("completion_tokens") == 3


# ── C4: 重定向策略 + egress ──────────────────────────────────────────

def _redir_req(url, auth=True):
    req = urllib.request.Request(url, data=b"{}", method="POST")
    if auth:
        req.add_header("Authorization", "Bearer x")
    return req


def test_redirect_blocks_cross_origin_with_credentials():
    h = bridge._NoCredRedirectHandler()
    req = _redir_req("https://a.example/v1/chat/completions")
    assert h.redirect_request(req, None, 302, "x", Message(),
                              "https://b.example/v1/chat/completions") is None


def test_redirect_blocks_https_downgrade_with_credentials():
    h = bridge._NoCredRedirectHandler()
    req = _redir_req("https://a.example/v1/chat/completions")
    assert h.redirect_request(req, None, 307, "x", Message(),
                              "http://a.example/v1/chat/completions") is None


def test_redirect_allows_same_origin_https():
    h = bridge._NoCredRedirectHandler()
    # GET+302 是基类放行组合 —— 本用例验证的是「同源 https 不被本策略拦」
    req = _redir_req("https://a.example/v1/models", auth=True)
    req.data = None
    req.get_method = lambda: "GET"
    followed = h.redirect_request(req, None, 302, "x", Message(),
                                  "https://a.example/v1/models?v=2")
    assert followed is not None


def test_bridge_uses_direct_egress_opener():
    # #78 直连策略：默认 urlopen 首次使用固化 ambient proxy map —— 桥不得用
    import inspect
    src = inspect.getsource(bridge)
    assert "urllib.request.urlopen" not in src
    assert "ProxyHandler({})" in src or "NO_PROXY_OPENER" in src


# ── I3: 非流守卫 + HTTPError 元数据 ──────────────────────────────────

def test_200_json_list_is_502(monkeypatch):
    class R:
        status = 200
        headers = None
        def read(self, n=-1):
            return b"[]"
        def close(self):
            pass
    monkeypatch.setattr(bridge, "_post_cloud_openai", lambda *a, **k: R())
    h = FakeHandler()
    result = _run_bridge(h, _provider(), _cm(), _anth_request())
    payload, status = h.json_writes[0]
    assert status == 502, "200 + JSON 数组被译成空成功消息（终审 I3）"
    assert result.status == 502


def test_200_error_object_is_502(monkeypatch):
    class R:
        status = 200
        headers = None
        def read(self, n=-1):
            return json.dumps({"error": {"message": "upstream broke"}}).encode()
        def close(self):
            pass
    monkeypatch.setattr(bridge, "_post_cloud_openai", lambda *a, **k: R())
    h = FakeHandler()
    result = _run_bridge(h, _provider(), _cm(), _anth_request())
    payload, status = h.json_writes[0]
    assert status == 502
    assert "upstream broke" in payload["error"]["message"]


def test_oversized_body_capped(monkeypatch):
    class R:
        status = 200
        headers = None
        def read(self, n=-1):
            return b"x" * (bridge._MAX_BODY_BYTES + 1)
        def close(self):
            pass
    monkeypatch.setattr(bridge, "_post_cloud_openai", lambda *a, **k: R())
    h = FakeHandler()
    result = _run_bridge(h, _provider(), _cm(), _anth_request())
    assert h.json_writes[0][1] == 502


def test_httperror_preserves_retry_after(monkeypatch):
    hdrs = Message()
    hdrs["Retry-After"] = "7"
    body = io.BytesIO(b'{"error": {"message": "rate limited"}}')

    class E(urllib.error.HTTPError):
        def __init__(self):
            super().__init__("https://up.example/v1/chat/completions", 429,
                             "Too Many Requests", hdrs, body)
    monkeypatch.setattr(bridge, "_post_cloud_openai", lambda *a, **k: E())
    h = FakeHandler()
    result = _run_bridge(h, _provider(), _cm(), _anth_request())
    assert result.status == 429
    assert result.retry_after == 7.0
    payload, status = h.json_writes[0]
    assert status == 429
    assert "rate limited" in payload["error"]["message"]

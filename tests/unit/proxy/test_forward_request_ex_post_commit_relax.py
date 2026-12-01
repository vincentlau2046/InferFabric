"""_forward_request_ex 提交后超时放宽（#42 回归，工单规定 6 用例）。

根因（#42）：`_attempt_local_openai`（model_pool/dispatch.py）以
`timeout=remaining`（deadline 剩余预算）调 `_forward_request_ex`，该超时
在建连时烤入 socket —— 是「任意两次 recv 的最大静默间隔」而非总时长。
upstream headers 秒回（此后失败不可重放，§6.4）后，长 prefill/生成期
静默 > remaining → resp.read() TimeoutError → 已提交流/体截断，且池层
不再回退候选（llama.cpp/vLLM 本地候选主路径，#41 要消灭的事故类别）。

修法契约（镜像 forwarder._relax_post_commit_timeout，2026-11-24 用户授权
改 forwarder idle 相关路径的同一范畴）：
- upstream headers 已到、body 读取前，sock 超时放宽到 max(remaining, 本地
  idle 默认)——流式与非流式都在 getresponse() 成功后立即生效（非流式的
  客户端 header 在 body 读完才发，只在 headers_sent 后放宽仍会截断）；
- 放宽值永不低于 remaining（不得被常量收紧）；
- 300 收敛为单一命名常量 forwarder.LOCAL_STREAM_IDLE_TIMEOUT（forwarder
  两处 + chat_handlers 共用，monkeypatch 常量生效值随之改变）；
- 助手探针失败 / idle 未配置（None）必须有日志，不得静默失效。

纯 fake conn/resp/sock（记录 settimeout），不建真 socket（unit 层无网络约定）。
"""

import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_ROOT))
_deps = _ROOT / "_deps"
if _deps.is_dir():
    sys.path.insert(0, str(_deps))

import inferfabric.forwarder as forwarder
import inferfabric.proxy.chat_handlers as chat_handlers


class _FakeSock:
    """记录 settimeout 调用序列的假 socket。"""

    def __init__(self):
        self.timeouts = []

    def settimeout(self, v):
        self.timeouts.append(v)


class _FakeResp:
    """http.client.HTTPResponse 形状最小响应；fp.raw._sock 供 helper 探测。"""

    def __init__(self, sock=None):
        self.status = 200
        if sock is not None:
            self.fp = SimpleNamespace(raw=SimpleNamespace(_sock=sock))

    def getheaders(self):
        return [("Content-Type", "application/json")]

    def read(self, n=None):
        # 流式读（n=8192）立即 EOF —— 断言只关注 settimeout，不关注流内容
        return b"" if n not in (None, -1) else b'{"choices": [], "usage": {}}'

    def close(self):
        pass


class _FakeConn:
    def __init__(self, resp, sock):
        self._resp = resp
        self.sock = sock

    def request(self, *a, **k):
        pass

    def getresponse(self):
        return self._resp

    def close(self):
        pass


class _FakePM:
    def __init__(self):
        self.sock = _FakeSock()

    def make_conn(self, port, timeout=300):
        return _FakeConn(_FakeResp(sock=self.sock), self.sock)

    def release_port(self, *a):
        pass


class _FakeHandler:
    def __init__(self):
        self.path = "/v1/chat/completions"
        self._req_start = 0.0

    def send_response(self, code):
        pass

    def send_header(self, k, v):
        pass

    def end_headers(self):
        pass

    def _safe_write(self, b):
        pass


def _run_fx(pm, stream, timeout):
    h = _FakeHandler()
    fx = chat_handlers._forward_request_ex(
        h, pm, 8003, b"{}", stream, model_name="m",
        upstream_path="/v1/chat/completions", cache_body=None,
        timeout=timeout, suppress_client_errors=True)
    return fx


class TestLocalOpenAIPoolPostCommitRelax:
    """工单用例 1-3：_forward_request_ex 池路径 committed 后放宽。"""

    def test_local_openai_pool_stream_relaxes_after_upstream_headers(self):
        pm = _FakePM()
        _run_fx(pm, stream=True, timeout=42.0)
        assert pm.sock.timeouts, \
            "RED（#42）：upstream headers 已到、body 读取前必须放宽 sock 超时" \
            "——现状 settimeout 从未被调用，sock 仍是 remaining"
        # remaining=42 < idle 默认 → 放宽到本地 idle 预算
        assert pm.sock.timeouts[0] == pytest.approx(
            forwarder.LOCAL_STREAM_IDLE_TIMEOUT)

    def test_local_openai_pool_nonstream_body_read_relaxed(self):
        pm = _FakePM()
        _run_fx(pm, stream=False, timeout=42.0)
        assert pm.sock.timeouts, \
            "RED（#42）：非流式也必须在 getresponse() 成功后、resp.read() 前" \
            "放宽 —— non-stream 在 body 读完才给客户端发 header，只在" \
            "headers_sent 后放宽仍会截断"
        assert pm.sock.timeouts[0] == pytest.approx(
            forwarder.LOCAL_STREAM_IDLE_TIMEOUT)

    def test_relax_never_shortens_below_remaining(self):
        pm = _FakePM()
        _run_fx(pm, stream=True, timeout=600.0)
        assert pm.sock.timeouts, "committed 后必须放宽"
        assert pm.sock.timeouts[0] == pytest.approx(600.0), \
            "放宽值 = max(remaining, idle)：remaining=600 不得被常量 300 收紧"


class TestSingleNamedConstant:
    """工单用例 4：300 收敛为单一常量，monkeypatch 生效值随之改变。"""

    def test_relax_uses_single_named_constant(self, monkeypatch):
        monkeypatch.setattr(forwarder, "LOCAL_STREAM_IDLE_TIMEOUT", 777)
        pm = _FakePM()
        _run_fx(pm, stream=True, timeout=42.0)
        assert pm.sock.timeouts and pm.sock.timeouts[0] == pytest.approx(777.0), \
            "chat_handlers 必须运行时读取 forwarder.LOCAL_STREAM_IDLE_TIMEOUT"
        # forwarder 两处旧字面量 300 收敛（:591 make_conn 缺省 + :652 relax）
        src = Path(forwarder.__file__).read_text(encoding="utf-8")
        assert "timeout if timeout is not None else 300" not in src
        assert "_relax_post_commit_timeout(resp, 300" not in src


class TestRelaxHelperObservability:
    """工单用例 5-6：助手不得静默失效。"""

    def test_relax_probe_failure_logs_and_continues(self, caplog):
        # resp 无 fp.raw._sock 且未传 sock → 探针失败须有日志、不抛异常
        bare_resp = _FakeResp(sock=None)
        with caplog.at_level(logging.DEBUG):
            forwarder._relax_post_commit_timeout(bare_resp, 300)
        assert caplog.records, "探针失败必须记日志（不得静默 return）"

    def test_relax_null_cloud_timeout_logs_no_typeerror(self, caplog):
        # 云端 provider_cfg.timeout is None：走 max(remaining, idle) 语义
        # + 日志说明，不得 float(None) TypeError / 静默失效
        sock = _FakeSock()
        resp = _FakeResp(sock=sock)
        with caplog.at_level(logging.DEBUG):
            effective = forwarder._effective_post_commit_idle(
                None, remaining=600.0)
            forwarder._relax_post_commit_timeout(resp, effective, sock=sock)
        assert sock.timeouts == [pytest.approx(600.0)], \
            "idle 未配置时生效值 = max(remaining, LOCAL_STREAM_IDLE_TIMEOUT)"
        assert any(r.levelno >= logging.WARNING for r in caplog.records), \
            "idle 未配置必须 warning 说明（不得静默）"

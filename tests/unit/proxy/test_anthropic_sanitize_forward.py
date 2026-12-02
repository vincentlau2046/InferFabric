"""
unit/proxy/test_anthropic_sanitize_forward.py — #141 接线：云路由 anthropic 分支 body 净化

测试对象: inferfabric.forwarder.forward_to_cloud（anthropic protocol 分支）
复用 test_r2_cloud_retry.py 的 harness 模式（patch inferfabric.forwarder.urlopen，
从 Request.data 捕获实际序列化请求体）。

验收口径（#141 v1）：
  - anthropic 路径：tool_addition 块不外发，definition 并入顶层 tools
  - openai 路径：不做净化（body 原样序列化外发）
"""

import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from inferfabric.cloud_discovery import ProviderConfig, CloudModel
from inferfabric.forwarder import forward_to_cloud


class _FakeHandler:
    def __init__(self):
        self.wfile = type("_W", (), {"data": b"", "write": lambda s, b: setattr(s, "data", s.data + b), "flush": lambda s: None})()
        self.status = None
        self.sent_headers = {}
        self.headers = {}
    def send_response(self, status):
        self.status = status
    def send_header(self, k, v):
        self.sent_headers[k] = str(v)
    def end_headers(self):
        pass


def _make_cfg(**kw):
    return ProviderConfig(
        name="test-provider",
        api_key="sk-test",
        openai_base="https://example.com/v1",
        anthropic_base="https://example.com",
        **kw,
    )


def _make_cm():
    return CloudModel(
        model_id="haiku",
        provider="test-provider",
        openai_available=True,
        anthropic_available=True,
    )


class _FakeResp:
    def __init__(self, status, body=b'{"ok":true,"usage":{}}'):
        self.status = status
        self._body = body
    def read(self):
        return self._body
    def close(self):
        pass
    def getheader(self, h, default=None):
        return default


def _tool_addition(name="EnterWorktree"):
    return {
        "type": "tool_addition",
        "tool": {
            "type": "tool_definition",
            "definition": {"name": name, "description": "d", "input_schema": {"type": "object"}},
        },
    }


def _sent_body(mock_urlopen):
    req = mock_urlopen.call_args[0][0]
    return json.loads(req.data.decode("utf-8"))


@patch("inferfabric.forwarder.urlopen")
def test_anthropic_path_strips_tool_addition_and_merges_tools(mock_urlopen):
    captured = {}

    def _capture(req, *a, **kw):
        captured["req"] = req
        return _FakeResp(200)

    mock_urlopen.side_effect = _capture
    h = _FakeHandler()
    data = {
        "model": "haiku",
        "tools": [{"name": "Bash", "description": "shell", "input_schema": {"type": "object"}}],
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "hi"}, _tool_addition()]},
        ],
    }
    result = forward_to_cloud(h, data, _make_cfg(), _make_cm(), protocol="anthropic",
                              original_model="haiku")
    assert result.status == 200

    sent = _sent_body(mock_urlopen)
    # 净化后外发体：无 tool_addition 块
    for msg in sent["messages"]:
        blocks = msg["content"] if isinstance(msg["content"], list) else []
        assert all(b.get("type") != "tool_addition" for b in blocks)
    # definition 并入顶层 tools（原 Bash 保留在前）
    assert [t["name"] for t in sent["tools"]] == ["Bash", "EnterWorktree"]
    # 文本块保留
    assert sent["messages"][0]["content"] == [{"type": "text", "text": "hi"}]


@patch("inferfabric.forwarder.urlopen")
def test_anthropic_path_clean_body_byte_identical(mock_urlopen):
    """无 tool_addition 的 anthropic 请求：外发体与原 data 序列化逐字节一致。"""
    mock_urlopen.side_effect = lambda req, *a, **kw: _FakeResp(200)
    h = _FakeHandler()
    data = {"model": "haiku", "stream": False,
            "messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]}
    forward_to_cloud(h, data, _make_cfg(), _make_cm(), protocol="anthropic",
                     original_model="haiku")
    sent = _sent_body(mock_urlopen)
    assert json.dumps(sent, sort_keys=True) == json.dumps(data, sort_keys=True)


@patch("inferfabric.forwarder.urlopen")
def test_openai_path_not_sanitized(mock_urlopen):
    """openai 路径不做净化：即便 data 里出现 tool_addition 形状块也原样外发。"""
    mock_urlopen.side_effect = lambda req, *a, **kw: _FakeResp(200)
    h = _FakeHandler()
    data = {
        "model": "haiku",
        "messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}, _tool_addition()]}],
    }
    forward_to_cloud(h, data, _make_cfg(), _make_cm(), protocol="openai")
    sent = _sent_body(mock_urlopen)
    assert sent == data  # openai 路径透传，净化的门只开在 anthropic 分支


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))

"""
unit/proxy/test_anthropic_body_sanitize.py — #141: anthropic 转发 body 净化（tool_addition 剥离）

背景: Claude Code ≥2.1.333 的「消息内工具声明」把动态添加的工具以
  {"type":"tool_addition","tool":{"type":"tool_definition","definition":…}}
  块内联在 messages[*].content 里；inferfabric anthropic 云转发恒等透传，
  该块到达 kimi 上游被其 Anthropic 兼容层拒以笼统 400 invalid_request_error。

测试对象: inferfabric.forwarder.sanitize_anthropic_body（纯函数）
  + forward_to_cloud anthropic 分支调用点接线（1 例，桩 urlopen 不打真上游）

覆盖（v1 验收口径，issue #141 实施要求评论）:
  - 合并+去重（tools 已有同名 → 只移除块，first-wins 不覆盖）
  - 仅移除（同名已存在，tools 内容不变）
  - 移除后 content 为空 → 丢弃整条消息
  - 丢弃造成的相邻同角色消息 → 合并 content（str 归一 text 块）
  - 顶层无 tools 且有 definition → 新建数组
  - 无 tool_addition 时 body 逐字节不变（原对象返回）
  - 残缺 tool_addition（缺 definition/name）不动（可无损性纪律）
  - 纯函数：转换路径不修改传入结构
"""

import copy
import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

import pytest

from inferfabric.forwarder import sanitize_anthropic_body, forward_to_cloud


def _addition(name: str, description: str = "dyn tool") -> dict:
    """构造 CC ≥2.1.333 消息内工具声明块（issue #141 证据链形状）。"""
    return {
        "type": "tool_addition",
        "tool": {
            "type": "tool_definition",
            "definition": {
                "name": name,
                "description": description,
                "input_schema": {"type": "object", "properties": {}},
            },
        },
    }


def _tool(name: str, description: str = "static tool") -> dict:
    return {
        "name": name,
        "description": description,
        "input_schema": {"type": "object", "properties": {}},
    }


def _text(t: str) -> dict:
    return {"type": "text", "text": t}


# ═══════════════════════════════════════════════════════════════
# 1. 合并 + 去重
# ═══════════════════════════════════════════════════════════════


def test_merge_into_existing_tools_and_dedupe():
    """definition 并入既有 tools；重复 name（含与既有 tools 同名）只移除块。"""
    tool_a = _tool("get_weather")
    data = {
        "model": "kimi-k3",
        "tools": [tool_a],
        "messages": [
            {"role": "user", "content": [
                _text("hi"),
                _addition("enter_worktree"),
                _addition("get_weather", "dup of existing"),
            ]},
            {"role": "assistant", "content": [_addition("enter_worktree", "dup again")]},
        ],
    }
    out = sanitize_anthropic_body(data)
    # 合并：enter_worktree 进 tools；get_weather 同名已存在 → first-wins 不覆盖
    assert out["tools"] == [tool_a, _addition("enter_worktree")["tool"]["definition"]]
    assert out["tools"][0] is tool_a  # 既有定义对象原样保留
    # 去重：同名第二/三次出现只移除块
    assert all(
        b.get("type") != "tool_addition"
        for m in out["messages"] for b in m["content"]
    )
    # 其余内容原样保留；assistant 消息移除块后 content 为空 → 整条丢弃
    assert out["messages"] == [{"role": "user", "content": [_text("hi")]}]


def test_same_name_only_removes_block():
    """同名已存在 → 仅移除块，tools 逐项不变。"""
    tool_x = _tool("read_file")
    data = {
        "tools": [tool_x],
        "messages": [{"role": "user", "content": [_text("q"), _addition("read_file")]}],
    }
    out = sanitize_anthropic_body(data)
    assert out["tools"] == [tool_x]
    assert out["messages"][0]["content"] == [_text("q")]


# ═══════════════════════════════════════════════════════════════
# 2. 空 content 丢消息 / 相邻同角色合并
# ═══════════════════════════════════════════════════════════════


def test_empty_content_drops_message():
    """移除后 content 为空 → 丢弃该整条消息；仅剩一条时 messages==[]。"""
    data = {
        "tools": [_tool("t")],
        "messages": [{"role": "user", "content": [_addition("t2")]}],
    }
    out = sanitize_anthropic_body(data)
    assert out["messages"] == []
    # definition 仍合并进了 tools（消息丢弃不回滚合并）
    assert [t["name"] for t in out["tools"]] == ["t", "t2"]


def test_adjacent_same_role_merged_after_drop():
    """丢弃中间消息造成 user 相邻 → 合并 content；str content 归一为 text 块。"""
    data = {
        "tools": [_tool("t")],
        "messages": [
            {"role": "user", "content": "a"},
            {"role": "assistant", "content": [_addition("t2")]},  # 移除后空 → 丢弃
            {"role": "user", "content": [_text("b")]},
        ],
    }
    out = sanitize_anthropic_body(data)
    assert out["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "a"}, _text("b")]},
    ]


def test_three_same_role_merged_transitively():
    """连续丢出 3 条同角色 → 合并为 1 条。"""
    data = {
        "tools": [_tool("t")],
        "messages": [
            {"role": "user", "content": [_text("1"), _addition("t")]},
            {"role": "user", "content": [_addition("t2")]},
            {"role": "user", "content": [_text("3")]},
        ],
    }
    out = sanitize_anthropic_body(data)
    assert out["messages"] == [
        {"role": "user", "content": [_text("1"), _text("3")]},
    ]


# ═══════════════════════════════════════════════════════════════
# 3. 新建 tools 数组
# ═══════════════════════════════════════════════════════════════


def test_create_tools_array_when_absent():
    """顶层无 tools 且有 definition 需合并 → 新建数组。"""
    data = {
        "model": "kimi-k3",
        "messages": [{"role": "user", "content": [_text("hi"), _addition("dyn_tool")]}],
    }
    out = sanitize_anthropic_body(data)
    assert "tools" in out
    assert out["tools"] == [_addition("dyn_tool")["tool"]["definition"]]
    assert out["messages"][0]["content"] == [_text("hi")]
    # 其余顶层字段原样保留
    assert out["model"] == "kimi-k3"


# ═══════════════════════════════════════════════════════════════
# 4. 无 tool_addition → 逐字节不变；残缺块不动；纯函数
# ═══════════════════════════════════════════════════════════════


def test_no_tool_addition_byte_identical():
    """无 tool_addition → 原对象返回，json.dumps 逐字节不变。"""
    data = {
        "model": "kimi-k3",
        "system": "be brief",
        "tools": [_tool("t")],
        "messages": [
            {"role": "user", "content": "plain string"},
            {"role": "assistant", "content": [_text("ok"), {
                "type": "tool_use", "id": "u1", "name": "t", "input": {},
            }]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "u1",
                                          "content": "done"}]},
        ],
    }
    before = json.dumps(data, ensure_ascii=False).encode("utf-8")
    out = sanitize_anthropic_body(data)
    assert out is data  # 原对象（快路径恒等）
    assert json.dumps(out, ensure_ascii=False).encode("utf-8") == before


def test_no_tool_addition_edge_bodies_untouched():
    """无 messages / 空 messages / content 非 list → 原对象返回。"""
    for body in [
        {"model": "m"},
        {"model": "m", "messages": []},
        {"model": "m", "messages": [{"role": "user", "content": "s"}]},
        {"model": "m", "messages": [{"role": "user"}]},
    ]:
        assert sanitize_anthropic_body(body) is body


def test_malformed_tool_addition_left_untouched():
    """残缺块（缺 tool/definition/name）不可无损转换 → 原样保留、逐字节不变。"""
    for bad in [
        {"type": "tool_addition"},
        {"type": "tool_addition", "tool": {}},
        {"type": "tool_addition", "tool": {"definition": {"description": "no name"}}},
        {"type": "tool_addition", "tool": {"definition": {"name": ""}}},
    ]:
        data = {"tools": [_tool("t")],
                "messages": [{"role": "user", "content": [_text("q"), bad]}]}
        before = json.dumps(data, ensure_ascii=False).encode("utf-8")
        out = sanitize_anthropic_body(data)
        assert out is data
        assert json.dumps(out, ensure_ascii=False).encode("utf-8") == before


def test_slow_path_does_not_mutate_input():
    """转换路径为纯函数：传入结构保持原样（便于调用方/日志复用）。"""
    data = {
        "tools": [_tool("t")],
        "messages": [
            {"role": "user", "content": [_text("hi"), _addition("t2")]},
            {"role": "assistant", "content": [_addition("t3")]},
            {"role": "user", "content": "tail"},
        ],
    }
    snapshot = copy.deepcopy(data)
    out = sanitize_anthropic_body(data)
    assert data == snapshot
    assert out is not data


# ═══════════════════════════════════════════════════════════════
# 5. 调用点接线：forward_to_cloud anthropic 分支（桩 urlopen）
# ═══════════════════════════════════════════════════════════════


class _WFile:
    def __init__(self):
        self.data = b""
    def write(self, b):
        self.data += b
    def flush(self):
        pass


class _FakeHandler:
    def __init__(self):
        self.wfile = _WFile()
        self.status = None
        self.sent_headers = {}
    def send_response(self, status):
        self.status = status
    def send_header(self, k, v):
        self.sent_headers[k] = str(v)
    def end_headers(self):
        pass


class _FakeResp:
    def __init__(self, status=200, body=b'{"ok":true,"usage":{}}'):
        self.status = status
        self._body = body
    def read(self):
        return self._body
    def close(self):
        pass
    def getheader(self, h, default=None):
        return default


def _make_cfg():
    from inferfabric.cloud_discovery import ProviderConfig
    return ProviderConfig(
        name="kimi",
        api_key="sk-test",
        anthropic_base="https://kimi.example/v1",
    )


def _make_cm():
    from inferfabric.cloud_discovery import CloudModel
    return CloudModel(
        model_id="kimi-k3",
        provider="kimi",
        openai_available=True,
        anthropic_available=True,
    )


@patch("inferfabric.forwarder.urlopen")
def test_forward_to_cloud_anthropic_strips_tool_addition(mock_urlopen):
    """接线：anthropic 分支转发的 body 不含 tool_addition 且 tools 已合并。"""
    mock_urlopen.return_value = _FakeResp()
    h = _FakeHandler()
    data = {
        "model": "kimi-k3",
        "tools": [_tool("get_weather")],
        "messages": [{"role": "user", "content": [
            _text("hi"),
            _addition("enter_worktree"),
            _addition("get_weather", "dup"),
        ]}],
    }
    result = forward_to_cloud(h, data, _make_cfg(), _make_cm(), protocol="anthropic")
    assert result.status == 200
    req = mock_urlopen.call_args.args[0]
    sent = json.loads(req.data.decode("utf-8"))
    assert "tool_addition" not in req.data.decode("utf-8")
    assert [t["name"] for t in sent["tools"]] == ["get_weather", "enter_worktree"]
    assert sent["messages"][0]["content"] == [_text("hi")]
    # OpenAI 分支不受影响：同 body 走 openai 协议不做净化（原始块保留）
    # —— 由快路径恒等契约与单点插入位置保证，此处不重复展开。


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))

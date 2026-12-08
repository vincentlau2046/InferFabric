"""unit/proxy/test_anthropic_sanitize.py — #141 anthropic 上游 body 净化（纯函数）

背景：CC ≥2.1.333 将会话中动态添加的工具以 tool_addition 块内联在消息 content
（内嵌 tool.definition）；kimi 等严格上游对未知块类型回笼统 400。

验收口径（#141 实施要求 v1）：
  - tool_addition.tool.definition 合并进顶层 tools（按 name 去重，同名仅移除块）
  - content 移除 tool_addition 块；移除后 content 为空 → 丢弃整条消息
  - 丢弃造成相邻同角色消息 → 合并 content
  - 顶层无 tools 且有 definition 需合并 → 新建数组
  - body 不含 tool_addition 时逐字节不变（恒等返回，不做重序列化）
"""
import json

import pytest

from inferfabric.proxy.anthropic_sanitize import sanitize_anthropic_body


def _tool_addition(name="EnterWorktree", description="create isolated git worktree"):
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


# ── 1. 无 tool_addition：恒等返回（逐字节不变） ──────────────────────────

def test_no_tool_addition_returns_identity_object():
    body = {"model": "k3.1-pro", "messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]}
    result = sanitize_anthropic_body(body)
    assert result is body  # 恒等：不深拷贝、不重序列化
    assert json.dumps(result) == json.dumps(body)


def test_string_content_body_untouched():
    body = {"model": "k3.1-pro", "messages": [{"role": "user", "content": "hi"}]}
    assert sanitize_anthropic_body(body) is body


def test_body_without_messages_untouched():
    body = {"model": "k3.1-pro"}
    assert sanitize_anthropic_body(body) is body


# ── 2. 合并 definition 进顶层 tools ─────────────────────────────────────

def test_merge_into_existing_tools():
    body = {
        "model": "k3.1-pro",
        "tools": [{"name": "Bash", "description": "run shell", "input_schema": {"type": "object"}}],
        "messages": [
            {"role": "user", "content": [
                {"type": "text", "text": "hello"},
                _tool_addition("EnterWorktree"),
            ]},
        ],
    }
    out = sanitize_anthropic_body(body)
    names = [t["name"] for t in out["tools"]]
    assert names == ["Bash", "EnterWorktree"]  # 追加，不覆盖既有
    assert out["tools"][0] == {"name": "Bash", "description": "run shell", "input_schema": {"type": "object"}}
    blocks = [b for b in out["messages"][0]["content"]]
    assert all(b.get("type") != "tool_addition" for b in blocks)
    assert blocks == [{"type": "text", "text": "hello"}]


def test_creates_tools_array_when_absent():
    body = {
        "model": "k3.1-pro",
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "hi"}, _tool_addition()]},
        ],
    }
    out = sanitize_anthropic_body(body)
    assert len(out["tools"]) == 1
    assert out["tools"][0]["name"] == "EnterWorktree"


# ── 3. 同名去重：仅移除块，不覆盖既有定义 ────────────────────────────────

def test_same_name_keeps_existing_tool_only_removes_block():
    existing = {"name": "EnterWorktree", "description": "existing def", "input_schema": {"type": "object"}}
    body = {
        "model": "k3.1-pro",
        "tools": [existing],
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "hi"}, _tool_addition("EnterWorktree")]},
        ],
    }
    out = sanitize_anthropic_body(body)
    assert out["tools"] == [existing]  # 只移除块，不覆盖既有定义
    assert all(b.get("type") != "tool_addition" for b in out["messages"][0]["content"])


def test_duplicate_additions_dedupe_by_name():
    body = {
        "model": "k3.1-pro",
        "messages": [
            {"role": "user", "content": [_tool_addition("A"), _tool_addition("A"), _tool_addition("B")]},
        ],
    }
    out = sanitize_anthropic_body(body)
    assert [t["name"] for t in out["tools"]] == ["A", "B"]


# ── 4. 空 content → 丢弃整条消息；相邻同角色合并 ─────────────────────────

def test_empty_content_after_removal_drops_message():
    body = {
        "model": "k3.1-pro",
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "before"}]},
            {"role": "assistant", "content": [_tool_addition()]},  # 移除后 content 空 → 丢消息
            {"role": "user", "content": [{"type": "text", "text": "after"}]},
        ],
    }
    out = sanitize_anthropic_body(body)
    # 原序列 user, assistant, user：assistant 被丢 → 剩 user, user → 相邻同角色 → 合并
    assert len(out["messages"]) == 1
    assert out["messages"][0]["role"] == "user"
    texts = [b["text"] for b in out["messages"][0]["content"] if b.get("type") == "text"]
    assert texts == ["before", "after"]


def test_adjacent_same_role_merged_only_when_created_by_drop():
    """无 tool_addition 时绝不合并（恒等）；仅在丢弃制造相邻时合并。"""
    same_role = [
        {"role": "user", "content": [{"type": "text", "text": "a"}]},
        {"role": "user", "content": [{"type": "text", "text": "b"}]},
    ]
    body = {"model": "m", "messages": same_role}
    assert sanitize_anthropic_body(body) is body  # 无 tool_addition → 原样（即便同角色相邻也不动）


# ── 5. 边界 ──────────────────────────────────────────────────────────────

def test_malformed_tool_addition_dropped_without_tools_change():
    body = {
        "model": "k3.1-pro",
        "messages": [
            {"role": "user", "content": [
                {"type": "text", "text": "hi"},
                {"type": "tool_addition"},  # 无 tool.definition
            ]},
        ],
    }
    out = sanitize_anthropic_body(body)
    assert "tools" not in out  # 无可合并 definition → 不新建 tools
    assert out["messages"][0]["content"] == [{"type": "text", "text": "hi"}]


def test_non_dict_block_in_content_passed_through():
    body = {
        "model": "k3.1-pro",
        "messages": [
            {"role": "user", "content": ["plain string block", _tool_addition()]},
        ],
    }
    out = sanitize_anthropic_body(body)
    assert out["messages"][0]["content"] == ["plain string block"]
    assert out["tools"][0]["name"] == "EnterWorktree"


# ── 6. 端到端形状：转换后可直接被 json.dumps（Anthropic 交替契约） ────────

def test_output_remains_json_serializable_and_alternating():
    body = {
        "model": "k3.1-pro",
        "stream": True,
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "q1"}, _tool_addition()]},
            {"role": "assistant", "content": [{"type": "text", "text": "r1"}]},
            {"role": "user", "content": [_tool_addition()]},  # 整条丢弃
            {"role": "user", "content": [{"type": "text", "text": "q2"}]},  # 与前丢弃后相邻 → 合并
        ],
    }
    out = sanitize_anthropic_body(body)
    json.dumps(out)  # 不抛
    roles = [m["role"] for m in out["messages"]]
    assert roles == ["user", "assistant", "user"]
    assert out["messages"][2]["content"] == [{"type": "text", "text": "q2"}]


# ── 7. 终审 I5a：字符串消息合并产物必须全是块（裸串 → 翻译层 400） ──────

def test_merge_of_string_messages_yields_blocks_only():
    from inferfabric.anthropic_translate import anthropic_to_openai_request
    body = {
        "model": "m",
        "messages": [
            {"role": "user", "content": "first"},
            {"role": "user", "content": [
                {"type": "tool_addition",
                 "tool": {"definition": {"name": "t1", "input_schema": {}}}},
                {"type": "text", "text": "second"},
            ]},
        ],
    }
    out = sanitize_anthropic_body(body)
    merged = out["messages"][0]["content"]
    assert isinstance(merged, list) and len(merged) == 2
    for block in merged:
        assert isinstance(block, dict) and block.get("type"), \
            f"裸字符串进入合并产物: {block!r}"
    # 翻译层可消费（此前在此抛错 → 桥 400）
    oai = anthropic_to_openai_request(out)
    assert oai["messages"][0]["content"]


def test_merge_string_with_list_content_blocks():
    body = {
        "model": "m",
        "messages": [
            {"role": "assistant", "content": "plain string"},
            {"role": "assistant", "content": [
                {"type": "tool_addition",
                 "tool": {"definition": {"name": "t1", "input_schema": {}}}},
            ]},
        ],
    }
    out = sanitize_anthropic_body(body)
    # 第二条 content 移除后为空被丢弃 → 无合并发生，首条字符串原样
    assert len(out["messages"]) == 1
    assert out["messages"][0]["content"] == "plain string"
    assert out["tools"][0]["name"] == "t1"

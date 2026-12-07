"""anthropic_sanitize — #141: anthropic 云路由上游 body 净化（纯函数）

问题：CC ≥2.1.333 会把会话中动态添加的工具以 ``tool_addition`` 内容块内联进
消息 content（内嵌 ``tool.definition``）。严格上游（如 kimi 的 Anthropic 兼容层）
不认识该块类型，回笼统 400 ``Invalid request Error``。

v1 方案（仅转换，探测缓存/能力路由留待 v2）：在 forwarder 的 anthropic 分支、
序列化前调用 :func:`sanitize_anthropic_body`：

  1. ``tool_addition.tool.definition``（dict 且 name 非空）合并进顶层 ``tools``，
     按 name 去重；同名已存在 → 仅移除块，不覆盖既有定义；顶层无 tools → 新建数组。
  2. 消息 content 移除全部 ``tool_addition`` 块（含畸形块）；移除后 content 为空
     → 丢弃整条消息。
  3. 丢弃造成的相邻同角色消息 → 合并 content（list+list 拼接，字符串包装成块）。
  4. body 不含 ``tool_addition`` → 恒等返回原对象（不做任何拷贝/重序列化，
     上游 ``json.dumps`` 逐字节不变）。
  5. 恒不修改入参（返回新 dict 或原对象）。

OpenAI 路径不经此函数（净化的门只开在 anthropic 分支）。
"""

__all__ = ["sanitize_anthropic_body"]


def _extract_definition(block):
    """从 tool_addition 块取可合并的 tool definition；不可合并返回 None。"""
    tool = block.get("tool")
    if not isinstance(tool, dict):
        return None
    definition = tool.get("definition")
    if isinstance(definition, dict) and definition.get("name"):
        return definition
    return None


def _as_content_list(content):
    """合并用：把 content 归一为块列表。

    终审 I5a：字符串必须包装成 text 块而非裸串 —— 此前 ``[content]`` 把
    字符串原样放进列表，相邻同角色合并产物含裸串，翻译层直接抛错（桥 400）。
    """
    if content is None:
        return []
    if isinstance(content, list):
        return list(content)
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [content]


def sanitize_anthropic_body(body):
    """剥离 anthropic 请求体中的 CC ``tool_addition`` 块。

    无 ``tool_addition`` 时原样返回入参对象；有则返回新 dict（入参不被修改）。
    """
    if not isinstance(body, dict):
        return body
    messages = body.get("messages")
    if not isinstance(messages, list):
        return body

    # 1) 廉价存在性扫描：无 tool_addition → 恒等返回（逐字节不变的关键）
    has_addition = any(
        isinstance(msg, dict)
        and isinstance(msg.get("content"), list)
        and any(
            isinstance(block, dict) and block.get("type") == "tool_addition"
            for block in msg["content"]
        )
        for msg in messages
    )
    if not has_addition:
        return body

    # 2) 既有 tools 名单（同名去重：仅移除块，不覆盖既有定义）
    existing_tools = body.get("tools")
    had_tools_list = isinstance(existing_tools, list)
    new_tools = list(existing_tools) if had_tools_list else []
    known_names = {
        t.get("name") for t in new_tools if isinstance(t, dict) and t.get("name")
    }

    # 3) 逐消息剥离 tool_addition 块
    stripped = []
    for msg in messages:
        if not isinstance(msg, dict) or not isinstance(msg.get("content"), list):
            stripped.append(msg)  # 字符串 content / 畸形消息：原样保留
            continue
        content = msg["content"]
        kept = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_addition":
                definition = _extract_definition(block)
                if definition is not None and definition["name"] not in known_names:
                    new_tools.append(definition)
                    known_names.add(definition["name"])
                # 畸形块：无可合并 definition，仅丢弃
            else:
                kept.append(block)
        if not kept:
            continue  # content 移除后为空 → 丢弃整条消息
        if len(kept) == len(content):
            stripped.append(msg)  # 本消息无改动：保留原对象
        else:
            stripped.append({**msg, "content": kept})

    # 4) 丢弃造成的相邻同角色消息合并（list+list 拼接；字符串包装成块）
    merged = []
    for msg in stripped:
        if (
            merged
            and isinstance(msg, dict)
            and isinstance(merged[-1], dict)
            and msg.get("role") == merged[-1].get("role")
        ):
            prev = merged[-1]
            merged[-1] = {
                **prev,
                "content": _as_content_list(prev.get("content"))
                + _as_content_list(msg.get("content")),
            }
        else:
            merged.append(msg)

    out = dict(body)
    out["messages"] = merged
    if had_tools_list or new_tools:
        out["tools"] = new_tools
    return out

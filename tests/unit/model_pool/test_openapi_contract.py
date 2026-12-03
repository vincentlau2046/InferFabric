"""槽位11第一段：模型池族「注册↔spec 零缺口」契约测试。

背景（2026-12-03 冻结例外，用户裁决）：handler 注册了 11 个「方法+路径」
组合（6 GET + 5 POST，见 proxy/handler.py），openapi.yaml 此前只文档化
1 个；components/schemas.yaml 把 ModelPoolsView.raw 写成 string，而
admin.py 的 snapshot_and_raw() 实际返回配置对象或 null。本测试钉死：

  1. _GET_ROUTES/_POST_ROUTES 中每个 /admin/model-pools* 路由在 spec 都
     有对应 operation，反之亦然（0 缺口，防再次漂移）；
  2. spec 不得为模型池族声明 PUT（模型池族仅 GET/POST；server 无 PUT
     路由，更新走 POST 携带 expected_revision — handler.py POST_ROUTES
     注释同源）；
  3. raw 的 schema 类型 = object|null（admin.py 实况，非 string）；
  4. 每个模型池 operation 都文档化 200 与 403（_admin 门禁对 /admin/*
     恒在 — issue #47 零凭证语义）。
"""

from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[3]

_MP = "/admin/model-pools"


def _is_model_pool_path(path: str) -> bool:
    return path == _MP or path.startswith(_MP + "/")


def _handler_ops() -> set:
    from inferfabric.proxy.handler import _GET_ROUTES, _POST_ROUTES

    ops: set = set()
    for method, table in (("get", _GET_ROUTES), ("post", _POST_ROUTES)):
        ops |= {(method, p) for p in table if _is_model_pool_path(p)}
    return ops


def _spec_ops(spec: dict) -> set:
    ops: set = set()
    for path, item in (spec.get("paths") or {}).items():
        if not _is_model_pool_path(path):
            continue
        for method in ("get", "post", "put", "delete", "patch"):
            if method in item:
                ops.add((method, path))
    return ops


def test_handler_model_pool_routes_all_documented_and_vice_versa():
    """注册表与 spec 的模型池族 (method, path) 集合必须完全相等。"""
    from inferfabric.api_spec import get_openapi_spec

    handler_ops = _handler_ops()
    spec_ops = _spec_ops(get_openapi_spec())
    assert handler_ops, "handler 路由表中应存在 /admin/model-pools* 路由"
    assert handler_ops == spec_ops, (
        f"注册↔spec 缺口：仅注册未文档化={sorted(handler_ops - spec_ops)}，"
        f"仅文档化未注册={sorted(spec_ops - handler_ops)}")


def test_model_pool_spec_declares_no_put():
    """同步 server 仅路由 GET/POST；模型池族不得出现 PUT 声明。"""
    from inferfabric.api_spec import get_openapi_spec

    for path, item in (get_openapi_spec().get("paths") or {}).items():
        if _is_model_pool_path(path):
            assert "put" not in item, f"{path} 不得声明 PUT（实际写入为 POST）"


def test_model_pools_view_raw_type_matches_admin_semantics():
    """raw 实际是配置对象或 null（admin.py snapshot_and_raw 单锁同代读取），
    schema 不得声明为 string。"""
    schemas = yaml.safe_load(
        (REPO / "api-spec" / "components" / "schemas.yaml")
        .read_text(encoding="utf-8"))
    raw = schemas["ModelPoolsView"]["properties"]["raw"]
    declared = raw.get("type")
    assert isinstance(declared, list), (
        f"raw 类型须为 [object, null] 数组形式（同 load_error 风格），当前: {declared!r}")
    assert set(declared) == {"object", "null"}, (
        f"raw 实际是配置对象或 null，当前声明: {declared!r}")


def test_every_model_pool_operation_documents_200_and_403():
    """每个模型池 operation 至少文档化 200 与 403（admin 门禁恒在）。"""
    from inferfabric.api_spec import get_openapi_spec

    for path, item in (get_openapi_spec().get("paths") or {}).items():
        if not _is_model_pool_path(path):
            continue
        for method in ("get", "post"):
            op = item.get(method)
            if op is None:
                continue
            responses = op.get("responses") or {}
            assert "200" in responses, f"{method.upper()} {path} 缺 200 文档"
            assert "403" in responses, (
                f"{method.upper()} {path} 缺 403 文档（_admin 门禁对 /admin/* 恒在）")


def test_delete_routes_hold_no_model_pool_paths():
    """模型池族只存在于 GET/POST 路由表；DELETE 表出现即漂移（评审 #4）。"""
    from inferfabric.proxy.handler import _DELETE_ROUTES

    leaked = [p for p in _DELETE_ROUTES if _is_model_pool_path(p)]
    assert leaked == [], f"DELETE 路由表出现模型池路径: {leaked}"


def _iter_refs(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str):
                yield value
            else:
                yield from _iter_refs(value)
    elif isinstance(node, list):
        for value in node:
            yield from _iter_refs(value)


def test_all_refs_resolve():
    """spec 与 schemas 的全部 $ref 必须可解析（评审 #4：此前仅人工脚本验证）。

    openapi.yaml 树内只允许两种形态：跨文件 ./components/schemas.yaml#/X
    与本文件 #/components/responses/X；schemas.yaml 只允许本文件 #/X。
    """
    from inferfabric.api_spec import get_openapi_spec

    spec = get_openapi_spec()
    schemas = yaml.safe_load(
        (REPO / "api-spec" / "components" / "schemas.yaml")
        .read_text(encoding="utf-8"))
    responses = (spec.get("components") or {}).get("responses") or {}
    for ref in _iter_refs(spec):
        if ref.startswith("./components/schemas.yaml#/"):
            assert ref.split("#/", 1)[1] in schemas, f"悬空 schema 引用: {ref}"
        elif ref.startswith("#/components/responses/"):
            name = ref.split("#/components/responses/", 1)[1]
            assert name in responses, f"悬空 responses 引用: {ref}"
        else:
            raise AssertionError(f"未识别的 $ref 形态: {ref}")
    for ref in _iter_refs(schemas):
        assert ref.startswith("#/") and ref.split("#/", 1)[1] in schemas, (
            f"schemas.yaml 悬空/异形引用: {ref}")

"""inferfabric/model_pool/catalog.py — 池候选目录（v7.9.0）。

目录回答的域问题是「池候选可以引用什么」。此前前端自行刮 /models 与
/admin/cloud/providers 逆向猜 schema，字段一变即静默断（云目录曾因此
恒空）；现由后端一次性构建权威视图，前端只消费。

7.9.0 语义（能力归模型，池归优先级）：
  - local  = models.d 中 model_type 为 llm/vl 的模型（chat 池；TTS/ASR/
    embedding 不进 chat 池 — 选了也永远不可用）。条目名 = served_name
    （池候选引用 served_name，dispatch 评审 #15）。vision = model_type
    是否 vl（模型本体声明，跟模型走），modality 保留供编辑器提示展示。
  - cloud  = cloud_models（发现后可路由集合）— 与 runtime_view 同源，
    「目录里出现的 ⇔ dispatch 能路由到的」按构造一致。provider.candidates
    里的非 routable 别名（如 glm-5-failover）按构造不进目录。
    vision = supports_vision is True（必须显式声明；None/False = 不能）。
  - protocols：云来自发现结果（openai/anthropic available），本地按引擎
    映射声明（declared 态 — 证据系统区分 declared/probed，语义不变）。
  - 池候选 features 字段已退役（7.8.0 的候选级能力声明作废），目录不再
    携带该键。

可扩展性：本响应是运营视图唯一的「候选元数据总线」。Phase 2/3 只做
加法 — 条目可追加 latency/degraded/evidence 等字段，前端选择键编码
（'local:<name>' / 'cloud:<provider>/<model_id>'）不变。多模态池未来
经 ?kind= 参数支持。
"""

import logging

log = logging.getLogger("inferfabric.model_pool.catalog")

# 本地引擎 → 声明协议。vllm/ninfer/sglang 有本地 anthropic 路径
# （forward_anthropic_local 直通引擎原生 /v1/messages，不翻译）→ 双协议声明；
# ninfer 有 7 天线上实证（6615 TXT + 3483 VL 次 /v1/messages → LOCAL，
# 2026-10-28 池 bug #1）；sglang 为用户确认（本地框架默认双协议，
# 2026-10-28 顺带开启）。其余引擎保守只声明 openai — 声明可被证据系统
# 探测推翻/证实，宁可少声明不虚报。
_LOCAL_PROTOCOLS: dict[str, list[str]] = {
    "vllm": ["openai", "anthropic"],
    "ninfer": ["openai", "anthropic"],
    "sglang": ["openai", "anthropic"],
}


def local_protocols_for_engine(engine: str) -> list[str]:
    """引擎的本地协议声明（目录与 registry 存量自愈共用同一映射源）。"""
    return list(_LOCAL_PROTOCOLS.get(engine, ["openai"]))


def local_protocols_for_model(engine: str, anthropic_native: bool = False) -> list[str]:
    """按模型实例的协议声明（PLAN-2026-11-15 v2 Task 3）。

    Mac 事实：llama_cpp 引擎在 llama-server b12361+ 原生 /v1/messages
    （models.d 里 anthropic_native: true）— 直连路径 handler 已按
    model_obj.anthropic_native 分流原生/翻译桥，但池声明此前只看引擎名，
    llama_cpp 恒 openai-only → 带原生能力的模型被池静默排除、悄悄改选
    云端。anthropic_native=True 追加 anthropic 声明；引擎映射仍然生效
    （vllm/ninfer/sglang 双协议不依赖该标志）。
    """
    protocols = local_protocols_for_engine(engine)
    if anthropic_native and "anthropic" not in protocols:
        protocols = protocols + ["anthropic"]
    return protocols


def build_catalog(pm) -> dict:
    """构建候选目录（纯读，零副作用，不出网）。"""
    return {"local": _local_entries(pm), "cloud": _cloud_entries(pm)}


def _local_entries(pm) -> list[dict]:
    mgr = getattr(pm, "mgr", None)
    list_models = getattr(mgr, "list_models", None)
    if list_models is None:
        return []
    try:
        models = list_models() or []
    except Exception as e:   # 目录降级 — 不阻塞页面
        log.warning("catalog: list_models failed: %s", e)
        return []
    get_model = getattr(mgr, "get_model", None)
    out = []
    for m in models:
        if not isinstance(m, dict) or m.get("model_type") not in ("llm", "vl"):
            continue
        name = m.get("name")
        if not name:
            continue
        served = name
        if get_model is not None:
            try:
                mc = get_model(name)
                served = (getattr(mc, "served_name", None) or name) \
                    if mc is not None else name
            except Exception:
                served = name
        engine = m.get("type") or ""
        # 7.9.0：能力归模型 — vision 判定源 = models.d model_type，
        # 目录只做展示透传；modality 保留供编辑器提示展示。
        out.append({
            "name": served,
            "active": bool(m.get("active")),
            "engine": engine,
            "modality": m.get("modality"),
            "context_window": m.get("context_window"),
            "protocols": local_protocols_for_engine(engine),
            "vision": m.get("model_type") == "vl",
        })
    return out


def _cloud_entries(pm) -> list[dict]:
    cloud = getattr(pm, "cloud", None)
    models = getattr(cloud, "cloud_models", None) or {}
    out = []
    for key in sorted(models):
        cm = models[key]
        # #97：provider/model_id 以对象属性为准，不做键字符串拆分 —— 含 /
        # 的 model_id（如 opencodex 的 kimi/k3.1-pro）短键会被 partition
        # 拆出幽灵 provider/幽灵模型。每个可路由模型恒有前缀键（发现期双键
        # 注册同一对象），仅前缀键入目录；短键信息由对象完整承载。
        provider, model_id = cm.provider, cm.model_id
        if not provider or not model_id or key != "{}/{}".format(provider, model_id):
            continue
        # 终审 I4：池执行走 forwarder 原生转发（无转换桥）—— 有 provider
        # 配置时按「上游原生端点」宣告池协议；转换派生的 anthropic_available
        # 只属于 /v1/messages 网关入口，不是池可执行协议。接入开关关闭
        # （anthropic_access=False）→ 即便原生 anthropic_base 也拒绝。
        # 无 providers 可见（旧测试替身/退化形态）→ 回退 cm 标志（原行为）。
        provider_cfg = (getattr(cloud, "providers", None) or {}).get(provider)
        if provider_cfg is not None:
            protocols = [p for p, ok in (
                ("openai", bool(getattr(provider_cfg, "openai_base", ""))),
                ("anthropic", bool(getattr(provider_cfg, "anthropic_base", ""))
                 and bool(getattr(cm, "anthropic_access", True))),
            ) if ok]
        else:
            protocols = [p for p, ok in (
                ("openai", getattr(cm, "openai_available", True)),
                ("anthropic", getattr(cm, "anthropic_available", False)),
            ) if ok]
        if not protocols:
            protocols = ["openai"]   # 至少声明 openai（无可用标志 = 老条目）
        # 7.9.0：vision 必须显式声明 — supports_vision is True 才算
        # vision-capable；supports_tools 与路由无关（tools 恒真不建模）
        out.append({
            "provider": provider,
            "model_id": model_id,
            "protocols": protocols,
            "vision": getattr(cm, "supports_vision", None) is True,
            "active": True,   # 在 cloud_models = 已发现即可路由
            "context_window": (getattr(cm, "context_window", None)
                               or getattr(cm, "contextWindow", None)),
        })
    return out

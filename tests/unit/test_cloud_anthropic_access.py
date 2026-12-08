"""CloudModel.anthropic_access 接入开关（release/7.12.48 F2a）。

契约（SPEC §4-F2）：
- 缺省 True（存量状态无 anthropic 键 = CC 即插即用，向后兼容）；
- spec 显式 anthropic: false → 注册表条目（短名/前缀双键）access=False、
  available=False —— 即便 provider 有 openai_base 也绝不静默转换；
- openai-only provider + access True → available=True（语义翻转点：
  可用性不再绑定 anthropic_base，转换桥接管）；
- provider 双端点皆无 → available=False；
- 序列化回合：false 显式落盘、缺席（=True）不落盘、其余 spec 字段不丢；
- update_model_spec 接受 anthropic：True 回缺省（删键）、False 持久化。
"""
import threading

from inferfabric.cloud_discovery import CloudDiscovery, ProviderConfig


def _mgr(providers: dict) -> CloudDiscovery:
    """最小实例（对齐 test_cloud_spec_attrs 模式，绕过 __init__）。"""
    mgr = object.__new__(CloudDiscovery)
    mgr._providers = providers
    mgr._env_key_for_provider = lambda name: f"PROV_{name.upper()}_API_KEY"
    mgr._rebuild_provider_registry = lambda *a, **k: None
    mgr._cloud_models = {}
    mgr._models_lock = threading.Lock()
    mgr._retired_aliases = {}
    return mgr


def _prov(**kw) -> ProviderConfig:
    kw.setdefault("name", "prov")
    return ProviderConfig(**kw)


# ── 缺省与派生 ────────────────────────────────────────────────────────

def test_default_access_true_openai_only_available():
    mgr = _mgr({"prov": _prov(openai_base="https://x.example/v1", model_specs={"m1": {}})})
    merged = {}
    mgr._register_spec_only_models(merged)
    m = merged["m1"]
    assert m.anthropic_access is True
    assert m.anthropic_available is True      # 转换桥接管，不再要求 anthropic_base


def test_spec_false_disables_access_on_both_keys():
    mgr = _mgr({"prov": _prov(openai_base="https://x.example/v1",
                              model_specs={"m1": {"model_id": "vendor/m1",
                                                  "anthropic": False}})})
    merged = {}
    mgr._register_spec_only_models(merged)
    for key in ("m1", "prov/m1"):
        assert merged[key].anthropic_access is False, key
        assert merged[key].anthropic_available is False, key


def test_no_endpoint_available_false():
    mgr = _mgr({"prov": _prov(model_specs={"m1": {}})})
    merged = {}
    mgr._register_spec_only_models(merged)
    assert merged["m1"].anthropic_access is True
    assert merged["m1"].anthropic_available is False


def test_anthropic_base_provider_keeps_direct_available():
    mgr = _mgr({"prov": _prov(openai_base="https://x.example/v1",
                              anthropic_base="https://x.example/ant/v1",
                              model_specs={"m1": {}})})
    merged = {}
    mgr._register_spec_only_models(merged)
    assert merged["m1"].anthropic_available is True


# ── 序列化回合（公开仓/存量兼容：缺席即 True，false 显式落盘） ─────────

def test_roundtrip_false_persisted_other_fields_kept():
    mgr = _mgr({"prov": _prov(model_specs={"m1": {"anthropic": False,
                                                  "supports_vision": True}})})
    md = mgr._serialize_providers()["providers"]["prov"]["models"]["m1"]
    assert md["anthropic"] is False
    assert md["supports_vision"] is True


def test_roundtrip_absent_key_means_true():
    # 存量 YAML 无 anthropic 键 → 加载后 spec 无键 → merge 后 access=True
    mgr = _mgr({"prov": _prov(model_specs={"m1": {"supports_vision": True}})})
    md = mgr._serialize_providers()["providers"]["prov"]["models"]["m1"]
    assert "anthropic" not in md              # 缺省态不落盘（YAML 最小差异）
    cfg = mgr._providers["prov"]
    m = mgr._merge_model_spec(_model("m1"), cfg)
    assert m.anthropic_access is True


def test_merge_false_spec_via_short_name_fallback():
    # 落盘 spec 键是短名、model.model_id 是全名的场景（_merge_model_spec 兜底路径）
    mgr = _mgr({"prov": _prov(model_specs={"m1": {"anthropic": False}})})
    m = mgr._merge_model_spec(_model("vendor/m1"), mgr._providers["prov"])
    assert m.anthropic_access is False


# ── update_model_spec 开关分支 ────────────────────────────────────────

def test_update_spec_anthropic_toggle():
    mgr = _mgr({"prov": _prov(model_specs={"m1": {}})})
    mgr.update_model_spec("prov", "m1", {"anthropic": False})
    assert mgr._providers["prov"].model_specs["m1"]["anthropic"] is False
    mgr.update_model_spec("prov", "m1", {"anthropic": True})
    assert "anthropic" not in mgr._providers["prov"].model_specs["m1"]


# ── 测试桩 ────────────────────────────────────────────────────────────

def _model(model_id: str):
    from inferfabric.cloud_discovery import CloudModel
    return CloudModel(model_id=model_id, provider="prov")


# ── 终审 I7：/v1/models 载荷一致暴露接入开关与派生可用性 ─────────────

def test_to_api_dict_exposes_anthropic_flags():
    from inferfabric.cloud_discovery import CloudModel
    d = CloudModel(model_id="m", provider="p").to_api_dict()
    assert d["anthropic_access"] is True          # 缺省开
    assert d["anthropic_available"] is False      # 无任何上游端点
    d2 = CloudModel(model_id="m", provider="p",
                    anthropic_available=True, anthropic_access=False).to_api_dict()
    assert d2["anthropic_access"] is False
    assert d2["anthropic_available"] is True

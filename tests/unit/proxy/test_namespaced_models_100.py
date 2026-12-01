"""#100 双键注册表斜杠过滤残留（R1–R4）+ 同根因别名撞名漏报。

#97/#98 修好了 catalog + 全局 models 两处；本文件收口其余同根因消费方：
- R1 `_handle_v1_models`：`"/" in model_id` 整类跳过 → namespaced 云模型
  （kimi/k3.1-pro 等，生产请求日志实测在用）不进 /v1/models；
- R2 `_load_price_config`：价格表键空间与请求日志 model 键错位 →
  namespaced 行静默 unpriced；
- R3 discover/reload 响应计数：`"/" not in k` 漏报 namespaced 模型；
- R4 provider-impact routable_count：同过滤 → 该 provider 计 0；
- 别名撞名集合（alias PUT）：namespaced id 不进撞名空间 → 可设别名
  静默遮蔽真实云模型 id。

统一口径：按 (provider, model_id) 对象属性去重（#72 routable_entries 同源），
计数与列表以 routable_entries 为准。
"""

import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_ROOT))
_deps = _ROOT / "_deps"
if _deps.is_dir():
    sys.path.insert(0, str(_deps))

from inferfabric.cloud_discovery import CloudDiscovery, CloudModel, SecretsManager
from inferfabric.metrics_aggregator import cost_of_row
from inferfabric.proxy.handler import ProxyHandler
from inferfabric.proxy_manager import ProxyManager


def _mk_cd(tmp_path):
    cd = CloudDiscovery(config_path=None)
    cd._config_path = tmp_path / "cloud_provider.yaml"
    cd._secrets_mgr = SecretsManager(path=tmp_path / "secrets.env")
    cd._inject_secrets_env = lambda: None

    from inferfabric.cloud_discovery import ProviderConfig
    cd._providers["opencodex"] = ProviderConfig(
        name="opencodex", api_key="sk-x", openai_base="https://api.o.com/v1",
        enabled=True, discovery_enabled=True, key_env_var="IFF_O_KEY")
    cd._providers["atlaswork"] = ProviderConfig(
        name="atlaswork", api_key="sk-y", openai_base="https://api.a.com/v1",
        enabled=True, discovery_enabled=True, key_env_var="IFF_A_KEY")
    # namespaced 上游 id（opencodex/kimi 系）+ 两个 provider 短名碰撞样本
    cd._candidates["opencodex"] = [
        CloudModel(model_id="kimi/k3.1-pro", provider="opencodex",
                   discovered_at=time.time()),
        CloudModel(model_id="glm-5", provider="opencodex",
                   discovered_at=time.time()),
    ]
    cd._candidates["atlaswork"] = [
        CloudModel(model_id="glm-5", provider="atlaswork",
                   discovered_at=time.time()),
    ]
    for name in ("opencodex", "atlaswork"):
        cfg = cd.providers[name]
        cfg.enabled_models = [m.model_id for m in cd._candidates[name]]
        cd._rebuild_provider_registry(name, cfg)
    return cd


def _mk_v1_pm(tmp_path, cd):
    return SimpleNamespace(
        mgr=SimpleNamespace(active_services=[], _models={}, get_model=lambda s: None),
        cloud=cd, ensure_cloud_discovered=lambda: None)


def _mk_handler(command="GET", body=None):
    h = ProxyHandler.__new__(ProxyHandler)
    h.command = command
    h._sent = []
    h._send_json = lambda data, status=200, extra_headers=None: h._sent.append((data, status))
    h._read_body = lambda: body if body is not None else {}
    return h


class TestR1V1Models:
    def test_v1_models_lists_slash_bearing_cloud_ids_once(self, tmp_path):
        cd = _mk_cd(tmp_path)
        pm = _mk_v1_pm(tmp_path, cd)
        h = _mk_handler()
        h._handle_v1_models(pm)
        data, status = h._sent[-1]
        assert status == 200
        ids = [m["id"] for m in data["data"]]
        # RED 现状：kimi/k3.1-pro 整类缺席；GREEN：恰一次
        assert ids.count("kimi/k3.1-pro") == 1, ids
        # 跨 provider 短名碰撞（两个 glm-5）各自列出，无前缀键重复
        assert ids.count("glm-5") == 2, ids
        assert not [i for i in ids if i.startswith("opencodex/") or i.startswith("atlaswork/")], \
            "provider 前缀键不得作为独立条目重复列出"

    def test_alias_namespace_includes_namespaced_ids(self, tmp_path):
        """纵深防御 pin：与 namespaced 云 id 同名的别名必须 400 alias_conflict。

        主防线是 validate_alias 的 "/" 禁令（别名本就无法含 /）；本测试钉住
        端点级不变量 —— 无论哪条规则触发，此类别名都不落盘。撞名集合取
        注册表全键（含 namespaced id 与前缀键）为第二道防线：即便未来放宽
        命名规则，静默遮蔽真实云 id 仍被撞名检查拦截（#100）。
        """
        cd = _mk_cd(tmp_path)
        pm = SimpleNamespace(
            mgr=SimpleNamespace(_models={}), cloud=cd,
            pool_registry=None)
        h = _mk_handler("POST", {
            "provider": "opencodex",
            "alias": "kimi/k3.1-pro", "model_id": "glm-5",
            "expected_config_fingerprint": cd.disk_fingerprint()})
        h._handle_cloud_provider_alias(pm)
        data, status = h._sent[-1]
        assert status == 400 and data.get("error") == "alias_conflict", \
            f"别名占用云模型 namespaced id 须被拒绝：{data}"
        assert cd.providers["opencodex"].aliases == {}, "被拒别名不得落盘"


class TestR2PriceKeySpace:
    def _stub_pm(self, cd):
        return SimpleNamespace(cloud=cd)

    def test_price_lookup_matches_log_model_for_namespaced_id(self, tmp_path):
        """R2：价格键空间覆盖请求日志的 model 拼写（注册表双键 + model_id），
        namespaced 行不静默 unpriced。spec 写入后 rebuild 注册表（生产
        update_model_spec 路径）—— 价格经 CloudModel 对象属性入表。"""
        cd = _mk_cd(tmp_path)
        # opencodex/glm-5 配价（spec 键 = 上游 id 拼写）
        cd.providers["opencodex"].model_specs["glm-5"] = {
            "price_input": 4.0, "price_output": 18.0}
        cd.providers["opencodex"].model_specs["kimi/k3.1-pro"] = {
            "price_input": 2.0, "price_output": 8.0}
        cd._rebuild_provider_registry("opencodex", cd.providers["opencodex"])
        prices = ProxyManager._load_price_config(self._stub_pm(cd))
        # namespaced model_id：注册表任一拼写 + model_id 属性拼写都可查
        for key in ("kimi/k3.1-pro", "opencodex/kimi/k3.1-pro"):
            assert key in prices, f"价格表缺注册表拼写 {key}（R2）"
        row = {"model": "kimi/k3.1-pro", "cloud_provider": "opencodex",
               "tokens_in": 1_000_000, "tokens_in_cached": 0, "tokens_out": 0}
        assert cost_of_row(prices, row) == pytest.approx(2.0), \
            "日志 model=kimi/k3.1-pro 的行必须命中价格（不 unpriced）"

    def test_cross_provider_collision_keeps_priced_entry_only(self, tmp_path):
        """跨 provider 短名碰撞：atlaswork/glm-5 未配价不得带入价格表覆盖
        opencodex/glm-5 的已配价（键空间统一后的回归防线）。"""
        cd = _mk_cd(tmp_path)
        cd.providers["opencodex"].model_specs["glm-5"] = {
            "price_input": 4.0, "price_output": 18.0}
        cd._rebuild_provider_registry("opencodex", cd.providers["opencodex"])
        prices = ProxyManager._load_price_config(self._stub_pm(cd))
        assert prices["glm-5"].price_input == 4.0


class TestR3Counts:
    def test_discover_count_includes_namespaced_models(self, tmp_path, monkeypatch):
        cd = _mk_cd(tmp_path)
        monkeypatch.setattr(cd, "_discover_provider", lambda cfg: [])
        pm = SimpleNamespace(cloud=cd, _cloud_discovered=False,
                             refresh_metrics_prices=lambda: True,
                             pool_registry=None)
        h = _mk_handler("POST")
        h._handle_cloud_discover(pm)
        data, status = h._sent[-1]
        assert status == 200
        # 3 个唯一模型（kimi/k3.1-pro + opencodex/glm-5 + atlaswork/glm-5），
        # 注册表双键膨胀后是 6 键 —— 计数与 models 列表都按去重口径
        assert data["cloud_models"] == 3, data
        ids = [m["id"] for m in data["models"]]
        assert sorted(ids) == ["glm-5", "glm-5", "kimi/k3.1-pro"], ids

    def test_cloud_reload_count_includes_namespaced_models(self, tmp_path, monkeypatch):
        cd = _mk_cd(tmp_path)
        monkeypatch.setattr(cd, "_discover_provider", lambda cfg: [])
        monkeypatch.setattr(cd, "start_polling", lambda: None)
        pm = SimpleNamespace(cloud=cd, _cloud_discovered=False,
                             refresh_metrics_prices=lambda: True,
                             pool_registry=None)
        # reload 走实例自身 _config_path（fixture 已指向 tmp）—— 落一份与
        # fixture 等价的 2-provider 配置，白名单 floor = 3 个唯一模型
        (tmp_path / "cloud_provider.yaml").write_text(
            "providers:\n"
            "  opencodex:\n"
            "    api_key: sk-x\n"
            "    openai_base: https://api.o.com/v1\n"
            "    enabled: true\n"
            "    enabled_models: [kimi/k3.1-pro, glm-5]\n"
            "  atlaswork:\n"
            "    api_key: sk-y\n"
            "    openai_base: https://api.a.com/v1\n"
            "    enabled: true\n"
            "    enabled_models: [glm-5]\n",
            encoding="utf-8")
        h = _mk_handler("POST")
        h._handle_cloud_reload(pm)
        data, status = h._sent[-1]
        assert status == 200
        assert data["providers"] == 2, data
        assert data["cloud_models"] == 3, data


class TestR4ProviderImpactCount:
    def test_routable_count_uses_provider_entries(self, tmp_path):
        cd = _mk_cd(tmp_path)
        pm = SimpleNamespace(cloud=cd, pool_registry=SimpleNamespace(
            snapshot=lambda: SimpleNamespace(pools={})))
        h = _mk_handler()
        h.path = "/admin/cloud/provider-impact?name=opencodex"
        h._handle_cloud_provider_impact(pm)
        data, status = h._sent[-1]
        assert status == 200, data
        assert data["routable_count"] == len(cd.routable_entries("opencodex")) == 2, \
            f"R4：namespaced 模型须计入 routable_count：{data}"

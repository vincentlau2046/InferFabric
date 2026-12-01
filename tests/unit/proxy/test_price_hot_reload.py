"""#118 改价热更新 + #109 N-1/N-2。

#118：MetricsAggregator 价格表的全仓唯一刷新点曾在启动 discovery 路径
（proxy_manager._discover_and_start_polling）。tag 改价 / 手动 discover /
SIGHUP reload 重建注册表后聚合器不刷新 → /api/metrics 与 monitor_report
按旧价计费至重启（生产实测：glm-5 缓存命中 96.9% 时高估 3 倍）。
本文件钉住三条路径的即时刷新。

#109 N-1：tag 空操作错误文案须列出全部可接受键（含价格键）。
#109 N-2：NaN/Inf 价格三层防御 —— handler 400、update_model_spec ValueError、
_load_price_config 跳过非有限值（手编 YAML 注入 .nan 的兜底）。
"""

import math
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_ROOT))
_deps = _ROOT / "_deps"
if _deps.is_dir():
    sys.path.insert(0, str(_deps))

from inferfabric.cloud_discovery import CloudDiscovery, CloudModel, SecretsManager
from inferfabric.config_reloader import ConfigReloader
from inferfabric.metrics_aggregator import MetricsAggregator, cost_of_row
from inferfabric.proxy.handler import ProxyHandler
from inferfabric.proxy_manager import ProxyManager


def _make_handler(body: dict):
    h = ProxyHandler.__new__(ProxyHandler)
    h.command = "POST"
    h.path = "/admin/cloud/provider-models"
    h.headers = {}
    h._read_body = lambda: body
    h._sent = []
    h._send_json = lambda data, status=200, extra_headers=None: h._sent.append((data, status))
    return h


def _make_pm(tmp_path):
    """真实 CloudDiscovery（tmp 路径）+ 真实 MetricsAggregator + 真实价格刷新接线。"""
    cd = CloudDiscovery(config_path=None)
    cd._config_path = tmp_path / "cloud_provider.yaml"
    cd._secrets_mgr = SecretsManager(path=tmp_path / "secrets.env")
    cd._inject_secrets_env = lambda: None

    from inferfabric.cloud_discovery import ProviderConfig
    cd._providers["openai-x"] = ProviderConfig(
        name="openai-x",
        api_key="sk-real-123",
        openai_base="https://api.x.com/v1",
        enabled=True,
        discovery_enabled=True,
        key_env_var="IFF_OPENAI_X_KEY",
    )
    cd._candidates["openai-x"] = [
        CloudModel(model_id="glm-5", provider="openai-x", discovered_at=time.time()),
    ]
    pm = SimpleNamespace(cloud=cd, metrics=MetricsAggregator())
    # 真实接线：handler 只认 pm.refresh_metrics_prices()；其内部走
    # ProxyManager.refresh_metrics_prices → _load_price_config → update_prices
    pm._load_price_config = lambda: ProxyManager._load_price_config(pm)
    pm.refresh_metrics_prices = lambda: ProxyManager.refresh_metrics_prices(pm)
    return pm, cd


def _last_sent(h):
    assert h._sent, "handler did not send a response"
    return h._sent[-1]


class TestTagRefreshesPrices:
    """#118 核心：tag 改价后聚合器价格表无需重启即反映新价。"""

    def test_tag_price_updates_aggregator_without_restart(self, tmp_path):
        pm, cd = _make_pm(tmp_path)
        h = _make_handler({"provider": "openai-x", "action": "tag", "model": "glm-5",
                           "price_input": 4.0, "price_output": 18.0})
        h._handle_cloud_provider_models(pm)
        data, status = _last_sent(h)
        assert status == 200, data
        p = pm.metrics.price_config.get("glm-5")
        assert p is not None, "tag 写价后聚合器价格表须即时反映（#118）"
        assert (p.price_input, p.price_output) == (4.0, 18.0)

        # 再补缓存命中价 → 同一进程内即时生效
        h2 = _make_handler({"provider": "openai-x", "action": "tag", "model": "glm-5",
                            "price_cache_hit": 0.8})
        h2._handle_cloud_provider_models(pm)
        data2, status2 = _last_sent(h2)
        assert status2 == 200, data2
        p2 = pm.metrics.price_config["glm-5"]
        assert p2.price_cache_hit == 0.8
        assert (p2.price_input, p2.price_output) == (4.0, 18.0), "二次 tag 不丢既有价格键"

    def test_repriced_cost_uses_new_price(self, tmp_path):
        """改价后 cost_of_row 消费的价格表即新价（含缓存命中档位）。"""
        pm, cd = _make_pm(tmp_path)
        h = _make_handler({"provider": "openai-x", "action": "tag", "model": "glm-5",
                           "price_input": 4.0, "price_output": 18.0,
                           "price_cache_hit": 0.8})
        h._handle_cloud_provider_models(pm)
        row = {"model": "glm-5", "cloud_provider": "openai-x",
               "tokens_in": 1000, "tokens_in_cached": 500, "tokens_out": 100}
        cost = cost_of_row(pm.metrics.price_config, row)
        # (1000−500)×4 + 500×0.8 + 100×18，单位 ¥/1M
        assert cost == pytest.approx((500 * 4 + 500 * 0.8 + 100 * 18) / 1e6)

    def test_remove_model_drops_price_entry(self, tmp_path):
        """remove 手填模型后其价格条目即时撤出计费表。

        （add 只接受能力键 —— 价格键经 tag 注入，故流程 = add → tag → remove。）"""
        pm, cd = _make_pm(tmp_path)
        h = _make_handler({"provider": "openai-x", "action": "add", "model": "my-glm"})
        h._handle_cloud_provider_models(pm)
        h = _make_handler({"provider": "openai-x", "action": "tag", "model": "my-glm",
                           "price_input": 2.0, "price_output": 6.0})
        h._handle_cloud_provider_models(pm)
        assert "my-glm" in pm.metrics.price_config

        h2 = _make_handler({"provider": "openai-x", "action": "remove", "model": "my-glm"})
        h2._handle_cloud_provider_models(pm)
        data, status = _last_sent(h2)
        assert status == 200, data
        assert "my-glm" not in pm.metrics.price_config, "remove 后价格条目须撤出（#118）"


class TestDiscoverRefreshesPrices:
    """#118：手动 /admin/cloud/discover 作为刷新入口同样刷新价格表。"""

    def test_manual_discover_refreshes_prices(self, tmp_path, monkeypatch):
        pm, cd = _make_pm(tmp_path)
        # 免网络：发现走候选 floor
        monkeypatch.setattr(cd, "_discover_provider", lambda cfg: [])
        cd.providers["openai-x"].model_specs["glm-5"] = {
            "price_input": 4.0, "price_output": 18.0}
        pm._cloud_discovered = False

        calls = []
        orig = pm.refresh_metrics_prices
        pm.refresh_metrics_prices = lambda: (calls.append(1), orig())[1]
        h = ProxyHandler.__new__(ProxyHandler)
        h._sent = []
        h._send_json = lambda data, status=200, extra_headers=None: h._sent.append((data, status))
        h._handle_cloud_discover(pm)
        data, status = h._sent[-1]
        assert status == 200, data
        assert calls, "手动 discover 后须刷新计费价格表（#118）"
        assert pm.metrics.price_config["glm-5"].price_input == 4.0

    def test_cloud_reload_handler_refreshes_prices(self, tmp_path, monkeypatch):
        """#118 同根因：/admin/cloud/reload（手编 YAML 改价入口）也须刷新。"""
        pm, cd = _make_pm(tmp_path)
        monkeypatch.setattr(cd, "_discover_provider", lambda cfg: [])
        monkeypatch.setattr(cd, "start_polling", lambda: None)
        pm._cloud_discovered = False
        # 手编 YAML：改价到 0.8/2.8 + 缓存价
        (tmp_path / "cloud_provider.yaml").write_text(yaml.safe_dump({
            "providers": {"openai-x": {
                "api_key": "sk-real-123",
                "openai_base": "https://api.x.com/v1",
                "enabled": True,
                "models": {"glm-5": {"price_input": 0.8, "price_output": 2.8,
                                     "price_cache_hit": 0.2}},
            }}}), encoding="utf-8")

        calls = []
        orig = pm.refresh_metrics_prices
        pm.refresh_metrics_prices = lambda: (calls.append(1), orig())[1]
        h = ProxyHandler.__new__(ProxyHandler)
        h._sent = []
        h._send_json = lambda data, status=200, extra_headers=None: h._sent.append((data, status))
        monkeypatch.setattr(
            "inferfabric.proxy_manager.IFF_DATA_DIR", tmp_path)
        h._handle_cloud_reload(pm)
        data, status = h._sent[-1]
        assert status == 200, data
        assert calls, "cloud reload 后须刷新计费价格表（#118 同根因路径）"
        p = pm.metrics.price_config["glm-5"]
        assert (p.price_input, p.price_output, p.price_cache_hit) == (0.8, 2.8, 0.2)


class TestReloadRefreshesPrices:
    """#118：SIGHUP /reload-config 路径（ConfigReloader.reload_all）刷新价格表。"""

    def test_reload_all_refreshes_prices_after_cloud_reload(self):
        calls = []
        cloud = SimpleNamespace(reload=lambda: calls.append("cloud"))
        mgr = SimpleNamespace(reload_models=lambda: calls.append("models"))
        r = ConfigReloader(mgr, auth=None, cloud=cloud,
                           price_refresher=lambda: (calls.append("prices"), True)[1])
        failed = r.reload_all()
        assert failed == []
        assert "cloud" in calls and "prices" in calls
        assert calls.index("prices") > calls.index("cloud"), "价格刷新须在注册表重建之后"

    def test_reload_skips_price_refresh_when_cloud_reload_fails(self):
        calls = []

        def _boom():
            calls.append("cloud")
            raise RuntimeError("yaml corrupt")

        cloud = SimpleNamespace(reload=_boom)
        mgr = SimpleNamespace(reload_models=lambda: None)
        r = ConfigReloader(mgr, auth=None, cloud=cloud,
                           price_refresher=lambda: (calls.append("prices"), True)[1])
        failed = r.reload_all()
        assert "cloud" in failed
        assert "prices" not in calls, "cloud 重载失败时不得刷新（避免陈旧注册表覆盖好价表）"

    def test_price_refresh_failure_is_reported(self):
        cloud = SimpleNamespace(reload=lambda: None)
        mgr = SimpleNamespace(reload_models=lambda: None)
        r = ConfigReloader(mgr, auth=None, cloud=cloud,
                           price_refresher=lambda: False)
        failed = r.reload_all()
        assert "prices" in failed, "价格刷新失败须诚实上报（B2 精神：不假装成功）"

    def test_build_config_reloader_wires_price_refresher(self):
        """装配函数从 ProxyManager 接上 refresh_metrics_prices。"""
        from inferfabric.config_reloader import build_config_reloader
        calls = []
        pm = SimpleNamespace(
            mgr=SimpleNamespace(reload_models=lambda: None),
            agent_registry=None, pool_registry=None,
            refresh_metrics_prices=lambda: (calls.append(1), True)[1])
        r = build_config_reloader(pm, auth=None, cloud=SimpleNamespace(reload=lambda: None))
        failed = r.reload_all()
        assert failed == []
        assert calls, "reload_all 须经装配的 price_refresher 刷新价格表"


class TestTagErrorMessage:
    """#109 N-1：tag 空操作错误文案列出全部可接受键（含价格键）。"""

    def test_tag_empty_caps_error_lists_price_keys(self, tmp_path):
        pm, cd = _make_pm(tmp_path)
        h = _make_handler({"provider": "openai-x", "action": "tag", "model": "glm-5"})
        h._handle_cloud_provider_models(pm)
        data, status = _last_sent(h)
        assert status == 400
        assert "supports_vision" in data["error"]
        assert "price_input" in data["error"], "文案不得再声称只接受能力键"


class TestNonFinitePriceRejected:
    """#109 N-2：NaN/Inf 价格三层防御。"""

    @pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
    def test_handler_rejects_non_finite_price(self, tmp_path, bad):
        pm, cd = _make_pm(tmp_path)
        h = _make_handler({"provider": "openai-x", "action": "tag", "model": "glm-5",
                           "price_input": bad})
        h._handle_cloud_provider_models(pm)
        data, status = _last_sent(h)
        assert status == 400, f"非有限价格必须 400，得到 {status}: {data}"
        assert "finite" in data["error"]
        assert cd.providers["openai-x"].model_specs.get("glm-5") in (None, {}), \
            "被拒的价格不得写入 spec"

    @pytest.mark.parametrize("key", ["price_input", "price_output", "price_cache_hit"])
    def test_update_model_spec_backstop_rejects_nan(self, tmp_path, key):
        """直调 update_model_spec（绕过 handler）也被挡 —— 纵深防御。"""
        pm, cd = _make_pm(tmp_path)
        with pytest.raises(ValueError):
            cd.update_model_spec("openai-x", "glm-5", {key: float("nan")})
        assert key not in cd.providers["openai-x"].model_specs.get("glm-5", {})

    def test_load_price_config_skips_non_finite(self, tmp_path):
        """手编 YAML 注入 .nan 的兜底：加载层不传非有限值给聚合器。

        NaN 流入会让 cost_of_row 产出 NaN 并永久作废 monitor_report 缓存
        （NaN != NaN → 指纹不稳）。"""
        pm, cd = _make_pm(tmp_path)
        cd.providers["openai-x"].model_specs["glm-5"] = {
            "price_input": float("nan"), "price_output": 18.0}
        cd._rebuild_provider_registry("openai-x", cd.providers["openai-x"])
        prices = ProxyManager._load_price_config(pm)
        p = prices.get("glm-5")
        assert p is not None
        assert math.isfinite(p.price_input) and p.price_input == 0.0, \
            "NaN price_input 须被压为未配置（0），不得流入计费"
        assert p.price_output == 18.0
        assert math.isfinite(p.price_cache_hit)

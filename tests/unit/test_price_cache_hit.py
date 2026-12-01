"""缓存命中价格（price_cache_hit）回归 — RED→GREEN。

钉三类口径（防漂移）：
- 计价公式（cost_of_row 唯一计价入口，设计 §4）：
    (tin − cached)×price_input + cached×price_cache_hit + tout×price_output
  其中 tokens_in 语义 = 总输入（含缓存命中部分，normalize_usage 口径）。
  未配缓存价（=0，默认）时精确退化为旧公式 —— 账目不漂移、向后兼容。
- spec 全链路：update_model_spec 接受/清除 → _serialize_providers 落盘 →
  GET providers 回填 → _merge_model_spec 合并 → to_api_dict caps 暴露 →
  handler tag 动作接受 float。
- 价格指纹：_prices_fingerprint 必须含缓存价（改缓存价必须作废报告缓存，
  TTL 内按旧价算 = 错账，M2 语义延伸）。
"""

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
_deps = _ROOT / "_deps"
if _deps.is_dir():
    sys.path.insert(0, str(_deps))

from inferfabric.cloud_discovery import CloudDiscovery, CloudModel, ProviderConfig
from inferfabric.metrics_aggregator import CloudModelPrice, cost_of_row
from inferfabric.monitor_report import _prices_fingerprint

import pytest


# ── cost_of_row：缓存命中计价 ─────────────────────────────────────────

def _row(**kw):
    base = dict(req_id="r", key_name="k", model="glm-5.1", status=200,
                tokens_in=1_000_000, tokens_in_cached=0, tokens_out=0,
                timestamp=0.0, cloud_provider="baidu", agent="", ua="")
    base.update(kw)
    return base


CACHED_PRICES = {"glm-5.1": CloudModelPrice(price_input=9.0, price_output=27.0,
                                            price_cache_hit=0.3)}


class TestCostOfRowCacheHit:
    def test_cache_aware_pricing(self):
        # 1M 总输入（0.4M 命中）+ 1M 输出：
        # (0.6M×9) + (0.4M×0.3) + (1M×27) = 5.4 + 0.12 + 27 = 32.52
        row = _row(tokens_in=1_000_000, tokens_in_cached=400_000, tokens_out=1_000_000)
        assert cost_of_row(CACHED_PRICES, row) == pytest.approx(32.52)

    def test_zero_cache_price_degenerates_to_old_formula(self):
        # 未配缓存价（默认 0）→ 缓存命中部分按原输入价计，与旧公式数学等价
        prices = {"glm-5.1": CloudModelPrice(price_input=9.0, price_output=27.0)}
        row = _row(tokens_in=1_000_000, tokens_in_cached=400_000, tokens_out=1_000_000)
        assert cost_of_row(prices, row) == pytest.approx(36.0)

    def test_no_cached_tokens_unchanged(self):
        row = _row(tokens_in=1_000_000, tokens_in_cached=0, tokens_out=1_000_000)
        assert cost_of_row(CACHED_PRICES, row) == pytest.approx(36.0)

    def test_cached_exceeds_input_clamped_to_input_total(self):
        """#109 I-2（用户裁决 2026-12-01）：cached > tin 异常行封顶
        cached = min(cached, tin) —— 缓存折扣不得超出真实行 token 量级。

        现状（修复前）：cached=1.2M 全额 × pch = 1.2M×0.3 = 0.36¥，
        给不存在的 0.2M token 打了折；封顶后 cached=tin=1.0M →
        1.0M×0.3 = 0.3¥，成本恒 ≤ 全输入价 1.0M×9.0 = 9.0¥。"""
        row = _row(tokens_in=1_000_000, tokens_in_cached=1_200_000, tokens_out=0)
        cost = cost_of_row(CACHED_PRICES, row)
        assert cost == pytest.approx(1.0 * 0.3), cost
        assert cost <= 1.0 * CACHED_PRICES["glm-5.1"].price_input, \
            "封顶后成本不得超出全输入价"

    def test_clamp_preserves_normal_rows(self):
        """封顶只在 cached > tin 时触发；正常行（cached ≤ tin）逐位不变。"""
        row = _row(tokens_in=1_000_000, tokens_in_cached=400_000, tokens_out=1_000_000)
        assert cost_of_row(CACHED_PRICES, row) == pytest.approx(32.52)

    def test_local_and_unpriced_unchanged(self):
        assert cost_of_row(CACHED_PRICES, _row(cloud_provider=None)) == 0.0
        assert cost_of_row({}, _row()) == 0.0


def test_cloud_model_price_default():
    p = CloudModelPrice()
    assert p.price_cache_hit == 0.0


# ── DB 回填路径：样本形状必须携带 tokens_in_cached（cross-review B1）──
# 重启后 _replay_from_db / refresh_from_db 回填样本若丢缓存数，
# get_metrics 的 cost_of_row 会把命中部分按输入价计 → 与 monitor_report 漂移。

class _FakeRowsDB:
    """query_request_log 返回带 tokens_in_cached 的行（SELECT * 口径）。"""

    def __init__(self, rows):
        self._rows = rows

    def query_request_log(self, since=0.0, limit=None, **kw):
        return [dict(r) for r in self._rows]


def _agg_with_db(rows):
    from inferfabric.metrics_aggregator import MetricsAggregator
    agg = object.__new__(MetricsAggregator)
    agg._lock = threading.Lock()
    agg._samples = __import__("collections").deque(maxlen=100000)
    agg._price_config = {}
    agg._db = _FakeRowsDB(rows)
    agg._replay_hours = 24.0
    agg._name_map = {}
    return agg


class TestBackfillCarriesCachedTokens:
    _row = {
        "model": "glm-5.1", "status": 200, "error": None, "ttft_ms": 10.0,
        "duration_ms": 100.0, "tokens_in": 1_000_000, "tokens_in_cached": 400_000,
        "tokens_out": 500_000, "route": "cloud", "cloud_provider": "baidu",
        "timestamp": time.time() - 60,
    }

    def test_replay_from_db_keeps_cached_tokens(self):
        agg = _agg_with_db([self._row])
        agg._replay_from_db()
        assert len(agg._samples) == 1
        assert agg._samples[0]["tokens_in_cached"] == 400_000

    def test_refresh_from_db_keeps_cached_tokens(self):
        agg = _agg_with_db([self._row])
        agg.refresh_from_db(hours=24)
        assert len(agg._samples) == 1
        assert agg._samples[0]["tokens_in_cached"] == 400_000

    def test_replayed_cost_matches_live_recorded_cost(self):
        # 端到端钉口径：同一行，实时 record 与 DB 回放两条路算出的费用一致
        from inferfabric.metrics_aggregator import MetricsAggregator
        prices = {"glm-5.1": CloudModelPrice(price_input=9.0, price_output=27.0,
                                             price_cache_hit=0.3)}
        agg = _agg_with_db([self._row])
        agg._price_config = prices
        agg._replay_from_db()

        live = object.__new__(MetricsAggregator)
        live._lock = threading.Lock()
        live._samples = __import__("collections").deque(maxlen=100000)
        live._price_config = prices
        live._db = None
        live._replay_hours = 0.0
        live._name_map = {}
        entry = SimpleNamespace(model="glm-5.1", status=200, error=None,
                                ttft_ms=10.0, duration_ms=100.0,
                                tokens_in=1_000_000, tokens_in_cached=400_000,
                                tokens_out=500_000, route="cloud",
                                cloud_provider="baidu", timestamp=time.time())
        live.record(entry)

        replayed_metrics = agg.get_metrics("24h")
        live_metrics = live.get_metrics("24h")
        assert live_metrics["cost_yuan"] > 0
        assert replayed_metrics["cost_yuan"] == pytest.approx(
            live_metrics["cost_yuan"])


# ── cloud_discovery：spec 全链路 ──────────────────────────────────────

def _mgr_with_spec(spec: dict) -> CloudDiscovery:
    mgr = object.__new__(CloudDiscovery)
    mgr._providers = {"prov": ProviderConfig(name="prov", model_specs={"m1": dict(spec)})}
    mgr._env_key_for_provider = lambda name: f"PROV_{name.upper()}_API_KEY"
    mgr._rebuild_provider_registry = lambda *a, **k: None
    mgr._cloud_models = {}
    mgr._models_lock = threading.Lock()
    mgr._retired_aliases = {}
    return mgr


class TestSpecPipeline:
    def test_update_model_spec_accepts_cache_price(self):
        mgr = _mgr_with_spec({})
        mgr.update_model_spec("prov", "m1", {"price_cache_hit": 2.5})
        assert mgr._providers["prov"].model_specs["m1"]["price_cache_hit"] == 2.5

    def test_update_model_spec_coerces_int(self):
        mgr = _mgr_with_spec({})
        mgr.update_model_spec("prov", "m1", {"price_cache_hit": 2})
        assert mgr._providers["prov"].model_specs["m1"]["price_cache_hit"] == 2.0

    def test_update_model_spec_clears_on_none_or_empty(self):
        mgr = _mgr_with_spec({"price_cache_hit": 2.5})
        mgr.update_model_spec("prov", "m1", {"price_cache_hit": None})
        assert "price_cache_hit" not in mgr._providers["prov"].model_specs["m1"]
        mgr.update_model_spec("prov", "m1", {"price_cache_hit": ""})
        assert "price_cache_hit" not in mgr._providers["prov"].model_specs["m1"]

    def test_serialize_persists_cache_price_including_zero(self):
        # 0 是合法值（M2-T4 语义）：is not None 门，truthy 门会把它当未设置丢掉
        mgr = _mgr_with_spec({"price_cache_hit": 0.0})
        md = mgr._serialize_providers()["providers"]["prov"]["models"]["m1"]
        assert md["price_cache_hit"] == 0.0

    def test_serialize_omits_unset_cache_price(self):
        mgr = _mgr_with_spec({})
        md = mgr._serialize_providers()["providers"]["prov"]["models"]["m1"]
        assert "price_cache_hit" not in md

    def test_merge_model_spec_applies_cache_price(self):
        mgr = _mgr_with_spec({"price_cache_hit": 2.0})
        model = CloudModel(model_id="m1", provider="prov")
        merged = CloudDiscovery._merge_model_spec(model, mgr._providers["prov"])
        assert merged.price_cache_hit == 2.0

    def test_merge_model_spec_known_set_keeps_cache_price_out_of_extra(self):
        mgr = _mgr_with_spec({"price_cache_hit": 2.0})
        model = CloudModel(model_id="m1", provider="prov")
        merged = CloudDiscovery._merge_model_spec(model, mgr._providers["prov"])
        assert "price_cache_hit" not in merged.extra

    def test_to_api_dict_exposes_cache_price_in_caps(self):
        model = CloudModel(model_id="m1", provider="prov", price_cache_hit=2.0)
        caps = model.to_api_dict()["capabilities"]
        assert caps["price_cache_hit"] == 2.0


# ── _load_price_config：缓存价注入 metrics_aggregator ─────────────────

class TestLoadPriceConfig:
    def _stub_pm(self, mgr):
        cloud_models = {
            "glm-cached": CloudModel(model_id="glm-cached", provider="prov",
                                     price_input=8.0, price_output=28.0,
                                     price_cache_hit=2.0),
        }
        return SimpleNamespace(cloud=SimpleNamespace(
            cloud_models=cloud_models, _providers=mgr._providers))

    def test_price_config_carries_cache_price_from_cloud_model(self):
        from inferfabric.proxy_manager import ProxyManager
        mgr = _mgr_with_spec({})
        prices = ProxyManager._load_price_config(self._stub_pm(mgr))
        assert prices["glm-cached"].price_cache_hit == 2.0

    def test_price_config_carries_cache_price_from_spec_fallback(self):
        from inferfabric.proxy_manager import ProxyManager
        mgr = _mgr_with_spec({"price_input": 4.0, "price_output": 18.0,
                              "price_cache_hit": 1.0})
        prices = ProxyManager._load_price_config(self._stub_pm(mgr))
        assert prices["m1"].price_cache_hit == 1.0


# ── monitor_report：价格指纹 ──────────────────────────────────────────

class TestPricesFingerprint:
    def test_cache_price_changes_fingerprint(self):
        a = {"m": CloudModelPrice(price_input=8.0, price_output=28.0,
                                  price_cache_hit=2.0)}
        b = {"m": CloudModelPrice(price_input=8.0, price_output=28.0,
                                  price_cache_hit=3.0)}
        assert _prices_fingerprint(a) != _prices_fingerprint(b)

    def test_identical_configs_same_fingerprint(self):
        a = {"m": CloudModelPrice(price_input=8.0, price_output=28.0,
                                  price_cache_hit=2.0)}
        b = {"m": CloudModelPrice(price_input=8.0, price_output=28.0,
                                  price_cache_hit=2.0)}
        assert _prices_fingerprint(a) == _prices_fingerprint(b)


# ── handler：tag 动作接受缓存价 + GET 回填 ────────────────────────────

def _make_handler(command: str, body: dict):
    from inferfabric.proxy.handler import ProxyHandler
    h = ProxyHandler.__new__(ProxyHandler)
    h.command = command
    h.path = "/admin/cloud/provider-models"
    h.headers = {}
    h._read_body = lambda: body
    h._sent = []

    def _send_json(data, status=200, extra_headers=None):
        h._sent.append((data, status))

    h._send_json = _send_json
    return h


def _make_pm(tmp_path):
    from inferfabric.cloud_discovery import SecretsManager
    cfg_path = tmp_path / "cloud_provider.yaml"
    secrets_path = tmp_path / "secrets.env"

    cd = CloudDiscovery(config_path=None)
    cd._config_path = cfg_path
    cd._secrets_mgr = SecretsManager(path=secrets_path)
    cd._inject_secrets_env = lambda: None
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
    pm = SimpleNamespace(cloud=cd,
                         # #118：handler 写操作后同步计费价格表；
                         # 本文件不断言价格刷新面，接 no-op 即可
                         refresh_metrics_prices=lambda: True)
    return pm, cd, cfg_path


class TestHandlerTagCachePrice:
    def test_tag_accepts_price_cache_hit(self, tmp_path):
        pm, cd, cfg = _make_pm(tmp_path)
        h = _make_handler("POST", {"provider": "openai-x", "action": "tag",
                                   "model": "glm-5", "price_cache_hit": 2.0})
        h._handle_cloud_provider_models(pm)
        data, status = h._sent[-1]
        assert status == 200
        assert cd._providers["openai-x"].model_specs["glm-5"]["price_cache_hit"] == 2.0

    def test_tag_rejects_non_numeric_cache_price(self, tmp_path):
        pm, cd, cfg = _make_pm(tmp_path)
        h = _make_handler("POST", {"provider": "openai-x", "action": "tag",
                                   "model": "glm-5", "price_cache_hit": "abc"})
        h._handle_cloud_provider_models(pm)
        data, status = h._sent[-1]
        assert status == 400

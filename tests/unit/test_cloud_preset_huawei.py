"""huawei-api 预设契约：通用壳，端点/模型留空（配置不入仓，公开仓红线）。"""
from pathlib import Path

import inferfabric.cloud_discovery as cd

BUNDLED = Path(cd.__file__).parent / "cloud_presets.yaml"


def _presets():
    return cd.CloudDiscovery.load_presets(BUNDLED)


def test_huawei_preset_generic_shell():
    p = _presets()["huawei-api"]
    assert p.display_name == "华为云 MaaS"
    assert p.env_var == "IFF_HUAWEI_API_KEY"
    assert p.openai_base == ""      # 端点属用户配置，不入仓
    assert p.anthropic_base == ""
    assert p.discovery is False
    assert not p.models             # 模型清单不入仓


def test_existing_presets_untouched():
    ps = _presets()
    assert len(ps) == 10            # 原 9 预设 + huawei-api
    for keep in ("baidu-qianfan", "volcengine", "ali-bailian", "deepseek",
                 "zhipu", "moonshot", "openai", "anthropic", "custom"):
        assert keep in ps, keep

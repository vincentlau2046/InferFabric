"""#125 回归 — 测试套件与真实 ~/.inferfabric/secrets.env 的隔离。

事故背景（2026-12-01）：三个测试文件用带明文 api_key 的夹具 provider 构造
真实 CloudDiscovery（_secrets_mgr 未桩）→ save_config → _serialize_providers
明文 key 迁移 → self.secrets 兜底 SecretsManager() = 真实路径 → 夹具键
（IFF_PROV_A/B/TEST_PROVIDER）被静默写入生产密钥文件。

本文件钉两层口径：
- 路径层：pytest 内 SecretsManager() 默认路径不得指向真实 ~/.inferfabric/secrets.env
  （conftest isolate_production_secrets 夹具的直钉，纯断言零写入）。
- 行为层：save_config 的明文 key 迁移落点必须在隔离文件 —— monkeypatch HOME
  到 tmp 后，真实落点（Path.home()/.inferfabric/secrets.env）必须保持干净
  （无夹具键泄漏；RED 时写入也只发生在 tmp 假 HOME 内，零真实副作用）。
"""

from pathlib import Path

import pytest
import yaml

from inferfabric.cloud_discovery import CloudDiscovery, SecretsManager

REAL_SECRETS = Path.home() / ".inferfabric" / "secrets.env"


def test_default_secrets_path_is_not_production_file():
    """路径层直钉：pytest 内默认 SecretsManager 不得指向真实密钥文件。"""
    sm = SecretsManager()
    assert sm.path != REAL_SECRETS, (
        "SecretsManager() 默认路径指向真实 ~/.inferfabric/secrets.env — "
        "conftest isolate_production_secrets 隔离夹具缺失或被移除")


def test_save_config_plaintext_key_never_lands_in_production_secrets(tmp_path, monkeypatch):
    """行为层：明文 key 迁移的 secrets 落点必须隔离。

    RED 安全性：monkeypatch HOME → Path.home() = tmp 假 HOME，即使隔离夹具
    缺失（兜底 = 假 HOME 真实路径），写入也只发生在 tmp 内，零真实副作用。
    """
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))

    cfg = tmp_path / "cloud_provider.yaml"
    cfg.write_text(yaml.safe_dump({"providers": {
        "leak-canary": {
            "openai_base": "https://example.invalid/v1",
            "api_key": "sk-leak-canary",
        },
    }}))
    cd = CloudDiscovery(cfg)          # 真实构造，_secrets_mgr 不做任何桩
    cd.save_config()                  # 明文 key → secrets.write 迁移

    fake_home_secrets = fake_home / ".inferfabric" / "secrets.env"
    leaked = ""
    if fake_home_secrets.exists():
        leaked = fake_home_secrets.read_text()
    assert "IFF_LEAK_CANARY_KEY" not in leaked, (
        "save_config 明文 key 迁移写入了（假）HOME 生产路径 — "
        "兜底 SecretsManager 未被隔离夹具接管")

    # 迁移必须仍然完成：YAML 侧转为 ${VAR} 引用（键去哪了由隔离夹具决定）
    saved = yaml.safe_load(cfg.read_text())
    ref = saved["providers"]["leak-canary"]["api_key"]
    assert ref == "${IFF_LEAK_CANARY_KEY}"

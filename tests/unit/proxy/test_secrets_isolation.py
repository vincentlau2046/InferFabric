"""#125 层 2 回归 —— 测试套件永不写入真实 ~/.inferfabric/secrets.env。

事故现场（2026-12-01，issue #125）：test_cloud_alias / test_cloud_curation /
test_cloud_alias_routing 用带明文 api_key 的夹具 provider 构造**真实**
CloudDiscovery（_secrets_mgr 未桩）→ save_config() → _serialize_providers
检测明文 key → secrets 属性兜底 SecretsManager() = 真实路径 → 夹具键追加进
生产密钥文件（canary 实锤与 secrets.env.clobbered-20261201-2058 备份一致）。

修复：tests/conftest.py autouse 夹具 isolated_secrets_env 把 SecretsManager
默认路径与 _inject_secrets_env 默认路径改道 pytest 临时目录。本文件钉住契约：

- RED（无夹具，pre-fix main）：真实 HOME 的 secrets.env 被追加夹具键
  （用 HOME=<canary> 跑本文件即可安全复现，无需碰真机文件）；
- GREEN（本分支）：真实 HOME 文件字节不变，写入落在隔离路径。

RED 复现配方（只读不写真机）::

    mkdir -p /tmp/canary-home/.inferfabric
    echo 'IFF_CANARY=keep' > /tmp/canary-home/.inferfabric/secrets.env
    HOME=/tmp/canary-home python3 -m pytest tests/unit/proxy/test_secrets_isolation.py -v
"""

from pathlib import Path

import yaml

from inferfabric.cloud_discovery import CloudDiscovery, SecretsManager


def _capture_real_secrets() -> bytes | None:
    real = Path.home() / ".inferfabric" / "secrets.env"
    return real.read_bytes() if real.exists() else None


def _write_chain(tmp_path: Path) -> CloudDiscovery:
    """复现 #125 泄漏链的最小闭环：明文 key 夹具 provider → save_config。"""
    cfg = tmp_path / "cloud_provider.yaml"
    cfg.write_text(yaml.dump({
        "providers": {
            "prov-a": {
                "api_key": "sk-test",           # 明文 → _serialize_providers 触发 secrets.write
                "openai_base": "https://a.example/v1",
                "enabled_models": ["glm-5"],
            },
        },
    }, allow_unicode=True))
    cd = CloudDiscovery(cfg)                    # 故意不桩 _secrets_mgr（= 事故形态）
    cd.save_config()                            # → secrets.write(IFF_PROV_A_KEY, ...)
    return cd


def test_plaintext_key_save_never_touches_real_secrets_env(tmp_path,
                                                            isolated_secrets_env):
    """泄漏链闭环：真实 secrets.env 字节不变，写入落在隔离路径。"""
    before = _capture_real_secrets()

    cd = _write_chain(tmp_path)

    # 写入落点 = 隔离路径（夹具注入的 tmp_path/secrets.env）
    assert cd.secrets.path == isolated_secrets_env
    assert "IFF_PROV_A_KEY" in cd.secrets.load()

    # 真实文件未被创建/未被改写（RED：pre-fix 此处 canary 被追加夹具键）
    after = _capture_real_secrets()
    assert after == before


def test_secrets_manager_default_path_is_isolated(isolated_secrets_env):
    """SecretsManager() 无参构造必须落在临时目录（属性兜底路径封死）。"""
    real = Path.home() / ".inferfabric" / "secrets.env"
    sm = SecretsManager()
    assert sm.path == isolated_secrets_env
    assert sm.path != real
    # 写入动作同样只落在隔离文件
    sm.write("IFF_TEST_ISOLATION_KEY", "v1")
    assert sm.load().get("IFF_TEST_ISOLATION_KEY") == "v1"
    real_after = real.read_bytes() if real.exists() else None
    assert "IFF_TEST_ISOLATION_KEY" not in (real_after or b"").decode(
        "utf-8", errors="replace")


def test_inject_secrets_env_default_isolated(isolated_secrets_env):
    """_inject_secrets_env() 无参调用读隔离路径，不读真实文件。"""
    isolated_secrets_env.write_text("IFF_INJECT_CANARY=from-tmp\n")
    real = Path.home() / ".inferfabric" / "secrets.env"
    real_keys = set()
    if real.exists():
        real_keys = {ln.strip().partition("=")[0].strip()
                     for ln in real.read_text().splitlines()
                     if ln.strip() and not ln.startswith("#") and "=" in ln}
    assert "IFF_INJECT_CANARY" not in real_keys  # 隔离路径是唯一可能来源

    import os
    try:
        os.environ.pop("IFF_INJECT_CANARY", None)
        CloudDiscovery._inject_secrets_env()
        assert os.environ.get("IFF_INJECT_CANARY") == "from-tmp"
    finally:
        os.environ.pop("IFF_INJECT_CANARY", None)

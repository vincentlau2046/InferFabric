"""InferFabric 测试套件公共配置。

定义 pytest markers、共享 fixtures、目录结构。
"""

from pathlib import Path

import pytest


def pytest_configure(config):
    """注册自定义 markers。"""
    config.addinivalue_line("markers", "unit: 纯单元测试，mock 所有外部依赖，无需 GPU/网络")
    config.addinivalue_line("markers", "integration: 集成测试，多组件交互，使用 mock HTTP server / SQLite")
    config.addinivalue_line("markers", "operational: 操作测试，操作真实环境（模型上下线、GPU 切换），需再确认后执行")


@pytest.fixture
def tmp_state_db(tmp_path):
    """创建临时 StateDB 实例。"""
    from inferfabric.state import StateDB
    db = StateDB(tmp_path / "state.db")
    return db


@pytest.fixture
def tmp_iffdb(tmp_path):
    """创建临时 IFFDB 实例。"""
    from inferfabric.db import IFFDB
    db = IFFDB(tmp_path / "iff.db")
    return db


@pytest.fixture(autouse=True)
def isolated_secrets_env(tmp_path, monkeypatch):
    """#125：结构隔离 —— 任何测试永不触达真实 ~/.inferfabric/secrets.env。

    金丝雀实锤（2026-12-01 事故，issue #125 层 2）：带明文 api_key 的夹具
    provider 构造真实 CloudDiscovery（_secrets_mgr 未桩）→ save_config()
    → _serialize_providers 检测明文 key → SecretsManager() 属性兜底落到
    **真实** ~/.inferfabric/secrets.env 并追加夹具键。本夹具把两条默认
    路径改道 pytest 临时目录，未来新测试忘桩也写不进真实文件：

    - SecretsManager.__init__ 默认 path → tmp_path/secrets.env
      （显式传 path 的调用完全不受影响）；
    - CloudDiscovery._inject_secrets_env 默认 secrets_path → 同一文件
      （显式传参不受影响；staticmethod 保语义，实例调用不传 self）。

    测试可按名请求本夹具拿到隔离路径，断言写入落点（见
    tests/unit/proxy/test_secrets_isolation.py）。
    """
    from inferfabric import cloud_discovery as _cd

    fake = tmp_path / "secrets.env"
    real_default = Path.home() / ".inferfabric" / "secrets.env"

    orig_init = _cd.SecretsManager.__init__

    def _init(self, path=None):
        orig_init(self, fake if path is None else path)

    monkeypatch.setattr(_cd.SecretsManager, "__init__", _init)

    orig_inject = _cd.CloudDiscovery._inject_secrets_env

    def _inject(secrets_path=None):
        return orig_inject(fake if secrets_path is None else secrets_path)

    monkeypatch.setattr(_cd.CloudDiscovery, "_inject_secrets_env",
                        staticmethod(_inject))

    # 前置自证：隔离确实生效（若上游改掉默认路径推导，立刻红）
    assert _cd.SecretsManager().path == fake
    assert _cd.SecretsManager().path != real_default
    return fake

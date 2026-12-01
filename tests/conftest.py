"""InferFabric 测试套件公共配置。

定义 pytest markers、共享 fixtures、目录结构。
"""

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
def isolate_production_secrets(monkeypatch, tmp_path):
    """#125: 测试进程内 SecretsManager/_inject_secrets_env 的默认路径强制隔离。

    边界（评审 Nit）：强制力覆盖生产代码访问 secrets.env 的全部两处收口
    （SecretsManager() 默认构造、_inject_secrets_env 无参调用）；测试若
    显式硬编码 Path.home()/".inferfabric"/secrets.env 仍可穿透（现存零例）。

    CloudDiscovery.secrets 属性在 _secrets_mgr 未桩时兜底 SecretsManager()
    （默认 = 真实路径）；save_config 的明文 api_key 迁移会据此静默写入生产
    密钥文件（2026-12-01 事故根因层 2，夹具键 IFF_PROV_A/B/TEST_PROVIDER
    实锤进入生产文件）。本夹具把两处默认路径改指 pytest 临时文件：

    - SecretsManager(path=None) → tmp_path/_isolated_secrets.env（读写隔离）
    - CloudDiscovery._inject_secrets_env(path=None) → 读 tmp_path/_isolated_secrets.env
      （只读路径，防真实 key 经 setdefault 泄进测试进程环境）

    显式传 path 的用法（绝大多数测试的 tmp 桩）不受影响。
    已知残留（#125 评审 Nit，既有行为非本回归）：inject 的
    os.environ.setdefault 不归 monkeypatch 管，隔离文件注入的 IFF_* 键会
    存活到测试进程结束；修复前注入的是真实生产键，本夹具已把最坏情形从
    生产键降到夹具键。收口方案（secrets 显式依赖注入）留 follow-up。
    回归钉：tests/unit/test_secrets_isolation.py。
    """
    from inferfabric import cloud_discovery as cd

    iso = tmp_path / "_isolated_secrets.env"  # 命名避开测试桩惯例 tmp_path/"secrets.env"（#125 评审：同名相撞会让 inject 读到测试自写的桩文件）
    orig_init = cd.SecretsManager.__init__

    def _safe_init(self, path=None):
        orig_init(self, path or iso)

    monkeypatch.setattr(cd.SecretsManager, "__init__", _safe_init)

    # 类属性访问 staticmethod 经描述符取回的是普通函数（全部 py3 语义）；
    # 回填必须再包 staticmethod，否则赋回类属性会被当成实例方法绑定
    # self 破坏签名。
    orig_inject = cd.CloudDiscovery._inject_secrets_env

    def _safe_inject(secrets_path=None):
        return orig_inject(iso if secrets_path is None else secrets_path)

    monkeypatch.setattr(
        cd.CloudDiscovery, "_inject_secrets_env", staticmethod(_safe_inject))

    yield

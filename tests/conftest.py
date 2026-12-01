"""InferFabric 测试套件公共配置。

定义共享 fixtures、目录结构。markers 改在 pyproject.toml
[tool.pytest.ini_options] 声明（#74，声明性配置）。
"""

import pytest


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

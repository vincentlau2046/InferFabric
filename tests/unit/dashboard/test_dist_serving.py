"""P0 dist 伺服接线 — dist 优先、fragments 回退（atlasfabric-plan v1.1 §5.1 InferFabric 侧）。

接缝四定之 #3：get_html()/_serve_dashboard 支持 dist 优先、fragments 回退的路由开关；
token 注入（_serve_dashboard 向 </head> 注入 __TOKEN_STATS__）对 dist HTML 同样成立——
单文件构建保证恰好一个 </head>（见 test_dashboard_v2 单 head 契约）。
"""
from pathlib import Path

import pytest

import inferfabric.dashboard as dashboard


@pytest.fixture(autouse=True)
def _reset_cache(monkeypatch):
    """每个用例从干净缓存出发（get_html 启动缓存语义的隔离）。

    缺省置位 IFF_DASHBOARD_DIST=1：dist 契约用例在「开关开」前提下运行；
    开关本身的行为由 test_dist_serving_requires_env_flag 单独钉住。
    """
    monkeypatch.setattr(dashboard, "_cached_html", None)
    monkeypatch.setenv("IFF_DASHBOARD_DIST", "1")
    yield


def test_dist_serving_requires_env_flag(tmp_path, monkeypatch):
    """IFF_DASHBOARD_DIST 未置位 → 即使 dist 在也走 fragments（生产安全缺省）。

    P0 骨架 dist 不应接管生产控制台：开关默认关，P1 真页就绪后在
    部署环境显式置位（strangler「旧页随时可用」，§5.3）。
    """
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html><body id='dist-app'>NEW</body></html>",
                                     encoding="utf-8")
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    monkeypatch.delenv("IFF_DASHBOARD_DIST", raising=False)
    html = dashboard.get_html()
    assert "<div id='legacy'>ok</div>" in html
    assert "dist-app" not in html


def _make_legacy_dir(tmp_path: Path) -> Path:
    (tmp_path / "base.html").write_text(
        "<html><head></head><body><!-- FRAGMENT:status --></body></html>",
        encoding="utf-8")
    frags = tmp_path / "fragments"
    frags.mkdir()
    (frags / "status.html").write_text("<div id='legacy'>ok</div>", encoding="utf-8")
    return tmp_path


def test_dist_index_takes_priority(tmp_path, monkeypatch):
    """dist/index.html 存在 → 直接整页伺服 dist，不再组装 fragments。"""
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(
        "<html><head></head><body id='dist-app'>NEW</body></html>", encoding="utf-8")
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", tmp_path)
    assert dashboard.get_html() == "<html><head></head><body id='dist-app'>NEW</body></html>"


def test_dist_cached_like_legacy(tmp_path, monkeypatch):
    """dist HTML 与 legacy 同一启动缓存语义：第二次调用直读缓存（N7）。"""
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>DIST</html>", encoding="utf-8")
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", tmp_path)
    first = dashboard.get_html()
    (dist / "index.html").write_text("<html>CHANGED</html>", encoding="utf-8")
    assert dashboard.get_html() is first
    assert dashboard.get_html() == "<html>DIST</html>"


def test_legacy_fragments_when_no_dist(tmp_path, monkeypatch):
    """无 dist → 现有 fragments 装配行为保持（strangler 回退面，逐字节契约）。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    html = dashboard.get_html()
    assert "<div id='legacy'>ok</div>" in html
    assert "<!-- FRAGMENT:status -->" not in html


def test_dist_invalidated_by_hot_reload(tmp_path, monkeypatch):
    """invalidate_cache（/reload-config 路径）后 dist 重读——热重载契约对 dist 同样成立。"""
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>V1</html>", encoding="utf-8")
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", tmp_path)
    assert dashboard.get_html() == "<html>V1</html>"
    (dist / "index.html").write_text("<html>V2</html>", encoding="utf-8")
    dashboard.invalidate_cache()
    assert dashboard.get_html() == "<html>V2</html>"

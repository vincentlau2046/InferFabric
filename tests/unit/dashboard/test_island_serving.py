"""P1b island 接缝 — legacy 壳 + React 岛（atlasfabric-plan v1.1 §5.1 接缝 #1/#2）。

接缝定式：island 模式 = legacy 页 + 岛 script 标签（**非**整页 dist 模式）——
- base.html 壳 + router.js 哈希契约原样保留（K4：P2 slot 12 前不换壳）；
- 岛 bundle 由 dist-sync 入库 dist/islands/，静态路由 /dist/islands/<file> 伺服；
- 开关 IFF_DASHBOARD_ISLANDS（缺省关）+ 逐岛存在性回退：bundle 缺失 → legacy
  原样（strangler「旧页随时可用」，§5.3）；
- 静态资源读取 containment：只出 dist/islands/ 内的 .js/.css，路径穿越拒绝。
"""
from pathlib import Path
from types import SimpleNamespace

import pytest

import inferfabric.dashboard as dashboard
from inferfabric.dashboard import read_island_asset


# ── 夹具：legacy 装配的最小结构（security fragment + 两个 JS 占位） ──

def _make_legacy_dir(tmp_path: Path) -> Path:
    (tmp_path / "base.html").write_text(
        "<html><head></head><body>"
        "<!-- FRAGMENT:status --><!-- FRAGMENT:requests --><!-- FRAGMENT:anomaly -->"
        "<!-- FRAGMENT:security --><!-- FRAGMENT:connect --><!-- FRAGMENT:packs -->"
        "<!-- FRAGMENT:settings --><!-- FRAGMENT:usage --><!-- FRAGMENT:routing -->"
        "<!-- FRAGMENT:models -->"
        "<!-- FRAGMENT:config -->"
        "STORE:{<!-- JS:store -->}ANOM:{<!-- JS:anomaly -->}SEC:{<!-- JS:security -->}"
        "CONN:{<!-- JS:connect -->}PACKS:{<!-- JS:packs -->}"
        "DEP:{<!-- JS:deploy -->}WIZ:{<!-- JS:wizard -->}SET:{<!-- JS:settings -->}"
        "USE:{<!-- JS:usage -->}REQJ:{<!-- JS:requests -->}INF:{<!-- JS:inference -->}"
        "OV:{<!-- JS:overview -->}CLD:{<!-- JS:cloud -->}"
        "MP:{<!-- JS:model-pools -->}"
        "</body></html>", encoding="utf-8")
    frags = tmp_path / "fragments"
    frags.mkdir()
    # P2 槽位9：status 壳（tab-status + section#tab-overview）内嵌 status-main
    # 占位符——总览区拆出为「裸岛」（tab-status 内常显内联内容，非 visibility
    # 管理节，snippet 不得带 section 包裹；models-main 同款配方）。
    (frags / "status.html").write_text(
        "<div id='tab-status'><section id='tab-overview'>"
        "<!-- FRAGMENT:status-main --></section></div>",
        encoding="utf-8")
    (frags / "status-main.html").write_text(
        "<div id='ovActiveCard'>LEGACY-STATUS-MAIN</div>",
        encoding="utf-8")
    (frags / "anomaly.html").write_text(
        "<section id='tab-anomaly' data-sub='anomalies'>LEGACY-ANOM</section>",
        encoding="utf-8")
    (frags / "security.html").write_text(
        "<section id='tab-security' data-sub='auth'>LEGACY-SEC</section>",
        encoding="utf-8")
    (frags / "connect.html").write_text(
        "<section id='tab-connect' data-sub='connect'>LEGACY-CONN</section>",
        encoding="utf-8")
    (frags / "packs.html").write_text(
        "<section id='tab-packs' data-sub='packs'>LEGACY-PACKS"
        "<!-- FRAGMENT:wizard --></section>",
        encoding="utf-8")
    (frags / "wizard.html").write_text(
        "<div id='tab-deploy-wizard'>LEGACY-WIZ</div>",
        encoding="utf-8")
    (frags / "settings.html").write_text(
        "<section id='tab-settings' data-sub='sys'>LEGACY-SET</section>",
        encoding="utf-8")
    (frags / "usage.html").write_text(
        "<div class='tab-content' id='tab-usage'>LEGACY-USAGE</div>",
        encoding="utf-8")
    # P2 槽位11 段3：routing（路由页 = 模型池工作台）——真实 fragment 根节为
    # div.tab-content（非 section；岛换装后由 snippet 产出 section.tab-content
    # 同 id 根节，router 按 id 寻址不受标签影响）。
    (frags / "routing.html").write_text(
        "<div class='tab-content' id='tab-routing'>LEGACY-ROUTING</div>",
        encoding="utf-8")
    # P2 槽位7：requests 壳（子导航 + switches 子页）内嵌 requests-main 占位符
    # ——父级先落位、子级后换装的嵌套契约（packs → wizard 同款）。
    (frags / "requests.html").write_text(
        "<div id='tab-requests'>LEGACY-REQS-SUBNAV"
        "<!-- FRAGMENT:requests-main -->"
        "<section id='tab-req-switches'>LEGACY-SWITCHES</section></div>",
        encoding="utf-8")
    (frags / "requests-main.html").write_text(
        "<section class='view-sub' data-sub='main'>LEGACY-REQS-MAIN</section>",
        encoding="utf-8")
    # P2 槽位8：models 壳（引擎指标条 + 云端组 + 部署入口）内嵌 models-main
    # 占位符——引擎 Tab + 引擎面板区域拆出为「裸岛」（tab-models 内常显内联
    # 内容，非 visibility 管理节，snippet 不得带 section 包裹）。
    # P2 槽位10：云端组内再嵌 cloud-models 占位符——渲染容器 #cloudModelsList
    # 拆出为第二个「裸岛」（#infCloudGroup 内常显内联节点，同款配方）；
    # #cloudModelCount 徽章表头留壳（岛侧命令式写的接缝）。
    (frags / "models.html").write_text(
        "<div id='tab-models'>MONKPIS-BAR<!-- FRAGMENT:models-main -->"
        "<section id='infCloudGroup'>CLOUD-BADGE<!-- FRAGMENT:cloud-models --></section>"
        "<div id='infDeployCard'>LEGACY-DEPLOY-HINT</div></div>",
        encoding="utf-8")
    (frags / "models-main.html").write_text(
        "<div id='modelsTabsWrap'></div><div id='modelsEngPanels'>"
        "LEGACY-MODELS-MAIN</div>",
        encoding="utf-8")
    (frags / "cloud-models.html").write_text(
        "<div id='cloudModelsList'>LEGACY-CLOUD-LIST</div>",
        encoding="utf-8")
    # P2 槽位10：config 壳内嵌 cloud 占位符（region A 厂商面板 = config 子页岛，
    # data-sub=cloud；security/anomaly 同配方）。
    (frags / "config.html").write_text(
        "<div id='tab-config'>CONFIG-SHELL<!-- FRAGMENT:cloud --></div>",
        encoding="utf-8")
    (frags / "cloud.html").write_text(
        "<section class='view-sub' data-sub='cloud'>LEGACY-CLOUD-PANEL</section>",
        encoding="utf-8")
    js = tmp_path / "js"
    js.mkdir()
    (js / "store.js").write_text("window.LEGACY_STORE=1;", encoding="utf-8")
    (js / "anomaly.js").write_text("window.LEGACY_ANOMALY=1;", encoding="utf-8")
    (js / "security.js").write_text("window.LEGACY_SECURITY=1;", encoding="utf-8")
    (js / "connect.js").write_text("window.LEGACY_CONNECT=1;", encoding="utf-8")
    (js / "packs.js").write_text("window.LEGACY_PACKS=1;", encoding="utf-8")
    (js / "deploy.js").write_text("window.LEGACY_DEPLOY=1;", encoding="utf-8")
    (js / "wizard.js").write_text("window.LEGACY_WIZARD=1;", encoding="utf-8")
    (js / "settings.js").write_text("window.LEGACY_SETTINGS=1;", encoding="utf-8")
    (js / "usage.js").write_text("window.LEGACY_USAGE=1;", encoding="utf-8")
    (js / "model-pools.js").write_text(
        "window.LEGACY_MODEL_POOLS=1;var tabRenderers=window.tabRenderers||{};",
        encoding="utf-8")
    (js / "requests.js").write_text(
        "window.LEGACY_REQUESTS=1;var CORRELATION_WINDOW_S=300;", encoding="utf-8")
    (js / "inference.js").write_text(
        "window.LEGACY_INFERENCE=1;var ENGINE_LABEL={};", encoding="utf-8")
    (js / "overview.js").write_text(
        "window.LEGACY_OVERVIEW=1;var tabRenderers={};", encoding="utf-8")
    (js / "cloud.js").write_text(
        "window.LEGACY_CLOUD=1;var cloudRenderModels=function(){};", encoding="utf-8")
    return tmp_path


def _make_islands(tmp_path: Path) -> Path:
    islands = tmp_path / "dist" / "islands"
    islands.mkdir(parents=True)
    (islands / "security.js").write_text("console.log('ISLAND-SEC-JS');",
                                         encoding="utf-8")
    (islands / "security.css").write_text(".af-island{color:red}",
                                          encoding="utf-8")
    return islands


@pytest.fixture(autouse=True)
def _reset_cache(monkeypatch):
    monkeypatch.setattr(dashboard, "_cached_html", None)
    yield


# ── 装配契约 ──

def test_islands_require_env_flag(tmp_path, monkeypatch):
    """开关未置位 → 即使岛 bundle 在也走 legacy（生产安全缺省，P0 同款语义）。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    _make_islands(tmp_path)
    monkeypatch.delenv("IFF_DASHBOARD_ISLANDS", raising=False)
    html = dashboard.get_html()
    assert "LEGACY-SEC" in html
    assert "window.LEGACY_SECURITY=1;" in html
    assert "af-island" not in html


def test_island_swap_replaces_fragment_and_skips_legacy_js(tmp_path, monkeypatch):
    """开关开 + bundle 在 → security 片段换岛挂载点，legacy security.js 不再内联，
    其余片段/JS 原样（逐岛替换，不伤邻页）。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    _make_islands(tmp_path)
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    # 岛挂载点 + 外链 bundle（router 哈希契约的壳元素保留：tab-security + data-sub）
    assert '<div id="af-island-security"' in html
    assert '<script type="module" src="/dist/islands/security.js"></script>' in html
    assert '<link rel="stylesheet" href="/dist/islands/security.css">' in html
    assert 'id="tab-security"' in html
    assert 'data-sub="auth"' in html
    # legacy security 产物退场
    assert "LEGACY-SEC" not in html
    assert "window.LEGACY_SECURITY=1;" not in html
    # 邻页不受影响
    assert "LEGACY-STATUS" in html or "legacy-status" in html
    assert "window.LEGACY_STORE=1;" in html


def test_island_missing_bundle_falls_back_to_legacy(tmp_path, monkeypatch):
    """开关开但 bundle 缺失（fresh 安装 / dist-sync 未跑）→ legacy 原样。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert "LEGACY-SEC" in html
    assert "window.LEGACY_SECURITY=1;" in html
    assert "af-island" not in html


def test_island_css_optional(tmp_path, monkeypatch):
    """bundle 只有 .js（无独立样式）→ 片段照换，link 省略。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    islands = tmp_path / "dist" / "islands"
    islands.mkdir(parents=True)
    (islands / "security.js").write_text("console.log('J ONLY');", encoding="utf-8")
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-security"' in html
    assert "security.css" not in html
    assert "LEGACY-SEC" not in html


def test_island_cache_and_invalidate(tmp_path, monkeypatch):
    """岛装配与 legacy/dist 同一启动缓存语义（N7）：缓存身份 + 热重载失效。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    _make_islands(tmp_path)
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    first = dashboard.get_html()
    assert "af-island-security" in first
    assert dashboard.get_html() is first
    (tmp_path / "dist" / "islands" / "security.js").write_text(
        "console.log('V2');", encoding="utf-8")
    dashboard.invalidate_cache()
    assert dashboard.get_html() is not first
    assert 'console.log(\'V2\');' not in dashboard.get_html()  # 外链，不内联 — 缓存重建后片段仍为挂载点
    assert '<div id="af-island-security"' in dashboard.get_html()


def test_island_mode_independent_of_dist_index_existence(tmp_path, monkeypatch):
    """dist/index.html 常驻仓内（P0 起入库）不阻岛模式——两模式只由各自开关决定；
    DIST 开关开时整页早退优先（test_dist_serving 已钉），岛装配不再重复设门。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    _make_islands(tmp_path)
    dist_index = tmp_path / "dist" / "index.html"
    dist_index.write_text("<html>P0-SKELETON</html>", encoding="utf-8")
    monkeypatch.delenv("IFF_DASHBOARD_DIST", raising=False)  # DIST 关
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-security"' in html
    assert "P0-SKELETON" not in html


def test_multi_island_swap(tmp_path, monkeypatch):
    """P2 槽位1：注册表多岛——anomaly（requests 子页 data-sub=anomalies）与
    security 各自装配，legacy JS 各自退场，互不干扰。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    islands = tmp_path / "dist" / "islands"
    islands.mkdir(parents=True)
    (islands / "security.js").write_text("console.log('SEC');", encoding="utf-8")
    (islands / "anomaly.js").write_text("console.log('ANOM');", encoding="utf-8")
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-security"' in html
    assert '<script type="module" src="/dist/islands/security.js"></script>' in html
    assert '<div id="af-island-anomaly"' in html
    assert '<script type="module" src="/dist/islands/anomaly.js"></script>' in html
    assert 'data-sub="anomalies"' in html
    assert "LEGACY-ANOM" not in html
    assert "window.LEGACY_ANOMALY=1;" not in html
    assert "LEGACY-SEC" not in html
    assert "window.LEGACY_SECURITY=1;" not in html
    # 邻页与未入库岛照旧 legacy
    assert "LEGACY-STATUS-MAIN" in html
    assert "window.LEGACY_STORE=1;" in html


def test_multi_island_partial_bundles_fallback_independently(tmp_path, monkeypatch):
    """只入库了 anomaly 岛 → anomaly 换岛、security/connect 逐岛回退 legacy（独立降级）。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    islands = tmp_path / "dist" / "islands"
    islands.mkdir(parents=True)
    (islands / "anomaly.js").write_text("console.log('ANOM');", encoding="utf-8")
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-anomaly"' in html
    assert "LEGACY-ANOM" not in html
    assert '<div id="af-island-security"' not in html
    assert "LEGACY-SEC" in html
    assert '<div id="af-island-connect"' not in html
    assert "LEGACY-CONN" in html
    assert '<div id="af-island-packs"' not in html
    assert "LEGACY-PACKS" in html


def test_multi_island_three_islands_swap(tmp_path, monkeypatch):
    """P2 槽位2：connect（config 子页 data-sub=connect）加入注册表——三岛各自
    装配，legacy JS 各自退场，未入库页照旧 legacy。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    islands = tmp_path / "dist" / "islands"
    islands.mkdir(parents=True)
    for name in ("security", "anomaly", "connect"):
        (islands / f"{name}.js").write_text(f"console.log('{name.upper()}');",
                                            encoding="utf-8")
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-connect"' in html
    assert '<script type="module" src="/dist/islands/connect.js"></script>' in html
    assert 'id="tab-connect"' in html
    assert 'data-sub="connect"' in html
    assert "LEGACY-CONN" not in html
    assert "window.LEGACY_CONNECT=1;" not in html
    # 前两岛不受影响，未入库页照旧
    assert '<div id="af-island-security"' in html
    assert '<div id="af-island-anomaly"' in html
    assert "LEGACY-STATUS-MAIN" in html
    assert "window.LEGACY_STORE=1;" in html


def test_multi_island_four_islands_swap(tmp_path, monkeypatch):
    """P2 槽位3：packs（data-sub=packs）加入注册表——四岛各自装配，legacy JS
    各自退场，未入库页照旧 legacy。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    islands = tmp_path / "dist" / "islands"
    islands.mkdir(parents=True)
    for name in ("security", "anomaly", "connect", "packs"):
        (islands / f"{name}.js").write_text(f"console.log('{name.upper()}');",
                                            encoding="utf-8")
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-packs"' in html
    assert '<script type="module" src="/dist/islands/packs.js"></script>' in html
    assert 'id="tab-packs"' in html
    assert 'data-sub="packs"' in html
    assert "LEGACY-PACKS" not in html
    assert "window.LEGACY_PACKS=1;" not in html
    # 前三岛不受影响，未入库页照旧
    assert '<div id="af-island-security"' in html
    assert '<div id="af-island-anomaly"' in html
    assert '<div id="af-island-connect"' in html
    assert "LEGACY-STATUS-MAIN" in html
    assert "window.LEGACY_STORE=1;" in html


def test_packs_island_suppresses_nested_wizard_deploy_js(tmp_path, monkeypatch):
    """P2 槽位4：packs fragment 内嵌 deploy 表单区 + wizard 占位符——packs 岛
    整体换装后两者 DOM 已退场，legacy deploy.js/wizard.js（死代码监听器）
    一并抑制；岛内由 packs bundle 的 WizardPanel/DeployPanel 接管。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    islands = tmp_path / "dist" / "islands"
    islands.mkdir(parents=True)
    (islands / "packs.js").write_text("console.log('PACKS');", encoding="utf-8")
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-packs"' in html
    assert "LEGACY-PACKS" not in html          # fragment 整体换装
    assert "LEGACY-WIZ" not in html            # 嵌套 wizard 占位符随父级退场
    assert "window.LEGACY_DEPLOY=1;" not in html   # 死代码 JS 抑制
    assert "window.LEGACY_WIZARD=1;" not in html


def test_packs_legacy_fallback_keeps_wizard_deploy_js(tmp_path, monkeypatch):
    """packs bundle 缺失 → 逐岛回退 legacy：嵌套 wizard 片段与 deploy/wizard
    JS 必须原样回来（strangler「旧页随时可用」；抑制只随岛换装生效）。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-packs"' not in html
    assert "LEGACY-PACKS" in html
    assert "LEGACY-WIZ" in html
    assert "window.LEGACY_DEPLOY=1;" in html
    assert "window.LEGACY_WIZARD=1;" in html


def test_multi_island_five_islands_swap(tmp_path, monkeypatch):
    """P2 槽位5：settings（系统子页 data-sub=sys）加入注册表——五岛各自装配，
    settings 岛换装后其 legacy settings.js（渲染 setBody/pwBody 的死代码）
    一并抑制，未入库页照旧 legacy。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    islands = tmp_path / "dist" / "islands"
    islands.mkdir(parents=True)
    for name in ("security", "anomaly", "connect", "packs", "settings"):
        (islands / f"{name}.js").write_text(f"console.log('{name.upper()}');",
                                            encoding="utf-8")
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-settings"' in html
    assert '<script type="module" src="/dist/islands/settings.js"></script>' in html
    assert 'id="tab-settings"' in html
    assert 'data-sub="sys"' in html
    assert "LEGACY-SET" not in html
    assert "window.LEGACY_SETTINGS=1;" not in html
    # 前四岛不受影响，未入库页照旧
    assert '<div id="af-island-packs"' in html
    assert "LEGACY-STATUS-MAIN" in html
    assert "window.LEGACY_STORE=1;" in html


def test_settings_legacy_fallback_keeps_settings_js(tmp_path, monkeypatch):
    """settings bundle 缺失 → 逐岛回退 legacy：设置页四卡 + settings.js 原样
    （密码/一次性 key 流不因岛迁移缺席而受损）。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-settings"' not in html
    assert "LEGACY-SET" in html
    assert "window.LEGACY_SETTINGS=1;" in html


def test_usage_island_view_level_tab_content_shell(tmp_path, monkeypatch):
    """P2 槽位6：usage 是首个 view 级岛（无 data-sub）——根节必须与 legacy
    fragment 同形 class="tab-content"（applyTab 加 .active 显页；view-sub 类
    需要 .on 只随 data-sub 循环授出，view 级永远等不来 → 不可见）。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    islands = tmp_path / "dist" / "islands"
    islands.mkdir(parents=True)
    (islands / "usage.js").write_text("console.log('USAGE');", encoding="utf-8")
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<section class="tab-content" id="tab-usage">' in html
    assert 'data-sub' not in html.split('id="tab-usage"')[1].split('</section>')[0]
    assert '<div id="af-island-usage"' in html
    assert '<script type="module" src="/dist/islands/usage.js"></script>' in html
    assert "LEGACY-USAGE" not in html
    assert "window.LEGACY_USAGE=1;" not in html   # js_suppressed=[usage]
    # 邻页照旧
    assert "LEGACY-STATUS-MAIN" in html


def test_usage_legacy_fallback_keeps_usage_js(tmp_path, monkeypatch):
    """usage bundle 缺失 → 逐岛回退 legacy：用量页 + usage.js 原样（认领流、
    KPI 语义不因岛迁移缺席而受损）。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-usage"' not in html
    assert "LEGACY-USAGE" in html
    assert "window.LEGACY_USAGE=1;" in html


def test_routing_island_view_level_swap(tmp_path, monkeypatch):
    """P2 槽位11 段3：routing view 级岛（无 data-sub，hash #/routing）——
    usage 同款配方：根节 tab-content（applyTab 加 .active 显页）；legacy
    model-pools.js（2227 行）随岛退场（js_suppressed），island snippet 以
    section.tab-content 同 id 根节替换 div 根 fragment（router 按 id 寻址）；
    邻页照旧。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    islands = tmp_path / "dist" / "islands"
    islands.mkdir(parents=True)
    (islands / "routing.js").write_text("console.log('ISLAND-ROUTING-JS');",
                                        encoding="utf-8")
    monkeypatch.setattr(dashboard, "_cached_html", None)
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<section class="tab-content" id="tab-routing">' in html
    assert 'data-sub' not in html.split('id="tab-routing"')[1].split('</section>')[0]
    assert '<div id="af-island-routing"' in html
    assert '<script type="module" src="/dist/islands/routing.js"></script>' in html
    assert "LEGACY-ROUTING" not in html
    assert "window.LEGACY_MODEL_POOLS=1;" not in html   # js_suppressed=[model-pools]
    assert "LEGACY-STATUS-MAIN" in html   # 邻页照旧


def test_routing_legacy_fallback_keeps_model_pools_js(tmp_path, monkeypatch):
    """routing bundle 缺失 → 逐岛回退 legacy：路由页 div 根 fragment +
    model-pools.js 原样（模型池管理不因岛迁移缺席而受损，strangler §5.3）。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    monkeypatch.setattr(dashboard, "_cached_html", None)
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-routing"' not in html
    assert "LEGACY-ROUTING" in html
    assert "window.LEGACY_MODEL_POOLS=1;" in html


def test_multi_island_six_islands_swap(tmp_path, monkeypatch):
    """P2 槽位6：usage（view 级 tab-content，无 data-sub）加入注册表——六岛各自
    装配，legacy JS 各自退场，未入库页照旧 legacy。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    islands = tmp_path / "dist" / "islands"
    islands.mkdir(parents=True)
    for name in ("security", "anomaly", "connect", "packs", "settings", "usage"):
        (islands / f"{name}.js").write_text(f"console.log('{name.upper()}');",
                                            encoding="utf-8")
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-usage"' in html
    assert '<section class="tab-content" id="tab-usage">' in html
    # 根节 class 三元钉死：data-sub 岛必须仍是 view-sub（tab-content 匹配
    # display:none 且永远等不来 .active——子页岛集体隐形且测试不红）
    assert '<section class="view-sub" data-sub="sys" id="tab-settings">' in html
    # 前五岛不受影响，未入库页照旧
    assert '<div id="af-island-settings"' in html
    assert 'data-sub="sys"' in html
    assert "LEGACY-STATUS-MAIN" in html
    assert "window.LEGACY_STORE=1;" in html


def test_requests_main_island_swap_bundle_override(tmp_path, monkeypatch):
    """P2 槽位7：requests-main 嵌套 sub 岛——fragment 拆分后父级（requests 壳）
    先落位、子级占位符换岛挂载片段；bundle 复用 requests 资源名（meta.bundle
    override，script/css 走 /dist/islands/requests.*），mount id 随岛名独立
    （af-island-requests-main）；legacy requests.js 抑制；switches 子页照旧。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    islands = tmp_path / "dist" / "islands"
    islands.mkdir(parents=True)
    (islands / "requests.js").write_text("console.log('REQUESTS-ISLAND');",
                                         encoding="utf-8")
    (islands / "requests.css").write_text(".af-req__toolbar{}", encoding="utf-8")
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    # 父壳 + 子导航 + switches 子页保留
    assert "LEGACY-REQS-SUBNAV" in html
    assert "LEGACY-SWITCHES" in html
    # 岛挂载片段：嵌套 section-island（view-sub + data-sub=main）+ bundle 复用
    assert '<section class="view-sub" data-sub="main" id="tab-requests-main">' in html
    assert '<div id="af-island-requests-main" class="af-island"></div>' in html
    assert '<link rel="stylesheet" href="/dist/islands/requests.css">' in html
    assert '<script type="module" src="/dist/islands/requests.js"></script>' in html
    # legacy 主子页内容与 requests.js 内联退场（js_suppressed=["requests"]）
    assert "LEGACY-REQS-MAIN" not in html
    assert "window.LEGACY_REQUESTS=1;" not in html
    # 邻页照旧
    assert "LEGACY-STATUS-MAIN" in html


def test_requests_main_bundle_missing_falls_back(tmp_path, monkeypatch):
    """requests bundle 缺失 → 逐岛回退 legacy：主子页 + requests.js 原样内联
    （工作台五路筛选/Live/列选择不因岛迁移缺席而受损）。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-requests-main"' not in html
    assert "LEGACY-REQS-MAIN" in html
    assert "window.LEGACY_REQUESTS=1;" in html


def test_models_main_island_bare_snippet_bundle_override(tmp_path, monkeypatch):
    """P2 槽位8：models-main 裸岛——引擎 Tab + 引擎面板区是 tab-models 内的
    常显内联内容（非 data-sub/view-sub 也非 tab-content 可见性管理节），
    snippet **不带 section 包裹**（view-sub 需要 .on、tab-content 需要 .active，
    嵌套节两者都等不来 → 集体隐形）；bundle 复用 models 资源名，mount id
    af-island-models-main；legacy inference.js 抑制；引擎指标条/云端组/
    部署入口留壳（monitor.js renderKpis 与 cloud.js cloudRenderModels 继续在役）。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    islands = tmp_path / "dist" / "islands"
    islands.mkdir(parents=True)
    (islands / "models.js").write_text("console.log('MODELS-ISLAND');",
                                       encoding="utf-8")
    (islands / "models.css").write_text(".af-models-note{}", encoding="utf-8")
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    # 裸挂载片段：link + mount div + module script，无 section 包裹
    assert '<link rel="stylesheet" href="/dist/islands/models.css">' in html
    assert '<div id="af-island-models-main" class="af-island"></div>' in html
    assert '<script type="module" src="/dist/islands/models.js"></script>' in html
    assert 'id="tab-models-main"' not in html
    # legacy 引擎区内容与 inference.js 内联退场（js_suppressed=["inference"]）
    assert "LEGACY-MODELS-MAIN" not in html
    assert "window.LEGACY_INFERENCE=1;" not in html
    # 壳保留：tab-models + 引擎指标条 + 云端组（表头徽章 + 渲染容器——后者是
    # 槽位10 拆出的 cloud-models fragment，bundle 缺失独立回退 legacy）+ 部署入口
    assert "id='tab-models'" in html
    assert "MONKPIS-BAR" in html
    assert "CLOUD-BADGE" in html
    assert "LEGACY-CLOUD-LIST" in html
    assert "LEGACY-DEPLOY-HINT" in html
    # 邻页照旧
    assert "LEGACY-STATUS-MAIN" in html
    assert "window.LEGACY_STORE=1;" in html


def test_models_main_bundle_missing_falls_back(tmp_path, monkeypatch):
    """models bundle 缺失 → 逐岛回退 legacy：引擎区 + inference.js 原样内联
    （模型卡/生命周期操作/场景弹窗不因岛迁移缺席而受损）。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-models-main"' not in html
    assert "LEGACY-MODELS-MAIN" in html
    assert "window.LEGACY_INFERENCE=1;" in html


def test_multi_island_seven_islands_swap(tmp_path, monkeypatch):
    """P2 槽位8：models-main（裸岛，bundle=models）加入注册表——七岛各自装配，
    各 legacy JS 各自退场，未入库页照旧 legacy。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    islands = tmp_path / "dist" / "islands"
    islands.mkdir(parents=True)
    for name in ("security", "anomaly", "connect", "packs", "settings", "usage",
                 "requests", "models"):
        (islands / f"{name}.js").write_text(f"console.log('{name.upper()}');",
                                            encoding="utf-8")
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-models-main"' in html
    assert '<script type="module" src="/dist/islands/models.js"></script>' in html
    assert "window.LEGACY_INFERENCE=1;" not in html
    assert "LEGACY-MODELS-MAIN" not in html
    # 前六岛不受影响，未入库页照旧
    assert '<div id="af-island-requests-main"' in html
    assert "LEGACY-STATUS-MAIN" in html
    assert "window.LEGACY_STORE=1;" in html


def test_status_main_island_bare_snippet_bundle_override(tmp_path, monkeypatch):
    """P2 槽位9：status-main 裸岛——总览区是 tab-status 内 section#tab-overview
    的常显内联内容（非 data-sub/view-sub 也非 tab-content 可见性管理节），
    snippet **不带 section 包裹**（models-main 同款配方）；bundle 复用 status
    资源名，mount id af-island-status-main；legacy overview.js（884 行）抑制；
    tab-status 壳与 section#tab-overview 保留。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    islands = tmp_path / "dist" / "islands"
    islands.mkdir(parents=True)
    (islands / "status.js").write_text("console.log('STATUS-ISLAND');",
                                       encoding="utf-8")
    (islands / "status.css").write_text(".af-status-note{}", encoding="utf-8")
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    # 裸挂载片段：link + mount div + module script，无 section 包裹
    assert '<link rel="stylesheet" href="/dist/islands/status.css">' in html
    assert '<div id="af-island-status-main" class="af-island"></div>' in html
    assert '<script type="module" src="/dist/islands/status.js"></script>' in html
    assert 'id="tab-status-main"' not in html
    # legacy 总览区内容与 overview.js 内联退场（js_suppressed=["overview"]）
    assert "LEGACY-STATUS-MAIN" not in html
    assert "window.LEGACY_OVERVIEW=1;" not in html
    # 壳保留：tab-status + section#tab-overview（裸岛 div 落在其内）
    assert "id='tab-status'" in html
    assert "id='tab-overview'" in html
    assert html.find("id='tab-overview'") < html.find("af-island-status-main")


def test_status_main_bundle_missing_falls_back(tmp_path, monkeypatch):
    """status bundle 缺失 → 逐岛回退 legacy：总览区 + overview.js 原样内联
    （遥测带/态势卡/系统维护确认流不因岛迁移缺席而受损）。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-status-main"' not in html
    assert "LEGACY-STATUS-MAIN" in html
    assert "window.LEGACY_OVERVIEW=1;" in html


def test_multi_island_nine_islands_swap(tmp_path, monkeypatch):
    """P2 槽位9：status-main（裸岛，bundle=status）加入注册表——九岛各自装配，
    各 legacy JS 各自退场，未入库页照旧 legacy。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    islands = tmp_path / "dist" / "islands"
    islands.mkdir(parents=True)
    for name in ("security", "anomaly", "connect", "packs", "settings", "usage",
                 "requests", "models", "status"):
        (islands / f"{name}.js").write_text(f"console.log('{name.upper()}');",
                                            encoding="utf-8")
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-status-main"' in html
    assert '<script type="module" src="/dist/islands/status.js"></script>' in html
    assert "window.LEGACY_OVERVIEW=1;" not in html
    assert "LEGACY-STATUS-MAIN" not in html
    # 前八岛不受影响，未入库页照旧
    assert '<div id="af-island-models-main"' in html
    assert '<div id="af-island-requests-main"' in html
    assert "window.LEGACY_STORE=1;" in html


# ── P2 槽位10：cloud 双挂载共享 bundle ──────────────────────────────────

def test_cloud_island_dual_mount_shared_bundle(tmp_path, monkeypatch):
    """P2 槽位10：cloud（config 子页 data-sub=cloud）+ cloud-models（裸岛，
    #infCloudGroup 内渲染容器）——首个**双挂载共享 bundle**：bundle="cloud"
    资源名两挂载点同文件驱动（script 标签出现两次合法——module 语义下同
    URL 只执行一次，两挂载点由同一模块实例接管）；legacy cloud.js 一份、
    两岛各自声明 js_suppressed（bundle 同名同在或同回退，不存在半接管态）。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    islands = tmp_path / "dist" / "islands"
    islands.mkdir(parents=True)
    (islands / "cloud.js").write_text("console.log('CLOUD-ISLAND');",
                                      encoding="utf-8")
    (islands / "cloud.css").write_text(".af-cloud-note{}", encoding="utf-8")
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    # region A：config 子页岛（view-sub + data-sub=cloud），legacy 面板退场
    assert '<section class="view-sub" data-sub="cloud" id="tab-cloud">' in html
    assert '<div id="af-island-cloud" class="af-island"></div>' in html
    assert "LEGACY-CLOUD-PANEL" not in html
    # region B：裸岛（无 section 包裹），legacy 渲染容器退场；徽章表头留壳
    assert '<div id="af-island-cloud-models" class="af-island"></div>' in html
    assert 'id="tab-cloud-models"' not in html
    assert "LEGACY-CLOUD-LIST" not in html
    assert "CLOUD-BADGE" in html
    # 双挂载共享同一 bundle 资源（script 两处、同一 URL）
    assert html.count('<script type="module" src="/dist/islands/cloud.js">') == 2
    assert html.count('<link rel="stylesheet" href="/dist/islands/cloud.css">') == 2
    # legacy cloud.js 内联退场（两岛 js_suppressed 声明一致）
    assert "window.LEGACY_CLOUD=1;" not in html
    # 嵌套契约：models-main 裸岛在 cloud-models 之前落位（父壳先装配）
    assert html.find("af-island-models-main") < html.find("af-island-cloud-models")


def test_cloud_bundle_missing_falls_back(tmp_path, monkeypatch):
    """cloud bundle 缺失 → 逐岛回退 legacy：region A 面板 + region B 渲染
    容器 + cloud.js 原样内联（厂商策展/云端模型组不因岛迁移缺席而受损）。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-cloud"' not in html
    assert '<div id="af-island-cloud-models"' not in html
    assert "LEGACY-CLOUD-PANEL" in html
    assert "LEGACY-CLOUD-LIST" in html
    assert "window.LEGACY_CLOUD=1;" in html


def test_cloud_models_missing_fragment_inline_placeholder(tmp_path, monkeypatch):
    """cloud-models fragment 文件缺失 → 占位降级是**内联渲染容器**（保持
    #cloudModelsList id——legacy cloud.js 的渲染根；不是 view-sub——它是
    #infCloudGroup 内内联节点，section 包裹引入错误语义且丢失渲染根 id）。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    (tmp_path / "fragments" / "cloud-models.html").unlink()
    html = dashboard.get_html()
    assert '<div class="inf-card-grid" id="cloudModelsList">' in html
    assert "cloudModelsList" in html
    assert 'data-sub="cloud-models"' not in html


def test_multi_island_eleven_islands_swap(tmp_path, monkeypatch):
    """P2 槽位10：cloud + cloud-models（双挂载共享 bundle=cloud）加入注册表
    ——11 岛各自装配，各 legacy JS 各自退场，未入库页照旧 legacy。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", _make_legacy_dir(tmp_path))
    islands = tmp_path / "dist" / "islands"
    islands.mkdir(parents=True)
    for name in ("security", "anomaly", "connect", "packs", "settings", "usage",
                 "requests", "models", "status", "cloud"):
        (islands / f"{name}.js").write_text(f"console.log('{name.upper()}');",
                                            encoding="utf-8")
    monkeypatch.setenv("IFF_DASHBOARD_ISLANDS", "1")
    html = dashboard.get_html()
    assert '<div id="af-island-cloud"' in html
    assert '<div id="af-island-cloud-models"' in html
    assert '<script type="module" src="/dist/islands/cloud.js">' in html
    assert "window.LEGACY_CLOUD=1;" not in html
    # 前九岛不受影响，未入库页照旧
    assert '<div id="af-island-status-main"' in html
    assert '<div id="af-island-models-main"' in html
    assert "window.LEGACY_STORE=1;" in html


# ── 静态资源数据面（read_island_asset） ──

def test_read_island_asset_js_and_css(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", tmp_path)
    _make_islands(tmp_path)
    body, ctype = read_island_asset("security.js")
    assert body == "console.log('ISLAND-SEC-JS');"
    assert ctype == "application/javascript"
    body, ctype = read_island_asset("security.css")
    assert ctype == "text/css"


def test_read_island_asset_rejects_traversal_and_foreign_types(tmp_path, monkeypatch):
    """containment：只出 dist/islands/ 内的 .js/.css；穿越/子目录/其它扩展名拒绝。"""
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", tmp_path)
    _make_islands(tmp_path)
    secret = tmp_path / "secret.txt"
    secret.write_text("top", encoding="utf-8")
    for bad in ["../secret.txt", "..%2fsecret.txt", "sub/security.js",
                "security.html", "", ".", "..", "security.js/../x"]:
        assert read_island_asset(bad) is None, bad


def test_read_island_asset_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "_DASHBOARD_DIR", tmp_path)
    _make_islands(tmp_path)
    assert read_island_asset("nope.js") is None


# ── handler 侧（函数级假 self 直测，test_connect_admin 同式） ──

class _FakeHandler:
    def __init__(self, path: str):
        self.proxy = SimpleNamespace()
        self.path = path
        self.island_served: str | None = None
        self.json_sent: tuple | None = None

    def _serve_island(self, path: str) -> None:
        self.island_served = path

    def _send_json(self, data, status=200, extra_headers=None):
        self.json_sent = (data, status)


def test_do_get_routes_island_prefix(monkeypatch):
    """do_GET 对 /dist/islands/ 前缀走岛静态分支（404 兜底之外的动态段同式）。"""
    from inferfabric.proxy.handler import ProxyHandler
    fake = _FakeHandler("/dist/islands/security.js")
    ProxyHandler.do_GET(fake)
    assert fake.island_served == "/dist/islands/security.js"
    assert fake.json_sent is None


def test_do_get_unknown_path_still_404(monkeypatch):
    from inferfabric.proxy.handler import ProxyHandler
    fake = _FakeHandler("/dist/islands-nope/x.js")
    ProxyHandler.do_GET(fake)
    assert fake.island_served is None
    assert fake.json_sent is not None and fake.json_sent[1] == 404

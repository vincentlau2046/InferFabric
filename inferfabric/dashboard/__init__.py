"""InferFabric Dashboard — fragment-based assembly

G-3a: 拆分 dashboard.py 单文件 → fragments + js 目录
- 启动时一次性加载所有 fragments 和 JS 到内存缓存
- get_html() 返回完整 HTML，与原 dashboard.py 字节级等价
- fragment 加载失败 graceful degradation
"""

import logging
import os
from pathlib import Path

log = logging.getLogger("inferfabric.dashboard")

_DASHBOARD_DIR = Path(__file__).parent
_cached_html: str | None = None

# Dashboard UX v3 六区 fragment 装配顺序（A2，2026-11-27；槽位9 起六区壳与
# 拆分子 fragment 交错，不再「前六壳 + 子页」两段式）：
# - 六区壳 = _SIX_VIEW_SHELLS 集合（显式名单，缺失降级语义按名判定，不受
#   插位影响）；其余为嵌套子 fragment，被某个已注册父级唯一引用。
# - 替换顺序契约：父级先于子级（status → status-main；requests →
#   requests-main/anomaly；models → models-main；config →
#   cloud/security/connect/packs/settings；packs → wizard），嵌套占位符随
#   父级落入 base 后按序替换。
# - 缺失文件 graceful 降级（warning + 占位提示），不残留占位符。
SIX_VIEW_SHELLS = ("status", "requests", "usage", "routing", "models", "config")
FRAGMENTS = ["status", "status-main", "requests", "usage", "routing", "models",
             "config", "requests-main", "models-main", "cloud-models", "anomaly",
             "cloud", "security", "settings", "connect", "packs", "wizard"]

# Dashboard v2 JS 模块加载顺序（缺失文件 graceful 跳过 + warning）。
# 后续任务逐步填充 charts/overview/inference/deploy/cloud；monitor/anomaly 已存在。
# A1（2026-11-27）：router 紧随 store —— 路由/恢复/旧键迁移唯一实现在 router.js，
# store.switchTab 仅为兼容入口；router 载入即 boot（hash 优先）。
# B2（2026-11-28）：requests（请求工作台）紧随 monitor —— 消费 /api/request_log
# window 模式，接管请求页主子页；须在 router 之后（依赖 parseHash/navigate）。
# D2（2026-11-28）：usage（用量页）紧随 requests —— 消费 /api/monitor-report
# 增量输出，接管用量页（撤除 monitor.js 旧卡，认领弹窗仍由 monitor.js 承载）。
JS_MODULES = ["ui", "store", "router", "charts", "overview", "inference",
              "monitor", "requests", "usage", "deploy", "cloud", "model-pools",
              "anomaly", "packs", "security", "settings", "connect", "wizard"]
# 注意：deploy.js 仍在 JS_MODULES（部署表单已并入能力包页 deploySection，
# 但其事件委托/进度逻辑仍由 deploy.js 承载；deploy 不再是独立 fragment/tab）。


def _missing_fragment_html(name: str) -> str:
    """缺失 fragment 的占位降级（E2-C①：嵌套占位降级提示必须可见）。

    - 六区壳（SIX_VIEW_SHELLS 显式名单，按名判定——槽位9 起 FRAGMENTS 交错
      插入拆分子 fragment，index 边界不再可靠）→ div.tab-content（壳语义
      不变）；
    - 其余嵌套子 fragment（status-main/models-main/requests-main、config
      五子页 / wizard 等）→ section.view-sub.on（子页语义对齐 + .on 强制
      可见 — 旧实现生成 div.tab-content，嵌套占位符在父壳内部且 view-sub
      未置 on，display:none 使提示永不可见）。
    - 例外：cloud-models（P2 槽位10）是 #infCloudGroup 内内联渲染容器（非
      子页/非六区壳）——占位降级保持 #cloudModelsList 容器 id（legacy 回退
      时 cloud.js 的渲染根），section 包裹反而引入错误语义。
    """
    hint = (f'<p style="padding:2em;color:#9ca3af;">⚠️ Fragment {name} '
            f'加载失败，查看 iff 日志</p>')
    if name in SIX_VIEW_SHELLS:
        return (f'<div class="tab-content" id="tab-{name}">{hint}</div>')
    if name == "cloud-models":
        return (f'<div class="inf-card-grid" id="cloudModelsList">{hint}</div>')
    return (f'<section class="view-sub on" data-sub="{name}" '
            f'id="tab-{name}">{hint}</section>')


def _dist_html() -> str | None:
    """AtlasFabric dist 构建产物优先伺服（atlasfabric-plan v1.1 §5.1 接缝 #3）。

    packages/console 经 dist-sync 入库到 inferfabric/dashboard/dist/（单文件
    index.html）。**开关缺省关**：IFF_DASHBOARD_DIST=1 时才启用——P0 骨架
    dist 不得接管生产控制台（strangler「旧页随时可用」§5.3），P1 真页就绪后
    在部署环境显式置位。dist 缺失/不可读/开关关 → None（fragments 装配回退）。
    随下次网关重启生效（N7）；/reload-config 的 invalidate_cache 对 dist 同样成立。
    """
    if os.environ.get("IFF_DASHBOARD_DIST") != "1":
        return None
    dist_index = _DASHBOARD_DIR / "dist" / "index.html"
    try:
        return dist_index.read_text(encoding="utf-8")
    except OSError:
        return None


# ── Island 接缝（P1b，atlasfabric-plan v1.1 §5.1 接缝 #1/#2） ──────────────
# island 模式 = legacy 页 + 岛 script 标签（非整页 dist 模式）：base.html 壳与
# router.js 哈希契约原样保留（K4），仅把指定 fragment 的内容换成「挂载点 +
# 外链岛 bundle」。逐岛回退：bundle 缺失 → legacy 原样（strangler §5.3）。
# meta.sub = 岛 section 的 data-sub（router 子页契约；security 是 config/auth 子页，
# anomaly 是 requests/anomalies 子页——P2 槽位1）。
ISLANDS: dict[str, dict] = {
    "security": {"sub": "auth"},
    "anomaly": {"sub": "anomalies"},
    "connect": {"sub": "connect"},
    # P2 槽位4：packs fragment 内嵌 deploy 表单区 + wizard 占位符——岛整体
    # 换装后两者 DOM 随父级退场，legacy deploy.js/wizard.js 不再内联（死代码
    # 监听器）；岛内由 packs bundle 的 WizardPanel/DeployPanel 接管。
    # bundle 缺失回退 legacy 时抑制不生效（旧页随时可用，§5.3）。
    "packs": {"sub": "packs", "js_suppressed": ["deploy", "wizard"]},
    # P2 槽位5：settings（系统子页）整页四卡（授权设置/Key 保护密码/网关控制/
    # 关于）+ 一次性 key 回显区全部随岛换装退场，legacy settings.js（渲染
    # setBody/pwBody 的死代码）抑制；岛内由 settings bundle 的 SettingsPanel 接管。
    # bundle 缺失回退 legacy 时抑制不生效——密码/明文 key 流原样（§5.3）。
    "settings": {"sub": "sys", "js_suppressed": ["settings"]},
    # P2 槽位6：usage（用量页）——首个 view 级岛（无 data-sub，hash #/usage）。
    # 整页换装：窗口段/KPI/趋势图/模型与客户端分解/电费卡全部随岛退场，
    # legacy usage.js 抑制；monitor.js 保留在役——客户端认领流的 document
    # 级 data-claim 委托与 iff-agents-changed 派发由它继续承载（岛侧按钮
    # 只保留 data-claim 属性 + 事件订阅，跨 DOM 换装仍可达）。bundle 缺失
    # 回退 legacy 原样（§5.3）。
    "usage": {"js_suppressed": ["usage"]},
    # P2 槽位7：requests-main（请求工作台主子页）——嵌套 sub 岛（tab-requests
    # 壳内 section[data-sub=main] 换装，槽位1 anomaly 同款嵌套配方；fragment
    # 拆分为 requests.html 壳 + requests-main.html 主子页）。bundle="requests"：
    # 岛资源复用 requests 命名（dist/islands/requests.*），mount id 随岛名独立
    # （af-island-requests-main）。五路筛选/分页/列选择/Live/行展开随岛退场，
    # legacy requests.js 抑制；switches 子页留 legacy 不入岛。bundle 缺失回退
    # legacy 原样（§5.3）。
    "requests-main": {"sub": "main", "bundle": "requests",
                      "js_suppressed": ["requests"]},
    # P2 槽位8：models-main（模型页引擎区）——首个**裸岛**（meta.bare：snippet
    # 不带 section 包裹）。引擎 Tab + 引擎面板区是 tab-models 内的常显内联
    # 内容——非 data-sub/view-sub 也非 tab-content 可见性管理节，包任何壳
    # （view-sub 等 .on / tab-content 等 .active）都会集体隐形。fragment 拆分
    # 为 models.html 壳（引擎指标条 + 云端组 + 部署入口）+ models-main.html
    # 引擎区。bundle="models"（资源名），mount id af-island-models-main。
    # legacy inference.js 抑制；云端组继续由在役 cloud.js 渲染、引擎指标条由
    # monitor.js renderKpis 渲染（岛侧补 data-action 委托桥，见岛入口注释）。
    # bundle 缺失回退 legacy 原样（§5.3）。
    "models-main": {"bare": True, "bundle": "models",
                    "js_suppressed": ["inference"]},
    # P2 槽位9：status-main（状态总览区）——第二个**裸岛**（meta.bare 同款）。
    # section#tab-overview 是 tab-status 内常显内联内容——非 data-sub/view-sub
    # 也非 tab-content 可见性管理节，包任何壳都会集体隐形（models-main 同款
    # 配方）。fragment 拆分为 status.html 壳（tab-status + section#tab-overview）
    # + status-main.html 总览区。bundle="status"（资源名 dist/islands/status.*），
    # mount id af-island-status-main。legacy overview.js（884 行）整段接管抑制；
    # 遥测带 #telemetryRail 为 shell 级全局元素，岛经 sync_meta 无条件命令式
    # 刷新（不随视图门控）。bundle 缺失回退 legacy 原样（§5.3）。
    "status-main": {"bare": True, "bundle": "status",
                    "js_suppressed": ["overview"]},
    # P2 槽位10：cloud（config 页云端厂商面板）+ cloud-models（models 页云端
    # 模型组）——首个**双挂载共享 bundle**：bundle="cloud" 资源名两挂载点同
    # 文件驱动，同一 module/document 内共享一个 QueryClient——任一侧策展动作
    # invalidate ['cloud-providers'] 后两侧同刷（AF 岛测试行为锁定）。
    # region A sub="cloud"（config 子页，security/anomaly 同配方）；region B
    # **裸岛**（meta.bare 同款）——#cloudModelsList 是 #infCloudGroup 内常显
    # 内联节点（非 data-sub/view-sub 也非 tab-content 可见性管理节，包壳即
    # 集体隐形），fragment 拆分为 models.html 壳（#cloudModelCount 徽章表头
    # 保留——壳接缝，岛侧命令式写）+ cloud-models.html 渲染容器。legacy
    # cloud.js（1827 行：region A 厂商面板 + region B cloudRenderModels +
    # inference.js cpm-toggle 委托收编）整段抑制——两岛 bundle 同名，同在或
    # 同回退，不存在半接管态。bundle 缺失回退 legacy 原样（§5.3）。
    "cloud": {"sub": "cloud", "bundle": "cloud",
              "js_suppressed": ["cloud"]},
    "cloud-models": {"bare": True, "bundle": "cloud",
                     "js_suppressed": ["cloud"]},
    # P2 槽位11 段3：routing（路由页 = 模型池工作台）——view 级岛（无 data-sub，
    # hash #/routing，usage 同款配方）。整页换装：mpCard 骨架卡 + 内联视图切换
    # 样式块 + mpModal 编辑器容器随岛退场（岛 bundle 自带同形样式与面板），
    # legacy model-pools.js（2227 行）整段抑制——岛侧自持五端点轮询与 CAS 写
    # （store 周期快照不覆盖路由域）。bundle 缺失回退 legacy 原样（§5.3）。
    "routing": {"js_suppressed": ["model-pools"]},
}


def _island_snippet(name: str, meta: dict) -> str | None:
    """岛挂载片段：<section 壳> + <link css?> + <div 挂载点> + <script module>。

    bundle（dist/islands/<bundle>.js）缺失 → None（调用方回退 legacy fragment）；
    css 可选（无独立样式时省略 link）。壳元素属性随 meta，保证 router.js 的
    tab 寻址与子页语义与 legacy 完全一致。meta.bundle = 资源名 override
    （P2 槽位7 requests-main：多岛复用同一打包名 dist/islands/requests.*，
    mount id 仍随岛名 af-island-<name> 独立）。
    meta.bare = 裸岛（P2 槽位8 models-main）：不产 section 壳，只出
    link + mount div + script——岛区是父壳内常显内联内容（非 data-sub /
    tab-content 可见性管理节，包壳即集体隐形）。
    """
    bundle = meta.get("bundle", name)
    js_path = _DASHBOARD_DIR / "dist" / "islands" / f"{bundle}.js"
    try:
        js_path.read_text(encoding="utf-8")
    except OSError:
        return None
    css_line = ""
    try:
        (_DASHBOARD_DIR / "dist" / "islands" / f"{bundle}.css").read_text(encoding="utf-8")
        css_line = f'  <link rel="stylesheet" href="/dist/islands/{bundle}.css">\n'
    except OSError:
        pass
    if meta.get("bare"):
        return (f'{css_line}'
                f'  <div id="af-island-{name}" class="af-island"></div>\n'
                f'  <script type="module" src="/dist/islands/{bundle}.js"></script>')
    sub = meta.get("sub")
    sub_attr = f' data-sub="{sub}"' if sub else ""
    # view 级岛（无 sub，如 usage）：根节与 legacy fragment 同形 tab-content
    # （applyTab 加 .active 显页）；子页岛仍走 view-sub + data-sub（.on 显页）。
    root_cls = "view-sub" if sub else "tab-content"
    return (f'<section class="{root_cls}"{sub_attr} id="tab-{name}">\n'
            f'{css_line}'
            f'  <div id="af-island-{name}" class="af-island"></div>\n'
            f'  <script type="module" src="/dist/islands/{bundle}.js"></script>\n'
            f'</section>')


def read_island_asset(filename: str) -> tuple[str, str] | None:
    """GET /dist/islands/<file> 的数据面（handler 薄分支调此取内容）。

    containment 契约：只出 islands 目录内**顶层**的 .js/.css；路径分隔符、
    穿越、其它扩展名、缺失一律 None（调用方 404）。返回 (文本, Content-Type)。
    """
    if (not filename or "/" in filename or "\\" in filename
            or not (filename.endswith(".js") or filename.endswith(".css"))):
        return None
    islands_root = (_DASHBOARD_DIR / "dist" / "islands").resolve()
    path = islands_root / filename
    try:
        resolved = path.resolve()
        resolved.relative_to(islands_root)
        if not resolved.is_file():
            return None
        data = resolved.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    ctype = "application/javascript" if filename.endswith(".js") else "text/css"
    return data, ctype


def get_html() -> str:
    """组装 fragments → 返回完整 HTML。启动时缓存到内存。

    dist 优先（P0 接缝）：inferfabric/dashboard/dist/index.html 存在时整页伺服
    AtlasFabric 构建产物（token 注入契约不变——单文件构建恰好一个 </head>）；
    否则走 fragments 装配（legacy 回退面）。装配时若 IFF_DASHBOARD_ISLANDS=1
    且岛 bundle 在（P1b 接缝），对应 fragment 换岛挂载片段、其 legacy JS 不内联。
    """
    global _cached_html
    if _cached_html is not None:
        return _cached_html
    dist = _dist_html()
    if dist is not None:
        _cached_html = dist
        return _cached_html
    try:
        base = (_DASHBOARD_DIR / "base.html").read_text(encoding="utf-8")
        # dist 整页优先已由上方 _dist_html() 早退保证（IFF_DASHBOARD_DIST=1 且
        # index.html 在 → 不走到这里）；岛模式只看自己的开关 + bundle 存在性。
        islands_on = os.environ.get("IFF_DASHBOARD_ISLANDS") == "1"
        island_swapped: set[str] = set()
        suppressed_js: set[str] = set()
        # 替换 fragment 占位符（六区壳 + 嵌套子 fragment，按 FRAGMENTS 顺序）
        for frag_name in FRAGMENTS:
            if islands_on and frag_name in ISLANDS:
                snippet = _island_snippet(frag_name, ISLANDS[frag_name])
                if snippet is not None:
                    base = base.replace(f"<!-- FRAGMENT:{frag_name} -->", snippet)
                    island_swapped.add(frag_name)
                    # 岛接管页的内嵌 legacy JS 一并退场（packs→deploy/wizard）
                    suppressed_js.update(ISLANDS[frag_name].get("js_suppressed", []))
                    continue
            frag_path = _DASHBOARD_DIR / "fragments" / f"{frag_name}.html"
            try:
                frag = frag_path.read_text(encoding="utf-8")
            except FileNotFoundError:
                log.warning("Dashboard fragment missing: %s", frag_path)
                frag = _missing_fragment_html(frag_name)
            base = base.replace(f"<!-- FRAGMENT:{frag_name} -->", frag)
        # 替换 CSS 占位符
        css_path = _DASHBOARD_DIR / "fragments" / "style.css"
        try:
            css = css_path.read_text(encoding="utf-8")
            base = base.replace("<!-- CSS:main -->", css)
        except FileNotFoundError:
            log.warning("Dashboard CSS missing: %s", css_path)
        # 内联 ECharts vendor（在 JS_MODULES 之前，保证 echarts 先于 charts.js 加载）。
        # 缺失文件 graceful 降级：清空占位符 + warning；charts.js 检测到 echarts 缺失
        # 时 IFCharts.create 返回 null，调用方显示 empty state。
        echarts_path = _DASHBOARD_DIR / "vendor" / "echarts.min.js"
        try:
            echarts_js = echarts_path.read_text(encoding="utf-8")
            base = base.replace("<!-- JS:echarts -->", echarts_js)
        except FileNotFoundError:
            log.warning("ECharts vendor missing: %s (charts will degrade to empty state)",
                        echarts_path)
            base = base.replace("<!-- JS:echarts -->", "")
        # 替换 JS 占位符（缺失文件 graceful 降级：清空占位符 + warning，不残留标记）
        for js_name in JS_MODULES:
            placeholder = f"<!-- JS:{js_name} -->"
            if js_name in island_swapped or js_name in suppressed_js:
                # 岛接管的页：legacy JS 不内联（React 岛经外链 module script 接管）；
                # 被岛吞并的内嵌模块（js_suppressed）同样退场
                base = base.replace(placeholder, "")
                continue
            js_path = _DASHBOARD_DIR / "js" / f"{js_name}.js"
            placeholder = f"<!-- JS:{js_name} -->"
            try:
                js = js_path.read_text(encoding="utf-8")
            except FileNotFoundError:
                log.warning("Dashboard JS missing: %s", js_path)
                js = ""
            base = base.replace(placeholder, js)
        _cached_html = base
        return base
    except Exception as e:
        log.error("Dashboard fragment load failed: %s", e)
        return _fallback_html()


def invalidate_cache():
    """使缓存失效（热重载用）"""
    global _cached_html
    _cached_html = None


def _fallback_html() -> str:
    """最小可用 HTML — fragment 加载全部失败时的降级页面"""
    return """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>InferFabric</title>
<style>body{font-family:monospace;padding:2em;background:#fafaf9;color:#1f2937;}</style>
</head><body>
<h1>⚠️ InferFabric Dashboard</h1>
<p>Dashboard 资源加载失败，查看 iff 日志获取详情。</p>
<p>API 端点仍可正常使用：<code>/v1/models</code> <code>/api/metrics</code></p>
</body></html>"""

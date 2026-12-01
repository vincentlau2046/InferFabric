"""四页布局断裂修复（P1c-1）契约测试。

规格：docs/superpowers/plans/2026-11-30-dashboard-p1c1-four-pages.md。
- T1 接入/设置行布局：.if-grid（12 列页面栅格）误用为行内布局 → .if-row/.conn-row
  flex 工具；接入卡头窄屏纵排（标题整行、说明次行）。
- T2 路由池：单列全宽、候选两段式、操作行底对齐、beam 降噪。
- T3 模型页：面板组标题去重（云端静态头保留）、部署细行、指标紧凑态。
- T4 状态页：遥测轨按可见段收缩、活跃卡空态、异常表换行、页面域空态紧凑。
"""
import re
from pathlib import Path

import inferfabric.dashboard as dash

DASH = Path(dash.__file__).parent
CSS = DASH / "fragments" / "style.css"
CONNECT_JS = DASH / "js" / "connect.js"
SETTINGS_JS = DASH / "js" / "settings.js"


def _css():
    return CSS.read_text(encoding="utf-8")


class TestConnectRows:
    def test_flex_row_utilities_exist(self):
        css = _css()
        assert re.search(r"\.if-row\s*\{[^}]*display:\s*flex", css), "缺 .if-row flex 工具"
        assert re.search(r"\.conn-row\s*\{[^}]*display:\s*flex", css), "缺 .conn-row flex 工具"
        assert re.search(r"\.conn-row-label\s*\{[^}]*flex:\s*1 1 auto", css), \
            ".conn-row-label 需吸收行内宽度"

    def test_connect_rows_not_grid(self):
        js = CONNECT_JS.read_text(encoding="utf-8")
        assert 'class="if-grid"' not in js, "接入页行布局不得用 12 列页面栅格（1/12 窄轨塌陷）"
        assert 'class="conn-row"' in js
        assert 'class="conn-row-label"' in js

    def test_settings_rows_not_grid(self):
        js = SETTINGS_JS.read_text(encoding="utf-8")
        assert 'class="if-grid"' not in js, "设置页密码/动作行不得用 12 列页面栅格"
        assert 'class="if-row"' in js

    def test_connect_header_stacks_narrow(self):
        css = _css()
        block = css[css.index("@media (max-width: 720px)"):]
        assert "#connStatusCard .if-card-hdr" in block, "≤720 接入卡头须允许折行"
        assert "#connStatusCard .if-card-hdr .if-card-sub" in block, \
            "≤720 说明须独占次行（标题不再一字一行）"

class TestRoutingPools:
    POOLS_JS = DASH / "js" / "model-pools.js"

    def test_mp_cards_single_column(self):
        css = _css()
        m = re.search(r"\.mp-cards\s*\{([^}]*)\}", css)
        assert m, "缺 .mp-cards 规则"
        assert "grid-template-columns: 1fr" in m.group(1), "单池视图须单列全宽"
        assert "repeat(2" not in m.group(1), "不得固定 2 列（右半永久空白）"

    def test_candidate_ops_pinned_bottom(self):
        css = _css()
        ops = re.search(r"\.mp-cand-ops\s*\{([^}]*)\}", css)
        assert ops, "缺 .mp-cand-ops 规则"
        assert "margin-top: auto" in ops.group(1), "并排候选操作行须底钉对齐"

    def test_cand_target_two_segment(self):
        js = self.POOLS_JS.read_text(encoding="utf-8")
        assert "function candTargetHtml" in js
        assert "mp-cand-prov" in js and "mp-cand-name" in js
        assert "candTargetHtml(c)" in js, "候选目标名走两段式渲染"
        css = _css()
        assert ".mp-cand-prov" in css and ".mp-cand-name" in css

    def test_beam_quiet(self):
        css = _css()
        m = re.search(r"\.mp-beam\s*\{([^}]*)\}", css)
        assert m and "height: 2px" in m.group(1), "beam 降为 2px 细线"
        assert "55%" in css, "beam 渐变降饱和（accent 55% mix）"


class TestModelsPage:
    INF_JS = DASH / "js" / "inference.js"
    MODELS_HTML = DASH / "fragments" / "models.html"
    MON_JS = DASH / "js" / "monitor.js"

    def test_engine_panel_header_dedupe(self):
        js = self.INF_JS.read_text(encoding="utf-8")
        assert 'class="inf-group-hdr"' not in js, \
            "引擎面板不得再输出与 Tab（label+计数 badge）重复的组标题"
        html = self.MODELS_HTML.read_text(encoding="utf-8")
        assert 'class="inf-group-hdr"' in html, \
            "云端静态头保留（携带模型总数，Tab 无此信息；对端 CSS 方案会误伤）"

    def test_deploy_entry_is_thin_row(self):
        html = self.MODELS_HTML.read_text(encoding="utf-8")
        assert '<div class="if-row deploy-hint" id="infDeployCard">' in html, \
            "部署入口须为细行（整卡右半空白）"
        assert 'data-action="goto-deploy"' in html, "动作按钮保留（契约 id 不变）"
        assert not re.search(r'class="if-card"\s+id="infDeployCard"', html), \
            "不得再包整卡"
        css = _css()
        m = re.search(r"\.deploy-hint\s*\{([^}]*)\}", css)
        assert m and "justify-content: space-between" in m.group(1), \
            ".deploy-hint 文本左、按钮右"

    def test_kpi_empty_compact(self):
        js = self.MON_JS.read_text(encoding="utf-8")
        assert "mon-kpi-empty" in js, "引擎指标空态须走紧凑标记"
        css = _css()
        assert re.search(r"#monKpis \.mon-kpi-empty\s*\{[^}]*padding", css), \
            "模型页域紧凑空态（不渲染空 KPI 瓦片）"

    def test_kpi_idle_keeps_wayfinding_hint(self):
        """终审 Minor M4：紧凑化不得丢掉「到模型页启动一个」指引。"""
        js = self.MON_JS.read_text(encoding="utf-8")
        assert re.search(r"无活跃模型[\s\S]{0,20}模型页启动", js), \
            "空闲空态须保留下一步指引（compact 不等于裸文本；长文案会顶破 195px 紧凑高度）"


class TestStatusPage:
    OV_JS = DASH / "js" / "overview.js"

    def test_rail_tracks_follow_visible_segments(self):
        js = self.OV_JS.read_text(encoding="utf-8")
        assert "visibleSegs" in js, "rail 轨数须按可见段计数"
        assert "--visible-tracks" in js, "rail 列数由可见段驱动，窄屏仍可限制列数"
        assert "telemetryRail" in js, "全段隐藏时整带隐藏（空壳诚实）"

    def test_active_card_empty_not_stretched(self):
        js = self.OV_JS.read_text(encoding="utf-8")
        assert "ov-active-empty" in js
        css = _css()
        assert re.search(r"\.ov-active-empty[^{]*\{[^}]*height:\s*auto", css), \
            "空态卡不得被邻卡等高拉伸（中部空洞）"

    def test_anomaly_table_narrow_wraps(self):
        css = _css()
        block = css[css.index("@media (max-width: 720px)"):]
        assert "#anomTable" in block and "white-space: normal" in block, \
            "≤720 异常表消息列换行（表体不横滚）"

    def test_scoped_empty_compact(self):
        css = _css()
        m = re.search(r"#tab-connect \.if-empty[^{]*\{([^}]*)\}", css)
        assert m, "缺四页域空态紧凑规则"
        assert "text-align: left" in m.group(1)
        for sel in ("#tab-routing .if-empty", "#tab-models .if-empty", "#tab-status .if-empty"):
            assert sel in css, f"域失配：{sel}"
        # 全局规则不动（请求工作台保持）
        g = re.search(r"^\.if-empty\s*\{([^}]*)\}", css, re.M)
        assert "text-align: center" in g.group(1), "全局 .if-empty 必须保持原样"

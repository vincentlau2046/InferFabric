"""请求工作台布局契约（P1b Task 1/3）。

规格：docs/superpowers/plans/2026-11-30-dashboard-p1b-workbench.md。
- T1：筛选工具栏独立于卡头成行（标题/计数一行；1024/768px 标题被压成
  16px 逐字竖排的根修）；控件 id 集合不变（requests.js 按 id 绑定零改动）。
- T3：共享壳顶栏窄屏收窄（390px 六区 scrollW 418>390 的唯一元凶）——
  媒体查询隐藏次要信息 + 护栏防再溢出。
"""
from pathlib import Path
import re

import inferfabric.dashboard as dash

# P2 槽位7：工作台主体拆分至 requests-main.html（requests.html 只留壳 +
# 子导航 + switches 子页 + 嵌套占位符）——布局契约随迁，markup 零改动。
FRAG = Path(dash.__file__).parent / "fragments" / "requests-main.html"
CSS = Path(dash.__file__).parent / "fragments" / "style.css"

# requests.js 按 id 绑定的完整控件集（迁移不得改名/丢失）
EXPECTED_IDS = [
    "reqWindowSeg", "reqWin-1h", "reqWin-24h", "reqWin-7d",
    "reqStatus", "reqModel", "reqAgent", "reqSearch",
    "reqCountLine", "reqColsBtn", "reqColsMenu",
    "reqCol-time", "reqCol-status", "reqCol-model", "reqCol-agent",
    "reqCol-tokens", "reqCol-dur", "reqCol-cache",
    "reqLiveBtn", "reqTable", "reqPager", "reqPrev", "reqNext", "reqPageInfo",
]


class TestToolbarSeparatedFromHeader:
    def test_toolbar_exists_and_is_sibling_after_header(self):
        html = FRAG.read_text(encoding="utf-8")
        tb = html.index('id="reqToolbar"')
        hdr_start = html.index('<div class="if-card-hdr">')
        assert hdr_start < tb, "工具栏须在请求日志卡头之后"
        between = html[hdr_start:tb]
        # 卡头到工具栏之间 div 开闭平衡（减去工具栏自身开标签）= 工具栏是
        # 卡头的后继兄弟，不是后代（后代 = 筛选带仍挤在卡头行内）
        opens = between.count("<div") - 1
        assert opens == between.count("</div>"), \
            "#reqToolbar 必须是 .if-card-hdr 的后继兄弟（独立工具栏行）"

    def test_header_keeps_identity_and_display_actions(self):
        """终审 I3/I4 修订：卡头 = 标题 + 计数（可省略）+ 列/Live 显示动作；
        筛选控件（时间窗/状态/模型/客户端/搜索）在工具栏。"""
        html = FRAG.read_text(encoding="utf-8")
        hdr_start = html.index('<div class="if-card-hdr">')
        hdr_block = html[hdr_start:html.index("</div>", hdr_start)]
        assert 'if-card-title' in hdr_block, "卡头保留标题"
        assert 'id="reqCountLine"' in hdr_block, "计数与标题同行"
        assert 'id="reqColsBtn"' in hdr_block, "列菜单是显示动作（终审 I3）"
        assert 'id="reqLiveBtn"' in hdr_block, "Live 是刷新动作（终审 I3）"
        for cid in ("reqWindowSeg", "reqStatus", "reqModel", "reqAgent", "reqSearch"):
            assert f'id="{cid}"' not in hdr_block, f"{cid} 是筛选控件，须在工具栏"

    def test_control_ids_unchanged(self):
        html = FRAG.read_text(encoding="utf-8")
        for cid in EXPECTED_IDS:
            assert f'id="{cid}"' in html, f"控件 id 缺失：{cid}（requests.js 按 id 绑定）"


class TestNarrowColumnCss:
    """P1b Task 2：≤720px 列优先级（CSS 层，不写用户选列）+ 表格局部滚动护栏。"""

    def test_narrow_hides_secondary_columns(self):
        css = CSS.read_text(encoding="utf-8")
        assert "@media (max-width: 720px)" in css, "缺 720px 断点"
        block = css[css.index("@media (max-width: 720px)"):]
        for col in ("tokens", "dur", "cache", "agent"):
            assert f'[data-col="{col}"]' in block, \
                f"≤720px 须隐藏 {col} 列（时间/状态/模型保留）"
        # 时间/状态/模型不得出现在窄屏隐藏集
        for col in ("time", "status", "model"):
            seg = block[block.index("}") + 1:] if "}" in block else block
            assert f'.req-tbl [data-col="{col}"]' not in seg[:200], \
                f"{col} 列不得在窄屏隐藏"

    def test_table_wrap_local_scroll_and_single_scroller(self):
        """终审 I2/I7：单一滚动器 = 既有 .cp-table-wrap；#reqTable 不得再叠
        一层 overflow-x（嵌套滚动器导致 Live 重建后外层 scrollLeft 归零）。"""
        css = CSS.read_text(encoding="utf-8")
        assert re.search(r"\.cp-table-wrap[^{]*\{[^}]*overflow-x:\s*auto", css), \
            ".cp-table-wrap 需 overflow-x:auto（既有单滚动器）"
        assert not re.search(r"#reqTable[^{]*\{[^}]*overflow-x", css), \
            "#reqTable 不得自设 overflow-x（终审 I2/I7：收敛为单滚动器）"

    def test_detail_row_wraps_at_narrow(self):
        """终审 I2：详情行是窄屏兜底 —— 不得继承 .if-table td nowrap。"""
        css = CSS.read_text(encoding="utf-8")
        m = re.search(r"\.req-detail td[^{]*\{([^}]*)\}", css)
        assert m, "缺 .req-detail td 规则"
        body = m.group(1)
        assert "white-space: normal" in body, "详情行必须可换行"
        assert "overflow-wrap: anywhere" in body, "长模型名/错误信息须断行"

    def test_toolbar_narrow_compact(self):
        """终审 I3：≤720 工具栏两行内 —— select 限宽、搜索可缩、客户端筛选
        收进（矩阵窄屏只留时间/模型/结果筛选）；卡头标题防挤压（I4）。"""
        css = CSS.read_text(encoding="utf-8")
        block = css[css.index("@media (max-width: 720px)"):]
        assert "max-width: 96px" in block, "窄屏 select 须限宽（long option 不撑破）"
        assert "#reqAgent" in block, "≤720 隐藏客户端筛选（窄屏保留集）"
        assert "flex: 0 0 auto" in css, "标题须 flex:0 0 auto 防挤压（I4）"
        assert "text-overflow: ellipsis" in css, "计数行省略保护（I4）"

    def test_identity_cells_ellipsis_capped(self):
        css = CSS.read_text(encoding="utf-8")
        assert re.search(r'\.req-tbl [^{]*\.req-clip[^{]*\{[^}]*text-overflow:\s*ellipsis', css), \
            "模型/客户端列需 .req-clip max-width + ellipsis（完整值在详情行）"
        assert re.search(r'\.req-clip[^{]*\{[^}]*max-width', css), \
            ".req-clip 需 max-width 上限"


class TestTopbarNarrowShell:
    def test_topbar_overflow_guards(self):
        css = CSS.read_text(encoding="utf-8")
        assert ".if-topbar" in css
        # 护栏：顶栏自身不得把页面顶宽
        topbar_rule = css[css.index(".if-topbar {"):]
        topbar_rule = topbar_rule[:topbar_rule.index("}")]
        assert "min-width" in topbar_rule or "overflow" in topbar_rule, \
            ".if-topbar 需要 min-width/overflow 护栏（子项再宽也不顶破页面）"

    def test_secondary_info_hidden_below_720(self):
        """终审 I5/I6 修订：≤720 只隐藏版本号；#syncMeta 保留为省略号形态
        （同步时间在健康态窄屏仍有入口）。"""
        css = CSS.read_text(encoding="utf-8")
        assert "@media (max-width: 720px)" in css, "缺 720px 断点"
        block = css[css.index("@media (max-width: 720px)"):]
        assert ".if-ver" in block, "≤720px 隐藏版本号（顶栏收窄）"
        assert re.search(r"#syncMeta\s*\{[^}]*text-overflow:\s*ellipsis", css), \
            "#syncMeta 须省略号收缩（I5：不被整列隐藏）"
        assert not re.search(r"#syncMeta[^{]*\{[^}]*display:\s*none", css.split("@media (max-width: 360px)")[0]), \
            "≥361px 不得整体隐藏同步时间"

    def test_ultra_narrow_compaction(self):
        """终审 I6：≤360（390@200% 缩放等效）模式徽标 dot-only、分隔符与
        同步时间隐去 —— 顶栏控件保持可视可点。"""
        css = CSS.read_text(encoding="utf-8")
        assert "@media (max-width: 360px)" in css, "缺 360px 断点"
        block = css[css.index("@media (max-width: 360px)"):]
        assert ".mode-txt" in block, "≤360px 模式徽标只留状态点"
        assert ".if-sep" in block, "≤360px 隐藏分隔符"

    def test_brand_wordmark_hidden_below_480(self):
        css = CSS.read_text(encoding="utf-8")
        assert "@media (max-width: 480px)" in css, "缺 480px 断点"
        block = css[css.index("@media (max-width: 480px)"):]
        assert ".if-brand-mark" in block, "≤480px brand 只留 logo（字标隐藏）"

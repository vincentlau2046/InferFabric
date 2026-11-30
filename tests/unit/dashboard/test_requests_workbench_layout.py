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

FRAG = Path(dash.__file__).parent / "fragments" / "requests.html"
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

    def test_header_keeps_only_title_and_count(self):
        html = FRAG.read_text(encoding="utf-8")
        hdr_start = html.index('<div class="if-card-hdr">')
        # 卡头内只允许 span 级元素 → 首个 </div> 即卡头结束
        hdr_block = html[hdr_start:html.index("</div>", hdr_start)]
        assert 'if-card-title' in hdr_block, "卡头保留标题"
        assert 'id="reqCountLine"' in hdr_block, "计数行与标题同一行（卡头内）"
        for cid in ("reqWindowSeg", "reqStatus", "reqModel", "reqAgent",
                    "reqSearch", "reqColsBtn", "reqLiveBtn"):
            assert f'id="{cid}"' not in hdr_block, f"{cid} 不得留在卡头（挤压标题的根源）"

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

    def test_table_wrap_local_scroll(self):
        css = CSS.read_text(encoding="utf-8")
        assert re.search(r"#reqTable[^{]*\{[^}]*overflow-x:\s*auto", css), \
            "#reqTable 需 overflow-x:auto（721–1100px 局部滚动护栏，页面不横滚）"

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
        css = CSS.read_text(encoding="utf-8")
        assert "@media (max-width: 720px)" in css, "缺 720px 断点"
        block = css[css.index("@media (max-width: 720px)"):]
        assert "#syncMeta" in block and ".if-ver" in block, \
            "≤720px 隐藏同步时间与版本号（顶栏收窄）"

    def test_brand_wordmark_hidden_below_480(self):
        css = CSS.read_text(encoding="utf-8")
        assert "@media (max-width: 480px)" in css, "缺 480px 断点"
        block = css[css.index("@media (max-width: 480px)"):]
        assert ".if-brand-mark" in block, "≤480px brand 只留 logo（字标隐藏）"

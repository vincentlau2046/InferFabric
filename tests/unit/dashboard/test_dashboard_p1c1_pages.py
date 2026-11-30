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
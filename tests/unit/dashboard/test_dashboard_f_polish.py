"""tests/unit/dashboard/test_dashboard_f_polish.py — F 期打磨钉住（2026-11-29）。

计划 F1「另验」清单中与对比度并列的面：
  - 中文术语（Reconcile → 对账；data-action 等内部类型/历史 API 值不改）；
  - 响应式侧栏折叠（56px 窄屏；A2 定稿 200px 文字导航、无用户切换/记忆态 ——
    裁决：F 为打磨期，不新建折叠开关，钉住既有响应式行为）；
  - 键盘焦点、表格行高 40px（B2 行展开点击热区）、数字列右对齐、空态；
  - 卡片统一：1px 边框 + --radius-card（10px）圆角。
CSS 文本级钉住（方法同 test_dashboard_contrast.py）。
"""

import re
from pathlib import Path

DASH = Path(__file__).resolve().parents[3] / "inferfabric" / "dashboard"
CSS_PATH = DASH / "fragments" / "style.css"


def _css():
    return CSS_PATH.read_text(encoding="utf-8")


def _block(css, selector):
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert m, "rule {} missing".format(selector)
    return m.group(1)


class TestTerminology:
    """用户所见中文术语；内部值（data-action 等）不动。"""

    def test_status_actions_use_chinese_terms(self):
        # P2 槽位9 拆分：总览区按钮（含维护四操作）在 status-main.html
        html = (DASH / "fragments" / "status-main.html").read_text(encoding="utf-8")
        assert ">Reconcile<" not in html, "状态页操作按钮术语应为中文"
        assert "对账" in html


class TestResponsiveCollapsePin:
    """56px 为窄屏响应式折叠（≤720px 媒体查询），非用户切换态。"""

    def test_narrow_screen_folds_sidebar_to_56px(self):
        css = _css()
        m = re.search(r"@media \(max-width: 720px\)\s*\{((?:[^{}]*\{[^}]*\})*[^}]*)\}", css)
        assert m, "720px 媒体查询缺失"
        body = m.group(1)
        assert ".if-sidebar" in body and "width: 56px" in body, (
            "窄屏侧栏折叠到 56px 必须保留")
        assert re.search(r"\.if-sidebar span[^{]*\{[^}]*display:\s*none", body), (
            "窄屏折叠须隐藏文字仅留图标")


class TestFocusAndTablePin:
    def test_focus_visible_pinned(self):
        rule = _block(_css(), ":focus-visible")
        assert "outline: 2px solid var(--accent)" in rule
        assert "outline-offset: 2px" in rule

    def test_table_row_height_40px(self):
        css = _css()
        m = re.search(r"\.if-table th,\s*\.if-table td\s*\{([^}]*)\}", css)
        assert m, ".if-table th/td 规则缺失"
        assert re.search(r"\bheight:\s*40px", m.group(1)), (
            "表格行高 40px（B2 行展开点击热区）")

    def test_numeric_columns_right_aligned(self):
        rule = _block(_css(), ".if-table td.num, .if-table th.num")
        assert "text-align: right" in rule

    def test_empty_state_pinned(self):
        # P1c-1：四页域新增 .if-empty 紧凑覆盖（#tab-connect/#tab-routing/…），
        # 全局基础规则保持居中 —— 钉精确锚定行首的全局 .if-empty 规则
        m = re.search(r"(?m)^\.if-empty \{([^}]*)\}", _css())
        assert m, "全局 .if-empty 规则缺失"
        rule = m.group(1)
        assert "text-align: center" in rule and "var(--ink-3)" in rule


class TestCardUnified:
    """卡片统一：1px 边框 + --radius-card 10px（计划 F1 统一规格）。"""

    def test_radius_card_token_is_10px(self):
        m = re.search(r"--radius-card:\s*([^;]+);", _css())
        assert m, "--radius-card token 缺失"
        assert m.group(1).strip() == "10px"

    def test_card_border_and_radius(self):
        rule = _block(_css(), ".if-card")
        assert "border: 1px solid var(--border)" in rule
        assert "var(--radius-card)" in rule, "卡片圆角统一走 var(--radius-card)"

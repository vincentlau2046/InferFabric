"""
unit/dashboard/test_dashboard_contrast.py — 全局对比度地基钉住

背景（2026-10-26 用户实测坐实，v7.2.0–7.4.0 翻车第 4 缺口）：
  - 全页未声明 color-scheme → 原生 select 弹层按浅色平台渲染，
    而 option 继承 .mp-inline-sel 的 #eee → 两主题下拉列表均白底白字（≈1.0:1）
  - --if-text/--if-border/--if-text-dim 幽灵 token 从未定义、回退值按深色硬编码
    → 浅色主题 mp-* 全族白字白底（实测 1.04:1）
本文件为 CSS 文本级钉住；真实浏览器双主题 computed contrast ≥4.5:1 由
tests/interactive/test_model_pools_browser.py 硬门禁覆盖。
"""

import re
from pathlib import Path

CSS = (Path(__file__).resolve().parents[3]
       / "inferfabric" / "dashboard" / "fragments" / "style.css")


def _css():
    return CSS.read_text(encoding="utf-8")


def _block(selector):
    """取 selector 规则块体（大括号内），支持含引号的属性选择器。"""
    css = _css()
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert m, "rule {} missing".format(selector)
    return m.group(1)


class TestContrastFoundation:
    """T1：color-scheme 双主题声明 + 幽灵 token 全灭 + select 显式背景。"""

    def test_color_scheme_declared_per_theme(self):
        # 原生控件（select 弹层/checkbox/滚动条）配色必须跟随主题
        root = _block(":root")
        assert "color-scheme: dark" in root, (
            ":root 必须声明 color-scheme: dark — 否则原生弹层按浅色平台渲染"
        )
        light = _block('[data-theme="light"]')
        assert "color-scheme: light" in light, (
            "[data-theme=\"light\"] 必须覆盖 color-scheme: light"
        )

    def test_phantom_tokens_eliminated(self):
        # --if-* 前缀 token（text/border/text-dim/accent…）从未定义，
        # 回退值按深色硬编码 — 全灭，改用主题 token（--ink/--border/--ink-2/--accent）。
        # 验收覆盖全部 --if-*（builder-check 抓漏：--if-accent 第 4 幽灵 token）
        css = _css()
        leftovers = re.findall(r"--if-[a-z0-9-]+", css)
        assert not leftovers, (
            "幽灵 token 残留 {} — 必须替换为主题 token".format(sorted(set(leftovers)))
        )

    def test_selects_have_explicit_background(self):
        # 透明背景会回退到平台色（浅色 OS 上白底）+ option 继承浅字 → 白底白字
        rule = _block(".mp-inline-sel")
        assert "background: var(--surface-2)" in rule, (
            ".mp-inline-sel 必须有显式背景 var(--surface-2)"
        )
        assert "background: transparent" not in rule, (
            ".mp-inline-sel 不得用透明背景"
        )

    def test_mp_controls_use_theme_tokens(self):
        # mp-* 规则的文字/边框必须走 --ink/--border（随主题翻转），不再硬编码
        css = _css()
        bodies = re.findall(r"\.mp-[a-z0-9-]+[^{}]*\{([^}]*)\}", css)
        assert bodies, "未找到任何 .mp-* 规则"
        joined = "\n".join(bodies)
        assert "color: var(--ink)" in joined, "mp-* 文字必须用 var(--ink)"
        assert "var(--border)" in joined, "mp-* 边框必须用 var(--border)"


# ══ F1（2026-11-29）：实算对比度 —— 解析 token/规则的实际前景背景，双主题 AA ══
# 计划 F1：覆盖两主题主按钮、选中态、::selection，「不是断言一个写死的比值」。
# 引擎：style.css + 各 fragment <style> 内联样式全部扫描；token 按
# :root(dark 默认) → [data-theme="light"] 覆盖解析（支持 var 回退链）；
# WCAG 2.x 相对亮度实算比值，断言 ≥ 4.5:1。

import re as _re

_DASHBOARD_DIR = (Path(__file__).resolve().parents[3]
                  / "inferfabric" / "dashboard")


def _style_sources():
    """(来源名, css 文本)：style.css + 全部 fragment 的 <style> 块。"""
    yield "style.css", _css()
    for p in sorted((_DASHBOARD_DIR / "fragments").glob("*.html")):
        text = p.read_text(encoding="utf-8")
        for i, block in enumerate(_re.findall(r"<style>(.*?)</style>", text, _re.S)):
            yield "{}#style{}".format(p.name, i), block


_VAR_RE = _re.compile(r"^var\(\s*(--[a-z0-9-]+)\s*(?:,\s*(.+?)\s*)?\)$")


def _resolve(value, tokens, depth=0):
    """var() 链解析到实色/字面量；无 token 且无回退 → None。"""
    value = (value or "").strip()
    if depth > 8 or not value:
        return None
    m = _VAR_RE.match(value)
    if m:
        name, fallback = m.group(1), m.group(2)
        if name in tokens:
            return _resolve(tokens[name], tokens, depth + 1)
        if fallback is not None:
            return _resolve(fallback, tokens, depth + 1)
        return None
    return value


def _hex6(color):
    if not color:
        return None
    c = color.strip().lower()
    m = _re.match(r"^#([0-9a-f]{6})$", c)
    if m:
        return "#" + m.group(1)
    m = _re.match(r"^#([0-9a-f]{3})$", c)
    if m:
        return "#" + "".join(ch * 2 for ch in m.group(1))
    return None


def _luminance(hex6):
    def lin(u):
        u /= 255.0
        return u / 12.92 if u <= 0.04045 else ((u + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hex6[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _contrast(fg, bg):
    hi, lo = sorted((_luminance(fg), _luminance(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _theme_tokens():
    css = _css()
    # :root 有多层（L1 primitive 色板 + L2 dark 语义），全部合并为 dark 基底
    dark = {}
    for body in _re.findall(r":root\s*\{([^}]*)\}", css):
        dark.update(_re.findall(r"(--[a-z0-9-]+)\s*:\s*([^;]+);", body))
    light = dict(dark)
    light.update(_re.findall(r"(--[a-z0-9-]+)\s*:\s*([^;]+);",
                             _block('[data-theme="light"]')))
    return dark, light


def _accent_bg_rules():
    """全部 CSS 源中「background: var(--accent…) 且同块声明 color」的规则。"""
    pairs = []
    for src, text in _style_sources():
        for sel, body in _re.findall(r"([^{}]+)\{([^}]*)\}", text):
            norm = body.replace("background:var(--accent",
                                "background: var(--accent")
            if "background: var(--accent" not in norm:
                continue
            m = _re.search(r"(?:^|[;\n])\s*color\s*:\s*([^;\n]+)", body)
            if m:
                pairs.append((src, " ".join(sel.split()), m.group(1).strip()))
    return pairs


_MIX_RE = _re.compile(
    r"color-mix\(\s*in\s+srgb\s*,\s*var\(\s*(--[a-z0-9-]+)\s*\)\s*"
    r"(\d+(?:\.\d+)?)%\s*,\s*transparent\s*\)")


def _blend(fg_hex, bg_hex, pct):
    """color-mix(in srgb, fg pct%, transparent) 合成到不透明 bg 上。"""
    f = [int(fg_hex[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(bg_hex[i:i + 2], 16) for i in (1, 3, 5)]
    a = pct / 100.0
    return "#" + "".join("{:02x}".format(round(a * f[i] + (1 - a) * b[i]))
                         for i in range(3))


def _accent_tint_text_rules():
    """「background 为 color-mix(var N%, transparent) 且同块 color」的着色底规则
    （F 期终审 I2：此类真实选中态背景是着色，此前扫描跳过 →
    light 主题选中导航 4.02:1 漏网）。只认 background 声明——
    border-color 的 color-mix 不构成文字底（.mp-feat 等纯描边 pill 误报）。
    返回 (src, sel, fg_raw, token, pct)。"""
    out = []
    for src, text in _style_sources():
        for sel, body in _re.findall(r"([^{}]+)\{([^}]*)\}", text):
            bg_m = _re.search(r"(?:^|[;\n])\s*background(?:-color)?\s*:\s*([^;}]+)", body)
            if not bg_m:
                continue
            m = _MIX_RE.search(bg_m.group(1))
            if not m:
                continue
            c = _re.search(r"(?:^|[;\n])\s*color\s*:\s*([^;\n]+)", body)
            if c:
                out.append((src, " ".join(sel.split()), c.group(1).strip(),
                            m.group(1), float(m.group(2))))
    return out


class TestComputedAccentContrast:
    """F1：accent 底前景对按 WCAG 实算 ≥ 4.5:1（双主题），不写死比值。"""

    def test_accent_ink_token_defined_both_themes(self):
        dark, light = _theme_tokens()
        assert _hex6(_resolve("var(--accent-ink)", dark)) == "#241309", (
            "dark --accent-ink 必须为 #241309（配铜底 #d98e6e 实算 ≈6.86:1）")
        assert _hex6(_resolve("var(--accent-ink)", light)) == "#ffffff", (
            "light --accent-ink 必须为 #fff（#b45a3c 底实算 4.70:1；"
            "样机 #fff7f2 在此背景仅 4.44:1，不照搬）")

    def test_accent_bg_fg_pairs_meet_aa_both_themes(self):
        dark, light = _theme_tokens()
        pairs = _accent_bg_rules()
        assert len(pairs) >= 4, (
            "accent底+前景 扫描不足 4 对（预期 ::selection/.btn-pri/cp-mono/"
            "E1·D2 seg）: {}".format(pairs))
        bad = []
        for theme, tokens in (("dark", dark), ("light", light)):
            bg = _hex6(_resolve("var(--accent)", tokens))
            assert bg, "accent token 解析失败"
            for src, sel, fg_raw in pairs:
                fg = _hex6(_resolve(fg_raw, tokens))
                if not fg:
                    bad.append("[{}] {} 前景 {!r} 非可解析实色".format(
                        theme, sel, fg_raw))
                elif _contrast(fg, bg) < 4.5:
                    bad.append("[{}] {} {} on {} = {:.2f}:1".format(
                        theme, sel, fg, bg, _contrast(fg, bg)))
        assert not bad, "accent 底前景不达 AA 4.5:1:\n" + "\n".join(bad)

    def test_accent_tint_text_meets_aa_both_themes(self):
        """accent 着色（color-mix %）背景上的文字选中态，合成到主题
        --bg 与 --surface 两个可能宿主面上均须 ≥4.5:1（双主题）。"""
        dark, light = _theme_tokens()
        rules = _accent_tint_text_rules()
        assert len(rules) >= 2, (
            "accent 着色底文字规则扫描不足（预期至少 nav active + subnav on）: "
            "{}".format(rules))
        bad = []
        for theme, tokens in (("dark", dark), ("light", light)):
            accent = _hex6(_resolve("var(--accent)", tokens))
            assert accent, "{} accent 解析失败".format(theme)
            for src, sel, fg_raw, tok, pct in rules:
                fg = _hex6(_resolve(fg_raw, tokens))
                mix_src = _hex6(_resolve("var({})".format(tok), tokens))
                if not fg or not mix_src:
                    bad.append("[{}] {} 颜色不可解析 fg={!r} mix={!r}".format(
                        theme, sel, fg_raw, tok))
                    continue
                for basev in ("--bg", "--surface"):
                    base = _hex6(_resolve("var({})".format(basev), tokens))
                    bg = _blend(mix_src, base, pct)
                    r = _contrast(fg, bg)
                    if r < 4.5:
                        bad.append("[{}] {} {} on {}({} 上 {}%) = {:.2f}:1".format(
                            theme, sel, fg, bg, basev, pct, r))
        assert not bad, "accent 着色底选中态文字不达 AA 4.5:1:\n" + "\n".join(bad)

    def test_ink_over_tint_tokens_defined_both_themes(self):
        """I2：着色底（color-mix 12%）文字令牌双主题钉值（引擎另按实算把全关）。"""
        dark, light = _theme_tokens()
        expect_dark = {"--accent-strong": "#d98e6e", "--ok-ink": "#3fb950",
                       "--warn-ink": "#d29922", "--crit-ink": "#ff6b60"}
        expect_light = {"--accent-strong": "#9c4526", "--ok-ink": "#1a6b2f",
                        "--warn-ink": "#7d5200", "--crit-ink": "#b62324"}
        for theme, tokens, expect in (("dark", dark, expect_dark),
                                      ("light", light, expect_light)):
            for name, val in expect.items():
                assert _hex6(_resolve("var({})".format(name), tokens)) == val, (
                    "{} {} 必须为 {}（I2 着色底文字档）".format(theme, name, val))

    def test_core_text_pairs_meet_aa_both_themes(self):
        dark, light = _theme_tokens()
        bad = []
        for theme, tokens in (("dark", dark), ("light", light)):
            fg = _hex6(_resolve("var(--ink)", tokens))
            for bgv in ("--bg", "--surface", "--surface-2"):
                bg = _hex6(_resolve("var({})".format(bgv), tokens))
                assert fg and bg, "{} {} 解析失败".format(theme, bgv)
                r = _contrast(fg, bg)
                if r < 4.5:
                    bad.append("[{}] ink on {} = {:.2f}:1".format(theme, bgv, r))
        assert not bad, "正文/表面文本对比度不达 AA:\n" + "\n".join(bad)

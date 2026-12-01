"""双机协同机制文档契约（#60）：Blocking/Nits 修订钉住，防下一轮改文漂移。

钉住对象：steering/dual-machine-collaboration.md（docs 也走 PR，机制文档
不能「改完看着对」就关）。断言用稳定语义子串（段落标题 + 关键短语），
不做全文快照 —— 改文必须同步改用例并在 PR 说明「文案变更 → 哪条测试
随之变更」。
"""

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_DOC = _ROOT / "steering" / "dual-machine-collaboration.md"


def _doc() -> str:
    return _DOC.read_text(encoding="utf-8")


def _section(text: str, header: str) -> str:
    """取 `header`（如 '### 4.2'）起、下一个同级或更高级标题前的文本。"""
    lines = text.splitlines()
    start = None
    for i, ln in enumerate(lines):
        if ln.startswith(header):
            start = i
            break
    assert start is not None, f"找不到章节 {header}"
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].startswith("### ") or lines[j].startswith("## "):
            end = j
            break
    return "\n".join(lines[start:end])


def test_section1_no_unqualified_single_end_wording():
    """B1：§1 不得再出现未限定的「同一时间只有一端在开发」；
    须同时含「单端主写」与评审/验收可并行的表述。"""
    text = _doc()
    assert "同一时间只有一端在开发" not in text
    s1 = _section(text, "## 1.")
    assert "单端主写" in s1, "§1 须声明同一分支永远单端主写"
    assert "并行" in s1, "§1 须声明评审与验收可与主写端并行"
    assert "两端地位对称" in s1


def test_escalation_clause_exists():
    """B2：§4.2 含「升级与豁免」段，含用户裁决出口与未经裁决的禁令。"""
    s42 = _section(_doc(), "### 4.2")
    assert "升级与豁免" in s42
    assert "用户裁决" in s42
    assert "未经用户裁决" in s42
    assert "必验项" in s42, "豁免出口须指向必验项而非泛化放行"


def test_cross_review_not_model_bound():
    """N3：全文不含模型绑定表述 GLM-5.2；cross-review 表述为 subagent
    fresh context（不绑定模型、不经云路由）。"""
    text = _doc()
    assert "GLM-5.2" not in text
    assert "fresh-context subagent" in text
    assert "不绑定模型" in text


def test_no_nonexistent_ubuntu_host_claim():
    """N1：不得把未落地的「Ubuntu 验证主机」写成流程前提。"""
    assert "Ubuntu 验证主机" not in _doc()


def test_receipt_path_documented():
    """N2：§4.2 须写明接收路径 —— 双端同一 GitHub 账号、@ 不可区分端、
    实际靠 ≤30 分钟巡检 tick + 用户转达。"""
    s42 = _section(_doc(), "### 4.2")
    assert "同一 GitHub 账号" in s42
    assert "30 分钟" in s42
    assert "巡检" in s42


def test_closure_requires_regression_test_rule():
    """元规则：§4.3 须写明关闭 issue / 合入修复 PR 必须附 RED→GREEN
    回归测试与执行证据；仅文档/文案改动也要有对应文档契约测试。"""
    s43 = _section(_doc(), "### 4.3")
    assert "RED→GREEN" in s43
    assert "文档契约测试" in s43

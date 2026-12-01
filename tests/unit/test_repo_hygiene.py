"""仓库卫生回归（#75）：运行日志、个人工作笔记与一次性产物不得进版本库。

背景：`cufile.log`（GPUDirect Storage 运行日志）、`memory/2026-09-12.md`
（智能体工作笔记，含本机路径与「用户偏好/行为」记录 —— 公开仓库隐私风险）、
根目录过程报告、37 份 `benchmarks/baseline-2026-07-29T*` 时间戳产物、
8 份 `specs/*/review-*.txt` 曾被跟踪入库。

两道防线：
1. 跟踪黑名单 —— `git ls-files` 断言上述模式零命中（非 git 环境 skip）；
2. .gitignore 覆盖 —— 瞬态产物模式必须在 .gitignore 声明，防止复发。
"""

import fnmatch
import shutil
import subprocess
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]

# (说明, fnmatch 模式) —— 命中须逐个列出，不截断
_UNTRACKED_PATTERNS = [
    ("GPUDirect Storage 运行日志", "cufile.log"),
    ("智能体工作笔记（隐私风险：本机路径/用户偏好记录）", "memory/*.md"),
    ("过程审计报告（应归档 docs/archive/）", "AUDIT-REPORT.md"),
    ("过程优化报告（应归档 docs/archive/）", "gemma4-qwen38-optimization-report.md"),
    ("基准原始时间戳产物（保留 baseline-v1* 汇总）", "benchmarks/baseline-2026-07-29T*"),
    ("spec 评审过程稿（应归档 docs/archive/）", "specs/*/review-*.txt"),
]

# .gitignore 必须覆盖的瞬态产物模式（子串匹配，忽略空行/注释）
_GITIGNORE_ENTRIES = ["cufile.log", "memory/", "benchmarks/baseline-*"]


def _git_ls_files():
    if shutil.which("git") is None:
        pytest.skip("git 不可用")
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z"], cwd=_ROOT, check=True,
            capture_output=True, timeout=30)
    except subprocess.CalledProcessError as e:
        pytest.skip(f"git ls-files 失败（非 git 环境?）: {e}")
    return [p for p in out.stdout.decode("utf-8", "surrogateescape").split("\0") if p]


def test_no_transient_or_private_artifacts_tracked():
    tracked = _git_ls_files()
    hits = []
    for reason, pattern in _UNTRACKED_PATTERNS:
        hits.extend((p, reason) for p in tracked if fnmatch.fnmatch(p, pattern))
    assert not hits, (
        "瞬态/私有产物被跟踪入库（#75）——逐个列出：\n" +
        "\n".join(f"  - {p}  ({reason})" for p, reason in hits))


def test_gitignore_covers_transient_artifacts():
    gi = (_ROOT / ".gitignore").read_text(encoding="utf-8")
    lines = {ln.strip() for ln in gi.splitlines()
             if ln.strip() and not ln.strip().startswith("#")}
    missing = [e for e in _GITIGNORE_ENTRIES if e not in lines]
    assert not missing, f".gitignore 缺瞬态产物条目（#75 防复发）：{missing}"
